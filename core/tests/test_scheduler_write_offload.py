# 调度主循环（Scheduler.tick / Jobs.tick / Admission.release）不在事件循环线程同步等登记表快照写锁；
# 登记表快照归口到 offload_saves 的延迟落盘，同快照不重复排写，落盘完成后再通知。
from __future__ import annotations

import asyncio
import json
import threading
import time

from pam.jobs.registry import KV, offload_saves
from pam.store.db import now
from pam.tasking.tasks import Scheduler


def _lock_holder(app):
    loop = asyncio.get_running_loop()
    locked, release = asyncio.Event(), threading.Event()
    write = app.db.write

    def hold():
        with write():
            loop.call_soon_threadsafe(locked.set)
            return release.wait(5)

    holder = asyncio.create_task(asyncio.to_thread(hold))
    return holder, locked, release


async def test_job_manager_tick_sync_entry_offloads_registry_save(app):
    jm, reg = app.job_manager, app.job_manager.registry
    reg.begin("loop_round", "tick-goal", owner="familiar", origin="system", via="gate",
              parent="", session_id="", delegation_id="", claims=[("jobs", 1)], state="queued")
    holder, locked, release = _lock_holder(app)
    try:
        await asyncio.wait_for(locked.wait(), 2)
        started = time.monotonic()
        jm.tick()
        elapsed = time.monotonic() - started
    finally:
        release.set()
        await asyncio.wait_for(holder, 3)
    assert elapsed < 0.15, f"Jobs.tick() 同步等写锁 {elapsed:.3f}s"
    await asyncio.wait_for(reg.flush(), 3)
    assert "loop_round:tick-goal" in json.loads(app.db.kv_get(KV) or "{}").get("jobs", {})


async def test_scheduler_tick_offloads_expire_and_emits_on_loop(app, monkeypatch):
    task = app.tasks.create("到期测试", "x", "interval@1h", until_at=now() + 100)
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    seen = []
    app.bus.observe(lambda ev: seen.append((ev, threading.get_ident(), app.db.in_write()))
                    if ev.get("event") == "tasks.updated" and ev["payload"].get("job_id") == task["job_id"]
                    and ev["payload"].get("change") == "finished" else None)
    holder, locked, release = _lock_holder(app)
    attempted = asyncio.Event()
    write = app.db.write

    def observe():
        if locked.is_set() and not release.is_set():
            loop.call_soon_threadsafe(attempted.set)
        return write()

    monkeypatch.setattr(app.db, "write", observe)
    sched = Scheduler(app, app.db, app.cfg)
    tick = None
    try:
        await asyncio.wait_for(locked.wait(), 2)
        tick = asyncio.create_task(sched.tick(now() + 500))
        await asyncio.wait_for(attempted.wait(), 2)
        heartbeat = loop.time()
        await asyncio.sleep(0.03)
        assert loop.time() - heartbeat < 0.2, "Scheduler.tick 在事件循环上等写锁"
        assert not tick.done() and not seen
    finally:
        release.set()
        await asyncio.wait_for(holder, 3)
    await asyncio.wait_for(tick, 5)
    assert app.tasks.get(task["job_id"])["finished_reason"] == "deadline"
    assert seen and seen[-1][1] == loop_thread and seen[-1][2] is False


async def test_scheduler_tick_offloads_skip_switched(app, monkeypatch):
    now_ts = now()
    app.tasks.ensure_builtin()
    task = app.tasks.get("heartbeat-feed-refresh")
    with app.db.write() as c:
        c.execute("UPDATE tasks SET next_run_at=? WHERE job_id=?", (now_ts - 60, task["job_id"]))
    from pam.conf import switches

    monkeypatch.setattr(switches, "off", lambda _fid: True)
    holder, locked, release = _lock_holder(app)
    attempted = asyncio.Event()
    loop = asyncio.get_running_loop()
    write = app.db.write

    def observe():
        if locked.is_set() and not release.is_set():
            loop.call_soon_threadsafe(attempted.set)
        return write()

    sched = Scheduler(app, app.db, app.cfg)
    tick = None
    try:
        await asyncio.wait_for(locked.wait(), 2)
        monkeypatch.setattr(app.db, "write", observe)
        tick = asyncio.create_task(sched.tick(now_ts))
        await asyncio.wait_for(attempted.wait(), 2)
        heartbeat = loop.time()
        await asyncio.sleep(0.03)
        assert loop.time() - heartbeat < 0.2
        assert not tick.done()
    finally:
        release.set()
        await asyncio.wait_for(holder, 3)
    await asyncio.wait_for(tick, 5)
    assert app.tasks.get(task["job_id"])["next_run_at"] > now_ts


async def test_admission_release_offloads_save_and_notifies_after_commit(app):
    gate, reg = app.job_manager.gate, app.job_manager.registry
    notified = []
    assert gate.request("loop", "release-goal", "释放测试", rank="loop") is True
    gate.on_free(lambda: notified.append(app.db.kv_get(KV)))
    await asyncio.wait_for(reg.flush(), 3)  # request 自身的落盘先完成

    holder, locked, release = _lock_holder(app)
    try:
        await asyncio.wait_for(locked.wait(), 2)
        started = time.monotonic()
        gate.release("release-goal")
        elapsed = time.monotonic() - started
        await asyncio.sleep(0.03)
        assert not notified
    finally:
        release.set()
        await asyncio.wait_for(holder, 3)
    assert elapsed < 0.15, f"Admission.release() 同步等写锁 {elapsed:.3f}s"
    await asyncio.wait_for(reg.flush(), 3)
    await asyncio.sleep(0)
    assert notified and "loop_round:release-goal" not in json.loads(notified[-1] or "{}").get("jobs", {})


async def test_offload_saves_coalesces_same_registry_snapshot(app, monkeypatch):
    reg = app.job_manager.registry
    reg.begin("loop_round", "coalesce-goal", owner="familiar", origin="system", via="gate",
              parent="", session_id="", delegation_id="", claims=[("jobs", 1)], state="queued")
    writes = []
    real_kv_set = app.db.kv_set

    def counted(key, value):
        if key == KV:
            writes.append(value)
        return real_kv_set(key, value)

    monkeypatch.setattr(app.db, "kv_set", counted)
    async with offload_saves():
        assert reg.save()
        assert reg.save()
        assert reg.save()
    assert len(writes) == 1


async def test_expire_rechecks_deadline_after_user_extension(app, monkeypatch):
    t = now()
    tasks = app.tasks
    jid = tasks.create('延期', 'test', 'interval@1h', until_at=t + 20)['job_id']
    running_run = tasks.running_run
    seen = []
    app.bus.observe(lambda ev: seen.append(ev['payload']['change']) if ev['event'] == 'tasks.updated'
                    and ev['payload']['job_id'] == jid else None)

    def extend_before_write(job_id):
        running = running_run(job_id)
        if job_id == jid:
            monkeypatch.setattr(tasks, 'running_run', running_run)
            tasks.update(jid, until_at=t + 3600)
        return running

    monkeypatch.setattr(tasks, 'running_run', extend_before_write)
    assert tasks.expire(t + 30) == 0
    row = tasks.get(jid)
    assert row['enabled'] == 1 and row['until_at'] == t + 3600
    assert row['finished_reason'] is None and 'finished' not in seen
