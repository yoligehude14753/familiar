# agent loop（逆向 B/C）：按会话类型选块集拼系统提示（每轮全文注入常驻文件 + 自动记忆检索 + todo + 目标 + turn_directives）
# → 调模型（流式 + namespace 工具，按受众下发）→ 执行工具（需审批的先过 sentinel）→ 循环到无工具调用或步数上限。
# 主聊天单条永续：超长时先 memory flush 再用摘要替换一段历史（compactions 表），压缩后下一轮提示重读 todo。
# 子 agent 结果以隐藏 handoff 消息回流（可见会话不等子 agent：本轮照常结束，结果在父会话空闲时另起隐藏 handoff 回合交回）；
# 回复里的 [[widget:id]] 绑定卡片并发 delta.presentation；nothing_to_do 结束投递回合。工具按 tools/__init__.py 的 action 工具与懒加载每步重算。
from __future__ import annotations

from ..base.tool_api import ALLOW_ALL

import asyncio
import hashlib
import inspect
import json
import logging
import sqlite3
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from ..chat.soul import SoulTagFilter, extract_tag
from .turn_stream import StepStream, redact_input, wait_inner
from .session_loop import END_DISPATCHED, SessionLoop
from ..base import loop_contract
from ..base import design, locale as i18n, handoff
from ..store import ledger, stream_v2
from .. import prompts
from ..conf import switches
from ..tasking import task_grants
from ..jobs import delegated, origins, run_clock, stop_report, bg, native
from ..jobs import gate_of
from . import approval_reply, fact_targets, loopguard, option_agent, overflow_retry, reply, vet
from . import reactions as rx
from ..model import model_gate, kind_call
from ..model.context_budget import session_context
from ..phone import phone_use
from ..runtime import shutdown
from ..chat import first_screen, sidechat
from ..store.db import new_id, now, storage_failure, write_off_loop
from ..store.events import AGENT_STATUS, APPROVAL_DECIDED, APPROVAL_REQUESTED, CONTEXT_ASSEMBLED, DELTA_MESSAGE_START, DELTA_PRESENTATION, DELTA_TURN_DONE, MESSAGE_DELETED, SESSIONS_UPDATED, SUBAGENTS_UPDATED, TURN_STATUS
from ..chat.presentations import TOKEN, reply_notify_body, strip_card_markers, strip_tokens, token
from ..tools import source_ok
from ..tools.reply import DELIVERABLE_DELIVERED
from ..model.llm_kinds import kind_cfg, kind_for_origin
from .turn_compaction import Compactor
from .turn_guards import ReplyGuards
from .turn_queue import InputQueue
from .turn_registry import Busy, TurnHandle, TurnRegistry
from .turn_recovery import TurnRecovery
from .turn_tools import StepBudget, convert_pseudo_calls
from .turn_prompt import WORKER_LAYOUTS, PromptBuilder, mark_echo, origin_spec, with_turn_context
from .context_assembler import canonical_manifest_sha256
from .project_binding import bind_if_project
from ..initiative import push as push_rules
from ..base.tool_api import ToolContext, canonical, group_of
from ..model.llm import AUTO_EXPANDED, LLMError, foreground, is_foreground, share_scope
from ..model.model_sources import chat_provider_caps
from ..model.tokens import estimate_budget, estimate_text_budget
from ..guard.safety import iso_local
from ..model.model_errors import RESEND_NOTE, wait_note
from ..chat.session_store import MAIN, VISIBLE_KINDS, SessionStore, last_user_text
from ..base.turn_context import CURRENT_SESSION, SLASH

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.agent")
SUB_STATUS = {"running": "running", "succeeded": "succeeded", "failed": "failed", "cancelled": "cancelled"}
AUDIENCE = {"user_chat": "chat", "side_chat": "side", "subagent": "subagent", "scheduler_worker": "worker", "goal_loop": "worker", "proactive_delivery": "delivery"}
STOP_HOWS = ("user", "follow_up", "interrupt", "host", "handoff")  # 停止来源（Agent.cancel 的 how）；kv stop:<sid> 的值也只认这五个
STOP_SLOW_S = 8.0  # cancel 之后这么久回合还没收尾：记日志并抓一次栈（观测，不改行为）
_WARNED_BUFFERED: set[str] = set()  # 已经提醒过「声明是 buffered 但调用方没传」的来源（每个来源只吵一次）
# 与 W2-T3 jobs.origins.GATE_ORIGINS 对齐的兜底：只有这些来源持有 Owner 前台让路权。
# W2-T3 合入后 origins.holds_owner_gate 存在就以它为准；这里保持同一份集合，Participant / Comm / Hook / Schedule / Subagent / Workflow / Proactive 不会自堵后台。
GATE_ORIGINS = frozenset({"chat", "side", "user", "upload", "artifact", "card_confirm", "feed", "idea"})


def _fallback_holds_owner_gate(origin: str | None) -> bool:
    return (origin or "chat") in GATE_ORIGINS


class InputGone(RuntimeError):
    """这一轮的输入消息已经被删了（块2，C2-07）：不许按队列正文重新 INSERT 把它复活，这一轮静默作废。"""

    def __init__(self, mid: str):
        super().__init__(f"输入消息已删除：{mid}")
        self.message_id = mid


def _warn_buffered(origin: str) -> None:
    """ORIGIN_SPECS 说这一来源的回合整轮 buffered，调用方却没传 buffered=True：提醒一次（不擅自改这一轮的行为）。"""
    if origin in _WARNED_BUFFERED:
        return
    _WARNED_BUFFERED.add(origin)
    log.warning("回合来源 %s 声明为 buffered（整轮不推 delta），但这次调用没传 buffered=True，按没传处理", origin)


class Agent:
    def __init__(self, app: "App", db, cfg, ws, bus, executor, streams, wait_attachments: Callable[[str], Awaitable[None]]):
        self.app, self.executor, self.streams, self.wait_attachments = app, executor, streams, wait_attachments  # 装配处注入：streams 助手正文的内存流登记处（store/stream_v2.py）；wait_attachments 回合开头等这条消息的附件识别（ingest/recognition.py）
        self.db, self.cfg, self.ws, self.bus = db, cfg, ws, bus
        self.turns = TurnRegistry(lambda sid: native.book_turn(self, sid), db=self.db)  # 回合开始 / 收尾时往任务登记表记一笔； 正在跑的回合：任务、输入、是否亮工作状态、runs、可直接停的会话（turn_registry.py）
        self._delivering: dict[str, bool] = {}  # 正在跑主动投递回合的会话（buffered）
        self.partial_published: dict[str, list[str]] = {}  # 被取消 / 出错的子 agent 回合已挂的卡 token（subagents._run 超时交回时取走）
        self._status_sent: dict[str, tuple] = {}  # 上次发出的 agent.status，去重
        self._note: dict[str, str] = {}  # 模型来源在排队（共享并发满）时状态行上的一句话（agent.status.note）
        self._context_emitted: dict[tuple[str, str, str], bool] = {}  # 已发过 context.assembled 的 (session_id, message_id, manifest_sha256)
        self._preview_cache: dict[tuple, tuple[str, list[dict]]] = {}  # 固定开销纯预览缓存（避免压缩计量反复 build_prompt + 查库）
        self._turn_st: dict[str, dict] = {}  # 回合正在做什么（turn.status）：sid -> {phase, text, since, tool_call_id?}
        self._stopping: dict[str, str] = {}  # 被停止的会话 → 停止来源 how（STOP_HOWS）；区别于投递被抢占、正常关停这类没有来源的取消
        self._stopped_with: dict[str, list[dict]] = {}  # 用户点停止时一起停掉的手机 / 浏览器任务（{kind, key, title}），回合收尾写停止汇报时取
        self._option_tasks: set[asyncio.Task] = set()  # 回复发完后在后台补选项的任务（_option_later）；留引用，关停 / 测试可等（settle_options）
        self.prompt = PromptBuilder(app, self)
        self.guards = ReplyGuards(app, self)
        self.queue = InputQueue(app, self)
        self.compaction = Compactor(app, self)
        self.recovery = TurnRecovery(app, self)
        store = app.session_store = SessionStore(app, self.db, self.bus)  # 装配名 app.session_store（会话与消息的仓库，U14）；回合单元往里登记三个口
        store.is_busy = self.busy
        store.enforce = self._enforce
        store.on_delete(self.forget_session_context)
        self.bus.observe(self._on_event)

    def forget_session_context(self, sid: str) -> None:
        """只释放已删除会话的上下文，保留其他会话的预览和去重状态。"""
        self.executor.forget_reads(sid)
        self.prompt.clear_last_assembly(sid)
        self.compaction.forget_session(sid)
        self._status_sent.pop(sid, None)
        for key in tuple(self._context_emitted):
            if key[0] == sid:
                del self._context_emitted[key]

    def forget_fixed_preview(self, sid: str) -> None:
        for key in tuple(self._preview_cache):
            if key[0] == sid:
                self._preview_cache.pop(key, None)

    # ---------- 工作状态（A:chat-status S02：Core 发会话级状态，客户端只渲染） ----------
    def background_count(self, sid: str) -> int:
        """这个会话派出去、还在做的事（「交办的事」：子任务、后台命令、工作流、浏览器任务、手机任务，pam.delegated）。"""
        return delegated.count(self.app, sid)

    def status_of(self, sid: str) -> dict:
        """这个会话现在是什么状态：idle / working / needs_approval（端上只渲染这个）。
        「在等你确认」只认**有主**的卡（块1，C1-08；B1b 补齐并发场景）：属于当前活跃 turn_id 的、他说话叫醒过而显式留着的（detached=1）、
        定时任务等满留成「待你批准」的（later.parked_at）、手机任务正在等的那张（turn_id = 手机任务的 run_id）、
        子任务 / 工作流步骤的卡且那件子任务还在做——判定全收在 sentinel（waiting / subtask_waiting），只算这个会话的卡、忙着也照算
        （以前忙时只认本轮卡，parked 卡与手机任务卡的提示会消失；空闲时的子任务卡另有 subtask_waiting 一条）。
        以前按会话查任意 pending 卡，一张早就没人等的旧卡会把此后每一轮都钉成「等你确认」，批了也不会执行。"""
        activity = "idle"
        if self.busy(sid) and self._turn_visible(sid):
            activity = "needs_approval" if self.app.sentinel.waiting(sid, self.turns.turn_id(sid)) else "working"
        elif self.app.sentinel.subtask_waiting(sid):
            activity = "needs_approval"  # 这个对话派出的子任务 / 工作流步骤在等一张卡，且那件子任务还在做（卡出在这里，sentinel.shown_in）
        hybrid = getattr(self.app, "hybrid", None)
        if hybrid and hybrid.enabled and not hybrid.local and not self.busy(sid):
            owner = hybrid.owners.get(sid)
            if owner["owner"] != "cloud" and owner["lease_until"] > now():
                running = self.app.session_store.session(sid)["context"].get("desktop_turn") == "running"
                pend = self.db.one("SELECT 1 FROM approvals WHERE session_id=? AND status='pending'", (sid,))
                activity = "needs_approval" if pend else "working" if running else "idle"
        step = self.executor.current_step(sid) if activity == "working" else ""
        note = self._note.get(sid, "") if activity == "working" else ""
        turn = {k: v for k, v in self._turn_st[sid].items() if k != "session_id"} if activity != "idle" and sid in self._turn_st else None
        return {"session_id": sid, "activity": activity, "background": self.background_count(sid), **({"step": step} if step else {}),
                **({"note": note} if note else {}), **({"turn": turn} if turn else {})}

    def turn_phase(self, sid: str, phase: str, text: str = "", tool_call_id: str | None = None, *, emit=None) -> None:
        """turn.status：这一轮正在做什么（正在思考 / 正在写回复 / 某一步工具的摘要 / 等你确认），只在变化时发；投递、后台回合不发。"""
        if not self._turn_visible(sid):
            return
        text = text or i18n.t(f"turn.{phase}", i18n.effective(self.app))
        cur = self._turn_st.get(sid)
        if cur and cur["phase"] == phase and cur["text"] == text and cur.get("tool_call_id") == tool_call_id:
            return
        try:
            if self.app.session_store.session(sid)["kind"] not in VISIBLE_KINDS:
                return
        except KeyError:
            return
        st = {"session_id": sid, "phase": phase, "text": text, "since": int(now() * 1000), **({"tool_call_id": tool_call_id} if tool_call_id else {})}
        self._turn_st[sid] = st
        (emit or self.bus.emit)(TURN_STATUS, st)

    def _turn_idle(self, sid: str) -> None:
        self.executor.clear_tool(sid)
        if self._turn_st.pop(sid, None) is not None:
            self.bus.emit(TURN_STATUS, {"session_id": sid, "phase": "idle", "text": "", "since": int(now() * 1000)})

    def _wait_note(self, sid: str, info: dict | None) -> None:
        """LLMClient 在共享来源上排队时调（WAIT_NOTE）：info = {"ahead": n | None} 显示「前面还有 n 人」，{"text"} 显示分享方发来的原话，None 收起。"""
        if info is None:
            self._note.pop(sid, None)
        elif info.get("text"):  # 分享方那边发来的一句（排在第几、正忙稍后继续）
            self._note[sid] = str(info["text"])
        elif info.get("resend"):  # 共享请求卡在路上、收掉重发了（llm.SHARE_HEAD_S）
            self._note[sid] = RESEND_NOTE.get(i18n.effective(self.app)) or RESEND_NOTE["zh"]
        else:
            self._note[sid] = wait_note(info.get("ahead"), i18n.effective(self.app))
        self.emit_status(sid)

    def message_done(self, payload: dict) -> dict | None:
        """回合内发 delta.message_done 的唯一出口：v2 会话由流登记处保证每条消息只有一个终态，其余改发补丁。"""
        return self.streams.message_done(payload)

    def emit_status(self, sid: str | None) -> None:
        if not sid:
            return
        try:
            kind = self.app.session_store.session(sid)["kind"]
        except KeyError:
            return
        if kind not in VISIBLE_KINDS:  # 子 agent / worker 会话不对端显示
            return
        st = self.status_of(sid)
        if st["activity"] == "idle" and not self.busy(sid):
            self._turn_idle(sid)
            st.pop("turn", None)
        key = (st["activity"], st["background"], st.get("step", ""), st.get("note", ""))
        if self._status_sent.get(sid, ("idle", 0, "", "")) == key:
            return
        self._status_sent[sid] = key
        self.bus.emit(AGENT_STATUS, st)

    def status_snapshot(self) -> list[dict]:
        """hello_ok.status：主聊天 + 所有非 idle 的可见会话。"""
        sids = {MAIN} | set(self.turns.tasks())
        sids |= {r["parent_session_id"] for r in self.db.all("SELECT DISTINCT parent_session_id FROM subagents WHERE status='running'")}
        sids |= {i["session_id"] for i in self.app.procs.items.values() if i["status"] == "running"}
        sids |= {r["session_id"] for r in self.db.all("SELECT DISTINCT session_id FROM approvals WHERE status='pending' AND origin='subagent'") if r["session_id"]}
        out = []
        for sid in sorted(sids):
            try:
                if self.app.session_store.session(sid)["kind"] not in VISIBLE_KINDS:
                    continue
            except KeyError:
                if sid != MAIN:
                    continue
            st = self.status_of(sid)
            if sid == MAIN or st["activity"] != "idle" or st["background"]:
                out.append(st)
        return out

    def _on_event(self, ev: dict) -> None:
        t, p = ev["event"], ev["payload"]
        if not hasattr(self.app, "procs"):  # App 还在组装
            return
        if t == APPROVAL_REQUESTED:
            self.emit_status(p.get("session_id"))
            if p.get("session_id") and self.busy(p["session_id"]):
                self.turn_phase(p["session_id"], "approval")
        elif t == APPROVAL_DECIDED:
            r = self.db.one("SELECT session_id FROM approvals WHERE approval_id=?", (p.get("approval_id"),))
            if r and (tt := self.executor.current_tool(r["session_id"])) and self.busy(r["session_id"]):
                self.turn_phase(r["session_id"], "tool", tt[0], tt[1])
            self.emit_status(r["session_id"] if r else None)
        elif t == SUBAGENTS_UPDATED:
            self.emit_status(p.get("parent_session_id"))
            if p.get("browser_task_id") and p.get("change") == "finished" and p.get("status") != "cancelled":
                # 兼容旧浏览器生产者：它在空闲父会话写隐藏消息后立即标 delivered，却未起交回回合。
                # 下一 tick 再处理，等生产者同步收尾；新浏览器已自行起交回时，busy 检查会跳过。
                row = self.db.one("SELECT parent_session_id FROM subagents WHERE agent_id=?", (p.get("agent_id"),))
                if row and not self.busy(row["parent_session_id"]):
                    bg.spawn(self._browser_handoff(p["agent_id"]), name="agent.browser_handoff")

    def drop_turn_notes(self, sid: str) -> None:
        """清掉给这个会话下一轮的一次性说明（被打断续跑 resume:、刚压缩过 compacted:）。chat_clear 清空对话时调：它们说的是清空前的事。"""
        self.db.kv_del(f"resume:{sid}")
        self.db.kv_del(f"compacted:{sid}")

    async def _browser_handoff(self, aid: str) -> None:
        row = self.db.one("SELECT * FROM subagents WHERE agent_id=?", (aid,))
        if not row or row["status"] in ("running", "cancelled") or self.busy(row["parent_session_id"]):
            return
        handoff.source(self.app, "subagent").mark(aid, False)
        self.recovery.handoff_ready(row["parent_session_id"])

    # ---------- 滚动 compaction（逆向 C4） ----------
    @staticmethod
    def _compaction_kwargs(fn, system: str | None, tools: list[dict] | None, model: str | None = None) -> dict:  # default-ok: None = 不向旧树压缩器传路由模型（支持 model 的显式传）
        """T2 的 Compactor 若接受 system / tools / model（固定开销计量与真实路由模型），按签名传进去；旧树没有这些形参就原样调用。"""
        kw: dict[str, Any] = {}
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            params = {}
        var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        if system is not None and ("system" in params or var_kw):
            kw["system"] = system
        if tools is not None and ("tools" in params or var_kw):
            kw["tools"] = tools
        if model is not None and ("model" in params or var_kw):
            kw["model"] = model
        return kw

    def _note_fixed(self, sid: str, system: str, tools: list[dict], model: str | None = None) -> None:  # default-ok: None = 只缓存固定开销，不改本会话已选模型
        self._preview_cache.clear()
        fn = getattr(self.compaction, "note_fixed", None)
        if callable(fn):
            try:
                params = inspect.signature(fn).parameters
            except (TypeError, ValueError):
                params = {}
            var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            kw = {"model": model} if model is not None and ("model" in params or var_kw) else {}
            if len(params) >= 3 or "sid" in params or "session_id" in params:
                fn(sid, system, tools, **kw)
            else:
                fn(system, tools, **kw)

    def _provider_caps(self, model: str) -> dict:
        try:
            ms = getattr(self.app, "model_sources", None)
            fn = getattr(ms, "chat_provider_caps", None)
            caps = fn(model) if callable(fn) else chat_provider_caps(model)
            if isinstance(caps, dict):
                return {"supports_system": True, "supports_consecutive_user": True, **caps}
        except (ImportError, AttributeError, TypeError, ValueError, KeyError, RuntimeError):
            pass
        try:
            return chat_provider_caps(model, cfg=self.cfg)
        except (ImportError, AttributeError, TypeError, ValueError, KeyError, RuntimeError):
            return {"supports_system": True, "supports_consecutive_user": True}

    def _fold_turn_context_for(self, model: str) -> bool:
        caps = self._provider_caps(model)
        return not bool(caps.get("supports_consecutive_user", True)) or not bool(caps.get("supports_system", True))

    def preview_fixed_overhead(self, sid: str, *, layout: str | None = None, origin: str = "chat",  # default-ok: chat = 预览普通对话来源（仅用于分流与布局，不是权限判定）
                               model: str | None = None) -> tuple[str, list[dict]]:  # default-ok: None = 使用当前配置的默认 chat 模型（预览固定开销只看默认模型）
        """纯预览：这一轮不产生任何副作用地拼出固定提示词（系统提示）和工具 schema，给预算观测 / 小窗口裁剪用。"""
        lay = self.prompt.layout_for(sid, layout)
        llm = getattr(self.app, "llm", None)
        key = (sid, lay, origin, model, getattr(llm, "_generation", None))
        cached = self._preview_cache.get(key)
        if cached is not None:
            return cached[0], list(cached[1])
        system, _turn = self.prompt.build_prompt(sid, "", None, layout=lay, origin=origin, preview=True, model=model)
        ctx = ToolContext(session_id=sid, origin=origin, turn_id=None, allow=ALLOW_ALL, audience=AUDIENCE.get(lay, "chat"))
        tools = self._fit_tools_budget(self.executor.tools_for(ctx), model=model)
        if len(self._preview_cache) > 64:
            self._preview_cache.clear()
        self._preview_cache[key] = (system, list(tools))
        return system, list(tools)

    def _fit_tools_budget(self, tools: list[dict], model: str | None = None) -> list[dict]:  # default-ok: None = 使用当前配置的默认 chat 模型（调用点选中模型时显式传）
        """小窗口（<=48K）时把常驻工具 schema 按预算裁剪：优先留核心工具，超出的按 schema 大小丢掉（仍可由 tool_search 加载）。
        大窗口原样返回，不改任何既有行为。"""
        plan = self.prompt.fixed_window_plan(model)
        if plan is None or not tools:
            return tools
        budget = plan["tools_budget"]
        costs = [estimate_text_budget(json.dumps(t, ensure_ascii=False)) for t in tools]
        if sum(costs) <= budget:
            return tools
        keep_order = ("file", "exec", "memory", "chat", "tool_search", "web_search", "web_fetch", "date", "skill_search")
        selected: set[int] = set()
        used = 0
        by_name = {str((t.get("function") or {}).get("name") or ""): i for i, t in enumerate(tools)}
        for name in keep_order:
            i = by_name.get(name)
            if i is None or costs[i] + used > budget:
                continue
            selected.add(i)
            used += costs[i]
        for i in sorted(range(len(tools)), key=lambda k: (costs[k], k)):
            if i in selected:
                continue
            if used + costs[i] > budget:
                continue
            selected.add(i)
            used += costs[i]
        return [t for i, t in enumerate(tools) if i in selected]

    def _persist_context_manifest(self, mid: str, entry: dict) -> None:
        try:
            self.app.session_store.message_meta_set([mid], {"context_manifest": entry}, role="user")
        except (sqlite3.DatabaseError, OSError, ValueError, TypeError, KeyError, AttributeError):
            log.exception("context_manifest 没写进消息 meta（message=%s）", mid)

    def _emit_context_assembled(self, sid: str, mid: str, turn_id: str | None, step: int, layout: str,
                                origin: str, lang: str, manifest: dict, *, persist: bool = True) -> str:
        msha = canonical_manifest_sha256(manifest)
        key = (sid, str(mid), msha)
        if key not in self._context_emitted:
            if len(self._context_emitted) > 512:
                self._context_emitted.clear()
            self._context_emitted[key] = True
            self.bus.emit(CONTEXT_ASSEMBLED, {
                "session_id": sid, "turn_id": turn_id, "message_id": mid, "step": step,
                "layout": layout, "origin": origin, "lang": lang,
                "manifest": manifest, "manifest_sha256": msha,
            })
        if persist and mid:
            self._persist_context_manifest(mid, {
                "schema": manifest.get("schema") or "context-assembler/v1",
                "layout": layout, "origin": origin, "lang": lang,
                "manifest": manifest, "manifest_sha256": msha, "at": int(now() * 1000),
            })
        return msha

    async def maybe_compact(self, sid: str, force: bool = False, *, background: bool = False, trigger: str | None = None,
                            system: str | None = None, tools: list[dict] | None = None) -> dict | None:
        run = self.compaction.run
        kw = self._compaction_kwargs(run, system, tools)
        return await run(sid, force, background, trigger=trigger, **kw)  # 滚动压缩在 turn_compaction.py

    def _after_turn_compaction(self, turn: SimpleNamespace) -> None:
        """回合收尾后才量压缩（T2 的 finished watermark 已在 turns.finish 里推进，本轮消息这才算已完成回合）。"""
        try:
            after = self.compaction.after_turn
            ctx_turn = turn.ctx.turn
            system = ctx_turn.get("_loop_system")
            tools = ctx_turn.get("_loop_tools")
            model = ctx_turn.get("_loop_model")
            kw = self._compaction_kwargs(after, system, tools, model=model)
            try:
                if "turn_input_id" in inspect.signature(after).parameters:
                    kw["turn_input_id"] = ctx_turn.get("input_id")
            except (TypeError, ValueError):
                pass
            after(turn.sid, **kw)
        except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
            log.exception("compact_after_turn failed (session=%s)", turn.sid)

    # ---------- 斜杠命令 ----------
    def is_slash_command(self, text: str) -> bool:
        """首词在斜杠命令名单里才算命令；不在名单里的 /xxx 按普通消息处理。"""
        t = str(text or "").strip()
        return t.startswith("/") and bool(t.split()) and t.split()[0].lower() in SLASH

    async def slash(self, sid: str, text: str, held: bool = False) -> dict:
        cmd = text.strip().split()[0].lower()
        lang = i18n.effective(self.app)
        T = lambda k, **kw: i18n.t(k, lang, **kw)  # noqa: E731
        out: Any
        if cmd == "/stop":
            out = T("slash.stopped") if self.cancel(sid) else T("slash.nothing_running")
            if n := delegated.count(self.app, sid):  # 只停这一轮（T-021）：派出去的还在做，说一声在哪停
                out += T("slash.bg_going", n=n)
        elif cmd in ("/compact", "/clear"):
            from ..chat import chat_clear

            # 改历史的会话级命令先停正在跑的那一轮再改（04 根因 D，G06-F7；方案问题 4 推荐项：先停再压缩）。
            # held：这条命令是排队取出来、本身就占着会话（run_turn 传 handle），没有别的回合在跑，直接改
            def stopped(fn):
                return fn() if held else chat_clear.with_session_stopped(self.app, sid, fn)

            try:
                if cmd == "/compact":
                    info = await stopped(lambda: self.maybe_compact(sid, force=True))
                    out = T("slash.compact_failed") if info and info.get("failed") else T("slash.compacted", n=info["compacted"]) if info else T("slash.nothing_to_compact")
                elif self.app.session_store.session(sid)["kind"] in chat_clear.KINDS:  # 同「清空对话」：记分界点，界面一起清空（所有端），旧消息照样能搜到
                    await chat_clear.clear(self.app, sid)
                    out = T("slash.cleared")
                else:
                    await stopped(lambda: self.app.session_store.session_clear_context(sid))
                    out = T("slash.cleared")
            except TimeoutError:
                out = T("slash.clear_busy")
        elif cmd == "/usage":
            r, a = self.app.ledger.summary(sid), self.app.ledger.summary()
            cut = lambda x: T("slash.usage.cut", n=x["interrupted_calls"]) if x["interrupted_calls"] else ""  # noqa: E731  中断的照实计入总量，这里只是点明有几次
            out = T("slash.usage", calls=r["calls"], total=r["total"], p=r["prompt"], c=r["completion"], cut=cut(r),
                    acalls=a["calls"], atotal=a["total"], ap=a["prompt"], ac=a["completion"], acut=cut(a))
        elif cmd == "/status":
            n = self.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id=? AND compacted=0", (sid,))["n"]
            nc = self.db.one("SELECT COUNT(*) AS n FROM compactions WHERE session_id=?", (sid,))["n"]
            pend = self.db.one("SELECT COUNT(*) AS n FROM approvals WHERE status='pending'")["n"]
            out = T("slash.status", n=n, nc=nc, pend=pend, state=T("slash.replying") if self.busy(sid) else T("slash.idle")) + " " + T("slash.status.context", used=(cx := session_context(self.cfg, self.db, sid, self.app.llm))["context_tokens"], window=cx["context_window"])
        elif cmd == "/subagents":
            rows = self.app.subagents.tree(sid)  # 只列这个会话派出的（含再往下一层），不露别的会话的子任务
            def sub_state(r: dict) -> str:
                pos = self.app.subagents.position(r["agent_id"], r["parent_session_id"]) if r["status"] == "running" else 0
                return T("slash.sub.queued", n=pos) if pos else T("slash.sub." + SUB_STATUS.get(r["status"], "failed"))

            out = "\n".join(f"{r['title'] or T('slash.sub.untitled')} · {sub_state(r)}" for r in rows) or T("slash.no_subagents")
        elif cmd in ("/latest", "/history"):
            r = self.db.one("SELECT content FROM messages WHERE session_id=? AND role='assistant' AND content!='' ORDER BY created_at DESC LIMIT 1", (sid,))
            out = r["content"] if r else T("slash.none")
        elif cmd == "/activity":
            known = tuple(k[4:] for k in i18n.STRINGS if k.startswith("act."))  # 只列有中文动作名的类型，不露原始事件
            rows = self.db.all(f"SELECT type, ts FROM events WHERE type IN ({','.join('?' * len(known))}) ORDER BY seq DESC LIMIT 15", known)
            out = "\n".join(f"{iso_local(self.app, r['ts'], '%H:%M')} {T('act.' + r['type'])}" for r in rows) or T("slash.no_activity")
        else:
            out = T("slash.unknown")
        return {"session_id": sid, "status": "slash", "text": str(out), "message_ids": [], "tool_calls": []}

    def busy(self, sid: str) -> bool:
        return self.turns.busy(sid)

    def _turn_visible(self, sid: str) -> bool:
        """这个会话是否有可见回合；未登记可见性（None）按会话类型算（turn_registry 的契约）。"""
        vis = self.turns.visible(sid)
        if vis is not None:
            return bool(vis)
        if not self.turns.busy(sid):
            return False
        try:
            return self.app.session_store.session(sid)["kind"] in VISIBLE_KINDS
        except (KeyError, TypeError, ValueError, AttributeError):
            return False

    def visible_busy(self, sid: str) -> bool:
        """有用户看得见（亮工作状态）的回合在这个会话里跑；隐藏的交回 / 投递 / 续跑回合不算。"""
        return self.turns.busy(sid) and self._turn_visible(sid)

    def user_turn_active(self) -> bool:
        """有持有 Owner 前台让路权的可见回合在跑（主聊天 / 旁聊等用户当面来源）：后台模型步骤据此让路（pipeline.Workflow polite）。
        只“可见”不等于持有让路权：Participant / Comm / Hook / Schedule / Subagent / Workflow / Proactive 的可见回合不为后台制造阻塞。"""
        holds = getattr(origins, "holds_owner_gate", _fallback_holds_owner_gate)
        runs = self.turns.runs()
        tasks = self.turns.tasks() if hasattr(self.turns, "tasks") else {}
        for sid in set(runs) | set(tasks):
            if not (self.turns.busy(sid) and self._turn_visible(sid)):
                continue
            run = runs.get(sid) or {}
            holder = self.turns.holder(sid)
            origin = run.get("origin") or (holder.origin if holder is not None else None)
            if holds(origin):
                return True
        return False

    def working_on(self, sid: str, mid: str | None) -> bool:
        """这条消息所在的那一轮此刻正在跑，而且是亮着工作状态的回合（隐藏的续跑 / 交回 / 投递回合不算）：任务理解条只在这时显示（brief.shown）。"""
        inp, st = self.turns.input_of(sid) or (None, None)
        return bool(mid and st and self.busy(sid) and self._turn_visible(sid) and (mid == inp or mid in st["all_ids"]))

    def cancel(self, sid: str, how: str = "user") -> bool:
        """停止本会话这一轮，how = 谁、因为什么停的（STOP_HOWS），收尾按来源决定作废待批卡、写停止汇报、给输入打「被停止」（见 run_turn 收尾）：
        user 停止键 / chat.cancel / /stop / 删对话；follow_up 立即发送；interrupt 理解条改后重来；host 清空对话、关功能、循环收工、删目标、定时任务被停；
        handoff 混合执行会话写权转走（休眠交接、租约失效），不算用户停：不作废待批卡、不写汇报，卡留给接手的那边接着等。
        how == user 时，这一轮派出去的手机任务、浏览器任务（用户本人触发的）一起停；定时 / 主动消息发起的、子任务、后台命令、工作流不连带，
        各自在「交办的事」里单停（runs.stop），停止汇报说一句后台还有几件在做；删对话时由 stop_and_wait 全部停掉。"""
        if how not in STOP_HOWS:
            raise ValueError(f"停止来源 how 只能是 {STOP_HOWS}，收到 {how!r}")
        # 停止只有一个入口（块1，C1-04）：句柄上的 cancel_event + turns.stop_how 当场落库。
        # 任务已绑上就立刻取消；还在 claim..bind 之间（开轮前要 await 冻结 / 执行环境事实）时，run_turn 在每个 await 返回点
        # 看 handle.cancelled 并立即收尾——所以 busy 的会话永远停得掉，不再写 kv stop:<sid> 等一个 0.5s 的轮询。
        handle = self.turns.holder(sid)
        stopped = False
        if handle is not None and self.turns.cancel(handle, how):
            self._stopping[sid] = how
            stopped = True
            t = self.turns.task(sid)
            if t is not None and not t.done():
                t.cancel()
                self._stop_watch(sid)
        from ..tools import phone as mobile_tools  # 这一轮在手机上起的照片上传也停（T-174）；在跑的手机命令随回合取消发 invoke.cancel
        n = 0 if how == "interrupt" else mobile_tools.stop_uploads(self.app, sid)  # 理解条改后重来只中止这一轮，派出去的事都不动（原 Agent.interrupt 的语义）
        cascaded = self._stop_delegated(sid, report=stopped) if how == "user" else []
        return stopped or n > 0 or bool(cascaded)

    def _stop_delegated(self, sid: str, report: bool) -> list[dict]:
        """用户点停止：这个会话里用户本人触发的手机任务、浏览器任务一起停（异步停法排到事件循环里）；返回停掉的几件，停止汇报按它逐件写。"""
        try:
            rows = delegated.stop_with_turn(self.app, sid)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 连带停失败不影响这一轮自己的停止
            log.exception("stop delegated %s", sid)
            return []
        if rows and report:  # 有一轮在跑才会写停止汇报，没有的话不留给下一轮
            self._stopped_with[sid] = self._stopped_with.get(sid, []) + rows
        return rows

    def _stop_watch(self, sid: str) -> None:
        """观测（不改行为）：cancel 之后 8 秒回合还没收尾，记一条日志并抓一次栈。"""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        inner = self.turns.task(sid)

        async def watch() -> None:
            await asyncio.sleep(STOP_SLOW_S)
            if inner is not None and self.turns.task(sid) is inner and not inner.done():
                try:
                    from ..runtime import loop_monitor

                    stack = loop_monitor.task_stack(inner)
                except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 抓栈失败不影响
                    stack = "（取栈失败）"
                log.warning("cancel 后 %s 秒回合还没收尾 session=%s\n%s", STOP_SLOW_S, sid, stack)

        t = loop.create_task(watch())
        self._option_tasks.add(t)
        t.add_done_callback(self._option_tasks.discard)

    def _expire_turn_approvals(self, turn_id: str, actions: list[dict] | None = None) -> list[dict]:
        """用户停掉的回合里还在等的审批卡：等它的那次调用已经没了，批了也不会执行，按超时收掉（同 Core 重启时的 expire_stale）。
        混合执行开着也一样（DEC-123）：云端代执行那次调用的卡经 remote_approval_links 把 timed_out 送回云端。
        休眠交接取消的不走这里（cancel(how="handoff") 不是用户停），卡留给接手的那边。"""
        out = []
        for r in self.db.all("SELECT approval_id FROM approvals WHERE turn_id=? AND status='pending'", (turn_id,)):
            try:
                out.append(self.app.sentinel.void(r["approval_id"], "stopped"))
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 收卡失败不影响回合收尾
                log.exception("expire approval %s", r["approval_id"])
        # 正在等的那张卡，sentinel 在等待被取消时已经自己记了 timed_out（_wait 的 CancelledError 分支），上面查不到：
        # 按“刚刚过期、且不是等到点自然过期的（那种 gate 正常返回，动作上记着 approval_id）”补回来，停止汇报才写得出“审批卡已作废”
        seen = {r["approval_id"] for r in out} | {a.get("approval_id") for a in actions or []}
        out += [r for r in self.db.all("SELECT * FROM approvals WHERE turn_id=? AND status='timed_out' AND decided_at>=?", (turn_id, now() - 10))
                if r["approval_id"] not in seen]
        return out

    async def stop_and_wait(self, sids: list[str], timeout_s: float = 5.0, why: str = "发起它的对话被删掉了") -> bool:
        """删除 / 归档会话时用（sessions-rpc R-08、T-154）：停掉这些会话的回合并等 run_turn 收尾（半截消息落库、turn_done 发出）后再删，
        免得收尾把消息写回已删的 session_id。登记在 finally 开头清掉，之后到返回都是同步代码，不在登记表的输入里即已收尾。
        排着没回的话先作废：被停的这一轮收尾时会接着回排队的话，那时会话还没删 / 刚归档。"""
        if sids:
            self.queue.drop_pending(sids)
        for s in sids:
            self.cancel(s)
            delegated.stop_all(self.app, s, why, phone=False)
            phone_use.user_stopped(self.app, s, why)
        t0 = now()
        while any(s in self.turns.inputs() for s in sids) and now() - t0 < timeout_s:
            await asyncio.sleep(0.02)
        return not any(s in self.turns.inputs() for s in sids)

    # ---------- 「做完告诉我」（push.py tell_requests；由模型调 task.tell_me 触发） ----------
    def tell_requested(self, sid: str, ctx: ToolContext, mid: str) -> None:
        """他说了「做完告诉我」（模型听懂后调 task.tell_me，reply_tools.tell_me）：这一轮派出去的事由派的地方记（push.want_tell）；此刻已经在途的（他是在说那件事）这里一并记上。"""
        ctx.turn["tell_me"] = mid
        going = [f"sub:{r['agent_id']}" for r in self.app.subagents.in_flight(sid)]
        going += [f"phone:{r.run_id}" for r in phone_use.RUNS.values() if r.session_id == sid and r.phase not in (phone_use.ENDED, phone_use.INTERRUPTED)]
        loops = getattr(self.app, "loops", None)
        if loops is not None:
            vis = self.app.session_store.visible_session(sid)
            going += [f"loop:{g['goal_id']}" for g in loops.list(system=False) if g.get("loop") == "active" and loops.cfg(g).get("session_id") == vis]
        for ref in going:
            push_rules.ask_tell(self.app, ref, sid, mid)
        if going:
            ctx.turn["tell_taken"] = True

    @staticmethod
    def _handed_refs(entries: list) -> list[tuple[str, bool]]:
        """交回的事 → (ref, 没做成)；哪些算交回、怎么算没做成由各来源的 ref 定（手机任务只认结束了的那次）。"""
        return [r for e in entries if (r := e.ref) is not None]

    def _ended_here(self, refs: list[str]) -> list[tuple[str, bool]]:
        """这一轮派出去、回合结束前就已经做完的（phone.use 等到了结果、子 agent 在这一轮里交回过）。"""
        out = []
        for ref in refs:
            kind, _, rid = ref.partition(":")
            if kind == "phone":
                run = phone_use._by_id(rid)
                if run is not None and run.phase == phone_use.ENDED and run.waiters == 0 and run.delivered >= run.seq:
                    out.append((ref, (run.result or {}).get("outcome") != "done"))
            elif kind == "sub":
                row = self.db.one("SELECT status FROM subagents WHERE agent_id=? AND delivered=1", (rid,))
                if row and row["status"] not in ("running", "cancelled"):
                    out.append((ref, row["status"] != "succeeded"))
        return out

    def _tell_kw(self, pairs: list[tuple[str, bool]], text: str) -> dict:
        ref = push_rules.take_tell(self.app, [r for r, _ in pairs])
        return push_rules.tell_kw(ref, dict(pairs).get(ref or "", False), text)

    def _tell_turn_failed(self, sid: str, state: dict) -> None:
        """他说了「做完告诉我」、这一轮当场做却出错了：补一句没做成并推（按停止的是他自己，不补）。"""
        why = state.get("error_message") or "这次出错了"
        text = f"没做成：{why}"
        self.app.session_store.post_agent_message(sid, text, meta={"source": "reply", **push_rules.tell_kw(f"turn:{new_id('t')}")})

    # ---------- 主入口 ----------
    async def run_turn(self, text: str, *, session_id: str | None = None, origin: str = "chat", job_id: str | None = None,
                       goal_id: str | None = None, idea_id: str | None = None, acceptance_rules: list | None = None,
                       role: str = "chat", extra_system: str = "", layout: str | None = None, hidden_input: bool = False,
                       input_meta: dict | None = None, input_message_id: str | None = None, max_steps: int | None = None,
                       buffered: bool = False, input_reply_target: str | None = None,
                       on_interim: Callable[[str], Awaitable[None]] | None = None, vet: Callable[[dict], str | None] | None = None,
                       model: str | None = None, background: bool | str = False, tier: int | None = None, llm_kind: str | None = None,
                       handle: TurnHandle | None = None, auto_expanded: bool = False, direct_action: dict | None = None,
                       **extra_kw: Any) -> dict:
        """llm_kind（docs/design/llm-kinds.md）：这一轮在 LLM 任务配置层里是哪一种事；给了就每一步调模型前现取 kind_cfg（热更新）：
        model（优先级低于工作流步骤 / Bot 指定的模型；空 = 按角色）、temperature / max_tokens、timeout_s（每一次模型请求最多等多久）、allowed_tools（收窄这一步下发的工具）、
        retry（只在这一次请求还没往外吐过一个字时才重试，吐过的不重放）；各项空 = 现状。不给 = 原样。
        background（目标 loop 的一圈）：每一步调模型前先过 app.background.step_yield()，前台有对话回合就等它结束再接着做；
        模型调用进行中他开口不撤（定时档）：撤不撤只由模型门按名额定（app.background.model_call）。
        vet（buffered 投递回合）：写好、推给端之前调一次，返回理由键就不发（状态 nothing_to_do，state["veto"] 带键），由调用方决定记什么。
        on_interim（语音）：某一步带着工具调用又写了正文（长任务的“收到”），执行工具前先交给它念出来（B:reply-style RS-21）。
        buffered（主动投递回合）：回合内不向端推 delta.*，结束时确定要发才整条补发一次；不发、被打断、出错时端上什么都收不到（R-D9）。
        handle：调用方已占好的这次运行（排队取出的那条、混合执行接续）；不给就在这里占，会话正被别的运行占着时抛 Busy。
        这次运行的完整生命周期只在这里：占住 → 执行 → finish 交还 → 收尾广播 → 通知排队接着取下一条。收尾广播既不交还也不起下一轮。"""
        if direct_action is None and extra_kw:
            from ..chat import first_screen

            direct_action = first_screen.direct_action_of_kwargs(extra_kw)
            if direct_action is None:
                raise TypeError(f"run_turn() got unexpected keyword arguments: {', '.join(sorted(extra_kw))}")
        origin_spec(origin)  # 未注册的来源在提交入口直接报错（块1，C1-10）：不猜它该不该亮工作状态、该不该自动续跑
        text, input_meta, src = redact_input(self.app, text, hidden_input, input_meta, origin)
        sid = session_id or self.app.session_store.new_session("side", title=sidechat.side_title(text))
        if sid == MAIN:
            self.app.session_store.main_session_id()
        is_slash = text.strip().startswith("/") and text.strip().split()[0].lower() in SLASH
        if is_slash and origin == "participant":
            return {"session_id": sid, "status": "error", "error": "Participant 不能调用斜杠命令"}
        if is_slash and handle is None:  # /stop 这类命令要在会话正忙时也能用：不占会话
            return await self.slash(sid, text)
        if handle is None:
            claimed = self.turns.claim(sid, new_id("run"), origin=origin, input_message_id=input_message_id)
            if isinstance(claimed, Busy):
                raise claimed
            handle = claimed
        turn: SimpleNamespace | None = None
        turn_error: BaseException | None = None
        settle_error: BaseException | None = None
        try:
            if is_slash:
                return await self.slash(sid, text, held=True)
            if input_message_id:
                # 句柄按占槽顺序排列。即使较早的任务还没调度，也不能在建上下文后反向接管。
                earlier = []
                for slot in self.turns.active_slots(sid):
                    if slot.handle == handle:
                        break
                    if slot.input_message_id == input_message_id:
                        earlier.append(slot.handle.turn_id)
                self.streams.claim_writer(sid, input_message_id, handle.turn_id, earlier=earlier)
            turn = await self._start_turn(handle, text, origin=origin, job_id=job_id, goal_id=goal_id, idea_id=idea_id, acceptance_rules=acceptance_rules,
                                          role=role, extra_system=extra_system, layout=layout, hidden_input=hidden_input, input_meta=input_meta,
                                          input_message_id=input_message_id, max_steps=max_steps, buffered=buffered, input_reply_target=input_reply_target,
                                          on_interim=on_interim, vet=vet, model=model, background=background, tier=tier, llm_kind=llm_kind,
                                          direct_action=direct_action, src=src, auto_expanded=auto_expanded)
            try:
                await wait_inner(self.app, turn.inner, turn.state)
            finally:
                self.executor.clear_step(sid)
        except BaseException as exc:
            turn_error = exc
            raise
        finally:
            settled_as = turn.state["status"] if turn is not None else "aborted"
            released = self.turns.finish(handle, settled_as)
            if released and turn is not None and turn.visible:
                # 模型门在唤醒时重读 visible_busy，须先交还会话，再让后台利用两轮之间的空档。
                gate = gate_of(self.app)
                if gate is not None:
                    gate.user_turn_done()
            try:
                if turn is not None:
                    try:
                        self._settle_turn(turn)
                    except BaseException as exc:
                        settle_error = exc
                        raise
                    finally:
                        # 终态只由一处决定（块1，B1b）：finish 写的是「收尾开始那一刻」的快照，收尾还会改语义——
                        # 关停打断把 cancelled 记成 interrupted、收尾里存储故障把 done 记成 error。账本补成 turn_done 报的那个结论，
                        # 不然账本与端上各说一套（块 7 以 turns 为产品事实来源，分叉会直接变成评测侧的事实错位）。
                        if turn.state["status"] != settled_as:
                            self.turns.amend_outcome(handle.turn_id, turn.state["status"])
                        stream_v2.TURN_WRITER.reset(turn.writer)
                        turn.state.pop("all_ids", None)
                        if not turn.state.get("_turn_done_sent") and not turn.state.get("_turn_done_skipped_restart"):
                            fallback_status = "error" if settle_error is not None else turn.state.get("status")
                            if fallback_status not in ("done", "max_steps", "nothing_to_do", "cancelled", "error"):
                                fallback_status = "error"
                            self._emit_fallback_turn_done(turn.sid, turn.origin, fallback_status, settle_error or turn_error)
            finally:
                self.streams.release_writer(sid, handle.turn_id)
                try:
                    if turn is not None:
                        self._after_turn_compaction(turn)
                finally:
                    if turn is None or turn.continues:
                        self._continue_session(sid, turn)
                    if turn is None and turn_error is not None and not (shutdown.stopping() and isinstance(turn_error, asyncio.CancelledError)):
                        self._emit_fallback_turn_done(sid, origin, "error", turn_error)
        state = turn.state
        state.pop("ack", None)
        self.queue.complete(state.pop("steered", []), {"session_id": sid, **state})
        state.pop("segments", None)
        state["published"] = list(turn.ctx.turn.get("published") or [])  # artifact.publish 挂的卡（子 agent 交回时带给父会话）
        public_mids = state.pop("_public_message_ids", None)
        result = {"session_id": sid, **state}
        if public_mids is not None:
            result["message_ids"] = list(public_mids)
        return result

    async def _wait_out_freeze(self, handle: TurnHandle) -> bool:
        """冻结中（恢复 / 重置）等放开，但「他按了停止」也是一个放行的理由——两边一起等，谁先到算谁（B1b）。
        返回 True = 放开、照常开轮；False = 已经停了（handle.cancelled），调用方走既有的「claim..bind 里被停止」那条路：
        不查执行环境事实、模型一步都不跑、立即收尾并给端上 turn_done(cancelled)。
        以前只 await freeze.wait()：它不是 cancel_event 的等待点，也没绑 task 可 task.cancel()——cancel 回 True、turns.stop_how
        当场落库，回合却一直挂在 freeze 上（导入 / 重置可以冻结几分钟），放开后才收尾，端上这段时间既没有 turn_done 也看不出停了。"""
        while self.app.freeze.on() and not handle.cancelled:
            thaw = asyncio.ensure_future(self.app.freeze.wait())
            stop = asyncio.ensure_future(handle.cancel_event.wait())
            try:
                await asyncio.wait({thaw, stop}, return_when=asyncio.FIRST_COMPLETED)
            finally:  # 没赢的那个收掉：留着会在放开时冒出没人 await 的异常
                for t in (thaw, stop):
                    t.cancel()
                await asyncio.gather(thaw, stop, return_exceptions=True)
        return not handle.cancelled

    async def _start_turn(self, handle: TurnHandle, text: str, *, origin: str, job_id: str | None, goal_id: str | None, idea_id: str | None,
                          acceptance_rules: list | None, role: str, extra_system: str, layout: str | None, hidden_input: bool, input_meta: dict | None,
                          input_message_id: str | None, max_steps: int | None, buffered: bool, input_reply_target: str | None,
                          on_interim: Callable[[str], Awaitable[None]] | None, vet: Callable[[dict], str | None] | None, model: str | None,
                          background: bool | str, tier: int | None, llm_kind: str | None,
                          direct_action: dict | None, src: str | None, auto_expanded: bool = False) -> SimpleNamespace:
        """开轮：建上下文、起模型循环的任务并登记到这次运行的句柄上。返回收尾要用的这一轮（含写者令牌，由 run_turn 收尾时复位）。"""
        sid, spec = handle.session_id, origin_spec(origin)
        if self.app.freeze.on():
            await self._wait_out_freeze(handle)  # 冻结中（恢复 / 重置）：等放开；他在这段窗口里按了停止就不等了，下面按已停止收尾
        lay, ctx = self._open_turn(handle, text, origin, layout, job_id, goal_id, idea_id, acceptance_rules, background, tier, on_interim, buffered,
                                   hidden_input, input_meta, input_message_id, src)
        ctx.turn["auto_expanded"] = bool(auto_expanded)
        if isinstance(direct_action, dict) and direct_action.get("owner"):
            ctx.turn["direct_action"] = dict(direct_action)
        # claim 之后、任务绑上之前就被点了停止（C1-04）：这一轮不再查执行环境事实、不再往里跑，直接按已停止收尾。
        exits = None if handle.cancelled or direct_action else await self._card_and_venue(
            sid, text, origin, hidden_input, input_meta, lay, ctx)
        state: dict = {"text": "", "message_ids": [], "tool_calls": [], "status": "running", "error": None, "all_ids": [], "presentations": [], "published": [],
                       "reply_batches": []}  # reply_batches：本轮每一步、每一段落库的 [(message_id, 正文)]，发卡时按它把 token 认领回原来那条（card-split）
        ctx.turn["calls"] = state["tool_calls"]  # 本轮已执行的工具记录（同一个列表）：memory.note 判依据时看它（memory_source.judge_note）
        opts = {"layout": lay, "hidden": hidden_input, "meta": input_meta or {}, "mid": input_message_id, "max_steps": max_steps,
                "sibling_message_ids": handle.sibling_message_ids,
                "reply_target": input_reply_target, "model": model, "llm_kind": llm_kind or kind_for_origin(origin), "kind_derived": not llm_kind}  # model：这一轮指定模型（只有工作流的 agent(model=) 传，其他回合按角色）
        muted = buffered  # 整轮不推 delta（R-D9）由调用方定：投递 / 交回 / 续跑都是这样起的，传了才算（键位与打断语义都跟着它走）
        if spec.buffered and not muted:
            _warn_buffered(origin)  # 声明说这一来源的回合整轮 buffered，这个调用方没传：提醒一声，但不擅自改这一轮的行为
        visible = spec.visible and not muted  # 点亮工作状态（端上「正在回复」、user_busy() 为真）只由 ORIGIN_SPECS 一处定
        if muted:
            self.bus.mute(sid)
            self._delivering[sid] = True
        writer = stream_v2.TURN_WRITER.set(handle.turn_id)
        with foreground(visible):  # 用户在前台等着：付费来源被拦下时在失败说明里问，不另发提示
            un = origins.UNATTENDED.set(ctx.unattended)  # 这一轮派出去的子任务、浏览器任务跟着它算在不在场
            sw = switches.CURRENT.set(None) if visible else None  # 他在等的回合不归任何后台总开关（哪怕是后台的活顺手起的）
            inner = asyncio.create_task(self._loop(sid, text, ctx, role, extra_system, state, opts))
            if sw is not None:
                switches.CURRENT.reset(sw)
            origins.UNATTENDED.reset(un)
        self.turns.bind(handle, inner, input_message_id, state, visible=visible,
                        run={"origin": origin, "tier": model_gate.turn_priority(origin, background=background, buffered=muted, tier=tier),
                             "started_at": now(), "turn_id": ctx.turn_id})
        if handle.cancelled:  # 绑定之前点过停止：模型循环一步都不跑，wait_inner 会把它记成 cancelled
            inner.cancel()
        self.emit_status(sid)
        return SimpleNamespace(sid=sid, text=text, origin=origin, buffered=muted, visible=visible, hidden_input=hidden_input, input_meta=input_meta,
                               lay=lay, ctx=ctx, state=state, exits=exits, vet=vet, inner=inner, writer=writer, continues=True)

    def _continue_session(self, sid: str, turn: SimpleNamespace | None) -> None:
        """这次运行已交还，接着做：回合刚结束时恰好交回的结果再起一轮 handoff（被停下的不起，停止已连带取消）；
        这一轮跑着时他又说了话（Mika TaskCenter.onEnded：同一对话按先后接着开）就交给排队取下一条，不管这一轮怎么结束的；
        都没有时看清单续跑（混合执行本机端不续，交回的 handoff 回合结束后也看：回合末恰好有交回时只起了 handoff，续跑在这里补上）。"""
        try:
            if turn is not None and turn.state["status"] in ("done", "max_steps", "nothing_to_do", "error") and handoff.pending(self.app, sid):
                self.recovery.handoff_ready(sid)
        finally:
            if self.queue.waiting_ids(sid):
                self.queue.open(sid)
            elif turn is not None:
                self._continue_todo(turn)

    def _continue_todo(self, turn: SimpleNamespace) -> None:
        sid, origin, lay, ctx, state = turn.sid, turn.origin, turn.lay, turn.ctx, turn.state
        if (hy := self.app.hybrid).enabled and hy.local and state["status"] in ("done", "max_steps", "nothing_to_do"):
            return
        if (state["status"] == "done" and lay in ("user_chat", "side_chat")) or (
                origin == "handoff" and state["status"] in ("done", "nothing_to_do") and self.prompt.layout_for(sid) in ("user_chat", "side_chat")):
            self.recovery.maybe_continue_todo(sid, asked=bool(ctx.turn.get("option_made") or any(p.get("kind") == "option" for p in state["presentations"])))

    def _open_turn(self, handle: TurnHandle, text: str, origin: str, layout: str | None, job_id: str | None, goal_id: str | None,
                   idea_id: str | None, acceptance_rules: list | None, background: bool | str, tier: int | None, on_interim: Any, buffered: bool,
                   hidden_input: bool, input_meta: dict | None, input_message_id: str | None, src: str | None) -> tuple[str, ToolContext]:
        """回合开始：通知 hybrid / soul、判布局、建 ToolContext（turn_id 就是句柄的 turn_id）并写这一轮的开关。
        不再清 kv stop:<sid>：停止在按下的那一刻就写进 turns.stop_how 与句柄的 cancel_event，没有「开轮时清掉、停止丢失」这一步。"""
        sid = handle.session_id
        self.app.hybrid.begin_turn(sid)
        self.app.soul.turn_started(sid, origin)
        lay = self.prompt.layout_for(sid, layout)
        srow = self.app.session_store.session(sid)
        atype = srow["context"].get("agent_type")  # 子 agent 预设类型（H16）：白名单进 ctx.allow，下发和执行都按它过滤
        from ..tools.subagent.subagents import session_allow

        ctx = ToolContext(session_id=sid, origin=origin, job_id=job_id, goal_id=goal_id, idea_id=idea_id, acceptance_rules=acceptance_rules or [],
                          depth=srow.get("depth") or 0, audience=AUDIENCE[lay], turn_id=handle.turn_id, agent_type=atype, allow=session_allow(srow["context"]))
        # 项目旁聊的工具绑定（context 带 project_chat 且在带 Group 的构建里才绑；PAM_GROUP=0 的构建整段跳过，见 turn/project_binding.py）
        bind_if_project(self.app, ctx, srow["context"], input_meta or {})
        ctx.unattended = origins.unattended(ctx, self.db)
        if ctx.allow is not ALLOW_ALL:  # 白名单里的懒加载组直接算已加载（这类子 agent 不给 tool_search）
            self.app.tools.load_groups(self.app, sid, sorted({group_of(x.split(".")[0] if not x.startswith("mcp.") else x) for x in ctx.allow}))
        ctx.turn["t0"] = now()  # 回复结束时登记这之后写出的文件（attach_outputs）
        ctx.turn["intake_seq"] = handle.intake_seq  # D1 入站历史边界：构建本轮历史时过滤并发兄弟晚于边界落库的消息
        ctx.turn["_turn_start_seq"] = self.turns.start_seq(handle)
        ctx.turn["background"] = background
        ctx.turn["tier"] = tier  # 调用方定好的模型门档位（model_gate.turn_priority）：答应过的提醒按交办、主动产出按后台
        ctx.turn["on_interim"] = on_interim
        ctx.turn["card_needs_text"] = buffered and origin == "proactive"  # 主动消息带卡也要有一两句正文（只卡不字补一步，见 _loop）
        ctx.turn["hidden_input"] = hidden_input  # 主动消息设置与偏好文件的写保护看它（tools.source_error 读它）
        ctx.turn["input_source"] = src  # 这一轮的输入是谁发起的（user_input 来源字段）；tools.source_error 经 tool_api.user_driven 只读它
        provenance = (input_meta or {}).get("input") or {}
        ctx.turn["input_ref"] = (provenance.get("ref") or {}) if provenance.get("via") == "click" else {}
        ctx.turn["proactive_item"] = (input_meta or {}).get("proactive_item")
        if ctx.turn["proactive_item"]:
            ctx.turn["input_id"] = input_message_id
        ctx.turn["user_text"] = "" if hidden_input else text  # 回复核对的「他这句话」
        ctx.turn["last_user_text"] = last_user_text(self.db, sid) if hidden_input else ""  # 交回 / 唤醒这类没有他的话的轮：他最近一句（手机任务选 App 只认他的话）
        ctx.turn["handed_back"] = text if hidden_input and (input_meta or {}).get("handoff") else ""  # 替后台任务交回结果的回合：交回的结果文本是回复核对事实表的一项（不是模型编的，也不是本轮工具调用）
        ctx.turn["handoff_ids"] = str((input_meta or {}).get("handoff") or "") if hidden_input else ""  # 这一轮收到的是谁的结果（子 agent id 居多）：回合末自检看它们有没有落盘（turn/vet.persist_gap）
        ctx.turn["confirm_first"] = (input_meta or {}).get("confirm_first")  # 主动投递：答应过的事太久了，只问他还要不要做（bugs-0.3.9.2 N1，_pre_block）
        # 消息可能排过队，开轮时重新判断是否仍允许诊断。
        fact_targets.into(ctx.turn, (input_meta or {}).get(fact_targets.KEY))
        if (seen := (input_meta or {}).get("outside_seen")):  # 输入本身拼进了外来内容（事件触发、主动管线的短信 / 通知 / 邮件原文）：从一开始就算读过外来内容（T-008）
            ctx.turn["outside_read"] = str(seen)
        return lay, ctx

    async def _card_and_venue(self, sid: str, text: str, origin: str, hidden_input: bool, input_meta: dict | None, lay: str, ctx: ToolContext) -> Any:
        """点主动卡的回合把卡上状态接上；查本轮的设备 / 环境事实。返回 proactive_exits。"""
        # 做主动卡上确认过的事：点了按钮（带 item_id）→ 卡上跟着写状态；对外动作照常过审批（点卡不免卡，M65）。
        # 他打字回「好」「买好了」不在这里认：开着的卡摘要在本轮上下文里，由模型判断后调 proactivity.card_accept / task.mark_done（reply_tools，UNIFY-SPEC §1）
        exits = self.app.proactive_exits
        if origin == "chat" and not hidden_input:
            try:
                if pi := (input_meta or {}).get("proactive_item"):
                    attempt = input_meta.get("proactive_attempt")
                    # 串到另一条输入时不能先消耗那次直接动作认领。turn_started 仍会原子地检查并开工。
                    pc = exits.confirm_context(pi, attempt) if attempt else None
                    direct_msg = ((pc or {}).get("direct_action") or {}).get("message_id")
                    if pc and (not direct_msg or direct_msg == ctx.turn.get("input_id")):
                        started = exits.turn_started(pi, attempt)
                        ctx.turn["proactive"] = started
                        if started and isinstance(started.get("direct_action"), dict):
                            ctx.turn["direct_action"] = started["direct_action"]
                elif lay == "side_chat":  # 旁聊里自己办卡上那件事：挂到卡上（§7.6 断点 3）
                    exits.match_side(sid, text)
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 卡上状态写不上不挡这一轮
                log.exception("proactive card turn start")
        # 设备 / 环境事实（pam.venue，R4）：手机在不在线、装了哪些 App、云浏览器、电脑在不在线，build_prompt 写成本轮指令当上下文；去哪做由模型定，不按关键词判、不改写它选的工具
        ctx.turn["venue"] = None
        if lay in ("user_chat", "side_chat", *WORKER_LAYOUTS) and origin != "idea":
            from . import venue

            try:
                ctx.turn["venue"] = await venue.decide(self.app)
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 查事实出错不挡这一轮
                log.exception("执行环境事实查询失败（session=%s）", sid)
        return exits

    def _settle_turn(self, t: SimpleNamespace) -> None:
        """回合收尾（会话已交还）：停止来源、关半截输出、写出错说明、推 turn_done。不起下一轮：接着做由 run_turn 交给 _continue_session。"""
        sid, origin, visible, state = t.sid, t.origin, t.visible, t.state
        stop_how = self._stopping.pop(sid, None)
        if state["status"] != "cancelled":
            stop_how = None
        elif stop_how is None:
            # 停止来源以账本为准（turns.stop_how：cancel 在按下那一刻就写了，进程随后被杀也留得住）：
            # 内存里的 _stopping 只是本进程的写穿缓存，账本才是唯一权威（块1，C1-11）。
            stop_how = self.turns.stop_how_of(t.ctx.turn_id)
        stopped_with = self._stopped_with.pop(sid, [])
        user_stopped = stop_how in STOP_HOWS and stop_how != "handoff"  # 有来源的停止（handoff 写权转走不算：待批的卡、输入都不动）
        restarting = state["status"] == "cancelled" and not user_stopped and shutdown.stopping()  # Familiar 正常关停取消的（发版、升级、重启）：不是他停的，不写停止汇报、不发 turn_done、不取队，下次启动接着做（R3-17）
        t.continues = not restarting
        storage = None
        crashed: Exception | None = None  # 收尾里的非存储错误：先把「这一轮结束了」告诉端上、收掉任务条、接着排队的话，再往外抛（以前抛了就不发 turn_done，端上一直等）
        try:
            storage = self._close_out(t, stop_how, stopped_with, user_stopped)
        # sqlite3.OperationalError 必须在里面：storage_failure 只认它（OSError 只认 errno），收窄时漏了它，
        # 只读 / 磁盘满就从收尾直接冒出去，turn_done 发不出去（F2，G-C7-08）
        except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:  # 原 best-effort 捕获，收窄后保持静默
            crashed = e
            log.exception("回合收尾出错（session=%s），仍按结束处理", sid)
            if state["status"] not in ("cancelled", "interrupted"):
                state["status"] = "error"
            state["error"] = state["error"] or self.app.redactor.mask_text(f"{type(e).__name__}: {e}", i18n.effective(self.app))
        finally:  # 这一轮没来得及并入的待并入行也要退回排队，不能带着「待并入」标记停在那里（M39）
            try:
                self.queue.release_steers(sid, t.ctx.turn_id or None)
            except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
                log.exception("queue.release_steers")
            try:
                self.app.reactions.release_turn(t.ctx.turn_id or "")
            except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
                log.exception("reactions.release_turn")
            try:
                rx.settle_ack(self.app, t.ctx)  # _close_out 里 no_silent_turn 之前已走过一次（它要先看撤回之后有没有表情），走过的这里是空操作
            except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 撤回失败不影响收尾
                log.exception("settle_ack")
        if storage is not None and not restarting:
            if state["status"] != "cancelled":
                state["status"] = "error"
            state["error"] = state["error"] or f"{type(storage).__name__}: {storage}"
            state["error_kind"] = "storage"
            state["error_message"] = i18n.t(f"turn.storage_{storage_failure(storage)}", i18n.effective(self.app))
        done_ev = {"session_id": sid, "status": state["status"], "error": state["error"], "origin": origin}
        if origin == "chat" and state["status"] == "done" and state.get("user_mid") and source_ok(t.ctx):
            done_ev["user_message_id"] = state["user_mid"]  # 只标明用户本人开口的这一轮，隐藏输入、同步通知都不带
        if state.get("end_reason"):
            done_ev["end_reason"] = state["end_reason"]  # 这一轮为什么结束（dispatched = 已经把事派给手机 / 子 agent，结果不等这一轮）
        if state.get("dispatch_held"):
            done_ev["dispatch_held"] = list(state["dispatch_held"])  # 派出去之后没执行的记忆 / 目标 / 提醒类调用（返回说明，不报错）
        self._keep_turn_end(t, done_ev)  # 同一份事实写进这轮消息的 meta：chat.history 与评测侧刷新后也读得到
        try:
            self.guards.check_grounding(sid, state, t.ctx)  # CORE-ARCH-4：声称完成却没有对应的工具记录 → 只记结构化告警（不改回复、不拦执行）
        except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
            log.exception("grounding")
        if state["status"] == "cancelled" and stop_how in STOP_HOWS:
            done_ev["how"] = stop_how  # 谁停的：只在被停止时带
        if state.get("error_message"):
            done_ev.update(error_kind=state["error_kind"], error_message=state["error_message"])
            if state.get("paid_ask"):
                done_ev["paid_ask"] = state["paid_ask"]
            if state.get("user_mid") and visible:
                self._keep_turn_error(state["user_mid"], state)
        if restarting:
            state["status"] = "interrupted"
            state["_turn_done_skipped_restart"] = True
            self.emit_status(sid)
        else:
            self._announce_end(t, done_ev)
        if crashed is not None:
            raise crashed

    def _close_out(self, t: SimpleNamespace, stop_how: str | None, stopped_with: list, user_stopped: bool) -> Exception | None:
        """收尾里要写库的那一摊（半截输出、投递回合的补发、停止汇报、哨兵 / 兜底表情）；写不进去（G-C7-08）返回那个错，其他错照样抛。"""
        sid, origin, buffered, lay, ctx, state, vet = t.sid, t.origin, t.buffered, t.lay, t.ctx, t.state, t.vet
        storage = None  # 收尾时库 / 磁盘写不进去（G-C7-08）：剩下的收尾跳过，回合结束照推、说明原因
        try:
            expired = self._expire_turn_approvals(ctx.turn_id, ctx.turn.get("actions")) if user_stopped else []
            if self.streams.writer_displaced(sid):
                ctx.turn.pop("published", None)
            elif not user_stopped:  # 他按了停止：这一轮的卡随停止一起作废，不往回复上挂（下面 end_turn 收口）
                self._adopt_pending_cards(t)
            if state["status"] in ("cancelled", "error") and buffered:  # 投递回合被打断：半截输出和隐藏输入都移出上下文，不登记产物
                cur_mid = (state.get("_cur") or {}).get("mid")
                self._close_partial(sid, state)
                self.app.session_store.message_patch_many(state["all_ids"] + [cur_mid], compacted=1)
            elif state["status"] in ("cancelled", "error"):
                outcome, host = self._close_partial(sid, state)
                if outcome == "empty":
                    host = next((mid for mid in reversed(state["message_ids"])
                                 if mid not in self.streams.owners and self.db.one(
                                     "SELECT 1 FROM messages WHERE session_id=? AND message_id=? AND role='assistant'",
                                     (sid, mid))), None)
                sub = self.app.session_store.session(sid)["kind"] == "subagent"
                if outcome != "displaced" and (host or sub):
                    try:
                        state["presentations"] += self.executor.attach_outputs(sid, host, "", ctx)
                    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:  # 原 best-effort 捕获，收窄后保持静默
                        log.warning("attach outputs after %s: %r", state["status"], e)
            if buffered:
                self.bus.unmute(sid)
                self._delivering.pop(sid, None)
                self._drop_empty(sid, state)
                if state["status"] in ("done", "max_steps") and not (state["text"].strip() and state["message_ids"]):
                    # 投递回合正常结束却没写出正文：按不发处理（同 pam.nothing_to_do），整轮移出上下文，空消息不留库
                    state["status"], state["text"] = "nothing_to_do", ""
                    state["reason"] = state.get("reason") or "没有写出正文"
                    self.app.session_store.message_patch_many(state["all_ids"], compacted=1)
                veto = vet(state) if vet and state["status"] == "done" and state["text"].strip() and state["message_ids"] else None
                if veto:  # 调用方的发前兜底不让发：同没写出正文，整轮移出上下文、端上什么都收不到
                    state["status"], state["veto"], state["text"] = "nothing_to_do", veto, ""
                    self.app.session_store.message_patch_many(state["all_ids"], compacted=1)
                if state["status"] == "done" and state["text"].strip() and state["message_ids"]:
                    for smid, stext in (state.get("segments") or [(state["message_ids"][-1], state["text"])]):
                        if stext.strip():
                            self._replay(sid, smid, stext, origin)
            if (state["status"] in ("cancelled", "error") and not self.streams.writer_displaced(sid)
                    and self.app.session_store.session(sid)["kind"] == "subagent"):
                self.partial_published.setdefault(sid, []).extend(t for t in ctx.turn.get("published") or [] if t not in self.partial_published.get(sid, []))  # 超时被取消的子 agent：已挂的卡由 subagents._run 带回父会话
            if user_stopped:
                try:
                    if stop_how == "user":  # 只有用户自己停才写停止汇报；立即发送 / 打断 / 清空对话等收场的不写
                        self._stop_report(sid, ctx, state, origin, buffered, lay, expired, stopped_with)
                except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 汇报写不出不影响收尾
                    log.exception("stop_report")
                try:
                    self._mark_stopped(sid, ctx, buffered, lay, stopped_with)
                    self.app.session_store.mark_stopped(state.get("steered") or [])  # 并进这一轮的话一起算被停止
                except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 标记写不上不影响收尾
                    log.exception("mark_stopped")
            # 审批卡绑这一轮：收尾不论 done / cancelled / error，都把属于本 turn 的非 detached 待批卡收口（块1，C1-08）。
            # 休眠交接（写权转走）除外：sentinel 按账本里的 turns.stop_how=handoff 判，卡留给接手的那边接着等。
            self.app.sentinel.end_turn(ctx.turn_id)
            st = loopguard.stuck(ctx)
            if st and st.get("failing") and lay in ("user_chat", "side_chat"):  # 卡住没解决就结束了：下一轮说到它时要讲真实状态（N15，stuck_carryover）
                self.db.kv_set(f"stuck:{sid}", json.dumps({k: st[k] for k in ("name", "err", "cmd", "n")}, ensure_ascii=False))
            try:
                rx.settle_ack(self.app, ctx)
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 撤回失败不影响收尾
                log.exception("settle_ack")
            try:
                self.guards.no_silent_turn(sid, state, ctx)
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 兜底表情点不上不影响收尾
                log.exception("no_silent_turn")
        except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:  # 存储故障下面按「收尾写不进去」降级（F2）
            if storage_failure(e) is None:
                self.emit_status(sid)  # 收尾里别的错误照样往外抛，但回合已经结束：先把「空闲」告诉端上，别让它挂在「努力工作中」
                raise
            storage = e
            log.error("回合收尾写不进去（session=%s）：%r", sid, e)
            if buffered:
                self.bus.unmute(sid)
                self._delivering.pop(sid, None)
        return storage

    def _keep_turn_end(self, t: SimpleNamespace, ev: dict) -> None:
        """这一轮怎么结束的（end_reason / dispatch_held）记在这轮的用户消息和最后一条助手消息上：
        turn_done 是那一刻的事件，chat.history（刷新后）和评测侧要按记录读同一份事实。
        键名固定：平铺 end_reason（字符串）与 dispatch_held（被拦下的调用名，和 turn_done 回执同一份），
        另带 turn_end 子对象 {end_reason, dispatch_held: bool（有没有拦下过）, held_calls}。写不进去不影响收尾。"""
        reason, held = str(ev.get("end_reason") or ""), list(ev.get("dispatch_held") or ())
        if not reason and not held:
            return
        patch = {"turn_end": {"end_reason": reason, "dispatch_held": bool(held), "held_calls": held}}
        if reason:
            patch["end_reason"] = reason
        if held:
            patch["dispatch_held"] = held
        mids = [t.state.get("user_mid"), *((t.state.get("message_ids") or [])[-1:])]
        for mid in dict.fromkeys(m for m in mids if m):
            try:
                self.app.session_store.message_meta_merge(mid, dict(patch))
            except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 记不下只影响刷新后的读取（存储故障也不挡 turn_done）
                log.exception("keep_turn_end")

    def _ingest_turn(self, sid: str, ctx: ToolContext | None = None) -> None:  # default-ok: None = 没有工具上下文（纯对话回合），使用点显式判 is not None
        """回合收尾后把「这一轮结束了」交给采集管线（Group R-03）：主循环自己不写账本、不归档、不扫敏感词。
        不 await：记一条版本可能扫文件、等摘要超时（最长 20 s），绝不能挡住 turn_done 之后的通知与下一轮。
        任务交给 app.ingestion（IngestingPipeline）登记：关停时 App.shutdown → drain 等在途的落盘，
        这里不再自留引用（原 _ingest_tasks 那套已删，防 GC 与关停等待都归 ingestion 管）。
        管线内部永不抛（IngestionPipeline.on_turn_completed 自己兜住），这里再兜一层：排不上就这一轮不记。
        项目回合一律走 project.chat.submit_project_writes（唯一提交入口：成员、模型、两道闸门与清空都在那里）。"""
        if ctx is not None and ctx.turn.get("project_id"):
            # 局部 import：项目旁聊只存在于带 Group 的构建（conf/group_variant.py），无 Group 版里 ctx.turn 不会有
            # project_id（bind_if_project 不绑），这条分支走不到，也就不必在 import 期把 pam.project.* 拉进来。
            from ..project.chat import submit_project_writes

            submit_project_writes(self.app, ctx, sid)  # 只提交执行成功的文件：只读对话、被拒的写入、旧回合的文件都不生成新版本
            return
        pipe = self.app.ingestion
        if pipe is None or not self.app.modules.enabled("iteration"):
            return
        root = None
        try:
            root = (self.app.session_store.session(sid).get("context") or {}).get("project_root")
        except (KeyError, TypeError, ValueError, sqlite3.OperationalError, AttributeError):
            root = None  # 会话没有项目根（也不该有）：按「不属于任何项目」收尾，管线自己决定记不记
        if pipe.submit(sid, root) is None:  # 没有运行中的事件循环：这一轮不记，回复与通知照常
            log.warning("回合收尾采集没排上（session=%s）", sid)

    def _announce_end(self, t: SimpleNamespace, done_ev: dict) -> None:
        """回合正常收尾后：卡上状态、任务理解条、turn_done、站外通知。只广播：不交还会话、不起下一轮（接着做见 _continue_session）。"""
        sid, origin, hidden_input, lay, ctx, state, exits = t.sid, t.origin, t.hidden_input, t.lay, t.ctx, t.state, t.exits
        try:
            if (pc := ctx.turn.get("proactive")) and exits is not None:  # 被关停打断的不算办完：卡留在「在做」，重启后续跑那一轮接着办
                try:
                    exits.turn_ended(pc["item_id"], state["status"], ctx.turn_id, state["text"], attempt_id=pc.get("attempt_id"))
                except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 原 best-effort 捕获，收窄后保持静默
                    log.exception("proactive card turn end")
            try:
                self.app.briefs.turn_ended(sid, ctx.turn.get("input_id"), state["status"])
            except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:  # 存储故障不挡 turn_done（F2）
                if storage_failure(e) is None:
                    raise
                log.error("任务理解条收不起来（session=%s）：%r", sid, e)
        finally:
            self._emit_turn_done_once(t, done_ev)
        self._ingest_turn(sid, ctx)  # 记一条版本（Group 采集管线）：fire-and-forget，不挡下面这些通知
        self.bus.emit(SESSIONS_UPDATED, {"session_id": sid, "change": "turn_done"})
        try:
            if origin == "chat" and not hidden_input and lay in ("user_chat", "side_chat") and state["status"] == "done" \
                    and state["text"].strip() and state["message_ids"]:
                # 用户开口的那轮回复完了（PU-42 / bugs-0.3.9.1 N5）：发 bot_message{source:reply}，端上自己判断在不在看这个会话，不在才弹通知。
                # 只有「做完告诉我」的才推站外：他这句要的、这一轮没派东西当场答完的推这条；这一轮里交回了记过的事也推
                if ctx.turn.get("tell_me") and not ctx.turn.get("tell_taken"):
                    tell = push_rules.tell_kw(f"turn:{ctx.turn['tell_me']}")
                else:
                    tell = self._tell_kw(list(state.get("handed") or []) + self._ended_here(ctx.turn.get("tell_refs") or []), state["text"])
                self.app.session_store.emit_bot_message(sid, state["message_ids"][-1], self.app.persona.identity()["name"], state["text"], source="reply", origin="chat", **tell)
            elif origin == "chat" and ctx.turn.get("tell_me") and not ctx.turn.get("tell_taken") and state["status"] == "error":
                try:
                    self._tell_turn_failed(sid, state)
                except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 补的这句发不出去不影响收尾
                    log.exception("tell_turn_failed")
        finally:
            self.emit_status(sid)  # 上面通知这一步出错也要把「空闲」发出去（否则端上顶栏一直「努力工作中」）
        try:
            self.app.hybrid.turn_finished(sid, state["status"])
        except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:  # 存储故障不挡收尾（F2）
            if storage_failure(e) is None:
                raise
            log.error("回合结束状态写不进去（session=%s）：%r", sid, e)

    def _emit_turn_done_once(self, t: SimpleNamespace, done_ev: dict) -> None:
        state = t.state
        if state.get("_turn_done_sent"):
            return
        state["_turn_done_sent"] = True
        self.bus.emit(DELTA_TURN_DONE, done_ev)

    def _emit_fallback_turn_done(self, sid: str, origin: str, status: str, error: BaseException | None = None) -> None:
        """任何未捕获异常（含 sqlite3.OperationalError）都不能让前端永远卡在「正在思考…」：
        在 finally 兜底发一条 turn_done（精确错误说明在能拿到 turn/state 的正常路径里已经写好了）。"""
        try:
            st = self.status_of(sid)
            _ = st
        except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
            pass
        payload = {"session_id": sid, "status": status, "error": None, "origin": origin}
        if error is not None:
            detail = self.app.redactor.mask_text(f"{type(error).__name__}: {error}", i18n.effective(self.app))
            payload["error"] = detail
            kind = storage_failure(error)
            if kind is not None:
                payload["error_kind"] = "storage"
                payload["error_message"] = i18n.t(f"turn.storage_{kind}", i18n.effective(self.app))
            else:
                payload["error_kind"] = "unknown"
        try:
            self.bus.emit(DELTA_TURN_DONE, payload)
            self.emit_status(sid)
        except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
            log.exception("fallback turn_done emit failed (session=%s)", sid)

    def _stop_report(self, sid: str, ctx: ToolContext, state: dict, origin: str, buffered: bool, lay: str, expired: list[dict],
                     stopped_with: list[dict] | None = None) -> None:
        """用户停下这一轮（MVP E13）：可见聊天里另写一条如实汇报（已发出的、在途的、没执行的），不经模型。只有 how=user 的停止才写。
        expired = _expire_turn_approvals 刚收掉的待批卡，汇报写“审批卡已作废，没有执行”；
        stopped_with = 一起停掉的手机 / 浏览器任务，逐件写「已停」；还在做的（定时 / 主动发起的）另写没跟着停。"""
        if buffered or lay not in ("user_chat", "side_chat"):
            return
        lang = i18n.effective(self.app)
        cards = phone_use.stop_card_lines(self.app, sid, ctx.turn.get("t0") or 0) + \
            stop_report.stopped_lines([(r["kind"], r["title"]) for r in stopped_with or []], lang) + \
            stop_report.going_lines(delegated.kind_titles(self.app, sid), lang)
        text = stop_report.build(self.app, sid, ctx, expired, lang, calls=state.get("tool_calls") or [], todo=self.recovery.open_todo(sid), read_only=lambda n: self.app.tools.trait(n, "read_only"),
                                 cards=cards)
        text = stop_report.with_going(text, delegated.count(self.app, sid), lang)  # 手机 / 浏览器任务已一起停；其余派出去的还有几件在做
        if not text:
            return
        st = loopguard.stuck(ctx)
        if st and st.get("failing"):  # 停下时正卡在同一个报错上（N2 / N15）：写明没解决，下一轮别说成好了
            text += ("\n" + (f"卡在：{st['name']} 同一个报错出现了 {st['n']} 次（{st['err']}），没解决，要做的东西还没做出来。"
                              if i18n.effective(self.app) == "zh" else
                              f"Stuck: {st['name']} hit the same error {st['n']} times ({st['err']}); it isn't solved and the thing isn't built yet."))
        mid = self.app.session_store.add_message(sid, "assistant", text, meta={"stop_report": True})
        self._replay(sid, mid, text, origin)
        state["message_ids"].append(mid)
        state["stop_report"] = text

    def _mark_stopped(self, sid: str, ctx: ToolContext, buffered: bool, lay: str, stopped_with: list[dict] | None = None) -> None:
        """用户停下的这一轮就是不要了（bugs-0.3.8 A2）：之后任何回合都不该自己把它接着做完。三处：
        这条输入记 meta.stopped（承诺扫描按它跳过整轮，recent_transcript skip_stopped）；会话里留一条隐藏的运行时说明，
        后面的回合（下一句、主动投递、定时任务）读到的不再是一条没人回的请求；清单里没做完的项记成已提醒过，不起隐藏续跑。"""
        uid = ctx.turn.get("input_id")
        if buffered or lay not in ("user_chat", "side_chat") or not uid or ctx.turn.get("hidden_input"):
            return
        row = self.db.one("SELECT meta FROM messages WHERE message_id=?", (uid,))
        if not row:
            return
        self.app.session_store.message_meta_merge(uid, {"stopped": True})
        self.app.session_store.add_message(sid, "user", stop_report.note(i18n.effective(self.app), phone_use.stop_card_lines(self.app, sid, ctx.turn.get("t0") or 0),
                                                       delegated.kind_titles(self.app, sid), [(r["kind"], r["title"]) for r in stopped_with or []]),
                         meta={"hidden": True, "runtime": "stopped"})
        items = self.recovery.open_todo(sid)
        if items:
            self.db.kv_set(f"todo_nudged:{sid}", self.recovery.todo_sig(items))

    def _replay(self, sid: str, mid: str, text: str, origin: str) -> None:
        """buffered 回合确定要发：对已入库的消息补发一次 start / 卡片 / 带全文的 done（没开过流，正文随终态给出）。"""
        self.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": mid, "role": "assistant", "origin": origin})
        for p in self.app.presentations.for_message(mid):
            self.bus.emit(DELTA_PRESENTATION, {"session_id": sid, "host_message_id": mid, "presentation_id": p["presentation_id"], "kind": p["kind"],
                                               "data": p["data"], "state": p["state"], "inline": p["kind"] == "option", "update": False})
        self.message_done({"session_id": sid, "message_id": mid, "status": "complete", "summary": text[:120], "notify_body": reply_notify_body(text), "text": text})

    def _adopt_pending_cards(self, t: SimpleNamespace) -> None:
        """这一轮还在等他确认的审批卡：收尾时挂到这一轮的回复上（出卡契约，见 turn/approval_reply.py）。
        以前卡只躺在 approvals 里，这一步全花在等卡上时这一轮就只剩一条空回复，卡也在 sentinel.end_turn 里被当
        「没人等」作废：用户看不到、也点不到。这里把句子补进正文、把卡绑到这条消息上（detached 让它活过这一轮，
        他点批准后 Tasks.resume_approved 照原调用接着做）。只认他当面的回合：投递 / 子 agent 的卡归各自的通道。"""
        sid, ctx, state, origin = t.sid, t.ctx, t.state, t.origin
        if t.buffered or ctx.audience not in ("chat", "side") or ctx.turn.get("hidden_input") or ctx.turn.get("terminal"):
            return
        if state["status"] not in ("done", "max_steps"):
            return
        rows = approval_reply.pending(self.app, session_id=sid, turn_id=ctx.turn_id)
        if not rows:
            return
        text = state["text"] if (state["text"].strip() and state["message_ids"]) else ""
        if text and approval_reply.said(text):  # 模型自己已经说了「等你确认」：只挂卡，不再补一句
            approval_reply.adopt(self.app, session_id=sid, turn_id=ctx.turn_id, message_id=state["message_ids"][-1])
            return
        merged = (text.rstrip() + "\n" + approval_reply.line(rows)).strip() if text else approval_reply.line(rows)
        if state["message_ids"]:
            # 正文已经流出去、终态也发过了：按「改后全文」再发一次终态，端上替换这一条，不多一个气泡
            mid = state["message_ids"][-1]
            self.app.session_store.message_patch(mid, content=merged)
            state["segments"] = [(m, merged if m == mid else s) for m, s in (state.get("segments") or [])]
            self.message_done({"session_id": sid, "message_id": mid, "status": "complete", "summary": merged[:120],
                               "notify_body": reply_notify_body(merged), "text": merged})
        else:  # 这轮一个字都没写：补一条运行时说明，回复就不是空的，卡也有宿主消息
            mid = self.app.session_store.add_message(sid, "assistant", merged, meta={"origin": origin, "runtime": "approval_card"})
            state["message_ids"].append(mid)
            state["all_ids"].append(mid)
            state["segments"] = [*(state.get("segments") or []), (mid, merged)]
            self._replay(sid, mid, merged, origin)
        state["text"] = merged
        approval_reply.adopt(self.app, session_id=sid, turn_id=ctx.turn_id, message_id=mid)

    def delivering(self, sid: str) -> bool:
        """会话正在跑主动投递回合（用户开口时可以打断它，R-D8）。"""
        return bool(self._delivering.get(sid)) and self.busy(sid)

    async def preempt_delivery(self, sid: str, timeout_s: float | None = None) -> bool:
        """用户开口：取消正在跑的投递回合并等它收尾，再让用户的回合开跑。不是投递回合返回 False。
        等到它真正结束为止：取消后还在收尾（线程里的工具要跑完）也等，不拿「正在回复」回他；上限是工具超时再加一点。"""
        if not self.delivering(sid):
            return False
        self.turns.task(sid).cancel()
        limit = float(self.cfg.tool_timeout_s) + 10 if timeout_s is None else timeout_s
        t0 = now()
        while self.busy(sid) and now() - t0 < limit:
            await asyncio.sleep(0.02)
        return not self.busy(sid)

    def _close_partial(self, sid: str, state: dict) -> tuple[str, str | None]:
        """失权不能认领卡。持权时区分空步和实际保存的最后一段。"""
        cur = state.pop("_cur", None)
        if self.streams.writer_displaced(sid):
            return "displaced", None
        if not cur:
            return "empty", None
        if cur.get("co"):
            cur["co"].flush()
        reasoning = cur["think"].meta() if cur.get("think") else []
        parts = cur.get("parts") or []
        host = None
        for i, (mid, text) in enumerate([*parts, (cur["mid"], cur.get("shown", ""))]):
            partial = text.strip()
            meta = {"partial": True, "status": state["status"]}
            if parts:
                meta["segment"] = i
            if i == 0 and reasoning:
                meta["reasoning"] = reasoning

            def save(c, mid=mid, partial=partial, meta=meta):
                nonlocal host
                if partial or meta.get("reasoning"):
                    host = self.app.session_store.add_message(sid, "assistant", partial, meta=meta, message_id=mid, c=c)

            disposition = self.streams.partial_disposition(sid, mid)
            if disposition == "discard":
                return "displaced", None
            if disposition == "stream":
                result = self.streams.finish_message_sync(sid, mid, save, state["status"], extra={"summary": partial[:120]})
                if result.get("muted"):
                    return "displaced", None
            else:
                if partial or i == len(parts):
                    save(None)
                if i == len(parts):
                    self.message_done({"session_id": sid, "message_id": mid, "status": state["status"], "summary": partial[:120]})
        return ("saved", host) if host else ("empty", None)

    async def flush_live(self, sid: str) -> None:
        """先提交这一拍合并器里的字，历史页的正文、思考和 seq 才处在同一边界。"""
        while self.turns.visible(sid):
            cur = (self.turns.input_of(sid) or (None, {}))[1].get("_cur")
            if not cur or not (events := cur.get("events")):
                return
            cur["co"].flush()
            think = cur["think"]
            if think.cur:
                think.cur["co"].flush()
            if not events.writer or events.writer.done():
                if events.writer:
                    events.writer.result()
                return
            await events.drain()

    def live_segments(self, sid: str) -> list[dict]:
        """正在写的这一步已推给端、还没入库的气泡（chat-messages：回复中途刷新不丢开头）。
        先 flush 合并器，返回 [{message_id, text, streaming, segment?}]；投递 / 后台回合（不点亮工作状态）返回空。
        文字只取真推给端的部分（cur["sent"]）：还在合并器里、之后会作为 seq 更大的 text_append 推出的尾巴不能先进快照。"""
        cur = (self.turns.input_of(sid) or (None, {}))[1].get("_cur")
        if not cur or not self.turns.visible(sid):
            return []
        if cur.get("co"):
            cur["co"].flush()
        parts = list(cur.get("parts") or [])
        sp = cur.get("sent_parts") or {}
        segs = [(m, sp.get(m, t), False) for m, t in parts] + [(cur["mid"], cur.get("sent", cur.get("shown", "")), True)]
        lang = i18n.effective(self.app)
        segs = [(m, self.app.redactor.redact(t, lang), live) for m, t, live in segs]  # 和流式推出去的一样遮过（SecretCoalescer）
        # 正写着的这段不去尾部空白：后面的 text_append 直接接在它后面
        return [{"message_id": m, "text": t if live else t.strip(), "streaming": live, **({"segment": i} if i else {})}
                for i, (m, t, live) in enumerate(segs) if t.strip()]

    def live_reasoning(self, sid: str) -> dict | None:
        """正在跑的这一步已推给端、还没入库的思考：{message_id, step, reasoning: [块]}；没有就 None。
        块和 chat.history 里的 reasoning 一样，正在想的那块 ended_at 为空。"""
        cur = (self.turns.input_of(sid) or (None, {}))[1].get("_cur")
        if not cur or not self.turns.visible(sid) or not cur.get("think"):
            return None
        blocks = cur["think"].live()
        return {"message_id": cur["mid"], "step": cur["think"].step, "reasoning": blocks} if blocks else None

    def _deliver_handoffs(self, sid: str, uid: str, state: dict) -> int:
        """把已结束、还没交回的子 agent 结果作为隐藏消息放进本会话（逆向 C3：developer handoff，不轮询）。"""
        n = 0
        entries = handoff.pending(self.app, sid)  # 子 agent / 转后台的 pam.exec（H1 yield_ms）/ 手机任务（排队后开始的、要你选、做完了…）的最新结果
        state.setdefault("handed", []).extend(self._handed_refs(entries))  # 这一轮读到的交回：回合末随回复推「做完告诉我」
        for e in entries:
            # 交回晚于入站水位，只属于接收它的这轮输入。
            mid = self.app.session_store.add_message(sid, "user", self.recovery._aged(e.text, e.finished_at),
                                                     reply_to=uid, meta={"hidden": True, "handoff": e.id})
            state["all_ids"].append(mid)
            e.source.mark(e.id)
            n += 1
        return n

    async def _loop(self, sid: str, text: str, ctx: ToolContext, role: str, extra_system: str, state: dict, opts: dict) -> None:
        tok = CURRENT_SESSION.set(sid)
        ltok = ledger.enter(origin=ctx.origin, session_id=sid)  # 这一轮的模型调用在 usage 表里记的发起类型（ledger.py）
        share_scope(ctx.origin, lambda info: self._wait_note(sid, info))  # 这一轮能不能用朋友的共享算力、排队时往哪个会话报（只在这一轮的 task 里生效）
        auto_tok = AUTO_EXPANDED.set(bool(
            AUTO_EXPANDED.get() or ctx.turn.get("auto_expanded")
            or ctx.origin in ("subagent", "workflow", "workflow_done") or ctx.audience == "subagent"
        ))
        model_gate.enter_turn(ctx.origin, background=ctx.turn.get("background") or False, buffered=bool(self._delivering.get(sid)),
                             tier=ctx.turn.get("tier"))  # 这一轮的模型调用排第几档
        r: SimpleNamespace | None = None
        try:
            if ctx.turn.get("proactive_item") and not ctx.turn.get("proactive"):
                # 认领已经失效或被消费。按钮附带的说明不能再当成一条新的用户指令。
                state["status"] = "cancelled"
                return
            try:
                r = await self._begin_loop(sid, text, ctx, role, extra_system, state, opts)
            except InputGone as e:  # 这条输入在开轮途中被删了：没有任何话可答，按已作废收尾（不复活、不报错）
                log.info("回合的输入已被删除，这一轮作废（session=%s message=%s）", sid, e.message_id)
                state["status"] = "cancelled"
                state["deleted_input"] = True
                return
            loop = loop_contract.LoopContext(loop_contract.SESSION_OWNER, sid, r.max_steps)
            session = SessionLoop(self, r)
            from ..chat import first_screen

            direct_action = first_screen.direct_action_of_turn(ctx.turn)
            if direct_action is not None:
                # 首屏入口与旧主动卡直接动作都交给 provider 执行器，不让主模型决定是否执行。
                await self.app.drain.hold(sid)
                state["steps"] = 1
                await session.run_direct_action(loop, direct_action)
                return
            if await loop_contract.run_loop(session, loop) is loop_contract.LoopSignal.SKIP:
                self._reached_max_steps(r)
        except asyncio.CancelledError:
            # SessionLoop.accept 会等 landing 完成后再传播取消，此时尚未进入 _finish_reply。
            landed = getattr(r, "pending_landing", None)
            if landed and not self.streams.writer_displaced(sid):
                await asyncio.shield(self._finish_staged_reply(
                    landed, landed.segs[-1][1], segs=landed.segs, state=state))
            raise
        finally:
            CURRENT_SESSION.reset(tok)
            ledger.CTX.reset(ltok)
            AUTO_EXPANDED.reset(auto_tok)

    async def _begin_loop(self, sid: str, text: str, ctx: ToolContext, role: str, extra_system: str, state: dict, opts: dict) -> SimpleNamespace:
        """回合循环开始前：（超硬上限才）压缩、输入入库、拼系统提示、定 Bot 白名单和模型、步数预算；返回各步共用的那一摊（r）。"""
        self.bus.bind_loop()  # 下面拼提示 / 取工具要交给工作线程，线程里发的事件交回这个循环
        bot = self.app.bots.bot_of_session(sid)  # 多 Bot：工具白名单（旧命名空间换成新组；空 = 同主 Bot）与模型
        try:
            k0 = kind_cfg(self.app, opts["llm_kind"])
            kind_model = (k0.chat_kwargs().get("model") if k0 is not None and callable(getattr(k0, "chat_kwargs", None)) else "") or ""
        except (AttributeError, TypeError, ValueError, KeyError):
            kind_model = ""
        # 先定下本轮实际路由模型，再用这个模型的 ContextBudget 做 before_turn 压缩与固定开销测量（不再拿默认模型压完再换模型跑）。
        selected_model = opts.get("model") or (bot["model"] if bot and bot["model"] else "") or kind_model or self.cfg.model_for(role)
        ctx.turn["_loop_model"] = selected_model
        before = self.compaction.before_turn
        try:
            bparams = inspect.signature(before).parameters
            accepts_model = "model" in bparams or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in bparams.values())
        except (TypeError, ValueError):
            accepts_model = False
        if accepts_model:
            await before(sid, model=selected_model)
        else:
            await before(sid)
        state["ack"] = []  # 「只说这一次」的说明（表情回流、刚压缩过、被打断续跑、上一轮卡住）：第一次模型回复成功后才算说过（_confirm_notes）
        uid = self._save_input(sid, text, ctx, state, opts)
        self.turns.bind_input(sid, getattr(ctx, "turn_id", None), uid)
        intake_seq = ctx.turn.get("intake_seq")
        start_seq = ctx.turn.get("_turn_start_seq")
        if isinstance(intake_seq, int) and isinstance(start_seq, int) and start_seq > intake_seq:
            # 真正在排队列表里等过的请求（hybrid_inputs.run.queued=true）开轮前已挪到队尾：入站边界推进到
            # claim 水位，让排在前一轮之后的请求仍能看到前面的已完成回合；真正并发的兄弟没有排队标记，仍严格按入站边界隔离。
            try:
                qrow = self.db.one("SELECT run FROM hybrid_inputs WHERE message_id=?", (uid,))
                qrun = json.loads((qrow or {}).get("run") or "{}")
            except (sqlite3.DatabaseError, OSError, ValueError, TypeError, KeyError, AttributeError):
                qrun = {}
            if isinstance(qrun, dict) and qrun.get("queued"):
                ctx.turn["intake_seq"] = start_seq
        self.app.briefs.turn_started(sid, uid)  # 卡上改过理解后重来的这一轮：理解条跟着亮起来
        q = text or " ".join(a["name"] for a in opts["meta"].get("attachments") or [])  # 只发附件时拿文件名检索记忆
        bmode = self._break_mode(sid, ctx)
        fold_tc = self._fold_turn_context_for(selected_model)
        self.prompt.clear_last_assembly(sid)
        if ctx.origin == "participant":
            system, turn_ctx = await write_off_loop(
                self.prompt.build_prompt,
                sid, q, None, layout="participant_chat", origin=ctx.origin, turn_ref=uid, fold_turn_context=fold_tc,
                model=selected_model,
            )
        elif first_screen.direct_action_of_turn(ctx.turn) is not None:
            system, turn_ctx = "", ""  # 直接动作入口和直接动作确认卡都不拼主模型提示词。
        elif ctx.turn.get("project_id"):
            from ..project.chat import INSTRUCTIONS
            # 共享项目不拼个人工作区的常驻文件、记忆、设备列表和其他会话任务。
            system, turn_ctx = INSTRUCTIONS, extra_system
        else:
            system, turn_ctx = await write_off_loop(
                self.prompt.build_prompt, sid, q, ctx.goal_id, extra_system, layout=opts["layout"], origin=ctx.origin,
                venue_facts=ctx.turn.get("venue"), pending=state["ack"],
                turn_ref=uid, fold_turn_context=fold_tc, model=selected_model)
        ctx.allow = self._turn_allow(ctx, bot, opts)
        bot_model = {"model": bot["model"]} if bot and bot["model"] else {}
        tools0 = [] if ctx.origin == "participant" else self._fit_tools_budget(
            await write_off_loop(self.executor.tools_for, ctx), model=selected_model)
        if system:
            self._note_fixed(sid, system, tools0, model=selected_model)
        ctx.turn["_loop_system"] = system if system else None
        ctx.turn["_loop_tools"] = tools0 if system else None
        asm_mid, assembly = self.prompt.get_last_assembly(sid)
        manifest = None
        manifest_sha = None
        context_turn_id = getattr(ctx, "turn_id", None)
        context_layout = (assembly.manifest.get("layout") if assembly is not None else opts["layout"])
        context_lang = (assembly.manifest.get("lang") if assembly is not None else i18n.effective(self.app))
        if assembly is not None:
            refreshed = assembly.refresh(tools=tools0, system_text=system, turn_text=turn_ctx)
            manifest = dict(refreshed.manifest)
            if refreshed.manifest != assembly.manifest or refreshed.system_text != assembly.system_text \
                    or refreshed.turn_text != assembly.turn_text:
                assembly = refreshed
                self.prompt.set_last_assembly(sid, asm_mid, assembly)
            manifest_sha = self._emit_context_assembled(
                sid, uid, context_turn_id, 0, context_layout, ctx.origin, context_lang, manifest,
            )
        rp = rx.pol()
        quotes_left = int(rp.get("quote.assistant_max_per_turn", 1))
        inherit = rp.get("quote.inherit_user_target", False) and not rx.is_card(opts.get("reply_target")) and opts.get("reply_target")  # 引用卡片不继承（短标签只给消息）
        max_steps = self.cfg.max_steps if opts.get("max_steps") is None else opts["max_steps"]  # 点子执行等按自己的 policy 传更小的上限
        budget = StepBudget(max_steps, i18n.effective(self.app), loop=opts["layout"] == "goal_loop", ws=None if ctx.turn.get("project_id") else self.ws, tools=self.app.tools)
        return SimpleNamespace(sid=sid, text=text, ctx=ctx, role=role, state=state, opts=opts, uid=uid, system=system, turn_ctx=turn_ctx, bmode=bmode,
                               bot_model=bot_model, quotes_left=quotes_left, inherit=inherit, max_steps=max_steps, budget=budget,
                               fold_turn_context=fold_tc, context_manifest=manifest, context_manifest_sha=manifest_sha,
                               context_turn_id=context_turn_id, context_layout=context_layout, context_lang=context_lang,
                               context_tools=tools0, selected_model=selected_model)

    def _turn_allow(self, ctx: ToolContext, bot: dict | None, opts: dict):
        """这一轮能用哪些工具：子 agent 类型的白名单、Bot 白名单、任务类别（llm_kinds.allowed_tools）三者取交集，写进 ctx.allow。
        下发的工具表和执行时的 authorize 都只看它，云端执行也把它原样带过去（04 根因 A）。groups / tool_search 是加载工具的入口，
        Bot 和任务类别的白名单总带着它们；子 agent 类型白名单没写的照旧不给。"""
        from ..tools import narrow
        from ..tools.aliases import expand_ns

        loaders = frozenset({"groups", "tool_search"})
        if ctx.origin == "participant":
            return frozenset()
        allow = ctx.allow
        bot_tools = expand_ns(json.loads(bot["tools"] or "[]")) if bot else set()
        if bot_tools:
            allow = narrow(allow, frozenset(bot_tools) | loaders)
        kind_tools = kind_cfg(self.app, opts["llm_kind"]).allowed_tools  # 回合开始时取一次：改 llm_kinds.toml 的白名单从下一轮起生效
        if kind_tools is not None:
            allow = narrow(allow, frozenset(canonical(x) for x in kind_tools) | loaders)
        return allow

    def _save_input(self, sid: str, text: str, ctx: ToolContext, state: dict, opts: dict) -> str:
        """这一轮的输入入库（或认领已排着的那句）、通知别的设备、隐藏的说明行；返回输入消息 id。"""
        # tier：这一轮实际排的档，记在输入消息上——重启 / 交接后替这一轮接着做时照它排（resume_tier），不按接续回合的默认来源算
        meta = {"origin": ctx.origin, "tier": model_gate.priority(), **opts["meta"], **({"hidden": True} if opts["hidden"] else {})}
        existing = self.db.one("SELECT session_id,role FROM messages WHERE message_id=?", (opts.get("mid"),)) if opts.get("mid") else None
        if opts.get("mid") and existing is None:
            # 这条输入消息已经被删了（messages.delete 与排队记录同事务删掉，块2，C2-07）：这里不再按队列正文重新 INSERT 把它复活——
            # 一复活就是「删了的话又冒出来，还带着一整轮回复」。跑到这里说明删除和这一轮抢在了一起，按已作废收尾（run_input 先查一遍，正常到不了这里）。
            raise InputGone(opts["mid"])
        if existing:
            if existing["session_id"] != sid or existing["role"] != "user":
                raise ValueError("输入消息标识与会话不匹配")
            # 重跑同一输入时先交接，再摘录表情、组装上下文，避免把被撤回的草稿交给新一轮。
            if self.streams.writer_displaced(sid):
                raise asyncio.CancelledError
            for slot in self.turns.active_slots(sid):
                if slot.input_message_id == opts["mid"] and slot.run:
                    ctx.turn["t0"] = min(ctx.turn["t0"], slot.run["started_at"])
        if not opts["hidden"] and opts["layout"] in ("user_chat", "side_chat"):  # RC-NOTE-1/4：用户开口时才把这段时间点的表情写成一条隐藏说明
            note, quoted = self.app.reactions.pending_note_with_ids(sid, state["ack"])
            if note:  # reaction_of：说明里摘录了哪几条助手消息的正文，messages.delete 删其中一条时连这行一起删
                state["all_ids"].append(self.app.session_store.add_message(sid, "user", note, meta={"hidden": True, "reaction_note": True, "reaction_of": quoted}))
        if existing:
            uid = opts["mid"]
            updates = {"origin": ctx.origin, "tier": meta["tier"]}
            queued = bool(opts["meta"].get("queued_input"))
            reallocate = getattr(self.app.session_store, "reallocate_seq", None) if queued else None
            if callable(reallocate):
                # 只有排队复用的输入才把序号 / 时间挪到此刻（与补记来源 / 档位同一笔事务）；重试等非排队复用历史消息不动顺序。
                params = inspect.signature(reallocate).parameters
                accepts_c = "c" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
                with self.db.write() as c:
                    if accepts_c:
                        reallocate(uid, c=c)
                    else:
                        reallocate(uid)
                    self.app.session_store.message_meta_set([uid], updates, c=c)
            else:
                self.app.session_store.message_meta_set([uid], updates)  # 先入库排着的那句（queue_input）补记这一轮的来源和档位（resume_tier 读）
        else:
            uid = self.app.session_store.add_message(sid, "user", text, meta=meta, message_id=opts.get("mid"), reply_target=opts.get("reply_target"))
            self.streams.claim_writer(sid, uid, stream_v2.TURN_WRITER.get())
        if not opts["hidden"]:
            if not opts["meta"].get("queued_input"):
                self.app.session_store._side_visible(sid, text)
            if opts["layout"] in ("user_chat", "side_chat") and not (opts["meta"].get("queued_input") and existing):  # chat-composer CC-39：别的设备不刷新也能看到刚发的这条（发的那端按 id 去重）
                from ..ingest.uploads import public
                from ..feeds.inspiration import selection_metadata

                q = self.app.reactions.quote(opts.get("reply_target"))
                atts = opts["meta"].get("attachments") or []
                self.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": uid, "role": "user", "text": text, "origin": ctx.origin,
                                                    **({"attachments": [public(a, self.ws) for a in atts]} if atts else {}), **({"reply_to": q} if q else {}),
                                                    **selection_metadata(opts["meta"]),
                                                    **({"meta": {"comm": opts["meta"]["comm"]}} if opts["meta"].get("comm") else {})})  # 跨会话消息的来源条（session_comm）
        state["all_ids"].append(uid)
        # 工具层需要的是**输入消息**的真实 id（不是 turn_id）：年报用它固定本轮证据边界，
        # 新建与认领排队输入两条路径都在这里收敛成同一个 uid。
        ctx.turn["user_mid"] = uid
        if not opts["hidden"]:
            state["user_mid"] = uid  # 这一轮失败时说明记在这条上（_keep_turn_error）
        masked = list(opts["meta"].get("credential_masked") or []) if not opts["hidden"] and opts["layout"] in ("user_chat", "side_chat") else []
        if masked:  # 他这条里的密码 / 验证码已隐去：本轮提醒模型别复述、提醒他别在聊天里发、建议改密码（blocks/runtime/credential_masked）
            what = "、".join({"password": "密码", "code": "验证码"}.get(k, k) for k in masked)
            state["all_ids"].append(self.app.session_store.add_message(sid, "user", prompts.render("blocks/runtime/credential_masked", what=what).strip(),
                                                     meta={"hidden": True, "runtime": "credential_masked"}))

        ctx.turn["input_id"] = uid  # chat.react 省略 message_id 时点这条
        return uid

    def _direct_action_message(self, r, step: int, text: str, *, call: dict | None = None, cards: list[str] | None = None,
                               owner: str, runtime: str | None = None, attach_failed_text: str = "") -> str:
        """直接动作的成品回复：整条消息 start / 挂卡 / done，工具调用和结果按正常会话顺序入库；交付事实按 owner 合并持久化。"""
        sid, ctx, state = r.sid, r.ctx, r.state
        if self.streams.writer_displaced(sid):
            raise asyncio.CancelledError
        runtime = runtime or owner
        # 先建宿主，文件确实挂到本条回复才写入成功文案。
        mid = self.app.session_store.add_message(sid, "assistant", "" if cards else text, tool_calls=[call] if call else None, reply_to=r.uid,
                                                 meta={"origin": ctx.origin, "step": step, "runtime": runtime})
        state["message_ids"].append(mid)
        state["all_ids"].append(mid)
        self.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": mid, "role": "assistant", "origin": ctx.origin,
                                            "reply_to_message_id": r.uid, "turn_id": r.uid, "step": step})
        if not call:
            if cards:
                try:
                    expected_artifact_id = self.app.presentations.get(cards[0])["data"].get("artifact_id")
                except KeyError:
                    expected_artifact_id = None
                ctx.turn["attach_ids"] = cards
                ctx.turn["published"] = [token(pid) for pid in cards]
                try:
                    state["presentations"] += self._attach_segments(sid, [(mid, text)], ctx, state)
                    delivered = bool(expected_artifact_id) and any(p["presentation_id"] == cards[0] and p["kind"] in ("file", "html_widget")
                                    and p["data"].get("artifact_id") == expected_artifact_id and p["session_id"] == sid
                                    for p in self.app.presentations.for_message(mid))
                finally:
                    # 宿主已经确定，错误收尾不能将同批卡再次挂到别的消息上。
                    ctx.turn.pop("attach_ids", None)
                    ctx.turn.pop("published", None)
                if delivered:
                    # 卡已查库确认挂到真实消息上：这是独立于展示状态的交付事实。先持久化到输入消息，
                    # 后续 message_done / _close_out / 队列收尾任何一步抛错都不能把它抹成未交付。
                    fact = {"delivered": True, "status": "delivered", "artifact_id": expected_artifact_id,
                            "presentation_id": cards[0], "message_id": mid}
                    state.setdefault("delivery_facts", {})[owner] = dict(fact)
                    try:
                        row = self.db.one("SELECT meta FROM messages WHERE message_id=?", (r.uid,))
                        try:
                            old_meta = json.loads((row or {}).get("meta") or "{}")
                        except (TypeError, ValueError):
                            old_meta = {}
                        delivery = dict(old_meta.get("delivery") or {}) if isinstance(old_meta.get("delivery"), dict) else {}
                        delivery[owner] = fact
                        self.app.session_store.message_meta_merge(r.uid, {"delivery": delivery}, role="user")
                    except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
                        log.exception("direct delivery fact persist failed mid=%s owner=%s", mid, owner)
                if not delivered:
                    cards = []
                    text = attach_failed_text or ("文件没能附到这条消息上。" if i18n.effective(self.app) != "en" else "I couldn't attach the file.")
                self.app.session_store.message_patch(mid, content=text)
            state.update(text=text, segments=[(mid, text)], status="done" if cards else "error")
            if not cards:
                ctx.turn.pop("attach_ids", None)
                ctx.turn.pop("published", None)
                state["error"] = text
        self.message_done({"session_id": sid, "message_id": mid, "status": "tool_calls" if call else "complete",
                           "summary": text[:120], "notify_body": reply_notify_body(text), "text": text})
        return mid

    async def _request_step(self, r, step, plan, labels):
        hold = await write_off_loop(self.app.persona.stream_hold, r.sid)  # 查最近几条里的签名 emoji 要读库，不能占事件循环
        if self.streams.writer_displaced(r.sid):
            raise asyncio.CancelledError
        st = StepStream(self, r, step, labels, reply.EmotionFilter(SoulTagFilter()), hold=hold)
        res = None
        try:
            res = await self._call_model(r, plan.tools, plan.messages, plan.final_step, st)
        finally:
            st.think.end()
            self.turns.unmark_stoppable(r.sid)
            await st.close(res is not None)
            if released := self.streams.take_released_cards(r.sid, r.uid):
                r.ctx.turn["attach_ids"] = [*(r.ctx.turn.get("attach_ids") or []), *released]
        return res, st

    def _confirm_notes(self, state: dict) -> None:
        """第一次模型回复成功后，清掉这一轮带过的一次性说明的「待说」标记；清不掉只记日志，下一轮多说一遍比丢了好。"""
        for done in state.pop("ack", None) or []:
            try:
                done()
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 原 best-effort 捕获，收窄后保持静默
                log.exception("一次性说明标记没清掉")

    async def _step_gate(self, r: SimpleNamespace, step: int) -> None:
        """每步开头：排空停靠、后台让路、步数记账、交回的结果和补充指示入上下文。"""
        sid, ctx, state = r.sid, r.ctx, r.state
        if step == 0:
            await self.wait_attachments(r.uid)  # 这条消息的附件还在识别：短暂等结果，等不到说明行写「正在识别」
        await self.app.drain.hold(sid)  # 计划内重启前排空：上一步做完了就停在这里，不再调模型、不开新工具（pam.drain）
        if ctx.turn.get("background"):  # 后台的一圈：前台有回合在跑（或后台总暂停）就停在这一步之前，等它结束再接着
            if (lp := getattr(self.app, "loops", None)) is not None and lp.step_stop(sid):  # 目标的这一圈被请下来了（给更靠前的事让位子、不闲了、时间用完）：上一步已经做完，
                raise asyncio.CancelledError  # 就停在这里。按被取消收尾，loops 记成做了一部分、之后从存下的状态接着做
            with run_clock.waiting_resource():  # 给前台让路 = 等资源：报给这一轮的钟，调用方的时限自然不算这段
                await self.app.background.step_yield()
        state["steps"] = step + 1  # 这一轮用了几步（目标 loop 据此知道是不是被步数上限收住的）
        self._deliver_handoffs(sid, r.uid, state)
        self.queue.deliver_steers(sid, state, ctx)
        for extra in self.app.subagents.take_inbox(sid):  # subagent.send 补的指示：作为隐藏 user 消息，这一步就读到
            state["all_ids"].append(self.app.session_store.add_message(sid, "user", f"[补充指示]\n{extra}", meta={"hidden": True, "subagent_send": True}))
        # 这一步下发的工具（含 has_open_cards / 待批卡等涉库可用性判断和 schema 构造）提前在工作线程算好，交给同步的 _step_messages 用。
        tools = [] if ctx.origin == "participant" else self._fit_tools_budget(
            await write_off_loop(self.executor.tools_for, ctx), model=getattr(r, "selected_model", None))
        r._step_tools = (step, tools)

    @staticmethod
    def _append_step_note(msgs: list, note: str) -> None:
        """fold_turn_context 生效时把步数预算说明并进最后一条 user 消息，避免再多出一条 role=user。"""
        for i in range(len(msgs) - 1, -1, -1):
            if msgs[i].get("role") != "user":
                continue
            row = msgs[i]
            content = row.get("content")
            if isinstance(content, list):
                parts = [dict(p) if isinstance(p, dict) else p for p in content]
                for j in range(len(parts) - 1, -1, -1):
                    if isinstance(parts[j], dict) and parts[j].get("type") == "text":
                        old = str(parts[j].get("text") or "")
                        parts[j] = {**parts[j], "text": old + ("\n\n" if old else "") + note}
                        break
                else:
                    parts.append({"type": "text", "text": note})
                msgs[i] = {**row, "content": parts}
            else:
                old = content if isinstance(content, str) else ("" if content is None else str(content))
                msgs[i] = {**row, "content": old + ("\n\n" if old else "") + note}
            return
        msgs.append({"role": "user", "content": note})

    def _step_messages(self, r: SimpleNamespace, step: int) -> tuple[list, set, list, bool]:
        """这一步发给模型的东西：下发的工具、给模型看过的 [u……] 标签、消息列表、是不是最后一步。"""
        sid, ctx, state, opts, uid, system, turn_ctx, budget = r.sid, r.ctx, r.state, r.opts, r.uid, r.system, r.turn_ctx, r.budget
        max_steps = r.max_steps
        # Participant 只参与对话，即使会话属于 Owner 也不下发其工具 schema。
        cached = getattr(r, "_step_tools", None)
        if cached is not None and cached[0] == step:
            tools = cached[1]
        else:  # 直接同步调用（测试 / 旧路径）没有预取：照旧现算
            tools = [] if ctx.origin == "participant" else self._fit_tools_budget(
                self.executor.tools_for(ctx), model=getattr(r, "selected_model", None))
        r.context_tools = tools
        if system:
            self._note_fixed(sid, system, tools, model=getattr(r, "selected_model", None))
            ctx.turn["_loop_system"] = system
            ctx.turn["_loop_tools"] = tools
        labels: set[str] = set()  # 这一步给模型看过的 [u……]：流式和落库只剥这些，正文里长得像的别的内容不动（RC-QUOTE-8）
        excluded = (self.queue.waiting_ids(sid) | opts["sibling_message_ids"]) - {uid}
        intake_seq = ctx.turn.get("intake_seq")
        hist = []
        for row in self.prompt.step_rows(sid, uid, intake_seq=intake_seq, turn_id=ctx.turn_id):
            # 回复可能已提交、尚未登记到另一轮的 all_ids，仍能按 reply_to 识别。
            if row["message_id"] in excluded or row.get("reply_to") in excluded:
                continue
            # 上游工具编号可以跨请求重复。水位之后的工具结果只认本轮实际写入的消息。
            if (row["role"] == "tool" and intake_seq is not None and row["session_seq"] > intake_seq
                    and row["message_id"] not in state["all_ids"]):
                continue
            hist.append(row)
        if ctx.origin == "participant":
            hist = self.prompt.participant_rows(hist)
        rows = self.prompt.decorate(self.app.comm.model_rows(stop_report.stale_stopped(hist, uid)), opts["layout"], labels)
        fold = bool(getattr(r, "fold_turn_context", False))
        rows = mark_echo(with_turn_context(rows, uid, turn_ctx, fold=fold), uid)
        last = step == max_steps - 1 or bool(ctx.turn.get("force_last"))  # force_last：循环保护叫停（loopguard），这一步只能写回复
        if getattr(r, "context_manifest", None):
            # 最后一步不发 tools：manifest 必须按最终真正发出的工具集（空集）与最终文本/块重新派生。
            sent_tools: list[dict] = [] if last else list(tools or [])
            old_manifest = r.context_manifest
            asm_mid, asm = self.prompt.get_last_assembly(sid)
            manifest = (asm.refresh(tools=sent_tools, system_text=system, turn_text=turn_ctx).manifest
                        if asm is not None else {**old_manifest, "tools_sha256": hashlib.sha256(
                            json.dumps(sent_tools, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest(),
                            "tools_count": len(sent_tools), "system_prefix_sha256": hashlib.sha256((system or "").encode("utf-8")).hexdigest()})
            if manifest != old_manifest or r.context_manifest_sha is None \
                    or r.context_manifest_sha != canonical_manifest_sha256(manifest):
                r.context_manifest = manifest
                if asm is not None:
                    new_asm = asm.refresh(tools=sent_tools, system_text=system, turn_text=turn_ctx)
                    self.prompt.set_last_assembly(sid, asm_mid, new_asm)
                r.context_manifest_sha = self._emit_context_assembled(
                    sid, uid, getattr(r, "context_turn_id", None), step,
                    getattr(r, "context_layout", opts["layout"]), ctx.origin,
                    getattr(r, "context_lang", i18n.effective(self.app)), manifest,
                )
        msgs = [{"role": "system", "content": system}] + self.prompt.to_openai(rows, self.app.uploads, i18n.effective(self.app), self.app.tasks.tz)
        state["labels"] = labels
        note = budget.note(step)  # 每步摘要 + 剩余步数；快到上限时要求收尾（不入库）
        if note:
            if fold:
                self._append_step_note(msgs, note)
            else:
                msgs.append({"role": "user", "content": note})
        r._step_fixed_tokens = estimate_budget([{"role": "system", "content": system}] if system else [], None if last else tools)
        ctx.turn["final_step"] = last  # authorize 见到它就拒：最后一步不给工具，上游模型自己解析出的调用也不执行
        return tools, labels, msgs, last

    async def _call_model(self, r: SimpleNamespace, tools: list, msgs: list, last: bool, st: "StepStream") -> Any:
        """调模型（后台的一圈先让路、攒着文字；前台流式，吐过字不重试）。"""
        sid, ctx, role, opts, bot_model = r.sid, r.ctx, r.role, r.opts, r.bot_model
        think, on_text, cur = st.think, st.on_text, st.cur
        # 最后一步不再给工具：必须用已有材料写出最终回答，而不是停在半路
        kw = {"role": role, "tools": None if last else tools, **({"model": opts["model"]} if opts.get("model") else bot_model)}  # 工作流步骤指定的模型优先，其次 Bot 自己的模型
        if ctx.turn.get("auto_expanded") or ctx.origin in ("subagent", "workflow", "workflow_done") or ctx.audience == "subagent":
            kw["auto_expanded"] = True  # 自主多 Agent / 子任务 / 工作流调用：付费防火墙硬拦非可信本地免费来源
        kcfg = kind_cfg(self.app, opts["llm_kind"])  # 每一步现取：改 llm_kinds.toml 下一步就生效；没带类别的回合按来源落类别（llm_kinds.ORIGIN_KIND），永远有
        if not opts.get("kind_derived"):  # 按来源落到的类别不改调用点传的 role（现状）；调用点显式给的类别，role 以登记为准
            kw["role"] = kcfg.role or role
        kw = {**kw, **{k: v for k, v in kcfg.chat_kwargs().items() if k != "model" or not kw.get("model")}}  # 显式指定的模型（工作流 / Bot）＞ kind 的 model ＞ 角色默认
        if ctx.turn.get("project_id"):
            ctx.turn["project_model"] = kw.get("model") or self.cfg.model_for(kw["role"])
        self.turns.mark_stoppable(sid)  # 等模型回话：重启前排空时不用等它（取消没有副作用，重启后整步重来）
        if ctx.turn.get("background"):
            # 后台的一圈：开始前先给前台让路（pam.background.model_call）；被模型门撤下重做时流式文字作废，所以先攒着，拿到结果再走下面的过滤
            chunks: list[str] = []

            async def keep(t: str, _c=chunks) -> None:
                _c.append(t)

            def attempt(_c=chunks, _kw=kw, _msgs=msgs, _t=think):
                _c.clear()
                return self.app.llm.chat(_msgs, on_text=keep, on_reasoning=_t.feed, **_kw)

            with ledger.scope(kind=kcfg.kind):
                res = await kind_call.attempts(kcfg, lambda: self.app.background.model_call(attempt))
            for t in chunks:
                await on_text(t)
        else:  # 流式：已经往外吐过字就不重试（不重放）
            with ledger.scope(kind=kcfg.kind):
                res = await kind_call.attempts(kcfg, lambda: self.app.llm.chat(msgs, on_text=on_text, on_reasoning=think.feed, **kw), can_retry=lambda: not cur["text"])
        return res

    async def _land_reply(self, r: SimpleNamespace, step: int, tools: list, labels: set, res: Any, st: "StepStream") -> SimpleNamespace | None:
        """模型回复出来之后：伪工具调用转真调用、剥标签、遮密钥、分段、认引用、逐段入库；返回这一步的落地结果（None = 这一轮到此结束）。"""
        sid, ctx, role, state, uid = r.sid, r.ctx, r.role, r.state, r.uid
        bmode, inherit, quotes_left = r.bmode, r.inherit, r.quotes_left
        inline, cur, think = st.inline, st.cur, st.think
        if inline.stripped or inline.raw != (res.text or ""):
            # 写成正文的调用点了这轮没下发的已注册工具（实测投递回合 Qwen 照历史写 device__list）：照样转成调用，由 exec_tool 回“不可用”，
            # 模型下一步改用别的办法或写正文；只剥掉不转会让整轮空着结束（投递记成“没有写出正文”）。
            # 上游已经解析出一部分调用（res.tool_calls）时，剩在正文里的调用和孤立的 </tool_call> 一样要处理
            # 最后一步只剥正文、不转调用：这一步没给工具，转出来也只会被 authorize 拒掉
            allowed_calls = set()
            if ctx.origin != "participant":
                allowed_calls = set() if ctx.turn.get("final_step") else (
                    {t["function"]["name"] for t in tools or []}
                    | set(self.app.tools.names())
                    | set(self.app.tools.aliases())
                )
            convert_pseudo_calls(res, allowed_calls, inline)
        if ctx.origin == "participant" and res.tool_calls:
            # 模型无视空工具集直接回传调用时，不进入 SessionLoop.execute。
            res.tool_calls = []
            if not (res.text or "").strip():
                res.text = "我可以在这个会话里回答问题，但不会替你执行操作。"
        res.text, mood = extract_tag(res.text or "")  # 所有 layout 都剥标签；落库、记忆、summary、预览只拿干净正文
        res.text = reply.strip_emotion_notes(res.text)
        res.text = self.app.redactor.redact(res.text, i18n.effective(self.app))  # DEC-130：模型正文里的密钥（流式已由 SecretCoalescer 遮过）
        if mood:
            state["soul"] = mood
        ms_ = getattr(self.app, "model_sources", None)
        msrc = {"model_source": src} if ms_ is not None and (src := ms_.source_of(getattr(res, "provider", ""))) else {}  # 这条回复实际是哪个来源答的（聊天里显示）
        if msrc and (alt := ms_.instead_of(getattr(res, "fallback_from", None), src, i18n.effective(self.app))
                     or (ms_.dead_notice(src, i18n.effective(self.app)) if role == "chat" else None)):
            src["instead_of"] = alt  # 朋友的共享没用上、换了来源：说明为什么（S13）
        # 同批里模型可能另写 generate（甚至排在确认之前）。先只落确认，认领成功后由程序执行一次。
        for tc in res.tool_calls:
            args = tc.args()
            if self.app.tools.display(tc.name, args) == "proactivity.card_accept" and self.app.proactive_exits.is_direct_action(
                    str(args.get("item_id") or "")):
                res.tool_calls = [tc]
                r.card_accept_direct = True
                break
        calls = [{"id": tc.id, "type": "function", "function": {"name": tc.name, "arguments": tc.arguments}} for tc in res.tool_calls]
        segs = reply.align_segments(cur, res.text, bmode)  # [(message_id, 正文)]，一般只有一段
        mid = segs[-1][0]
        segs, targets, quotes_left = self._reply_targets(sid, segs, uid, quotes_left, inherit, ctx, labels)  # 各段段首的 [[reply:…]]（RC-QUOTE-6）
        res.text = "\n\n".join(t for _, t in segs if t) if bmode != "raw" else segs[-1][1]
        reactions = self.app.reactions
        replaced: set[str] = set()  # 兜底改过正文的段：message_done 带全文，客户端替换已流出的文本
        # 最终回复可能被 chat.vet / 证据落地改写：先把正文落成消息行（卡片、核对、反应都能读写），
        # 但不发终态；_finish_reply 定稿后再由 finish_message 一次提交终态和最终通知。
        defer_final = (not calls and bool(segs) and all(bool(t.strip()) for _, t in segs)
                       and ctx.audience in ("chat", "side")
                       and bool(vet.cfg(self.app).get("enabled", True)) and self.guards._vet_on(sid, ctx))
        staged_reply: dict | None = None
        staged_items: list[dict] = []
        for i, (smid, stext) in enumerate(segs):
            tail = i == len(segs) - 1
            fixed = self._enforce(sid, stext)  # 每一步入库前都过兜底（含带工具调用、等子 agent 的中间几步），前面几段已入库所以冷却看得到
            if fixed != stext:
                replaced.add(smid)
                segs[i] = (smid, fixed)
                stext = fixed
            usage_meta = overflow_retry.usage_meta(res) if tail else {}
            if tail:
                ctx_extra: dict[str, Any] = {}
                ctx_usage = getattr(res, "context_usage", None)
                raw_usage = getattr(res, "usage", None)
                if isinstance(ctx_usage, dict) and ctx_usage:
                    p = ctx_usage.get("prompt_tokens", ctx_usage.get("context_prompt_tokens"))
                    c = ctx_usage.get("completion_tokens", ctx_usage.get("context_completion_tokens"))
                    if p is not None:
                        ctx_extra["context_prompt_tokens"] = p
                    if c is not None:
                        ctx_extra["context_completion_tokens"] = c
                elif isinstance(raw_usage, dict):
                    for key in ("context_prompt_tokens", "context_completion_tokens", "context_tokens",
                                "last_prompt_tokens", "last_completion_tokens", "single_prompt_tokens",
                                "single_completion_tokens", "request_prompt_tokens", "request_completion_tokens"):
                        if key in raw_usage:
                            ctx_extra[key] = raw_usage[key]
                    nested = raw_usage.get("context")
                    if isinstance(nested, dict):
                        if "prompt_tokens" in nested:
                            ctx_extra["context_prompt_tokens"] = nested.get("prompt_tokens")
                        if "completion_tokens" in nested:
                            ctx_extra["context_completion_tokens"] = nested.get("completion_tokens")
                if ctx_extra:
                    usage_meta = {**usage_meta, **ctx_extra}
            if tail and hasattr(r, "_step_fixed_tokens"):
                usage_meta = {**usage_meta, "fixed_tokens": int(r._step_fixed_tokens)}
            meta = {"model": res.model, **msrc, "step": step, "origin": ctx.origin, **({"segment": i} if len(segs) > 1 else {}), **({"usage": usage_meta} if tail else {}),
                    **({"soul": mood} if mood and tail else {}),
                    **({"reasoning": think.meta()} if i == 0 and think.blocks else {})}
            def save_message(c, smid=smid, stext=stext, tail=tail, i=i, meta=meta):
                return self.app.session_store.add_message(sid, "assistant", stext, tool_calls=(calls or None) if tail else None,
                             meta=meta,
                             message_id=smid, reply_to=uid, reply_target=targets.get(smid), c=c)
            terminal_extra = {"summary": stext[:120], "notify_body": reply_notify_body(stext), "model": res.model, **msrc,
                              **({"reply_to": reactions.quote(targets[smid])} if targets.get(smid) else {}),
                              **({"text": stext} if smid in replaced else {})}
            if defer_final and self.streams.can_stage(sid, smid):
                def revoke(c, smid=smid):
                    return self._revoke_draft(c, sid, smid, state)

                if not await self.streams.stage_message(sid, smid, save_message, revoke=revoke):
                    raise asyncio.CancelledError
                item = {"sid": sid, "mid": smid, "original_text": stext, "meta": dict(meta),
                        "model": res.model, "msrc": dict(msrc), "reply_to": uid, "reply_target": targets.get(smid),
                        "terminal_extra": dict(terminal_extra), "done": False}
                staged_items.append(item)
                staged_reply = item
            else:
                result = await self.streams.finish_message(sid, smid, save_message, "tool_calls" if tail and calls else "complete", extra=terminal_extra)
                if isinstance(result, dict) and result.get("muted"):
                    raise asyncio.CancelledError
            reactions.release(smid)
            state["message_ids"].append(smid)
            state["all_ids"].append(smid)
            if not tail and not (defer_final and smid in {it["mid"] for it in staged_items}) and (targets.get(smid) or smid in replaced):  # 前面几段的 message_done 流式时已发：补一次带 reply_to / 改后全文的（RC-EVT-3）
                self.message_done({"session_id": sid, "message_id": smid, "status": "complete", "summary": stext[:120], "notify_body": reply_notify_body(stext), "model": res.model, **msrc,
                                                   **({"reply_to": reactions.quote(targets[smid])} if targets.get(smid) else {}),
                                                   **({"text": stext} if smid in replaced else {})})
        if len(staged_items) > 1:
            last_item = staged_items[-1]
            staged_reply = {"sid": sid, "mid": last_item["mid"], "original_text": last_item["original_text"],
                            "meta": dict(last_item["meta"]), "model": last_item["model"], "msrc": dict(last_item["msrc"]),
                            "reply_to": uid, "reply_target": last_item["reply_target"],
                            "terminal_extra": dict(last_item["terminal_extra"]), "done": False,
                            "items": staged_items}
        if replaced:
            res.text = "\n\n".join(t for _, t in segs if t) if bmode != "raw" else segs[-1][1]
        rq = {"reply_to": reactions.quote(targets[mid])} if targets.get(mid) else {}
        if mid in replaced:  # 兜底改过正文：message_done 带全文替换
            rq["text"] = segs[-1][1]

        live = res.text[:120]

        state.pop("_cur", None)
        # 这一步落库的正文按段落记下来：本轮最后一步发卡时，前面几步写的 token 也要认领回自己那条消息（card-split 分家根因）
        state.setdefault("reply_batches", []).append([(smid, stext) for smid, stext in segs])
        r.quotes_left = quotes_left
        landed = SimpleNamespace(res=res, mood=mood, msrc=msrc, calls=calls, segs=segs, mid=mid, targets=targets, replaced=replaced, rq=rq, live=live,
                                 staged=staged_reply)
        if staged_reply:
            r.pending_landing = landed
        return landed

    def _revoke_draft(self, c, sid: str, mid: str, state: dict) -> list[str] | None:
        """同轮交接时只撤回旧流暂存的这一段，卡片留给新回复认领。"""
        from ..base import jsonx
        from ..store.events import MESSAGE_REACTION

        if not self.app.session_store.message_delete([mid], no_tool_calls=True, c=c):
            return None
        cards = [row[0] for row in c.execute("SELECT presentation_id FROM presentations WHERE message_id=?", (mid,))]
        for pid in cards:
            self.app.presentations.patch(pid, message_id=None, c=c)
        self.app.reactions.drop_for_message(mid, c=c)
        notes = [row[0] for row in c.execute(
            "SELECT message_id FROM messages WHERE session_id=? AND role='user' AND meta LIKE '%\"reaction_note\"%' "
            f"AND {jsonx.sql_meta('meta', '$.reaction_note')}=1 "
            f"AND EXISTS (SELECT 1 FROM json_each({jsonx.sql_meta('meta', '$.reaction_of')}) WHERE value=?)", (sid, mid))]
        self.app.session_store.message_delete(notes, c=c)
        self.bus.drop(types=(DELTA_PRESENTATION, MESSAGE_REACTION), session_id=sid,
                      json_paths=("$.host_message_id", "$.message_id"), json_value=mid, c=c)

        def forget():
            for key in ("message_ids", "all_ids", "_public_message_ids"):
                if key in state:
                    state[key] = [m for m in state[key] if m != mid]
            state["presentations"] = [p for p in state["presentations"] if p.get("host_message_id") != mid]
            state["reply_batches"] = [[(m, t) for m, t in batch if m != mid] for batch in state["reply_batches"]]
            if "segments" in state:
                state["segments"] = [(m, t) for m, t in state["segments"] if m != mid]
                state["text"] = "\n\n".join(t for _, t in state["segments"] if t)

        self.db.after_commit(forget)
        return cards

    def _keep_raw_text(self, mid: str, raw_text: str) -> None:
        """把**证据落地之前**那一段正文（被补写的最后一段）写进 messages.meta.raw_text（EVAL-RAW-REPLY）。

        为什么要它：证据落地会往模型回复末尾补一句产品自己写的话，评测的 `reply` 读的是库里的最终正文，
        于是「模型会不会用证据」和「产品有没有替它补」混进同一个指标。留一份未补写的原文，
        评测侧才能另算一列「模型单独通过率」，两条线可比。

        位置约定（评测侧按同一处读）：`messages.meta.raw_text`（TEXT，与 grounding 告警同一个 meta 容器，
        不另开表、不加列）；`reply` 仍是 content。只有真补写过才写这个键 —— 没补写时两列本就逐字相同，
        评测侧回退 reply，不给正常会话凭白多存一份正文。写不进去只记日志，不影响已经发出去的回复。
        """
        if not str(raw_text or "").strip():
            return
        try:
            self.app.session_store.message_meta_set([mid], {"raw_text": str(raw_text)})
        except Exception:  # 留档失败不影响这一轮（回复已经补写并发完）
            log.exception("raw_text 留档跳过（不影响这一轮）mid=%s", mid)

    async def _finish_staged_reply(self, landed: SimpleNamespace, text: str, *, raw_text: str = "",
                                   segs: list[tuple[str, str]] | None = None, state: dict | None = None) -> None:
        """把核对/证据落地后的定稿正文与唯一终态一起提交。

        单段或多段保留时逐段提交各自原文（定稿），不先发原始终态；核对返回折叠后的全文时，
        只保留最后一个暂存段：更早段静默退休并删除，其卡片移到最后消息，再原子提交终态通知。
        """
        staged = getattr(landed, "staged", None)
        if not staged or staged.get("done") or staged.get("finalizing"):
            return
        staged["finalizing"] = True
        items = list(staged.get("items") or [staged])
        segs = list(segs or [])

        async def finish_one(item: dict, final: str, *, is_last: bool = True) -> None:
            sid, smid = item["sid"], item["mid"]
            meta = dict(item["meta"])
            # 卡片绑定/清理陈旧标记后可能已经给库行补写 card_host 等 meta；定稿不能拿暂存时的旧副本覆盖掉。
            try:
                current = self.db.one("SELECT meta FROM messages WHERE message_id=?", (smid,)) or {}
                existing = json.loads(current.get("meta") or "{}")
                if isinstance(existing, dict):
                    merged = dict(existing)
                    merged.update(meta)
                    meta = merged
            except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
                log.exception("merge staged message meta")
            if is_last and str(raw_text or "").strip():
                meta["raw_text"] = str(raw_text)

            def save_final(c):
                return self.app.session_store.add_message(
                    sid, "assistant", final, meta=meta, message_id=smid, reply_to=item["reply_to"],
                    reply_target=item["reply_target"], c=c, on_conflict="update")

            extra = dict(item["terminal_extra"])
            extra.update({"summary": final[:120], "notify_body": reply_notify_body(final), "model": item["model"], **item["msrc"]})
            if final != item["original_text"]:
                extra["text"] = final
            result = await self.streams.finish_message(sid, smid, save_final, "complete", extra=extra)
            if result.get("muted"):
                raise asyncio.CancelledError
            item["done"] = True

        if len(items) > 1 and len(segs) == 1 and segs[0][0] == items[-1]["mid"]:
            # 核对把多段纠成一条：最后一段承接最终全文，更早段和它名下的卡一起归并到最后。
            earlier, final_item = items[:-1], items[-1]
            sid, final_mid = final_item["sid"], final_item["mid"]
            old_mids = [it["mid"] for it in items]
            placeholders = ",".join("?" * len(old_mids))
            moved = False
            moved_earlier = {it["mid"] for it in earlier}
            for row in self.db.all(f"SELECT * FROM presentations WHERE message_id IN ({placeholders})", tuple(old_mids)):
                if row.get("message_id") != final_mid:
                    self.app.presentations._attach(row, sid, final_mid, move=True)
                    moved = True
                    if state is not None:
                        # 返回值/本轮事件里的宿主也改到实际留下的最后一条消息，不能留指向已删首段的悬空 ID。
                        for pres in state.get("presentations") or []:
                            if isinstance(pres, dict) and pres.get("presentation_id") == row.get("presentation_id") and (
                                    pres.get("host_message_id") in moved_earlier or pres.get("attached_to") in moved_earlier):
                                pres["host_message_id"] = final_mid
                                pres["attached_to"] = final_mid
            if moved:
                try:
                    self.app.session_store.message_meta_set([final_mid], {"card_host": True})
                except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
                    log.exception("mark final card host")
            for item in earlier:
                self.streams.retire_message(sid, item["mid"])
            self.app.session_store.message_delete([it["mid"] for it in earlier], no_tool_calls=True)
            for item in earlier:
                self.bus.emit(MESSAGE_DELETED, {"session_id": sid, "message_id": item["mid"]})
                item["done"] = True
            if state is not None:
                gone = {it["mid"] for it in earlier}
                state["message_ids"] = [m for m in (state.get("message_ids") or []) if m not in gone]
                state["all_ids"] = [m for m in (state.get("all_ids") or []) if m not in gone]
                state["reply_batches"] = [[(final_mid, segs[0][1])]]
            await finish_one(final_item, segs[0][1])
            staged["done"] = True
            if state is not None:
                state["_public_message_ids"] = [final_mid]
            return
        finals: list[str] = []
        for idx, item in enumerate(items):
            final = item["original_text"]
            if idx < len(segs) and segs[idx][0] == item["mid"]:
                final = segs[idx][1]
            finals.append(final)
        visible = [i for i, (item, final) in enumerate(zip(items, finals))
                   if final.strip() or self.app.presentations.for_message(item["mid"])]
        dropped: set[str] = set()
        if visible and len(visible) < len(items):
            # 仅含陈旧标记的尾段清空且没有卡片：删除这一空行，不算可见消息、不发空通知；前面的正确段保持。
            for i, (item, final) in enumerate(zip(items, finals)):
                if i in visible or final.strip() or self.app.presentations.for_message(item["mid"]):
                    continue
                smid = item["mid"]
                self.streams.retire_message(item["sid"], smid)
                self.app.session_store.message_delete([smid], no_tool_calls=True)
                self.bus.emit(MESSAGE_DELETED, {"session_id": item["sid"], "message_id": smid})
                item["done"] = True
                dropped.add(smid)
            if state is not None and dropped:
                state["message_ids"] = [m for m in (state.get("message_ids") or []) if m not in dropped]
                state["all_ids"] = [m for m in (state.get("all_ids") or []) if m not in dropped]
                state["reply_batches"] = [[(m, t) for m, t in pack if m not in dropped]
                                          for pack in (state.get("reply_batches") or [])]
        last_visible = visible[-1] if visible else (len(items) - 1)
        for idx, item in enumerate(items):
            if item["mid"] in dropped:
                continue
            await finish_one(item, finals[idx], is_last=idx == last_visible)
        staged["done"] = True
        if state is not None:
            state["_public_message_ids"] = [items[i]["mid"] for i in visible if finals[i].strip()]

    def _persist_missing(self, ctx: ToolContext) -> bool:
        """回合末自检（turn/vet.persist_gap）：这一轮派过子 agent、或替它交回了结果，这些子 agent 名下却一份落盘文件都没有 → True。
        代码这条路（subagents._land）默认已经写过一份，命中的是落盘关掉 / 失败的回合：补一步让模型把结果写成文件，最多补一次。
        自检本身出错不改回合结论（照常结束）。"""
        if not design.policy("subagent").get("nudge_missing_file", True):
            return False
        ids = [str(x) for x in (ctx.turn.get("spawned") or [])] + [x.strip() for x in str(ctx.turn.get("handoff_ids") or "").split(",") if x.strip()]
        if not ids:
            return False
        try:
            missing = set(self.app.subagents.missing_landing(ids))
        except Exception:  # best-effort: 自检只是提醒，查库出错照常结束回合
            log.exception("persist_gap 自检出错（不影响这一轮）")
            return False
        return vet.persist_gap(spawned=ids, handed_back=[], landed=[x for x in ids if x not in missing])

    async def _finish_reply(self, r: SimpleNamespace, landed: SimpleNamespace, last: bool) -> bool:
        """没有工具调用的一步：等子任务交回、补一步（空回复 / 投递空回复）、守卫、核对、补选项，然后结束；返回 True = 回合结束，False = 再来一步。"""
        r.pending_landing = None
        sid, text, ctx, state = r.sid, r.text, r.ctx, r.state
        res, segs, mid, rq, msrc, live = landed.res, landed.segs, landed.mid, landed.rq, landed.msrc, landed.live
        if self.streams.writer_displaced(sid):
            raise asyncio.CancelledError
        # 不可见会话（子 agent、定时任务、工作流）还有子 agent / 后台命令在跑：等它们结束，结果在下一步作为 handoff 进来（它的最后一条消息就是报告）。
        # 可见会话不等（harness-exec-gap §2.2）：本轮照常结束，结果由下一步的 _deliver_handoffs 或回合结束时的 handoff_ready 交回
        if self.app.session_store.session(sid)["kind"] not in VISIBLE_KINDS and (self.app.subagents.pending(sid) or self.app.procs.pending(sid)):
            self.message_done({"session_id": sid, "message_id": mid, "status": "complete", "summary": live, "notify_body": reply_notify_body(live), "model": res.model, **msrc, **rq})
            for smid, stext in segs:
                if stext and self.app.session_store.session(sid)["kind"] != "subagent":  # 子 agent 的消息用户看不到：卡留给可见会话挂
                    state["presentations"] += self.app.presentations.bind(sid, smid, stext)
            self.app.soul.waiting(sid, True)
            self.turns.mark_stoppable(sid)
            try:
                with run_clock.waiting_children():  # 协调者显式等它派出的执行者：执行者自己计时，协调者按它们的状态算（G-D21-10）
                    await self.app.subagents.wait(sid)
                    await self.app.procs.wait(sid)
            finally:
                self.turns.unmark_stoppable(sid)
                self.app.soul.waiting(sid, False)
            return False
        # 前台纯对话由用户决定是否重试。已经执行工具的回合沿用原收尾，避免把操作当作没发生。
        foreground_reply = is_foreground() and source_ok(ctx) and not state["tool_calls"]
        if (not foreground_reply and not res.text.strip() and not last and ctx.audience in ("chat", "side") and ctx.origin != "todo" and not state["presentations"]
                and design.policy("reply").get("empty_retry", True) and not ctx.turn.get("empty_retry") and not ctx.turn.get("reacted")):
            # 整轮一个字没写、也没点表情、没挂卡（如只写了 [[soul:…]]）：补一步，让模型回一句、把事做出来或点个表情，不留空气泡（只看结构，不判断用户那句像不像任务）
            # todo 续跑例外：只标 blocked、不写正文是续跑模板要的静默结果（P2-4），不补
            ctx.turn["empty_retry"] = True
            state["all_ids"].append(self.app.session_store.add_message(sid, "user", prompts.render("blocks/turn_directives/empty_reply").strip(),
                                                     meta={"hidden": True, "runtime": "empty_reply"}))
            return False
        card_only = ctx.turn.get("card_needs_text") and not strip_tokens(res.text).strip() and (
            bool(res.text.strip()) or self._turn_cards(sid, ctx))
        if (not last and ctx.audience == "delivery" and not ctx.turn.get("empty_retry") and design.policy("reply").get("empty_retry", True)
                and (card_only or (not res.text.strip() and not state["presentations"]))):
            # 投递回合这一步什么都没写、也没调工具（伪调用剥掉后空了、只写了情绪标签）：补一步要它二选一，
            # 写出这条主动消息或调 pam.nothing_to_do 写原因；否则后台已决定要发的事会无声地记成“没有写出正文”。
            # 主动消息只放了卡片（只有 token，或建了卡却没写字）：同样补一步，要它配一两句正文（turn_directives/card_no_text）
            ctx.turn["empty_retry"] = True
            if card_only and res.text.strip():  # 只有 token 的这段清空：入库的回复不留一条光秃秃的卡
                self.app.session_store.message_patch_many([m for m, _ in segs], content="")
            key = "card_no_text" if card_only else "empty_delivery"
            state["all_ids"].append(self.app.session_store.add_message(sid, "user", prompts.render(f"blocks/turn_directives/{key}").strip(),
                                                     meta={"hidden": True, "runtime": key}))
            return False
        if self._persist_missing(ctx) and not ctx.turn.get("persist_retry"):
            # 派出去的子 agent / 刚替它交回的结果，工作区里一份文件都没有：补一步让它把结果写成文件（代码已落过一份的不会命中；最多补一次，防死循环）
            if landed.staged and not landed.staged.get("done"):
                await self._finish_staged_reply(landed, segs[-1][1], segs=segs, state=state)
            ctx.turn["persist_retry"] = True
            state["all_ids"].append(self.app.session_store.add_message(sid, "user", prompts.render("blocks/turn_directives/persist_deliverable").strip(),
                                                     reply_to=r.uid, meta={"hidden": True, "runtime": "persist_deliverable"}))
            return False
        state["text"] = res.text
        state["segments"] = segs
        state["status"] = "done"
        self.app.soul.reply_mood(sid, state.get("soul"), text, (state["message_ids"] or [None])[-1])
        staged = getattr(landed, "staged", None)
        final_text = segs[-1][1] if segs else ""
        if staged:
            state["_reply_staged"] = staged
        try:
            state["presentations"] += self._attach_segments(sid, segs, ctx, state)
            if staged:
                updated_segs: list[tuple[str, str]] = []
                for sm, stext in segs:
                    row = self.db.one("SELECT content FROM messages WHERE message_id=?", (sm,))
                    # 抄来的旧卡记号被 bind 从对应段正文里剥掉：只同步那一段，不把多段误折叠成最后一段。
                    updated_segs.append((sm, row["content"]) if row and row["content"] != stext else (sm, stext))
                if updated_segs != segs:
                    segs = updated_segs
                    final_text = segs[-1][1] if segs else ""
                    res.text = "\n\n".join(t for _, t in segs if t)
                    state["text"], state["segments"] = res.text, segs
                if state.get("reply_batches"):
                    state["reply_batches"][-1] = list(segs)  # 返回的批次与清理后正文同步，不再带失效标记
            ctx.turn["phone_facts"] = phone_use.session_facts(self.app, sid)  # 本对话已派出的后台手机任务（在途 / 刚收尾）：回复核对的事实表认它们，不只认本轮工具调用
            segs = await self.guards.vet(sid, segs, mid, res.model, rq, ctx, state)  # chat.vet：回复发出前，让模型对着事实表自己核对说法（手机在线与否、引的原文也在事实表里）
            if self.streams.writer_displaced(sid):
                raise asyncio.CancelledError
            if segs != state["segments"]:
                res.text = "\n\n".join(t for _, t in segs if t)
                state["text"], state["segments"] = res.text, segs
                final_text = segs[-1][1] if segs else ""
            # 卡片绑定和回复核对后才知道用户能看到什么。抄来的旧卡标记不会显示，也不能算正文。
            if (foreground_reply and not strip_tokens(res.text).strip() and not state["presentations"]
                    and not any(self.app.presentations.for_message(m) for m, _ in segs)
                    and not ctx.turn.get("reacted") and not approval_reply.pending(self.app, session_id=sid, turn_id=ctx.turn_id)):
                if staged and not staged.get("done"):
                    await self._finish_staged_reply(landed, final_text)
                empty = [m for m, _ in segs]
                self.app.session_store.message_delete(empty, no_tool_calls=True)
                for smid in empty:
                    self.bus.emit(MESSAGE_DELETED, {"session_id": sid, "message_id": smid})
                state["all_ids"] = [m for m in state["all_ids"] if m not in empty]
                state["message_ids"] = [m for m in state["message_ids"] if m not in empty]
                state.update(text="", segments=[], reply_batches=[])
                raise LLMError("No visible reply or card", kind="empty_reply")
            # 评测隔离（EVAL-RAW-REPLY）：证据落地会往正文里补一句**产品自己写的话**，补写之后这条消息就不再是
            # 「模型原文」。落库前先把**被补写的那一段**（最后一段，也就是 `mid` 这条消息）抄一份：此刻 vet 已经
            # 改过库、补写还没发生，所以这就是模型口径的原文。真补了才写进 messages.meta.raw_text
            # （与 grounding 告警同一个 meta 容器，不另开表、不加列）。
            # 评测侧口径：`reply` = 库里 content（产品最终正文，判据照旧读它）；`reply_raw` = meta.raw_text（模型口径）。
            # 只写最后一段：land_evidence 只 patch 最后一段（turn_guards: message_patch(out[-1])），前面几段
            # 一个字都没动，content 本身就是原文 —— 两边逐段对应，评测拼起来才不会重样。
            # 没补写时不写这个键，评测侧 reply_raw 回退 reply，两列逐字相同 —— 不给正常会话凭白多存一份正文。
            raw_text = str(segs[-1][1] or "")
            # 证据落地（CORE-EVIDENCE-LAND）：这一轮读到、回复却没写的事实 → 末尾只追加一句带出处的话（不改写、可关、失败不影响落库）。
            # 放在 vet 之后：这一句是代码按原文补的，不交给模型再核一遍，也不会被 vet 的改写吞掉。
            landed_evidence = self.guards.land_evidence(sid, segs, mid, rq, ctx, state)
            evidence_changed = landed_evidence != segs
            if evidence_changed:
                segs = landed_evidence
                res.text = "\n\n".join(t for _, t in segs if t)
                state["text"], state["segments"] = res.text, segs
                final_text = segs[-1][1] if segs else ""
                self._keep_raw_text(mid, raw_text)
            # 回复落库前量一次篇幅 / 结论位（guard.reply_length / reply_claims，warn-only）：只写日志，不改回复、
            # 不重试、不阻断，也不因此重跑模型；量不出来照样发。
            self.guards.reply_warnings(sid, segs, ctx, state)
            if staged:
                await self._finish_staged_reply(landed, final_text, raw_text=raw_text if evidence_changed else "", segs=segs, state=state)
            else:
                self.message_done({"session_id": sid, "message_id": mid, "status": "complete", "summary": segs[-1][1][:120], "notify_body": reply_notify_body(segs[-1][1]), "model": res.model, **msrc, **rq})
            await self.guards.mark_unknown(state, ctx)
            # 回复已经发完（message_done 已出）才补选项：卡晚到几秒，回复不被补选项的那次模型调用拖住，这一轮也不为它多占着「回复中」（docs/design/options.md §3.4）
            if design.policy("tools").get("options.agent_async", True):
                self._option_later(sid, segs, ctx)
            else:
                state["presentations"] += await self._option_fallback(sid, segs, ctx)
            return True
        except BaseException:
            # 核对被取消 / 异常时，已经流给用户的原文按原样收口（和旧顺序里先完成再核对保持一致）；正常改写只走上面的定稿提交。
            if staged and not staged.get("done") and not staged.get("finalizing") and not self.streams.writer_displaced(sid):
                try:
                    await asyncio.shield(self._finish_staged_reply(landed, final_text, segs=segs, state=state))
                except Exception:
                    log.exception("finalize staged reply")
            raise
        finally:
            state.pop("_reply_staged", None)

    async def _announce_tools(self, r, landed):
        sid, ctx = r.sid, r.ctx
        res, mid, msrc, rq, live = landed.res, landed.mid, landed.msrc, landed.rq, landed.live
        ends = bool(res.text.strip()) and all((x := self.app.tools.get(tc.name, tc.args())) is not None and x.ends_turn_with_text for tc in res.tool_calls)
        self.message_done({"session_id": sid, "message_id": mid, "status": "complete" if ends else "tool_calls",
                                           "summary": live, "notify_body": reply_notify_body(live), "model": res.model, **msrc, **rq})
        if not ends and res.text.strip() and ctx.turn.get("on_interim"):
            try:
                await ctx.turn["on_interim"](res.text)  # 语音：工具前那句“我接下了”先念出来，不等整轮结束
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 念不出来不影响干活
                log.exception("on_interim")
        if any(not self.executor.silent(tc.name, tc.args()) for tc in res.tool_calls):
            ctx.turn["worked"] = True  # 这一轮真开工了：chat.react 点的“收到”表情留着，否则回合结束时撤回（RC-TOOL-5）
        landed.ends = ends
        landed.loop_notes = []

    def _after_tools(self, r: SimpleNamespace, landed: SimpleNamespace, last: bool) -> bool:
        """工具执行完之后：终止信号、表情就是全部回复、带正文的结束型工具；返回 True = 回合结束。"""
        sid, text, ctx, state = r.sid, r.text, r.ctx, r.state
        if self.streams.writer_displaced(sid):
            raise asyncio.CancelledError
        res, segs, mid, ends = landed.res, landed.segs, landed.mid, landed.ends
        for kind, note in landed.loop_notes:
            state["all_ids"].append(self.app.session_store.add_message(sid, "user", note, meta={"hidden": True, "runtime": f"loop_{kind}"}))
        if res.text:
            state["text"] = res.text
        if ctx.turn.get("terminal"):
            self._end_silently(sid, state, ctx)
            return True
        # RC-TOOL-7：chat.react 带 end_turn=true 且成功、这一步只有 silent 工具、没写正文：表情就是全部回复，本轮结束
        if ctx.turn.pop("react_end_turn", False) and not res.text.strip() and all(self.executor.silent(tc.name, tc.args()) for tc in res.tool_calls):
            state["status"] = "done"
            self.app.soul.reply_mood(sid, state.get("soul"), text, (state["message_ids"] or [None])[-1])
            state["presentations"] += self.executor.attach_outputs(sid, mid, "", ctx, state)
            return True
        if ends:
            state["status"] = "done"
            state["segments"] = segs
            self.app.soul.reply_mood(sid, state.get("soul"), text, (state["message_ids"] or [None])[-1])
            state["presentations"] += self._attach_segments(sid, segs, ctx, state)
            return True
        if state.get("end_reason") == END_DISPATCHED and ctx.audience != "subagent" and res.text.strip():
            # 派发即收尾（W8 / R3 状态语义 §8）：这一轮刚把事交给手机 / 子 agent，结果不等这一轮。
            # 由 session_loop 按工具结果定（有 in_progress + handoff 的副作用），这里只收口：不再请求模型、不再走下一轮工具循环，
            # 那一步之后的记忆 / 目标 / 提醒类调用已在 execute 里按 dispatch_held 拦下（返回说明，不执行、不报错）。
            # 和 ends_turn_with_text 同一条口径：以这一步写下的正文收口。这一步一个字没写（只是把活派出去）就再走一步，
            # 让它说一句「已经派去做了」——硬收会让用户只看到一张工具卡。
            # 子 agent 受众不适用：它派出去的东西照旧等结果、接着写自己的报告。
            state["status"] = "done"
            state["segments"] = segs
            self.app.soul.reply_mood(sid, state.get("soul"), text, (state["message_ids"] or [None])[-1])
            state["presentations"] += self._attach_segments(sid, segs, ctx, state)
            return True
        return False

    def _reached_max_steps(self, r: SimpleNamespace) -> None:
        """步数用完还没结束：状态记 max_steps（子 agent 给父 agent 带一句没做完的说明）。"""
        sid, ctx, state, max_steps = r.sid, r.ctx, r.state, r.max_steps
        # 步数上限：不往聊天里写说明（A:chat-status S07-6），turn_done.status=max_steps，客户端在最后一条下面给「先做到这里 · 继续」。
        # 子 agent 的结果交给父 agent 读，带一句说明让它知道没做完。
        if ctx.audience == "subagent":
            # 这句只给父 agent 看：写明转告用户时只说没做完，不提步数（A:chat-status，开发者文案不进界面）
            note = prompts.render("blocks/runtime/max_steps_note", max_steps=max_steps).strip()
            state["text"] = (state["text"] + "\n" + note).strip()
        state["status"] = "max_steps"
        if state["message_ids"]:
            # 与正常收尾**同一个出口**（D16）：走 _attach_segments，卡照样按正文 token 认领并标 meta.card_host，
            # 不另抄一份 attach_outputs（抄出来的那份既不打 card_host、也不认领 token）。
            state["presentations"] += self._attach_segments(sid, [(state["message_ids"][-1], state["text"])], ctx, state)
    # ---------- 分气泡（B:reply-style，docs/design/reply.md「分条约定」） ----------
    def _break_mode(self, sid: str, ctx: ToolContext) -> str:
        """split：按 <message_break/> 拆成几条消息；strip：只删记号（语音、子 agent、policy 关）；raw：原样保留（定时任务会话，结果进主聊天时再拆）。"""
        kind = self.app.session_store.session(sid)["kind"]
        if kind == "task":
            return "raw"
        if kind in VISIBLE_KINDS and reply.policy_enabled():
            return "split"
        return "strip"

    def _reply_targets(self, sid: str, segs: list[tuple[str, str]], uid: str, quotes_left: int, inherit: Any,
                       ctx: ToolContext, labels: set[str] | None = None) -> tuple[list[tuple[str, str]], dict[str, str | None], int]:
        """各段去掉 [[reply:…]] / [u……]，段首标签解析成这一段的 reply_target（B:react-core RC-QUOTE-6/7）：
        一轮最多 quote.assistant_max_per_turn 个；对不上就丢标签、照常发正文；引的就是用户刚发的这条时不画引用条。"""
        out, targets = [], {}
        for smid, stext in segs:
            clean, refs = rx.extract_reply(stext, labels)
            tgt = None
            if refs and quotes_left > 0:
                try:
                    tgt = self.app.reactions.resolve(sid, refs[0])["message_id"]
                    quotes_left -= 1
                except ValueError as e:
                    log.info("drop reply tag %r: %s", refs[0], e)
                if tgt == uid:
                    tgt = None
            if tgt is None and inherit and clean and not ctx.turn.get("quote_inherited"):
                tgt, ctx.turn["quote_inherited"] = inherit, True
            out.append((smid, clean))
            targets[smid] = tgt
        return out, targets, quotes_left

    reply_notify_body = staticmethod(reply_notify_body)  # 回复的通知正文成品（turn_guards 经 agent 取，不直接依赖 presentations）
    def _enforce(self, sid: str, text: str) -> str:
        """回复入库前的兜底：认不出的卡片标记（D28，剥掉、留 warn）→ 签名 emoji（policies/persona.toml signature_emoji.enforce，缺省 cooldown）。"""
        text = strip_card_markers(text)
        return self.app.persona.enforce(text, sid) if text else text

    def _attach_segments(self, sid: str, segs: list[tuple[str, str]], ctx: ToolContext, state: dict) -> list[dict]:
        """一段：同原来（attach_outputs）。几段 / 几步：卡只绑到**正文里写了它那条 token**的那条消息 —— 本轮各步各段落库的正文
        按顺序认领（token 被切散时归第一条，一条里有多个 token 按出现顺序），认领过的不会再被后面的兜底扫走；
        本轮自动挂的文件卡丢不掉：一步多段挂第一段后面（结果 → 卡 → 追问），走了好几步就挂最后一步的回复（原来就是这个口径）；
        正文一处 token 都没写的卡（模型忘写）才兜底挂最后一条。
        挂上卡的那条消息标 meta.card_host（端上要知道这条气泡画了卡）。"""
        if self.streams.writer_displaced(sid):
            raise asyncio.CancelledError
        batches: list[list[tuple[str, str]]] = state.setdefault("reply_batches", [])
        if not batches or batches[-1] != [(smid, stext) for smid, stext in segs]:  # 这一步的正文只记一次
            batches.append([(smid, stext) for smid, stext in segs])
        # 子会话的产物由 attach_outputs 交还给可见会话，不在这里认领主聊天的卡。
        if (len(batches) == 1 and len(segs) == 1) or self.app.session_store.session(sid)["kind"] == "subagent":
            return self._mark_card_hosts(self.executor.attach_outputs(sid, segs[0][0], segs[0][1], ctx, state))
        out: list[dict] = []
        claimed: set[str] = set()
        for pack in batches:  # 本轮每一步、每一段：谁正文里写了 token 就挂谁；先到先得
            for smid, stext in pack:
                all_ids = list(dict.fromkeys(TOKEN.findall(stext or "")))
                if not all_ids:  # 这条消息正文里没有 token：卡不往这里挂
                    continue
                ids = [t for t in all_ids if t not in claimed]
                claimed.update(ids)
                # 即便所有 token 都在前面段认领过，也要进 bind 清理本段重复/不存在的陈旧标记，不能整段跳过。
                out += self.app.presentations.bind(sid, smid, stext, always=False)
        # 产物 + 本轮漏写 token 的文件卡：一步多段挂第一段（结果 → 卡 → 追问）；已经走了好几步就挂最后一步的回复（原来就是这个口径）
        sweep_mid, sweep_text = batches[0][0] if len(batches) == 1 else segs[0]
        out += self.executor.attach_outputs(sid, sweep_mid, sweep_text, ctx, state, always=False)
        out += self.app.presentations.bind(sid, segs[-1][0], "", since=ctx.turn.get("t0") or now())  # 兜底：正文一处 token 都没写的卡挂最后一条
        return self._mark_card_hosts(out)

    def _mark_card_hosts(self, events: list[dict]) -> list[dict]:
        """挂上卡的消息标 messages.meta.card_host：库里和端上都能认出「这条气泡是承载卡的那条」，卡不再和正文分家。"""
        hosts = list(dict.fromkeys(e["host_message_id"] for e in events if e.get("host_message_id")))
        if hosts:
            try:
                self.app.session_store.message_meta_set(hosts, {"card_host": True})
            except Exception:  # 标记失败不影响发卡
                log.exception("mark card_host")
        return events

    def _option_later(self, sid: str, segs: list[tuple[str, str]], ctx: ToolContext) -> None:
        """回复发完后在后台补选项：任务在这一轮的上下文里创建，模型档位（他当面 → 用户档）、账本归属都照这一轮；卡补上时发 delta.presentation，
        库里同步挂好（刷新 / 换端 chat.history 都带得出）。不需要补的（不是当面回合、没正文）不起任务。"""
        if ctx.turn.get(DELIVERABLE_DELIVERED) or ctx.audience not in ("chat", "side") or origins.tier(ctx.origin) > origins.DELEGATED or not segs or not (segs[-1][1] or "").strip():
            return
        if approval_reply.pending(self.app, session_id=sid, turn_id=ctx.turn_id):
            return  # 这一轮出的是确认卡（Tier 2）：照仲裁只走确认卡，不再叠一张选项卡
        if not option_agent.worth_asking(segs[-1][1]):
            return
        t = bg.spawn(self._option_fallback(sid, segs, ctx), name="agent.option_fallback")
        self._option_tasks.add(t)
        t.add_done_callback(self._option_tasks.discard)

    async def settle_options(self) -> None:
        """等在途的补选项任务做完（测试和优雅关停用；正常流程不等）。"""
        while self._option_tasks:
            await asyncio.wait(list(self._option_tasks))

    async def _option_fallback(self, sid: str, segs: list[tuple[str, str]], ctx: ToolContext) -> list[dict]:
        """他当面的回复没带选项卡（模型没调 widget.options，或抄了旧消息的 token）：单独问一次选项模型，由它判断要不要补、补什么（option_agent，docs/design/options.md；不按词预筛）。
        紧跟这条回复调，档位就是这一轮的（他当面 → 用户档）。只管主聊天、旁聊里有人在场的回合；后台回合（定时任务、目标推进、子 agent）和主动投递（proactive.deliver 自己补）不在这里。"""
        if ctx.turn.get(DELIVERABLE_DELIVERED) or ctx.audience not in ("chat", "side") or origins.tier(ctx.origin) > origins.DELEGATED or not segs or not (segs[-1][1] or "").strip():
            return []
        if approval_reply.pending(self.app, session_id=sid, turn_id=ctx.turn_id):
            return []  # 同 _option_later：这一轮有确认卡在等，就不补选项卡
        try:
            return await option_agent.supply(self.app, sid, segs[-1][0], segs[-1][1], audience="chat")
        except asyncio.CancelledError:
            raise
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 补选项失败不能让已经写好的回复发不出去
            log.exception("回复补选项卡失败：%s", segs[-1][0])
            return []

    def _keep_turn_error(self, mid: str, state: dict) -> None:
        """这一轮模型调用失败的说明（和「换 / 不换」）记在用户那条消息上：chat.history 带出 turn_error，刷新后失败说明和按钮仍在（G-D26-21）。"""
        try:
            self.app.session_store.message_meta_merge(
                mid, {"turn_error": {"kind": state.get("error_kind"), "message": state.get("error_message"), "detail": (state.get("error") or "")[:2000],
                                     **({"paid_ask": state["paid_ask"]} if state.get("paid_ask") else {})}}, role="user")
        except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 记不下只影响刷新后的显示（存储故障也不挡 turn_done）
            log.exception("keep_turn_error")

    def _turn_cards(self, sid: str, ctx: ToolContext) -> bool:
        """这一轮新建、还没挂到消息上的卡（artifact.create_letter 等）；投递前预建的卡早于 t0，不算。"""
        return bool(self.db.one("SELECT 1 FROM presentations WHERE session_id=? AND message_id IS NULL AND created_at>=? LIMIT 1",
                                (sid, ctx.turn.get("t0") or now())))

    def _drop_empty(self, sid: str, state: dict) -> None:
        """buffered 回合收尾：没有正文、没有工具调用、没挂卡的助理消息（空的分段、空的最后一步）删掉，不留库、不当投递目标。"""
        ids = [m for m in state["all_ids"] if m]
        if not ids:
            return
        q = ",".join("?" * len(ids))
        rows = self.db.all(f"SELECT message_id FROM messages WHERE message_id IN ({q}) AND role='assistant' AND TRIM(COALESCE(content,''))=''"
                           f" AND tool_calls IS NULL", tuple(ids))
        empty = {r["message_id"] for r in rows if not self.app.presentations.for_message(r["message_id"])}
        if not empty:
            return
        self.app.session_store.message_delete(list(empty))
        state["all_ids"] = [m for m in state["all_ids"] if m not in empty]
        state["message_ids"] = [m for m in state["message_ids"] if m not in empty]
        if state.get("segments"):
            state["segments"] = [(m, t) for m, t in state["segments"] if m not in empty]

    def _end_silently(self, sid: str, state: dict, ctx: ToolContext) -> None:
        """pam.nothing_to_do：本轮不发消息；这轮的隐藏输入与工具往来移出上下文（留库可查）。"""
        state["status"] = ctx.turn["terminal"]
        state["text"] = ""
        state["reason"] = ctx.turn.get("reason", "")
        self.app.session_store.message_patch_many(state["all_ids"], compacted=1)


def _live_chat_turns(app: "App") -> dict[str, dict]:
    """task_grants 的来源之一：正在跑的聊天回合（turn_id -> 标题、会话）。"""
    return {r["turn_id"]: {"title": (app.db.one("SELECT title FROM sessions WHERE session_id=?", (sid,)) or {}).get("title") or "", "session_id": sid}
            for sid, r in list(app.agent.turns.runs().items()) if r.get("turn_id") and app.agent.busy(sid)}


task_grants.register("chat", _live_chat_turns)
