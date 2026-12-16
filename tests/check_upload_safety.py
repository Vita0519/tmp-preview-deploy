#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""上传安全回归：超限 / 入口不合规 / 并发，都不能丢旧版本，也不能留临时文件。

针对 P0 数据丢失：覆盖更新时新内容超过 MAX_UPLOAD_MB，旧版曾被替换并删除，
413 分支又按 slug 删了一次现网目录 —— 旧版新版一起没。需要实例用较小的上限启动：

    MAX_UPLOAD_MB=1 ADMIN_PASSWORD=xxx uvicorn app.main:app --app-dir backend --port 8010
    python tests/check_upload_safety.py --url http://127.0.0.1:8010 --password xxx

覆盖：
  1. 新建静态项目 v1 正常
  2. 覆盖传超限文件（handler 读到超限）→ 413；旧版页面仍 200 且内容不变；记录 size/entry 不变
  3. 覆盖传超大 Content-Length → 413（中间件不读 body）
  4. 覆盖传 chunked（无 Content-Length）超限 → 413
  5. 多文件缺 index.html 覆盖 → 422；旧版仍在
  6. 正常覆盖 v2 → 生效（内容 / size 更新）
  7. zip 项目覆盖超限 zip → 413；旧 zip 仍可下载且字节一致
  8. 已有静态项目覆盖超限 zip → 413；旧静态页仍在
  9. files + zip 合计超限 → 413；旧版仍在
 10. 同 slug 并发：合法小包 + 超限大包 → 大包 413、小包 200、最终是小包内容
 11. （可选 --data-dir）projects 下无 .tmp-* / .old-* 残留，data/.tmp 里无残留
"""
import argparse
import io
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_test import FAIL, PASS, Client, check, multipart  # noqa: E402

V1 = b'<!doctype html><meta charset=utf-8><h1>upload-safety v1</h1>'
V2 = b'<!doctype html><meta charset=utf-8><h1>upload-safety v2</h1><p>longer than v1</p>'
CSS = b"body{color:#123}"


def big_html(marker: str, size: int) -> bytes:
    head = f'<!doctype html><meta charset=utf-8><h1>{marker}</h1><!--'.encode()
    tail = b"-->"
    return head + b"x" * max(0, size - len(head) - len(tail)) + tail


def make_zip(marker: str, size: int = 0) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        z.writestr("index.html", f"<h1>{marker}</h1>" + "x" * size)
    return buf.getvalue()


def upload(c: Client, fields: dict, files: list[tuple[str, str, bytes]]):
    body, ct = multipart(fields, files)
    return c.req("POST", "/api/projects", body, ct=ct)


def detail(c: Client, slug: str) -> dict:
    code, d = c.req("GET", f"/api/projects/{slug}")
    return d if code == 200 else {}


def page(c: Client, slug: str):
    code, raw = c.req("GET", f"/p/{slug}/", raw=True)
    return code, raw if isinstance(raw, (bytes, bytearray)) else b""


def admin_cookie(c: Client) -> str:
    for ck in c.jar:
        if ck.name == "pv_sid":
            return f"{ck.name}={ck.value}"
    return ""


def chunked_upload(base: str, cookie: str, fields: dict, filename: str, data: bytes, chunk: int = 256 * 1024):
    """Transfer-Encoding: chunked（没有 Content-Length）发 multipart，验证逐块计数。

    服务端超限会立刻回 413 并断开（Connection: close），此时客户端可能还没把 body 发完。
    http.client 会卡在 sendall 上然后收到 RST，所以这里用原始 socket：边发边看有没有
    响应可读，收到响应就停发。
    """
    import socket
    import urllib.parse

    u = urllib.parse.urlsplit(base)
    boundary = "----safetychunk" + uuid.uuid4().hex
    head = b""
    for k, v in fields.items():
        head += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    head += (
        f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="{filename}"\r\n'
        f"Content-Type: text/html\r\n\r\n"
    ).encode()
    body = head + data + f"\r\n--{boundary}--\r\n".encode()

    req_head = (
        f"POST /api/projects HTTP/1.1\r\n"
        f"Host: {u.hostname}:{u.port or 80}\r\n"
        f"Content-Type: multipart/form-data; boundary={boundary}\r\n"
        f"Transfer-Encoding: chunked\r\n"
        f"Cookie: {cookie}\r\n"
        f"User-Agent: safety-test\r\n"
        f"Connection: close\r\n\r\n"
    ).encode()
    sock = socket.create_connection((u.hostname, u.port or 80), timeout=30)
    buf = bytearray()
    got_reply = threading.Event()

    def _reader():
        sock.settimeout(8)
        try:
            while True:
                data_in = sock.recv(65536)
                if not data_in:
                    break
                buf.extend(data_in)
                # 头 + 几十字节错误 JSON 到手就够了（服务端 Connection: close）
                if b"\r\n\r\n" in buf and len(buf) > buf.find(b"\r\n\r\n") + 4 + 20:
                    break
        except (ConnectionResetError, ConnectionAbortedError, socket.timeout, OSError):
            pass
        finally:
            got_reply.set()

    try:
        sock.sendall(req_head)
        reader = threading.Thread(target=_reader, daemon=True)
        reader.start()
        for i in range(0, len(body), chunk):
            if got_reply.is_set():
                break  # 服务端已经回了（超限提前拒），不必发完
            piece = body[i : i + chunk]
            try:
                sock.sendall(f"{len(piece):x}\r\n".encode() + piece + b"\r\n")
            except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
                break  # 服务端提前断开：响应在 buf 里（reader 线程读到了）
        else:
            if not got_reply.is_set():
                try:
                    sock.sendall(b"0\r\n\r\n")
                except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
                    pass
        got_reply.wait(8)
    finally:
        sock.close()
    raw = bytes(buf)
    try:
        status = int(raw.split(b" ", 2)[1])
    except (IndexError, ValueError):
        status = 0
    return status, raw


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default="admin123")
    ap.add_argument("--data-dir", default="", help="实例的 DATA_DIR；给了才检查临时文件残留")
    args = ap.parse_args()

    sfx = uuid.uuid4().hex[:6]
    slug = f"safety-{sfx}"
    zslug = f"safetyz-{sfx}"
    cslug = f"safetyc-{sfx}"
    LIMIT_MB = 1
    HUGE = 4 * 1024 * 1024 + 200 * 1024  # > 项目上限 + 2MB 请求体冗余 → 中间件层就拦
    OVER = int(1.6 * 1024 * 1024)        # 只比项目上限大一点 → handler 暂存阶段拦

    admin = Client(args.url)
    print(f"\n▶ 目标 {args.url}")
    code, d = admin.req("GET", "/api/health")
    check("健康检查", code == 200 and d.get("ok"), str(d))
    code, d = admin.login(args.user, args.password)
    check("管理员登录", code == 200 and d.get("user", {}).get("role") == "admin", str(d)[:120])
    code, d = admin.req("GET", "/api/settings")
    mx = (d.get("runtime") or {}).get("max_upload_mb") if code == 200 else None
    if mx is not None:
        check(f"实例上限 MAX_UPLOAD_MB={LIMIT_MB}（当前 {mx}）", int(mx) == LIMIT_MB, f"当前 {mx}，用 MAX_UPLOAD_MB=1 起实例再跑")

    created = []
    try:
        print("\n[1. 新建静态项目 v1]")
        code, d = upload(admin, {"slug": slug, "title": "上传安全 v1", "hours": "3"},
                         [("files", "index.html", V1), ("files", "style.css", CSS)])
        check("新建成功", code == 200 and d.get("slug") == slug, str(d)[:160])
        created.append(slug)
        base = detail(admin, slug)
        code, body = page(admin, slug)
        check("旧版页面可访问", code == 200 and V1 in body, f"code={code}")

        print("\n[2. 覆盖传超限文件 → 413，旧版不丢]")
        n_over = len(admin.req("GET", f"/api/projects?q={slug}&limit=1")[1].get("items", []))
        code, d = upload(admin, {"slug": slug, "title": "上传安全 v1", "hours": "3"},
                         [("files", "index.html", big_html("too-big", OVER))])
        check("返回 413", code == 413, f"code={code} {str(d)[:120]}")
        check("文案是单项目上限", "超过单项目上限" in str(d.get("detail", "")), str(d)[:120])
        code, body = page(admin, slug)
        check("旧版页面仍 200 且内容未变", code == 200 and V1 in body and b"too-big" not in body, f"code={code}")
        after = detail(admin, slug)
        check("记录未变（size/entry/file_count 一致）",
              after.get("size_bytes") == base.get("size_bytes")
              and after.get("entry") == base.get("entry")
              and after.get("file_count") == base.get("file_count"),
              f"{after.get('size_bytes')}/{after.get('entry')}/{after.get('file_count')} vs "
              f"{base.get('size_bytes')}/{base.get('entry')}/{base.get('file_count')}")

        print("\n[3. 超大 Content-Length → 413（中间件层）]")
        t0 = time.time()
        code, d = upload(admin, {"slug": slug, "title": "上传安全 v1", "hours": "3"},
                         [("files", "index.html", big_html("huge-cl", HUGE))])
        cost = time.time() - t0
        check("返回 413", code == 413, f"code={code}")
        check("也是同一句文案", "超过单项目上限" in str(d.get("detail", "")), str(d)[:120])
        check("很快返回（没等传完）", cost < 10, f"{cost:.1f}s")
        code, body = page(admin, slug)
        check("旧版仍在", code == 200 and V1 in body, f"code={code}")

        print("\n[4. chunked（无 Content-Length）超限 → 413]")
        cookie = admin_cookie(admin)
        code, raw = chunked_upload(args.url, cookie, {"slug": slug, "title": "上传安全 v1", "hours": "3"},
                                   "index.html", big_html("chunked-big", HUGE))
        check("返回 413", code == 413, f"code={code} {raw[:100]!r}")
        code, body = page(admin, slug)
        check("旧版仍在", code == 200 and V1 in body, f"code={code}")

        print("\n[5. 入口不合规（多文件缺 index.html）→ 422]")
        code, d = upload(admin, {"slug": slug, "title": "上传安全 v1", "hours": "3"},
                         [("files", "about.html", b"<h1>about</h1>"), ("files", "x.css", CSS)])
        check("返回 422", code == 422, f"code={code} {str(d)[:120]}")
        code, body = page(admin, slug)
        check("旧版仍在", code == 200 and V1 in body, f"code={code}")

        print("\n[6. 正常覆盖 v2 → 生效]")
        code, d = upload(admin, {"slug": slug, "title": "上传安全 v1", "hours": "3"},
                         [("files", "index.html", V2), ("files", "style.css", CSS)])
        check("覆盖成功", code == 200, str(d)[:160])
        code, body = page(admin, slug)
        check("页面已是 v2", code == 200 and V2 in body and V1 not in body, f"code={code}")
        v2 = detail(admin, slug)
        check("size_bytes 更新", v2.get("size_bytes") != base.get("size_bytes"), str(v2.get("size_bytes")))

        print("\n[7. zip 项目覆盖超限 zip → 413，旧 zip 不丢]")
        z1 = make_zip("zip-v1")
        body_z, ct_z = multipart({"slug": zslug, "title": "上传安全 zip", "hours": "3"},
                                 [("zip", "pack.zip", z1)])
        code, d = admin.req("POST", "/api/projects", body_z, ct=ct_z)
        check("建 zip 项目", code == 200 and d.get("kind") == "zip", str(d)[:160])
        created.append(zslug)
        zbase = detail(admin, zslug)
        code, old_zip = admin.req("GET", f"/download/{zslug}", raw=True)
        check("旧 zip 可下载且一致", code == 200 and old_zip == z1, f"code={code}")
        zbig = make_zip("zip-too-big", OVER)
        body_z, ct_z = multipart({"slug": zslug, "title": "上传安全 zip", "hours": "3"},
                                 [("zip", "pack.zip", zbig)])
        code, d = admin.req("POST", "/api/projects", body_z, ct=ct_z)
        check("超限 zip 返回 413", code == 413, f"code={code} {str(d)[:120]}")
        code, znow = admin.req("GET", f"/download/{zslug}", raw=True)
        check("旧 zip 仍可下载且字节一致", code == 200 and znow == z1, f"code={code} len={len(znow) if isinstance(znow, (bytes, bytearray)) else znow}")
        zafter = detail(admin, zslug)
        check("zip 记录 size 未变", zafter.get("size_bytes") == zbase.get("size_bytes"), f"{zafter.get('size_bytes')} vs {zbase.get('size_bytes')}")

        print("\n[8. 静态项目覆盖超限 zip → 413，旧静态页不丢]")
        body_z, ct_z = multipart({"slug": slug, "title": "上传安全 v1", "hours": "3"},
                                 [("zip", "pack.zip", zbig)])
        code, d = admin.req("POST", "/api/projects", body_z, ct=ct_z)
        check("返回 413", code == 413, f"code={code} {str(d)[:120]}")
        code, body = page(admin, slug)
        check("旧静态页仍是 v2", code == 200 and V2 in body, f"code={code}")
        check("kind 没被改成 zip", detail(admin, slug).get("kind") == "static", str(detail(admin, slug).get("kind")))

        print("\n[9. files + zip 合计超限 → 413]")
        half = OVER // 2 + 64 * 1024
        body_mix, ct_mix = multipart(
            {"slug": slug, "title": "上传安全 v1", "hours": "3"},
            [("files", "index.html", big_html("mix", half)), ("zip", "pack.zip", make_zip("mix", half))],
        )
        code, d = admin.req("POST", "/api/projects", body_mix, ct=ct_mix)
        check("合计超限返回 413", code == 413, f"code={code} {str(d)[:120]}")
        code, body = page(admin, slug)
        check("旧静态页仍是 v2", code == 200 and V2 in body, f"code={code}")

        print("\n[10. 同 slug 并发：合法小包 + 超限大包]")
        code, _d = upload(admin, {"slug": cslug, "title": "上传安全并发", "hours": "3"},
                          [("files", "index.html", V1)])
        check("准备并发项目", code == 200, str(_d)[:120])
        created.append(cslug)
        big_c = Client(args.url)
        big_c.login(args.user, args.password)
        small_c = Client(args.url)
        small_c.login(args.user, args.password)
        res = {}

        def run_big():
            res["big"] = upload(big_c, {"slug": cslug, "title": "上传安全并发", "hours": "3"},
                                [("files", "index.html", big_html("concurrent-big", OVER))])[0]

        def run_small():
            res["small"] = upload(small_c, {"slug": cslug, "title": "上传安全并发", "hours": "3"},
                                  [("files", "index.html", V2)])[0]

        tb, ts = threading.Thread(target=run_big), threading.Thread(target=run_small)
        tb.start(); ts.start(); tb.join(90); ts.join(90)
        check("大包 413", res.get("big") == 413, str(res))
        check("小包 200", res.get("small") == 200, str(res))
        code, body = page(admin, cslug)
        check("最终是小包内容（v2）", code == 200 and V2 in body, f"code={code}")

        print("\n[11. 临时文件残留]")
        if args.data_dir:
            dd = Path(args.data_dir)
            left_proj = [p.name for p in (dd / "projects").glob(".tmp-*")] + [p.name for p in (dd / "projects").glob(".old-*")]
            check("projects 下无 .tmp-* / .old-*", not left_proj, str(left_proj[:4]))
            td = dd / ".tmp"
            check("data/.tmp 目录存在", td.is_dir(), str(td))
            left_tmp = [p.name for p in td.iterdir()] if td.is_dir() else []
            check("data/.tmp 无残留", not left_tmp, str(left_tmp[:4]))
        else:
            print("  - 未传 --data-dir，跳过文件系统断言")
    finally:
        print("\n[清理]")
        for s in created:
            admin.req("DELETE", f"/api/projects/{s}")

    print(f"\n结果：通过 {len(PASS)} / 失败 {len(FAIL)}")
    if FAIL:
        print("失败项：")
        for x in FAIL:
            print("  -", x)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
