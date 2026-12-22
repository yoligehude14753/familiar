# 运行环境管理的参数（policies/runtime.toml，用 pam.design.policy("runtime") 读）：只放数值和三个仍留着的动手 / 沙箱开关，缓存 TTL_S 秒（拦截点每个请求都会问一次）。
# M60 删掉了 16 个「步骤开关」里的 13 个（登记、对账、池、嵌套校验、运行中心栏、租约心跳、变量归并……一律在线）；
# 还留着的三个：reconcile.reap（启动对账收孤儿，默认开：替掉旧的 procs.reap）、lease.reap（心跳停了进程还在时收掉，默认关：从没在线上开过）、workflow.sandbox（默认关：没在真 bwrap 下跑过完整工作流）。
# 用法：conf.value("reconcile.reap", True)、conf.value("browser_pool.max_windows", 0)
from __future__ import annotations

import time
from typing import Any

from ..base import design

TTL_S = 2.0
_cache: dict[str, tuple[float, Any]] = {}


def reset() -> None:
    """丢掉缓存（测试改了覆盖文件后调用）。"""
    _cache.clear()


def value(key: str, default: Any) -> Any:
    """runtime.toml 里一个值（点号取嵌套表），缓存 TTL_S 秒。读不到或类型不符回默认值（design.Policy.get 的规则）。"""
    hit = _cache.get(key)
    now = time.monotonic()
    if hit and now - hit[0] < TTL_S:
        return hit[1]
    try:
        v = design.policy("runtime").get(key, default)
    except Exception:  # noqa: BLE001  读不了就当默认：参数绝不拖垮调用方
        v = default
    _cache[key] = (now, v)
    return v
