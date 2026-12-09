#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下载开关的作用范围回归（3.7.3 起的语义）。

规则：
  1. 新建静态项目默认「不开放下载」（表单不传 allow_download 就是关）
  2. 静态站保留开关：打开后整包 / 单文件都能下，关掉就 403
  3. 压缩包项目维持原样：上传即开放，/download 直接可下
  4. 外链项目恒为关闭：建的时候写 0，PATCH 传了也忽略（连 updated_at 都不动），
     批量「开放下载」把它计入 skipped 而不是静默成功

用法: python tests/check_download_scope.py [--url http://127.0.0.1:8000]
      [--user admin] [--password 环境变量 ADMIN_PASSWORD]
"""
import argparse
import io
import json
import os
import sys
import time
import urllib.request
import uuid
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_test import Client, check  # noqa: E402


def multipart(fields: dict, files: list[tuple[str, str, bytes]]):
    """自己拼 multipart，避免依赖 smoke_test 里那个返回形状不同的版本。"""
    boundary = "----dl" + uuid.uuid4().hex
    buf = io.BytesIO()
    for k, v in fields.items():
        buf.write(f"--{boundary}\r\n".encode())
        buf.write(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode())
        buf.write(str(v).encode("utf-8"))
        buf.write(b"\r\n")
    for field, name, data in files:
        buf.write(f"--{boundary}\r\n".encode())
        buf.write(
            f'Content-Disposition: form-data; name="{field}"; filename="{name}"\r\n'.encode()
        )
        buf.write(b"Content-Type: application/octet-stream\r\n\r\n")
        buf.write(data)
        buf.write(b"\r\n")
    buf.write(f"--{boundary}--\r\n".encode())
    return buf.getvalue(), f"multipart/form-data; boundary={boundary}"


def make_zip() -> bytes:
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("index.html", "<!doctype html><h1>z</h1>")
    return raw.getvalue()


def upload(c: Client, slug: str, title: str, *, files=None, extra=None):
    files = files if files is not None else [("files", "index.html", b"<!doctype html><h1>s</h1>")]
    fields = {"slug": slug, "title": title, "visibility": "link", "hours": "24"}
    fields.update(extra or {})
    body, ct = multipart(fields, files)
    return c.req("POST", "/api/projects", body, ct=ct)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--user", default=os.environ.get("ADMIN_USER", "admin"))
    ap.add_argument("--password", default=os.environ.get("ADMIN_PASSWORD", "Umami2026!"))
    a = ap.parse_args()

    c = Client(a.url)
    code, d = c.login(a.user, a.password)
    check("管理员登录", code == 200, f"{code} {d}")
    if code != 200:
        return 1

    tag = str(int(time.time()))[-6:]
    s_off, s_on, z, link = f"dl-off-{tag}", f"dl-on-{tag}", f"dl-zip-{tag}", f"dl-link-{tag}"
    made: list[str] = []

    print("\n[1] 静态站默认关闭下载")
    code, p = upload(c, s_off, f"下载开关-默认-{tag}")
    check("上传静态项目", code == 200, f"{code} {p}")
    made.append(s_off)
    check("不传 allow_download → 关闭", p.get("allow_download") is False, p.get("allow_download"))
    code, _ = c.req("GET", f"/download/{s_off}", raw=True)
    check("关着下载 → /download 403", code == 403, code)

    print("\n[2] 静态站开关有效")
    code, p = upload(c, s_on, f"下载开关-显式开-{tag}", extra={"allow_download": "1"})
    check("显式 allow_download=1 → 开放", p.get("allow_download") is True, p.get("allow_download"))
    made.append(s_on)
    code, _ = c.req("GET", f"/download/{s_on}", raw=True)
    check("开放后 /download 200", code == 200, code)
    code, p = c.req("PATCH", f"/api/projects/{s_on}", {"allow_download": False})
    check("PATCH 关闭下载", code == 200 and p.get("allow_download") is False, f"{code} {p.get('allow_download')}")
    code, _ = c.req("GET", f"/download/{s_on}", raw=True)
    check("关闭后 /download 403", code == 403, code)
    code, p = c.req("PATCH", f"/api/projects/{s_on}", {"allow_download": True})
    check("PATCH 再打开", code == 200 and p.get("allow_download") is True, f"{code} {p.get('allow_download')}")

    print("\n[3] 压缩包维持现状（上传即开放）")
    code, p = upload(c, z, f"下载开关-压缩包-{tag}", files=[("zip", "z.zip", make_zip())])
    check("上传 zip 项目", code == 200, f"{code} {p}")
    made.append(z)
    check("zip 项目 allow_download=True", p.get("allow_download") is True, p.get("allow_download"))
    code, _ = c.req("GET", f"/download/{z}", raw=True)
    check("zip /download 200", code == 200, code)

    print("\n[4] 外链恒不可下载")
    code, p = c.req(
        "POST",
        "/api/projects/link",
        {"link_url": "https://example.com/x", "title": f"下载开关-外链-{tag}", "slug": link},
    )
    check("建外链项目", code == 200, f"{code} {p}")
    made.append(link)
    check("外链 allow_download=False", p.get("allow_download") is False, p.get("allow_download"))

    before = p.get("updated_at")
    code, p2 = c.req("PATCH", f"/api/projects/{link}", {"allow_download": True})
    check("PATCH 外链下载 → 忽略不报错", code == 200, f"{code} {p2}")
    check("外链仍为 False", p2.get("allow_download") is False, p2.get("allow_download"))
    check("外链 updated_at 未被白改", p2.get("updated_at") == before, f"{before} -> {p2.get('updated_at')}")

    code, loc, _ = c.fetch(f"/download/{link}", accept="*/*")
    check("外链 /download 不改语义（302 跳目标站）", code == 302 and "example.com" in loc, f"{code} {loc}")

    print("\n[5] 批量开放下载跳过外链")
    code, body = c.req(
        "POST",
        "/api/projects/bulk",
        {"slugs": [s_off, link], "action": "allow_download"},
    )
    check("批量执行成功", code == 200 and body.get("done") == 1, f"{code} {body}")
    check("外链计入 skipped", body.get("skipped") == 1, body)
    code, p = c.req("GET", f"/api/projects/{s_off}")
    check("静态站被打开", p.get("allow_download") is True, p.get("allow_download"))
    code, p = c.req("GET", f"/api/projects/{link}")
    check("外链保持关闭", p.get("allow_download") is False, p.get("allow_download"))

    print("\n[清理]")
    for slug in made:
        code, _ = c.req("DELETE", f"/api/projects/{slug}", raw=True)
        check(f"删除 {slug}", code in (200, 204), code)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
