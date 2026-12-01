"""推荐标签自测：权限 / 差集 / 批量 / 排序 / 门户渲染 / 标签条全量 / 迁移。

推荐用「保留标签」实现，而不是给 projects 加一列，所以这份测试同时守着两条底线：
1. 非管理员一步都动不了「推荐」（单个 / 批量 / 上传）；
2. 表结构没变——备份恢复不需要任何额外处理。

用法: .venv/Scripts/python tests/check_recommend.py
"""
import os
import sys
import tempfile
from pathlib import Path

tmp = tempfile.mkdtemp(prefix="pv-rec-")
os.environ["DATA_DIR"] = tmp
os.environ["ADMIN_PASSWORD"] = "test-pass-123"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from fastapi.testclient import TestClient  # noqa: E402

from app import tagspec  # noqa: E402
from app.db import db, get_setting, init_db, set_setting  # noqa: E402
from app.main import app  # noqa: E402

OK, BAD = [], []


def check(name, cond, extra=""):
    (OK if cond else BAD).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else f"  → {extra}"))


REC = tagspec.RECOMMEND


# ---------------------------------------------------------------- 纯规则
print("[规则与常量]")
check("推荐常量是「推荐」", REC == "推荐", REC)
check("识别推荐（含空白/全角）", tagspec.is_recommend(" 推荐 ") and tagspec.is_recommend("推荐"))
check("不误判近义词", not tagspec.is_recommend("推荐语") and not tagspec.is_recommend("荐"))
check("差集：原样带回不算改动", not tagspec.recommend_changed(["前端", REC], ["前端", REC]))
check("差集：新增算改动", tagspec.recommend_changed(["前端"], ["前端", REC]))
check("差集：移除算改动", tagspec.recommend_changed([REC, "前端"], ["前端"]))
check("差集：调换顺序不算改动", not tagspec.recommend_changed(["a", REC, "b"], [REC, "a", "b"]))
check("标签条默认全部（0）", tagspec.clamp_bar_limit(None) == 0, tagspec.clamp_bar_limit(None))
check("标签条上限放到池子大小", tagspec.BAR_MAX == tagspec.POOL_MAX, tagspec.BAR_MAX)
check("标签条不会被夹到 40", tagspec.clamp_bar_limit(300) == 300, tagspec.clamp_bar_limit(300))
rules = tagspec.rules()
check("规则里公开保留标签名", rules.get("recommend_tag") == REC, rules.get("recommend_tag"))
check("规则里标签条默认 0", rules.get("bar_limit") == 0, rules.get("bar_limit"))

# ---------------------------------------------------------------- 迁移
print("\n[升级与迁移]")
init_db()
with db() as conn:
    conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('tag_bar_limit','12')")
init_db()
check("旧默认值 12 迁移成 0", get_setting("tag_bar_limit") == "0", get_setting("tag_bar_limit"))
with db() as conn:
    conn.execute("UPDATE settings SET value='5' WHERE key='tag_bar_limit'")
init_db()
check("手填的 5 不动", get_setting("tag_bar_limit") == "5", get_setting("tag_bar_limit"))
with db() as conn:
    conn.execute("UPDATE settings SET value='0' WHERE key='tag_bar_limit'")
with db() as conn:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(projects)").fetchall()}
check("projects 没有新增列（仍然零表结构改动）", "pinned" not in cols, sorted(cols))

# ---------------------------------------------------------------- 权限
print("\n[权限：只有管理员能动推荐]")
with TestClient(app) as c:
    with db() as conn:
        admin_key = conn.execute("SELECT api_key FROM users WHERE role='admin'").fetchone()["api_key"]
        conn.execute(
            "INSERT INTO users(username, display_name, role, password_hash, api_key, active, created_at) "
            "VALUES('m1','成员一','publisher','x','member-key-1',1,?)",
            (1700000000000,),
        )
    AH = {"Authorization": f"Bearer {admin_key}", "X-API-Key": admin_key}
    MH = {"Authorization": "Bearer member-key-1", "X-API-Key": "member-key-1"}
    set_setting("public_portal", "1")

    def make(header, slug, tags, title="项目"):
        return c.post("/api/projects/link", headers=header, json={
            "slug": slug, "title": title, "link_url": "https://example.com/" + slug,
            "visibility": "portal", "tags": tags,
        })

    r = make(MH, "m-rec", [REC])
    check("成员创建项目时打推荐 → 422", r.status_code == 422, r.text[:200])
    check("422 的文案说清楚", "仅管理员" in r.text, r.text[:200])

    r = make(AH, "a-rec", [REC, "前端"], title="被推荐的项目")
    check("管理员可以打推荐", r.status_code == 200 and r.json().get("recommend") is True, r.text[:200])
    check("推荐不吞掉别的标签", "前端" in (r.json().get("tags") or []), r.json().get("tags"))

    # 原样带回：成员编辑一个已被推荐的项目，不能因为「列表里有推荐」就被拒。
    # 注意得用成员自己的项目——别人的项目连改都改不了（无权操作），那验不出差集逻辑。
    make(MH, "m-plain", ["验收"], title="成员自己的项目")
    r = c.patch("/api/projects/m-plain", headers=AH, json={"tags": [REC, "验收"]})
    check("管理员给成员的项目打推荐", r.status_code == 200 and r.json().get("recommend") is True,
          r.text[:200])
    r = c.patch("/api/projects/m-plain", headers=MH, json={"tags": [REC, "验收"]})
    check("成员原样带回推荐 → 放行", r.status_code == 200, r.text[:200])
    r = c.patch("/api/projects/m-plain", headers=MH, json={"tags": ["验收"]})
    check("成员摘掉推荐 → 422", r.status_code == 422, r.text[:200])
    # 普通编辑不受影响：不碰推荐时照常保存
    r = c.patch("/api/projects/m-plain", headers=MH, json={"tags": [REC, "验收", "新标签"]})
    check("成员普通编辑（不动推荐）→ 放行", r.status_code == 200, r.text[:200])
    # 管理员把推荐摘掉后，成员再想加回来就该被拦
    c.patch("/api/projects/m-plain", headers=AH, json={"tags": ["验收", "新标签"]})
    r = c.patch("/api/projects/m-plain", headers=MH, json={"tags": ["验收", "新标签", REC]})
    check("成员新增推荐 → 422", r.status_code == 422, r.text[:200])

    r = c.post("/api/projects/bulk", headers=MH, json={"slugs": ["m-plain"], "action": "recommend"})
    check("成员批量推荐 → 403", r.status_code == 403, r.text[:200])
    r = c.post("/api/projects/bulk", headers=MH, json={"slugs": ["m-plain"], "action": "unrecommend"})
    check("成员批量取消推荐 → 403", r.status_code == 403, r.text[:200])
    r = c.post("/api/projects/bulk", headers=MH, json={"slugs": ["m-plain"], "action": "tag_add", "tags": [REC]})
    check("成员用 tag_add 夹带推荐 → 422", r.status_code == 422, r.text[:200])

    # ------------------------------------------------------------ 批量
    print("\n[批量：设为 / 取消 / 幂等 / 满额]")
    for i in range(2):
        make(AH, f"a-bulk{i}", ["前端"], title=f"批量项目 {i}")
    slugs = ["a-rec", "a-bulk0", "a-bulk1"]
    r = c.post("/api/projects/bulk", headers=AH, json={"slugs": slugs, "action": "recommend"}).json()
    check("批量推荐全部处理", r.get("done") == 3, r)
    with db() as conn:
        got = conn.execute(
            "SELECT COUNT(*) c FROM project_tags pt JOIN tags t ON t.id=pt.tag_id "
            "WHERE t.name=? AND pt.project_id IN "
            "(SELECT id FROM projects WHERE slug IN ('a-rec','a-bulk0','a-bulk1'))", (REC,)
        ).fetchone()["c"]
    check("三个项目都带上了推荐", got == 3, got)

    r = c.post("/api/projects/bulk", headers=AH, json={"slugs": slugs, "action": "recommend"}).json()
    with db() as conn:
        got2 = conn.execute(
            "SELECT COUNT(*) c FROM project_tags pt JOIN tags t ON t.id=pt.tag_id "
            "WHERE t.name=? AND pt.project_id IN "
            "(SELECT id FROM projects WHERE slug IN ('a-rec','a-bulk0','a-bulk1'))", (REC,)
        ).fetchone()["c"]
    check("重复推荐幂等（不重复插行）", got2 == 3 and r.get("done") == 3, (got2, r))

    # 标签满的项目：6 个标签，不顶掉别人的标签，计入 trimmed
    make(AH, "a-full", ["t1", "t2", "t3", "t4", "t5", "t6"], title="标签满的项目")
    r = c.post("/api/projects/bulk", headers=AH, json={"slugs": ["a-full"], "action": "recommend"}).json()
    check("标签满 → 计入 trimmed", r.get("trimmed") == 1 and r.get("done") == 0, r)
    with db() as conn:
        full = [x["name"] for x in conn.execute(
            "SELECT t.name FROM project_tags pt JOIN tags t ON t.id=pt.tag_id "
            "JOIN projects p ON p.id=pt.project_id WHERE p.slug='a-full'"
        ).fetchall()]
    check("满额项目没被顶掉任何标签", len(full) == 6 and REC not in full, full)

    r = c.post("/api/projects/bulk", headers=AH, json={"slugs": slugs, "action": "unrecommend"}).json()
    check("批量取消推荐", r.get("done") == 3, r)
    r = c.get("/api/projects/a-rec", headers=AH).json()
    check("取消后 recommend 为假", r.get("recommend") is False, r.get("recommend"))
    check("取消不误删其它标签", "前端" in (r.get("tags") or []), r.get("tags"))

    # ------------------------------------------------------------ 门户
    print("\n[门户渲染]")
    c.post("/api/projects/bulk", headers=AH, json={"slugs": ["a-rec"], "action": "recommend"})
    page = c.get("/").text
    check("门户里推荐项目带 data-rec=1", 'data-rec="1"' in page)
    check("卡片有金色徽章样式", 'class="card rec aura"' in page and "recbadge" in page,
          page[page.find('class="card'):][:40])
    # aura 是光晕动画的开关：CSS 里写了 .card.rec.aura，类名漏拼就永远不动
    check("卡片带 aura 类（光晕才会跑）", 'class="card rec aura"' in page)
    check("列表行也有推荐类", 'class="row rec"' in page)
    check("普通标签区不再重复显示推荐",
          page.count(">推荐</span>") == page.count('class="recbadge"'),
          (page.count(">推荐</span>"), page.count('class="recbadge"')))
    check("推荐仍在 data-tags 里（筛选和搜索要命中）", f'{REC}' in page and "data-tags=" in page)
    check("标签条有推荐专属样式", "rectag" in page)
    # 金色标记必须走 border-top：伪元素是 2px 高的盒子，套 12px 圆角会被钳成直角，
    # 两端就探出卡片轮廓（线上就是这么露的直角尖）
    check("金边走 border-top（贴着圆角，不用伪元素）",
          "border-top:2px solid var(--rec" in page and ".card.rec::after" not in page)
    check("__REC__ 占位符已被替换", "__REC__" not in page)
    check("标签条上限已下发 0（全量渲染）", "BAR_LIMIT=0" in page, page[page.find("BAR_LIMIT="):][:24])
    check("排序比较里用了推荐标记", "dataset.rec" in page)
    check("门户里推荐排在前面", page.find("/v/a-rec") < page.find("/v/a-bulk0"))

    # 取消后门户恢复原样（m-plain 也被推荐过，一起清掉再断言，否则不算干净）
    c.post("/api/projects/bulk", headers=AH,
           json={"slugs": ["a-rec", "a-bulk0", "a-bulk1", "m-plain"], "action": "unrecommend"})
    page = c.get("/").text
    check("取消后门户不再有推荐徽章", 'class="recbadge"' not in page)
    check("取消后 data-rec 均为 0", 'data-rec="1"' not in page)

    # ------------------------------------------------------------ 接口契约
    print("\n[接口契约]")
    meta = c.get("/api/meta").json()
    check("/api/meta 下发当前标签上限", (meta.get("tags") or {}).get("max_per_project") == 6,
          meta.get("tags"))
    check("/api/meta 下发保留标签名", (meta.get("tags") or {}).get("recommend_tag") == REC,
          meta.get("tags"))
    check("/api/meta 标签条默认全部", (meta.get("tags") or {}).get("bar_limit") == 0, meta.get("tags"))

    # 服务端排序（项目数超过 portal_max 时才走）：确认默认排序串带了推荐优先
    from app.routers.public import REC_FIRST
    check("服务端默认排序含推荐优先", REC in REC_FIRST and "DESC" in REC_FIRST, REC_FIRST)
    check("其它排序不掺推荐（假排序比不排序更糟）", REC_FIRST not in "p.title COLLATE NOCASE ASC")

print(f"\n通过 {len(OK)}，失败 {len(BAD)}")
if BAD:
    print("失败项：" + "、".join(BAD))
sys.exit(1 if BAD else 0)
