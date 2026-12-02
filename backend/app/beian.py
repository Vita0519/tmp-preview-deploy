"""门户页脚的备案信息（ICP 备案号 / 公安备案号 / 备用链接）。

存成 settings 里的一条 JSON（key = `beian`），门户页脚渲染成最后一行 `.legal`。

为什么是结构化字段，而不是让管理员填一段 HTML：
备案号有两处硬要求——ICP 号必须能点开跳到工信部，公安备案号必须带 `code` 参数跳到
`beian.mps.gov.cn` 的查询页。结构化能让「想填错都难」；裸 HTML 则最容易出现
「号在、但点不动」这种一查就被挑出来的问题，也就不给脚本留口子。

**这里不做任何脱敏或截断到不可读的程度**：号码本身就是公开信息，页脚必须原样可读。
"""
from __future__ import annotations

import json
import re
import time
from html import escape

from .db import get_setting, set_setting

KEY = "beian"
CACHE_TTL = 60.0
# 只缓存原始 JSON 字符串：解析很便宜，也免得把可变 dict 递出去被人改坏
_RAW_CACHE: dict = {"at": 0.0, "raw": ""}
ICP_URL = "https://beian.miit.gov.cn/"
PSB_QUERY = "https://beian.mps.gov.cn/#/query/webSearch?code={code}"
MAX_LINKS = 5
MAX_NO = 40
MAX_LABEL = 12
BADGE = "/beian-badge.png"          # 打包在 frontend/public/，由静态兜底路由直出

# 号码里只可能出现这些字符：中文、字母、数字、连字符、全角「号」与空格。
# 把 <>&"' 之类挡在门外，渲染时再整体 escape 一次，两道保险。
_NO_OK = re.compile(r"^[\u4e00-\u9fa5A-Za-z0-9\-\s·]+$")
_CODE = re.compile(r"(\d{8,20})")
_CLICKABLE = re.compile(r"^https?://", re.I)


def _squash(raw: object, limit: int) -> str:
    """压掉换行与多余空格，再按长度截断——页脚是一行，不能把布局搞崩。"""
    text = re.sub(r"\s+", " ", str(raw or "")).strip()
    return text[:limit]


def clean_no(raw: object) -> str:
    """备案号：只留合规字符，别的直接判为无效（不静默改写号码）。"""
    text = _squash(raw, MAX_NO)
    if not text or not _NO_OK.match(text):
        return ""
    return text


def psb_code(raw_no: str) -> str:
    """从「粤公网安备44195002000102号」里取查询用的编号。"""
    m = _CODE.search(raw_no or "")
    return m.group(1) if m else ""


def link_url(raw: object) -> str:
    """额外链接：只放行 http(s)、站内相对路径与 mailto。"""
    url = _squash(raw, 300)
    if not url:
        return ""
    if _CLICKABLE.match(url) or url.startswith("/") or url.startswith("mailto:"):
        return url
    return ""


def parse_official(text: str) -> dict:
    """解析工信部/公安备案页「复制 HTML 代码」粘出来的那段，取出号码与 code。

    官方给的形如：
        <a href="https://beian.mps.gov.cn/#/query/webSearch?code=44195002000102">
          <img src="..."/>粤公网安备44195002000102号</a>
    只做文本提取，不保留任何标签——真正渲染时用我们自己的结构。
    """
    raw = str(text or "")
    code = ""
    m = re.search(r"code=(\d{6,20})", raw)
    if m:
        code = m.group(1)
    text_only = re.sub(r"<[^>]*>", " ", raw)
    text_only = re.sub(r"\s+", " ", text_only).strip()
    out = {"psb_no": "", "psb_code": code, "icp_no": ""}
    m = re.search(r"[\u4e00-\u9fa5]{0,4}ICP备\d{4,12}号(-[\dA-Za-z]{1,4})?", text_only)
    if m:
        out["icp_no"] = m.group(0)
    m = re.search(r"[\u4e00-\u9fa5]{0,4}公网安备\d{8,20}号", text_only)
    if m:
        out["psb_no"] = m.group(0)
        out["psb_code"] = out["psb_code"] or psb_code(m.group(0))
    return out


def _forget() -> None:
    _RAW_CACHE["at"] = 0.0
    _RAW_CACHE["raw"] = ""


def _raw_setting() -> str:
    """备案配置的原始 JSON。

    备案号是「填一次十年不动」的东西，却要在每个页面页脚读一次库。缓存 60 秒：
    门户一个请求因而少开一次连接；改完 1 分钟内自动生效，`save()` 里还会主动失效。
    """
    if time.monotonic() - _RAW_CACHE["at"] < CACHE_TTL:
        return _RAW_CACHE["raw"]
    raw = get_setting(KEY, "") or ""
    _RAW_CACHE["at"] = time.monotonic()
    _RAW_CACHE["raw"] = raw
    return raw


def load() -> dict:
    """读配置；任何异常都退回空值——页脚渲染不能因为一条设置挂掉。"""
    try:
        data = json.loads(_raw_setting() or "{}")
        if not isinstance(data, dict):
            data = {}
    except (ValueError, TypeError):
        data = {}
    links = []
    for item in data.get("links") or []:
        if not isinstance(item, dict):
            continue
        label = _squash(item.get("label"), MAX_LABEL)
        url = link_url(item.get("url"))
        if label and url:
            links.append({"label": label, "url": url})
    icp_no = clean_no(data.get("icp_no"))
    psb_no = clean_no(data.get("psb_no"))
    return {
        "icp_no": icp_no,
        "icp_url": ICP_URL,
        "psb_no": psb_no,
        "psb_code": psb_code(psb_no) or (data.get("psb_code") or ""),
        "badge": "none" if data.get("badge") == "none" else "builtin",
        "links": links[:MAX_LINKS],
    }


def save(payload: dict) -> dict:
    """校验并落库。返回保存后的完整配置，前端直接用它刷新预览。"""
    links = []
    for item in (payload.get("links") or [])[:MAX_LINKS]:
        if not isinstance(item, dict):
            continue
        label = _squash(item.get("label"), MAX_LABEL)
        url = link_url(item.get("url"))
        if label and url:
            links.append({"label": label, "url": url})
    icp_no = clean_no(payload.get("icp_no"))
    psb_no = clean_no(payload.get("psb_no"))
    data = {
        "icp_no": icp_no,
        "psb_no": psb_no,
        "psb_code": psb_code(psb_no),
        "badge": "none" if payload.get("badge") == "none" else "builtin",
        "links": links,
    }
    set_setting(KEY, json.dumps(data, ensure_ascii=False))
    _forget()
    return load()


def html_block(b: dict | None = None) -> str:
    """页脚最后一行。什么都没填就返回空串（连空容器都不留）。"""
    b = b or load()
    parts: list[str] = []
    if b["icp_no"]:
        parts.append(
            f'<a class="legalink" href="{escape(b["icp_url"] or ICP_URL, quote=True)}"'
            f' target="_blank" rel="noopener noreferrer">{escape(b["icp_no"])}</a>'
        )
    if b["psb_no"]:
        url = PSB_QUERY.format(code=b["psb_code"]) if b["psb_code"] else ICP_URL
        badge = ""
        if b["badge"] == "builtin":
            # 官方警徽（36×40 透明 PNG），按 14px 高显示；站点自带，不引外链
            badge = (f'<img class="legalbadge" src="{BADGE}" alt="" width="13" height="14"'
                     f' loading="lazy">')
        parts.append(
            f'<a class="legalink" href="{escape(url, quote=True)}"'
            f' target="_blank" rel="noopener noreferrer">{badge}{escape(b["psb_no"])}</a>'
        )
    for item in b["links"]:
        parts.append(
            f'<a class="legalink" href="{escape(item["url"], quote=True)}"'
            f' target="_blank" rel="noopener noreferrer">{escape(item["label"])}</a>'
        )
    if not parts:
        return ""
    sep = '<span class="legal-sep" aria-hidden="true">|</span>'
    return f'<div class="legal">{sep.join(parts)}</div>'


def json_for_api(b: dict | None = None) -> dict:
    """给设置页用的形状：多一个「有没有填」的派生标记，前端不用自己算。"""
    b = dict(b or load())
    b["filled"] = bool(b["icp_no"] or b["psb_no"])
    return b
