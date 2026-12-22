# 安静时刻 Quiet-moment pass（B:self-improvement SI-QM-1..5）：主聊天一段长对话安静下来后，做一次有界的整理。
# 条件（代码，每 15 分钟查一次，见 tasks.py heartbeat-quiet）：最后一条消息后安静满 quiet.idle_min 分钟、自上次以来用户至少 quiet.min_user_turns 条、
# 自上次以来他又说了 min_user_turns 句、不在安静时段（不按每天次数限）（和主动推送同一个，proactive_settings.in_quiet）。满足才建 workflow：① 立刻跑一次记忆整理 ② quiet_lessons 找主聊天没写进 AGENTS.md 的做事教训
# → 代码核 handle、查重、条数上限 → 存成「提议」+ 出确认卡（agents_proposals），用户点采纳才追加到「教训」节末尾（用户 Q13）。不改、不删已有条目；不碰 SOUL / IDENTITY / USER。参数在 policies/self_improvement.toml [quiet]。
# 用法：await app.quiet_moment.run(trigger="manual", force=True)
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..base import design, locale as i18n
from .. import prompts
from ..store.db import now
from ..jobs.pipeline import NO_CHANGE, S, StepError, Workflow, obj

if TYPE_CHECKING:
    from ..app import App

AGENTS = "AGENTS.md"
HEAD = {"zh": "## 教训", "en": "## Lessons"}
KV_LAST, KV_DAY = "quiet_moment.last_at", "quiet_moment.day"
KV_RETRY = "quiet_moment.retry_at"  # 上次模型没交出结果：这之前不重来（水位没动，到点重扫同一段）
LESSON = obj({"lesson": S, "evidence": {"type": "array", "minItems": 1, "items": S}}, ["lesson", "evidence"])


def pol(key: str, default: Any) -> Any:
    return design.policy("self_improvement").get(key, default)


def _in_quiet_hours(local: datetime) -> bool:
    """SI-QM-1：安静时段用用户在「主动消息」里设的那一个（学到作息时用学到的），不另设一套。"""
    from ..initiative.proactive_settings import in_quiet

    return in_quiet(local)


def lesson_lines(text: str, lang: str = "zh") -> list[str]:
    """AGENTS.md「教训」节里的条目（'- ' 开头的行）。中英两种节标题都认。"""
    for h in (HEAD.get(lang, HEAD["zh"]), *HEAD.values()):
        if h in text:
            body = text.split(h, 1)[1]
            body = re.split(r"\n## ", body, maxsplit=1)[0]
            return [ln.strip() for ln in body.splitlines() if ln.strip().startswith("- ")]
    return []


def append_lessons(text: str, lines: list[str], lang: str = "zh") -> str:
    """只追加到「教训」节末尾；没有这一节就在文件末尾建一节。"""
    head = next((h for h in (HEAD.get(lang, HEAD["zh"]), *HEAD.values()) if h in text), None)
    add = "\n".join(lines)
    if not head:
        return (text.rstrip() + "\n\n" if text.strip() else "# AGENTS\n\n") + HEAD.get(lang, HEAD["zh"]) + "\n" + add + "\n"
    pre, post = text.split(head, 1)
    m = re.search(r"\n## ", post)
    sec, rest = (post[:m.start()], post[m.start():]) if m else (post, "")
    return pre + head + sec.rstrip() + "\n" + add + "\n" + rest


class QuietMoment:
    def __init__(self, app: "App"):
        self.app = app
        self.db = app.db
        self.ws = app.ws
        self.agents_proposals = None  # AGENTS.md 改动提议：装配时接上（entry/app_wiring.build_proposals）

    def _main(self, since: float) -> list[dict]:
        rows = self.db.all("SELECT message_id, role, content, created_at, meta FROM messages WHERE session_id='main' AND role IN ('user','assistant','tool')"
                           " AND created_at>? ORDER BY created_at", (since,))
        return [r for r in rows if not json.loads(r["meta"] or "{}").get("hidden")]

    def due(self) -> tuple[bool, str]:
        """SI-QM-1：满足条件才跑；返回 (是否该跑, 原因)。"""
        if not pol("quiet.enabled", True):
            return False, "disabled"
        t, tz = now(), self.app.tasks.tz
        local = datetime.now(tz)
        if _in_quiet_hours(local):
            return False, "quiet_hours"
        last_msg = self.db.one("SELECT MAX(created_at) AS t FROM messages WHERE session_id='main' AND role IN ('user','assistant')")["t"] or 0
        if not last_msg or t - last_msg < pol("quiet.idle_min", 45) * 60:
            return False, "not_idle"
        if float(self.db.kv_get(KV_RETRY) or 0) > t:
            return False, "retry_later"
        since = float(self.db.kv_get(KV_LAST) or 0)
        users = sum(1 for r in self._main(since) if r["role"] == "user")
        if users < pol("quiet.min_user_turns", 8):
            return False, "too_few_turns"
        return True, "due"

    def _mark(self) -> None:
        """今天跑了几次（每天上限按尝试算，失败也算一次）。水位另由 _advance 在走完后推进。"""
        day = datetime.now(self.app.tasks.tz).strftime("%Y-%m-%d")
        d = json.loads(self.db.kv_get(KV_DAY) or "{}")
        n = d.get("n", 0) + 1 if d.get("day") == day else 1
        self.db.kv_set(KV_DAY, json.dumps({"day": day, "n": n}))

    def _advance(self, at: float) -> None:
        """这段对话处理完了（提了教训、判断没有要补的、或教训已满留给主聊天）才推进水位；模型失败、让路、被暂停时不动，下次重来（G-D32-006）。"""
        self.db.kv_set(KV_LAST, str(at))
        self.db.kv_set(KV_RETRY, None)

    async def _memory(self, wf: Workflow) -> None:
        """① 记忆整理：复用现有管线，不等整点（它自己按水位线取这段对话）。走 heartbeat-memory 任务的运行记录占位，
        和整点那次互斥：那边正在跑就跳过这一步（同一段水位线窗口不处理两次）；这边跑着时整点那次会等下一轮。"""
        app = self.app
        jid = "heartbeat-memory"
        try:
            has_job = bool(self.db.one("SELECT 1 AS x FROM tasks WHERE job_id=?", (jid,)))
            if not has_job:
                mem = await app.memory.consolidate(trigger="quiet_moment")
                wf.code("memory", {"outcome": mem.get("outcome"), "run_id": mem.get("run_id")})
                return
            rid = app.tasks.claim_run(jid, "manual")
            if not rid:
                wf.code("memory", {"skipped": "整点记忆整理正在跑"})
                return
            from ..jobs import run_center

            async with run_center.yielded():
                row = await app.tasks.run(rid)
            wf.code("memory", {"task_run": rid, "status": (row or {}).get("status")}, status="succeeded" if (row or {}).get("status") == "succeeded" else "failed")
        except Exception as e:  # noqa: BLE001 记忆整理失败不挡教训这一步，留痕
            wf.code("memory", {"error": str(e)[:300]}, status="failed")

    async def run(self, trigger: str = "manual", force: bool = False) -> dict:
        ok, why = self.due()
        if not ok and not force:
            return {"outcome": "skipped", "reason": why}  # 条件不满足不建 workflow run；定时检查也不留 task_runs（tasks.run 先查 due）
        app, tz = self.app, self.app.tasks.tz
        lang = i18n.effective(app)
        since, t0 = float(self.db.kv_get(KV_LAST) or 0), now()
        rows = self._main(since)[-pol("quiet.window_messages", 120):]
        self._mark()
        wf = Workflow(app, "quiet_moment", trigger)
        wf.code("gate", {"reason": why, "messages": len(rows)})
        await self._memory(wf)
        agents = self.ws.read(AGENTS)
        existing = lesson_lines(agents, lang) + [ln for x in self.agents_proposals.pending() for ln in x["lines"]]  # 已在等他确认的也算已有
        if len(existing) >= pol("lessons.max_items", 30):  # SI-QM-4：满了不追加，留给主聊天整理
            self._advance(t0)
            return wf.end("no_change", f"教训已有 {len(existing)} 条，留给主聊天整理")
        ids = {r["message_id"] for r in rows}
        mc = pol("quiet.msg_chars", 600)
        who = {"user": "用户", "assistant": "助理", "tool": "工具结果"}
        transcript = "\n".join(f"[msg:{r['message_id']} {who[r['role']]} {datetime.fromtimestamp(r['created_at'], tz).strftime('%m-%d %H:%M')}] {r['content'][:mc]}"
                               for r in rows if r["content"]) or "（无）"
        n_max = pol("quiet.max_lessons", 2)
        try:
            out = await wf.model("quiet_lessons", role="alignment_writer", llm_kind="alignment.write", allow_no_change=True, tools=["file.read", "context.fetch"], max_tool_rounds=pol("quiet.tool_rounds", 2),
                                 schema=obj({"lessons": {"type": "array", "maxItems": n_max, "items": LESSON}}),
                                 task=prompts.render("steps/quiet_lessons", agents=agents[:pol("quiet.agents_md_chars", 4000)] or "（还没有）", transcript=transcript, max_lessons=n_max))
        except StepError as e:
            self.db.kv_set(KV_RETRY, str(now() + float(pol("quiet.retry_s", 1800))))
            return wf.end("failed", f"没交出结果：{str(e)[:300]}", status="failed")
        if out.get("outcome") == NO_CHANGE or not out.get("lessons"):
            self._advance(t0)
            return wf.end("no_change", "这段对话没有要补的教训")
        day, thr = datetime.now(tz).strftime("%Y-%m-%d"), pol("quiet.dup_overlap", 0.6)
        from ..feeds.ideas import trigrams

        def dup(a: str, b: str) -> bool:
            x, y = trigrams(a), trigrams(b)
            return bool(x and y) and len(x & y) / max(1, min(len(x), len(y))) > thr

        add, dropped = [], {"ungrounded": 0, "duplicate": 0}
        for les in out["lessons"][:n_max]:
            ev = [e.strip() for e in les.get("evidence") or [] if e.strip().startswith("msg:") and e.strip()[4:] in ids]  # SI-QM-3：代码核 handle
            text = re.sub(r"\s+", " ", les["lesson"]).strip()
            if not ev or not text:
                dropped["ungrounded"] += 1
                continue
            if any(dup(text, x) for x in existing + add):
                dropped["duplicate"] += 1
                continue
            refs = ", ".join(ev[:2])
            add.append(f"- {day} {text} ({refs})" if lang == "en" else f"- {day} {text}（{refs}）")  # SI-LOC-1：英文实例用半角括号
        wf.code("check_lessons", {"kept": len(add), **dropped})
        if not add:
            self._advance(t0)
            return wf.end("no_change", "提的教训没过出处或查重")
        # 不直接写 AGENTS.md（它每轮都注入，等于不经批准改自己的指令）：存成提议 + 主聊天一张确认卡，用户点采纳才追加（agents_proposals，用户 Q13）
        prop = self.agents_proposals.propose(add, lang, wf.run_id)
        self._advance(t0)
        if not prop:
            return wf.end("no_change", "提的教训已在 AGENTS.md 或已在等他确认")
        wf.code("propose", {"file": AGENTS, "proposed": len(prop["lines"]), "proposal_id": prop["id"]})
        return {**wf.end("proposed", f"AGENTS.md 提议 {len(prop['lines'])} 条教训，等用户确认"), "lessons": prop["lines"], "proposal_id": prop["id"]}
