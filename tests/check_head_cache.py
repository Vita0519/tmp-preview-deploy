#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HEAD 与页面缓存头回归。

覆盖：
  1. 页面类资源 HEAD 状态码与 GET 一致（门户 / 预览页 / 用户页面 / 用户文件 / 清单）
  2. HEAD 只回头不回体，且 Content-Length 与 GET 一致（HEAD 的价值就在元信息）
  3. 失效项目的 HEAD 同样是 302，不被兜成 200
  4. 门户与预览页带 Cache-Control: no-cache（浏览器不许凭启发式规则留旧页面）
  5. HEAD 不计入访问量（发现入口文件时只有 GET 才 bump）
  6. /api/health 接受 HEAD（监控与容器探活常用 HEAD，405 会被判成服务挂了）

用法: python tests/check_head_cache.py [--url http://127.0.0.1:8000]
"""
import argparse
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_test import FAIL, PASS, Client, check, multipart  # noqa: E402

HTML = b"<!doctype html><meta charset=utf-8><h1>head</h1>"
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 2048  # 内容不重要，只用来核对 Content-Length


def _req(c: Client, path: str, method: str = "GET", accept: str = "*/*"):
    """走 Client 的 raw_opener：带上登录 cookie、不跟随重定向（302 要能看见）。

    用裸 urlopen 会默认跟随 302，失效项目的断言就全变成 200 了。
    """
    hdrs = {"User-Agent": "smoke-test", "Accept": accept}
    if c.token:
        hdrs["Authorization"] = "Bearer " + c.token
    req = urllib.request.Request(c.base + path, headers=hdrs, method=method)
    try:
        with c.raw_opener.open(req, timeout=30) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, e.read()


def head(c: Client, path: str):
    """真正的 HEAD：(状态码, 小写响应头, 实际收到的 body 长度)。"""
    code, hdrs, body = _req(c, path, "HEAD")
    return code, hdrs, len(body)


def get(c: Client, path: str, accept: str = "*/*"):
    return _req(c, path, "GET", accept)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default="admin123")
    args = ap.parse_args()

    base = args.url.rstrip("/")
    sfx = str(int(time.time()))[-6:]
    slug = f"head-{sfx}"

    c = Client(base)
    code, _ = c.login(args.user, args.password)
    check("登录", code == 200)
    if code != 200:
        return 1

    body, ct = multipart(
        {"slug": slug, "title": f"HEAD {sfx[-2:]}", "hours": "3"},
        [("files", "index.html", HTML), ("files", "shot.png", PNG)],
    )
    code, _ = c.req("POST", "/api/projects", body, ct=ct, raw=True)
    check("建项目", code == 200)

    print("\n[HEAD 与 GET 一致]")
    for path, label in [
        ("/", "门户首页"),
        (f"/v/{slug}", "预览页"),
        (f"/p/{slug}/", "用户页面根路径"),
        (f"/p/{slug}/index.html", "用户页面入口文件"),
        (f"/p/{slug}/shot.png", "用户静态资源"),
        ("/site.webmanifest", "站点清单"),
        ("/api/health", "健康检查"),
    ]:
        hc, hh, hlen = head(c, path)
        gc, gh, gbody = get(c, path)
        check(f"{label} HEAD=GET", hc == gc, f"HEAD {hc} / GET {gc}")
        check(f"{label} HEAD 无 body", hlen == 0, f"收到 {hlen} 字节")
        if gc == 200:
            clen = hh.get("content-length")
            check(f"{label} 保留 Content-Length", clen is not None and int(clen) > 0, str(clen))

    print("\n[失效链接不冒充 200]")
    hc, hh, _ = head(c, "/v/no-such-project-" + sfx)
    gc, _, _ = get(c, "/v/no-such-project-" + sfx)
    check("失效项目 HEAD 与 GET 同为 302", hc == 302 and gc == 302, f"HEAD {hc} / GET {gc}")

    print("\n[页面缓存头]")
    for path, label in [("/", "门户首页"), (f"/v/{slug}", "预览页")]:
        _, hh, _ = head(c, path)
        check(f"{label} 带 no-cache", hh.get("cache-control", "").strip() == "no-cache",
              hh.get("cache-control"))

    print("\n[HEAD 不虚增访问量]")
    before = c.req("GET", f"/api/projects/{slug}")[1].get("views")
    for _ in range(3):
        head(c, f"/p/{slug}/")
    time.sleep(4)  # views.flush 每 3 秒落库一次
    after = c.req("GET", f"/api/projects/{slug}")[1].get("views")
    check("3 次 HEAD 后 views 不变", before == after, f"{before} → {after}")
    get(c, f"/p/{slug}/", accept="text/html")
    time.sleep(4)
    bumped = c.req("GET", f"/api/projects/{slug}")[1].get("views")
    check("1 次 GET 后 views +1", bumped == (after or 0) + 1, f"{after} → {bumped}")

    c.req("DELETE", f"/api/projects/{slug}")
    code, _, _ = get(c, f"/v/{slug}")
    check("临时项目已清理", code == 302, str(code))

    print(f"\n{len(PASS)}/{len(PASS) + len(FAIL)} 通过")
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
