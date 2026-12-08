#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""HEAD 与页面缓存头回归。

覆盖：
  1. 页面类资源 HEAD 状态码与 GET 一致（门户 / 预览页 / 用户页面 / 用户文件 / 清单）
  2. HEAD 只回头不回体，且 Content-Length 与 GET 一致（HEAD 的价值就在元信息）
  3. 失效项目的 HEAD 同样是 302，不被兜成 200
  4. 页面缓存头分档：预览页永久 `no-cache`；门户匿名档 `public, max-age=0, s-maxage=60`
     （浏览器仍每次校验，只让边缘挡 60 秒）、登录态档 `private`（边缘绝不许缓存）
  5. HEAD 不计入访问量（发现入口文件时只有 GET 才 bump）
  6. /api/health 接受 HEAD（监控与容器探活常用 HEAD，405 会被判成服务挂了）
  7. 门户 ETag：命中回 304（GET/HEAD 都算）、冷渲染后 ETag 不变、内容变了必须回 200、
     登录态页面不给 ETag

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


def _req(c: Client, path: str, method: str = "GET", accept: str = "*/*", extra: dict | None = None):
    """走 Client 的 raw_opener：带上登录 cookie、不跟随重定向（302 要能看见）。

    用裸 urlopen 会默认跟随 302，失效项目的断言就全变成 200 了。
    """
    hdrs = {"User-Agent": "smoke-test", "Accept": accept}
    if c.token:
        hdrs["Authorization"] = "Bearer " + c.token
    hdrs.update(extra or {})
    req = urllib.request.Request(c.base + path, headers=hdrs, method=method)
    try:
        with c.raw_opener.open(req, timeout=30) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, e.read()


def head(c: Client, path: str, extra: dict | None = None):
    """真正的 HEAD：(状态码, 小写响应头, 实际收到的 body 长度)。"""
    code, hdrs, body = _req(c, path, "HEAD", extra=extra)
    return code, hdrs, len(body)


def get(c: Client, path: str, accept: str = "*/*", extra: dict | None = None):
    return _req(c, path, "GET", accept, extra)


def _etag_suite(base: str, admin: Client) -> bool:
    """门户 ETag：匿名 200 带 ETag → 带 If-None-Match 回 304 → 内容变了必须回 200。

    两件容易被写坏的事：
      * 门户缓存只对「匿名 + 无查询参数」生效，所以这里必须用一个**不带凭据**的
        客户端；用登录态打 / 永远是 200 无 ETag（页面本来就因人而异）。
      * ETag 是按最终 HTML 算的，HTML 里只要有一样东西每次都变（比如服务器时间戳），
        ETag 就永远对不上。中间的 22 秒等待就是为了等整页缓存过期、逼一次冷渲染，
        验证「重渲染出来的 HTML 与缓存里那份逐字节相同」。
    """
    anon = Client(base)
    flipped = False
    code, _, _ = _req(anon, "/")
    if code == 302:
        # 门户不公开的环境：临时打开，跑完还原
        cur = admin.req("GET", "/api/settings")[1]
        check("门户可公开访问（测试前置）", not cur.get("public_portal"),
              "public_portal 已经是开的，却仍然 302")
        admin.req("PATCH", "/api/settings", {"public_portal": True})
        flipped = True
        code, _, _ = _req(anon, "/")
    try:
        check("匿名访问门户 200", code == 200, str(code))
        if code != 200:
            return False
        _, hh, _ = _req(anon, "/")
        etag = hh.get("etag", "")
        check("门户带 ETag", etag.startswith('W/"') and etag.endswith('"'), etag)
        check("ETag 配 Vary: Accept-Encoding", "accept-encoding" in hh.get("vary", "").lower(),
              hh.get("vary"))
        if not etag:
            return False

        code2, h2, body = _req(anon, "/", extra={"If-None-Match": etag})
        check("If-None-Match 命中 304", code2 == 304, str(code2))
        check("304 不带 body", len(body) == 0, f"收到 {len(body)} 字节")
        check("304 回同样的 ETag", h2.get("etag") == etag, h2.get("etag"))
        check("304 带上边缘缓存策略", "s-maxage=60" in (h2.get("cache-control") or ""),
              h2.get("cache-control"))

        hc, h3, hlen = head(anon, "/", {"If-None-Match": etag})
        check("HEAD + If-None-Match 也是 304", hc == 304 and hlen == 0, f"{hc} / {hlen} 字节")

        _, lh, _ = _req(admin, "/")
        check("登录态门户不给 ETag", lh.get("etag") is None, lh.get("etag"))
        check("登录态门户是 private（边缘不许缓存）",
              "private" in (lh.get("cache-control") or ""), lh.get("cache-control"))

        time.sleep(22)  # 等 PAGE_TTL（20s）过期，逼一次真正的重渲染
        code4, _, body4 = _req(anon, "/", extra={"If-None-Match": etag})
        check("冷渲染后 ETag 不变（页面里没有每次都变的东西）", code4 == 304,
              f"{code4}，body {len(body4)} 字节")

        old_title = admin.req("GET", "/api/settings")[1].get("site_title") or ""
        admin.req("PATCH", "/api/settings", {"site_title": old_title + " ·etag"})
        time.sleep(2.5)  # 2 秒盲区：这段时间内连库都不开，直接给缓存
        code5, h5, _ = _req(anon, "/", extra={"If-None-Match": etag})
        new_etag = h5.get("etag", "")
        check("内容变了不能回 304", code5 == 200, str(code5))
        check("内容变了 ETag 跟着变", new_etag and new_etag != etag, f"{etag} → {new_etag}")

        admin.req("PATCH", "/api/settings", {"site_title": old_title})
        time.sleep(2.5)
        # 拿**原来那个** ETag 来问：内容改回去了，就该重新命中 304
        code6, h6, _ = _req(anon, "/", extra={"If-None-Match": etag})
        check("改回去后原 ETag 又能 304", code6 == 304 and h6.get("etag") == etag,
              f"{code6} / {h6.get('etag')}")
        return True
    finally:
        if flipped:
            admin.req("PATCH", "/api/settings", {"public_portal": False})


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
    # 预览页任何时候都是 no-cache；门户分两档，这里用登录态客户端（c 带 Bearer）看到的
    # 必须是 private —— 匿名那档在 _etag_suite 里连 ETag 一起验。
    _, ph, _ = head(c, f"/v/{slug}")
    check("预览页 带 no-cache", (ph.get("cache-control") or "").strip() == "no-cache",
          ph.get("cache-control"))
    _, hh, _ = head(c, "/")
    check("登录态门户 带 private", "private" in (hh.get("cache-control") or ""),
          hh.get("cache-control"))
    check("登录态门户 不带 s-maxage", "s-maxage" not in (hh.get("cache-control") or ""),
          hh.get("cache-control"))

    print("\n[门户 ETag / 304]")
    if not _etag_suite(base, c):
        return 1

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
