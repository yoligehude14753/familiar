"""control_read 的总期限与连接所有权：无读池 / :memory: 不无限等写锁，普通读槽 busy_timeout 不超预算，
满槽与超期都落 ControlReadBusy，取消/超时后连接归还，且不重跑已超时的读取。"""
from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

import pytest

from pam.entry.entry_parts import hello_prefetch
from pam.jobs import bg
from pam.store import db as db_mod
from pam.store.db import CONTROL_READ_SECONDS, ControlReadBusy, DB, READ_POOL

SLOW_SQL = ("WITH RECURSIVE seq(n) AS (VALUES(0) UNION ALL SELECT n+1 FROM seq WHERE n<100000000) "
            "SELECT count(*) AS n FROM seq")


def _hold_write(db: DB):
    locked, release = threading.Event(), threading.Event()

    def hold():
        with db.write() as c:
            c.execute("UPDATE kv SET value='held' WHERE key='k'")
            locked.set()
            assert release.wait(5)

    t = threading.Thread(target=hold, daemon=True)
    t.start()
    return t, locked, release


async def _wait_control_done(timeout: float = 1.0) -> None:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if "db.control_read" not in bg.current().names(kind="thread"):
            return
        await asyncio.sleep(0.01)
    assert "db.control_read" not in bg.current().names(kind="thread")


async def test_control_read_memory_write_lock_is_bounded_and_not_retried(monkeypatch):
    monkeypatch.setattr(db_mod, "CONTROL_READ_SECONDS", 0.12)
    db = DB(Path(":memory:"))
    db.kv_set("k", "v")
    writer, locked, release = _hold_write(db)
    completed: list[dict] = []
    try:
        assert await asyncio.to_thread(locked.wait, 1)
        assert db._readers is None and db._loop_reader is None and db._sync_loop_reader is None

        def read():
            row = db.one("SELECT value FROM kv WHERE key=?", ("k",))
            completed.append(row)
            return row

        started = time.monotonic()
        with pytest.raises(ControlReadBusy):
            await db.control_read(read)
        assert time.monotonic() - started < 0.8
        assert completed == []  # 等锁超期后没有读，也没有补做
        assert writer.is_alive()  # 写事务仍由原持有者握着
    finally:
        release.set()
        writer.join(2)
    assert not writer.is_alive()
    await asyncio.sleep(0.05)
    assert completed == []  # 超时后的读取没有被重做
    assert await db.control_read(lambda: db.kv_get("k")) == "held"
    db.close()


async def test_control_read_without_pool_interrupts_query_and_restores_connection(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "CONTROL_READ_SECONDS", 0.15)
    db = DB(tmp_path / "pam.db")
    db.kv_set("k", "v")
    db._close_readers()
    assert db._readers is None and db._loop_reader is None and db._sync_loop_reader is None
    try:
        started = time.monotonic()
        with pytest.raises(ControlReadBusy):
            await db.control_read(lambda: db.one(SLOW_SQL))
        assert time.monotonic() - started < 1.0
        # 进度处理器和 busy_timeout 都恢复，写连接释放后能正常写与再读
        assert db.conn.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
        db.kv_set("k", "v2")
        assert await db.control_read(lambda: db.kv_get("k")) == "v2"

        def read_in_snapshot():
            with db.snapshot():
                return db.one(SLOW_SQL)

        with pytest.raises(ControlReadBusy):
            await db.control_read(read_in_snapshot)
        assert await db.control_read(lambda: db.kv_get("k")) == "v2"
    finally:
        db.close()


async def test_control_read_pooled_slot_clamps_busy_timeout_and_restores(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "CONTROL_READ_SECONDS", 0.25)
    db = DB(tmp_path / "pam.db")
    db.kv_set("k", "v")
    seen: list[int] = []
    real_fetch = db._fetch

    def observe_busy_timeout(conn, sql, args, one):
        if sql == "SELECT value FROM kv WHERE key=?":
            seen.append(conn.execute("PRAGMA busy_timeout").fetchone()[0])
        return real_fetch(conn, sql, args, one)

    monkeypatch.setattr(db, "_fetch", observe_busy_timeout)
    try:
        assert await db.control_read(lambda: db.kv_get("k")) == "v"
        assert len(seen) == 1 and 0 < seen[0] <= int(CONTROL_READ_SECONDS * 1000)

        readers = [db._readers.get_nowait() for _ in range(READ_POOL)]
        try:
            assert all(c.execute("PRAGMA busy_timeout").fetchone()[0] == 30000 for c in readers)
        finally:
            for c in readers:
                db._readers.put_nowait(c)
        reserve = db._loop_reader.get_nowait()
        try:
            assert reserve.execute("PRAGMA busy_timeout").fetchone()[0] == 0
            assert db._readers.qsize() == READ_POOL
        finally:
            db._loop_reader.put_nowait(reserve)
    finally:
        db.close()


async def test_control_read_timeout_restores_all_reader_timeouts(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "CONTROL_READ_SECONDS", 0.12)
    db = DB(tmp_path / "pam.db")
    db.kv_set("k", "v")
    try:
        with pytest.raises(ControlReadBusy):
            await db.control_read(lambda: db.one(SLOW_SQL))
        await _wait_control_done()
        assert db._readers.qsize() == READ_POOL and db._loop_reader.qsize() == 1
        readers = [db._readers.get_nowait() for _ in range(READ_POOL)]
        try:
            assert all(c.execute("PRAGMA busy_timeout").fetchone()[0] == 30000 for c in readers)
        finally:
            for c in readers:
                db._readers.put_nowait(c)
        assert await db.control_read(lambda: db.kv_get("k")) == "v"
    finally:
        db.close()


async def test_control_cancellation_interrupts_callback_but_preserves_sql_errors(tmp_path, monkeypatch):
    db = DB(tmp_path / "pam.db")
    fetch = db._fetch

    def cancel_during_query(conn, sql, args, one):
        db._tl.control[1].set()  # 已装好 SQLite progress handler，下一次检查会中止查询
        return fetch(conn, sql, args, one)

    def read():
        try:
            return db.one(SLOW_SQL)
        except sqlite3.DatabaseError:
            pytest.fail("取消信号被同步回调当成了数据库故障")

    try:
        with monkeypatch.context() as m:
            m.setattr(db, "_fetch", cancel_during_query)
            with pytest.raises(ControlReadBusy, match="cancelled or expired"):
                await db.control_read(read)
        assert db._readers.qsize() == READ_POOL
        for table in ("missing_control_table", "missing_busy_table", "missing_locked", "missing_interrupted"):
            with pytest.raises(sqlite3.OperationalError, match=f"no such table: {table}") as failure:
                await db.control_read(db.one, f"SELECT * FROM {table}")
            assert not isinstance(failure.value, ControlReadBusy)
            assert failure.value.sqlite_errorcode == sqlite3.SQLITE_ERROR
    finally:
        db.close()


async def test_control_read_full_slots_raises_busy_without_reading(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "CONTROL_READ_SECONDS", 0.15)
    db = DB(tmp_path / "pam.db")
    db.kv_set("k", "v")
    readers = [db._readers.get_nowait() for _ in range(READ_POOL)]
    reserve = db._loop_reader.get_nowait()
    completed: list[dict] = []
    try:
        def read():
            row = db.kv_get("k")
            completed.append(row)
            return row

        started = time.monotonic()
        with pytest.raises(ControlReadBusy):
            await db.control_read(read)
        assert time.monotonic() - started < 0.8
        await _wait_control_done()
        assert completed == []
    finally:
        for c in readers:
            db._readers.put_nowait(c)
        db._loop_reader.put_nowait(reserve)
    assert db._readers.qsize() == READ_POOL and db._loop_reader.qsize() == 1
    assert await db.control_read(lambda: db.kv_get("k")) == "v"
    db.close()


async def test_control_read_cancel_returns_borrowed_slot_and_does_not_retry(tmp_path):
    db = DB(tmp_path / "pam.db")
    db.kv_set("k", "v")
    entered, release = threading.Event(), threading.Event()
    completed: list[dict] = []

    def read():
        with db.snapshot():
            entered.set()
            assert release.wait(5)
            row = db.kv_get("k")
            completed.append(row)
            return row

    task = asyncio.create_task(db.control_read(read))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        assert db._readers.qsize() == READ_POOL - 1  # 借走的是普通读槽
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        # 槽位随真正结束的读取归还，不在取消瞬间被提前放回池里
        assert db._readers.qsize() == READ_POOL - 1
    finally:
        release.set()
    await _wait_control_done()
    assert completed == []  # 取消后已到期的读取不再继续完成
    assert db._readers.qsize() == READ_POOL and db._loop_reader.qsize() == 1
    assert await db.control_read(lambda: db.kv_get("k")) == "v"
    db.close()


@pytest.mark.parametrize("worker", ["hello", "write"])
async def test_loop_reads_during_saturated_worker_snapshot(app, monkeypatch, worker):
    """普通读池满载时，握手和写线程的事务外快照不能挤掉回合收尾、委派查询。"""
    db = app.db
    sid = app.session_store.main_session_id()
    ready = threading.Barrier(READ_POOL + 1, timeout=5)
    entered, release = threading.Event(), threading.Event()
    cursor = app.bus.cursor

    def hold_reader():
        with db.snapshot():
            cursor()
            ready.wait()
            assert release.wait(5)

    def hold_cursor():
        result = cursor()
        entered.set()
        assert release.wait(5)
        return result

    def before_write():
        with db.snapshot():
            return hold_cursor()

    monkeypatch.setattr(app.bus, "cursor", hold_cursor)
    with ThreadPoolExecutor(max_workers=READ_POOL) as executor:
        holders = [executor.submit(hold_reader) for _ in range(READ_POOL)]
        task = None
        try:
            await asyncio.to_thread(ready.wait)
            task = asyncio.create_task(hello_prefetch(app, include_parts=False) if worker == "hello"
                                       else db_mod.write_off_loop(before_write))
            assert await asyncio.to_thread(entered.wait, 1)
            assert db._readers.empty() and db._loop_reader.empty()
            for _ in range(32):
                assert not app.session_store.archived(sid)
                assert app.subagents.in_flight(sid) == []
                with db.snapshot():
                    assert db.one("PRAGMA query_only")["query_only"] == 1
                    assert db.one("PRAGMA busy_timeout")["timeout"] == 0
            assert not task.done()
        finally:
            release.set()
            if task is not None:
                await task
            for holder in holders:
                holder.result()
    assert db._readers.qsize() == READ_POOL and db._loop_reader.qsize() == 1
    assert db._sync_loop_reader.qsize() == 1


@pytest.mark.parametrize("snapshot", [False, True])
async def test_sync_reader_keeps_budget_during_reopen(tmp_path, monkeypatch, snapshot):
    db = DB(tmp_path / "reopen.db")
    pool, slot = db._readers, db._sync_loop_reader
    held = [pool.get_nowait() for _ in range(READ_POOL)]
    closing = threading.Event()
    borrow, take = db._borrow, slot.get

    def wait_for_return(*args, **kwargs):
        closing.set()
        return take(*args, **kwargs)

    def borrow_before_reopen():
        source, reader = borrow()
        assert source is slot
        monkeypatch.setattr(slot, "get", wait_for_return)
        for c in held:
            pool.put_nowait(c)
        reopened.append(executor.submit(db.reopen_readers))
        assert closing.wait(2)  # 旧池已摘下，正在等这个连接归还
        return source, reader

    reopened = []
    monkeypatch.setattr(db, "_borrow", borrow_before_reopen)
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            with pytest.raises(sqlite3.OperationalError, match="interrupted"):
                with db.snapshot() if snapshot else nullcontext():
                    db.one(SLOW_SQL)
            reopened[0].result()
        assert slot.empty() and db._sync_loop_reader.qsize() == 1
    finally:
        db.close()


async def test_non_control_event_loop_read_fails_fast_when_pool_exhausted(tmp_path):
    db = DB(tmp_path / "pam.db")
    db.kv_set("k", "v")
    readers = [db._readers.get_nowait() for _ in range(READ_POOL)]
    reserve = db._sync_loop_reader.get_nowait()
    try:
        assert db._loop_reader.qsize() == 1  # 工作线程的保留连接不能跨池借用
        started = time.monotonic()
        with pytest.raises(sqlite3.OperationalError, match="event loop reader unavailable"):
            db.kv_get("k")
        assert time.monotonic() - started < 0.2
    finally:
        for c in readers:
            db._readers.put_nowait(c)
        db._sync_loop_reader.put_nowait(reserve)
    assert db.kv_get("k") == "v"
    db.close()
