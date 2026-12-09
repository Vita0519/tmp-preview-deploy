#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""打包下载（/api/projects/download.zip）回归。

覆盖：
  1. 选中若干个 slug → 一个 zip，里面每个项目一个文件夹，根上有 manifest.json
  2. 外链项目不进包（没有文件），但要在 manifest.links 里留一条
  3. scope=all + 筛选：管理员拿全站，成员只拿自己的
  4. 权限：成员传别人的 slug 会被静默过滤（只剩自己的），一个都不剩就 404
  5. 管理员可以打包成员的项目，且不受项目级 allow_download 限制
  6. 参数：不给 slugs 也不给 scope=all → 400
  7. 未登录 → 401

用法: python tests/check_pack.py [--url http://127.0.0.1:8000]
      [--user admin] [--password 环境变量 ADMIN_PASSWORD]
"""
import argparse
import io
import json
import os
import sys
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_test import Client, check  # noqa: E402
from check_download_scope import upload, make_zip  # noqa: E402

HTML = b"<!doctype html><meta charset=utf-8><h1>pack</h1>"


def pack(c: Client, query: str):
    """返回 (状态码, 响应头, 字节)。"""
    code, hdrs, body = c.fetch_bytes("/api/projects/download.zip?" + query, accept="*/*")
    return code, hdrs, body


def names(body: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        return z.namelist()


def manifest(body: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        return json.loads(z.read("manifest.json"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--user", default=os.environ.get("ADMIN_USER", "admin"))
    ap.add_argument("--password", default=os.environ.get("ADMIN_PASSWORD", "Umami2026!"))
    a = ap.parse_args()

    admin = Client(a.url)
    code, d = admin.login(a.user, a.password)
    check("管理员登录", code == 200, f"{code} {d}")
    if code != 200:
        return 1

    tag = str(int(time.time()))[-6:]
    s_off = f"pk-static-{tag}"
    z_slug = f"pk-zip-{tag}"
    link = f"pk-link-{tag}"
    made: list[str] = []

    code, p = upload(admin, s_off, f"打包-静态-{tag}", extra={"allow_download": "0"})
    check("建静态项目（下载关闭）", code == 200 and p.get("allow_download") is False, f"{code} {p}")
    made.append(s_off)
    code, p = upload(admin, z_slug, f"打包-压缩包-{tag}", files=[("zip", "z.zip", make_zip())])
    check("建压缩包项目", code == 200, code)
    made.append(z_slug)
    code, p = admin.req("POST", "/api/projects/link",
                        {"link_url": "https://example.com/pk", "title": f"打包-外链-{tag}", "slug": link})
    check("建外链项目", code == 200, code)
    made.append(link)

    print("\n[1] 按选中打包")
    code, hdrs, body = pack(admin, f"slugs={s_off},{z_slug},{link}")
    check("返回 zip", code == 200 and hdrs.get("content-type") == "application/zip",
          f"{code} {hdrs.get('content-type')}")
    check("带附件名 projpack-*.zip", "projpack-" in (hdrs.get("content-disposition") or ""),
          hdrs.get("content-disposition"))
    n = names(body)
    check("根上有 manifest.json 与 README.txt", "manifest.json" in n and "README.txt" in n, n[:4])
    check("静态站按 <账号>/<slug>/ 落盘",
          any(x.endswith(f"/{s_off}/index.html") for x in n), [x for x in n if s_off in x])
    # 压缩包落盘时按 slug 命名（zips/<slug>.zip），包里就原样放这一份
    check("压缩包放原 zip",
          any(x.endswith(f"/{z_slug}/{z_slug}.zip") for x in n), [x for x in n if z_slug in x])
    check("外链不建目录", not any(link in x for x in n), [x for x in n if link in x])
    m = manifest(body)
    check("manifest 项目数 = 2", m.get("count") == 2, m.get("count"))
    check("manifest 里有外链记录", any(x["slug"] == link for x in m.get("links", [])), m.get("links"))
    check("manifest 带站点地址", bool(m.get("site")), m.get("site"))

    print("\n[2] 管理员可以打包成员的项目，不受项目级下载开关限制")
    member = f"pkbot{tag}"
    code, d = admin.req("POST", "/api/agents", {"username": member, "password": "pk-pass-1234",
                                                "display_name": f"打包测试-{tag}"})
    check("建成员", code == 200, f"{code} {d}")
    bot = Client(a.url)
    code, _ = bot.login(member, "pk-pass-1234")
    check("成员登录", code == 200, code)
    own = f"pk-own-{tag}"
    code, p = upload(bot, own, f"打包-成员自己的-{tag}", extra={"allow_download": "0"})
    check("成员建项目（下载关闭）", code == 200, code)
    code, _, body = pack(admin, f"slugs={own}")
    check("管理员能打到成员的关下载项目", code == 200 and any(own in x for x in names(body)), code)

    print("\n[3] 成员的权限边界")
    code, _, body = pack(bot, f"slugs={own},{s_off}")
    check("成员自己的项目能打", code == 200, code)
    check("别人的项目被静默过滤", not any(s_off in x for x in names(body)),
          [x for x in names(body) if s_off in x])
    code, _, _ = pack(bot, f"slugs={s_off}")
    check("只剩别人的 → 404", code == 404, code)

    print("\n[4] scope=all 走同一套筛选")
    code, _, body = pack(admin, f"scope=all&agent={member}")
    m = manifest(body)
    check("管理员按成员筛选", code == 200 and m.get("count") == 1, f"{code} {m.get('count')}")
    check("筛出来的就是那个人", all(x["owner"] == member for x in m["projects"]), m["projects"])
    code, _, body = pack(bot, "scope=all")
    m = manifest(body)
    check("成员 scope=all 只有自己的", all(x["owner"] == member for x in m["projects"]), m["projects"])

    print("\n[5] 参数与鉴权")
    code, _, _ = pack(admin, "status=online")
    check("不给 slugs 也不给 scope → 400", code == 400, code)
    anon = Client(a.url)
    code, _, _ = pack(anon, "scope=all")
    check("未登录 → 401", code == 401, code)

    print("\n[清理]")
    for slug in made:
        admin.req("DELETE", f"/api/projects/{slug}", raw=True)
    admin.req("DELETE", f"/api/projects/{own}", raw=True)
    admin.req("DELETE", f"/api/agents/{d['id']}", raw=True)
    check("清理完成", True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
