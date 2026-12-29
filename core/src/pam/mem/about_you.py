# 记忆页「关于你」卡的 AI 部分（docs/design/memory.md「关于你」）：每天由模型按已有记忆 + 近期他本人说的话写一小段事实性自述，
# 存 memory/about_you.md（正文）和 memory/about_you.json（每句依据、生成日、auto 开关）。和用户手写的 USER.md 分开存：
# 本模块不碰 USER.md（它仍是 MEMORY.md / USER.md 单写手 consolidate 与用户本人编辑的地方）；卡上先显示用户手写的、AI 写的另列并标「更新于」。
# 输入只取：Portrait.source 过滤后的 USER.md / MEMORY.md（已去边界、敏感、待印证、整主题遗忘）+ 主聊天 / 侧聊里他自己的发言（群聊、他人消息不进）；
# 来自消息 / 邮件（别人写的）的条目再去掉；写回前每句要有依据行、敏感词与密码 / 验证码 / 付款 / 订单 / 持仓类句子在代码里再拦一遍。
# 用户清除 = auto 置 false，之后不再回填，直到他在卡上重新打开（memory.about.set）。
# 用法：await app.about_you.run(trigger="heartbeat")（挂在夜间画像任务后；复核每轮顺手 run_if_due）；app.about_you.get() → {text, updated_at, auto, sentences}
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from typing import TYPE_CHECKING

from .. import prompts
from ..base import design, schedule as sch
from ..jobs.pipeline import NO_CHANGE, S, Workflow, obj
from ..store.events import MEMORY_UPDATED
from ..store.db import write_off_loop
from ..base.textsim import overlap
from . import memory_commit as mc
from .memory import display_brand, sensitivity_of
from .memory_portrait import HYP, Portrait, clip

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB
    from ..store.events import EventBus
    from ..store.workspace import Workspace
    from ..conf.config import Config
    from .memory_guard import MemoryGuard

REL = "memory/about_you.md"
REL_META = "memory/about_you.json"
CHAT_KINDS = ("main", "side")  # 他本人说话的会话；群聊（别人也在说）不读
OTHERS_ORIGINS = ("message", "mail")  # 这些来源的条目是别人写的话（消息 / 邮件），不当成他本人的信息
# 密码、验证码、付款、订单、持仓一类：句子里出现就整句不要（sensitive_words 管健康 / 感情 / 债务，这里管凭证与资金）
_SECRET = re.compile(r"密码|口令|验证码|校验码|passw(?:or)?d|passcode|otp|token|secret|api[-_ ]?key|银行卡|信用卡|卡号|cvv|支付|付款|转账|订单|快递单|运单|持仓|仓位|股票|基金|"
                     r"身份证|护照|\b\d{6,}\b|\bsk-[A-Za-z0-9]{8,}", re.I)


def pol(key: str, default):
    return design.policy("memory").get(key, default)


def unsafe(text: str) -> bool:
    return bool(_SECRET.search(text or "")) or sensitivity_of(text, None) == "sensitive"


class AboutYou:
    def __init__(self, app: "App", db: "DB", cfg: "Config", ws: "Workspace", bus: "EventBus", guard: "MemoryGuard", portrait: "Portrait"):
        self.app = app
        self.cfg = cfg  # 构造时注入（app_wiring 的 _mk 给 guard / portrait），不在运行时再取 app.<属性>：app 属性计数只减不增
        self.guard = guard
        self.portrait = portrait
        self.db = db
        self.ws = ws
        self.bus = bus

    # ---- 存取 ----
    def meta(self) -> dict:
        p = self.ws.path(REL_META)
        try:
            m = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        except ValueError:
            m = {}
        return m if isinstance(m, dict) else {}

    def _save(self, m: dict) -> None:
        text = json.dumps(m, ensure_ascii=False)
        self.ws.write(REL_META, text)
        mc.capture(REL_META, text)  # 这一段开着 batch 时按这份字节记版本（段外读盘会把后一笔一起记走）

    def auto(self) -> bool:
        return bool(self.meta().get("auto", True))

    def get(self) -> dict:
        """{text, updated_at, auto, sentences:[{text, lines}]}：还没写过 text 为空串、updated_at 为 null；auto=False 是他清除过 / 关掉了。"""
        m, p = self.meta(), self.ws.path(REL)
        text = p.read_text(encoding="utf-8").strip() if p.exists() else ""
        sents = [s for s in m.get("sentences") or [] if isinstance(s, dict)]
        if "".join(str(s.get("text") or "") for s in sents) != text.replace("\n", ""):
            sents = []  # 正文被手改过 / 对不上：不给依据
        shown = [{**s, "text": display_brand(s["text"]), "lines": [display_brand(ln) for ln in s.get("lines") or []]} for s in sents]
        return {"text": display_brand(text), "updated_at": int(m["updated_ms"]) if text and m.get("updated_ms") else None, "auto": bool(m.get("auto", True)), "sentences": shown}

    def today(self) -> str:
        return datetime.now(sch.get_tz(self.cfg.timezone or None)).strftime("%Y-%m-%d")

    def set_auto(self, on: bool) -> dict:
        """卡上的开关：关 = 以后不自动写（已有的 AI 内容保留，要删走 clear）；开 = 下次就写（今天的生成日作废）。"""
        m = self.meta()
        m["auto"] = bool(on)
        if on:
            m.pop("day", None)
        self._save(m)
        self.bus.emit(MEMORY_UPDATED, {"about_you": True})
        return self.get()

    def clear(self) -> dict:
        """用户清除：删掉 AI 写的内容并关掉自动回填（再开要自己打开）；用户手写的 USER.md 不动。"""
        with mc.batch(self.app) as ver:  # 删正文 + 改 sidecar：一段一版（删掉是这一版里的删除，不写成空内容）
            self._drop()
            m = self.meta()
            m.update(auto=False, sentences=[])
            m.pop("updated_ms", None)
            self._save(m)
            ver.record("memory: clear about_you")
        self.bus.emit(MEMORY_UPDATED, {"about_you": True})
        return self.get()

    def _drop(self) -> bool:
        p = self.ws.path(REL)
        if p.exists():
            p.unlink()
            mc.capture_drop(REL)  # 这一段开着 batch 时记成「这一版里删掉了」，回退到前一版拿得回原样
            return True
        return False

    def drop_text(self) -> None:
        """遗忘 / 改记忆（Portrait.clear 同步调）：写到的事可能被撤回了，AI 这段作废、保留 auto 与生成日，之后 due() 隔几小时重写。"""
        with mc.batch(self.app) as ver:
            if self._drop():
                m = self.meta()
                m.update(sentences=[])
                m.pop("updated_ms", None)
                self._save(m)
                ver.record("memory: drop about_you")

    # ---- 取材 ----
    def others_texts(self) -> list[str]:
        """来自别人写的话（消息 / 邮件）的有效条目：文件行与它们字面重合的去掉。"""
        cols = {r["name"] for r in self.db.all("PRAGMA table_info(memory_claims)")}
        if "origin" not in cols:
            return []
        return [r["text"] for r in self.db.all("SELECT text, origin FROM memory_claims WHERE status NOT IN ('forgotten','superseded','retracted','dropped') AND text!='' AND origin IS NOT NULL")
                if r["origin"].partition(":")[0] in OTHERS_ORIGINS]

    def memory_lines(self, rel: str) -> str:
        src: Portrait = self.portrait
        text = src.source(rel)
        thr, others = pol("forget.claim_overlap", 0.5), self.others_texts()
        keep = []
        for ln in text.splitlines():
            body = ln.strip().lstrip("-*+ ").strip()
            if body and (unsafe(body) or any(overlap(t, body) >= thr for t in others)):
                continue
            keep.append(ln)
        return "\n".join(keep).strip()

    def chat_lines(self) -> str:
        """近几天他在主聊天 / 侧聊里自己说的话（每条一行，去掉敏感的、被遗忘围栏挡住的、隐藏消息）。"""
        hours, limit = float(pol("page.about_chat_hours", 72)), int(pol("page.about_chat_lines", 30))
        q = ",".join("?" * len(CHAT_KINDS))
        rows = self.db.all(
            f"SELECT m.content FROM messages m JOIN sessions s ON s.session_id=m.session_id WHERE m.role='user' AND m.content!='' AND m.created_at>=? AND s.kind IN ({q})"
            " AND (m.meta NOT LIKE '%\"hidden\": true%' AND m.meta NOT LIKE '%\"hidden\":true%') ORDER BY m.created_at DESC LIMIT ?",
            (time.time() - hours * 3600, *CHAT_KINDS, limit * 3))
        from ..guard.safety import without_external

        out = []
        for r in rows:
            t = re.sub(r"\s+", " ", without_external(r["content"])).strip()[:120]
            if len(t) >= 6 and not unsafe(t):
                out.append("- " + t)
            if len(out) >= limit:
                break
        return "\n".join(reversed(out))

    # ---- 什么时候写 ----
    def due(self, at: float | None = None) -> str:
        """today 今天还没写过 / regen 内容被遗忘作废了、离上次写超过 portrait_min_gap_hours；auto 关了或今天写过返回空串。"""
        m = self.meta()
        if not m.get("auto", True):
            return ""
        gap = float(pol("page.portrait_min_gap_hours", 6)) * 3600
        if m.get("nosig_at") and (at or time.time()) - float(m["nosig_at"]) < gap:
            return ""
        if m.get("day") != self.today():
            return "today"
        if not self.ws.path(REL).exists() and (at or time.time()) - float(m.get("ran_at") or 0) >= gap:
            return "regen"
        return ""

    async def run_if_due(self, trigger: str = "review") -> dict:
        why = await write_off_loop(self.due)
        if not why:
            return {"outcome": "idle", "summary": "", "why": ""}
        return {**(await self.run(trigger=trigger)), "why": why}

    async def run(self, trigger: str = "heartbeat", force: bool = False) -> dict:
        """写一遍。每个本地日只写一次（force=手动「立即更新」才越过）；auto 关了不写（force 也不：他清除过就是不要）。"""
        async with self.guard.hold("about_you"):
            return await self._run(trigger, force)

    async def _run(self, trigger: str, force: bool) -> dict:
        wf = Workflow(self.app, "about_you", trigger)
        m = self.meta()
        if not m.get("auto", True):
            return wf.end("disabled", "他清除过或关了自动更新")
        if not force and not self.due():
            return wf.end("already_today", "今天已经写过")
        from .memory_files import profile_body

        mine = display_brand(profile_body(self.ws.read("USER.md") or ""))  # 他自己手写的：给模型当「不要重复也不要矛盾」的参照，不被覆盖
        user, mem, chat = await write_off_loop(
            lambda: (self.memory_lines("USER.md"), self.memory_lines("MEMORY.md"), self.chat_lines()))
        wf.code("collect", {"user_chars": len(user), "memory_chars": len(mem), "chat_lines": chat.count("\n") + bool(chat)})
        body = "".join(ln for ln in (user + "\n" + mem + "\n" + chat).splitlines() if not ln.lstrip().startswith("#"))
        if len(re.sub(r"[\-*+\s（）()：:]", "", body)) < int(pol("page.about_min_chars", 20)):
            m["nosig_at"] = time.time()  # 没材料：隔几小时再看，不让复核每 20 分钟记一次空运行
            self._save(m)
            return wf.end("no_signal", "记忆和近期对话里还没有可写的内容")
        (user_n, mem_n, chat_n), refs = Portrait.numbered(user, mem, chat)
        n = int(pol("page.about_chars", 240))
        sent = obj({"text": S, "refs": {"type": "array", "items": {"type": "integer"}}}, ["text", "refs"])
        res = await wf.model("about", role="memory_writer", llm_kind="memory.about_you", allow_no_change=True, schema=obj({"about": S, "sentences": {"type": "array", "items": sent}}, ["about"]),
                             task=prompts.render("steps/about_you", user=user_n or "（空）", memory=mem_n or "（空）", chat=chat_n or "（空）", mine=mine or "（空）", chars=n, no_record=self.app.forget.no_record()))
        if res.get("outcome") == NO_CHANGE or not (res.get("about") or "").strip():
            self._mark(m)
            return wf.end("no_change", "模型认为没有可写的")
        limit = n if re.search(r"[一-鿿]", res["about"]) else n * int(pol("page.portrait_en_factor", 3))
        kept, size, dropped = [], 0, 0
        for s in (x for x in res.get("sentences") or [] if isinstance(x, dict)):
            t = re.sub(r"\[\d+\]", "", str(s.get("text") or "")).replace(HYP, "").strip()
            lines = [refs[r] for r in dict.fromkeys(s.get("refs") or []) if r in refs]
            if not t or not lines or unsafe(t) or size + len(t) > limit:  # 没依据、碰敏感、超长的整句不要
                dropped += 1
                continue
            kept.append({"text": t, "lines": [clip(x.lstrip("-*+ ").strip(), 60) for x in lines]})
            size += len(t)
        if not kept:
            self._mark(m)
            return wf.end("no_change", f"模型给的句子都没有依据或不合规（丢 {dropped} 句）")
        text = "".join(s["text"] for s in kept)
        m.update(sentences=kept, updated_ms=int(time.time() * 1000))
        self._mark(m, save=False)
        with mc.batch(self.app) as ver:  # 正文 + sidecar 一版：按这一笔写下的字节记，段外不读盘
            self.ws.write(REL, text + "\n")
            mc.capture(REL, text + "\n")
            self._save(m)
            ver.record("memory: about_you")
        self.bus.emit(MEMORY_UPDATED, {"about_you": True})
        wf.code("write", {"chars": len(text), "sentences": len(kept), "dropped": dropped})
        return wf.end("written", f"关于你 {len(text)} 字")

    def _mark(self, m: dict, save: bool = True) -> None:
        m.update(day=self.today(), ran_at=time.time())
        m.setdefault("auto", True)
        m.pop("nosig_at", None)
        if save:
            self._save(m)
