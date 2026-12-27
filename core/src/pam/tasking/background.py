# 后台的活过的同一个闸（docs/design/loop.md §4）：loop、内置后台作业、主动产出、观察摘要、记忆整理都从这里问「现在能不能开工」。
# 四件事：前台让路（用户看得见的回合在跑，或刚发过话）、并发上限（slot）、共享算力按分享方限额（share_row / share_cap）、总暂停（kv background.paused）。
# 能不能开工按后台实际会用的那条来源判断（check / pick / filter_chain）：付费 key 没开给后台或到了每日上限（pam.bg_paid）、朋友的共享只剩给对话留的额度，
# 都在这里挡；每次后台模型调用也经 LLMClient.candidates 过 filter_chain，没先问 check 的作业也不会越过。
# 以前前台让路在 proactive_work、ingest/summarize、memory、proactive_triggers 各写了一遍，判断口径还不一样；现在都调这里。
# 不排队、不调度：什么时候跑仍由各自的触发（tasks 调度器、事件去抖、工单队列）定，这里只回答能不能跑、并在回合中途让路。
# 位子按「这件事是谁要的、有没有人在等」排，只有这一条顺序（status/batch-release/SCHED-IDLE.md 的第 4–6 档）：他这边的事引出的主动工单
# （别人发来的消息、订单变化、他说过要跟的事）最先；其次是他自己开的目标推进；Familiar 自己的常驻目标（系统预设）和从别的 AI 工具接过来的目标没人在等，
# 闲时才跑（loops.idle_only）。四条：
# - 低的不让高的等：工单没有位子，占着位子的最低一档做完手上这一步让出来（先闲时的，没有就请他开的目标）；他开的目标没有位子，闲时的让（loops.make_room）。
#   让出来的从存下的状态接着做。
# - 闲时的活最多占「总位数 − 1」个位子（idle_free），留一个给有人等的事，它来了不用等谁让路。
# - 闲 = 没有人在等的事在跑或在排，他最近也没在用（busy_ahead）。不闲不开新的；已经在跑的做完手上这一步就停（loops.Round.step_stop）。
#   闲时的活不靠等久了往前挪，互相之间按到期先后来。
# - 位子一空出来（leave）先叫工单接上，再叫目标 loop 看一眼，不等下一拍。
# 用法：gate = app.background；gate.blocked() -> 原因 | None；await gate.wait_clear(max_wait=600) -> bool；async with gate.slot("loop", job_id): ...；
#       await gate.model_call(lambda: llm.chat(...))（后台回合的每次模型调用：开始前先让路；进行中撤不撤归模型门，名额满了才撤后台档）；
#       await gate.step_yield()（工作段每处理一项前）；gate.set_paused(True)；gate.overview()
# 总暂停只停 Familiar 自己发起的活（R3-15）：内置作业、Familiar 自建的跟进、系统预设和从别的 AI 工具接过来的目标、主动产出，连同它们派出去的
# 子任务、后台命令、浏览器任务、手机任务。这些活在 with gate.own(label) 里跑（contextvar OWNER），开的会话在 context 里记 bg_owner；
# 暂停那一刻正在跑的立即收工（halt），记「已暂停后台」，恢复后从断点接着做。用户建的定时任务和提醒、他自己开的目标推进照常。
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import time
from typing import TYPE_CHECKING, Any, Awaitable, Callable, TypeVar

from ..base import design, diskspace, locale as i18n
from ..conf import switches
from ..jobs import run_center
from ..store.db import now
from ..conf.switches import Yielded

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB
    from ..conf.config import Config
    from ..store.events import EventBus

T = TypeVar("T")
log = logging.getLogger("pam.background")
PAUSE_KV = "background.paused"  # 总暂停：值是暂停时间戳；没有这个键 = 没暂停
BACKGROUND_UPDATED = "background.updated"
SHARE_STOP = frozenset({"daily_limit", "device_daily_limit", "total_limit", "owner_offline", "owner_limit"})
OWNER: contextvars.ContextVar[str | None] = contextvars.ContextVar("pam_bg_owner", default=None)  # 现在跑的是 Familiar 自己发起的活：值是它的标签
OWNER_KEY = "bg_owner"  # sessions.context 里的同一个标记：Familiar 自己的活开的会话（子 agent / 工作流 / 浏览器的会话顺着 parent_id 往上认）
PAUSED = "paused"  # 被总暂停停下的运行记的 error（task_runs / goal_loop_runs / proactive_work），界面显示「已暂停后台」


class Halted(Yielded):
    """后台总暂停：这件 Familiar 自己的活停下，恢复后接着做（按让路处理，但不排忙时重试）。"""


def note(lang: str = "zh") -> str:
    return i18n.t("background.paused_note", lang)


def pol(key: str, default: Any) -> Any:
    return design.policy("goals").get(f"background.{key}", default)


class Background:
    def __init__(self, app: "App", db: "DB", cfg: "Config", bus: "EventBus"):
        self.app = app
        self.db, self.cfg, self.bus = db, cfg, bus
        self.active: dict[str, dict] = {}  # 占着 slot 的活：key -> {kind, name, started_at, idle（没人在等、闲时才跑的活）}
        self.yielded_s = 0.0  # 本进程里后台回合在步间为前台停下的总秒数（诊断 / 验证用）
        self.yields = 0
        self._free = asyncio.Event()
        self.scheduler: Any = None  # tasks.Scheduler 起来时登记自己（暂停时停它在跑的内置作业）
        self.halted_items: list[dict] = []  # 这次暂停停下的活 {kind, name}：面板「停了什么」

    @property
    def preempted(self) -> int:
        """在途的后台模型调用让给用户当面说话、排回去重做的次数（撤是模型门做的，这里只读它的数）。"""
        return int(getattr(getattr(getattr(self.app, "llm", None), "gate", None), "preempted", 0) or 0)

    # ---------- 总暂停 ----------
    def paused(self) -> bool:
        """总暂停，或数据正在恢复 / 重置（app.freeze），或磁盘到了 critical 一档（diskspace）：后台都不开工、半路的停在下一步前。"""
        fz = getattr(self.app, "freeze", None)
        return bool(fz and fz.on()) or bool(self.db.kv_get(PAUSE_KV)) or bool(diskspace.blocked(self.app, "background"))

    @staticmethod
    @contextlib.contextmanager
    def own(label: str):
        """这一段是 Familiar 自己发起的活：里面起的任务、回合、派出去的事都算（contextvar 跟着 create_task 走）。"""
        tok = OWNER.set(label)
        try:
            yield
        finally:
            OWNER.reset(tok)

    @staticmethod
    def owner() -> str | None:
        return OWNER.get()

    def halted(self) -> bool:
        """总暂停开着，且现在跑的是 Familiar 自己发起的活。"""
        return bool(OWNER.get()) and self.paused()

    def owns(self, sid: str | None) -> bool:
        """这个会话是 Familiar 自己的活开的，或是它派出去的子 agent / 工作流 / 浏览器任务的会话。"""
        for _ in range(8):
            if not sid:
                return False
            row = self.db.one("SELECT kind, parent_id, context FROM sessions WHERE session_id=?", (sid,))
            if not row:
                return False
            try:
                if (json.loads(row["context"] or "{}") or {}).get(OWNER_KEY):
                    return True
            except (TypeError, ValueError):
                pass
            if row["kind"] not in ("subagent", "workflow"):
                return False
            sid = row["parent_id"]
        return False

    def set_paused(self, on: bool) -> bool:
        """总暂停 / 恢复（R3-15）：停 Familiar 自己发起的活；暂停那一刻正在跑的立即收工、记「已暂停后台」，恢复后从断点接着做。
        用户建的定时任务、提醒、他自己开的目标推进照常；返回现在是否暂停。"""
        if on != bool(self.db.kv_get(PAUSE_KV)):
            self.db.kv_set(PAUSE_KV, str(now()) if on else None)
            if on:
                try:
                    self.halted_items = self._halt()
                except Exception:  # 停不干净也要先记上暂停：剩下的在下一步之前看到暂停自己停
                    log.exception("总暂停：停正在跑的活出错")
            else:
                self.halted_items = []
                try:
                    self._resume()
                except Exception:
                    log.exception("总暂停：恢复出错")
                self._free.set()
            self.bus.emit(BACKGROUND_UPDATED, {"paused": on})
        return on

    def _halt(self) -> list[dict]:
        """暂停那一刻：内置作业和 Familiar 自建跟进的运行、Familiar 自己的持续推进那一圈、主动产出的工单都收工；
        它们（以及更早派出去、还在做的）子任务、后台命令、浏览器任务停下，手机任务让到恢复（排着的不开）。"""
        out: list[dict] = []
        if self.scheduler is not None:
            out += self.scheduler.halt()
        loops = getattr(self.app, "loops", None)
        if loops is not None:
            out += loops.halt()
        pw = getattr(self.app, "proactive_work", None)
        if pw is not None and hasattr(pw, "halt"):
            out += pw.halt()
        out += self._halt_sessions()
        return out

    def _halt_sessions(self) -> list[dict]:
        from ..phone import phone_use

        app, why = self.app, note(i18n.effective(self.app))
        agent = app.agent
        cand = set(agent.turns.tasks())
        cand |= {r["parent_session_id"] for r in app.db.all("SELECT parent_session_id FROM subagents WHERE status='running'")}
        cand |= {i["session_id"] for i in app.procs.items.values() if i.get("status") == "running"}
        cand |= {r.session_id for r in phone_use.active(queued=True)}
        mine = [s for s in cand if self.owns(s)]
        out: list[dict] = []
        for sid in mine:
            t = agent.turns.task(sid)
            if t is not None and not t.done():
                t.cancel()
            out += [{"kind": "browser" if str(r["title"]).startswith("浏览器任务") else "subagent", "name": r["title"]}
                    for r in app.db.all("SELECT title FROM subagents WHERE parent_session_id=? AND status='running'", (sid,))]
            out += [{"kind": "command", "name": str(i.get("command") or "")[:60]} for i in app.procs.items.values()
                    if i.get("session_id") == sid and i.get("status") == "running"]
            app.subagents.cancel_for(sid, why)
            app.procs.cancel_for(sid, why)
        out += phone_use.hold_for(app, mine, why)
        return out

    def _resume(self) -> None:
        from ..phone import phone_use

        phone_use.release_held(self.app)
        pw = getattr(self.app, "proactive_work", None)
        if pw is not None:
            pw.pump()

    def scope(self) -> dict:
        """面板上「暂停时停什么、不停什么」（R3-15），按实例语言。"""
        lang = i18n.effective(self.app)
        return {"stopped": i18n.t("background.scope.stopped", lang).split("|"), "kept": i18n.t("background.scope.kept", lang).split("|")}

    # ---------- 前台 ----------
    def user_busy(self) -> bool:
        """用户看得见的回合正在跑且持有 Owner 前台让路权：委托 Agent.user_turn_active()，与模型门 / 任务闸门同一口径。
        Participant / Hook / Comm / Schedule / Subagent / Workflow / Proactive / inspiration 的可见回合不为后台制造阻塞。"""
        fn = getattr(getattr(self.app, "agent", None), "user_turn_active", None)
        if not callable(fn):
            return False
        try:
            return bool(fn())
        except (AttributeError, RuntimeError, LookupError, TypeError):
            log.warning("后台闸：读「用户在等」出错，按没人在等", exc_info=True)
            return False

    def recent_user(self, within_s: float) -> bool:
        """within_s 秒内他在看得见的会话里发过话（多半还要接着说）。"""
        from ..chat.session_store import VISIBLE_KINDS

        if within_s <= 0:
            return False
        q = ",".join("?" * len(VISIBLE_KINDS))
        return bool(self.db.one(
            f"SELECT 1 AS x FROM messages m JOIN sessions s ON s.session_id=m.session_id WHERE m.role='user' AND m.created_at>?"
            f" AND s.kind IN ({q}) AND (m.meta NOT LIKE '%\"hidden\": true%' AND m.meta NOT LIKE '%\"hidden\":true%') LIMIT 1", (now() - within_s, *VISIBLE_KINDS)))

    def foreground(self, recent_s: float | None = None) -> bool:
        """用户在前台：有看得见的回合在跑，或 recent_s 秒内发过话（默认 background.yield_recent_s）。开新活之前问这个。"""
        return self.user_busy() or self.recent_user(float(pol("yield_recent_s", 60)) if recent_s is None else recent_s)

    def not_idle(self) -> str | None:
        """现在有没有别的活（等 Core 完全闲下来才做的事问：重启换环境、清备份）。None = 闲着。
        前台在用、有后台活占着位子、有比后台档靠前的回合（用户交办、定时、目标 loop）没跑完、模型门里有比后台档靠前的请求在途或排队，都不算闲。"""
        return self._busy(bool(self.active))

    def busy_ahead(self, skip: str | None = None) -> str | None:
        """闲时才跑的活（常驻目标、接过来的目标）问：现在有没有人在等的事。None = 闲着，可以开、可以接着做。
        同 not_idle，只是占着位子的别的闲时活不算（它们之间按到期先后来，不互相挡），自己（skip）也不算。
        只有朋友分享的算力时也回原因（share_only）：闲时的活不用朋友的（llm.candidates），开了也只会每步被挡。"""
        return self._busy(any(not a.get("idle") for k, a in self.active.items() if k != skip)) or self.idle_share_only()

    def idle_share_only(self) -> str | None:
        """闲时的活能用的算力是不是只有朋友分享的（含官方免费算力，同是中继签名的路）：是 → "share_only"。只看配置，不联网、不刷额度。"""
        cfg = self.cfg
        try:
            models = cfg.chain_for("tasks") if cfg.sources else [cfg.model_for("tasks"), *cfg.role_fallback.get("tasks", []), *cfg.fallback]
            provs = [p for m in dict.fromkeys(models) for p in cfg.providers_for(m)]
        except Exception:  # noqa: BLE001  读不到来源按不挡处理，真调用时 candidates 照样会挡
            return None
        return "share_only" if provs and all(getattr(p, "sign", None) for p in provs) else None

    def _busy(self, slots: bool) -> str | None:
        from ..model import model_gate

        if self.foreground():
            return "foreground"
        if slots:
            return "background_busy"
        if any(r.get("tier", model_gate.IDLE) < model_gate.IDLE for r in list(self.app.agent.turns.runs().values())):
            return "turn_running"
        gate = getattr(getattr(self.app, "llm", None), "gate", None)
        if gate is not None and hasattr(gate, "busy_above") and gate.busy_above(model_gate.IDLE):
            return "model_busy"
        return None

    async def wait_clear(self, *, max_wait: float | None = None, poll: float | None = None, recent_s: float = 0,
                         starved: Callable[[], bool] | None = None) -> bool:
        """前台忙就等。空了返回 True；等过 max_wait（默认 background.yield_max_wait_s）还忙返回 False，由调用方决定留到下次还是照做。
        starved() 为真时不再等（最久未跑保障，调用方自己定义多久算饿）。总暂停时马上返回 False。"""
        poll = float(pol("yield_poll_s", 2)) if poll is None else poll
        cap = float(pol("yield_max_wait_s", 600)) if max_wait is None else max_wait
        waited = 0.0
        while self.paused() or self.user_busy() or (recent_s and self.recent_user(recent_s)):
            if self.paused():
                return False  # 总暂停：不在这里干等，调用方看 paused() 把这次留到恢复以后
            if starved is not None and not self.paused() and starved():
                return True
            if waited >= cap:
                return False
            await asyncio.sleep(poll)
            waited += poll
        return True

    async def step_yield(self, stop: asyncio.Event | None = None) -> float:
        """后台回合只要还有总暂停 / 冻结 / 重启排空 / 磁盘 critical / 功能关停就停在原地。返回停了多久。
        不再在这里按全局 user_busy() 让路：模型准入只由 ModelGate 按档、名额和安全抢占统一决定。
        不设上限（暂停那一刻在跑的已由 halt 收工，这里兜住之后才走到的），用户自己开的目标推进不停；
        stop 置位（这一圈被叫停）就不再等。
        当前在跑的后台功能被总开关关了（policies/features.toml，switches.scope 记的那个）：抛 SwitchedOff，等着的时候关了也一样。"""
        fz = getattr(self.app, "freeze", None)

        def held() -> bool:
            return (self.halted() or self.app.drain.active() or bool(fz and fz.on())
                    or bool(diskspace.blocked(self.app, "background")))

        switches.check()
        if not held():
            return 0.0
        t0, poll = now(), float(pol("step_poll_s", 0.5))
        epoch = fz.epoch if fz else 0
        while held() and not (stop is not None and stop.is_set()):
            await asyncio.sleep(poll)
            switches.check()
        d = now() - t0
        self.yielded_s += d
        self.yields += 1
        if fz and fz.epoch != epoch:  # 停着的时候数据被恢复 / 重置换掉了：手里是旧数据，这一圈就此收工
            raise Yielded()
        return d

    async def model_call(self, call: Callable[[], Awaitable[T]], stop: asyncio.Event | None = None, wait: bool = True, yield_user: bool = True) -> T:
        """后台的一次模型调用：开始前只过暂停 / 冻结 / 排空 / 磁盘 / 开关闸。进行中及优先级排队不在这里让路：撤不撤只由模型门定——
        名额满了才撤「后台」档、撤下的排回原位、有重做上限，定时档（目标 loop 的一圈）不撤（并发策略二；D32 问题 2 推荐①）。
        wait=False：总暂停时抛 Halted，由调用方留到下一次（主动消息作业，R-D8）；yield_user 参数仅为调用签名保留，
        不再在这里按 user_busy() 抛 Yielded（用户优先、后台让路由模型门统一执行）。
        当前后台功能的总开关关了：在途的调用撤掉，抛 SwitchedOff（不重做）。"""
        if wait:
            await self.step_yield(stop)
        elif self.halted():
            raise Halted()
        _ = yield_user  # 保留调用签名：不再有全局 user_busy 让路效果
        switches.check()
        poll = float(pol("preempt_poll_s", 0.2))
        task = asyncio.ensure_future(call())
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=poll)
                if not task.done() and (off := switches.current_off()):
                    raise switches.SwitchedOff(off)
            return task.result()
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    # ---------- 后台实际会用的来源（T-076：所有后台作业走同一个检查） ----------
    def _rows(self) -> dict[str, dict]:
        """设置 › 模型 的各行（按 id）。refresh：共享来源的额度按 QUOTA_TTL（30 s）的节奏在后台刷新，后台开工前看到的不是隔夜的旧数。"""
        try:
            return {r["id"]: r for r in self.app.model_sources.view(refresh=True).get("sources") or []}
        except Exception:  # noqa: BLE001  读不到来源信息按没有共享 / 付费来源处理
            return {}

    def _stop_why(self, model: str, rows: dict[str, dict]) -> tuple[str, str] | None:
        """这个候选后台现在不能用的原因 (kind, 说明)：付费 key 没开给后台 / 今天到了上限；共享停了 / 只剩给对话留的额度。能用 None。"""
        from ..model.compute_kind import PAID, kind_of

        k = kind_of(self.cfg, model)
        if k == PAID and getattr(self.app, "bg_paid", None) is not None:
            held = self.app.bg_paid.held()
            if held == "off":
                return "bg_paid_off", "「后台也用付费 key」没打开"
            if held == "cap":
                return "bg_paid_cap", "后台今天在付费 key 上用到了每日上限"
        row = rows.get(model[4:]) if model.startswith("src:") else None
        if row is not None and row.get("kind") == "share":
            why = self.share_stop(row)
            if why:
                return "share_reserved", why
        return None

    @staticmethod
    def share_stop(row: dict) -> str | None:
        """一行共享来源后台还能不能用：分享方停了、或剩下的（每天剩余和总量剩余取小，left）不到 runs.share_reserve_tokens → 原因。"""
        if row.get("state") in SHARE_STOP:
            return f"共享算力暂不可用：{row.get('state')}"
        left = row.get("left", row.get("today_left"))
        if left is not None and left <= int(run_center.limit("runs.share_reserve_tokens", 20000)):
            return "共享算力的余量留给对话"
        return None

    def filter_chain(self, models: list[str]) -> tuple[list[str], str | None, str | None]:
        """后台候选里去掉现在不能用的（LLMClient.candidates 对每次后台调用都过这里）：返回 (剩下的, 第一个去掉的原因, 类型)。"""
        rows, kept, why, kind = self._rows(), [], None, None
        for m in models:
            stop = self._stop_why(m, rows)
            if stop is None:
                kept.append(m)
            elif why is None:
                kind, why = stop
        return kept, why, kind

    def pick(self, role: str = "tasks") -> tuple[str | None, str | None, str | None]:
        """后台这一步（role）实际会先用哪个候选：(模型, None, None)；一个都用不了时 (None, 原因, 类型)。
        与前台聊天共用 LLMClient 的统一候选、付费边界、后台预算和健康资格，不把冷却 / 付费待确认的来源当备用。"""
        from ..model.llm import LLMError

        llm = getattr(self.app, "llm", None)
        if llm is None or not hasattr(llm, "candidates"):  # 测试里的假模型：没有候选链，按这个角色配的模型算
            return self.cfg.model_for(role), None, None
        plan_fn = getattr(llm, "request_plan", None)
        if callable(plan_fn):
            try:
                sync_fn = getattr(getattr(llm, "sources", None), "sync", None)
                if callable(sync_fn):
                    sync_fn()
                plan = plan_fn(role, None, bg=True, no_share=False, has_images=False, allow_cloud_images=None, fallback=True)
            except LLMError as e:
                return None, str(e), e.kind
            live = [m for m in plan.get("models") or [] if (plan.get("by_model") or {}).get(m)]
            if live:
                return live[0], None, None
            if plan.get("held"):
                lost = plan.get("lost")
                if lost:
                    return None, str(lost.get("state_msg") or "分享来源不可用"), lost.get("kind") or "share_error"
                pe = plan.get("primary_error")
                if pe and plan.get("policy") != "ask":
                    return None, pe.get("message") or "主力来源不可用", pe.get("kind") or "unknown"
                return None, "后台的模型来源需要先确认是否改用付费来源", "paid_fallback_needs_ok"
            return None, "后台的模型来源暂时都不可用（冷却中或正在恢复）", "sources_unavailable"
        try:
            cands = llm.candidates(role, bg=True)
        except LLMError as e:
            return None, str(e), e.kind
        live = [m for m in cands if not hasattr(llm, "has_eligible_model") or llm.has_eligible_model(m, role=role, bg=True)]
        if not live:
            return None, "后台的模型来源暂时都不可用（冷却中或正在恢复）", "sources_unavailable"
        return live[0], None, None

    def check(self, role: str = "tasks", owned: bool = True) -> str | None:
        """后台的活开工前统一问这一句（loop、主动判断、工作单、记忆整理、摘要…）：总暂停、后台没有能用的来源
        （付费 key 没开给后台 / 到了上限、朋友的共享只剩给对话留的）→ 原因；能开工 None。按后台实际会用的那条来源判断。
        owned=False：用户自己开的目标推进，总暂停不拦（数据恢复 / 重置期间照样拦）。"""
        fz = getattr(self.app, "freeze", None)
        if self.paused() and (owned or (fz and fz.on())):
            return "后台已全部暂停"
        _, why, _ = self.pick(role)
        return why

    # ---------- 共享算力 ----------
    def share_row(self, role: str | None = None) -> dict | None:
        """后台这一步实际会先用的来源是共享算力时返回那一行（limits / today_left / left / state）；不是共享来源返回 None。
        role 不给按 tasks（后台回合的默认角色）。不再看「前台正在用」的那条：后台其实在本机上跑时，不因朋友的额度停下。"""
        mdl, _, _ = self.pick(role or "tasks")
        if not mdl or not str(mdl).startswith("src:"):
            return None
        row = self._rows().get(mdl[4:])
        return row if row and row.get("kind") == "share" else None

    def share_cap(self, base: int = 1, role: str | None = None) -> tuple[int | None, str | None]:
        """共享算力下的并发上限：min(base, 分享方 limits.concurrency)；不是共享来源 (None, None)；用不了 (0, 原因)。"""
        row = self.share_row(role)
        if row is None:
            return None, None
        if row.get("state"):
            return 0, f"共享算力不可用（{row.get('state_msg') or row['state']}）"
        if row.get("left", row.get("today_left")) == 0:
            return 0, "共享额度今天用完了"
        lim = (row.get("limits") or {}).get("concurrency")
        base = max(1, int(base))
        return (min(base, int(lim)) if lim else base), None

    def share_reserved(self, role: str | None = None) -> str | None:
        """后台不开工的原因（同 check）：分享方停了、共享剩下的（每天剩余和总量剩余取小）不到 runs.toml runs.share_reserve_tokens、
        付费 key 没开给后台或到了上限；可以用返回 None。"""
        _, why, _ = self.pick(role or "tasks")
        return why

    # ---------- 并发 ----------
    def capacity(self) -> int:
        """同时在跑的后台 agent 活的上限（loop 的一圈、主动产出的一张工单各占一个）；共享算力时再按分享方限额收。"""
        raw = run_center.limit("runs.background", None)
        try:
            cap = max(0, int(raw)) if raw is not None else 0
        except (TypeError, ValueError):
            cap = 0
        share, _ = self.share_cap(int(run_center.limit("runs.background_share", 1)))
        return min(cap, share) if share is not None else cap

    def used(self) -> int:
        """现在占着的后台位。"""
        return len(self.active)

    def free(self) -> int:
        return max(0, self.capacity() - self.used())

    def idle_free(self) -> int:
        """闲时才跑的活还能再开几个：它们最多占「总位数 − 1」个位子，永远留一个给有人等的事，那件事来了不用等谁让路、直接开工。
        只有一个位子时（共享算力按分享方限额收到 1、或他自己配成 1）这一个闲时可以用——否则常驻目标永远轮不到；有人等的事来了它做完手上这一步就让。"""
        cap = self.capacity()
        return max(0, max(1, cap - 1) - sum(1 for a in self.active.values() if a.get("idle"))) if cap > 0 else 0

    def blocked(self, owned: bool = True) -> str | None:
        """现在不开新活的原因；None = 可以开（前台是否在忙另问 foreground / wait_clear）。owned=False：用户自己的活，总暂停不拦。"""
        if owned and self.paused():
            return "后台已全部暂停"
        raw = run_center.limit("runs.background", None)
        try:
            cap = int(raw) if raw is not None else 1
        except (TypeError, ValueError):
            cap = 1
        if cap <= 0:  # 并发写成 0 当作总暂停，说清是哪一项（N-D33-08）
            return "后台已全部暂停（policies/runs.toml runs.background 设成了 0）"
        if self.app.drain.active():
            return "准备重启"
        _, why = self.share_cap()
        return why or self.check(owned=owned)

    def enter(self, kind: str, key: str, name: str = "", idle: bool = False) -> None:
        self.active[key] = {"kind": kind, "name": name, "started_at": now(), **({"idle": True} if idle else {})}
        self._book(kind, key, name, True)

    def leave(self, key: str) -> None:
        rec = self.active.pop(key, None)
        if rec is not None:
            self._book(rec.get("kind") or "", key, rec.get("name") or "", False)
        self._free.set()
        self._hand_over()

    def _book(self, kind: str, key: str, name: str, entering: bool) -> None:
        """后台位在登记表里的那一份（bg_agent）：目标一圈 / 主动工单的 job 是闸门的票投影出来的，这里只给它加 / 减位的名额；
        没有闸门的票（闸门关着）的，进位时自己登记、出位时收工。不调模型的活不登记（占位只在 Background.active 里数）。"""
        if kind not in ("loop", "proactive_work"):
            return
        from ..model import model_gate
        from ..jobs import card, native
        from ..jobs import registry as R

        jkind, stage = ("loop_round", "") if kind == "loop" else ("card_gen", "make")
        jkey = card.job_key(self.app, kind, key)
        reg = self.app.job_manager.peek()
        j = reg.get(jkind, jkey) if reg is not None else None
        if entering:
            if j is None or not j.live:
                native.put(self.app, jkind, jkey, state=R.RUNNING, label=name[:60], tier=model_gate.SCHEDULED if kind == "loop" else model_gate.IDLE, owner="familiar", stage=stage)
            native.bump(self.app, jkind, jkey, "bg_agent", 1)
        elif j is not None and j.live and not j.gate_kind:
            native.end(self.app, jkind, jkey, R.SUCCEEDED)
        else:
            native.bump(self.app, jkind, jkey, "bg_agent", -1)

    def _hand_over(self) -> None:
        """位子空出来：排着的主动工单马上接上，再叫目标 loop 看一眼（不等调度器的下一拍）。工单没有自己的轮询（只在入队、自己的单做完、
        前台回合结束时看一眼队列），位子被目标 loop 的圈占着的时候入队的单，以前要等到下一个前台回合结束才被发现。
        只通知队列，查库和准入都不占用正在收尾的调用方。"""
        try:
            if (pw := getattr(self.app, "proactive_work", None)) is not None:
                pw.kick()
        finally:
            if (loops := getattr(self.app, "loops", None)) is not None:
                loops.kick()

    @contextlib.asynccontextmanager
    async def slot(self, kind: str, key: str, name: str = ""):
        """占一个并发位：满了就等别的活做完。出来时自动让出。"""
        while self.free() <= 0 and key not in self.active:
            self._free.clear()
            try:
                await asyncio.wait_for(self._free.wait(), timeout=float(pol("yield_poll_s", 2)) * 5)
            except asyncio.TimeoutError:
                pass
        self.enter(kind, key, name)
        try:
            yield
        finally:
            self.leave(key)

    def overview(self) -> dict:
        paused = self.paused()
        return {"paused": paused, "foreground": self.foreground(), "capacity": self.capacity(), "blocked": self.blocked(),
                "running": [{"key": k, **v} for k, v in self.active.items()], "yielded_s": round(self.yielded_s, 1), "yields": self.yields, "preempted": self.preempted,
                "scope": self.scope(), "halted": list(self.halted_items) if paused else []}
