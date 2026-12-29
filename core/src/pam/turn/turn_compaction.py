# 滚动压缩（逆向 C4，U13；docs/design/context-budget.md §7）：上下文 token 超过压缩阈值就把早前一段换成摘要。从 agent.py 拆出来，行数不再往 agent.py 上堆。
# 预算：按聊天模型（cfg.model_for("chat")）的生效窗口算（context_budget.budget_for）；计量用 context_budget.measure（真实回报 + 之后的估算）。
# 时机：回合收尾后 tokens > trigger 在后台按闲时档做（after_turn）；回合开头 tokens > hard 才同步做（before_turn）；
#       每步发请求前 tokens > trigger 且本轮输入之前有可压部分时同步压本轮之前的历史（before_step，由 agent.py 接入）。
# 切点：照 pi findCutPoint，从最新往前累加估算到 ≥ keep_recent，再往后找最近一条非隐藏用户发言；不拆工具交互、不切进本轮；找不到就不压。
# 并发：一个会话同一时刻只压一次（锁 + 后台单飞）；压缩区间是开始时量的快照，压缩中新来的消息不在里面；写库一个事务。
# 失败：不挡回合，发 DELTA_COMPACTION_DONE(failed)，下次照样尝试（不再有失败冷却和整步总时限，单次调用的超时由 llm_kinds 管）。
from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import logging
import sqlite3
import time
from typing import TYPE_CHECKING

from ..base import locale as i18n
from ..jobs import bg
from ..model import context_budget, model_gate
from ..model.llm import LLMError
from ..model.tokens import estimate_budget, estimate_rows_budget, estimate_text_budget
from ..runtime import shutdown
from ..store import ledger
from ..store import tables
from ..store.db import new_id, now
from ..store.events import DELTA_COMPACTION_DONE, DELTA_COMPACTION_STARTED
from ..base.turn_context import CURRENT_SESSION
from ..base.outcome import best_effort

if TYPE_CHECKING:
    from ..app import App
    from .agent import Agent

log = logging.getLogger("pam.agent")

TRIGGER_TURN_END = "turn_end"
TRIGGER_STEP = "step"
TRIGGER_TURN_START = "turn_start"
TRIGGER_MANUAL = "manual"
SUMMARY_PREFIX = "[早前对话摘要]\n"
COMPACT_PAGE_SIZE = 1000  # _compact_rows 每次 history 读多少行（明确有限，游标反向翻页）
CAS_CHUNK = 500  # 最终 CAS 核对 / 写事务里按 message_id 读回压片区间的分块大小（避开 SQLite 绑定参数上限）
FAILURE_BACKOFF_BASE_S = 30.0
FAILURE_BACKOFF_MAX_S = 600.0
FAILURE_CIRCUIT_THRESHOLD = 3
FAILURE_CIRCUIT_OPEN_S = 1800.0


async def _off_loop(fn, *args, **kwargs):
    """把同步的库读 / 哈希 / 预览放进工作线程，不阻塞事件循环（统一入口，便于集中治理）。"""
    return await bg.current().thread(functools.partial(fn, *args, **kwargs), kind="context_compaction", settle=True)


def _meta(row: dict) -> dict:
    try:
        return json.loads(row["meta"] or "{}") or {}
    except (ValueError, TypeError):
        return {}


def _table_columns(db, table: str) -> set[str]:
    return tables.columns_of(db, table)


def _range_digest(rows: list[dict]) -> str:
    """压缩区间的规范摘要（message_id / session_seq / role / content / tool_calls / tool_call_id / name / meta / compacted 全算）。
    摘要生成期间 forget 改了内容、删了行或改了 compacted，最终写事务里重算就会对不上，放弃这次摘要。"""
    canonical = []
    for row in sorted(rows, key=lambda r: str(r.get("message_id") or "")):
        canonical.append([
            str(row.get("message_id") or ""),
            int(row.get("session_seq") or 0),
            str(row.get("role") or ""),
            str(row.get("content") or ""),
            row.get("tool_calls"),
            row.get("tool_call_id"),
            row.get("name"),
            row.get("meta"),
            int(row.get("compacted") or 0),
        ])
    payload = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _read_range(c, old_ids: list[str]) -> list[dict]:
    """按 message_id 分块读回压缩区间的行（同一写事务或读事务连接 c）。"""
    rows: list[dict] = []
    for start in range(0, len(old_ids), CAS_CHUNK):
        part = old_ids[start:start + CAS_CHUNK]
        placeholders = ",".join("?" * len(part))
        rows.extend(dict(r) for r in c.execute(f"SELECT * FROM messages WHERE message_id IN ({placeholders})", part).fetchall())
    return rows


def _summary_created_at(last_at: float, after_at: float | None, first_seq: int | str | None) -> float:
    """摘要行的显示时间：落在压完的最后一条与保留区第一条之间；旧 schema 没有 session_seq（first_seq is None）时
    必须严格大于最后一条，否则同秒历史按 created_at/rowid 排序会把摘要排到保留行后面。"""
    summary_at = (last_at + after_at) / 2 if after_at is not None and after_at > last_at else last_at
    if first_seq is None:
        summary_at = max(summary_at, last_at + 1e-4)
    return summary_at


def _is_visible_user(row: dict) -> bool:
    return row["role"] == "user" and not _meta(row).get("hidden")


def find_cut_point(rows: list[dict], keep_recent_tokens: int, last_allowed_index: int) -> int | None:
    """pi findCutPoint：从最新往前累加每行估算，累计 ≥ keep_recent_tokens 时停下，再往后（往新的方向）找最近一条非隐藏用户发言当切点。
    切点 ≤ last_allowed_index（本轮输入的位置，不切进本轮）且 > 0；切点只落在用户发言处，所以工具交互不会被拆开。
    返回切点下标（rows[:cut] 进摘要）；全部历史都不到 keep_recent_tokens、或找不到合法切点时返回 None（不压）。"""
    accumulated_tokens = 0
    stop_index = None
    for index in range(len(rows) - 1, -1, -1):
        accumulated_tokens += estimate_rows_budget([rows[index]])
        if accumulated_tokens >= keep_recent_tokens:
            stop_index = index
            break
    if stop_index is None:
        return None
    for index in range(max(stop_index, 1), min(last_allowed_index, len(rows) - 1) + 1):
        if _is_visible_user(rows[index]):
            return index
    return None


class Compactor:
    def __init__(self, app: "App", agent: "Agent") -> None:
        self.app, self.agent = app, agent
        self.db, self.cfg, self.bus = agent.db, agent.cfg, agent.bus
        self._locks: dict[str, asyncio.Lock] = {}
        self._foreground: dict[str, int] = {}
        self._compacting: dict[str, asyncio.Task] = {}  # 正在后台压缩的会话（一个会话最多一个，回合收尾时发现还在跑就不重复起）
        self._fixed: dict[str, tuple[str, list | None]] = {}  # 每会话最近一次拼好的固定开销（系统提示 + 工具定义，T5 note_fixed 写入）
        self._fixed_model: dict[str, str] = {}  # 固定开销是用哪个模型窗口测的（换模型必须重测）
        self._models: dict[str, str] = {}  # 每会话当前回合实际路由到的模型（before_turn 写入，步前/收尾沿用）
        self._fixed_tokens_cache: dict[str, tuple[str, list | None, int]] = {}
        self._failures: dict[str, dict] = {}  # 会话 -> {count, until(monotonic)}：失败退避 / 熔断
        self._forget_pending: set[str] = set()  # 删除时若仍在压缩，最后一个写入者负责释放缓存

    def forget_session(self, sid: str) -> None:
        """会话删除或子任务结束后，不再保留它的提示词、工具定义和预算。"""
        if sid in self._compacting or sid in self._foreground:
            self._forget_pending.add(sid)
            return
        self._forget_pending.discard(sid)
        self._fixed.pop(sid, None)
        self._fixed_model.pop(sid, None)
        self._fixed_tokens_cache.pop(sid, None)
        self._models.pop(sid, None)
        self._failures.pop(sid, None)
        self._locks.pop(sid, None)
        self.agent.forget_fixed_preview(sid)
        context_budget.forget_fixed_tokens(self.db, sid)

    def _backoff_active(self, sid: str) -> bool:
        info = self._failures.get(sid)
        return bool(info and float(info.get("until") or 0.0) > time.monotonic())

    def _record_failure(self, sid: str) -> int:
        count = int((self._failures.get(sid) or {}).get("count") or 0) + 1
        delay = min(FAILURE_BACKOFF_MAX_S, FAILURE_BACKOFF_BASE_S * (2 ** min(count - 1, 10)))
        if count >= FAILURE_CIRCUIT_THRESHOLD:
            delay = max(delay, FAILURE_CIRCUIT_OPEN_S)
        self._failures[sid] = {"count": count, "until": time.monotonic() + delay}
        return count

    def _reset_failure(self, sid: str) -> None:
        self._failures.pop(sid, None)

    def _compact_rows(self, sid: str) -> list[dict]:
        """压缩看的历史：上次压缩之后还没压的全部（history 默认不带 compacted=1 的行），排着没轮到的话不算，
        且只取已完成回合（session_seq <= sessions.settled_turn_seq）；settled_turn_seq、waiting_ids、history 全在同一个
        db.snapshot() 里读，消除等待队列与历史两个快照交错的竞态。
        按明确有限的页大小反向游标翻页（before=上一页最早 message_id），页序最后合并，避免 history(limit=-1) 被 HISTORY_ALL 截断；
        waiting_ids 只过滤输出，不参与游标。"""
        with self.db.snapshot():
            waiting = self.agent.queue.waiting_ids(sid)
            settled = self._settled_seq(sid)
            pages: list[list[dict]] = []
            before: str | None = None
            while True:
                page = self.app.session_store.history(sid, limit=COMPACT_PAGE_SIZE, before=before)
                if not page:
                    break
                pages.append(page)
                if len(page) < COMPACT_PAGE_SIZE:
                    break
                next_before = page[0]["message_id"]
                if next_before == before:
                    raise RuntimeError("history 游标没有前进")
                before = next_before
        all_rows = [row for page in reversed(pages) for row in page if row["message_id"] not in waiting]
        rows = all_rows
        if settled is not None:
            kept = [row for row in rows if int(row.get("session_seq") or 0) <= settled]
            # 活跃摘要行是更早已完成历史的压缩结果：合成/老库水位还没推到它时也要让摘要收口路径看得到，
            # 否则「只剩超限旧摘要、没有新消息」的会话永远读不到任何可压行。
            if not any(_meta(r).get("compaction") for r in kept):
                older_summary = [r for r in rows if _meta(r).get("compaction")]
                if older_summary:
                    kept.extend(older_summary)
                    kept.sort(key=lambda r: (int(r.get("session_seq") or 0), str(r.get("created_at") or "")))
            rows = kept
        return rows

    def _settled_seq(self, sid: str) -> int | None:
        """已完成回合的最高 session_seq；表里还没有这列（T1 未落地 / 隔离替身）时返回 None（不过滤）。"""
        if "settled_turn_seq" not in _table_columns(self.db, "sessions"):
            return None
        row = self.db.one("SELECT settled_turn_seq FROM sessions WHERE session_id=?", (sid,))
        if row is None:
            return None
        return int(row["settled_turn_seq"] or 0)

    def _model(self) -> str:
        return self.cfg.model_for("chat")

    def _resolve_model(self, sid: str | None = None, model: str | None = None) -> str:  # default-ok: None = 使用本会话 / 当前配置的默认 chat 模型
        """本轮实际路由模型：显式传 > 本会话本回合已选定模型 > 默认 chat 模型。"""
        if model:
            return model
        if sid and self._models.get(sid):
            return self._models[sid]
        return self._model()

    def budget(self, model: str | None = None) -> context_budget.ContextBudget:  # default-ok: None = 使用本会话 / 当前配置的默认 chat 模型
        model = self._resolve_model(None, model)
        llm = getattr(self.app, "llm", None)
        learned_lookup = getattr(llm, "learned_ctx", None)
        learned = learned_lookup(model) if callable(learned_lookup) else None
        return context_budget.budget_for(self.cfg, model, learned)

    def _last_compacted_at(self, sid: str) -> float | None:
        row = self.db.one("SELECT MAX(created_at) AS t FROM compactions WHERE session_id=?", (sid,))
        return row["t"] if row else None

    def note_fixed(self, sid: str, system: str, tools: list | None = None, model: str | None = None) -> None:  # default-ok: None = 只缓存固定开销，不改本会话已选模型
        """缓存这个会话最近一次拼好的固定开销（系统提示 + 工具定义），压缩计量时一并算进去。"""
        stored_system = system or ""
        stored_tools = list(tools) if tools is not None else None
        self._fixed[sid] = (stored_system, stored_tools)
        if model:
            self._fixed_model[sid] = model
        tokens = self._fixed_tokens(stored_system, stored_tools)
        self._fixed_tokens_cache[sid] = (stored_system, stored_tools, tokens)
        context_budget.remember_fixed_tokens(self.db, sid, tokens)

    def _fixed_context(self, sid: str, system: str | None, tools: list | None, model: str | None = None) -> tuple[str, list | None]:  # default-ok: None = 使用本会话 / 当前配置的默认 chat 模型
        """解析固定开销：显式传入 > 本会话缓存 > T5 的纯预览接口；都没有时为空（不静默认有）。"""
        model = self._resolve_model(sid, model)
        cached = self._fixed.get(sid) if self._fixed_model.get(sid) in (None, model) else None
        if system is not None or tools is not None:
            if system is None:
                system = cached[0] if cached else ""
            if tools is None and cached is not None:
                tools = cached[1]
            return system or "", tools
        if cached is not None:
            return cached
        preview = getattr(self.agent, "preview_fixed_overhead", None)
        if callable(preview):
            with best_effort("预览固定开销失败不能挡压缩；退化为只算历史", log):
                try:
                    preview_system, preview_tools = preview(sid, model=model)
                except TypeError:  # 旧树 preview_fixed_overhead 没有 model 形参
                    preview_system, preview_tools = preview(sid)
                # 工作线程返回时可能已换轮。预览只用于本次计量，实际提示词由 note_fixed 登记。
                return preview_system or "", preview_tools
        return "", None

    def _fixed_tokens(self, system: str | None, tools: list | None) -> int:
        if not system and not tools:
            return 0
        return context_budget.measure([], system=system or "", tools=tools).tokens

    def _fixed_tokens_for(self, sid: str, system: str | None, tools: list | None) -> int:
        """压缩只读当前轮的固定开销，旧快照的重算结果不能写回 /status。"""
        cached = self._fixed_tokens_cache.get(sid)
        if cached is not None and cached[0] is system and cached[1] is tools:
            return cached[2]
        return self._fixed_tokens(system, tools)

    def _read_range_current(self, old_ids: list[str]) -> list[dict]:
        """在同一份快照里读回压缩区间（flush 之前再看一眼 forbid/privacy 有没有动过区间）。"""
        with self.db.snapshot():
            rows: list[dict] = []
            for start in range(0, len(old_ids), CAS_CHUNK):
                part = old_ids[start:start + CAS_CHUNK]
                placeholders = ",".join("?" * len(part))
                rows.extend(self.db.all(f"SELECT * FROM messages WHERE message_id IN ({placeholders})", part))
            return rows

    def _privacy_scope(self):
        from ..mem import privacy_scope

        return privacy_scope.load(self.app)

    def measure(self, sid: str, rows: list[dict], *, system: str | None = None, tools: list | None = None,
                trigger: str | None = None, turn_input_id: str | None = None,  # default-ok: 没有对应输入时不计本轮临时上下文
                model: str | None = None) -> int:  # default-ok: None = 使用本会话 / 当前配置的默认 chat 模型
        """自动触发用未裁剪历史与有效单次用量的较大值。手动压缩和完成事件仍报当前用量。"""
        model = self._resolve_model(sid, model)
        fixed_system, fixed_tools = self._fixed_context(sid, system, tools, model=model)
        compacted_at = self._last_compacted_at(sid)
        if compacted_at:
            rows = [self._without_usage(r) if float(r.get("created_at") or 0) < compacted_at else r for r in rows]
        fixed = estimate_budget([{"role": "system", "content": fixed_system}] if fixed_system else [], fixed_tools)
        usage = context_budget.measure(rows, fixed_tokens=fixed, model=model, cfg=self.cfg)
        # context_fit 只从请求副本移除旧工具组，服务商回报不含这些组。每次拿锁后也按当下的
        # 已完成历史重算，不把压缩前的高水位带到下一轮。纯文本超硬限会明确报 too_long。
        if trigger in (TRIGGER_STEP, TRIGGER_TURN_END) or (
                trigger == TRIGGER_TURN_START and any(r.get("tool_calls") for r in rows)):
            estimate = usage.tokens if usage.source == "estimate" else fixed + estimate_rows_budget(rows)
            # 本轮注入的记忆等不写入消息表，只计同一条输入的装配，避免把并发回合或上一轮算进来。
            if turn_input_id:
                mid, assembly = self.agent.prompt.get_last_assembly(sid)
                if mid == turn_input_id and assembly is not None:
                    estimate += estimate_text_budget(assembly.turn_text)
            return max(usage.tokens, estimate)
        return usage.tokens

    async def _previous_summary_over_cap(self, rows: list[dict]) -> bool:
        """仅剩历史摘要时也检查摘要本身是否超过硬上限 S_max（旧巨型摘要需要触发专门的分段再压缩收口）。"""
        from . import compaction_summary

        previous, _ = compaction_summary.previous_summary_of(rows)
        if not previous:
            return False
        getter = getattr(compaction_summary, "summary_tokens_cap", None)
        cap = await getter(self.app) if callable(getter) else int(getattr(compaction_summary, "MAX_SUMMARY_TOKENS", 8192))
        return estimate_text_budget(previous) > cap

    @staticmethod
    def _without_usage(row: dict) -> dict:
        meta = _meta(row)
        if "usage" not in meta:
            return row
        meta.pop("usage")
        return {**row, "meta": json.dumps(meta, ensure_ascii=False)}

    async def before_turn(self, sid: str, *, system: str | None = None, tools: list | None = None,
                          model: str | None = None) -> None:  # default-ok: None = 使用本会话 / 当前配置的默认 chat 模型
        """回合开头：只有上下文已经超过发请求的硬上限（budget.hard）才同步压；其余不等它，用户的话先入库先开轮。"""
        self._forget_pending.discard(sid)  # 子任务已续跑，旧压缩收尾不能清掉新一轮的提示词。
        if model:
            self._models[sid] = model
        model = self._resolve_model(sid, model)
        if self._backoff_active(sid):
            return
        rows = await _off_loop(self._compact_rows, sid)
        if not rows:
            return
        over_summary = await self._previous_summary_over_cap(rows)
        budget = await _off_loop(self.budget, model)
        if not over_summary and await _off_loop(self.measure, sid, rows, system=system, tools=tools, model=model,
                                                trigger=TRIGGER_TURN_START) <= budget.hard:
            return
        try:  # 用户的话在这之前已入库（queue_input）：压缩模型报错这句话也不丢，这一轮照常往下走（超长的由 _fit 裁）
            await self.run(sid, False, False, trigger=TRIGGER_TURN_START, system=system, tools=tools, model=model)
        except Exception:
            log.exception("compaction failed (session=%s)，这一轮不压缩", sid)
            self.bus.emit(DELTA_COMPACTION_DONE, {"session_id": sid, "compacted": 0, "error": True, "trigger": TRIGGER_TURN_START})

    async def before_step(self, sid: str, uid: str, *, system: str | None = None, tools: list | None = None,
                          model: str | None = None) -> dict | None:  # default-ok: None = 使用本会话 / 当前配置的默认 chat 模型
        """每步发请求前（agent.py 接入）：tokens > trigger 且已完成回合里还有可压部分时，同步压本轮输入之前的历史；本轮自己的工具交互不动。
        不再要求 uid 一定在可压历史里：当前回合的消息本来就在 settled_turn_seq 之外，未完成回合不进压缩范围。
        返回压缩结果（同 run）；没压返回 None。失败不抛（发 DELTA_COMPACTION_DONE failed），这一步照常发请求（超长的由 _fit 兜底）。"""
        if self._backoff_active(sid):
            return None
        model = self._resolve_model(sid, model)
        rows = await _off_loop(self._compact_rows, sid)
        if not rows:
            return None
        over_summary = await self._previous_summary_over_cap(rows)
        if not over_summary and not await _off_loop(self._has_fresh_rows, rows):
            return None
        budget = await _off_loop(self.budget, model)
        if not over_summary and await _off_loop(self.measure, sid, rows, system=system, tools=tools, model=model,
                                                trigger=TRIGGER_STEP, turn_input_id=uid) <= budget.trigger:
            return None
        try:
            return await self.run(sid, False, False, trigger=TRIGGER_STEP, turn_input_id=uid, system=system, tools=tools, model=model)
        except Exception:
            log.exception("step compaction failed (session=%s)", sid)
            self.bus.emit(DELTA_COMPACTION_DONE, {"session_id": sid, "compacted": 0, "error": True, "trigger": TRIGGER_STEP})
            return None

    def after_turn(self, sid: str, *, system: str | None = None, tools: list | None = None, turn_input_id: str | None = None, model: str | None = None) -> None:  # default-ok: None = 收尾时没有要保护的本轮输入（按已完成回合切点；正式回合收尾显式传 input_id）
        """回合收尾：tokens 超过压缩阈值（budget.trigger）就在后台压（闲时档，不挡用户下一句话）。压缩中又来的消息不在这次要压的区间里，不会丢。"""
        model = self._resolve_model(sid, model)
        fixed = self._fixed.get(sid)  # note_fixed 每次都换一个新元组，同模型换提示词也能识别。
        running = self._compacting.get(sid)
        if (running and not running.done()) or shutdown.stopping():
            return
        if self._backoff_active(sid):
            return

        async def run() -> None:
            failures_before = int((self._failures.get(sid) or {}).get("count") or 0)
            try:
                if shutdown.stopping():
                    return
                rows = await _off_loop(self._compact_rows, sid)
                budget = await _off_loop(self.budget, model)
                tokens_before = await _off_loop(self.measure, sid, rows, system=system, tools=tools, model=model,
                                                trigger=TRIGGER_TURN_END, turn_input_id=turn_input_id)
                over_summary = await self._previous_summary_over_cap(rows)
                if tokens_before <= budget.trigger and not over_summary:
                    return
                if self._fixed.get(sid) is not fixed:
                    return
                await self.run(sid, False, True, trigger=TRIGGER_TURN_END, system=system, tools=tools, turn_input_id=turn_input_id, model=model)
            except Exception as exc:  # _compact 自己吞模型错误；这里兜别的（库错误等），后台任务不能把异常抛成未处理
                if isinstance(exc, RuntimeError) and ("Executor shutdown" in str(exc) or "Event loop is closed" in str(exc)):
                    return  # 测试 / 关停时事件循环已开始收尾
                log.exception("background compaction failed (session=%s)", sid)
                if int((self._failures.get(sid) or {}).get("count") or 0) == failures_before:
                    self._record_failure(sid)
                self.bus.emit(DELTA_COMPACTION_DONE, {"session_id": sid, "compacted": 0, "error": True, "trigger": TRIGGER_TURN_END})

        def finished(task: asyncio.Task) -> None:
            if self._compacting.get(sid) is task:
                del self._compacting[sid]
                if sid in self._forget_pending:
                    self.forget_session(sid)

        try:
            task = bg.spawn(run(), name=f"agent.compact:{sid}")
            self._compacting[sid] = task
            task.add_done_callback(finished)
        except RuntimeError:  # 没有事件循环（同步路径 / 关停中）：不压，下个回合收尾再来
            pass

    async def run(self, sid: str, force: bool, background: bool, *, trigger: str | None = None, turn_input_id: str | None = None,
                  system: str | None = None, tools: list | None = None, model: str | None = None) -> dict | None:  # default-ok: None = 使用本会话 / 当前配置的默认 chat 模型
        """trigger 不给时按场景推断：force → manual，后台 → turn_end，其余 → turn_start。超限兜底传 "overflow"。"""
        fixed = self._fixed.get(sid)
        if trigger is None:
            trigger = TRIGGER_MANUAL if force else TRIGGER_TURN_END if background else TRIGGER_TURN_START
        lock = self._locks.setdefault(sid, asyncio.Lock())
        # 手动 /compact 走 run_turn 的斜杠路径，没有占住可见回合，但用户在等它完成；和前台的 before_turn
        # 一样按「有人在等的压缩」处理，让模型门把它从闲时档抬到交办档（有当面竞争时到当面档），
        # 不被后台 memory.consolidate / goal.history 等闲时或目标档调用堵在门后。
        foreground = not background and (trigger == TRIGGER_MANUAL or self.agent.visible_busy(sid))
        if foreground:
            self._foreground[sid] = self._foreground.get(sid, 0) + 1
        try:
            async with lock:  # 串行：等到锁时历史可能已被别处压过，下面重新量
                if not force and self._backoff_active(sid):
                    return None
                model = self._resolve_model(sid, model)
                if background:
                    # 旧轮甚至可能在新轮登记提示词之后才调度。后台只读快照，不接管当前轮。
                    if self._models.get(sid, model) != model or self._fixed.get(sid) is not fixed:
                        return None
                    if fixed and ((system is not None and system != fixed[0]) or (tools is not None and tools != fixed[1])):
                        return None
                else:
                    self._models[sid] = model
                    current = self._fixed.get(sid)
                    if system is not None or tools is not None or current is None or self._fixed_model.get(sid) not in (None, model):
                        # 冷启动直接 /compact 也要给 /status 登记固定开销。预览期间可能又换了回合。
                        system, tools = await _off_loop(self._fixed_context, sid, system, tools, model=model)
                        if self._fixed.get(sid) is current and self._models.get(sid) == model:
                            self.note_fixed(sid, system, tools, model=model)
                try:
                    result = await self._compact(sid, force, background, trigger, turn_input_id, system=system, tools=tools, model=model)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    self._record_failure(sid)
                    raise
                if isinstance(result, dict):
                    if result.get("compacted"):
                        self._reset_failure(sid)
                    elif (result.get("failed") or result.get("error")) and not result.get("aborted"):
                        self._record_failure(sid)
                elif result is None:
                    self._reset_failure(sid)
                return result
        finally:
            if foreground:
                self._foreground[sid] -= 1
                if not self._foreground[sid]:
                    del self._foreground[sid]
                    if sid in self._forget_pending:
                        self.forget_session(sid)

    @staticmethod
    def _has_fresh_rows(rows: list[dict]) -> bool:
        """有上一次摘要以外的内容可压（只剩摘要再压只是拿摘要压摘要，白花 flush + 摘要两次模型调用）。"""
        return any(not _meta(r).get("compaction") for r in rows)

    def _choose_cut(self, rows: list[dict], force: bool, turn_input_id: str | None, budget: context_budget.ContextBudget) -> int | None:
        if force and turn_input_id is not None:
            # 本轮可能已有补充指示，最后一条 user 不一定是本轮起点；强制压（超限兜底 overflow）
            # 把当前轮之前的已完成历史整段压掉，与 turn_input_id 落在 rows 内时的 return idx 语义一致。
            idx = next((i for i, row in enumerate(rows) if row["message_id"] == turn_input_id), None)
            return idx if idx is not None else len(rows)
        visible_user_indexes = [i for i, r in enumerate(rows) if _is_visible_user(r)]
        if force:  # /compact 等：压到最后一条用户发言前
            return visible_user_indexes[-1] if visible_user_indexes else len(rows)
        if turn_input_id is not None:  # 步前压：本轮输入之前都可以压；切点只圈到已有摘要或找不到时切到边界
            input_index = next((i for i, r in enumerate(rows) if r["message_id"] == turn_input_id), None)
            if input_index is None:  # 当前回合在 settled_turn_seq 之外：按 keep_recent 找切点，无新内容则整段压已完成历史
                cut = find_cut_point(rows, budget.keep_recent, len(rows) - 1)
                return cut if (cut and self._has_fresh_rows(rows[:cut])) else len(rows)
            if not input_index:
                return None
            cut = find_cut_point(rows, budget.keep_recent, input_index)
            return cut if (cut and self._has_fresh_rows(rows[:cut])) else input_index
        if not visible_user_indexes:
            return None
        return find_cut_point(rows, budget.keep_recent, visible_user_indexes[-1])

    def _effective_keep_recent(self, budget: context_budget.ContextBudget, system: str | None, tools: list | None, *,
                               fixed_tokens: int | None = None) -> int:
        """按实测固定开销收紧 keep_recent：固定提示词 + 工具 + 摘要预留 + 保留原文必须装进 trigger，否则刚压完又超。
        固定开销已经吃满 trigger - summary_reserve 时由 _compact 直接跳过历史压缩（fixed_over_budget），不留 256 假 floor。"""
        summary_reserve = int(getattr(budget, "summary_reserve", 0) or 0)
        fixed_cap = int(getattr(budget, "fixed_cap", 0) or 0)
        keep_recent = int(budget.keep_recent)
        if not (summary_reserve or fixed_cap):
            return keep_recent  # 测试 / 自定义预算（没有比例预算的摘要预留与固定额度）不二次改 keep_recent
        if fixed_tokens is None:
            fixed_tokens = self._fixed_tokens(system, tools)
        room = int(budget.trigger) - int(fixed_tokens) - summary_reserve
        floor = min(256, max(0, room))
        return max(floor, min(keep_recent, room)) if room > 0 else floor

    async def _compact(self, sid: str, force: bool, background: bool, trigger: str, turn_input_id: str | None, *,
                       system: str | None = None, tools: list | None = None, model: str | None = None) -> dict | None:  # default-ok: None = 使用本会话 / 当前配置的默认 chat 模型
        model = self._resolve_model(sid, model)
        rows = await _off_loop(self._compact_rows, sid)
        budget = await _off_loop(self.budget, model)
        tokens_before = await _off_loop(self.measure, sid, rows, system=system, tools=tools, model=model,
                                        trigger=trigger, turn_input_id=turn_input_id)
        over_summary = await self._previous_summary_over_cap(rows) if rows else False
        threshold = budget.hard if trigger == TRIGGER_TURN_START else budget.trigger
        if not force and not over_summary and tokens_before <= threshold:
            return None
        # 仅剩超限旧摘要且没有新消息：不进普通历史压缩（没有切点、也没有可 flush 的新原文），
        # 直接走专门的分段再压缩收口，跳过长期记忆 flush，同一事务更新摘要消息 / sessions.summary / compactions.summary_text。
        if over_summary and rows and not await _off_loop(self._has_fresh_rows, rows):
            active = next((r for r in reversed(rows) if _meta(r).get("compaction")), None)
            if active is not None:
                return await self._recompact_summary_only(sid, active, tokens_before, trigger, system=system, tools=tools, model=model)
        fixed_system, fixed_tools = await _off_loop(self._fixed_context, sid, system, tools, model=model)
        fixed_tokens = await _off_loop(self._fixed_tokens_for, sid, fixed_system, fixed_tools)
        summary_reserve = int(getattr(budget, "summary_reserve", 0) or 0)
        fixed_cap = int(getattr(budget, "fixed_cap", 0) or 0)
        # 固定开销已经占满 trigger - summary_reserve：压历史不可能回到阈值内，跳过（交给小窗口提示词 / 工具裁剪），
        # 返回明确原因，不再每轮空转一次 flush + 摘要。
        if (summary_reserve or fixed_cap) and fixed_tokens >= int(budget.trigger) - summary_reserve:
            fixed_failed = {"session_id": sid, "compacted": 0, "tokens_before": tokens_before, "tokens_after": tokens_before,
                            "trigger": trigger, "failed": True, "reason": "fixed_over_budget",
                            "fixed_tokens": fixed_tokens, "fixed_cap": fixed_cap, "summary_reserve": summary_reserve}
            log.warning("compaction %s skipped: fixed overhead %d >= trigger %d - summary_reserve %d",
                        sid, fixed_tokens, budget.trigger, summary_reserve)
            self.bus.emit(DELTA_COMPACTION_DONE, fixed_failed)
            return fixed_failed
        effective_budget = context_budget.ContextBudget(
            window=budget.window, reserve=budget.reserve, trigger=budget.trigger, hard=budget.hard, input_max=budget.input_max,
            keep_recent=await _off_loop(self._effective_keep_recent, budget, fixed_system, fixed_tools, fixed_tokens=fixed_tokens),
            summary_reserve=getattr(budget, "summary_reserve", 0), fixed_cap=getattr(budget, "fixed_cap", 0),
        )
        cut = await _off_loop(self._choose_cut, rows, force, turn_input_id, effective_budget)
        if not cut:
            return None
        old = rows[:cut]
        if not await _off_loop(self._has_fresh_rows, old):
            return None
        # 摘要按边界起始 session_seq 排序（同秒消息不再靠 created_at + 1e-4 猜位置）；created_at 只用于显示。
        first_seq = old[0].get("session_seq")
        last_seq = old[-1].get("session_seq")
        last_at = float(old[-1].get("created_at") or 0)
        after_at = float(rows[cut].get("created_at") or 0) if cut < len(rows) else None
        summary_at = _summary_created_at(last_at, after_at, first_seq)
        old_ids = [str(r["message_id"]) for r in old]
        old_digest = await _off_loop(_range_digest, old)
        from . import compaction_summary
        from ..ingest.uploads import describe

        lang = i18n.effective(self.app)
        not_done = {"session_id": sid, "compacted": 0, "tokens_before": tokens_before, "tokens_after": tokens_before, "trigger": trigger}
        try:
            scope = await _off_loop(self._privacy_scope)
            privacy_fp = await _off_loop(scope.fingerprint)
        except (RuntimeError, sqlite3.DatabaseError, OSError, ValueError, TypeError, AttributeError, KeyError) as error:
            log.warning("compaction %s privacy scope unavailable: %r", sid, error)
            failed = {**not_done, "failed": True, "reason": "privacy_unavailable"}
            self.bus.emit(DELTA_COMPACTION_DONE, failed)
            return failed

        def _prepare_items():
            previous, fresh_rows = compaction_summary.previous_summary_of(old)
            serialized = compaction_summary.serialize_rows(fresh_rows, lang, describe)
            return previous, [text for text in (scope.sanitize_text(item) for item in serialized) if text]

        previous_summary, items = await _off_loop(_prepare_items)
        if not items:
            log.info("compaction %s skipped: no serializable content after privacy scope (messages=%d)", sid, len(old))
            return None
        transcript = "\n".join(items)
        self.bus.emit(DELTA_COMPACTION_STARTED, {"session_id": sid, "messages": len(old), "tokens_before": tokens_before, "trigger": trigger})
        outcome = {}
        done_sent = False

        def emit_done(payload: dict) -> None:
            nonlocal done_sent
            if done_sent:
                return
            done_sent = True
            self.bus.emit(DELTA_COMPACTION_DONE, payload)

        try:
            token = CURRENT_SESSION.set(sid)
            try:
                # 前台回合在等这两次调用，不能反过来让它们排队等该回合结束。
                with model_gate.compaction_scope(waited=lambda: sid in self._foreground):
                    # flush 之前再核一次：区间被删改，或者隐私范围（forget 禁用词 / 屏蔽目录）变了，就不能把旧 transcript
                    # 写进长期记忆或发给摘要模型；提前放弃，别等模型跑完才在 CAS 里发现。
                    current_rows = await _off_loop(self._read_range_current, old_ids)
                    if len(current_rows) != len(old_ids) or await _off_loop(_range_digest, current_rows) != old_digest:
                        aborted = {**not_done, "failed": True, "aborted": True, "reason": "range_changed"}
                        log.warning("compaction %s range changed before flush, aborted (messages=%d)", sid, len(old))
                        emit_done(aborted)
                        return aborted
                    if await _off_loop(lambda: self._privacy_scope().fingerprint()) != privacy_fp:
                        aborted = {**not_done, "failed": True, "aborted": True, "reason": "range_changed"}
                        log.warning("compaction %s privacy scope changed before flush, aborted (messages=%d)", sid, len(old))
                        emit_done(aborted)
                        return aborted
                    flushed = await self.app.hybrid.flush_memory(transcript, sid)  # hybrid 下只由云端维护长期记忆
                    with ledger.scope(session_id=sid):
                        # flush 期间也可能被 forget / 隐私策略变更：发给摘要模型前再核一次，别把旧 transcript 送进摘要。
                        after_flush = await _off_loop(self._read_range_current, old_ids)
                        if (len(after_flush) != len(old_ids)
                                or await _off_loop(_range_digest, after_flush) != old_digest
                                or await _off_loop(lambda: self._privacy_scope().fingerprint()) != privacy_fp):
                            aborted = {**not_done, "failed": True, "aborted": True, "reason": "range_changed"}
                            log.warning("compaction %s range/privacy changed during flush, aborted (messages=%d)", sid, len(old))
                            emit_done(aborted)
                            return aborted
                        summary = (await compaction_summary.summarize(self.app, items, previous_summary, lang=lang) or "").strip()
                if not summary:
                    raise LLMError("压缩摘要是空的")
            finally:
                CURRENT_SESSION.reset(token)

            summary_model = await _off_loop(self._summary_model)
            compaction_id = new_id("cmp")
            commit = functools.partial(self._commit_summary, sid, old, old_ids, old_digest, summary, summary_model,
                                       compaction_id, summary_at, first_seq, last_seq, flushed, not_done)
            info = {"session_id": sid, "compacted": len(old), "summary_chars": len(summary), "flushed": flushed,
                    "model": summary_model, "tokens_before": tokens_before, "trigger": trigger}
            await _off_loop(self._commit_and_measure, commit, outcome, info, system, tools, model)
            if outcome.get("aborted"):
                log.warning("compaction %s range changed during summary, aborted (messages=%d)", sid, len(old))
            elif not ((background or turn_input_id is not None) and self.agent.busy(sid)):  # 步骤内压缩保留本轮刚加载的工具组
                await _off_loop(self.agent.prompt.unload_idle_groups, sid, rows[cut:])
            emit_done(outcome)
            return outcome
        except asyncio.CancelledError:
            emit_done(outcome or {**not_done, "cancelled": True})
            raise
        except Exception as error:  # noqa: BLE001  压缩没成功（模型连不上、超时、空摘要、输出被截断）：历史原样留着，这一轮照常回（G-D31-23）；上下文由 _fit 兜底，下次照样再试
            log.warning("compaction %s failed: %r", sid, error)
            failed = outcome or {**not_done, "failed": True}
            emit_done(failed)  # 端上收起「整理中」
            return failed
        finally:
            if not done_sent:
                emit_done({**not_done, "failed": True})

    def _commit_and_measure(self, commit, outcome: dict, info: dict, system, tools, model) -> None:
        """_off_loop 等已开工的线程结束才抛取消。把实际提交结果留给取消分支，读回计量在写锁外完成。"""
        aborted, compaction_id = commit()
        if aborted is not None:
            outcome.update(aborted)
            return
        outcome.update(info, compaction_id=compaction_id)
        sid = info["session_id"]
        outcome["tokens_after"] = self.measure(sid, self._compact_rows(sid), system=system, tools=tools, model=model)

    def _commit_recompact_summary(self, sid: str, summary_mid: str, old_digest: str, old_content: str, summary: str,
                                  summary_model: str, compaction_id: str, active: dict, not_done: dict) -> tuple[dict | None, str]:
        """超限旧摘要再压缩的入库事务：CAS 核对活跃摘要行未变，然后同一事务同时更新
        活跃摘要消息正文、sessions.summary、compactions.summary_text（不新建摘要消息、不 flush）。"""
        with self.db.write() as c:
            row = c.execute("SELECT * FROM messages WHERE message_id=?", (summary_mid,)).fetchone()
            current = dict(row) if row is not None else None
            if (current is None or str(current.get("content") or "") != old_content
                    or _range_digest([current]) != old_digest or not _meta(current).get("compaction")):
                return {**not_done, "failed": True, "aborted": True, "reason": "range_changed"}, compaction_id
            c.execute("UPDATE messages SET content=? WHERE message_id=?", (SUMMARY_PREFIX + summary, summary_mid))
            c.execute("UPDATE sessions SET summary=? WHERE session_id=?", (summary, sid))
            self.db.kv_set_tx(c, f"compacted:{sid}", "1")
            crow = c.execute(
                "SELECT compaction_id FROM compactions WHERE session_id=? AND summary_message_id=? "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1", (sid, summary_mid)).fetchone()
            if crow is not None:
                cid = str(crow[0])
                c.execute("UPDATE compactions SET summary_text=?, model=? WHERE compaction_id=?", (summary, summary_model, cid))
                return None, cid
            # 极老/合成会话没有 compactions 记录：补一行指向活跃摘要，保持三处一致。
            row_dict = dict(compaction_id=compaction_id, session_id=sid, first_message_id=summary_mid, last_message_id=summary_mid,
                            replaced=1, summary_message_id=summary_mid, summary_text=summary, flushed=0,
                            model=summary_model, created_at=now())
            seq = active.get("session_seq")
            if seq is not None:
                row_dict["first_seq"] = int(seq)
                row_dict["last_seq"] = int(seq)
            self.app.session_store.compaction_add(row_dict, c=c)
            return None, compaction_id

    async def _recompact_summary_only(self, sid: str, active: dict, tokens_before: int, trigger: str, *,
                                      system: str | None = None, tools: list | None = None,
                                      model: str | None = None) -> dict | None:  # default-ok: None = 使用本会话 / 当前配置的默认 chat 模型
        """仅剩超限旧摘要（无新消息）的专门收口路径：分段再压缩 + 三处同步更新 + 不重复 flush。"""
        from . import compaction_summary

        previous, _ = compaction_summary.previous_summary_of([active])
        if not previous:
            return None
        summary_mid = str(active["message_id"])
        old_content = str(active.get("content") or "")
        old_digest = await _off_loop(_range_digest, [active])
        lang = i18n.effective(self.app)
        not_done = {"session_id": sid, "compacted": 0, "tokens_before": tokens_before, "tokens_after": tokens_before, "trigger": trigger}
        try:
            scope = await _off_loop(self._privacy_scope)
            privacy_fp = await _off_loop(scope.fingerprint)
            previous = (await _off_loop(scope.sanitize_text, previous) or "").strip()
        except (RuntimeError, sqlite3.DatabaseError, OSError, ValueError, TypeError, AttributeError, KeyError) as error:
            log.warning("summary recompact %s privacy scope unavailable: %r", sid, error)
            failed = {**not_done, "failed": True, "reason": "privacy_unavailable"}
            self.bus.emit(DELTA_COMPACTION_DONE, failed)
            return failed
        if not previous:
            return None
        self.bus.emit(DELTA_COMPACTION_STARTED, {"session_id": sid, "messages": 1, "tokens_before": tokens_before,
                                                 "trigger": trigger, "mode": "summary_recompact"})
        outcome = {}
        done_sent = False

        def emit_done(payload: dict) -> None:
            nonlocal done_sent
            if done_sent:
                return
            done_sent = True
            self.bus.emit(DELTA_COMPACTION_DONE, payload)

        try:
            token = CURRENT_SESSION.set(sid)
            try:
                with model_gate.compaction_scope(waited=lambda: sid in self._foreground):
                    current_rows = await _off_loop(self._read_range_current, [summary_mid])
                    if (len(current_rows) != 1 or await _off_loop(_range_digest, current_rows) != old_digest
                            or await _off_loop(lambda: self._privacy_scope().fingerprint()) != privacy_fp):
                        aborted = {**not_done, "failed": True, "aborted": True, "reason": "range_changed"}
                        log.warning("summary recompact %s range/privacy changed before summarize, aborted", sid)
                        emit_done(aborted)
                        return aborted
                    shrink = getattr(compaction_summary, "recompact_summary", None)
                    if callable(shrink):
                        summary = (await shrink(self.app, previous, lang=lang) or "").strip()
                    else:  # 隔离测试替身只实现 summarize 时退回同一压缩入口
                        summary = (await compaction_summary.summarize(self.app, [previous], None, lang=lang) or "").strip()
                if not summary:
                    raise LLMError("压缩摘要是空的")
            finally:
                CURRENT_SESSION.reset(token)
            summary_model = await _off_loop(self._summary_model)
            commit = functools.partial(self._commit_recompact_summary, sid, summary_mid, old_digest, old_content,
                                       summary, summary_model, new_id("cmp"), active, not_done)
            info = {"session_id": sid, "compacted": 1, "summary_chars": len(summary), "flushed": False,
                    "model": summary_model, "tokens_before": tokens_before, "trigger": trigger, "mode": "summary_recompact"}
            await _off_loop(self._commit_and_measure, commit, outcome, info, system, tools, model)
            if outcome.get("aborted"):
                log.warning("summary recompact %s range changed during summary, aborted", sid)
            emit_done(outcome)
            return outcome
        except asyncio.CancelledError:
            emit_done(outcome or {**not_done, "cancelled": True})
            raise
        except (LLMError, sqlite3.DatabaseError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as error:
            log.warning("summary recompact %s failed: %r", sid, error)
            failed = outcome or {**not_done, "failed": True}
            emit_done(failed)
            return failed
        finally:
            if not done_sent:
                emit_done({**not_done, "failed": True})

    def _commit_summary(self, sid: str, old: list[dict], old_ids: list[str], old_digest: str, summary: str, summary_model: str,
                        compaction_id: str, summary_at: float, first_seq, last_seq, flushed, not_done: dict) -> tuple[dict | None, str]:
        """在线程里跑摘要入库事务（含 CAS 的 SELECT * / SHA / 写库），避免长历史阻塞事件循环。"""
        aborted: dict | None = None
        with self.db.write() as c:  # 摘要入库和旧消息标记同一个事务：后台压缩时回合可能正在读历史，不能看到「摘要和原文都在」的中间状态
            # CAS：摘要等待模型期间 forget 可能删/改/清掉压缩区间里的消息。重新读回这些行核对条数与规范摘要，
            # 任何变化都放弃这次摘要（不插摘要、不标 compacted、不记 compaction），避免把已忘内容重新写回摘要。
            current_rows = _read_range(c, old_ids)
            current_digest = _range_digest(current_rows)
            unchanged = (len(current_rows) == len(old_ids) and current_digest == old_digest
                         and all(not int(r.get("compacted") or 0) for r in current_rows))
            if not unchanged:
                aborted = {**not_done, "failed": True, "aborted": True, "reason": "range_changed"}
            else:
                summary_message_id = self.app.session_store.add_message(sid, "user", SUMMARY_PREFIX + summary, meta={"hidden": True, "compaction": True},
                                                                        created_at=summary_at, session_seq=first_seq, c=c)
                self.app.session_store.message_patch_many(old_ids, compacted=1, c=c)
                self.app.session_store.session_patch(sid, summary=summary, c=c)
                row = dict(compaction_id=compaction_id, session_id=sid, first_message_id=old[0]["message_id"], last_message_id=old[-1]["message_id"],
                           replaced=len(old), summary_message_id=summary_message_id, summary_text=summary, flushed=flushed,
                           model=summary_model, created_at=now())
                if first_seq is not None:
                    row["first_seq"] = int(first_seq)
                if last_seq is not None:
                    row["last_seq"] = int(last_seq)
                self.app.session_store.compaction_add(row, c=c)
                self.db.kv_set_tx(c, f"compacted:{sid}", "1")
        return aborted, compaction_id

    def _summary_model(self) -> str:
        from ..model.llm_kinds import kind_cfg

        return kind_cfg(self.app, "chat.compaction").model or self.cfg.model_for("compaction")
