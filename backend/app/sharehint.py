"""扫项目文件，看页面里有没有调用分享接口。

只用来回答「这个项目到底会不会用分享存储」，给控制台决定要不要把入口摆出来；
**不参与任何鉴权或服务判断** —— 扫错最多是界面上少显示一个开关，不会让功能失效。

HTML 里贴在 `<pre>` / `<code>` / 注释里的地址不算：那是文档在讲接口，不是页面在调它。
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


def scan_html(text: str) -> bool:
    """HTML：剥掉代码块与注释后，再找 /api/share。"""
    for pat in _STRIP_IN_HTML:
        text = pat.sub(" ", text)
    return NEEDLE in text.encode("utf-8", "ignore").lower()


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
