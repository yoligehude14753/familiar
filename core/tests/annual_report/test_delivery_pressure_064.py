# 年报交付压力回归：受理写锁不阻塞事件循环；成品事务成功后生成线程异常不得先发失败再补成功。
# 使用真实 App 与临时 SQLite；产物、卡片、会话与受理/待交付记录均为测试现场合成。
# 在 core 下运行：python -m pytest -n0 tests/annual_report/test_delivery_pressure_064.py
from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace

import pytest

from pam.annual_report import rpc, runner
from pam.jobs import bg as jobs_bg
from .test_pending_delivery_064 import _attached_cards, _messages, _setup

LOCK_WATCHDOG_S = 3.0  # 专属线程持锁时，事件循环被阻塞的最长容忍时间
JOIN_TIMEOUT_S = 5.0
GENERATION_WAIT_S = 5.0


@pytest.fixture(autouse=True)
def _isolate_runner_globals(monkeypatch):
    monkeypatch.setattr(runner, "_JOBS", {})
    monkeypatch.setattr(runner, "_JOB_TASKS", {})
    monkeypatch.setattr(runner, "_RECENT_JOBS", {})


async def _drain_annual_tasks():
    tasks = list(runner._JOB_TASKS.values()) + jobs_bg.current().pending("annual_report.bg", kind="task")
    live = [t for t in dict.fromkeys(tasks) if not t.done()]
    if live:
        try:
            await asyncio.wait_for(asyncio.gather(*live, return_exceptions=True), timeout=GENERATION_WAIT_S)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            for task in live:
                if not task.done():
                    task.cancel()
            try:
                await asyncio.wait_for(asyncio.gather(*live, return_exceptions=True), timeout=2.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass


def test_acceptance_write_lock_does_not_block_loop(app, monkeypatch):
    sid, _job, result = _setup(app)
    monkeypatch.setattr(runner, "INLINE_WAIT_S", 0)
    monkeypatch.setattr(jobs_bg, "_current", app.job_manager.bg, raising=False)
    runner.register_callbacks()

    lock_acquired = threading.Event()
    release_lock = threading.Event()
    lock_released = threading.Event()
    probe_ran = threading.Event()
    watchdog_stop = threading.Event()
    watchdog_fired = threading.Event()
    holder_errors: list[BaseException] = []
    watchdog_errors: list[BaseException] = []
    observed: dict = {}
    at_return: dict = {}
    calls: list = []

    def holder() -> None:
        try:
            # 专属线程用真实 app.db.write() 持锁，直到探针、看门狗或 finally 放行。
            with app.db.write() as c:
                c.execute(
                    "INSERT INTO kv(key,value) VALUES(?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    ("test.delivery_pressure_064.holder", "1"),
                )
                lock_acquired.set()
                release_lock.wait(timeout=LOCK_WATCHDOG_S + JOIN_TIMEOUT_S)
        except BaseException as exc:  # noqa: BLE001
            holder_errors.append(exc)
        finally:
            lock_released.set()

    def watchdog() -> None:
        try:
            if not watchdog_stop.wait(timeout=LOCK_WATCHDOG_S):
                watchdog_fired.set()
                release_lock.set()
        except BaseException as exc:  # noqa: BLE001
            watchdog_errors.append(exc)

    holder_thread = threading.Thread(target=holder, name="ar064-db-holder", daemon=True)
    watchdog_thread = threading.Thread(target=watchdog, name="ar064-lock-watchdog", daemon=True)
    holder_thread.start()
    watchdog_thread.start()
    try:
        assert lock_acquired.wait(timeout=JOIN_TIMEOUT_S), "专属线程未能持有 app.db.write()"

        async def scenario():
            loop = asyncio.get_running_loop()
            generation_release = asyncio.Event()

            async def fake_generation_thread(token, fn, *, idle_s, progress_cb=None, stage_cb=None):
                calls.append("generation")
                try:
                    await asyncio.wait_for(generation_release.wait(), timeout=GENERATION_WAIT_S)
                except asyncio.TimeoutError:
                    pass
                return result

            def forbid_generate(*a, **k):
                calls.append("generate")
                raise AssertionError("受理等待期间不得访问真实模型")

            monkeypatch.setattr(rpc, "_generation_thread", fake_generation_thread)
            monkeypatch.setattr(rpc, "generate", forbid_generate)
            ctx = SimpleNamespace(session_id=sid, turn={})

            async def tracked_generate():
                value = await runner.run_generate(app, ctx, force=False, language="zh", exclude=None)
                at_return["accepted"] = app.db.kv_scan(runner.ACCEPTED_PREFIX)
                return value

            task = asyncio.create_task(tracked_generate())

            def probe() -> None:
                observed["call_soon_ran"] = True
                observed["task_done"] = task.done()
                observed["lock_released"] = lock_released.is_set()
                observed["watchdog_fired"] = watchdog_fired.is_set()
                observed["accepted"] = app.db.kv_scan(runner.ACCEPTED_PREFIX)
                observed["messages"] = _messages(app, sid)
                observed["cards"] = _attached_cards(app, sid)
                probe_ran.set()
                release_lock.set()

            loop.call_soon(probe)
            try:
                ok, payload = await asyncio.wait_for(task, timeout=LOCK_WATCHDOG_S + JOIN_TIMEOUT_S)
                assert probe_ran.is_set(), "asyncio.call_soon 探针未运行"
                assert observed.get("call_soon_ran") is True
                assert observed.get("task_done") is False, (
                    f"首次受理等待写锁期间不得阻塞事件循环，也不得在落库前回复: {observed}")
                assert observed.get("lock_released") is False and observed.get("watchdog_fired") is False, (
                    f"探针必须在专属持锁线程放锁前运行: {observed}")
                assert observed.get("accepted") == [], (
                    f"受理记录尚未落库时不应已写入: {observed}")
                assert observed.get("messages") == [] and observed.get("cards") == [], observed
                assert ok is False and payload.get("ok") is True and payload.get("background") is True
                job_id = payload["job_id"]
                key = f"{runner.ACCEPTED_PREFIX}{job_id}:{sid}"
                rows = app.db.kv_scan(runner.ACCEPTED_PREFIX)
                assert rows and rows[0][0] == key
                assert at_return.get("accepted") == rows, "run_generate 必须在受理记录落库后才回复"
                assert "generate" not in calls
            finally:
                release_lock.set()
                generation_release.set()
                if not task.done():
                    task.cancel()
                try:
                    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=JOIN_TIMEOUT_S)
                except asyncio.TimeoutError:
                    pass
                await _drain_annual_tasks()

        asyncio.run(scenario())
    finally:
        release_lock.set()
        watchdog_stop.set()
        holder_thread.join(timeout=JOIN_TIMEOUT_S)
        watchdog_thread.join(timeout=JOIN_TIMEOUT_S)

    assert not holder_thread.is_alive(), "持锁线程未在 finally 有界退出"
    assert not watchdog_thread.is_alive(), "watchdog 线程未在 finally 有界退出"
    assert holder_errors == [], holder_errors
    assert watchdog_errors == [], watchdog_errors


def test_publish_committed_then_generation_error_recovers_one_success(app, monkeypatch):
    sid, job, result = _setup(app)
    calls: list = []
    pending_after_publish: dict = {}

    async def publish_then_fail(token, fn, *, idle_s, progress_cb=None, stage_cb=None):
        assert callable(token.on_publish), "必须走 _run_job 安装的成品提交钩子"
        assert not token.cancelled
        # 成品已在 _setup 落账；在成品事务内调用钩子登记待交付，随后模拟生成线程异常。
        with app.db.write():
            token.on_publish(result)
        pending_after_publish["rows"] = app.db.kv_scan(runner.PENDING_PREFIX)
        raise RuntimeError("模拟成品事务成功后生成线程异常")

    def forbid_generate(*a, **k):
        calls.append("generate")
        raise AssertionError("本用例不得访问真实模型")

    monkeypatch.setattr(rpc, "generate", forbid_generate)
    monkeypatch.setattr(rpc, "_generation_thread", publish_then_fail)
    asyncio.run(runner._run_job(app, job, force=False, language="zh", exclude=None))

    rows = app.db.kv_scan(runner.PENDING_PREFIX)
    assert len(rows) == 1 and rows == pending_after_publish.get("rows")
    pending_key, raw = rows[0]
    assert pending_key == runner._pending_key(job.job_id, sid)
    assert json.loads(raw)["job_id"] == job.job_id
    assert isinstance(job.error, RuntimeError)

    calls.clear()

    async def forbid_generation_thread(*a, **k):
        calls.append("generation")
        raise AssertionError("恢复阶段不得重新调用模型")

    monkeypatch.setattr(rpc, "generate", forbid_generate)
    monkeypatch.setattr(rpc, "_generation_thread", forbid_generation_thread)
    runner.recover_pending(app)
    runner.recover_pending(app)

    assert calls == []
    assert app.db.kv_scan(runner.PENDING_PREFIX) == []
    msgs = _messages(app, sid)
    cards = _attached_cards(app, sid)
    assert len(msgs) == 1, f"成功成品待交付后异常，不得先发失败再补成功: {msgs}"
    assert len(cards) == 1, cards
    msg, card = msgs[0], cards[0]
    meta = json.loads(msg["meta"])
    assert msg["role"] == "assistant" and "没做成" not in msg["content"]
    assert meta.get("annual_report_job_id") == job.job_id
    assert meta.get("annual_report_presentation_id") == card["presentation_id"]
    assert card["message_id"] == msg["message_id"]
    receipt = app.db.kv_get(runner._receipt_key(job.job_id, sid))
    assert receipt == msg["message_id"]
    row = app.db.one(
        "SELECT data, session_id, message_id FROM presentations WHERE presentation_id=?",
        (card["presentation_id"],),
    )
    assert row is not None and row["session_id"] == sid and row["message_id"] == msg["message_id"]
    data = json.loads(row["data"])
    assert data["artifact_id"] == result["artifact_id"] and data.get("annual_report") is True
