# Core 关停的上限（0.3.9.6 第 8 条）：带着浏览器窗口、定时任务在跑时收到 SIGTERM，旧流程先等定时任务 30 s、再等浏览器任务 20 s、
# 再逐个窗口关，期间端口照常服务——重启脚本等不到就起新进程，新进程绑不上端口，实际还是旧进程在服务（T3 两次热更没生效）。
# 现在的顺序在 gateway.serve 的收尾里：先关浏览器（browser/manager.shutdown：取消在途任务 → 一起 close → 到点杀进程树），再停调度器。
# 这里只管最后一道：收到停止信号就开始计时，LIMIT_S 到了进程还在，就杀掉浏览器进程树并 os._exit——不管事件循环卡在哪。
# 参照 openMuse worker（SIGTERM 时先挂一个到点 process.exit(1) 的定时器再 close）、browser-use / OpenHands（close 超时就 kill 进程树）。
# 用法：cli.cmd_serve 的信号处理里 shutdown.arm()；kill_tree([pid…]) 给 browser/runtime 杀自己起的进程用。
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from typing import Callable, Iterable

from ..base import oscompat

log = logging.getLogger("pam.shutdown")

LIMIT_S = 15.0  # 整个关停的上限：浏览器（≤6 s）、后台线程（≤5 s）、调度器（≤GRACE_S+CANCEL_S）同时收，其余收尾，正常 1 s 内走完
GRACE_S = 5.0  # 关停时在跑的 loop 圈、定时任务一起等这么久收工
CANCEL_S = 2.0  # 还没完的取消，再等这么久让它们记完（被打断，下次启动接着做）
BUDGET_S = 11.0  # 各停止步骤共用的预算（从收到停止信号起算）：到 LIMIT_S 之前留出库的 checkpoint / close 和进程退出的余量；步骤按剩余预算收紧各自时限（base/lifecycle.stop）
_armed: threading.Timer | None = None
_stopping = False
_t0: float | None = None  # 收到停止信号的时刻（begin 第一次调用）

# 正常关停（发版、升级、systemctl restart）统一当成「重启」（R3-17、DEC-141）：关停一开始立这个标记，
# 被关停取消的回合、子任务、待办续跑、手机任务都不记成「已取消 / 用户按了停止」，留给下次启动接着做；关停中也不再取排队的话开新回合。
RESTARTED = {"zh": "Familiar 刚才重启了", "en": "Familiar just restarted"}  # 用户看得见的被打断说明只用这一种说法


def begin() -> None:
    global _stopping, _t0
    _stopping = True
    if _t0 is None:
        _t0 = time.monotonic()


def remaining(budget_s: float = BUDGET_S) -> float:
    """停止预算还剩几秒（没开始关停 = 整个预算）；不会小于 0。"""
    return budget_s if _t0 is None else max(0.0, budget_s - (time.monotonic() - _t0))


def stopping() -> bool:
    return _stopping


_exit_hooks: dict[int, Callable[[], object]] = {}


def on_exit(fn: Callable[[], object]) -> None:
    """登记「强退前要调的函数」（浏览器模块在 App 装配时登记 kill_live，这里不 import 它）；同一个函数重复登记只算一次。"""
    _exit_hooks[id(fn)] = fn


def clear_exit_hooks() -> None:
    """清空登记的退出函数（测试夹具在用例之间调，再由 App 装配重新登记；不并进 reset：gateway.serve 开头的 reset 发生在 App 装配之后）。"""
    _exit_hooks.clear()


def reset() -> None:
    """新进程开始服务时（gateway.serve 开头）；测试在用例之间复位。"""
    global _stopping, _t0
    _stopping = False
    _t0 = None


def descendants(roots: Iterable[int]) -> list[int]:
    """roots 的全部后代 pid（不含 roots 自己）。"""
    return oscompat.descendants(roots)


def kill_tree(roots: Iterable[int]) -> list[int]:
    """roots 和它们的全部后代直接结束（先列完再杀，杀掉父进程后孩子会被收养就找不到了）。返回发过信号的 pid。"""
    roots = [int(r) for r in roots if r]
    return [pid for pid in [*descendants(roots), *roots] if oscompat.kill(pid)]


def _run_exit_hooks() -> None:
    for fn in list(_exit_hooks.values()):
        try:
            fn()
        except Exception:  # 一个失败不挡下一个
            log.exception("强退前登记的函数 %r 出错", fn)


def arm(limit_s: float = LIMIT_S, kill: Callable[[], None] = _run_exit_hooks, exit: Callable[[int], None] = os._exit) -> threading.Timer:
    """开始关停时调用（重复调用只算第一次）：limit_s 后进程还在，就杀掉浏览器进程树并退出（退出码 1）。
    用线程定时器：事件循环被卡住时也照样到点。正常关完进程自己退出，守护线程跟着没了，不用取消。"""
    global _armed
    if _armed is not None:
        return _armed

    def fire() -> None:
        from ..base import lifecycle

        log.error("关停超过 %.0f s 还没退：结束浏览器进程并强制退出（卡在：%s）", limit_s, "、".join(lifecycle.stopping_now()) or "停止步骤之外")
        try:
            kill()
        except Exception:
            log.exception("强退前结束浏览器进程")
        for h in logging.getLogger().handlers:
            try:
                h.flush()
            except Exception:  # noqa: BLE001
                pass
        exit(1)

    _armed = threading.Timer(limit_s, fire)
    _armed.daemon = True
    _armed.start()
    return _armed


TURN_CANCEL_S = 3.0  # 关停一开始取消在途回合后，等它们记完「被重启打断」的最长时间（取消 LLM 流本身是毫秒级，剩下是收尾写库）
CANCEL_WHY = "shutdown"  # 取消原因（asyncio.CancelledError 的 msg）：区别于用户按停止（那条走 agent.cancel(how)，有 _stopping 来源）
HANDOFF_GRACE_S = 30.0  # 「交回回合」（origin=handoff）的收尾时间（policies/shutdown.toml handoff_grace_s；整体关停预算更紧时按剩下的夹短）


def handoff_grace_s() -> float:
    """关停时给交回回合留多少秒收尾（0 = 不留）；别的来源（chat / proactive / task …）不看这个数，照旧立刻取消。"""
    from ..base import design

    try:
        return max(0.0, float(design.policy("shutdown").get("handoff_grace_s", HANDOFF_GRACE_S)))
    except (TypeError, ValueError):  # 覆盖文件写坏了：按默认来，不为一个数拖住关停
        return HANDOFF_GRACE_S


async def quiesce(app, ctx) -> None:
    """关停的第一步（停止时最先跑）：
    a 不再接新活：开始排空（app.drain.start：新来的话入库排队不开回合、回合停在步与步之间、调度器 / 后台 / 主动不再开新的），排队的留到重启后接着做；
    b 取消在途回合（连同它正在等的 LLM 流），带原因 CANCEL_WHY，等它们收尾。shutdown.begin() 已经在信号处理里立过标记，所以这些取消按「被重启打断」收：
      不写停止汇报、不发 turn_done、不取队，手机任务、子任务、后台命令不被连带停（只有用户点停止才连带，见 agent.cancel how=user），重启后接着做 / 接回。
    交回回合（origin=handoff）例外：它正把子 agent / 后台的结果写进回复，先给它 handoff_grace_s 秒收尾（受整体关停预算夹短），到点仍取消；
    其余来源照旧立刻取消（用户当面的一轮留着只会让关停更久）。
    不做这一步的话在途回合要等到后面 hybrid / 网关收尾才被取消，期间还在调模型，网关收尾等它们（线上每次关停都用满 15 s 被强杀的原因）。"""
    begin()
    try:
        app.drain.start("shutdown", limit_s=0)
    except Exception:  # 排空起不来也要继续取消回合
        log.exception("关停：开始排空出错")
    turns = app.agent.turns
    live = {sid: t for sid, t in turns.tasks().items() if not t.done()}
    runs = turns.runs()
    slow = {sid: t for sid, t in live.items() if (runs.get(sid) or {}).get("origin") == "handoff"}
    for sid, t in live.items():
        if sid not in slow:
            t.cancel(CANCEL_WHY)
    canceled = len(live) - len(slow)
    grace = 0.0
    if slow:
        # 交回回合：留一段收尾（不能吃掉整个关停预算，后面还有库的 checkpoint / close，到点没退会进程被强杀）
        grace = min(handoff_grace_s(), max(0.0, remaining() - TURN_CANCEL_S - 1.0))
        if grace > 0:
            _, late = await asyncio.wait(list(slow.values()), timeout=grace)
            for t in late:
                t.cancel(CANCEL_WHY)
            canceled += len(late)
            log.info("关停：交回回合 %d 个，留 %.1f s 收尾，%d 个到点取消", len(slow), grace, len(late))
        else:
            for t in slow.values():
                t.cancel(CANCEL_WHY)
            canceled += len(slow)
    if live:
        _, late = await asyncio.wait([t for t in live.values() if not t.done()], timeout=TURN_CANCEL_S)
        log.info("关停：取消在途回合 %d 个，%d 个到点还没收完", canceled, len(late))


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("shutdown.reset", "U08-runtime-exec", "recover", lambda app, ctx: reset(), needs_gateway=True),
            Service("shutdown.quiesce", "U08-runtime-exec", "resume", stop=quiesce, after=("gateway.farewell", "procs.stop"),
                    stop_timeout_s=max(TURN_CANCEL_S + 1.0, handoff_grace_s() + TURN_CANCEL_S + 1.0), needs_gateway=True)]
