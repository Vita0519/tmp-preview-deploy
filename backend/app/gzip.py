"""按内容类型决定要不要 gzip 的中间件。

Starlette 自带的 `GZipMiddleware` 只看大小、不看类型：一张 1 MB 的 PNG 也会被压一遍。
实测（1 MB 随机 PNG）：

    带 gzip   0.131 s / 1048922 B
    不带 gzip 0.040 s / 1048584 B

体积反而大了 338 字节，耗时变成 3.3 倍。这是预览站的主要场景——项目里全是图片、
PDF、zip，压它们纯属白烧 CPU，还可能把已经压过的资源再撑大一点。

这里保留它原来的判定（Accept-Encoding、minimum_size、已有 Content-Encoding、
流式逐块压），只多一条：`Content-Type` 不在可压白名单里就直接放行。

压缩级别默认 6 而不是 9：门户页 1053 KB 实测 level 9 → 47 KB / 14.4 ms，
level 6 → 48 KB / 10.3 ms，省 30% CPU 只多 1 KB。
"""
from __future__ import annotations

import gzip
import io

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# `text/*` 全收；其余按完整类型点名，避免 application/zip、image/png 这类混进来
_EXTRA_TYPES = {
    "application/json",
    "application/javascript",
    "application/x-javascript",
    "application/xml",
    "application/rss+xml",
    "application/atom+xml",
    "application/manifest+json",
    "application/x-www-form-urlencoded",
    "image/svg+xml",
    "font/ttf",
    "font/otf",
}


def compressible(content_type: str) -> bool:
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    if not ctype:
        # 没给类型：宁可压，因为多半是动态响应
        return True
    return ctype.startswith("text/") or ctype in _EXTRA_TYPES


class _Responder:
    def __init__(self, app: ASGIApp, minimum_size: int, compresslevel: int) -> None:
        self.app = app
        self.minimum_size = minimum_size
        self.compresslevel = compresslevel
        self.send: Send = self._unattached
        self.initial_message: Message = {}
        self.started = False
        self.skip = False
        self.buf = io.BytesIO()
        self.file = gzip.GzipFile(mode="wb", fileobj=self.buf, compresslevel=compresslevel)

    @staticmethod
    async def _unattached(message: Message) -> None:
        raise RuntimeError("gzip responder 还没拿到 send 就被调用了")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        self.send = send
        with self.buf, self.file:
            await self.app(scope, receive, self.send_with_gzip)

    async def send_with_gzip(self, message: Message) -> None:
        kind = message["type"]
        if kind == "http.response.start":
            # 先把 start 压着不发：要等第一个 body 才知道大小，也要先看类型
            self.initial_message = message
            headers = Headers(raw=message["headers"])
            self.skip = (
                "content-encoding" in headers
                or not compressible(headers.get("content-type", ""))
            )
            return

        if kind != "http.response.body":
            await self.send(message)
            return

        # 不压 / 上游已经压过：原样转发
        if self.skip:
            if not self.started:
                self.started = True
                await self.send(self.initial_message)
            await self.send(message)
            return

        if not self.started:
            self.started = True
            body = message.get("body", b"")
            more = message.get("more_body", False)
            if len(body) < self.minimum_size and not more:
                # 太小，压了反而更大
                await self.send(self.initial_message)
                await self.send(message)
                return
            headers = MutableHeaders(raw=self.initial_message["headers"])
            headers["Content-Encoding"] = "gzip"
            # 上游自己声明过 Vary 的（门户/预览页按 gzip 与原文两种表示发 ETag）
            # 别再叠一遍，否则会变成 "Accept-Encoding, Accept-Encoding"
            if "accept-encoding" not in (headers.get("vary") or "").lower():
                headers.add_vary_header("Accept-Encoding")
            if not more:
                # 一次性响应：压完还能给出准确的 Content-Length
                self.file.write(body)
                self.file.close()
                body = self.buf.getvalue()
                headers["Content-Length"] = str(len(body))
                message["body"] = body
                await self.send(self.initial_message)
                await self.send(message)
                return
            # 流式响应：删掉 Content-Length，逐块压
            del headers["Content-Length"]
            self.file.write(body)
            message["body"] = self.buf.getvalue()
            self.buf.seek(0)
            self.buf.truncate()
            await self.send(self.initial_message)
            await self.send(message)
            return

        body = message.get("body", b"")
        self.file.write(body)
        if not message.get("more_body", False):
            # 收尾：close() 会把 gzip 尾部和 deflate 缓冲吐出来
            self.file.close()
        message["body"] = self.buf.getvalue()
        self.buf.seek(0)
        self.buf.truncate()
        await self.send(message)


class SmartGZipMiddleware:
    """`GZipMiddleware` 的替代品：只压该压的。

    用法与 Starlette 一致：`app.add_middleware(SmartGZipMiddleware, minimum_size=1024)`。
    """

    def __init__(self, app: ASGIApp, minimum_size: int = 500, compresslevel: int = 6) -> None:
        self.app = app
        self.minimum_size = minimum_size
        self.compresslevel = compresslevel

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            if "gzip" in headers.get("accept-encoding", ""):
                responder = _Responder(self.app, self.minimum_size, self.compresslevel)
                await responder(scope, receive, send)
                return
        await self.app(scope, receive, send)
