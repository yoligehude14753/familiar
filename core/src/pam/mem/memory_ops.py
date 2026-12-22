# 用户改记忆的 RPC（记忆页删 / 撤回 / 恢复 / 改 / 别再提、整文件编辑、整主题遗忘、遗忘卡、记忆页读取）放在一条专用线程里做，不在事件循环里做：
# 连带清理要把几张大表逐行比一遍、等版本库提交、重建检索索引，大库上一条几秒到几分钟；放在循环里时心跳发不出去、别的请求全排着
# （线上 11-16：memory.forget 卡事件循环 24–52 s，连续撤回时 ws 被判断线）。
# 只开一条线程：这些操作彼此仍按到达顺序一条做完再做下一条，和原来都在循环里时的先后一样，读改写 MEMORY.md / USER.md 不会互相踩。
# 线程里发的事件由 EventBus 交回循环线程通知（events.py _dispatch）；库走 DB 自己的锁。
# 只剩写操作和读改写文件的线程：大表比对、重建索引、备份重写这些重活在重活子进程里（heavy_workers.py，经 app.job_manager.heavy）。关停最多等 shutdown.GRACE_S。
# 用法：return await memory_ops.run(app, fn, *args)
from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import functools
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.memory_ops")


def pool(app: "App") -> ThreadPoolExecutor:
    p = getattr(app, "_memory_ops", None)
    if p is None:
        p = app._memory_ops = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pam-memory")
    return p


async def run(app: "App", fn: Callable[..., Any], *args: Any) -> Any:
    ctx = contextvars.copy_context()  # 远端代理（hybrid REMOTE）、后台总开关这些上下文跟着进线程
    app.bus.bind_loop()
    return await asyncio.get_running_loop().run_in_executor(pool(app), functools.partial(ctx.run, fn, *args))


def close(app: "App", grace_s: float | None = None) -> bool:
    """关停：在做的记忆操作最多等 shutdown.GRACE_S（5 秒）；到点还没做完就不再等，记一条日志，线程随进程退出。返回是否按时收工。"""
    p = getattr(app, "_memory_ops", None)
    if p is None:
        return True
    from ..runtime import shutdown

    wait = shutdown.GRACE_S if grace_s is None else grace_s
    app._memory_ops = None
    try:
        p.submit(lambda: None).result(timeout=wait)  # 单线程按先后做：这一个做完 = 前面排着的都做完了
    except (concurrent.futures.TimeoutError, RuntimeError):
        log.warning("记忆操作线程 %.1f 秒内没收工：不再等，直接关停（做到一半的操作由下次启动对账）", wait)
        p.shutdown(wait=False, cancel_futures=True)
        return False
    p.shutdown(wait=True)
    return True
