"""生成 examples/theme-plugin/preview.png（纯标准库，不依赖 Pillow）。

按主题自己的令牌画一张「这款主题长什么样」的示意图：
深色画布 + 两张抬升卡片 + 一条强调色胶囊 + 一段极光渐变。
只用于商店/已安装列表的缩略图，不是设计稿。
"""
import json
import struct
import zlib
from pathlib import Path

W, H = 480, 300
ROOT = Path(__file__).resolve().parents[1]
m = json.loads((ROOT / "examples/theme-plugin/theme.json").read_text(encoding="utf-8"))
v = m["vars"]


def rgb(key, fallback):
    s = str(v.get(key) or fallback).strip().lstrip("#")
    return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4))


BG = rgb("--bg", "#0d1021")
BG2 = rgb("--bg-2", "#12152b")
SUR = rgb("--surface", "#161a30")
SUR2 = rgb("--surface-2", "#1c2040")
INK = rgb("--ink", "#e6e9ff")
ACC = tuple(int(str(m.get("default_accent") or "#2dd4bf").lstrip("#")[i:i + 2], 16) for i in (0, 2, 4))

px = bytearray()
for y in range(H):
    # 画布：上深下浅的纵向渐变 + 左上角一层极光
    t = y / (H - 1)
    row = []
    for x in range(W):
        c = [BG[i] * (1 - t) + BG2[i] * t for i in range(3)]
        d = ((x - 90) ** 2 + (y - 40) ** 2) ** 0.5
        if d < 210:
            k = max(0.0, 1 - d / 210) ** 2 * 0.35
            for i in range(3):
                c[i] = c[i] * (1 - k) + ACC[i] * k
        row.append(bytes(max(0, min(255, int(ch))) for ch in c))
    px += b"\x00" + b"".join(row)


def fill(x0, y0, x1, y1, color, alpha=1.0, radius=10):
    for y in range(max(0, y0), min(H, y1)):
        for x in range(max(0, x0), min(W, x1)):
            # 圆角：四角按半径切掉
            cx = min(max(x, x0 + radius), x1 - 1 - radius)
            cy = min(max(y, y0 + radius), y1 - 1 - radius)
            if (x - cx) ** 2 + (y - cy) ** 2 > radius ** 2:
                continue
            o = y * (W * 3 + 1) + 1 + x * 3
            for i in range(3):
                px[o + i] = int(px[o + i] * (1 - alpha) + color[i] * alpha)


# 两张卡片
fill(36, 128, 232, 264, SUR, 0.96, 12)
fill(248, 128, 444, 264, SUR2, 0.96, 12)
# 卡片上的文字块
for i, w in enumerate((120, 84, 150)):
    fill(56, 152 + i * 18, 56 + w, 158 + i * 18, INK, 0.55 - i * 0.14, 3)
for i, w in enumerate((96, 64, 116)):
    fill(268, 152 + i * 18, 268 + w, 158 + i * 18, INK, 0.34 - i * 0.08, 3)
# 强调色胶囊 + 主按钮
fill(56, 220, 132, 242, ACC, 1.0, 11)
fill(268, 220, 360, 242, ACC, 0.92, 6)
# 顶部一条标题条
fill(36, 40, 210, 52, INK, 0.7, 6)
fill(36, 62, 150, 70, INK, 0.32, 4)


def png(width, height, body):
    def chunk(tag, data):
        c = tag + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    raw = b"".join(body)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


out = ROOT / "examples/theme-plugin/preview.png"
out.write_bytes(png(W, H, [bytes(px)]))
print("写入", out, out.stat().st_size, "bytes")
