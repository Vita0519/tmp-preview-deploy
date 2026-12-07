"""Umami 埋点配置：只管「值合不合法、存在哪」。

真正把 `<script>` 拼进页面的是 `pages.analytics_snippet()`，那边只读 `payload()`。

为什么不做成「贴一段任意 script」的通用注入：那等于在设置页开一个存储型 XSS 口子，
任何能进后台的人都能往门户和所有预览页上挂脚本。所以只收两个字段，地址按白名单校验，
注入时再用 `json.dumps` 转义。

两个字段都空 = 关闭（默认）。只填一个 = 保存了但不生效，不会报错——
先贴地址、后要 ID 是常见顺序，不该拦住人。
"""
from __future__ import annotations

import re

from .db import get_setting, set_setting

SCRIPT_MAX = 500

# Umami 后台给的 Website ID 是 UUID 形态，但历史版本也有纯十六进制的，放宽到字母数字加连字符
_ID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
# 允许完整 URL，也允许同源相对路径（`/stats/script.js`，反代绕广告拦截时用）。
# 明确不接受 `//host/x.js` 这种协议相对写法：看着像站内路径、实际会打外站，最容易配错。
_SCRIPT_RE = re.compile(r"^(?:https?://|/(?!/))[^\s\"'<>`\\]+$")

KEY_SCRIPT = "umami_script"
KEY_ID = "umami_id"


def check(script: str, website_id: str) -> tuple[str, str]:
    """校验并规范化两个字段；不合法抛 ValueError，消息里写清哪里不对。"""
    script = (script or "").strip()
    website_id = (website_id or "").strip()
    if not script and not website_id:
        return "", ""
    if script:
        if len(script) > SCRIPT_MAX:
            raise ValueError(f"脚本地址太长了，最多 {SCRIPT_MAX} 个字符")
        if not _SCRIPT_RE.match(script):
            raise ValueError(
                "脚本地址要填完整 URL（https://…）或以 / 开头的站内路径，不能带空格、引号和尖括号"
            )
    if website_id and not _ID_RE.match(website_id):
        raise ValueError("Website ID 只接受字母、数字和连字符，长度 8–64 位")
    return script, website_id


def payload(settings: dict | None = None) -> dict:
    """当前配置。传了 all_settings() 的结果就复用它，省一次开库。"""
    if settings is None:
        script = (get_setting(KEY_SCRIPT) or "").strip()
        website_id = (get_setting(KEY_ID) or "").strip()
    else:
        script = (settings.get(KEY_SCRIPT) or "").strip()
        website_id = (settings.get(KEY_ID) or "").strip()
    return {
        "script": script,
        "website_id": website_id,
        "enabled": bool(script and website_id),
        "max_len": SCRIPT_MAX,
    }


def save(script: str, website_id: str) -> dict:
    """校验后落库；`set_setting` 会顺带清掉门户整页缓存。"""
    script, website_id = check(script, website_id)
    set_setting(KEY_SCRIPT, script)
    set_setting(KEY_ID, website_id)
    return payload()
