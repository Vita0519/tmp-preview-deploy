"""服务端渲染的轻页面：访客预览外壳 / 门户 / 错误页（无框架，首屏快）。"""
import json
from html import escape
from urllib.parse import quote

from . import analytics, beian, branding, config, tagspec, theme

FONT = (
    '-apple-system,BlinkMacSystemFont,"PingFang SC","Hiragino Sans GB",'
    '"Microsoft YaHei","Segoe UI",Roboto,sans-serif'
)
MONO = 'ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,monospace'

BASE_CSS = f"""
*{{box-sizing:border-box}}
html,body{{margin:0;padding:0}}
body{{font-family:{FONT};color:var(--ink,#e8eaf0);background:var(--bg,#0b0d10);-webkit-font-smoothing:antialiased}}
a{{color:var(--brand);text-decoration:none}}
.num{{font-variant-numeric:tabular-nums}}
"""

# 站点图标：项目自带就用项目的，否则回落到站点图标
FAVICON_NAMES = ("favicon.ico", "favicon.svg", "favicon.png", "apple-touch-icon.png")

# 站点自己的图标套装（与 frontend/public 下由 tools/gen_icons.py 生成的产物对应）
def site_icon_links(accent: str | None = None) -> str:
    """站点图标声明：管理员上传过就用它，否则用内置的沙漏套装。"""
    color = theme.palette(accent)["accent"]
    custom = branding.current()
    if custom:
        url = escape(custom["url"], quote=True)
        return (
            f'<link rel="icon" href="{url}">'
            f'<link rel="apple-touch-icon" href="{url}">'
            '<link rel="manifest" href="/site.webmanifest">'
            f'<meta name="theme-color" content="{color}">'
        )
    return (
        '<link rel="icon" href="/favicon.svg" type="image/svg+xml">'
        '<link rel="icon" href="/favicon.ico" sizes="16x16 32x32 48x48">'
        '<link rel="apple-touch-icon" href="/apple-touch-icon.png">'
        '<link rel="manifest" href="/site.webmanifest">'
        f'<meta name="theme-color" content="{color}">'
    )


def brand_mark(accent: str | None = None, size: int = 30) -> str:
    """门户/预览页顶部的品牌标记（与 favicon.svg 同一份路径数据；沙漏 = 限时可用）。

    平涂单色：瓦片取当前主色，沙漏用近白。不用渐变、高光和彩色投影——
    那三样加起来就是「模板图标」最典型的配方。
    """
    p = theme.palette(accent)
    return (
        f'<svg class="mark" viewBox="0 0 32 32" width="{size}" height="{size}" aria-hidden="true">'
        f'<rect width="32" height="32" rx="8" fill="{p["accent"]}"/>'
        f'<path fill="var(--brand-ink,#f4f7ff)" d="M10.4 8.2H21.6L17.4 15.3H14.6Z"/>'
        f'<path fill="var(--brand-ink,#f4f7ff)" d="M14.6 16.7H17.4L21.6 23.8H10.4Z"/></svg>'
    )


def favicon_href(slug: str | None = None) -> str:
    """项目自带的站点图标路径；没有就返回空串（调用方回落到站点图标）。"""
    if slug:
        from . import storage  # 局部导入，避免模块级循环依赖
        for name in FAVICON_NAMES:
            try:
                target = storage.resolve_in_project(slug, name)
            except Exception:  # noqa: BLE001 - 找不到就当没有
                target = None
            if target is not None and target.is_file():
                return f"/p/{slug}/{name}"
    return ""


def icon_head(slug: str | None = None, accent: str | None = None) -> str:
    """预览页的图标声明：项目自带优先，其次自定义站点图标，最后内置套装。"""
    own = favicon_href(slug)
    if own:
        custom = branding.current()
        touch = custom["url"] if custom else "/apple-touch-icon.png"
        return (
            f'<link rel="icon" href="{own}">'
            f'<link rel="apple-touch-icon" href="{escape(touch, quote=True)}">'
            f'<meta name="theme-color" content="{theme.palette(accent)["accent"]}">'
        )
    return site_icon_links(accent)


# ---- 分享卡片（Open Graph） ----
# 微信从手机浏览器分享时只读 og:*，不认 twitter:*；卡片第一次被抓到就缓存住了,
# 所以这里给的值要**稳定**：不带时间戳、不带随机参数，改了一会儿才更新是正常的。
# 没有项目专属图时统一用这张 512 分享图（frontend/public/og-card.jpg）：
# 微信要求不小于 300×300，180 的 apple-touch-icon 会被压成缩略小图。
OG_IMAGE_NAMES = ("og-image.png", "og-image.jpg", "og-image.jpeg", "og-image.webp", "social.png")


def _og_text(text: str, limit: int = 110) -> str:
    """卡片描述：压成一行，超长截断。微信的卡片只显示两行左右，后面的看不到。"""
    s = " ".join(str(text or "").split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def og_image(slug: str | None, base_url: str) -> str:
    """分享卡片图：项目自带的 og 图 > 自定义站点图标 > 内置 512 分享图（og-card.jpg）。

    `og:image` 必须是**绝对地址**，微信客户端不解析相对路径。
    """
    base = (base_url or "").rstrip("/")
    if slug:
        from . import storage  # 局部导入，避免模块级循环依赖
        for name in OG_IMAGE_NAMES:
            try:
                target = storage.resolve_in_project(slug, name)
            except Exception:  # noqa: BLE001 - 找不到就当没有
                target = None
            if target is not None and target.is_file():
                return f"{base}/p/{slug}/{name}"
    custom = branding.current()
    if custom:
        return f"{base}{custom['url']}"
    return f"{base}/og-card.jpg"


def og_head(
    *,
    title: str,
    description: str,
    url: str,
    site_title: str,
    image: str,
    kind: str = "website",
) -> str:
    """Open Graph 元信息（外加 description / twitter:card，别的 App 也能用上）。"""
    def meta(key: str, value: str, name: bool = False) -> str:
        attr = "name" if name else "property"
        return f'<meta {attr}="{key}" content="{escape(value, quote=True)}">'

    return "\n".join(
        (
            meta("og:type", kind),
            meta("og:site_name", site_title),
            meta("og:title", title),
            meta("og:description", description),
            meta("og:url", url),
            meta("og:image", image),
            meta("og:locale", "zh_CN"),
            meta("description", description, name=True),
            meta("twitter:card", "summary", name=True),
        )
    )


def analytics_snippet() -> str:
    """Umami 埋点片段；开关没开、或字段没配齐，都返回空串（默认状态）。

    注入方式是「load 之后动态插一个 async script」，不是官方的静态 `<script defer>`：
    实测埋点脚本人为延迟 300 ms 时，静态 defer 会把 DOMContentLoaded 推迟 317 ms，
    动态注入只差 4 ms，放到 load 之后再注入连 load 都几乎不动。
    首屏绘制三种写法都一样（都不阻塞解析），差别只在 DCL / load。

    脚本挂了必须静默：`onerror` 里什么都不做。Umami 重启或内网抖动时，
    访客不该看到任何异常，也不该因此拖慢页面。
    """
    cfg = analytics.payload()
    # active = 开关开着 且 两个字段都非空；只看 enabled 会在字段没填齐时注入半截脚本
    if not cfg["active"]:
        return ""
    # json.dumps 处理引号与反斜杠；再把 < 转成 \u003c，杜绝任何形式的 </script>
    # 提前闭合标签（check() 已经拒了尖括号，这里是第二道）
    src = json.dumps(cfg["script"], ensure_ascii=False).replace("<", "\\u003c")
    wid = json.dumps(cfg["website_id"], ensure_ascii=False).replace("<", "\\u003c")
    return (
        "<script>window.addEventListener('load',function(){"
        "var s=document.createElement('script');s.async=true;"
        f"s.src={src};s.setAttribute('data-website-id',{wid});"
        "s.onerror=function(){};document.head.appendChild(s);});</script>"
    )


def preview_page(
    p: dict, server_now: int, site_title: str, accent: str | None = None, base_url: str = ""
) -> str:
    accent = accent or theme.current()
    title = escape(p["title"])
    owner = escape((p.get("owner") or {}).get("display_name") or "")
    kind = p["kind"]
    allow_dl = bool(p["allow_download"])
    expires = p["expires_at"] or 0
    # 入口不一定是 index.html：单文件项目上传时就把那个文件名当 entry。
    # 默认走目录地址 `/p/<slug>/`（不再把 index.html 写进 iframe / 新窗口地址）：
    # 相对路径按目录解析，少一层文件名。只有入口在子目录（单文件传了 dir/x.html）
    # 时才直接指向那个文件，否则目录地址的资源基准不对。
    entry = (p.get("entry") or "").strip()
    if entry and "/" in entry:
        raw = f"/p/{p['slug']}/{quote(entry, safe='/')}"
    else:
        raw = f"/p/{p['slug']}/"
    size = _human(p["size_bytes"])
    expired = bool(p["expired"])
    missing_entry = kind == "static" and not entry

    # 分享卡片：微信拿 og:* 生成卡片。没写说明就用「谁分享的 + 多大」，
    # 空着一行描述比没有卡片还难看。
    og_desc = _og_text(
        (p.get("description") or "").strip()
        or (f"{(p.get('owner') or {}).get('display_name') or '有人'} 分享的临时预览 · {size}")
    )
    og = og_head(
        title=p["title"],
        description=og_desc,
        url=f"{(base_url or '').rstrip('/')}/v/{p['slug']}",
        site_title=site_title,
        image=og_image(p["slug"], base_url),
    )

    body = ""
    if kind == "link":
        body = _empty_state("这是一个外链项目", "点击下方按钮跳转到目标站点", p["link_url"], "打开外部站点")
    elif kind == "zip":
        body = _empty_state(
            "压缩包项目", f"{size} · 仅提供下载", f"/download/{p['slug']}" if allow_dl else "", "下载压缩包" if allow_dl else ""
        )
    elif missing_entry:
        body = _empty_state("没有入口页面", "该项目缺少可展示的 HTML 入口，无法直接预览", raw, "浏览文件")
    elif expired:
        body = _empty_state("项目已到期", "该项目已超过设定的存活时长，访问已停止", "", "")
    else:
        body = f'<iframe id="frame" src="{escape(raw)}" title="{title}" allow="fullscreen; clipboard-write; autoplay; xr-spatial-tracking"></iframe>'

    dl_btn = (
        f'<a class="btn primary" href="/download/{p["slug"]}" download>下载</a>'
        if allow_dl and not expired else ""
    )
    # 到期会连文件一起删，访客和临时点开的人都该知道这件事
    del_btn = (
        f'<span class="deltag" title="到期后自动删除文件与记录，不可恢复">'
        f'{TRASH_ICON}<span class="hide-sm">到期删除</span></span>'
        if (p.get("expire_action") or "block") == "delete" and not expired else ""
    )

    return f"""<!doctype html><html lang="zh-CN"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="robots" content="noindex,nofollow">
{og}
{icon_head(p['slug'], accent)}
<title>{title} · {escape(site_title)}</title>
<style>
{theme.css_vars(accent)}
{BASE_CSS}
body{{height:100vh;display:flex;flex-direction:column;overflow:hidden}}
.bar{{flex:0 0 auto;height:52px;display:flex;align-items:center;gap:10px;padding:0 14px;
background:var(--glass);backdrop-filter:blur(16px) saturate(160%);
-webkit-backdrop-filter:blur(16px) saturate(160%);
border-bottom:1px solid rgba(var(--ink-rgb),.09);position:relative;z-index:5}}
.mark{{width:26px;height:26px;border-radius:25%;flex:0 0 auto}}
/* 品牌标记就是 GitHub 入口：访客点它去看源码/仓库，预览页没有「首页」可回，
   所以这里不存在 logo→首页的惯例冲突。
   热区靠 padding 撑到 34px（26+4×2），再用负 margin 抵消，图标的视觉位置和左边距都不变。 */
.brandlink{{display:inline-flex;flex:0 0 auto;padding:4px;margin:-4px;border-radius:9px;
text-decoration:none;transition:background .16s,transform .12s}}
.brandlink:hover{{background:rgba(var(--ink-rgb),.09)}}
.brandlink:active{{transform:scale(.94)}}
.brandlink:focus-visible{{outline:2px solid var(--brand);outline-offset:2px}}
.ttl{{min-width:0;display:flex;flex-direction:column;gap:1px}}
.ttl b{{font-size:13.5px;font-weight:650;letter-spacing:-.01em;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:46vw}}
.ttl span{{font-size:11.5px;color:var(--ink-3,#757a7e);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.spacer{{flex:1 1 auto}}
.pill{{display:inline-flex;align-items:center;gap:6px;height:28px;padding:0 10px;border-radius:999px;
font-size:12px;font-weight:600;background:var(--brand-soft);color:var(--brand);border:1px solid var(--brand-line);white-space:nowrap;flex:0 0 auto}}
.pill .dot{{width:6px;height:6px;border-radius:50%;background:var(--brand);animation:pulse 2.4s ease-in-out infinite}}
@keyframes pulse{{0%,100%{{opacity:1}}50%{{opacity:.35}}}}
.pill.warn{{background:var(--warn-soft);color:var(--warn);border-color:var(--warn-line)}}
.pill.warn .dot{{background:var(--warn)}}
.pill.dead{{background:var(--danger-soft);color:var(--danger);border-color:var(--danger-line)}}
.pill.perm{{background:rgba(var(--ink-rgb),.07);color:var(--ink-2,#a1a5aa);border-color:var(--line-2)}}
.deltag{{display:inline-flex;align-items:center;gap:4px;height:22px;padding:0 7px;border-radius:6px;
background:var(--warn-soft);border:1px solid var(--warn-line);color:var(--warn);font-size:11px;font-weight:650;white-space:nowrap;flex:0 0 auto}}
.deltag svg{{width:10px;height:10px;flex:0 0 auto;stroke-width:1.9}}
.btn{{height:28px;display:inline-flex;align-items:center;padding:0 11px;border-radius:7px;font-size:12.5px;
font-weight:600;border:1px solid rgba(var(--ink-rgb),.14);background:var(--surface,#14171d);color:var(--ink,#e8eaf0);cursor:pointer;
white-space:nowrap;flex:0 0 auto;
transition:background .16s,border-color .16s,transform .16s}}
.btn svg{{display:block;flex:0 0 auto}}
.btn:hover{{background:var(--surface-2,#1a1e25);border-color:rgba(var(--ink-rgb),.26)}}
.btn:active{{transform:translateY(1px)}}
.btn.primary{{background:var(--brand);border-color:transparent;color:var(--brand-ink,#fff);box-shadow:inset 0 1px 0 rgba(255,255,255,.14)}}
.btn.primary:hover{{background:var(--brand-hover)}}
.btn.ghost{{border-color:transparent;background:transparent;color:var(--ink-2,#a1a5aa)}}
.btn.ghost:hover{{background:rgba(var(--ink-rgb),.07);border-color:transparent}}
.icon{{width:28px;justify-content:center;padding:0}}
main{{flex:1 1 auto;position:relative;background:var(--bg-deep,#07090c);min-height:0}}
iframe{{width:100%;height:100%;border:0;display:block;background:var(--bg-deep,#07090c)}}
.toast{{position:fixed;left:50%;bottom:22px;transform:translate(-50%,10px);background:var(--toast-bg,#20252e);color:var(--toast-ink,#e8eaf0);
border:1px solid var(--toast-line,rgba(255,255,255,.128));padding:9px 14px;border-radius:9px;font-size:12.5px;opacity:0;pointer-events:none;transition:.22s;z-index:20}}
.toast.on{{opacity:1;transform:translate(-50%,0)}}
.empty{{height:100%;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:10px;
background:radial-gradient(120% 90% at 50% 0%,var(--bg-2,#10131a) 0%,var(--bg-deep,#07090c) 100%);padding:24px;text-align:center}}
.empty h2{{margin:0;font-size:17px;letter-spacing:-.01em}}
.empty p{{margin:0;color:var(--ink-3,#7b8189);font-size:13px;max-width:380px;line-height:1.6}}
.empty .btn{{margin-top:6px;height:32px;padding:0 14px}}
@media (max-width:640px){{
  .bar{{height:48px;padding:0 10px;gap:8px}}
  .ttl b{{max-width:34vw;font-size:13px}}
  .hide-sm{{display:none}}
  .btn{{height:27px;padding:0 9px}}
}}
</style></head>
<body>
<div class="bar">
  <a class="brandlink" href="{escape(config.PROJECT_URL, quote=True)}" target="_blank" rel="noopener"
     title="在 GitHub 上查看 {escape(config.PROJECT_NAME)} 源码" aria-label="在 GitHub 上查看源码（新窗口打开）">{brand_mark(accent, 26)}</a>
  <div class="ttl"><b>{title}</b><span>{owner + ' · ' if owner else ''}{size}{' · ' + str(p['file_count']) + ' 个文件' if p['file_count'] else ''}</span></div>
  <div class="spacer"></div>
  <span class="pill {'dead' if expired else ('perm' if not expires else '')}" id="pill"><span class="dot"></span><span id="cd">{'已到期' if expired else ('永久' if not expires else '—')}</span></span>
  {del_btn}
  {dl_btn}
  <button class="btn ghost hide-sm" id="copy" title="复制链接" style="gap:5px">
    <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M6.5 6.5V3.8c0-.7.6-1.3 1.3-1.3h4.4c.7 0 1.3.6 1.3 1.3v4.9c0 .7-.6 1.3-1.3 1.3H7.8c-.7 0-1.3-.6-1.3-1.3Z"/><path d="M3.5 7.5h5.2c.7 0 1.3.6 1.3 1.3v4.4c0 .7-.6 1.3-1.3 1.3H3.5c-.7 0-1.3-.6-1.3-1.3V8.8c0-.7.6-1.3 1.3-1.3Z"/></svg>
    复制
  </button>
  <button class="btn ghost icon hide-sm" id="open" title="新窗口打开">
    <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M9.5 3.5H13V7M13 3.5 7.5 9M11 12.5H4.5V4.5"/></svg>
  </button>
  <button class="btn ghost icon" id="refresh" title="刷新 (R)">
    <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M12.8 6.4A5 5 0 1 0 13 9.5M12.8 3.2v3.4h-3.4"/></svg>
  </button>
</div>
<main>{body}</main>
<div class="toast" id="toast"></div>
<script>
(function(){{
  var EXP={expires}, off=0;
  var el=document.getElementById('cd'), pill=document.getElementById('pill');
  function pad(n){{return n<10?'0'+n:''+n}}
  function fmt(ms){{
    if(ms<=0) return '已到期';
    var s=Math.floor(ms/1000), d=Math.floor(s/86400), h=Math.floor(s%86400/3600),
        m=Math.floor(s%3600/60), sec=s%60;
    if(d>0) return d+' 天 '+h+' 小时';
    if(h>0) return h+':'+pad(m)+':'+pad(sec);
    return pad(m)+':'+pad(sec);
  }}
  function tick(){{
    if(!EXP) return;
    var left=EXP-(Date.now()+off);
    if(el) el.textContent=fmt(left);
    if(pill){{
      pill.classList.toggle('warn', left>0 && left<2*3600e3);
      pill.classList.toggle('dead', left<=0);
      var dot=pill.querySelector('.dot'); if(dot) dot.style.animation = left<=0?'none':'';
    }}
    if(left<=0 && !window.__reloaded){{ window.__reloaded=1; setTimeout(function(){{ location.reload(); }},1500); }}
  }}
  tick(); setInterval(tick,1000);
  function toast(msg){{
    var t=document.getElementById('toast'); t.textContent=msg; t.classList.add('on');
    clearTimeout(window.__tt); window.__tt=setTimeout(function(){{t.classList.remove('on')}},1600);
  }}
  var copy=document.getElementById('copy');
  if(copy) copy.onclick=function(){{
    var url=location.href.split('#')[0];
    (navigator.clipboard?navigator.clipboard.writeText(url):Promise.reject()).then(function(){{toast('链接已复制')}})
      .catch(function(){{
        var ta=document.createElement('textarea'); ta.value=url; document.body.appendChild(ta); ta.select();
        try{{document.execCommand('copy'); toast('链接已复制')}}catch(e){{toast(url)}} document.body.removeChild(ta);
      }});
  }};
  var op=document.getElementById('open');
  if(op) op.onclick=function(){{ window.open('{escape(raw)}','_blank','noopener'); }};
  var rf=document.getElementById('refresh');
  if(rf) rf.onclick=function(){{ var f=document.getElementById('frame'); if(f) f.src=f.src; else location.reload(); }};
  document.addEventListener('keydown',function(e){{
    if(e.target.tagName==='INPUT'||e.target.tagName==='TEXTAREA') return;
    if(e.key==='r'||e.key==='R'){{ var f=document.getElementById('frame'); if(f) f.src=f.src; else location.reload(); }}
  }});
}})();
</script>
{analytics_snippet()}
</body></html>"""


def _empty_state(title: str, desc: str, href: str, cta: str) -> str:
    btn = f'<a class="btn primary" href="{escape(href)}">{escape(cta)}</a>' if href and cta else ""
    return (
        f'<div class="empty"><h2>{escape(title)}</h2><p>{escape(desc)}</p>{btn}</div>'
    )


def _human(n: int) -> str:
    n = n or 0
    if n < 1024:
        return f"{n} B"
    if n < 1024 ** 2:
        return f"{n / 1024:.0f} KB"
    if n < 1024 ** 3:
        return f"{n / 1024 ** 2:.1f} MB"
    return f"{n / 1024 ** 3:.2f} GB"


PORTAL_CSS = """
body{background:linear-gradient(180deg,var(--bg-2,#10131a),var(--bg-deep,#0a0c10) 60%,var(--bg-deep,#07090c));min-height:100vh}
.wrap{max-width:1600px;margin:0 auto;padding:0 20px 28px;
display:flex;flex-direction:column;min-height:100vh;box-sizing:border-box}
/* 标签以上整体吸附：标题 + 作者名片 + 筛选条 + 标签 */
.dock{position:sticky;top:0;z-index:20;margin:0 -20px;padding:18px 20px 0;
background:rgba(var(--bg-rgb),.94);backdrop-filter:blur(12px) saturate(1.15);
-webkit-backdrop-filter:blur(12px) saturate(1.15);border-bottom:1px solid rgba(var(--ink-rgb),.06)}
/* 失效提示条：在吸顶区之外，滚走就滚走，不占吸顶空间 */
.gonebar{display:flex;align-items:center;gap:8px;margin:14px 0 0;padding:9px 12px;border-radius:9px;
background:var(--warn-soft);border:1px solid var(--warn-line);color:var(--warn);font-size:12.5px;line-height:1.5}
.gonebar[hidden]{display:none}
.gonebar svg{flex:0 0 auto;opacity:.85}
.gonebar b{font-weight:650}
header{display:flex;align-items:flex-end;justify-content:space-between;gap:16px;margin-bottom:14px}
.hgroup{display:flex;align-items:center;gap:12px;min-width:0}
.hgroup .mark{flex:0 0 auto;border-radius:25%}
/* 门户的品牌标记也指向 GitHub 仓库：这里没有「logo 回首页」的歧义，门户自己就是首页，
   而页脚那条 Powered by 在折叠屏/移动端常常看不到，顶部这个入口更容易被发现。
   热区撑到 38px（30+4×2），负 margin 抵消，图标的视觉位置不变。 */
.hgroup .brandlink{display:inline-flex;flex:0 0 auto;padding:4px;margin:-4px;border-radius:9px;
text-decoration:none;transition:background .16s,transform .12s}
.hgroup .brandlink:hover{background:rgba(var(--ink-rgb),.09)}
.hgroup .brandlink:active{transform:scale(.94)}
.hgroup .brandlink:focus-visible{outline:2px solid var(--brand);outline-offset:2px}
.htext{min-width:0}
h1{margin:0;font-size:26px;letter-spacing:-.02em}
.sub{color:var(--ink-3,#7b8189);font-size:12.5px;margin-top:5px}
.author{display:flex;align-items:center;gap:11px;margin:0 0 14px;padding:11px 13px;background:var(--surface,#14171d);
border:1px solid rgba(var(--ink-rgb),.09);border-radius:12px;box-shadow:var(--shadow-panel)}
.author .ava{flex:0 0 auto;width:34px;height:34px;border-radius:50%;display:grid;place-items:center;
background:var(--brand-soft);color:var(--brand);font-weight:650;font-size:14px;letter-spacing:-.02em;
border:1px solid var(--brand-line)}
.author .am{min-width:0;flex:1 1 auto}
.author .am b{display:block;font-size:13.5px;letter-spacing:-.01em;color:var(--ink,#e8eaf0)}
.author .am span{display:block;margin-top:2px;font-size:11.5px;color:var(--ink-3,#757a7e);line-height:1.45;
overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.alinks{flex:0 0 auto;display:flex;align-items:center;gap:6px;flex-wrap:wrap;justify-content:flex-end}
.alink{display:inline-flex;align-items:center;gap:5px;height:28px;padding:0 9px;border-radius:8px;
border:1px solid rgba(var(--ink-rgb),.12);background:var(--surface,#14171d);color:var(--ink-2,#a1a5aa);font-size:11.5px;font-weight:600;
transition:color .16s,border-color .16s,background .16s}
.alink:hover{color:var(--brand);border-color:var(--brand-line);background:rgba(var(--brand-rgb),.12)}
.alink svg{width:13px;height:13px;flex:0 0 auto}
.alink.only-icon{padding:0;width:28px;justify-content:center}
@media (max-width:620px){
  .author{flex-wrap:wrap;padding:10px 11px}
  .alinks{width:100%;justify-content:flex-start}
  .alink span{display:none}
  .alink{padding:0;width:28px;justify-content:center}
}
.btn{height:30px;display:inline-flex;align-items:center;padding:0 12px;border-radius:8px;font-size:12.5px;
font-weight:600;border:1px solid rgba(var(--ink-rgb),.14);background:var(--surface,#14171d);color:var(--ink,#e8eaf0)}
.tools{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px}
.seg{display:inline-flex;gap:2px;padding:2px;border-radius:9px;background:rgba(var(--ink-rgb),.06);
border:1px solid rgba(var(--ink-rgb),.08)}
.seg button{height:26px;padding:0 11px;border:0;border-radius:7px;background:transparent;
font:600 12px/1 inherit;color:var(--ink-2,#a1a5aa);cursor:pointer;transition:background .16s,color .16s,box-shadow .16s}
.seg button:hover{color:var(--ink,#e8eaf0)}
.seg button.on{background:rgba(var(--ink-rgb),.13);color:var(--ink,#e8eaf0);box-shadow:var(--shadow-1),var(--edge)}
.seg.icons button{width:28px;padding:0;display:grid;place-items:center}
.seg.icons svg{width:14px;height:14px}
.tools .spacer{flex:1 1 auto}
.search{height:30px;width:210px;padding:0 10px;border-radius:8px;border:1px solid rgba(var(--ink-rgb),.14);
background:var(--surface,#14171d);font-size:12.5px;color:var(--ink,#e8eaf0);outline:none;transition:border-color .16s,box-shadow .16s}
.search:focus{border-color:rgba(var(--brand-rgb),.55);box-shadow:0 0 0 3px rgba(var(--brand-rgb),.16)}
.sort{height:30px;padding:0 8px;border-radius:8px;border:1px solid rgba(var(--ink-rgb),.14);background:var(--surface,#14171d);
font-size:12.5px;color:var(--ink,#e8eaf0);outline:none;cursor:pointer}
.sort:focus{border-color:rgba(var(--brand-rgb),.5)}
.cnt{font-size:11.5px;color:var(--ink-3,#8a9099);font-variant-numeric:tabular-nums;white-space:nowrap}
/* 成员筛选：和「类型」一样是个筛选维度，放在类型段选旁边 */
.tools .sort.owner{max-width:152px;padding-right:4px}
/* ---------- 标签条：一行横滑，两端渐隐，绝不把吸顶区撑高 ---------- */
.tagsbar{display:flex;gap:6px;align-items:center;margin:0 0 12px;min-height:0;
overflow-x:auto;overflow-y:hidden;scrollbar-width:none;padding-bottom:3px;
scroll-behavior:smooth;-webkit-overflow-scrolling:touch}
.tagsbar:empty{display:none}
.tagsbar::-webkit-scrollbar{display:none}
.tagsbar.fade-r{mask-image:linear-gradient(90deg,#000 calc(100% - 32px),transparent);
-webkit-mask-image:linear-gradient(90deg,#000 calc(100% - 32px),transparent)}
.tagsbar.fade-l{mask-image:linear-gradient(90deg,transparent,#000 32px);
-webkit-mask-image:linear-gradient(90deg,transparent,#000 32px)}
.tagsbar.fade-l.fade-r{mask-image:linear-gradient(90deg,transparent,#000 32px,#000 calc(100% - 32px),transparent);
-webkit-mask-image:linear-gradient(90deg,transparent,#000 32px,#000 calc(100% - 32px),transparent)}
.tagsbar button{flex:0 0 auto;height:22px;padding:0 8px;border-radius:6px;
border:1px solid rgba(var(--ink-rgb),.1);background:rgba(var(--ink-rgb),.06);color:var(--ink-2,#a1a5aa);font:600 11px/1 inherit;
cursor:pointer;transition:.16s;white-space:nowrap}
.tagsbar button:hover{background:rgba(var(--ink-rgb),.11);color:var(--ink,#e8eaf0)}
.tagsbar button.on{background:var(--brand);border-color:var(--brand);color:var(--brand-ink,#fff)}
.tagsbar button.tball{background:var(--surface,#14171d);border-color:rgba(var(--ink-rgb),.14);color:var(--ink-2,#a1a5aa);padding:0 9px}
.tagsbar button.tball:hover{background:rgba(var(--ink-rgb),.1);color:var(--ink,#e8eaf0)}
.tagsbar button.tball.on{background:var(--brand-soft);border-color:rgba(var(--brand-rgb),.42);color:var(--brand)}
.tagsbar button.tmore{background:transparent;border:1px dashed rgba(var(--ink-rgb),.24);color:var(--ink-3,#757a7e);cursor:help}
.tagsbar button.tmore:hover{background:transparent;color:var(--ink-3,#757a7e)}
/* 推荐 chip 钉在第一位：实底金 + 深棕字，跟普通灰色 chip 一眼分得开 */
.tagsbar button.rectag{background:var(--rec,#EF9F27);border-color:var(--rec-deep,#BA7517);color:var(--rec-ink,#2b1a00);font-weight:700}
.tagsbar button.rectag:hover{background:var(--rec-hover,#F5B143);color:var(--rec-ink,#2b1a00)}
.tagsbar button.rectag.on{background:var(--rec-deep,#BA7517);border-color:var(--rec-edge,#8a5a06);color:var(--rec-ink-on,#fff6e2)}
.grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));align-items:stretch;
padding-top:14px;margin-bottom:18px}
.grid[hidden]{display:none}
.wrap[data-cols] .grid{grid-template-columns:repeat(auto-fill,minmax(max(260px,calc((100% - (var(--pcols) - 1) * 12px) / var(--pcols))),1fr))}
.card{position:relative;display:flex;flex-direction:column;background:var(--surface,#14171d);border:1px solid rgba(var(--ink-rgb),.1);
border-radius:var(--card-radius,12px);padding:14px 15px 12px;
transition:transform .18s cubic-bezier(.2,.8,.2,1),box-shadow .18s,border-color .18s}
.card[hidden]{display:none}
.card:hover{box-shadow:var(--shadow-2);border-color:rgba(var(--ink-rgb),.22)}
.top{min-width:0;padding-right:90px}
.tinfo{min-width:0}
.name{display:flex;align-items:center;gap:6px;font-weight:650;font-size:14.5px;letter-spacing:-.01em;color:var(--ink,#e8eaf0);
min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.kind{flex:0 0 auto;font-size:10px;font-weight:600;color:var(--ink-3,#757a7e);background:rgba(var(--ink-rgb),.07);
border:1px solid rgba(var(--ink-rgb),.1);border-radius:5px;padding:1px 5px}
.byline{margin-top:5px;display:flex;align-items:center;gap:6px;font-size:11.5px;color:var(--ink-4,#4d5357);
font-variant-numeric:tabular-nums;min-width:0}
.byline .dot{width:3px;height:3px;border-radius:50%;background:rgba(var(--ink-rgb),.28);flex:0 0 auto}
.byline span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.desc{margin:8px 0 0;color:var(--ink-2,#a1a5aa);font-size:12.5px;line-height:1.55;display:-webkit-box;
-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;min-height:19px}
.tags{display:flex;flex-wrap:nowrap;gap:5px;margin-top:9px;overflow:hidden}
.tags:empty{display:none}
.tag{flex:0 0 auto;font-size:10.5px;padding:2px 7px;border-radius:5px;background:rgba(var(--ink-rgb),.07);color:var(--ink-2,#a1a5aa);
border:1px solid rgba(var(--ink-rgb),.09);white-space:nowrap;max-width:100%;overflow:hidden;text-overflow:ellipsis}
.tag.more{background:rgba(var(--ink-rgb),.09);color:var(--ink-3,#757a7e);cursor:help;padding:2px 5px}
/* ---------- 推荐标签（保留标签，只有管理员能打） ----------
   金色是「奖章」语义，跟品牌色分开：实底金 + 深棕字，深浅主题下都能读，
   不去猜当前主题是亮是暗。卡片的金色标记走顶部边框，两个伪元素都不占。 */
.card.rec,.row.rec{border-color:rgba(var(--rec-rgb,239,159,39),.42);border-top:2px solid var(--rec,#EF9F27)}
/* 金色标记走「实心 2px 顶部边框」，不用伪元素：2px 高的伪元素套 12px 圆角会被浏览器
   钳成直角，两端直接探出卡片的圆角轮廓（圆角处露出两个直角尖）。换成 border-top 之后
   弧线由 border-radius 自己算，永远贴着轮廓。左边那条 3px 是「即将到期删除」的警告条
   （.card.del::before），在 11px 处起，跟顶部边框不抢位置。 */
.card.rec:hover{border-color:rgba(var(--rec-rgb,239,159,39),.68);border-top-color:var(--rec-hover,#f5b143)}
.row.rec:hover{border-color:rgba(var(--rec-rgb,239,159,39),.68);border-top-color:var(--rec-hover,#f5b143)}
.card.rec.aura{animation:recaura 3.4s ease-in-out infinite}
/* 呼吸光晕：1px 描边从 16% 亮到 42%，外面浮一圈 10px 模糊金雾（谷底完全透明）。
   幅度是量出来的：初版 12%→26%、没有外圈，平均像素差只有 2/255，肉眼等于没动；
   调到 58% + 14px/34% 又太抢；现在这档约 5/255，偏弱偏强都只需动这两个数。 */
@keyframes recaura{
0%,100%{box-shadow:0 0 0 1px rgba(var(--rec-rgb,239,159,39),.16),
0 0 8px 0 rgba(var(--rec-rgb,239,159,39),0),0 6px 16px -12px rgba(var(--rec-rgb,239,159,39),.24)}
50%{box-shadow:0 0 0 1px rgba(var(--rec-rgb,239,159,39),.42),
0 0 10px 1px rgba(var(--rec-rgb,239,159,39),.22),0 10px 26px -10px rgba(var(--rec-rgb,239,159,39),.62)}}
@media (prefers-reduced-motion:reduce){.card.rec.aura{animation:none}}
.recbadge{flex:0 0 auto;display:inline-flex;align-items:center;gap:3px;height:15px;padding:0 5px;
border-radius:5px;background:var(--rec,#EF9F27);color:var(--rec-ink,#2b1a00);font-size:10px;font-weight:700;letter-spacing:.02em;
white-space:nowrap}
.recbadge svg{width:8px;height:8px;display:block;flex:0 0 auto}
.recstar{flex:0 0 auto;display:inline-block;width:11px;height:11px;color:var(--rec,#EF9F27);vertical-align:-1px}
.recstar svg{width:100%;height:100%;display:block}
.foot{margin-top:auto;padding-top:10px}
.cdrow{display:flex;align-items:baseline;gap:5px;margin-bottom:6px}
.cdlab{font-size:10.5px;color:var(--ink-4,#4d5357)}
.cd{font-size:12.5px;font-weight:650;color:var(--brand);font-variant-numeric:tabular-nums;font-family:var(--font-num,inherit);
letter-spacing:-.01em;white-space:nowrap}
.cd.perm{color:var(--ink-2,#a1a5aa)}
.cd.warn{color:var(--warn)}
.cd.dead{color:var(--danger)}
.cdend{margin-left:auto;font-size:10.5px;color:var(--ink-4,#4d5357);font-variant-numeric:tabular-nums;white-space:nowrap}
.track{height:var(--track-h,3px);border-radius:var(--track-radius,99px);background:var(--track-bg,rgba(var(--ink-rgb),.1));overflow:hidden}
.track > i{display:block;height:100%;border-radius:var(--track-radius,99px);background:var(--brand);box-shadow:var(--track-glow,none);transition:width .5s ease}
.track.warn > i{animation:trackBreath 1.6s ease-in-out infinite}
@keyframes trackBreath{50%{opacity:.55}}
@media (prefers-reduced-motion:reduce){.track > i{animation:none!important;transition:none}}
.track.warn > i{background:var(--warn)}
.track.dead > i{background:var(--danger)}
/* ---------- 到期删除：不是「停访」而是连文件一起清掉，得一眼看出来 ---------- */
.deltag{display:inline-flex;align-items:center;gap:3px;height:16px;padding:0 5px;border-radius:4px;
background:var(--warn-soft);border:1px solid var(--warn-line);color:var(--warn);font-size:9.5px;font-weight:650;
letter-spacing:.01em;white-space:nowrap;flex:0 0 auto}
.deltag svg{width:9px;height:9px;flex:0 0 auto;stroke-width:1.9}
.card.del,.row.del{border-color:var(--warn-line)}
.card.del:hover,.row.del:hover{border-color:rgba(245,158,11,.55);
box-shadow:0 16px 36px -20px rgba(245,158,11,.28)}
.card.del::before,.row.del::before{content:'';position:absolute;left:-1px;top:11px;bottom:11px;width:3px;
border-radius:0 3px 3px 0;background:var(--warn-grad,linear-gradient(180deg,#fbbf24,#d97706))}
.card.del .track > i{background:var(--warn)}
/* 访问圆环：整张卡片的右上角。已完成段跟主色走（原来用墨色，换主题时纹丝不动，
   跟卡片底部的主色倒计时条放一起很割裂）；未走完的轨道仍用淡墨，不抢戏 */
.ring{position:absolute;top:12px;right:12px;width:42px;height:42px;border-radius:50%;
display:grid;place-items:center;
background:conic-gradient(rgba(var(--brand-rgb),.75) calc(var(--p,0) * 1%), rgba(var(--ink-rgb),.12) 0)}
.ring::after{content:'';position:absolute;inset:4px;border-radius:50%;background:var(--surface,#14171d)}
.ring .in{position:relative;z-index:1;display:flex;flex-direction:column;align-items:center;line-height:1;gap:2px}
.ring b{font-size:12px;font-weight:650;color:var(--ink,#e8eaf0);font-variant-numeric:tabular-nums;letter-spacing:-.03em}
.ring b.sm{font-size:9.5px}
.ring i{font-style:normal;font-size:8px;color:var(--ink-4,#4d5357);letter-spacing:.02em}
.card:hover .ring{background:conic-gradient(rgba(var(--brand-rgb),.95) calc(var(--p,0) * 1%), rgba(var(--ink-rgb),.16) 0)}
/* 整卡可点：一层覆盖式链接，复制按钮浮在上面 */
.hit{position:absolute;inset:0;z-index:1;border-radius:inherit}
.cbtn{position:absolute;z-index:3;top:11px;right:61px;width:26px;height:26px;padding:0;
display:grid;place-items:center;border:1px solid transparent;border-radius:8px;background:transparent;
color:var(--ink-4,#4d5357);cursor:pointer;transition:color .16s,background .16s,border-color .16s}
.cbtn:hover{color:var(--brand);background:rgba(var(--ink-rgb),.09);border-color:rgba(var(--brand-rgb),.28)}
.cbtn:active{transform:scale(.94)}
.cbtn:focus-visible{outline:2px solid rgba(var(--brand-rgb),.45);outline-offset:2px}
.cbtn svg{width:13px;height:13px;display:block}
.cbtn .ic-done{display:none;stroke-width:2.2}
.cbtn.done{color:var(--brand);background:rgba(var(--brand-rgb),.18);border-color:rgba(var(--brand-rgb),.36)}
.cbtn.done .ic-copy{display:none}
.cbtn.done .ic-done{display:block}
.cbtn.fail{color:var(--danger);background:var(--danger-soft);border-color:var(--danger-line)}
.cbtn .tip{position:absolute;top:calc(100% + 7px);right:0;transform:scale(.92);
transform-origin:100% 0;padding:3px 8px;border-radius:6px;background:var(--tip-bg);color:var(--tip-ink);
font-size:11px;font-weight:600;line-height:1.4;white-space:nowrap;opacity:0;
pointer-events:none;transition:opacity .16s,transform .16s;z-index:4}
.cbtn.done .tip{opacity:1;transform:scale(1)}
.cbtn.fail .tip{background:var(--danger);color:#fff;opacity:1;transform:scale(1)}
/* ---------- 列表模式（独立结构，不复用卡片） ---------- */
.rows{display:flex;flex-direction:column;gap:8px;padding-top:14px;margin-bottom:18px}
.rows[hidden]{display:none}
.row{position:relative;display:grid;
grid-template-columns:minmax(0,240px) minmax(0,1fr) auto 36px 170px 28px;
grid-template-areas:"main desc tags ring foot copy";align-items:center;gap:14px;
background:var(--surface,#14171d);border:1px solid rgba(var(--ink-rgb),.1);border-radius:12px;padding:10px 14px;
transition:border-color .16s,box-shadow .16s}
.row[hidden]{display:none}
.row:hover{border-color:rgba(var(--brand-rgb),.42);box-shadow:var(--shadow-2)}
.rmain{grid-area:main;min-width:0}
.rname{display:block;font-weight:650;font-size:13.5px;letter-spacing:-.01em;color:var(--ink,#e8eaf0);
white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.rname .kind{margin-left:6px;vertical-align:1px}
.rmeta{margin-top:3px;font-size:11.5px;color:var(--ink-4,#4d5357);font-variant-numeric:tabular-nums;
white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.rdesc{grid-area:desc;margin:0;min-width:0;font-size:12px;color:var(--ink-2,#a1a5aa);line-height:1.5;
white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.rtags{grid-area:tags;display:flex;gap:5px;flex-wrap:nowrap;overflow:hidden;min-width:0}
.rring{grid-area:ring;position:relative;width:32px;height:32px;border-radius:50%;display:grid;
place-items:center;background:conic-gradient(rgba(var(--brand-rgb),.75) calc(var(--p,0) * 1%), rgba(var(--ink-rgb),.12) 0)}
.rring::after{content:'';position:absolute;inset:3px;border-radius:50%;background:var(--surface,#14171d)}
.rring .in{position:relative;z-index:1;display:flex;flex-direction:column;align-items:center;line-height:1;gap:1px}
.rring b{font-size:10.5px;font-weight:650;color:var(--ink,#e8eaf0);font-variant-numeric:tabular-nums;letter-spacing:-.03em}
.rring b.sm{font-size:8.5px}
.rring i{font-style:normal;font-size:6.5px;color:var(--ink-4,#4d5357)}
.rfoot{grid-area:foot;min-width:0}
.rfoot .cdrow{margin-bottom:5px}
.rfoot .cd{font-size:12px}
.rfoot .cdend{font-size:10px}
.cbtn.inflow{position:relative;z-index:3;top:auto;right:auto;grid-area:copy;width:26px;height:26px}
.cbtn.inflow .tip{right:auto;left:50%;transform:translateX(-50%) scale(.92);transform-origin:50% 0}
.cbtn.inflow.done .tip,
.cbtn.inflow.fail .tip{transform:translateX(-50%) scale(1)}
@media (max-width:900px){
  .row{grid-template-columns:minmax(0,1fr) 34px 152px 28px;grid-template-areas:"main ring foot copy"}
  .rdesc,.rtags{display:none}
}
@media (max-width:620px){
  .row{grid-template-columns:minmax(0,1fr) 36px 28px;
  grid-template-areas:"main ring copy" "foot foot foot";gap:8px 8px;padding:11px 12px}
  .rring{width:34px;height:34px;align-self:start}
  .cbtn.inflow{align-self:start;justify-self:end}
  .card .cbtn{top:9px;right:58px}
}
.blank{margin-top:14px;text-align:center;color:var(--ink-3,#757a7e);padding:56px 0;
border:1px dashed rgba(var(--ink-rgb),.16);border-radius:12px;font-size:13px}
/* ---------- 分页器 ---------- */
.pager{display:flex;align-items:center;justify-content:center;gap:10px;flex-wrap:wrap;margin:0 0 30px}
.pager[hidden]{display:none}
.pgnums{display:flex;align-items:center;gap:4px}
.pgbtn{min-width:30px;height:30px;padding:0 8px;border-radius:8px;border:1px solid rgba(var(--ink-rgb),.13);
background:var(--surface,#14171d);color:var(--ink-2,#a1a5aa);font:600 12px/1 inherit;cursor:pointer;display:inline-flex;
align-items:center;justify-content:center;font-variant-numeric:tabular-nums;
transition:color .16s,border-color .16s,background .16s}
.pgbtn:hover:not(:disabled):not(.on){color:var(--brand);border-color:var(--brand-line);background:rgba(var(--brand-rgb),.12)}
.pgbtn:disabled{opacity:.4;cursor:not-allowed}
.pgbtn.on{background:var(--brand);border-color:transparent;color:var(--brand-ink,#fff);box-shadow:inset 0 1px 0 rgba(255,255,255,.14)}
.pgbtn.nav{padding:0 11px}
.pgbtn.gap{min-width:14px;border-color:transparent;background:transparent;color:var(--ink-4,#4d5357);
cursor:default;padding:0}
.per{height:30px;padding:0 6px;border-radius:8px;border:1px solid rgba(var(--ink-rgb),.13);background:var(--surface,#14171d);
font-size:12px;color:var(--ink,#e8eaf0);outline:none;cursor:pointer}
.per:focus{border-color:rgba(var(--brand-rgb),.55)}
.trunc{margin:0 0 30px;text-align:center;font-size:11.5px;color:var(--ink-4,#4d5357)}
.trunc[hidden]{display:none}
@media (max-width:900px){
  .grid.list .desc{display:none}
}
@media (max-width:620px){
  .wrap{padding:0 14px 60px}
  .dock{margin:0 -14px;padding:10px 14px 0}
  h1{font-size:20px;line-height:1.25}
  .sub{font-size:11.5px;margin-top:3px}
  header{margin-bottom:10px}
  .hgroup{gap:9px}
  .hgroup .mark{width:26px;height:26px;border-radius:8px}
  .author{margin-bottom:10px;padding:8px 10px;gap:9px}
  .author .am span{display:none}
  .tools{margin-bottom:8px;gap:6px}
  .tools .spacer{display:none}
  .cnt{display:none}
  .sort{order:2;flex:0 0 auto;height:28px}
  .tools .sort.owner{order:1;max-width:124px;height:28px}
  /* 输入框自带固有最小宽度，不给 min-width:0 就会把「成员+排序+搜索」挤成两行 */
  .search{flex:1 1 90px;width:auto;min-width:0;order:3;height:28px}
  .seg button{height:24px;padding:0 9px;font-size:11.5px}
  .seg.icons button{width:26px}
  /* 标签条本来就是一行横滑，这里只收紧间距 */
  .tagsbar{margin-bottom:8px}
  .pager{gap:6px;margin-bottom:22px}
  .pgbtn{min-width:26px;height:26px;font-size:11.5px}
  .pgbtn.nav{padding:0 8px}
  .per{height:26px;font-size:11.5px}
  .grid,.wrap[data-cols] .grid{grid-template-columns:1fr;padding-top:10px}
  .cbtn,.pgbtn{min-width:36px;min-height:36px}
  .tagsbar{overflow-x:auto;flex-wrap:nowrap;scrollbar-width:none;-webkit-overflow-scrolling:touch}
  .tagsbar::-webkit-scrollbar{display:none}
  .tagsbar button{flex:0 0 auto}
  .rows{padding-top:10px}
  .grid.list .card{flex-wrap:wrap;gap:8px 10px;padding:11px 12px}
  .grid.list .top{flex:1 1 100%;order:1}
  .grid.list .tags{order:4;flex:1 1 100%}
  .grid.list .ring{order:2;position:absolute;top:10px;right:10px;width:36px;height:36px}
  .grid.list .foot{order:3;flex:1 1 100%}
}
/* ---------- 页脚（站点标识 / 订阅） ---------- */
.pfoot{display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap;
margin:auto 0 0;padding-top:15px;border-top:1px solid rgba(var(--ink-rgb),.09);
color:var(--ink-3,#757a7e);font-size:12px;line-height:1.5}
.pfoot .fleft{display:flex;align-items:center;gap:7px;min-width:0}
.pfoot .fleft .mark{width:15px;height:15px;border-radius:25%;flex:0 0 auto;box-shadow:none}
.pfoot b{font-weight:600;color:var(--ink-2,#a1a5aa)}
.pfoot .sep{color:rgba(var(--ink-rgb),.25)}
.flinks{display:flex;align-items:center;gap:16px}
.flink{display:inline-flex;align-items:center;gap:5px;color:var(--ink-3,#757a7e);font-size:12px;
font-weight:500;transition:color .16s}
.flink:hover{color:var(--brand)}
.flink svg{opacity:.85;flex:0 0 auto}
/* AGPL 署名链接：别太抢眼，但也不能被截断或藏起来 */
.flink.credit{color:var(--ink-4,#4d5357);font-size:11.5px;letter-spacing:.01em}
.flink.credit:hover{color:var(--brand)}
/* ---------- 备案信息（页脚最后一行，居中） ---------- */
.legal{display:flex;align-items:center;justify-content:center;gap:12px;flex-wrap:wrap;
margin-top:12px;padding-top:12px;border-top:1px solid rgba(var(--ink-rgb),.07);
color:var(--ink-3,#757a7e);font-size:12px;line-height:1.5}
.legal .legalink{display:inline-flex;align-items:center;gap:5px;color:var(--ink-3,#757a7e);
font-weight:500;transition:color .16s}
.legal .legalink:hover{color:var(--brand)}
.legal .legalbadge{height:14px;width:auto;display:block;flex:0 0 auto}
.legal .legal-sep{color:rgba(var(--ink-rgb),.25)}
/* 窄屏：竖线分隔符在换行时会掉到行首（"| 隐私政策"），干脆不显示，靠间距分隔 */
@media (max-width:560px){.legal{gap:8px 14px;margin-top:10px}.legal .legal-sep{display:none}}
@media (max-width:560px){.pfoot{justify-content:flex-start;gap:10px}}
"""

PORTAL_JS = """
(function(){
  var off=0;  // 页面里的 NOW 已经废弃：倒计时一律按浏览器自己的 Date.now() 走
  var grid=document.getElementById('grid'), rows=document.getElementById('rows');
  var dock=document.querySelector('.dock');
  var cards=[].slice.call(grid.querySelectorAll('.card'));
  var rnodes=[].slice.call(rows.querySelectorAll('.row'));
  // 一个项目同时有「卡片」和「列表行」两个壳子，筛选/排序/分页必须成对操作，
  // 所以先按顺序配成组，后面所有逻辑只认 items。
  var items=[];
  for(var i=0;i<cards.length;i++) items.push({c:cards[i], r:rnodes[i]||null});
  var cnt=document.getElementById('cnt'), blank=document.getElementById('blank');
  var pager=document.getElementById('pager'), pgnums=document.getElementById('pgnums');
  var perSel=document.getElementById('per');
  var state={kind:'all',q:'',tag:'',owner:'',sort:'created',tf:'',page:1,per:24,view:''};
  // v2.7.0：筛选条件 ⇄ 地址栏。SERVER=1 表示项目超过上限、由服务端按参数筛选，
  // 改条件要整页跳转重新取数；否则只在前端筛，用 replaceState 改地址不刷新。
  var SERVER=__SERVER__;
  (function(){
    var u=new URLSearchParams(location.search);
    var k=u.get('type')||u.get('c')||'';
    if(['static','link','zip'].indexOf(k)>=0) state.kind=k;
    state.q=u.get('q')||''; state.tag=u.get('tag')||''; state.owner=u.get('owner')||'';
    if(['exp','views','name'].indexOf(u.get('sort'))>=0) state.sort=u.get('sort');
    if(['7d','30d','soon'].indexOf(u.get('t'))>=0) state.tf=u.get('t');
    var pg=parseInt(u.get('page'),10); if(pg>1) state.page=pg;
    if(u.get('view')==='list'||u.get('view')==='grid') state.view=u.get('view');
  })();
  function buildQS(){
    var u=new URLSearchParams();
    if(state.kind!=='all') u.set('type',state.kind);
    if(state.q) u.set('q',state.q);
    if(state.tag) u.set('tag',state.tag);
    if(state.owner) u.set('owner',state.owner);
    if(state.sort!=='created') u.set('sort',state.sort);
    if(state.tf) u.set('t',state.tf);
    if(state.page>1) u.set('page',state.page);
    if(state.view) u.set('view',state.view);
    var s=u.toString(); return s?'?'+s:'';
  }
  var navT=null;
  function syncURL(serverKeyChanged){
    var qs=buildQS();
    if(SERVER && serverKeyChanged){
      clearTimeout(navT);
      navT=setTimeout(function(){ location.href=location.pathname+qs; }, state.q?450:0);
      return;
    }
    try{ history.replaceState(null,'',location.pathname+qs+location.hash); }catch(e){}
  }
  function pad(n){return n<10?'0'+n:''+n}
  function fmt(ms){
    if(ms<=0) return '已到期';
    var s=Math.floor(ms/1000),d=Math.floor(s/86400),h=Math.floor(s%86400/3600),
        m=Math.floor(s%3600/60),sec=s%60;
    if(d>0) return d+'天'+h+'h';
    return h+':'+pad(m)+':'+pad(sec);
  }
  function tick(){
    var now=Date.now()+off;
    items.forEach(function(it){
      var c=it.c, exp=+c.dataset.exp; if(!exp) return;
      var left=exp-now, cd=c.querySelector('.cd'), bar=c.querySelector('.track');
      var warn=left>0&&left<2*3600e3, dead=left<=0;
      if(cd){
        cd.textContent = dead ? '已到期' : fmt(left);
        cd.classList.toggle('warn',warn); cd.classList.toggle('dead',dead);
      }
      if(bar){
        var total=+c.dataset.total||1;
        var pct=Math.max(1.5,Math.min(100,left/total*100));
        bar.firstElementChild.style.width=(dead?0:pct)+'%';
        bar.classList.toggle('warn',warn); bar.classList.toggle('dead',dead);
      }
    });
  }
  function cmp(a,b){
    if(state.sort==='exp'){ return (+a.dataset.exp||Infinity)-(+b.dataset.exp||Infinity); }
    if(state.sort==='views'){ return (+b.dataset.views||0)-(+a.dataset.views||0); }
    if(state.sort==='name'){ return a.dataset.title.localeCompare(b.dataset.title,'zh'); }
    // 推荐优先只在「最新创建」这一档生效：切到别的排序还硬插队，
    // 按名称排就成了假排序，用户会以为列表坏了。
    var ra=a.dataset.rec==='1', rb=b.dataset.rec==='1';
    if(ra!==rb) return ra?-1:1;
    return (+b.dataset.created||0)-(+a.dataset.created||0);
  }
  function renderPager(total,pages){
    if(!pager||!pgnums) return;
    // 只有一页时收起页码，但「每页 N」必须留着——
    // 否则选了「全部显示」把分页器整块藏掉，就再也切不回来了。
    var show = total>0 && (pages>1 || state.per===0);
    pager.hidden = !show;
    if(!show || pages<=1){ pgnums.innerHTML=''; return; }
    var h='';
    h+='<button class="pgbtn nav" data-p="'+(state.page-1)+'"'+ (state.page<=1?' disabled':'') +'>‹ 上一页</button>';
    var list=[1], prev=0, k;
    for(k=state.page-2;k<=state.page+2;k++){ if(k>1&&k<pages) list.push(k); }
    list.push(pages);
    list.forEach(function(n){
      if(prev && n-prev>1) h+='<span class="pgbtn gap">…</span>';
      h+='<button class="pgbtn'+(n===state.page?' on':'')+'" data-p="'+n+'">'+n+'</button>';
      prev=n;
    });
    h+='<button class="pgbtn nav" data-p="'+(state.page+1)+'"'+ (state.page>=pages?' disabled':'') +'>下一页 ›</button>';
    pgnums.innerHTML=h;
    [].forEach.call(pgnums.querySelectorAll('button[data-p]'),function(b){
      b.onclick=function(){
        var p=+b.dataset.p;
        if(p<1||p>pages||p===state.page) return;
        state.page=p; apply(false); toList();
      };
    });
  }
  function toList(){
    var box=(grid.hidden?rows:grid);
    var top=box.getBoundingClientRect().top+(window.pageYOffset||0)-(dock?dock.offsetHeight:0)-8;
    if(top<0) top=0;
    if(Math.abs(top-(window.pageYOffset||0))>40) window.scrollTo({top:top,behavior:'smooth'});
  }
  function tfOk(d){
    if(!state.tf) return true;
    var now=Date.now()+off, day=864e5;
    if(state.tf==='7d') return (+d.created||0)>=now-7*day;
    if(state.tf==='30d') return (+d.created||0)>=now-30*day;
    if(state.tf==='soon'){ var e=+d.exp||0; return e>0 && e<=now+7*day; }
    return true;
  }
  function apply(reset, sk){
    if(reset) state.page=1;
    var q=state.q.toLowerCase(), sel=[];
    items.forEach(function(it){
      var d=it.c.dataset, tags=(d.tags||'').split('|').filter(Boolean);
      var hay=(d.title||'')+' '+tags.join(' ')+' '+(d.oname||'');
      var ok = (state.kind==='all'||d.kind===state.kind)
        && (!state.owner||d.owner===state.owner)
        && (!state.tag||tags.indexOf(state.tag)>=0)
        && tfOk(d)
        && (!q||hay.toLowerCase().indexOf(q)>=0);
      if(ok) sel.push(it);
    });
    sel.sort(function(a,b){ return cmp(a.c,b.c); });
    var total=sel.length, per=state.per;
    var pages=per>0?Math.max(1,Math.ceil(total/per)):1;
    if(state.page>pages) state.page=pages;
    if(state.page<1) state.page=1;
    var from=per>0?(state.page-1)*per:0;
    var to=per>0?Math.min(total,from+per):total;
    items.forEach(function(it){ it.c.hidden=true; if(it.r) it.r.hidden=true; });
    sel.forEach(function(it,i){
      it.c.style.order=i; if(it.r) it.r.style.order=i;
      var vis=i>=from&&i<to;
      it.c.hidden=!vis; if(it.r) it.r.hidden=!vis;
    });
    if(cnt){
      cnt.textContent = !total ? '0 个'
        : (per>0&&pages>1) ? '第 '+(from+1)+'–'+to+' / 共 '+total+' 个'
        : '共 '+total+' 个';
    }
    if(blank) blank.hidden = total>0;
    renderPager(total,pages);
    if(apply._ready) syncURL(!!sk);
  }
  document.querySelectorAll('.seg[data-kind] button').forEach(function(b){
    b.onclick=function(){
      state.kind=b.dataset.v;
      document.querySelectorAll('.seg[data-kind] button').forEach(function(x){x.classList.toggle('on',x===b)});
      apply(true,1);
    };
  });
  document.querySelectorAll('.seg[data-kind] button').forEach(function(x){ x.classList.toggle('on', x.dataset.v===state.kind); });
  var q=document.getElementById('q');
  if(q){ q.value=state.q; q.oninput=function(){ state.q=q.value.trim(); apply(true,1); }; }
  var s=document.getElementById('sort');
  if(s){ s.value=state.sort; s.onchange=function(){ state.sort=s.value; apply(true,1); }; }
  var tfs=document.getElementById('tf');
  if(tfs){ tfs.value=state.tf; tfs.onchange=function(){ state.tf=tfs.value; apply(true,1); }; }
  var ow=document.getElementById('owner');
  if(ow){ if(state.owner) ow.value=state.owner; ow.onchange=function(){ state.owner=ow.value; apply(true,1); }; }
  // 快捷键：/ 或 Ctrl/⌘+K 聚焦搜索；Esc 清空搜索
  document.addEventListener('keydown',function(e){
    var t=e.target, typing=t&&(t.tagName==='INPUT'||t.tagName==='TEXTAREA'||t.tagName==='SELECT'||t.isContentEditable);
    if(((e.ctrlKey||e.metaKey)&&(e.key==='k'||e.key==='K')) || (!typing&&e.key==='/')){
      if(q){ e.preventDefault(); q.focus(); q.select(); }
    } else if(e.key==='Escape' && t===q){
      if(q.value){ q.value=''; state.q=''; apply(true,1); } else q.blur();
    }
  });
  if(perSel){
    var savedPer=24;
    try{ var pv=localStorage.getItem('pv_per'); if(pv!==null) savedPer=+pv; }catch(e){}
    if([0,24,48,96].indexOf(savedPer)>=0){ state.per=savedPer; perSel.value=String(savedPer); }
    perSel.onchange=function(){
      state.per=+perSel.value;
      try{ localStorage.setItem('pv_per',perSel.value); }catch(e){}
      apply(true);
    };
  }
  // 卡片 / 列表视图，选过的记在 localStorage
  var vs=document.getElementById('viewseg');
  function setView(v){
    var list = v==='list';
    grid.hidden = list; rows.hidden = !list;
    if(vs) [].forEach.call(vs.children,function(x){ x.classList.toggle('on', x.dataset.view===v); });
    try{ localStorage.setItem('pv_view', v); }catch(e){}
  }
  if(vs){
    var saved='grid';
    try{ saved=localStorage.getItem('pv_view')||'grid'; }catch(e){}
    if(state.view) saved=state.view;
    setView(saved==='list'?'list':'grid');
    [].forEach.call(vs.children,function(b){ b.onclick=function(){ setView(b.dataset.view); state.view=b.dataset.view; syncURL(false); }; });
  }
  // 快捷复制链接：成功后打勾 + 冒出「已复制」，失败标红「复制失败」
  function mark(btn, ok){
    btn.classList.remove('done','fail');
    btn.classList.add(ok?'done':'fail');
    var tip=btn.querySelector('.tip');
    if(tip) tip.textContent = ok?'已复制':'复制失败';
    clearTimeout(btn._t);
    btn._t=setTimeout(function(){ btn.classList.remove('done','fail'); },1600);
  }
  function copyText(text){
    if(navigator.clipboard&&window.isSecureContext){
      return navigator.clipboard.writeText(text);
    }
    return new Promise(function(res,rej){
      var ta=document.createElement('textarea');
      ta.value=text; ta.setAttribute('readonly','');
      ta.style.cssText='position:fixed;top:0;left:-9999px;opacity:0';
      document.body.appendChild(ta); ta.select();
      try{ document.execCommand('copy')?res():rej(new Error('copy failed')); }
      catch(e){ rej(e); }
      finally{ document.body.removeChild(ta); }
    });
  }
  function absUrl(p){
    // 外链项目的 data-path 本身就是完整 URL，别再拼 origin
    return /^https?:\\/\\//i.test(p) ? p : location.origin + p;
  }
  [].forEach.call(document.querySelectorAll('.cbtn'),function(b){
    b.addEventListener('click',function(e){
      e.preventDefault(); e.stopPropagation();
      copyText(absUrl(b.dataset.path))
        .then(function(){ mark(b,true); })
        .catch(function(){ mark(b,false); });
    });
  });
  var gb=document.getElementById('gonebar');
  if(gb&&/[?&]gone=1(&|$)/.test(location.search)){ gb.hidden=false; }
  var tb=document.getElementById('tagsbar');
  function syncFade(){
    if(!tb) return;
    var more=tb.scrollWidth-tb.clientWidth>1;
    tb.classList.toggle('fade-l', more && tb.scrollLeft>2);
    tb.classList.toggle('fade-r', more && tb.scrollLeft+tb.clientWidth<tb.scrollWidth-2);
  }
  if(tb){
    var BAR_LIMIT=__TAGBAR__, REC_TAG=__REC__;
    var tagCount={}, order=[];
    cards.forEach(function(c){
      (c.dataset.tags||'').split('|').forEach(function(t){
        if(!t) return;
        if(tagCount[t]===undefined){ tagCount[t]=0; order.push(t); }
        tagCount[t]++;
      });
    });
    // 同频按首次出现顺序（order 的下标）排，保证每次刷新位置稳定。
    var shown=order.slice().sort(function(a,b){
      return (tagCount[b]-tagCount[a]) || (order.indexOf(a)-order.indexOf(b));
    });
    // 「推荐」是保留标签：钉在第一位，且不占下面的数量上限——
    // 它只有一两个项目在用，按引用次数排会被挤到后面甚至被截掉。
    var hasRec=false;
    var recAt=shown.indexOf(REC_TAG);
    if(recAt>=0){ hasRec=true; shown.splice(recAt,1); }
    var hiddenTags=0;
    if(BAR_LIMIT>0 && shown.length>BAR_LIMIT){
      hiddenTags=shown.length-BAR_LIMIT;
      shown=shown.slice(0,BAR_LIMIT);
      // 正在筛的那个标签必须留在条上，不然会出现「筛选中却看不到选中项」
      if(state.tag && shown.indexOf(state.tag)<0){ shown[shown.length-1]=state.tag; }
    }
    function chip(text, val, cls){
      var b=document.createElement('button');
      b.type='button';
      b.textContent=text;
      b.dataset.tag=val;
      if(cls) b.className=cls;
      b.classList.toggle('on', state.tag===val);
      b.onclick=function(){
        state.tag = (val===state.tag) ? '' : val;
        [].forEach.call(tb.children,function(x){ x.classList.toggle('on', (x.dataset.tag||'')===state.tag); });
        apply(true,1);
      };
      tb.appendChild(b);
      return b;
    }
    // 头部固定一个「全部」：标签多了横滑到右边时，清空筛选不用往回滑
    chip('全部','','tball');
    if(hasRec){ chip(REC_TAG, REC_TAG, 'rectag'); }
    shown.forEach(function(t){ chip(t, t, ''); });
    if(hiddenTags){
      var moreBtn=document.createElement('button');
      moreBtn.type='button';
      moreBtn.className='tmore';
      moreBtn.textContent='还有 '+hiddenTags+' 个';
      moreBtn.title='标签条只显示最常用的 '+BAR_LIMIT+' 个。要放宽：设置 → 标签规则 → 门户标签条';
      tb.appendChild(moreBtn);
    }
    tb.addEventListener('scroll',syncFade,{passive:true});
    // 鼠标滚轮竖着滚 → 横着滑，标签多的时候不用去抓滚动条
    tb.addEventListener('wheel',function(e){
      if(Math.abs(e.deltaY)<=Math.abs(e.deltaX)) return;
      if(tb.scrollWidth<=tb.clientWidth) return;
      tb.scrollLeft+=e.deltaY;
      e.preventDefault();
    },{passive:false});
    window.addEventListener('resize',syncFade);
    syncFade();
  }
  tick(); setInterval(tick,1000); apply(false); apply._ready=true; if(tb) syncFade();
})();
"""

KIND_LABEL = {"static": "静态站", "link": "外链", "zip": "压缩包"}

# 「到期删除」标记：门户卡片/列表行/预览页共用同一套文案与图标
TRASH_ICON = (
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-linecap="round" '
    'stroke-linejoin="round" aria-hidden="true">'
    '<path d="M2.9 4.4h10.2M6.4 4.4V3h3.2v1.4"/>'
    '<path d="M4.4 4.4l.55 8c0 .6.5 1.05 1.1 1.05h4.3c.6 0 1.05-.45 1.1-1.05l.55-8"/>'
    '<path d="M6.8 6.9v3.5M9.2 6.9v3.5"/></svg>'
)
DEL_TAG = (
    '<span class="deltag" title="到期后自动删除文件与记录，不可恢复">'
    f'{TRASH_ICON}到期删除</span>'
)

# 推荐徽章上的五角星：卡片标题同级、列表行标题前都用它
REC_STAR = (
    '<svg viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">'
    '<path d="M8 1.5l1.9 4.1 4.5.5-3.4 3 1 4.4L8 11.3 4 13.5l1-4.4-3.4-3 4.5-.5L8 1.5Z"/></svg>'
)

# 卡片上的复制按钮：复制图标 + 打勾图标（点击后切换）
COPY_ICON = (
    '<svg class="ic-copy" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"'
    ' stroke-linecap="round" stroke-linejoin="round">'
    '<path d="M6.5 6.5V3.8c0-.7.6-1.3 1.3-1.3h4.4c.7 0 1.3.6 1.3 1.3v4.9c0 .7-.6 1.3-1.3 1.3H7.8'
    'c-.7 0-1.3-.6-1.3-1.3Z"/>'
    '<path d="M3.5 7.5h5.2c.7 0 1.3.6 1.3 1.3v4.4c0 .7-.6 1.3-1.3 1.3H3.5c-.7 0-1.3-.6-1.3-1.3V8.8'
    'c0-.7.6-1.3 1.3-1.3Z"/></svg>'
    '<svg class="ic-done" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2"'
    ' stroke-linecap="round" stroke-linejoin="round"><path d="M3.5 8.6 6.4 11.5 12.5 5.2"/></svg>'
)

# 16×16 线性图标（stroke=currentColor），门户作者区用
ICONS = {
    "github": '<path d="M6 5 3 8l3 3"/><path d="M10 5l3 3-3 3"/>',
    "x": '<path d="M4 4l8 8"/><path d="M12 4l-8 8"/>',
    "mail": '<rect x="2.6" y="4" width="10.8" height="8" rx="1.6"/>'
            '<path d="M3.2 5.1 8 8.6l4.8-3.5"/>',
    "globe": '<circle cx="8" cy="8" r="5.4"/><path d="M2.7 8h10.6"/>'
             '<path d="M8 2.6c1.6 1.7 2.4 3.5 2.4 5.4S9.6 12.7 8 13.4C6.4 12.7 5.6 11 5.6 8S6.4 4.3 8 2.6Z"/>',
    "music": '<path d="M9.7 3.2v6.4a2.2 2.2 0 1 1-1.9-2.2"/>'
             '<path d="M9.7 3.2c.3 1.6 1.3 2.5 2.9 2.7"/>',
    "chat": '<path d="M13.4 7.6c0 2.2-2.2 4-4.9 4-.5 0-1-.1-1.5-.2l-2.4 1 .6-1.9'
            'C3.7 9.8 3.1 8.8 3.1 7.6c0-2.2 2.2-4 4.9-4s5.4 1.8 5.4 4Z"/>',
    "play": '<rect x="2.4" y="4.4" width="11.2" height="8" rx="2"/><path d="M6.7 7l2.9 1.6-2.9 1.6Z"/>',
    "star": '<path d="M8 2.8l1.6 3.3 3.6.5-2.6 2.5.6 3.6L8 11l-3.2 1.7.6-3.6L2.8 6.6l3.6-.5Z"/>',
    "rss": '<circle cx="4.7" cy="11.3" r="1.1"/><path d="M3.6 8.3a4.2 4.2 0 0 1 4.1 4.1"/>'
           '<path d="M3.6 4.9a7.6 7.6 0 0 1 7.5 7.5"/>',
    "link": '<path d="M6.6 9.4 9.4 6.6"/><path d="M8.1 4.8l1-1a2.5 2.5 0 0 1 3.5 3.5l-1 1"/>'
            '<path d="M7.9 11.2l-1 1a2.5 2.5 0 0 1-3.5-3.5l1-1"/>',
}

ICON_TPL = (
    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" '
    'stroke-linecap="round" stroke-linejoin="round">{}</svg>'
)


def _author_block(author: dict | None) -> str:
    """门户顶部的作者条：头像首字母 + 名字 + 简介 + 一排链接。"""
    if not author:
        return ""
    name = (author.get("name") or "").strip()
    bio = (author.get("bio") or "").strip()
    links = author.get("links") or []
    if not (name or bio or links):
        return ""
    initial = name[:1].upper() if name else "·"
    links_html = ""
    for l in links:
        icon = ICONS.get(l.get("type", "link"), ICONS["link"])
        label = escape(l.get("label") or "")
        url = escape(l.get("url") or "#")
        cls = "alink only-icon" if len(label) > 6 else "alink"
        links_html += (
            f'<a class="{cls}" href="{url}" target="_blank" rel="noopener noreferrer" '
            f'title="{label}">{ICON_TPL.format(icon)}<span>{label}</span></a>'
        )
    meta = f'<b>{escape(name)}</b>' if name else ""
    if bio:
        meta += f'<span title="{escape(bio, quote=True)}">{escape(bio)}</span>'
    return (
        f'<div class="author"><div class="ava">{escape(initial)}</div>'
        f'<div class="am">{meta}</div>'
        f'<div class="alinks">{links_html}</div></div>'
    )


def _remain_text(ms: int) -> str:
    """剩余时长的人话表述（与前端 JS 保持一致，用于首屏无 JS 时也能看）。"""
    if ms <= 0:
        return "已到期"
    s = ms // 1000
    d, h = s // 86400, (s % 86400) // 3600
    if d > 0:
        return f"剩余 {d}天{h}h"
    return f"剩余 {h}:{(s % 3600) // 60:02d}:{s % 60:02d}"


def _fmt_day(ts: int) -> str:
    from datetime import datetime

    return datetime.fromtimestamp(ts / 1000).strftime("%m-%d %H:%M")


# 标签糖在 10.5px 下的粗略字宽：中文按全角算，其余按半角算。
# 不是像素级精确，但只要保证「估算 ≤ 实际」就不会把卡片撑出格子。
_CHIP_CJK = 10.8
_CHIP_ASCII = 6.1
_CHIP_PAD = 16.0  # 左右 padding 7*2 + 边框 1*2
_CHIP_GAP = 5.0


def _chip_px(text: str) -> float:
    w = 0.0
    for ch in text:
        w += _CHIP_CJK if ord(ch) > 0x2E7F else _CHIP_ASCII
    return w + _CHIP_PAD


def _fit_tags(tags: list[str], budget: float) -> str:
    """按像素预算把标签排成一行，装不下的折成 +N。

    卡片宽度是弹性的、标签长度也是弹性的：纯 CSS 用 wrap 会把卡片撑高，
    用 nowrap 又会把最后一个标签裁掉半截。这里先按字宽估一遍，
    保证「至少一个完整标签 + 明确告诉你还剩几个」，多余的挂 title 里。
    """
    if not tags:
        return ""
    shown, used = 0, 0.0
    for i, t in enumerate(tags):
        rest = len(tags) - i - 1
        need = _chip_px(t) + (_CHIP_GAP if shown else 0.0)
        reserve = _chip_px(f"+{rest}") + _CHIP_GAP if rest > 0 else 0.0
        if shown and used + need + reserve > budget:
            break
        used += need
        shown += 1
    hidden = len(tags) - shown
    html = "".join(f'<span class="tag">{escape(t)}</span>' for t in tags[:shown])
    if hidden:
        tip = escape("还有：" + "、".join(tags[shown:]), quote=True)
        html += f'<span class="tag more" title="{tip}">+{hidden}</span>'
    return html


def _owner_name(p: dict) -> str:
    """项目归属人。门户上永远要有一个名字，不能出现「—」。"""
    o = p.get("owner") or {}
    return (o.get("display_name") or o.get("username") or "").strip() or "站点"


def portal_page(
    items: list[dict],
    site_title: str,
    subtitle: str,
    server_now: int,
    logged_in: bool,
    author: dict | None = None,
    accent: str | None = None,
    truncated: int = 0,
    tag_limit: int = 0,
    cols: int = 0,
    server_mode: bool = False,
    owner_opts: list | None = None,
    total_public: int | None = None,
    base_url: str = "",
) -> str:
    accent = accent or theme.current()
    cols_attr = f' data-cols="{cols}" style="--pcols:{cols}"' if cols in (3, 4, 5) else ''
    max_views = max([(p.get("views") or 0) for p in items] or [0]) or 1
    # 成员列表：门户按成员筛选，选项从当前可见项目里现算，不额外查库
    owners: dict[int, list] = {}
    for p in items:
        oid = p.get("owner_id") or 0
        rec = owners.setdefault(oid, [_owner_name(p), 0])
        rec[1] += 1
    if owner_opts is not None:
        # 服务端筛选模式：成员下拉用全站统计，不随当前筛选结果缩水
        owner_opts = [(oid or 0, [name, n]) for oid, name, n in owner_opts]
    else:
        owner_opts = sorted(owners.items(), key=lambda kv: (-kv[1][1], kv[1][0]))
    cards: list[str] = []
    rows: list[str] = []
    for p in items:
        exp = p["expires_at"] or 0
        created = p.get("created_at") or server_now
        total = max(1, exp - created) if exp else 0
        if exp:
            left = max(0, exp - server_now)
            pct = max(1.5, min(100.0, left / total * 100))
            cd_cls = "dead" if left <= 0 else ("warn" if left < 2 * 3600_000 else "")
            cd_text = _remain_text(left).replace("剩余 ", "")
        else:
            pct = 100.0
            cd_cls = "perm"
            cd_text = "永久"
        views = p.get("views") or 0
        rpct = max(0, min(100, round(views / max_views * 100)))
        # 到期「删除文件」和到期「停访」是两回事：前者会真的连目录清掉，卡片要显眼一点
        dele = (p.get("expire_action") or "block") == "delete"
        deltag = DEL_TAG if dele else ""
        tags_list = p.get("tags") or []
        # 「推荐」是保留标签：门户上不按普通标签渲染，而是提升成金色徽章。
        # data-tags 仍保留它，否则按推荐筛选、搜索「推荐」都会搜不到。
        rec = any(tagspec.is_recommend(t) for t in tags_list)
        plain_tags = [t for t in tags_list if not tagspec.is_recommend(t)]
        card_cls = "card del" if dele else "card"
        row_cls = "row del" if dele else "row"
        if rec:
            # aura 才会触发呼吸光晕；漏了这一截 CSS 里的 .card.rec.aura 就是死规则
            card_cls += " rec aura"
            row_cls += " rec"
        rec_badge = (
            f'<span class="recbadge">{REC_STAR}{tagspec.RECOMMEND}</span>' if rec else ""
        )
        rec_star = f'<span class="recstar">{REC_STAR}</span>' if rec else ""
        # 卡片最窄 300px（减掉左右各 15px 内边距 = 270），列表行标签列按 190 算
        tags = _fit_tags(plain_tags, 258)
        rtags = _fit_tags(plain_tags, 190)
        owner_raw = _owner_name(p)
        owner = escape(owner_raw)
        owner_id = p.get("owner_id") or 0
        size = _human(p["size_bytes"]) if p["kind"] != "link" else "外链"
        num_cls = "sm" if views >= 1000 else ""
        ends = "" if not exp else f"到期 {_fmt_day(exp)}"
        # 外链项目也走本地短链 /v/<slug>：点开时先记一次访问再 302 到源站，
        # 圆环才有数据；页面上仍然是一次跳转，不会出现 iframe 空壳。
        target_url = f"/v/{p['slug']}"
        ext_attr = ' rel="noopener"'
        data_attr = (
            f'data-exp="{exp}" data-total="{total}" data-created="{created}" data-views="{views}" '
            f'data-kind="{p["kind"]}" data-tags="{escape(chr(124).join(tags_list), quote=True)}" '
            f'data-act="{p.get("expire_action") or "block"}" data-owner="{owner_id}" '
            f'data-oname="{escape(owner_raw, quote=True)}" '
            f'data-rec="{"1" if rec else "0"}" '
            f'data-title="{escape(p["title"], quote=True)}"'
        )
        cards.append(
            f"""<div class="{card_cls}" style="order:0" {data_attr}>
  <a class="hit" href="{escape(target_url, quote=True)}" target="_blank"{ext_attr}
     aria-label="打开 {escape(p['title'])}"></a>
  <div class="top">
    <div class="tinfo">
      <div class="name">{escape(p['title'])}{rec_badge}<span class="kind">{KIND_LABEL.get(p['kind'], p['kind'])}</span></div>
      <div class="byline"><span>{owner}</span><span class="dot"></span><span>{size}</span></div>
    </div>
  </div>
  <p class="desc">{escape(p['description'] or '')}</p>
  <div class="tags">{tags}</div>
  <div class="foot">
    <div class="cdrow"><span class="cdlab">剩余</span><span class="cd {cd_cls}">{cd_text}</span>{deltag}
      <span class="cdend">{ends}</span></div>
    <div class="track"><i style="width:{pct:.1f}%"></i></div>
  </div>
  <button class="cbtn" type="button" data-path="{escape(target_url, quote=True)}" title="复制链接" aria-label="复制链接">
    {COPY_ICON}<span class="tip">已复制</span>
  </button>
  <div class="ring" style="--p:{rpct}" title="累计 {views} 次访问（占本站最高值的 {rpct}%）">
    <span class="in"><b class="{num_cls}">{views}</b><i>访问</i></span>
  </div>
</div>"""
        )
        rows.append(
            f"""<div class="{row_cls}" style="order:0" {data_attr}>
  <a class="hit" href="{escape(target_url, quote=True)}" target="_blank"{ext_attr}
     aria-label="打开 {escape(p['title'])}"></a>
  <div class="rmain">
    <span class="rname">{rec_star}{escape(p['title'])}<span class="kind">{KIND_LABEL.get(p['kind'], p['kind'])}</span></span>
    <div class="rmeta">{owner} · {size}</div>
  </div>
  <p class="rdesc">{escape(p['description'] or '—')}</p>
  <div class="rtags">{rtags}</div>
  <div class="rring" style="--p:{rpct}" title="累计 {views} 次访问（占本站最高值的 {rpct}%）">
    <span class="in"><b>{views}</b><i>访问</i></span>
  </div>
  <div class="rfoot">
    <div class="cdrow"><span class="cdlab">剩余</span><span class="cd {cd_cls}">{cd_text}</span>{deltag}
      <span class="cdend">{ends}</span></div>
    <div class="track"><i style="width:{pct:.1f}%"></i></div>
  </div>
  <button class="cbtn inflow" type="button" data-path="{escape(target_url, quote=True)}" title="复制链接" aria-label="复制链接">
    {COPY_ICON}<span class="tip">已复制</span>
  </button>
</div>"""
        )
    body = "".join(cards) or ""
    rowbody = "".join(rows)
    login = '<a class="btn ghost" href="/admin/">进入控制台</a>' if logged_in else ""
    # RSS 放在页脚：顶栏塞两个幽灵按钮太挤，订阅入口也本来就该在页面末尾
    rss_icon = (
        '<svg viewBox="0 0 16 16" width="12" height="12" fill="currentColor" aria-hidden="true">'
        '<circle cx="3.5" cy="12.5" r="1.7"/>'
        '<path d="M2.6 7.2a6.2 6.2 0 0 1 6.2 6.2h-2.2a4 4 0 0 0-4-4V7.2Z"/>'
        '<path d="M2.6 2.4a11 11 0 0 1 11 11h-2.2A8.8 8.8 0 0 0 2.6 4.6V2.4Z"/></svg>'
    )
    foot_right = (
        f'<a class="flink" href="/rss.xml" title="用阅读器订阅门户更新">{rss_icon}<span>RSS 订阅</span></a>'
        # AGPL-3.0 §7(b) 附加条款要求的署名，不要删（见仓库 NOTICE）
        f'<a class="flink credit" href="{escape(config.PROJECT_URL, quote=True)}" target="_blank" rel="noopener"'
        f' title="Powered by {escape(config.PROJECT_NAME)} · {config.PROJECT_LICENSE} · 保留署名">'
        f'Powered by {escape(config.PROJECT_NAME)}</a>'
    )
    foot = (
        '<footer class="pfoot">'
        f'<div class="fleft">{brand_mark(accent, 15)}<b>{escape(site_title)}</b>'
        f'<span class="sep">·</span><span>{len(items)} 个公开项目</span></div>'
        f'<div class="flinks">{foot_right}</div>'
        '</footer>'
    )
    # 备案信息（ICP / 公安备案）单独一行放在页脚之后：不塞进 footer 内部，
    # 免得自定义内容和 AGPL 署名抢位置；没填就返回空串，不留空行
    legal = beian.html_block()
    # 服务端只取最近 N 个：超出部分必须明说，不能让人以为「就这么多」
    trunc_note = ""
    if truncated > 0:
        if server_mode:
            trunc_note = (
                f'<div class="trunc">当前条件共匹配 {len(items) + truncated} 个，只显示前 {len(items)} 个，'
                f'另有 {truncated} 个匹配项未显示，请缩小筛选范围</div>'
            )
        else:
            trunc_note = (
                f'<div class="trunc">只列出最近的 {len(items)} 个项目，'
                f'另有 {truncated} 个更早的未显示</div>'
            )
    # 只有真的存在多个归属人时，成员筛选才有意义
    owner_sel = ""
    if len(owner_opts) > 1:
        opts = '<option value="">全部成员</option>' + "".join(
            f'<option value="{oid}">{escape(name)}（{n}）</option>'
            for oid, (name, n) in owner_opts
        )
        owner_sel = (
            f'<select class="sort owner" id="owner" aria-label="按成员筛选">{opts}</select>'
        )
    who = _author_block(author)
    # 门户也给自己一张卡片：分享首页时能带站点名与副标题
    og = og_head(
        title=site_title,
        description=_og_text(subtitle or site_title),
        url=f"{(base_url or '').rstrip('/')}/",
        site_title=site_title,
        image=og_image(None, base_url),
    )
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(site_title)}</title>
{og}
{site_icon_links(accent)}
<link rel="alternate" type="application/rss+xml" title="{escape(site_title)} · 最新项目" href="/rss.xml">
<meta name="robots" content="noindex">
<style>
{theme.css_vars(accent)}
{BASE_CSS}
{PORTAL_CSS}
</style></head><body><div class="wrap"{cols_attr}>
<div class="gonebar" id="gonebar" hidden>
<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><circle cx="8" cy="8" r="6.4"/><path d="M8 4.6v3.9M8 11.3v.2"/></svg>
<span>你打开的那个预览链接已经失效（可能已到期或被移除），这里是站点门户。</span>
</div>
<div class="dock">
<header><div class="hgroup"><a class="brandlink" href="{escape(config.PROJECT_URL, quote=True)}" target="_blank" rel="noopener" title="在 GitHub 上查看 {escape(config.PROJECT_NAME)} 源码" aria-label="在 GitHub 上查看源码（新窗口打开）">{brand_mark(accent)}</a><div class="htext"><h1>{escape(site_title)}</h1><div class="sub">{escape(subtitle)}</div></div></div>{login}</header>
{who}
<div class="tools">
  <div class="seg" data-kind>
    <button class="on" data-v="all">全部</button>
    <button data-v="static">静态站</button>
    <button data-v="link">外链</button>
    <button data-v="zip">压缩包</button>
  </div>
  {owner_sel}
  <span class="spacer"></span>
  <span class="cnt" id="cnt">{len(items)} 个</span>
  <div class="seg icons" id="viewseg" role="group" aria-label="显示方式">
    <button data-view="grid" class="on" title="卡片视图" aria-label="卡片视图">
      <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round">
        <rect x="1.6" y="1.6" width="5.4" height="5.4" rx="1.2"/><rect x="9" y="1.6" width="5.4" height="5.4" rx="1.2"/>
        <rect x="1.6" y="9" width="5.4" height="5.4" rx="1.2"/><rect x="9" y="9" width="5.4" height="5.4" rx="1.2"/>
      </svg>
    </button>
    <button data-view="list" title="列表视图" aria-label="列表视图">
      <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round">
        <path d="M2 3.5h12M2 8h12M2 12.5h12"/>
      </svg>
    </button>
  </div>
  <select class="sort" id="sort" aria-label="排序">
    <option value="created">最新创建</option>
    <option value="exp">最快到期</option>
    <option value="views">访问最多</option>
    <option value="name">名称 A→Z</option>
  </select>
  <select class="sort" id="tf" aria-label="按时间筛选">
    <option value="">全部时间</option>
    <option value="7d">近 7 天</option>
    <option value="30d">近 30 天</option>
    <option value="soon">7 天内到期</option>
  </select>
  <input class="search" id="q" type="search" placeholder="搜索名称或标签（按 / 聚焦）" aria-label="搜索">
</div>
<div class="tagsbar" id="tagsbar"></div>
</div>
<div class="grid" id="grid">{body}</div>
<div class="rows" id="rows" hidden>{rowbody}</div>
<div class="blank" id="blank"{' hidden' if items else ''}>{'没有匹配的项目，换个筛选条件试试' if items else '暂无公开项目'}</div>
<div class="pager" id="pager" hidden>
  <div class="pgnums" id="pgnums"></div>
  <select class="per" id="per" aria-label="每页数量">
    <option value="24">每页 24</option>
    <option value="48">每页 48</option>
    <option value="96">每页 96</option>
    <option value="0">全部显示</option>
  </select>
</div>
{trunc_note}
{foot}
{legal}
</div>
<script>
{PORTAL_JS.replace("__TAGBAR__", str(tag_limit)).replace("__REC__", json.dumps(tagspec.RECOMMEND, ensure_ascii=False)).replace("__SERVER__", "1" if server_mode else "0")}
</script>{analytics_snippet()}</body></html>"""



def gone_page(target: str = "/?gone=1") -> str:
    """失效链接的中转页：把**顶层窗口**带走，而不是在 iframe 里显示一张 404。

    访客预览外壳是用 iframe 装项目内容的，项目没了/过期了如果直接回 404，
    404 就会长在 iframe 里（顶栏还在、倒计时还在），看着像「网站坏了」。
    这里用一个极轻的页面把 top 导航到门户，并留 meta refresh 与手点链接兜底。
    """
    url = escape(target, quote=True)
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow">
<meta http-equiv="refresh" content="0;url={url}">
<title>正在前往门户…</title>
<style>
{theme.css_vars(theme.current())}
html,body{{margin:0;height:100%}}
body{{display:flex;align-items:center;justify-content:center;background:var(--bg,#0b0d10);
font:13px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;color:var(--ink-3,#7b8189)}}
p{{margin:0}}
a{{color:var(--brand);font-weight:600;text-decoration:none}}
</style></head><body>
<p>链接已失效，正在前往 <a href="{url}">站点门户</a>…</p>
<script>
(function(){{
  var u={target!r};
  try{{ (window.top||window).location.replace(u); }}
  catch(e){{ location.replace(u); }}
}})();
</script></body></html>"""


def error_page(code: int, title: str, desc: str, back: str = "/") -> str:
    warn = code in (410, 403)
    tint = "#e8a23c" if warn else theme.palette()["accent"]
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{code} · {escape(title)}</title>
{site_icon_links(theme.current())}
<style>
{theme.css_vars(theme.current())}
{BASE_CSS}
body{{height:100vh;display:flex;align-items:center;justify-content:center;
background:radial-gradient(120% 90% at 50% 0%,var(--bg-2,#10131a),var(--bg-deep,#07090c))}}
.box{{text-align:center;padding:40px 44px;background:var(--surface,#14171d);border:1px solid rgba(var(--ink-rgb),.1);
border-radius:14px;box-shadow:var(--shadow-pop);max-width:420px}}
.code{{font:600 40px/1 {MONO};color:{tint};letter-spacing:-.03em}}
.box .mark{{margin:0 auto 18px;border-radius:23.75%;display:block;width:38px;height:38px}}
h1{{font-size:16px;margin:14px 0 6px;letter-spacing:-.01em}}
p{{color:var(--ink-3,#757a7e);font-size:13px;line-height:1.6;margin:0 0 18px}}
a{{display:inline-flex;align-items:center;height:32px;padding:0 14px;border-radius:8px;background:var(--brand);
box-shadow:inset 0 1px 0 rgba(255,255,255,.14);
color:var(--brand-ink,#fff);font-size:12.5px;font-weight:600}}
</style></head><body><div class="box">
{brand_mark(theme.current(), 38)}
<div class="code">{code}</div><h1>{escape(title)}</h1><p>{escape(desc)}</p><a href="{escape(back)}">返回</a>
</div>{analytics_snippet()}</body></html>"""
