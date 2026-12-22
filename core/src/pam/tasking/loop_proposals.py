# 模型在对话里想给一件事开「持续推进」（goal.loop_start）：改成「提议 + 用户确认」（G-04，用户裁决；和 AGENTS.md 提议 mem/agents_proposals 同一个做法，B13）。
# loop_start 不再直接开：存成待确认的提议（kv），在主聊天出一张卡「我想让这件事一直在后台跟着做」，他点「开始」才真开（accept → tasking.loop_start 的 apply），
# 点「不用」就丢掉；没点的一直留着，不自己生效。已经开着的 loop 改设置 / 马上接着做不需要再问（开的那一下他已经确认过）。
# 用法：app.loop_proposals.propose(ctx, a, title)；.pending()；.accept(pid)；.dismiss(pid)；卡点了之后由 proactive_exits 经提议处理注册表（base.proposal_handlers）调到这里。
# 真开 loop 的动作在 tasking/loop_start.py，这里和 tools.goal 都去那里调，互不 import。
from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import TYPE_CHECKING

from ..store.db import new_id, now
from ..store.proposal_store import ProposalStore, StoredProposals

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB
    from .loop_start import LoopStart

log = logging.getLogger("pam.loop_proposals")
KV = "goal_loop.proposals"
KIND = "goal_loop_proposal"


def _describe(a: dict, title: str, zh: bool) -> str:
    done = "一直做下去，直到你喊停" if a.get("forever") else (a.get("done_when") or "")
    parts = [f"目标：{title}", f"做到：{done}" if done else ""]
    if a.get("every"):
        parts.append(f"节奏：{a['every']}")
    if a.get("until"):
        parts.append(f"最晚到：{a['until']}")
    if not zh:
        parts = [p.replace("目标：", "Goal: ").replace("做到：", "Until: ").replace("节奏：", "Pace: ").replace("最晚到：", "Until date: ") for p in parts]
    return "\n".join(p for p in parts if p)


class LoopProposals(StoredProposals):
    kind = KIND

    def __init__(self, app: "App", db: "DB", loop_start: "LoopStart"):
        self.app = app
        self.loop_start = loop_start
        self.store = ProposalStore(lambda _app: db.kv_get(KV), lambda _app, raw: db.kv_set(KV, raw), keep=30)
        self._tasks: set = set()

    def propose(self, ctx, a: dict, title: str) -> dict:
        """存提议并在主聊天出确认卡。同一个目标 / 同一个标题已经有在等的提议就复用那一条（不重复出卡）。返回 {id, item_id, reused}。"""
        key = a.get("goal_id") or (title or "").strip()
        for pending in self.pending():
            if pending.get("key") == key:
                return {"id": pending["id"], "item_id": pending.get("item_id"), "reused": True}
        zh = getattr(self.app.cfg, "language", "zh") != "en"
        prop = {"id": new_id("glp"), "key": key, "title": title, "args": {k: v for k, v in a.items() if v not in (None, "")}, "at": now(), "status": "pending",
                "goal_id": getattr(ctx, "goal_id", None), "session_id": getattr(ctx, "session_id", None)}
        items = self.store.load(self.app)
        exits = getattr(self.app, "proactive_exits", None)
        if exits is not None:
            card = exits.post(exit="one_step", own=True, kind=KIND, topic=f"loop {prop['id']}",
                              seen=("我想让这件事一直在后台一圈一圈地跟着做" if zh else "I'd like to keep working on this in the background, round after round"),
                              did=_describe(prop["args"], title, zh), button=("开始" if zh else "Start", "confirm"), dismiss="不用" if zh else "No thanks",
                              why=("你点开始才会开；随时能停" if zh else "Nothing starts until you tap Start; you can stop it any time"),
                              payload={"proposal_id": prop["id"]})
            prop["item_id"] = (card or {}).get("item_id")
        items.append(prop)
        self.store.save(self.app, items)
        return {"id": prop["id"], "item_id": prop.get("item_id"), "reused": False}

    def accept(self, proposal_id: str) -> dict | None:
        """用户点了开始：按存下的参数真开 loop。已处理过的提议返回 None；开不成（目标没了、排程不合法…）记成 failed 并返回 {error}。"""
        prop = self.get(proposal_id)
        if not prop or prop.get("status") != "pending":
            return None
        ctx = SimpleNamespace(goal_id=prop.get("goal_id"), session_id=prop.get("session_id") or self.app.session_store.main_session_id(), audience="chat", turn={})
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        coro = self.loop_start.apply(ctx, prop["args"])
        if loop is not None:  # act 在事件循环里：排成任务、做完回填；调用方不等（卡上「开始」点完就收起）
            task = loop.create_task(self._finish(proposal_id, coro))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            return {"pending": True}
        return self._settle(proposal_id, asyncio.run(coro))

    async def _finish(self, proposal_id: str, coro) -> None:
        try:
            out = await coro
        except Exception as e:  # noqa: BLE001  开不成记原因，不让卡上的点击报错
            out = {"error": str(e)}
        self._settle(proposal_id, out)

    def _settle(self, proposal_id: str, out: dict) -> dict:
        items = self.store.load(self.app)
        prop = next((x for x in items if x.get("id") == proposal_id), None)
        if prop is None:
            return out
        if out.get("error"):
            prop.update(status="failed", decided_at=now(), error=str(out["error"])[:300])
            log.warning("持续推进提议 %s 开不成：%s", proposal_id, out["error"])
            exits = getattr(self.app, "proactive_exits", None)
            if exits is not None and prop.get("item_id"):
                exits._set_run(prop["item_id"], "failed", str(out["error"])[:120])
        else:
            prop.update(status="accepted", decided_at=now(), goal_id_started=out.get("goal_id"))
            log.info("持续推进提议 %s 采纳：目标 %s 的 loop 开了", proposal_id, out.get("goal_id"))
        self.store.save(self.app, items)
        return out
