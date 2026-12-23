"""项目相关 API：列表（筛选/排序/分面）、上传、改属性、删除、批量操作、打包下载。"""
import json
import os
import re
import sqlite3
import time
import zipfile
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .. import collections as colls, config, defaults, namerule, sharehint, storage, tagspec, views
from ..db import db, get_setting, log_event, set_tags, tag_cap, tx
from ..security import current_user, now_ms, publisher_user
from ..serializers import PROJECT_SELECT, project_dict

# viewer 只能浏览门户，整个项目模块都进不来
router = APIRouter(
    prefix="/api", tags=["projects"], dependencies=[Depends(publisher_user)]
)

SORT_FIELDS = {
    "views": "p.views",
    "created_at": "p.created_at",
    "updated_at": "p.updated_at",
    "expires_at": "p.expires_at",
    "title": "p.title",
    "size_bytes": "p.size_bytes",
    "downloads": "p.downloads",
    "last_viewed_at": "p.last_viewed_at",
}

KINDS = {"static", "zip", "link"}
VISIBILITY = {"portal", "link", "private"}
EXPIRE_ACTIONS = {"block", "delete"}

# 项目介绍：门户卡片是 -webkit-line-clamp:2，列表视图单行省略，
# 超过这个长度就只剩省略号，所以入口统一截断，别让 Markdown 小作文白写
DESC_MAX = 80


def _clamp_desc(raw) -> str:
    return str(raw or "").strip()[:DESC_MAX]


def origin_of(request: Request) -> str:
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}".rstrip("/")


def default_expire_action() -> str:
    v = get_setting("default_expire_action") or "block"
    return v if v in EXPIRE_ACTIONS else "block"


def title_conflict(conn, owner_id: int, title: str, exclude_id: int | None = None):
    """同一成员名下不允许重名（忽略大小写与首尾空格）。

    返回冲突的那一行（不存在则 None）。历史上已经重名的老数据不追改，
    只在「新建 / 改名」时拦截——否则一次升级就会让老项目动弹不得。
    """
    key = (title or "").strip()
    if not key or not owner_id:
        return None
    sql = (
        "SELECT id, slug, title FROM projects "
        "WHERE owner_id=? AND lower(trim(title))=lower(?)"
    )
    args: list = [owner_id, key]
    if exclude_id:
        sql += " AND id<>?"
        args.append(exclude_id)
    return conn.execute(sql + " LIMIT 1", args).fetchone()


def _raise_title_conflict(dup, title: str) -> None:
    raise HTTPException(
        status_code=409,
        detail=(
            f"项目名「{title.strip()}」已被你的其它项目占用（{dup['slug']}）。"
            f"换个名字，或者直接用那个 slug 覆盖更新。"
        ),
    )


def _scope_clause(user: dict) -> tuple[str, list]:
    if user["role"] == "admin":
        return "1=1", []
    return "p.owner_id = ?", [user["id"]]


def _filter_sql(
    conn,
    user: dict,
    *,
    now: int,
    q: str = "",
    agent: str = "",
    tag: list[str] | None = None,
    kind: str = "",
    status: str = "online",
    visibility: str = "",
    collection: str = "",
    expiring_hours: float = 0,
) -> tuple[str, list]:
    """列表页和「打包下载」共用同一套筛选。

    共用的理由：工具条上的「下载全部」必须等于眼前看到的这一屏结果，
    两边各写一遍迟早会漂——某一边加了筛选条件，另一边还在按旧口径打包。
    """
    scope_sql, scope_args = _scope_clause(user)
    where = [scope_sql]
    args: list = list(scope_args)

    if q.strip():
        like = "%" + q.strip().replace("%", "").replace("_", "") + "%"
        where.append("(p.title LIKE ? OR p.description LIKE ? OR p.slug LIKE ?)")
        args += [like, like, like]

    if agent and user["role"] == "admin":
        where.append("u.username = ?")
        args.append(agent)

    if kind and kind in KINDS:
        where.append("p.kind = ?")
        args.append(kind)

    if visibility and visibility in VISIBILITY:
        where.append("p.visibility = ?")
        args.append(visibility)

    # 分组：空 = 全部；none = 未归类；数字 = 这个分组（含子分组）
    if collection:
        if collection in ("none", "0", "unassigned"):
            where.append("p.collection_id IS NULL")
        else:
            try:
                cid = int(collection)
            except ValueError:
                # 以前这里会静默当成「全部」，看着像筛选生效了其实没筛，很容易被骗
                raise HTTPException(status_code=400, detail="collection 参数不合法，要 id 或 none") from None
            ids = colls.subtree_ids(conn, cid)
            marks = ",".join("?" * len(ids))
            where.append(f"p.collection_id IN ({marks})")
            args += ids

    # 过一遍归一化：库里存的是 3d，前端/CLI 传 3D 也要能命中
    tag_names = [tagspec.normalize_name(t) for t in (tag or []) if not t.startswith("kind:")]
    tag_names = [t for t in tag_names if t]
    if tag_names:
        marks = ",".join("?" * len(tag_names))
        where.append(
            f"EXISTS (SELECT 1 FROM project_tags pt JOIN tags t ON t.id=pt.tag_id "
            f"WHERE pt.project_id=p.id AND t.name IN ({marks}))"
        )
        args += tag_names

    expired_expr = "(p.status='expired' OR (p.expires_at IS NOT NULL AND p.expires_at<=?))"
    if status == "online":
        where.append("p.status='active' AND (p.expires_at IS NULL OR p.expires_at>?)")
        args.append(now)
    elif status == "expired":
        where.append(expired_expr)
        args.append(now)
    elif status == "permanent":
        where.append("p.status='active' AND p.expires_at IS NULL")
    elif status == "deleted":
        where.append("p.status='deleted'")
    else:
        where.append("p.status<>'deleted'")

    if expiring_hours and expiring_hours > 0:
        where.append("p.expires_at IS NOT NULL AND p.expires_at <= ? AND p.expires_at > ?")
        args += [now + int(expiring_hours * 3600_000), now]

    return " AND ".join(where), args


def _parse_tags(raw, user: dict | None = None, old_tags=None) -> list[str]:
    """标签一律过 tagspec：归一化 + 字符/长度/数量校验，不合规抛 TagError（→422）。

    「推荐」是保留标签，只有管理员能加能摘。这里用**差集**判断：
    抽屉保存时提交的是全量标签，成员编辑一个管理员已经推荐过的项目会把「推荐」
    原样带回 —— 那不是改动，不能拦，否则他连改标题都保存不了。
    """
    tags = tagspec.clean(raw, max_tags=tag_cap())
    if user is not None and user.get("role") != "admin" and tagspec.recommend_changed(old_tags, tags):
        raise tagspec.TagError(f"「{tagspec.RECOMMEND}」标签仅管理员可设置，请去掉后再保存")
    return tags


def _current_tags(project_id: int) -> list[str]:
    """读项目现有标签，用来和提交的全量列表做差集。"""
    with db() as conn:
        return [
            r["name"]
            for r in conn.execute(
                "SELECT t.name FROM project_tags pt JOIN tags t ON t.id=pt.tag_id "
                "WHERE pt.project_id=? ORDER BY t.name",
                (project_id,),
            ).fetchall()
        ]


def _hours_to_expiry(hours) -> int | None:
    try:
        h = float(hours)
    except (TypeError, ValueError):
        return None
    if h <= 0:
        return None
    return now_ms() + int(h * 3600_000)


def can_edit(user: dict, row) -> bool:
    return user["role"] == "admin" or row["owner_id"] == user["id"]


def fetch_project(slug: str, user: dict):
    with db() as conn:
        row = conn.execute(PROJECT_SELECT + " WHERE p.slug = ?", (slug,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="项目不存在")
    if not can_edit(user, row):
        raise HTTPException(status_code=403, detail="无权操作该项目")
    return row


@router.get("/projects")
def list_projects(
    request: Request,
    q: str = "",
    agent: str = "",
    # list 类型不加 Query() 会被 FastAPI 当成 body 参数：GET 请求没有 body，
    # 于是 ?tag=xxx 被静默丢掉，标签筛选看上去点了没反应
    tag: list[str] | None = Query(None),
    kind: str = "",
    status: str = "online",
    visibility: str = "",
    collection: str = "",
    expiring_hours: float = 0,
    sort: str = "updated_at",
    order: str = "desc",
    limit: int = 50,
    offset: int = 0,
    user: dict = Depends(current_user),
):
    now = now_ms()
    scope_sql, scope_args = _scope_clause(user)
    col = SORT_FIELDS.get(sort, SORT_FIELDS["updated_at"])
    direction = "ASC" if str(order).lower() == "asc" else "DESC"
    limit = max(1, min(int(limit or 50), 500))
    offset = max(0, int(offset or 0))

    with db() as conn:
        where_sql, args = _filter_sql(
            conn, user, now=now, q=q, agent=agent, tag=tag, kind=kind, status=status,
            visibility=visibility, collection=collection, expiring_hours=expiring_hours,
        )
        total = conn.execute(
            f"SELECT COUNT(*) c FROM projects p LEFT JOIN users u ON u.id=p.owner_id WHERE {where_sql}",
            args,
        ).fetchone()["c"]
        rows = conn.execute(
            f"{PROJECT_SELECT} WHERE {where_sql} ORDER BY {col} {direction}, p.id {direction} "
            f"LIMIT ? OFFSET ?",
            args + [limit, offset],
        ).fetchall()
        items = []
        for r in rows:
            tags = [x["name"] for x in conn.execute(
                "SELECT t.name FROM project_tags pt JOIN tags t ON t.id=pt.tag_id "
                "WHERE pt.project_id=? ORDER BY t.name", (r["id"],)
            ).fetchall()]
            items.append(project_dict(r, origin_of(request), tags))
        facets = _facets(conn, scope_sql, scope_args, now)
        stats = _stats(conn, scope_sql, scope_args, now)

    return JSONResponse({
        "items": items,
        "total": total,
        "server_now": now,
        "stats": stats,
        "facets": facets,
    })


def _facets(conn, scope_sql: str, scope_args: list, now: int) -> dict:
    agents = [
        {"username": r["username"], "display_name": r["display_name"] or r["username"], "count": r["c"]}
        for r in conn.execute(
            f"SELECT u.username, u.display_name, COUNT(*) c FROM projects p "
            f"JOIN users u ON u.id=p.owner_id WHERE {scope_sql} AND p.status<>'deleted' "
            f"GROUP BY u.id ORDER BY c DESC",
            scope_args,
        ).fetchall()
    ]
    tags = [
        {"name": r["name"], "count": r["c"]}
        for r in conn.execute(
            f"SELECT t.name, COUNT(*) c FROM project_tags pt "
            f"JOIN tags t ON t.id=pt.tag_id JOIN projects p ON p.id=pt.project_id "
            f"WHERE {scope_sql} AND p.status<>'deleted' GROUP BY t.id ORDER BY c DESC, t.name LIMIT 60",
            scope_args,
        ).fetchall()
    ]
    kinds = {
        r["kind"]: r["c"]
        for r in conn.execute(
            f"SELECT p.kind, COUNT(*) c FROM projects p WHERE {scope_sql} AND p.status<>'deleted' "
            f"GROUP BY p.kind",
            scope_args,
        ).fetchall()
    }
    return {"agents": agents, "tags": tags, "kinds": kinds}


def _stats(conn, scope_sql: str, scope_args: list, now: int) -> dict:
    row = conn.execute(
        f"SELECT COUNT(*) total, "
        f"SUM(CASE WHEN p.status='active' AND (p.expires_at IS NULL OR p.expires_at>?) THEN 1 ELSE 0 END) online, "
        f"SUM(CASE WHEN p.status='active' AND p.expires_at IS NOT NULL AND p.expires_at>? "
        f"         AND p.expires_at<=? THEN 1 ELSE 0 END) expiring, "
        f"SUM(p.views) views, SUM(p.downloads) downloads, SUM(p.size_bytes) size "
        f"FROM projects p WHERE {scope_sql} AND p.status<>'deleted'",
        [now, now, now + 86400_000] + scope_args,
    ).fetchone()
    today_views = conn.execute(
        f"SELECT COALESCE(SUM(d.count),0) c FROM daily_views d JOIN projects p ON p.id=d.project_id "
        f"WHERE d.day=? AND {scope_sql}",
        [views.today()] + scope_args,
    ).fetchone()["c"]
    return {
        "total": row["total"] or 0,
        "online": row["online"] or 0,
        "expiring_24h": row["expiring"] or 0,
        "views": row["views"] or 0,
        "views_today": today_views or 0,
        "downloads": row["downloads"] or 0,
        "size_bytes": row["size"] or 0,
    }


@router.get("/stats/trend")
def stats_trend(days: int = 14, user: dict = Depends(current_user)):
    scope_sql, scope_args = _scope_clause(user)
    days = max(3, min(days, 60))
    with db() as conn:
        rows = conn.execute(
            f"SELECT d.day, SUM(d.count) c FROM daily_views d JOIN projects p ON p.id=d.project_id "
            f"WHERE {scope_sql} GROUP BY d.day ORDER BY d.day DESC LIMIT ?",
            scope_args + [days],
        ).fetchall()
    data = [{"day": r["day"], "count": r["c"]} for r in rows][::-1]
    return {"items": data}


class _Sink:
    """只进不退的写端：zipfile 发现不能 seek 就会改用 data descriptor，边压边吐。"""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.pos = 0

    def write(self, b) -> int:
        self.buf += b
        self.pos += len(b)
        return len(b)

    def tell(self) -> int:
        return self.pos

    def flush(self) -> None:
        pass

    def pop(self) -> bytes:
        out = bytes(self.buf)
        self.buf.clear()
        return out


def _add_to_zip(z: zipfile.ZipFile, p: Path, arc: str, *, stored: bool = False) -> None:
    zi = zipfile.ZipInfo.from_file(str(p), arc)
    zi.compress_type = zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
    with open(p, "rb") as f, z.open(zi, "w") as w:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            w.write(b)


def _iter_pack(rows, origin: str, stamp: str):
    """边压边吐。每个项目一个文件夹，根上带 manifest.json 与 README.txt。

    外链项目没有文件，不进包，但会在 manifest 的 links 里留一条（别让「下载全部」
    看起来像丢了几个项目）。
    """
    files = [r for r in rows if r["kind"] != "link"]
    links = [r for r in rows if r["kind"] == "link"]
    total = sum(int(r["size_bytes"] or 0) for r in files)
    meta = {
        "tool": "tmp-preview",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "site": origin,
        "layout": "dir",
        "count": len(files),
        "total_bytes": total,
        "projects": [
            {
                "slug": r["slug"],
                "title": r["title"],
                "owner": r["owner_username"] or "",
                "kind": r["kind"],
                "visibility": r["visibility"],
                "expires_at": r["expires_at"],
                "file_count": r["file_count"],
                "size_bytes": r["size_bytes"],
                "allow_download": bool(r["allow_download"]),
                "url": f"{origin}/v/{r['slug']}",
            }
            for r in files
        ],
        "links": [
            {"slug": r["slug"], "title": r["title"], "url": r["link_url"] or ""}
            for r in links
        ],
    }
    readme = (
        "tmp-preview 项目打包\r\n"
        f"生成时间：{meta['generated_at']}\r\n"
        f"站点：{origin}\r\n"
        f"项目数：{len(files)}\r\n"
        "\r\n"
        "结构：<账号>/<slug>/ 原样导出，静态站解压即用。\r\n"
        "manifest.json 里是标题、归属、可见性、到期时间与文件清单。\r\n"
        "外链项目没有文件，只记在 manifest 的 links 里。\r\n"
    )

    sink = _Sink()
    # 不用 with：ZipFile 的中央目录是在 __exit__ 里才写的，而这里要边写边吐，
    # 一进 with 就只能等到退出那一刻才拿到尾巴，前面 yield 出去的都不算完整包。
    z = zipfile.ZipFile(sink, "w", zipfile.ZIP_DEFLATED, compresslevel=6)
    z.writestr("manifest.json", json.dumps(meta, ensure_ascii=False, indent=2))
    z.writestr("README.txt", readme)
    yield sink.pop()

    for r in files:
        owner = storage.slugify(r["owner_username"] or "") or "unknown"
        slug = r["slug"]
        if r["kind"] == "zip":
            # 压缩包项目本身就是一份 zip，原样放进去，别再压一遍
            path = storage.zip_path(slug)
            if path.exists():
                _add_to_zip(z, path, f"{owner}/{slug}/{path.name}", stored=True)
                yield sink.pop()
            continue
        base = storage.project_dir(slug)
        if not base.is_dir():
            continue
        for f in sorted(base.rglob("*")):
            if not f.is_file():
                continue
            rel = f.relative_to(base).as_posix()
            _add_to_zip(z, f, f"{owner}/{slug}/{rel}")
            yield sink.pop()

    z.close()  # 收尾：写中央目录，最后这一块吐完 zip 才算完整
    tail = sink.pop()
    if tail:
        yield tail


@router.get("/projects/download.zip")
def download_pack(
    request: Request,
    slugs: str = "",
    scope: str = "",
    q: str = "",
    agent: str = "",
    tag: list[str] | None = Query(None),
    kind: str = "",
    status: str = "online",
    visibility: str = "",
    collection: str = "",
    expiring_hours: float = 0,
    user: dict = Depends(current_user),
):
    """把项目打成一个 zip 带走。

    和公开的 `/download/<slug>` 是两条不同的通道：
      - 这条要登录，按「能编辑就能拿走」判权限（管理员可跨成员）；
      - 不看项目级 allow_download —— 管理员做备份时不该被访客下载开关挡住，
        成员导出自己的项目同理；
      - 不写 projects.downloads（那是访客指标），只记一条操作日志；
      - 服务端边压边发，不在站内留临时包。
    """
    wanted = [s.strip() for s in slugs.split(",") if s.strip()]
    if len(wanted) > 200:
        raise HTTPException(status_code=400, detail="一次最多打包 200 个项目")
    if not wanted and scope != "all":
        raise HTTPException(status_code=400, detail="要么给 slugs，要么 scope=all")

    now = now_ms()
    with db() as conn:
        if wanted:
            marks = ",".join("?" * len(wanted))
            rows = conn.execute(
                "SELECT p.*, u.username AS owner_username FROM projects p "
                f"LEFT JOIN users u ON u.id=p.owner_id WHERE p.slug IN ({marks})",
                wanted,
            ).fetchall()
        else:
            where_sql, args = _filter_sql(
                conn, user, now=now, q=q, agent=agent, tag=tag, kind=kind,
                status=status, visibility=visibility, collection=collection,
                expiring_hours=expiring_hours,
            )
            rows = conn.execute(
                "SELECT p.*, u.username AS owner_username FROM projects p "
                f"LEFT JOIN users u ON u.id=p.owner_id WHERE {where_sql} ORDER BY p.id",
                args,
            ).fetchall()

    # 传了别人的 slug 就静默跳过，不整包报错（批量里混一个没权限的，其余照下）
    rows = [r for r in rows if can_edit(user, r)]
    if not rows:
        raise HTTPException(status_code=404, detail="没有可打包的项目")

    stamp = time.strftime("%Y%m%d-%H%M%S")
    log_event("export", user["id"], None,
              f"{len(rows)} 个项目，{sum(int(r['size_bytes'] or 0) for r in rows)} B")
    return StreamingResponse(
        _iter_pack(rows, origin_of(request), stamp),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="projpack-{stamp}.zip"',
            "Cache-Control": "no-store",
            "X-Robots-Tag": "noindex, nofollow",
        },
    )


@router.get("/projects/{slug}")
def get_project(slug: str, request: Request, user: dict = Depends(current_user)):
    row = fetch_project(slug, user)
    with db() as conn:
        tags = [x["name"] for x in conn.execute(
            "SELECT t.name FROM project_tags pt JOIN tags t ON t.id=pt.tag_id "
            "WHERE pt.project_id=? ORDER BY t.name", (row["id"],)
        ).fetchall()]
        daily = [
            {"day": r["day"], "count": r["c"]}
            for r in conn.execute(
                "SELECT day, count c FROM daily_views WHERE project_id=? ORDER BY day DESC LIMIT 14",
                (row["id"],),
            ).fetchall()
        ][::-1]
        events = [
            {"at": r["at"], "action": r["action"], "detail": r["detail"]}
            for r in conn.execute(
                "SELECT at, action, detail FROM events WHERE project_id=? ORDER BY at DESC LIMIT 20",
                (row["id"],),
            ).fetchall()
        ]
        counts = conn.execute(
            "SELECT COUNT(*) c FROM tags"
        ).fetchone()
        from .share import share_stats
        shares = share_stats(conn, row["id"])
    item = project_dict(row, origin_of(request), tags)
    item["files"] = storage.file_list(slug)
    item["daily_views"] = daily
    item["events"] = events
    item["tag_count"] = counts["c"]
    item["shares"] = shares
    return item


@router.post("/projects")
async def upload_project(request: Request, user: dict = Depends(current_user)):
    form = await request.form()
    slug_in = str(form.get("slug") or "").strip()
    title = str(form.get("title") or "").strip()
    description = _clamp_desc(form.get("description"))
    hours_raw = form.get("hours")
    forever = str(form.get("forever") or "").lower() in ("1", "true", "yes", "on")
    expire_action = str(form.get("expire_action") or "")
    if expire_action not in EXPIRE_ACTIONS:
        expire_action = default_expire_action()
    # 下载开关默认关：静态站默认只做预览，真要让人把文件带走再显式打开。
    # zip 包项目例外（见下面 kind == "zip" 那段），它没有预览，不开放下载等于废项目。
    allow_download = str(form.get("allow_download") or "0").lower() in ("1", "true", "yes", "on")
    visibility = str(form.get("visibility") or "link")
    if visibility not in VISIBILITY:
        visibility = "link"
    tags = _parse_tags(form.get("tags"), user)
    owner_username = str(form.get("owner") or "").strip()
    collection_in = str(form.get("collection") or "").strip()

    files = [f for f in form.getlist("files") if getattr(f, "filename", "")]
    zip_up = form.get("zip")
    zip_up = zip_up if getattr(zip_up, "filename", "") else None
    if not files and not zip_up:
        raise HTTPException(status_code=400, detail="没有收到文件")

    slug = storage.slugify(slug_in or title or (files[0].filename if files else "project"))
    # 名字太长就截一下：上传这条路不拦人，返回体里给的是真实落库的名字
    title = namerule.clamp(title or slug)

    with db() as conn:
        existing = conn.execute("SELECT * FROM projects WHERE slug=?", (slug,)).fetchone()
        owner_id = user["id"]
        if user["role"] == "admin" and owner_username:
            urow = conn.execute("SELECT id FROM users WHERE username=?", (owner_username,)).fetchone()
            if not urow:
                raise HTTPException(status_code=400, detail=f"成员 {owner_username} 不存在")
            owner_id = urow["id"]
        if existing and not can_edit(user, existing):
            raise HTTPException(status_code=409, detail="该 slug 已被其他成员占用")

    # 已有项目：保留归属者
    if existing:
        owner_id = existing["owner_id"] or owner_id

    # 分组：没传就沿用原来的；"none" 表示移出分组
    collection_id = None
    if collection_in and collection_in not in ("none", "0", "unassigned"):
        try:
            collection_id = int(collection_in)
        except ValueError:
            raise HTTPException(status_code=400, detail="collection 参数不合法") from None
        with db() as conn:
            crow = colls.get(conn, collection_id, user)
        if crow["owner_id"] != owner_id:
            raise HTTPException(status_code=409, detail="该分组属于其他成员")

    # 同一成员名下不允许重名；覆盖更新自己这个 slug 时不算冲突
    with db() as conn:
        dup = title_conflict(conn, owner_id, title, existing["id"] if existing else None)
    if dup:
        _raise_title_conflict(dup, title)

    # 只写暂存区并卡大小：超限 / 入口不合规都当场拒，现网旧版一个字节不动。
    # 以前的顺序是先替换进正式目录、再比大小，超限时旧版本已经被删掉，413 分支又按 slug
    # 删一次现网目录 —— 旧版和新本一起没。
    kind = "static" if files else "zip"
    limit_bytes = config.MAX_UPLOAD_MB * 1024 * 1024
    staged = storage.Staged(slug)
    zip_name = None
    try:
        if files:
            await staged.add_files(files, limit_bytes)
        if zip_up:
            zip_name, _zsize = await staged.add_zip(zip_up, limit_bytes)
    except storage.UploadTooLarge:
        staged.rollback()
        raise HTTPException(status_code=413, detail=f"超过单项目上限 {config.MAX_UPLOAD_MB}MB")
    except storage.EntryConflict as exc:
        staged.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception:
        staged.rollback()
        raise
    file_count, total, entry = staged.file_count, staged.total, staged.entry

    t = now_ms()
    if existing:
        if hours_raw not in (None, ""):
            expires_at = None if forever else _hours_to_expiry(hours_raw)
        elif forever:
            expires_at = None
        else:
            expires_at = existing["expires_at"]
    else:
        if forever:
            expires_at = None
        elif hours_raw not in (None, ""):
            expires_at = _hours_to_expiry(hours_raw)
        else:
            expires_at = defaults.expiry_for(visibility, t)

    if kind == "zip" and zip_up:
        allow_download = True

    def _overwrite(conn, pid: int) -> None:
        conn.execute(
            "UPDATE projects SET title=?, description=?, kind=?, entry=?, file_count=?, size_bytes=?, "
            "has_zip=?, zip_name=?, visibility=?, allow_download=?, expire_action=?, expires_at=?, "
            "status='active', updated_at=? WHERE id=?",
            (
                title, description, kind, entry, file_count, total,
                1 if zip_up else 0, zip_name, visibility, 1 if allow_download else 0,
                expire_action, expires_at, t, pid,
            ),
        )

    try:
        with tx() as conn:
            if existing:
                pid = existing["id"]
                _overwrite(conn, pid)
            else:
                try:
                    cur = conn.execute(
                        "INSERT INTO projects(slug, title, description, owner_id, kind, entry, file_count, size_bytes, "
                        "has_zip, zip_name, visibility, allow_download, expire_action, expires_at, status, "
                        "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,'active',?,?)",
                        (
                            slug, title, description, owner_id, kind, entry, file_count, total,
                            1 if zip_up else 0, zip_name, visibility, 1 if allow_download else 0,
                            expire_action, expires_at, t, t,
                        ),
                    )
                    pid = cur.lastrowid
                except sqlite3.IntegrityError:
                    # 两个 agent 同时往同一个 slug 传：都查到「不存在」，抢着 INSERT，输的那个撞唯一索引。
                    # 这不该报 500 —— 别人刚建好，退化成覆盖写就行。
                    hit = conn.execute("SELECT id FROM projects WHERE slug=?", (slug,)).fetchone()
                    if not hit:
                        raise
                    pid = hit["id"]
                    _overwrite(conn, pid)
            # 分组单独写：没传就不动，传 "none" 就挪出去；
            # 没指定分组时走 ensure_default：已有「默认分组」就归进去，
            # 一个根分组都没有就建默认分组收编未归类项目；已有别的根分组则保持未归类
            if collection_id:
                conn.execute("UPDATE projects SET collection_id=? WHERE id=?", (collection_id, pid))
            elif collection_in in ("none", "0", "unassigned"):
                conn.execute("UPDATE projects SET collection_id=NULL WHERE id=?", (pid,))
            else:
                did = colls.ensure_default(conn, owner_id)
                if did:
                    conn.execute(
                        "UPDATE projects SET collection_id=? WHERE id=? AND collection_id IS NULL",
                        (did, pid),
                    )
            set_tags(conn, pid, tags)
            # 数据库写成了才把暂存换成现网（旧版先留名）；事务 COMMIT 成功后再 finalize 删旧版。
            # 这里或 COMMIT 抛错 → 库回滚 + staged.rollback() 把旧版换回来。
            staged.commit()
    except Exception:
        staged.rollback()
        raise
    staged.finalize()

    log_event("upload" if not existing else "replace", user["id"], pid, f"{slug} {file_count} files")
    # 页面里调了 /api/share 才需要在控制台摆分享入口；扫到就打标，扫不到不动
    if kind != "link" and sharehint.scan_project(slug):
        with db() as conn:
            conn.execute("UPDATE projects SET share_hint=1 WHERE id=? AND share_hint=0", (pid,))
    with db() as conn:
        row = conn.execute(PROJECT_SELECT + " WHERE p.id=?", (pid,)).fetchone()
        tag_list = [x["name"] for x in conn.execute(
            "SELECT t.name FROM project_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.project_id=?",
            (pid,),
        ).fetchall()]
    return project_dict(row, origin_of(request), tag_list)


@router.post("/projects/link")
async def create_link(request: Request, user: dict = Depends(current_user)):
    body = await request.json()
    url = str(body.get("link_url") or "").strip()
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url.lstrip("/")
    if not re.match(r"^https?://[^\s]+$", url, re.I):
        raise HTTPException(status_code=400, detail="链接不合法")
    title = namerule.clamp(str(body.get("title") or "").strip() or url)
    slug = storage.slugify(body.get("slug") or title)
    hours = body.get("hours")
    visibility = body.get("visibility") if body.get("visibility") in VISIBILITY else "link"
    if body.get("forever"):
        expires_at = None
    elif hours not in (None, ""):
        expires_at = _hours_to_expiry(hours)
    else:
        expires_at = defaults.expiry_for(visibility)
    t = now_ms()
    tags_in = _parse_tags(body.get("tags"), user)
    collection_in = body.get("collection_id", body.get("collection"))
    collection_id = None
    if collection_in not in (None, "", 0, "0", "none", "unassigned"):
        try:
            collection_id = int(collection_in)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="collection_id 不合法") from None
    with tx() as conn:
        if conn.execute("SELECT 1 FROM projects WHERE slug=?", (slug,)).fetchone():
            raise HTTPException(status_code=409, detail="slug 已存在")
        if collection_id:
            crow = colls.get(conn, collection_id, user)  # 存在 + 有权限
            if crow["owner_id"] != user["id"]:
                raise HTTPException(status_code=409, detail="该分组属于其他成员")
        dup = title_conflict(conn, user["id"], title)
        if dup:
            _raise_title_conflict(dup, title)
        cur = conn.execute(
            "INSERT INTO projects(slug, title, description, owner_id, kind, link_url, visibility, "
            "allow_download, collection_id, expire_action, expires_at, status, created_at, updated_at) "
            "VALUES(?,?,?,?,'link',?,?,0,?,?,?,'active',?,?)",
            (slug, title, _clamp_desc(body.get("description")), user["id"], url, visibility,
             collection_id, body.get("expire_action") or default_expire_action(), expires_at, t, t),
        )
        pid = cur.lastrowid
        set_tags(conn, pid, tags_in)
        # 没指定分组（不是显式 none）：有默认分组 / 没有根分组时归进「默认分组」
        if collection_in in (None, "", 0, "0"):
            did = colls.ensure_default(conn, user["id"])
            if did:
                conn.execute(
                    "UPDATE projects SET collection_id=? WHERE id=? AND collection_id IS NULL",
                    (did, pid),
                )
    log_event("link", user["id"], pid, slug)
    with db() as conn:
        row = conn.execute(PROJECT_SELECT + " WHERE p.id=?", (pid,)).fetchone()
    return project_dict(row, origin_of(request), tags_in)


@router.patch("/projects/{slug}")
async def patch_project(slug: str, request: Request, user: dict = Depends(current_user)):
    row = fetch_project(slug, user)
    body = await request.json()
    # 外链没有文件，下载开关对它没有意义：只传这一个字段时直接忽略，
    # 别让它白改 updated_at（列表按更新时间排序会莫名其妙跳到最前）
    if row["kind"] == "link" and set(body.keys()) <= {"allow_download"}:
        return project_dict(row, origin_of(request), _current_tags(row["id"]))
    sets: list[str] = []
    args: list = []
    tags = None

    if "title" in body:
        new_title = str(body["title"]).strip()[:200] or row["title"]
        # 改名是用户明确要的动作，太长就直说，别偷偷截断
        too_long = namerule.check(new_title)
        if too_long:
            raise HTTPException(status_code=422, detail=too_long)
        if new_title != row["title"]:
            with db() as conn:
                dup = title_conflict(conn, row["owner_id"], new_title, row["id"])
            if dup:
                _raise_title_conflict(dup, new_title)
        sets.append("title=?")
        args.append(new_title)
    if "description" in body:
        sets.append("description=?")
        args.append(_clamp_desc(body["description"]))
    if "visibility" in body and body["visibility"] in VISIBILITY:
        sets.append("visibility=?")
        args.append(body["visibility"])
    # 下载开关只对静态站有意义：外链没有文件，传进来的值一律忽略
    # （压缩包的开关维持原样，不走这条限制）
    if "allow_download" in body and row["kind"] != "link":
        sets.append("allow_download=?")
        args.append(1 if body["allow_download"] else 0)
    if "share_enabled" in body:
        sets.append("share_enabled=?")
        args.append(1 if body["share_enabled"] else 0)
    if "share_ttl_days" in body:
        try:
            ttl = max(0, min(int(body["share_ttl_days"] or 0), 3650))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="share_ttl_days 需为 0~3650 的整数")
        sets.append("share_ttl_days=?")
        args.append(ttl)
    if "expire_action" in body and body["expire_action"] in EXPIRE_ACTIONS:
        sets.append("expire_action=?")
        args.append(body["expire_action"])
    if "tags" in body:
        tags = _parse_tags(body["tags"], user, _current_tags(row["id"]))
    if "collection_id" in body or "collection" in body:
        cid = body.get("collection_id", body.get("collection"))
        if cid in (None, "", 0, "0", "none", "unassigned"):
            sets.append("collection_id=NULL")
        else:
            try:
                cid = int(cid)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="collection_id 不合法") from None
            with db() as conn:
                crow = colls.get(conn, cid, user)  # 存在 + 有权限
            if crow["owner_id"] != row["owner_id"]:
                raise HTTPException(status_code=409, detail="该分组属于其他成员")
            sets.append("collection_id=?")
            args.append(cid)

    if body.get("permanent"):
        sets.append("expires_at=NULL")
    elif "hours" in body and body["hours"] not in (None, ""):
        sets.append("expires_at=?")
        args.append(_hours_to_expiry(body["hours"]))
    elif "expires_at" in body:
        v = body["expires_at"]
        sets.append("expires_at=?")
        args.append(None if not v else int(v))

    if body.get("revive"):
        sets.append("status='active'")

    new_slug = str(body.get("slug") or "").strip()
    renaming = bool(new_slug) and new_slug != slug
    if renaming:
        new_slug = storage.slugify(new_slug)
        with db() as conn:
            if conn.execute("SELECT 1 FROM projects WHERE slug=?", (new_slug,)).fetchone():
                raise HTTPException(status_code=409, detail="新 slug 已被占用")
        sets.append("slug=?")
        args.append(new_slug)

    sets.append("updated_at=?")
    args.append(now_ms())
    args.append(row["id"])

    with tx() as conn:
        old_tags = [x["name"] for x in conn.execute(
            "SELECT t.name FROM project_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.project_id=?",
            (row["id"],),
        ).fetchall()] if tags is not None else []
        conn.execute(f"UPDATE projects SET {', '.join(sets)} WHERE id=?", args)
        if tags is not None:
            set_tags(conn, row["id"], tags)

    if renaming:
        try:
            storage.move_project_dir(slug, new_slug)
        except OSError as exc:
            raise HTTPException(status_code=500, detail=f"目录改名失败：{exc}") from exc

    with db() as conn:
        fresh = conn.execute(PROJECT_SELECT + " WHERE p.id=?", (row["id"],)).fetchone()
        tag_list = [x["name"] for x in conn.execute(
            "SELECT t.name FROM project_tags pt JOIN tags t ON t.id=pt.tag_id WHERE pt.project_id=?",
            (row["id"],),
        ).fetchall()]
    diff = {}
    for f in ("title", "description", "visibility", "expires_at", "expire_action",
              "collection_id", "slug", "allow_download", "status",
              "share_enabled", "share_ttl_days"):
        try:
            a, b = row[f], fresh[f]
        except (IndexError, KeyError):
            continue
        if a != b:
            diff[f] = (a, b)
    if tags is not None:
        diff["tags"] = (old_tags, tag_list)
    log_event("patch", user["id"], row["id"], ",".join(diff.keys()) or "noop",
              slug=fresh["slug"], title=fresh["title"], diff=diff)
    return project_dict(fresh, origin_of(request), tag_list)


@router.delete("/projects/{slug}")
def delete_project(slug: str, user: dict = Depends(current_user)):
    row = fetch_project(slug, user)
    storage.remove_project_files(row["slug"])
    views.reset(row["id"])
    with db() as conn:
        conn.execute("DELETE FROM shares WHERE project_id=?", (row["id"],))
        conn.execute("DELETE FROM projects WHERE id=?", (row["id"],))
        # 项目没了，它独有的标签也就没人用了，顺手回收，池子不会越删越脏
        tagspec.prune_orphans(conn)
    log_event("delete", user["id"], row["id"], row["slug"], slug=row["slug"], title=row["title"])
    return {"ok": True, "slug": row["slug"]}


@router.post("/projects/bulk")
async def bulk_action(request: Request, user: dict = Depends(current_user)):
    body = await request.json()
    slugs = [str(s) for s in (body.get("slugs") or [])][:500]
    action = str(body.get("action") or "")
    if not slugs:
        raise HTTPException(status_code=400, detail="未选择项目")
    if action == "visibility" and str(body.get("visibility") or "") not in VISIBILITY:
        raise HTTPException(status_code=400, detail="可见性只能是 portal / link / private")
    # 保留标签跟单个项目走同一套权限：整批拒绝，而不是悄悄跳过
    if action in ("recommend", "unrecommend") and user.get("role") != "admin":
        raise HTTPException(status_code=403, detail=f"「{tagspec.RECOMMEND}」标签仅管理员可设置")
    now = now_ms()
    done, skipped, expired, trimmed = 0, 0, 0, 0
    with db() as conn:
        rows = conn.execute(
            f"SELECT p.* FROM projects p WHERE p.slug IN ({','.join('?' * len(slugs))})", slugs
        ).fetchall()
    for row in rows:
        if not can_edit(user, row):
            skipped += 1
            continue
        if action == "delete":
            storage.remove_project_files(row["slug"])
            with db() as conn:
                conn.execute("DELETE FROM shares WHERE project_id=?", (row["id"],))
                conn.execute("DELETE FROM projects WHERE id=?", (row["id"],))
        elif action in ("expire", "block"):
            with db() as conn:
                conn.execute(
                    "UPDATE projects SET status='expired', expires_at=?, updated_at=? WHERE id=?",
                    (now, now, row["id"]),
                )
        elif action == "permanent":
            with db() as conn:
                conn.execute(
                    "UPDATE projects SET expires_at=NULL, status='active', updated_at=? WHERE id=?",
                    (now, row["id"]),
                )
        elif action == "extend":
            hours = float(body.get("hours") or 24)
            base = row["expires_at"] if row["expires_at"] and row["expires_at"] > now else now
            with db() as conn:
                conn.execute(
                    "UPDATE projects SET expires_at=?, status='active', updated_at=? WHERE id=?",
                    (base + int(hours * 3600_000), now, row["id"]),
                )
        elif action in ("allow_download", "deny_download"):
            # 外链没有文件，这个开关对它没有意义：跳过并计入 skipped，别让整批静默成功
            if row["kind"] == "link":
                skipped += 1
                continue
            with db() as conn:
                conn.execute(
                    "UPDATE projects SET allow_download=?, updated_at=? WHERE id=?",
                    (1 if action == "allow_download" else 0, now, row["id"]),
                )
        elif action == "visibility":
            v = body.get("visibility")
            with db() as conn:
                conn.execute("UPDATE projects SET visibility=?, updated_at=? WHERE id=?",
                             (v, now, row["id"]))
            # 已到期的项目就算设成门户可见也不会出现在列表里，单独报个数提醒用户续期
            if row["status"] == "expired" or (row["expires_at"] and row["expires_at"] <= now):
                expired += 1
        elif action == "collection":
            # 批量归入分组；collection_id 为空表示移出分组
            cid = body.get("collection_id")
            if cid in (None, "", 0, "0", "none", "unassigned"):
                with db() as conn:
                    conn.execute("UPDATE projects SET collection_id=NULL, updated_at=? WHERE id=?",
                                 (now, row["id"]))
            else:
                try:
                    cid = int(cid)
                except (TypeError, ValueError):
                    raise HTTPException(status_code=400, detail="collection_id 不合法") from None
                with db() as conn:
                    crow = colls.get(conn, cid, user)
                # 分组归属必须跟项目归属一致，管理员也一样。以前管理员能把别人的项目
                # 塞进自己的分组，项目主人在自己的树里找不到那个分组。现在跳过并计入 skipped。
                if crow["owner_id"] != row["owner_id"]:
                    skipped += 1
                    continue
                with db() as conn:
                    conn.execute("UPDATE projects SET collection_id=?, updated_at=? WHERE id=?",
                                 (cid, now, row["id"]))
        elif action == "tag_add":
            # 批量打标签是「合并」：已有标签在前，新标签能塞几个塞几个，
            # 塞不下的记一笔 trimmed，而不是让整批因为某一个项目爆掉。
            names = _parse_tags(body.get("tags"), user)
            cap = tag_cap()
            with db() as conn:
                have = [
                    r["name"]
                    for r in conn.execute(
                        "SELECT t.name FROM project_tags pt JOIN tags t ON t.id=pt.tag_id "
                        "WHERE pt.project_id=? ORDER BY t.name",
                        (row["id"],),
                    ).fetchall()
                ]
                merged = have + [n for n in names if n not in have]
                if len(merged) > cap:
                    trimmed += 1
                    merged = merged[:cap]
                set_tags(conn, row["id"], merged)
        elif action in ("recommend", "unrecommend"):
            # 推荐只有一个标签，但项目可能刚好凑满 6 个。这里不顶掉别人的标签，
            # 记一笔 trimmed 让前端提示「先删一个标签再试」，别静默失败。
            cap = tag_cap()
            with db() as conn:
                have = [
                    r["name"]
                    for r in conn.execute(
                        "SELECT t.name FROM project_tags pt JOIN tags t ON t.id=pt.tag_id "
                        "WHERE pt.project_id=? ORDER BY t.name",
                        (row["id"],),
                    ).fetchall()
                ]
                on = any(tagspec.is_recommend(n) for n in have)
                if action == "recommend":
                    if on:
                        pass  # 幂等：已经推荐过，不重复加
                    elif len(have) >= cap:
                        trimmed += 1
                        continue
                    else:
                        set_tags(conn, row["id"], have + [tagspec.RECOMMEND])
                elif on:
                    set_tags(conn, row["id"], [n for n in have if not tagspec.is_recommend(n)])
        else:
            raise HTTPException(status_code=400, detail="未知操作")
        done += 1
    log_event("bulk", user["id"], None, f"{action} x{done}")
    return {"ok": True, "done": done, "skipped": skipped, "expired": expired, "trimmed": trimmed}


@router.post("/projects/{slug}/reset-views")
def reset_views(slug: str, user: dict = Depends(current_user)):
    row = fetch_project(slug, user)
    views.reset(row["id"])
    with db() as conn:
        conn.execute("UPDATE projects SET views=0 WHERE id=?", (row["id"],))
        conn.execute("DELETE FROM daily_views WHERE project_id=?", (row["id"],))
    return {"ok": True, "views": 0}
