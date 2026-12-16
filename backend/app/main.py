"""FastAPI 入口：API + 访客页 + 构建后的 SPA 同端口托管。

Copyright (C) 2026 vita0519 · AGPL-3.0-only（见仓库根目录 LICENSE / NOTICE）
"""
import asyncio
import mimetypes
import re
import tempfile
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import cleanup, config, storage, tagspec, views, autobackup
from .db import init_db
from .gzip import SmartGZipMiddleware
from .limits import BodyLimitMiddleware
from .routers import agents, auth, collections, events, projects, public, settings, share, transfer
from .security import bootstrap_admin

# 图标与清单文件的 MIME：Python 的 mimetypes 还不认识 webmanifest
mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("image/x-icon", ".ico")
mimetypes.add_type("image/png", ".png")

STOP = asyncio.Event()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 临时文件统一落数据卷（multipart spool / zip 上传 / 备份恢复的 mkdtemp）：
    # 默认 tempfile 目录在容器里是 /tmp（可写层，不是卷），一次大上传就能把容器写满。
    try:
        config.TMP_DIR.mkdir(parents=True, exist_ok=True)
        tempfile.tempdir = str(config.TMP_DIR)
    except OSError as exc:
        print(f"[boot] 临时目录不可用 {config.TMP_DIR}: {exc}（回落系统 temp）", flush=True)
    init_db()
    bootstrap_admin()
    stale = storage.cleanup_stale_tmp()
    if stale:
        print(f"[boot] 清理上次残留的临时目录 {stale} 个", flush=True)
    stale_tmp = storage.cleanup_stale_tempdir()
    if stale_tmp:
        print(f"[boot] 清理上次残留的临时文件 {stale_tmp} 个", flush=True)
    stop = asyncio.Event()
    tasks = [
        asyncio.create_task(cleanup.flush_loop(stop)),
        asyncio.create_task(cleanup.sweep_loop(stop)),
        asyncio.create_task(autobackup.loop(stop)),
    ]
    print(f"[boot] data={config.DATA_DIR} static={config.DIST_DIR} tmp={tempfile.gettempdir()}", flush=True)
    try:
        yield
    finally:
        stop.set()
        for t in tasks:
            t.cancel()
        try:
            views.flush()
        except Exception as exc:
            print(f"[shutdown] flush failed: {exc}", flush=True)


app = FastAPI(title="tmp-preview", version=config.VERSION, lifespan=lifespan, docs_url=None, redoc_url=None)
# 只压文本类的：图片 / 视频 / zip 压了又慢又可能更大（见 app/gzip.py 顶部的实测）
app.add_middleware(SmartGZipMiddleware, minimum_size=1024)


class _HeadNoBody:
    """HEAD 只要响应头，不要 body。

    FastAPI 的 `@router.get` 不会像 Starlette 的 `Route` 那样自动带上 HEAD，
    所以页面路由显式写了 `methods=["GET", "HEAD"]`；但 Starlette 的 Response
    在 HEAD 下照样把 body 发出去（不合 RFC）。这里统一在 ASGI 层把 body 帧
    换成空帧，`Content-Length` 保持跟 GET 一致——HEAD 的用处就是拿元信息，
    长度丢了等于没修。CDN 校验、可用性监控、链接检查器大量依赖 HEAD。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") != "HEAD":
            return await self.app(scope, receive, send)

        async def send_without_body(message):
            if message["type"] == "http.response.body":
                if message.get("more_body"):
                    return  # 还有后续分片，先吞掉，等最后一帧再收尾
                await send({"type": "http.response.body", "body": b"", "more_body": False})
                return
            await send(message)

        await self.app(scope, receive, send_without_body)


app.add_middleware(_HeadNoBody)

# 上传请求体硬上限：超限在接收过程中就掐掉（413），不等 Starlette 把整个 multipart 收完
# 再进 handler 判大小。文案与 handler 里 413 的一致。
app.add_middleware(
    BodyLimitMiddleware,
    max_bytes=config.MAX_BODY_BYTES,
    detail=f"超过单项目上限 {config.MAX_UPLOAD_MB}MB",
)

app.include_router(auth.router)
app.include_router(collections.router)
app.include_router(projects.router)
app.include_router(agents.router)
app.include_router(settings.router)
app.include_router(transfer.router)
app.include_router(events.router)
app.include_router(share.router)
app.include_router(public.router)


# 健康检查要接 HEAD：监控与容器探活常用 HEAD，405 会被判成「服务挂了」。
@app.api_route("/api/health", methods=["GET", "HEAD"])
async def health():
    return {"ok": True, "service": "tmp-preview", "version": config.VERSION}


@app.exception_handler(tagspec.TagError)
async def tag_error_handler(request: Request, exc: tagspec.TagError):
    """标签不合规一律 422，detail 是给人看的一句中文，前端直接 toast。"""
    return JSONResponse(status_code=422, content={"detail": str(exc)})


_assets = config.DIST_DIR / "assets"

# Vite 产出的文件名带内容 hash（index-a1b2c3d4.js），内容一变名字就变，
# 可以放心 immutable。万一用了没带 hash 的文件，退回 1 小时，别让改版后的人吃旧代码。
_HASHED_NAME = re.compile(
    r"[-.][0-9a-zA-Z_-]{8,}\.(?:js|mjs|css|woff2?|ttf|otf|eot|png|jpe?g|gif|svg|webp|avif|mp4|webm|ico)$",
    re.I,
)


class _Assets(StaticFiles):
    """给 /assets 补 Cache-Control。

    Starlette 的 StaticFiles 只发 ETag + Last-Modified，一句 Cache-Control 都没有，
    于是每次进后台都要对所有 css/js 发一轮 304 往返。带上 hash 的产物不需要这个过程。
    """

    async def get_response(self, path: str, scope):
        resp = await super().get_response(path, scope)
        if resp.status_code in (200, 304):
            hashed = bool(_HASHED_NAME.search(path.rsplit("/", 1)[-1]))
            resp.headers["Cache-Control"] = (
                "public, max-age=31536000, immutable" if hashed else "public, max-age=3600"
            )
        return resp


if _assets.is_dir():
    app.mount("/assets", _Assets(directory=str(_assets)), name="assets")
_fav = config.DIST_DIR / "favicon.svg"
if _fav.is_file():
    @app.api_route("/favicon.svg", methods=["GET", "HEAD"])
    async def favicon():
        return FileResponse(_fav)


@app.get("/{full_path:path}")
async def spa(full_path: str, request: Request):
    """非 API 路径一律交给前端路由；构建产物不存在时给出提示。

    这里**故意不支持 HEAD**：它是兜底路由，任何 GET 匹配不到的路径都会落到这儿。
    给它加上 HEAD，`HEAD /api/health`、`HEAD /download/<slug>` 这类本该 405 的请求
    就会被兜成「200 + index.html」，比 405 更容易误导监控和链接检查器。
    """
    index = config.DIST_DIR / "index.html"
    if not index.is_file():
        return HTMLResponse(
            "<h1 style='font-family:system-ui;padding:40px'>前端尚未构建</h1>"
            "<p style='font-family:system-ui;padding:0 40px;color:#8b93a3'>"
            "本地开发：<code>cd frontend &amp;&amp; npm run dev</code><br>"
            "生产：<code>docker compose up -d --build</code></p>",
            status_code=503,
        )
    # v2.6.0：后台搬到 /admin，老书签 /logs /settings /agents /login 301 过去
    head = full_path.split("/", 1)[0]
    if head in ("login", "logs", "agents", "settings"):
        from fastapi.responses import RedirectResponse
        q = request.url.query
        return RedirectResponse("/admin/" + full_path + (f"?{q}" if q else ""), status_code=301)
    if full_path:
        candidate = (config.DIST_DIR / full_path).resolve()
        if config.DIST_DIR in candidate.parents and candidate.is_file():
            return FileResponse(candidate)
    return FileResponse(index, headers={"Cache-Control": "no-cache"})
