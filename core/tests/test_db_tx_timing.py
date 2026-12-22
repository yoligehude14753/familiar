"""写事务分段计时（db.py DB.write / DB.lock_stats）：慢事务按发起模块分类计数、各段有值；慢事务日志不带 SQL 和参数；读池借连接等待计入统计。"""
import logging
import threading
import time

from pam.store.db import DB, TX_SEGMENTS

SECRET_VALUE = "secret-payload-不该出现在日志里"


def _slow_write(db, secs):
    with db.write() as conn:
        conn.execute("INSERT OR REPLACE INTO kv(key, value) VALUES (?, ?)", ("slow.key", SECRET_VALUE))
        time.sleep(secs)


COMMIT_DELAY_S = 0.03


class _SlowCommitConnection:
    """包住写连接：COMMIT 前多等一会儿，让 COMMIT 段耗时远大于一位小数的取整精度，不靠机器快慢。"""

    def __init__(self, real, delay_s):
        self._real = real
        self._delay_s = delay_s

    def execute(self, sql, *args):
        if sql == "COMMIT":
            time.sleep(self._delay_s)
        return self._real.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self._real, name)


def test_slow_tx_counted_by_category_with_segments(tmp_path, monkeypatch):
    db = DB(tmp_path / "t.db")
    db.slow_tx_ms = 50
    db.kv_set("fast", "1")
    monkeypatch.setattr(db, "conn", _SlowCommitConnection(db.conn, COMMIT_DELAY_S))
    _slow_write(db, 0.08)
    stats = db.lock_stats()
    site = stats["db_tx_by_site"][__name__]
    assert stats["db_tx_slow_count"] == 1 and site["slow"] == 1 and site["count"] >= 2
    assert site["max_body_ms"] >= 70 and site["max_total_ms"] >= site["max_body_ms"]
    assert all(site[f"max_{name}_ms"] >= 0 for name in TX_SEGMENTS)  # BEGIN 这类段常不到 0.05 ms，取一位小数后是 0.0
    assert site["max_commit_ms"] >= COMMIT_DELAY_S * 1000 - 5  # 注入的慢 COMMIT 必须记进 commit 段，且计入总时长
    assert site["max_total_ms"] >= site["max_body_ms"] + site["max_commit_ms"] - 1


def test_slow_tx_log_has_segments_but_no_sql_or_args(tmp_path, caplog):
    db = DB(tmp_path / "t.db")
    db.slow_tx_ms = 50
    with caplog.at_level(logging.WARNING, logger="pam.db"):
        _slow_write(db, 0.08)
    lines = [record.getMessage() for record in caplog.records if "慢写事务" in record.getMessage()]
    assert len(lines) == 1
    assert __name__ in lines[0] and "业务" in lines[0] and "COMMIT" in lines[0]
    assert SECRET_VALUE not in lines[0] and "INSERT" not in lines[0] and "slow.key" not in lines[0]


def test_lock_stats_has_tx_and_reader_fields(tmp_path):
    db = DB(tmp_path / "t.db")
    db.kv_set("k", "v")
    readers = [db._readers.get() for _ in range(db._readers_n)]

    def give_back_later():
        time.sleep(0.08)
        for reader in readers:
            db._readers.put(reader)

    returner = threading.Thread(target=give_back_later)
    returner.start()
    db.one("SELECT 1 AS x")  # 读池被借空：要等上面的线程还回来
    returner.join(2)
    stats = db.lock_stats()
    for field in ("db_tx_count", "db_tx_slow_count", "db_tx_by_site", "db_reader_wait_count", "db_reader_wait_max_ms"):
        assert field in stats
    assert stats["db_tx_count"] >= 1 and stats["db_reader_wait_count"] == 1 and stats["db_reader_wait_max_ms"] >= 50
