"""T-103：`iterations.jsonl` 单写者追加器（asyncio.Lock + fcntl.flock + fsync + 坏行容忍 + ledger_busy）。

压测口径对齐 §4.2 T-103 验收：10 个进程各追加 100 行（共 1000 行）——0 丢行、0 粘包、逐行可
`json.loads`、`at` 全可解析且严格可比（排序得到全序）。另覆盖：尾部/中间坏行跳过不抛、锁超时
按 timeout×retries 抛 `ledger_busy`、patch 合并、tombstone 过滤、事件校验。
"""
from __future__ import annotations

import asyncio
import json
import multiprocessing as mp
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from pam.group_core.errors import GroupError
from pam.iteration import append_events, append_events_sync, fold, read_events

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows 没有 fcntl，锁超时用例跳过
    fcntl = None

# 3.12 会对「多线程进程里 fork」发 DeprecationWarning；这里就是要 fork（起步快、子进程不用重新 import pam），
# 子进程只做追加写、不碰锁以外的共享状态，静音这条噪声即可。
pytestmark = pytest.mark.filterwarnings("ignore:This process .* is multi-threaded:DeprecationWarning")

# fork 起步快、不重新 import pam（spawn 会把整套依赖重跑一遍，100 行 × 10 进程没必要）
CTX = mp.get_context("fork")
PROCS = 10
PER_PROC = 100
TZ = timezone(timedelta(hours=8))
BASE = datetime(2026, 12, 11, 19, 0, 0, tzinfo=TZ)


def make_event(pidx: int = 0, idx: int = 0, **over: object) -> dict:
    """一条 §3.2 必填字段齐全的 add 事件；at 由 (pidx, idx) 唯一决定，方便做集合比对。"""
    at = BASE + timedelta(seconds=pidx * PER_PROC + idx)
    ev = {
        "op": "add",
        "it_id": f"it_{pidx:02d}{idx:04d}",
        "project_id": "prj_7f3c1a",
        "version": f"v0.{pidx}{idx:02d}",
        "parent": None,
        "at": at.isoformat(),
        "by": f"mem_w{pidx:02d}",
        "session_id": f"sess_{pidx:02d}_{idx:04d}",
        "checkpoint": {
            "id": f"ck_{pidx:02d}{idx:03d}",
            "prompt": "补全毛利率变动分析",
            "inputs": [{"path": "底稿/2025财务明细.xlsx", "sha": "abc", "bytes": 281034, "present": True}],
            "model": {"id": "m_default", "profile": "default"},
            "tools_allowed": ["file.read"],
            "external_actions": [],
        },
        "changes": [{"path": "交付物/反馈意见_v2.docx", "op": "modify", "bytes": 91234, "summary": "新增 3.2 节"}],
        "summary": f"第 {pidx:02d} 个进程的第 {idx:03d} 条",
        "flags": [],
        "visibility": "team",
    }
    ev.update(over)
    return ev


def _writer(path_str: str, pidx: int, per_proc: int) -> None:
    """子进程：逐条追加（一条一次锁，才真压得住 flock）。"""
    for j in range(per_proc):
        append_events_sync(path_str, [make_event(pidx, j)], lock_timeout=5.0, retries=5)


def _hold_lock(path_str: str, hold_s: float, ready) -> None:
    """子进程：把跨进程写锁抓住 hold_s 秒，用来逼出 ledger_busy。"""
    fd = os.open(path_str, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        ready.set()
        time.sleep(hold_s)
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


# ---------------------------------------------------------------- 并发压测


def test_ten_processes_append_thousand_rows(tmp_path: Path) -> None:
    """10 进程 × 100 行：0 丢行、0 粘包、逐行可解析、at 可比。"""
    path = tmp_path / ".familiar" / "iterations.jsonl"
    t0 = time.monotonic()
    procs = [CTX.Process(target=_writer, args=(str(path), p, PER_PROC)) for p in range(PROCS)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(120)
        assert p.exitcode == 0, f"写入进程异常退出：{p.exitcode}"
    elapsed = time.monotonic() - t0
    assert elapsed < 60, f"并发追加太慢：{elapsed:.1f}s"

    raw = path.read_bytes()
    assert raw.endswith(b"\n"), "最后一行没有换行：写入被截断"
    raw_lines = [ln for ln in raw.decode("utf-8").split("\n") if ln.strip()]
    assert len(raw_lines) == PROCS * PER_PROC, f"原始行数 {len(raw_lines)} != {PROCS * PER_PROC}（粘包或丢行）"
    for ln in raw_lines:  # 逐行可解析：一行一个完整 JSON 对象
        assert isinstance(json.loads(ln), dict)

    events, bad = read_events(path)
    assert bad == [], f"不该有坏行：{bad[:3]}"
    assert len(events) == PROCS * PER_PROC

    expected = {make_event(p, j)["it_id"] for p in range(PROCS) for j in range(PER_PROC)}
    got = [ev["it_id"] for ev in events]
    assert len(set(got)) == len(got), "出现重复 it_id：有行被写了两次"
    assert set(got) == expected, "it_id 集合对不上：有行丢失"

    # 行序按 at 可比：每条 at 都能解析，且互不相同（于是按 at 排序得到全序，不依赖写入交错）
    stamps = [datetime.fromisoformat(ev["at"]) for ev in events]
    assert len(set(stamps)) == len(stamps), "at 有重复，排序得不到全序"

    folded = fold(events)
    assert len(folded) == PROCS * PER_PROC
    ordered = [datetime.fromisoformat(rec["at"]) for rec in folded]
    assert ordered == sorted(ordered), "fold 没按 at 升序返回"


async def _gather(path: Path, n: int) -> None:
    await asyncio.gather(*[append_events(path, [make_event(0, i)]) for i in range(n)])


async def test_async_append_serializes_concurrent_tasks(tmp_path: Path) -> None:
    """同一事件循环里 20 个协程并发追加：进程内 asyncio.Lock 保证串行，一行不丢。"""
    path = tmp_path / "iterations.jsonl"
    await _gather(path, 20)
    events, bad = read_events(path)
    assert bad == []
    assert [ev["it_id"] for ev in events] == [f"it_00{i:04d}" for i in range(20)]


# ---------------------------------------------------------------- 坏行容忍


def test_read_events_skips_truncated_tail(tmp_path: Path) -> None:
    """文件尾被截断成半截 JSON：跳过该行、记行号与原文，不抛；后续追加不粘到坏行上。"""
    path = tmp_path / "iterations.jsonl"
    append_events_sync(path, [make_event(0, 0), make_event(0, 1)])
    with open(path, "a", encoding="utf-8") as fh:
        fh.write('{"op":"add","it_id":"it_half","summary":"写到一半就断电')

    events, bad = read_events(path)
    assert [ev["it_id"] for ev in events] == ["it_000000", "it_000001"]
    assert len(bad) == 1
    assert bad[0]["line"] == 3
    assert "it_half" in bad[0]["raw"]
    assert bad[0]["raw"].startswith('{"op":"add"')

    # 坏行还在文件尾时继续追加：新行必须自成一行（否则坏行会把好行一起吃掉）
    append_events_sync(path, [make_event(0, 2)])
    events2, bad2 = read_events(path)
    assert [ev["it_id"] for ev in events2] == ["it_000000", "it_000001", "it_000002"]
    assert len(bad2) == 1 and bad2[0]["line"] == 3


def test_read_events_skips_corrupt_middle_line(tmp_path: Path) -> None:
    """中间一行坏掉不阻塞整份账本（doctor 据此报 ledger_corrupt，读取继续）。"""
    path = tmp_path / "iterations.jsonl"
    good_a = json.dumps(make_event(0, 0), ensure_ascii=False, separators=(",", ":"))
    good_b = json.dumps(make_event(0, 1), ensure_ascii=False, separators=(",", ":"))
    path.write_text(f"{good_a}\n<<<not json>>>\n{good_b}\n", encoding="utf-8")

    events, bad = read_events(path)
    assert [ev["it_id"] for ev in events] == ["it_000000", "it_000001"]
    assert len(bad) == 1 and bad[0]["line"] == 2
    assert "<<<not json>>>" in path.read_text(encoding="utf-8"), "读取动作不许改动原文件"


def test_read_events_missing_file_is_empty(tmp_path: Path) -> None:
    assert read_events(tmp_path / "nope.jsonl") == ([], [])


def test_read_events_flags_unknown_op(tmp_path: Path) -> None:
    path = tmp_path / "iterations.jsonl"
    path.write_text('{"op":"rewrite","it_id":"it_x"}\n', encoding="utf-8")
    events, bad = read_events(path)
    assert events == []
    assert bad and bad[0]["error"].startswith("bad_op")


# ---------------------------------------------------------------- 锁超时


@pytest.mark.skipif(fcntl is None, reason="Windows 没有 fcntl，跨进程锁走 msvcrt")
def test_lock_timeout_raises_ledger_busy(tmp_path: Path) -> None:
    """别人把锁抓 0.8s，这边 lock_timeout=0.1 × retries=3：等满预算后抛 ledger_busy。"""
    path = tmp_path / "iterations.jsonl"
    path.write_text("", encoding="utf-8")
    ready = CTX.Event()
    holder = CTX.Process(target=_hold_lock, args=(str(path), 0.8, ready))
    holder.start()
    try:
        assert ready.wait(5.0), "持锁进程没起来"
        t0 = time.monotonic()
        with pytest.raises(GroupError) as ei:
            append_events_sync(path, [make_event(0, 0)], lock_timeout=0.1, retries=3)
        waited = time.monotonic() - t0
        assert ei.value.code == "ledger_busy"
        assert ei.value.to_payload()["http"] == 409
        assert 0.2 <= waited < 0.8, f"应等满 lock_timeout×retries 且早于持锁结束：{waited:.2f}s"
        assert path.read_text(encoding="utf-8") == "", "没拿到锁就不许写一个字节"
    finally:
        holder.join(10)
    assert holder.exitcode == 0

    assert append_events_sync(path, [make_event(0, 0)]) == 1  # 锁放开后照常写
    assert [ev["it_id"] for ev in read_events(path)[0]] == ["it_000000"]


# ---------------------------------------------------------------- 折叠与校验


def test_fold_merges_patch_into_add(tmp_path: Path) -> None:
    """patch 合并进对应 add 行：review/摘要挂上去，行数不增加，版本身份字段不被改写。"""
    path = tmp_path / "iterations.jsonl"
    append_events_sync(path, [
        make_event(0, 0),
        make_event(0, 1, review={"id": "rv_1", "verdict": "pass", "score": 0.9}),
        # patch 行本身也是一条完整账本行（§3.2）：自己的 it_id + 指向目标的 target_it_id
        make_event(0, 500, op="patch", it_id="it_patch_0000", target_it_id="it_000000",
                   version="v9.9", by="mem_wangwu", session_id="sess_patch",
                   summary="修订后的摘要",
                   review={"id": "rv_2", "verdict": "suspect", "score": 0.42},
                   flags=["context_gap"]),
    ])
    records = fold(read_events(path)[0])
    assert [r["it_id"] for r in records] == ["it_000000", "it_000001"]
    first = records[0]
    assert first["summary"] == "修订后的摘要"
    assert first["review"] == {"id": "rv_2", "verdict": "suspect", "score": 0.42}
    assert first["flags"] == ["context_gap"]
    # 补记不许改写原始版本的身份字段
    assert first["at"] == make_event(0, 0)["at"], "patch 不许改写原始版本时间"
    assert first["version"] == make_event(0, 0)["version"]
    assert first["session_id"] == make_event(0, 0)["session_id"]
    assert first["by"] == make_event(0, 0)["by"]
    assert first["patched_at"] == make_event(0, 500)["at"]


def test_fold_drops_tombstoned_rows(tmp_path: Path) -> None:
    path = tmp_path / "iterations.jsonl"
    append_events_sync(path, [
        make_event(0, 0), make_event(0, 1), make_event(0, 2),
        make_event(0, 600, op="tombstone", it_id="it_tomb_0000", target_it_id="it_000001"),
    ])
    records = fold(read_events(path)[0])
    assert [r["it_id"] for r in records] == ["it_000000", "it_000002"]


def test_fold_ignores_orphan_patch() -> None:
    records = fold([
        {"op": "add", "it_id": "it_0001", "at": "2026-12-11T19:00:00+08:00"},
        {"op": "patch", "it_id": "it_9999", "target_it_id": "it_9999", "summary": "孤儿补丁"},
    ])
    assert [r["it_id"] for r in records] == ["it_0001"]


def test_fold_sorts_by_at_ascending_out_of_order_input() -> None:
    records = fold([
        {"op": "add", "it_id": "it_0003", "at": "2026-12-11T21:00:00+08:00"},
        {"op": "add", "it_id": "it_0001", "at": "2026-12-11T19:00:00+08:00"},
        {"op": "add", "it_id": "it_0002", "at": "2026-12-11T20:00:00+08:00"},
    ])
    assert [r["it_id"] for r in records] == ["it_0001", "it_0002", "it_0003"]


def test_patch_without_target_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "iterations.jsonl"
    with pytest.raises(ValueError, match="target_it_id"):
        append_events_sync(path, [{"op": "patch", "it_id": "it_000000", "summary": "补一下"}])
    assert not path.exists(), "校验失败的事件不该创建文件"


def test_bad_op_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="op"):
        append_events_sync(tmp_path / "iterations.jsonl", [{"op": "rewrite", "it_id": "it_1"}])


def test_summary_over_200_chars_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="200"):
        append_events_sync(tmp_path / "iterations.jsonl", [make_event(0, 0, summary="长" * 201)])


def test_append_returns_row_count_and_creates_parent(tmp_path: Path) -> None:
    path = tmp_path / "deep" / ".familiar" / "iterations.jsonl"
    assert append_events_sync(path, [make_event(0, 0), make_event(0, 1)]) == 2
    assert append_events_sync(path, []) == 0
    assert len(read_events(path)[0]) == 2


async def test_async_append_uses_registered_thread_not_db_write(tmp_path: Path, app, monkeypatch) -> None:
    """账本追加的跨进程锁等待 / fsync 在登记线程里做，不占 db_write，事件循环与控制面写不受阻。"""
    import threading

    from pam.iteration import ledger as ledger_mod
    from pam.store.db import write_off_loop

    entered, release = threading.Event(), threading.Event()

    def blocking_append(*_args, **_kwargs):
        entered.set()
        assert release.wait(10)
        return 1

    monkeypatch.setattr(ledger_mod, "_append_with_retries", blocking_append)
    task = asyncio.create_task(append_events(tmp_path / "iterations.jsonl", [make_event(0, 0)]))
    try:
        for _ in range(300):
            if entered.is_set():
                break
            await asyncio.sleep(0.01)
        assert entered.is_set(), "账本追加没进入"
        threads = app.job_manager.bg.status()["threads"]
        assert [(r["thread_kind"], r["name"]) for r in threads if r["name"] == "iteration.ledger.append"] == [("data_controls", "iteration.ledger.append")]
        assert app.job_manager.resources.usage("data_controls").occupied == 1
        assert app.job_manager.resources.usage("db_write").occupied == 0
        await asyncio.wait_for(write_off_loop(app.db.kv_set, "control.probe", "ok"), 1.0)
    finally:
        release.set()
    assert await asyncio.wait_for(task, 5) == 1
    assert app.job_manager.resources.usage("data_controls").occupied == 0
