# 回合登记（U13）：哪些会话正在跑回合、各自的任务 / 输入消息 / 是否点亮工作状态 / 登记信息，以及重启前排空时可以直接停的会话。
# 回合归属只有这里说了算：claim 占住会话拿到一张 TurnHandle（具体某一次运行，不只是会话），bind 登记这次运行的任务与输入，finish 交还。
# 拿着过期句柄（这次运行早已交还、会话已被下一次运行占住）finish 是空操作，绝不会清掉别人的占位。
# 停止也只有一个入口：cancel 把句柄上的 cancel_event 置位并当场写 turns.stop_how——不再有 kv stop:<sid> 与 0.5s 轮询（块1，C1-04）。
# turns 表（store/db.py 的 SCHEMA）是回合的唯一权威账本：重启恢复只读它，stop_how 非空或已终态一律不自动接着做（C1-11）。
# 但账本是观测面、不是回合的前置条件（F2）：库只读 / 磁盘满时账本写不进去只降级到内存账本 + warning，回合照跑、照推 turn_done（带存储原因）。
# 只存数据，不 import agent、不发事件。
from __future__ import annotations

import asyncio
import logging
import sqlite3
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable

from ..store.db import new_id, now, storage_failure
from ..store import tables

if TYPE_CHECKING:
    from ..store.db import DB

log = logging.getLogger(__name__)

MEM_LEDGER_MAX = 256  # 降级账本最多记多少轮的 stop_how（正常库上一轮都不记，只在存储故障期间攒）

ACTIVE_STATUSES = ("claimed", "running")  # 活态：占住了还没交还
# 这一轮跑到了自己的结论（正常收完 / 出错收完 / 步数用完 / 有意不发消息）：重启后没有「接着做」可言，也不许重做一遍。
RESOLVED_STATUSES = ("done", "error", "max_steps", "nothing_to_do")
# 其余终态都是「被中断」：cancelled（关停 / 抢占 / 被停）、interrupted（重启打断）、aborted / nothing_queued（占住了没开跑）。
# 其中「被停」的判据不是状态而是 stop_how（cancel 在按下那一刻就写）：关停打断的回合 stop_how 为空，重启照 R3-17 接着做。

# 运行时覆盖里可能写主聊天单会话并发上限的键（高级覆盖优先；没写时跟随模型容量 M / ModelGate）。
_MAIN_LIMIT_KEYS = (
    "runs.main_turns", "runs.main_concurrency", "runs.main_concurrent", "runs.main_concurrent_turns",
    "runs.turn_concurrency", "runs.session_turns", "runs.session_concurrency",
    "runs.chat_concurrency", "runs.concurrent_turns", "runs.max_concurrent_turns",
    "runs.foreground_concurrency", "runs.foreground_turns",
    "model.main_turns", "model.main_concurrency", "model.turn_concurrency",
)


def _positive_int(raw: object) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int) and raw > 0:
        return raw
    if isinstance(raw, float) and raw > 0 and raw == int(raw):
        return int(raw)
    return None


def _runtime_limit_override() -> int | None:
    """运行时覆盖文件（~/.pam/design/policies/runs.toml 等）里显式写的主聊天并发上限。"""
    from ..base import design

    for key in _MAIN_LIMIT_KEYS:
        domain, _, _name = key.partition(".")
        if design.overridden(domain, key):
            val = _positive_int(design.policy(domain).get(key))
            if val is not None:
                return val
    return None


def main_turn_limit(app=None) -> int:
    """显式覆盖优先，其次是自有主后端或当前聊天链的有效容量。读取失败由调用方处理。"""
    from ..base import design
    from ..model import concurrency

    override = _runtime_limit_override()
    if override is not None:
        return override
    target = app if app is not None else concurrency.current()
    if target is not None:
        cap = concurrency.model_capacity(target)
        if cap is not None:
            return cap
        gate = getattr(getattr(target, "llm", None), "gate", None)
        if gate is not None:
            providers = concurrency.chat_providers(target) if getattr(target, "cfg", None) is not None else None
            cap = gate.bound_capacity(providers)
            if cap is not None:
                return cap
    policy = design.policy("runs")
    return _positive_int(policy.get("runs.background")) or _positive_int(policy.get("model.own_default")) or 1


def is_active(status: str | None) -> bool:
    """这个 turns.status 还活着一轮吗（claimed = 占住了、任务还没绑；running = 正在跑）。"""
    return (status or "") in ACTIVE_STATUSES


def is_resolved(status: str | None) -> bool:
    """这一轮已经跑到自己的结论（不是被中断）：重启恢复按它判「这一轮其实做完了，不重做」。"""
    return (status or "") in RESOLVED_STATUSES


@dataclass(frozen=True)
class TurnHandle:
    """这一次运行的句柄（不只是会话）。frozen：过期句柄的操作者改不动它，也改不动别人的占位。
    cancel_event 随句柄一起生成：claim 之后、任务绑上之前按下的停止也留得住（run_turn 在每个 await 返回点看 handle.cancelled）。
    intake_seq：这条请求入站时的消息序号水位（历史边界），供提示历史按入站前旧状态过滤、不继承并发兄弟请求的未完成输出。"""

    turn_id: str
    session_id: str
    run_id: str
    origin: str
    intake_seq: int | None = None
    cancel_event: asyncio.Event = field(compare=False, repr=False, default_factory=asyncio.Event)
    sibling_message_ids: frozenset[str] = field(default=frozenset(), repr=False)

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()


class Busy(RuntimeError):
    """claim 时会话的活动 turn 已达到动态并发上限（或已被占满）；holder_run_id 是占着它的那次运行。"""

    def __init__(self, session_id: str, holder_run_id: str, limit: int | None = None) -> None:
        super().__init__(f"session {session_id} is busy (run {holder_run_id})")
        self.session_id = session_id
        self.holder_run_id = holder_run_id
        self.limit = limit


@dataclass
class _Slot:
    handle: TurnHandle
    task: asyncio.Future | None  # 这次运行的任务（排队取出的那条先登记 run_input 的任务，开轮后换成模型循环的任务）
    input_message_id: str | None
    state: dict | None  # 正在跑的回合的 state；messages.delete 判 streaming 用
    visible: bool | None  # 是否点亮工作状态（ORIGIN_SPECS 的 visible / 投递回合不亮）；None = 没登记，调用方按会话类型算
    run: dict | None  # {origin, tier, started_at, turn_id}：runs.status 列出来（tier 见 pam.model_gate）；turn_id 给权限页判「这件事」还在不在
    start_seq: int | None = None  # claim 那一刻会话最大的 session_seq：开轮后新写的行都 > 它；finish 据此算已完成回合水位
    intake_seq: int | None = None  # 这条请求入站时的水位（比 start_seq 早，排队请求在入库前就定下）


class TurnRegistry:
    def __init__(self, on_change: Callable[[str], None] | None = None, db: "DB | None" = None) -> None:
        self._slots: dict[str, _Slot] = {}  # turn_id -> 这次运行的登记（按 turn_id 索引，过期句柄绝不误伤别的运行）
        self._by_session: dict[str, list[str]] = {}  # session_id -> 按入场顺序排列的活动 turn_id
        self._stoppable: set[str] = set()  # 正在等模型 / 等子任务交回的会话：重启前排空时可以直接停（pam.drain.idle）
        self._release_listeners: list[Callable[[str], None]] = []  # 某个 slot 真正交还后通知（队列据此补位，不先清槽再开轮）
        self.on_change = on_change  # 某个会话的回合开始 / 收尾 / runs 登记变了：Agent 接上，往任务登记表（jobs/native）记一笔；这里不 import 它
        self.db = db  # turns 表的写入口（Agent 装上）；None = 只记账不落库（纯登记测试）
        self._mem: dict[str, str] = {}  # 降级账本（F2）：库写不进去的那几轮把 stop_how 留在内存里，同一进程里照样判得出「谁停的」

    # ---------- 动态并发上限 ----------
    def limit(self, sid: str) -> int:
        """这个会话允许同时活动的 turn 数（运行时覆盖 / 模型容量 M / ModelGate / 运行时默认动态派生）。"""
        return main_turn_limit()

    def add_release_listener(self, fn: Callable[[str], None]) -> None:
        if fn not in self._release_listeners:
            self._release_listeners.append(fn)

    # ---------- 查 ----------
    def _turn_ids(self, sid: str) -> list[str]:
        return list(self._by_session.get(sid, ()))

    def _slot_of(self, sid: str) -> _Slot | None:
        ids = self._by_session.get(sid)
        if not ids:
            return None
        return self._slots.get(ids[-1])

    def active_count(self, sid: str) -> int:
        """这个会话当前有多少个活动 turn。"""
        return len(self._by_session.get(sid, ()))

    def active_handles(self, sid: str) -> list[TurnHandle]:
        """这个会话当前活动的句柄，按入场先后。"""
        return [self._slots[tid].handle for tid in self._turn_ids(sid) if tid in self._slots]

    def active_slots(self, sid: str) -> list[_Slot]:
        return [self._slots[tid] for tid in self._turn_ids(sid) if tid in self._slots]

    def busy(self, sid: str) -> bool:
        return bool(self._by_session.get(sid))

    def holder(self, sid: str) -> TurnHandle | None:
        """最后进入的活动句柄（单槽 / 保留给既有调用方；多槽精确操作用 active_handles / turn_id 指定）。"""
        slot = self._slot_of(sid)
        return slot.handle if slot is not None else None

    def start_seq(self, handle: TurnHandle) -> int | None:
        """claim 那一刻会话最大的 session_seq（这次运行开始时的历史水位）；过期句柄返回 None。"""
        slot = self._slots.get(handle.turn_id)
        return slot.start_seq if slot is not None and slot.handle == handle else None

    def last_preemptible_handle(self, sid: str) -> TurnHandle | None:
        """最后进入的活动用户 turn 句柄（可抢占：持有 Owner 前台让路权、visible 不是明确 False、还没被停）。"""
        try:
            from ..jobs import origins
            holds = getattr(origins, "holds_owner_gate", None)
        except ImportError:
            holds = None
        if not callable(holds):
            gate = frozenset({"chat", "side", "user", "upload", "artifact", "card_confirm", "feed", "idea"})
            holds = lambda origin: (origin or "chat") in gate  # noqa: E731
        for slot in reversed(self.active_slots(sid)):
            h = slot.handle
            if h.cancelled or slot.visible is False:
                continue
            origin = (slot.run or {}).get("origin") or h.origin
            try:
                if not holds(origin):
                    continue
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
            return h
        return None

    def turn_id(self, sid: str) -> str | None:
        """这个会话此刻占着的最后一轮的 turn_id；没在跑返回 None（status_of 判「这张卡是不是本轮的」）。"""
        return self.holder(sid).turn_id if self.busy(sid) else None

    def cancelled(self, sid: str) -> bool:
        """这个会话占着的最后一轮被点过停止（含 claim 之后、任务绑上之前）。"""
        handle = self.holder(sid)
        return handle is not None and handle.cancelled

    def task(self, sid: str) -> asyncio.Future | None:
        slot = self._slot_of(sid)
        return slot.task if slot is not None else None

    def task_of(self, handle: TurnHandle) -> asyncio.Future | None:
        slot = self._slots.get(handle.turn_id)
        return slot.task if slot is not None and slot.handle == handle else None

    def tasks(self) -> dict[str, asyncio.Future]:
        """登记着任务的会话，副本（多槽时取最后进入的任务；精确操作走 task_of）。"""
        out = {}
        for sid, ids in self._by_session.items():
            for tid in reversed(ids):
                slot = self._slots.get(tid)
                if slot is not None and slot.task is not None:
                    out[sid] = slot.task
                    break
        return out

    def all_tasks(self) -> list[asyncio.Future]:
        return [slot.task for slot in self._slots.values() if slot.task is not None]

    def runs(self) -> dict[str, dict]:
        """runs.status 的来源：{sid: {origin, tier, started_at, turn_id}}，只读副本（多槽取最后登记的那一轮）。"""
        out = {}
        for sid, ids in self._by_session.items():
            for tid in reversed(ids):
                slot = self._slots.get(tid)
                if slot is not None and slot.run is not None:
                    out[sid] = dict(slot.run)
                    break
        return out

    def inputs(self) -> dict[str, tuple[str | None, dict]]:
        """正在跑的回合 {sid: (输入消息 id, state)}，副本（多槽取最后进入的）。"""
        out = {}
        for sid, ids in self._by_session.items():
            for tid in reversed(ids):
                slot = self._slots.get(tid)
                if slot is not None and slot.state is not None:
                    out[sid] = (slot.input_message_id, slot.state)
                    break
        return out

    def input_of(self, sid: str) -> tuple[str | None, dict] | None:
        slot = self._slot_of(sid)
        return (slot.input_message_id, slot.state) if slot is not None and slot.state is not None else None

    def running_input(self, sid: str) -> str | None:
        """这个会话此刻正在跑的最后一轮对应的输入消息 id；没在跑返回 None（保留给既有调用方）。"""
        slot = self._slot_of(sid)
        return slot.input_message_id if slot is not None else None

    def active_input_ids(self, sid: str) -> set[str]:
        """这个会话所有活动 turn 的输入消息 id 集合（并发 turn 下 chat.history / 工具状态判 running 用）。"""
        return {slot.input_message_id for slot in self.active_slots(sid) if slot.input_message_id}

    def visible(self, sid: str) -> bool | None:
        """会话里是否有可见回合在点亮工作状态；None = 没有任何槽登记过可见性（调用方按会话类型算）。"""
        vals = [slot.visible for slot in self.active_slots(sid)]
        if not vals:
            return None
        if any(v is True for v in vals):
            return True
        if all(v is False for v in vals):
            return False
        return None

    def stoppable(self) -> set[str]:
        return set(self._stoppable)

    # ---------- 账本（turns 表；写不进去不挡回合，但一律记下来） ----------
    def _ledger(self, turn_id: str, sql: str, args: tuple, extra: list[tuple[str, tuple]] | None = None) -> bool:
        """turns 账本写一次，返回是否落库成功。账本是观测面、不是回合的前置条件（F2）：
        库只读 / 磁盘满时只记 warning 并降级到内存账本，回合照跑、收尾照推 turn_done（带存储原因）——
        以前这里只认 OSError / ValueError 这一串，sqlite3.OperationalError 直接冒出 _ledger，
        在 run_turn 的 finally 里 finish 抛出去，整轮变成 turn error 且 turn_done 根本没发。
        代码错误（storage_failure 认不出的，如 no such column）照样往外抛：账本写错是 bug，不许被这条降级吞掉。
        只对 turns 这样：messages / artifacts 等业务数据写失败仍走原来的错误路径（store/events.py、chat/session_store）。"""
        if self.db is None:
            return False  # 纯登记测试：没有库可写，内存里的登记（_slots / _mem）就是全部
        try:
            with self.db.write() as c:
                c.execute(sql, args)
                for extra_sql, extra_args in extra or ():
                    c.execute(extra_sql, extra_args)
        except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:  # best-effort: 账本是观测面，存储故障只降级不改回合结论（非存储错误下面照样抛）
            if storage_failure(e) is None:
                raise
            log.warning("回合账本写不进去（%s，turn=%s）：%r；这一轮降级到内存账本，回合照常继续", sql.split()[0].upper(), turn_id, e)
            return False
        return True

    def stop_how_of(self, turn_id: str | None) -> str | None:
        """这一轮的停止来源（turns 表为准；进程重启后也读得到）。查不到 / 没落库返回 None。
        库读不出来（锁住 / 只读）或那一行压根没写进去（账本降级）时读内存账本——停止来源是观测面，不该挡收尾。"""
        if not turn_id:
            return None
        mem = self._mem.get(turn_id)
        if self.db is None:
            return mem
        try:
            row = self.db.one("SELECT stop_how FROM turns WHERE turn_id=?", (turn_id,))
        except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:  # 读不到按内存账本 / 「没被停过」算，不挡收尾
            if storage_failure(e) is None:
                raise
            log.warning("回合账本读不出来（turn=%s）：%r；按内存账本算", turn_id, e)
            return mem
        return (row or {}).get("stop_how") or mem

    def _remember(self, turn_id: str, how: str) -> None:
        """账本写不进去时把停止来源记在内存里（降级账本）。只在写失败时记，库好的时候一条不攒；
        存储故障拖很久、连着几百轮都写不进去时只留最近 MEM_LEDGER_MAX 轮（旧的那些早过了收尾要问它的时刻）。"""
        self._mem[turn_id] = how
        while len(self._mem) > MEM_LEDGER_MAX:  # dict 按插入序：多的从最旧的丢
            del self._mem[next(iter(self._mem))]

    # ---------- 占住 / 登记 / 交还 ----------
    def _seq_watermark(self, sid: str) -> int | None:
        """会话当前最大的 session_seq（没有该列 / 没有库时返回 None）。"""
        if self.db is None or "session_seq" not in tables.columns_of(self.db, "messages"):
            return None
        try:
            row = self.db.one("SELECT COALESCE(MAX(session_seq),0) AS m FROM messages WHERE session_id=?", (sid,))
        except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:
            if storage_failure(e) is None:
                raise
            return None
        return int(row["m"] or 0) if row else 0

    def claim(self, sid: str, run_id: str, *, origin: str = "chat", input_message_id: str | None = None,
              intake_seq: int | None = None) -> TurnHandle | Busy:
        """占住会话的一个并发槽位给这次运行：同一会话可并发认领多个 handle，直到动态上限（超限才拒）。
        一次构造完整的不可变句柄（turn_id / intake_seq / cancel_event 都在这里定下），并当场写 turns 的初始行：
        从这一刻起停止与恢复都有据可查。"""
        limit = self.limit(sid)
        ids = self._by_session.get(sid) or []
        if len(ids) >= limit:
            last = self._slots.get(ids[-1]) if ids else None
            return Busy(sid, last.handle.run_id if last is not None else "", limit=limit)
        intake = intake_seq if intake_seq is not None else self._seq_watermark(sid)
        # 水位之前也可能有其他在途回合的输入和工具往返。认领时固定归属，避免它们收尾后在下一步重新出现。
        sibling_ids = self.active_input_ids(sid)
        for other in self.active_slots(sid):
            if other.state:
                sibling_ids.update(other.state.get("all_ids", ()))
        handle = TurnHandle(turn_id=new_id("turn"), session_id=sid, run_id=run_id, origin=origin, intake_seq=intake,
                            sibling_message_ids=frozenset(sibling_ids))
        slot = _Slot(handle, task=None, input_message_id=input_message_id, state=None, visible=None, run=None,
                     start_seq=self._seq_watermark(sid), intake_seq=intake)
        self._slots[handle.turn_id] = slot
        self._by_session.setdefault(sid, []).append(handle.turn_id)
        self._ledger(handle.turn_id,
                     "INSERT INTO turns(turn_id,session_id,run_id,input_message_id,origin,status,created_at) VALUES(?,?,?,?,?,'claimed',?)",
                     (handle.turn_id, sid, run_id, input_message_id, origin, now()))
        return handle

    def bind(self, handle: TurnHandle, task: asyncio.Future | None, input_message_id: str | None, state: dict | None, *,
             visible: bool | None, run: dict | None) -> bool:
        """登记这次运行的任务 / 输入 / 是否亮工作状态 / runs；句柄已过期（不是当前占位）就什么都不动，返回 False。
        turns 同步改成 running，并把输入消息与来源（run["origin"]）补上——排队过来的那一轮 claim 时还不知道这两样。"""
        slot = self._slots.get(handle.turn_id)
        if slot is None or slot.handle != handle:
            return False
        bound_input = input_message_id if input_message_id is not None else slot.input_message_id
        slot.task, slot.input_message_id, slot.state, slot.visible, slot.run = task, bound_input, state, visible, run
        self._ledger(handle.turn_id,
                     "UPDATE turns SET status='running', input_message_id=COALESCE(?,input_message_id), origin=? "
                     "WHERE turn_id=? AND status IN ('claimed','running')",
                     (bound_input, (run or {}).get("origin") or handle.origin, handle.turn_id))
        self._changed(handle.session_id)
        return True

    def bind_input(self, sid: str, tid: str | None, input_message_id: str | None) -> bool:
        """把开轮后才拿到 / 新建的输入消息绑到指定回合（agent.py 在 _save_input 得到 uid 后调用）。
        直接 run_turn(input_message_id=None) 时 claim/bind 还没有 mid；补上后 turns 账本、running_input 与 finish 的
        已完成回合水位都能按这条输入（message_id / reply_to）认这一轮；过期回合 / 空参数返回 False。"""
        if not tid or not input_message_id:
            return False
        slot = self._slots.get(tid)
        if slot is None or slot.handle.session_id != sid:
            return False
        if slot.input_message_id == input_message_id:
            return True
        slot.input_message_id = input_message_id
        self._ledger(tid, "UPDATE turns SET input_message_id=? WHERE turn_id=? AND status IN ('claimed','running')",
                     (input_message_id, tid))
        return True

    def _owned_max_seq(self, slot: _Slot, others: list[_Slot]) -> int | None:
        """这一轮自己完成的消息最高序号；并发兄弟未完成的行不计入（被它们的入站边界挡住），排着没轮到的也不算。"""
        if self.db is None:
            return None
        try:
            ses_cols = tables.columns_of(self.db, "sessions")
            msg_cols = tables.columns_of(self.db, "messages")
        except (sqlite3.DatabaseError, OSError, ValueError, TypeError, KeyError, AttributeError):
            return None
        if "settled_turn_seq" not in ses_cols or "session_seq" not in msg_cols:
            return None
        handle = slot.handle
        sid = handle.session_id
        floor_candidates: list[int] = []
        ref_ids = [x for x in (slot.input_message_id, *(o.input_message_id for o in others)) if x]
        try:
            if ref_ids:
                q_in = ",".join("?" * len(ref_ids))
                for r in self.db.all(
                    f"SELECT session_seq FROM messages WHERE session_id=? AND message_id IN ({q_in})",
                    (sid, *ref_ids),
                ):
                    v = int(r.get("session_seq") or 0)
                    if v > 0:
                        floor_candidates.append(v)
            for s_obj in (slot, *others):
                for v in (s_obj.start_seq, s_obj.intake_seq):
                    if isinstance(v, int) and v > 0:
                        floor_candidates.append(v)
            floor_seq = min(floor_candidates) if floor_candidates else None
            if floor_seq is not None:
                rows = self.db.all(
                    "SELECT message_id, session_seq, role, reply_to, meta, tool_calls, tool_call_id "
                    "FROM messages WHERE session_id=? AND session_seq>=? ORDER BY session_seq, rowid",
                    (sid, floor_seq),
                )
            else:
                rows = self.db.all(
                    "SELECT message_id, session_seq, role, reply_to, meta, tool_calls, tool_call_id "
                    "FROM messages WHERE session_id=? ORDER BY session_seq, rowid", (sid,))
        except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:
            if storage_failure(e) is None:
                raise
            return None
        queued: set[str] = set()
        if tables.columns_of(self.db, "hybrid_inputs"):
            try:
                queued = {r["message_id"] for r in self.db.all(
                    "SELECT message_id FROM hybrid_inputs WHERE session_id=? AND status='queued'", (sid,))}
            except (sqlite3.OperationalError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:
                if storage_failure(e) is None:
                    raise
                queued = set()
        sibling_inputs: set[str] = set()
        sibling_turns: set[str] = set()
        for other in others:
            if other.input_message_id:
                sibling_inputs.add(other.input_message_id)
            sibling_turns.add(other.handle.turn_id)
        # 兄弟的回复 / 工具调用行（reply_to 指向兄弟输入或 meta.steer 指向兄弟 turn）不归这一轮
        sibling_msgs: set[str] = set()
        sibling_calls: set[str] = set()
        for r in rows:
            rid = r["message_id"]
            meta = _meta_obj(r.get("meta"))
            steer = meta.get("steer") if isinstance(meta, dict) else None
            if rid in sibling_inputs or (r.get("reply_to") and r["reply_to"] in sibling_inputs):
                sibling_msgs.add(rid)
            elif isinstance(steer, dict) and steer.get("turn_id") in sibling_turns:
                sibling_msgs.add(rid)
                continue
            if rid in sibling_msgs and r.get("tool_calls"):
                try:
                    for tc in __import__("json").loads(r["tool_calls"] or "[]"):
                        if isinstance(tc, dict) and isinstance(tc.get("id"), str):
                            sibling_calls.add(tc["id"])
                except (TypeError, ValueError):
                    pass
        own_input = slot.input_message_id
        own_ids: set[str] = set()
        own_calls: set[str] = set()
        if own_input:
            own_ids.add(own_input)
        for r in rows:
            rid = r["message_id"]
            if rid in sibling_msgs:
                continue
            meta = _meta_obj(r.get("meta"))
            if own_input and (rid == own_input or r.get("reply_to") == own_input):
                own_ids.add(rid)
                if r.get("tool_calls"):
                    try:
                        for tc in __import__("json").loads(r["tool_calls"] or "[]"):
                            if isinstance(tc, dict) and isinstance(tc.get("id"), str):
                                own_calls.add(tc["id"])
                    except (TypeError, ValueError):
                        pass
        own_seq = next((int(r["session_seq"] or 0) for r in rows if r["message_id"] == own_input), None) if own_input else None
        tail_after_vals = [v for v in (slot.start_seq, own_seq) if v is not None]
        tail_after = min(tail_after_vals) if tail_after_vals else None
        max_seq = 0
        for r in rows:
            rid = r["message_id"]
            if rid in queued or rid in sibling_msgs:
                continue
            seq = int(r.get("session_seq") or 0)
            if rid in own_ids:
                max_seq = max(max_seq, seq)
                continue
            if r.get("tool_call_id") and r["tool_call_id"] in own_calls:
                max_seq = max(max_seq, seq)
                continue
            if r.get("tool_call_id") and r["tool_call_id"] in sibling_calls:
                continue
            meta = _meta_obj(r.get("meta"))
            steer = meta.get("steer") if isinstance(meta, dict) else None
            if isinstance(steer, dict) and steer.get("turn_id") and steer.get("turn_id") != handle.turn_id:
                continue
            if tail_after is not None and seq > tail_after:
                if r["role"] in ("tool", "assistant") or (isinstance(meta, dict) and (
                        meta.get("hidden") or meta.get("steer") is not None)):
                    max_seq = max(max_seq, seq)
        if max_seq <= 0:
            return None
        # 并发兄弟已有自己的输入 / 回复 / 工具行时：标量水位只能结算到兄弟最早那一行之前，
        # 绝不让先完成的 turn 把兄弟还没完的行走一起算进 settled watermark。
        sib_seqs = [int(r.get("session_seq") or 0) for r in rows
                    if r["message_id"] in sibling_inputs or r["message_id"] in sibling_msgs]
        if sib_seqs:
            max_seq = min(max_seq, min(sib_seqs) - 1)
        else:
            fallback = [v for o in others for v in ((o.intake_seq if o.intake_seq is not None else o.start_seq),)
                        if isinstance(v, int) and v > 0]
            if fallback:
                max_seq = min(max_seq, min(fallback))
        return max_seq if max_seq > 0 else None

    def finish(self, handle: TurnHandle, outcome: str) -> bool:
        """这次运行结束、交还它的槽位。只认指定 id 的活动句柄：过期句柄 / 重复交还是空操作，返回 False。
        turns 写终态与收尾时刻（只写一次：重复交还 / 迟到交还改不动已有的结论）。stop_how 保持 cancel 当时写的那个。
        已完成回合水位按请求归属结算并受并发兄弟入站边界封顶，绝不让先完成的 turn 把兄弟未完成消息算进 settled watermark。
        返回值只说「句柄还是不是活动槽位」：账本写不进去（只读 / 磁盘满）只是这一格没落库，终态判定照旧由调用方的 state 说了算。"""
        slot = self._slots.get(handle.turn_id)
        if slot is None or slot.handle != handle:
            return False
        others = [s for s in self.active_slots(handle.session_id) if s.handle.turn_id != handle.turn_id]
        settled_max = self._owned_max_seq(slot, others)
        del self._slots[handle.turn_id]
        ids = self._by_session.get(handle.session_id)
        if ids is not None:
            try:
                ids.remove(handle.turn_id)
            except ValueError:
                pass
            if not ids:
                self._by_session.pop(handle.session_id, None)
        extra: list[tuple[str, tuple]] = []
        if settled_max is not None:
            extra.append((
                "UPDATE sessions SET settled_turn_seq = MAX(COALESCE(settled_turn_seq,0), ?) WHERE session_id=?",
                (int(settled_max), handle.session_id),
            ))
        self._ledger(handle.turn_id, "UPDATE turns SET status=?, settled_at=? WHERE turn_id=? AND settled_at IS NULL",
                     (outcome, now(), handle.turn_id), extra=extra)
        log.debug("回合交还 session=%s run=%s outcome=%s", handle.session_id, handle.run_id, outcome)
        if slot.task is not None:  # 只占过、没登记过任务的（排队开轮时发现没有排着的）不曾记过账，也不必销账
            self._changed(handle.session_id)
        for fn in list(self._release_listeners):
            try:
                fn(handle.session_id)
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 补位通知不挡交还
                log.exception("回合交还通知失败 session=%s", handle.session_id)
        return True

    def amend_outcome(self, turn_id: str, outcome: str) -> bool:
        """收尾之后才定下来的终态补进账本（块1，B1b）：关停打断把 cancelled 记成 interrupted、收尾里存储故障把 done 记成 error。
        finish 记的是「收尾开始那一刻」的快照，而这一轮只能有一个结论——turn_done 报什么，turns 就写什么。
        只改终态，不动 settled_at：收尾时刻仍以 finish 那次写的为准（重复交还 / 迟到交还照样改不动它）。行不在了返回 False。
        返回值只是「补进去了没有」：写不进去不改 turn_done 已报的结论（F2，账本是观测面）。"""
        if not turn_id:
            return False
        return self._ledger(turn_id, "UPDATE turns SET status=? WHERE turn_id=? AND status<>?", (outcome, turn_id, outcome))

    def cancel(self, handle: TurnHandle, how: str) -> bool:
        """停指定这一轮：句柄上的 cancel_event 置位（不管任务绑没绑上，run_turn 都会在下一个 await 返回点收尾），
        并当场把「谁停的」写进 turns.stop_how——进程随后被杀也留得住，重启不再自动接着做（C1-11）。
        过期句柄返回 False（这一轮已经交还，没有要停的东西）；停止来源只认第一个（先到的那个说得清）。
        账本写不进去时这一轮照样算「他停的」：同一个进程里由内存账本回答（_mem），收尾才不会把它当成关停打断。"""
        slot = self._slots.get(handle.turn_id)
        if slot is None or slot.handle != handle:
            return False
        if not handle.cancel_event.is_set():
            handle.cancel_event.set()
            if not self._ledger(handle.turn_id,
                                "UPDATE turns SET stop_how=? WHERE turn_id=? AND stop_how IS NULL AND settled_at IS NULL",
                                (how, handle.turn_id)):
                self._remember(handle.turn_id, how)
        return True

    def _changed(self, sid: str) -> None:
        if self.on_change is not None:
            try:
                self.on_change(sid)
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 记账不挡回合
                pass

    def mark_stoppable(self, sid: str) -> None:
        self._stoppable.add(sid)

    def unmark_stoppable(self, sid: str) -> None:
        self._stoppable.discard(sid)


def _meta_obj(raw: object) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        import json

        val = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return val if isinstance(val, dict) else {}
