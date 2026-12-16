"""运行配置：全部走环境变量，容器内外行为一致。"""
import os
from pathlib import Path


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def _int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)) or default)
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)) or default)
    except ValueError:
        return default


def _bool(name: str, default: bool = False) -> bool:
    v = _env(name, "1" if default else "0").lower()
    return v in ("1", "true", "yes", "on")


# 仓库根目录（backend/app/config.py → 上三层）
BASE_DIR = Path(__file__).resolve().parents[2]


def _version() -> str:
    """版本号统一放仓库根 VERSION，改一处、跑 scripts/sync_version.py 同步其他文件。"""
    try:
        return (BASE_DIR / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return "0.0.0"


VERSION = _env("VERSION", _version())

# 数据根目录：容器内挂 /data，本地默认 ./data
DATA_DIR = Path(_env("DATA_DIR", str(BASE_DIR / "data"))).resolve()
DB_PATH = DATA_DIR / "db.sqlite3"
FILES_DIR = DATA_DIR / "projects"
ZIPS_DIR = DATA_DIR / "zips"

SITE_TITLE = _env("SITE_TITLE", "agentDrop")
SITE_SUBTITLE = _env("SITE_SUBTITLE", "到期自动回收 · 多 Agent 共享")

# 项目标识：AGPL-3.0 §7(b) 附加条款要求再分发/对外服务时保留署名，
# 所以这几项会在门户页脚、登录页、设置页「关于」里显示，改之前先看 NOTICE。
PROJECT_NAME = _env("PROJECT_NAME", "agentDrop")
PROJECT_URL = _env("PROJECT_URL", "https://github.com/Vita0519/tmp-preview-deploy")
PROJECT_AUTHOR = _env("PROJECT_AUTHOR", "Vita0519")
PROJECT_LICENSE = "AGPL-3.0-only"
# Agent 接入指南页：由项目方托管，不随部署域名变化；fork 后可换成自己的
SKILL_GUIDE_URL = _env("SKILL_GUIDE_URL", "https://pre.allfather.top/v/agent-guide")

# 门户顶部「作者名片」的初始值。刻意用中性占位身份，不写任何真实姓名/联系方式。
AUTHOR_NAME = _env("AUTHOR_NAME", "vita")
AUTHOR_BIO = _env("AUTHOR_BIO", "互联网混子")

DEFAULT_TTL_HOURS = _float("DEFAULT_TTL_HOURS", 24)

# 按可见性区分的默认存活时长（小时，0 = 永久）。未单独配置时回落到 DEFAULT_TTL_HOURS。
TTL_BY_VISIBILITY = {
    "portal": _float("DEFAULT_TTL_PORTAL_HOURS", 6),
    "link": _float("DEFAULT_TTL_LINK_HOURS", 12),
    "private": _float("DEFAULT_TTL_PRIVATE_HOURS", 0),
}
MAX_UPLOAD_MB = _int("MAX_UPLOAD_MB", 1024)
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024
# 请求体硬上限 = 项目上限 + multipart 边界 / 表单字段的冗余。
# 超过这个数就在接收过程中直接 413（见 app/limits.py），不等整个 body spool 完再判。
UPLOAD_BODY_OVERHEAD = 2 * 1024 * 1024
MAX_BODY_BYTES = MAX_UPLOAD_BYTES + UPLOAD_BODY_OVERHEAD

# 临时目录统一落数据卷：Starlette 解析 multipart 会把整个上传 spool 到 tempfile 默认目录
# （容器里是 /tmp，在可写层、不是数据卷），zip 上传与备份 / 恢复的 mkdtemp 也走 tempfile。
TMP_DIR = DATA_DIR / ".tmp"

# 首次启动自动创建的管理员
ADMIN_USERNAME = _env("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = _env("ADMIN_PASSWORD", "")
ADMIN_DISPLAY_NAME = _env("ADMIN_DISPLAY_NAME", "管理员")

SESSION_DAYS = _int("SESSION_DAYS", 7)
COOKIE_NAME = _env("COOKIE_NAME", "pv_sid")
COOKIE_SECURE = _bool("COOKIE_SECURE", False)

# 是否允许匿名访问 /portal 列表（默认关闭：只认直链）
PUBLIC_PORTAL = _bool("PUBLIC_PORTAL", False)

# 根路径放什么（v2.6.0）：portal = 访客门户在 /、后台在 /admin（默认）；
# admin = 老习惯，打开域名直接进后台，门户仍在 /portal。
ROOT_PAGE = "admin" if _env("ROOT_PAGE", "portal").lower() == "admin" else "portal"

# 主题商店取文件的镜像前缀（可选）：raw.githubusercontent 不通的网络上，
# 填一个 {repo}/{ref}/{path} 形式的自建/第三方镜像，如 https://ghfast.top/https://raw.githubusercontent.com
THEME_RAW_MIRROR = _env("THEME_RAW_MIRROR", "")

# 主题商店的 GitHub API Token（可选）：未认证限额 60 次/小时，配 Token 提到 5000
THEME_GH_TOKEN = _env("THEME_GH_TOKEN", "")

# 主题索引（可选，逗号分隔多个 URL）：商店「精选/全部」列的就是这里面的条目。
# 拉不到会依次回退到磁盘快照 → 内置示例，不会白屏。留空 = 只用内置示例。
THEME_INDEX_URLS = _env(
    "THEME_INDEX_URLS",
    "https://raw.githubusercontent.com/Vita0519/tmp-preview-themes/main/index.json",
)

TZ_NAME = _env("TZ", "Asia/Shanghai")

DIST_DIR = BASE_DIR / "frontend" / "dist"
