"""主题插件引擎：主题 = 一个 theme.json 语义令牌清单（声明式，无代码执行）。

设计：
- 每套主题（内置或商店安装）定义一整套 CSS 语义令牌（画布 / 容器 / 文字 / 描边 /
  阴影 / 弹层……约 30 个 --var），覆盖在对应明暗基底的变量之上；只写部分键也可以，
  缺省键回落到该模式的基底（noir / ivory）。
- `--brand-*` 一族永远不进清单：它们由用户主色（theme_accent）实时派生，
  派生公式按主题明暗模式各有一把尺（深底提亮 / 浅底压深）。
- 商店：给定 GitHub 仓库（owner/repo、仓库 URL、/tree/ 深链均可），用 GitHub API
  枚举仓库里的 theme.json，逐个取回（raw.githubusercontent.com，jsDelivr 兜底），
  校验后落盘到 <DATA_DIR>/themes/<id>/theme.json。

清单格式见 examples/theme-plugin/README.md。
"""
from __future__ import annotations

import base64
import io
import json
import re
import shutil
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from . import config

DEFAULT = "#2563eb"

# 校正主色用的两种画布参照（与内置主题 --bg 一致）
DARK_CANVAS = "#0b0d10"
LIGHT_CANVAS = "#f6f7f5"

BUILTIN_DIR = Path(__file__).resolve().parent / "builtin_themes"
PLUGINS_DIR = Path(config.DATA_DIR) / "themes"

MANIFEST_MAX = 64 * 1024
PREVIEW_MAX = 256 * 1024

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")
VAR_KEY_RE = re.compile(r"^--[a-z0-9-]{2,40}$")
# 主色派生族：插件不许带，永远由 theme_accent 现算
BRAND_KEYS = {
    "--brand", "--brand-hover", "--brand-soft", "--brand-line",
    "--brand-deep", "--brand-light", "--brand-rgb", "--brand-ink",
}

# ---------------------------------------------------------------- 值白名单（v3.3 / S1）
# 主题是第三方内容，令牌值会被原样写进页面 CSS。老实现只拦「{ } ; < >」，
# 于是 --bg: url(https://evil/x.png) 能过 —— 每位访客的浏览器都会被外连一次（打点/画像），
# 甚至 expression() 之类老 IE 执行入口。现在改两层收口：
#   1) 字符集白名单 + 硬禁片段；
#   2) 函数名白名单（rgb/var/calc/渐变…），url() 只放行内联 data:image。
# 合法值本来就只有颜色 / 长度 / 阴影 / 渐变四种写法，收窄不会误伤。
_ALLOWED_FUNCS = {
    "rgb", "rgba", "hsl", "hsla", "color-mix", "var", "calc", "min", "max", "clamp",
    "linear-gradient", "radial-gradient", "conic-gradient",
    "repeating-linear-gradient", "repeating-radial-gradient",
}
# 内联图：data:image/svg+xml,xxxx 或 ;base64,xxxx。先把这段整块挖掉再查别的。
_DATA_URL = re.compile(r"url\(\s*[\"']?data:image/[a-z0-9.+-]+[/;,][^)]*\)", re.I)
_FUNC_CALL = re.compile(r"([a-z][a-z0-9-]*)\(")
_VALUE_CHARS = re.compile(r"^[A-Za-z0-9\s#%.,()\-+/'\"_]*$")
_RGB_TRIPLET = re.compile(r"^\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}$")
_VALUE_BANNED = (
    ("{", "花括号"), ("}", "花括号"), (";", "分号"), ("<", "尖括号"), (">", "尖括号"),
    ("\\", "反斜杠（CSS 转义可以拼出任意字符）"), ("@", "@ 规则（@import 等）"),
    ("/*", "注释"), ("*/", "注释"), ("expression", "expression()"),
    ("javascript", "javascript:"), ("behavior:", "behavior:"), ("-moz-binding", "-moz-binding"),
)


def _scan_value(key: str, val: str) -> None:
    """令牌值白名单校验；不合法抛 ValueError，消息面向插件作者。"""
    rest = _DATA_URL.sub("D", val)  # 内联 data 图里的 :// 不算外链，整块替换掉
    low = rest.lower()
    for bad, hint in _VALUE_BANNED:
        if bad in low:
            raise ValueError(f"变量 {key} 的值里不允许出现「{bad}」（{hint}）")
    if "url(" in low:
        raise ValueError(
            f"变量 {key} 的值只能内联 data:image 图片，不能引用外部地址（会变成访客浏览器的外连）：{val[:60]!r}"
        )
    if not _VALUE_CHARS.match(rest):
        raise ValueError(f"变量 {key} 的值含非法字符：{val[:60]!r}")
    # 括号/引号必须成对：CSS 里未闭合的 ( 或引号会一路吞到文件末尾，
    # 把 :root 里后面所有令牌（包括主色派生族）一起吃掉，整套主题和按钮配色全废。
    if rest.count("(") != rest.count(")") or rest.count('"') % 2 or rest.count("'") % 2:
        raise ValueError(f"变量 {key} 的值括号或引号不成对：{val[:60]!r}")
    for fn in _FUNC_CALL.findall(low):
        if fn not in _ALLOWED_FUNCS:
            raise ValueError(
                f"变量 {key} 的值里不能用 {fn}()（只支持颜色 / 长度 / 阴影 / 渐变相关函数）：{val[:60]!r}"
            )
    if key == "--scheme" and val.lower() not in ("dark", "light"):
        raise ValueError("变量 --scheme 只能是 dark 或 light")
    if key.endswith("-rgb"):
        # --ink-rgb / --bg-rgb / --rec-rgb 这类「裸三段数字」令牌，rgba(var(--x-rgb),.1) 直接拼
        if not _RGB_TRIPLET.match(val) or any(int(n) > 255 for n in re.findall(r"\d+", val)):
            raise ValueError(f"变量 {key} 应是 0-255 的三段数字，如 239,159,39")
    rule = LAYOUT_KEYS.get(key)
    if rule and not rule.match(val):
        raise ValueError(f"变量 {key} 的值不合法：{val!r}")


# 可选布局令牌（v2.4）：倒计时条 / 卡片圆角 / 数字字体。缺省值写在页面 CSS 的 var() 回退里，
# 老主题不写就和以前完全一样。长度类只收 0-40px 的 px 值，防止把页面撑坏。
_PX = re.compile(r"^(0|\d{1,2}(\.\d)?px)$")
LAYOUT_KEYS = {
    "--track-h": re.compile(r"^([1-9]|1[0-2])(\.\d)?px$"),
    "--track-seg": _PX,
    "--track-gap": _PX,
    "--track-radius": _PX,
    "--card-radius": _PX,
    "--track-bg": re.compile(r"^[#a-z0-9(),.%\s-]{1,80}$", re.I),
    "--track-glow": re.compile(r"^(none|[#a-z0-9(),.%\s-]{1,120})$", re.I),
    "--font-num": re.compile(r"^[a-z0-9\s,\"'-]{1,160}$", re.I),
}

PRESETS = [
    ("电光蓝", "#2563eb"),
    ("翠绿", "#10b981"),
    ("靛蓝", "#6366f1"),
    ("深青", "#0ea5e9"),
    ("藏紫", "#8b5cf6"),
    ("玫红", "#f43f5e"),
    ("砖红", "#f97316"),
    ("石板", "#94a3b8"),
]


# ---------------------------------------------------------------- 色值工具
def normalize(raw: object) -> str:
    """把 #abc / #aabbcc / 带空格的输入收敛成 #aabbcc；非法就回默认。"""
    s = str(raw or "").strip().lower()
    if not s.startswith("#"):
        s = "#" + s
    body = s[1:]
    if len(body) == 3 and all(c in "0123456789abcdef" for c in body):
        body = "".join(c * 2 for c in body)
    if len(body) == 6 and all(c in "0123456789abcdef" for c in body):
        return "#" + body
    return DEFAULT


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = normalize(hex_color)[1:]
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _hex(rgb: tuple[float, float, float]) -> str:
    return "#%02x%02x%02x" % tuple(max(0, min(255, round(v))) for v in rgb)


def mix(a: str, b: str, t: float) -> str:
    """a 与 b 按 t（b 的占比）混合。"""
    ra, rb = _rgb(a), _rgb(b)
    return _hex(tuple(ra[i] * (1 - t) + rb[i] * t for i in range(3)))


def _lum(c: str) -> float:
    def ch(v: float) -> float:
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    r, g, b = _rgb(c)
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast(a: str, b: str) -> float:
    la, lb = _lum(a), _lum(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


MIN_CONTRAST = 3.0
# on_accent() 里「深字」那一侧：纯黑太硬，用近黑
INK_ON_LIGHT = "#111318"


def _shift_toward(c: str, target: str, canvas: str, minimum: float) -> str:
    """往 target 方向二分，直到 c 对 canvas 的对比度达标（色相不动）。"""
    lo, hi = 0.0, 0.95
    for _ in range(18):
        mid = (lo + hi) / 2
        if contrast(mix(c, target, mid), canvas) >= minimum:
            hi = mid
        else:
            lo = mid
    return mix(c, target, hi)


def on_accent(brand: str) -> str:
    """主色底上的文字色：白字和深字谁对比度高用谁。

    readable() 只保证主色对白字 ≥3:1，选到浅主色（比如石板 #94a3b8）时白字仍然吃力，
    这时自动换成深字。以前按钮文字写死 #fff，浅主色下就糊了。
    """
    return "#ffffff" if contrast(brand, "#ffffff") >= contrast(brand, INK_ON_LIGHT) else INK_ON_LIGHT


def readable(brand: str, mode: str = "dark") -> str:
    """主色两头都要撑住：白字压上去（主按钮）够、所在画布上放文字/徽标也要够。

    深色主题：对白不够就压黑，对深画布不够就提白（先压后提不会打架）。
    浅色主题：两个约束都往黑压，方向一致。
    """
    c = normalize(brand)
    if contrast(c, "#ffffff") < MIN_CONTRAST:
        c = _shift_toward(c, "#000000", "#ffffff", MIN_CONTRAST)
    canvas = DARK_CANVAS if mode == "dark" else LIGHT_CANVAS
    if contrast(c, canvas) < MIN_CONTRAST:
        target = "#ffffff" if mode == "dark" else "#000000"
        c = _shift_toward(c, target, canvas, MIN_CONTRAST)
    return c


# ---------------------------------------------------------------- 清单读写
def _manifest_from_raw(raw: bytes, source: str) -> dict:
    """解析并校验一份主题清单；不合法直接抛 ValueError，消息面向插件作者。"""
    if len(raw) > MANIFEST_MAX:
        raise ValueError(f"theme.json 超过 {MANIFEST_MAX // 1024}KB 上限")
    try:
        m = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"theme.json 不是合法 JSON：{e}") from e
    if not isinstance(m, dict):
        raise ValueError("theme.json 顶层必须是对象")
    pid = str(m.get("id") or "").strip().lower()
    if not ID_RE.match(pid):
        raise ValueError("id 必须是 2-40 位小写字母/数字/连字符，且以字母或数字开头")
    name = str(m.get("name") or "").strip()
    if not name:
        raise ValueError("缺少 name")
    mode = str(m.get("mode") or "dark").strip().lower()
    if mode not in ("dark", "light"):
        raise ValueError("mode 只能是 dark 或 light")
    min_ver = str(m.get("min_version") or "").strip()
    if min_ver and not re.match(r"^\d+(\.\d+){0,3}$", min_ver):
        raise ValueError("min_version 应为 1.2 或 3.3.0 这样的版本号")
    vars_in = m.get("vars") or {}
    if not isinstance(vars_in, dict):
        raise ValueError("vars 必须是对象")
    cleaned: dict[str, str] = {}
    for k, v in vars_in.items():
        key = str(k).strip().lower()
        if key in BRAND_KEYS:
            continue  # 主色派生族一律忽略：accent 永远赢
        if not VAR_KEY_RE.match(key):
            raise ValueError(f"非法变量名：{k!r}（应为 --xx-yy 形式）")
        val = str(v).strip()
        if not val or len(val) > 500:
            raise ValueError(f"变量 {key} 的值必须是 1-500 字符")
        _scan_value(key, val)
        cleaned[key] = val
    accent = normalize(m.get("default_accent") or DEFAULT)
    accents = []
    for a in (m.get("accents") or [])[:12]:
        na = normalize(a)
        if na not in accents:
            accents.append(na)
    if accent not in accents:
        accents.insert(0, accent)
    return {
        "id": pid,
        "name": name[:40],
        "version": str(m.get("version") or "1.0.0")[:20],
        "author": str(m.get("author") or "").strip()[:60],
        "homepage": str(m.get("homepage") or "").strip()[:200],
        "desc": str(m.get("desc") or "").strip()[:200],
        "mode": mode,
        "default_accent": accent,
        "accents": accents,
        # 作者可以声明「需要哪个版本起」；低于它只提示、不拒装（见 _meta 的 warn）
        "min_version": str(m.get("min_version") or "").strip()[:20],
        "vars": cleaned,
        "source": source,
    }


def _load_json_file(p: Path) -> dict | None:
    try:
        return _manifest_from_raw(p.read_bytes(), "builtin")
    except Exception:  # noqa: BLE001 - 单个坏清单不要拖垮整个主题系统
        return None


def builtin_manifests() -> dict[str, dict]:
    out: dict[str, dict] = {}
    if BUILTIN_DIR.is_dir():
        for p in sorted(BUILTIN_DIR.glob("*.json")):
            m = _load_json_file(p)
            if m:
                out[m["id"]] = m
    return out


# ---------------------------------------------------------------- 来历记录（S1）
# 装完就忘的商店没法管理：不知道从哪个仓库来的，就没法查更新、没法说明「这东西谁写的」。
# 安装时在主题目录里落一份 origin.json，纯元数据，不影响渲染。
ORIGIN_FILE = "origin.json"
# 每 10 分钟才回源查一次版本，避免每次打开商店页面都去打 GitHub（未认证限额 60 次/小时）
UPDATE_TTL = 600
_update_cache: dict[str, object] = {"at": 0.0, "data": {}}


def _now() -> str:
    from datetime import datetime

    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def read_origin(pid: str) -> dict | None:
    """读安装记录；老版本装的主题没有这个文件，返回 None（前端显示「来源未知」）。"""
    p = PLUGINS_DIR / str(pid or "").strip().lower() / ORIGIN_FILE
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    return {
        "repo": str(data.get("repo") or "")[:120],
        "ref": str(data.get("ref") or "")[:60],
        "path": str(data.get("path") or "")[:200],
        "kind": str(data.get("kind") or "store")[:20],
        "installed_at": str(data.get("installed_at") or "")[:24],
        "updated_at": str(data.get("updated_at") or "")[:24],
    }


def _write_origin(pid: str, origin: dict) -> None:
    target = PLUGINS_DIR / pid
    if not target.is_dir():
        return
    try:
        (target / ORIGIN_FILE).write_text(
            json.dumps(origin, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        pass  # 来历写失败不影响主题本身


def origin_url(origin: dict | None) -> str:
    """来源的网页地址（前端「到仓库看看」用）。"""
    o = origin or {}
    if not o.get("repo"):
        return ""
    base = f"https://github.com/{o['repo']}"
    if not o.get("path"):
        return base
    # blob 而不是 tree：theme.json 是文件，点开就是源码
    return f"{base}/blob/{o.get('ref') or 'HEAD'}/{o['path']}"


def _vtuple(v: str) -> tuple:
    """版本号比大小：取数字段，'1.2.3' → (1,2,3)；解析不出就当 0。"""
    return tuple(int(x) for x in re.findall(r"\d+", str(v))[:4]) or (0,)


def check_updates(force: bool = False) -> dict:
    """回源比对已安装主题的版本号。带 10 分钟缓存，失败只记在单项上、不抛。

    只在管理员主动打开商店页时调用，不进 list_plugins / _meta（那些是渲染热路径）。
    """
    import time

    if not force and _update_cache["at"] and time.monotonic() - float(_update_cache["at"]) < UPDATE_TTL:
        return dict(_update_cache["data"])  # type: ignore[arg-type]
    out: dict[str, dict] = {}
    for pid, m in installed_manifests().items():
        o = m.get("origin") or {}
        cur = str(m.get("version") or "")
        rec = {"id": pid, "current": cur, "latest": "", "has_update": False,
               "url": origin_url(o), "error": ""}
        if not o.get("repo") or not o.get("path"):
            rec["error"] = "来源未知"
        else:
            try:
                raw = _fetch_file(o["repo"], o.get("ref", ""), o["path"], timeout=8)
                rec["latest"] = _manifest_from_raw(raw, "check")["version"]
                rec["has_update"] = _vtuple(rec["latest"]) > _vtuple(cur)
            except Exception as e:  # noqa: BLE001 - 单个检查失败不影响其它
                rec["error"] = str(e)[:120]
        out[pid] = rec
    _update_cache["at"] = time.monotonic()
    _update_cache["data"] = out
    return dict(out)


def installed_manifests() -> dict[str, dict]:
    out: dict[str, dict] = {}
    if PLUGINS_DIR.is_dir():
        for d in sorted(PLUGINS_DIR.iterdir()):
            f = d / "theme.json"
            if d.is_dir() and f.is_file():
                m = _load_json_file(f)
                if m:
                    m["builtin"] = False
                    m["origin"] = read_origin(m["id"])
                    out[m["id"]] = m
    return out


def all_manifests() -> dict[str, dict]:
    """内置 + 已安装；同 id 时安装版优先（内置 id 不允许被安装覆盖，这里只是兜底）。"""
    merged = builtin_manifests()
    merged.update(installed_manifests())
    return merged


def plugin_error(pid: str) -> str:
    if not ID_RE.match(str(pid or "")):
        return "主题 id 不合法"
    return "没有找到这个主题插件"


def get_plugin(pid: str) -> dict | None:
    """完整清单：vars 合并到对应明暗基底的完整令牌集。"""
    m = all_manifests().get(str(pid or "").strip().lower())
    if not m:
        return None
    base = builtin_manifests().get("noir" if m["mode"] == "dark" else "ivory") or {}
    base_vars = (base.get("vars") or {}).copy()
    base_vars.update(m.get("vars") or {})
    out = dict(m)
    out["vars"] = base_vars
    return out


def _meta(m: dict) -> dict:
    # 预览色从「合并到基底后的完整令牌」里取：部分覆盖的清单也有完整的画布/容器色
    full = get_plugin(m["id"]) or m
    v = full.get("vars") or {}
    origin = m.get("origin") if not m.get("builtin", True) else None
    min_ver = str(m.get("min_version") or "")
    # 版本不够只提示、不拒装：少几个新令牌顶多是效果差一点，整套拒掉反而更难排查
    warn = ""
    if min_ver and _vtuple(config.VERSION) < _vtuple(min_ver):
        warn = f"需要站点 v{min_ver} 及以上，当前 v{config.VERSION}，部分效果不会生效"
    has_png = (PLUGINS_DIR / m["id"] / "preview.png").is_file()
    return {
        "id": m["id"],
        "name": m["name"],
        "version": m.get("version", "1.0.0"),
        "author": m.get("author", ""),
        "desc": m.get("desc", ""),
        "mode": m["mode"],
        "builtin": m.get("builtin", True),
        "default_accent": m.get("default_accent", DEFAULT),
        "accents": m.get("accents", []),
        "homepage": m.get("homepage", ""),
        "min_version": min_ver,
        "warn": warn,
        # 商店自带截图（theme.json 同目录的 preview.png）；没有就空，前端退回合成色块
        "preview_url": f"/api/settings/themes/{m['id']}/preview.png" if has_png else "",
        # 来历（内置主题没有）：repo/path 为空 = 来源未知（老版本装的，或本地导入的）
        "origin": origin,
        "origin_url": origin_url(origin),
        # 卡片预览色：画布 → 容器 → 文字 → 主色，一眼看清气质
        "preview": {
            "bg": v.get("--bg", ""),
            "surface": v.get("--surface", ""),
            "ink": v.get("--ink", ""),
            "accent": m.get("default_accent", DEFAULT),
        },
    }


def list_plugins() -> list[dict]:
    return [_meta(m) for m in all_manifests().values()]


# ---------------------------------------------------------------- 当前主题
_cache: dict[str, object] = {"at": 0.0, "value": DEFAULT, "plugin": "noir"}


def _load() -> None:
    plugin, accent = "noir", DEFAULT
    try:
        from .db import get_setting

        plugin = str(get_setting("theme_plugin") or "").strip().lower()
        if not plugin:
            # 迁移：老库只有 theme_series。classic 是深色默认；其余系列是浅色画布 → 象牙。
            legacy = str(get_setting("theme_series") or "").strip().lower()
            plugin = "ivory" if legacy and legacy != "classic" else "noir"
        if plugin not in all_manifests():
            plugin = "noir"
        m = get_plugin(plugin) or {}
        accent = normalize(
            get_setting("theme_accent") or m.get("default_accent") or DEFAULT
        )
        # 不在这里做可读性校正：raw 要保持用户填的原值，校正发生在 palette() 派生时
    except Exception:  # noqa: BLE001 - 库还没建好时不要让页面挂掉
        pass
    _cache["value"] = accent
    _cache["plugin"] = plugin


def current_plugin() -> str:
    import time

    if time.monotonic() - float(_cache["at"] or 0) < 5:
        return str(_cache["plugin"])
    _load()
    _cache["at"] = time.monotonic()
    return str(_cache["plugin"])


def current() -> str:
    """当前生效的主色。带 5 秒缓存，页面渲染不额外打库。"""
    import time

    if time.monotonic() - float(_cache["at"] or 0) < 5:
        return str(_cache["value"])
    _load()
    _cache["at"] = time.monotonic()
    return str(_cache["value"])


def reset_cache() -> None:
    _cache["at"] = 0.0


# ---------------------------------------------------------------- 派生
def palette(accent: str | None = None, mode: str | None = None) -> dict:
    """主色 + 主题明暗模式 → 品牌色族。模式缺省取当前主题。"""
    raw = normalize(accent if accent else current())
    mode = mode or (get_plugin(current_plugin()) or {}).get("mode", "dark")
    brand = readable(raw, mode)
    r, g, b = _rgb(brand)
    dark = mode == "dark"
    return {
        "accent": brand,
        "raw": raw,
        "adjusted": brand != raw,
        # 主色底上的文字色（白或近黑，按对比度挑）
        "ink": on_accent(brand),
        # hover：深底往白提（亮起=可点），浅底往黑压（classic 行为）
        "hover": mix(brand, "#ffffff", 0.10) if dark else mix(brand, "#000000", 0.12),
        # 软底：主色低透明度叠在画布上
        "soft": f"rgba({r},{g},{b},{0.14 if dark else 0.08})",
        "line": f"rgba({r},{g},{b},{0.38 if dark else 0.22})",
        "deep": mix(brand, "#000000", 0.32),
        "light": mix(brand, "#ffffff", 0.30 if dark else 0.18),
        "rgb": f"{r},{g},{b}",
    }


def css_vars(accent: str | None = None) -> str:
    """注入到页面 <style> 开头的 :root 变量块：主色派生族 + 当前主题全部语义令牌。"""
    p = palette(accent)
    plugin = get_plugin(current_plugin()) or {}
    parts = [
        f"--brand:{p['accent']}",
        f"--brand-hover:{p['hover']}",
        f"--brand-soft:{p['soft']}",
        f"--brand-line:{p['line']}",
        f"--brand-deep:{p['deep']}",
        f"--brand-light:{p['light']}",
        f"--brand-rgb:{p['rgb']}",
        f"--brand-ink:{p['ink']}",
    ]
    for k, v in (plugin.get("vars") or {}).items():
        if k not in BRAND_KEYS:
            parts.append(f"{k}:{v}")
    out = ":root{" + ";".join(parts) + "}"
    v = plugin.get("vars") or {}
    if str(v.get("--track-seg", "0")).strip() not in ("0", "0px", ""):
        # 分段倒计时条：只在主题声明了 --track-seg 时才加遮罩，老主题零变化
        m = ("repeating-linear-gradient(90deg,#000 0 var(--track-seg),transparent var(--track-seg) "
             "calc(var(--track-seg) + var(--track-gap,2px)))")
        out += ".track{-webkit-mask:" + m + ";mask:" + m + "}"
    return out


def payload(accent: str | None = None) -> dict:
    """给 /api/meta 与 /api/settings 的完整主题载荷（前端 applyPalette 直接吃）。"""
    pid = current_plugin()
    plugin = get_plugin(pid) or {}
    p = palette(accent)
    return {
        **p,
        "plugin": pid,
        "plugin_name": plugin.get("name", pid),
        "mode": plugin.get("mode", "dark"),
        # 完整语义令牌：前端逐个写进 :root，服务端页面与 SPA 共用同一契约
        "vars": {k: v for k, v in (plugin.get("vars") or {}).items() if k not in BRAND_KEYS},
        "plugins": list_plugins(),
        "presets": [{"name": n, "value": v} for n, v in PRESETS],
    }


# ---------------------------------------------------------------- 安装 / 卸载
def install_manifest(raw: bytes, source: str, origin: dict | None = None) -> dict:
    """校验并落盘一份主题清单；返回插件元信息。

    origin 记录这东西从哪来（商店安装 = repo/ref/path；示例/本地导入 = kind），
    落进 <主题目录>/origin.json，之后才能查更新、显示来源。
    """
    m = _manifest_from_raw(raw, source)
    if m["id"] in builtin_manifests():
        raise ValueError(f"id {m['id']} 与内置主题重名，换一个 id 再发布")
    target = PLUGINS_DIR / m["id"]
    target.mkdir(parents=True, exist_ok=True)
    (target / "theme.json").write_bytes(
        json.dumps({k: v for k, v in m.items() if k != "source"}, ensure_ascii=False, indent=2).encode("utf-8")
    )
    prev = read_origin(m["id"]) or {}
    org = {"repo": "", "ref": "", "path": "", "kind": source, **(origin or {})}
    org["version"] = m["version"]
    org["updated_at"] = _now()
    # 覆盖安装（升级）时保留首次安装时间；换了来源就重算
    same_source = prev.get("repo") == org.get("repo") and prev.get("path") == org.get("path")
    org["installed_at"] = (prev.get("installed_at") or org["updated_at"]) if same_source else org["updated_at"]
    _write_origin(m["id"], org)
    reset_cache()
    _update_cache["at"] = 0.0
    return _meta({**m, "builtin": False, "origin": read_origin(m["id"])})


def install_from_dir(base: Path, kind: str = "example") -> dict:
    """从本地目录装（示例插件走这条）：theme.json + 同目录 preview.png。"""
    raw = (Path(base) / "theme.json").read_bytes()
    meta = install_manifest(raw, kind, origin={"kind": kind})
    png = Path(base) / "preview.png"
    if png.is_file():
        save_preview(meta["id"], png.read_bytes())
        meta = _meta(all_manifests()[meta["id"]])  # 缩略图落了盘，preview_url 才算数
    return meta


def save_preview(pid: str, raw: bytes) -> None:
    """保存商店带来的预览图（可选，超限直接放弃，不影响安装）。"""
    if not ID_RE.match(pid) or len(raw) > PREVIEW_MAX or raw[:4] != b"\x89PNG":
        return
    try:
        (PLUGINS_DIR / pid / "preview.png").write_bytes(raw)
    except Exception:  # noqa: BLE001 - 预览图失败不算安装失败
        pass


def uninstall(pid: str) -> None:
    pid = str(pid or "").strip().lower()
    if pid in builtin_manifests():
        raise ValueError("内置主题不能卸载")
    target = PLUGINS_DIR / pid
    if not (target / "theme.json").is_file():
        raise ValueError(plugin_error(pid))
    shutil.rmtree(target, ignore_errors=True)
    reset_cache()
    _update_cache["at"] = 0.0
    # 当前主题被卸了就回玄夜
    from .db import get_setting, set_setting

    if str(get_setting("theme_plugin") or "").lower() == pid:
        set_setting("theme_plugin", "noir")
        set_setting("theme_accent", DEFAULT)


# ---------------------------------------------------------------- 导出 / 导入（S1）
# .tmtheme = 一个 zip：theme.json（必需）+ preview.png（可选）+ META.json（导出说明）。
# 只认这三个名字、只按名字取，不遍历解压 —— zip slip（../ 或绝对路径）就没有落点。
BUNDLE_MAX = 2 * 1024 * 1024
BUNDLE_NAMES = ("theme.json", "preview.png", "META.json")
# 商店预览结果缓存：{输入: (时间, 结果)}，10 分钟，最多 32 条
_preview_cache: dict[str, tuple[float, dict]] = {}
PREVIEW_TTL = 600


def _manifest_path(pid: str) -> Path | None:
    """主题清单文件的实际位置：安装版在 data/themes/<id>/，内置在 backend/app/builtin_themes/。"""
    p = PLUGINS_DIR / pid / "theme.json"
    if p.is_file():
        return p
    for f in sorted(BUILTIN_DIR.glob("*.json")):
        try:
            if str(json.loads(f.read_text(encoding="utf-8")).get("id") or "") == pid:
                return f
        except (OSError, json.JSONDecodeError):
            continue
    return None


def export_bundle(pid: str) -> bytes:
    """把一套主题（内置的也行）打成 .tmtheme，方便私下传阅或提交到主题索引仓库。"""
    pid = str(pid or "").strip().lower()
    m = all_manifests().get(pid)
    path = _manifest_path(pid) if m else None
    if not m or not path:
        raise ValueError(plugin_error(pid))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("theme.json", path.read_bytes())
        png = PLUGINS_DIR / pid / "preview.png"
        if png.is_file() and png.stat().st_size <= PREVIEW_MAX:
            z.writestr("preview.png", png.read_bytes())
        z.writestr("META.json", json.dumps({
            "format": 1,
            "id": pid,
            "name": m["name"],
            "version": m.get("version", ""),
            "exported_at": _now(),
            "site_version": config.VERSION,
            "origin": m.get("origin") or {},
        }, ensure_ascii=False, indent=2))
    return buf.getvalue()


def import_bundle(raw: bytes) -> dict:
    """读 .tmtheme 并安装。名字白名单 + 大小上限 + 路径穿越拦截。"""
    if not raw:
        raise ValueError("主题包是空的")
    if len(raw) > BUNDLE_MAX:
        raise ValueError(f"主题包超过 {BUNDLE_MAX // 1024 // 1024}MB 上限")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as e:
        raise ValueError("不是有效的 .tmtheme 主题包（应为一个 zip）") from e
    with zf:
        names = zf.namelist()
        if len(names) > 20:
            raise ValueError("主题包里的文件太多，只应该有 theme.json / preview.png / META.json")
        for n in names:
            parts = n.replace("\\", "/").split("/")
            if n.startswith("/") or ".." in parts or "\\" in n:
                raise ValueError(f"主题包里有非法路径：{n[:60]}")
        if "theme.json" not in names:
            raise ValueError("主题包里没有 theme.json")

        def take(name: str, cap: int) -> bytes | None:
            try:
                info = zf.getinfo(name)
            except KeyError:
                return None
            if info.file_size > cap:  # 用解压后大小判，防 zip 炸弹
                raise ValueError(f"{name} 解压后超过 {cap // 1024}KB 上限")
            with zf.open(name) as f:
                return f.read(cap + 1)[:cap]

        manifest_raw = take("theme.json", MANIFEST_MAX)
        if not manifest_raw:
            raise ValueError("theme.json 是空的")
        png = take("preview.png", PREVIEW_MAX)

    meta = install_manifest(manifest_raw, "file", origin={"kind": "file"})
    if png:
        save_preview(meta["id"], png)
        # 预览图落了盘，preview_url 才算数 —— 重新取一次元信息
        meta = _meta(all_manifests()[meta["id"]])
    return meta


# ---------------------------------------------------------------- 限流（S1）
# 商店预览一次要点 1 + N 个 GitHub 请求，未认证限额只有 60 次/小时；
# 手快连点几下配额就没了，之后的真实安装会被 GitHub 403 挡住。
_HITS: dict[str, list[float]] = {}
RATE_LIMIT, RATE_WINDOW = 5, 60


def rate_ok(scope: str = "store", limit: int = RATE_LIMIT, window: int = RATE_WINDOW) -> tuple[bool, int]:
    """滑动窗口限流；返回 (是否放行, 建议等待秒数)。进程内计数，重启即清。"""
    import time

    now = time.monotonic()
    hits = [t for t in _HITS.get(scope, []) if now - t < window]
    if len(hits) >= limit:
        _HITS[scope] = hits
        return False, int(window - (now - hits[0])) + 1
    hits.append(now)
    _HITS[scope] = hits
    return True, 0


# ---------------------------------------------------------------- GitHub 商店
GH_API = "https://api.github.com"
GH_RAW = "https://raw.githubusercontent.com"
GH_JSD = "https://cdn.jsdelivr.net/gh"
_HTTP_TIMEOUT = 15


def _gh_headers() -> dict:
    """GitHub API 头：UA 必须；配了 THEME_GH_TOKEN 就带上（未认证限额 60 次/小时）。"""
    h = {"User-Agent": "tmp-preview-theme-store", "Accept": "application/vnd.github+json"}
    token = str(getattr(config, "THEME_GH_TOKEN", "") or "").strip()
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def parse_repo_input(raw: str) -> dict:
    """把各种输入收敛成 {repo, ref, path}。

    支持：owner/repo · owner/repo@v1 · https://github.com/owner/repo[/tree/ref[/path]]
    · …/blob/ref/path/theme.json · https://raw.githubusercontent.com/owner/repo/ref/path
    """
    s = str(raw or "").strip().strip("/")
    repo = ref = path = ""
    m = re.match(r"^(?:https?://)?(?:raw\.githubusercontent\.com|cdn\.jsdelivr\.net/gh)/([^/\s]+)/([^/\s@]+)(?:@([^/\s]+))?/(.+)$", s)
    if m:
        return {"repo": f"{m.group(1)}/{m.group(2)}", "ref": m.group(3) or "", "path": m.group(4).strip("/")}
    m = re.match(r"^(?:https?://)?github\.com/([^/\s]+)/([^/\s]+)(?:/(?:tree|blob)/([^/\s]+)(?:/(.+))?)?/?$", s)
    if m:
        return {"repo": f"{m.group(1)}/{m.group(2)}", "ref": m.group(3) or "", "path": (m.group(4) or "").strip("/")}
    m = re.match(r"^([\w.-]+)/([\w.-]+)(?:@([^/\s]+))?(?:/(.+))?$", s)
    if m:
        return {"repo": f"{m.group(1)}/{m.group(2)}", "ref": m.group(3) or "", "path": (m.group(4) or "").strip("/")}
    raise ValueError("仓库格式不认识：支持 owner/repo、owner/repo@分支 或 GitHub 链接")


def _http_get(url: str, timeout: int = _HTTP_TIMEOUT) -> bytes:
    headers = _gh_headers() if url.startswith(GH_API) else {"User-Agent": "tmp-preview-theme-store"}
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _fetch_file(repo: str, ref: str, path: str, timeout: int = _HTTP_TIMEOUT) -> bytes:
    """取仓库文件，通道按序兜底：自定义镜像（可选）→ raw → jsDelivr（Fastly / Cloudflare
    两家节点）→ GitHub contents API（base64）。

    部分网络环境 raw.githubusercontent.com 与 jsDelivr 都会被重置连接，
    api.github.com 往往仍可达，contents 接口（≤1MB，base64）就是最后一条通道；
    THEME_RAW_MIRROR 环境变量可指定自己的镜像（填到 {repo}/{ref}/{path} 之前那段）。
    """
    r = ref or "HEAD"
    mirror = str(getattr(config, "THEME_RAW_MIRROR", "") or "").strip().rstrip("/")
    urls = []
    if mirror:
        urls.append(f"{mirror}/{repo}/{r}/{path}")
    urls += [
        f"{GH_RAW}/{repo}/{r}/{path}",
        f"https://fastly.jsdelivr.net/gh/{repo}@{r}/{path}",
        f"{GH_JSD}/{repo}@{r}/{path}",
        f"https://gcore.jsdelivr.net/gh/{repo}@{r}/{path}",
    ]
    errors = []
    for url in urls:
        try:
            return _http_get(url, timeout)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{url.split('/')[2]}: {e}")
    # 最后兜底：contents API 走 api.github.com（base64，单文件 ≤1MB，theme.json 远够）
    try:
        q = urllib.parse.quote(path)
        data = json.loads(_http_get(f"{GH_API}/repos/{repo}/contents/{q}?ref={r}", timeout).decode("utf-8"))
        if data.get("encoding") == "base64" and data.get("content"):
            return base64.b64decode(data["content"])
        errors.append("api.github.com: 响应不是 base64 内容")
    except Exception as e:  # noqa: BLE001
        errors.append(f"api.github.com: {e}")
    raise RuntimeError(
        "；".join(errors) + "（全部通道不可达时，可设置 THEME_RAW_MIRROR 指向自建镜像）"
    )


def _default_branch(repo: str) -> str:
    """仓库默认分支（GitHub trees API 直接吃分支名）。"""
    data = json.loads(_http_get(f"{GH_API}/repos/{repo}").decode("utf-8"))
    return data.get("default_branch") or "main"


def discover_themes(repo: str, ref: str) -> list[dict]:
    """枚举仓库里所有 theme.json（根目录与任意子目录，最多取 12 个）。"""
    r = ref or _default_branch(repo)
    data = json.loads(_http_get(f"{GH_API}/repos/{repo}/git/trees/{r}?recursive=1").decode("utf-8"))
    paths = [
        t["path"]
        for t in data.get("tree", [])
        if t.get("type") == "blob" and t.get("path", "").endswith("theme.json")
    ][:12]
    if not paths:
        raise ValueError("仓库里没有找到 theme.json（格式见 examples/theme-plugin/README.md）")
    out = []
    for p in paths:
        entry = {"repo": repo, "ref": ref, "path": p, "manifest": None, "error": ""}
        try:
            entry["manifest"] = _manifest_from_raw(_fetch_file(repo, ref, p), f"{repo}@{ref}:{p}")
        except Exception as e:  # noqa: BLE001 - 单个坏主题不拖垮列表
            entry["error"] = str(e)
        out.append(entry)
    return out


def store_preview(repo_input: str) -> dict:
    """商店预览：解析输入 → 枚举清单。失败时给出能看懂的错误。

    结果按输入字符串缓存 10 分钟：一次预览要打 1 + N 个 GitHub 请求，
    管理员来回切页/重试不该重复烧配额。成功的才缓存，失败的让人能马上重试。
    """
    import time

    key = str(repo_input or "").strip().lower()[:200]
    hit = _preview_cache.get(key)
    if hit and time.monotonic() - hit[0] < PREVIEW_TTL:
        return hit[1]
    try:
        parsed = parse_repo_input(repo_input)
    except ValueError as e:
        return {"ok": False, "error": str(e), "items": []}
    # 限流只算「真的要打 GitHub」的请求：格式就不对的输入不占配额，
    # 缓存命中也在上面提前返回了，不占配额。
    ok, wait = rate_ok("store_preview")
    if not ok:
        return {
            "ok": False, "items": [], "rate_limited": True,
            "error": f"查得太快了，{wait} 秒后再试（GitHub 未认证限额 60 次/小时）",
        }
    repo, ref, path = parsed["repo"], parsed["ref"], parsed["path"]
    try:
        if path:
            # 明确指到某个目录/文件：只取那一个
            p = path if path.endswith("theme.json") else path.rstrip("/") + "/theme.json"
            raw = _fetch_file(repo, ref, p)
            items = [{"repo": repo, "ref": ref, "path": p,
                      "manifest": _manifest_from_raw(raw, f"{repo}@{ref}:{p}"), "error": ""}]
        else:
            items = discover_themes(repo, ref)
        out = {"ok": True, "error": "", "items": items}
        _preview_cache[key] = (time.monotonic(), out)
        if len(_preview_cache) > 32:  # 别让缓存无界长
            for k, _ in sorted(_preview_cache.items(), key=lambda kv: kv[1][0])[:8]:
                _preview_cache.pop(k, None)
        return out
    except urllib.error.HTTPError as e:
        if e.code == 403:
            try:
                body = e.read().decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                body = ""
            if "rate limit" in body.lower():
                hint = "GitHub API 限额（未认证 60 次/小时）。稍后再试，或在 .env 配置 THEME_GH_TOKEN 提高限额"
            else:
                hint = "仓库不存在或设为私有"
        elif e.code == 404:
            hint = "仓库不存在、已改名或设为私有"
        else:
            hint = f"GitHub 返回 {e.code}"
        return {"ok": False, "error": f"{hint}（{e.code}）", "items": []}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:300], "items": []}


def store_install(repo: str, ref: str, path: str) -> dict:
    raw = _fetch_file(repo, ref or "HEAD", path)
    meta = install_manifest(
        raw,
        f"{repo}@{ref or 'HEAD'}:{path}",
        origin={"repo": repo, "ref": ref or "", "path": path, "kind": "store"},
    )
    # 预览图有就带上，失败不影响安装
    saved = False
    for name in ("preview.png", path.rsplit("/", 1)[0] + "/preview.png" if "/" in path else ""):
        if name and not saved:
            try:
                save_preview(meta["id"], _fetch_file(repo, ref or "HEAD", name))
                saved = True
            except Exception:  # noqa: BLE001
                pass
    if saved:
        # preview_url 是按「磁盘上有没有那张图」算的，所以要重新取一次元信息
        meta = _meta(all_manifests()[meta["id"]])
    return meta


def upgrade(pid: str) -> dict:
    """按安装时记下的来源重新拉一次，覆盖安装。没有来源就明说，不去猜。"""
    pid = str(pid or "").strip().lower()
    m = installed_manifests().get(pid)
    if not m:
        raise ValueError(plugin_error(pid))
    o = m.get("origin") or {}
    if not o.get("repo") or not o.get("path"):
        raise ValueError("这个主题没有记录来源（老版本安装或本地导入的），只能卸载后重新安装")
    if m.get("builtin"):
        raise ValueError("内置主题跟随站点版本更新，不需要单独升级")
    return store_install(o["repo"], o.get("ref", ""), o["path"])


# ---------------------------------------------------------------- 主题索引（S2）
# 索引是一份 index.json，放在独立仓库（默认 Vita0519/tmp-preview-themes），
# 站点按 URL 拉、三级缓存兜底。索引挂了商店不能白屏，所以永远有东西可看。
INDEX_MAX = 512 * 1024
INDEX_TTL = 1800           # 进程内缓存 30 分钟
INDEX_DISK_TTL = 30 * 24 * 3600  # 磁盘缓存放一个月都还能当「离线可用」
_index_cache: dict[str, object] = {"at": 0.0, "data": None}
INDEX_DISK = Path(config.DATA_DIR) / "themes" / "index-cache.json"
PREVIEW_CACHE = Path(config.DATA_DIR) / "themes" / ".preview"
PREVIEW_REMOTE_TTL = 24 * 3600


def index_urls() -> list[str]:
    raw = str(getattr(config, "THEME_INDEX_URLS", "") or "")
    return [u.strip() for u in raw.split(",") if u.strip()]


def _index_candidates(url: str) -> list[str]:
    """同一条索引的几条通道：原件 → jsDelivr 两家节点。

    raw.githubusercontent.com 在部分网络下会被重置，jsDelivr 往往还活着。
    """
    out = [url]
    m = re.match(r"^https?://raw\.githubusercontent\.com/([^/]+)/([^/]+)/([^/]+)/(.+)$", url)
    if m:
        gh = f"gh/{m.group(1)}/{m.group(2)}@{m.group(3)}/{m.group(4)}"
        out += [f"https://cdn.jsdelivr.net/{gh}", f"https://fastly.jsdelivr.net/{gh}"]
    return out


def builtin_index() -> list[dict]:
    """兜底精选：站点自带的示例插件。索引全挂时，商店里至少还有这一个能装。"""
    d = config.BASE_DIR / "examples" / "theme-plugin"
    try:
        m = _manifest_from_raw((d / "theme.json").read_bytes(), "builtin-index")
    except Exception:  # noqa: BLE001
        return []
    has_png = (PLUGINS_DIR / m["id"] / "preview.png").is_file()
    return [{
        "id": m["id"], "name": m["name"], "author": m.get("author", ""),
        "desc": m.get("desc", ""), "mode": m["mode"], "version": m.get("version", ""),
        "tags": ["示例"], "repo": "", "ref": "", "path": "",
        "min_version": m.get("min_version", ""), "homepage": m.get("homepage", ""),
        # 没装的时候仓库里那张图没有 HTTP 出口，宁可不给（前端退回合成色块）
        "preview_url": f"/api/settings/themes/{m['id']}/preview.png" if has_png else "",
        "installable": False, "local": "example",
    }]


def _parse_index(raw: bytes) -> list[dict]:
    if len(raw) > INDEX_MAX:
        raise ValueError(f"index.json 超过 {INDEX_MAX // 1024}KB 上限")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"index.json 不是合法 JSON：{e}") from e
    themes = doc.get("themes") if isinstance(doc, dict) else doc
    if not isinstance(themes, list):
        raise ValueError("index.json 里缺少 themes 数组")
    out: list[dict] = []
    seen: set[str] = set()
    for t in themes[:200]:
        if not isinstance(t, dict):
            continue
        pid = str(t.get("id") or "").strip().lower()
        if not ID_RE.match(pid) or pid in seen:
            continue
        repo = str(t.get("repo") or "").strip()
        path = str(t.get("path") or "").strip().lstrip("/")
        if not re.match(r"^[\w.-]+/[\w.-]+$", repo) or not path:
            continue  # 装不了的条目直接跳过，不在界面上留死链
        seen.add(pid)
        pv = str(t.get("preview") or "").strip().lstrip("/")
        accent = str(t.get("accent") or "").strip().lower()
        if not re.match(r"^#[0-9a-f]{6}$", accent):
            accent = ""  # 卡片头图没图时用它派生底色，没有就由前端按 id 派生
        out.append({
            "id": pid,
            "name": str(t.get("name") or pid)[:40],
            "author": str(t.get("author") or "")[:60],
            "desc": str(t.get("desc") or "")[:200],
            "mode": "light" if str(t.get("mode") or "dark").lower() == "light" else "dark",
            "version": str(t.get("version") or "")[:20],
            "accent": accent,
            "tags": [str(x)[:16] for x in (t.get("tags") or [])][:6],
            "repo": repo,
            "ref": str(t.get("ref") or "")[:60],
            "path": path[:200],
            "min_version": str(t.get("min_version") or "")[:20],
            "homepage": str(t.get("homepage") or "")[:200],
            "preview_url": (
                "/api/settings/themes/preview-image?repo=" + urllib.parse.quote(repo, safe="")
                + "&path=" + urllib.parse.quote(pv, safe="")
                + (("&ref=" + urllib.parse.quote(str(t.get("ref") or ""), safe="")) if t.get("ref") else "")
            ) if pv else "",
            "installable": True,
            "local": "",
        })
    if not out:
        raise ValueError("index.json 里没有可用的主题条目（需要 id + repo + path）")
    return out


def _read_index_disk() -> list[dict] | None:
    try:
        doc = json.loads(INDEX_DISK.read_text(encoding="utf-8"))
        items = doc.get("items")
        if isinstance(items, list) and items:
            return items
    except (OSError, json.JSONDecodeError, AttributeError):
        pass
    return None


def _write_index_disk(items: list[dict]) -> None:
    try:
        INDEX_DISK.parent.mkdir(parents=True, exist_ok=True)
        INDEX_DISK.write_text(
            json.dumps({"saved_at": _now(), "items": items}, ensure_ascii=False), encoding="utf-8"
        )
    except OSError:
        pass


def load_index(force: bool = False) -> dict:
    """三级缓存取索引：进程内 30 分钟 → 磁盘快照 → 内置精选。

    任何一级失败都不抛异常，把原因塞进 error 让界面说人话（商店不能因为外网挂了就白屏）。
    """
    import time

    now = time.monotonic()
    cached = _index_cache["data"]
    if not force and cached is not None and now - float(_index_cache["at"] or 0) < INDEX_TTL:
        return dict(cached)  # type: ignore[arg-type]
    items: list[dict] = []
    source = ""
    error = ""
    for url in index_urls():
        for cand in _index_candidates(url):
            try:
                raw = _http_get(cand, timeout=10)
            except Exception as e:  # noqa: BLE001 - 换下一条通道
                error = f"{cand.split('/')[2]}: {str(e)[:120]}"
                continue
            try:
                items = _parse_index(raw)
            except ValueError as e:
                error = str(e)[:160]
                continue
            source = "network"
            error = ""
            break
        if items:
            break
    if items:
        _write_index_disk(items)
    elif (disk := _read_index_disk()) is not None:
        items, source = disk, "cache"
    else:
        items, source = builtin_index(), "builtin"
        if not error:
            error = "还没有配置主题索引（THEME_INDEX_URLS）"
    data = {"items": items, "source": source, "error": error, "count": len(items)}
    _index_cache["at"] = now
    _index_cache["data"] = data
    return dict(data)


def remote_preview(repo: str, ref: str, path: str) -> bytes:
    """代理索引里主题的 preview.png：磁盘缓存 24 小时。

    不让浏览器直连 GitHub，一是外网不一定通，二是不想把访客 IP 交给第三方。
    """
    import hashlib
    import time

    if not re.match(r"^[\w.-]+/[\w.-]+$", str(repo or "")):
        raise ValueError("仓库格式不对")
    p = str(path or "").strip().lstrip("/")
    if not p or ".." in p.split("/"):
        raise ValueError("预览图路径不对")
    key = hashlib.sha1(f"{repo}@{ref}:{p}".encode()).hexdigest()[:20]
    f = PREVIEW_CACHE / f"{key}.png"
    try:
        if f.is_file() and time.time() - f.stat().st_mtime < PREVIEW_REMOTE_TTL:
            return f.read_bytes()
    except OSError:
        pass
    raw = _fetch_file(repo, ref or "HEAD", p, timeout=12)
    if raw[:4] != b"\x89PNG" or len(raw) > PREVIEW_MAX:
        raise ValueError("预览图不是 PNG 或超出 256KB")
    try:
        PREVIEW_CACHE.mkdir(parents=True, exist_ok=True)
        f.write_bytes(raw)
    except OSError:
        pass
    return raw


def install_from_index(pid: str) -> dict:
    """按索引条目安装（前端只知道 id，不自己拼 repo/path，少一处被改参数的地方）。"""
    for it in load_index().get("items", []):
        if it["id"] != str(pid or "").strip().lower():
            continue
        if it.get("local") == "example":
            return install_from_dir(config.BASE_DIR / "examples" / "theme-plugin", "example")
        if not it.get("repo") or not it.get("path"):
            raise ValueError("这个条目装不了（缺少仓库或路径）")
        return store_install(it["repo"], it.get("ref", ""), it["path"])
    raise ValueError("索引里没有这个主题，刷新一下商店再试")
