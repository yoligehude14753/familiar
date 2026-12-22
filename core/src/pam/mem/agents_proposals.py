# AGENTS.md 的改动一律「提议 + 用户确认」（用户决定 Q13）：后台（安静时刻）想补的做事教训不再直接写进 AGENTS.md（它每轮都注入，等于不经批准改自己的指令），
# 先存成待确认的提议（kv），在主聊天出一张卡「我想在 AGENTS.md 加这几条」，他点采纳才追加（accept），点不用就丢掉（dismiss）；没点的一直留着，不自己生效。
# SOUL.md / IDENTITY.md 不在这里：保留自动写，但每一条都记在 persona_changes 里、能一键撤销（chat/persona_changes.revert）。
# 用法：app.agents_proposals.propose(lines, lang, run_id)；.pending()；.accept(pid)；.dismiss(pid)；卡点了之后由 proactive_exits 经提议处理注册表（base.proposal_handlers）调到这里。
# 注册在应用装配时发生（entry/app_wiring.proposals），不靠 import 副作用。
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..store.db import new_id, now
from ..store.proposal_store import ProposalStore, StoredProposals

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB

log = logging.getLogger("pam.agents_proposals")
KV = "agents_md.proposals"
KIND = "agents_proposal"


class AgentsProposals(StoredProposals):
    kind = KIND

    def __init__(self, app: "App", db: "DB"):
        self.app = app
        self.store = ProposalStore(lambda _app: db.kv_get(KV), lambda _app, raw: db.kv_set(KV, raw), keep=30)  # 最多留 30 条（含已处理的，旧的先丢）

    def propose(self, lines: list[str], lang: str = "zh", run_id: str | None = None) -> dict | None:
        """存一条提议并在主聊天出确认卡；和已在 AGENTS.md 里的、已在等的重复的行去掉，剩下为空返回 None。AGENTS.md 本身这里一个字都不动。"""
        from .quiet_moment import AGENTS, lesson_lines

        have = set(lesson_lines(self.app.ws.read(AGENTS), lang)) | {ln for x in self.pending() for ln in x["lines"]}
        fresh = [ln for ln in lines if ln not in have]
        if not fresh:
            return None
        zh = lang != "en"
        prop = {"id": new_id("agp"), "lines": fresh, "lang": lang, "run_id": run_id, "at": now(), "status": "pending"}
        items = self.store.load(self.app)
        exits = getattr(self.app, "proactive_exits", None)
        if exits is not None:
            body = "\n".join(fresh)
            card = exits.post(exit="one_step", own=True, kind=KIND, topic=f"AGENTS.md {prop['id']}",
                              seen=("我想在 AGENTS.md（我每次开口前都会读的做事规矩）里加这几条" if zh else "I'd like to add these to AGENTS.md (the working rules I read before every reply)"),
                              did=body, button=("采纳" if zh else "Adopt", "confirm"), dismiss="不用" if zh else "No thanks",
                              why=("从你们最近的对话里总结的；你点采纳才会写进去" if zh else "Drawn from your recent conversation; nothing is written until you adopt it"),
                              payload={"proposal_id": prop["id"]})
            prop["item_id"] = (card or {}).get("item_id")
        items.append(prop)
        self.store.save(self.app, items)
        return prop

    def accept(self, proposal_id: str) -> list[str]:
        """用户采纳：把提议的几行追加到 AGENTS.md「教训」节末尾（再查一次重复、提交）。已处理过的提议返回 []。返回实际写入的行。"""
        from .quiet_moment import AGENTS, append_lessons, lesson_lines

        app = self.app
        items = self.store.load(app)
        prop = next((x for x in items if x.get("id") == proposal_id), None)
        if not prop or prop.get("status") != "pending":
            return []
        text = app.ws.read(AGENTS)
        add = [ln for ln in prop["lines"] if ln not in set(lesson_lines(text, prop.get("lang") or "zh"))]
        if add:
            from . import memory_commit as mc

            body = append_lessons(text, add, prop.get("lang") or "zh")
            with mc.batch(self.app) as ver:  # 这一版的字节就是刚写下去的这一份（段外读盘会把别人同时改 AGENTS.md 的那一笔并进来）
                app.ws.write(AGENTS, body)
                mc.capture(AGENTS, body)
                ver.record(f"agents_md: adopt proposal {proposal_id}")
        prop.update(status="accepted", decided_at=now())
        self.store.save(app, items)
        log.info("AGENTS.md 采纳提议 %s：写入 %d 条", proposal_id, len(add))
        return add
