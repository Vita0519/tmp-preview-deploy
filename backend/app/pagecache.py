"""门户整页缓存的开关。

单独放一个模块，是为了让「写数据的人」把缓存打掉，而不用反向依赖 router：
`db.set_setting()` 和 `routers/projects.py` 的写接口都会调 `bust()`，
这样「存完备案号 / 发布完项目，刷新门户就能看见」，不必等 2 秒盲信窗口过去。

这里只管存和清，不做淘汰策略——整套缓存只有一个槽位（匿名、无查询参数的门户首页），
换新值时整份替换，读的人要么拿到旧整份、要么拿到新整份。
"""

SLOT: dict = {"v": None}


def get():
    """当前缓存：(指纹, 渲染时刻, html, gzip 字节) 或 None。"""
    return SLOT["v"]


def put(value) -> None:
    SLOT["v"] = value


def bust() -> None:
    """数据变了：下次渲染完之前谁也别用缓存。"""
    SLOT["v"] = None
