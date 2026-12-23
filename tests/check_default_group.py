#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""成员默认分组：

规则（2026-12 定）：
  * 建成员不预建空分组：没项目就不出现在侧栏「按 owner 分段」里；
  * 有上传项目 / 登记外链且没指定分组、名下又没有任何根分组 → 自动建「默认分组」收编未归类项目
    （含已到期项目，只排除软删 deleted；分组归属独立于状态）；
  * 已有根分组的成员不动（未归类项目保持未归类）；
  * 删掉最后一个根分组后如果还有项目 → 同事务补回「默认分组」，保证「有项目就有分组」；
  * 存量库升级由 init_db 一次性回填（settings.member_default_group_v1 / _v2 开关；删掉后重启不复活）。

用法: python tests/check_default_group.py [--url http://127.0.0.1:8000]
      [--user admin] [--password ...]
"""
import argparse
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_test import FAIL, PASS, Client, check, multipart  # noqa: E402

HTML = b"<!doctype html><meta charset=utf-8><h1>default-group</h1>"


def upload(c: Client, slug: str, title: str, collection=None):
    fields = {"slug": slug, "title": title, "hours": "2"}
    if collection not in (None, ""):
        fields["collection"] = str(collection)
    body, ct = multipart(fields, [("files", "index.html", HTML)])
    return c.req("POST", "/api/projects", body, ct=ct)


def run_init(data_dir: Path) -> str:
    env = dict(os.environ, DATA_DIR=str(data_dir))
    code = (
        "import sys; sys.path.insert(0, %r);"
        "from app.db import init_db; init_db()" % str(ROOT / "backend")
    )
    p = subprocess.run(
        [sys.executable, "-c", code], cwd=str(ROOT), env=env,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if p.returncode != 0:
        raise RuntimeError((p.stdout or "") + (p.stderr or ""))
    return (p.stdout or "") + (p.stderr or "")


def migration_suite() -> None:
    print("[1] 存量库一次性回填")
    sys.path.insert(0, str(ROOT / "backend"))
    from app import db as appdb  # noqa: E402

    tmp = Path(tempfile.mkdtemp(prefix="pv-dg-"))
    try:
        db_file = tmp / "db.sqlite3"
        conn = sqlite3.connect(str(db_file), isolation_level=None)
        conn.executescript(appdb.SCHEMA)
        now = 1700000000000
        users = [
            (1, "admin", "管理员", "admin"),
            (2, "alice", "Alice", "publisher"),
            (3, "bob", "Bob", "publisher"),
            (4, "carol", "Carol", "publisher"),
        ]
        for uid, name, display, role in users:
            conn.execute(
                "INSERT INTO users(id, username, display_name, role, password_hash, created_at) "
                "VALUES(?,?,?,?,'x',?)",
                (uid, name, display, role, now),
            )
        # alice：2 个 active 未归类 + 1 个已失效未归类
        conn.execute(
            "INSERT INTO projects(slug, title, owner_id, status, created_at, updated_at) "
            "VALUES('a1','A1',2,'active',?,?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO projects(slug, title, owner_id, status, created_at, updated_at) "
            "VALUES('a2','A2',2,'active',?,?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO projects(slug, title, owner_id, status, created_at, updated_at) "
            "VALUES('a3','A3',2,'expired',?,?)",
            (now, now),
        )
        # carol：已有根分组 + 1 个未归类 active
        conn.execute(
            "INSERT INTO collections(id, name, parent_id, owner_id, created_at, updated_at) "
            "VALUES(10, '作品', NULL, 4, ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO projects(slug, title, owner_id, collection_id, status, created_at, updated_at) "
            "VALUES('c1','C1',4,NULL,'active',?,?)",
            (now, now),
        )
        conn.close()

        out = run_init(tmp)
        check("启动日志报告补了 1 个成员", "为 1 个" in out, out.strip())
        conn = sqlite3.connect(str(db_file))
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT id, name, parent_id, owner_id FROM collections ORDER BY id"
        ).fetchall()
        default = next((r for r in rows if r["owner_id"] == 2), None)
        check("alice 得到唯一根分组「默认分组」",
              len([r for r in rows if r["owner_id"] == 2]) == 1
              and default is not None and default["name"] == "默认分组"
              and default["parent_id"] is None,
              [dict(r) for r in rows])
        a1 = conn.execute("SELECT collection_id FROM projects WHERE slug='a1'").fetchone()[0]
        a2 = conn.execute("SELECT collection_id FROM projects WHERE slug='a2'").fetchone()[0]
        a3 = conn.execute("SELECT collection_id FROM projects WHERE slug='a3'").fetchone()[0]
        check("alice 的未归类项目（含已到期）全收进默认分组",
              default is not None and a1 == default["id"] and a2 == default["id"]
              and a3 == default["id"],
              (a1, a2, a3, default["id"] if default else None))
        check("没项目的成员（admin / bob）不建空组",
              not [r for r in rows if r["owner_id"] in (1, 3)],
              [dict(r) for r in rows])
        check("已有根分组的成员不动",
              len([r for r in rows if r["owner_id"] == 4]) == 1
              and conn.execute("SELECT collection_id FROM projects WHERE slug='c1'").fetchone()[0] is None,
              [dict(r) for r in rows])
        flag = conn.execute("SELECT value FROM settings WHERE key='member_default_group_v1'").fetchone()
        check("回填开关已置 1", flag is not None and flag[0] == "1", flag[0] if flag else None)

        # 幂等：用户把默认分组删了 + 项目退回未归类，重启不能再冒出来
        conn.execute("UPDATE projects SET collection_id=NULL WHERE owner_id=2")
        conn.execute("DELETE FROM collections WHERE owner_id=2")
        conn.commit()
        conn.close()
        out2 = run_init(tmp)
        conn = sqlite3.connect(str(db_file))
        left = conn.execute("SELECT COUNT(*) FROM collections WHERE owner_id=2").fetchone()[0]
        conn.close()
        check("开关置位后重启不再回填", left == 0 and "默认分组" not in out2, (left, out2.strip()))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("[1.5] v3.7.7 补丁：已到期项目从「未归类」补收进分组")
    tmp2 = Path(tempfile.mkdtemp(prefix="pv-dg2-"))
    try:
        db_file = tmp2 / "db.sqlite3"
        conn = sqlite3.connect(str(db_file), isolation_level=None)
        conn.executescript(appdb.SCHEMA)
        now = 1700000000000
        for uid, name in ((1, "admin"), (2, "alice"), (3, "bob"), (4, "carol"), (5, "dave")):
            conn.execute(
                "INSERT INTO users(id, username, display_name, role, password_hash, created_at) "
                "VALUES(?,?,?,'publisher','x',?)",
                (uid, name, name, now),
            )
        # 模拟 v1 跑过的库：开关已置 1；alice 的默认分组只有 active 项目，到期项目还挂在未归类
        conn.execute(
            "INSERT INTO collections(id, name, parent_id, owner_id, created_at, updated_at) "
            "VALUES(20, '默认分组', NULL, 2, ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO collections(id, name, parent_id, owner_id, created_at, updated_at) "
            "VALUES(21, '作品', NULL, 4, ?, ?)",
            (now, now),
        )
        conn.execute("INSERT INTO settings(key, value) VALUES('member_default_group_v1','1')")
        projs = [
            ("a1", 2, 20, "active"),
            ("a2", 2, None, "expired"),   # v1 漏掉的到期项目 → 补收进 20
            ("a3", 2, None, "active"),    # 显式移出的在线项目 → 不动
            ("b1", 3, None, "expired"),   # 只有到期项目、没有根分组 → 新建默认分组收编
            ("c1", 4, None, "active"),    # 已有别的根分组 → 不动
            ("c2", 4, None, "expired"),   # 同上
        ]
        for slug, uid, cid, st in projs:
            conn.execute(
                "INSERT INTO projects(slug, title, owner_id, collection_id, status, created_at, updated_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (slug, slug, uid, cid, st, now, now),
            )
        conn.close()

        out = run_init(tmp2)
        check("启动日志报告新建 1 组、补收 1 个项目", "新建分组" in out and "1 个已到期项目归组" in out,
              out.strip())
        conn = sqlite3.connect(str(db_file))
        conn.row_factory = sqlite3.Row
        got = {r["slug"]: r["collection_id"] for r in conn.execute(
            "SELECT slug, collection_id FROM projects").fetchall()}
        check("已有默认分组：到期项目补收进去", got["a2"] == 20, got)
        check("已有默认分组：显式未归类的在线项目不动", got["a3"] is None, got)
        bob_roots = conn.execute(
            "SELECT id, name FROM collections WHERE owner_id=3 AND parent_id IS NULL"
        ).fetchall()
        check("只有到期项目的成员补建默认分组并收编",
              len(bob_roots) == 1 and bob_roots[0]["name"] == "默认分组"
              and got["b1"] == bob_roots[0]["id"],
              ([dict(r) for r in bob_roots], got.get("b1")))
        check("已有别的根分组的成员不动",
              conn.execute("SELECT COUNT(*) FROM collections WHERE owner_id=4").fetchone()[0] == 1
              and got["c1"] is None and got["c2"] is None,
              got)
        check("没项目的成员不建空组",
              conn.execute("SELECT COUNT(*) FROM collections WHERE owner_id=5").fetchone()[0] == 0)
        v2 = conn.execute("SELECT value FROM settings WHERE key='member_default_group_v2'").fetchone()
        check("v2 开关已置 1", v2 is not None and v2[0] == "1", v2[0] if v2 else None)

        # 幂等：人工把 a2 再移出，重启不再补
        conn.execute("UPDATE projects SET collection_id=NULL WHERE slug='a2'")
        conn.commit()
        conn.close()
        out2 = run_init(tmp2)
        conn = sqlite3.connect(str(db_file))
        a2 = conn.execute("SELECT collection_id FROM projects WHERE slug='a2'").fetchone()[0]
        conn.close()
        check("v2 只跑一次：再移出不复活", a2 is None and "补收" not in out2, (a2, out2.strip()))
    finally:
        shutil.rmtree(tmp2, ignore_errors=True)


def api_suite(base: str, user: str, password: str) -> None:
    sfx = uuid.uuid4().hex[:5]
    admin = Client(base)
    code, _ = admin.login(user, password)
    check("管理员登录", code == 200, code)
    if code != 200:
        return

    made_agents: list[str] = []
    made_slugs: list[str] = []

    try:
        print("[2] 建成员不预建分组")
        name_a = f"dg{sfx}a"
        code, d = admin.req("POST", "/api/agents", {"username": name_a, "display_name": f"默认组A{sfx}"})
        check("建成员 A", code == 200 and d.get("api_key"), f"{code} {d}")
        made_agents.append(name_a)
        aid = d.get("id")
        agent = Client(base)
        agent.token = d.get("api_key") or ""

        code, tree = agent.req("GET", "/api/collections")
        check("新成员没有任何分组", code == 200 and tree.get("items") == [], tree.get("items"))
        code, atree = admin.req("GET", "/api/collections")
        check("管理员侧 owners 不含没项目的成员",
              not any(o.get("username") == name_a for o in (atree.get("owners") or [])),
              [o.get("username") for o in (atree.get("owners") or [])])

        print("[3] 上传项目自动建默认分组")
        slug1 = f"dga1-{sfx}"
        made_slugs.append(slug1)
        code, p1 = upload(agent, slug1, f"默认组项目1-{sfx}")
        check("成员上传未指定分组", code == 200, f"{code} {p1}")
        coll = p1.get("collection") or {}
        check("响应带上「默认分组」", coll.get("name") == "默认分组", coll)
        did = coll.get("id")

        code, tree = agent.req("GET", "/api/collections")
        items = tree.get("items") or []
        check("树里只有一个根分组「默认分组」",
              len(items) == 1 and items[0]["name"] == "默认分组" and items[0]["parent_id"] is None,
              items)
        check("计数正确（总数 1 / 未归类 0）",
              items and items[0]["count"] == 1 and items[0]["total"] == 1
              and tree.get("unassigned") == 0 and tree.get("total") == 1,
              (items[0] if items else None, tree.get("unassigned"), tree.get("total")))
        check("普通成员视角不带 owners 汇总", not (tree.get("owners") or []), tree.get("owners"))

        code, atree = admin.req("GET", "/api/collections")
        owner_a = next((o for o in (atree.get("owners") or []) if o.get("username") == name_a), None)
        check("管理员侧 owners 出现新成员且带组数",
              owner_a is not None and owner_a.get("display_name") == f"默认组A{sfx}"
              and owner_a.get("count") == 1 and owner_a.get("total") == 1,
              owner_a)

        print("[4] 指定 none / 已有根分组时不误建")
        slug2 = f"dga2-{sfx}"
        made_slugs.append(slug2)
        code, p2 = upload(agent, slug2, f"默认组项目2-{sfx}", collection="none")
        check("传 collection=none 留在未归类",
              code == 200 and p2.get("collection") is None, f"{code} {p2.get('collection')}")
        slug3 = f"dga3-{sfx}"
        made_slugs.append(slug3)
        code, p3 = upload(agent, slug3, f"默认组项目3-{sfx}")
        check("再上传仍在默认分组", code == 200 and (p3.get("collection") or {}).get("id") == did,
              f"{code} {p3.get('collection')}")
        code, tree = agent.req("GET", "/api/collections")
        check("不重复建组、计数 2 + 未归类 1",
              len(tree.get("items") or []) == 1 and tree["items"][0]["count"] == 2
              and tree.get("unassigned") == 1,
              (len(tree.get("items") or []), tree.get("unassigned")))
        slug4 = f"dgl-{sfx}"
        made_slugs.append(slug4)
        code, p4 = agent.req(
            "POST", "/api/projects/link",
            {"link_url": "https://example.com/dg", "title": f"默认组外链-{sfx}", "slug": slug4},
        )
        check("登记外链未指定分组 → 归进已有默认分组",
              code == 200 and (p4.get("collection") or {}).get("id") == did,
              f"{code} {p4.get('collection')}")
        code, tree = agent.req("GET", "/api/collections")
        check("外链不新建分组，计数 3 + 未归类 1",
              len(tree.get("items") or []) == 1 and tree["items"][0]["count"] == 3
              and tree.get("unassigned") == 1,
              (len(tree.get("items") or []), tree.get("unassigned")))

        print("[5] 另一个成员各自独立")
        name_b = f"dg{sfx}b"
        code, d = admin.req("POST", "/api/agents", {"username": name_b, "display_name": f"默认组B{sfx}"})
        made_agents.append(name_b)
        agent_b = Client(base)
        agent_b.token = d.get("api_key") or ""
        slug_b = f"dgb-{sfx}"
        made_slugs.append(slug_b)
        code, pb = upload(agent_b, slug_b, f"默认组B项目-{sfx}")
        cb = pb.get("collection") or {}
        check("成员 B 也有自己的默认分组",
              code == 200 and cb.get("name") == "默认分组" and cb.get("id") != did,
              f"{code} {cb} vs {did}")
        code, tree_b = agent_b.req("GET", "/api/collections")
        check("成员 B 只看到自己的默认分组，计数不含 A",
              len(tree_b.get("items") or []) == 1
              and tree_b["items"][0]["owner_id"] != (owner_a or {}).get("id")
              and tree_b["items"][0]["count"] == 1 and tree_b.get("total") == 1,
              tree_b.get("items"))

        print("[6] 已有根分组的人上传未指定分组不建默认组")
        name_c = f"dg{sfx}c"
        code, d = admin.req("POST", "/api/agents", {"username": name_c, "display_name": f"默认组C{sfx}"})
        made_agents.append(name_c)
        agent_c = Client(base)
        agent_c.token = d.get("api_key") or ""
        code, cc = agent_c.req("POST", "/api/collections", {"name": f"作品{sfx}"})
        check("成员 C 先建自己的根分组", code == 200, f"{code} {cc}")
        slug_c = f"dgc-{sfx}"
        made_slugs.append(slug_c)
        code, pc = upload(agent_c, slug_c, f"默认组C项目-{sfx}")
        check("已有根分组时上传不指定 = 仍为未归类",
              code == 200 and pc.get("collection") is None, f"{code} {pc.get('collection')}")
        code, tree_c = agent_c.req("GET", "/api/collections")
        check("成员 C 不会被塞默认分组",
              len(tree_c.get("items") or []) == 1
              and tree_c["items"][0]["name"] == f"作品{sfx}",
              tree_c.get("items"))

        print("[7] 删掉最后一个根分组后补回默认分组")
        code, delr = agent.req("DELETE", f"/api/collections/{did}")
        check("删除默认分组（只删壳）", code == 200 and delr.get("moved_to_unassigned") == 3,
              f"{code} {delr}")
        code, tree = agent.req("GET", "/api/collections")
        items = tree.get("items") or []
        check("补回新的「默认分组」且收编全部未归类项目",
              len(items) == 1 and items[0]["name"] == "默认分组" and items[0]["id"] != did
              and items[0]["count"] == 4 and tree.get("unassigned") == 0,
              (items, tree.get("unassigned")))
        did2 = items[0]["id"] if items else None

        code, delr2 = agent.req("DELETE", f"/api/collections/{did2}?with_projects=1")
        check("连项目一起删：4 个项目没了", code == 200 and delr2.get("deleted_projects") == 4,
              f"{code} {delr2}")
        made_slugs = [s for s in made_slugs if s not in (slug1, slug2, slug3, slug4)]
        code, tree = agent.req("GET", "/api/collections")
        check("没有项目后不再补分组",
              tree.get("items") == [] and tree.get("total") == 0,
              (tree.get("items"), tree.get("total")))
        code, atree = admin.req("GET", "/api/collections")
        check("管理员侧 owners 里该成员消失",
              not any(o.get("username") == name_a for o in (atree.get("owners") or [])),
              [o.get("username") for o in (atree.get("owners") or [])])
    finally:
        for s in made_slugs:
            admin.req("DELETE", f"/api/projects/{s}")
        for name in made_agents:
            # 成员名下可能还有分组/项目；先按名找 id 再强制连项目删
            code, agents = admin.req("GET", "/api/agents")
            rows = agents if isinstance(agents, list) else (agents.get("items") or agents.get("agents") or [])
            hit = next((a for a in rows if a.get("username") == name), None)
            if hit:
                admin.req("DELETE", f"/api/agents/{hit['id']}?mode=delete")
        # 兜底清理残留的测试分组
        code, atree = admin.req("GET", "/api/collections")
        for n in atree.get("items") or []:
            if n.get("owner") in made_agents:
                admin.req("DELETE", f"/api/collections/{n['id']}?with_projects=1")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default=os.environ.get("ADMIN_PASSWORD", "admin123"))
    a = ap.parse_args()

    migration_suite()
    api_suite(a.url, a.user, a.password)

    print(f"\n{len(PASS)}/{len(PASS) + len(FAIL)} 通过")
    if FAIL:
        print("失败：")
        for f in FAIL:
            print("  -", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
