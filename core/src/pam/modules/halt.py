# 关掉模块时停它名下在做的事（DEC-20「关掉就是关掉」，docs/design/modules.md「关掉时正在做的事」）：
# Modules.set / reset 算出这次变成关着的模块后调 halt(app, mids)。只生成内容的（动态在写的那一期、主动产出）也立刻停；
# 停下的卡写「因功能关闭停止」，发起它的对话收到一条说明（手机任务、浏览器任务经 handoff；工作流、用户定时任务直接发一条）；
# 已出的待批卡作废（批准前 agent.exec_tool 还会再查一次开关）。停止类 RPC 永远放行（Modules.rpc_ok 的 STOP_ACTIONS）。
# 同步部分（卡作废、排队的拿掉、库里状态、取消协程）当场做；要 await 的（喊手机停、关浏览器窗口）交给事件循环，没有事件循环就只做同步部分。
# 用法：from pam.modules.halt import halt, reason；halt(app, ["phone_control"]) -> {"phone_tasks": 1, "approvals": 2, ...}
from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING, Callable

from ..jobs import bg

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.modules.halt")

REASON = {"zh": "因功能关闭停止", "en": "Stopped because the feature was turned off"}
VIA = "module_off"


def reason(app: "App") -> str:
    from ..base import locale as i18n

    try:
        return REASON["en"] if i18n.effective(app) == "en" else REASON["zh"]
    except Exception:  # noqa: BLE001
        return REASON["zh"]


def _bump(out: dict, key: str, n: int) -> None:
    if n:
        out[key] = out.get(key, 0) + n


def halt(app: "App", mids: list[str]) -> dict:
    """mids：这次变成关着的模块。每一类各自兜住异常，一类失败不挡别的。"""
    off = [m for m in mids if not app.modules.enabled(m)]
    out: dict[str, int] = {}
    if not off:
        return out
    why = reason(app)
    steps = [("approvals", _approvals), ("tasks", _tasks), ("phone_tasks", _phone), ("browser_tasks", _browser), ("workflows", _workflows),
             ("feed", _feed), ("proactive_work", _proactive_work), ("groups", _groups), ("bot_chats", _bots), ("goal_rounds", _goals),
             ("history_goals", _history_goals)]
    for key, fn in steps:
        try:
            _bump(out, key, fn(app, off, why))
        except Exception:
            log.exception("关模块 %s 时停 %s 失败", off, key)
    if out:
        log.info("关模块 %s：停了 %s", off, out)
    return out


# ---------- 待批的卡 ----------
def approval_module(app: "App", row: dict) -> str | None:
    """这张卡归哪个模块：按这次调用的归属（Modules.call_owner）；Bot 单聊、群里的卡归 bots / groups。"""
    mods = app.modules
    try:
        payload = json.loads(row.get("payload") or "{}")
    except ValueError:
        payload = {}
    m = mods.call_owner(row["tool"], payload if isinstance(payload, dict) else {})
    if m:
        return m
    return _session_module(app, row.get("session_id"))


def _session_module(app: "App", sid: str | None) -> str | None:
    if not sid:
        return None
    s = app.db.one("SELECT kind, context FROM sessions WHERE session_id=?", (sid,))
    if not s:
        return None
    if s["kind"] in ("group", "group_member"):
        return "groups"
    try:
        bid = (json.loads(s["context"] or "{}") or {}).get("bot_id")
    except ValueError:
        bid = None
    from ..bots import MAIN_BOT

    return "bots" if bid and bid != MAIN_BOT else None


def _approvals(app: "App", off: list[str], why: str) -> int:
    n = 0
    for r in app.db.all("SELECT approval_id, tool, payload, session_id FROM approvals WHERE status='pending'"):
        m = approval_module(app, r)
        if m in off:
            app.sentinel.decide(r["approval_id"], "timed_out", by={"via": VIA, "module": m, "reason": why})
            n += 1
    return n


# ---------- 后台作业与定时任务 ----------
def _tasks(app: "App", off: list[str], why: str) -> int:
    return app.tasks.halt(off, why)


# ---------- 手机任务 ----------
_halters: dict[str, Callable[["App", str], int]] = {}


def register_halter(module: str, fn: Callable[["App", str], int]) -> None:
    """登记「关掉这个模块时停它正在跑和排队的东西」的函数：fn(app, why) 返回停了几件（手机代操在 App 装配时登记，这里不 import 它）；同名重复登记覆盖；没登记就当没有。"""
    _halters[module] = fn


def reset_halters() -> None:
    _halters.clear()


def _phone(app: "App", off: list[str], why: str) -> int:
    fn = _halters.get("phone_control")
    if "phone_control" not in off or fn is None:
        return 0
    return int(fn(app, why))


# ---------- 浏览器任务 ----------
def _browser(app: "App", off: list[str], why: str) -> int:
    if "browser" not in off:
        return 0
    mgr = getattr(app, "_browser_manager", None)
    if mgr is None:
        return 0
    live = [tid for tid, e in mgr.entries.items() if e.task.alive or (e.run and not e.run.done())]
    for tid in live:
        mgr.entries[tid].stop_why = why
        bg.spawn(mgr.stop(tid, by="module"), name="halt.browser_stop", quiet=True)
    return len(live)


# ---------- 工作流（含等确认的运行） ----------
def _workflows(app: "App", off: list[str], why: str) -> int:
    if "workflows" not in off or getattr(app, "workflows", None) is None:
        return 0
    try:
        asyncio.get_running_loop()
    except RuntimeError:  # 同步路径没有事件循环：只停，不起告知的协程
        return app.workflows.stop_all(why)
    return app.workflows.stop_all(why, tell=True)


# ---------- 动态在写的那一期 ----------
def _feed(app: "App", off: list[str], why: str) -> int:
    if "feed" not in off:
        return 0
    return int(app.feed.halt(why))


# ---------- 主动产出 ----------
def _proactive_work(app: "App", off: list[str], why: str) -> int:
    if "proactive" not in off or getattr(app, "proactive_work", None) is None:
        return 0
    return app.proactive_work.stop_for_module(why)


# ---------- 群里 Bot 的回合和排队投递 ----------
def _groups(app: "App", off: list[str], why: str) -> int:
    if "groups" not in off or getattr(app, "groups", None) is None:
        return 0
    n = 0
    for g in app.db.all("SELECT group_id FROM groups"):
        try:
            n += len(app.groups.stop(g["group_id"]))
        except KeyError:
            continue
    return n


# ---------- Bot 单聊里在跑的回合（连带它派出的子任务、后台命令、手机任务） ----------
def _bots(app: "App", off: list[str], why: str) -> int:
    if "bots" not in off:
        return 0
    from ..bots import MAIN_BOT

    n = 0
    for s in app.db.all("SELECT session_id, context FROM sessions WHERE context LIKE '%bot_id%' AND kind NOT IN ('group','group_member')"):
        try:
            bid = (json.loads(s["context"] or "{}") or {}).get("bot_id")
        except ValueError:
            continue
        if bid and bid != MAIN_BOT and app.agent.cancel(s["session_id"], how="host"):
            n += 1
    return n


# ---------- 用户目标正在跑的那一圈 ----------
def _goals(app: "App", off: list[str], why: str) -> int:
    if "goals" not in off or getattr(app, "loops", None) is None:
        return 0
    return app.loops.halt_user_rounds()


def _history_goals(app: "App", off: list[str], why: str) -> int:
    """从 AI 工具会话里拉进来的目标（T-110）：读取或目标关了，它们一并停下。"""
    if getattr(app, "loops", None) is None:
        return 0
    return app.loops.drop_unreadable()


