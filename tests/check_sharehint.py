"""接入信号自测：部署时扫 /api/share 打标 + 首次写入记时间。

用法: .venv/Scripts/python tests/check_sharehint.py
"""
import os
import sys
import tempfile
from pathlib import Path

tmp = tempfile.mkdtemp(prefix="pv-hint-")
os.environ["DATA_DIR"] = tmp
os.environ["ADMIN_PASSWORD"] = "test-pass-123"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from fastapi.testclient import TestClient  # noqa: E402

from app import sharehint, storage  # noqa: E402
from app.db import db  # noqa: E402
from app.main import app  # noqa: E402

OK, BAD = [], []


def check(name, cond, extra=""):
    (OK if cond else BAD).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else f"  → {extra}"))


def write(slug, rel, text):
    p = storage.project_dir(slug) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


# ---------- 纯函数 ----------
print("[scan_text]")
check("命中 /api/share", sharehint.scan_text("fetch('/api/share/demo')") is True)
check("大小写不敏感", sharehint.scan_text("FETCH('/API/SHARE/x')") is True)
check("拼接成两段的不算（靠首次写入兜底）", sharehint.scan_text("const u='/api/'+'share/'+slug") is False)
check("没调接口不算", sharehint.scan_text("<h1>花艺</h1>") is False)
check("子串命中（宁可多显示，报错只是少个开关）", sharehint.scan_text("/api/shares") is True)

print("[scan_html：贴示例/正文提到都不算调接口]")
check("代码块里的不算",
      sharehint.scan_html("<p>调用方式</p><pre><code>fetch('/api/share/demo')</code></pre>") is False)
check("行内代码不算",
      sharehint.scan_html("<p>接口是 <code>/api/share/&lt;slug&gt;</code></p>") is False)
check("HTML 注释不算", sharehint.scan_html("<!-- 别调 /api/share/x --><h1>hi</h1>") is False)
check("代码块 + 注释都有，仍不算",
      sharehint.scan_html("<pre>/api/share/a</pre><!-- /api/share/b --><p>x</p>") is False)
check("正文提到路径不算（<p> 里）",
      sharehint.scan_html("<p>页面调用 /api/share 才需要开开关</p>") is False)
check("正文提到路径不算（引用块里，share-case 那种）",
      sharehint.scan_html("<blockquote><p>未启用（页面调用 /api/share 才需要）</p></blockquote>") is False)
check("正文里带英文引号、但不在标签里也不算",
      sharehint.scan_html('<p>参数写作 "/api/share"</p>') is False)
check("标题/链接文字里的不算",
      sharehint.scan_html('<h3><a href="/v/doc">接入 /api/share 的方法</a></h3>') is False)
check("真的写在脚本里 → 算",
      sharehint.scan_html("<pre>/api/share/a</pre><script>fetch('/api/share/b')</script>") is True)
check("脚本用双引号也算",
      sharehint.scan_html('<SCRIPT type="module">fetch("/api/share/x")</SCRIPT>') is True)
check("写在标签属性里 → 算",
      sharehint.scan_html('<div data-endpoint="/api/share/demo">x</div>') is True)
check("写在 onclick 里 → 算",
      sharehint.scan_html("<button onclick=\"fetch('/api/share/x')\">存</button>") is True)
check("带属性的 pre/code 也能剥",
      sharehint.scan_html('<pre class="x" data-lang="js"><code class="y">/api/share/z</code></pre>') is False)
check("没闭合的 pre 里那段字不再当执行（只是少个开关）",
      sharehint.scan_html("<pre>fetch('/api/share/z')") is False)

# ---------- 目录扫描 ----------
print("[scan_project]")
write("hit", "index.html", "<script>fetch('/api/share/hit')</script>")
check("入口 HTML 命中", sharehint.scan_project("hit") is True)

write("miss", "index.html", "<h1>纯静态</h1>")
write("miss", "app.js", "console.log(1)")
check("普通站点不命中", sharehint.scan_project("miss") is False)

write("dep", "index.html", "<h1>干净</h1>")
write("dep", "node_modules/lib/api.js", "fetch('/api/share/dep')")
check("node_modules 不算", sharehint.scan_project("dep") is False)

write("bg", "index.html", "<h1>干净</h1>")
write("bg", "bgdata/chunk.js", "fetch('/api/share/bg')")
check("bgdata 不算", sharehint.scan_project("bg") is False)

write("css", "index.html", "<h1>干净</h1>")
write("css", "style.css", "/* /api/share */")
check("样式表不算", sharehint.scan_project("css") is False)

write("doc", "index.html",
      "<h1>接口文档</h1><pre><code>POST /api/share/&lt;slug&gt;</code></pre>"
      "<p>命令行：<code>agentctl shares demo</code></p><!-- /api/share/demo -->")
check("讲接口的文档页不算（这就是 share-case 那种页）", sharehint.scan_project("doc") is False)

write("doc2", "index.html", "<pre>/api/share/a</pre>")
write("doc2", "app.js", "fetch('/api/share/doc2')")
check("页面里的脚本照旧命中", sharehint.scan_project("doc2") is True)

# share-case 的真实形态：整篇讲接口，正文里反复出现路径，但页面自己不调
write("doc3", "index.html",
      "<h1>分享短链案例</h1>"
      "<p>接口：<code>POST /api/share/&lt;slug&gt;</code></p>"
      '<blockquote><p>控制台按信号显示：其余项目收成一行「未启用（页面调用 /api/share 才需要）」。</p></blockquote>'
      "<table><tr><td>GET /api/share/{slug}/{id}</td></tr></table>")
write("doc3", "assets/index-abc.js", "(function(){console.log('style only')})()")
check("整篇讲接口的文档页不算（正文提到路径也不算）", sharehint.scan_project("doc3") is False)

check("项目不存在 → False", sharehint.scan_project("nope-nope") is False)

# ---------- 部署时打标 ----------
print("[上传打标]")
with TestClient(app) as c:
    with db() as conn:
        key = conn.execute("SELECT api_key FROM users WHERE role='admin'").fetchone()["api_key"]
    H = {"Authorization": f"Bearer {key}", "X-API-Key": key}

    def upload(slug, body):
        return c.post(
            "/api/projects",
            data={"slug": slug, "title": slug},
            files={"files": ("index.html", body, "text/html")},
            headers=H,
        )

    r = upload("flower", b"<script>fetch('/api/share/flower')</script>")
    check("上传成功", r.status_code == 200, r.text[:200])
    d = r.json()
    check("响应带 share_hint", d.get("share_hint") is True, d.get("share_hint"))
    check("还没写 → share_used_at 为 0", d.get("share_used_at") == 0, d.get("share_used_at"))
    check("识别到但没开开关", d.get("share_enabled") is False, d.get("share_enabled"))

    r = upload("plain", b"<h1>static</h1>")
    check("纯静态不打标", r.json().get("share_hint") is False, r.json().get("share_hint"))

    # ---------- 首次写入置 used_at ----------
    print("[首次写入]")
    c.patch("/api/projects/flower", json={"share_enabled": True}, headers=H)
    r = c.post("/api/share/flower", content=b'{"a":1}')
    check("写入 200", r.status_code == 200, r.text[:200])
    d = c.get("/api/projects/flower", headers=H).json()
    used1 = d.get("share_used_at") or 0
    check("写入后 share_used_at 有值", used1 > 0, used1)

    c.post("/api/share/flower", content=b'{"a":2}')
    d = c.get("/api/projects/flower", headers=H).json()
    check("第二次写入不改时间", d.get("share_used_at") == used1, (used1, d.get("share_used_at")))

    # 管理端列表也要带上这两个信号，CLI 靠它提示「差一个开关」
    r = c.get("/api/projects/flower/shares", headers=H).json()
    check("列表带 hint", r.get("share_hint") is True, r.get("share_hint"))
    check("列表带 used_at", (r.get("share_used_at") or 0) > 0, r.get("share_used_at"))

    # 没打标但真写了 → 自动补标
    print("[写入兜底打标]")
    upload("blind", "<h1>自己拼字符串</h1>".encode())
    c.patch("/api/projects/blind", json={"share_enabled": True}, headers=H)
    c.post("/api/share/blind", content=b"x")
    d = c.get("/api/projects/blind", headers=H).json()
    check("扫不到但写了 → hint 补上", d.get("share_hint") is True, d.get("share_hint"))
    check("并记下时间", (d.get("share_used_at") or 0) > 0, d.get("share_used_at"))

print(f"\n通过 {len(OK)}，失败 {len(BAD)}")
sys.exit(1 if BAD else 0)
