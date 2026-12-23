# Iteration 账本：`.familiar/iterations.jsonl` 的单写者追加器（Group 抽象 2；红线 R-02 的载体）。
#
# R-02：`iterations.jsonl` 是唯一追加写真相（单写者文件锁 + fsync），SQLite `iterations` 表与
# `ITERATION.md` 都只是纯函数派生的只读视图、可一键 rebuild。所以本模块只做三件事：
#   1) 追加三类事件（add / patch / tombstone），**不做原地修改**、不做正则改 MD；
#   2) 读回时容忍坏行（跳过并记行号，不阻塞整份账本，交给 doctor 报 ledger_corrupt）；
#   3) `fold()` 把事件流折成当前记录（patch 合并、tombstone 丢弃），供渲染器与投影器共用。
#
# 写入路径的双层锁（§2.2 抽象 2）：
#   进程内 `asyncio.Lock`（同一事件循环里 N 个协程串行）+ 跨进程文件锁（`oscompat.lock_nb`，多进程串行）；
#   拿不到跨进程锁按 `lock_timeout` 轮询、最多 `retries` 轮，仍失败抛 GroupError("ledger_busy")。
#   写成功必须 `os.fsync(fd)`：账本是真相，断电丢一行就是丢一段历史。
#
# 用法：
#   await append_events(path, [{"op": "add", "it_id": "it_0007", ...}])   # 协程里
#   append_events_sync(path, [event])                                     # 测试 / CLI 里
#   events, bad = read_events(path)
#   records = fold(events)                                                # 按 at 升序
from __future__ import annotations

import asyncio
import datetime as _dt
import errno
import json
import os
import threading
import time
from collections.abc import Iterable, Mapping
from typing import Any

from pam.group_core.errors import GroupError

from pam.base import oscompat  # 跨进程文件锁：POSIX 走 flock、Windows 走 msvcrt，平台差异只在 oscompat 里判
from pam.jobs import bg  # 长非 DB 任务走登记线程（各自执行资源，不占 db_write 名额）

OPS: frozenset[str] = frozenset({"add", "patch", "tombstone"})
SUMMARY_MAX = 200  # §3.2：summary ≤200 字
POLL_S = 0.02  # 跨进程锁轮询间隔
BAD_RAW_KEEP = 200  # bad_lines 里保留的原文片段长度

# 校验器（T-101 的 pam.group_core.schemas）：主力是 `validate_iteration`，函数名改了也还能挨个试。
# 拿不到就退回本模块的最小校验（op 合法、summary≤200、patch 带 target_it_id）。
# TODO(lead): schemas 落地后去掉降级，直接 import validate_iteration。
_SCHEMA_VALIDATOR_NAMES = ("validate_iteration", "validate_iteration_event", "validate_iteration_row")

_INPROC_MUTEX = threading.Lock()
_INPROC_LOCKS: dict[str, tuple[Any, asyncio.Lock]] = {}  # path -> (loop, Lock)：Lock 绑循环，跨循环要重建
_INPROC_RLOCKS: dict[str, threading.RLock] = {}  # 同步版：可重入哨兵


class _LockBusy(Exception):
    """内部信号：这一轮没拿到跨进程锁（不对外暴露，最终翻译成 ledger_busy）。"""


class _Sentinel:
    """无线程/无事件循环上下文时的可重入哨兵：不阻塞、不计数，只让调用继续走 flock。"""

    def __enter__(self) -> _Sentinel:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False

    async def __aenter__(self) -> _Sentinel:
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False


_SENTINEL = _Sentinel()


# ---------------------------------------------------------------- 路径与进程内锁


def _norm(path: str | os.PathLike[str]) -> str:
    return os.path.abspath(os.fspath(path))


def _async_guard(path: str) -> Any:
    """同一事件循环内的协程串行锁；拿不到运行中的循环就退化为哨兵。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return _SENTINEL
    with _INPROC_MUTEX:
        entry = _INPROC_LOCKS.get(path)
        if entry is None or entry[0] is not loop:  # pytest 每个用例一个新循环，绑错循环的锁要重建
            entry = (loop, asyncio.Lock())
            _INPROC_LOCKS[path] = entry
        return entry[1]


def _sync_guard(path: str) -> Any:
    """同步版：每路径一把可重入锁（同一线程可重入，跨线程串行）。"""
    with _INPROC_MUTEX:
        lock = _INPROC_RLOCKS.get(path)
        if lock is None:
            lock = threading.RLock()
            _INPROC_RLOCKS[path] = lock
        return lock


# ---------------------------------------------------------------- 校验


def _external_validator() -> Any:
    """惰性拿 group_core.schemas 的校验器；另一个 Worker 正在并行写，可能整个包都还没有。"""
    try:
        from pam.group_core import schemas  # 故意延迟到调用时才 import
    except ImportError:
        return None
    for name in _SCHEMA_VALIDATOR_NAMES:
        fn = getattr(schemas, name, None)
        if callable(fn):
            return fn
    return None


def _validate_minimal(event: Mapping[str, Any], *, index: int) -> None:
    """本模块的最小校验（schemas 没落地时的降级路径）：op 合法、summary≤200、patch 带 target_it_id。"""
    op = event.get("op")
    if op not in OPS:
        raise ValueError(f"event #{index}: op 必须是 {sorted(OPS)} 之一，收到 {op!r}")
    if op == "patch" and not event.get("target_it_id"):
        raise ValueError(f"event #{index}: patch 行必须带 target_it_id（否则不知道补哪一版）")
    if not (event.get("it_id") or (op != "add" and event.get("target_it_id"))):
        raise ValueError(f"event #{index}: {op} 行缺 it_id")
    summary = event.get("summary")
    if summary is not None:
        if not isinstance(summary, str):
            raise ValueError(f"event #{index}: summary 必须是字符串，收到 {type(summary).__name__}")
        if len(summary) > SUMMARY_MAX:
            raise ValueError(f"event #{index}: summary 超过 {SUMMARY_MAX} 字（实际 {len(summary)} 字）")


def _validate(event: Mapping[str, Any], *, index: int) -> Mapping[str, Any]:
    """最小校验 + schemas 校验；返回要落盘的 dict（schemas 会在它的返回值里做规范化）。"""
    _validate_minimal(event, index=index)
    fn = _external_validator()
    if fn is None:
        return event  # 降级：最小校验已过
    try:
        normalized = fn(dict(event))
    except TypeError:
        # 校验器名撞上但签名不是「收一个 dict」：当成拿不到校验器处理，别把好数据挡在门外。
        return event
    except GroupError:
        raise
    except Exception as exc:  # 校验器拒收：整批不落盘
        raise ValueError(f"event #{index}: schema 校验失败：{exc}") from exc
    return normalized if isinstance(normalized, Mapping) else event


def _encode(events: Iterable[Mapping[str, Any]] | Mapping[str, Any]) -> str:
    """校验 + 序列化成一次写入的载荷（每行一条，行尾 \\n，永不跨行）。"""
    if isinstance(events, Mapping):
        rows: list[Mapping[str, Any]] = [events]
    else:
        rows = list(events)
    out: list[str] = []
    for i, ev in enumerate(rows):
        if not isinstance(ev, Mapping):
            raise ValueError(f"event #{i}: 必须是 dict，收到 {type(ev).__name__}")
        ev = _validate(ev, index=i)
        out.append(json.dumps(dict(ev), ensure_ascii=False, separators=(",", ":"), default=str))
    return "".join(line + "\n" for line in out)


# ---------------------------------------------------------------- 跨进程锁


def _flock_try(fd: int) -> bool:
    """不等待地抢锁：拿到 True / 别人占着 False。平台差异与 OSError 语义都交给 oscompat.lock_nb。"""
    try:
        return oscompat.lock_nb(fd)
    except OSError as exc:  # 文件系统不支持锁（部分网络盘）：退化成只有进程内锁，不阻断记账
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK, errno.ENOLCK, errno.EOPNOTSUPP):
            return False if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK) else True
        raise


def _flock_acquire(fd: int, timeout: float) -> None:
    deadline = time.monotonic() + max(0.0, float(timeout))
    while True:
        if _flock_try(fd):
            return
        if time.monotonic() >= deadline:
            raise _LockBusy()
        time.sleep(POLL_S)


def _flock_release(fd: int) -> None:
    oscompat.unlock(fd)  # 关 fd 时内核也会放锁，unlock 内部已吞掉 OSError


def _write_all(fd: int, data: bytes) -> None:
    written = 0
    while written < len(data):
        written += os.write(fd, data[written:])


def _ends_with_newline(fd: int) -> bool:
    """O_APPEND 下写入永远在文件尾；上一轮若崩在半行里，先补一个 \\n，避免两次写入粘成一行。"""
    size = os.lseek(fd, 0, os.SEEK_END)
    if size == 0:
        return True
    os.lseek(fd, size - 1, os.SEEK_SET)
    return os.read(fd, 1) == b"\n"


def _append_locked(path: str, payload: str, lock_timeout: float) -> int:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        _flock_acquire(fd, lock_timeout)  # 拿不到抛 _LockBusy
        try:
            prefix = "" if _ends_with_newline(fd) else "\n"
            body = (prefix + payload).encode("utf-8")
            _write_all(fd, body)
            os.fsync(fd)  # 真相落盘：不 fsync 就等于把历史交给页缓存
        finally:
            _flock_release(fd)
    finally:
        os.close(fd)
    return payload.count("\n")


def _append_with_retries(path: str, payload: str, lock_timeout: float, retries: int) -> int:
    attempts = max(1, int(retries))
    for attempt in range(attempts):
        try:
            return _append_locked(path, payload, lock_timeout)
        except _LockBusy:
            if attempt == attempts - 1:
                break
    raise GroupError(
        "ledger_busy",
        f"{os.path.basename(path)} 在 {lock_timeout}s × {attempts} 次内没拿到写锁，稍后重试",
    )


# ---------------------------------------------------------------- 对外：追加


async def append_events(
    path: str | os.PathLike[str],
    events: Iterable[Mapping[str, Any]] | Mapping[str, Any],
    *,
    lock_timeout: float = 2.0,
    retries: int = 3,
) -> int:
    """协程版追加：进程内 asyncio.Lock + 跨进程 flock + fsync。返回写入的行数。"""
    payload = _encode(events)  # 校验在先：坏事件不占锁、不落盘
    if not payload:
        return 0
    p = _norm(path)
    async with _async_guard(p):
        # flock 是阻塞式系统调用，扔到线程池里等，别把事件循环钉住
        return await bg.current().thread(_append_with_retries, p, payload, lock_timeout, retries, kind="data_controls", name="iteration.ledger.append", settle=True)


def append_events_sync(
    path: str | os.PathLike[str],
    events: Iterable[Mapping[str, Any]] | Mapping[str, Any],
    *,
    lock_timeout: float = 2.0,
    retries: int = 3,
) -> int:
    """同步版追加（测试 / CLI / 采集管线的非协程线程用）。锁语义与协程版一致。"""
    payload = _encode(events)
    if not payload:
        return 0
    p = _norm(path)
    with _sync_guard(p):
        return _append_with_retries(p, payload, lock_timeout, retries)


# ---------------------------------------------------------------- 对外：读取与折叠


def read_events(path: str | os.PathLike[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """读回账本：返回 (events, bad_lines)。

    坏行（截断的半行、非 JSON、非对象、op 不认识）一律跳过，**不抛异常**；bad_lines 每项
    `{"line": 行号(1-based), "raw": 原文片段(≤200 字), "error": 原因}`，交给 doctor 报 ledger_corrupt。
    文件不存在等于空账本。
    """
    p = _norm(path)
    try:
        with open(p, "rb") as fh:
            raw = fh.read()
    except FileNotFoundError:
        return [], []
    except OSError as exc:  # 权限/IO 故障也不抛，交给上层决定是否报 ledger_corrupt
        return [], [{"line": 0, "raw": "", "error": f"read_failed: {exc}"}]

    events: list[dict[str, Any]] = []
    bad: list[dict[str, Any]] = []
    text = raw.decode("utf-8", errors="replace")
    for lineno, line in enumerate(text.split("\n"), start=1):
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except (ValueError, RecursionError) as exc:
            bad.append({"line": lineno, "raw": s[:BAD_RAW_KEEP], "error": f"json: {exc}"})
            continue
        if not isinstance(obj, dict):
            bad.append({"line": lineno, "raw": s[:BAD_RAW_KEEP], "error": f"not_object: {type(obj).__name__}"})
            continue
        if obj.get("op") not in OPS:
            bad.append({"line": lineno, "raw": s[:BAD_RAW_KEEP], "error": f"bad_op: {obj.get('op')!r}"})
            continue
        events.append(obj)
    return events, bad


def _at_key(rec: Mapping[str, Any], seq: int) -> tuple:
    """排序键：能解析的 ISO 时间优先，其次原文，最后缺失；同键用出现序号稳定。"""
    at = rec.get("at")
    if isinstance(at, str) and at:
        try:
            return (0, _dt.datetime.fromisoformat(at).timestamp(), seq)
        except ValueError:
            return (1, at, seq)
    return (2, 0.0, seq)


def _merge_value(cur: Any, new: Any, *, key: str) -> Any:
    if key in ("changes",) and isinstance(cur, list) and isinstance(new, list):
        out = list(cur)
        seen = {json.dumps(c, ensure_ascii=False, sort_keys=True, default=str) for c in out}
        for item in new:
            sig = json.dumps(item, ensure_ascii=False, sort_keys=True, default=str)
            if sig not in seen:
                seen.add(sig)
                out.append(item)
        return out
    if key in ("flags",) and isinstance(cur, list) and isinstance(new, list):
        return list(cur) + [x for x in new if x not in cur]
    if isinstance(cur, dict) and isinstance(new, dict):
        merged = dict(cur)
        merged.update(new)
        return merged
    return new


def _normalize_add(ev: Mapping[str, Any]) -> dict[str, Any]:
    rec = dict(ev)
    rec.setdefault("op", "add")
    rec["it_id"] = str(rec.get("it_id") or "")
    rec["at"] = rec.get("at") if isinstance(rec.get("at"), str) else ""
    rec["changes"] = [dict(c) for c in rec.get("changes") or [] if isinstance(c, Mapping)]
    rec["flags"] = [str(f) for f in rec.get("flags") or []]
    rec["summary"] = rec.get("summary") if isinstance(rec.get("summary"), str) else ""
    rec.setdefault("visibility", "team")
    if not isinstance(rec.get("checkpoint"), dict):
        rec["checkpoint"] = {}
    if rec.get("review") is not None and not isinstance(rec.get("review"), dict):
        rec["review"] = None
    return rec


# patch 行本身也是一条 §3.2 必填字段齐全的账本行，但只有「补记类」字段能改原记录：
# 身份类字段（it_id / version / at / by / session_id / parent / project_id / checkpoint）属于原始版本，
# 补记不许改写——否则一次补 review 就把当时的版本号、会话、模型指纹全换掉了。
_PATCH_IMMUTABLE = frozenset({
    "op", "it_id", "target_it_id", "at", "by", "session_id", "version", "parent",
    "project_id", "checkpoint", "schema", "origin_kind", "backfilled", "confidence",
})


def _apply_patch(rec: dict[str, Any], patch: Mapping[str, Any]) -> None:
    for key, val in patch.items():
        if key == "at":  # patch 自己的时间不覆盖原始版本时间，另存一份供审计
            rec["patched_at"] = val
            continue
        if key in _PATCH_IMMUTABLE:
            continue
        if key in rec:
            rec[key] = _merge_value(rec[key], val, key=key)
        else:
            rec[key] = val


def fold(events: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """把事件流折成当前记录：patch 合并进对应 add 行、tombstone 丢弃该行，按 `at` 升序返回。

    纯函数，无 IO：渲染器、SQLite 投影、doctor 漂移检测都从这里拿同一份记录。
    指向不存在 add 的 patch 直接忽略（多半是坏行被跳过后留下的孤儿）。
    """
    records: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    tombstones: list[str] = []

    for ev in events:
        if not isinstance(ev, Mapping):
            continue
        op = ev.get("op") or "add"  # 投影表 / 手工记录可能不带 op：按 add 处理，别丢数据
        if op == "add":
            rec = _normalize_add(ev)
            it = rec["it_id"]
            if it in records:
                _apply_patch(records[it], ev)  # 同一 it 重复 add：当补丁处理，别造两条
            else:
                records[it] = rec
                order.append(it)
        elif op == "patch":
            target = ev.get("target_it_id")
            if isinstance(target, str) and target in records:
                _apply_patch(records[target], ev)
        elif op == "tombstone":
            target = ev.get("target_it_id") or ev.get("it_id")
            if isinstance(target, str) and target:
                tombstones.append(target)

    dead = set(tombstones)
    rank = {it: i for i, it in enumerate(order)}  # 同 at 时按账本里的出现顺序稳定排序
    alive = [records[it] for it in order if it not in dead]
    return sorted(alive, key=lambda rec: _at_key(rec, rank[rec["it_id"]]))


__all__ = [
    "OPS",
    "SUMMARY_MAX",
    "append_events",
    "append_events_sync",
    "fold",
    "read_events",
]
