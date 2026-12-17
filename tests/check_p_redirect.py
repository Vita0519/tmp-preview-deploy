#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""预览根地址的规范跳转：`/p/<slug>` 和子目录 index 补尾斜杠。

修复背景：相对路径按地址栏 URL 的目录部分解析。`/p/<slug>`（没有尾斜杠）以前直接
200 出页面，页面里的 `assets/a.js`、`works/x.html`、`fetch('data.json')` 会被解析到
`/p/` 下面 404；带壳 `/v/<slug>` 的 iframe 指向 `/p/<slug>/index.html`，所以只有裸地址坏。

覆盖：
  1. 多文件（根 index.html）：`/p/<slug>` → 302 `/p/<slug>/`，保留 query、no-store；
     `/p/<slug>/` 与 `/p/<slug>/index.html` 仍 200；子文件 200
  2. 单文件 `report.html`：`/p/<slug>` → 302 `/p/<slug>/`；`/p/<slug>/` 返回该文件
  3. 子目录 index：`/p/<slug>/about` → 302 `/p/<slug>/about/`；带斜杠 200
  4. 嵌套入口（单文件 `dir/nested.html`）：`/p/<slug>` 与 `/p/<slug>/` 都 302 到文件地址
  5. 外壳 `/v/<slug>`：iframe 与新窗口地址都是目录地址，不再带 index.html / report.html
  6. 权限/失效不泄露：private 匿名仍 404 不跳转；外链项目仍 302 到目标站

用法：python tests/check_p_redirect.py [--url http://127.0.0.1:8000 --password xxx]
"""
import argparse
import re
import sys
import time
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_test import FAIL, PASS, Client, check, multipart  # noqa: E402

HTML_IDX = b'<!doctype html><meta charset=utf-8><h1>PVREDIR-INDEX</h1><script src="./assets/app.js"></script>'
HTML_APP = b"console.log('PVREDIR-APP');"
HTML_ABOUT = b'<!doctype html><meta charset=utf-8><h1>PVREDIR-ABOUT</h1>'
HTML_WORK = b'<!doctype html><meta charset=utf-8><h1>PVREDIR-WORK</h1>'
HTML_REPORT = b'<!doctype html><meta charset=utf-8><h1>PVREDIR-REPORT</h1>'
HTML_NESTED = b'<!doctype html><meta charset=utf-8><h1>PVREDIR-NESTED</h1>'
HTML_PRIV = b'<!doctype html><meta charset=utf-8><h1>PVREDIR-PRIV</h1>'


def upload(c: Client, fields: dict, files: list[tuple[str, str, bytes]]):
    body, ct = multipart(fields, files)
    return c.req("POST", "/api/projects", body, ct=ct)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default="admin123")
    args = ap.parse_args()

    sfx = uuid.uuid4().hex[:6]
    admin = Client(args.url)
    print(f"\n▶ 目标 {args.url}")
    code, d = admin.login(args.user, args.password)
    check("管理员登录", code == 200 and d.get("user", {}).get("role") == "admin", str(d)[:120])

    created = []
    try:
        # ---------- 1. 多文件（根 index.html）----------
        print("\n[1] 多文件：/p/<slug> → 302 /p/<slug>/")
        slug = f"pr-idx-{sfx}"
        code, d = upload(admin, {"slug": slug, "title": "重定向多文件", "hours": "3"}, [
            ("files", "index.html", HTML_IDX),
            ("files", "assets/app.js", HTML_APP),
            ("files", "about/index.html", HTML_ABOUT),
            ("files", "works/work-01.html", HTML_WORK),
        ])
        created.append(slug)
        check("上传成功", code == 200, str(d)[:120])

        code, hdrs, _ = admin.fetch_bytes(f"/p/{slug}")
        check("裸 /p/<slug> 返回 302", code == 302, f"code={code}")
        check("Location = /p/<slug>/", hdrs.get("location") == f"/p/{slug}/", hdrs.get("location"))
        check("跳转带 no-store", "no-store" in (hdrs.get("cache-control") or ""), hdrs.get("cache-control"))

        code, hdrs, _ = admin.fetch_bytes(f"/p/{slug}?x=1&y=2")
        check("query 保留", code == 302 and hdrs.get("location") == f"/p/{slug}/?x=1&y=2", hdrs.get("location"))

        code, _, body = admin.fetch(f"/p/{slug}/")
        check("/p/<slug>/ 仍 200 且返回入口", code == 200 and "PVREDIR-INDEX" in body, f"code={code}")
        code, _, body = admin.fetch(f"/p/{slug}/index.html")
        check("/p/<slug>/index.html 仍 200", code == 200 and "PVREDIR-INDEX" in body, f"code={code}")
        code, _, body = admin.fetch(f"/p/{slug}/works/work-01.html")
        check("子文件 200", code == 200 and "PVREDIR-WORK" in body, f"code={code}")

        print("\n[2] 外壳 /v/<slug>：不再把 index.html 写进地址")
        code, _, shell = admin.fetch(f"/v/{slug}")
        m = re.search(r'<iframe[^>]*src="([^"]+)"', shell)
        isrc = m.group(1) if m else ""
        check("iframe src = /p/<slug>/", code == 200 and isrc == f"/p/{slug}/", f"code={code} src={isrc!r}")
        check("iframe 地址不含 index.html", "index.html" not in isrc, isrc)
        check("新窗口按钮也用目录地址", f"window.open('/p/{slug}/'" in shell, "未找到 window.open")

        code, hdrs, _ = admin.fetch_bytes(f"/v/{slug}/")
        check("/v/<slug>/ 302 到 /v/<slug>", code == 302 and hdrs.get("location") == f"/v/{slug}",
              f"{code} {hdrs.get('location')}")
        check("/v/ 跳转带 no-store", "no-store" in (hdrs.get("cache-control") or ""), hdrs.get("cache-control"))
        code, hdrs, _ = admin.fetch_bytes(f"/v/{slug}/?x=1&y=2")
        check("/v/ 跳转保留 query", code == 302 and hdrs.get("location") == f"/v/{slug}?x=1&y=2",
              hdrs.get("location"))
        with admin.opener.open(urllib.request.Request(
                f"{admin.base}/v/{slug}/", headers={"Accept": "text/html"}), timeout=30) as r:
            final_url = r.geturl()
            final_body = r.read().decode("utf-8", "replace")
        check("/v/<slug>/ 跟跳后是预览外壳，不是控制台 SPA",
              final_url == f"{admin.base}/v/{slug}" and f'src="/p/{slug}/"' in final_body
              and "pv-first-bg" not in final_body,
              f"url={final_url}")

        print("\n[3] /p/<slug>/about → 302 /p/<slug>/about/")
        code, hdrs, _ = admin.fetch_bytes(f"/p/{slug}/about")
        check("无尾斜杠子目录 302", code == 302 and hdrs.get("location") == f"/p/{slug}/about/", f"{code} {hdrs.get('location')}")
        check("子目录跳转带 no-store", "no-store" in (hdrs.get("cache-control") or ""), hdrs.get("cache-control"))
        code, _, body = admin.fetch(f"/p/{slug}/about/")
        check("带斜杠子目录 200", code == 200 and "PVREDIR-ABOUT" in body, f"code={code}")

        # ---------- 2. 单文件 report.html ----------
        print("\n[4] 单文件 report.html：目录地址照样返回它")
        slug1 = f"pr-one-{sfx}"
        code, _d = upload(admin, {"slug": slug1, "title": "重定向单文件", "hours": "3"},
                          [("files", "report.html", HTML_REPORT)])
        created.append(slug1)
        check("上传成功", code == 200, str(_d)[:120])
        code, hdrs, _ = admin.fetch_bytes(f"/p/{slug1}")
        check("裸根 302 → /p/<slug>/", code == 302 and hdrs.get("location") == f"/p/{slug1}/", f"{code} {hdrs.get('location')}")
        code, _, body = admin.fetch(f"/p/{slug1}/")
        check("/p/<slug>/ 返回 report.html", code == 200 and "PVREDIR-REPORT" in body, f"code={code}")
        code, _, shell = admin.fetch(f"/v/{slug1}")
        m = re.search(r'<iframe[^>]*src="([^"]+)"', shell)
        isrc = m.group(1) if m else ""
        check("单文件 iframe 也用目录地址", isrc == f"/p/{slug1}/", isrc)

        # ---------- 3. 嵌套入口（单文件 dir/nested.html）----------
        print("\n[5] 嵌套入口：/p/<slug>/ 与裸根都跳到文件地址")
        slug2 = f"pr-nest-{sfx}"
        code, _d = upload(admin, {"slug": slug2, "title": "重定向嵌套", "hours": "3"},
                          [("files", "dir/nested.html", HTML_NESTED)])
        created.append(slug2)
        check("上传成功", code == 200, str(_d)[:120])
        expect = f"/p/{slug2}/dir/nested.html"
        for path, label in ((f"/p/{slug2}", "裸根"), (f"/p/{slug2}/", "目录根")):
            code, hdrs, _ = admin.fetch_bytes(path)
            check(f"{label} 302 → {expect}", code == 302 and hdrs.get("location") == expect, f"{code} {hdrs.get('location')}")
        code, _, body = admin.fetch(expect)
        check("嵌套入口文件 200", code == 200 and "PVREDIR-NESTED" in body, f"code={code}")

        # ---------- 4. 权限与失效 ----------
        print("\n[6] private 匿名不跳转、不泄露；外链仍跳目标站")
        slug3 = f"pr-priv-{sfx}"
        code, _d = upload(admin, {"slug": slug3, "title": "重定向私有", "hours": "3", "visibility": "private"},
                          [("files", "index.html", HTML_PRIV)])
        created.append(slug3)
        check("私有项目上传成功", code == 200 and _d.get("visibility") == "private", str(_d)[:120])
        anon = Client(args.url)
        for path in (f"/p/{slug3}", f"/p/{slug3}/"):
            code, loc, body = anon.fetch(path)
            check(f"匿名 {path} 不 302 到 /p/* 且无内容",
                  code == 404 and not loc.startswith(f"/p/{slug3}") and "PVREDIR-PRIV" not in body,
                  f"code={code} loc={loc}")

        slug4 = f"pr-link-{sfx}"
        code, _d = admin.req("POST", "/api/projects/link", {
            "slug": slug4, "title": "重定向外链", "link_url": "https://example.com/demo",
            "hours": "1", "visibility": "link",
        })
        created.append(slug4)
        check("外链项目创建", code == 200, str(_d)[:120])
        for path in (f"/p/{slug4}", f"/p/{slug4}/"):
            code, hdrs, _ = admin.fetch_bytes(path)
            check(f"外链 {path} 仍 302 到目标站",
                  code == 302 and hdrs.get("location") == "https://example.com/demo",
                  f"{code} {hdrs.get('location')}")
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
