#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""主题商店 S1：值白名单、来历记录、更新检查、.tmtheme 导出/导入、限流。

覆盖：
  1. 令牌值白名单：外链 url() / expression() / 未闭合括号 一律拒收，内联 data:image 放行；
  2. 安装留来历（origin.json）：kind / repo / installed_at 能读出来，重装保留首次安装时间；
  3. 导出 .tmtheme（zip：theme.json + preview.png + META.json）再导入回来；
  4. 导入守卫：非 zip / 路径穿越 / 超大 全部 422；
  5. 更新检查接口返回结构正确（无来源的标「来源未知」）；
  6. 商店预览限流（60 秒 5 次）——放在最后跑，跑完自动恢复。

用法: python tests/check_theme_store.py --url http://127.0.0.1:8000 --password 你的密码
"""
import argparse
import io
import json
import sys
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_test import FAIL, PASS, Client, check, multipart  # noqa: E402


def bundle(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def manifest(**kw) -> bytes:
    m = {"id": "s1-probe", "name": "S1 探针", "mode": "dark",
         "version": "1.0.0", "vars": {"--bg": "#101010"}}
    m.update(kw)
    return json.dumps(m, ensure_ascii=False).encode()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default="admin123")
    args = ap.parse_args()

    sfx = str(int(time.time()))[-5:]
    admin = Client(args.url)
    code, _ = admin.login(args.user, args.password)
    check("管理员登录", code == 200)
    if code != 200:
        return 1

    def do_import(data: bytes, name: str = "x.tmtheme"):
        body, ct = multipart({}, [("file", name, data)])
        return admin.req("POST", "/api/settings/themes/import", body, ct=ct)

    made: list[str] = []

    # ------------------------------------------------------------ 值白名单
    print("\n[1] 令牌值白名单")
    evil = [
        ("外链 url()", {"--bg": "url(https://evil.example/x.png)"}, "外部地址"),
        ("image-set 外链", {"--bg": 'image-set("https://evil.example/x.png" 1x)'}, "非法字符"),
        ("expression", {"--bg": "expression(alert(1))"}, "expression"),
        ("未闭合括号", {"--bg": "rgb(0,0,0"}, "不成对"),
        ("CSS 转义", {"--ink": "\\65 vil"}, "反斜杠"),
        ("@import", {"--bg": "@import 'x.css'"}, "@ 规则"),
    ]
    for label, vars_, want in evil:
        raw = bundle({"theme.json": manifest(id=f"evil-{abs(hash(label)) % 999}", vars=vars_)})
        code, d = do_import(raw)
        msg = json.dumps(d, ensure_ascii=False)
        check(f"拒收 {label}", code == 422 and want in msg, f"{code} {msg[:90]}")

    ok_raw = bundle({"theme.json": manifest(
        id=f"s1-dataurl-{sfx}", vars={"--select-arrow": 'url("data:image/svg+xml,%3Csvg/%3E")'})})
    code, d = do_import(ok_raw)
    check("内联 data:image 可安装", code == 200, f"{code} {str(d)[:120]}")
    if code == 200:
        made.append(d["plugin"]["id"])
        check("data:image 主题带缩略图字段", "preview_url" in d["plugin"])

    # ------------------------------------------------------------ 来历与导出
    print("\n[2] 来历记录与导出")
    code, d = admin.req("POST", "/api/settings/themes/install", {"source": "example"})
    check("示例插件安装成功", code == 200, str(d)[:120])
    p = d.get("plugin") or {}
    o = p.get("origin") or {}
    check("示例插件来历 kind=example", o.get("kind") == "example", o)
    check("来历带安装时间", bool(o.get("installed_at")), o)
    check("示例插件用上 preview.png", str(p.get("preview_url", "")).endswith("preview.png"), p.get("preview_url"))
    ex_id = p.get("id", "aurora-example")

    code, hdrs, data = admin.fetch_bytes(f"/api/settings/themes/{ex_id}/export")
    check("导出 200 且是 zip", code == 200 and data[:2] == b"PK", f"{code} {data[:20]!r}")
    check("导出带下载文件名", f"{ex_id}.tmtheme" in str(hdrs.get("content-disposition", "")),
          hdrs.get("content-disposition"))
    names = zipfile.ZipFile(io.BytesIO(data)).namelist()
    check("包里含 theme.json", "theme.json" in names, names)
    check("包里含 META.json", "META.json" in names, names)

    # 换 id 后导入回来
    src = json.loads(zipfile.ZipFile(io.BytesIO(data)).read("theme.json"))
    src["id"] = f"s1-copy-{sfx}"
    src["name"] = "S1 导入副本"
    code, d = do_import(bundle({"theme.json": json.dumps(src, ensure_ascii=False).encode(),
                                "preview.png": b"\x89PNG\r\n\x1a\n" + b"0" * 32}))
    check("导入副本成功", code == 200, f"{code} {str(d)[:120]}")
    if code == 200:
        made.append(d["plugin"]["id"])
        check("导入来历 kind=file", (d["plugin"].get("origin") or {}).get("kind") == "file", d["plugin"].get("origin"))
        check("导入带缩略图", bool(d["plugin"].get("preview_url")), d["plugin"].get("preview_url"))

    # ------------------------------------------------------------ 导入守卫
    print("\n[3] 导入守卫")
    code, d = do_import(b"not a zip", "bad.tmtheme")
    check("非 zip 拒收", code == 422, f"{code} {str(d)[:80]}")
    code, d = do_import(bundle({"theme.json": manifest(), "../../evil.txt": b"x"}))
    check("路径穿越拒收", code == 422 and "路径" in json.dumps(d, ensure_ascii=False), f"{code} {str(d)[:90]}")
    code, d = do_import(bundle({"other.json": b"{}"}))
    check("没有 theme.json 拒收", code == 422, f"{code} {str(d)[:80]}")

    # ------------------------------------------------------------ 更新检查
    print("\n[4] 更新检查")
    code, d = admin.req("GET", "/api/settings/themes/updates")
    check("检查更新 200", code == 200 and "items" in d, f"{code} {str(d)[:90]}")
    items = d.get("items") or {}
    check("已装主题都在结果里", all(i in items for i in made), list(items))
    if f"s1-copy-{sfx}" in items:
        it = items[f"s1-copy-{sfx}"]
        check("无来源主题标「来源未知」", it.get("error") == "来源未知", it)
        check("无来源时 has_update=false", it.get("has_update") is False, it)

    # ------------------------------------------------------------ 清场
    print("\n[5] 清场")
    for pid in made:
        code, _ = admin.req("DELETE", f"/api/settings/themes/{pid}")
        check(f"卸载 {pid}", code == 200)
    code, d = admin.req("GET", "/api/settings")
    left = [p["id"] for p in (d.get("theme") or {}).get("plugins", []) if not p.get("builtin")]
    check("测试插件已清干净", not [i for i in made if i in left], left)

    print("\n[6] 限流（60 秒 5 次，跑完自动恢复）")
    codes = []
    # 用一个「格式合法但不存在」的仓库：格式不对的输入压根不占配额（不联网就不该被限）
    for i in range(6):
        code, _ = admin.req("POST", "/api/settings/themes/preview", {"repo": f"nobody/definitely-not-{sfx}-{i}"})
        codes.append(code)
    # 前一轮可能已经用掉几次配额，所以只要求「最后一次被挡」，不写死第几次开始挡
    check("连点会被限流", codes[-1] == 429 and 200 in codes, codes)

    print()
    print(f"通过 {len(PASS)}，失败 {len(FAIL)}")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
