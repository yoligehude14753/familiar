# 滚动压缩（逆向 C4，U13；docs/design/context-budget.md §7）：上下文 token 超过压缩阈值就把早前一段换成摘要。从 agent.py 拆出来，行数不再往 agent.py 上堆。
# 预算：按聊天模型（cfg.model_for("chat")）的生效窗口算（context_budget.budget_for）；计量用 context_budget.measure（真实回报 + 之后的估算）。
# 时机：回合收尾后 tokens > trigger 在后台按闲时档做（after_turn）；回合开头 tokens > hard 才同步做（before_turn）；
#       每步发请求前 tokens > trigger 且本轮输入之前有可压部分时同步压本轮之前的历史（before_step，由 agent.py 接入）。
# 切点：照 pi findCutPoint，从最新往前累加估算到 ≥ keep_recent，再往后找最近一条非隐藏用户发言；不拆工具交互、不切进本轮；找不到就不压。
# 并发：一个会话同一时刻只压一次（锁 + 后台单飞）；压缩区间是开始时量的快照，压缩中新来的消息不在里面；写库一个事务。
# 失败：不挡回合，发 DELTA_COMPACTION_DONE(failed)，下次照样尝试（不再有失败冷却和整步总时限，单次调用的超时由 llm_kinds 管）。
from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING

from ..base import locale as i18n
from ..jobs import bg
from ..model import context_budget, model_gate
from ..model.llm import LLMError
from ..model.tokens import estimate_rows_budget
from ..runtime import shutdown
from ..store import ledger
from ..store.db import new_id, now
from ..store.events import DELTA_COMPACTION_DONE, DELTA_COMPACTION_STARTED
from ..base.turn_context import CURRENT_SESSION

if TYPE_CHECKING:
    from ..app import App
    from .agent import Agent

log = logging.getLogger("pam.agent")

TRIGGER_TURN_END = "turn_end"
TRIGGER_STEP = "step"
TRIGGER_TURN_START = "turn_start"
TRIGGER_MANUAL = "manual"
SUMMARY_PREFIX = "[早前对话摘要]\n"


def _meta(row: dict) -> dict:
    try:
        return json.loads(row["meta"] or "{}") or {}
    except (ValueError, TypeError):
        return {}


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
        self._compacting: dict[str, asyncio.Task] = {}  # 正在后台压缩的会话（一个会话最多一个，回合收尾时发现还在跑就不重复起）

    def _compact_rows(self, sid: str) -> list[dict]:
        """压缩看的历史：上次压缩之后还没压的全部（history 默认不带 compacted=1 的行），排着没轮到的话不算。
        不设条数上限（SH-F6）：以前 limit=10000，超过时最早那段永远压不到；SQLite 的 LIMIT -1 = 不限。"""
        waiting = self.agent.queue.waiting_ids(sid)
        return [r for r in self.app.session_store.history(sid, limit=-1) if r["message_id"] not in waiting]

    def _model(self) -> str:
        return self.cfg.model_for("chat")

    def budget(self) -> context_budget.ContextBudget:
        model = self._model()
        llm = getattr(self.app, "llm", None)
        learned_lookup = getattr(llm, "learned_ctx", None)
        learned = learned_lookup(model) if callable(learned_lookup) else None
        return context_budget.budget_for(self.cfg, model, learned)

    def _last_compacted_at(self, sid: str) -> float | None:
        row = self.db.one("SELECT MAX(created_at) AS t FROM compactions WHERE session_id=?", (sid,))
        return row["t"] if row else None

    def measure(self, sid: str, rows: list[dict]) -> int:
        """当前上下文 token。压缩前记下的 meta.usage 量的是压缩前的整段上下文，已经过时：去掉它，按估算算，免得刚压完又判超。"""
        compacted_at = self._last_compacted_at(sid)
        if compacted_at:
            rows = [self._without_usage(r) if r["created_at"] < compacted_at else r for r in rows]
        return context_budget.measure(rows, model=self._model()).tokens

    @staticmethod
    def _without_usage(row: dict) -> dict:
        meta = _meta(row)
        if "usage" not in meta:
            return row
        meta.pop("usage")
        return {**row, "meta": json.dumps(meta, ensure_ascii=False)}

    async def before_turn(self, sid: str) -> None:
        """回合开头：只有上下文已经超过发请求的硬上限（budget.hard）才同步压；其余不等它，用户的话先入库先开轮。"""
        rows = self._compact_rows(sid)
        if self.measure(sid, rows) <= self.budget().hard:
            return
        try:  # 用户的话在这之前已入库（queue_input）：压缩模型报错这句话也不丢，这一轮照常往下走（超长的由 _fit 裁）
            await self.run(sid, False, False, trigger=TRIGGER_TURN_START)
        except Exception:
            log.exception("compaction failed (session=%s)，这一轮不压缩", sid)
            self.bus.emit(DELTA_COMPACTION_DONE, {"session_id": sid, "compacted": 0, "error": True, "trigger": TRIGGER_TURN_START})

    async def before_step(self, sid: str, uid: str) -> dict | None:
        """每步发请求前（agent.py 接入）：tokens > trigger 且本轮输入 uid 之前有可压部分时，同步压本轮输入之前的历史；本轮自己的工具交互不动。
        返回压缩结果（同 run）；没压返回 None。失败不抛（发 DELTA_COMPACTION_DONE failed），这一步照常发请求（超长的由 _fit 兜底）。"""
        rows = self._compact_rows(sid)
        input_index = next((i for i, r in enumerate(rows) if r["message_id"] == uid), None)
        if not input_index or not self._has_fresh_rows(rows[:input_index]):
            return None
        if self.measure(sid, rows) <= self.budget().trigger:
            return None
        try:
            return await self.run(sid, False, False, trigger=TRIGGER_STEP, turn_input_id=uid)
        except Exception:
            log.exception("step compaction failed (session=%s)", sid)
            self.bus.emit(DELTA_COMPACTION_DONE, {"session_id": sid, "compacted": 0, "error": True, "trigger": TRIGGER_STEP})
            return None

    def after_turn(self, sid: str) -> None:
        """回合收尾：tokens 超过压缩阈值（budget.trigger）就在后台压（闲时档，不挡用户下一句话）。压缩中又来的消息不在这次要压的区间里，不会丢。"""
        running = self._compacting.get(sid)
        if (running and not running.done()) or shutdown.stopping():
            return
        if self.measure(sid, self._compact_rows(sid)) <= self.budget().trigger:
            return

        async def run() -> None:
            try:
                await self.run(sid, False, True, trigger=TRIGGER_TURN_END)
            except Exception:  # _compact 自己吞模型错误；这里兜别的（库错误等），后台任务不能把异常抛成未处理
                log.exception("background compaction failed (session=%s)", sid)
                self.bus.emit(DELTA_COMPACTION_DONE, {"session_id": sid, "compacted": 0, "error": True, "trigger": TRIGGER_TURN_END})
            finally:
                self._compacting.pop(sid, None)

        try:
            self._compacting[sid] = bg.spawn(run(), name=f"agent.compact:{sid}")
        except RuntimeError:  # 没有事件循环（同步路径 / 关停中）：不压，下个回合收尾再来
            pass

    async def run(self, sid: str, force: bool, background: bool, *, trigger: str | None = None, turn_input_id: str | None = None) -> dict | None:
        """trigger 不给时按场景推断：force → manual，后台 → turn_end，其余 → turn_start。超限兜底传 "overflow"。"""
        if trigger is None:
            trigger = TRIGGER_MANUAL if force else TRIGGER_TURN_END if background else TRIGGER_TURN_START
        lock = self._locks.setdefault(sid, asyncio.Lock())
        async with lock:  # 串行：等到锁时历史可能已被别处压过，下面重新量
            return await self._compact(sid, force, background, trigger, turn_input_id)

    @staticmethod
    def _has_fresh_rows(rows: list[dict]) -> bool:
        """有上一次摘要以外的内容可压（只剩摘要再压只是拿摘要压摘要，白花 flush + 摘要两次模型调用）。"""
        return any(not _meta(r).get("compaction") for r in rows)

    def _choose_cut(self, rows: list[dict], force: bool, turn_input_id: str | None, budget: context_budget.ContextBudget) -> int | None:
        visible_user_indexes = [i for i, r in enumerate(rows) if _is_visible_user(r)]
        if force:  # /compact、超限兜底：压到最后一条用户发言前
            return visible_user_indexes[-1] if visible_user_indexes else len(rows)
        if turn_input_id is not None:  # 步前压：本轮输入之前都可以压；按 keep_recent 找不到更靠后的切点就切在本轮输入处
            input_index = next((i for i, r in enumerate(rows) if r["message_id"] == turn_input_id), None)
            if not input_index:
                return None
            return find_cut_point(rows, budget.keep_recent, input_index) or input_index
        if not visible_user_indexes:
            return None
        return find_cut_point(rows, budget.keep_recent, visible_user_indexes[-1])

    async def _compact(self, sid: str, force: bool, background: bool, trigger: str, turn_input_id: str | None) -> dict | None:
        rows = self._compact_rows(sid)
        budget = self.budget()
        tokens_before = self.measure(sid, rows)
        threshold = budget.hard if trigger == TRIGGER_TURN_START else budget.trigger
        if not force and tokens_before <= threshold:
            return None
        cut = self._choose_cut(rows, force, turn_input_id, budget)
        if not cut:
            return None
        old = rows[:cut]
        # 摘要排在被压的最后一条和它后面那一条中间（G06-F10 / SH-F7）：固定 +1e-4 秒可能越过后一条，排到它后面去
        after = rows[cut]["created_at"] if cut < len(rows) else None
        summary_at = (old[-1]["created_at"] + after) / 2 if after is not None and after > old[-1]["created_at"] else old[-1]["created_at"] + 1e-4
        if not self._has_fresh_rows(old):
            return None
        from . import compaction_summary
        from ..ingest.uploads import describe

        lang = i18n.effective(self.app)
        previous_summary, fresh_rows = compaction_summary.previous_summary_of(old)
        items = compaction_summary.serialize_rows(fresh_rows, lang, describe)
        transcript = "\n".join(items)
        self.bus.emit(DELTA_COMPACTION_STARTED, {"session_id": sid, "messages": len(old), "tokens_before": tokens_before, "trigger": trigger})
        not_done = {"session_id": sid, "compacted": 0, "tokens_before": tokens_before, "tokens_after": tokens_before, "trigger": trigger}
        token = CURRENT_SESSION.set(sid)
        try:
            # flush 与摘要一律按闲时档、后台来源规则（SHARE_ROLES 里没有 compaction / flush）：这是用户没在看的整理，不占他当面的档位和付费 / 朋友额度
            with model_gate.level(model_gate.IDLE):
                flushed = await self.app.hybrid.flush_memory(transcript, sid)  # hybrid 下只由云端维护长期记忆
                with ledger.scope(session_id=sid):
                    summary = (await compaction_summary.summarize(self.app, items, previous_summary, lang=lang) or "").strip()
            if not summary:
                raise LLMError("压缩摘要是空的")
        except asyncio.CancelledError:
            self.bus.emit(DELTA_COMPACTION_DONE, {**not_done, "cancelled": True})  # 端上收起「整理中」
            raise
        except Exception as error:  # noqa: BLE001  压缩没成功（模型连不上、超时、空摘要、输出被截断）：历史原样留着，这一轮照常回（G-D31-23）；上下文由 _fit 兜底，下次照样再试
            log.warning("compaction %s failed: %r", sid, error)
            failed = {**not_done, "failed": True}
            self.bus.emit(DELTA_COMPACTION_DONE, failed)  # 端上收起「整理中」
            return failed
        finally:
            CURRENT_SESSION.reset(token)
        summary_model = self._summary_model()
        compaction_id = new_id("cmp")
        with self.db.write() as c:  # 摘要入库和旧消息标记同一个事务：后台压缩时回合可能正在读历史，不能看到「摘要和原文都在」的中间状态
            summary_message_id = self.app.session_store.add_message(sid, "user", SUMMARY_PREFIX + summary, meta={"hidden": True, "compaction": True},
                                                                    created_at=summary_at, c=c)
            self.app.session_store.message_patch_many([r["message_id"] for r in old], compacted=1, c=c)
            self.app.session_store.session_patch(sid, summary=summary, c=c)
            self.app.session_store.compaction_add(dict(compaction_id=compaction_id, session_id=sid, first_message_id=old[0]["message_id"], last_message_id=old[-1]["message_id"],
                                                       replaced=len(old), summary_message_id=summary_message_id, summary_text=summary, flushed=flushed,
                                                       model=summary_model, created_at=now()), c=c)
        self.db.kv_set(f"compacted:{sid}", "1")
        if not ((background or trigger == TRIGGER_STEP) and self.agent.busy(sid)):  # 回合正在跑：它刚加载的工具组不能被卸（下一步会找不到工具），留到下次压缩
            self.agent.prompt.unload_idle_groups(sid, rows[cut:])
        tokens_after = self.measure(sid, self._compact_rows(sid))
        info = {"session_id": sid, "compaction_id": compaction_id, "compacted": len(old), "summary_chars": len(summary), "flushed": flushed, "model": summary_model,
                "tokens_before": tokens_before, "tokens_after": tokens_after, "trigger": trigger}
        self.bus.emit(DELTA_COMPACTION_DONE, info)
        return info

    def _summary_model(self) -> str:
        from ..model.llm_kinds import kind_cfg

        return kind_cfg(self.app, "chat.compaction").model or self.cfg.model_for("compaction")
