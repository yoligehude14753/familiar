"""网关控制面读取：补推、hello、health 的 DB 读取走受控线程，忙时明确失败且不丢序。"""
from __future__ import annotations

import asyncio
import json
import logging
import threading

import pytest

from pam.entry import gateway as gw_mod
from pam.entry import entry_parts, gateway_edge
from pam.store.db import ControlReadBusy, DB, READ_POOL
from pam.store.events import EventBus
from test_gateway import client  # noqa: F401  （client / app 夹具）


class _Streams:
    async def flush(self, conn, seq):
        pass

    async def wait(self, conn, wake):
        await asyncio.sleep(999)


class _Conn:
    def __init__(self, stop_after: int | None = None):
        self.sent, self.stop_after = [], stop_after

    async def room(self, frac=0.5):
        pass

    async def send(self, frame):
        self.sent.append(frame)
        if self.stop_after is not None and len(self.sent) >= self.stop_after:
            raise ConnectionError("done")


async def test_pump_uses_control_read_on_first_batch_and_retries_busy_without_losing_seq(tmp_path, monkeypatch):
    db = DB(tmp_path / "pam.db")
    bus = EventBus(db)
    main_thread = threading.get_ident()
    events = [bus.emit("feed.updated", {"i": i}) for i in range(3)]
    seen_threads = []
    original_since = bus.since

    def observed_since(after, limit=500):
        seen_threads.append(threading.get_ident())
        return original_since(after, limit)

    monkeypatch.setattr(bus, "since", observed_since)
    real = db.control_read
    calls = {"n": 0}

    async def first_busy(read, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ControlReadBusy("pool saturated")
        return await real(read, *args, **kwargs)

    monkeypatch.setattr(db, "control_read", first_busy)
    conn = _Conn(stop_after=3)
    fake = type("G", (), {"bus": bus, "db": db, "streams": _Streams()})()
    await asyncio.wait_for(gw_mod.Gateway._pump(fake, conn, bus.subscribe(wake=True), 0), 5)
    assert calls["n"] == 2
    assert [ev["seq"] for ev in conn.sent] == [ev["seq"] for ev in events]
    assert seen_threads and all(t != main_thread for t in seen_threads)


async def test_pump_sends_full_batches_without_overlapping_reads(tmp_path, monkeypatch):
    db = DB(tmp_path / "pam.db")
    bus = EventBus(db)
    for i in range(5):
        bus.emit("feed.updated", {"i": i})
    real = db.control_read
    active, peak = 0, 0

    async def tracked(read, *args, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.01)
            return await real(read, *args, **kwargs)
        finally:
            active -= 1

    monkeypatch.setattr(db, "control_read", tracked)
    monkeypatch.setattr(gw_mod, "BATCH", 2)
    conn = _Conn(stop_after=5)
    fake = type("G", (), {"bus": bus, "db": db, "streams": _Streams()})()
    await asyncio.wait_for(gw_mod.Gateway._pump(fake, conn, bus.subscribe(wake=True), 0), 5)
    assert len(conn.sent) == 5 and [ev["payload"]["i"] for ev in conn.sent] == [0, 1, 2, 3, 4]
    assert peak == 1


async def test_pump_core_uses_control_read_and_retries_busy_without_duplicates(tmp_path, monkeypatch):
    from types import SimpleNamespace

    db = DB(tmp_path / "pam.db")
    db.ensure("CREATE TABLE remote_outbox (origin_core TEXT NOT NULL, rc_id TEXT NOT NULL, seq INTEGER NOT NULL, "
              "kind TEXT NOT NULL, payload TEXT NOT NULL, created_at REAL NOT NULL, PRIMARY KEY(origin_core, rc_id, seq))")
    with db.write() as c:
        for seq in (1, 2):
            c.execute("INSERT INTO remote_outbox VALUES(?,?,?,?,?,?)",
                      ("peer-core", "rc1", seq, "tool.result", json.dumps({"type": "tool.result", "seq": seq}), float(3 - seq)))  # 时钟回拨，仍按每次调用的 seq 推送
    real = db.control_read
    calls = {"n": 0}

    async def busy_once(read, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ControlReadBusy("pool saturated")
        return await real(read, *args, **kwargs)

    monkeypatch.setattr(db, "control_read", busy_once)
    conn = _Conn(stop_after=2)
    conn.who = {"node_id": "peer-core"}
    fake = SimpleNamespace(app=SimpleNamespace(hybrid=SimpleNamespace(enabled=True)), db=db)
    await asyncio.wait_for(gw_mod.Gateway._pump_core(fake, conn), 5)
    assert calls["n"] == 2
    assert [frame["seq"] for frame in conn.sent] == [1, 2]


async def test_health_busy_returns_503_and_audits_real_status(client, app, monkeypatch, caplog):
    from test_gateway import login  # noqa: F401

    await login(client, app, "health-busy")
    gateway_edge._health_logged.clear()

    async def always_busy(read, *args, **kwargs):
        raise ControlReadBusy("pool saturated")

    monkeypatch.setattr(app.db, "control_read", always_busy)
    with caplog.at_level(logging.INFO, logger="pam.audit"):
        r = await client.get("/v1/health", headers={"X-Test-Remote": "100.70.1.2"})
    body = await r.json()
    assert r.status == 503 and body["error"]["code"] == "busy"
    rows = [json.loads(m) for m in caplog.messages if m.startswith("{") and '"http.health"' in m]
    assert rows and rows[-1]["status"] == 503 and rows[-1]["ok"] is False


async def test_health_slow_kv_runs_off_loop_and_keeps_auth(client, app, monkeypatch):
    from test_gateway import login

    tok = await login(client, app, "health-slow")
    main_thread = threading.get_ident()
    loop = asyncio.get_running_loop()
    entered, release = threading.Event(), threading.Event()
    seen = []
    real_kv = app.db.kv_get

    def slow_kv(key, default=None):
        seen.append((key, threading.get_ident()))
        if key in ("owner.claim", "naming_asked"):
            entered.set()
            assert release.wait(3)
        return real_kv(key, default)

    monkeypatch.setattr(app.db, "kv_get", slow_kv)
    task = asyncio.create_task(client.get("/v1/health", headers={"Authorization": "Bearer " + tok["access_token"]}))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        heartbeat = loop.time()
        await asyncio.sleep(0.03)
        assert loop.time() - heartbeat < 0.25 and not task.done()
    finally:
        release.set()
    r = await asyncio.wait_for(task, 3)
    body = await r.json()
    assert r.status == 200 and body["ok"] is True and body["claim_pending"] is False
    assert seen and all(t != main_thread for k, t in seen if k in ("owner.claim", "naming_asked"))


async def test_health_full_reader_pool_still_answers_or_503_cleanly(client, app):
    db = app.db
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
        r = await asyncio.wait_for(client.get("/v1/health"), 5)
        body = await r.json()
        assert r.status in (200, 503)
        if r.status == 503:
            assert body["error"]["code"] == "busy"
        else:
            assert body["ok"] is True and "host_id" in body
    finally:
        release.set()
        assert all(await asyncio.gather(*holders))
    # 读池和事件循环的回退读连接都被占住：鉴权读不了库时必须 503，不能当匿名 200
    readers = [db._readers.get_nowait() for _ in range(READ_POOL)]
    reserve = db._loop_reader.get_nowait()
    try:
        r = await asyncio.wait_for(client.get("/v1/health"), 3)
        assert r.status == 503 and (await r.json())["error"]["code"] == "busy"
    finally:
        db._loop_reader.put_nowait(reserve)
        for reader in readers:
            db._readers.put_nowait(reader)


async def test_hello_slow_cursor_reads_off_loop(client, app, monkeypatch):
    from test_gateway import WS, login

    tok = await login(client, app, "hello-slow")
    main_thread = threading.get_ident()
    loop = asyncio.get_running_loop()
    entered, release = threading.Event(), threading.Event()
    seen = []
    real_cursor = app.bus.cursor

    def slow_cursor():
        seen.append(threading.get_ident())
        entered.set()
        assert release.wait(3)
        return real_cursor()

    monkeypatch.setattr(app.bus, "cursor", slow_cursor)
    w = WS(await client.ws_connect("/v1/ws"))
    await w.send({"type": "hello", "stream_modes": ["v2"], "access_token": tok["access_token"],
                  "node_id": "hello-slow", "platform": "macos", "last_seq": 0})
    task = asyncio.create_task(w.until(lambda f: f.get("type") in ("hello_ok", "error")))
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        heartbeat = loop.time()
        await asyncio.sleep(0.03)
        assert loop.time() - heartbeat < 0.25 and not task.done()
    finally:
        release.set()
    ok = await asyncio.wait_for(task, 3)
    assert ok["type"] == "hello_ok"
    assert seen and all(t != main_thread for t in seen)


async def test_hello_busy_returns_error_not_hello_ok(client, app, monkeypatch):
    from test_gateway import connect, login

    tok = await login(client, app, "hello-busy")

    async def always_busy(read, *args, **kwargs):
        raise ControlReadBusy("pool saturated")

    monkeypatch.setattr(app.db, "control_read", always_busy)
    _, frame = await connect(client, tok["access_token"], node_id="hello-busy")
    assert frame["type"] == "error" and frame["error"]["code"] == "busy"
    assert not client.gw.conns


async def test_health_auth_and_file_reads_stay_off_loop(client, app, monkeypatch):
    from test_gateway import login

    token = (await login(client, app, "health-reader"))["access_token"]
    loop_thread = threading.get_ident()
    calls = []

    def observe(owner, name):
        original = getattr(owner, name)

        def read(*args, **kwargs):
            calls.append((name, threading.get_ident()))
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, name, read)

    observe(app.auth, "check_access")
    observe(entry_parts, "web_build")
    observe(entry_parts, "web_version")
    observe(entry_parts.hotcfg, "fingerprints")
    observe(entry_parts.deps_status, "public")
    anonymous = await (await client.get("/v1/health")).json()
    authed = await (await client.get("/v1/health", headers={"Authorization": "Bearer " + token})).json()
    assert "roster" not in anonymous and "roster" in authed
    assert [name for name, _ in calls].count("check_access") == 1
    assert {name for name, _ in calls} == {"check_access", "web_build", "web_version", "fingerprints", "public"}
    assert all(tid != loop_thread for _, tid in calls), calls


async def test_hello_cancel_during_prefetch_cleans_up_before_reconnect(client, app, monkeypatch):
    from test_gateway import login
    from test_repair_identity import FakeWS, _no_frames

    gw = client.gw
    original = gw_mod.hello_prefetch
    token = (await login(client, app, "retry"))["access_token"]
    hello = {"type": "hello", "stream_modes": ["v2"], "access_token": token}
    waiting = asyncio.Event()
    subs = list(app.bus._subs)

    async def pause(*args, **kwargs):
        waiting.set()
        await asyncio.Future()

    monkeypatch.setattr(gw_mod, "hello_prefetch", pause)
    old = FakeWS()
    session = asyncio.create_task(gw.session(old, hello, _no_frames(), "127.0.0.1", False, "lan"))
    try:
        await asyncio.wait_for(waiting.wait(), 3)
        gw._local_event({"type": "event", "event": "transient", "ephemeral": True})
        await asyncio.sleep(0)
    finally:
        session.cancel()
        with pytest.raises(asyncio.CancelledError):
            await session
    assert not gw.conns and not gw.streams.connections and app.bus._subs == subs
    assert not old.frames
    monkeypatch.setattr(gw_mod, "hello_prefetch", original)
    new = FakeWS()
    await gw.session(new, hello, _no_frames(), "127.0.0.1", False, "lan")
    assert new.frames[0]["type"] == "hello_ok" and not gw.conns


async def test_disconnect_cancels_read_but_preserves_accepted_write(client, app, monkeypatch):
    from test_gateway import login
    from test_repair_identity import FakeWS

    gw, ws = client.gw, FakeWS()
    token = (await login(client, app, "gone"))["access_token"]
    hello = {"type": "hello", "stream_modes": ["v2"], "access_token": token}
    running = {}
    release = asyncio.Event()

    async def hold(method, params, conn):
        running[method] = asyncio.current_task()
        await release.wait()
        return {}, None

    async def frames():
        for method in ("core.status", "devices.rename"):
            yield "text", json.dumps({"type": "req", "method": method, "id": method})
        while len(running) != 2:
            await asyncio.sleep(0)

    monkeypatch.setattr(gw.rpc, "call_text", hold)
    try:
        await asyncio.wait_for(gw.session(ws, hello, frames(), "127.0.0.1", False, "lan"), 5)
        assert running["core.status"].cancelled()
        assert not running["devices.rename"].done()
    finally:
        release.set()
        await asyncio.gather(*running.values(), return_exceptions=True)
    assert not running["devices.rename"].cancelled()
    assert [frame["type"] for frame in ws.frames] == ["hello_ok"]


async def test_module_prefetch_neither_extends_ttl_nor_replaces_newer_choices(app):
    mod = app.modules
    mod.overrides()
    mod.choice_epochs()
    before = mod._cache, mod._choice_epoch_cache
    data = await app.db.control_read(entry_parts._modules_prefetch, app)
    entry_parts._apply_modules_prefetch(app, data)
    assert (mod._cache, mod._choice_epoch_cache) == before
    mod._cache = (0.0, {})
    data = await app.db.control_read(entry_parts._modules_prefetch, app)
    assert mod._cache == (0.0, {})  # 读取完成不代表请求还活着，未合并时不得改共享缓存
    newer = (0.0, {})
    mod._cache = newer
    entry_parts._apply_modules_prefetch(app, data)
    assert mod._cache is newer


async def test_health_admission_busy_is_audited_and_does_not_become_500(client, app, monkeypatch, caplog):
    gateway_edge._health_logged.clear()

    def busy():
        raise ControlReadBusy("no network policy reader")

    monkeypatch.setattr(app.access, "mode", busy)
    with caplog.at_level(logging.INFO, logger="pam.audit"):
        response = await client.get("/v1/health", headers={"CF-Connecting-IP": "203.0.113.2"})
    assert response.status == 503 and (await response.json())["error"]["code"] == "busy"
    rows = [json.loads(m) for m in caplog.messages if m.startswith("{") and '"http.health"' in m]
    assert rows[-1]["status"] == 503 and rows[-1]["ok"] is False


async def test_health_does_not_consume_ticket_when_authorization_wins(client, app, monkeypatch):
    from pam.identity import trust
    from pam.identity.auth import _h
    from test_gateway import login

    token = (await login(client, app, "ticket"))["access_token"]
    monkeypatch.setattr(trust, "URL_TICKET_MAX_USES", 1)
    ticket = trust.issue_url_ticket(app, app.auth.check_access(token), _h(token), "/v1/health")["ticket"]
    url = "/v1/health?ticket=" + ticket
    bad = await (await client.get(url, headers={"Authorization": "Bearer invalid"})).json()
    good = await (await client.get(url)).json()
    used = await (await client.get(url)).json()
    assert "roster" not in bad and "roster" in good and "roster" not in used


@pytest.mark.parametrize("credential", ["refresh_token", "claim"])
async def test_redeemed_hello_does_not_lose_credentials_if_control_pool_is_busy(client, app, monkeypatch, credential):
    from test_gateway import login
    from test_hello_handshake_matrix import new_claim
    from test_repair_identity import FakeWS, _no_frames

    nid = "road"
    secret = new_claim(app) if credential == "claim" else (await login(client, app, nid))[credential]
    hello = {"type": "hello", "stream_modes": ["v2"], "platform": "macos", "node_id": nid, credential: secret}

    async def always_busy(*args, **kwargs):
        raise ControlReadBusy("pool saturated")

    monkeypatch.setattr(app.db, "control_read", always_busy)
    for attempt in range(2):
        ws = FakeWS()
        await client.gw.session(ws, hello, _no_frames(), "127.0.0.1", False, "lan+noise", noise_pub=b"a" * 32)
        first = ws.frames[0]
        if not attempt:
            assert first["type"] == "hello_ok"
            assert app.auth.check_access(first["auth"]["access_token"])["node_id"] == nid
            assert first["seq"] == first["soul"]["seq"]
        else:
            assert first["error"]["code"] == "unauthorized" and "auth" not in first
    assert not client.gw.conns and not client.gw.streams.connections


async def test_cancelled_registration_cannot_publish_online_after_disconnect(client, app, monkeypatch):
    from test_gateway import login
    from test_repair_identity import FakeWS, _no_frames

    token = (await login(client, app, "cancel-register"))["access_token"]
    hello = {"type": "hello", "stream_modes": ["v2"], "access_token": token}
    entered, release = threading.Event(), threading.Event()
    late = []
    original = app.auth.note_hello

    def pause(*args):
        entered.set()
        if not release.wait(2):
            late.append("blocked loop")
        return original(*args)

    monkeypatch.setattr(app.auth, "note_hello", pause)
    ws = FakeWS()
    session = asyncio.create_task(client.gw.session(ws, hello, _no_frames(), "127.0.0.1", False, "lan"))
    try:
        assert await asyncio.to_thread(entered.wait, 3)
        session.cancel()
        await asyncio.sleep(0.02)
        assert not session.done() and not late
    finally:
        release.set()
        await asyncio.gather(session, return_exceptions=True)
    assert session.cancelled() and not ws.frames and not client.gw.conns
    events = [e["payload"]["change"] for e in app.bus.since(0) if e["event"] == "devices.updated"]
    assert events[-2:] == ["connected", "disconnected"]


async def test_revoked_while_hello_waits_for_device_never_gets_hello_ok(client, app, monkeypatch):
    from test_gateway import login
    from test_repair_identity import FakeWS, _no_frames

    nid = "revoke-before-hello"
    token = (await login(client, app, nid))["access_token"]
    hello = {"type": "hello", "stream_modes": ["v2"], "access_token": token}
    real = app.db.control_read
    dropped = False

    async def remove_after_read(read, *args, **kwargs):
        nonlocal dropped
        result = await real(read, *args, **kwargs)
        if not dropped:
            dropped = True
            app.auth.remove_device(nid)
            await asyncio.sleep(0)  # 先让吊销回调处理当时已经登记的连接。
            await client.gw.revalidate()  # 此时尚未登记连接，不能依赖定时复查拦住它。
        return result

    monkeypatch.setattr(app.db, "control_read", remove_after_read)
    ws = FakeWS()
    await client.gw.session(ws, hello, _no_frames(), "127.0.0.1", False, "lan")
    assert dropped and ws.close_code == 4401
    assert [f["type"] for f in ws.frames] == ["error"] and "auth" not in ws.frames[0]
    assert not client.gw.conns and not client.gw.streams.connections


async def test_health_file_queue_shares_total_budget(client, app, monkeypatch):
    from test_gateway import login

    token = (await login(client, app, "budget"))["access_token"]
    original = app.job_manager.thread
    entered = []

    async def slow(fn, *args, kind, **kwargs):
        if kind == "core_status":
            entered.append(kind)
            await asyncio.sleep(0.5)
        return await original(fn, *args, kind=kind, **kwargs)

    monkeypatch.setattr(app.job_manager, "thread", slow)
    monkeypatch.setattr(gateway_edge, "CONTROL_READ_SECONDS", 0.2)
    response = await client.get("/v1/health", headers={"Authorization": "Bearer " + token})
    assert entered and response.status == 503 and (await response.json())["error"]["code"] == "busy"


async def test_reconnect_includes_stream_started_while_hello_snapshot_was_waiting(client, app, monkeypatch):
    from types import SimpleNamespace

    from test_gateway import login
    from test_repair_identity import FakeWS, _no_frames

    gw, ws = client.gw, FakeWS()
    token = (await login(client, app, "stream-reconnect"))["access_token"]
    hello = {"type": "hello", "stream_modes": ["v2"], "access_token": token}
    identity = {"session_id": "main", "message_id": "in-flight", "generation": 1}
    arriving = SimpleNamespace(state="streaming", identity=identity, revoke=lambda node: None)
    real = gw_mod.hello_prefetch

    async def stream_arrives(*args, **kwargs):
        gw.streams.owners["in-flight"] = arriving
        return await real(*args, **kwargs)

    monkeypatch.setattr(gw_mod, "hello_prefetch", stream_arrives)
    try:
        await gw.session(ws, hello, _no_frames(), "127.0.0.1", False, "lan")
        assert ws.frames[0]["active_streams"] == [identity]
    finally:
        gw.streams.owners.pop("in-flight", None)


async def test_no_reader_during_hello_auth_returns_busy_without_registering(client, app):
    from test_gateway import login
    from test_repair_identity import FakeWS, _no_frames

    token = (await login(client, app, "hello-pool"))["access_token"]
    hello = {"type": "hello", "stream_modes": ["v2"], "access_token": token}
    ws, db = FakeWS(), app.db
    readers = [db._readers.get_nowait() for _ in range(READ_POOL)]
    reserve = db._loop_reader.get_nowait()
    try:
        await client.gw.session(ws, hello, _no_frames(), "127.0.0.1", False, "lan")
    finally:
        db._loop_reader.put_nowait(reserve)
        for reader in readers:
            db._readers.put_nowait(reader)
    assert ws.close_code == 1013 and ws.frames[0]["error"]["code"] == "busy"
    assert not client.gw.conns and not client.gw._auth_pending


async def test_disconnect_writes_off_loop_before_reconnected_presence(client, app, monkeypatch):
    from test_gateway import login
    from test_repair_identity import FakeWS, _no_frames

    nid = "presence-race"
    token = (await login(client, app, nid))["access_token"]
    hello = {"type": "hello", "stream_modes": ["v2"], "access_token": token}
    gw = client.gw
    started, release, blocked = threading.Event(), threading.Event(), threading.Event()
    original = app.auth.touch_device
    touches = []

    def slow_disconnect(node):
        touches.append(threading.get_ident())
        if len(touches) == 2:
            started.set()
            if not release.wait(2):
                blocked.set()
        return original(node)

    monkeypatch.setattr(app.auth, "touch_device", slow_disconnect)
    old = asyncio.create_task(gw.session(FakeWS(), hello, _no_frames(), "127.0.0.1", False, "lan"))
    try:
        assert await asyncio.to_thread(started.wait, 3)
        assert not blocked.is_set() and not gw.conns
        new = asyncio.create_task(gw.session(FakeWS(), hello, _no_frames(), "127.0.0.1", False, "lan"))
        await asyncio.sleep(0.02)
    finally:
        release.set()
        await old
    await new
    assert all(t != threading.get_ident() for t in touches)
    events = [e["payload"]["change"] for e in app.bus.since(0) if e["event"] == "devices.updated"]
    assert events[-4:] == ["connected", "disconnected"] * 2
