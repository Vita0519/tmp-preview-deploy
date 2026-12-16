"""请求体硬上限（纯 ASGI 中间件）。

为什么不能只在 handler 里比大小：FastAPI 的 `await request.form()` 会把整个 multipart
收完（Starlette 把文件部件 spool 进临时文件）才轮到 handler。等它发现超限，1 GB 已经
落完盘了；而且落点是 tempfile 默认目录（容器里是 /tmp 可写层，不是数据卷）。

这里做两件事：
  1. Content-Length 已经超了 → 一个字节都不读，直接 413；
  2. 没带 Content-Length（chunked）或头不可信 → 包住 receive 逐块累计，超限立刻抛
     BodyTooLarge 并回 413，不等传完。

响应格式跟 FastAPI 的 HTTPException 一致（`{"detail": ...}`），前端 / CLI 拿到的
文案跟 handler 里抛的 413 是同一句。
"""
from __future__ import annotations

import asyncio
import json
import time

from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class BodyTooLarge(Exception):
    """请求体在接收过程中超过了上限；由中间件捕获并回 413。"""


class BodyLimitMiddleware:
    # 拒掉之后最多再读掉这么多请求体（丢弃不存），让客户端能把 413 读完而不是吃到 RST。
    DRAIN_BYTES = 8 * 1024 * 1024
    DRAIN_SECONDS = 2.0

    def __init__(self, app: ASGIApp, max_bytes: int, detail: str):
        self.app = app
        self.max_bytes = int(max_bytes)
        self.detail = detail

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or self.max_bytes <= 0:
            return await self.app(scope, receive, send)

        headers = Headers(scope=scope)
        cl_raw = (headers.get("content-length") or "").strip()
        content_length = int(cl_raw) if cl_raw.isdigit() else None
        if content_length is not None and content_length > self.max_bytes:
            await self._reject(send)
            await self._drain(receive, content_length, 0)
            await self._finish_reject(send)
            return

        seen = 0

        async def counting_receive() -> Message:
            nonlocal seen
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body") or b"")
                if seen > self.max_bytes:
                    raise BodyTooLarge()
            return message

        started = False

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, tracking_send)
        except BodyTooLarge:
            # 还没开始响应才能改成 413；已经发了响应头（理论上不会走到）就让它断掉
            if started:
                raise
            await self._reject(send)
            await self._drain(receive, content_length, seen)
            await self._finish_reject(send)

    async def _reject(self, send: Send) -> None:
        """先只发响应头和正文，但**不结束响应**（more_body=True）。

        为什么要留个尾巴：uvicorn 在响应一完成且 Connection: close 时就立刻关连接；
        此时若请求体还没读完，内核会回 RST，客户端（Windows 上先 sendall 再读的 urllib）
        会把 413 一起丢掉，只看到 ConnectionReset。所以先别让响应完成，等下面的
        `_finish_reject` 在 drain 之后收尾。
        """
        body = json.dumps({"detail": self.detail}, ensure_ascii=False).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii")),
                    (b"connection", b"close"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body, "more_body": True})

    async def _finish_reject(self, send: Send) -> None:
        try:
            await send({"type": "http.response.body", "body": b"", "more_body": False})
        except Exception:  # noqa: BLE001 - 连接可能已经被客户端关了
            pass

    async def _drain(self, receive: Receive, content_length: int | None, seen: int) -> None:
        """把剩下的请求体读掉丢弃，再关连接。

        不读就直接 close：内核里还有没读的数据时 TCP 会发 RST，客户端（Windows 上
        urllib 这种先 sendall 再读的）会把刚发出的 413 一起丢掉，只看到 ConnectionReset。
        这里最多丢 DRAIN_BYTES / DRAIN_SECONDS，远超这个量的连接仍然直接断。
        """
        remaining = None if content_length is None else max(0, content_length - seen)
        budget = self.DRAIN_BYTES
        deadline = time.monotonic() + self.DRAIN_SECONDS
        while budget > 0 and time.monotonic() < deadline:
            if remaining is not None and remaining <= 0:
                return
            try:
                message = await asyncio.wait_for(receive(), timeout=0.35)
            except Exception:  # noqa: BLE001 - 断开 / 超时都只是停止 drain
                return
            if message["type"] != "http.request":
                return
            chunk = message.get("body") or b""
            budget -= len(chunk)
            if remaining is not None:
                remaining -= len(chunk)
            if not message.get("more_body", False):
                return
