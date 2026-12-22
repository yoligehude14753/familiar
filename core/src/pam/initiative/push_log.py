# 主动消息记账里「克制」要用的一小块（从 proactive_ledger 拆出）：写一条 proactive_log、已发消息的反馈信号、连续没理会的条数。
# 只依赖 quiet_hours 与 store.db，不导入 proactive_settings / proactive_ledger；proactive_ledger 保留原名转手导出。
from __future__ import annotations

from typing import TYPE_CHECKING

from . import quiet_hours as ps
from ..store.db import now

if TYPE_CHECKING:
    from ..app import App

MINIMAL = "proactive.minimal"  # 旧库里留着的 minimal 记录：读到就清掉


def log_outcome(app: "App", run_id: str | None, cand: dict | str | None, outcome: str, reason: str = "", priority: str | None = None, message_id: str | None = None,
                revisit_at: float | None = None, category: str | None = None) -> None:
    c = cand if isinstance(cand, dict) else {"key": cand}
    with app.db.write() as cx:
        cx.execute("INSERT INTO proactive_log(run_id,item_key,outcome,priority,reason,message_id,revisit_at,created_at,category,fp,fp_text) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                   (run_id, c.get("key"), outcome, priority, reason[:500], message_id, revisit_at, now(), category or c.get("category"), c.get("fp"), c.get("fp_text")))


def signal(app: "App", row: dict) -> str:
    """一条已发主动消息的信号：pos（回复 / 正向表情）、neg（👎 类）、ignored（ignored_hours 内没回也没正向表情）、pending（还没到时候）。"""
    p = ps.pol()
    fbk = (row.get("feedback") or "").strip()
    if fbk and fbk in p.get("backoff.negative_emoji", ["👎"]):
        return "neg"
    if fbk and fbk in p.get("backoff.positive_emoji", ["❤️", "👍"]):
        return "pos"
    hrs = float(p.get("backoff.ignored_hours", 24))
    mid, t0 = row.get("message_id"), row["created_at"]
    if mid:
        m = app.db.one("SELECT session_id FROM messages WHERE message_id=?", (mid,))
        if m and app.db.one("SELECT 1 AS x FROM messages WHERE session_id=? AND role='user' AND created_at>? AND created_at<=? AND (NOT json_valid(meta) OR COALESCE(json_extract(meta,'$.hidden'),0)=0) LIMIT 1",
                            (m["session_id"], t0, t0 + hrs * 3600)):
            return "pos"
    return "ignored" if now() - t0 > hrs * 3600 else "pending"


def feedback_state(app: "App") -> dict:
    """从新到旧数已发主动消息的连续忽略（👎 也算），遇到正向信号停。streak 只是事实，不据此压候选：沉默不算拒绝（用户 11-13）。
    minimal_until 恒为 0（旧库里的 minimal 记录读到就清）：设置接口已经不再返回 quiet_down_until，这个键只为老调用方的老代码不炸。
    测试注入的事件做出的卡（消息 meta.test）不算他的反应。"""
    rows = app.db.all("SELECT l.id, l.message_id, l.feedback, l.created_at FROM proactive_log l WHERE l.outcome='delivered' AND l.item_key LIKE 'msg:%'"
                      " AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.message_id=l.message_id AND m.meta LIKE '%\"test\": true%') ORDER BY l.id DESC LIMIT 20")
    streak = 0
    for r in rows:
        s = signal(app, r)
        if s == "pending":
            continue
        if s == "pos":
            break
        streak += 1
    db = app.db
    if db.kv_get(MINIMAL):
        db.kv_set(MINIMAL, None)
    return {"streak": streak, "minimal_until": 0.0}
