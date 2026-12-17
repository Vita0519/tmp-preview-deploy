"""访客侧：项目文件直出、zip 下载、预览外壳、门户列表、RSS。"""
import gzip
import hashlib
import os
import time
from html import escape
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from .. import author, branding, config, defaults, namerule, pagecache, pages, storage, tagspec, theme, views
from ..db import db, get_setting, portal_cols, portal_max, tag_bar_limit, tag_cap
from ..security import now_ms, resolve_user

router = APIRouter(tags=["public"])

NOINDEX = {"X-Robots-Tag": "noindex, nofollow"}

# 我们自己渲染的页面（预览页 / 登录态与筛选结果）一律 no-cache：
#   - 不带 Cache-Control 时浏览器会按启发式规则自己缓存，下架、改名、到期后
#     前进后退还能翻出旧页面；
#   - 也不能 no-store：我们本来就不落磁盘，no-store 只是让中间层连校验都省掉；
#   - no-cache = 可以用本地副本，但每次必须先问服务器。配合 ETag 走 304。
PAGE_HEADERS = {**NOINDEX, "Cache-Control": "no-cache"}

# 访客门户（匿名 + 无查询参数，也就是唯一走整页缓存的那一档）单独一套头：
#   max-age=0        浏览器行为一行没变，仍然是「每次先问一次」，靠 ETag 拿 304；
#   s-maxage=60      只对共享缓存（Cloudflare 边缘）生效，回源这一步被挡掉 60 秒。
#                    这是这个站最大的一笔 TTFB：跨境回源 600~1800ms vs 边缘 30~90ms。
#   stale-if-error   NAS 重启那几分钟，边缘继续发上一份页面，而不是甩一个 502。
# 代价是门户列表最长陈旧 60 秒；点进去的 /v/ 是实时的，权限与到期判断一点没松。
PORTAL_HEADERS = {
    **NOINDEX,
    "Cache-Control": "public, max-age=0, s-maxage=60, stale-if-error=600",
}

# 登录态门户：页面里有「新建项目」这类因人而异的按钮，绝不能让边缘缓存后发给别人。
# `private` 是标准写法，CF 见到就不落边缘；相比之下 Vary: Cookie 会按 cookie 值分桶，
# 命中率直接归零。
PRIVATE_HEADERS = {**NOINDEX, "Cache-Control": "private, max-age=0"}

# 带「推荐」标签的项目在「最新创建」排序里排最前。用 EXISTS 而不是 JOIN，
# 一个项目命中多个标签时不会出现重复行；切到其它排序时不带这段（假排序比不排序更糟）。
REC_FIRST = (
    "(EXISTS (SELECT 1 FROM project_tags rpt JOIN tags rt ON rt.id=rpt.tag_id "
    f"WHERE rpt.project_id=p.id AND rt.name='{tagspec.RECOMMEND}')) DESC"
)

# ---- 门户首页整页缓存 ----
# P0 把数据库连接压到 1 次之后，最贵的一步变成模板渲染：261 张卡片纯 Python 拼串
# 约 287 ms，而且全程持 GIL，单 worker 下开多少线程都帮不上忙（实测并发 20 只能
# 跑到 8 请求/秒）。这种「纯计算、结果稳定」的东西就该缓存。
#
# 只缓存最热的一种：匿名 + 无查询参数。（登录态页面不同；带查询参数的是筛选结果，
# 组合太多且各有各的条件，缓存不划算。）
#
# 失效不靠猜时间，靠数据指纹：项目集合 + 门户相关设置 + 当前主题色，任何一项变了
# 就重渲染。这样「刚发布完刷新门户」不会看到 20 秒前的旧列表。TTL 只是兜底。
PAGE_TTL = 20.0
# 两秒之内连库都不开，直接把缓存怼回去。并发突发全靠这一条：
# 打开一次 SQLite 的地板价就有 13 ms，再小的查询也躲不过这个固定成本。
PAGE_REVALIDATE = 2.0
PORTAL_SIG_KEYS = (
    "site_title", "portal_max", "portal_cols", "tag_bar_limit",
    "theme_plugin", "author", "beian", "public_portal",
)


def _portal_sig(conn, accent: str, base: str = ""):
    p = conn.execute(
        "SELECT COUNT(*) c, IFNULL(MAX(updated_at),0) u, IFNULL(MAX(created_at),0) k FROM projects"
    ).fetchone()
    mark = ",".join("?" * len(PORTAL_SIG_KEYS))
    rows = conn.execute(
        f"SELECT key, value FROM settings WHERE key IN ({mark})", PORTAL_SIG_KEYS
    ).fetchall()
    # base 也算进指纹：页面里有 og:url 这种绝对地址的元信息，换域名访问时不能给旧缓存
    return (
        p["c"], p["u"], p["k"], accent, base.rstrip("/"),
        tuple(sorted((r["key"], r["value"]) for r in rows)),
    )


def _etag_of(html: str) -> str:
    """门户 ETag 直接由最终的 HTML 算。

    本来打算用 `_portal_sig` 的指纹当 ETag（省一次哈希），但那个指纹只覆盖
    「项目条数 / 最大 updated_at / 设置 / 主题 / 域名」，漏了几类会真正改内容、
    却不动 `projects.updated_at` 的操作：打标签/取消标签（写 `project_tags`）、
    标签改名、成员显示名。漏一处的后果是「页面变了却回 304」，比慢更糟。
    哈希 600KB 字符串约 1ms，而门户渲染本身是几十毫秒，这点开销换确定性划算。

    用弱校验（W/）：同一个 ETag 有 gzip 与原文两种表示，字节不同但语义一致，
    强校验会让带 Accept-Encoding 的客户端永远对不上。
    """
    return 'W/"' + hashlib.sha1(html.encode("utf-8")).hexdigest()[:20] + '"'


def _not_modified(etag: str) -> Response:
    """304：只要头，不要 body，也不带 Content-Length。"""
    return Response(
        status_code=304,
        headers={**PORTAL_HEADERS, "ETag": etag, "Vary": "Accept-Encoding"},
    )


# 门户 HTML 里唯一会随「现在几点」变化的东西，是卡片上的倒计时文案
# （`剩余 12天3h`）和进度条宽度（`width:47.3%`）。而这两样前端 `tick()`
# 每秒都会按浏览器自己的 Date.now() 重算（原来那个 `NOW=__NOW__` 早已是
# 死变量，已删）。所以渲染时把时间抹到 5 分钟一档，肉眼看不到差别，
# 却让同一档内的 HTML 逐字节相同 —— ETag 才有意义。
#
# 不抹的话 ETag 只在 20 秒的 pagecache 有效期内成立，等于白给。
# 5 分钟这一档也顺手兜住了「页面在浏览器里放很久」的情况：最多偏 5 分钟，
# 且首屏脚本一跑就被纠正。
RENDER_NOW_STEP = 300_000


def _render_now(now: int) -> int:
    return now - now % RENDER_NOW_STEP


def _serve_page(v, wants_gzip: bool):
    body = v[4] if wants_gzip else v[3].encode("utf-8")
    headers = {
        **PORTAL_HEADERS,
        "ETag": _etag_of(v[3]),
        "Vary": "Accept-Encoding",
        "Content-Length": str(len(body)),
    }
    if wants_gzip:
        # 已经压好了：中间件看到 Content-Encoding 会原样放行，不必再压一遍
        headers["Content-Encoding"] = "gzip"
    return Response(body, media_type="text/html; charset=utf-8", headers=headers)


def _cached_blind(wants_gzip: bool, base: str, if_none_match: str = ""):
    """两秒之内直接给缓存，不碰数据库。

    `base` 也必须对上：页面里带 og:url 这类**绝对地址**，同一份 HTML 不能
    换个域名访问还拿原来的（本机 127.0.0.1 与反代域名交替访问时最容易踩到）。
    """
    v = pagecache.get()
    if v and v[1] == base and time.monotonic() - v[2] < PAGE_REVALIDATE:
        # 缓存里就有整份 HTML：先比 ETag，一样就直接 304，连数据库都不用碰
        etag = _etag_of(v[3])
        if if_none_match and if_none_match == etag:
            return _not_modified(etag)
        return _serve_page(v, wants_gzip)
    return None


def _cached_exact(sig, wants_gzip: bool, if_none_match: str = ""):
    """指纹一致才给；不一致说明项目或设置变了，得重渲染。

    ETag 一律按缓存里那份 HTML 算，跟 _cached_blind 走同一条口径 ——
    同一个页面不管走哪条路，客户端拿到的 ETag 必须是同一个值。
    """
    v = pagecache.get()
    if v and v[0] == sig and time.monotonic() - v[2] < PAGE_TTL:
        etag = _etag_of(v[3])
        if if_none_match and if_none_match == etag:
            return _not_modified(etag)
        return _serve_page(v, wants_gzip)
    return None


def _store_page(sig, base: str, html: str) -> None:
    pagecache.put(
        (sig, base, time.monotonic(), html, gzip.compress(html.encode("utf-8"), 6))
    )



# 失效链接的落点：门户首页。门户本身有权限控制（未登录/不公开时会转去登录），
# 所以这里无脑指 /portal 即可，不需要在跳转处再判一次权限，也不会泄露项目是否存在。
PORTAL_HOME = "/?gone=1"

# 门户一次最多取多少个（前端在其上做筛选/排序/分页）。
# 公开门户可能被大量项目灌满，必须有个天花板；超出部分由页面明确提示，不静默截断。


def _wants_html(request: Request) -> bool:
    """页面导航（顶层或 iframe）会带 text/html；图片/脚本这类子资源不会。"""
    return "text/html" in (request.headers.get("accept") or "").lower()


def _broken(request: Request):
    """失效项目：子资源静默 404；页面导航回「能跳出 iframe」的失效页。"""
    if not _wants_html(request):
        return Response(status_code=404)
    return HTMLResponse(
        pages.gone_page(PORTAL_HOME),
        status_code=404,
        headers={**NOINDEX, "Cache-Control": "no-store"},
    )


def _entry_ok(row) -> bool:
    """项目在磁盘上是否真的还有可展示的入口文件。"""
    if row["kind"] != "static":
        return True
    rel = row["entry"] or "index.html"
    target = storage.resolve_in_project(row["slug"], rel)
    return bool(target and target.is_file())


def _only_html(slug: str):
    """根目录只有一个 html 文件时拿它当入口（不少单页站不叫 index.html）。"""
    try:
        base = storage.project_dir(slug)
        if not base.is_dir():
            return None
        htmls = [f for f in base.iterdir() if f.is_file() and f.suffix.lower() in (".html", ".htm")]
    except OSError:
        return None
    return htmls[0] if len(htmls) == 1 else None


def _load(slug: str):
    with db() as conn:
        return conn.execute(
            "SELECT p.*, u.display_name AS owner_display_name, u.username AS owner_username "
            "FROM projects p LEFT JOIN users u ON u.id=p.owner_id WHERE p.slug=?",
            (slug,),
        ).fetchone()


def _public_state(row, user) -> tuple[bool, bool]:
    """返回 (可见, 已过期)。"""
    if not row or row["status"] == "deleted":
        return False, False
    expired = row["status"] == "expired" or (
        row["expires_at"] is not None and row["expires_at"] <= now_ms()
    )
    if row["visibility"] == "private":
        allowed = bool(user) and (
            user["role"] == "admin" or row["owner_id"] == user["id"]
        )
        if not allowed:
            return False, expired
    return True, expired


# SQLite 的绑定变量上限是 999（老版本），门户上限却能到 5000，必须切片查
_IN_CHUNK = 900


def _tags_map(conn, ids: list[int]) -> dict[int, list[str]]:
    """一次把一批项目的标签全查出来，{project_id: [标签…]}。

    门户曾经是「每张卡片开一个连接查一次标签」——261 个项目就是 260 次
    connect，单次地板价 13 ms，光这一项就 5.7 秒。改成一条连接 + 一条 IN 查询，
    同样的数据 21 ms。**新增列表类视图一律走这里，别再逐行查。**
    """
    out: dict[int, list[str]] = {}
    ids = [i for i in dict.fromkeys(ids) if i]
    for i in range(0, len(ids), _IN_CHUNK):
        part = ids[i:i + _IN_CHUNK]
        mark = ",".join("?" * len(part))
        for r in conn.execute(
            f"SELECT pt.project_id pid, t.name FROM project_tags pt "
            f"JOIN tags t ON t.id=pt.tag_id WHERE pt.project_id IN ({mark}) "
            f"ORDER BY t.name",
            part,
        ):
            out.setdefault(r["pid"], []).append(r["name"])
    return out


def _row_tags(row, conn=None) -> list[str]:
    """单个项目的标签。能传 conn 就传，别为一行数据开一次库。"""
    sql = (
        "SELECT t.name FROM project_tags pt JOIN tags t ON t.id=pt.tag_id "
        "WHERE pt.project_id=? ORDER BY t.name"
    )
    if conn is not None:
        return [r["name"] for r in conn.execute(sql, (row["id"],)).fetchall()]
    with db() as c:
        return [r["name"] for r in c.execute(sql, (row["id"],)).fetchall()]


def _dict(row, origin: str, tags: list[str] | None = None) -> dict:
    """行 → 卡片结构。tags 传了就直接用，不传才回退去查（单行场景）。"""
    keys = row.keys()
    owner = None
    if row["owner_username"]:
        owner = {
            "id": row["owner_id"],
            "username": row["owner_username"],
            "display_name": row["owner_display_name"] or row["owner_username"],
        }
    row_tags = list(tags) if tags is not None else _row_tags(row)
    return {
        "slug": row["slug"],
        "title": row["title"],
        "description": row["description"],
        "kind": row["kind"],
        "entry": row["entry"],
        "file_count": row["file_count"],
        "size_bytes": row["size_bytes"],
        "allow_download": bool(row["allow_download"]),
        "visibility": row["visibility"],
        # 到期动作：门户要用它区分「到期删除」和「到期停访」，别让访客猜
        "expire_action": row["expire_action"] or "block",
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
        "expired": row["status"] == "expired"
        or (row["expires_at"] is not None and row["expires_at"] <= now_ms()),
        "views": row["views"],
        "tags": row_tags,
        # 推荐是保留标签，前端不该自己再比一遍字符串
        "recommend": any(tagspec.is_recommend(t) for t in row_tags),
        # 归属：谁建的/谁挂的外链就归谁。门户要按成员筛选，所以 id 也得带上
        "owner_id": row["owner_id"] if "owner_id" in keys else None,
        "owner": owner,
        "link_url": row["link_url"],
        "preview_url": f"{origin}/v/{row['slug']}",
    }


@router.get("/api/public/p/{slug}")
def public_info(slug: str, request: Request):
    row = _load(slug)
    user = resolve_user(request)
    visible, _expired = _public_state(row, user)
    if not visible:
        raise HTTPException(status_code=404, detail="项目不存在")
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    data = _dict(row, f"{proto}://{host}")
    data["server_now"] = now_ms()
    return data


def _p_redirect(slug: str, tail: str, request: Request) -> RedirectResponse:
    """302 到 `/p/<slug>/` 的规范地址：保留 query、禁止缓存跳转。

    相对路径按地址栏 URL 的目录部分解析：`/p/<slug>` 没有尾斜杠时，页面里的
    `assets/app.js`、`works/x.html`、`fetch('data.json')` 会被算到 `/p/` 下面 404。
    跳转目标受覆盖更新（入口名会变）和到期/可见性影响，所以用 302 + no-store，
    不能用 301 让浏览器或边缘永久记住。
    """
    q = request.url.query
    loc = f"/p/{slug}/{tail}" + (f"?{q}" if q else "")
    return RedirectResponse(loc, status_code=302, headers={"Cache-Control": "no-store", **NOINDEX})


def _serve_file(slug: str, rel: str, request: Request, no_slash: bool = False):
    row = _load(slug)
    user = resolve_user(request)
    visible, expired = _public_state(row, user)
    if not visible or expired:
        return _broken(request)
    if row["kind"] == "link" and row["link_url"]:
        return RedirectResponse(row["link_url"], status_code=302)

    had_slash = str(rel).endswith("/")
    rel = storage.safe_rel(rel)
    root_request = rel == ""
    if root_request:
        entry = (row["entry"] or "").strip()
        if row["kind"] == "static":
            # 根路径先归一到目录地址（`/p/<slug>/`）；裸 `/p/<slug>` 直接 200 出页面时
            # 相对资源会被算到 `/p/` 下。入口在子目录（单文件传了 `dir/x.html`）时目录
            # 地址的基准也不对，直接跳到那个文件本身。
            if entry and "/" in entry:
                return _p_redirect(slug, quote(entry, safe="/"), request)
            if no_slash:
                return _p_redirect(slug, "", request)
        rel = entry or "index.html"

    target = storage.resolve_in_project(slug, rel)
    if target is None:
        return HTMLResponse(pages.error_page(404, "路径非法", "请求的路径超出了项目范围"), status_code=404)

    if not target.is_file():
        # 目录 / 无扩展名 → 试 index.html；再退化到入口文件（SPA）
        if not os.path.splitext(rel)[1]:
            idx_cand = f"{rel.rstrip('/')}/index.html"
            for cand in (idx_cand, row["entry"], "index.html"):
                if not cand:
                    continue
                probe = storage.resolve_in_project(slug, cand)
                if probe and probe.is_file():
                    if cand == idx_cand and not had_slash:
                        # `/p/<slug>/about` → `/p/<slug>/about/`，同样是为了相对路径基准
                        return _p_redirect(slug, f"{quote(rel.rstrip('/'), safe='/')}/", request)
                    target = probe
                    break
        # 根路径但项目里只有一个 html（没叫 index.html）→ 就拿它当入口，别让整站打不开
        if root_request and not target.is_file():
            only = _only_html(slug)
            if only is not None:
                target = only
        if not target.is_file():
            # 整个项目都没有可用入口 = 链接失效，把窗口带回门户而不是在 iframe 里显示 404
            if not _entry_ok(row):
                return _broken(request)
            return HTMLResponse(pages.error_page(404, "页面不存在", "该项目里找不到这个文件"), status_code=404)

    st = target.stat()
    etag = f'W/"{st.st_mtime_ns}-{st.st_size}"'
    is_entry = row["entry"] and target.name == os.path.basename(row["entry"])
    cache = "no-store" if is_entry else "public, max-age=300"

    headers = {"ETag": etag, "Cache-Control": cache, **NOINDEX}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)

    if is_entry and request.method == "GET" and "text/html" in (request.headers.get("accept") or ""):
        views.bump(row["id"])

    media = storage.media_type(str(target))
    if media.startswith("text/") or media in ("application/javascript", "application/json"):
        headers["Content-Type"] = media
        with open(target, "rb") as fh:
            return Response(fh.read(), headers=headers)

    return FileResponse(target, media_type=media, headers=headers)


@router.api_route("/p/{slug}", methods=["GET", "HEAD"])
def serve_root(slug: str, request: Request):
    return _serve_file(slug, "", request, no_slash=True)


@router.api_route("/p/{slug}/{file_path:path}", methods=["GET", "HEAD"])
def serve_file(slug: str, file_path: str, request: Request):
    return _serve_file(slug, file_path, request)


@router.get("/download/{slug}")
async def download(slug: str, request: Request):
    row = _load(slug)
    user = resolve_user(request)
    visible, expired = _public_state(row, user)
    if not visible or expired:
        return RedirectResponse(PORTAL_HOME, status_code=302)
    if row["kind"] == "link":
        return RedirectResponse(row["link_url"] or "/", status_code=302)
    if not row["allow_download"]:
        return HTMLResponse(pages.error_page(403, "未开放下载", "该项目仅支持在线预览"), status_code=403)

    path = storage.zip_path(slug)
    if not path.exists():
        path = await run_in_threadpool(storage.build_zip_on_demand, slug)
    if not path or not path.exists():
        return HTMLResponse(pages.error_page(404, "没有可下载的内容", "该项目没有文件"), status_code=404)

    views.bump_download(row["id"])
    filename = row["zip_name"] or f"{slug}.zip"
    return FileResponse(
        path,
        media_type="application/zip",
        filename=filename,
        headers={"Cache-Control": "no-store", **NOINDEX},
    )


@router.get("/download/{slug}/{rel:path}")
async def download_single_file(slug: str, rel: str, request: Request):
    """项目里的单个文件直接下载。

    文件夹传上来就是一份能带走的文件集合：整包走 `/download/<slug>`，
    单个文件走这里，不用再单独传一次 zip 或另建外链。
    """
    row = _load(slug)
    user = resolve_user(request)
    visible, expired = _public_state(row, user)
    if not visible or expired:
        return RedirectResponse(PORTAL_HOME, status_code=302)
    if row["kind"] != "static":
        return RedirectResponse(f"/download/{slug}", status_code=302)
    if not row["allow_download"]:
        return HTMLResponse(pages.error_page(403, "未开放下载", "该项目仅支持在线预览"), status_code=403)

    target = storage.resolve_in_project(slug, rel)
    if not target or not target.is_file():
        return HTMLResponse(pages.error_page(404, "文件不存在", "这个路径下没有文件"), status_code=404)

    views.bump_download(row["id"])
    return FileResponse(
        target,
        media_type=storage.media_type(str(target)),
        filename=Path(target).name,
        headers={"Cache-Control": "no-store", **NOINDEX},
    )


@router.api_route("/v/{slug}", methods=["GET", "HEAD"])
def preview(slug: str, request: Request):
    row = _load(slug)
    user = resolve_user(request)
    visible, expired = _public_state(row, user)
    # 项目没了 / 到期了 / 没权限 → 直接回门户，不要再给一个「原地 404 + 倒计时」的四不像
    if not visible or expired:
        return RedirectResponse(PORTAL_HOME, status_code=302)
    # 外链项目：走本地短链，先记一次访问再 302 到源站。
    # 对访客来说仍然是一次跳转，没有中间页，也不会套 iframe；好处是圆环能统计到访问。
    if row["kind"] == "link" and row["link_url"]:
        if request.method == "GET" and _wants_html(request):
            views.bump(row["id"])
        return RedirectResponse(row["link_url"], status_code=302)
    # 静态项目连入口文件都没有 → 同样是失效链接
    if row["kind"] == "static" and not _entry_ok(row) and _only_html(slug) is None:
        return RedirectResponse(PORTAL_HOME, status_code=302)
    data = _dict(row, "")
    data["expired"] = expired
    site_title = get_setting("site_title") or config.SITE_TITLE
    return HTMLResponse(
        pages.preview_page(data, now_ms(), site_title, base_url=_base_url(request)),
        status_code=410 if expired else 200,
        headers=PAGE_HEADERS,
    )


@router.api_route("/v/{slug}/", methods=["GET", "HEAD"])
def preview_slash(slug: str, request: Request):
    """带尾斜杠的 `/v/<slug>/` 归一到 `/v/<slug>`，与 `/p/<slug>` 的目录规范对称。

    不补这条路由时 `/v/<slug>/` 会掉进前端 SPA 兜底（`/{full_path:path}`）——
    同一个项目，`/v/<slug>` 打开预览外壳、加个斜杠却进了控制台。
    302 而不是 301/308：外壳内容受可见性、到期、改名影响，不能被浏览器或边缘记死。
    """
    q = request.url.query
    loc = f"/v/{slug}" + (f"?{q}" if q else "")
    return RedirectResponse(loc, status_code=302, headers={"Cache-Control": "no-store", **NOINDEX})


@router.api_route("/", methods=["GET", "HEAD"])
def home(request: Request):
    """v2.6.0：根路径默认就是访客门户；ROOT_PAGE=admin 时保持老习惯进后台。"""
    if config.ROOT_PAGE == "admin":
        return RedirectResponse("/admin/", status_code=302)
    return portal(request)


@router.api_route("/portal", methods=["GET", "HEAD"])
def portal_legacy(request: Request):
    """老地址：门户在根路径时 301 过去（带上 ?gone=1 等参数）；admin 模式下照常出门户。"""
    if config.ROOT_PAGE == "admin":
        return portal(request)
    q = request.url.query
    return RedirectResponse("/" + (f"?{q}" if q else ""), status_code=301)


def portal(request: Request):
    user = resolve_user(request)
    now = now_ms()
    wants_gzip = "gzip" in (request.headers.get("accept-encoding") or "").lower()
    # 只有「匿名 + 没带查询参数」才缓存：登录态页面不同，带参数的是筛选结果
    cache_ok = user is None and not request.url.query
    base = _base_url(request)
    inm = request.headers.get("if-none-match") or ""
    if cache_ok:
        fresh = _cached_blind(wants_gzip, base, inm)
        if fresh is not None:
            return fresh
    # 一个门户请求只开一次库：设置、上限、主查询、标签全在这条连接里做完。
    # 这个函数原来要开 266 次连接（261 行卡片各一次），TTFB 6.3 秒全是连接开销。
    with db() as conn:
        env_public = config.PUBLIC_PORTAL
        db_public = get_setting("public_portal", "0", conn=conn) == "1"
        if not (env_public or db_public or user):
            # 门户不公开且没登录 → 去后台登录，登录完回门户（不能回 /，门户就在 / 会死循环）
            return RedirectResponse("/admin/login?back=/", status_code=302)

        accent = theme.current()
        sig = _portal_sig(conn, accent, base) if cache_ok else None
        if sig is not None:
            # 这一步只解决「要不要重渲染」：指纹（项目数 / 最大改动时间 / 设置 /
            # 主题 / 域名）一致且没过 TTL，就直接把缓存里那份 HTML 给出去。
            # 304 判断全部下放到下面按 HTML 算 ETag 的地方，这里不再用指纹当 ETag
            # —— 指纹漏掉打标签、标签改名、成员改显示名（都不动 projects.updated_at），
            # 拿它当 ETag 会出现「页面明明变了却回 304」。
            hit = _cached_exact(sig, wants_gzip, inm)
            if hit is not None:
                return hit

        cap = portal_max(conn)
        # 项目不多（≤ 上限）：一次全给，前端筛选/排序/分页，地址栏参数只在前端还原。
        # 项目超过上限：前端只拿到一部分，筛选必须交给服务端按地址栏参数做，
        # 否则第 501 个以后的项目永远搜不到。
        base_where = (
            "p.visibility='portal' AND p.status='active' "
            "AND (p.expires_at IS NULL OR p.expires_at>?)"
        )
        total_public = conn.execute(
            f"SELECT COUNT(*) c FROM projects p WHERE {base_where}", (now,)
        ).fetchone()["c"]
        server_mode = total_public > cap
        where, args = base_where, [now]
        order = REC_FIRST + ", p.created_at DESC"
        owner_opts = None
        if server_mode:
            qp = request.query_params
            kind = qp.get("type") or qp.get("c") or ""
            if kind in ("static", "link", "zip"):
                where += " AND p.kind=?"; args.append(kind)
            owner = qp.get("owner") or ""
            if owner.isdigit():
                where += " AND p.owner_id=?"; args.append(int(owner))
            tag = (qp.get("tag") or "").strip()
            if tag:
                where += (" AND EXISTS (SELECT 1 FROM project_tags pt JOIN tags t ON t.id=pt.tag_id "
                          "WHERE pt.project_id=p.id AND t.name=?)")
                args.append(tag)
            q = (qp.get("q") or "").strip()
            if q:
                like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
                where += (" AND (p.title LIKE ? ESCAPE '\\' OR IFNULL(u.display_name,u.username) LIKE ? ESCAPE '\\' "
                          "OR EXISTS (SELECT 1 FROM project_tags pt JOIN tags t ON t.id=pt.tag_id "
                          "WHERE pt.project_id=p.id AND t.name LIKE ? ESCAPE '\\'))")
                args += [like, like, like]
            tf = qp.get("t") or ""
            day = 86400_000
            if tf == "7d":
                where += " AND p.created_at>=?"; args.append(now - 7 * day)
            elif tf == "30d":
                where += " AND p.created_at>=?"; args.append(now - 30 * day)
            elif tf == "soon":
                where += " AND p.expires_at IS NOT NULL AND p.expires_at<=?"; args.append(now + 7 * day)
            order = {
                "exp": "p.expires_at IS NULL, p.expires_at ASC",
                "views": "p.views DESC",
                "name": "p.title COLLATE NOCASE ASC",
            }.get(qp.get("sort") or "", REC_FIRST + ", p.created_at DESC")
            # 成员下拉要列全站成员，不能只列当前筛选结果里的
            owner_opts = [
                (r["oid"], r["name"] or "未知", r["n"])
                for r in conn.execute(
                    "SELECT p.owner_id oid, IFNULL(u.display_name,u.username) name, COUNT(*) n "
                    "FROM projects p LEFT JOIN users u ON u.id=p.owner_id "
                    f"WHERE {base_where} GROUP BY p.owner_id ORDER BY n DESC, name",
                    (now,),
                ).fetchall()
            ]
        sql_from = "FROM projects p LEFT JOIN users u ON u.id=p.owner_id"
        rows = conn.execute(
            "SELECT p.*, u.display_name AS owner_display_name, u.username AS owner_username "
            f"{sql_from} WHERE {where} ORDER BY {order} LIMIT ?",
            (*args, cap),
        ).fetchall()
        matched = conn.execute(
            f"SELECT COUNT(*) c {sql_from} WHERE {where}", args
        ).fetchone()["c"] if server_mode else total_public

        tag_map = _tags_map(conn, [r["id"] for r in rows])
        items = [_dict(r, "", tag_map.get(r["id"]) or ()) for r in rows]
        site_title = get_setting("site_title", "", conn=conn) or config.SITE_TITLE
        author_info = author.load(conn)
        tag_limit = tag_bar_limit(conn)
        cols = portal_cols(conn)

    html = pages.portal_page(
        items,
        site_title,
        config.SITE_SUBTITLE,
        _render_now(now),
        bool(user),
        author_info,
        accent,
        truncated=max(0, matched - len(items)),
        tag_limit=tag_limit,
        cols=cols,
        server_mode=server_mode,
        owner_opts=owner_opts,
        total_public=total_public,
        base_url=base,
    )
    if cache_ok:
        _store_page(sig, base, html)
    if sig is None:
        # 登录态 / 带查询参数的筛选结果：不进整页缓存，也就没有稳定的 ETag 可以给。
        # 登录态还必须显式 private —— 否则边缘会缓存这份带「新建项目」的页面发给访客。
        return HTMLResponse(html, headers=PRIVATE_HEADERS if user else PAGE_HEADERS)
    etag = _etag_of(html)
    if inm and inm == etag:
        return _not_modified(etag)
    return HTMLResponse(html, headers={**PORTAL_HEADERS, "ETag": etag, "Vary": "Accept-Encoding"})


@router.api_route("/rss.xml", methods=["GET", "HEAD"])
@router.api_route("/feed.xml", methods=["GET", "HEAD"])
def rss(request: Request):
    """门户的 RSS：只收门户可见且还没过期的项目。

    门户不公开且访客没登录时直接 404——给阅读器一个 HTML 登录页没有意义。
    """
    user = resolve_user(request)
    now = now_ms()
    # 同门户：设置、列表、标签都走一条连接（原来每行一次 connect，RSS 能开 500 次）
    with db() as conn:
        if not (config.PUBLIC_PORTAL or get_setting("public_portal", "0", conn=conn) == "1" or user):
            return Response(status_code=404)
        rows = conn.execute(
            "SELECT * FROM projects WHERE visibility='portal' AND status='active' "
            "AND (expires_at IS NULL OR expires_at>?) ORDER BY created_at DESC LIMIT ?",
            (now, portal_max(conn)),  # 与门户同一上限（设置页可调）
        ).fetchall()
        tag_map = _tags_map(conn, [r["id"] for r in rows])
        site_title = get_setting("site_title", "", conn=conn) or config.SITE_TITLE

    base = _base_url(request)
    items = []
    for r in rows:
        link = f"{base}/v/{r['slug']}"
        desc = (r["description"] or "").strip() or _rss_desc(r)
        tags = "".join(
            f"<category>{escape(t)}</category>" for t in (tag_map.get(r["id"]) or ())[:5]
        )
        items.append(
            "<item>"
            f"<title>{escape(r['title'])}</title>"
            f"<link>{escape(link)}</link>"
            f"<guid isPermaLink=\"true\">{escape(link)}</guid>"
            f"<pubDate>{_rfc822(r['created_at'])}</pubDate>"
            f"<description>{escape(desc)}</description>"
            f"{tags}"
            "</item>"
        )

    body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">'
        "<channel>"
        f"<title>{escape(site_title)}</title>"
        f"<link>{escape(base + '/')}</link>"
        f"<description>{escape(config.SITE_SUBTITLE or site_title)}</description>"
        "<language>zh-CN</language>"
        f"<lastBuildDate>{_rfc822(now)}</lastBuildDate>"
        f'<atom:link href="{escape(base + "/rss.xml")}" rel="self" type="application/rss+xml"/>'
        f'<generator>tmp-preview</generator>'
        + "".join(items)
        + "</channel></rss>"
    )
    return Response(
        content=body,
        media_type="application/rss+xml; charset=utf-8",
        headers={"Cache-Control": "public, max-age=120", **NOINDEX},
    )


def _rss_desc(row) -> str:
    """没写简介时给一句有信息量的默认描述。"""
    kind = row["kind"]
    if kind == "link":
        return "外链项目"
    size = row["size_bytes"] or 0
    human = f"{size / 1024 / 1024:.1f} MB" if size >= 1024 * 1024 else f"{max(1, size // 1024)} KB"
    count = row["file_count"] or 0
    exp = row["expires_at"]
    tail = "长期有效" if not exp else f"到期 {_short_day(exp)}"
    return f"{count} 个文件 · {human} · {tail}"


def _rfc822(ts_ms: int) -> str:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return datetime.fromtimestamp(ts_ms / 1000, ZoneInfo(config.TZ_NAME)).strftime(
        "%a, %d %b %Y %H:%M:%S %z"
    )


def _short_day(ts_ms: int) -> str:
    from datetime import datetime
    from zoneinfo import ZoneInfo

    return datetime.fromtimestamp(ts_ms / 1000, ZoneInfo(config.TZ_NAME)).strftime("%m-%d %H:%M")


def _icon_info():
    return branding.payload()


def _base_url(request: Request) -> str:
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}"


@router.api_route("/site-icon", methods=["GET", "HEAD"])
def site_icon():
    """自定义站点图标。没上传过就 404，页面会回落到内置图标。"""
    cur = branding.current()
    if not cur:
        return Response(status_code=404)
    return FileResponse(
        cur["path"],
        media_type=cur["mime"],
        headers={"Cache-Control": "public, max-age=300"},
    )


@router.api_route("/site.webmanifest", methods=["GET", "HEAD"])
def webmanifest():
    """动态 manifest：图标跟着站点图标走，主题色跟着主色走。"""
    cur = branding.current()
    title = get_setting("site_title") or config.SITE_TITLE
    if cur:
        icons = [{"src": cur["url"], "sizes": "any", "type": cur["mime"], "purpose": "any"}]
    else:
        icons = [
            {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"},
        ]
    return JSONResponse(
        {
            "name": title,
            "short_name": title,
            "start_url": "/",
            "display": "standalone",
            "background_color": "#0b0d10",
            "theme_color": theme.palette(theme.current())["accent"],
            "icons": icons,
        },
        media_type="application/manifest+json",
    )


@router.get("/api/meta")
def meta():
    from ..db import db as _db
    with _db() as conn:
        row = conn.execute("SELECT COUNT(*) c FROM projects WHERE status='active'").fetchone()
    return {
        "site_title": get_setting("site_title") or config.SITE_TITLE,
        "subtitle": config.SITE_SUBTITLE,
        "version": config.VERSION,
        "online": row["c"],
        "public_portal": get_setting("public_portal", "0") == "1" or config.PUBLIC_PORTAL,
        "ttl_defaults": defaults.all_defaults(),
        "default_expire_action": get_setting("default_expire_action") or "block",
        # 控制台首屏就要上色，不能等设置页接口；载荷含当前主题插件的全部语义令牌
        "theme": theme.payload(),
        "site_icon": _icon_info(),
        "tags": tagspec.rules(max_per_project=tag_cap(), bar_limit=tag_bar_limit()),
        "title_rule": namerule.rules(),
        "rss": "/rss.xml",
        # 署名信息：前端登录页与设置页「关于」直接用它，别在前端另抄一份
        "project": {
            "name": config.PROJECT_NAME,
            "url": config.PROJECT_URL,
            "author": config.PROJECT_AUTHOR,
            "license": config.PROJECT_LICENSE,
            "skill_guide": config.SKILL_GUIDE_URL,
        },
    }
