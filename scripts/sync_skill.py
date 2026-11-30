"""把仓库里的 skill 包同步到本机已安装的副本（一条命令，替代手工 cp）。

为什么要这个脚本：
    `skills/tmp-preview-agent/` 是「装在哪就用哪」的一份纯拷贝——它不在插件市场，
    没有任何自动更新。仓库发版只改了仓库里的文件，本机副本不会跟着变；
    而 Agent 每次调用走的是本机副本，于是就会出现「站点 3.1.3 / CLI 3.1.2」。

用法：
    python scripts/sync_skill.py            # 覆盖到默认位置 ~/.workbuddy/skills/tmp-preview-agent
    python scripts/sync_skill.py --check    # 只比对，不写；有差异退出码 2（可进 CI / 发版后自检）
    python scripts/sync_skill.py --target D:/somewhere/tmp-preview-agent
    python scripts/sync_skill.py --no-history   # 不留旧版（默认留到 <target>/.history/<时间>/）

只同步「包内该有的」四类东西：NOTICE、SKILL.md、examples/**、scripts/**。
目标目录里独有的文件（LOCAL-NOTES.md、.history/、__pycache__）一律不动——
那是本机自己的东西，覆盖掉就找不回来了。
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "skills" / "tmp-preview-agent"
DEFAULT_TARGET = Path.home() / ".workbuddy" / "skills" / "tmp-preview-agent"
# 包内文件的白名单式遍历：这几个目录/文件才同步
SYNC_DIRS = ("examples", "scripts")
SYNC_FILES = ("NOTICE", "SKILL.md")
SKIP_NAMES = {"__pycache__", ".history", "LOCAL-NOTES.md"}


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def wanted() -> list[Path]:
    """仓库里该同步的相对路径（POSIX 风格，便于跨平台比较）。"""
    out = [Path(n) for n in SYNC_FILES if (SRC / n).is_file()]
    for d in SYNC_DIRS:
        base = SRC / d
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file() and not any(part in SKIP_NAMES for part in p.parts):
                out.append(p.relative_to(SRC))
    return out


def agentctl_version(path: Path) -> str:
    """从 agentctl.py 里读出 VERSION，用来在结尾打印「现在是哪个版本」。"""
    try:
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("VERSION = "):
                return line.split("=", 1)[1].strip().strip('"\'')
    except OSError:
        pass
    return "?"


def plan(target: Path) -> list[tuple[str, Path, Path | None]]:
    """算出每个文件的动作：add（目标没有）/ update（内容不同）/ same（一致）。"""
    rows = []
    for rel in wanted():
        src = SRC / rel
        dst = target / rel
        if not dst.is_file():
            rows.append(("add", src, dst))
        elif sha(src) != sha(dst):
            rows.append(("update", src, dst))
        else:
            rows.append(("same", src, dst))
    return rows


def main() -> int:
    ap = argparse.ArgumentParser(description="把 skill 包同步到本机已安装的副本")
    ap.add_argument("--target", default=str(DEFAULT_TARGET), help="目标目录（默认本机 WorkBuddy 的 skill 目录）")
    ap.add_argument("--check", action="store_true", help="只比对不写；有差异退出码 2")
    ap.add_argument("--no-history", action="store_true", help="不留旧版备份")
    args = ap.parse_args()

    target = Path(args.target).expanduser()
    if not SRC.is_dir():
        print(f"仓库里没有 skill 包：{SRC}", file=sys.stderr)
        return 1

    rows = plan(target)
    todo = [r for r in rows if r[0] != "same"]
    lost = [r[1].relative_to(SRC) for r in todo if r[0] == "update"]

    if args.check:
        if not todo:
            print(f"✅ 已是最新：{target}（{len(rows)} 个文件全部一致）")
            return 0
        print(f"⚠️  {len(todo)}/{len(rows)} 个文件与仓库不一致：{target}")
        for kind, src, dst in todo:
            print(f"   {kind:<6} {src.relative_to(SRC)}")
        print("   同步：python scripts/sync_skill.py"
              + ("" if target == Path(str(DEFAULT_TARGET)).expanduser() else f" --target {target}"))
        return 2

    if not todo:
        print(f"✅ 已是最新：{target}（{len(rows)} 个文件全部一致，未改动）")
        return 0

    target.mkdir(parents=True, exist_ok=True)
    if lost and not args.no_history:
        hist = target / ".history" / time.strftime("%Y%m%d-%H%M%S")
        for rel in lost:
            src_dst = target / rel
            if src_dst.is_file():
                hist_file = hist / rel
                hist_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_dst, hist_file)
        print(f"   旧版已备份到 {hist}")

    for kind, src, dst in todo:
        dst.parent.mkdir(parents=True, exist_ok=True)
        # 按字节拷贝：源文件是 LF，目标也保持 LF；sha 才能与仓库完全一致
        shutil.copyfile(src, dst)
        print(f"   {kind:<6} {src.relative_to(SRC)}")

    # 写完立刻验一遍，别只看「打印成功」就信
    bad = [r[1].relative_to(SRC) for r in plan(target) if r[0] != "same"]
    if bad:
        print(f"❌ 同步后仍不一致：{', '.join(str(b) for b in bad)}", file=sys.stderr)
        return 1

    ver = agentctl_version(target / "scripts" / "agentctl.py")
    print(f"\n✅ 同步完成：{len(todo)} 个文件 → {target}")
    print(f"   CLI 版本：{ver}")
    print(f"   核对：python \"{target / 'scripts' / 'agentctl.py'}\" --version")
    if any(r[0] == "add" for r in todo) and not (target / "LOCAL-NOTES.md").is_file():
        print("   提示：本机安装说明 LOCAL-NOTES.md 不在包里（仓库没有这个文件），"
              "换机器时请一并带走")
    return 0


if __name__ == "__main__":
    sys.exit(main())
