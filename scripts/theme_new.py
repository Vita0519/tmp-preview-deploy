#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""主题脚手架：一条命令生成一套能装的主题（theme.json + preview.png + README）。

做法：拿内置 noir / ivory 的整套令牌当底，把中性色（画布 / 容器 / 文字 / 描边）
按主色的色相轻轻染一层，只动色相与饱和度、不动亮度 —— 对比度基本不变，
所以不会出现「换个色相文字就看不清」。语义色（警告 / 危险 / 推荐金）一律不动。

用法:
    python scripts/theme_new.py --id aurora --name 极光 --accent "#2dd4bf" --out themes/aurora
    python scripts/theme_new.py --id linen --name 亚麻 --mode light --accent "#b0724a" --out themes/linen

产出之后：
    1. 改 desc / author；
    2. 想微调就手改 theme.json 里的十六进制值（改完跑 scripts/theme_check.py）；
    3. 把条目加进索引仓库的 index.json。
"""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from theme_preview import render  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BUILTIN = ROOT / "backend" / "app" / "builtin_themes"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
# 语义色不参与染色：它们的含义比「好看」重要
KEEP = ("--warn", "--danger", "--rec", "--scrim", "--tip-", "--toast-", "--skel-", "--select-arrow")


def _hsl(c: str) -> tuple[float, float, float]:
    r, g, b = (int(c[i:i + 2], 16) / 255 for i in (1, 3, 5))
    mx, mn = max(r, g, b), min(r, g, b)
    l = (mx + mn) / 2
    if mx == mn:
        return 0.0, 0.0, l
    d = mx - mn
    s = d / (2 - mx - mn) if l > 0.5 else d / (mx + mn)
    if mx == r:
        h = ((g - b) / d) % 6
    elif mx == g:
        h = (b - r) / d + 2
    else:
        h = (r - g) / d + 4
    return h * 60, s, l


def _hex(h: float, s: float, l: float) -> str:
    s, l = max(0.0, min(1.0, s)), max(0.0, min(1.0, l))

    def f(n: float) -> int:
        k = (n + h / 30) % 12
        a = s * min(l, 1 - l)
        return round(255 * (l - a * max(-1, min(k - 3, 9 - k, 1))))

    return "#%02x%02x%02x" % (f(0), f(8), f(4))


def tint(hex_color: str, hue: float, cap: float) -> str:
    """只把色相拧到 hue、饱和度压到 cap 以内 —— 亮度不动，对比度基本不变。"""
    _, s, l = _hsl(hex_color)
    return _hex(hue, min(s, cap), l)


def build(args) -> dict:
    base_name = "noir" if args.mode == "dark" else "ivory"
    base = json.loads((BUILTIN / f"{base_name}.json").read_text(encoding="utf-8"))
    accent = args.accent.lstrip("#")
    hue, _, _ = _hsl("#" + accent)
    cap = 0.28 if args.mode == "dark" else 0.20
    vars_out: dict[str, str] = {}
    for k, v in base["vars"].items():
        if k.startswith(KEEP) or not re.match(r"^#[0-9a-fA-F]{6}$", str(v)):
            vars_out[k] = v
            continue
        vars_out[k] = tint(str(v), hue, cap)
    vars_out["--scheme"] = args.mode
    return {
        "id": args.id,
        "name": args.name,
        "version": args.version,
        "author": args.author,
        "desc": args.desc or f"{args.name}：以 {args.accent} 为主色的{'深' if args.mode == 'dark' else '浅'}色主题。",
        "mode": args.mode,
        "default_accent": "#" + accent,
        "accents": ["#" + accent],
        "min_version": args.min_version,
        "vars": vars_out,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--id", required=True, help="2-40 位小写字母/数字/连字符")
    ap.add_argument("--name", required=True, help="显示名（40 字以内）")
    ap.add_argument("--mode", default="dark", choices=("dark", "light"))
    ap.add_argument("--accent", default="#2563eb", help="主色，如 #2dd4bf")
    ap.add_argument("--out", required=True, help="输出目录，如 themes/aurora")
    ap.add_argument("--author", default="")
    ap.add_argument("--desc", default="")
    ap.add_argument("--version", default="1.0.0")
    ap.add_argument("--min-version", default="3.2.0", dest="min_version")
    args = ap.parse_args()

    if not ID_RE.match(args.id):
        print("id 必须 2-40 位小写字母/数字/连字符，且以字母或数字开头", file=sys.stderr)
        return 2
    if not re.match(r"^#[0-9a-fA-F]{6}$", args.accent):
        print("--accent 要写成 #rrggbb", file=sys.stderr)
        return 2
    args.accent = args.accent.lower()

    theme = build(args)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "theme.json").write_text(json.dumps(theme, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    render(theme, out / "preview.png")
    (out / "README.md").write_text(
        f"# {theme['name']}\n\n{theme['desc']}\n\n"
        f"- id：`{theme['id']}`\n- 模式：{'深色' if theme['mode'] == 'dark' else '浅色'}\n"
        f"- 主色：`{theme['default_accent']}`\n- 令牌数：{len(theme['vars'])}\n\n"
        "改完 `theme.json` 跑一遍 `python scripts/theme_check.py " + str(out) + "` 再提 PR。\n",
        encoding="utf-8",
    )
    print(f"已生成 {out}/theme.json + preview.png（{len(theme['vars'])} 个令牌）")
    print("下一步：改 desc / author，然后 python scripts/theme_check.py " + str(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
