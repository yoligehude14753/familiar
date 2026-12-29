# 后台循环与散任务登记（M42：jobs/bg.py + 门面 spawn / loop / thread / stop_all + gateway.serve 的起停段）。
from __future__ import annotations

import asyncio
import logging
import socket
import threading
import time

import pytest

from pam.jobs import bg, policy
from pam.jobs.bg import Bg
from pam.store.db import write_off_loop

KIND = "heavy_selftest"


@pytest.fixture
def jm(app):
    assert app.db.fts_settle()  # 开库的 db.fts_scrub 也登记在这本账里，先等它做完再测线程起停。
    return app.job_manager


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# ---------- spawn ----------
async def test_spawn_failure_is_logged_and_recorded(jm, caplog):
    async def boom():
        raise RuntimeError("炸了")

    async def fine():
        await asyncio.sleep(0.05)
        return 7

    with caplog.at_level(logging.ERROR, logger="pam.jobs"):
        bad = jm.spawn(boom(), name="bad", owner="o1")
        ok = jm.spawn(fine(), name="ok", owner="o1")
        assert jm.bg.count("o1") == 2
        assert await ok == 7  # 别的任务不受影响
        await asyncio.gather(bad, return_exceptions=True)
        await asyncio.sleep(0)
    assert "炸了" in caplog.text and "bad" in caplog.text
    st = jm.bg.status()
    assert [f["name"] for f in st["failures"]] == ["bad"] and "RuntimeError" in st["failures"][0]["error"]
    assert jm.bg.names() == []  # 结束自动出账（成功的、失败的都是）
    assert jm.bg.summary()["failed"] == 1


async def test_spawn_records_origin_and_counts_by_owner(jm):
    stop = asyncio.Event()
    t1 = jm.spawn(stop.wait(), name="a", owner="x")
    t2 = jm.spawn(stop.wait(), name="b", owner="y")
    row = jm.status()["bg_tasks"][0]
    assert row["name"] == "a" and row["where"].startswith("test_jobs_bg.py:") and row["started_at"] > 0
    assert jm.bg.count("x") == 1 and jm.bg.count("y") == 1 and jm.bg.count() == 2
    stop.set()
    await asyncio.gather(t1, t2)
    assert jm.bg.count() == 0


# ---------- loop ----------
async def test_loop_survives_a_failing_beat_and_records_beats(jm, caplog):
    stop = asyncio.Event()
    n = []

    async def tick():
        n.append(1)
        await asyncio.sleep(0.02)
        if len(n) == 2:
            raise ValueError("这一拍坏了")

    with caplog.at_level(logging.ERROR, logger="pam.jobs"):
        t = jm.loop("lp", tick, every_s=0.01, stop=stop)
        while len(n) < 4:
            await asyncio.sleep(0.01)
    row = jm.status()["bg_loops"][0]
    assert row["name"] == "lp" and row["beats"] >= 3 and row["errors"] == 1 and "ValueError" in row["last_error"]
    assert row["last_beat_at"] and row["last_beat_ms"] >= 15  # 最近一拍的时间和耗时
    assert "这一拍坏了" in caplog.text
    stop.set()
    await asyncio.wait_for(t, 2)
    assert jm.bg.count() == 0


async def test_loop_first_delay_dynamic_interval_and_tick_return(jm):
    stop = asyncio.Event()
    at = []
    t0 = time.monotonic()

    def tick():
        at.append(time.monotonic() - t0)
        return 0.05 if len(at) == 1 else None  # 第一拍之后下一拍改用 0.05，之后用 every_s

    t = jm.loop("dyn", tick, every_s=lambda: 0.3, first_delay_s=0.1, stop=stop)
    await asyncio.sleep(0.35)
    stop.set()
    await asyncio.wait_for(t, 2)
    assert 0.09 <= at[0] < 0.25 and 0.04 <= at[1] - at[0] < 0.2 and len(at) in (2, 3)


async def test_loop_stops_during_first_delay(jm):
    stop = asyncio.Event()
    t = jm.loop("late", lambda: pytest.fail("不该跑"), every_s=1, first_delay_s=5, stop=stop)
    await asyncio.sleep(0.02)
    stop.set()
    await asyncio.wait_for(t, 1)


# ---------- stop_all ----------
async def test_stop_all_cancels_waits_and_reports_stragglers(jm):
    stop = asyncio.Event()
    seen = {}

    async def polite():  # wait 停法：收到 stop 自己收尾
        await stop.wait()
        seen["polite_stop_was_set"] = True
        await asyncio.sleep(0.05)

    release = asyncio.Event()

    async def stubborn():  # 取消也不退（吞掉取消），直到测试放行
        while not release.is_set():
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                pass

    async def forever():
        await asyncio.sleep(999)

    ext = asyncio.ensure_future(asyncio.sleep(999))
    jm.spawn(polite(), name="polite", mode="wait", stop=stop, grace_s=2)
    jm.spawn(forever(), name="cancelme")
    stub = jm.spawn(stubborn(), name="stubborn")
    jm.spawn(ext, name="owned_elsewhere", mode="external")
    await asyncio.sleep(0)  # 让每个任务先跑起来（没起跑就取消，协程体根本不执行）
    t0 = time.monotonic()
    left = await jm.stop_all(0.5)
    assert left == ["stubborn"]  # 到点没停下来的名字；external 不算也不被取消
    assert seen == {"polite_stop_was_set": True} and time.monotonic() - t0 < 3
    assert not ext.cancelled() and "owned_elsewhere" in jm.bg.names()
    ext.cancel()  # 它的主人收尾
    await asyncio.gather(ext, return_exceptions=True)
    await asyncio.sleep(0)
    assert jm.bg.names("task") == ["stubborn"]
    release.set()
    stub.cancel()
    await asyncio.gather(stub, return_exceptions=True)


async def test_stop_all_wait_mode_cancels_after_grace(jm):
    stop = asyncio.Event()

    async def slow():
        try:
            await asyncio.sleep(999)
        except asyncio.CancelledError:
            seen.append("cancelled")
            raise

    seen = []
    jm.spawn(slow(), name="slow", mode="wait", stop=stop, grace_s=0.1)
    assert await jm.stop_all(5) == [] and stop.is_set() and seen == ["cancelled"]


async def test_registry_is_empty_after_shutdown(jm):
    stop = asyncio.Event()
    jm.loop("l1", lambda: None, every_s=0.01, stop=stop)
    jm.loop("l2", lambda: None, every_s=0.01, stop=stop, mode="wait", grace_s=1)
    jm.spawn(asyncio.sleep(999), name="t1")
    assert jm.bg.summary()["loops"] == 2
    assert await jm.stop_all(2) == []
    await asyncio.sleep(0)
    assert jm.bg.names() == [] and jm.bg.summary() == {"loops": 0, "tasks": 0, "threads": 0, "failed": 0}


# ---------- thread ----------
@pytest.mark.parametrize("kind", ["control_read", "db_write"])
async def test_cancel_before_thread_start_returns_ticket_and_fences_late_dispatch(jm, monkeypatch, kind):
    ready, pending, calls = asyncio.Event(), [], []

    async def pause_dispatch(body, **kwargs):
        pending.append(body)
        ready.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(bg.to_thread, "run_sync", pause_dispatch)
    resource = policy.spec(kind).resource
    task = asyncio.create_task(jm.thread(calls.append, kind, kind=kind, settle=kind == "db_write"))
    await asyncio.wait_for(ready.wait(), 2)
    assert jm.resources.usage(resource).occupied == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not jm.bg.names("thread") and jm.resources.usage(resource).occupied == 0
    pending[0]()  # 派发已进队列但实际线程迟到，不能无票执行。
    assert not calls


@pytest.mark.parametrize("rollback", [False, True])
async def test_write_holds_ticket_through_commit_or_rollback_despite_repeated_cancel(app, jm, rollback):
    assert policy.spec("db_write").resource == "db_write"
    policy.override_resource("db_write", 1)
    policy.override("db_write", timeout_s=0.01)
    book, quota = jm.bg, jm.resources
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    calls, commits = [], []

    def write(value, *, key):
        calls.append(threading.get_ident())
        with app.db.write():
            app.db.kv_set(key, value)
            app.db.after_commit(lambda: commits.append(quota.usage("db_write").occupied))
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(5)
            if rollback:
                raise ValueError("rollback")

    task = asyncio.create_task(write_off_loop(write, "saved", key="writer_test"))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert calls[0] != threading.get_ident()
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.sleep(0.03)
        assert not task.done() and not commits
        assert quota.usage("db_write").occupied == 1
        assert "db.write" in book.names("thread")
        assert app.db.kv_get("writer_test") is None
        queued = asyncio.create_task(write_off_loop(calls.append, "queued"))
        await asyncio.sleep(0)
        assert quota.usage("db_write").waiting == 1
        queued.cancel()
        with pytest.raises(asyncio.CancelledError):
            await queued
        assert quota.usage("db_write").waiting == 0
    finally:
        release.set()
    with pytest.raises(ValueError if rollback else asyncio.CancelledError):
        await task
    assert len(calls) == 1 and commits == ([] if rollback else [1])
    assert app.db.kv_get("writer_test") == (None if rollback else "saved")
    assert quota.usage("db_write").occupied == 0 and "db.write" not in book.names("thread")


async def test_thread_queues_over_resource_capacity_and_times_out(jm):
    policy.override_resource("bg_test_res", 1)
    policy.override(KIND, where="thread", resource="bg_test_res", timeout_s=0.3)
    try:
        order = []

        def work(tag, secs):
            order.append(("start", tag))
            time.sleep(secs)
            order.append(("end", tag))
            return tag

        a = asyncio.ensure_future(jm.thread(work, "a", 0.15, kind=KIND, name="ta"))
        await asyncio.sleep(0.03)
        b = asyncio.ensure_future(jm.thread(work, "b", 0.0, kind=KIND, name="tb"))
        await asyncio.sleep(0.03)
        assert order == [("start", "a")]  # b 在名额外排队
        assert await a == "a" and await b == "b"
        assert order.index(("end", "a")) < order.index(("start", "b"))
        # 超时：不再等并报超时；线程继续跑到自己结束，账里 abandoned，结束才出账
        release = threading.Event()
        t0 = time.monotonic()
        with pytest.raises(TimeoutError):
            await jm.thread(release.wait, 5, kind=KIND, name="stuck")
        assert time.monotonic() - t0 < 2
        rows = jm.status()["bg_threads"]
        assert [(r["name"], r["state"]) for r in rows] == [("stuck", "abandoned")]
        release.set()
        for _ in range(100):
            if not jm.bg.count(kind="thread"):
                break
            await asyncio.sleep(0.01)
        assert jm.bg.count(kind="thread") == 0
        assert jm.bg.summary()["failed"] == 1  # 超时记成失败
    finally:
        policy.reset()


async def test_thread_without_resource_registers_without_queueing(jm):
    policy.override_resource("bg_test_res", 1)
    policy.override(KIND, where="thread", resource="bg_test_res", timeout_s=5)
    try:
        hold = threading.Event()
        occupied = asyncio.ensure_future(jm.thread(hold.wait, 5, kind=KIND, name="occupier"))
        await asyncio.sleep(0.03)
        policy.override("stream_asr_selftest", where="thread", resource="none", timeout_s=5)
        started = threading.Event()
        free = asyncio.ensure_future(jm.thread(started.set, kind="stream_asr_selftest", name="free"))
        await asyncio.wait_for(free, 1)  # 资源占满，resource = "none" 的类型照样立刻起
        assert started.is_set()
        assert "occupier" in jm.bg.names("thread")
        hold.set()
        await occupied
    finally:
        policy.reset()


async def test_thread_sync_from_worker_thread(jm):
    policy.override_resource("bg_test_res", 1)
    policy.override(KIND, where="thread", resource="bg_test_res", timeout_s=5)
    try:
        seen = {}

        def worker():  # 本身就在工作线程里：用同步形态登记
            def inner():
                seen["names_inside"] = jm.bg.names("thread")
                return 42

            return jm.thread_sync(inner, kind=KIND, name="inner")

        assert await jm.thread(worker, kind=KIND, name="outer") == 42  # 名额只有 1：同步形态不占名额，所以不死锁
        assert seen["names_inside"] in (["outer"], ["inner", "outer"], ["outer", "inner"])
        for _ in range(100):
            if not jm.bg.count(kind="thread"):
                break
            await asyncio.sleep(0.01)
        assert jm.bg.count(kind="thread") == 0
    finally:
        policy.reset()


async def test_thread_sync_on_loop_thread_is_refused(jm):
    jm.bg._loop = asyncio.get_running_loop()
    with pytest.raises(RuntimeError):
        jm.thread_sync(lambda: 1, kind=KIND)


def test_thread_sync_without_a_loop_just_runs():
    class J:  # 事件循环还没起：照样执行
        heavy_runner = None

    assert Bg(J()).thread_sync(lambda x: x + 1, 1, kind=KIND) == 2


# ---------- 拍式循环的增强（N17）：END / wake / on_exit / 每拍占用 ----------
async def test_loop_end_marker_finishes_the_loop_and_drops_the_entry():
    b, stop, n = Bg(None), asyncio.Event(), []  # type: ignore[arg-type]

    def tick():
        n.append(1)
        return bg.END if len(n) == 3 else 0

    await asyncio.wait_for(b.loop("once_done", tick, every_s=0, stop=stop), 2)
    assert n == [1, 1, 1] and b.names() == []


async def test_loop_wake_cuts_the_wait_short_and_on_exit_runs_on_stop_and_cancel():
    b, stop, wake, log = Bg(None), asyncio.Event(), asyncio.Event(), []  # type: ignore[arg-type]
    t = b.loop("w", lambda: log.append("beat"), every_s=60, stop=stop, wake=wake, on_exit=lambda: log.append("exit"))
    await asyncio.sleep(0.05)
    assert log == ["beat"]  # 第一拍马上做，之后等 60 s
    wake.set()
    await asyncio.sleep(0.05)
    assert log == ["beat", "beat"] and not wake.is_set()  # 被叫醒：提前一拍，醒来后清掉
    stop.set()
    await asyncio.wait_for(t, 2)
    assert log[-1] == "exit"
    t2 = b.loop("c", lambda: None, every_s=60, stop=asyncio.Event(), on_exit=lambda: log.append("exit2"))
    await asyncio.sleep(0.02)
    t2.cancel()
    await asyncio.gather(t2, return_exceptions=True)
    assert log[-1] == "exit2"


async def test_loop_records_how_long_a_beat_holds_the_event_loop(monkeypatch):
    """每拍占着事件循环的时间（不含 await 里等的）：同步 tick 整个算；异步 tick 只算每次被推进的那几段。超过 [work] beat_heavy_ms 记 slow_beats（long_beat 的不记）。"""
    monkeypatch.setattr(policy, "work", lambda k, d: 20 if k == "beat_heavy_ms" else d)
    b, stop = Bg(None), asyncio.Event()  # type: ignore[arg-type]

    def blocking():
        time.sleep(0.06)

    async def waiting():
        await asyncio.sleep(0.06)  # 等 60 ms，不占循环

    async def blocking_async():
        await asyncio.sleep(0)
        time.sleep(0.06)  # await 之后又同步占着

    ts = [b.loop("sync_block", blocking, every_s=60, stop=stop), b.loop("async_wait", waiting, every_s=60, stop=stop),
          b.loop("async_block", blocking_async, every_s=60, stop=stop), b.loop("long_ok", blocking, every_s=60, stop=stop, long_beat=True)]
    await asyncio.sleep(0.4)
    rows = {r["name"]: r for r in b.status()["loops"]}
    assert rows["sync_block"]["slow_beats"] == 1 and rows["sync_block"]["last_block_ms"] >= 50
    assert rows["async_wait"]["slow_beats"] == 0 and rows["async_wait"]["last_block_ms"] < 20 and rows["async_wait"]["last_beat_ms"] >= 50
    assert rows["async_block"]["slow_beats"] == 1
    assert rows["long_ok"]["slow_beats"] == 0 and rows["long_ok"]["max_block_ms"] >= 50  # 照记占用，只是不当「该拆」
    stop.set()
    await asyncio.wait_for(asyncio.gather(*ts), 2)


async def test_timed_wrapper_forwards_cancellation_and_return_value():
    b, stop, seen = Bg(None), asyncio.Event(), []  # type: ignore[arg-type]

    async def slow():
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            seen.append("cancelled")
            raise

    t = b.loop("c", slow, every_s=0, stop=stop)
    await asyncio.sleep(0.02)
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)
    assert seen == ["cancelled"]

    async def ret():
        await asyncio.sleep(0)
        return 0.0

    n = []
    await asyncio.wait_for(b.loop("r", lambda: (n.append(1), ret())[1] if len(n) < 2 else bg.END, every_s=60, stop=stop), 2)  # 返回值（下一拍间隔 0）穿过包装
    assert len(n) == 2


# ---------- serve ----------
# 长驻的后台循环全是「拍式」（kind = loop）：统一压力闸门（看每拍占用）、统一停止、统一记账。
LOOPS = {"sched", "db_maint_loop", "db_checkpoint_loop", "disk_watch", "lease_watch", "soul_loop", "policy_watch", "loop_mon", "mcp_catalog_sync",
         "agent_ingest", "share_link", "health_loop", "token_revalidate"}


async def test_serve_registers_every_loop_and_stops_them_all(app, tmp_path):
    from pam.entry.gateway import serve

    stop = asyncio.Event()
    t = asyncio.ensure_future(serve(app, ["127.0.0.1"], _free_port(), tmp_path, stop))
    jm = app.job_manager
    await asyncio.sleep(0.6)
    assert not t.done()
    loops = set(jm.bg.names("loop"))
    assert LOOPS <= loops, LOOPS - loops
    assert "hybrid_maintain" not in jm.bg.names() and "hybrid_watch_leases" not in jm.bg.names()  # 桌面混合模块默认关：不起循环
    st = jm.status()
    assert st["bg_loops"] and {r["name"] for r in st["bg_loops"]} >= LOOPS
    assert not [r for r in st["bg_tasks"] if r["mode"] == "external"]  # 没有「只登记、起停另有人管」的任务了
    row = next(r for r in st["bg_loops"] if r["name"] == "policy_watch")
    assert {"beats", "last_beat_ms", "last_block_ms", "max_block_ms", "slow_beats"} <= set(row)
    assert jm.bg.summary()["loops"] >= len(LOOPS)
    stop.set()
    await asyncio.wait_for(t, 20)
    assert jm.bg.names("loop") == [] and jm.bg.names("task") == []  # 停机后登记里没有剩下的循环和任务
    assert await jm.stop_all(1) == []


async def test_health_runtime_part_reports_bg_counts(app, jm):
    from pam.entry.entry_parts import Who, _health_runtime

    async def forever():
        await asyncio.sleep(999)

    t = jm.spawn(forever(), name="h")
    merged = _health_runtime(app, Who(origin=None, authed=True))
    assert merged["bg"] == {"loops": 0, "tasks": 1, "threads": 0, "failed": 0}
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)


async def test_stop_all_drains_task_spawned_during_cancellation(jm):
    """关停取消 pass-1 任务时，若其收尾回调又通过 bg.spawn 起了新任务，stop_all 必须在返回前把新任务也一并取消收齐。"""
    child_cancelled = asyncio.Event()

    async def child():
        try:
            await asyncio.sleep(999)
        except asyncio.CancelledError:
            child_cancelled.set()
            raise

    async def parent():
        try:
            await asyncio.sleep(999)
        except asyncio.CancelledError:
            jm.spawn(child(), name="spawned_in_cancel")
            raise

    jm.spawn(parent(), name="parent_task")
    await asyncio.sleep(0)
    left = await jm.stop_all(2.0)
    assert left == []
    assert child_cancelled.is_set()
    assert "spawned_in_cancel" not in jm.bg.names("task")
