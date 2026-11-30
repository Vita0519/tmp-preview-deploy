"""share-kv 后端自测：临时数据目录 + TestClient，不碰真实库。

用法: .venv/Scripts/python tests/check_share.py
"""
import os
import sys
import tempfile
from pathlib import Path

tmp = tempfile.mkdtemp(prefix="pv-share-")
os.environ["DATA_DIR"] = tmp
os.environ["ADMIN_PASSWORD"] = "test-pass-123"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from fastapi.testclient import TestClient  # noqa: E402

from app import cleanup  # noqa: E402
from app.db import db  # noqa: E402
from app.main import app  # noqa: E402
from app.routers import share  # noqa: E402

OK, BAD = [], []


def check(name, cond, extra=""):
    (OK if cond else BAD).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else f"  → {extra}"))


with TestClient(app) as c:
    with db() as conn:
        key = conn.execute("SELECT api_key FROM users WHERE role='admin'").fetchone()["api_key"]
        conn.execute(
            "INSERT INTO projects(slug,title,owner_id,kind,created_at,updated_at) "
            "VALUES('demo','Demo',1,'static',0,0)"
        )
    H = {"Authorization": f"Bearer {key}", "X-API-Key": key}

    r = c.post("/api/share/demo", content=b'{"a":1}')
    check("未开启 → 403", r.status_code == 403, r.status_code)

    r = c.patch("/api/projects/demo", json={"share_enabled": True, "share_ttl_days": 30}, headers=H)
    check("PATCH 开启分享", r.status_code == 200, r.text[:200])

    r = c.post("/api/share/demo", content='{"花":"玫瑰"}'.encode())
    check("写入 → 200", r.status_code == 200, r.text)
    sid = r.json().get("id", "")
    check("ID 8 位", len(sid) == 8, sid)

    r = c.get(f"/api/share/demo/{sid}")
    check("读取内容一致", r.status_code == 200 and r.text == '{"花":"玫瑰"}', r.text)
    check("带缓存头", "max-age" in r.headers.get("cache-control", ""))
    check("不存在 → 404", c.get("/api/share/demo/zzzzzzzz").status_code == 404)
    check("跨项目读不到", c.get(f"/api/share/nope/{sid}").status_code == 404)

    r = c.post("/api/share/demo", content=b"x" * (share.MAX_ENTRY + 1))
    check("超 200KB → 413", r.status_code == 413, r.status_code)

    codes = [c.post("/api/share/demo", content=b"1").status_code for _ in range(12)]
    check("限流 → 429", 429 in codes, codes)
    share._hits.clear()

    check("匿名管理 → 401/403", c.get("/api/projects/demo/shares").status_code in (401, 403))
    r = c.get("/api/projects/demo/shares", headers=H)
    check("列表", r.status_code == 200 and r.json()["count"] >= 1, r.text[:200])
    check("列表带开关与有效期", r.json().get("share_enabled") is True and r.json().get("ttl_days") == 30,
          r.text[:200])
    r = c.get("/api/projects/demo/shares/export", headers=H)
    check("导出", r.status_code == 200 and r.json()["items"][0]["data"], r.text[:200])
    r = c.get("/api/projects/demo", headers=H)
    check("详情带 shares 统计", r.json().get("shares", {}).get("count", 0) >= 1, r.text[:200])

    with db() as conn:
        conn.execute("UPDATE shares SET expires_at=1 WHERE id=?", (sid,))
    check("过期 → 404", c.get(f"/api/share/demo/{sid}").status_code == 404)
    check("sweep 清过期", cleanup.sweep_shares() >= 1)

    c.post("/api/share/demo", content=b"keep")
    r = c.delete("/api/projects/demo", headers=H)
    check("删项目", r.status_code == 200, r.text[:200])
    with db() as conn:
        n = conn.execute("SELECT COUNT(*) c FROM shares").fetchone()["c"]
    check("删项目连带删分享", n == 0, n)

print(f"\n通过 {len(OK)}，失败 {len(BAD)}")
sys.exit(1 if BAD else 0)
