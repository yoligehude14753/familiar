# 发起方表（docs/design/background-auth.md）：一轮回合 / 一件手机任务是谁发起的 → 并发四档里的哪一档、有没有人在场。
# 「后台」只在这里划一次：模型门排队（model_gate.turn_priority）、手机任务让路（phone_tasks.background）、审批出不出卡（sentinel.gate）、
# 主聊天收哪些来源的卡（sentinel.for_session / view）都读这一张表，不各自列来源。
#   六档（pam-muse-ref SCHED-IDLE.md「谁在等，就按谁排」）：用户当面档 USER > 交办档 DELEGATED > 到点档 SCHEDULED > 事件触发档 EVENT
#     > 目标档 GOAL > 闲时档 IDLE；表里没有的按到点档。IDLE 是 IDLE 的旧名，照旧能用。
#   「交办」是你这一次明确叫 Familiar 去办的一件事（jobs/delegation.py）；「交办档」是排多前的那一档，装着所有交办外加提醒这一个例外。文档与注释里一律用档位名，不写数字。
#   没人在场（原则 23、DEC-03）：定时任务、目标持续推进、主动核实和动手、主动投递、事件触发，以及它们派出的子任务——
#     有长期授权的照授权做（R3-21），没有的不出审批卡，做到差一步交回；用户自己建的定时任务例外，照常出卡（DEC-10）。
from __future__ import annotations

import contextvars
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..store.db import DB

USER, DELEGATED, SCHEDULED, EVENT, GOAL, IDLE = 0, 1, 2, 3, 4, 5
# 主动消息链路的模型门档位（用户 11-13「系统的或者说 app 主动发起的任务优先级都低，都低于用户的，在 3 以下」）：
# 强信号的判断（别人发来的消息、订单、日程、他的反应）、它引出的工作单、发给他的投递回合，以及这些回合派出去的子任务 / 手机 / 浏览器，
# 整条都排第 3 档——系统发起的事里最靠前，但永远在用户当面档和交办档后面；中途不掉回事件 / 闲时档。
# 来源表 TIER 里 "proactive" / "proactive_work" 仍是闲时档（手机让路、审批出卡按来源判，不跟着升）：链路上的调用处显式传这一档。
PROACTIVE = SCHEDULED

TIER: dict[str, int] = {
    # 用户当面：主聊天 / 旁聊 / 语音 / 动态线程里他发的话，上传、产物、灵感里他点的
    "chat": USER, "feed": USER, "user": USER, "upload": USER, "artifact": USER, "inspiration": USER,
    # 交办档：他点了「好，去办」（card_confirm）/「就这么办」（idea）的那一件，以及交办的后续——手机任务做完交回的那一轮、清单续跑（他说的事还没做完）、工作流做完交回
    "handoff": DELEGATED, "todo": DELEGATED,
    "workflow_done": DELEGATED, "idea": DELEGATED, "card_confirm": DELEGATED,
    # 定时任务、目标持续推进、事件触发、工作流
    "schedule": SCHEDULED, "hook": SCHEDULED, "workflow": SCHEDULED, "comm": SCHEDULED,
    # Familiar 自己起的：主动投递、主动产出（核实、动手）
    "proactive": IDLE, "proactive_work": IDLE,
}
INHERIT = frozenset({"subagent"})  # 子任务跟着发起它的那一轮（档位见 model_gate.turn_priority，在不在场见 UNATTENDED）
# 没人在场的来源；schedule 里用户自己建的定时任务除外（attended_job）
UNATTENDED_ORIGINS = frozenset({"schedule", "hook", "proactive", "proactive_work"})
# 主要聊天另收这些来源的卡（结果本来就回主聊天）；其余卡留在发起它的会话
MAIN_CARD_ORIGINS = ("schedule", "idea", "feed", "proactive")

# 持有 Owner 前台让路权的来源（W2-T2/W2-T3 契约）：只有用户当面发起、且确实需要前台让路的来源算；
# participant / comm / comm_idle / hook / schedule / subagent / workflow / proactive* / inspiration 都不算。
GATE_ORIGINS = frozenset({"chat", "side", "user", "upload", "artifact", "card_confirm", "feed", "idea"})


def holds_owner_gate(origin: str | None) -> bool:
    """这个来源的可见回合是否持有 Owner 前台让路权（Agent.user_turn_active / 后台让路 / 模型门共用）。"""
    return (origin or "chat") in GATE_ORIGINS

# 这一段（一轮回合和它派出去的子任务、管线步骤）是不是没人在场：Agent.run_turn 在自己的 task 里设，子任务的 task 从这里继承
UNATTENDED: contextvars.ContextVar[bool] = contextvars.ContextVar("pam_unattended", default=False)


def tier(origin: str | None) -> int:
    return TIER.get(origin or "chat", SCHEDULED)


def handoff_tier(dispatched: "list[int | None]") -> int:
    """交回回合（子任务 / 后台命令 / 手机任务 / 工作流做完交回发起的对话）排哪档：谁派的跟谁（用户 11-13 拍板）。
    dispatched：这一批每件结果派出时那一轮的档。用户本人或用户交办派的（1、2 档）→ 交办；系统 / 主动链路派的（3 档及以下）→ 第 3 档。
    一批里混着两种取最高优先（数字最小），上限交办（交回本身不算当面）。没记档位的旧结果按交办（不降档）。"""
    each = [DELEGATED if t is None or t <= DELEGATED else PROACTIVE for t in dispatched] or [DELEGATED]
    return min(each)


def background(origin: str | None) -> bool:
    """手机任务让路认的「后台」：定时任务和目标推进档及以下（用户建的定时任务也让路，DEC-43 改写）。"""
    return tier(origin) >= SCHEDULED


def attended_job(db: "DB | None", job_id: str | None) -> bool:
    """用户自己建的定时任务（tasks.created_by=user）：要批准时照常出卡（DEC-10）。Familiar 自建的跟进、系统作业不算。"""
    if db is None or not job_id:
        return False
    try:
        row = db.one("SELECT created_by FROM tasks WHERE job_id=?", (job_id,))
    except Exception:  # noqa: BLE001  查不到按没人在场算（不出卡比出一张没人看的卡安全）
        return False
    return bool(row) and (row.get("created_by") or "user") == "user"


def unattended(ctx: Any, db: "DB | None" = None) -> bool:
    """这次调用是不是没人在场。ctx：ToolContext（或带 origin / job_id / unattended 的同形对象）。"""
    if getattr(ctx, "unattended", False):
        return True
    origin = getattr(ctx, "origin", None) or "chat"
    if origin in INHERIT or origin == "workflow":
        return UNATTENDED.get()
    if origin not in UNATTENDED_ORIGINS:
        return False
    return not (origin == "schedule" and attended_job(db, getattr(ctx, "job_id", None)))
