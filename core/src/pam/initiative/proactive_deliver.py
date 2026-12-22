# 主动产出的交付规则（proactive-deliver；设计 .kiro/specs/personal-ai-muse/design.md §6.16）：
# 执行器（proactive_work.py）做完一份成果后，代码定模式——
#   once：一次性，结果直接交（产物 + 结果卡），不问「要不要继续」；
#   goal：make 列出 ≥1 条后续步骤（各自能独立交付）且背景不是推测、自动目标没满 → 自动转成目标（或挂进匹配到的用户目标），
#         每步一个子目标，计划记 proactive_plans；步骤串行入队为工作单（brief.plan），每步做完：子目标 completed、目标时间线 + momentum、
#         目标旁聊（goals.ensure_thread）一条助手消息带文件卡；中间步骤不进主聊天（channel=goal），最后一步主聊天出结果卡。
# 用户反馈只有纠正：结果卡「不相关 / 别再做这类」在 goal 模式下同时停止计划（剩余子目标 retired）。没有「继续做 / 转成任务」。
# 用法：before_write(w, made, goal, discovery) -> (goal, discovery, plan|None)；after_done(w, made, art, goal, plan) -> payload 补充字段；
#       on_step_end(work_id, status, reason)；stop(plan_id, reason)；get_for_goal(goal_id)。
from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

from ..base import locale as i18n
from ..store.db import dumps, new_id, now
from ..store.events import GOAL_UPDATED
from ..base.rpc_base import Route
from .proactive_work import pol

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB
    from ..store.events import EventBus

log = logging.getLogger("pam.proactive_deliver")

PLAN_UPDATED = "proactive.plan.updated"  # {plan_id, goal_id, change: created|step_done|step_skipped|stopped|done}
SCHEMA = """
CREATE TABLE IF NOT EXISTS proactive_plans (
  plan_id TEXT PRIMARY KEY, goal_id TEXT NOT NULL, session_id TEXT, origin_work_id TEXT NOT NULL,
  steps TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'running', created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_proactive_plans_goal ON proactive_plans(goal_id, created_at);
"""


def _loads(s: Any, default: Any) -> Any:
    try:
        v = json.loads(s or "")
    except (TypeError, ValueError):
        return default
    return v if isinstance(v, type(default)) else default


def norm_steps(v: Any, cap: int) -> list[dict]:
    """make 交的 next_steps → [{title, ask}]：丢掉没标题没内容的、重复标题的；最多 cap 条。"""
    out, seen = [], set()
    for x in v if isinstance(v, list) else []:
        if not isinstance(x, dict):
            continue
        title, ask = str(x.get("title") or "").strip()[:80], str(x.get("ask") or "").strip()[:1000]
        if not title and not ask:
            continue
        title = title or ask[:40]
        if title.lower() in seen:
            continue
        seen.add(title.lower())
        out.append({"title": title, "ask": ask or title})
        if len(out) >= cap:
            break
    return out


class ProactiveDeliver:
    def __init__(self, app: "App", db: "DB", bus: "EventBus"):
        self.app = app
        self.db, self.bus = db, bus
        self.db.ensure(SCHEMA)

    # ---------- 判定 ----------
    def enabled(self) -> bool:
        return bool(pol("auto_goal", False))

    def active_count(self) -> int:
        return self.db.one("SELECT COUNT(*) AS n FROM proactive_plans WHERE status='running'")["n"]

    def _low_commitment(self, w: dict) -> bool:
        return bool(w["brief"].get("low_commitment")) or any(c.get("hypothesis") for c in w.get("claims") or [])

    def decide(self, w: dict, made: dict, goal: dict | None, discovery: bool) -> tuple[str, list[dict], str]:
        """返回 (mode, steps, reason)：mode ∈ once / goal。规则 R1–R4（design §6.16）：没有后续步骤、推测背景、关了、自动目标满了 → once。"""
        cap = max(1, int(pol("goal_max_steps", 8)))
        steps = norm_steps(made.get("next_steps"), cap - 1)
        if not steps:
            return "once", [], ""
        if self._low_commitment(w):
            return "once", [], "背景是推测的，只交一份"
        if not self.enabled():
            return "once", [], "自动转目标已关"
        if w["brief"].get("plan"):  # 计划里的一步：后续步骤走 R7 追加，不在这里开新目标
            return "once", steps, ""
        if self.active_count() >= max(0, int(pol("auto_goal_max_active", 3))):
            return "once", [], f"自动目标已有 {self.active_count()} 个在进行"
        return "goal", steps, ""

    # ---------- 执行器钩子 ----------
    def before_write(self, w: dict, made: dict, goal: dict | None, discovery: bool) -> tuple[dict | None, bool, dict | None]:
        """写文件前定目标：goal 模式且当前要挂「主动发现」（goal=None）→ 新建目标（R6）；匹配到用户目标就挂它（R5）。
        返回 (goal | None, discovery, plan 草稿)；goal 仍为 None 时执行器再建「主动发现」。"""
        mode, steps, reason = self.decide(w, made, goal, discovery)
        if reason:
            self._log(w["work_id"], "once", reason)
        if mode != "goal":
            return goal, discovery, None
        if discovery:
            title = str(made.get("goal_title") or "").strip()[:80] or w["brief"]["title"]
            src = str(pol("auto_goal_source", "assistant_tracking"))
            g = self.app.goals.create(title, str(made.get("summary") or "").strip()[:300], source=src)
            goal = self.db.one("SELECT * FROM goals WHERE goal_id=?", (g["goal_id"],))
            discovery = False
        return goal, discovery, {"steps": steps}

    def after_done(self, w: dict, made: dict, art: dict, goal: dict, plan: dict | None) -> dict:
        """done 之后：开计划（建子目标、旁聊第一条、入队下一步）或推进已有计划。返回要并进 proactive.work.done payload 的字段 {channel, plan?}。"""
        pid = (w["brief"].get("plan") or {}).get("plan_id")
        if pid:
            return self._advance(pid, w, made, art, goal)
        if not plan:
            return {"channel": "main"}
        return self._start(w, made, art, goal, plan["steps"])

    def _start(self, w: dict, made: dict, art: dict, goal: dict, steps: list[dict]) -> dict:
        pid = new_id("plan")
        sid = self._thread(goal["goal_id"])
        first = {"title": art["title"], "ask": w["brief"]["ask"], "status": "done", "work_id": w["work_id"], "sub_goal_id": None,
                 "artifact_id": art["artifact_id"]}
        rest = [{**s, "status": "pending", "work_id": None, "sub_goal_id": self._sub_goal(goal, s["title"], s["ask"]), "artifact_id": None} for s in steps]
        all_steps = [first, *rest]
        t = now()
        with self.db.write() as c:
            c.execute("INSERT INTO proactive_plans(plan_id,goal_id,session_id,origin_work_id,steps,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                      (pid, goal["goal_id"], sid, w["work_id"], dumps(all_steps), "running", t, t))
        self._momentum(pid)
        self._post(sid, goal, pid, art, str(made.get("summary") or ""), opening=True)
        self._emit(pid, goal["goal_id"], "created")
        self._enqueue_next(pid)
        return {"channel": "main", "plan": self.summary(pid)}

    def _advance(self, pid: str, w: dict, made: dict, art: dict, goal: dict) -> dict:
        p = self.get(pid)
        if not p or p["status"] != "running":
            return {"channel": "main"}
        idx = int((w["brief"].get("plan") or {}).get("index") or 0)
        steps = p["steps"]
        if 0 <= idx < len(steps):
            steps[idx].update({"status": "done", "work_id": w["work_id"], "artifact_id": art["artifact_id"]})
            if steps[idx].get("sub_goal_id"):
                self._set_sub(steps[idx]["sub_goal_id"], "completed")
        # R7 持续：这一步又给出后续步骤 → 追加（受上限）
        cap = max(1, int(pol("goal_max_steps", 8)))
        extra = norm_steps(made.get("next_steps"), max(0, cap - len(steps)))
        have = {s["title"].lower() for s in steps}
        for s in extra:
            if s["title"].lower() in have:
                continue
            steps.append({**s, "status": "pending", "work_id": None, "sub_goal_id": self._sub_goal(goal, s["title"], s["ask"]), "artifact_id": None})
        self._save(pid, steps)  # 目标时间线那一行执行器已经加了（run_one 的 add_update）
        self._post(p["session_id"], goal, pid, art, str(made.get("summary") or ""))
        self._emit(pid, goal["goal_id"], "step_done")
        last = not any(s["status"] == "pending" for s in steps)
        if last:
            self._finish(pid, goal)
        else:
            self._momentum(pid)
            self._enqueue_next(pid)
        return {"channel": "main" if last else "goal", "plan": self.summary(pid)}

    def on_step_end(self, work_id: str, status: str, reason: str = "") -> None:
        """计划里的一步没做成（skipped / failed）：记一行、子目标标 retired、接着下一步；不卡住。"""
        r = self.db.one("SELECT plan_id FROM proactive_plans WHERE status='running' AND steps LIKE ?", (f'%"{work_id}"%',))
        if not r:
            return
        p = self.get(r["plan_id"])
        steps = p["steps"]
        hit = next((s for s in steps if s.get("work_id") == work_id and s["status"] == "running"), None)
        if not hit:
            return
        hit["status"] = "skipped" if status == "skipped" else "failed"
        if hit.get("sub_goal_id"):
            self._set_sub(hit["sub_goal_id"], "retired")
        self._save(p["plan_id"], steps)
        goal = self.db.one("SELECT * FROM goals WHERE goal_id=?", (p["goal_id"],))
        if goal:
            self.app.goals.add_update(goal["goal_id"], self._t(f"没做：{hit['title']}", f"Skipped: {hit['title']}"), (reason or "")[:300], source="proactive")
        self._emit(p["plan_id"], p["goal_id"], "step_skipped")
        if any(s["status"] == "pending" for s in steps):
            self._momentum(p["plan_id"])
            self._enqueue_next(p["plan_id"])
        elif goal:
            self._finish(p["plan_id"], goal)

    def _enqueue_next(self, pid: str) -> None:
        p = self.get(pid)
        if not p or p["status"] != "running":
            return
        steps = p["steps"]
        idx = next((i for i, s in enumerate(steps) if s["status"] == "pending"), None)
        goal = self.db.one("SELECT * FROM goals WHERE goal_id=?", (p["goal_id"],))
        if not goal:
            self.stop(pid, "目标已删除")
            return
        if idx is None:  # 没有待做的步骤了（最后几步都没排上）：计划收尾，不留「进行中」占着自动目标的名额
            if not any(s["status"] == "running" for s in steps):
                self._finish(pid, goal)
            return
        origin = self.app.proactive_work.get(p["origin_work_id"])
        done = [s for s in steps if s["status"] == "done" and s.get("artifact_id")]
        material = []
        for s in done[-5:]:
            a = self.db.one("SELECT title, path FROM artifacts WHERE artifact_id=? AND deleted=0", (s["artifact_id"],))
            if a:
                material.append({"ref": f"artifact:{s['artifact_id']}", "title": a["title"], "excerpt": f"已完成的上一步成果，文件 {a['path']}"})
        trigger = {"kind": "plan", "summary": self._t(f"目标「{goal['title']}」第 {idx + 1}/{len(steps)} 步", f"Goal \"{goal['title']}\" step {idx + 1}/{len(steps)}"),
                   "origin": "plan", "title": steps[idx]["title"], "material": material + (origin["trigger"].get("material") or [])[:3]}
        brief = {"ask": steps[idx]["ask"], "reason": origin["brief"].get("reason") or "", "title": steps[idx]["title"], "goal_id": goal["goal_id"],
                 "fp": f"plan:{pid}:{idx}", "plan": {"plan_id": pid, "index": idx}}
        try:
            r = self.app.proactive_work.enqueue(trigger, origin["claim_ids"], brief)
        except ValueError as e:
            log.warning("plan %s step %d not queued: %s", pid, idx, e)
            steps[idx]["status"] = "failed"
            self._save(pid, steps)
            self._enqueue_next(pid)
            return
        if r.get("status") == "disabled":  # 主动消息关着：这份计划没人接着做，停掉；不然永远「进行中」，还占自动目标的名额
            self.stop(pid, "主动消息已关闭", note=self._t("主动消息关了，这件事先停在这里", "Proactive messages are off, so this stopped here"))
            return
        steps[idx].update({"status": "running", "work_id": r["work_id"]})
        self._save(pid, steps)

    # ---------- 停止 / 完成 ----------
    def stop(self, pid: str, reason: str = "", note: str = "") -> dict | None:
        p = self.get(pid)
        if not p or p["status"] != "running":
            return p
        for s in p["steps"]:
            if s["status"] in ("pending", "running"):
                s["status"] = "stopped"
                if s.get("sub_goal_id"):
                    self._set_sub(s["sub_goal_id"], "retired")
        self._save(pid, p["steps"], status="stopped")
        if self.db.one("SELECT 1 AS x FROM goals WHERE goal_id=?", (p["goal_id"],)):
            self.app.goals.add_update(p["goal_id"], note or self._t("已按你的反馈停止", "Stopped on your feedback"), (reason or "")[:300], source="proactive")
            try:
                self.app.goals.update(p["goal_id"], momentum=self._t("已停止", "Stopped"), celebrate=False)
            except (KeyError, ValueError):
                pass
        self._emit(pid, p["goal_id"], "stopped")
        return self.get(pid)

    def _finish(self, pid: str, goal: dict) -> None:
        p = self.get(pid)
        n = sum(1 for s in p["steps"] if s["status"] == "done")
        self._save(pid, p["steps"], status="done")
        try:
            self.app.goals.update(goal["goal_id"], momentum=self._t(f"已完成 {n}/{len(p['steps'])} 步", f"Done {n}/{len(p['steps'])} steps"), celebrate=False)
        except (KeyError, ValueError):
            pass
        self._emit(pid, goal["goal_id"], "done")

    # ---------- 目标侧 ----------
    def _sub_goal(self, goal: dict, title: str, ask: str) -> str | None:
        """每步一个子目标（与父目标同 source）；父目标本身是子目标、再建会超层数时不建（计划表里照样记步骤）。"""
        try:
            g = self.app.goals.create(title, ask[:300], parent_id=goal["goal_id"], source=goal.get("source") or "user_goal")
            return g["goal_id"]
        except (ValueError, KeyError) as e:
            log.info("plan sub-goal not created under %s: %s", goal["goal_id"], e)
            return None

    def _set_sub(self, gid: str, status: str) -> None:
        try:
            self.app.goals.update(gid, status=status, celebrate=False)
        except (KeyError, ValueError):
            pass

    def _thread(self, goal_id: str) -> str:
        return self.app.goals.ensure_thread(goal_id)

    def _momentum(self, pid: str) -> None:
        p = self.get(pid)
        n, total = sum(1 for s in p["steps"] if s["status"] == "done"), len(p["steps"])
        nxt = next((s["title"] for s in p["steps"] if s["status"] in ("pending", "running")), "")
        text = self._t(f"已完成 {n}/{total} 步" + (f"，下一步：{nxt}" if nxt else ""), f"Done {n}/{total} steps" + (f"; next: {nxt}" if nxt else ""))
        try:
            self.app.goals.update(p["goal_id"], momentum=text, celebrate=False)
        except (KeyError, ValueError):
            pass

    def _post(self, sid: str | None, goal: dict, pid: str, art: dict, summary: str, opening: bool = False) -> None:
        """目标旁聊里一条助手消息：做了什么 + 摘要 + 文件卡 + 接下来做什么。这就是「过程在旁聊里能看到」。
        设置里关掉「目标进展」就不发（它带系统通知，属于同类打扰）：工作照做，只是不再往旁聊里报进度。"""
        from . import proactive_settings as ps
        from . import restraint

        if not sid or not self.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,)):
            return
        if restraint.category_gate(self.app, ps.outlet_category("proactive_plan")):
            return
        p = self.get(pid)
        nxt = [s["title"] for s in p["steps"] if s["status"] in ("pending", "running")]
        lines = []
        if opening:
            lines.append(self._t(f"这件事我拆成了 {len(p['steps'])} 步，先做好了第一份「{art['title']}」。",
                                 f"I split this into {len(p['steps'])} steps and finished the first one, \"{art['title']}\"."))
        else:
            lines.append(self._t(f"做好了「{art['title']}」。", f"Finished \"{art['title']}\"."))
        if summary:
            lines.append(summary.strip())
        if nxt:
            lines.append(self._t("接下来：" + "；".join(nxt[:4]), "Next: " + "; ".join(nxt[:4])))
            lines.append(self._t("要改方向、补材料，或者不想继续，直接在这里说。", "Tell me here if you want a different direction, more material, or to stop."))
        else:
            lines.append(self._t("这件事到这里做完了。", "That wraps this up."))
        row = self.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (art["artifact_id"],))
        card = self.app.presentations.create("file", self.app.artifacts.card(row), sid) if row else None
        text = "\n\n".join(lines) + (f"\n\n{card['embed_token']}" if card else "")
        # 系统通知（N4）：标题是这份产物，正文是摘要第一句；没有摘要就说做到第几步。不用上面那句「这件事我拆成了 N 步」
        done = sum(1 for s in p["steps"] if s["status"] == "done")
        notify_text = (summary or "").strip() or self._t(f"第 {done}/{len(p['steps'])} 步做好了，点开查看。", f"Step {done}/{len(p['steps'])} is ready. Tap to view.")
        mid = self.app.session_store.post_agent_message(sid, text, meta={"source": "proactive", "category": "proactive_plan", "plan_id": pid, "goal_id": goal["goal_id"],
                                                                 "notify_title": art["title"], "notify_text": notify_text})
        if card:
            self.app.presentations.bind(sid, mid, card["embed_token"])

    # ---------- 查询 ----------
    def get(self, pid: str) -> dict | None:
        r = self.db.one("SELECT * FROM proactive_plans WHERE plan_id=?", (pid,))
        if not r:
            return None
        return {**r, "steps": _loads(r["steps"], [])}

    def get_for_goal(self, goal_id: str) -> dict | None:
        r = self.db.one("SELECT plan_id FROM proactive_plans WHERE goal_id=? ORDER BY created_at DESC LIMIT 1", (goal_id,))
        return self.public(r["plan_id"]) if r else None

    def summary(self, pid: str) -> dict:
        p = self.get(pid)
        return {"plan_id": pid, "goal_id": p["goal_id"], "status": p["status"], "done": sum(1 for s in p["steps"] if s["status"] == "done"), "total": len(p["steps"])}

    def public(self, pid: str) -> dict:
        p = self.get(pid)
        nxt = next((s["title"] for s in p["steps"] if s["status"] in ("pending", "running")), None)
        return {**self.summary(pid), "session_id": p["session_id"], "next_title": nxt, "created_at": int(p["created_at"] * 1000), "updated_at": int(p["updated_at"] * 1000),
                "steps": [{k: s.get(k) for k in ("title", "status", "work_id", "sub_goal_id", "artifact_id")} for s in p["steps"]]}

    # ---------- 内部 ----------
    def _save(self, pid: str, steps: list[dict], status: str | None = None) -> None:
        with self.db.write() as c:
            if status:
                c.execute("UPDATE proactive_plans SET steps=?, status=?, updated_at=? WHERE plan_id=?", (dumps(steps), status, now(), pid))
            else:
                c.execute("UPDATE proactive_plans SET steps=?, updated_at=? WHERE plan_id=?", (dumps(steps), now(), pid))

    def _emit(self, pid: str, goal_id: str, change: str) -> None:
        self.bus.emit(PLAN_UPDATED, {"plan_id": pid, "goal_id": goal_id, "change": change})
        self.bus.emit(GOAL_UPDATED, {"goal_id": goal_id, "change": "updated", "fields": ["momentum"]})

    def _log(self, wid: str, outcome: str, reason: str) -> None:
        from . import proactive_ledger as ledger

        ledger.log_outcome(self.app, None, f"deliver:{wid}", outcome, reason)

    # ---------- 投递回合：把一句话交给主 agent，用自己的口吻发进主聊天（每日两问用；主动工作单的出口不走这里） ----------
    async def deliver(self, run_id: str, m: dict, opps: list[dict], cands: list[dict]) -> dict:
        """投递回合：交给主 agent 用自己的口吻发进主聊天，或 nothing_to_do。主聊天正在跑用户的回合就让路（记 held，下一次找机会再来）。
        m：{handoff, priority, kind, urgent, route}；opps：每项 {title, prepared_work, evidence[]}；cands：来路 {key, source, category, title, evidence, fp, fp_text}。
        输出缓冲，不发就端上什么都没有。返回 {outcome: delivered|nothing_to_do|held|preempted|failed, reason, message_id, text, priority}。"""
        from . import proactive_ledger as ledger
        from . import proactive_settings as ps
        from . import restraint  # 软预算：非紧急的超出滚动 24h 预算、或在安静时段，先存着（revisit_at 到点再来），不丢

        app = self.app
        sid = app.session_store.main_session_id()
        priority = "urgent" if m.get("urgent") else m["priority"]
        first = cands[0] if cands else {}
        category = first.get("category")

        # 先占位再起投递回合：回合要跑几十秒，只查不占的话别的出口在这段时间里照样看到有空位（G07-F2 超发）
        # gate：这条投递属于哪一类（设置页类别开关），来路 → 类别的映射只有 proactive_settings.OUTLET_CATEGORY 一处
        gate = ps.outlet_category(str(first.get("source") or ""))
        # 一次投递只有一条消息。候选来路随占位一起写，回合结束就地结算，不再给每个候选另记一次投递。
        slot, g = restraint.reserve(app, first.get("key") or run_id, urgent=bool(m.get("urgent")) or m.get("priority") == "high",
                                    priority=priority, category=category, gate=gate, run_id=run_id, fp=first.get("fp"), fp_text=first.get("fp_text"))
        if g:
            for c in cands:
                ledger.log_outcome(app, run_id, c, "held", g[0], revisit_at=g[1] or now() + 3600)
            return {"outcome": "held", "reason": g[0]}
        try:
            return await self._deliver_reserved(run_id, m, opps, cands, slot, sid, priority, category)
        except BaseException:
            restraint.release(app, slot)  # 回合出错 / 被取消：没发出去，位子还回去（已 settle 的不受影响）
            raise

    async def _deliver_reserved(self, run_id: str, m: dict, opps: list[dict], cands: list[dict], slot: int, sid: str,
                                priority: str, category: str | None) -> dict:
        import asyncio

        from ..turn import option_agent
        from . import proactive_ledger as ledger
        from . import proactive_settings as ps
        from . import restraint
        from ..jobs.origins import PROACTIVE

        app = self.app
        T = self._t
        kind = {"offer": T("提议", "an offer"), "heads_up": T("提个醒", "a heads-up"), "follow_up": T("接着上次", "a follow-up"), "letter": T("简报", "a briefing")}.get(m["kind"], T("提个醒", "a heads-up"))
        how = T("急事", "urgent") if m.get("urgent") else {"high": T("今天该知道", "should know today"), "regular": T("不急", "not urgent")}.get(m["priority"], "")
        lines = [T(f"[后台更新] 主动推送草稿（{kind}，{how}）", f"[Background update] Proactive message draft ({kind}, {how})"),
                 T(f"待说的事：{m['handoff']}", f"What to say: {m['handoff']}")]
        if m.get("action"):
            lines.append(T(f"建议的下一步：{m['action']}", f"Suggested next step: {m['action']}"))
        sep = T("；", "; ")
        for c in cands:  # 来路：哪项功能看到的（设置页的类别名）、依据是什么——没有的那一项就没有那一行
            label = ps.CATEGORY_LABELS.get(c.get("source") or "", ("", ""))[1 if i18n.effective(app) == "en" else 0]
            rows = [x for x in ((T("哪项功能看到的", "Feature that noticed it"), label), (T("依据", "Based on"), str(c.get("evidence") or "")[:300])) if x[1]]
            if rows:
                lines.append(T(f"\n「{c.get('title') or ''}」的来路：\n", f"\nWhere \"{c.get('title') or ''}\" comes from:\n") + "\n".join(f"- {k}{T('：', ': ')}{v}" for k, v in rows))
        for o in opps:
            lines.append(T(f"\n准备好的材料「{o['title']}」：{o['prepared_work']}\n证据：", f"\nPrepared material \"{o['title']}\": {o['prepared_work']}\nEvidence: ") + sep.join(o["evidence"]))
        turn = await app.agent.queue.submit("\n".join(lines), session_id=sid, origin="proactive", layout="proactive_delivery", hidden_input=True,
                                        input_meta={"proactive_run": run_id}, role="chat", llm_kind="proactive.delivery", buffered=True, tier=PROACTIVE)
        if turn["status"] == "cancelled":  # 用户开口了：让用户先说，这件事下一次找机会再来
            restraint.release(app, slot)
            for c in cands:
                ledger.log_outcome(app, run_id, c, "preempted", "用户开口，投递让路", revisit_at=now() + 3600)
            return {"outcome": "preempted", "reason": "用户开口，投递让路"}
        if turn["status"] == "nothing_to_do":
            outcome, reason, mid = "nothing_to_do", turn.get("reason") or "", None
        elif turn["status"] == "done" and turn["text"].strip() and turn["message_ids"]:
            outcome, reason, mid = "delivered", m["handoff"], turn["message_ids"][-1]
            source, route = cands[0]["source"] if cands else None, m.get("route") or "push"
            app.session_store.message_meta_set([mid], {"source": "proactive", "priority": priority, "category": source, "proactive_category": category, "route": route})  # 先记来历：端上按 meta.source 认是主动消息
            try:  # 正文在问他要不要办 / 选哪个、模型却没放选项卡：问选项模型补一组；模型不可用就不出卡，不写死
                await option_agent.supply(app, sid, mid, turn["text"], audience="delivery", kind=m.get("kind"), tier=PROACTIVE)
            except asyncio.CancelledError:
                raise
            except Exception:  # 补选项失败不能让已经写好的消息发不出去
                log.exception("主动消息补选项卡失败：%s", mid)
            one = cands[0].get("title") if len(cands) == 1 else None
            app.session_store.emit_bot_message(sid, mid, app.persona.identity()["name"], turn["text"], source="proactive", category=source, priority=priority, route=route, notify_title=one)
        elif turn["status"] in ("done", "max_steps") and not turn["text"].strip():  # 正常结束却没写出正文：等于没发
            outcome, reason, mid = "nothing_to_do", "投递回合没有写出正文", None
        else:
            outcome, reason, mid = "failed", f"投递回合{turn['status']}：{turn.get('error') or '没有错误信息'}", None
        restraint.settle(app, slot, outcome, mid, priority=priority, reason=reason)
        if outcome == "delivered":  # 冷却后这一类的第一条已经发出去：恢复正常
            cds = ledger.cooldowns(app)
            for k in {c.get("source") for c in cands} - {None}:
                if k in cds and cds[k].get("strict") and cds[k]["until"] <= now():
                    cds[k]["strict"] = False
            ledger.put_cooldowns(app, cds)
        return {"outcome": outcome, "reason": reason, "message_id": mid, "text": turn.get("text", ""), "priority": priority}

    def _t(self, zh: str, en: str) -> str:
        return en if i18n.effective(self.app) == "en" else zh


def routes(app) -> "list[Route]":
    """proactive.plan.get {goal_id} → {plan | null}（目标详情「自动推进」节）。"""
    from ..base.rpc_base import need

    async def get(p, conn):
        need(p, "goal_id")
        return {"plan": app.proactive_deliver.get_for_goal(str(p["goal_id"]))}

    return [Route("proactive.plan.get", get, owner="U19-proactive", kind="read")]
