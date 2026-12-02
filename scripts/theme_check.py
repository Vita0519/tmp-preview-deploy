#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""主题与索引校验：提交 PR 前跑一遍，CI 里也跑这一条。

用法:
    python scripts/theme_check.py themes/aurora          # 校验一套主题目录
    python scripts/theme_check.py themes/aurora/theme.json
    python scripts/theme_check.py .                      # 校验索引仓库（有 index.json 时）
    python scripts/theme_check.py --index other.json

校验内容：
  · theme.json 能过站点的白名单（外链 url()、expression、未闭合括号等一律拒）；
  · id / name / mode / default_accent / version 齐全且合法；
  · 有 preview.png（≤256KB，PNG）；
  · 索引：每条都有 id + repo + path，id 不重复，能和本地目录对上；
  · 令牌里不写 --brand-* 族（那是站点按主色实时派生的，写了也会被丢掉）。
"""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app import theme as th  # noqa: E402

OK, BAD = [], []


def ok(msg: str) -> None:
    OK.append(msg)
    print(f"  \u2713 {msg}")


def bad(msg: str) -> None:
    BAD.append(msg)
    print(f"  \u2717 {msg}")


def check_theme_dir(d: Path, label: str = "") -> dict | None:
    label = label or str(d)
    print(f"\n[{label}]")
    f = d / "theme.json"
    if not f.is_file():
        bad(f"{label}：没有 theme.json")
        return None
    try:
        m = th._manifest_from_raw(f.read_bytes(), "check")
    except ValueError as e:
        bad(f"{label}：清单不合法 → {e}")
        return None
    ok(f"{label}：清单合法（{len(m['vars'])} 个令牌，{m['mode']}）")

    brand = [k for k in (json.loads(f.read_text(encoding="utf-8")).get("vars") or {}) if k in th.BRAND_KEYS]
    if brand:
        bad(f"{label}：写了主色派生族 {brand}（会被丢掉，建议删掉）")
    else:
        ok(f"{label}：没有写 --brand-* 族")

    p = d / "preview.png"
    if not p.is_file():
        bad(f"{label}：缺 preview.png（商店卡片会退回合成色块）")
    elif p.stat().st_size > th.PREVIEW_MAX:
        bad(f"{label}：preview.png 超过 {th.PREVIEW_MAX // 1024}KB")
    elif p.read_bytes()[:4] != b"\x89PNG":
        bad(f"{label}：preview.png 不是 PNG")
    else:
        ok(f"{label}：preview.png {p.stat().st_size // 1024}KB")

    if m.get("min_version") and th._vtuple(m["min_version"]) > th._vtuple(_site_version()):
        bad(f"{label}：min_version {m['min_version']} 高于站点版本 {_site_version()}")
    return m


def _site_version() -> str:
    try:
        return (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "0.0.0"


def check_index(path: Path, root: Path | None) -> None:
    print(f"\n[索引 {path}]")
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        bad(f"index.json 读不了：{e}")
        return
    themes = doc.get("themes") if isinstance(doc, dict) else doc
    if not isinstance(themes, list) or not themes:
        bad("index.json 缺少 themes 数组")
        return
    ok(f"index.json 有 {len(themes)} 条")
    ids: set[str] = set()
    for i, t in enumerate(themes):
        tag = f"第 {i + 1} 条"
        if not isinstance(t, dict):
            bad(f"{tag}：不是对象")
            continue
        pid = str(t.get("id") or "").strip().lower()
        if not re.match(r"^[a-z0-9][a-z0-9-]{1,39}$", pid):
            bad(f"{tag}：id 不合法（{pid!r}）")
            continue
        if pid in ids:
            bad(f"{tag}：id 重复（{pid}）")
        ids.add(pid)
        repo = str(t.get("repo") or "")
        path_in = str(t.get("path") or "")
        if not re.match(r"^[\w.-]+/[\w.-]+$", repo):
            bad(f"{pid}：repo 要写成 owner/repo")
        if not path_in.endswith("theme.json"):
            bad(f"{pid}：path 应指向 theme.json（现在 {path_in!r}）")
        for k in ("name", "version", "desc"):
            if not str(t.get(k) or "").strip():
                bad(f"{pid}：缺 {k}")
        if not isinstance(t.get("tags") or [], list):
            bad(f"{pid}：tags 应为数组")
        pv = str(t.get("preview") or "")
        if not pv:
            bad(f"{pid}：缺 preview（商店卡片会退回合成色块）")
    if not BAD:
        ok("索引字段全部合规")

    if root is None:
        return
    print(f"\n[索引条目对本地目录 {root}]")
    for t in themes:
        if not isinstance(t, dict):
            continue
        pid = str(t.get("id") or "")
        p = str(t.get("path") or "")
        f = root / p
        if not f.is_file():
            bad(f"{pid}：{p} 不存在")
            continue
        m = check_theme_dir(f.parent, pid)
        pv = str(t.get("preview") or "")
        if pv and not (root / pv).is_file():
            bad(f"{pid}：preview 指向的 {pv} 不存在")
        if m and str(t.get("version") or "") != str(m.get("version") or ""):
            bad(f"{pid}：索引写 v{t.get('version')}，theme.json 是 v{m.get('version')}")
        if m and str(t.get("mode") or "") and t.get("mode") != m.get("mode"):
            bad(f"{pid}：索引 mode={t.get('mode')}，theme.json 是 {m.get('mode')}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path", nargs="?", default=".", help="主题目录 / theme.json / 索引仓库根目录")
    ap.add_argument("--index", default="", help="显式指定 index.json（配合 --root）")
    ap.add_argument("--root", default="", help="索引里 path 相对哪个目录")
    args = ap.parse_args()

    p = Path(args.path)
    if args.index:
        check_index(Path(args.index), Path(args.root) if args.root else None)
    elif p.is_file() and p.name == "index.json":
        check_index(p, p.parent)
    elif p.is_file():
        check_theme_dir(p.parent, p.name)
    elif (p / "index.json").is_file():
        check_index(p / "index.json", p)
    elif (p / "theme.json").is_file():
        check_theme_dir(p)
    else:
        bad(f"{p} 下既没有 theme.json 也没有 index.json")
        return 2

    print()
    print(f"通过 {len(OK)}，失败 {len(BAD)}")
    if BAD:
        print("失败项：")
        for b in BAD:
            print("  - " + b)
    return 1 if BAD else 0


if __name__ == "__main__":
    sys.exit(main())
