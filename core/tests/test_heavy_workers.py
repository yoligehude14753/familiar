# 四处重活挪到独立进程（M41：heavy_workers.py + 策略表 forget_scan / memory_reindex）：
# - 遗忘扫描：大表在子进程里比，结果与本进程里比一样；先扫后删，删的结果不变；
# - 重建索引：段尾在子进程里做、分块提交；被杀后重做与全量重建一致；分块期间事件循环里的 db.write() 等得短；
# - 备份包重写（含预查）在子进程里做；
# - 取消后子进程不在；memory_ops.close 最多等 GRACE_S；
# - 回归保护：这些函数直接在事件循环里调会被 blockbuster 拦下。
# 顶层函数放在本模块里：子进程按名字 import 得到。
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from pam.mem import forget_run, heavy_workers, memory_ops
from pam.mem import memory as M
from pam.store.db import new_id, now
from pam.jobs import policy

SCALE = float(os.environ.get("PAM_TEST_LAT_SCALE", "1") or 1)  # 合并员 -n 32、负载高时单次晚醒会被调度拉长


def sleep_forever(pid_file: str) -> str:
    Path(pid_file).write_text(str(os.getpid()))
    time.sleep(999)
    return "never"


@pytest.fixture(autouse=True)
def _clean_policy():
    policy.reset()
    yield
    policy.reset()


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def _record(app) -> list[tuple]:
    """登记表的状态迁移（终态的活账里不留，只能听迁移）：(类型, 键, 新状态, via)。"""
    ev: list[tuple] = []
    app.job_manager.registry.listeners.append(lambda j, old, new: ev.append((j.kind, j.key, new, j.via)))
    return ev


def _ends(ev: list[tuple], kind: str) -> list[tuple]:
    """某一类每件活的最后一次迁移：(键, 终态, via)。"""
    last: dict[str, tuple] = {}
    for k, key, new, via in ev:
        if k == kind:
            last[key] = (key, new, via)
    return list(last.values())


class Ticker:
    """事件循环最大延迟：每 10 毫秒睡一次，记最大的超出量。"""

    def __init__(self) -> None:
        self.max_gap = 0.0
        self._t: asyncio.Task | None = None

    async def __aenter__(self) -> "Ticker":
        async def loop() -> None:
            while True:
                t0 = time.monotonic()
                await asyncio.sleep(0.01)
                self.max_gap = max(self.max_gap, time.monotonic() - t0 - 0.01)

        self._t = asyncio.ensure_future(loop())
        return self

    async def __aexit__(self, *a) -> None:
        assert self._t is not None
        self._t.cancel()


def _events(app, n: int, every: int) -> set[int]:
    """n 行事件，每 every 行里有一行带「阿杰」；返回带的那些行的 seq。"""
    rows = [("test", json.dumps({"text": f"第 {i} 条事件：今天讨论了项目进度" + ("，顺便提到阿杰" if i % every == 0 else "")}, ensure_ascii=False), now()) for i in range(n)]
    with app.db.write() as c:
        c.executemany("INSERT INTO events(type, payload, ts) VALUES(?,?,?)", rows)
    return {r["seq"] for r in app.db.all("SELECT seq FROM events WHERE payload LIKE '%阿杰%'")}


# ---------- 1 遗忘扫描 ----------
def test_scan_hits_matches_inline(app, tmp_path):
    db = tmp_path / "t.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE t(a TEXT, b TEXT)")
    c.executemany("INSERT INTO t VALUES(?,?)", [(f"第 {i} 行 " + ("阿杰" if i % 7 == 0 else "其他"), "Ann prefers tea" if i % 11 == 0 else "无关") for i in range(2000)])
    c.commit()
    c.close()
    sp = forget_run.spec(app, ["阿杰", "ann"], ["完全不在表里的整句话用来测重合度"])
    hit = forget_run.make_hit(*sp)
    c = sqlite3.connect(db)
    want = [r[0] for r in c.execute("SELECT rowid, a, b FROM t") if hit(f"{r[1]} {r[2]}")]
    c.close()
    assert want and heavy_workers.scan_hits(str(db), "t", ("a", "b"), "", sp) == want
    assert heavy_workers.scan_hits(str(db), "t", ("a", "b"), "rowid > 1000", sp) == [x for x in want if x > 1000]


async def test_forget_scan_big_table_runs_in_subprocess_and_result_is_unchanged(app, monkeypatch):
    monkeypatch.setattr(heavy_workers, "SCAN_MIN_ROWS", 100)
    mine = _events(app, 3000, 10)
    total = app.db.one("SELECT COUNT(*) AS n FROM events")["n"]
    scope = forget_run.make_scope(app, ["阿杰"])
    ev = _record(app)
    async with Ticker() as tk:
        reports = await memory_ops.run(app, forget_run.run, app, scope)
        await asyncio.sleep(0.05)
    assert forget_run.failed(reports) == []
    left = {r["seq"] for r in app.db.all("SELECT seq FROM events WHERE payload LIKE '%阿杰%'")}
    assert not left & mine and app.db.one("SELECT COUNT(*) AS n FROM events")["n"] <= total - len(mine)
    js = _ends(ev, "forget_scan")
    assert js and all(st == "succeeded" and via == "heavy" for _, st, via in js)
    assert any(key.startswith("events:") for key, _, _ in js)
    assert tk.max_gap < 0.5 * SCALE, tk.max_gap  # 事件循环最大延迟低于告警线


def test_small_table_scans_in_thread(app):
    mine = _events(app, 50, 10)
    scope = forget_run.make_scope(app, ["阿杰"])
    ev = _record(app)
    forget_run.run(app, scope)
    assert not {r["seq"] for r in app.db.all("SELECT seq FROM events WHERE payload LIKE '%阿杰%'")} & mine
    assert not _ends(ev, "forget_scan")  # 不大的表不值得起子进程


# ---------- 2 重建检索索引 ----------
def _items(app, n: int) -> None:
    with app.db.write() as c:
        c.executemany("INSERT INTO memory_items(item_id,text,source,created_at) VALUES(?,?,?,?)",
                      [(new_id("mem"), f"第 {i} 条待整理的观察：今天在第 {i % 37} 号会议室讨论了项目进度和下周安排", "test", now()) for i in range(n)])


def _fts(app) -> set:
    return {(r["ref"], r["kind"], r["text"]) for r in app.db.all("SELECT ref, kind, text FROM memory_fts")}


def _full(app) -> set:
    """原来的全量重建结果，用来对照。"""
    mem = app.memory
    rows = [(f"MEMORY.md#{i}", "file", ch) for i, ch in enumerate(M.chunk_markdown(app.ws.read("MEMORY.md")))]
    for rel in mem.diary_files():
        rows += [(f"{rel}#{i}", "diary", ch) for i, ch in enumerate(M.chunk_markdown(app.ws.read(rel), 600))]
    rows += [(it["item_id"], "item", it["text"]) for it in app.db.all("SELECT item_id, text FROM memory_items WHERE consolidated=0")]
    rows += [(c["claim_id"], "claim", c["text"]) for c in mem.open_claims(M.INDEXED) if c["text"]]
    return set(rows)


async def test_reindex_batch_tail_runs_in_subprocess_and_matches_full(app):
    _items(app, 400)
    app.ws.write("MEMORY.md", "# MEMORY\n- 喜欢美式咖啡\n")
    app.memory.append_diary(["- 最近改喝拿铁咖啡了"], "记一笔")
    ev = _record(app)
    async with app.memory.reindex_batch():
        app.memory.reindex()  # 段里只记一笔
        assert not _ends(ev, "memory_reindex")
    assert [(st, via) for _, st, via in _ends(ev, "memory_reindex")] == [("succeeded", "heavy")]
    assert _fts(app) == _full(app)


def _count_writes(app, box: list):
    from contextlib import contextmanager

    @contextmanager
    def write():
        box.append(1)
        with app.db.write() as c:
            yield c
    return write


def test_sync_index_commits_in_chunks(app):
    _items(app, 25)
    box: list = []
    read = lambda sql, a=(): [tuple(r.values()) for r in app.db.all(sql, a)]  # noqa: E731
    rows = M.index_rows(app.ws.root, app.memory.diary_files(), read)
    M.sync_index(rows, read, _count_writes(app, box), 4)
    assert len(box) >= 7  # 25 条待整理条目 / 每块 4 行 = 7 个写事务，不是一个大事务
    assert _fts(app) == _full(app)


def test_reindex_killed_midway_then_redo_equals_full(app):
    _items(app, 60)
    app.ws.write("MEMORY.md", "# MEMORY\n- 喜欢手冲\n")
    read = lambda sql, a=(): [tuple(r.values()) for r in app.db.all(sql, a)]  # noqa: E731
    rows = M.index_rows(app.ws.root, app.memory.diary_files(), read)
    box: list = []
    inner = _count_writes(app, box)

    def dying():
        if len(box) >= 3:
            raise KeyboardInterrupt("被杀")
        return inner()
    with pytest.raises(KeyboardInterrupt):
        M.sync_index(rows, read, dying, 5)
    assert _fts(app) != _full(app)  # 只对了一部分
    app.memory.reindex()  # 重启后任何一次 reindex 都会补齐（replay = safe：幂等）
    assert _fts(app) == _full(app)


async def test_reindex_chunks_keep_db_write_wait_short(app):
    _items(app, 12000)
    worst = 0.0
    stop = asyncio.Event()

    async def writer():
        nonlocal worst
        while not stop.is_set():
            t0 = time.monotonic()
            with app.db.write() as c:  # 事件循环里的写：子进程分块提交，等到的最多是一块
                c.execute("SELECT 1")
            worst = max(worst, time.monotonic() - t0)
            await asyncio.sleep(0.02)
    w = asyncio.ensure_future(writer())
    async with app.memory.reindex_batch():
        app.memory.reindex()
    stop.set()
    await w
    assert _fts(app) == _full(app)
    assert worst < 2.0 * SCALE, worst

# ---------- 取消、关停 ----------
@pytest.mark.parametrize("kind", ["forget_scan", "memory_reindex"])
async def test_cancel_leaves_no_child_process(app, tmp_path, kind):
    pid_file = tmp_path / f"{kind}.pid"
    ev = _record(app)
    t = asyncio.ensure_future(app.job_manager.heavy(kind, "k", sleep_forever, str(pid_file)))
    end = time.time() + 30
    while not pid_file.exists():
        assert time.time() < end
        await asyncio.sleep(0.02)
    pid = int(pid_file.read_text())
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    end = time.time() + 10
    while not _gone(pid):
        assert time.time() < end, "取消后子进程还在"
        await asyncio.sleep(0.05)
    assert [st for _, st, _ in _ends(ev, kind)] == ["cancelled"]


def test_policy_for_the_heavy_kinds():
    for kind, replay in (("forget_scan", "drop"), ("memory_reindex", "safe")):
        sp = policy.spec(kind)
        assert sp.where == "process" and sp.replay == replay and sp.timeout_s >= 600 and sp.drain == "cancel", kind


def test_memory_ops_close_waits_at_most_grace(app):
    started = threading.Event()
    done = threading.Event()

    def stuck():
        started.set()
        done.wait(5)

    pool = memory_ops.pool(app)
    pool.submit(stuck)
    assert started.wait(2)
    t0 = time.monotonic()
    assert memory_ops.close(app, grace_s=0.3) is False
    assert time.monotonic() - t0 < 2.0
    assert getattr(app, "_memory_ops", None) is None
    done.set()


def test_memory_ops_close_normal_is_quick(app):
    memory_ops.pool(app).submit(lambda: time.sleep(0.05))
    assert memory_ops.close(app) is True


# ---------- 回归保护：直接在事件循环里调会被 blockbuster 拦下 ----------
@pytest.fixture
def bb():
    blockbuster = pytest.importorskip("blockbuster")
    b = blockbuster.BlockBuster()
    b.activate()
    yield blockbuster
    b.deactivate()


@pytest.fixture
def scan_db(app, tmp_path) -> tuple[Path, tuple]:
    sp = forget_run.spec(app, ["阿杰"], [])
    db = tmp_path / "t.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE t(a TEXT)")
    c.executemany("INSERT INTO t VALUES(?)", [("阿杰",)] * 10)
    c.commit()
    c.close()
    return db, sp


async def test_blockbuster_forget_scan_in_loop_raises(scan_db, bb):
    db, sp = scan_db
    with pytest.raises(bb.BlockingError):
        heavy_workers.scan_hits(str(db), "t", ("a",), "", sp)


async def test_blockbuster_reindex_in_loop_raises(app, bb):
    with pytest.raises(bb.BlockingError):
        heavy_workers.reindex_fts(str(app.db.path), str(app.ws.root), (), 100)
