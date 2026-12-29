import asyncio
import json
import sqlite3
import threading
from concurrent.futures import Future, ThreadPoolExecutor

import pytest

from pam import ingest
from pam.agent_ingest.remote import TOTALS_KEY
from pam.store.agent_sessions import AgentSessionsDB
from pam.store.db import DB
from test_loop_stall_scans import Conn, rpc


async def test_progress_queries_per_scope(app, monkeypatch):
    for source in ("agent.claude_code", "agent.codex"):
        app.ingest.register_source(source, platform="core", origin_kind="agent_runtime")
    with app.agent_db.write() as conn:
        for node in ("mac", "win"):
            conn.execute("INSERT INTO agent_ingest_files(path,source_id,agent,state,observations,seen_at,updated_at) "
                         "VALUES(?,'claude','claude',?,1,1,1)", (f"node:{node}:a", '{"sid":"shared","first_ts":100000}'))
    app.db.kv_set(TOTALS_KEY, json.dumps({node: {"claude": {"files": total}} for node, total in [("mac", 4), ("win", 6)]}))
    queries = []
    fetch, afetch = DB._fetch, AgentSessionsDB._fetch

    def record(conn, sql, args, one):
        if "FROM agent_ingest_files" in sql or "FROM agent_observations" in sql or "FROM observations" in sql:
            queries.append(sql)
        return fetch(conn, sql, args, one)

    def arecord(self, sql, args, one):
        if "FROM agent_ingest_files" in sql or "FROM agent_observations" in sql:
            queries.append(sql)
        return afetch(self, sql, args, one)

    monkeypatch.setattr(DB, "_fetch", staticmethod(record))
    monkeypatch.setattr(AgentSessionsDB, "_fetch", arecord)
    monkeypatch.setattr(ingest, "TALLY_TTL_S", 0)
    client = rpc(app)
    status = await client.call("agents.ingest.status", {}, Conn())
    claude = next(row for row in status["agents"] if row["agent"] == "claude")
    assert claude["progress"] == {"sessions": 1, "oldest_at": 100000, "reading": True, "left": 5}
    assert sum("json_extract" in sql for sql in queries) == 1
    queries.clear()
    page = await client.call("sources.list", {}, Conn())
    row = next(row for row in page["sources"] if row["source"] == "agent.claude_code")
    assert row["progress_text"] == claude["progress_text"]
    assert sum("json_extract" in sql for sql in queries) == 3  # 合计 + 两台，不乘工具数
    assert sum("FROM agent_observations" in sql for sql in queries) == 2  # 两个登记的 agent 来源各查一次 tally
    assert sum("source_id NOT IN" in sql for sql in queries) == 2
    assert {device["device_id"]: device["progress_text"] for device in row["devices"]} == {
        node: app.agent_ingest.remote.text("claude", node) for node in ("mac", "win")}


@pytest.mark.parametrize("method", ["status", "list", "tally"])
def test_concurrent_stats_share_queries(app, monkeypatch, method):
    joined = threading.Barrier(6, timeout=5)

    class WaitingFuture(Future):
        def result(self, timeout=None):
            joined.wait()
            return super().result(timeout=5)

    monkeypatch.setattr(ingest, "Future", WaitingFuture)
    queries = []
    fetch, afetch = DB._fetch, AgentSessionsDB._fetch

    def make_record(orig, bound):
        def record(conn, sql, args, one):
            if "FROM observations" in sql or "FROM agent_observations" in sql or "FROM agent_ingest_files" in sql:
                queries.append(sql)
                if len(queries) == 1:
                    joined.wait()
            return orig(conn, sql, args, one)

        def arecord(self, sql, args, one):
            if "FROM observations" in sql or "FROM agent_observations" in sql or "FROM agent_ingest_files" in sql:
                queries.append(sql)
                if len(queries) == 1:
                    joined.wait()
            return orig(self, sql, args, one)

        return arecord if bound else record

    monkeypatch.setattr(DB, "_fetch", staticmethod(make_record(fetch, False)))
    monkeypatch.setattr(AgentSessionsDB, "_fetch", make_record(afetch, True))
    calls = {"status": app.agent_ingest.status, "list": lambda: app.agent_ingest.list_progress({("claude", None)}),
             "tally": lambda: app.ingest.tally("android.sms")}
    with ThreadPoolExecutor(6) as pool:
        futures = [pool.submit(calls[method]) for _ in range(6)]
        results = [future.result(timeout=10) for future in futures]
    assert all(result == results[0] for result in results)
    assert len(queries) == {"status": 4, "list": 2, "tally": 1}[method]


@pytest.mark.parametrize("method", ["sources.list", "agents.ingest.status"])
async def test_poll_across_silent_commit(app, method):
    app.ingest.register_source("agent.codex", platform="core", origin_kind="agent_runtime")
    client = rpc(app)
    ready, release = threading.Event(), threading.Event()

    async def progress():
        page = await client.call(method, {}, Conn())
        if method == "sources.list":
            return next(row for row in page["sources"] if row["source"] == "agent.codex")["progress_text"]
        return next(row for row in page["agents"] if row["agent"] == "codex")["progress"]

    def writer():
        # 用独立连接模拟另一进程的写事务：agent_sessions.db 的读连接是单连接，
        # 同连接写的未提交状态对轮询不可见，轮询应继续读到旧快照而不被阻塞。
        conn = sqlite3.connect(app.agent_db.path, isolation_level=None)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT INTO agent_ingest_files(path,source_id,agent,closed,seen_at,updated_at) "
                         "VALUES('a','codex','codex',1,1,1)")
            ready.set()
            ok = release.wait(3)
            conn.execute("COMMIT" if ok else "ROLLBACK")
            return ok
        finally:
            conn.close()

    before = await progress()
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(writer)
        try:
            assert ready.wait(3)
            assert await progress() == before
        finally:
            release.set()
        assert pending.result(), "poll waited for the writer"
    assert await progress() != before
    assert app.agent_ingest._probe is None


@pytest.mark.parametrize("method", ["list", "external", "tally"])
def test_write_during_flight(app, monkeypatch, method):
    source = "android.sms"
    app.ingest.register_source(source, platform="android", origin_kind="message")
    ready, release = threading.Event(), threading.Event()

    if method == "tally":
        orig_count = app.ingest._count_source

        def paused(*a, **k):
            ans = orig_count(*a, **k)
            if not ready.is_set():
                ready.set()
                assert release.wait(5)
            return ans

        monkeypatch.setattr(app.ingest, "_count_source", paused)
    else:
        orig_progress = app.agent_ingest.remote.progress_many

        def paused(keys):
            ans = orig_progress(keys)
            if not ready.is_set():
                ready.set()
                assert release.wait(5)
            return ans

        monkeypatch.setattr(app.agent_ingest.remote, "progress_many", paused)

    def read():
        if method == "tally":
            return app.ingest.tally(source)["observations"]
        return app.agent_ingest.list_progress({("claude", None)})["claude", None]["sessions"]

    with ThreadPoolExecutor(1) as pool:
        old = pool.submit(read)
        try:
            assert ready.wait(5)
            if method == "tally":
                app.ingest.put_observations(source, [{"kind": "message", "text": "hello"}])
            elif method == "external":
                with sqlite3.connect(app.agent_db.path) as conn:
                    conn.execute("INSERT INTO agent_ingest_files(path,source_id,agent,closed,seen_at,updated_at) "
                                 "VALUES('a','claude','claude',1,1,1)")
                conn.close()
            else:
                with app.agent_db.write() as conn:
                    conn.execute("INSERT INTO agent_ingest_files(path,source_id,agent,closed,seen_at,updated_at) "
                                 "VALUES('a','claude','claude',1,1,1)")
            assert read() == 1
        finally:
            release.set()
        assert old.result() == 0
        assert read() == 1


@pytest.mark.parametrize("error", [RuntimeError, asyncio.CancelledError])
def test_failed_flight_allows_retry(error):
    flights = ingest.StatsFlights()

    def fail():
        raise error()

    with pytest.raises(error):
        flights.run((1,), fail)
    assert flights.run((1,), lambda: 42) == 42


def test_committed_changes_only_refresh_affected_source(app, monkeypatch):
    ing = app.ingest
    for source in ('android.sms', 'android.calls'):
        ing.register_source(source, platform='android', origin_kind='message')
    queries = []
    original = DB._fetch

    def record(conn, sql, args, one):
        if 'FROM observations WHERE source=? GROUP BY device_id' in sql:
            queries.append(args[0])
        return original(conn, sql, args, one)

    monkeypatch.setattr(DB, '_fetch', staticmethod(record))
    monkeypatch.setattr(ingest, 'TALLY_TTL_S', 60)
    assert ing.tally('android.sms')['observations'] == ing.tally('android.calls')['observations'] == 0
    ing.set_switches('android.sms', sync_enabled=False)
    ing.set_device_switch('android.sms', 'tablet', False)
    for i in range(8):
        ing.put_observations('android.calls', [{'kind': 'call', 'text': f'call {i}'}])
        assert ing.tally('android.sms')['observations'] == 0
    assert ing.tally('android.calls')['observations'] == 8
    assert queries == ['android.sms', 'android.calls', 'android.calls']


async def test_sources_list_device_updates_use_receipt_time_not_alarm_time(app, monkeypatch):
    source = "android.alarms"
    app.ingest.register_source(source, platform="android", origin_kind="device")
    received = 1_798_208_460
    monkeypatch.setattr(ingest, "now", lambda: received)
    for device, offset in (("phone", 86400), ("tablet", 172800), ("phone", -86400)):
        received += 60
        assert app.ingest.put_observations(source, [{"kind": "alarm", "text": device, "observed_at": received + offset}],
                                           device_id=device) == 1

    async def read_times():
        page = await rpc(app).call("sources.list", {}, Conn())
        row = next(s for s in page["sources"] if s["source"] == source)
        return row["last_synced_at"], [(d["device_id"], d["last_at"]) for d in row["devices"]]

    devices = [("phone", received * 1000), ("tablet", (received - 60) * 1000)]
    assert await read_times() == (received * 1000, devices)
    received += 60
    assert app.ingest.put_observations(source, [], device_id="phone") == 0
    assert await read_times() == (received * 1000, devices)


def test_agent_alias_totals_and_source_queries_use_covering_indexes(app, monkeypatch):
    plans = []
    original, aoriginal = DB._fetch, AgentSessionsDB._fetch

    def record(conn, sql, args, one):
        if 'FROM agent_observations' in sql and 'GROUP BY' in sql:
            plans.append([row[3] for row in conn.execute('EXPLAIN QUERY PLAN ' + sql, args)])
        return original(conn, sql, args, one)

    def arecord(self, sql, args, one):
        if 'FROM agent_observations' in sql and 'GROUP BY' in sql:
            plans.append([row[3] for row in self.conn.execute('EXPLAIN QUERY PLAN ' + sql, args)])
        return aoriginal(self, sql, args, one)

    with app.agent_db.write() as conn:
        for i, source in enumerate(('agent.claude', 'agent.claude_code', 'agent.claude', 'android.sms')):
            if source.startswith('agent.'):
                conn.execute('INSERT INTO agent_observations(id, source, kind, observed_at, device_id, content_hash, created_at) '
                             'VALUES(?,?,?,1,?,?,2)', (str(i), source, 'agent.intent', 'mac' if i else None, str(i)))
    monkeypatch.setattr(DB, "_fetch", staticmethod(record))
    monkeypatch.setattr(AgentSessionsDB, "_fetch", arecord)
    assert app.agent_ingest.observation_counts() == {'claude': {'agent.intent': 3}}
    assert app.ingest.tally('agent.claude') == {'observations': 2, 'pending': 2, 'devices': {'mac': {'n': 1, 'last': 2}}}
    assert app.ingest.devices('agent.claude')[0]['last_at'] == 2000  # created_at=2 秒，接口统一毫秒
    assert len(plans) == 2
    for plan in plans:
        assert any('SEARCH agent_observations USING COVERING INDEX' in step for step in plan), plan
        assert not any('TEMP B-TREE' in step for step in plan), plan
