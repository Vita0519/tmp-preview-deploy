"""扫项目文件，看页面里有没有调用分享接口。

只用来回答「这个项目到底会不会用分享存储」，给控制台决定要不要把入口摆出来；
**不参与任何鉴权或服务判断** —— 扫错最多是界面上少显示一个开关，不会让功能失效。

HTML 只看「真会执行」的地方——`<script>` 里的内容、标签属性值（`src` / `onclick` / `data-*` 之类）。
页面上摆在正文里的字不算：讲接口的文档、说明文字、`<pre>` / `<code>` / 注释里贴的示例，都不是页面在调它。
"""
import os
import re
from pathlib import Path

from . import storage

NEEDLE = b"/api/share"
SUFFIXES = {".html", ".htm", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".vue", ".svelte"}
HTML_SUFFIXES = {".html", ".htm"}
# 这些目录里不会有「页面自己的代码」：模型分块、依赖、构建产物
SKIP_DIRS = {"node_modules", "bgdata", ".git", ".svn", "vendor", "dist", "build", ".next", ".nuxt"}
MAX_FILE = 512 * 1024          # 单个文件最多读 512KB
MAX_FILES = 300                # 最多看 300 个脚本/页面
MAX_TOTAL = 4 * 1024 * 1024    # 总共最多读 4MB，防止大站拖慢上传

# 文档页会把接口地址写进 <pre><code> 示例，注释里也可能贴一段 —— 那些都不是「页面在调接口」。
# 先剥掉再匹配，否则一个讲接口的静态文档会被当成分享项目。
_STRIP_IN_HTML = (
    re.compile(r"<pre\b[^>]*>.*?</pre>", re.I | re.S),
    re.compile(r"<code\b[^>]*>.*?</code>", re.I | re.S),
    re.compile(r"<!--.*?-->", re.S),
)

# 剩下的部分只认两类「会执行」的内容：
#   1) <script>...</script> 的正文（内联脚本；外链 JS 由 scan_project 另外按后缀扫）
#   2) 标签里的属性值（src / action / onclick / data-endpoint …，正则不挑属性名，凡引号里的都算）
# 正文段落里提到路径的那些字一律不看 —— 那是在讲接口，不是在调接口。
_SCRIPT_RE = re.compile(r"<script\b[^>]*>(.*?)</script\s*>", re.I | re.S)
_TAG_RE = re.compile(r"<[a-zA-Z][^>]*>", re.S)
_QUOTED_RE = re.compile(r'"([^"]*)"|\'([^\']*)\'')


def _executable_text(text: str) -> str:
    """从 HTML 里抽出会被执行的那些片段，拼成一段字符串。"""
    parts = [m.group(1) for m in _SCRIPT_RE.finditer(text)]
    for tag in _TAG_RE.findall(text):
        for m in _QUOTED_RE.finditer(tag):
            parts.append(m.group(1) or m.group(2) or "")
    return "\n".join(parts)


def scan_html(text: str) -> bool:
    """HTML：剥掉代码块与注释，再只在脚本/属性里找 /api/share。"""
    for pat in _STRIP_IN_HTML:
        text = pat.sub(" ", text)
    return NEEDLE in _executable_text(text).encode("utf-8", "ignore").lower()


def scan_text(text: str) -> bool:
    """文本里出现 /api/share 就算命中（大小写不敏感）。"""
    return NEEDLE in text.encode("utf-8", "ignore").lower()


def scan_project(slug: str) -> bool:
    """扫这个项目的页面/脚本，命中返回 True；任何异常都当作没命中。"""
    try:
        root = storage.project_dir(slug)
    except Exception:
        return False
    if not root.is_dir():
        return False

    seen = total = 0
    try:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d.lower() not in SKIP_DIRS]
            for fn in filenames:
                suffix = os.path.splitext(fn)[1].lower()
                if suffix not in SUFFIXES:
                    continue
                p = Path(dirpath) / fn
                try:
                    size = p.stat().st_size
                except OSError:
                    continue
                if size > MAX_FILE:
                    continue
                seen += 1
                total += size
                if seen > MAX_FILES or total > MAX_TOTAL:
                    return False
                try:
                    raw = p.read_bytes()
                except OSError:
                    continue
                if suffix in HTML_SUFFIXES:
                    if scan_html(raw.decode("utf-8", "ignore")):
                        return True
                elif NEEDLE in raw.lower():
                    return True
    except Exception:
        return False
    return False
