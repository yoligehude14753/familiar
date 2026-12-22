# 全文索引段数护栏（plan/tasks/FTS段数根治.md）：repeated 清盘把 FTS5 层数推到 64 层顶 → 段数每写一条涨 2 → 撞 2000 → 写聊天返回 SQLITE_FULL。
# 跑：uv run pytest tests/test_fts_segment_guard.py
from __future__ import annotations

import sqlite3

import pytest

from pam.store import db as dbmod
from pam.store.db import DB, FtsSegmentFull, now, storage_failure


def add(db: DB, mid: str, text: str = "秋雨夜读 灯下 记事") -> None:
    with db.write() as c:
        c.execute("INSERT OR IGNORE INTO sessions(session_id,kind,created_at,updated_at) VALUES('s','main',0,0)")
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES(?,?,?,?,?)", (mid, "s", "user", f"{text} {mid}", now()))


def prefill(db: DB, n: int = 1500) -> None:
    """有一定体量的索引（几千个词项）：层数的增长依赖段里有足够多的页，空库不复现。"""
    import random

    rnd = random.Random(1)
    words = ["".join(rnd.choice("abcdefghij") for _ in range(rnd.randint(3, 9))) for _ in range(3000)]
    with db.write() as c:
        c.execute("INSERT OR IGNORE INTO sessions(session_id,kind,created_at,updated_at) VALUES('s','main',0,0)")
        c.executemany("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES(?,?,?,?,?)",
                      [(f"p{i}", "s", "user", " ".join(rnd.choice(words) for _ in range(rnd.randint(10, 80))), now()) for i in range(n)])


def shape(db: DB) -> tuple[int, int]:
    with db.exclusive():
        return db._fts_shape("messages_fts")


@pytest.fixture
def db(tmp_path):
    d = DB(tmp_path / "pam.db")
    yield d
    d.close()


def test_shape_matches_distinct_segids(db):
    for i in range(30):
        add(db, f"a{i}")
    segs, _top = shape(db)
    with db.exclusive() as c:
        real = c.execute("SELECT count(DISTINCT segid) FROM messages_fts_idx").fetchone()[0]
    assert segs == real >= 1


def test_repeated_full_merge_raises_top_level_without_guard(db):
    """机理证据：每次合成一个段，最高层 +2（线上 30 次清盘后顶到 64 层）。"""
    prefill(db)
    tops = []
    for r in range(4):
        add(db, f"x{r + 1}")
        with db.exclusive() as c:
            while True:
                before = c.total_changes
                c.execute("INSERT INTO messages_fts(messages_fts,rank) VALUES('merge',-32)")
                if c.total_changes - before < 2:
                    break
        tops.append(shape(db)[1])
    assert tops == sorted(tops) and tops[-1] - tops[0] >= 4


def test_guard_rebuilds_when_levels_near_ceiling(db):
    """层数到 FTS_LEVEL_REBUILD 以上：后台检查用 rebuild 把层数重置（去掉这条护栏，层数一直涨到 64）。"""
    prefill(db)
    i = 0
    while shape(db)[1] < dbmod.FTS_LEVEL_REBUILD + 2:
        add(db, f"l{i}")
        i += 1
        with db.exclusive() as c:
            while True:
                before = c.total_changes
                c.execute("INSERT INTO messages_fts(messages_fts,rank) VALUES('merge',-32)")
                if c.total_changes - before < 2:
                    break
    db._fts_check = True
    db.set_thread_starter(lambda fn: _run_inline(fn))
    db.fts_settle(30)
    assert shape(db)[1] < 10
    assert db.one("SELECT count(*) n FROM messages_fts WHERE messages_fts MATCH ?", ("秋雨夜",))["n"] >= 1


def _run_inline(fn):
    import threading

    t = threading.Thread(target=fn, daemon=True)
    t.start()
    return t


def test_prewrite_emergency_hands_rebuild_to_background(db, monkeypatch):
    """写前检查发现段数到了紧急线：前台只标记、唤起后台，不在持锁的写路径上 rebuild；后台线程用独立连接重建，段数回到个位、搜索不丢。
    紧急线（和后台的异常线）调低到 100 来模拟「撞墙前」。"""
    import threading

    with db.exclusive() as c:
        c.execute("INSERT INTO messages_fts(messages_fts,rank) VALUES('automerge',0)")
        c.execute("INSERT INTO messages_fts(messages_fts,rank) VALUES('crisismerge',2000)")
    db._fts_checked = 1e18
    for i in range(150):
        add(db, f"e{i}")
    assert shape(db)[0] >= 140
    monkeypatch.setattr(dbmod, "FTS_SEG_EMERGENCY", 100)
    monkeypatch.setattr(dbmod, "FTS_SEG_OPTIMIZE", 100)
    rebuild_threads: list[str] = []
    real_rebuild = db._fts_rebuild_locked
    monkeypatch.setattr(db, "_fts_rebuild_locked", lambda name: (rebuild_threads.append(threading.current_thread().name), real_rebuild(name)))
    queued_runs: list = []
    db.set_thread_starter(queued_runs.append)
    db._fts_checked = 0.0
    add(db, "afterceiling")
    assert db.one("SELECT 1 FROM messages WHERE message_id='afterceiling'")
    assert rebuild_threads == [] and shape(db)[0] >= 140, "前台写路径不该当场重建"
    assert queued_runs, "前台应唤起后台线程"
    background = threading.Thread(target=queued_runs[-1], name="db.fts_scrub", daemon=True)
    background.start()
    background.join(30)
    assert rebuild_threads == ["db.fts_scrub"]
    assert shape(db)[0] < 20
    assert db.one("SELECT count(*) n FROM messages_fts WHERE messages_fts MATCH ?", ("afterceiling",))["n"] == 1
    assert db.one("SELECT count(*) n FROM messages_fts WHERE messages_fts MATCH ?", ("e77",))["n"] >= 1


def _fragment(db: DB, n: int) -> None:
    with db.exclusive() as c:
        c.execute("INSERT INTO messages_fts(messages_fts,rank) VALUES('automerge',0)")
        c.execute("INSERT INTO messages_fts(messages_fts,rank) VALUES('crisismerge',2000)")
    db._fts_checked = 1e18  # 造数据期间不让写前检查插手
    for i in range(n):
        add(db, f"f{i}")


def test_full_blamed_on_index_when_segments_at_limit(db, monkeypatch):
    """写库返回 SQLITE_FULL 且段数已到上限：错误要说成「索引满了、不是磁盘满」（FtsSegmentFull / index_full）。
    FTS5 的真实 2000 段上限只在 64 层顶的卡死状态下会撞（本机要写 1.5 万条才复现，见报告），这里把上限调到 150、用 max_page_count 触发同一个 SQLITE_FULL。"""
    _fragment(db, 160)
    monkeypatch.setattr(dbmod, "FTS_SEG_LIMIT", 150)
    with db.exclusive() as c:
        c.execute(f"PRAGMA max_page_count={c.execute('PRAGMA page_count').fetchone()[0]}")
    with pytest.raises(sqlite3.OperationalError) as ei:
        add(db, "blocked", "x" * 20000)
    assert isinstance(ei.value, FtsSegmentFull) and storage_failure(ei.value) == "index_full"
    assert "不是磁盘满" in str(ei.value) and "full" in str(ei.value).lower()


def test_real_disk_full_is_not_blamed_on_index(db):
    """段数正常时的 SQLITE_FULL 仍是磁盘满：不能乱说成索引问题。"""
    add(db, "ok0")
    with db.exclusive() as c:
        c.execute(f"PRAGMA max_page_count={c.execute('PRAGMA page_count').fetchone()[0]}")
    with pytest.raises(sqlite3.OperationalError) as ei:
        add(db, "blocked", "y" * 20000)
    assert not isinstance(ei.value, FtsSegmentFull) and storage_failure(ei.value) == "full"


def test_storage_failure_wording():
    assert storage_failure(sqlite3.OperationalError("database or disk is full")) == "full"
    assert storage_failure(FtsSegmentFull("database or disk is full")) == "index_full"


def test_continuous_writes_with_periodic_scrub_debt_stay_bounded(tmp_path):
    """0.4.0.4 线上复现（plan/tasks/0.4.0.4-fts-repro/fts_repro2.py）：一边持续写聊天、一边隔一阵记一笔清盘欠账。
    旧实现的清盘是「合到完」的循环，写入不断就停不下来，层数 10 秒涨到 51、20 秒顶到 64，后台线程占着不放、护栏轮不到。
    现在清盘只做 rebuild：层数 / 段数始终有界，写不失败，单次写的最长等待有界，欠账清完。"""
    import threading
    import time

    d = DB(tmp_path / "pam.db")
    d.set_thread_starter(lambda fn: (lambda t: (t.start(), t)[1])(threading.Thread(target=fn, name="db.fts_scrub", daemon=True)))
    try:
        prefill(d, 3000)
        with d.exclusive():
            d._fts_rebuild_locked("messages_fts")
        stop = threading.Event()
        errors: list[BaseException] = []
        worst = [0.0]

        def writer() -> None:
            i = 0
            while not stop.is_set():
                t0 = time.perf_counter()
                try:
                    add(d, f"w{i}")
                except BaseException as e:  # noqa: BLE001
                    errors.append(e)
                worst[0] = max(worst[0], time.perf_counter() - t0)
                i += 1
                time.sleep(0.02)

        t = threading.Thread(target=writer, daemon=True)
        t.start()
        peak_top = peak_segs = 0
        end = time.monotonic() + 14
        nxt = 0.0
        while time.monotonic() < end:
            if time.monotonic() >= nxt:
                d.fts_owe()
                nxt = time.monotonic() + 3
            segs, top = shape(d)
            peak_top, peak_segs = max(peak_top, top), max(peak_segs, segs)
            time.sleep(0.2)
        stop.set()
        t.join(10)
        assert not errors, errors[:3]
        assert peak_top < dbmod.FTS_LEVEL_REBUILD, peak_top
        assert peak_segs < dbmod.FTS_SEG_OPTIMIZE, peak_segs
        assert worst[0] < 3.0, worst[0]
        assert d.fts_settle(30)
        assert d._fts_owed_of(d.kv_get(dbmod.FTS_PENDING_KV)) is not None or not d.kv_get(dbmod.FTS_PENDING_KV)
    finally:
        d.close()


def test_debt_is_per_table_and_persisted(tmp_path):
    """欠账带表名：只记 memory_fts 的账，后台就只重建它（messages_fts 的段不动）；标记值「编号|表名」，只有编号 = 全部表。"""
    d = DB(tmp_path / "pam.db")
    try:
        for i in range(20):
            add(d, f"m{i}")
        before = shape(d)
        value = d._fts_debt(("memory_fts",))
        assert value.endswith("|memory_fts") and DB._fts_owed_of(value) == {"memory_fts"}
        assert DB._fts_owed_of("123.4-1") is None and DB._fts_owed_of(f"1|*") is None
        assert DB._fts_owed_of("1|goals_fts,memory_fts") == {"goals_fts", "memory_fts"}
        d._fts_debt(None)
        assert d._fts_owed is None
        assert before == shape(d)
    finally:
        d.close()


def test_secure_delete_indexes_are_not_owed_but_old_sqlite_falls_back(tmp_path, monkeypatch):
    """开了 secure-delete 的外部内容索引删行时就清干净，遗忘不再为它记账；SQLite 不支持（低于 3.42）时保持原来的「记账 + 重建」。"""
    d = DB(tmp_path / "pam.db")
    try:
        with d.exclusive():
            assert d._fts_secure("messages_fts")
        assert d.fts_tables_for({"messages", "kv"}) == []
        assert d.fts_tables_for({"messages_fts", "memory_fts"}) == []
        monkeypatch.setattr(d, "_fts_secure", lambda name: False)
        assert d.fts_tables_for({"messages", "kv"}) == ["messages_fts"]
    finally:
        d.close()


def test_secure_delete_removes_deleted_terms_without_rebuild(tmp_path):
    """开库后删消息：词项当场从索引段里消失（不靠记账 / 重建），也不留欠账标记。"""
    import random

    d = DB(tmp_path / "pam.db")
    try:
        rnd = random.Random(7)
        words = ["".join(rnd.choice("abcdefghij") for _ in range(rnd.randint(4, 8))) for _ in range(400)]
        secret = "钂钃钄钅钆"
        with d.write() as c:
            c.execute("INSERT INTO sessions(session_id,kind,created_at,updated_at) VALUES('s','main',0,0)")
            for i in range(300):
                c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES(?,?,?,?,?)",
                          (f"f{i}", "s", "user", " ".join(rnd.choice(words) for _ in range(30)), now()))
            c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('doomed','s','user',?,?)", (f"前缀 {secret} 后缀", now()))
        grams = [secret[i:i + 3].encode() for i in range(len(secret) - 2)]

        def terms_on_disk() -> bool:
            return any(g in (r["block"] or b"") for r in d.all("SELECT block FROM messages_fts_data") for g in grams)

        assert terms_on_disk(), "前置：删除之前词项在索引里"
        with d.write() as c:
            c.execute("DELETE FROM messages WHERE message_id='doomed'")
        assert not terms_on_disk()
        assert not d.kv_get(dbmod.FTS_PENDING_KV)
    finally:
        d.close()


def test_enabling_secure_delete_on_existing_data_queues_one_time_cleanup(tmp_path):
    """升级前已经删掉的行，词项留在旧段里：第一次开启时只对已有数据的库记一笔账（全新库不记）。"""
    path = tmp_path / "pam.db"
    fresh = DB(path)
    try:
        assert not fresh.kv_get(dbmod.FTS_PENDING_KV)  # 全新库没有历史残留，不记账
        with fresh.exclusive():
            assert fresh._fts_secure("messages_fts")
        add(fresh, "m1")
        with fresh.exclusive() as c:  # 模拟升级前的库：有数据、索引没开 secure-delete
            for name in fresh._fts_names():
                c.execute(f'DELETE FROM "{name}_config" WHERE k=\'secure-delete\'')
    finally:
        fresh.close()
    reopened = DB(path)
    try:
        with reopened.exclusive():
            assert reopened._fts_secure("messages_fts")
        assert reopened._fts_owed_of(reopened.kv_get(dbmod.FTS_PENDING_KV)) == {"messages_fts"}
    finally:
        reopened.close()
    again = DB(path)  # 标记被后台清掉之后再开库：已经开过 secure-delete，不能再记账
    try:
        again.kv_del_if(dbmod.FTS_PENDING_KV, again.kv_get(dbmod.FTS_PENDING_KV))
    finally:
        again.close()
    third = DB(path)
    try:
        assert not third.kv_get(dbmod.FTS_PENDING_KV)
    finally:
        third.close()


# ---- 同一份欠账只重建一次（plan/tasks/FTS重复重建.md）：0.4.0.5 线上启动后 9 分钟内 messages_fts 被重建约 10 次，每次持库锁约 11 秒 ----
def _bg_db(tmp_path):
    return DB(tmp_path / "pam.db")


def _owe_and_start(d: DB) -> None:
    """先记账、后登记后台线程：线程第一遍就看到这笔账（避免「线程已在读、账中途才到」的竞态让测试数出两遍）。"""
    import threading

    d._fts_debt(None)
    d.set_thread_starter(lambda fn: (lambda t: (t.start(), t)[1])(threading.Thread(target=fn, name="db.fts_scrub", daemon=True)))


def _count_rebuilds(d: DB, monkeypatch) -> dict:
    calls: dict[str, int] = {}
    real = d._fts_rebuild_locked

    def counted(name: str):
        calls[name] = calls.get(name, 0) + 1
        return real(name)

    monkeypatch.setattr(d, "_fts_rebuild_locked", counted)
    return calls


def test_debt_rebuilt_once_even_if_checkpoint_always_busy(tmp_path, monkeypatch):
    """检查点一直被读连接占着：rebuild 只做一次、欠账标记立刻清掉、检查点只在自己的次数上限内重试，之后放弃，不抛、不回头重建。"""
    d = _bg_db(tmp_path)
    try:
        for i in range(30):
            add(d, f"m{i}")
        calls = _count_rebuilds(d, monkeypatch)
        ckpt = [0]

        def busy() -> int:
            ckpt[0] += 1
            return 1

        monkeypatch.setattr(d, "_fts_checkpoint", busy)
        monkeypatch.setattr(dbmod, "FTS_QUIET_S", 0.05)
        d._fts_stop.wait = lambda t=None: False  # 退避不真睡，测试要快
        _owe_and_start(d)
        assert d.fts_settle(30)
        assert calls.get("messages_fts") == 1, calls
        assert not d.kv_get(dbmod.FTS_PENDING_KV)  # 销账不依赖检查点结果
        assert ckpt[0] == dbmod.FTS_CKPT_TRIES  # 有次数上限
    finally:
        d.close()


def test_checkpoint_blocked_by_real_reader_does_not_rebuild_again(tmp_path, monkeypatch):
    """真读连接开着读事务钉住 WAL：TRUNCATE 检查点必然 busy。重建仍只一次，标记已清。"""
    d = _bg_db(tmp_path)
    reader = sqlite3.connect(str(d.path), isolation_level=None)
    try:
        for i in range(30):
            add(d, f"m{i}")
        calls = _count_rebuilds(d, monkeypatch)
        monkeypatch.setattr(dbmod, "FTS_QUIET_S", 0.05)
        monkeypatch.setattr(dbmod, "FTS_CKPT_TRIES", 2)
        d._fts_stop.wait = lambda t=None: False
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM messages").fetchone()
        add(d, "after-reader")  # reader 之后再有写入，WAL 里就有它够不着的页，TRUNCATE 才会 busy
        _owe_and_start(d)
        assert d.fts_settle(30)
        assert calls.get("messages_fts") == 1, calls
        assert not d.kv_get(dbmod.FTS_PENDING_KV)
    finally:
        reader.close()
        d.close()


def test_rebuild_failure_midway_does_not_redo_finished_tables(tmp_path, monkeypatch):
    """一遍里后面的表失败重试：前面已经重建过的表不再重做；新来的一笔账才让它们再重建。"""
    d = _bg_db(tmp_path)
    try:
        for i in range(10):
            add(d, f"m{i}")
        calls = _count_rebuilds(d, monkeypatch)
        monkeypatch.setattr(dbmod, "FTS_QUIET_S", 0.05)
        d._fts_stop.wait = lambda t=None: False
        real_tend = d._fts_tend
        boom = [1]
        last = d._fts_names_locked()[-1]  # 最后一张表失败：前面的表这一遍已经重建完

        def flaky(name: str, purge: bool) -> None:
            if name == last and boom[0]:
                boom[0] -= 1
                raise sqlite3.OperationalError("database is locked")
            real_tend(name, purge)

        monkeypatch.setattr(d, "_fts_tend", flaky)
        _owe_and_start(d)
        assert d.fts_settle(30)
        assert all(n == 1 for n in calls.values()) and calls.get("messages_fts") == 1, calls
        assert not d.kv_get(dbmod.FTS_PENDING_KV)
    finally:
        d.close()


def test_lock_stall_bounded_when_checkpoint_busy(tmp_path, monkeypatch):
    """检查点被占住期间，写聊天的最长等待有界（只有一次 rebuild 的库锁时间，不会随重试累加）。"""
    import threading
    import time

    d = _bg_db(tmp_path)
    try:
        prefill(d, 1500)
        calls = _count_rebuilds(d, monkeypatch)
        monkeypatch.setattr(d, "_fts_checkpoint", lambda: 1)
        monkeypatch.setattr(dbmod, "FTS_QUIET_S", 0.05)
        d._fts_stop.wait = lambda t=None: False
        stop = threading.Event()
        worst = [0.0]
        errors: list[BaseException] = []

        def writer() -> None:
            i = 0
            while not stop.is_set():
                t0 = time.perf_counter()
                try:
                    add(d, f"w{i}")
                except BaseException as e:  # noqa: BLE001
                    errors.append(e)
                worst[0] = max(worst[0], time.perf_counter() - t0)
                i += 1
                time.sleep(0.02)

        t = threading.Thread(target=writer, daemon=True)
        t.start()
        _owe_and_start(d)
        assert d.fts_settle(60)
        stop.set()
        t.join(10)
        assert not errors, errors[:3]
        assert calls.get("messages_fts") == 1, calls
        assert worst[0] < 3.0, worst[0]
    finally:
        d.close()


def test_rebuild_releases_lock_during_long_rebuild(tmp_path, monkeypatch):
    """回归：0.4.0 线上 messages_fts 重建持库锁 16 秒，事件循环 kv_set 全卡死。
    重建期间另一线程应能在 2 秒内拿到写锁、释放写锁，证明重建不再持锁 16 秒。"""
    import threading
    import time

    d = _bg_db(tmp_path)
    try:
        prefill(d, 3000)
        
        # 触发后台重建
        d._fts_debt(None)
        monkeypatch.setattr(dbmod, "FTS_QUIET_S", 0.05)
        d.set_thread_starter(lambda fn: (lambda t: (t.start(), t)[1])(threading.Thread(target=fn, name="db.fts_scrub", daemon=True)))
        
        # 另一线程尝试拿写锁
        acquired = threading.Event()
        released = threading.Event()
        error = []
        
        def writer():
            try:
                time.sleep(0.5)  # 确保重建已经开始
                t0 = time.perf_counter()
                with d._lock:
                    acquired.set()
                    elapsed = time.perf_counter() - t0
                    if elapsed > 2.0:
                        error.append(f"等待写锁 {elapsed:.1f} 秒，重建仍在持锁")
                released.set()
            except Exception as e:
                error.append(e)
        
        t = threading.Thread(target=writer, daemon=True)
        t.start()
        
        # 触发重建
        d._fts_check = True
        d.fts_settle(30)
        
        # 等待 writer 线程完成
        assert released.wait(5), "writer 线程 5 秒内未完成"
        t.join(2)
        
        assert not error, error
        assert acquired.is_set(), "writer 线程未能获取锁"
    finally:
        d.close()


def test_multiple_concurrent_writes_during_rebuild(tmp_path, monkeypatch):
    """重建期间多个写操作应能顺利完成，不会全部卡住 16 秒。"""
    import threading
    import time

    d = _bg_db(tmp_path)
    try:
        prefill(d, 3000)
        
        # 触发后台重建
        d._fts_debt(None)
        monkeypatch.setattr(dbmod, "FTS_QUIET_S", 0.05)
        d.set_thread_starter(lambda fn: (lambda t: (t.start(), t)[1])(threading.Thread(target=fn, name="db.fts_scrub", daemon=True)))
        
        errors = []
        write_times = []
        
        def writer(wid: int):
            try:
                time.sleep(0.5)  # 确保重建已经开始
                t0 = time.perf_counter()
                add(d, f"concurrent{wid}")
                elapsed = time.perf_counter() - t0
                write_times.append(elapsed)
                if elapsed > 3.0:
                    errors.append(f"写操作 {wid} 耗时 {elapsed:.1f} 秒")
            except Exception as e:
                errors.append(e)
        
        # 启动多个写线程
        threads = [threading.Thread(target=writer, args=(i,), daemon=True) for i in range(5)]
        for t in threads:
            t.start()
        
        # 触发重建
        d._fts_check = True
        d.fts_settle(30)
        
        # 等待所有写线程完成
        for t in threads:
            t.join(10)
        
        assert not errors, errors
        assert len(write_times) == 5, f"只有 {len(write_times)} 个写操作完成"
        # 每个写操作应该在合理时间内完成，不是全卡住 16 秒
        assert all(t < 3.0 for t in write_times), f"写操作耗时: {write_times}"
    finally:
        d.close()



def test_memory_fts_delete_clears_terms_without_debt(tmp_path):
    """memory_fts 也开了 secure-delete：普通删除当场清掉词项、不登记整表重建，其余行照样搜得到。"""
    d = DB(tmp_path / "pam.db")
    try:
        with d.exclusive():
            assert d._fts_secure("memory_fts")
        secret = "钂钃钄钅钆"
        with d.write() as c:
            c.executemany("INSERT INTO memory_fts(ref,kind,text) VALUES(?,?,?)", [(f"r{i}", "item", f"秋雨夜读 第{i}条") for i in range(50)])
            c.execute("INSERT INTO memory_fts(ref,kind,text) VALUES('doomed','item',?)", (f"前缀 {secret} 后缀",))
        grams = [secret[i:i + 3].encode() for i in range(len(secret) - 2)]

        def terms_on_disk() -> bool:
            return any(g in (r["block"] or b"") for r in d.all("SELECT block FROM memory_fts_data") for g in grams)

        assert terms_on_disk(), "前置：删除之前词项在索引里"
        with d.write() as c:
            c.execute("DELETE FROM memory_fts WHERE ref='doomed'")
        assert not terms_on_disk()
        assert not d.kv_get(dbmod.FTS_PENDING_KV)
        assert d.one("SELECT count(*) n FROM memory_fts WHERE memory_fts MATCH ?", (secret,))["n"] == 0
        assert d.one("SELECT count(*) n FROM memory_fts WHERE memory_fts MATCH ?", ("秋雨夜",))["n"] == 50
    finally:
        d.close()
