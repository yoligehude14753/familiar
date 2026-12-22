# proactivity / task / approval 工具：主动消息的候选与设置、办好的事、审批卡的回复。（X35 拆分，纯搬家）
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import TYPE_CHECKING

from ...initiative import proactive_ledger as ledger
from ...initiative import proactive_settings as ps
from ...turn import reply_tools
from ...store.db import now
from ...base.tool_api import Action, ToolContext, action_tool
from .. import ToolRegistry, source_error
from .._schema import INT, STR

if TYPE_CHECKING:
    from ...app import App
    from ...base.tool_api import ToolContext
    from .. import ToolRegistry


U = frozenset({"chat", "side", "delivery"})  # 读类
CS = frozenset({"chat", "side"})  # 写类 / 只在用户对话里
BOOL = {"type": "boolean"}


def fmt_time(app: "App", t: float | None) -> str | None:
    return datetime.fromtimestamp(t, ps.tz(app)).isoformat(timespec="minutes") if t else None


async def _pro_read(app: "App", ctx: "ToolContext", a: dict) -> dict:
    """候选（排着或在做的主动工作单）、在等的（held 到 revisit_at）、最近的投递记录。"""
    lim = max(1, min(int(a.get("limit") or 10), 50))
    cands = [w for st in ("queued", "running") for w in app.proactive.list_work(st, lim) if w.get("feedback") not in ("irrelevant", "never")]
    held = app.db.all("SELECT item_key, reason, revisit_at, category FROM proactive_log l WHERE outcome='held' AND revisit_at>?"
                      " AND id=(SELECT MAX(id) FROM proactive_log WHERE item_key=l.item_key) ORDER BY revisit_at LIMIT ?", (now(), lim))
    recent = app.db.all("SELECT item_key, outcome, reason, category, message_id, feedback, created_at FROM proactive_log"
                        " WHERE outcome IN ('delivered','dropped','nothing_to_do','silenced','failed') ORDER BY id DESC LIMIT ?", (lim,))
    return {"candidates": [{"key": f"work:{w['work_id']}", "source": w["kind"], "category": "W", "title": w["topic"], "detail": str(w["brief"].get("ask") or w["summary"] or "")[:300]}
                           for w in cands[:lim]],
            "waiting": [{"key": r["item_key"], "reason": r["reason"], "category": r["category"], "revisit_at": fmt_time(app, r["revisit_at"])} for r in held],
            "recent": [{"key": r["item_key"], "outcome": r["outcome"], "reason": (r["reason"] or "")[:200], "category": r["category"],
                        "message_id": r["message_id"], "feedback": r["feedback"], "at": fmt_time(app, r["created_at"])} for r in recent]}


async def _pro_select(app: "App", ctx: "ToolContext", a: dict) -> dict:
    """只支持 drop：没有“指定某条现在就发”的接口（要不要发、什么时候发由主动判断按设置和时段自己定）。
    drop = 排着的工作单标成不相关（forever=true 标成这类以后不用管）并记一条 dropped / silenced。"""
    key, dec = str(a.get("key") or "").strip(), str(a.get("decision") or "drop")
    if dec != "drop":
        return {"error": "现在只能 drop：要不要发、什么时候发由主动推送按设置和时段自己定"}
    if not key:
        return {"error": "缺少 key（proactivity.read 返回的候选 key）"}
    if err := source_error(app, ctx, "proactivity.select", "丢掉主动消息的候选"):
        return {"error": err}
    forever = a.get("forever") is True
    if key.startswith("work:"):
        try:
            w = app.proactive.get_work(key[5:])
        except KeyError:
            return {"error": "没有这个主动消息候选：先用 proactivity.read 查看 key"}
        app.proactive.feedback(w["work_id"], "never" if forever else "irrelevant")
        cand = {"key": key, "category": "W", "fp": w["fp"], "fp_text": w["topic"]}
    else:
        row = app.db.one("SELECT category, fp, fp_text FROM proactive_log WHERE item_key=? ORDER BY id DESC LIMIT 1", (key,))
        if row is None:
            return {"error": "没有这个主动消息候选：先用 proactivity.read 查看 key"}
        cand = {"key": key, **row}
    outcome = "silenced" if forever else "dropped"
    ledger.log_outcome(app, "manual", cand, outcome, str(a.get("reason") or "用户在聊天里要求不发")[:500])
    return {"key": key, "outcome": outcome}


def register(reg: ToolRegistry) -> None:
    T = reg.register
    T(action_tool("proactivity", "主动消息：看候选和记录、丢掉不该发的、读改设置。", {
        "read": Action(_pro_read, {"limit": INT}, description="看主动消息的当前候选（还没发的）、在等时机的、最近发过和丢掉的记录。", audiences=U),
        "select": Action(_pro_select, {"key": STR, "decision": {"type": "string", "enum": ["drop"]}, "forever": BOOL, "reason": STR}, ["key"],
                         description="丢掉 read 列出的某条候选：key 用 read 返回的；forever=true 这条以后也不再评。现在只能 drop，发不发、何时发由调度决定。",
                         audiences=CS),
        "settings": Action(ps._tool, ps.tool_params(), description=ps.TOOL_DESC, audiences=frozenset({"chat"})),
        # 他在聊天里回卡上的事：由模型判断后调（和点按钮同一个 accept / decline，reply_tools）；只在有等他拍板的卡时下发
        **{k: replace(v, audiences=CS) for k, v in reply_tools.CARD_ACTIONS.items()},
    }, summary="主动消息：看候选与发送记录、丢掉某条、读改总开关/暂停/什么算值得说/安静时段；他回了卡上的事就确认 / 收起那张卡", read_only=("read",), approval="never"))
    T(action_tool("task", "Familiar 为他开着的事（卡、后台在办的、在跟的、目标）：他说办好了就收掉；他要做完告诉他就记下来。", {
        "mark_done": replace(reply_tools.MARK_DONE, audiences=CS),
        "tell_me": replace(reply_tools.TELL_ME, audiences=CS),
    }, summary="他说事情已经办好了：记已办成，并收掉 Familiar 为这件事开着的卡 / 后台在办的 / 在跟的；他要「做完告诉我」：记下来，做完推给他", approval="never"))
    T(action_tool("approval", "在等用户确认的审批卡：用户点了按钮或在卡出来之后说了话，据此批准 / 拒绝。", {
        "decide": replace(reply_tools.APPROVAL_DECIDE, audiences=CS),
    }, summary="审批卡：用户点了卡上的按钮、或在卡出来之后说了话，据此批准或拒绝这张卡", approval="never"))
