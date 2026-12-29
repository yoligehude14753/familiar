"""WAL 读池借空、任务收尾等写锁时，事件循环仍能处理请求。"""
import asyncio
import json
import sqlite3
import threading

import pytest

from pam.entry import status_rpc
from pam.entry.entry_parts import Who, health_merge
from pam.identity.trust import Origin
from pam.mem.history_loop import has_sessions
from pam.store.db import ControlReadBusy, READ_POOL, now
from pam.tasking import tasks as task_module
from test_history_loop import add_session, hist


def test_session_gate_skips_only_disabled_prefix(hist, monkeypatch):
    add_session(hist, 'node:mac:/s', 'first', '/p', now(), 'title', 'tail')
    monkeypatch.setattr(hist.ingest, 'device_on', lambda source, device: device != 'mac')
    assert not has_sessions(hist)
    add_session(hist, 'node:macB:/s', 'second', '/p', now(), 'title', 'tail')
    assert has_sessions(hist)


@pytest.mark.parametrize("reason", ["cancel", "expire"])
async def test_projects_control_read_unwinds_after_session_probe(hist, monkeypatch, caplog, reason):
    """会话库返回后主库的读取已失效，不能记成预设故障或把半次判断交给调度器。"""
    add_session(hist, "/s", "first", "/p", now(), "title", "tail")
    if hist.loops._waking is not None:
        await hist.loops._waking
    db = hist.db
    original_one = hist.agent_db.one
    reached = []

    def probe(sql, args=()):
        row = original_one(sql, args)
        if row and "ix_agent_session_gate" in sql:
            reached.append("session")
            hist.modules._cache = (float("-inf"), {})
            _, stop = db._tl.control
            if reason == "cancel":
                stop.set()
            else:
                db._tl.control = (0.0, stop)
        return row

    def check_projects():
        result = hist.loops.applies("projects")
        reached.append("returned")
        return result

    with monkeypatch.context() as m:
        m.setattr(hist.agent_db, "one", probe)
        with pytest.raises(ControlReadBusy, match="cancelled or expired"):
            await db.control_read(check_projects)
    assert reached == ["session"]
    assert not any("preset projects applies" in r.getMessage() for r in caplog.records)
    assert db._readers.qsize() == READ_POOL
    assert await db.control_read(hist.loops.applies, "projects")


async def test_history_and_summary_under_saturation(hist, monkeypatch):
    app = hist
    db = app.db
    start = now()
    add_session(app, 'node:mac:/s', 'sid', '/p', start, 'title', 'tail')
    app.loops.ensure_presets()
    at = start + 65
    loop = asyncio.get_running_loop()
    main = threading.get_ident()
    entered = {key: asyncio.Event() for key in ('agent_ingest_files', 'MAX(o.observed_at)')}
    release = threading.Event()
    fetch = db._fetch
    agent_fetch = app.agent_db._fetch
    plans = []
    scans = []

    def observe(reader, sql, args):
        if 'ix_agent_session_gate' in sql:
            plans.extend(row['detail'] for row in reader.execute('EXPLAIN QUERY PLAN ' + sql, args))
        elif 'agent_ingest_files' in sql or 'MAX(o.observed_at)' in sql or 'JOIN observation_bodies' in sql or 'JOIN agent_observation_bodies' in sql:
            scans.append((threading.get_ident(), sql))
            for key, event in entered.items():
                if key in sql:
                    loop.call_soon_threadsafe(event.set)
            assert release.wait(3)

    def slow(reader, sql, args, one):
        observe(reader, sql, args)
        return fetch(reader, sql, args, one)

    def slow_agent(sql, args, one):
        observe(app.agent_db.conn, sql, args)
        return agent_fetch(sql, args, one)

    async def summarize(app, obs):
        return []

    app.ingest.register_summarizer(summarize)
    monkeypatch.setattr(db, '_fetch', slow)
    monkeypatch.setattr(app.agent_db, '_fetch', slow_agent)
    task = {'kind': 'ingest', 'prompt': 'summarize', 'job_id': 'heartbeat-ingest-summarize'}
    readers = [db._readers.get_nowait() for _ in range(READ_POOL)]
    try:
        with db.snapshot(), pytest.raises(sqlite3.OperationalError, match='interrupted'):
            db.one('WITH RECURSIVE seq(n) AS (VALUES(0) UNION ALL SELECT n+1 FROM seq WHERE n<10000000) SELECT sum(n) FROM seq')
        assert db.one('SELECT 1 AS ok')['ok'] == 1
        with app.agent_db.write() as writer:
            writer.execute('UPDATE agent_ingest_files SET closed=0')
        assert await app.loops.tick(at) == 0
        with app.agent_db.write() as writer:
            writer.execute('UPDATE agent_ingest_files SET closed=1')
        assert await app.loops.tick(at) == 1
        summary = asyncio.create_task(app.tasks._execute(task, 'scheduled'))
        await asyncio.sleep(0.03)
        assert await app.loops.tick(at) == 0
        assert not summary.done() and app.loops.rounds
        assert plans and all('SEARCH' in plan and 'ix_agent_session_gate' in plan for plan in plans)
    finally:
        for reader in readers:
            db._readers.put(reader)
    try:
        await asyncio.wait_for(asyncio.gather(*(event.wait() for event in entered.values())), 2)
        heartbeat = loop.time()
        await asyncio.sleep(0.03)
        assert loop.time() - heartbeat < 0.25
        assert not summary.done() and app.loops.rounds
    finally:
        release.set()
    result, _ = await asyncio.wait_for(summary, 3)
    await asyncio.gather(*app.loops.running)
    assert json.loads(result)['observations'] > 0
    assert scans and all(thread != main for thread, sql in scans)
    assert not app.loops.rounds


async def test_control_reads_with_all_readers_held(app):
    db = app.db
    status_rpc.prime_relay(app)
    who = Who(Origin("local", "127.0.0.1", False, loopback=True))
    start = app.bus.last_seq()
    event = app.bus.emit("tasks.updated", {"job_id": "test"})
    ready = threading.Barrier(READ_POOL + 1, timeout=5)
    release = threading.Event()

    def hold():
        with db.snapshot():
            db.kv_get("core.epoch")
            ready.wait()
            return release.wait(5)

    holders = [asyncio.create_task(asyncio.to_thread(hold)) for _ in range(READ_POOL)]
    try:
        await asyncio.to_thread(ready.wait)
        assert db._readers.empty()
        with db.snapshot():
            old = app.epoch
            db.kv_set("core.epoch", "changed")
            assert app.epoch == old
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                db.all("DELETE FROM kv")
        with db.write() as writer:
            writer.execute("UPDATE kv SET value='current' WHERE key='core.epoch'")
            assert app.epoch == "current"
        health = health_merge(app, who, {"ok": True})
        status = await status_rpc.routes(app, None)[0].fn({}, None)
        assert health["epoch"] == status["epoch"] == db.kv_get("core.epoch") == "current"
        assert health["seq"] == event["seq"] == app.bus.since(start)[0]["seq"]
        assert db.loop_reader_fallbacks > 0 and db._readers.empty()
        with db.snapshot():
            with pytest.raises(sqlite3.OperationalError, match="reader unavailable"):
                await asyncio.to_thread(asyncio.run, read_epoch(app))
    finally:
        release.set()
        assert all(await asyncio.gather(*holders))


async def read_epoch(app):
    return app.epoch


async def test_retry_queued_before_finished_on_original_loop(app, monkeypatch):
    tasks = app.tasks
    task = tasks.create("测试", "测试", "interval@1h")
    rid = tasks.claim_run(task["job_id"], "scheduled", due_at=task["next_run_at"])
    loop = asyncio.get_running_loop()
    changes = []
    dispatch = app.bus._dispatch

    def observe(event):
        if event["event"] == "tasks.updated":
            assert asyncio.get_running_loop() is loop and not app.db.in_write()
            changes.append(event["payload"]["change"])
        return dispatch(event)

    monkeypatch.setattr(app.bus, "_dispatch", observe)
    await tasks._finish_async(task, rid, "scheduled", "failed", "", "error", None)
    assert changes == ["run_queued", "run_finished"]


@pytest.mark.parametrize("cancel", [False, True])
async def test_completion_waits_off_loop_and_notifies_after_commit(app, monkeypatch, cancel):
    tasks = app.tasks
    task = tasks.create("测试", "测试", "interval@1h")
    rid = tasks.claim_run(task["job_id"], "manual")
    locked, release = threading.Event(), threading.Event()
    entered = asyncio.Event()
    loop = asyncio.get_running_loop()
    finish = tasks._finish
    notifications = []

    def hold():
        with app.db.write():
            locked.set()
            return release.wait(5)

    def observed(*args, **kwargs):
        loop.call_soon_threadsafe(entered.set)
        return finish(*args, **kwargs)

    def notified(*args, **kwargs):
        assert asyncio.get_running_loop() is loop and not app.db.in_write()
        notifications.append(app.db.one("SELECT status FROM task_runs WHERE run_id=?", (rid,))["status"])

    async def execute(*args):
        await asyncio.to_thread(locked.wait, 3)
        return "done", None

    monkeypatch.setattr(tasks, "_execute", execute)
    monkeypatch.setattr(tasks, "_finish", observed)
    monkeypatch.setattr(tasks, "_emit_run_finished", notified)
    row = app.db.one("SELECT * FROM task_runs WHERE run_id=?", (rid,))
    holder = asyncio.create_task(asyncio.to_thread(hold))
    run = asyncio.create_task(tasks._perform(row))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        if cancel:
            run.cancel()
        await asyncio.sleep(0)
        assert not run.done() and not notifications and app.epoch
    finally:
        release.set()
        assert await holder
    if cancel:
        with pytest.raises(asyncio.CancelledError):
            await run
    else:
        assert (await run)["result"] == "done"
    assert notifications == ["succeeded"]


@pytest.mark.parametrize("phase", ["admit", "start", "release"])
@pytest.mark.parametrize("cancel", [False, True])
async def test_run_writer_contention(app, monkeypatch, phase, cancel):
    tasks, gate = app.tasks, app.job_manager.gate
    task = tasks.create("测试", "测试", "interval@1h")
    rid = tasks.claim_run(task["job_id"], "manual")
    key = f"sched:{task['job_id']}"
    loop = asyncio.get_running_loop()
    locked, attempted = asyncio.Event(), asyncio.Event()
    release = threading.Event()
    write = app.db.write
    calls = []

    def hold():
        with write():
            loop.call_soon_threadsafe(locked.set)
            return release.wait(4)

    def observe():
        if locked.is_set() and not release.is_set():
            loop.call_soon_threadsafe(attempted.set)
        return write()

    async def block():
        nonlocal holder
        holder = asyncio.create_task(asyncio.to_thread(hold))
        await asyncio.wait_for(locked.wait(), 2)

    async def execute(*args):
        calls.append(rid)
        assert gate.counted() == tasks.quota.usage("scheduled").occupied == 1
        return "done", None

    holder = None
    monkeypatch.setattr(tasks, "_execute", execute)
    monkeypatch.setattr(app.db, "write", observe)
    if phase == "admit":
        await block()
    elif phase == "start":
        # 拿到执行位后先写准入登记。只在真正提交 _start 时拦住启动事务。
        offload = task_module.write_off_loop

        async def before_start(fn, *args, **kwargs):
            if fn == tasks._start:
                await block()
            return await offload(fn, *args, **kwargs)

        monkeypatch.setattr(task_module, "write_off_loop", before_start)
    else:
        finish = tasks._finish_async

        async def before_release(*args, **kwargs):
            result = await finish(*args, **kwargs)
            await block()
            return result

        monkeypatch.setattr(tasks, "_finish_async", before_release)
    owner = asyncio.create_task(tasks.run(rid))
    try:
        await asyncio.wait_for(attempted.wait(), 2)
        joiner = asyncio.create_task(tasks.run(rid))
        if cancel:
            owner.cancel()
        heartbeat = loop.time()
        await asyncio.sleep(0.03)
        assert loop.time() - heartbeat < 0.25
        assert not owner.done() and not joiner.done() and tasks.run_tasks[rid] is owner
        assert gate.counted() == int(phase != "release")
        assert tasks.quota.usage("scheduled").occupied == int(phase != "release")
    finally:
        release.set()
        if holder is not None:
            assert await holder
    results = await asyncio.wait_for(asyncio.gather(owner, joiner, return_exceptions=True), 2)
    if cancel:
        assert all(isinstance(result, asyncio.CancelledError) for result in results)
    else:
        assert results[0] == results[1] and results[0]["result"] == "done"
    assert calls == ([] if cancel and phase != "release" else [rid])
    status = app.db.one("SELECT status FROM task_runs WHERE run_id=?", (rid,))["status"]
    assert status == ({"admit": "queued", "start": "cancelled", "release": "succeeded"}[phase] if cancel else "succeeded")
    assert rid not in tasks.run_tasks and rid not in tasks._ready
    assert key not in gate.tickets and key not in tasks._gate_users
    assert gate.counted() == tasks.quota.usage("scheduled").occupied == 0
    assert key not in app.db.kv_get("jobs.registry")
    if cancel and phase == "admit":
        # 外部取消不撤销排队项，用户明确停止才写入取消意图。
        assert tasks.stop_run(rid)
        row = app.db.one("SELECT status, error, cancel_requested_at FROM task_runs WHERE run_id=?", (rid,))
        assert (row["status"], row["error"]) == ("cancelled", "stopped")
        assert row["cancel_requested_at"] is not None


@pytest.mark.parametrize('edit', ['reschedule', 'pause', 'withdraw_probe'])
async def test_beat_rechecks_due_task_after_edit(app, monkeypatch, edit):
    from pam.tasking.tasks import Scheduler

    scheduler = Scheduler(app, app.db, app.cfg)
    monkeypatch.setattr(app.loops, '_presets_at', now())
    jid = app.tasks.create('测试', '测试', 'interval@1h')['job_id']
    probe = edit == 'withdraw_probe'
    app.tasks.set_state(jid, next_run_at=now() - 1, enabled=0 if probe else 1,
                        paused_reason='failures' if probe else None)
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    waiting, resume = asyncio.Event(), threading.Event()
    write = app.db.write
    calls = []

    def before_write():
        if threading.get_ident() != loop_thread and not resume.is_set():
            loop.call_soon_threadsafe(waiting.set)
            assert resume.wait(4)
        return write()

    async def execute(*args):
        calls.append(args[0]['job_id'])
        return 'done', None

    monkeypatch.setattr(app.tasks, '_execute', execute)
    monkeypatch.setattr(app.db, 'write', before_write)
    beat = asyncio.create_task(scheduler.beat_once())
    try:
        await asyncio.wait_for(waiting.wait(), 2)
        if edit == 'reschedule':
            updated = app.tasks.update(jid, schedule_key='interval@2h')
            assert updated['next_run_at'] > now() + 7100
        else:
            updated = app.tasks.update(jid, enabled=0)
        assert not app.tasks.runs(jid)
    finally:
        resume.set()
        await asyncio.wait_for(beat, 3)
        await asyncio.gather(*scheduler.running)
    assert not calls and not app.tasks.runs(jid)
    assert app.tasks.get(jid)['next_run_at'] == updated['next_run_at']


@pytest.mark.parametrize('path', ['register', 'beat', 'cancel'])
async def test_route_and_beat_wait_off_loop(app, monkeypatch, path):
    from pam.tasking.tasks import Scheduler
    from test_ingest_model import Conn, SRC, rpc

    loop = asyncio.get_running_loop()
    locked, attempted = asyncio.Event(), asyncio.Event()
    release = threading.Event()
    write = app.db.write

    def hold():
        with write():
            loop.call_soon_threadsafe(locked.set)
            return release.wait(4)

    def observe():
        loop.call_soon_threadsafe(attempted.set)
        return write()

    calls = []

    async def execute(*args):
        calls.append(args[0]['job_id'])
        return 'done', None

    if path == 'register':
        params = dict(source=SRC, platform='macos', origin_kind='browser', permission='granted', state='idle')
        operation = rpc(app).call('sources.register', params, Conn())
    else:
        scheduler = Scheduler(app, app.db, app.cfg)
        monkeypatch.setattr(app.loops, '_presets_at', now())
        jid = app.tasks.create('测试', '测试', 'interval@1h')['job_id']
        with write() as writer:
            writer.execute('UPDATE tasks SET next_run_at=? WHERE job_id=?', (now() - 1, jid))
        monkeypatch.setattr(app.tasks, '_execute', execute)
        operation = scheduler.beat_once()
    holder = asyncio.create_task(asyncio.to_thread(hold))
    try:
        await asyncio.wait_for(locked.wait(), 2)
        monkeypatch.setattr(app.db, 'write', observe)
        pending = asyncio.create_task(operation)
        await asyncio.wait_for(attempted.wait(), 2)
        if path == 'cancel':
            pending.cancel()
        if path == 'beat':
            other = asyncio.create_task(scheduler.beat_once())
        start = loop.time()
        await asyncio.sleep(0.03)
        assert loop.time() - start < 0.25 and not pending.done()
    finally:
        release.set()
        assert await holder
    async with asyncio.timeout(2):
        if path == 'register':
            row = (await pending)['source']
            assert row['origin'] == f'browser:{SRC}' and row['state'] == 'idle'
            assert app.ingest.get_source(SRC)['permission'] == 'granted'
            return
        if path == 'cancel':
            with pytest.raises(asyncio.CancelledError):
                await pending
            assert not scheduler._handed and not calls
            await scheduler.beat_once()
        else:
            await asyncio.gather(pending, other)
        await asyncio.gather(*scheduler.running)
    assert calls == [jid] and not scheduler._handed
    assert app.db.all('SELECT status FROM task_runs WHERE job_id=?', (jid,)) == [{'status': 'succeeded'}]
    assert app.job_manager.gate.counted() == 0
