# 暂存副作用的落盘与接受（W2，同意分级）：这一轮他的话只够「听方案」时，goal.create / cron.add 这类会长期留着的动作不执行，
# 而是存成一条**提议**（kv，和 tasking/loop_proposals.py 同一套 StoredProposals 结构）+ 他聊天里的一张确认卡。
# 他点卡（或下一轮说「就按这个建」）才回放原来那次调用；点「先不」就丢掉；没点的一直留着，不自己生效。
#
# 为什么不是「先存下来、过一会自动生效」：同意分级的语义是**没得到同意就不落库**，自动生效等于绕开它（R2 §9.2「不能自我确认」）。
#
# 回放的 ctx 在这里现造（不带提议时那一轮的任何状态）：带着旧 turn 的 outside_read / audience 执行会绕过 strict 档
# （tools.__init__._source_check），也会让「本轮已收尾」这类闸误伤。唯一要带的是「这是点卡来的」这一个回执标记，
# turn/consent.py 认它（rule=receipt），于是同一次回放不会再被自己拦一遍。
#
# 用法：tools.stage() 里 app.intents.propose(...)；卡点了之后由 proactive_exits 经提议处理注册表（base.proposal_handlers）调 accept / dismiss。
# 装配：entry/app_wiring.build_proposals（app.intents，登记进 proposal_handlers）。
from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING

from ..base.tool_api import ALLOW_ALL, NO_TURN, ToolContext
from ..store.db import new_id, now
from ..store.proposal_store import ProposalStore, StoredProposals

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB

log = logging.getLogger("pam.intents")
KV = "consent.intents"
KIND = "staged_effect"  # 确认卡的 kind（proposal_handlers 按它找处理方法）


def key_of(cname: str, args: dict) -> str:
    """同一次调用（工具 + 参数）只留一条提议：模型一轮里重复调、重试时不会堆一摞卡。"""
    return cname + "|" + json.dumps({k: v for k, v in (args or {}).items() if k not in ("step",)}, sort_keys=True, ensure_ascii=False, default=str)


class StagedIntents(StoredProposals):
    """不够级的 commit / follow-up 动作：存提议、出确认卡；接受才回放原来那次调用（幂等：同一提议只回放一次）。"""
    kind = KIND

    def __init__(self, app: "App", db: "DB"):
        self.app = app
        self.store = ProposalStore(lambda _app: db.kv_get(KV), lambda _app, raw: db.kv_set(KV, raw), keep=30)
        self._tasks: set = set()

    # ---------- 存 ----------
    def propose(self, ctx, cname: str, args: dict, *, effect: str = "commit", what: str = "", when: str = "",
                why: str = "", evidence: str = "") -> dict:
        """存提议并出确认卡。同一次调用已有在等的提议就复用那一条（不重复出卡）。返回 {id, item_id, reused}。"""
        key = key_of(cname, args)
        for pending in self.pending():
            if pending.get("key") == key:
                return {"id": pending["id"], "item_id": pending.get("item_id"), "reused": True}
        zh = getattr(self.app.cfg, "language", "zh") != "en"
        prop = {"id": new_id("sip"), "key": key, "tool": cname, "args": json.loads(json.dumps(args or {}, ensure_ascii=False, default=str)),
                "effect": effect, "what": what, "when": when, "why": why, "evidence": evidence, "at": now(), "status": "pending",
                "session_id": getattr(ctx, "session_id", None), "turn_id": getattr(ctx, "turn_id", None),
                "message_id": (ctx.turn or {}).get("message_id") if isinstance(getattr(ctx, "turn", None), dict) else None}
        items = self.store.load(self.app)
        exits = getattr(self.app, "proactive_exits", None)
        if exits is not None:
            # 主题只作后台并卡键。判断理由和证据留在提议记录里，确认卡只显示动作和时间。
            update = cname == "cron.update"
            action = ("确认修改" if zh else "Apply changes") if update else ("确认创建" if zh else "Create")
            card = exits.post(exit="one_step", own=True, kind=KIND, topic=f"staged {prop['id']}",
                              seen=what or ("待确认的操作" if zh else "Pending action"),
                              did=when, button=(action, "confirm"), dismiss="暂不" if zh else "Not now",
                              payload={"proposal_id": prop["id"]})
            prop["item_id"] = (card or {}).get("item_id")
        items.append(prop)
        self.store.save(self.app, items)
        log.info("把 %s 暂存成提议 %s（%s）", cname, prop["id"], why)
        return {"id": prop["id"], "item_id": prop.get("item_id"), "reused": False}

    # ---------- 接受 ----------
    def accept(self, proposal_id: str) -> dict | None:
        """他点了确认：按存下的参数把原来那次调用真的做一遍。已处理过的提议返回 None；
        在事件循环里（点卡）排成任务、做完回填，调用方不等（卡上「按这个建」点完就收起）。"""
        prop = self.get(proposal_id)
        if not prop or prop.get("status") != "pending":
            return None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:
            task = loop.create_task(self._run(proposal_id, prop))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            return {"pending": True}
        return self._settle(proposal_id, asyncio.run(self._replay(prop)))

    async def _run(self, proposal_id: str, prop: dict) -> None:
        try:
            out = await self._replay(prop)
        except Exception as e:  # noqa: BLE001  回放失败记在提议上，不让卡上的点击报错
            out = {"status": "error", "content": f"{type(e).__name__}: {e}"}
        self._settle(proposal_id, out)

    def _ctx(self, prop: dict) -> ToolContext:
        """回放用的 ctx：现造一份，只带「这是点卡来的」这一个回执（turn/consent 认它）。"""
        ctx = ToolContext(session_id=prop.get("session_id") or self.app.session_store.main_session_id(),
                          origin="chat", audience="chat", turn_id=NO_TURN, allow=ALLOW_ALL, turn={})
        ctx.turn["consent_receipt"] = {"via": "card", "proposal_id": prop["id"]}
        return ctx

    async def _replay(self, prop: dict) -> dict:
        """回放原来那次调用：走 app.tools.execute（和聊天里那次同一条路——审批、模块开关、事件、打码都不旁路）。"""
        cname = str(prop.get("tool") or "")
        args = dict(prop.get("args") or {})
        if not cname:
            return {"status": "error", "content": "这条提议没记下要做哪件事"}
        return await self.app.tools.execute(new_id("call"), cname, args, self._ctx(prop), "")

    def _settle(self, proposal_id: str, out: dict) -> dict:
        items = self.store.load(self.app)
        prop = next((x for x in items if x.get("id") == proposal_id), None)
        if prop is None:
            return out
        failed = str((out or {}).get("status") or "") == "error"
        prop.update(status="failed" if failed else "accepted", decided_at=now(),
                    **({"error": str(out.get("content") or "")[:300]} if failed else {}))
        self.store.save(self.app, items)
        exits = getattr(self.app, "proactive_exits", None)
        if exits is not None and prop.get("item_id"):
            exits._set_run(prop["item_id"], "failed" if failed else "done", str(out.get("content") or "")[:120] if failed else "")
        if failed:
            log.warning("提议 %s 接受后没做成：%s", proposal_id, out.get("content"))
        else:
            log.info("提议 %s 已接受：%s 做了", proposal_id, prop.get("tool"))
        return out


