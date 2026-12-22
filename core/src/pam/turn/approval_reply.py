# 出卡契约：这一轮还在等他确认的审批卡，收尾时跟着这一轮的回复一起交出去（CORE-EVIDENCE-A7 / V2-P01）。
#
# 改动前的事实：审批卡只活在 approvals 表里，端靠 approval.requested 事件和 approvals.list 自己画；回复正文与
# presentations 里都没有它。模型没写出正文（这一步全花在等卡上）时，这一轮就只剩一条空回复，卡也在
# sentinel.end_turn 里按「等它的那次调用已经随回合结束消失」作废 —— 用户看不到卡、也点不到。
# action_policy.md 要求的「调那个动作，让运行时出卡」与 presentations.md 讲的「卡只能由工具生成、把 embed_token
# 写进回复」之间，正好空出这一格：谁负责把审批卡挂到这一轮消息上。
#
# 这里补的就是那一格，三件事一起做（agent 收尾时调 adopt，句子由 agent 补进正文）：
#   ① approvals.message_id 指到这条回复上：卡跟着消息走，不再只挂在发起调用的那一步上；
#   ② detached=1：这张卡活过这一轮（sentinel.end_turn 不收它，会话状态继续亮「等你确认」）。他之后点批准，
#      Tasks.resume_approved 经 sentinel.resumable（detached=1 正是它认的两种之一）照原调用接着做，不是死卡；
#   ③ 重推一次 approval.requested：开着的端把卡换到新位置，不用等刷新。
# 判据 / 措辞都不在这里：这一句只按卡的结构（kind）说「还没…等你确认」，不写工具名、不写内部字段。
from __future__ import annotations

import json
from typing import TYPE_CHECKING

from ..store.events import APPROVAL_REQUESTED

if TYPE_CHECKING:
    from ..app import App

# 卡的类型 → 这一句（卡上写的是「一封邮件 / 一笔付款 / 一条命令」，这里照同一档说，不认工具名）
LINES = {"send": "还没发出去，等你确认。", "payment": "还没付，等你确认。", "danger": "这条还没执行，等你确认。",
         "module": "这项改动还没生效，等你确认。", "device": "这台设备还没动，等你确认。"}
DEFAULT_LINE = "还没做，等你确认。"
SAID = "等你确认"  # 正文里已经有这一句（模型自己说了）：不重复补


def card_of(row: dict) -> dict:
    try:
        return json.loads(row.get("card") or "{}")
    except ValueError:
        return {}


def pending(app: "App", *, session_id: str | None, turn_id: str | None) -> list[dict]:
    """这一轮建出来、还在等他确认、而且他点批准之后 Core 能照原调用接着做的卡。
    只认工具循环自己送审的那一类（executor=core、execution_state=pending、有 source_session_id、waiter 是 turn）：
    付款 / 手机 / 浏览器 / 工作流这些卡由各自的任务协程在等，不归这里；已留成「待你批准」的（later.parked_at）本来就
    活过这一轮，也不动。别的卡照原样随回合结束收口（sentinel.end_turn），免得把「批了也不会执行」的卡留成死卡。"""
    if not session_id or not turn_id:
        return []
    rows = app.db.all("SELECT * FROM approvals WHERE session_id=? AND turn_id=? AND status='pending' AND audit=0"
                      " AND executor='core' AND execution_state='pending' AND source_session_id IS NOT NULL"
                      " AND (later IS NULL OR json_extract(later,'$.parked_at') IS NULL) ORDER BY created_at, rowid",
                      (session_id, turn_id))
    return [r for r in rows if app.sentinel.waiter_of(r)["kind"] == "turn"]


def for_message(app: "App", message_id: str | None) -> list[dict]:
    """挂在这条消息上的审批卡（待批与已决定的都算）：端 / 评测按消息读卡走这一个口，不各写一条 SQL。"""
    if not message_id:
        return []
    return app.db.all("SELECT * FROM approvals WHERE message_id=? AND audit=0 ORDER BY created_at, rowid", (message_id,))


def line(rows: list[dict]) -> str:
    """该补在正文里的那一句：按卡的类型说「还没…等你确认」；一轮里有几种类型就一行一种，不重复。"""
    out: list[str] = []
    for kind in dict.fromkeys(str(card_of(r).get("kind") or "") for r in rows):
        text = LINES.get(kind, DEFAULT_LINE)
        if text not in out:
            out.append(text)
    return "\n".join(out)


def said(text: str) -> bool:
    """这一句是不是已经在这条回复里了：模型自己说过就不再补第二遍（只认这一句，不猜别的说法）。"""
    return SAID in (text or "")


def adopt(app: "App", *, session_id: str | None, turn_id: str | None, message_id: str | None) -> list[str]:
    """把这一轮的待批卡挂到 message_id 这条回复上并让它活过这一轮；返回挂上的 approval_id（没有可挂的返回 []）。"""
    rows = pending(app, session_id=session_id, turn_id=turn_id)
    if not rows or not message_id:
        return []
    out: list[str] = []
    for row in rows:
        # 这一下之前刚被批 / 被作废：卡已经有结果，不往回挂钩（approvals 的写归 sentinel，见 attach_to_message）
        if not app.sentinel.attach_to_message(row["approval_id"], message_id):
            continue
        fresh = app.db.one("SELECT * FROM approvals WHERE approval_id=?", (row["approval_id"],))
        if fresh is None:
            continue
        app.bus.emit(APPROVAL_REQUESTED, {**app.sentinel.view(fresh), "tool": fresh["tool"], "payload": json.loads(fresh["payload"] or "{}"),
                                          "scope": json.loads(fresh["scope"] or "{}")})
        out.append(fresh["approval_id"])
    return out
