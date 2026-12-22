# 目标 loop 给端上的展示字段（goals.get / goals.list 的 loop.display；proto/CONTRACT.md「目标 loop」）：
# 三端原来各自从 status / running / held / next_run_at 里算「这一行写什么、能点什么、下次几点」，这里算一次，端上只照字段显示。
# 只给枚举和按用户时区算好的结构化值，不给句子（句子由端的界面文案表按枚举取）；状态词 status 沿用 loop 自己的（active / paused / stalled / failing / finished）。
from __future__ import annotations

from datetime import datetime, timedelta, tzinfo

STATES = ("off", "paused", "stalled", "failing", "bg_held", "running", "spend_held", "scheduled", "due", "waiting_new_data", "active")
TONES = ("ok", "warn", "bad", "none")
FINISH = ("done", "deadline", "goal_done", "stopped", "last_step_waiting", "last_step_taken", "last_step_declined")


def next_at(at_ms: int | None, tz: tzinfo, now_ms: int) -> dict | None:
    """下次运行：{at_ms, local_date: YYYY-MM-DD, local_time: HH:MM, day: today / tomorrow / later, due}；没有时间返回 None。
    due=true：已经过点（排着队，端上写「马上开始」）；日期时间按用户时区（tz）算。"""
    if not at_ms:
        return None
    d, n = datetime.fromtimestamp(at_ms / 1000, tz), datetime.fromtimestamp(now_ms / 1000, tz)
    day = "today" if d.date() == n.date() else "tomorrow" if d.date() == (n + timedelta(days=1)).date() else "later"
    return {"at_ms": int(at_ms), "local_date": d.strftime("%Y-%m-%d"), "local_time": d.strftime("%H:%M"), "day": day, "due": at_ms <= now_ms}


def finish_kind(loop: dict) -> str | None:
    """结束了的原因（status=finished 才有）：接过来的目标交出最后一步的按最后一步的状态，其余按 reason。"""
    if loop.get("status") != "finished":
        return None
    ls = loop.get("last_step")
    if isinstance(ls, dict) and ls.get("state") in ("waiting", "taken", "declined"):
        return "last_step_" + ls["state"]
    r = loop.get("reason")
    return r if r in ("done", "deadline", "goal_done") else "stopped"


def display(loop: dict, tz: tzinfo, now_ms: int) -> dict:
    """loop（loops.view 转毫秒后的那份）的展示字段。state 的先后和三端原来的「状态行」一致：停着的先说，其次后台已暂停、正在做、云端用量到顶、有下次时间、在等新内容。"""
    status = str(loop.get("status") or "")
    on = status != "finished"
    nxt = next_at(loop.get("next_run_at"), tz, now_ms) if status == "active" else None
    if not on:
        state = "off"
    elif status in ("paused", "stalled", "failing"):
        state = status
    elif loop.get("bg_paused"):
        state = "bg_held"
    elif loop.get("running"):
        state = "running"
    elif loop.get("held") == "spend":
        state = "spend_held"
    elif nxt:
        state = "due" if nxt["due"] else "scheduled"
    elif loop.get("waiting_for") == "new_data":
        state = "waiting_new_data"
    else:
        state = "active"
    ls = loop.get("last_step")
    return {"on": on, "state": state, "tone": {"failing": "bad", "stalled": "warn", "active": "ok"}.get(status, "none"),
            "can_resume": status in ("paused", "stalled", "failing"), "can_run_now": status == "active" and not loop.get("running"),
            "next": nxt, "finish": finish_kind(loop), "waiting_you": isinstance(ls, dict) and ls.get("state") == "waiting",
            "waiting_confirm": bool(loop.get("awaiting_confirm"))}
