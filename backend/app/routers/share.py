"""通用分享数据短 ID：前端把一段 JSON/文本存起来换一个 8 位 ID，分享链接只带 ID。

写入免登录，所以限得紧：项目要 active 且开了 share_enabled；单条 200KB；
单 IP 每分钟 10 次；单项目总量 50MB。管理接口只给项目所有者 / 管理员。
"""
import secrets
import string
import threading
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from ..db import db, log_event
from ..security import current_user, now_ms
from .auth import _client_ip

router = APIRouter(prefix="/api", tags=["share"])

MAX_ENTRY = 200 * 1024
MAX_PROJECT = 50 * 1024 * 1024
RATE_N, RATE_WIN = 10, 60.0
ID_ALPHABET = string.ascii_letters + string.digits
ID_LEN = 8

_hits: dict[str, list[float]] = {}
_rlock = threading.Lock()


def _rate_ok(ip: str) -> bool:
    now = time.time()
    with _rlock:
        q = [t for t in _hits.get(ip, []) if now - t < RATE_WIN]
        if len(q) >= RATE_N:
            _hits[ip] = q
            return False
        q.append(now)
        _hits[ip] = q
        if len(_hits) > 5000:  # 防内存膨胀：丢掉早已过窗的 IP
            for k in [k for k, v in _hits.items() if not v or now - v[-1] >= RATE_WIN]:
                _hits.pop(k, None)
        return True


def _project(conn, slug: str):
    return conn.execute(
        "SELECT id, slug, title, owner_id, status, share_enabled, share_ttl_days, "
        "share_hint, share_used_at FROM projects WHERE slug=?", (slug,)
    ).fetchone()


@router.post("/share/{slug}")
async def save_share(slug: str, request: Request):
    body = await request.body()
    if not body:
        raise HTTPException(400, "内容为空")
    if len(body) > MAX_ENTRY:
        raise HTTPException(413, f"单条最大 {MAX_ENTRY // 1024}KB")
    try:
        data = body.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(400, "只接受 UTF-8 文本")
    ip = _client_ip(request)
    with db() as conn:
        p = _project(conn, slug)
        if not p or p["status"] != "active" or not p["share_enabled"]:
            raise HTTPException(403, "该项目未开启分享存储")
        used = conn.execute(
            "SELECT ifnull(SUM(size),0) s FROM shares WHERE project_id=?", (p["id"],)
        ).fetchone()["s"]
        if used + len(body) > MAX_PROJECT:
            raise HTTPException(507, "该项目分享存储已满")
        if not _rate_ok(ip):
            raise HTTPException(429, "太频繁了，稍后再试")
        now = now_ms()
        ttl = p["share_ttl_days"] or 0
        exp = now + ttl * 86400_000 if ttl > 0 else None
        for _ in range(5):
            sid = "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LEN))
            try:
                conn.execute(
                    "INSERT INTO shares(id, project_id, data, size, ip, created_at, expires_at) "
                    "VALUES(?,?,?,?,?,?,?)", (sid, p["id"], data, len(body), ip, now, exp)
                )
                break
            except Exception:
                continue
        else:
            raise HTTPException(500, "ID 生成失败")
        # 真有人写进来过 —— 比「扫描命中」更硬的信号，控制台据此把入口展开
        conn.execute(
            "UPDATE projects SET share_hint=1, share_used_at=ifnull(share_used_at, ?) WHERE id=?",
            (now, p["id"]),
        )
    return {"id": sid, "expires_at": exp}


@router.get("/share/{slug}/{sid}")
def load_share(slug: str, sid: str):
    with db() as conn:
        r = conn.execute(
            "SELECT s.data, s.expires_at FROM shares s JOIN projects p ON p.id=s.project_id "
            "WHERE p.slug=? AND s.id=? AND p.status='active'", (slug, sid)
        ).fetchone()
        if not r or (r["expires_at"] and r["expires_at"] <= now_ms()):
            raise HTTPException(404, "分享不存在或已过期")
        conn.execute("UPDATE shares SET hits=hits+1 WHERE id=?", (sid,))
    return Response(
        r["data"], media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "public, max-age=3600", "X-Robots-Tag": "noindex"},
    )


# ---------- 管理（所有者 / 管理员） ----------

def _own(slug: str, user: dict):
    with db() as conn:
        p = _project(conn, slug)
    if not p:
        raise HTTPException(404, "项目不存在")
    if user["role"] != "admin" and p["owner_id"] != user["id"]:
        raise HTTPException(403, "无权操作该项目")
    return p


@router.get("/projects/{slug}/shares")
def list_shares(slug: str, limit: int = 100, offset: int = 0, user: dict = Depends(current_user)):
    p = _own(slug, user)
    limit = max(1, min(limit, 500))
    with db() as conn:
        rows = conn.execute(
            "SELECT id, size, ip, created_at, expires_at, hits FROM shares "
            "WHERE project_id=? ORDER BY created_at DESC LIMIT ? OFFSET ?", (p["id"], limit, offset)
        ).fetchall()
        st = share_stats(conn, p["id"])
    return {
        **st,
        "slug": slug,
        "share_enabled": bool(p["share_enabled"]),
        "ttl_days": p["share_ttl_days"],
        # 页面有没有在调 /api/share：没开但调了，就是「差一个开关」
        "share_hint": bool(p["share_hint"]),
        "share_used_at": p["share_used_at"] or 0,
        "items": [dict(r) for r in rows],
    }


@router.get("/projects/{slug}/shares/export")
def export_shares(slug: str, user: dict = Depends(current_user)):
    p = _own(slug, user)
    with db() as conn:
        rows = conn.execute(
            "SELECT id, data, size, created_at, expires_at, hits FROM shares WHERE project_id=? "
            "ORDER BY created_at", (p["id"],)
        ).fetchall()
    return JSONResponse(
        {"slug": slug, "exported_at": now_ms(), "items": [dict(r) for r in rows]},
        headers={"Content-Disposition": f'attachment; filename="{slug}-shares.json"'},
    )


@router.delete("/projects/{slug}/shares")
def purge_shares(slug: str, user: dict = Depends(current_user)):
    p = _own(slug, user)
    with db() as conn:
        n = conn.execute("DELETE FROM shares WHERE project_id=?", (p["id"],)).rowcount
    log_event("share_purge", user["id"], p["id"], f"{n} 条", slug=p["slug"], title=p["title"])
    return {"ok": True, "deleted": n}


@router.delete("/projects/{slug}/shares/{sid}")
def delete_share(slug: str, sid: str, user: dict = Depends(current_user)):
    p = _own(slug, user)
    with db() as conn:
        n = conn.execute("DELETE FROM shares WHERE project_id=? AND id=?", (p["id"], sid)).rowcount
    if not n:
        raise HTTPException(404, "分享不存在")
    return {"ok": True}


def share_stats(conn, project_id: int) -> dict:
    r = conn.execute(
        "SELECT COUNT(*) c, ifnull(SUM(size),0) s, ifnull(SUM(hits),0) h FROM shares WHERE project_id=?",
        (project_id,),
    ).fetchone()
    return {"count": r["c"], "bytes": r["s"], "hits": r["h"], "limit_bytes": MAX_PROJECT}
