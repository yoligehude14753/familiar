"""助手正文与思考的临时消息流（stream v2）：所有会话的回复过程只走内存，消息写完才持久化一次。
所有方法在同一 owner 事件循环同步调用。只有已提交的开始事件能打开消息。
传给 owner 的文本由调用方沿用既有事件过滤、合帧及脱敏。"""
from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from threading import RLock
from typing import Callable
from uuid import uuid4

from ..base import jsonx

STREAM_MODE = "v2"
# 一轮回合的写者令牌：run_turn 开头设，回合内派生的任务和线程沿 contextvars 继承。
# 同一会话内不同用户轮次可并发，同一轮重跑时仅新写者可以继续开段、写正文和提交终态。
TURN_WRITER: ContextVar[str | None] = ContextVar("pam_stream_turn_writer", default=None)
TERMINAL_MEMORY = 4096


@dataclass
class _FinalWrite:
    stream: MessageStream
    status: str
    committed: bool = False
    interrupted: bool = False


_FINAL_WRITE: ContextVar[_FinalWrite | None] = ContextVar("pam_stream_final_write", default=None)


@dataclass
class Subscription:
    reader: str
    generation: str
    request_id: str
    cursor: int | None = None


class MessageStream:
    """隔离传输的一条在途消息。重连从完整前缀接入；只保留最近一段帧供慢读者追赶。"""

    def __init__(self, bus, start: dict, *, epoch: str, turn_id: str, readers: dict[str, bool], max_bytes: int = 65536):
        if start.get("event") != "delta.message_start" or type(start.get("seq")) is not int or start["seq"] <= 0:
            raise ValueError("a committed message_start is required")
        payload = start["payload"]
        if payload.get("role") != "assistant" or not all((epoch, turn_id, payload.get("session_id"), payload.get("message_id"))):
            raise ValueError("expected an identified assistant message")
        if max_bytes <= 0:
            raise ValueError("max_bytes must be positive")
        self.identity = dict(epoch=epoch, turn_id=turn_id, session_id=payload["session_id"],
                             message_id=payload["message_id"], generation=payload.get("generation") or uuid4().hex)
        self.lock = RLock()  # 遗忘可在工作线程撤销在途流
        self.start_seq = start["seq"]
        self.readers = frozenset(readers)
        self.limit = max_bytes
        self.ring: deque[tuple[int, dict]] = deque()
        self.size = self.cursor = 0
        self.parts: dict[str, list[str]] = {}
        self.ends: dict[str, int] = {}
        self.state = "streaming"
        self.revoke_draft: Callable | None = None  # 仅属于此代流的暂存行，在交接写权的事务内撤销
        bus.register_stream(start, self)

    def append(self, payload: dict, *, generation: str, reasoning: bool = False) -> dict | None:
        """由当前 owner 输入已脱敏正文或指定思考段，同一消息之外的迟到结果丢弃。"""
        with self.lock:
            if self.state != "streaming" or generation != self.identity["generation"]:
                return
            if any(payload.get(k) != self.identity[k] for k in ("session_id", "message_id")):
                return
            text = payload["text"]
            if not text:
                return
            channel = "reasoning:" + payload["reasoning_id"] if reasoning else "text"
            size = len(text.encode("utf-8"))
            start = self.ends.get(channel, 0)
            self.ends[channel] = end = start + size
            self.parts.setdefault(channel, []).append(text)
            self.cursor += 1
            from .events import STREAM_FRAME

            frame = dict(type=STREAM_FRAME, **self.identity, channel=channel, start=start, end=end, text=text)
            self.ring.append((self.cursor, frame))
            self.size += size
            while self.size > self.limit:
                _, old = self.ring.popleft()
                self.size -= old["end"] - old["start"]
            return dict(frame)

    def revoke(self, reader: str) -> None:
        """撤销授权后，已有订阅和新快照都必须再次经过当前读者集合。"""
        with self.lock:
            self.readers = self.readers.difference((reader,))

    def subscribe(self, reader: str, request_id: str) -> tuple[Subscription, dict]:
        """授权、取完整快照和建立后续游标在同一个串行调用完成。"""
        sub = Subscription(reader, self.identity["generation"], request_id)
        return sub, self.poll(sub)[0]

    def poll(self, sub: Subscription) -> list[dict]:
        from .events import STREAM_SNAPSHOT

        with self.lock:
            if sub.reader not in self.readers or sub.generation != self.identity["generation"]:
                raise PermissionError("stream reader is not authorized")
            # 删除、结束、重启收尾均优先于读者落后尚未取走的帧。
            if self.state not in ("streaming", "finishing"):
                return [dict(type=STREAM_SNAPSHOT, **self.identity, request_id=sub.request_id,
                             state=self.state, channels={}, channel_ends=dict(self.ends))]
            first = self.ring[0][0] if self.ring else self.cursor + 1
            cursor, sub.cursor = sub.cursor, self.cursor
            if cursor is None or cursor < first - 1:
                channels = {k: {"text": "".join(v), "end": self.ends[k]} for k, v in self.parts.items()}
                return [dict(type=STREAM_SNAPSHOT, **self.identity, request_id=sub.request_id,
                             state="streaming", channels=channels)]
            return [dict(frame) for n, frame in self.ring if n > cursor]

    @contextmanager
    def final_write(self, db, status, save):
        """EventBus 写失败也会请求 interrupted。等本次写入返回，再决定关流还是交还写权。"""
        attempt = _FinalWrite(self, status)

        def committed():
            attempt.committed = True

        def save_tx(c):
            # 先于业务回调登记，提交后通知抛错不能把已提交的终态重新打开。
            db.after_commit(committed)
            return save(c)

        reset = _FINAL_WRITE.set(attempt)
        try:
            yield save_tx
        except Exception:
            with self.lock:
                if attempt.interrupted and self.state == "finishing":
                    self.state = "streaming"
            raise
        finally:
            _FINAL_WRITE.reset(reset)
            if attempt.interrupted and self.state == "finishing":
                self.close("interrupted")

    def close(self, state: str) -> None:
        """收到持久终态、删除/遗忘围栏或 owner 丢失后，清除所有可重放正文。"""
        with self.lock:
            if state not in ("complete", "cancelled", "error", "interrupted", "deleted", "tool_calls"):
                raise ValueError("unknown terminal state")
            attempt = _FINAL_WRITE.get()
            if state == "interrupted" and self.state == "finishing" and attempt and attempt.stream is self:
                # 其他任务已提交的交接和删除仍立即生效。
                if not attempt.committed:
                    attempt.interrupted = True
                    return
                state = attempt.status
            if self.state in ("streaming", "finishing") or state == "deleted":
                self.state = state
                self.revoke_draft = None
                self.parts.clear()
                if state == "deleted":
                    self.ends.clear()
                self.ring.clear()
                self.size = 0


class StreamRegistry:
    """本 Core 的在途消息流与读者连接。每条助手消息都由打开它的回合写者独占，正文只在这里流转。"""

    def __init__(self, bus, db, current_epoch: Callable[[], str], device_of: Callable[[str], dict | None]):
        """依赖由装配处注入：current_epoch 每次取当前纪元（主备切换后会变）；device_of 按 node_id 查设备行，
        鉴权对象比本对象晚构造，所以注入成调用时才取的函数。"""
        self.bus = bus
        self.db = db
        self.current_epoch = current_epoch
        self.device_of = device_of
        self.connections = set()
        self.subscriptions = {}
        self.wakes = {}
        self.owners = {}
        self.writers: dict[tuple[str, str], str | None] = {}  # (会话, 用户消息) -> 当前写者
        self.released_cards: dict[tuple[str, str], list[str]] = {}  # 交接时从旧草稿解绑的卡，仅本轮可以接收
        self.fenced_writers: set[tuple[str, str]] = set()  # 被取代的运行直到自己的 turn_done 才退出
        self.stream_writers: dict[str, str | None] = {}  # message_id -> 打开它的写者令牌（每个 message 独立的写入资格）
        self.terminals: OrderedDict[str, dict] = OrderedDict()  # message_id -> 已提交终态的身份，后续同消息的 message_done 改发补丁
        self.bus.observe(self.on_event)

    def on_event(self, event):
        from .events import DELTA_TURN_DONE
        for mid, stream in list(self.owners.items()):
            if stream.state not in ("streaming", "finishing"):
                self.owners.pop(mid, None)
                self.stream_writers.pop(mid, None)
                self._remember_terminal(stream)
        if event.get("event") == DELTA_TURN_DONE:
            sid = (event.get("payload") or {}).get("session_id")
            self.release_writer(sid, TURN_WRITER.get())
        self.wake()

    def release_writer(self, sid, token):
        self.fenced_writers.discard((sid, token))
        live = {s.identity["turn_id"] for s in self.owners.values() if s.identity["session_id"] == sid}
        for key, current in list(self.writers.items()):
            if key[0] == sid and key[1] not in live and current == token:
                del self.writers[key]
                self.released_cards.pop(key, None)

    def _remember_terminal(self, stream):
        mid = stream.identity["message_id"]
        self.terminals[mid] = dict(session_id=stream.identity["session_id"], generation=stream.identity["generation"], state=stream.state)
        self.terminals.move_to_end(mid)
        while len(self.terminals) > TERMINAL_MEMORY:
            self.terminals.popitem(last=False)

    def check_hello(self, hello: dict, platform: str) -> tuple[bool, bool]:
        """这条 hello 的读者声明合不合规（只判断，不登记）：返回 (stream_v2, stream_reader)。
        聊天读者必须在 hello.stream_modes 里声明 v2；control 连接（Mac 原生层）与 Core 互联连接不读正文，照常放行。
        一次性凭据（claim / 加入码）的通道要先过这一关再兑换：老端不该先烧掉码、再收到 client_too_old。"""
        from ..base.rpc_base import RpcError
        stream_v2 = isinstance(hello.get("stream_modes"), list) and STREAM_MODE in hello["stream_modes"]
        stream_reader = platform != "core" and hello.get("connection_role") != "control"
        if stream_reader and not stream_v2:
            raise RpcError("client_too_old", "这个 App 版本太旧，不支持现在的回复推送方式，请先把 App 升级到最新版")
        return stream_v2, stream_reader

    def connect(self, conn, hello):
        """聊天读者必须在 hello.stream_modes 里声明 v2；control 连接（Mac 原生层）与 Core 互联连接不读正文，照常放行。"""
        conn.stream_v2, conn.stream_reader = self.check_hello(hello, conn.platform)
        self.connections.add(conn)
        self.subscriptions[conn] = {}
        self.wakes[conn] = asyncio.Event()
        return {"active_streams": [dict(x.identity) for x in self.owners.values() if x.state == "streaming"]}

    def disconnect(self, conn):
        self.connections.discard(conn)
        self.subscriptions.pop(conn, None)
        self.wakes.pop(conn, None)
        node = conn.who.get("node_id")
        if not any(c.who.get("node_id") == node for c in self.connections):
            for stream in self.owners.values():
                stream.revoke(node)

    def _live_readers(self):
        return [c for c in self.connections if c.stream_reader and not c.ws.closed]

    def require_reader(self, conn):
        from ..base.rpc_base import RpcError
        if conn not in self.connections or not conn.stream_reader or conn.ws.closed:
            raise RpcError("stream_client_required", "需要已登录的聊天连接")
        node = conn.who.get("node_id")
        token_hash = getattr(conn, "token_hash", "")
        if token_hash:
            token = self.db.one("SELECT revoked FROM auth_tokens WHERE token_hash=? AND kind='access'", (token_hash,))
            if not token or token["revoked"]:
                raise RpcError("unauthorized", "登录已失效")
        device = self.device_of(node) if node else None
        if device and device.get("removed_at"):
            raise RpcError("unauthorized", "设备已移除")
        return node

    def wake(self):
        for event in self.wakes.values():
            event.set()

    async def wait(self, conn, bus_wake):
        event = self.wakes[conn]
        tasks = [asyncio.create_task(event.wait()), asyncio.create_task(bus_wake.get())]
        try:
            await asyncio.wait(tasks, timeout=1, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            event.clear()

    def _holds(self, stream, token) -> bool:
        """同时核对消息归属和本轮的最新写者。"""
        mid = stream.identity["message_id"]
        key = (stream.identity["session_id"], stream.identity["turn_id"])
        return (self.owners.get(mid) is stream and mid in self.stream_writers
                and self.stream_writers[mid] == token and key in self.writers and self.writers[key] == token)

    def writer_displaced(self, sid) -> bool:
        return (sid, TURN_WRITER.get()) in self.fenced_writers

    def take_released_cards(self, sid, turn_id) -> list[str]:
        key = (sid, turn_id)
        if key in self.writers and self.writers[key] == TURN_WRITER.get():
            return self.released_cards.pop(key, [])
        return []

    def _interrupt_writer(self, stream, c):
        from .events import DELTA_MESSAGE_DONE, MESSAGE_DELETED

        sid, mid = stream.identity["session_id"], stream.identity["message_id"]
        if stream.state not in ("streaming", "finishing"):
            return
        if stream.state == "finishing" and c.execute(
                "SELECT 1 FROM events WHERE session_id=? AND seq>? AND type=? "
                f"AND {jsonx.sql_meta('payload', '$.generation')}=? LIMIT 1",
                (sid, stream.start_seq, DELTA_MESSAGE_DONE, stream.identity["generation"])).fetchone():
            return  # 已提交，事件循环尚未派发，不可撤回。
        released = stream.revoke_draft(c) if stream.revoke_draft else None
        self.bus.emit(DELTA_MESSAGE_DONE, self._terminal_payload(stream, "interrupted", {
            "fenced": True, "generation": stream.identity["generation"], "channel_ends": dict(stream.ends)}))
        if released is not None:
            self.bus.emit(MESSAGE_DELETED, {"session_id": sid, "message_id": mid})

        def committed():
            if released:
                self.released_cards.setdefault((sid, stream.identity["turn_id"]), []).extend(released)
            if stream.state in ("streaming", "finishing"):  # 静默会话没有事件派发
                stream.close("interrupted")
                self._after_terminal(stream, None)

        self.db.after_commit(committed)

    def claim_writer(self, sid, turn_id, token, *, earlier=()):
        """重跑只收口本轮旧写者的各段。旧写者迟到的下一段也不能重新夺回这一轮。"""
        if (sid, token) in self.fenced_writers:
            return False
        key = (sid, turn_id)
        if key in self.writers and self.writers[key] != token:
            previous = self.writers[key]
            streams = [s for s in self.owners.values()
                       if s.identity["session_id"] == sid and s.identity["turn_id"] == turn_id]
            if streams:
                # 独占写锁直到提交回调关流。排队中的定稿只能看到提交后的终态或回滚后的原流。
                with self.db.exclusive(), self.db.write() as c:
                    for stream in streams:
                        self._interrupt_writer(stream, c)
            if previous is not None:
                self.fenced_writers.add((sid, previous))
        self.fenced_writers.update((sid, older) for older in earlier)
        self.writers[key] = token
        return True

    def _route_done(self, payload):
        """同一条流式消息只能有一个终态：返回 ("drop", None) / ("patch", 补丁) / ("done", None)（没开过流的整条消息）。"""
        if (payload.get("session_id"), TURN_WRITER.get()) in self.fenced_writers:
            return "drop", None
        mid = payload.get("message_id")
        stream = self.owners.get(mid)
        if stream is not None and stream.identity["session_id"] == payload.get("session_id"):
            if stream.state == "streaming":
                return "drop", None  # 分段边界或未提交的收尾：终态只能由 finish_message 连同消息行一起提交
            return "patch", dict(payload, generation=stream.identity["generation"])
        record = self.terminals.get(mid)
        if record is not None and record["session_id"] == payload.get("session_id"):
            if record["state"] == "deleted":
                return "drop", None
            return "patch", dict(payload, generation=record["generation"])
        return "done", None

    def message_done(self, payload):
        """回合代码发 delta.message_done 的唯一出口：流式消息终态已提交后改发 delta.message_patch。"""
        from .events import DELTA_MESSAGE_DONE, DELTA_MESSAGE_PATCH
        route, patch = self._route_done(payload)
        if route == "drop":
            return None
        if route == "patch":
            return self.bus.emit(DELTA_MESSAGE_PATCH, patch)
        return self.bus.emit(DELTA_MESSAGE_DONE, payload)

    async def emit(self, kind, payload):
        from .events import DELTA_MESSAGE_START, DELTA_MESSAGE_DONE, DELTA_MESSAGE_PATCH, DELTA_TEXT_APPEND, DELTA_REASONING
        sid, mid = payload.get("session_id"), payload.get("message_id")
        token = TURN_WRITER.get()
        if kind == DELTA_MESSAGE_START and payload.get("role") == "assistant":
            turn_id = payload.get("user_turn_id") or payload.get("turn_id") or mid
            if payload.get("reply_to_message_id"):
                # StepStream 的输入已在开轮时认领。延迟到 turn_done 之后的 START 也不能重新认领。
                allowed = (sid, turn_id) in self.writers and self.writers[sid, turn_id] == token
            else:
                allowed = self.claim_writer(sid, turn_id, token)
            if not allowed:
                return {"type": "event", "event": kind, "seq": None, "muted": True}
            readers = {c.who["node_id"]: True for c in self._live_readers()}
            payload = dict(payload, epoch=self.current_epoch(), turn_id=turn_id, generation=uuid4().hex)
            start = await self.bus.emit_async(kind, payload)
            if start.get("muted"):
                return start
            if start.get("seq") is None:
                raise OSError("流式消息开始事件未写入")
            stream = MessageStream(self.bus, start, epoch=self.current_epoch(), turn_id=turn_id, readers=readers)
            if (sid, turn_id) not in self.writers or self.writers[sid, turn_id] != token:
                # 开始事件提交期间发生重跑，已提交的开始也要配对一个终态。
                with self.db.exclusive(), self.db.write() as c:
                    self._interrupt_writer(stream, c)
                return {"type": "event", "event": kind, "seq": None, "muted": True}
            self.owners[mid] = stream
            self.stream_writers[mid] = token
            return start
        if kind == DELTA_MESSAGE_DONE:
            route, patch = self._route_done(payload)
            if route == "drop":
                return None
            if route == "patch":
                return await self.bus.emit_async(DELTA_MESSAGE_PATCH, patch)
            return await self.bus.emit_async(kind, payload)
        if kind in (DELTA_TEXT_APPEND, DELTA_REASONING):
            stream = self.owners.get(mid)
            if stream is None or not self._holds(stream, token):
                return {"type": "event", "event": kind, "seq": None, "muted": True}  # 没有流（静默会话、已收口、被顶替的写者）：正文不落任何地方
            result = await self.bus.emit_async(kind, payload, stream=stream, generation=stream.identity["generation"])
            self.wake()
            return result
        return await self.bus.emit_async(kind, payload)

    def snapshot(self, conn, p):
        from .events import STREAM_SNAPSHOT
        from ..base.rpc_base import RpcError
        sid, mid, request = p.get("session_id"), p.get("message_id"), p.get("request_id")
        if not all(isinstance(x, str) and x for x in (sid, mid, request)):
            raise RpcError("bad_request", "缺少 session_id、message_id 或 request_id")
        node = self.require_reader(conn)
        stream = self.owners.get(mid)
        if stream is None or stream.identity["session_id"] != sid:
            row = self.db.one("SELECT payload FROM events WHERE session_id=? AND type='delta.message_start' "
                              f"AND {jsonx.sql_meta('payload', '$.message_id')}=? "
                              f"AND {jsonx.sql_meta('payload', '$.generation')} IS NOT NULL ORDER BY seq DESC LIMIT 1", (sid, mid))
            if not row:
                raise RpcError("not_found", "消息流不存在")
            start = jsonx.loads_obj(row["payload"], {})  # 读坏的开始事件当「没有可用字段」：下面取 epoch / turn_id 给 None，不在这里抛
            done = self.db.one("SELECT payload FROM events WHERE session_id=? AND type='delta.message_done' "
                               f"AND {jsonx.sql_meta('payload', '$.message_id')}=? ORDER BY seq DESC LIMIT 1", (sid, mid))
            terminal = jsonx.loads_obj(done["payload"], {}) if done else {}
            return dict(type=STREAM_SNAPSHOT, **{k: start.get(k) for k in ("epoch", "turn_id", "session_id", "message_id", "generation")}, request_id=request,
                        state=terminal.get("status", "interrupted"), channels={}, channel_ends=terminal.get("channel_ends", {}))
        with stream.lock:
            stream.readers = stream.readers | {node}
            sub, snapshot = stream.subscribe(node, request)
        self.subscriptions[conn][mid] = (stream, sub)
        return snapshot

    async def flush(self, conn, seq):
        for mid, (stream, sub) in list(self.subscriptions.get(conn, {}).items()):
            if stream.start_seq > seq:
                continue
            self.require_reader(conn)
            for frame in stream.poll(sub):
                await conn.send_lossy(dict(frame, request_id=sub.request_id))
            if stream.state not in ("streaming", "finishing"):
                self.subscriptions[conn].pop(mid, None)

    def _terminal_target(self, sid, mid):
        """(stream, fenced)：stream 为 None = 这条消息没开过流，直接落库；fenced 表示调用方不是该消息的当前写者。"""
        if self.writer_displaced(sid):
            return None, True
        stream = self.owners.get(mid)
        if stream is None or stream.identity["session_id"] != sid:
            return None, mid in self.terminals  # 已收口的消息不能再落库补第二个终态
        return stream, not self._holds(stream, TURN_WRITER.get())

    def partial_disposition(self, sid, mid):
        """半截回复收尾时这条消息归谁处理：
        "stream" = 当前写者仍持有这条流，交给 finish_message_sync 连同唯一终态提交；
        "discard" = 已被同轮新写者取代 / 已静默收口（退休、删除或已有终态），绝不能再补写半截；
        "unopened" = 从未开过流（静默会话 / 缓冲回合），按普通消息直接落库。"""
        token = TURN_WRITER.get()
        if (sid, token) in self.fenced_writers:
            return "discard"
        stream = self.owners.get(mid)
        if stream is not None:
            if stream.identity["session_id"] != sid or not self._holds(stream, token):
                return "discard"
            return "stream"
        if mid in self.terminals:
            return "discard"
        return "unopened"

    @staticmethod
    def _terminal_payload(stream, status, extra):
        return dict(extra or {}, session_id=stream.identity["session_id"], message_id=stream.identity["message_id"], status=status)

    def _after_terminal(self, stream, result):
        if stream.state not in ("streaming", "finishing"):
            mid = stream.identity["message_id"]
            self.owners.pop(mid, None)
            self.stream_writers.pop(mid, None)
            self._remember_terminal(stream)
        self.wake()
        return result

    def _commit_terminal_sync(self, stream, status, save, extra=None):
        from .events import DELTA_MESSAGE_DONE
        with stream.final_write(self.db, status, save) as save_tx:
            result = self.bus.emit_final_sync(self._terminal_payload(stream, status, extra), stream=stream,
                                              generation=stream.identity["generation"], save_message=save_tx)
        if result.get("event") == DELTA_MESSAGE_DONE and result.get("muted") and stream.state == "streaming":
            stream.close("interrupted")  # 模块关闭 / 会话静默挡下了终态：在途流照样收口
        return self._after_terminal(stream, result)

    async def finish_message(self, sid, mid, save, status="complete", extra=None):
        """消息终态唯一入口（异步）：消息行与带 generation、channel_ends 的 delta.message_done 同一事务提交，每条消息只成功一次。"""
        from .db import write_off_loop
        from .events import DELTA_MESSAGE_DONE
        stream, fenced = self._terminal_target(sid, mid)
        if fenced:
            return {"type": "event", "event": DELTA_MESSAGE_DONE, "seq": None, "muted": True}
        if stream is None:
            return await write_off_loop(save, None)
        with stream.final_write(self.db, status, save) as save_tx:
            result = await self.bus.emit_async(DELTA_MESSAGE_DONE, self._terminal_payload(stream, status, extra),
                                               stream=stream, generation=stream.identity["generation"], save_message=save_tx)
        return self._after_terminal(stream, result)

    def retire_message(self, sid, mid) -> None:
        """静默退休已决定折叠/删除的暂存段：关流并记终结状态，不提交终态事件（后续迟到 chunk 不再有效）。"""
        stream = self.owners.get(mid)
        if stream is None or stream.identity["session_id"] != sid:
            return
        self.owners.pop(mid, None)
        self.stream_writers.pop(mid, None)
        stream.close("deleted")
        self._remember_terminal(stream)

    def can_stage(self, sid, mid) -> bool:
        """这条消息是否由当前写者持有、仍在 streaming（可先落正文、晚一点再交唯一终态）。"""
        stream = self.owners.get(mid)
        return bool(stream is not None and stream.identity["session_id"] == sid and stream.state == "streaming"
                    and self._holds(stream, TURN_WRITER.get()))

    async def stage_message(self, sid, mid, save, *, revoke):
        """先提交可被核对/补写/挂卡读写的消息行，但不发终态、不关闭流。

        核对（chat.vet）和证据落地发生在流式正文之后；最终由 finish_message 把定稿正文和唯一的
        delta.message_done 放在同一事务里提交，避免通知/数据库先落一版、随后再靠补丁追。"""
        from .db import write_off_loop
        stream = self.owners.get(mid)
        if not self.can_stage(sid, mid):
            return False

        def stage():
            with self.db.exclusive(), self.db.write() as c:
                if stream.state != "streaming":
                    return False
                save(c)
                self.db.after_commit(lambda: setattr(stream, "revoke_draft", revoke))
                return True

        return await write_off_loop(stage) and self.can_stage(sid, mid)

    def finish_message_sync(self, sid, mid, save, status="complete", extra=None):
        """同 finish_message，供同步收尾（停止、出错）使用；两者共用 EventBus 的同一套终态认领与结算。"""
        from .events import DELTA_MESSAGE_DONE
        stream, fenced = self._terminal_target(sid, mid)
        if fenced:
            return {"type": "event", "event": DELTA_MESSAGE_DONE, "seq": None, "muted": True}
        if stream is None:
            return save(None)
        return self._commit_terminal_sync(stream, status, save, extra)
