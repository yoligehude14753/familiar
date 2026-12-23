"""等库锁的度量（db.py DB.lock_stats）：只加计数；其它线程 / 事件循环线程分开记，不到 1 ms 的不记。读走只读连接不等库锁（X21），等库锁的只有写。"""
import threading
import time

from pam.store.db import DB, _LockStats


def _hold_in_thread(db, secs):
    """另起线程持写事务 secs 秒；返回时事务已开始。"""
    started = threading.Event()

    def run():
        with db.write():
            started.set()
            time.sleep(secs)

    th = threading.Thread(target=run, name="holder")
    th.start()
    assert started.wait(2)
    return th


def test_wait_from_other_thread_is_counted(tmp_path):
    db = DB(tmp_path / "t.db")
    assert db.lock_stats()["db_lock_wait_count"] == 0
    th = _hold_in_thread(db, 0.15)
    db.kv_set("k", "v")  # 这个线程（没有事件循环）在等锁
    th.join(2)
    s = db.lock_stats()
    assert s["db_lock_wait_count_other"] == 1 and s["db_lock_wait_count_loop"] == 0 and s["db_lock_wait_count"] == 1
    assert s["db_lock_wait_max_ms"] >= 80
    assert s["db_write_hold_max_ms"] >= 140


async def test_wait_from_event_loop_thread_is_counted_separately(tmp_path):
    db = DB(tmp_path / "t.db")
    th = _hold_in_thread(db, 0.15)
    db.kv_set("k", "v")  # 事件循环线程在这里等锁
    th.join(2)
    s = db.lock_stats()
    assert s["db_lock_wait_count_loop"] == 1 and s["db_lock_wait_count_other"] == 0
    assert s["db_lock_wait_max_ms"] >= 80


def test_short_waits_are_not_recorded(tmp_path):
    db = DB(tmp_path / "t.db")
    for _ in range(50):  # 没有竞争：一次都不计
        db.one("SELECT 1 AS x")
        db.kv_set("k", "v")
    s = db.lock_stats()
    assert s["db_lock_wait_count"] == 0 and s["db_lock_wait_max_ms"] == 0
    st = _LockStats()
    st.waited(0.0005)  # 不到 1 ms
    assert st.as_dict()["db_lock_wait_max_ms"] == 0
    st.waited(0.01)  # 1 ms 以上要记最大值，但不到 50 ms 不算一次
    d = st.as_dict()
    assert d["db_lock_wait_max_ms"] == 10 and d["db_lock_wait_count"] == 0


def test_nested_write_and_reentrant_lock_do_not_count(tmp_path):
    db = DB(tmp_path / "t.db")
    with db.write():
        with db.write():  # 同线程套着：并进外层事务，不算等锁
            db.kv_set("x", "1")
            db.one("SELECT 1 AS x")
    assert db.lock_stats()["db_lock_wait_count"] == 0 and db.kv_get("x") == "1"


def test_read_does_not_wait_for_the_write_lock(tmp_path):
    db = DB(tmp_path / "t.db")
    th = _hold_in_thread(db, 0.15)
    t0 = time.perf_counter()
    assert db.one("SELECT 1 AS x") == {"x": 1}  # 读池：不等写事务
    assert time.perf_counter() - t0 < 0.1
    th.join(2)
    assert db.lock_stats()["db_lock_wait_count"] == 0


# ---------- 事件循环线程里同步查库：报警（不抛错、限频）----------
def _loop_warnings(caplog):
    return [r.getMessage() for r in caplog.records if "事件循环线程里同步查库" in r.getMessage()]


def _slow_db(tmp_path):
    db = DB(tmp_path / "loop.db")
    db.loop_warn_ms = 0  # 测试里任何一次都算慢
    return db


def _in_loop_read(db, sql="SELECT 1 AS x"):
    import asyncio

    async def main():
        return db.one(sql)  # 同步调用，在事件循环线程里

    return asyncio.run(main())


def test_one_in_event_loop_thread_warns_with_caller_and_does_not_raise(tmp_path, caplog):
    import logging

    db = _slow_db(tmp_path)
    with caplog.at_level(logging.WARNING, logger="pam.db"):
        assert _in_loop_read(db) == {"x": 1}  # 照常返回结果
    msgs = _loop_warnings(caplog)
    assert len(msgs) == 1 and "SELECT 1" in msgs[0] and "test_db_lock_stats.py" in msgs[0] and "asyncio/" not in msgs[0] and "pam/store/db.py" not in msgs[0]
    assert db.loop_reads == 1 and db.loop_slow_reads == 1


async def test_slow_read_diagnostics_never_look_up_source(tmp_path, monkeypatch, caplog):
    import linecache
    import sys

    db = _slow_db(tmp_path)
    lookups = []

    def read_setting():
        line = sys._getframe().f_lineno + 1
        return db.kv_get("absent"), line

    with monkeypatch.context() as patch:
        patch.setattr(linecache, "checkcache", lambda *args: lookups.append("checkcache"))
        patch.setattr(linecache, "getline", lambda *args: lookups.append("getline") or "")
        for _ in range(2):
            value, line = read_setting()
            assert value is None

    assert lookups == []
    warnings = _loop_warnings(caplog)
    assert len(warnings) == 1 and db.loop_slow_reads == 2
    assert warnings[0].rstrip().endswith(f"test_db_lock_stats.py:{line} read_setting")


def test_read_outside_event_loop_does_not_warn(tmp_path, caplog):
    import logging

    db = _slow_db(tmp_path)
    with caplog.at_level(logging.WARNING, logger="pam.db"):
        assert db.one("SELECT 1 AS x") == {"x": 1} and db.all("SELECT 1 AS x") == [{"x": 1}]
    assert _loop_warnings(caplog) == [] and db.loop_reads == 0


def test_loop_read_warning_is_rate_limited_per_call_site(tmp_path, caplog):
    import asyncio
    import logging

    db = _slow_db(tmp_path)

    async def main():
        for _ in range(5):
            db.all("SELECT 1 AS x")  # 同一个调用点
        db.one("SELECT 2 AS x")  # 另一个调用点：照报

    with caplog.at_level(logging.WARNING, logger="pam.db"):
        asyncio.run(main())
    assert len(_loop_warnings(caplog)) == 2 and db.loop_slow_reads == 6


def test_fast_loop_read_is_counted_but_quiet(tmp_path, caplog):
    import logging

    db = DB(tmp_path / "fast.db")  # 默认阈值 50 ms：点查不吵
    with caplog.at_level(logging.WARNING, logger="pam.db"):
        _in_loop_read(db)
    assert _loop_warnings(caplog) == [] and db.loop_reads == 1 and db.loop_slow_reads == 0


def test_loop_read_warning_has_an_hourly_cap(tmp_path, caplog):
    import asyncio
    import logging

    from pam.store import db as dbmod

    db = _slow_db(tmp_path)

    async def main():
        for _ in range(dbmod.LOOP_READ_WARN_MAX_PER_HOUR + 10):
            db.one("SELECT 1 AS x")
            db._loop_sites.clear()  # 冒充每次都是新的调用点：只剩全库每小时的上限在限

    with caplog.at_level(logging.WARNING, logger="pam.db"):
        asyncio.run(main())
    assert len(_loop_warnings(caplog)) == dbmod.LOOP_READ_WARN_MAX_PER_HOUR


def test_lock_stats_includes_loop_read_counters(tmp_path):
    """lock_stats() 包含 db_loop_reads / db_loop_slow_reads，
    与 loop_reads / loop_slow_reads 实例属性一致；写路径不影响这两个计数。"""
    import asyncio

    db = _slow_db(tmp_path)

    async def do_reads():
        db.all("SELECT 1 AS x")   # 慢读（loop_warn_ms=0）
        db.one("SELECT 2 AS x")   # 慢读

    asyncio.run(do_reads())

    s = db.lock_stats()
    assert "db_loop_reads" in s and "db_loop_slow_reads" in s
    assert s["db_loop_reads"] == db.loop_reads == 2
    assert s["db_loop_slow_reads"] == db.loop_slow_reads == 2

    # 写不计入这两个计数
    db.kv_set("a", "b")
    s2 = db.lock_stats()
    assert s2["db_loop_reads"] == 2 and s2["db_loop_slow_reads"] == 2


def test_lock_stats_loop_reads_zero_on_fresh_db(tmp_path):
    """新建的 DB，loop_reads 和 lock_stats 里的计数都是 0。"""
    db = DB(tmp_path / "fresh.db")
    s = db.lock_stats()
    assert s["db_loop_reads"] == 0 and s["db_loop_slow_reads"] == 0
