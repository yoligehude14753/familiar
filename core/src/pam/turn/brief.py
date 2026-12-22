# 任务理解（docs/design/intent.md）：主 agent 用 brief.write 把用户这句话整理成目的 / 交付物 / 验收 / 约束 / 默认值，存 kv `brief:<session_id>`，
# 每轮注入这个会话的系统提示；用户的原话照常入库，不被改写。
# 端上只在这件事正在做的那一轮里显示一条可改的「正在按这个理解做：…」（shown）：回合结束就没有，存着的理解照样注入后面的回合。
# 用法：app.briefs.write(sid, args)；app.briefs.shown(sid)；app.briefs.text(sid)；app.briefs.handoff(sid)（派子 agent 时带上）；RPC brief.get / brief.revise
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import TYPE_CHECKING

from ..base import design, locale as i18n
from ..store.db import new_id, now
from ..store.events import BRIEF_UPDATED
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App
    from ..store.events import EventBus
    from ..store.db import DB

log = logging.getLogger("pam.brief")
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


class Briefs:
    def __init__(self, app: "App", db: "DB", bus: "EventBus"):
        self.app = app
        self.db = db
        self.bus = bus

    def _lang(self) -> str:
        return i18n.effective(self.app)

    def get(self, sid: str) -> dict | None:
        raw = self.db.kv_get(f"brief:{sid}")
        return json.loads(raw) if raw else None

    def _save(self, sid: str, b: dict | None) -> None:
        self.db.kv_set(f"brief:{sid}", json.dumps(b, ensure_ascii=False) if b else None)
        self._emit(sid)

    def _emit(self, sid: str, shown: bool = True) -> None:
        self.bus.emit(BRIEF_UPDATED, {"session_id": sid, "brief": self.shown(sid) if shown else None})

    def shown(self, sid: str) -> dict | None:
        """给端上显示的：只有这件事此刻正在做才有，端上只管有没有。
        「正在做」= 写下这份理解的那一轮还在跑（input_message_id 是那一轮的输入，agent.working_on）。回合结束（做完、被停下、出错）、
        他又说了下一句而新的理解还没写出来、模型标了 done，都是 null。库里留着的旧记录不用清：没有回合在跑就不显示。"""
        b = self.get(sid)
        if not b or b.get("status") != "active" or not self.app.agent.working_on(sid, b.get("input_message_id")):
            return None
        return {k: b[k] for k in ("kind", "goal", "deliverables", "acceptance", "constraints", "assumptions", "question", "revision", "updated_at", "by") if k in b}

    def turn_started(self, sid: str) -> None:
        """回合的输入入库后（agent._save_input）：这一轮就是按卡上改过的理解重来的那一轮（brief.revise 先存理解、再发这条输入），条跟着亮起来。
        别的回合开工时还没有为它写的理解，不发。"""
        if self.shown(sid):
            self._emit(sid)

    def turn_ended(self, sid: str, ids: list[str], status: str = "done") -> None:
        """回合结束（agent.run_turn 收尾，ids = 这一轮的消息）：为这一轮亮着的条收起。
        这件事结束了（这一轮做完 / 被停下，没在等他回答，派出去的子任务、后台命令也都回来了）就标 done，不再注入后面的回合（G-D10-12）；
        还有派出去的没回来就记 delegated，等交回的那一轮结束再判断（交回时按这份理解取舍）。出错、步数用完的留着：他多半会重试或说「继续」。"""
        b = self.get(sid)
        if not b or b.get("status") != "active":
            return
        mine = b.get("input_message_id") in ids
        if mine:
            self._emit(sid, shown=False)
        if not (mine or b.get("delegated")) or status not in ("done", "nothing_to_do", "cancelled") or b.get("question"):
            return
        if self._delegated(sid):
            if not b.get("delegated"):
                self.db.kv_set(f"brief:{sid}", json.dumps({**b, "delegated": True}, ensure_ascii=False))
            return
        b.pop("delegated", None)
        self.db.kv_set(f"brief:{sid}", json.dumps({**b, "status": "done"}, ensure_ascii=False))

    def _delegated(self, sid: str) -> bool:
        return bool(self.db.one("SELECT 1 FROM subagents WHERE parent_session_id=? AND status='running' LIMIT 1", (sid,))
                    or self.db.one("SELECT 1 FROM bg_procs WHERE session_id=? AND status='running' LIMIT 1", (sid,)))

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

    def write(self, sid: str, a: dict, *, by: str = "familiar", input_id: str | None = None) -> dict:
        b = self.normalize(a)
        old = self.get(sid) or {}
        if by != "user" and old.get("by") == "user" and old.get("status") == "active" and input_id and old.get("input_message_id") == input_id:
            # 他刚在卡上改过、按它重来的这一轮：模型不能盖掉他的版本（G-D10-14），只能标做完
            if b["status"] != "done":
                raise ValueError("这一版是他刚在卡上改过的，这一轮照它做，不要重写；做完了可以只标 status=done")
            b = {**{k: v for k, v in old.items() if k not in ("revision", "updated_at", "by", "input_message_id")}, "status": "done"}
            by = "user"
        b.update(revision=int(old.get("revision") or 0) + 1, updated_at=int(now() * 1000), by=by,
                 input_message_id=input_id or old.get("input_message_id"))
        self._save(sid, b)
        return b

    def clear(self, sids: list[str]) -> None:
        for s in sids:
            self.db.kv_del(f"brief:{s}")

    def text(self, sid: str) -> str:
        """注入系统提示的那段：只有进行中的理解。"""
        T = TEXT["en" if self._lang() == "en" else "zh"]
        b = self.get(sid)
        if not b or b.get("status") != "active":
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

    def handoff(self, sid: str) -> str:
        """派子 agent 时接在任务后面：父会话进行中的理解（目的、交付物、验收、约束、默认值），没有就空。"""
        b = self.get(sid)
        if not b or b.get("status") != "active":
            return ""
        en = self._lang() == "en"
        head = ("[The overall task this is part of. Stay within its constraints; your part only needs to cover what you were asked]" if en
                else "[这件事所属的整体任务。守住其中的约束；你只负责交给你的那部分]")
        return head + "\n" + self.text(sid)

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
    from ..base.rpc_base import RpcError
    from ..chat.user_input import check_chat_text

    def _sid(p: dict) -> str:
        sid = p.get("session_id") or app.session_store.main_session_id()
        app.session_store.session(sid)  # 不存在 -> not_found
        return sid

    async def brief_get(p, conn):
        return {"brief": app.briefs.shown(_sid(p))}

    async def brief_revise(p, conn):
        """理解条「打断」（DEC-123，N-D01-08/09）：只停正在跑的这一轮（不写停止汇报、派出去的子任务和后台命令不动），
        等旧的那一轮收尾了才把改过的理解存成用户版（by=user），再把「按这个理解重新来」作为用户消息发进会话（同 chat.stream）。
        停不下来（busy）或发不出去：理解回到改之前，库里不留已存未发的用户版（G-D10-13）。
        理解记在将要发出的那条消息名下（mid）：新一轮开工时条重新亮起来（turn_started）。"""
        sid = _sid(p)
        old = app.briefs.get(sid)
        if not old or old.get("status") != "active":
            raise RpcError("not_found", "这个会话没有进行中的任务理解")
        merged = {**{k: old.get(k) for k in ("kind", "goal", *LISTS, "assumptions")},
                  **{k: p[k] for k in ("goal", *LISTS, "assumptions") if k in p}}
        mid = new_id("msg")
        try:
            b = {**old, **app.briefs.normalize(merged)}
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from e
        text = app.briefs.revise_text(b, str(p.get("note") or ""))
        check_chat_text(text)
        before = app.db.kv_get(f"brief:{sid}")
        ag = app.agent
        if ag.busy(sid):
            ag.cancel(sid, how="interrupt")
            for _ in range(int(_pol("revise.wait_steps", 100))):  # 停下要等回合收尾，最多约 10 s
                if not ag.busy(sid):
                    break
                await asyncio.sleep(0.1)
            if ag.busy(sid):
                raise RpcError("busy", "正在回复")
        app.briefs.write(sid, {**merged, "status": "active"}, by="user", input_id=mid)
        try:
            r = await rpc.route("chat.stream").fn({"session_id": sid, "text": text, "client_message_id": mid, **({"client_tz": p["client_tz"]} if p.get("client_tz") else {})}, conn)
        except BaseException:
            app.db.kv_set(f"brief:{sid}", before)
            app.briefs._emit(sid)
            raise
        return {**r, "user_text": text}

    return [
        Route("brief.get", brief_get, owner="U13-agent-turn", kind="read"),
        Route("brief.revise", brief_revise, owner="U13-agent-turn", kind="write")]
