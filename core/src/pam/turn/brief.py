# 任务理解：每个会话的 brief:<session_id> 按输入消息编号存放，前台只显示有活动回合的条目。
# 模型调用 brief.write，用户通过 brief.get / brief.revise 查看或修改指定的一轮。
# 验证：在 core 下运行 pytest tests/test_brief.py。
from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Iterable
from typing import TYPE_CHECKING

from ..base import design, jsonx, locale as i18n
from ..store.db import new_id, now
from ..store.events import BRIEF_UPDATED
from ..base.rpc_base import Route, RpcError

if TYPE_CHECKING:
    from ..app import App
    from ..store.events import EventBus
    from ..store.db import DB
    from .turn_registry import TurnHandle

KINDS = ("dev", "research", "create", "ops", "other")
LISTS = ("deliverables", "acceptance", "constraints")
STATUS = ("active", "done")
TEXT = {
    "zh": {"none": "（无）", "goal": "目的", "deliverables": "交付物", "acceptance": "怎么算做完", "constraints": "约束", "assumptions": "我替他定的默认", "assumptions_user": "没说的按这个",
           "question": "还在等他回答", "revise": "按这个理解重新来：", "note": "补充", "kind": "类型"},
    "en": {"none": "(none)", "goal": "Goal", "deliverables": "Deliverables", "acceptance": "Done when", "constraints": "Constraints", "assumptions": "Defaults I chose", "assumptions_user": "Where unspecified",
           "question": "Waiting for the user on", "revise": "Redo it with this understanding:", "note": "Also", "kind": "Kind"},
}


def _pol(key: str, default):
    return design.policy("intent").get(key, default)


def _clip(v, cap: int) -> str:
    s = re.sub(r"\s+", " ", str(v or "")).strip()
    return s[:cap]


def _records(db, sid: str) -> dict[str, dict]:
    return json.loads(db.kv_get(f"brief:{sid}") or "{}")


def _save(db, sid: str, records: dict[str, dict]) -> None:
    db.kv_set(f"brief:{sid}", json.dumps(records, ensure_ascii=False) if records else None)


def discard_queued(db, inputs: Iterable[tuple[str, str]]) -> None:
    """和队列改写、撤回或遗忘共用同一笔事务，每个会话只读写一次。"""
    removed: dict[str, set[str]] = {}
    for sid, mid in inputs:
        removed.setdefault(sid, set()).add(mid)
    for sid, mids in removed.items():
        records = _records(db, sid)
        if mids.intersection(records):
            _save(db, sid, {mid: b for mid, b in records.items() if mid not in mids})


class Briefs:
    def __init__(self, app: "App", db: "DB", bus: "EventBus"):
        self.app = app
        self.db = db
        self.bus = bus

    def _lang(self) -> str:
        return i18n.effective(self.app)

    def _context(self, sid: str, input_id: str | None) -> dict | None:
        records = _records(self.db, sid)
        if input_id in records:
            return records[input_id]
        # 追问、重试和交回可延续上一件事，不能读到其他在跑或排队的理解。
        if len(records) == 1:
            mid, b = next(iter(records.items()))
            if resume := b.get("resume"):
                for slot in self.app.agent.turns.active_slots(sid):
                    if slot.input_message_id == mid:
                        return None
                    if slot.input_message_id == input_id and slot.run and slot.run["started_at"] <= resume["after"]:
                        return None  # 此轮在上轮收尾前已经开工，不能接走上轮的上下文。
                return b
        return None

    def _visible(self, sid: str):
        """按入场顺序把理解和仍在执行它的前台句柄配对。"""
        records = _records(self.db, sid)
        for slot in self.app.agent.turns.active_slots(sid):
            mid = slot.input_message_id
            if slot.visible and mid in records:
                yield slot.handle, {"input_message_id": mid, **records[mid]}

    def snapshot(self, sid: str) -> dict:
        return {"briefs": [{k: v for k, v in b.items() if k not in ("status", "resume")} for _, b in self._visible(sid)]}

    def _emit(self, sid: str) -> None:
        self.bus.emit(BRIEF_UPDATED, {"session_id": sid, **self.snapshot(sid)})

    def turn_started(self, sid: str, input_id: str) -> None:
        if input_id in _records(self.db, sid):
            self._emit(sid)

    def turn_ended(self, sid: str, input_id: str | None, status: str) -> None:
        records = _records(self.db, sid)
        b = records.get(input_id)
        if b is None:
            if len(records) == 1:
                mid, previous = next(iter(records.items()))
                if previous.get("resume", {}).get("delegated") and not self._delegated(sid, mid):
                    _save(self.db, sid, {})
            return
        retry = status not in ("done", "nothing_to_do", "cancelled")
        delegated = status in ("done", "nothing_to_do") and not b.get("question") and self._delegated(sid, input_id)
        if status == "cancelled" or not (retry or b.get("question") or delegated):
            del records[input_id]
        else:
            b["resume"] = {"after": now(), "delegated": delegated}
        _save(self.db, sid, records)
        self._emit(sid)

    def _delegated(self, sid: str, input_id: str) -> bool:
        # 子会话记的是父句柄的 turn_id，通过回合账本定位它对应的输入。
        child = self.db.one(
            "SELECT 1 FROM subagents a JOIN sessions s ON s.session_id=a.session_id "
            f"JOIN turns t ON t.turn_id={jsonx.sql_meta('s.context', '$.parent.turn_id')} AND t.session_id=a.parent_session_id "
            "WHERE a.parent_session_id=? AND a.status='running' AND t.input_message_id=? LIMIT 1", (sid, input_id))
        return bool(child or self.db.one("SELECT 1 FROM bg_procs WHERE session_id=? AND status='running' LIMIT 1", (sid,)))

    def normalize(self, a: dict) -> dict:
        """模型或端上交来的字段 -> 存储形状；不合法抛 ValueError（工具层把 message 交回模型）。"""
        cap_n, cap_c = int(_pol("brief.max_items", 8)), int(_pol("brief.item_max_chars", 200))
        goal = _clip(a.get("goal"), int(_pol("brief.goal_max_chars", 200)))
        if not goal:
            raise ValueError("goal 不能为空：一句话写他要的结果，用他自己的说法")
        kind = a.get("kind") or "other"
        if kind not in KINDS:
            raise ValueError(f"kind 必须是 {KINDS}")
        status = a.get("status") or "active"
        if status not in STATUS:
            raise ValueError(f"status 必须是 {STATUS}")
        out: dict = {"kind": kind, "goal": goal, "status": status}
        for k in LISTS:
            items = a.get(k) or []
            if isinstance(items, str):
                items = [items]
            if not isinstance(items, list):
                raise ValueError(f"{k} 是字符串数组")
            items = [x for x in (_clip(i, cap_c) for i in items) if x]
            if len(items) > cap_n:
                raise ValueError(f"{k} 最多 {cap_n} 条，合并相近的再写")
            out[k] = items
        asm = []
        for it in a.get("assumptions") or []:
            if isinstance(it, str):
                it = {"item": it, "default": ""}
            if not isinstance(it, dict):
                raise ValueError("assumptions 是 [{item, default}]")
            item, dft = _clip(it.get("item"), cap_c), _clip(it.get("default"), cap_c)
            if item:
                asm.append({"item": item, "default": dft})
        if len(asm) > cap_n:
            raise ValueError(f"assumptions 最多 {cap_n} 条")
        out["assumptions"] = asm
        q = _clip(a.get("question"), cap_c)
        if q:
            out["question"] = q
        return out

    def write(self, sid: str, a: dict, *, input_id: str, by: str = "familiar") -> dict:
        b = self.normalize(a)
        records = _records(self.db, sid)
        old = records.get(input_id, {})
        if old.get("by") == "user" and by != "user" and b["status"] != "done":
            raise ValueError("这一版是他刚在卡上改过的，这一轮照它做，不要重写；做完了可以只标 status=done")
        b.update(revision=old.get("revision", 0) + 1, updated_at=int(now() * 1000), by=by)
        if records:
            live = self.app.agent.turns.active_input_ids(sid) | self.app.agent.queue.waiting_ids(sid)
            records = {mid: rec for mid, rec in records.items() if mid in live and mid != input_id}
        if b["status"] == "active":
            records[input_id] = b
        _save(self.db, sid, records)
        if by != "user":  # 用户修订在新回合实际开始时才显示
            self._emit(sid)
        return b

    async def restart(self, sid: str, mid: str, text: str, meta: dict, handle: TurnHandle, revision: dict) -> dict:
        """修订有自己的输入，不能当成对并发回合审批的回答，也不抢占其他回合。"""
        from ..chat import user_input
        from ..chat.sessions import on_user_message

        prepared = user_input.prepare(text, via=user_input.TYPED, meta=meta)
        ag = self.app.agent
        if handle.cancelled or not ag.queue.preempt_handle(handle, how="interrupt"):
            raise RpcError("busy", "正在回复")
        for _ in range(int(_pol("revise.wait_steps", 100))):
            if handle not in ag.turns.active_handles(sid):
                break
            await asyncio.sleep(0.1)
        if handle in ag.turns.active_handles(sid):
            raise RpcError("busy", "正在回复")
        queued = ag.queue.draining() or ag.turns.active_count(sid) + ag.queue.startable_count(sid) >= ag.turns.limit(sid)
        delivery = "queue" if queued else "start"
        ack = {"delivery": delivery, "admission": delivery, "queued": queued}
        with self.db.write():
            ag.queue.intake(sid, prepared.text, prepared.meta, message_id=mid, queued=queued, ack=ack)
            self.write(sid, revision, input_id=mid, by="user")
        on_user_message(self.app, sid)
        ag.queue.open(sid)
        return {"session_id": sid, "message_id": mid, **ack, "user_text": prepared.text}

    def clear(self, sids: list[str]) -> None:
        for s in sids:
            self.db.kv_del(f"brief:{s}")

    def text(self, sid: str, input_id: str | None) -> str:
        """注入系统提示的那段：只有进行中的理解。"""
        T = TEXT["en" if self._lang() == "en" else "zh"]
        b = self._context(sid, input_id)
        if not b:
            return T["none"]
        lines = [f"- {T['kind']}：{b['kind']}", f"- {T['goal']}：{b['goal']}"]
        for k in LISTS:
            if b.get(k):
                lines.append(f"- {T[k]}：" + "；".join(b[k]))
        if b.get("assumptions"):
            lines.append(f"- {T['assumptions']}：" + "；".join(f"{x['item']}={x['default'] or '?'}" for x in b["assumptions"]))
        if b.get("question"):
            lines.append(f"- {T['question']}：{b['question']}")
        if b.get("by") == "user":
            lines.append("- （这一版是他自己改过的，以它为准）" if T is TEXT["zh"] else "- (The user edited this version; it wins.)")
        return "\n".join(lines)

    def handoff(self, sid: str, input_id: str | None) -> str:
        """派子 agent 时接在任务后面：父会话进行中的理解（目的、交付物、验收、约束、默认值），没有就空。"""
        b = self._context(sid, input_id)
        if not b:
            return ""
        en = self._lang() == "en"
        head = ("[The overall task this is part of. Stay within its constraints; your part only needs to cover what you were asked]" if en
                else "[这件事所属的整体任务。守住其中的约束；你只负责交给你的那部分]")
        return head + "\n" + self.text(sid, input_id)

    def revise_text(self, b: dict, note: str = "") -> str:
        """用户在卡上改过理解：发进会话的那条用户消息（历史里看得到他改了什么）。"""
        T = TEXT["en" if self._lang() == "en" else "zh"]
        lines = [T["revise"], f"{T['goal']}：{b['goal']}"]
        for k in LISTS:
            if b.get(k):
                lines.append(f"{T[k]}：" + "；".join(b[k]))
        if b.get("assumptions"):
            lines.append(f"{T['assumptions_user']}：" + "；".join(f"{x['item']}：{x['default']}" if x["default"] else x["item"] for x in b["assumptions"]))
        if note.strip():
            lines.append(f"{T['note']}：{note.strip()}")
        return "\n".join(lines)


# ---------- RPC ----------


def routes(app, rpc) -> "list[Route]":
    from ..guard.credentials import redact_all

    def _sid(p: dict) -> str:
        sid = p.get("session_id") or app.session_store.main_session_id()
        app.session_store.session(sid)  # 不存在 -> not_found
        return sid

    async def brief_get(p, conn):
        return app.briefs.snapshot(_sid(p))

    async def brief_revise(p, conn):
        """只打断卡片对应的前台回合，等它交还名额再独立开轮。"""
        sid = _sid(p)
        target = p.get("input_message_id")
        if not isinstance(target, str) or not target:
            raise RpcError("bad_request", "缺少输入消息编号")
        match = next(((h, b) for h, b in app.briefs._visible(sid) if b["input_message_id"] == target), None)
        if not match:
            raise RpcError("not_found", "这个会话没有进行中的任务理解")
        handle, old = match
        merged = {**{k: old.get(k) for k in ("kind", "goal", *LISTS, "assumptions")},
                  **{k: p[k] for k in ("goal", *LISTS, "assumptions") if k in p}}
        mid = new_id("msg")
        try:
            b = redact_all(app.briefs.normalize(merged))
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from e
        text = app.briefs.revise_text(b, str(p.get("note") or ""))
        return await rpc.route("chat.stream").fn({"session_id": sid, "text": text, "client_message_id": mid,
                                                  **({"client_tz": p["client_tz"]} if p.get("client_tz") else {})}, conn, revision=(handle, b))

    return [
        Route("brief.get", brief_get, owner="U13-agent-turn", kind="read"),
        Route("brief.revise", brief_revise, owner="U13-agent-turn", kind="write")]
