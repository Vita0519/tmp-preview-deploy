#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按 theme.json 的令牌画一张主题预览图（纯标准库，不依赖 Pillow）。

用途：主题作者/索引仓库给自己那套主题生成 preview.png，商店卡片直接用。
画的是「这款主题长什么样」的示意图（画布 + 两张卡片 + 强调色按钮），不是真截图。

库用法：
    from theme_preview import render
    render(theme_dict, "themes/aurora/preview.png")

命令行：
    python scripts/theme_preview.py themes/aurora/theme.json [-o 输出.png]
"""
import argparse
import json
import struct
import sys
import zlib
from pathlib import Path

W, H = 480, 300


def _rgb(value, fallback):
    s = str(value or fallback).strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    try:
        return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4))
    except (ValueError, IndexError):
        return _rgb(fallback, "#000000")


def _png(width, height, raw):
    def chunk(tag, data):
        c = tag + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def render(theme: dict, out: Path) -> Path:
    v = theme.get("vars") or {}
    bg = _rgb(v.get("--bg"), "#0b0d10")
    bg2 = _rgb(v.get("--bg-2"), "#10131a")
    sur = _rgb(v.get("--surface"), "#14171d")
    sur2 = _rgb(v.get("--surface-2"), "#1a1e25")
    ink = _rgb(v.get("--ink"), "#e8eaf0")
    acc = _rgb(theme.get("default_accent"), "#2563eb")

    px = bytearray()
    for y in range(H):
        t = y / (H - 1)
        for x in range(W):
            c = [bg[i] * (1 - t) + bg2[i] * t for i in range(3)]
            d = ((x - 90) ** 2 + (y - 40) ** 2) ** 0.5
            if d < 210:  # 左上角一层强调色余光
                k = max(0.0, 1 - d / 210) ** 2 * 0.35
                for i in range(3):
                    c[i] = c[i] * (1 - k) + acc[i] * k
            px += b"\x00" if x == 0 else b""
            px += bytes(max(0, min(255, int(ch))) for ch in c)

    # 每行开头的 filter 字节必须单独补：上面循环里 x==0 时已经补过
    def fill(x0, y0, x1, y1, color, alpha=1.0, radius=10):
        for y in range(max(0, y0), min(H, y1)):
            for x in range(max(0, x0), min(W, x1)):
                cx = min(max(x, x0 + radius), x1 - 1 - radius)
                cy = min(max(y, y0 + radius), y1 - 1 - radius)
                if (x - cx) ** 2 + (y - cy) ** 2 > radius ** 2:
                    continue
                o = y * (W * 3 + 1) + 1 + x * 3
                for i in range(3):
                    px[o + i] = int(px[o + i] * (1 - alpha) + color[i] * alpha)

    fill(36, 128, 232, 264, sur, 0.96, 12)
    fill(248, 128, 444, 264, sur2, 0.96, 12)
    for i, w in enumerate((120, 84, 150)):
        fill(56, 152 + i * 18, 56 + w, 158 + i * 18, ink, 0.55 - i * 0.14, 3)
    for i, w in enumerate((96, 64, 116)):
        fill(268, 152 + i * 18, 268 + w, 158 + i * 18, ink, 0.34 - i * 0.08, 3)
    fill(56, 220, 132, 242, acc, 1.0, 11)
    fill(268, 220, 360, 242, acc, 0.92, 6)
    fill(36, 40, 210, 52, ink, 0.7, 6)
    fill(36, 62, 150, 70, ink, 0.32, 4)

    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(_png(W, H, bytes(px)))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("theme", help="theme.json 路径")
    ap.add_argument("-o", "--out", default="", help="输出 png（默认同目录 preview.png）")
    args = ap.parse_args()
    src = Path(args.theme)
    theme = json.loads(src.read_text(encoding="utf-8"))
    out = render(theme, Path(args.out) if args.out else src.parent / "preview.png")
    print(f"已写入 {out}（{out.stat().st_size} bytes）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
