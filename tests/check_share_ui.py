"""控制台分享区块的显示逻辑自测（真浏览器）。

三件事：
  1. 没接入的项目，抽屉里只有一行，不摊开；
  2. 点「展开」才出现开关；
  3. 已开启 / 有数据的项目自动摊开；列表上只给接入过的项目摆入口。

用法: .venv/Scripts/python tests/check_share_ui.py
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PORT = 8791
BASE = f"http://127.0.0.1:{PORT}"
tmp = tempfile.mkdtemp(prefix="pv-hintui-")
ENV = {
    **os.environ,
    "DATA_DIR": tmp,
    "ADMIN_PASSWORD": "test-pass-123",
    "COOKIE_SECURE": "0",
}
SHOTS = Path(tempfile.mkdtemp(prefix="pv-shots-"))
OK, BAD = [], []


def check(name, cond, extra=""):
    (OK if cond else BAD).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else f"  → {extra}"))


def call(path, body=None, key=None, method=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data, method=method or ("POST" if data else "GET"))
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "Mozilla/5.0 check")
    if key:
        req.add_header("X-API-Key", key)
        req.add_header("Authorization", f"Bearer {key}")
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read()
        return r.status, (json.loads(raw) if raw[:1] in (b"{", b"[") else raw.decode()), r.headers


def upload(slug, html, key):
    boundary = "----pvtest"
    parts = []
    for k, v in (("slug", slug), ("title", slug.upper())):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n')
    body = "".join(parts).encode()
    body += (
        f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="index.html"\r\n'
        f"Content-Type: text/html\r\n\r\n"
    ).encode() + html.encode() + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(BASE + "/api/projects", data=body, method="POST")
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    req.add_header("User-Agent", "Mozilla/5.0 check")
    req.add_header("X-API-Key", key)
    req.add_header("Authorization", f"Bearer {key}")
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


srv = subprocess.Popen(
    [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT), "--log-level", "warning"],
    cwd=str(ROOT / "backend"),
    env=ENV,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.STDOUT,
)
try:
    for _ in range(60):
        try:
            call("/api/health")
            break
        except Exception:
            time.sleep(0.4)
    else:
        raise SystemExit("服务没起来")

    # 播种：plain（没接入） / hint（页面调了接口但没开） / used（开着且有数据）
    # 管理接口要 Key，直接读库拿（省得再走一遍 setup 流程）
    import sqlite3

    conn = sqlite3.connect(Path(tmp) / "db.sqlite3")
    key = conn.execute("SELECT api_key FROM users WHERE role='admin'").fetchone()[0]
    conn.close()

    upload("plain", "<h1>纯静态页面</h1>", key)
    upload("hint", "<script>fetch('/api/share/hint')</script>", key)
    upload("used", "<script>fetch('/api/share/used')</script>", key)
    call("/api/projects/used", {"share_enabled": True}, key, "PATCH")
    req = urllib.request.Request(BASE + "/api/share/used", data=b"hello", method="POST")
    req.add_header("User-Agent", "Mozilla/5.0 check")
    urllib.request.urlopen(req, timeout=20).read()

    # 浏览器会话：走真登录，拿 pv_sid
    st, _, hdrs = call("/api/auth/login", {"username": "admin", "password": "test-pass-123"})
    raw_cookie = hdrs.get("Set-Cookie") or ""
    sid = raw_cookie.split("pv_sid=")[1].split(";")[0] if "pv_sid=" in raw_cookie else ""
    if not sid:
        raise SystemExit(f"登录没拿到 cookie: {st} {raw_cookie}")

    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        br = pw.chromium.launch(channel="chrome")  # 用本机 Chrome：venv 里的 headless shell 版本对不上
        ctx = br.new_context(viewport={"width": 1440, "height": 900})
        ctx.add_cookies([{"name": "pv_sid", "value": sid, "url": BASE}])
        page = ctx.new_page()
        page.goto(BASE + "/admin/", wait_until="networkidle")
        page.wait_for_timeout(600)

        def filter_to(text):
            """搜索框是内存筛选，没同步到 URL，只能真敲。"""
            page.goto(BASE + "/admin/", wait_until="networkidle")
            inp = page.locator('input[placeholder*="搜索名称"]')
            inp.fill(text)
            page.wait_for_timeout(900)

        def open_first():
            page.locator("tbody tr").first.click()
            page.wait_for_selector(".drawer", timeout=6000)
            page.wait_for_timeout(500)

        def sec_text():
            return page.locator(".section", has_text="分享数据").first.inner_text()

        print("\n[列表入口]")
        rows = page.locator("tbody tr")
        check("列表能读到 3 个项目", rows.count() >= 3, rows.count())
        # 入口只给「接入过」的项目：hint + used 两个，plain 不给
        btns = page.locator('[title^="分享数据"]')
        check("只有接入过的行才有入口", btns.count() == 2, btns.count())
        badged = page.locator("tbody tr", has_text="短链")
        check("已开启的行挂「短链」小标", badged.count() == 1, badged.count())
        page.locator("tbody tr").first.hover()
        page.screenshot(path=str(SHOTS / "share_list.png"))

        print("\n[抽屉 - 没接入]")
        filter_to("plain")
        open_first()
        txt = sec_text()
        check("默认只有一行", "页面调用 /api/share 才需要" in txt, txt[:120])
        check("默认没摊开（看不到开关）", "开启分享存储" not in txt, txt[:200])
        page.locator("button", has_text="展开").first.click()
        page.wait_for_timeout(300)
        check("展开后出现开关", "开启分享存储" in sec_text(), sec_text()[:200])
        page.locator(".drawer-head button").first.click()
        page.wait_for_timeout(400)

        print("\n[抽屉 - 已开启]")
        filter_to("used")
        open_first()
        t3 = sec_text()
        check("已开启 → 自动摊开", "关闭分享存储" in t3, t3[:200])
        check("已开启 → 显示条数", "条数" in t3, t3[:200])
        check("头部显示已开启", "已开启" in t3, t3[:120])
        page.screenshot(path=str(SHOTS / "share_open.png"))
        page.locator(".drawer-head button").first.click()
        page.wait_for_timeout(400)

        print("\n[抽屉 - 调了接口但没开]")
        filter_to("hint")
        open_first()
        t4 = sec_text()
        check("提示调过接口", "页面里调了 /api/share" in t4, t4[:140])
        check("没数据仍保持折叠", "开启分享存储" not in t4, t4[:200])
        page.screenshot(path=str(SHOTS / "share_collapsed.png"))
        page.locator(".drawer-head button").first.click()
        page.wait_for_timeout(400)

        print("\n[列表点入口直接摊开]")
        filter_to("hint")
        page.locator("tbody tr").first.hover()
        page.locator('[title^="分享数据"]').first.click()
        page.wait_for_selector(".drawer", timeout=6000)
        page.wait_for_timeout(600)
        check("从列表进来就摊开", "开启分享存储" in sec_text(), sec_text()[:200])
        br.close()
finally:
    srv.terminate()

print(f"\n通过 {len(OK)}，失败 {len(BAD)}")
sys.exit(1 if BAD else 0)
