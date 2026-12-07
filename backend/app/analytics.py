"""Umami 埋点配置：只管「值合不合法、存在哪」。

真正把 `<script>` 拼进页面的是 `pages.analytics_snippet()`，那边只读 `payload()`。

为什么不做成「贴一段任意 script」的通用注入：那等于在设置页开一个存储型 XSS 口子，
任何能进后台的人都能往门户和所有预览页上挂脚本。所以只收一个地址和一个 ID，
地址按白名单校验，注入时再用 `json.dumps` 转义。

三个字段：开关（`umami_enabled`）+ 脚本地址 + Website ID。

为什么要单独一个开关：先填地址、后拿 ID 是常见顺序，用户中途离开是常态；
有了开关，「保存了但不注入」才是明确意图，而不是靠「字段没填齐」去猜。
所以 `enabled` 是开关状态，`active` 才是「真的会注入」——
开关开着但字段没填齐时 `active` 为 False，前端据此提示「还差一项」。

关掉开关**不清空**地址和 ID：下次打开不用重填。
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

KEY_ENABLED = "umami_enabled"
KEY_SCRIPT = "umami_script"
KEY_ID = "umami_id"

_TRUE = ("1", "true", "on", "yes")


def _flag(value) -> bool:
    """前端可能传 bool、1、'1'、'true'，一律按真值收。"""
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in _TRUE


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
        enabled = _flag(get_setting(KEY_ENABLED))
        script = (get_setting(KEY_SCRIPT) or "").strip()
        website_id = (get_setting(KEY_ID) or "").strip()
    else:
        enabled = _flag(settings.get(KEY_ENABLED))
        script = (settings.get(KEY_SCRIPT) or "").strip()
        website_id = (settings.get(KEY_ID) or "").strip()
    return {
        "enabled": enabled,
        "active": bool(enabled and script and website_id),
        "script": script,
        "website_id": website_id,
        "max_len": SCRIPT_MAX,
    }


def save(enabled, script: str, website_id: str) -> dict:
    """校验后落库；`set_setting` 会顺带清掉门户整页缓存。

    开关关掉时字段照样存，只是不注入。
    `enabled` 传 None（请求里没这个键）= 沿用旧语义「两个字段都填齐就算开」，
    这样早先发布的前端和直接打 API 的脚本不会因为多了个开关就突然不生效。
    """
    script, website_id = check(script, website_id)
    if enabled is None:
        enabled = bool(script and website_id)
    set_setting(KEY_ENABLED, "1" if _flag(enabled) else "0")
    set_setting(KEY_SCRIPT, script)
    set_setting(KEY_ID, website_id)
    return payload()
