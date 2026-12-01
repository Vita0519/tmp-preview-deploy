"""页脚备案信息自测：号码清洗 / 官方代码解析 / 渲染 / 设置接口。

用法: .venv/Scripts/python tests/check_beian.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

tmp = tempfile.mkdtemp(prefix="pv-beian-")
os.environ["DATA_DIR"] = tmp
os.environ["ADMIN_PASSWORD"] = "test-pass-123"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from fastapi.testclient import TestClient  # noqa: E402

from app import beian  # noqa: E402
from app.db import db, init_db, set_setting  # noqa: E402
from app.main import app  # noqa: E402

OK, BAD = [], []


def check(name, cond, extra=""):
    (OK if cond else BAD).append(name)
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else f"  → {extra}"))


ICP = "粤ICP备2024306829号-1"
PSB = "粤公网安备44195002000102号"

print("[号码清洗]")
check("正常 ICP 号原样通过", beian.clean_no(ICP) == ICP, beian.clean_no(ICP))
check("正常公安号原样通过", beian.clean_no(PSB) == PSB)
check("换行/多空格压平", beian.clean_no(" 粤ICP备2024306829号-1 \n ") == ICP)
check("带尖括号的整段丢弃", beian.clean_no("<script>alert(1)</script>") == "")
check("带引号的丢弃", beian.clean_no('粤ICP"备2024号') == "")
check("超长截断到 40 字", len(beian.clean_no("粤ICP备" + "9" * 60 + "号")) <= 40)
check("空值 → 空串", beian.clean_no(None) == "")

print("[公安编号提取]")
check("从号里取出 code", beian.psb_code(PSB) == "44195002000102", beian.psb_code(PSB))
check("没有数字 → 空", beian.psb_code("粤公网安备号") == "")

print("[官方 HTML 解析]")
PSB_HTML = (
    '<a href="https://beian.mps.gov.cn/#/query/webSearch?code=44195002000102"'
    ' rel="noreferrer" target="_blank"><img src="https://beian.mps.gov.cn/img/logo.png"'
    ' style="width:20px"/>' + PSB + "</a>"
)
ICP_HTML = f'<a href="https://beian.miit.gov.cn/" target="_blank">{ICP}</a>'
d = beian.parse_official(PSB_HTML)
check("解析出公安号", d["psb_no"] == PSB, d)
check("解析出 code", d["psb_code"] == "44195002000102", d)
check("解析出 ICP 号", beian.parse_official(ICP_HTML)["icp_no"] == ICP)
d = beian.parse_official(PSB_HTML + "<br>" + ICP_HTML)
check("两段一起也能认出", d["psb_no"] == PSB and d["icp_no"] == ICP, d)
check("乱码文本不硬猜", beian.parse_official("随便一段话")["psb_no"] == "")

print("[链接白名单]")
check("https 放行", beian.link_url("https://a.example/x") == "https://a.example/x")
check("站内相对路径放行", beian.link_url("/privacy") == "/privacy")
check("mailto 放行", beian.link_url("mailto:admin@allfather.top").startswith("mailto:"))
check("javascript: 丢弃", beian.link_url("javascript:alert(1)") == "")
check("data: 丢弃", beian.link_url("data:text/html,<b>x") == "")

print("[渲染]")
init_db()
check("什么都没填 → 空串（不留空行）", beian.html_block() == "")

beian.save({"icp_no": ICP})
html = beian.html_block()
check("只填 ICP：只有一段", html.count("legalink") == 1 and "legal-sep" not in html, html)
check("ICP 链接指向工信部", "https://beian.miit.gov.cn/" in html)
check("新窗口 + noreferrer", 'target="_blank"' in html and "noreferrer" in html)

beian.save({"icp_no": ICP, "psb_no": PSB, "badge": "builtin",
            "links": [{"label": "隐私政策", "url": "/privacy"}]})
html = beian.html_block()
check("三段 + 两个分隔符", html.count("legalink") == 3 and html.count("legal-sep") == 2, html)
check("公安链接带 code 参数", "webSearch?code=44195002000102" in html)
check("显示警徽图标", 'src="/beian-badge.png"' in html)
check("额外链接按白名单渲染", 'href="/privacy"' in html)

beian.save({"icp_no": ICP, "psb_no": PSB, "badge": "none"})
check("选「只留文字」就不出图标", "legalbadge" not in beian.html_block())

beian.save({"icp_no": "<script>alert(1)</script>", "psb_no": PSB})
html = beian.html_block()
check("非法号码被拒，不会漏进 HTML", "<script>" not in html and ICP not in html, html)

print("[设置接口]")
with TestClient(app) as c:
    with db() as conn:
        key = conn.execute("SELECT api_key FROM users WHERE role='admin'").fetchone()["api_key"]
    H = {"Authorization": f"Bearer {key}", "X-API-Key": key}

    r = c.get("/api/settings", headers=H)
    check("GET 带 beian 字段", r.status_code == 200 and "beian" in r.json(), r.text[:200])

    r = c.patch("/api/settings", json={"beian": {
        "icp_no": ICP, "psb_no": PSB, "badge": "builtin",
        "links": [{"label": "隐私政策", "url": "/privacy"}, {"label": "空链接", "url": ""}],
    }}, headers=H)
    d = r.json().get("beian") or {}
    check("PATCH 保存成功", r.status_code == 200 and d.get("icp_no") == ICP, r.text[:300])
    check("自动提取 psb_code", d.get("psb_code") == "44195002000102", d)
    check("空链接被丢掉（1 条剩 1 条）", len(d.get("links") or []) == 1, d.get("links"))
    check("filled 标记为真", d.get("filled") is True, d)

    # 设置页每次保存都会带上整份表单：内容没变就不该再写一条操作日志
    def _beian_events() -> int:
        with db() as conn:
            return conn.execute(
                "SELECT COUNT(*) AS n FROM events WHERE detail LIKE '备案信息：%'"
            ).fetchone()["n"]

    n1 = _beian_events()
    c.patch("/api/settings", json={"beian": {
        "icp_no": ICP, "psb_no": PSB, "badge": "builtin",
        "links": [{"label": "隐私政策", "url": "/privacy"}],
    }}, headers=H)
    check("内容没变不重复记日志", _beian_events() == n1, f"{n1} → {_beian_events()}")
    c.patch("/api/settings", json={"beian": {
        "icp_no": ICP, "psb_no": PSB, "badge": "none",
        "links": [{"label": "隐私政策", "url": "/privacy"}],
    }}, headers=H)
    check("内容变了才记日志", _beian_events() == n1 + 1, f"{n1} → {_beian_events()}")
    # 还原成带图标，后面的渲染断言按 builtin 走
    c.patch("/api/settings", json={"beian": {
        "icp_no": ICP, "psb_no": PSB, "badge": "builtin",
        "links": [{"label": "隐私政策", "url": "/privacy"}],
    }}, headers=H)

    r = c.post("/api/settings/beian/parse", json={"text": PSB_HTML}, headers=H)
    check("解析接口可用", r.status_code == 200 and r.json().get("psb_no") == PSB, r.text[:200])
    r = c.post("/api/settings/beian/parse", json={"text": "一段话"}, headers=H)
    check("认不出 → 422", r.status_code == 422, r.status_code)
    r = c.post("/api/settings/beian/parse", json={"text": ""}, headers=H)
    check("空内容 → 422", r.status_code == 422, r.status_code)

    # 门户：公开后匿名访问，页脚必须出现那一行
    set_setting("public_portal", "1")
    r = c.get("/")
    page = r.text
    check("门户 200", r.status_code == 200, r.status_code)
    check("门户页面含 .legal", '<div class="legal">' in page)
    check("ICP 号出现在页脚", ICP in page)
    check("公安号与 code 都在", PSB in page and "code=44195002000102" in page)
    check("页脚在 Powered by 之后", page.find("Powered by") < page.find('<div class="legal">'))
    check("署名没被吞掉", "Powered by" in page)

    # 清空 → 门户不再出现
    c.patch("/api/settings", json={"beian": {"icp_no": "", "psb_no": ""}}, headers=H)
    page = c.get("/").text
    check("清空后页脚没有这一行", '<div class="legal">' not in page)
    check("清空后也没有空容器残留", 'class="legal"' not in page)

print(f"\n通过 {len(OK)}，失败 {len(BAD)}")
sys.exit(1 if BAD else 0)
