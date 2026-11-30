"""扫项目文件，看页面里有没有调用分享接口。

只用来回答「这个项目到底会不会用分享存储」，给控制台决定要不要把入口摆出来；
**不参与任何鉴权或服务判断** —— 扫错最多是界面上少显示一个开关，不会让功能失效。
"""
import os
from pathlib import Path

from . import storage

NEEDLE = b"/api/share"
SUFFIXES = {".html", ".htm", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".vue", ".svelte"}
# 这些目录里不会有「页面自己的代码」：模型分块、依赖、构建产物
SKIP_DIRS = {"node_modules", "bgdata", ".git", ".svn", "vendor", "dist", "build", ".next", ".nuxt"}
MAX_FILE = 512 * 1024          # 单个文件最多读 512KB
MAX_FILES = 300                # 最多看 300 个脚本/页面
MAX_TOTAL = 4 * 1024 * 1024    # 总共最多读 4MB，防止大站拖慢上传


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
                if os.path.splitext(fn)[1].lower() not in SUFFIXES:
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
                    if NEEDLE in p.read_bytes().lower():
                        return True
                except OSError:
                    continue
    except Exception:
        return False
    return False
