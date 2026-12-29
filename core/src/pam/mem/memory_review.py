# 长期论证与更新（docs/design/portrait.md §C）：从材料来的结论先当假设，另一份材料印证才加把握，多份、多天印证才升为确定；
# 被新材料否定就降级，降到底标过期；有时效的到期没有新证据就过期；每次变化留一条记录（memory_changes），证据一份一份记（memory_evidence）。
# 闲时任务 heartbeat-memory-review 每次做一小批：重读之前没读成的图、复核最久没看的结论、合并说的是同一件事的条目。没有「读完了」的状态。
# 用法：app.memory_review.support(cx, claim, source_ref, origin, observed_at)；.change(cx, claim, action, reason)；.blocked(c)；await .run(trigger)
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..base import design
from .. import prompts
from . import memory_commit as mc
from . import memory_infer as infer
from . import memory_source
from ..store.db import new_id, now, write_off_loop
from ..store.events import MEMORY_UPDATED
from ..jobs.pipeline import S, StepError, Workflow, obj

if TYPE_CHECKING:
    from ..app import App
    from ..store.workspace import Workspace
    from ..store.db import DB

log = logging.getLogger("pam.memory_review")
JOB = "heartbeat-memory-review"
KV_REREAD = "review.reread"  # {观察 id: 重读过几次}
ACTIONS = ("corroborated", "promoted", "demoted", "stale", "superseded", "expired", "extended", "merged")
LAYER_MOVES = ("squeezed_out", "not_written")  # 旧版本记在 memory_changes 里的「移出常用页」：不是把握的变化，记忆页不出（changes_view）
RELATIONS = ["same", "support", "against", "unrelated"]
STATE_KINDS = ("state", "state_change")
VERDICTS = obj({"verdicts": {"type": "array", "items": obj({"claim": {"type": "integer"}, "other": S, "relation": {"type": "string", "enum": RELATIONS}, "reason": S},
                                                             ["claim", "other", "relation"])}})


def pol(key: str, default: Any) -> Any:
    return design.policy("memory").get(f"review.{key}", default)


class MemoryReview:
    def __init__(self, app: "App", db: "DB", ws: "Workspace"):
        self.app = app
        self.db = db
        self.ws = ws

    # ---------- 证据与变化记录 ----------
    def _day(self, at: float | None) -> str:
        return datetime.fromtimestamp(at or now(), self.app.memory.tz).strftime("%Y-%m-%d")

    def _own(self, cx, c: dict) -> None:
        """结论自己的出处算第一份证据（升级前的旧结论没有记过，用到时补上）。"""
        if c.get("source_ref"):
            cx.execute("INSERT OR IGNORE INTO memory_evidence(claim_id, source_ref, origin, observed_at, stance, created_at) VALUES(?,?,?,?,?,?)",
                       (c["claim_id"], c["source_ref"], c.get("origin") or "chat", c.get("observed_at") or c.get("created_at") or now(), "support", now()))

    # ---------- 聊天截图里的说法：只有这一个来源时待印证 ----------
    def chat_refs(self, refs, cx=None) -> set[str]:
        """refs 里哪些出处是聊天截图（每张都是读图时判成 chat 的图片观察）。"""
        from ..ingest.images import TYPE

        refs = {r for r in refs if r and all(x.startswith("obs:") for x in r.split(","))}
        ids = sorted({x[4:] for r in refs for x in r.split(",")})
        if not ids:
            return set()
        # 字面量 kind='image' 才能命中部分覆盖索引 ix_observations_image_ref：无图片观察时 O(1) 短路，避免回表扫冷页。
        has_img = (cx.execute("SELECT 1 FROM observations WHERE kind='image' LIMIT 1").fetchone()
                   if cx is not None else self.db.one("SELECT 1 FROM observations WHERE kind='image' LIMIT 1"))
        if not has_img:
            return set()
        chat = set()
        for k in range(0, len(ids), 500):
            part = ids[k:k + 500]
            sql, args = f"SELECT id, entities FROM observations WHERE id IN ({','.join('?' * len(part))})", part
            for r in (cx.execute(sql, args).fetchall() if cx is not None else self.db.all(sql, args)):
                try:
                    ents = json.loads(r["entities"] or "[]")
                except ValueError:
                    continue
                if any(isinstance(e, dict) and e.get("type") == TYPE and e.get("value") == "chat" for e in ents):
                    chat.add(r["id"])
        return {r for r in refs if all(x[4:] in chat for x in r.split(","))}

    def chat_shot(self, ref: str | None, cx=None) -> bool:
        return bool(ref) and ref in self.chat_refs({ref}, cx)

    def _pending(self, cx, c: dict) -> bool:
        """这条还只有聊天截图撑着：出处是聊天截图，印证里也没有一份不是聊天截图的。"""
        own = c.get("source_ref")
        if not own or self.settled(c) or not self.chat_shot(own, cx):
            return False
        refs = {r["source_ref"] for r in cx.execute("SELECT source_ref FROM memory_evidence WHERE claim_id=? AND stance='support'", (c["claim_id"],)).fetchall()} - {own}
        return not refs or refs <= self.chat_refs(refs, cx)

    def pending(self) -> set[str]:
        """待印证的在用条目 id（记忆页标「待印证」、画像不写）。"""
        from .memory import ACTIVE

        rows = self.db.all(f"SELECT claim_id, source_ref FROM memory_claims WHERE status IN ({','.join('?' * len(ACTIVE))}) AND source_ref LIKE 'obs:%'"
                           " AND COALESCE(explicit, 0)=0 AND COALESCE(confidence, 0)<1", ACTIVE)
        if not rows:
            return set()
        evid: dict[str, set[str]] = {}
        for r in self.db.all("SELECT claim_id, source_ref FROM memory_evidence WHERE stance='support'"):
            evid.setdefault(r["claim_id"], set()).add(r["source_ref"])
        chat = self.chat_refs({r["source_ref"] for r in rows} | {x for v in evid.values() for x in v})
        return {r["claim_id"] for r in rows if r["source_ref"] in chat and evid.get(r["claim_id"], set()) - {r["source_ref"]} <= chat}

    def first(self, cx, c: dict) -> None:
        """新记下的材料结论：登记第一份证据。"""
        if not infer.is_intent(c.get("origin")):
            self._own(cx, c)

    def change(self, cx, c: dict, action: str, reason: str = "", *, to: float | None = None, other: str | None = None) -> None:
        cx.execute("INSERT INTO memory_changes(change_id, claim_id, action, text, reason, from_conf, to_conf, other_claim_id, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                   (new_id("mch"), c["claim_id"], action, c.get("text") or "", (reason or "")[:300], c.get("confidence"), to, other, now()))

    def counts(self, cx, claim_id: str) -> dict:
        rows = [dict(r) for r in cx.execute("SELECT source_ref, origin, observed_at, stance FROM memory_evidence WHERE claim_id=?", (claim_id,)).fetchall()]
        sup = [r for r in rows if r["stance"] == "support"]
        return {"support": len(sup), "against": len(rows) - len(sup)}

    @staticmethod
    def ready(n: dict) -> bool:
        """升为确定的条件：除了它自己的出处，还有另一份材料也这么说（一共不少于 promote.min_evidence 份）。不看隔了几天、是不是同一类来源。"""
        return n["support"] >= int(pol("promote.min_evidence", 2))

    def capped(self, c: dict) -> bool:
        """用户删过 / 改过的同来源同主题：印证不加分、不升级。"""
        from .memory import _bare, text_similarity

        return infer.corrected(self.db, c.get("origin"), c.get("topic"), c.get("text") or "", lambda a, b: text_similarity(_bare(a), _bare(b)))

    @staticmethod
    def settled(c: dict) -> bool:
        """已经算数、不由材料来升降的：用户自己说的，或把握已经是 1 的（第一分钟里设备直接给的时区、语言、机型）。"""
        return bool(infer.is_intent(c.get("origin")) or c.get("explicit") or (c.get("confidence") or 0) >= 1)

    def support(self, cx, c: dict, source_ref: str | None, origin: str | None, observed_at: float | None, why: str = "") -> str | None:
        """另一份材料（或用户在聊天里）也这么说：记一份印证，加把握；够条件就升为确定。同一份材料只算一次。返回做了什么（没变返回 None）。"""
        ref = source_ref or ""
        if not ref or ref == c.get("source_ref"):
            return None
        self._own(cx, c)
        pend = self._pending(cx, c)
        if not cx.execute("INSERT OR IGNORE INTO memory_evidence(claim_id, source_ref, origin, observed_at, stance, created_at) VALUES(?,?,?,?,?,?)",
                          (c["claim_id"], ref, origin or "chat", observed_at or now(), "support", now())).rowcount:
            return None
        if pend and self.chat_shot(ref, cx):  # 另一张聊天截图不算独立来源：记下，不加把握
            return None
        frm = c.get("confidence") or 0.0
        if self.settled(c):  # 他自己说过的、设备直接给的：只加把握（原有规则，加不过原来的就不动），不谈升级
            cx.execute("UPDATE memory_claims SET confidence=? WHERE claim_id=?", (max(frm, infer.multi_source(frm, c.get("origin"))), c["claim_id"]))
            return "corroborated"
        if self.capped(c):
            return None
        to, n = max(frm, infer.multi_source(frm, c.get("origin"))), self.counts(cx, c["claim_id"])
        promote = bool(c.get("hypothesis")) and (infer.is_intent(origin) or self.ready(n))  # 用户自己在聊天里说了同一件事：直接算数
        cx.execute("UPDATE memory_claims SET confidence=?" + (", hypothesis=0" if promote else "") + " WHERE claim_id=?", (to, c["claim_id"]))
        action = "promoted" if promote else "corroborated"
        if promote:  # 被印证了：只有一份材料时没进常用页的，现在排进归并
            self.app.memory._resurface(cx, c["claim_id"])
        self.change(cx, c, action, why or self._when(origin, observed_at), to=to)
        if c.get("kind") in STATE_KINDS and c.get("valid_until"):  # 有时效的：到期前有新证据就顺延
            span = c["valid_until"] - (c.get("observed_at") or c.get("created_at") or c["valid_until"])  # 当初给它的时效有多长，新证据就从看到那天起再算这么长
            until = (observed_at or now()) + max(0.0, span)
            if until > c["valid_until"]:
                cx.execute("UPDATE memory_claims SET valid_until=? WHERE claim_id=?", (until, c["claim_id"]))
                self.change(cx, c, "extended", self._when(origin, observed_at))
        c["confidence"], c["hypothesis"] = to, 0 if promote else c.get("hypothesis")
        return action

    def against(self, cx, c: dict, o: dict, why: str = "") -> str | None:
        """更新的材料否定了它：把握 −penalty、退回假设；降到 stale_below 以下（或否定它的是用户自己说的）标过期。用户亲口说的不会被降。"""
        if self.settled(c):
            return None
        ref = o.get("source_ref") or o["claim_id"]
        self._own(cx, c)
        if not cx.execute("INSERT OR IGNORE INTO memory_evidence(claim_id, source_ref, origin, observed_at, stance, created_at) VALUES(?,?,?,?,?,?)",
                          (c["claim_id"], ref, o.get("origin") or "chat", o.get("observed_at") or o.get("created_at") or now(), "against", now())).rowcount:
            return None
        to = round(max(0.0, (c.get("confidence") or 0.0) - float(pol("against_penalty", 0.2))), 4)
        stale = to < float(pol("stale_below", 0.25)) or infer.is_intent(o.get("origin"))
        cx.execute("UPDATE memory_claims SET confidence=?, hypothesis=1" + (", status='expired'" if stale else "") + " WHERE claim_id=?", (to, c["claim_id"]))
        # 同一批里后面的否定还会读这份字典，不回写就会从旧把握值再减一次，两次只算一次
        c["confidence"], c["hypothesis"] = to, 1
        if stale:
            c["status"] = "expired"
        action = "stale" if stale else "demoted"
        self.change(cx, c, action, why or o.get("text") or "", to=to, other=o["claim_id"])
        return action

    def _when(self, origin: str | None, at: float | None) -> str:
        from .memory_source import origin_name

        name = origin_name(self.app, origin) or ("你在聊天里说的" if self.app.memory.lang() == "zh" else "what you said in chat")
        zh = self.app.memory.lang() == "zh"
        return (f"{self._day(at)} 的{name}也这么说" if zh else f"{name} on {self._day(at)} says the same") if not infer.is_intent(origin) else name

    def note_expired(self, cx, rows: list[dict]) -> None:
        """到期没有新证据（upkeep 把它标成 expired 之前调）：材料结论留一条变化记录。"""
        zh = self.app.memory.lang() == "zh"
        for r in rows:
            if not infer.is_intent(r.get("origin")) and not r.get("explicit"):
                self.change(cx, r, "expired", "到期没有新证据" if zh else "no new evidence by the due date")

    def blocked(self, c: dict) -> bool:
        """用户删掉过从这份材料推出来的同主题结论：这份材料重读时不再推出来（没记主题的，这份材料整份不再推）。"""
        if not c.get("source_ref"):
            return False
        rows = self.db.all("SELECT mc.topic FROM memory_corrections mc JOIN memory_claims c ON c.claim_id=mc.claim_id WHERE mc.action='forget' AND c.source_ref=?",
                           (c["source_ref"],))
        tk = infer.topic_key(c.get("topic"))
        return any(not infer.topic_key(r["topic"]) or infer.topic_key(r["topic"]) == tk for r in rows)

    def forget(self, cx, claim_id: str) -> None:
        """用户删掉一条：它的证据和变化记录一起删（变化记录里留着那句话）。"""
        cx.execute("DELETE FROM memory_changes WHERE claim_id=? OR other_claim_id=?", (claim_id, claim_id))
        cx.execute("DELETE FROM memory_evidence WHERE claim_id=?", (claim_id,))

    # ---------- 给记忆页 ----------
    def evidence_counts(self) -> dict[str, int]:
        return {r["claim_id"]: r["n"] for r in self.db.all("SELECT claim_id, COUNT(*) AS n FROM memory_evidence WHERE stance='support' GROUP BY claim_id")}

    def changes_view(self, days: int = 30, limit: int = 30) -> list[dict]:
        """最近的变化（新的在前）。被用户删掉 / 撤回的条目不出现；claim_id 只在那条还显示在记忆页时给。
        一条记忆在不在常用页是内部的事，不算变化：旧版本把「移出常用页」也记成了 demoted（reason 是 LAYER_MOVES 里的内部代号），这里不出。"""
        from .memory_files import HIDDEN_STATUS, boundary_mask, brief, display_text, fold_numbers, masked_claims

        rows = self.db.all("SELECT ch.claim_id, ch.action, ch.text, ch.reason, ch.created_at, c.status, c.kind FROM memory_changes ch"
                           " JOIN memory_claims c ON c.claim_id=ch.claim_id WHERE ch.created_at>=? AND c.status NOT IN ('forgotten','retracted') AND ch.text!=''"
                           f" AND NOT (ch.action='demoted' AND ch.reason IN ({','.join('?' * len(LAYER_MOVES))}))"
                           " ORDER BY ch.created_at DESC, ch.rowid DESC LIMIT ?", (now() - days * 86400, *LAYER_MOVES, limit))
        lang = self.app.memory.lang()
        hide, mask = masked_claims(self.app), boundary_mask(self.app, lang)  # 边界和被「别再提」的不露原文
        return [{"at": int(r["created_at"] * 1000), "action": r["action"],
                 # 一行「动作：句子（原因）」：两段都按 page.display_chars / page.reason_chars 收短（合并、取代的原因是另一条的整句）；完整的在条目上
                 "display": mask if r["claim_id"] in hide else brief((lambda d: fold_numbers(d) or d)(display_text(r["text"], lang)), lang),
                 "reason": brief(display_text(r["reason"], lang), lang, "reason") if r["reason"] else "", "claim_id": r["claim_id"] if r["status"] not in HIDDEN_STATUS else None} for r in rows]

    # ---------- 闲时任务 ----------
    def requeue_images(self) -> int:
        """重读：之前没读成的图（当时没有看图模型、或模型读不了）放回队列，每张最多 reread_max 次。长图本来就不给看图，不重读。"""
        from ..ingest import images, rollup

        try:
            seen = json.loads(self.db.kv_get(KV_REREAD) or "{}")
        except ValueError:
            seen = {}
        mx, batch = int(pol("reread_max", 2)), int(pol("reread_batch", 20))
        rows = self.db.all("SELECT o.id, b.text, o.entities FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE o.kind=? AND o.summarized_at IS NOT NULL AND o.raw_ref IS NOT NULL"
                           " AND (o.entities LIKE '%\"no_vision\"%' OR o.entities LIKE '%\"unreadable\"%') ORDER BY o.observed_at DESC LIMIT 500", (images.KIND,))
        ids = [r["id"] for r in rows if seen.get(r["id"], 0) < mx and not images.too_long(rollup.meta(r["text"]))][:batch]
        if not ids:
            return 0
        for i in ids:
            seen[i] = seen.get(i, 0) + 1
        self.app.ingest.reopen(ids)
        self.db.kv_set(KV_REREAD, json.dumps(dict(list(seen.items())[-5000:])))
        return len(ids)

    def pick(self) -> tuple[list[tuple[dict, list[dict]]], list[str]]:
        """这一批复核谁：最久没复核的材料结论，各带上「上次复核之后新出现的」相关条目（同主题或字面相近）。
        没有新的相关条目的只记下看过（不调模型）；7 天内看过又没有新东西的不动。一对条目只问一次：反过来那一对已经在这批里的，
        不再问，算跟着这批一起看过（返回的第二项）。"""
        from .memory import ACTIVE, _bare, text_similarity

        marks = ",".join("?" * len(ACTIVE))
        allc = self.db.all(f"SELECT claim_id, kind, text, origin, topic, confidence, hypothesis, explicit, source_ref, observed_at, created_at, reviewed_at, valid_until,"
                           f" target FROM memory_claims WHERE status IN ({marks}) AND text!='' ORDER BY created_at DESC LIMIT ?", (*ACTIVE, int(pol("scan", 400))))
        mine = sorted((c for c in allc if not self.settled(c) and c["kind"] != "boundary" and c["origin"]),
                      key=lambda c: c["reviewed_at"] or 0)
        thr, top = float(pol("related_similarity", 0.15)), float(design.policy("memory").get("dedup.similarity", 0.88))
        out, seen_only, covered, pairs, t = [], [], [], set(), now()
        known = {}
        for r in self.db.all("SELECT claim_id, source_ref FROM memory_evidence"):
            known.setdefault(r["claim_id"], set()).add(r["source_ref"])
        for c in mine:
            if len(out) >= int(pol("batch", 6)):
                break
            tk, since = infer.topic_key(c["topic"]), c["reviewed_at"] or 0
            rel, dup = [], False
            for o in allc:
                if o["claim_id"] == c["claim_id"] or o["created_at"] <= since or (o["source_ref"] or o["claim_id"]) in known.get(c["claim_id"], ()):
                    continue
                if o["source_ref"] and o["source_ref"] == c["source_ref"]:
                    continue  # 同一份材料里的两句话不互相印证
                sim = text_similarity(_bare(c["text"]), _bare(o["text"]))
                if sim >= thr or (tk and infer.topic_key(o["topic"]) == tk):
                    if (o["claim_id"], c["claim_id"]) in pairs:
                        dup = True
                    else:
                        rel.append((sim, o))
            if rel:
                rel = [o for _, o in sorted(rel, key=lambda x: -x[0])[: int(pol("related_max", 4))]]
                pairs.update((c["claim_id"], o["claim_id"]) for o in rel)
                out.append((c, rel))
            elif dup:
                covered.append(c["claim_id"])
            elif t - since > float(pol("recheck_days", 7)) * 86400:
                seen_only.append(c["claim_id"])
        if seen_only:
            with self.db.write() as cx:
                cx.executemany("UPDATE memory_claims SET reviewed_at=? WHERE claim_id=?", [(t, i) for i in seen_only])
        return out, covered

    def _line(self, c: dict) -> str:
        from .memory_source import origin_name

        zh = self.app.memory.lang() == "zh"
        who = origin_name(self.app, c["origin"]) or ("用户自己说的" if zh else "said by the user")
        return f"（{self._day(c['observed_at'] or c['created_at'])}，{who}）{c['text']}"

    async def run(self, trigger: str = "manual") -> dict:
        async with self.app.memory_guard.hold("memory_review"):  # 和整理、画像、关系整理同一把锁
            return await self._run(trigger)

    async def _run(self, trigger: str) -> dict:
        app = self.app
        wf = Workflow(app, "memory_review", trigger)
        s = getattr(app, "ingest_summarizer", None)
        if s is not None and s.user_busy():
            return wf.end("deferred", "用户在用，让路")
        reread = (await write_off_loop(self.requeue_images)
                  if getattr(app, "ingest", None) is not None and app.ingest.on() and await self._vision() else 0)
        batch, covered = await write_off_loop(self.pick)
        wf.code("pick", {"reread": reread, "claims": len(batch), "related": sum(len(r) for _, r in batch)})
        if not batch:
            if note := await self._portrait_if_due():
                return wf.end("portrait", note)
            return wf.end("idle" if not reread else "requeued", f"重读 {reread} 张；没有需要复核的")
        letters = "abcdefgh"
        listing = "\n".join(f"[{i}] {self._line(c)}\n" + "\n".join(f"   {letters[j]}. {self._line(o)}" for j, o in enumerate(rel)) for i, (c, rel) in enumerate(batch, 1))
        try:
            if s is not None:
                s.check_share()
            res = await wf.model("judge", role="memory_judge", llm_kind="memory.judge", kind="judge", schema=VERDICTS, task=prompts.render("steps/memory_recheck", today=app.memory.today(), claims=listing))
        except StepError as e:
            return wf.end("failed", str(e)[:300], status="failed")
        except Exception as e:  # 共享算力暂停 / 余量留给对话：这一轮不做
            if type(e).__name__ != "Deferred":
                raise
            return wf.end("deferred", str(e)[:200])
        done = await write_off_loop(self.apply, batch, res.get("verdicts") or [], covered)
        wf.code("apply", done)
        moved = any(done[k] for k in ("promoted", "demoted", "stale", "merged"))
        if moved:
            app.bus.emit(MEMORY_UPDATED, {"review": True})
        # 条目升了、降了、并了也算记忆改过，「我了解的你」跟着重写，不等夜里那次——但同样守 page.portrait_min_gap_hours：
        # 复核一轮接一轮地有变化时（大批材料进来），不是每一轮都重写一遍画像
        if note := await self._portrait_if_due(changed=moved):
            done["portrait"] = note
        return wf.end("reviewed", "；".join(f"{k} {v}" for k, v in done.items() if v) or "都没有变化")

    async def _portrait_if_due(self, changed: bool = False) -> str:
        """还没有画像、旧画像没分主题、记忆改过一阵了：顺手重写「我了解的你」，不等夜里（memory_portrait.due）。写不成不算这一轮失败。
        changed：这一轮复核自己改了条目（文件没动，但画像依据的把握变了）。"""
        p = getattr(self.app, "portrait", None)
        if p is None:
            return ""
        try:
            out = await p.run_if_due(trigger="review", changed=changed)
        except Exception as e:
            if type(e).__name__ == "Deferred":
                return ""
            log.exception("memory review: portrait rewrite failed")
            return ""
        try:  # 「关于你」每天一次，夜里那次没跑到（机器没开）时这里补上；写不成不算这一轮失败
            await self.app.about_you.run_if_due(trigger="review")
        except Exception:
            log.exception("memory review: about_you failed")
        return f"重写了「我了解的你」（{out.get('summary') or ''}）" if out.get("outcome") == "written" else ""

    async def _vision(self) -> bool:
        from ..ingest import images
        from ..ingest.summarize import ROLE

        try:
            return (await images.can_see(self.app, ROLE))[0]
        except Exception:  # noqa: BLE001 探测失败当没有看图模型
            return False

    def apply(self, batch: list[tuple[dict, list[dict]]], verdicts: list[dict], covered: list[str] = ()) -> dict:
        """按模型的逐条判断落库。否定 = 两条里更新的那条否定更早的那条；合并留下用户说过的那条，否则留更早的那条。"""
        from .memory_files import _lines_like, files_changed

        done = {k: 0 for k in ("corroborated", "promoted", "demoted", "stale", "merged", "extended")}
        letters, gone, scrub = "abcdefgh", set(), {}
        t = now()
        with self.db.write() as cx:
            for v in verdicts:
                i, j = v.get("claim"), letters.find(str(v.get("other") or "").strip().lower()[:1])
                if not isinstance(i, int) or not 1 <= i <= len(batch) or j < 0 or j >= len(batch[i - 1][1]):
                    continue
                c, o = batch[i - 1][0], batch[i - 1][1][j]
                if c["claim_id"] in gone or o["claim_id"] in gone:
                    continue
                rel, why = v.get("relation"), str(v.get("reason") or "").strip()
                act = None
                if rel == "support":
                    act = self.support(cx, c, o["source_ref"] or o["claim_id"], o["origin"], o["observed_at"] or o["created_at"])
                elif rel == "against":
                    newer, older = (o, c) if (o["observed_at"] or o["created_at"]) > (c["observed_at"] or c["created_at"]) else (c, o)
                    act = self.against(cx, older, newer, why)
                    if act == "stale":
                        gone.add(older["claim_id"])
                        scrub[older["claim_id"]] = (older, None)
                elif rel == "same":
                    o_user = infer.is_intent(o["origin"]) or bool(o["explicit"])
                    keep, drop = (o, c) if o_user or o["created_at"] < c["created_at"] else (c, o)
                    if infer.is_intent(drop["origin"]) or drop["explicit"]:
                        continue  # 用户说过的不会被并掉
                    self._own(cx, keep)
                    self._own(cx, drop)
                    cx.execute("UPDATE OR IGNORE memory_evidence SET claim_id=? WHERE claim_id=?", (keep["claim_id"], drop["claim_id"]))
                    cx.execute("DELETE FROM memory_evidence WHERE claim_id=?", (drop["claim_id"],))
                    # 并掉的那条改「被取代」也走状态机（块 3）：以前这里自己拼 UPDATE，没有合法转移表、没有前态条件，
                    # 已经过期 / 丢弃的那条会被顺手改成 superseded（合法转移表里没有这条，状态该留在原处）；
                    # 现在不合法就原地不动，文件里的行照旧按 scrub 拿走（下面按 drop 的行号删）。
                    memory_source.transition(self.db, drop["claim_id"], "superseded", c=cx, via="review")
                    self.change(cx, keep, "merged", drop["text"], other=drop["claim_id"])
                    if not o_user and not self.capped(keep) and not self._pending(cx, keep):  # 两份材料说同一件事 = 一份印证（两张聊天截图不算）
                        n = self.counts(cx, keep["claim_id"])
                        to = min(float(design.policy("memory").get("inference.material_max", 0.8)),
                                 float(design.policy("memory").get("inference.single_source_max", 0.6))
                                 + float(design.policy("memory").get("inference.multi_source_bonus", 0.2)) * max(0, n["support"] - 1))
                        ready = self.ready(n)
                        if to > (keep["confidence"] or 0) or (ready and keep["hypothesis"]):
                            cx.execute("UPDATE memory_claims SET confidence=MAX(confidence, ?)" + (", hypothesis=0" if ready else "") + " WHERE claim_id=?", (to, keep["claim_id"]))
                            if ready and keep["hypothesis"]:
                                self.app.memory._resurface(cx, keep["claim_id"])
                                self.change(cx, keep, "promoted", self._when(drop["origin"], drop["observed_at"]), to=to)
                                done["promoted"] += 1
                    gone.add(drop["claim_id"])
                    scrub[drop["claim_id"]] = (drop, keep)
                    act = "merged"
                if act:
                    done[act] = done.get(act, 0) + 1
            cx.executemany("UPDATE memory_claims SET reviewed_at=? WHERE claim_id=?", [(t, c["claim_id"]) for c, _ in batch] + [(t, i) for i in covered])
        # 文件里的行：标过期的拿掉；并掉的那条如果单独占一行（不是留下那条的行）也拿掉。USER.md 的标签行（称呼、名字…）复核不碰
        by: dict[str, set[int]] = {}
        for drop, keep in scrub.values():
            mine = set(_lines_like(self.app, keep["text"], strict=True)) if keep else set()
            for rel, n in _lines_like(self.app, drop["text"], strict=True):
                if (rel, n) not in mine:
                    by.setdefault(rel, set()).add(n)
        with mc.batch(self.app) as ver:  # 几个文件的行一起删：一段攒完按字节记一版 `memory: review`（段外读盘会把后一笔一起记走）
            for rel, nums in by.items():
                self.app.forget._scrub_file(rel, nums)
            if by:
                ver.record("memory: review")
        if by:
            self.app.memory.reindex()
            for rel in sorted(by):
                files_changed(self.app, rel)
        return done
