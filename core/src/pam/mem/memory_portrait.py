# 记忆页顶部「我了解的你」（companion/design.md §3.6、prompts.md P19）：按 USER.md + MEMORY.md 写第二人称画像，按主题分段（page.portrait_themes），存 memory/portrait.md。
# 也是每轮注入给模型的整体了解（agent.prompt.runtime_files 用 for_prompt，docs/design/portrait.md §E），不再整份注入 MEMORY.md。
# 不含边界一节和敏感条目：边界节整节去掉，sensitivity=sensitive 的 claim 对应的行去掉（G1 的 claims 表还没有该列时只去边界节）。
# 用法：await app.portrait.run(trigger="manual")（心跳任务 heartbeat-memory-portrait 每晚调；复核每轮顺手 run_if_due()：还没有 / 旧格式 / 记忆改过一阵）；app.portrait.get() → {text, updated_at, sentences, themes}
from __future__ import annotations

import re
from typing import TYPE_CHECKING

from . import memory_commit as mc
from ..base import design
from .. import prompts
from ..store.events import MEMORY_UPDATED
from ..base.textsim import overlap
from .memory import display_brand, sensitivity_of
from ..jobs import bg as jobs_bg
from ..jobs.pipeline import NO_CHANGE, S, Workflow, obj

if TYPE_CHECKING:
    from ..app import App
    from ..store.events import EventBus
    from ..store.workspace import Workspace
    from ..store.db import DB

REL = "memory/portrait.md"
REL_REFS = "memory/portrait.json"
HYP = "（推断）"  # 给模型看的行尾标记：这一行只是推断  # 每句依据的是哪几行：[{text, lines:[行原文]}]（docs/design/portrait.md §C.5 第 4 步）
_BOUNDARY = re.compile(r"^#{1,6}\s*(边界|Boundaries?)\b", re.I)


def pol(key: str, default):
    return design.policy("memory").get(key, default)


def strip_boundary(md: str) -> str:
    """去掉「边界 / Boundaries」整节（到下一个同级或更高标题为止）。"""
    out, skip, level = [], False, 0
    for ln in md.splitlines():
        m = re.match(r"^(#{1,6})\s", ln)
        if m:
            if skip and len(m.group(1)) <= level:
                skip = False
            if _BOUNDARY.match(ln):
                skip, level = True, len(m.group(1))
                continue
        if not skip:
            out.append(ln)
    return "\n".join(out)


def clip(text: str, n: int) -> str:
    """按字符截到 n 以内，尽量停在句末。"""
    t = re.sub(r"\s+\n", "\n", (text or "").strip())
    if len(t) <= n:
        return t
    cut = t[:n]
    i = max(cut.rfind(p) for p in "。！？.!?")
    return cut[: i + 1] if i >= n // 2 else cut


class Portrait:
    def __init__(self, app: "App", db: "DB", ws: "Workspace", bus: "EventBus"):
        self.app = app
        self.db = db
        self.ws = ws
        self.bus = bus

    def themes(self) -> list[dict]:
        """画像主题 [{key, label}]（page.portrait_themes，按实例语言取名字）；最后一个兜底（不认识的 key 归它）。"""
        from ..base import locale as i18n

        lang = i18n.effective(self.app)
        rows = [t for t in pol("page.portrait_themes", []) if isinstance(t, dict) and t.get("key")] or [{"key": "other", "zh": "其他", "en": "Other"}]
        return [{"key": str(t["key"]), "label": str(t.get(lang) or t.get("zh") or t["key"])} for t in rows]

    def get(self) -> dict:
        """{text, updated_at, sentences, themes}；还没生成过 text 为空串、updated_at 为 null。
        themes：按主题分好的句子 [{key, label, sentences:[{text, claims}]}]，旧画像（句子没标主题）为空。"""
        p = self.ws.path(REL)
        if not p.exists():
            return {"text": "", "updated_at": None}
        text = p.read_text(encoding="utf-8").strip()
        sents = self.sentences(text)
        return {"text": display_brand(text), "updated_at": int(p.stat().st_mtime * 1000), "sentences": sents, "themes": self.grouped(sents)}

    def grouped(self, sents: list[dict]) -> list[dict]:
        if not sents or not all(s.get("theme") for s in sents):
            return []
        out = []
        for t in self.themes():
            mine = [{"text": s["text"], "claims": s["claims"]} for s in sents if s["theme"] == t["key"]]
            if mine:
                out.append({**t, "sentences": mine})
        return out

    def for_prompt(self, limit: int) -> str:
        """每轮注入的画像（agent.prompt.runtime_files）：按主题一行「主题：句子…」，超过 limit 字丢后面的句子；没有画像返回空串。"""
        portrait = self.get()
        text = portrait["text"]
        if not text:
            return ""
        rows = [(g["label"], [s["text"] for s in g["sentences"]]) for g in portrait["themes"]] or [("", [text])]
        out, size = [], 0
        for label, ss in rows:
            kept = []
            for s in ss:
                if size + len(s) > limit:
                    break
                kept.append(s)
                size += len(s)
            if kept:
                out.append((f"{label}：" if label else "") + "".join(kept))
        return "\n".join(out) if out else clip(text, limit)

    def sentences(self, text: str) -> list[dict]:
        """画像按句：[{text, claims:[依据的条目 id], theme}]。依据记的是文件里的行，这里按字面重合对回记忆页的条目；和整段对不上（手改过）就不给。"""
        import json

        from .memory_files import HIDDEN_STATUS

        p = self.ws.path(REL_REFS)
        try:
            sents = json.loads(p.read_text(encoding="utf-8")) if p.exists() else []
        except ValueError:
            return []
        if not isinstance(sents, list) or "".join(str(s.get("text") or "") for s in sents if isinstance(s, dict)) != text.replace("\n", ""):
            return []
        rows = self.db.all(f"SELECT claim_id, text FROM memory_claims WHERE status NOT IN ({','.join('?' * len(HIDDEN_STATUS))}) AND text!=''", HIDDEN_STATUS)
        thr = pol("forget.claim_overlap", 0.5)
        return [{"text": display_brand(s["text"]), "claims": list(dict.fromkeys(r["claim_id"] for ln in s.get("lines") or [] for r in rows if overlap(r["text"], ln) >= thr)),
                 **({"theme": s["theme"]} if s.get("theme") else {})} for s in sents]

    @staticmethod
    def numbered(*texts: str) -> tuple[list[str], dict[int, str]]:
        """给模型看的行编号（[n] 开头），标题行不编。返回编号后的各份文本和 {行号: 行原文}。"""
        refs: dict[int, str] = {}
        out = []
        for text in texts:
            lines = []
            for ln in text.splitlines():
                s = ln.strip().lstrip("-*+ ").strip()
                if not s or ln.lstrip().startswith("#"):
                    lines.append(ln)
                    continue
                refs[len(refs) + 1] = s.removesuffix(HYP)
                lines.append(f"[{len(refs)}] {s}")
            out.append(display_brand("\n".join(lines)))  # refs 仍指向原文，供画像核对依据
        return out, refs

    def sensitive_texts(self) -> list[str]:
        cols = {r["name"] for r in self.db.all("PRAGMA table_info(memory_claims)")}
        if "sensitivity" not in cols:
            return []
        return [r["text"] for r in self.db.all("SELECT text FROM memory_claims WHERE sensitivity='sensitive' AND status NOT IN ('forgotten','superseded')") if r["text"]]

    def pending_texts(self) -> list[str]:
        """待印证的条目（只在聊天截图里看到，memory_review.pending）：画像正文不写。"""
        rv = getattr(self.app, "memory_review", None)
        ids = sorted(rv.pending()) if rv is not None else []
        if not ids:
            return []
        return [r["text"] for r in self.db.all(f"SELECT text FROM memory_claims WHERE claim_id IN ({','.join('?' * len(ids))})", ids) if r["text"]]

    def hypotheses(self) -> list[str]:
        """还只是推断的条目（只从一份材料看出来、没被印证也没被用户确认）：画像里不能写成确定的事。"""
        cols = {r["name"] for r in self.db.all("PRAGMA table_info(memory_claims)")}
        if "hypothesis" not in cols:
            return []
        return [r["text"] for r in self.db.all(
            "SELECT text FROM memory_claims WHERE hypothesis=1 AND status NOT IN ('forgotten','superseded','expired') AND text!=''")]

    def low_signal(self) -> tuple[list[str], list[str]]:
        """来自高频低信息来源（inference.low_signal_origins，如屏幕记录）的有效条目：(最新的 page.portrait_low_signal_lines 条, 其余)。"""
        heads = tuple(f"{h}:" for h in design.policy("memory").get("inference.low_signal_origins", ["screen"]))
        cols = {r["name"] for r in self.db.all("PRAGMA table_info(memory_claims)")}
        if not heads or "origin" not in cols:
            return [], []
        at = "COALESCE(observed_at, created_at)" if "observed_at" in cols else "created_at"
        rows = [r["text"] for r in self.db.all("SELECT text, origin FROM memory_claims WHERE status NOT IN ('forgotten','superseded','expired','retracted','dropped')"
                                                    f" AND text!='' AND origin IS NOT NULL ORDER BY {at} DESC") if r["origin"].startswith(heads)]
        n = max(0, int(pol("page.portrait_low_signal_lines", 3)))
        return rows[:n], rows[n:]

    def _source_ctx(self) -> tuple[list[str], list[str], list[str], list[str]]:
        return self.sensitive_texts() + self.pending_texts(), self.hypotheses(), *self.low_signal()

    def _sources(self) -> tuple[str, str]:
        ctx = self._source_ctx()
        return self._source_with("USER.md", ctx), self._source_with("MEMORY.md", ctx)

    def source(self, rel: str) -> str:
        """给模型看的文件：去掉边界节、注释、标题行，再去掉和敏感 / 待印证 claim 字面重合的行；高频低信息来源的行只留最新几行。"""
        return self._source_with(rel, self._source_ctx())

    def _source_with(self, rel: str, ctx: tuple[list[str], list[str], list[str], list[str]]) -> str:
        md = strip_boundary(self.ws.read(rel) or "")
        md = re.sub(r"<!--.*?-->", "", md, flags=re.S)
        sens, hyp, low_keep, low_drop = ctx
        thr = pol("forget.claim_overlap", 0.5)
        keep = []
        for ln in md.splitlines():
            s = ln.strip()
            if not s or s.startswith("# ") or re.fullmatch(r"[-*+ ]*[^：:\s][^：:]{0,24}[：:]", s):  # 标题、模板里没填的“标签：”行
                continue
            body = s.lstrip("-*+ ").strip()
            if sens and any(overlap(t, body) >= thr for t in sens):
                continue
            if sensitivity_of(body, None) == "sensitive":
                continue  # 敏感词兜底：claim 和文件行措辞不同（带到期标记、换了说法）时也拦（真模型验收：抗抑郁药进了画像）
            if low_drop:  # 屏幕记录这类的行彼此很像：按最像的那条算它是哪条
                score, best = max((overlap(t, body), t in low_keep) for t in low_keep + low_drop)
                if score >= thr and not best:
                    continue
            ln = re.sub(r"\s*[（(](到|until)\s[^）)]*[）)]", "", ln)  # 到期标记不给模型看
            keep.append(ln + HYP if hyp and any(overlap(t, body) >= thr for t in hyp) else ln)
        return "\n".join(keep).strip()

    def drop_lines(self, hit) -> int:
        """遗忘：画像文件按行删掉命中的行（hit(line) 为真），其余行不动；返回删了几行。不再整段作废。
        删哪几行在短提交段里按最新内容算（段外的旧内容不整份覆写回去）。"""
        p = self.ws.path(REL)
        if not p.exists():
            return 0
        box = {"n": 0}

        def trim(latest: str) -> str:
            lines = latest.split("\n")
            kept = [ln for ln in lines if not (ln.strip() and hit(ln))]
            box["n"] = len(lines) - len(kept)
            return "\n".join(kept)

        res = mc.commit(self.app, mc.Change(why="forget portrait lines", msg="memory: forget portrait lines", files=[mc.FileIntent(REL, transform=trim)]))
        if not res.ok or not box["n"]:
            return 0
        mc.record(self.app, res, "memory: forget portrait lines")
        return box["n"]

    def clear(self) -> None:
        """整段作废（称呼 / 进门 / 记忆页整份保存这些改了来源文字的路径）：画像和引用 sidecar 一起删、下次重写。
        「关于你」的 AI 段同理作废（用户手写的 USER.md 不动）。"""
        ay = getattr(self.app, "about_you", None)
        if ay is not None:
            ay.drop_text()
        p, q = self.ws.path(REL), self.ws.path(REL_REFS)
        if p.exists() or q.exists():
            done = mc.commit(self.app, mc.Change(why="drop portrait", msg="memory: drop portrait",
                                                files=[mc.FileIntent(REL_REFS, remove=True), mc.FileIntent(REL, remove=True)]))
            mc.record(self.app, done, "memory: drop portrait")  # 这一版按交来的删除名单记：tree 里这两页不存在，回退到前一版拿得回原文

    @staticmethod
    def _signal(user: str, mem: str) -> bool:
        """只剩标题或模板说明时不写，记忆页显示空态。"""
        body = "".join(ln for ln in (user + "\n" + mem).splitlines() if not ln.lstrip().startswith("#"))
        return len(re.sub(r"[\-*+\s（）()：:]", "", body)) >= pol("page.portrait_min_chars", 20)

    def due(self, at: float | None = None, changed: bool = False) -> str:
        """该不该现在重写画像（不带定时：复核每一轮顺手问，画像目标的 loop 接管复核后同样如此）。
        missing 还没有（或被遗忘 / 修改作废了）/ old_format 旧画像句子没分主题 / changed 记忆改过、离上次写超过 page.portrait_min_gap_hours；
        不用写返回空串。记忆里还没有可写的内容时也是空串，免得每轮记一次 no_signal。
        changed=True：调用方知道记忆改过（复核改了条目的把握，文件本身没动）——间隔照守。"""
        import time

        p = self.ws.path(REL)
        if not p.exists() or not self.grouped(self.sentences(p.read_text(encoding="utf-8").strip())):
            why = "missing" if not p.exists() else "old_format"
            return why if self._signal(*self._sources()) else ""
        written = p.stat().st_mtime
        newer = max((f.stat().st_mtime for f in (self.ws.path("USER.md"), self.ws.path("MEMORY.md")) if f.exists()), default=0)
        if (changed or newer > written) and (at or time.time()) - written >= float(pol("page.portrait_min_gap_hours", 6)) * 3600:
            return "changed"
        return ""

    async def run_if_due(self, trigger: str = "review", changed: bool = False) -> dict:
        """due() 说该写就写一遍：返回 run() 的结果加 why；不用写返回 {outcome: "idle"}。"""
        why = await jobs_bg.current().thread(lambda: self.due(changed=changed), kind="memory", name="memory.portrait.due")
        if not why:
            return {"outcome": "idle", "summary": "", "why": ""}
        return {**(await self.run(trigger=trigger)), "why": why}

    async def run(self, trigger: str = "manual") -> dict:
        async with self.app.memory_guard.hold("memory_portrait"):  # 和整理、复核、关系整理同一把锁（复核里顺手重写时不重复拿）
            return await self._run(trigger)

    async def _run(self, trigger: str) -> dict:
        wf = Workflow(self.app, "memory_portrait", trigger)
        user, mem = await jobs_bg.current().thread(self._sources, kind="memory", name="memory.portrait.sources")
        wf.code("collect", {"user_chars": len(user), "memory_chars": len(mem)})
        en = self.app.cfg.language == "en"
        if not self._signal(user, mem):
            return wf.end("no_signal", "There isn't enough information for a profile yet." if en else "还没有足够的信息生成个人画像。")
        n = pol("page.portrait_chars", 400)
        per = max(1, int(pol("page.portrait_theme_sentences", 3)))
        themes = self.themes()
        keys = [t["key"] for t in themes]
        (user_n, mem_n), refs = self.numbered(user, mem)
        sent = obj({"theme": S, "text": S, "refs": {"type": "array", "items": {"type": "integer"}}}, ["text", "refs"])  # 不认识的主题归最后一个，不让整步失败
        res = await wf.model("portrait", role="memory_writer", llm_kind="memory.portrait", allow_no_change=True, schema=obj({"portrait": S, "sentences": {"type": "array", "items": sent}}, ["portrait"]),
                             task=prompts.render("steps/memory_portrait", user=user_n or "（空）", memory=mem_n or "（空）", chars=n, per_theme=per, no_record=self.app.forget.no_record(),
                                                 themes="\n".join(f"- {t['key']}：{t['label']}" for t in themes)))
        if res.get("outcome") == NO_CHANGE or not (res.get("portrait") or "").strip():
            return wf.end("no_change", "No profile updates." if en else "个人画像暂无更新。")
        # 英文按字符数放宽（200 个汉字≈ 3 倍英文字符）
        limit = n if re.search(r"[一-鿿]", res["portrait"]) else n * pol("page.portrait_en_factor", 3)
        # 每句都要追得到依据：模型按句给了行号的，行号真的存在才留这一句，整段 = 留下的句子连起来；没按句给（旧提示词覆盖）就照整段写，记忆页不出依据
        # 主题按 page.portrait_themes 的顺序排、每个主题最多 per 句；不认识的主题归最后一个
        kept, size, count = [], 0, {}
        raw = [s for s in res.get("sentences") or [] if isinstance(s, dict)]
        raw.sort(key=lambda s: keys.index(s.get("theme")) if s.get("theme") in keys else len(keys) - 1)
        for s in raw:
            t = re.sub(r"\[\d+\]", "", str(s.get("text") or "")).replace(HYP, "").strip()
            lines = [refs[r] for r in dict.fromkeys(s.get("refs") or []) if r in refs]
            theme = s.get("theme") if s.get("theme") in keys else keys[-1]
            if not t or not lines or size + len(t) > limit or count.get(theme, 0) >= per:
                continue
            kept.append({"text": t, "lines": lines, "theme": theme})
            count[theme] = count.get(theme, 0) + 1
            size += len(t)
        # 一个主题一段；sentences() 比对时去掉换行
        text = "\n".join("".join(s["text"] for s in kept if s["theme"] == k) for k in keys if count.get(k)) if kept \
            else clip(re.sub(r"\[\d+\]", "", res["portrait"]).replace(HYP, ""), limit)
        import json

        if (await jobs_bg.current().thread(self._sources, kind="memory", name="memory.portrait.recheck")) != (user, mem):
            return wf.end("user_changed", "Memories changed. The profile will update next time." if en else "记忆有变化，个人画像将在下次更新。")
        # 画像正文和引用 sidecar 是同一笔：一起在短提交段里落，核用户代数；不再是「先写一边、再写另一边」
        committed = await mc.awrite_prompt(self.app, REL, text + "\n", why="portrait",  # 画像每轮注入：走 PromptSurface 通道（过密钥判定）
                                           extra=[mc.FileIntent(REL_REFS, after=json.dumps(kept, ensure_ascii=False) if kept else None, remove=not kept)])
        if not committed.ok:
            if committed.outcome == "secret_rejected":  # 守卫拦下：画像里出现了密钥 / 证件号之类，这一版不写
                return wf.end("secret_rejected", "The profile was not saved because it may contain sensitive information." if en else "个人画像可能包含敏感信息，未保存。")
            return wf.end("user_changed", "Memories changed. The profile will update next time." if en else "记忆有变化，个人画像将在下次更新。")
        await mc.arecord(self.app, committed, "memory: portrait")
        self.bus.emit(MEMORY_UPDATED, {"portrait": True})  # 记忆页收到 memory.updated 重拉 memory.page
        wf.code("write", {"chars": len(text), "sentences": len(kept), "themes": len(count), "dropped": len(res.get("sentences") or []) - len(kept)})
        return wf.end("written", f"Profile updated ({len(text)} characters)" if en else f"画像 {len(text)} 字")
