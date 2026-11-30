"""版本落差与 skill 同步脚本自测（不需要站点、不联网）。

用法: .venv/Scripts/python tests/check_version_drift.py
"""
import importlib.util
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "skills" / "tmp-preview-agent" / "scripts" / "agentctl.py"
SYNC = ROOT / "scripts" / "sync_skill.py"

spec = importlib.util.spec_from_file_location("agentctl", CLI)
agentctl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agentctl)

OK, BAD = [], []


def check(name, cond, extra=""):
    (OK if cond else BAD).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else f"  → {extra}"))


print("[版本解析]")
check("3.1.2 → (3,1,2)", agentctl._ver_tuple("3.1.2") == (3, 1, 2), agentctl._ver_tuple("3.1.2"))
check("带 v 前缀也认", agentctl._ver_tuple("v3.1.2") == (3, 1, 2))
check("两段补 0", agentctl._ver_tuple("3.1") == (3, 1, 0), agentctl._ver_tuple("3.1"))
check("预发布只看前三段", agentctl._ver_tuple("3.1.2-rc1") == (3, 1, 2))
check("dev 不是版本号 → None", agentctl._ver_tuple("dev") is None)
check("空值 → None", agentctl._ver_tuple(None) is None)

print("[落差判定]")
real = agentctl.VERSION


def drift_with(cli_ver, site_ver):
    agentctl.VERSION = cli_ver
    try:
        return agentctl.version_drift(site_ver)
    finally:
        agentctl.VERSION = real


check("同版本 → same", drift_with("3.1.2", "3.1.2") == "same")
check("CLI 旧 → cli_older", drift_with("3.1.0", "3.1.2") == "cli_older")
check("CLI 新 → cli_newer", drift_with("3.2.0", "3.1.2") == "cli_newer")
check("站点版本读不到 → unknown", drift_with("3.1.2", None) == "unknown")
check("站点是 dev → unknown", drift_with("3.1.2", "dev") == "unknown")
check("10 > 9（按数字比，不按字符串）", drift_with("3.10.0", "3.9.9") == "cli_newer")

print("[提示文案]")
agentctl.VERSION = "3.1.0"
older = agentctl.drift_line("cli_older", "3.1.2")
agentctl.VERSION = real
check("落后提示带版本与同步办法", "3.1.0" in older and "sync_skill" in older, older)
check("站点旧提示升级站点", "升级站点" in agentctl.drift_line("cli_newer", "3.1.0"))
check("一致时不占屏（空串）", agentctl.drift_line("same", "3.1.2") == "")
check("unknown 说清为什么没法比", "没法比" in agentctl.drift_line("unknown", None))

print("[sync_skill：同步 / 校验 / 保留本机文件]")
tmp = Path(tempfile.mkdtemp(prefix="pv-sync-"))
target = tmp / "skill"
(target / "scripts").mkdir(parents=True)
(target / "LOCAL-NOTES.md").write_text("本机备注\n", encoding="utf-8")
(target / "scripts" / "agentctl.py").write_text('VERSION = "0.0.1"\n', encoding="utf-8")


def run(*args):
    r = subprocess.run([sys.executable, str(SYNC), "--target", str(target), *args],
                       capture_output=True, text=True)
    return r.returncode, r.stdout + r.stderr


code, out = run("--check")
check("同步前 --check 报差异（退出码 2）", code == 2, f"{code} {out[:120]}")

code, out = run()
check("同步成功（退出码 0）", code == 0, out[-300:])
check("覆盖了旧的 agentctl.py",
      'VERSION = "0.0.1"' not in (target / "scripts" / "agentctl.py").read_text(encoding="utf-8"))
check("本机 LOCAL-NOTES.md 没被动", (target / "LOCAL-NOTES.md").read_text(encoding="utf-8") == "本机备注\n")
check("旧版进了 .history/", any((target / ".history").rglob("agentctl.py")), "没有备份")

code, out = run("--check")
check("同步后 --check 通过（退出码 0）", code == 0, f"{code} {out[:200]}")

check("examples/ 也带过去了", (target / "examples" / "pv-share.js").is_file())
check("NOTICE 也在", (target / "NOTICE").is_file())

# 内容被改回旧版 → 应当重新报差异
(target / "NOTICE").write_text("旧版\n", encoding="utf-8")
code, _ = run("--check")
check("有人手改过 → --check 又能发现", code == 2, code)

import shutil  # noqa: E402
shutil.rmtree(tmp, ignore_errors=True)

print(f"\n通过 {len(OK)}，失败 {len(BAD)}")
sys.exit(1 if BAD else 0)
