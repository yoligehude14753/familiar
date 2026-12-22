"""读连接池（X21）：读不等写事务提交；自己写事务里的读读得到没提交的写；:memory: 不开池；读连接不能写；换库后读得到新库。"""
from __future__ import annotations

import sqlite3
import threading

import pytest

from pam.store.db import DB


@pytest.fixture
def db(tmp_path):
    d = DB(tmp_path / "pam.db")
    d.kv_set("k", "old")
    yield d
    d.close()


def _in_thread(fn):
    out: dict = {}
    t = threading.Thread(target=lambda: out.update(r=fn()), daemon=True)
    t.start()
    return t, out


def test_other_thread_read_does_not_wait_for_open_write(db):
    inside, release = threading.Event(), threading.Event()

    def writer():
        with db.write() as c:
            c.execute("UPDATE kv SET value='new' WHERE key='k'")
            inside.set()
            release.wait(10)

    w = threading.Thread(target=writer, daemon=True)
    w.start()
    assert inside.wait(10)
    t, out = _in_thread(lambda: db.kv_get("k"))
    t.join(5)
    assert not t.is_alive() and out["r"] == "old"  # 不等提交，读到上一次提交的快照
    release.set()
    w.join(10)
    t, out = _in_thread(lambda: db.kv_get("k"))
    t.join(5)
    assert out["r"] == "new"  # 提交之后的下一次读读到新值
    assert db.kv_get("k") == "new"


def test_read_inside_own_write_sees_uncommitted(db):
    with db.write() as c:
        c.execute("UPDATE kv SET value='mid' WHERE key='k'")
        assert db.kv_get("k") == "mid"
        assert db.in_write()
        with db.write() as c2:  # 嵌套写并进外层事务
            c2.execute("UPDATE kv SET value='inner' WHERE key='k'")
            assert db.one("SELECT value FROM kv WHERE key='k'")["value"] == "inner"
    assert not db.in_write() and db.kv_get("k") == "inner"


def test_rollback_clears_owner_and_hides_write(db):
    with pytest.raises(RuntimeError):
        with db.write() as c:
            c.execute("UPDATE kv SET value='x' WHERE key='k'")
            raise RuntimeError
    assert not db.in_write() and db.kv_get("k") == "old"


def test_memory_db_has_no_pool(tmp_path):
    # DB(":memory:") 会先 mkdir 父目录，这里直接验证 _open_readers 对 :memory: 路径的判断
    d = DB(tmp_path / "m.db")
    d._close_readers()
    d.path = type(d.path)(":memory:")
    d._open_readers()
    assert d._readers is None
    d.kv_set("a", "1")
    assert d.kv_get("a") == "1"
    d.path = tmp_path / "m.db"
    d.close()


def test_reader_connection_rejects_writes(db):
    pool, c = db._borrow()
    try:
        with pytest.raises(sqlite3.OperationalError):
            c.execute("UPDATE kv SET value='z' WHERE key='k'")
    finally:
        pool.put(c)
    with pytest.raises(sqlite3.OperationalError):
        db.all("UPDATE kv SET value='z' WHERE key='k'")


def test_snapshot_reads_one_consistent_view(db):
    with db.snapshot():
        before = db.kv_get("k")
        t, _ = _in_thread(lambda: db.kv_set("k", "changed"))
        t.join(5)
        assert not t.is_alive()  # 快照不挡写
        assert db.kv_get("k") == before  # 块内仍是开始时的数据
    assert db.kv_get("k") == "changed"


def test_reopen_readers_after_file_swap_sees_new_data(db, tmp_path):
    other = tmp_path / "other.db"
    src = DB(other)
    src.kv_set("k", "from-import")
    src.close()
    with db.exclusive() as c:
        c.execute("ATTACH DATABASE ? AS imp", (str(other),))
        with db.write():
            c.execute("DELETE FROM main.kv")
            c.execute("INSERT INTO main.kv SELECT * FROM imp.kv")
        c.execute("DETACH DATABASE imp")
    db.reopen_readers()
    t, out = _in_thread(lambda: db.kv_get("k"))
    t.join(5)
    assert out["r"] == "from-import"


def test_close_waits_for_borrowed_reader_and_falls_back(db):
    pool, c = db._borrow()
    t, _ = _in_thread(db._close_readers)
    pool.put(c)
    t.join(5)
    assert not t.is_alive() and db._readers is None
    assert db.kv_get("k") == "old"  # 池收回后读走写连接
