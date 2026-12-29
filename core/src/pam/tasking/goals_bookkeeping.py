# 目标记账管线（P2-3，依据 Muse self_improvement/goals_bookkeeping 改写）：让目标和追踪项不靠聊到才更新。
# window(code：水位后的可见对话) → gate（没有新对话且今天已刷新过就结束）→ chunk(code) → propose（每块提议 create/update/close/reopen，引用 msg:id）
# → group(code：按目标归组) → evaluate（每个目标最多留一个操作）→ verify(code：证据、来源、开关、状态) → pulse（每天最多一次：进行中的目标重算 momentum、关掉已了结的追踪项）
# → apply(code：一次写入)。用户目标在这里不关：他说做完了只记一条进展，留到对话里问他确认再关（GT-G12）。
# 后台关掉的追踪项不播庆祝。参数：policies/goals.toml [bookkeeping]（docs/design/goals.md）。用法：await app.goals_bookkeeping.run(trigger="manual")
from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import TYPE_CHECKING

from ..base import design, locale as i18n
from .. import prompts
from ..store.db import now
from ..base.goal_kind import is_user_goal
from .goals import MOMENTUM
from .temporal import evaluate_ephemeral_goal, is_ephemeral_dated_goal
from ..jobs.pipeline import NO_CHANGE, S, Workflow, obj

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.goals_bookkeeping")
WM = "goals_bookkeeping.watermark"
FAILS = "goals_bookkeeping.fails"  # 同一个水位连着失败几次：{wm, n}
SKIPPED = "goals_bookkeeping.skipped"  # 最近一次因反复失败跳过的窗口：{from, to, n, error, at}
PULSED = "goals_bookkeeping.pulsed_on"
PULSE_SEEN = "goals_bookkeeping.pulse_seen"
SESSION_KINDS = ["main", "side", "goal"]
ACTIONS = ("create", "update", "close", "reopen")
STATUS = {"type": "string", "enum": list(MOMENTUM)}
EVIDENCE = {"type": "array", "items": S}
OP = obj({"action": {"type": "string", "enum": list(ACTIONS)}, "goal_id": S, "title": S, "summary": S, "description": S,
          "momentum": S, "momentum_status": STATUS, "update_title": S, "update_summary": S, "evidence": EVIDENCE, "reason": S},
         ["action", "evidence", "reason"])
PROPOSE_SCHEMA = obj({"ops": {"type": "array", "items": OP}})
EVALUATE_SCHEMA = obj({"decisions": {"type": "array", "items": obj({"group": S, "keep": {"type": "integer", "minimum": 0}, "reason": S})}})
PULSE_SCHEMA = obj({"refresh": {"type": "array", "items": obj({"goal_id": S, "momentum": S, "momentum_status": STATUS, "reason": S}, ["goal_id", "reason"])},
                    "close": {"type": "array", "items": obj({"goal_id": S, "reason": S})}}, [])
READ_TOOLS = ["context.fetch"]  # 往前翻对话；目标全文已在账本里


def pol(key: str, default):
    return design.policy("goals").get(f"bookkeeping.{key}", default)


class GoalsBookkeeping:
    def __init__(self, app: "App"):
        self.app = app
        self.db = app.db

    # ---------- 窗口 ----------
    def window(self) -> tuple[list[dict], float]:
        """水位之后的可见消息（主聊天、旁聊、目标讨论线程）：隐藏回合、后台交接、分叉复制来的不算。第一次跑只往回看 first_lookback_h 小时。"""
        raw = self.db.kv_get(WM)
        since = float(raw) if raw else now() - float(pol("first_lookback_h", 48)) * 3600
        limit = max(1, int(pol("max_messages", 120)))
        kinds = [k for k in pol("session_kinds", SESSION_KINDS) if isinstance(k, str)] or SESSION_KINDS
        rows = self.db.all("SELECT m.message_id, m.role, m.content, m.created_at, m.meta FROM messages m JOIN sessions s ON s.session_id=m.session_id"
                           f" WHERE m.role IN ('user','assistant') AND m.content!='' AND m.created_at>? AND s.kind IN ({','.join('?' * len(kinds))})"
                           " ORDER BY m.created_at LIMIT ?", (since, *kinds, limit))
        out = [r for r in rows if not (m := json.loads(r["meta"] or "{}")).get("hidden") and not m.get("forked_from")]
        return out, max([r["created_at"] for r in rows] + [since])

    def _transcript(self, rows: list[dict]) -> str:
        tz, en = self.app.tasks.tz, i18n.effective(self.app) == "en"
        who = {"user": "user" if en else "用户", "assistant": "assistant" if en else "助理"}
        chars = int(pol("message_chars", 800))
        return "\n".join(f"[msg:{r['message_id']} {who.get(r['role'], who['assistant'])} {datetime.fromtimestamp(r['created_at'], tz).strftime('%Y-%m-%d %H:%M')}] "
                         f"{r['content'][:chars]}" for r in rows)

    def _ledger(self, status: str | None = "active") -> list[dict]:
        return self.app.goals.list(status)

    def _ledger_text(self, tracking: bool) -> str:
        """账本：进行中的目标（追踪开着时加追踪项和关掉的追踪项），用户自己的目标在前（Familiar 接来的目标在后）、进行中的在前、各按最近更新排，最多 ledger_limit 条（篇幅）；
        关掉多久的追踪项还能重开不由天数定：每条带状态和更新日期，他是不是要重新开始由 propose 这一步看对话判断。
        每条带 description 开头和工作文件路径，供判断"是不是同一件事、属于哪个目标"（GT-K03）。"""
        items = [g for g in self._ledger("active") if tracking or (g.get("source") or "user_goal") == "user_goal"]
        if tracking:
            items += [g for g in self._ledger("completed") if (g.get("source") or "user_goal") == "assistant_tracking"]
        items = sorted(items, key=lambda g: (is_user_goal(g), g["status"] == "active", g["updated_at"]), reverse=True)[: max(1, int(pol("ledger_limit", 40)))]
        tz, chars = self.app.tasks.tz, int(pol("description_chars", 200))
        lines = []
        for g in items:
            ups = self.app.goals.recent_updates(g["goal_id"], 2)
            recent = "；".join(u["title"] + (f"：{u['summary']}" if u["summary"] else "") for u in ups)
            user = (g.get("source") or "user_goal") == "user_goal"
            desc = " ".join((g.get("description") or "").split())[:chars]
            lines.append(f"- goal_id={g['goal_id']} [{'用户目标' if user else '追踪项'}，"
                         f"{'进行中' if g['status'] == 'active' else '已完成'}] {g['title']}｜summary：{g['summary'] or '（空）'}｜说明：{desc or '（空）'}"
                         f"｜momentum：{g['momentum'] or '（空）'}（{g['momentum_status']}）｜最近：{recent or '（无）'}"
                         + (f"｜工作文件：{self.app.goals.goal_file(g)}" if user else "")
                         + f"｜更新于 {datetime.fromtimestamp(g['updated_at'], tz).strftime('%Y-%m-%d')}")
        return "\n".join(lines) or "（还没有任何目标或追踪项）"

    # ---------- 管线 ----------
    async def run(self, trigger: str = "manual", force: bool = False) -> dict:
        wf = Workflow(self.app, "goals_bookkeeping", trigger)
        try:
            out = await self._run(wf, force)
        except Exception as e:  # 模型步骤交不出合格结果等：记失败，水位不动，下次重来；同一窗口连着失败 skip_after_failures 次就跳过并告警
            wf.fail(f"{type(e).__name__}: {e}")
            self._failed(f"{type(e).__name__}: {e}")
            raise
        self.db.kv_set(FAILS, None)
        return out

    def _failed(self, err: str) -> None:
        """G-D10-20：一段对话总让模型交不出结果（内容太长、格式总不对）时，不能每小时都卡在这里、后面的对话也永远记不上账。"""
        raw = self.db.kv_get(WM) or ""
        try:
            st = json.loads(self.db.kv_get(FAILS) or "{}")
        except ValueError:
            st = {}
        n = int(st.get("n") or 0) + 1 if st.get("wm") == raw else 1
        if n < max(1, int(pol("skip_after_failures", 3))):
            self.db.kv_set(FAILS, json.dumps({"wm": raw, "n": n}))
            return
        _, new_wm = self.window()
        self.db.kv_set(WM, str(new_wm))
        self.db.kv_set(FAILS, None)
        self.db.kv_set(SKIPPED, json.dumps({"from": float(raw) if raw else None, "to": new_wm, "n": n, "error": err[:300], "at": now()}))
        log.error("goals bookkeeping: the same window failed %d times in a row, skipped it (%s -> %s): %s", n, raw or "-", new_wm, err[:300])

    async def _run(self, wf: Workflow, force: bool) -> dict:
        app = self.app
        swept_goals = app.goals.sweep_expired()
        swept_tasks = app.tasks.expire()
        if swept_goals or swept_tasks:
            wf.code("sweep_expired", {"goals": [x["goal_id"] for x in swept_goals], "tasks": swept_tasks})
        # 开跑时的账本：模型几步要一阵子，期间用户 / 主聊天改过的字段到写回时不盖掉（T-028，_fresh）
        self._base = {g["goal_id"]: g for g in self.db.all("SELECT goal_id, status, summary, momentum, momentum_status FROM goals")}
        rows, new_wm = self.window()
        today = datetime.now(app.tasks.tz).strftime("%Y-%m-%d")
        pulse_due = bool(self._ledger("active")) and (self.db.kv_get(PULSED) != today or force)
        wf.code("window", {"messages": len(rows), "user_messages": sum(r["role"] == "user" for r in rows), "pulse_due": pulse_due})
        if not rows and not pulse_due:
            self.db.kv_set(WM, str(new_wm))
            if swept_goals or swept_tasks:
                applied = {"retired": [x["goal_id"] for x in swept_goals]} if swept_goals else {}
                return {**wf.end("updated", f"自动归档 {len(swept_goals)} 个过期目标、结束 {swept_tasks} 个过期任务"), "applied": applied}
            return wf.end("no_new_signal", "没有新的可见对话，今天也已刷新过")
        tracking = bool(design.policy("goals").get("tracking.enabled", False))
        staged: list[dict] = []
        if rows:
            size = max(1, int(pol("chunk_messages", 40)))
            chunks = [rows[i:i + size] for i in range(0, len(rows), size)]
            wf.code("chunk", {"chunks": len(chunks)})
            for i, ch in enumerate(chunks):
                out = await wf.model(f"propose_{i + 1}" if len(chunks) > 1 else "propose", role="goals", llm_kind="goal.bookkeeping", schema=PROPOSE_SCHEMA, allow_no_change=True,
                                     tools=READ_TOOLS, max_tool_rounds=2,
                                     task=prompts.render("steps/goals_propose", ledger=self._ledger_text(tracking), transcript=self._transcript(ch),
                                                         tracking=("可以" if tracking else "现在不开追踪项：不要提 create 和 reopen，和用户目标有关的记在那个目标上"),
                                                         today=today))
                if out.get("outcome") != NO_CHANGE:
                    staged += [dict(op, chunk=i) for op in out.get("ops") or []]
        groups = self._group(staged)
        wf.code("group", {"ops": len(staged), "groups": {k: len(v) for k, v in groups.items()}})
        chosen = await self._evaluate(wf, groups, today, tracking) if groups else []
        ids = {r["message_id"] for r in rows}
        users = {r["message_id"] for r in rows if r["role"] == "user"}
        ok, dropped = self._verify(chosen, ids, users, tracking)
        wf.code("verify", {"kept": len(ok), "dropped": dropped})
        refresh, close = ([], [])
        if pulse_due:  # 每天最多一次；这一小时的记账操作不额外触发 pulse
            refresh, close = await self._pulse(wf, today, ok, tracking)
        applied = self._apply(ok, refresh, close)
        if swept_goals:
            applied["retired"] = list(dict.fromkeys([*(x["goal_id"] for x in swept_goals), *(applied.get("retired") or [])]))
        wf.code("apply", applied)
        self.db.kv_set(WM, str(new_wm))  # 走完才推进：中途出错这段窗口下次重来
        if pulse_due:
            self.db.kv_set(PULSED, today)
        n = sum(len(v) for v in applied.values())
        return {**wf.end("updated" if n else "no_change", f"改了 {n} 处"), "applied": applied}

    @staticmethod
    def _group(ops: list[dict]) -> dict[str, list[dict]]:
        """同一个目标的提议归一组；create 按标题归组（同一件事别开两个）。"""
        out: dict[str, list[dict]] = {}
        for op in ops:
            key = op.get("goal_id") if op.get("action") != "create" else "new:" + (op.get("title") or "").strip().lower()
            out.setdefault(key or "?", []).append(op)
        return out

    async def _evaluate(self, wf: Workflow, groups: dict[str, list[dict]], today: str, tracking: bool) -> list[dict]:
        """每组最多留一个操作（Muse evaluate：一个目标一次评估、至多一个操作）。只有一个提议的组也过一遍：keep=0 表示都不要。"""
        names = list(groups)
        text = "\n\n".join(f'<group id="g{i + 1}" key="{k}">\n' + "\n".join(f"{j + 1}. {json.dumps({x: v for x, v in op.items() if x != 'chunk'}, ensure_ascii=False)}"
                                                                         for j, op in enumerate(groups[k])) + "\n</group>" for i, k in enumerate(names))
        out = await wf.model("evaluate", role="goals", llm_kind="goal.bookkeeping", kind="judge", schema=EVALUATE_SCHEMA, allow_no_change=True,
                             task=prompts.render("steps/goals_evaluate", ledger=self._ledger_text(tracking), groups=text, today=today))
        if out.get("outcome") == NO_CHANGE:
            return []
        picked = []
        for d in out.get("decisions") or []:
            try:
                k = names[int(str(d.get("group", "")).lstrip("g")) - 1]
            except (ValueError, IndexError):
                continue
            keep = int(d.get("keep") or 0)
            if 1 <= keep <= len(groups[k]) and all(p["_group"] != k for p in picked):
                picked.append({**groups[k][keep - 1], "_group": k})
        return picked

    def _verify(self, ops: list[dict], ids: set[str], users: set[str], tracking: bool) -> tuple[list[dict], list[dict]]:
        """代码校验：证据必须是这段窗口里的消息；用户目标不经这里新建、重开或关闭（close 改成记一条进展，留到对话里问他确认，
        GT-G12：代码判断不了那句话是不是在说做完了）；追踪关着时追踪项一律不动。"""
        ok, bad = [], []
        titles = {g["title"].strip().lower() for g in self._ledger("active")}
        cap = int(pol("max_ops", 10))
        for op in ops:
            ev = [e.removeprefix("msg:") for e in op.get("evidence") or []]
            act, why = op.get("action"), ""
            g = None
            if op.get("goal_id"):
                g = self.db.one("SELECT * FROM goals WHERE goal_id=?", (op["goal_id"],))
            src = (g or {}).get("source") or "user_goal"
            if not ev or any(e not in ids for e in ev):
                why = "证据不是这段对话里的消息"
            elif act == "create":
                if not tracking:
                    why = "追踪项没开"
                elif not (op.get("title") or "").strip() or len(op["title"]) > 120:
                    why = "标题为空或太长"
                elif op["title"].strip().lower() in titles:
                    why = "已经有同名的目标或追踪项"
                elif not set(ev) & users:
                    why = "没有用户自己的话作依据"
            elif not g:
                why = "目标不存在"
            elif act == "update" and g["status"] != "active":
                why = "目标不在进行中"
            elif act == "update" and not any(op.get(k) for k in ("summary", "momentum", "momentum_status", "update_title")):
                why = "没有要改的内容"
            elif act == "close" and g["status"] != "active":
                why = "已经关了"
            elif src == "assistant_tracking" and not tracking:
                why = "追踪项没开"
            elif act == "close" and src == "user_goal" and not set(ev) & users:
                why = "用户目标的进展要有用户自己的话作依据"
            elif act == "reopen" and (src != "assistant_tracking" or not tracking):
                why = "只有追踪项能在这里重新打开"
            elif act == "reopen" and (g["status"] != "completed" or not set(ev) & users):
                why = "没关过，或者没有用户说要重新开始"
            if not why and len(ok) >= cap:
                why = f"超过一次 {cap} 个操作的上限"
            if not why and act == "close" and src == "user_goal":  # 常青用户目标不在后台关；过期/作废的一次性出行或订票目标允许归档
                if is_ephemeral_dated_goal(g, tz=self.app.tasks.tz) and evaluate_ephemeral_goal(g, now_ts=now(), tz=self.app.tasks.tz) is not None:
                    op = {**op, "action": "retire"}
                else:
                    op = {**op, "action": "update", "close_requested": True,
                          "update_title": op.get("update_title") or i18n.t("goal.update_maybe_done", i18n.effective(self.app))}
            (bad if why else ok).append({**op, **({"why": why} if why else {})})
            if act == "create" and not why:
                titles.add(op["title"].strip().lower())
        return ok, [{"action": b.get("action"), "goal_id": b.get("goal_id"), "title": b.get("title"), "why": b["why"]} for b in bad]

    def _pulse_seen(self) -> dict[str, float]:
        try:
            raw = json.loads(self.db.kv_get(PULSE_SEEN) or "{}")
            return {str(k): float(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
        except (ValueError, TypeError):
            return {}

    def _select_pulse_batch(self, candidates: list[dict], limit: int) -> list[dict]:
        """按上次刷新时间轮转选批（LRU），避免永远只切前 30 条饿死其余目标；
        同时保证用户自己的目标与接手/追踪目标按配额各自轮转，互不饿死。"""
        seen = self._pulse_seen()
        own = [g for g in candidates if is_user_goal(g)]
        other = [g for g in candidates if not is_user_goal(g)]
        own.sort(key=lambda g: seen.get(g["goal_id"], 0.0))
        other.sort(key=lambda g: seen.get(g["goal_id"], 0.0))
        if not other:
            return own[:limit]
        if not own:
            return other[:limit]
        other_min = min(len(other), max(1, limit // 3)) if limit >= 2 else 0
        own_take = min(len(own), limit - other_min)
        other_take = min(len(other), limit - own_take)
        extra_own = min(len(own) - own_take, limit - own_take - other_take)
        return own[:own_take + extra_own] + other[:other_take]

    def _mark_pulsed(self, batch: list[dict], active_ids: set[str]) -> None:
        seen = {k: v for k, v in self._pulse_seen().items() if k in active_ids}
        t = now()
        for g in batch:
            seen[g["goal_id"]] = t
        self.db.kv_set(PULSE_SEEN, json.dumps(seen))

    async def _pulse(self, wf: Workflow, today: str, ops: list[dict], tracking: bool) -> tuple[list[dict], list[dict]]:
        """刷新：进行中的目标按今天重算 momentum（倒计时、重复事项的上次和下次），关掉窗口已过的追踪项与过期一次性行程/订票目标。
        追踪关着时只看用户目标；这一轮记账已经动过的目标不再改（不覆盖刚记下的事实）；按上次脉冲时间轮转覆盖所有进行中目标。"""
        touched = {o["goal_id"] for o in ops if o.get("goal_id")}
        active = self._ledger("active")
        candidates = [g for g in active if (tracking or (g.get("source") or "user_goal") == "user_goal") and g["goal_id"] not in touched]
        goals = self._select_pulse_batch(candidates, max(1, int(pol("pulse_limit", 30))))
        if not goals:
            return [], []
        tz = self.app.tasks.tz
        text = "\n\n".join(f"<goal goal_id=\"{g['goal_id']}\" kind=\"{'追踪项' if (g.get('source') or 'user_goal') == 'assistant_tracking' else '用户目标'}\">\n"
                           f"{self.app.goals.scope_item(g)}\n更新于：{datetime.fromtimestamp(g['updated_at'], tz).strftime('%Y-%m-%d')}\n</goal>" for g in goals)
        weekday = datetime.now(tz).strftime("%A")
        out = await wf.model("pulse", role="goals", llm_kind="goal.bookkeeping", schema=PULSE_SCHEMA, allow_no_change=True,
                             task=prompts.render("steps/goals_pulse", goals=text, today=f"{today}（{weekday}）"))
        self._mark_pulsed(goals, {g["goal_id"] for g in active})
        if out.get("outcome") == NO_CHANGE:
            return [], []
        known = {g["goal_id"]: g for g in goals}
        refresh = []
        for r in out.get("refresh") or []:
            g = known.get(r.get("goal_id"))
            if not g:
                continue
            ch = {k: r[k] for k in ("momentum", "momentum_status") if r.get(k) and r[k] != g[k]}
            if ch:
                refresh.append({"goal_id": g["goal_id"], **ch})
        close = []
        for c in out.get("close") or []:
            g = known.get(c.get("goal_id"))
            if not g:
                continue
            src = g.get("source") or "user_goal"
            if src == "assistant_tracking":
                close.append({**c, "_status": "completed"})
            elif src == "user_goal" and is_ephemeral_dated_goal(g, tz=tz):
                close.append({**c, "_status": "retired"})
        wf.code("verify_pulse", {"refresh": len(refresh), "close": len(close), "ignored": len(out.get("refresh") or []) - len(refresh)})
        return refresh, close

    def _fresh(self, gid: str, ch: dict, kept: list[str]) -> dict:
        """只留开跑以来没被别处改过的字段：改过的按现在的为准，不盖掉（记进 kept_newer）。目标已删的什么都不改。"""
        base = getattr(self, "_base", {}).get(gid)
        cur = self.db.one("SELECT status, summary, momentum, momentum_status FROM goals WHERE goal_id=?", (gid,))
        if not cur:
            return {}
        if base is None:
            return ch
        out = {k: v for k, v in ch.items() if cur.get(k) == base.get(k)}
        if len(out) < len(ch) and gid not in kept:
            kept.append(gid)
        return out

    def _apply(self, ops: list[dict], refresh: list[dict], close: list[dict]) -> dict:
        goals = self.app.goals
        done: dict[str, list[str]] = {"created": [], "updated": [], "closed": [], "retired": [], "reopened": [], "refreshed": [], "kept_newer": []}
        kept = done["kept_newer"]
        for op in ops:
            act = op["action"]
            if act == "create":
                g = goals.create(op["title"].strip(), op.get("summary", ""), op.get("description", ""), source="assistant_tracking",
                                 momentum=op.get("momentum", ""), momentum_status=op.get("momentum_status") or "on_track")
                done["created"].append(g["goal_id"])
                continue
            gid = op["goal_id"]
            if act == "reopen":
                ch = self._fresh(gid, {"status": "active", **{k: op[k] for k in ("momentum", "momentum_status") if op.get(k)}}, kept)
                if "status" in ch:
                    goals.update(gid, **ch)
                    done["reopened"].append(gid)
            elif act == "close":
                if self._fresh(gid, {"status": "completed"}, kept):
                    goals.update(gid, status="completed", celebrate=False)
                    done["closed"].append(gid)
            elif act == "retire":
                if self._fresh(gid, {"status": "retired"}, kept):
                    note = (op.get("momentum") or op.get("reason") or "").strip()
                    goals.update(gid, status="retired", **({"momentum": note} if note else {}), celebrate=False)
                    done["retired"].append(gid)
            else:
                ch = self._fresh(gid, {k: op[k] for k in ("summary", "momentum", "momentum_status") if op.get(k)}, kept)
                if ch:
                    goals.update(gid, **ch)
                done["updated"].append(gid)
            if op.get("update_title") and self.db.one("SELECT 1 AS x FROM goals WHERE goal_id=?", (gid,)):  # 进展是追加的，不会盖掉别人的
                goals.add_update(gid, op["update_title"].strip()[:120], (op.get("update_summary") or "").strip())
        for r in refresh:
            ch = self._fresh(r["goal_id"], {k: r[k] for k in ("momentum", "momentum_status") if k in r}, kept)
            if ch:
                goals.update(r["goal_id"], **ch)
                done["refreshed"].append(r["goal_id"])
        for c in close:
            target = c.get("_status") or "completed"
            cur = self.db.one("SELECT status FROM goals WHERE goal_id=?", (c["goal_id"],))
            if cur and cur["status"] == "active" and self._fresh(c["goal_id"], {"status": target}, kept):
                extra = {"momentum": str(c.get("reason") or "").strip()} if (target == "retired" and str(c.get("reason") or "").strip()) else {}
                goals.update(c["goal_id"], status=target, **extra, celebrate=False)
                done["retired" if target == "retired" else "closed"].append(c["goal_id"])
        return {k: v for k, v in done.items() if v}
