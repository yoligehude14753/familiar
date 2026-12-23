# 定时任务开跑、调度心跳与登记表快照的事务归属。
# 在 core 下运行 pytest -n0 -q tests/test_task_write_ownership.py。
# 只使用 app 夹具的临时 SQLite 和本地事件循环。
import asyncio
import json
import sqlite3
import threading
from unittest.mock import AsyncMock

import pytest

from pam.jobs.registry import KV, Registry, offload_saves
from pam.tasking.tasks import Scheduler


async def test_start_rolls_back_if_old_finish_request_cannot_be_cleared(app, monkeypatch):
    tasks = app.tasks
    jid = tasks.create("测试", "测试", "interval@1h")["job_id"]
    rid = tasks.claim_run(jid, "manual")
    tasks.request_finish(jid, "之前的请求")
    execute = AsyncMock(return_value=("done", None))
    monkeypatch.setattr(tasks, "_execute", execute)
    with app.db.write() as conn:
        conn.execute("""CREATE TEMP TRIGGER fail_clear BEFORE UPDATE OF finish_requested ON tasks
                        WHEN OLD.finish_requested IS NOT NULL AND NEW.finish_requested IS NULL
                        BEGIN SELECT RAISE(ABORT, 'clear failed'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="clear failed"):
        await tasks.run(rid)
    execute.assert_not_awaited()
    assert tasks.get(jid)["finish_requested"] == "之前的请求"
    assert tasks.runs(jid)[0]["status"] == "queued"
    assert rid not in tasks.run_tasks and not tasks.quota.usage("scheduled").occupied
    with app.db.write() as conn:
        conn.execute("DROP TRIGGER fail_clear")
    assert (await tasks.run(rid))["status"] == "succeeded"
    assert tasks.get(jid)["finished_reason"] is None


async def test_finish_request_after_start_is_for_this_run(app, monkeypatch):
    tasks = app.tasks
    jid = tasks.create("测试", "测试", "interval@1h")["job_id"]
    rid = tasks.claim_run(jid, "manual")
    started = tasks._started

    async def request_finish(*args):
        await started(*args)
        tasks.request_finish(jid, "这次已完成")

    monkeypatch.setattr(tasks, "_started", request_finish)
    monkeypatch.setattr(tasks, "_execute", AsyncMock(return_value=("done", None)))
    assert (await tasks.run(rid))["status"] == "succeeded"
    assert tasks.get(jid)["finished_reason"] == "condition_met"


async def test_heartbeat_cancellation_waits_for_write(app, monkeypatch):
    sched = Scheduler(app, app.db, app.cfg)
    monkeypatch.setattr(sched, "tick", AsyncMock())
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    beat = sched.beat

    def blocked():
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(3)
        beat()

    monkeypatch.setattr(sched, "beat", blocked)
    owner = asyncio.create_task(sched.beat_once())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        owner.cancel()
        await asyncio.sleep(0)
        assert not owner.done()
        threads = app.job_manager.bg.status()["threads"]
        assert sum(row.get("thread_kind") == "db_write" for row in threads) == 1
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await owner
    assert app.db.kv_get("daemon.heartbeat_at")
    assert not app.job_manager.resources.usage("db_write").occupied


def test_registry_retry_after_outer_rollback(app):
    reg = Registry(app, boot_id="retry_after_rollback")
    before = app.db.kv_get(KV)
    with pytest.raises(RuntimeError, match="rollback"):
        with app.db.write():
            assert reg.save()
            raise RuntimeError("rollback")
    assert app.db.kv_get(KV) == before
    assert reg.save()
    assert json.loads(app.db.kv_get(KV))["boot_id"] == reg.boot_id


async def test_registry_save_failure_is_visible_and_retried(app, monkeypatch, caplog):
    reg = Registry(app, boot_id="retry_after_failure")
    before = app.db.kv_get(KV)

    def fail(*args):
        raise sqlite3.OperationalError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(app.db, "kv_set", fail)
        assert not reg.save()
        async with offload_saves():
            reg.save()
    assert "落盘失败" in caplog.text and reg.status()["save_failures"] == 2
    assert app.db.kv_get(KV) == before
    async with offload_saves():
        reg.save()
    assert json.loads(app.db.kv_get(KV))["boot_id"] == reg.boot_id
