"""Synthetic WAL contention probes. No server, real agent homes or task execution."""

import asyncio
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from pam import agent_ingest
from pam.agent_ingest.remote import TOTALS_KEY
from pam.datalife.data_controls import has_user_data
from pam.entry import entry_parts
from pam.guard import safety
from pam.ingest import Ingest, rpc
from pam.store.agent_sessions import AgentSessionsDB
from pam.store.db import DB, READ_POOL
from pam.store.events import EventBus
from pam.tasking.tasks import Tasks


@pytest.fixture
def app(tmp_path):
    db = DB(tmp_path / 'qa.sqlite')
    try:
        assert db.one('PRAGMA journal_mode')['journal_mode'] == 'wal'
        cfg = SimpleNamespace(language='en', providers=[], data_dir=tmp_path)
        app = SimpleNamespace(db=db, bus=EventBus(db), cfg=cfg, connectors=None)
        app.redactor = safety.Redactor(app, cfg)
        yield app
    finally:
        db.close()


@pytest.mark.parametrize('path', ['kv', 'health', 'status', 'events'])
def test_saturated(app, path):
    db = app.db
    db.kv_set('qa', 'committed')
    db.kv_set(entry_parts.naming.KV_ASKED, '1')
    with db.write() as conn:
        conn.execute("INSERT INTO sessions(session_id,kind,created_at,updated_at) VALUES('qa','side',1,1)")
        conn.execute("INSERT INTO events(type,payload,ts) VALUES('qa','{}',1)")
    pool = db._readers
    assert pool.qsize() == READ_POOL
    held = [pool.get_nowait() for _ in range(READ_POOL)]
    assert pool.empty()
    assert db._loop_reader.qsize() == 1
    done = threading.Event()

    def owner():
        try:
            with db.write() as conn:
                db.kv_set_tx(conn, 'qa', 'uncommitted')
                ready.set()
                return done.wait(1)
        finally:
            for reader in held:
                pool.put_nowait(reader)

    async def read():
        try:
            if path == 'kv':
                value = db.kv_get('qa')
            elif path == 'health':
                assert entry_parts._health_naming(app, None) == {'naming_asked': True}
            elif path == 'status':
                with db.snapshot():
                    assert has_user_data(app) == '会话'
            else:
                assert app.bus.since(0)[-1]['event'] == 'qa'
        finally:
            done.set()
        if path == 'kv':
            assert value == 'committed'

    ready = threading.Event()
    with ThreadPoolExecutor(1) as executor:
        future = executor.submit(owner)
        assert ready.wait(3)
        start = time.perf_counter()
        asyncio.run(read())
        print(path, time.perf_counter() - start)
        assert future.result(), 'read required watchdog release'
    assert pool.qsize() == READ_POOL
    assert db._loop_reader.qsize() == 1


def test_finish(app, monkeypatch):
    tasks = Tasks(app, app.db, app.cfg, app.bus)
    monkeypatch.setattr(tasks, 'get', lambda job: dict(job_id=job, kind='agent'))
    monkeypatch.setattr(tasks, '_execute', AsyncMock(return_value=('ok', None)))
    monkeypatch.setattr(tasks, '_book_run', lambda *args: None)
    monkeypatch.setattr(tasks, '_emit_run_finished', lambda *args, **kwargs: None)
    with app.db.write() as conn:
        conn.execute("INSERT INTO task_runs(run_id,job_id,trigger,status) VALUES('r','j','manual','running')")
    row = app.db.one("SELECT * FROM task_runs WHERE run_id='r'")
    ready, tick = threading.Event(), threading.Event()

    def owner():
        with app.db.write():
            ready.set()
            return tick.wait(1)

    async def perform():
        loop = asyncio.get_running_loop()
        original = app.db.write
        wake = asyncio.create_task(tasks._changed.wait())
        await asyncio.sleep(0)

        def write(*args, **kwargs):
            loop.call_soon_threadsafe(tick.set)
            return original(*args, **kwargs)

        monkeypatch.setattr(app.db, 'write', write)
        result = await tasks._perform(row)
        await asyncio.wait_for(wake, 1)
        return result

    with ThreadPoolExecutor(1) as executor:
        future = executor.submit(owner)
        assert ready.wait(3)
        result = asyncio.run(perform(), debug=True)
        assert result['result'] == 'ok' and result['finished_at']
        assert future.result(), 'loop could not tick during finish'


SIZE = 12000


@pytest.fixture
def views(app, tmp_path, monkeypatch, request):
    adb = AgentSessionsDB(tmp_path / 'agent_sessions.db')
    app.agent_db = adb
    request.addfinalizer(adb.close)
    app.ingest = Ingest(app, app.db, app.cfg, app.bus)
    app.ingest.register_source('agent.codex', platform='core', origin_kind='agent_runtime')
    app.agent_ingest = agent_ingest.AgentIngest(app, app.db, app.cfg, app.bus, h=tmp_path)
    monkeypatch.setattr(app.agent_ingest, 'local', lambda: False)
    monkeypatch.setattr(app.agent_ingest, 'hooks_status', lambda: [])
    monkeypatch.setattr(rpc.images, 'status', AsyncMock(return_value={}))
    monkeypatch.setattr(rpc.media_text, 'status', lambda app: {})
    with adb.write() as conn:
        conn.executemany("INSERT INTO agent_observations(id,source,kind,observed_at,content_hash,created_at) "
                         "VALUES(?,'agent.codex','qa',1,?,1)", ((idx, idx) for idx in range(SIZE)))
        conn.executemany("INSERT INTO agent_ingest_files(path,source_id,agent,observations,state,seen_at,updated_at) "
                         "VALUES(?,'codex','codex',1,json_object('sid',?),1,1)",
                         ((f'node:qa:{idx}', idx) for idx in range(SIZE)))
    return {route.name: route.fn for route in rpc.routes(app, None) + agent_ingest.routes(app)}


@pytest.mark.parametrize('method', ['sources.list', 'agents.ingest.status'])
def test_poll(app, views, method, monkeypatch):
    """Allow grouped recomputation on a later poll, not duplicate concurrent scans."""
    statements = []
    target, name = (app.ingest, 'sources') if method == 'sources.list' else (app.agent_ingest, 'status')
    original = getattr(target, name)
    start = threading.Barrier(2, timeout=3)

    def synchronized():
        start.wait()
        return original()

    def trace(sql):
        sql = sql.lower()
        if 'from agent_ingest_files' in sql or 'from agent_observations' in sql or 'from observations ' in sql:
            statements.append(sql)

    for reader in app.db._readers.queue:
        reader.set_trace_callback(trace)
    app.agent_db.conn.set_trace_callback(trace)

    async def poll():
        with monkeypatch.context() as patch:
            patch.setattr(target, name, synchronized)
            pages = await asyncio.gather(*(views[method]({}, None) for _ in range(2)))
        cold = len(statements)
        pages.append(await views[method]({}, None))
        print(method, 'cold pair', cold, 'warm extra', len(statements) - cold, 'unique', len(set(statements)))
        for page in pages:
            assert f'{SIZE:,}' in codex(page)['progress_text']
        assert 0 < cold <= (5 if method == 'sources.list' else 8)
        assert len(statements) - cold <= (2 if method == 'sources.list' else 4)
        assert len(set(statements[:cold])) == cold

    asyncio.run(poll())


def codex(page):
    if 'agents' in page:
        return next(item for item in page['agents'] if item['agent'] == 'codex')
    return next(item for item in page['sources'] if item['source'] == 'agent.codex')


def test_refresh(app, views):
    async def check(expected):
        for method in ('sources.list', 'agents.ingest.status'):
            item = codex(await views[method]({}, None))
            assert f'{expected:,}' in item['progress_text']
            if 'files' in item:
                assert item['files'] == item['progress']['sessions'] == item['observations']['qa'] == expected
            else:
                assert item['observations'] == item['pending'] == expected

    asyncio.run(check(SIZE))
    with app.agent_db.write() as conn:
        conn.execute("DELETE FROM agent_observations WHERE id='0'")
        conn.execute("DELETE FROM agent_ingest_files WHERE path='node:qa:0'")
    app.ingest._emit('agent.codex', 0, 'qa')
    asyncio.run(check(SIZE - 1))


def test_device_and_policy(app, views):
    with app.agent_db.write() as conn:
        conn.execute("UPDATE agent_observations SET device_id='other', summarized_at=1 WHERE id='0'")
        conn.execute("INSERT INTO agent_ingest_files(path,source_id,agent,observations,state,seen_at,updated_at) "
                     "VALUES('node:other:0','codex','codex',1,json_object('sid',0),1,1)")

    async def check():
        for remaining in (8, 3):
            enabled = remaining == 8
            agent_ingest.policy.set_user_decision(app.db, 'codex', enabled, sources_db=app.agent_db)
            app.db.kv_set(TOTALS_KEY, '{"other":{"codex":{"files":%d}}}' % (remaining + 1))
            source = codex(await views['sources.list']({}, None))
            agent = codex(await views['agents.ingest.status']({}, None))
            assert source['read_enabled'] is agent['enabled'] is enabled
            assert source['pending'] == SIZE - 1
            assert agent['progress']['sessions'] == SIZE
            assert agent['progress']['left'] == remaining
            assert source['progress_text'] == agent['progress_text']
            device, = source['devices']
            assert device['device_id'] == 'other' and device['observations'] == 1
            assert '1 sessions so far' in device['progress_text']
            assert f'{remaining} left' in device['progress_text']

    asyncio.run(check())


@pytest.mark.parametrize('method', ['sources.list', 'agents.ingest.status'])
def test_poll_during_write(app, views, method):
    """A stats read should not queue behind the writer to learn its version."""
    ready, done = threading.Event(), threading.Event()

    def owner():
        conn = sqlite3.connect(app.agent_db.path, isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM agent_ingest_files WHERE path='node:qa:0'")
            ready.set()
            ok = done.wait(2)
            conn.execute("COMMIT" if ok else "ROLLBACK")
            return ok
        finally:
            conn.close()

    with ThreadPoolExecutor(1) as executor:
        future = executor.submit(owner)
        assert ready.wait(3)
        try:
            page = asyncio.run(views[method]({}, None))
        finally:
            done.set()
        assert future.result(), 'poll required watchdog release of writer'
        assert f'{SIZE:,}' in codex(page)['progress_text']


def test_late_read_cannot_repopulate(app, views, monkeypatch):
    """Pause after SQLite returned old sessions. A later poll must see the commit."""
    fetched, resume = threading.Event(), threading.Event()
    original = app.agent_ingest.remote.progress_many

    def progress_many(keys):
        result = original(keys)
        if ('codex', None) in keys and not fetched.is_set():
            fetched.set()
            assert resume.wait(4)
        return result

    monkeypatch.setattr(app.agent_ingest.remote, 'progress_many', progress_many)
    with ThreadPoolExecutor(2) as executor:
        old = executor.submit(app.agent_ingest.status)
        try:
            assert fetched.wait(3)
            with app.agent_db.write() as conn:
                conn.execute("UPDATE agent_ingest_files SET observations=0 WHERE path='node:qa:0'")
            fresh = executor.submit(app.agent_ingest.status)
            assert codex(fresh.result(timeout=2))['progress']['sessions'] == SIZE - 1
        finally:
            resume.set()
        old.result()
    assert codex(app.agent_ingest.status())['progress']['sessions'] == SIZE - 1
