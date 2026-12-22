# 回合中途磁盘满 / 库变只读（T-280，G-C7-08）：回合结束照样推到在线的端、说明原因，端上不再一直挂着「回复中」。
import sqlite3
from contextlib import contextmanager

from pam.store.db import storage_failure
from pam.store.events import DELTA_TURN_DONE


def _break_writes(app, monkeypatch, msg="database or disk is full"):
    @contextmanager
    def broken():
        raise sqlite3.OperationalError(msg)
        yield  # pragma: no cover

    monkeypatch.setattr(app.db, "write", broken)


def _turn_done(q, sid):
    out = []
    while not q.empty():
        ev = q.get_nowait()
        if ev["event"] == DELTA_TURN_DONE and ev["payload"].get("session_id") == sid:
            out.append(ev)
    return out


def test_storage_failure_kinds():
    import errno

    assert storage_failure(sqlite3.OperationalError("database or disk is full")) == "full"
    assert storage_failure(sqlite3.OperationalError("attempt to write a readonly database")) == "readonly"
    assert storage_failure(sqlite3.OperationalError("disk I/O error")) == "failed"
    assert storage_failure(OSError(errno.ENOSPC, "No space left on device")) == "full"
    assert storage_failure(sqlite3.OperationalError("no such column: x")) is None  # 代码错误照常抛
    assert storage_failure(sqlite3.IntegrityError("UNIQUE constraint failed")) is None
    assert storage_failure(ValueError("x")) is None


def test_event_still_reaches_live_clients_when_db_full(app, monkeypatch):
    q = app.bus.subscribe()
    _break_writes(app, monkeypatch)
    ev = app.bus.emit(DELTA_TURN_DONE, {"session_id": "s1", "status": "error"})
    assert ev["seq"] is None
    got = q.get_nowait()
    assert got["event"] == DELTA_TURN_DONE and got["payload"]["status"] == "error"


async def test_turn_done_pushed_with_reason_when_disk_fills_mid_turn(app, fake_llm, monkeypatch):
    sid = app.session_store.main_session_id()
    q = app.bus.subscribe()

    async def fill_disk(_messages):
        _break_writes(app, monkeypatch)

    fake_llm.hook = fill_disk
    res = await app.agent.run_turn("帮我写点东西", session_id=sid)
    assert res["status"] == "error"
    done = _turn_done(q, sid)
    assert len(done) == 1, done
    p = done[0]["payload"]
    assert p["status"] == "error" and p["error_kind"] == "storage"
    assert "磁盘满" in p["error_message"]
    assert not app.agent.busy(sid)


async def test_turn_done_pushed_when_db_turns_readonly(app, fake_llm):
    sid = app.session_store.main_session_id()
    q = app.bus.subscribe()
    real = app.db.conn

    async def go_readonly(_messages):
        ro = sqlite3.connect(f"file:{app.cfg.db_path}?mode=ro", uri=True, isolation_level=None, check_same_thread=False)
        ro.row_factory = sqlite3.Row
        app.db.conn = ro

    fake_llm.hook = go_readonly
    try:
        await app.agent.run_turn("只读时说话", session_id=sid)
    finally:
        app.db.conn.close()
        app.db.conn = real
    done = _turn_done(q, sid)
    assert [d["payload"]["error_kind"] for d in done] == ["storage"]
    assert "只读" in done[0]["payload"]["error_message"]
    # 恢复后照常能开下一轮（没有留下开着的事务）
    fake_llm.hook = None
    res = await app.agent.run_turn("恢复了", session_id=sid)
    assert res["status"] == "done"


def test_commit_failure_does_not_leave_transaction_open(app):
    real = app.db.conn

    class FailingCommit:
        def __init__(self, c):
            self.c, self.fail = c, True

        def execute(self, sql, *a):
            if sql == "COMMIT" and self.fail:
                self.fail = False
                raise sqlite3.OperationalError("database or disk is full")
            return self.c.execute(sql, *a)

        def __getattr__(self, k):
            return getattr(self.c, k)

    app.db.conn = FailingCommit(real)
    try:
        try:
            app.db.kv_set("t280", "x")
        except sqlite3.OperationalError:
            pass
        assert not real.in_transaction
        app.db.kv_set("t280", "y")  # 下一次照常写得进去
        assert app.db.kv_get("t280") == "y"
    finally:
        app.db.conn = real
