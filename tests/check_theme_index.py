#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""主题索引（S2）离线自测：解析、三级缓存降级、预览代理守卫、按 id 安装。

不连网：把 theme._http_get 换成假的，专门验「索引坏了商店也不能白屏」这件事。

用法: .venv/Scripts/python.exe tests/check_theme_index.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

tmp = tempfile.mkdtemp(prefix="pv-idx-")
os.environ["DATA_DIR"] = tmp
os.environ["ADMIN_PASSWORD"] = "test-pass-123"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app import config, theme  # noqa: E402
from app.db import init_db  # noqa: E402

init_db()

OK, BAD = [], []


def check(name: str, cond: bool, extra="") -> None:
    (OK if cond else BAD).append(name)
    print(f"  {'✓' if cond else '✗'} {name}{('  → ' + str(extra)) if extra and not cond else ''}")


GOOD = {
    "version": 1,
    "themes": [
        {"id": "aurora", "name": "极光", "author": "vita", "desc": "青绿", "mode": "dark",
         "version": "1.0.0", "accent": "#2dd4bf", "tags": ["深色", "青绿"],
         "repo": "vita/themes", "path": "themes/aurora/theme.json",
         "preview": "themes/aurora/preview.png", "min_version": "3.2.0"},
        {"id": "linen", "name": "亚麻", "mode": "light", "version": "1.0.0",
         "repo": "vita/themes", "path": "themes/linen/theme.json"},
        # 下面两条应当被跳过：id 不合法 / 缺 repo
        {"id": "BAD ID", "name": "坏的", "repo": "vita/themes", "path": "x/theme.json"},
        {"id": "norepo", "name": "没仓库", "path": "x/theme.json"},
        # 重复 id 只留第一条
        {"id": "aurora", "name": "重复", "repo": "vita/themes", "path": "y/theme.json"},
    ],
}

print("[解析]")
items = theme._parse_index(json.dumps(GOOD).encode())
check("只留下合法条目", len(items) == 2, [i["id"] for i in items])
check("id 大小写归一", items[0]["id"] == "aurora")
check("缺 preview 时 preview_url 为空", items[1]["preview_url"] == "", items[1])
check("有 preview 时给出代理地址", "/preview-image?repo=" in items[0]["preview_url"], items[0]["preview_url"])
check("repo 里的 / 被转义", "vita%2Fthemes" in items[0]["preview_url"], items[0]["preview_url"])
check("accent 透传", items[0]["accent"] == "#2dd4bf", items[0].get("accent"))
check("坏 accent 被丢掉", items[1]["accent"] == "", items[1].get("accent"))

for bad_doc, label in (
    (b"not json", "非 JSON"),
    (json.dumps({"themes": []}).encode(), "空数组"),
    (json.dumps({"nope": 1}).encode(), "缺 themes"),
    (json.dumps({"themes": [{"id": "x1", "name": "n", "path": "a"}]}).encode(), "全都不合法"),
):
    try:
        theme._parse_index(bad_doc)
        check(f"{label} 应报错", False, "竟然通过了")
    except ValueError:
        check(f"{label} 报错", True)

print("\n[三级缓存与降级]")
theme.index_urls = lambda: ["https://example.invalid/index.json"]  # type: ignore[assignment]
calls = {"n": 0}


def boom(*a, **k):
    calls["n"] += 1
    raise OSError("网络不通")


real_get = theme._http_get
theme._http_get = boom  # type: ignore[assignment]
d = theme.load_index(force=True)
check("索引取不到不抛异常", isinstance(d, dict) and "items" in d, d)
check("回退到内置精选", d["source"] == "builtin", d["source"])
check("内置精选里有示例插件", any(i["id"] == "aurora-example" for i in d["items"]), d["items"])
check("错误信息能看懂", "网络不通" in d["error"] or "example.invalid" in d["error"], d["error"])

# 造一份磁盘快照，再让网络挂掉 → 应该用快照
theme._write_index_disk(items)
d = theme.load_index(force=True)
check("有磁盘快照时优先用快照", d["source"] == "cache" and len(d["items"]) == 2, (d["source"], len(d["items"])))

# 网络恢复 → 回到 network，并刷新快照
theme._http_get = lambda url, timeout=15: json.dumps(GOOD).encode()  # type: ignore[assignment]
d = theme.load_index(force=True)
check("网络恢复后走 network", d["source"] == "network", d["source"])


print("\n[预览图代理守卫]")
for repo, path, label in (
    ("vita/themes", "../etc/passwd", "路径穿越"),
    ("vita/themes", "", "空路径"),
    ("bad repo!", "a/preview.png", "仓库名不合法"),
):
    try:
        theme.remote_preview(repo, "", path)
        check(f"{label} 拒收", False, "竟然通过了")
    except ValueError:
        check(f"{label} 拒收", True)

theme._http_get = lambda url, timeout=15: b"not a png"  # type: ignore[assignment]
try:
    theme.remote_preview("vita/themes", "", "themes/aurora/preview.png")
    check("非 PNG 拒收", False, "竟然通过了")
except ValueError as e:
    check("非 PNG 拒收", "PNG" in str(e), e)

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64
theme._http_get = lambda url, timeout=15: PNG  # type: ignore[assignment]
got = theme.remote_preview("vita/themes", "", "themes/aurora/preview.png")
check("正常 PNG 能取到", got[:4] == b"\x89PNG")
check("取过一次就落盘缓存", any(theme.PREVIEW_CACHE.glob("*.png")))

print("\n[按 id 安装]")
theme._http_get = lambda url, timeout=15: json.dumps(GOOD).encode()  # type: ignore[assignment]
theme.load_index(force=True)
try:
    theme.install_from_index("nope")
    check("索引里没有的 id 报错", False)
except ValueError as e:
    check("索引里没有的 id 报错", "索引里没有" in str(e), e)

# 示例插件走本地通道，不需要网络：把快照删掉，退到内置精选
theme.INDEX_DISK.unlink(missing_ok=True)
theme._http_get = boom  # type: ignore[assignment]
d = theme.load_index(force=True)
check("没有快照时退回内置精选", d["source"] == "builtin", d["source"])
meta = theme.install_from_index("aurora-example")
check("内置示例能装（离线）", meta["id"] == "aurora-example", meta.get("id"))
theme.uninstall("aurora-example")

theme._http_get = real_get  # type: ignore[assignment]

print()
print(f"通过 {len(OK)}，失败 {len(BAD)}" + (f"（共 {len(OK) + len(BAD)}）" if OK or BAD else ""))
if BAD:
    print("失败项：" + "、".join(BAD))
sys.exit(1 if BAD else 0)
