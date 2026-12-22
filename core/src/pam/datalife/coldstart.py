# 冷启动（C1'-4，C0/C1' 设计 §4.4）：「每日两问」。
# 每日两问：用户在主聊天聊完一轮，安静 idle_minutes 后仍在线且空闲、今天还没看过时，交给主动推送的投递回合
# （proactive_deliver.deliver）。问不问、问什么由那一轮的模型定：它常驻上下文里有 USER.md / MEMORY.md，这里只再给两样事实——以前问过他什么、
# 进门那一屏他跳过了哪项；不值得问就 nothing_to_do。没有题库，也不数画像条目。设置页「主动消息」类别 coldstart 可关，👎 后这一类先停。
# 他回了以后抽成 origin=user_said 的 claim（置信度 1）。参数在 policies/proactive.toml [coldstart]。
# 用法：await app.coldstart.maybe_ask()；await app.coldstart.capture()
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import TYPE_CHECKING, Any

from .. import prompts
from ..initiative import proactive_ledger as ledger
from ..initiative import proactive_settings as ps
from ..store.db import now
from ..store.events import DELTA_TURN_DONE
from ..jobs import bg
from ..jobs.pipeline import NO_CHANGE, S, StepError, Workflow, obj

if TYPE_CHECKING:
    from ..app import App
    from ..store.events import EventBus
    from ..conf.config import Config
    from ..store.db import DB

log = logging.getLogger("pam.coldstart")
CATEGORY = "coldstart"
KV = "coldstart.state"  # {"day": 本地日期, "asked": [{"at", "text"}] 问过的原话, "pending": {"at", "message_id", "questions"}}；旧版 asked 里的题号不读
ASKED_KEEP = 20  # 问过的原话留最近几条（只是别让 kv 无限长）
ANSWER_KINDS = ["fact", "preference", "state", "event", "commitment", "person"]
ANSWER = obj({"answers": {"type": "array", "maxItems": 4, "items": obj({"kind": {"type": "string", "enum": ANSWER_KINDS}, "text": S, "quote": S})}})


def pol(key: str, default: Any) -> Any:
    return ps.pol().get(f"coldstart.{key}", default)


class Coldstart:
    def __init__(self, app: "App", db: "DB", cfg: "Config", bus: "EventBus"):
        self.app = app
        self.db = db
        self.cfg = cfg
        self._timer: asyncio.TimerHandle | None = None
        self._user_mid: str | None = None
        self._asking = False
        bus.observe(self._on_event)

    def _en(self) -> bool:
        return self.cfg.language == "en"

    def _t(self, zh: str, en: str) -> str:
        return en if self._en() else zh

    # ---------- 状态 ----------
    def state(self) -> dict:
        try:
            v = json.loads(self.db.kv_get(KV) or "{}")
        except ValueError:
            return {}
        return v if isinstance(v, dict) else {}

    def _save(self, st: dict) -> None:
        self.db.kv_set(KV, json.dumps(st, ensure_ascii=False))

    def today(self) -> str:
        return ps.now_local(self.app).strftime("%Y-%m-%d")

    def asked(self) -> list[str]:
        """以前问过他的原话（旧在前）；旧版存的题号不算。"""
        return [str(x["text"]) for x in self.state().get("asked") or [] if isinstance(x, dict) and str(x.get("text") or "").strip()]

    def facts(self) -> str:
        """交给投递回合的事实：以前问过什么、进门那一屏他跳过了哪项。没有的那一项照实写没有。"""
        from ..chat import intro

        T = self._t
        none = T("（没有）", "(none)")
        asked = "\n".join(f"- {' '.join(x.split())}" for x in self.asked()) or none
        skipped = "\n".join(f"- {q}" for _, q in intro.followups(self.app)) or none
        return T(f"你以前问过他的：\n{asked}\n进门那一屏他跳过没答的：\n{skipped}",
                 f"What you've asked them before:\n{asked}\nSkipped on the first-run screen:\n{skipped}")

    # ---------- 在线、空闲（测试可替换） ----------
    def user_online(self) -> bool:
        """主聊天本轮输入仍在，且这条消息或客户端连接在 online_minutes 分钟内有动静。"""
        if not self._user_mid:
            return False
        row = self.db.one("SELECT created_at FROM messages WHERE message_id=? AND session_id=? AND role='user'"
                          " AND json_valid(meta) AND COALESCE(json_extract(meta,'$.hidden'),0)=0",
                          (self._user_mid, self.app.session_store.main_session_id()))
        if not row:
            return False
        mins = float(pol("online_minutes", 10))
        gw = getattr(getattr(self.app, "hybrid", None), "gateway", None)
        since = now() - mins * 60
        return row["created_at"] > since or any(c.last_seen > since for c in list(getattr(gw, "conns", ())))

    def user_idle(self) -> bool:
        """主聊天没在跑回合，最后一条可见消息已经过去 idle_minutes 分钟（一条都没有也算空闲）。"""
        sid = self.app.session_store.main_session_id()
        if self.app.agent.busy(sid):
            return False
        last = self.db.one("SELECT MAX(created_at) AS t FROM messages WHERE session_id=? AND role IN ('user','assistant') AND content!=''"
                           " AND (meta NOT LIKE '%\"hidden\": true%' AND meta NOT LIKE '%\"hidden\":true%')", (sid,))["t"]
        return not last or now() - last >= float(pol("idle_minutes", 3)) * 60

    # ---------- 每日两问 ----------
    def skip_reason(self) -> str | None:
        """不问的原因（便宜的先查）；None = 现在可以问。"""
        app, p = self.app, ps.pol()
        if not app.modules.enabled("proactive"):
            return "主动消息模块关着"
        if not p.get("enabled", True):
            return "主动消息关着"
        if ps.snoozed_until(app):
            return "主动消息暂停中"
        if not ps.category_on(CATEGORY):
            return "设置里关了每日两问"
        cd = ledger.cooldowns(app).get(CATEGORY) or {}
        if float(cd.get("until") or 0) > now():
            return "点过 👎，这一类先停着"
        if self.state().get("day") == self.today():
            return "今天看过了"
        if ps.in_quiet(ps.now_local(app)):
            return "安静时段"
        if not self.user_online():
            return "他不在线"
        if not self.user_idle():
            return "他正在聊或刚说完"
        return None

    async def maybe_ask(self, trigger: str = "check") -> dict:
        if self._asking:
            return {"outcome": "skipped", "reason": "正在投递每日两问"}
        why = self.skip_reason()
        if why:
            return {"outcome": "skipped", "reason": why}
        wf = Workflow(self.app, "coldstart", trigger)
        today = self.today()
        T = self._t
        facts = self.facts()
        handoff = T("他在线、手上没事。还有什么是知道了能更好帮到他、你却不知道的？有就问一两个小问题"
                    "（一条消息，口气轻松，说清可以不答，不解释收集资料）；没有就调 nothing_to_do。",
                    "They're online and free. Is there something you don't know yet that would let you help them better? If so, ask one or two small "
                    "questions (one message, light tone, say it's fine to skip, don't explain that you're collecting information); if not, call nothing_to_do.")
        cand = {"key": f"coldstart:{today}", "source": CATEGORY, "category": None, "title": T("每日两问", "Two questions today"), "detail": facts,
                "evidence": T("他在线，主聊天空着", "online, main chat idle"), "fp": f"coldstart:{today}", "fp_text": facts}
        opp = {"title": cand["title"], "prepared_work": facts, "evidence": [cand["evidence"]]}
        m = {"items": [cand["key"]], "handoff": handoff, "priority": "regular", "kind": "follow_up", "action": "", "urgent": False, "route": "in_app"}
        self._asking = True
        try:
            d = await self.app.proactive_deliver.deliver(wf.run_id, m, [opp], [cand])
        finally:
            self._asking = False
        st = self.state()
        if d["outcome"] in ("held", "preempted"):  # 主聊天忙 / 他开口了：今天还可以再找机会
            wf.end(d["outcome"], d.get("reason") or "")
            return d
        st["day"] = today
        if d["outcome"] == "delivered":
            sent = str(d.get("text") or "").strip()
            st["asked"] = ([x for x in st.get("asked") or [] if isinstance(x, dict)] + [{"at": now(), "text": sent}])[-ASKED_KEEP:]
            st["pending"] = {"at": now(), "message_id": d.get("message_id"), "questions": [sent]}
        self._save(st)
        wf.end(d["outcome"], d.get("text") or d.get("reason") or "")
        return d

    async def capture(self) -> dict:
        """问过之后他第一次回话：抽出回答写成 origin=user_said 的 claim。原话必须真在他的消息里；没答（岔开、拒答）就不写。"""
        st = self.state()
        pend = st.get("pending")
        if not pend:
            return {"outcome": "no_pending"}
        if now() - float(pend.get("at") or 0) > float(pol("answer_hours", 24)) * 3600:
            st.pop("pending", None)
            self._save(st)
            return {"outcome": "expired"}
        sid = self.app.session_store.main_session_id()
        rows = self.db.all("SELECT message_id, content FROM messages WHERE session_id=? AND role='user' AND created_at>? AND content!=''"
                           " AND (meta NOT LIKE '%\"hidden\": true%' AND meta NOT LIKE '%\"hidden\":true%') ORDER BY created_at LIMIT 3", (sid, float(pend["at"])))
        if not rows:
            return {"outcome": "waiting"}
        st.pop("pending", None)
        self._save(st)
        reply = "\n".join(r["content"] for r in rows)
        wf = Workflow(self.app, "coldstart", "answer")
        try:
            out = await wf.model("extract", role="memory_writer", llm_kind="memory.digest", allow_no_change=True, schema=ANSWER,
                                 task=prompts.render("steps/coldstart_extract", questions="\n".join(f"- {q}" for q in pend.get("questions") or []), reply=reply))
        except StepError as e:
            wf.end("failed", str(e)[:300], status="failed")
            return {"outcome": "failed"}
        flat = re.sub(r"\s+", "", reply)
        written = []
        for a in [] if out.get("outcome") == NO_CHANGE else out.get("answers") or []:
            q = re.sub(r"\s+", "", a.get("quote") or "")
            if not q or q not in flat or not (a.get("text") or "").strip():
                wf.code("drop_answer", {"text": a.get("text"), "reason": "原话不在他的回复里"})
                continue
            r = await self.app.memory.note(a["text"], a["kind"], quote=a["quote"], explicit=True, source_message_id=rows[0]["message_id"])
            if r.get("claim_id"):
                self.mark_user_said(r["claim_id"])
                written.append(r["claim_id"])
        wf.code("persist", {"claims": written})
        wf.end("noted" if written else "no_answer", f"记下 {len(written)} 条")
        return {"outcome": "noted" if written else "no_answer", "claims": written}

    def mark_user_said(self, claim_id: str) -> None:
        """他亲口说的：origin=user_said、置信度 1、不是推测（C0 §4.1）。origin / hypothesis 列由 C0-1 迁移加，没有时只改置信度。"""
        cols = {r["name"] for r in self.db.all("PRAGMA table_info(memory_claims)")}
        said = {"confidence": 1, "explicit": 1, **({"origin": "user_said"} if "origin" in cols else {}), **({"hypothesis": 0} if "hypothesis" in cols else {})}
        self.app.memory.claim_set(claim_id, **said)

    # ---------- 用户在主聊天聊完一轮 → 安静一会儿再查 ----------
    def _on_event(self, ev: dict) -> None:
        name, p = ev.get("event"), ev.get("payload") or {}
        if name != DELTA_TURN_DONE or p.get("origin") != "chat" or p.get("status") != "done":
            return
        if not p.get("user_message_id") or p.get("session_id") != self.app.session_store.main_session_id():
            return
        self._user_mid = p["user_message_id"]
        if self.state().get("pending"):
            bg.spawn(self.capture(), name="coldstart.capture", quiet=True)
        self._arm()

    def _arm(self) -> None:
        """idle_minutes 后查一次（只留最近一次）；今天看过、类别关着就不排。call_later 不建任务，事件循环关了也不留悬空任务。"""
        if not ps.category_on(CATEGORY) or self.state().get("day") == self.today():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if self._timer:
            self._timer.cancel()
        self._timer = loop.call_later(float(pol("idle_minutes", 3)) * 60 + 5, lambda: bg.spawn(self.maybe_ask("idle"), name="coldstart.ask", quiet=True))
