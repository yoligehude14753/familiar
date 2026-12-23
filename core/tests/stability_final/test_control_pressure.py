"""Independent control-pressure acceptance: slow reads, full read pool, write lock, recovery and seq continuity.

Synthetic temporary DB/app only. Product code is read-only here.
"""
from __future__ import annotations

import asyncio
import threading

import pytest

from pam.entry import status_rpc
from pam.store.db import ControlReadBusy, READ_POOL
from test_gateway import WS, client, login  # noqa: F401  (fixtures)


def _hold_read_slots(db, count=READ_POOL):
    ready = threading.Barrier(count + 1, timeout=5)
    release = threading.Event()

    def hold():
        with db.snapshot():
            db.kv_get("core.epoch")
            ready.wait()
            return release.wait(5)

    holders = [asyncio.create_task(asyncio.to_thread(hold)) for _ in range(count)]
    return ready, release, holders


async def _hold_write_lock(db, sql: str):
    locked = threading.Event()
    release = threading.Event()

    def hold():
        with db.write() as conn:
            conn.execute(sql)
            locked.set()
            return release.wait(5)

    task = asyncio.create_task(asyncio.to_thread(hold))
    await asyncio.to_thread(locked.wait, 2)
    return release, task


def _status_route(app, client):
    status_rpc.prime_relay(app)
    return next(r for r in status_rpc.routes(app, client.gw) if r.name == "core.status")


async def test_full_pool_write_lock_slow_read_keeps_loop_and_recovers_business(client, app, monkeypatch):
    db = app.db
    tok = await login(client, app, "pressure-health", "macos")
    headers = {"Authorization": "Bearer " + tok["access_token"]}
    route = _status_route(app, client)
    warm = await route.fn({}, None)
    assert warm["is_empty"] is True  # fresh synthetic app has no user-visible data yet
    events = [app.bus.emit("feed.updated", {"i": i}) for i in range(3)]
    committed_epoch, committed_seq = app.epoch, events[-1]["seq"]
    assert app.bus.last_seq() == committed_seq

    main_thread = threading.get_ident()
    slow_entered, slow_release = threading.Event(), threading.Event()
    seen_threads: list[int] = []
    real_kv = db.kv_get

    def slow_kv(key, default=None):
        if key == "owner.claim" and not slow_release.is_set():
            seen_threads.append(threading.get_ident())
            slow_entered.set()
            assert slow_release.wait(5)
        return real_kv(key, default)

    monkeypatch.setattr(db, "kv_get", slow_kv)
    ready, slot_release, holders = _hold_read_slots(db)
    writer_release = writer_task = health_task = slot_task = None
    try:
        await asyncio.to_thread(ready.wait)
        assert db._readers.empty()
        writer_release, writer_task = await _hold_write_lock(
            db, "INSERT INTO sessions(session_id,kind,created_at,updated_at) VALUES('qa-pressure','side',1,1)")

        health_task = asyncio.create_task(client.get("/v1/health", headers=headers))
        await asyncio.to_thread(slow_entered.wait, 2)
        assert seen_threads and seen_threads[0] != main_thread
        assert db._loop_reader.empty()  # health's slow snapshot holds the reserve reader

        # The event loop must keep turning while the slow health read holds the reserve reader,
        # all ordinary readers are borrowed and a writer holds an uncommitted transaction.
        slot_task = asyncio.create_task(route.fn({}, None))
        await asyncio.sleep(0.05)
        assert not slot_task.done()
        loop = asyncio.get_running_loop()
        beat = loop.time()
        await asyncio.sleep(0.03)
        assert loop.time() - beat < 0.25
        slot_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await slot_task
        slot_task = None
        for _ in range(100):
            if app.job_manager.bg.names(kind="thread").count("db.control_read") == 1:
                break
            await asyncio.sleep(0.01)
        assert app.job_manager.bg.names(kind="thread").count("db.control_read") == 1

        slow_release.set()
        health = await asyncio.wait_for(health_task, 3)
        health_task = None
        body = await health.json()
        assert health.status == 200 and body["ok"] is True
        assert body["claim_pending"] is False
        assert body["epoch"] == committed_epoch and body["seq"] == committed_seq

        # Health 200 is not the business check: core.status must see the same committed snapshot
        # (the writer's uncommitted user session must stay invisible).
        business = await asyncio.wait_for(route.fn({}, None), 3)
        assert business["epoch"] == committed_epoch
        assert business["is_empty"] is True

        writer_release.set()
        await writer_task
        writer_task, writer_release = None, None
        committed_business = await asyncio.wait_for(route.fn({}, None), 3)
        assert committed_business["epoch"] == committed_epoch
        assert committed_business["is_empty"] is False  # committed user session is visible
        after_commit = await asyncio.wait_for(client.get("/v1/health", headers=headers), 3)
        after_body = await after_commit.json()
        assert after_commit.status == 200 and after_body["ok"] is True
        assert after_body["epoch"] == committed_epoch and after_body["seq"] == committed_seq
    finally:
        for task in (slot_task, health_task):
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        if writer_release is not None:
            writer_release.set()
        if writer_task is not None:
            await asyncio.gather(writer_task, return_exceptions=True)
        slow_release.set()
        slot_release.set()
        await asyncio.gather(*holders, return_exceptions=True)


async def test_pump_slow_read_full_pool_write_lock_no_seq_loss(client, app, monkeypatch):
    db = app.db
    tok = await login(client, app, "pressure-pump", "macos")
    headers = {"Authorization": "Bearer " + tok["access_token"]}
    route = _status_route(app, client)
    warm = await route.fn({}, None)
    assert warm["is_empty"] is True
    events = [app.bus.emit("feed.updated", {"i": i}) for i in range(6)]
    committed_epoch = app.epoch

    slow_entered, slow_release = threading.Event(), threading.Event()
    main_thread = threading.get_ident()
    seen: list[int] = []
    real_fetch = db._fetch

    def slow_fetch(conn, sql, args, one):
        if "FROM events WHERE seq>?" in sql and not slow_release.is_set():
            seen.append(threading.get_ident())
            slow_entered.set()
            assert slow_release.wait(5)
        return real_fetch(conn, sql, args, one)

    monkeypatch.setattr(db, "_fetch", slow_fetch)
    ws = WS(await client.ws_connect("/v1/ws"))
    slot_ready = slot_release = writer_release = None
    holders, writer_task = [], None
    status_task = control_slow_task = None
    try:
        await ws.send({"type": "hello", "stream_modes": ["v2"], "access_token": tok["access_token"],
                       "node_id": "pressure-pump", "platform": "macos", "last_seq": 0, "epoch": committed_epoch})
        ok = await ws.until(lambda f: f.get("type") in ("hello_ok", "error"))
        assert ok["type"] == "hello_ok"
        await asyncio.to_thread(slow_entered.wait, 2)
        assert seen and seen[0] != main_thread
        # The pump's slow read borrowed one ordinary read slot; three remain.
        assert db._readers.qsize() == READ_POOL - 1

        rows = db.all("SELECT seq,type FROM events ORDER BY seq")
        soul_seq = int((ok.get("soul") or {}).get("seq") or 0)
        expected = [r["seq"] for r in rows
                    if not r["type"].startswith(("tool.", "session.")) and r["type"] != "event.in"
                    and not (r["type"] == "soul.state" and r["seq"] <= soul_seq)]
        assert set(ev["seq"] for ev in events) <= set(expected)

        # Occupy the remaining ordinary read slots: all READ_POOL slots are now held.
        slot_ready, slot_release, holders = _hold_read_slots(db, READ_POOL - 1)
        await asyncio.to_thread(slot_ready.wait)
        assert db._readers.empty()
        writer_release, writer_task = await _hold_write_lock(
            db, "INSERT INTO sessions(session_id,kind,created_at,updated_at) VALUES('qa-pump','side',1,1)")
        assert db._loop_reader.qsize() == 1

        health = await asyncio.wait_for(client.get("/v1/health", headers=headers), 3)
        body = await health.json()
        assert health.status == 200 and body["ok"] is True
        assert body["epoch"] == committed_epoch and body["seq"] == expected[-1]

        business = await asyncio.wait_for(route.fn({}, None), 3)
        assert business["epoch"] == committed_epoch and business["is_empty"] is True

        # Hold the reserve reader with a slow control read and cancel a waiter behind it.
        ctl_entered, ctl_release = threading.Event(), threading.Event()

        def slow_control():
            with db.snapshot():
                ctl_entered.set()
                assert ctl_release.wait(5)
                return db.kv_get("core.epoch")

        control_slow_task = asyncio.create_task(db.control_read(slow_control))
        await asyncio.to_thread(ctl_entered.wait, 2)
        assert db._loop_reader.empty()
        status_task = asyncio.create_task(route.fn({}, None))
        await asyncio.sleep(0.05)
        assert not status_task.done()
        loop = asyncio.get_running_loop()
        beat = loop.time()
        await asyncio.sleep(0.03)
        assert loop.time() - beat < 0.25
        status_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await status_task
        status_task = None
        for _ in range(100):
            if app.job_manager.bg.names(kind="thread").count("db.control_read") == 2:
                break
            await asyncio.sleep(0.01)
        assert app.job_manager.bg.names(kind="thread").count("db.control_read") == 2

        ctl_release.set()
        assert await asyncio.wait_for(control_slow_task, 3) == committed_epoch
        control_slow_task = None
        assert db._loop_reader.qsize() == 1

        slow_release.set()
        await ws.until(lambda f: f.get("type") == "event" and f.get("seq") == expected[-1], timeout=5)
        got = [f["seq"] for f in ws.frames if f.get("type") == "event"]
        assert got == expected and len(got) == len(set(got))
        assert set(ev["seq"] for ev in events) <= set(got)

        writer_release.set()
        await writer_task
        writer_task, writer_release = None, None
        business_after = await asyncio.wait_for(route.fn({}, None), 3)
        assert business_after["epoch"] == committed_epoch and business_after["is_empty"] is False
        after_commit = await asyncio.wait_for(client.get("/v1/health", headers=headers), 3)
        after_body = await after_commit.json()
        assert after_commit.status == 200 and after_body["ok"] is True
        assert after_body["epoch"] == committed_epoch and after_body["seq"] == expected[-1]
    finally:
        for task in (status_task, control_slow_task):
            if task is not None and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        if writer_release is not None:
            writer_release.set()
        if writer_task is not None:
            await asyncio.gather(writer_task, return_exceptions=True)
        slow_release.set()
        if 'ctl_release' in locals():
            ctl_release.set()
        if slot_release is not None:
            slot_release.set()
        if holders:
            await asyncio.gather(*holders, return_exceptions=True)
        await ws.ws.close()


async def test_control_read_cancel_and_timeout_release_reader_and_recover(app):
    db = app.db
    committed = db.kv_get("core.epoch")
    ready, slot_release, holders = _hold_read_slots(db)
    try:
        await asyncio.to_thread(ready.wait)
        assert db._readers.empty()

        entered, release = threading.Event(), threading.Event()

        def slow_read():
            with db.snapshot():
                entered.set()
                assert release.wait(5)
                return db.kv_get("core.epoch")

        cancel_task = asyncio.create_task(db.control_read(slow_read))
        await asyncio.to_thread(entered.wait, 2)
        assert db._loop_reader.empty()
        cancel_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancel_task
        release.set()
        for _ in range(100):
            if not db._loop_reader.empty():
                break
            await asyncio.sleep(0.01)
        assert db._loop_reader.qsize() == 1
        assert await db.control_read(lambda: db.kv_get("core.epoch")) == committed

        timed = asyncio.create_task(db.control_read(
            lambda: db.one("WITH RECURSIVE seq(n) AS (VALUES(0) UNION ALL SELECT n+1 FROM seq WHERE n<100000000) SELECT count(*) FROM seq")))
        await asyncio.sleep(0.05)
        loop = asyncio.get_running_loop()
        beat = loop.time()
        await asyncio.sleep(0.03)
        assert loop.time() - beat < 0.25
        with pytest.raises(ControlReadBusy):
            await asyncio.wait_for(timed, 4)
        assert db._loop_reader.qsize() == 1
        assert await db.control_read(lambda: db.kv_get("core.epoch")) == committed
    finally:
        slot_release.set()
        await asyncio.gather(*holders, return_exceptions=True)
