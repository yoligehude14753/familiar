# 多通道传输抽象（Group §2.2 抽象 6 / §5.3 故障注入；T-160 / T-161 / T-162）。
#
# 四件事，都是纯函数或纯内存结构，没有网络调用（真发字节由入口层的 tunnel / bulk 通道负责）：
#   pick_channel  —— 按**入参给的探测结果**选通道：localfs（零拷贝）> lan（同网直连）> wan（公网直连）> relay（通道）。
#                    不猜网络：没给探测结果就报 sync_partial，让调用方把这条排进待传队列，而不是赌一个。
#   plan_chunks   —— 分块计划：> 8MB 走 bulk 流通道，单文件按 500MB 切；relay 通道加 2Mbps 软限（只标不拦）。
#   resume_point  —— 断点续传：给了已收到的块，算出未完成的块、百分比与下一个偏移（50MB 传到 60% 断了就从 60% 接）。
#   OfflineQueue  —— 断网入队、恢复后按本地顺序补传，重复发布同一个包是幂等的（同一 bundle_id 只排一次）。
#
# 状态口径（T-161 的四个字）：pending（还没开始）/ partial（传了一部分）/ synced（传完）/ blocked（配额或空间拦下）。
#
# 用法：
#   ch = pick_channel({"localfs": False, "lan": True, "wan": True, "relay": True})   # "lan"
#   plan = plan_chunks(manifest)                    # [{path, sha256, channel, chunks: [...], ...}]
#   resume_point(plan[0], 6)                        # {"percent": 60.0, "pending": [...4 块], "state": "partial"}
#   q = offline_queue(); q.enqueue_publish("prj_7f3c1a", bundle_id="bnd_x")
#   q.drain(send)                                   # 按序补传；send 返回 False 就停在这一条，后面的不动
from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from ..group_core.errors import GroupError

CHANNELS = ("localfs", "lan", "wan", "relay")
"""优先级从高到低：本机零拷贝 → 同网直连 → 公网直连 → 通道。"""

CHANNEL_PRIORITY = {name: i for i, name in enumerate(CHANNELS)}

BULK_BYTES = 8 << 20
"""超过 8MB 自动切到 bulk 流通道（大包不挤小消息队列）。"""

FILE_CHUNK_BYTES = 500 << 20
"""单文件分块上限 500MB（T-162）。"""

RELAY_BPS = 2_000_000 // 8
"""通道 2Mbps 软限（字节/秒，250000）：只写进计划让上层限速，不在这里睡。"""

SYNC_STATES = ("pending", "partial", "synced", "blocked")
"""前端显示的四种状态（T-161）。"""


# ---------------------------------------------------------------------------
# 通道
# ---------------------------------------------------------------------------


def _probe(mode: Any) -> dict[str, bool] | None:
    """把各种写法的探测结果收敛成 {通道名: 可用}；认不出来返回 None（不猜）。"""
    if isinstance(mode, Mapping):
        return {c: bool(mode.get(c)) for c in CHANNELS}
    if isinstance(mode, str):
        return None
    if isinstance(mode, Iterable):
        wanted = {str(x) for x in mode}
        return {c: c in wanted for c in CHANNELS}
    out: dict[str, bool] = {}
    for c in CHANNELS:
        if hasattr(mode, c):
            out[c] = bool(getattr(mode, c))
    return out or None


def pick_channel(mode: Any = "auto") -> str:
    """选一条通道。`mode` 是探测结果（dict / 对象 / 可用通道列表）或明确指定的通道名。

    明确指定一个通道名就返回它（调用方知道自己在做什么）；给探测结果就按优先级挑最高的那条可用通道；
    `auto` 但没给探测结果、或一条都不可用 → `sync_partial`（这条排进待传队列，别赌网络）。
    """
    if isinstance(mode, str):
        name = mode.strip().lower()
        if name in CHANNELS:
            return name
        if name not in ("", "auto", "none", "offline"):
            raise ValueError(f"未知的上传通道 {mode!r}；可用：{'/'.join(CHANNELS)}")
        raise GroupError("sync_partial", f"还没有通道探测结果（mode={mode!r}），这条先排队")
    caps = _probe(mode)
    if not caps:
        raise GroupError("sync_partial", "通道探测结果认不出来（要 dict / 可用通道列表），这条先排队")
    for name in CHANNELS:
        if caps.get(name):
            return name
    raise GroupError("sync_partial", "现在没有任何可用通道（本机/同网/公网/通道都不通），这条先排队")


# ---------------------------------------------------------------------------
# 分块计划
# ---------------------------------------------------------------------------


def plan_chunks(manifest: Mapping[str, Any], *, bulk: bool = True, bulk_threshold: int = BULK_BYTES,
                chunk_bytes: int = FILE_CHUNK_BYTES, channel: str | None = None) -> list[dict[str, Any]]:
    """清单 → 逐对象的分块计划。

    `bulk=True` 时超过 `bulk_threshold`（默认 8MB）的对象走 bulk 流通道；`channel` 给了就整包都用它
    （例如已经确定走 relay），并在每项上标出软限速率。
    """
    size_cap = max(1, int(chunk_bytes))
    out: list[dict[str, Any]] = []
    for obj in manifest.get("objects") or ():
        size = int(obj.get("bytes") or 0)
        use_bulk = bool(bulk) and size > int(bulk_threshold)
        entry_channel = channel or ("bulk" if use_bulk else "stream")
        chunks: list[dict[str, Any]] = []
        offset = 0
        index = 0
        while offset < size or index == 0:
            length = min(size_cap, max(0, size - offset))
            chunks.append({"index": index, "offset": offset, "bytes": length})
            offset += length
            index += 1
            if length == 0:
                break
        out.append({
            "path": str(obj.get("path")),
            "sha256": str(obj.get("sha256") or ""),
            "bytes": size,
            "mode": str(obj.get("mode") or ""),
            "channel": entry_channel,
            "bulk": use_bulk,
            "chunk_bytes": size_cap,
            "chunks": chunks,
            "throttle_bps": RELAY_BPS if entry_channel == "relay" else None,
            "resume": {"index": 0, "offset": 0},
        })
    return out


def _chunks_of(job: Mapping[str, Any]) -> list[dict[str, Any]]:
    if isinstance(job.get("chunks"), list):
        return [c for c in job["chunks"] if isinstance(c, Mapping)]
    total = int(job.get("bytes") or 0)
    size = int(job.get("chunk_bytes") or FILE_CHUNK_BYTES) or FILE_CHUNK_BYTES
    if total <= 0:
        return [{"index": 0, "offset": 0, "bytes": 0}]
    out = []
    offset, index = 0, 0
    while offset < total:
        length = min(size, total - offset)
        out.append({"index": index, "offset": offset, "bytes": length})
        offset += length
        index += 1
    return out


def _received_set(received: Any, chunks: list[dict[str, Any]]) -> set[int]:
    """已收到的块：整数 = 前 N 块（断线时最常见的写法）；可迭代 = 块序号；dict 认 received/done/offset。"""
    total = len(chunks)
    if received is None:
        return set()
    if isinstance(received, Mapping):
        if received.get("received") is not None or received.get("done") is not None:
            return _received_set(received.get("received") or received.get("done"), chunks)
        if received.get("offset") is not None:
            return _received_set_by_offset(int(received["offset"]), chunks)
        return set()
    if isinstance(received, bool):
        return set(range(total)) if received else set()
    if isinstance(received, int):
        return set(range(max(0, min(total, received))))
    out: set[int] = set()
    try:
        items = list(received)
    except TypeError:
        return out
    for item in items:
        if isinstance(item, Mapping):
            value = item.get("index")
        else:
            value = item
        try:
            out.add(int(value))
        except (TypeError, ValueError):
            continue
    return {i for i in out if 0 <= i < total}


def _received_set_by_offset(offset: int, chunks: list[dict[str, Any]]) -> set[int]:
    out = set()
    for chunk in chunks:
        end = int(chunk.get("offset") or 0) + int(chunk.get("bytes") or 0)
        if end <= offset:
            out.add(int(chunk.get("index") or 0))
    return out


def resume_point(job: Mapping[str, Any], received: Any = 0) -> dict[str, Any]:
    """断点：`job` 是 plan_chunks 的一项（或带 chunks/bytes 的同步任务），`received` 是已收到的块。"""
    chunks = _chunks_of(job)
    total = len(chunks)
    done = _received_set(received, chunks)
    pending = [c for c in chunks if int(c.get("index") or 0) not in done]
    counts = len(done)
    nxt = pending[0] if pending else None
    percent = round(100.0 * counts / total, 1) if total else 100.0
    state = "synced" if not pending else ("pending" if counts == 0 else "partial")
    if job.get("error") and pending:
        state = "blocked"
    return {
        "job_id": str(job.get("job_id") or job.get("path") or ""),
        "total_chunks": total,
        "received": sorted(done),
        "pending": pending,
        "done": not pending,
        "percent": percent,
        "resume_from": int(nxt.get("index") or 0) if nxt else total,
        "offset": int(nxt.get("offset") or 0) if nxt else int(job.get("bytes") or 0),
        "state": state,
    }


def state_of(job: Mapping[str, Any], received: Any = 0) -> str:
    """给前端的一个字：pending / partial / synced / blocked。"""
    return str(resume_point(job, received)["state"])


def ensure_room(root: str | Path, need: int, *, reserve: int | None = None) -> int:
    """写包前查盘：走 base/diskspace 的三档线，不够就抛 disk_full（不静默丢任务）。"""
    from ..base import diskspace

    try:
        return diskspace.ensure(root, int(need), reserve)
    except diskspace.DiskLow as exc:
        raise GroupError("disk_full", str(exc)) from exc


# ---------------------------------------------------------------------------
# 离线队列
# ---------------------------------------------------------------------------


class OfflineQueue:
    """断网期间把「要传的东西」排在本机内存里；联网后按入队顺序补传。

    - 入队不阻塞本地记录（T-161：断网时本地迭代照记）。
    - key 默认用 bundle_id：同一个包重复发布只排一条（重复发布幂等）。
    - drain 严格按序：某一条发送失败就停在那一条，后面的不插队（补传后账本顺序不乱）。
    """

    def __init__(self, *, limit: int = 1000, clock: Callable[[], float] = time.time) -> None:
        self.limit = int(limit)
        self.clock = clock
        self._items: deque[dict[str, Any]] = deque()
        self._keys: set[str] = set()
        self._seq = 0
        self.history: list[dict[str, Any]] = []

    def __len__(self) -> int:
        return len(self._items)

    def pending(self) -> list[dict[str, Any]]:
        return list(self._items)

    def keys(self) -> list[str]:
        return [str(i.get("key")) for i in self._items]

    def enqueue(self, item: Mapping[str, Any], *, key: str | None = None) -> dict[str, Any]:
        """入队；同一个 key 已在队里就是幂等的（queued=False，返回原来的位置）。"""
        rec = dict(item)
        k = str(key or rec.get("key") or rec.get("bundle_id") or rec.get("project_id") or "")
        if not k:
            raise ValueError("入队条目要有 key / bundle_id / project_id 之一（补传要靠它做幂等）")
        rec["key"] = k
        if k in self._keys:
            return {"queued": False, "duplicate": True, "key": k, "seq": rec.get("seq"),
                    "position": self.keys().index(k), "queued_count": len(self._items)}
        if len(self._items) >= self.limit:
            raise GroupError("sync_partial", f"待传队列已满（{self.limit} 条），先让这些传完")
        self._seq += 1
        rec["seq"] = self._seq
        rec.setdefault("queued_at", self.clock())
        self._items.append(rec)
        self._keys.add(k)
        return {"queued": True, "duplicate": False, "key": k, "seq": self._seq,
                "position": len(self._items) - 1, "queued_count": len(self._items)}

    def enqueue_publish(self, project_id: str, *, bundle_id: str = "", manifest: Mapping[str, Any] | None = None,  # default-ok: 队列行 id：空=入队时生成
                        channel: str = "", reason: str = "") -> dict[str, Any]:
        """发布事件的便捷入队：key 用 bundle_id（没给就用 project_id + 对象指纹）。"""
        key = str(bundle_id or (manifest or {}).get("bundle_id") or project_id)
        item = {"kind": "publish", "project_id": str(project_id), "bundle_id": str(bundle_id or key),
                "channel": channel, "reason": reason, "manifest": dict(manifest or {}),
                "state": "pending"}
        return self.enqueue(item, key=key)

    def drain(self, send: Callable[[dict[str, Any]], bool], *, limit: int | None = None) -> dict[str, Any]:
        """按序补传：send(item) 返回真值算送出（出队），假值/抛错就停在这里。"""
        sent: list[str] = []
        budget = len(self._items) if limit is None else max(0, int(limit))
        error = ""
        while self._items and budget > 0:
            item = self._items[0]
            try:
                ok = bool(send(item))
            except Exception as exc:  # noqa: BLE001  契约是「send 抛错就停在这一条」：send 由调用方给，抛什么都不能让补传队列中断
                ok = False
                error = f"{type(exc).__name__}: {exc}"
            if not ok:
                break
            self._items.popleft()
            self._keys.discard(str(item.get("key")))
            item["sent_at"] = self.clock()
            item["state"] = "synced"
            self.history.append({"key": item.get("key"), "seq": item.get("seq"), "state": "synced",
                                 "sent_at": item["sent_at"]})
            sent.append(str(item.get("key")))
            budget -= 1
        head = self._items[0] if self._items else {}
        return {"sent": sent, "sent_count": len(sent), "left": len(self._items), "error": error,
                "next_key": str(head.get("key") or ""), "state": "synced" if not self._items else "pending"}

    flush = drain

    def clear(self) -> None:
        self._items.clear()
        self._keys.clear()


def offline_queue(**kwargs: Any) -> OfflineQueue:
    """`offline_queue()` 的工厂写法（调用方直接拿一个内存队列，不碰库）。"""
    return OfflineQueue(**kwargs)


__all__ = [
    "BULK_BYTES", "CHANNEL_PRIORITY", "CHANNELS", "FILE_CHUNK_BYTES", "RELAY_BPS", "SYNC_STATES", "OfflineQueue",
    "ensure_room", "offline_queue", "pick_channel", "plan_chunks", "resume_point", "state_of",
]
