"""agentctl shares 的提示分支自测（跑真服务 + 真 CLI）。

三种项目：没接入 / 调了接口没开 / 开着且有数据，看提示是否说得对。

用法: .venv/Scripts/python tests/check_cli_shares.py
"""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "skills" / "tmp-preview-agent" / "scripts" / "agentctl.py"
PORT = 8795
BASE = f"http://127.0.0.1:{PORT}"
tmp = Path(tempfile.mkdtemp(prefix="pv-clitip-"))
ENV = {**os.environ, "DATA_DIR": str(tmp), "ADMIN_PASSWORD": "test-pass-123", "COOKIE_SECURE": "0"}
OK, BAD = [], []


def check(name, cond, extra=""):
    (OK if cond else BAD).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else f"  → {extra}"))


def http(path, body=None, key=None, method=None):
    req = urllib.request.Request(
        BASE + path,
        data=None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode()),
        method=method or ("POST" if body is not None else "GET"),
    )
    req.add_header("User-Agent", "Mozilla/5.0 check")
    if not isinstance(body, bytes):
        req.add_header("Content-Type", "application/json")
    if key:
        req.add_header("X-API-Key", key)
        req.add_header("Authorization", f"Bearer {key}")
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read() or b"{}")


def upload(slug, html, key):
    b = "----t"
    body = (
        f'--{b}\r\nContent-Disposition: form-data; name="slug"\r\n\r\n{slug}\r\n'
        f'--{b}\r\nContent-Disposition: form-data; name="title"\r\n\r\n{slug.upper()}\r\n'
        f'--{b}\r\nContent-Disposition: form-data; name="files"; filename="index.html"\r\n'
        f"Content-Type: text/html\r\n\r\n{html}\r\n--{b}--\r\n"
    ).encode()
    req = urllib.request.Request(BASE + "/api/projects", data=body, method="POST")
    req.add_header("Content-Type", f"multipart/form-data; boundary={b}")
    req.add_header("User-Agent", "Mozilla/5.0 check")
    req.add_header("X-API-Key", key)
    req.add_header("Authorization", f"Bearer {key}")
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


srv = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT), "--log-level", "warning"],
    cwd=str(ROOT / "backend"), env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
)
try:
    for _ in range(60):
        try:
            http("/api/health")
            break
        except Exception:
            time.sleep(0.4)
    else:
        raise SystemExit("服务没起来")

    conn = sqlite3.connect(tmp / "db.sqlite3")
    key = conn.execute("SELECT api_key FROM users WHERE role='admin'").fetchone()[0]
    conn.close()

    upload("plain", "<h1>纯静态</h1>", key)
    upload("hint", "<script>fetch('/api/share/hint')</script>", key)
    upload("used", "<script>fetch('/api/share/used')</script>", key)
    http("/api/projects/used", {"share_enabled": True}, key, "PATCH")
    http("/api/share/used", b"hello", key)
    http("/api/projects/hint", {"share_enabled": True}, key, "PATCH")
    http("/api/projects/hint", {"share_enabled": False}, key, "PATCH")

    def cli(slug):
        p = subprocess.run(
            [sys.executable, str(CLI), "shares", slug, "--url", BASE, "--token", key],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        return p.returncode, (p.stdout or "") + (p.stderr or "")

    print("[没接入]")
    code, out = cli("plain")
    check("退出码 0", code == 0, out[-200:])
    check("说「不需要开」", "页面没调 /api/share，不需要开" in out, out[-300:])

    print("[调了接口但没开]")
    code, out = cli("hint")
    check("指出差一个开关", "在调 /api/share，但开关没开" in out, out[-300:])
    check("给出开的口令", "--share --share-ttl" in out, out[-300:])

    print("[开着且有数据]")
    code, out = cli("used")
    check("显示已开启", "已开启" in out, out[-300:])
    check("不再提示要开", "提示：" not in out, out[-300:])
    check("列出 1 条", "1 条" in out, out[-300:])

    print("[--json]")
    p = subprocess.run(
        [sys.executable, str(CLI), "shares", "used", "--url", BASE, "--token", key, "--json"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    d = json.loads(p.stdout.strip().splitlines()[-1])
    d = d.get("data") or d      # 统一外壳：{ok, cmd, data}
    check("json 带 enabled/hint/count", d.get("enabled") is True and d.get("hint") is True and d.get("count") == 1,
          p.stdout[-200:])
finally:
    srv.terminate()
    srv.wait(timeout=10)

print(f"\n通过 {len(OK)}，失败 {len(BAD)}")
sys.exit(1 if BAD else 0)
