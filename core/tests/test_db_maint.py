# 库文件归还空闲页（bugs-0.3.9.1 K1，db_maint.py）：首次切 auto_vacuum=INCREMENTAL（一次 VACUUM），之后 incremental_vacuum 分批；
# 大库只在深夜窗口做；全文索引 rowid 不受影响；按页 backup 的副本带着 INCREMENTAL。
# 跑：uv run pytest tests/test_db_maint.py
from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from datetime import datetime
from types import SimpleNamespace

import pytest

from pam.store import db_maint
from pam.store.db import DB, now


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setattr(db_maint, "CONVERT_MIN_MB", 1)
    monkeypatch.setattr(db_maint, "INCR_MIN_MB", 0.5)
    monkeypatch.setattr(db_maint, "INCR_PAGES", 64)
    monkeypatch.setattr(db_maint, "PAUSE_S", 0)


def fill(db: DB, n: int, prefix: str = "m") -> None:
    body = "秋雨夜读 " * 200
    with db.write() as c:
        c.execute("INSERT OR IGNORE INTO sessions(session_id,kind,created_at,updated_at) VALUES('s','main',0,0)")
        c.executemany("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES(?,?,?,?,?)",
                      [(f"{prefix}{i}", "s", "user", f"{body} tag{prefix}{i}x", now()) for i in range(n)])


def drop(db: DB, prefix: str, keep_every: int) -> None:
    with db.write() as c:
        c.execute("DELETE FROM messages WHERE message_id LIKE ? AND CAST(substr(message_id, ?) AS INTEGER) % ? != 0", (f"{prefix}%", len(prefix) + 1, keep_every))


def size(db: DB) -> int:
    return db.path.stat().st_size


def test_converts_then_reclaims_incrementally(tmp_path, small):
    db = DB(tmp_path / "pam.db")
    fill(db, 1500)
    drop(db, "m", 10)
    rows = db.all("SELECT rowid, message_id FROM messages ORDER BY rowid")
    before = size(db) + (tmp_path / "pam.db-wal").stat().st_size
    r = db_maint.run(db.path)
    assert r["action"] == "vacuum" and r["after"]["auto_vacuum"] == 2 and r["after"]["free"] == 0
    assert size(db) < before / 4 and (tmp_path / "pam.db-wal").stat().st_size == 0
    assert db.all("SELECT rowid, message_id FROM messages ORDER BY rowid") == rows  # 外部内容全文索引靠 rowid 对上原表
    hit = db.one("SELECT m.message_id FROM messages_fts f JOIN messages m ON m.rowid=f.rowid WHERE messages_fts MATCH ?", ("tagm150x",))
    assert hit == {"message_id": "m150"}
    db.conn.execute("INSERT INTO messages_fts(messages_fts) VALUES('integrity-check')")
    assert db.one("PRAGMA quick_check")["quick_check"] == "ok"
    fill(db, 1000, "n")
    drop(db, "n", 1000)
    r = db_maint.run(db.path)
    assert r["action"] == "incremental" and r["batches"] > 1 and r["after"]["free"] == 0 and r["after"]["pages"] < r["before"]["pages"] / 2
    assert size(db) == r["after"]["pages"] * r["after"]["page_size"]
    assert db_maint.run(db.path)["action"] == "none"


def test_small_waste_is_left_alone(tmp_path, small, monkeypatch):
    db = DB(tmp_path / "pam.db")
    fill(db, 1500)
    with db.write() as c:
        c.execute("DELETE FROM messages WHERE CAST(substr(message_id, 2) AS INTEGER) % 10 = 0")  # 空闲不过半：不动
    assert db_maint.run(db.path)["action"] == "none"
    drop(db, "m", 10)
    monkeypatch.setattr(db_maint, "CONVERT_MIN_MB", 10_000)  # 过半但不到下限：不动
    assert db_maint.run(db.path)["action"] == "none" and db.one("PRAGMA auto_vacuum")["auto_vacuum"] == 0


def test_big_database_waits_for_night_window(tmp_path, small, monkeypatch):
    db = DB(tmp_path / "pam.db")
    fill(db, 1500)
    drop(db, "m", 10)
    monkeypatch.setattr(db_maint, "CONVERT_NOW_MAX_MB", 0)
    assert db_maint.run(db.path, at=datetime(2026, 11, 11, 14, 0))["action"] == "wait_window"
    assert db.one("PRAGMA auto_vacuum")["auto_vacuum"] == 0
    assert db_maint.run(db.path, at=datetime(2026, 11, 11, 3, 30))["action"] == "vacuum"


def test_rowid_unsafe_content_table_blocks_vacuum(tmp_path, small):
    db = DB(tmp_path / "pam.db")
    with db.write() as c:
        c.execute("CREATE TABLE notes(body TEXT)")
        c.execute("CREATE VIRTUAL TABLE notes_fts USING fts5(body, content='notes', content_rowid='rowid')")
    fill(db, 1500)
    drop(db, "m", 10)
    r = db_maint.run(db.path)
    assert r["action"] == "skipped" and r["tables"] == ["notes"] and db.one("PRAGMA auto_vacuum")["auto_vacuum"] == 0
    assert db_maint.rowid_unsafe(db.conn) == ["notes"]


def test_backup_carries_incremental(tmp_path, small, monkeypatch):
    """按页 backup 的副本（每日备份）带着 INCREMENTAL。"""
    monkeypatch.setattr(db_maint, "CONVERT_MIN_RATIO", 0.1)
    db = DB(tmp_path / "pam.db")
    fill(db, 1500)
    drop(db, "m", 10)
    assert db_maint.run(db.path)["action"] == "vacuum"
    standby = DB(tmp_path / "standby.db")
    assert standby.one("PRAGMA auto_vacuum")["auto_vacuum"] == 0
    with db._lock, standby._lock:
        db.conn.backup(standby.conn)
        assert standby.conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 2
    standby.reopen_readers()  # 换库后和实际导入一样重开读连接，不能沿用备份前缓存的页头。
    assert standby.one("PRAGMA auto_vacuum")["auto_vacuum"] == 2
    assert standby.one("SELECT COUNT(*) AS n FROM messages")["n"] == db.one("SELECT COUNT(*) AS n FROM messages")["n"]


def test_main_connection_keeps_writing_during_vacuum(tmp_path, small):
    db = DB(tmp_path / "pam.db")
    fill(db, 3000)
    drop(db, "m", 10)
    stop, errors, worst = threading.Event(), [], [0.0]

    def writer():
        i = 0
        while not stop.is_set():
            t = time.monotonic()
            try:
                db.kv_set("probe", str(i))
            except sqlite3.Error as e:  # pragma: no cover
                errors.append(e)
            worst[0] = max(worst[0], time.monotonic() - t)
            i += 1
            time.sleep(0.005)

    th = threading.Thread(target=writer)
    th.start()
    try:
        assert db_maint.run(db.path)["action"] == "vacuum"
    finally:
        stop.set()
        th.join()
    assert not errors and worst[0] < 5 and db.kv_get("probe") is not None


def freeze_clock(monkeypatch, hour: int):
    """db_maint 里的「现在几点」固定成 2026-11-11 hour:30：窗口判断不依赖跑测试的真实时刻。"""
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 11, hour, 30)

    monkeypatch.setattr(db_maint, "datetime", Frozen)


async def run_loop(tmp_path, monkeypatch, ws):
    import asyncio

    calls: list = []
    tasks = []
    monkeypatch.setattr(db_maint, "FIRST_DELAY_S", 0.01)
    monkeypatch.setattr(db_maint, "run", lambda *a, **k: calls.append(a) or {"action": "none"})
    monkeypatch.setattr(db_maint.retention, "tick", lambda *a, **k: None)

    class App:
        db = DB(tmp_path / "pam.db")
        tasks = type("T", (), {"tz": None})()

    from pam.jobs.bg import Bg

    class JM:  # 只要拍式登记和线程入口（线程在测试里就地跑）
        bg = Bg(None)  # type: ignore[arg-type]

        def loop(self, *a, **k):
            task = self.bg.loop(*a, **k)
            tasks.append(task)
            return task

        async def thread(self, fn, *a, kind, **k):
            return fn(*a)

    App.ws = ws
    App.job_manager = JM()
    stop = asyncio.Event()
    task = db_maint.start(App(), stop)
    for _ in range(100):
        if calls:
            break
        await asyncio.sleep(0.01)
    assert calls
    stop.set()
    await asyncio.wait_for(asyncio.gather(*tasks), 1)
    App.db.close()


async def test_loop_stops_and_skips_gc_by_day(tmp_path, small, monkeypatch):
    """白天（时钟固定在 12:30，窗口外）：不整理工作区版本库，只做库维护。"""
    freeze_clock(monkeypatch, 12)
    gcs: list = []
    await run_loop(tmp_path, monkeypatch, type("W", (), {"gc": lambda self: gcs.append(1)})())
    assert gcs == []


async def test_stream_commit_while_background_checkpoint_waits(tmp_path, monkeypatch):
    db = DB(tmp_path / "pam.db")
    db.conn.execute("PRAGMA wal_autocheckpoint=1")
    stop = asyncio.Event()
    entered, release = threading.Event(), threading.Event()
    real_checkpoint = db_maint.retention.checkpoint

    async def thread(fn, *args, kind):
        return await asyncio.to_thread(fn, *args)

    def delayed_checkpoint(path, idle):
        assert not idle and threading.get_ident() != loop_thread
        entered.set()
        assert release.wait(3)
        return real_checkpoint(path, idle)

    loop_thread = threading.get_ident()
    app = SimpleNamespace(db=db, job_manager=SimpleNamespace(thread=thread))
    db.delegate_checkpoints()
    try:
        await db_maint.checkpoint(app)
        db.kv_set("first", "saved")
        assert db.conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
        monkeypatch.setattr(db_maint.retention, "checkpoint", delayed_checkpoint)
        task = asyncio.create_task(db_maint.checkpoint(app))
        assert await asyncio.to_thread(entered.wait, 2)
        try:
            db.kv_set("second", "saved")
            assert db.kv_get("second") == "saved" and not task.done()
            assert db.conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
        finally:
            release.set()
            await task
        stop.set()
        db.kv_set("third", "saved")
        assert db.conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
    finally:
        db.close()
    reopened = DB(tmp_path / "pam.db")
    try:
        assert all(reopened.kv_get(k) == "saved" for k in ("first", "second", "third"))
    finally:
        reopened.close()


async def test_checkpoint_failure_does_not_change_writer_ownership(tmp_path, monkeypatch):
    db = DB(tmp_path / "pam.db")
    assert db.conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] > 0  # 裸 DB 沿用 SQLite 默认

    async def thread(fn, *args, kind):
        return await asyncio.to_thread(fn, *args)

    def fail(path, idle):
        raise sqlite3.OperationalError("unavailable")

    app = SimpleNamespace(db=db, job_manager=SimpleNamespace(thread=thread))
    db.delegate_checkpoints()
    try:
        await db_maint.checkpoint(app)
        with monkeypatch.context() as m:
            m.setattr(db_maint.retention, "checkpoint", fail)
            with pytest.raises(sqlite3.OperationalError, match="unavailable"):
                await db_maint.checkpoint(app)
        db.kv_set("probe", "saved-after-checkpoint-failure")
        assert db.conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
        await db_maint.checkpoint(app)
    finally:
        db.close()
    reopened = DB(tmp_path / "pam.db")
    try:
        assert reopened.kv_get("probe") == "saved-after-checkpoint-failure"
        assert reopened.conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] > 0
    finally:
        reopened.close()


async def test_loop_in_night_window_asks_workspace_gc(tmp_path, small, monkeypatch):
    """深夜窗口里（固定在 4:30）：循环会请工作区整理；整理抛错也不拖死循环，库维护照常跑。"""
    freeze_clock(monkeypatch, 4)
    gcs: list = []
    await run_loop(tmp_path, monkeypatch, type("W", (), {"gc": lambda self: gcs.append(1)})())
    assert gcs == [1]

    def boom(self):
        raise RuntimeError("git busy")
    await run_loop(tmp_path, monkeypatch, type("W", (), {"gc": boom})())  # run_loop 内部断言库维护被调到


async def test_long_maintenance_does_not_return_checkpoints_to_writer(tmp_path, monkeypatch):
    db = DB(tmp_path / "pam.db")
    clock, loops = [100.0], {}

    async def thread(fn, *args, kind):
        return fn(*args)

    def loop(name, tick, **kwargs):
        loops[name] = tick

    def long_tick(*args):
        clock[0] += 11

    app = SimpleNamespace(db=db, job_manager=SimpleNamespace(thread=thread, loop=loop), tasks=SimpleNamespace(tz=None))
    try:
        with monkeypatch.context() as m:
            m.setattr(time, "monotonic", lambda: clock[0])
            m.setattr(db_maint, "ws_gc", lambda app: False)
            m.setattr(db_maint.retention, "tick", long_tick)
            m.setattr(db_maint, "run", lambda *args: {"action": "none"})
            db_maint.start(app, asyncio.Event())
            maint = loops["db_maint_loop"].__self__
            await maint.beat()
            db.kv_set("probe", "after-maintenance")
            assert db.conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
    finally:
        db.close()


async def test_checkpoint_loop_runs_during_long_maintenance_and_reports_failure(app, monkeypatch):
    stop = asyncio.Event()
    entered, release = threading.Event(), threading.Event()
    checked = asyncio.Event()
    event_loop = asyncio.get_running_loop()
    checks = []

    def long_tick(*args):
        entered.set()
        assert release.wait(5)

    def check(path, idle):
        checks.append(1)
        if entered.is_set():
            event_loop.call_soon_threadsafe(checked.set)
            raise sqlite3.OperationalError("checkpoint-probe-failed")
        return [0, 0, 0]

    monkeypatch.setattr(db_maint, "FIRST_DELAY_S", 0)
    monkeypatch.setattr(db_maint, "CHECKPOINT_INTERVAL_S", 0.01)
    monkeypatch.setattr(db_maint, "ws_gc", lambda app: False)
    monkeypatch.setattr(db_maint.retention, "tick", long_tick)
    monkeypatch.setattr(db_maint.retention, "checkpoint", check)
    monkeypatch.setattr(db_maint, "run", lambda *args: {"action": "none"})
    task = db_maint.start(app, stop)
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        await asyncio.wait_for(checked.wait(), 2)
        # failure 由独立 loop 的登记保存，不伪装成成功拍，也不退回主写连接。
        for _ in range(100):
            if any(f["name"] == "db_checkpoint_loop" for f in app.job_manager.bg.failures):
                break
            await asyncio.sleep(0.01)
        assert any(f["name"] == "db_checkpoint_loop" and "checkpoint-probe-failed" in f["error"]
                   for f in app.job_manager.bg.failures)
        app.db.kv_set("checkpoint-probe", "still-writes")
        assert app.db.conn.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
        assert not release.is_set() and not task.done()
    finally:
        stop.set()
        release.set()
        await asyncio.wait_for(task, 3)
        assert await app.job_manager.stop_all(3) == []
    assert not app.job_manager.bg.names("loop")
