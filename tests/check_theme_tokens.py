#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""主题令牌 P0 自测：写死的颜色必须收进令牌，且不改变现有观感。

守四条底线：
1. 「推荐」金色族、到期警告渐变都必须是主题令牌（主题能换），默认值与原色一致；
2. 主色上的文字色由对比度算（浅主色自动转深字），不再写死 #fff；
3. 门户与后台页面里不能再出现裸的推荐金（只允许出现在 var() 的兜底位）；
4. 内置四套主题仍能正常加载，`--brand-ink` 与其它主色族一样不许插件写。

用法: .venv/Scripts/python tests/check_theme_tokens.py
"""
import json
import os
import re
import sys
import tempfile
from pathlib import Path

tmp = tempfile.mkdtemp(prefix="pv-tok-")
os.environ["DATA_DIR"] = tmp
os.environ["ADMIN_PASSWORD"] = "test-pass-123"
os.environ["PUBLIC_PORTAL"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from fastapi.testclient import TestClient  # noqa: E402

from app import theme  # noqa: E402
from app.db import init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.security import bootstrap_admin  # noqa: E402

init_db()
bootstrap_admin()

OK, BAD = [], []


def check(name, cond, extra=""):
    (OK if cond else BAD).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else f"  → {extra}"))


REC_TOKENS = {
    "--rec": "#EF9F27",
    "--rec-hover": "#F5B143",
    "--rec-deep": "#BA7517",
    "--rec-edge": "#8a5a06",
    "--rec-ink": "#2b1a00",
    "--rec-ink-soft": "#6b4a0a",
    "--rec-ink-on": "#fff6e2",
    "--rec-rgb": "239,159,39",
}

# ---------------------------------------------------------------- 令牌位
print("[内置主题令牌]")
for pid in ("noir", "ivory"):
    m = theme.builtin_manifests()[pid]
    v = m["vars"]
    missing = [k for k in REC_TOKENS if k not in v]
    wrong = [k for k, want in REC_TOKENS.items() if v.get(k) not in (None, want)]
    check(f"{pid} 含完整推荐金族（8 个）", not missing, missing)
    check(f"{pid} 推荐金默认值不变（视觉零变化）", not wrong, wrong)
    check(f"{pid} 含 --warn-grad", "--warn-grad" in v, v.get("--warn-grad"))
    check(f"{pid} warn-grad 用原来的两个色",
          "fbbf24" in str(v.get("--warn-grad")) and "d97706" in str(v.get("--warn-grad")),
          v.get("--warn-grad"))

check("四套内置主题都能加载", len(theme.builtin_manifests()) == 4, list(theme.builtin_manifests()))
check("老主题不写推荐族也能用（有兜底）",
      "--rec" not in (theme.builtin_manifests()["paper"]["vars"] or {}))

# ---------------------------------------------------------------- 主色上的文字色
print("\n[主色上的文字色]")

check("--brand-ink 属于主色派生族（插件写不了）", "--brand-ink" in theme.BRAND_KEYS)
raw = json.dumps({"id": "x-test", "name": "t", "mode": "dark",
                  "vars": {"--brand-ink": "#ff0000", "--rec": "#111111"}}).encode()
cleaned = theme._manifest_from_raw(raw, "plugin")["vars"]
check("清单里写 --brand-ink 会被丢掉", "--brand-ink" not in cleaned, cleaned)
check("清单里写 --rec 会保留（推荐金可由主题覆盖）", cleaned.get("--rec") == "#111111", cleaned)

# ---------------------------------------------------------------- 值白名单（S1）
print("\n[令牌值白名单]")
# 主题是第三方内容：值能写外链 url() 就等于给每位访客塞了一个外连打点，
# 未闭合的括号/引号还会吞掉 :root 里后续所有令牌。以下用例必须一律拒收。
EVIL = [
    ("--bg", "url(https://evil.example/x.png)"),
    ("--bg", "url(//evil.example/x.png)"),
    ('--bg', 'image-set("https://evil.example/x.png" 1x)'),
    ("--bg", "#fff;background:url(https://e/x)"),
    ("--bg", "expression(alert(1))"),
    ("--bg", "#fff}body{color:red"),
    ("--ink", "\\65 vil"),          # CSS 转义能拼出任意字符
    ("--bg", "@import 'x.css'"),
    ("--bg", "rgb(0,0,0"),          # 未闭合括号会吞掉后面所有令牌
    ("--bg", '#fff"'),              # 未闭合引号同理
]
for key, val in EVIL:
    try:
        theme._manifest_from_raw(
            json.dumps({"id": "evil", "name": "x", "vars": {key: val}}).encode(), "plugin")
        check(f"拒收 {val[:34]!r}", False, "竟然通过了")
    except ValueError:
        check(f"拒收 {val[:34]!r}", True)

# 内联 data:image 是唯一放行的 url()（内置主题的下拉箭头就是这种）
try:
    kept = theme._manifest_from_raw(json.dumps({
        "id": "data-ok", "name": "x",
        "vars": {"--select-arrow": 'url("data:image/svg+xml,%3Csvg/%3E")'},
    }).encode(), "plugin")["vars"]
    check("内联 data:image 仍可安装", "--select-arrow" in kept, kept)
except ValueError as e:
    check("内联 data:image 仍可安装", False, str(e))

# 合法写法不能被误伤：内置四套 + 示例插件全部要过
for label, path in [("内置四套", None)] + [
        (p.stem, p) for p in sorted((ROOT / "backend/app/builtin_themes").glob("*.json"))]:
    try:
        if path is None:
            continue
        theme._manifest_from_raw(path.read_bytes(), "builtin")
        check(f"{label} 通过白名单", True)
    except ValueError as e:
        check(f"{label} 通过白名单", False, str(e))
try:
    theme._manifest_from_raw((ROOT / "examples/theme-plugin/theme.json").read_bytes(), "example")
    check("示例插件通过白名单", True)
except ValueError as e:
    check("示例插件通过白名单", False, str(e))


for accent, want in (("#2563eb", "#ffffff"), ("#94a3b8", theme.INK_ON_LIGHT), ("#f8fafc", theme.INK_ON_LIGHT)):
    got = theme.on_accent(accent)
    check(f"{accent} → 文字色 {want}", got == want, got)

for accent in ("#2563eb", "#94a3b8", "#94a3b8", "#f43f5e", "#10b981", "#64748b", "#eab308"):
    brand = theme.readable(accent, "dark")
    ratio = theme.contrast(brand, theme.on_accent(brand))
    check(f"{accent} 主色与文字对比度 ≥4.5（{ratio:.2f}）", ratio >= 4.5, ratio)

check("palette 带 ink 字段", "ink" in theme.palette("#2563eb"))
css = theme.css_vars("#2563eb")
check("css_vars 输出 --brand-ink", "--brand-ink:" in css, css[:120])

# ---------------------------------------------------------------- 页面里没有裸色
print("\n[页面与样式表]")
pages = (ROOT / "backend/app/pages.py").read_text(encoding="utf-8")
css_admin = (ROOT / "frontend/src/styles.css").read_text(encoding="utf-8")

BARE = re.compile(r"(?:background|color|border(?:-[a-z]+)?-color)\s*:\s*#[EFef]F9F27|#BA7517|#BA7517")

for label, text in (("门户 pages.py", pages), ("后台 styles.css", css_admin)):
    # 去掉 var(--x, 兜底) 之后还剩下的推荐金才算写死
    stripped = re.sub(r"var\(\s*--[a-z0-9-]+\s*,[^()]*\)", "VAR", text)
    leftover = re.findall(r"#(?:EF9F27|ef9f27|F5B143|f5b143|BA7517|ba7517|8a5a06|fff6e2|2b1a00|6b4a0a)", stripped)
    check(f"{label} 推荐金不再写死", not leftover, leftover[:6])

check("门户推荐卡片用 var(--rec", "var(--rec,#EF9F27)" in pages, "")
check("门户光晕用 --rec-rgb", "rgba(var(--rec-rgb,239,159,39)" in pages)
check("门户警告条用 --warn-grad", "var(--warn-grad,linear-gradient(180deg,#fbbf24,#d97706))" in pages)
check("门户主按钮文字用 --brand-ink", "color:var(--brand-ink,#fff)" in pages)
check("后台主按钮文字用 --brand-ink", "var(--brand-ink, #fff)" in css_admin)
check("后台兜底 hover 不再是青绿", "#27847c" not in css_admin)

# ---------------------------------------------------------------- 接口契约
print("\n[接口契约]")
c = TestClient(app)
r = c.post("/api/auth/login", json={"username": "admin", "password": "test-pass-123"})
check("管理员登录", r.status_code == 200, r.text[:120])
meta = c.get("/api/meta").json()
t = meta.get("theme") or {}
check("/api/meta 主题带 ink", bool(t.get("ink")), t)
check("/api/meta 令牌含推荐族", all(k in (t.get("vars") or {}) for k in REC_TOKENS),
      [k for k in REC_TOKENS if k not in (t.get("vars") or {})])

html = c.get("/portal").text
check("门户 :root 注入 --rec", "--rec:#EF9F27" in html.replace(" ", ""), html[:80])
check("门户 :root 注入 --rec-rgb", "--rec-rgb:239,159,39" in html.replace(" ", ""))
check("门户 :root 注入 --brand-ink", "--brand-ink:" in html)

print()
total = len(OK) + len(BAD)
print(f"通过 {len(OK)}，失败 {len(BAD)}" + (f"（共 {total}）" if total else ""))
if BAD:
    print("失败项：" + "、".join(BAD))
sys.exit(1 if BAD else 0)
