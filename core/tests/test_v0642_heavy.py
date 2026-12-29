# 验证遗忘扫描并行结果、取消与关停，以及同批 Core 热路径。
# 在 core/ 下跑 .venv/bin/pytest -q tests/test_v0642_heavy.py -s -n0
# 依赖 conftest 的 app 和真实 SQLite，进程树检查需要 Linux /proc。
from __future__ import annotations

import asyncio
import hashlib
import os
import sqlite3
import sys
import threading
from contextlib import closing
from pathlib import Path

import pytest
from anyio import to_process

from pam.base.rpc_base import RpcError
from pam.chat.presentations import card_title
from pam.datalife import cascade
from pam.entry.rpc import Rpc
from pam.mem import heavy_workers as hw
from pam.store.db import DB
from pam.tools.file.local import after_write
from pam.tools.memory import memory_search


@pytest.fixture
def scan_path(tmp_path):
    path = tmp_path / "scan.db"
    with closing(sqlite3.connect(path, isolation_level=None)) as c:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("CREATE TABLE t(id INTEGER PRIMARY KEY, a TEXT, b TEXT)")
        c.execute("CREATE TABLE empty(a TEXT)")
        c.executemany("INSERT INTO t VALUES(?,?,?)", [
            (-5, "阿杰", None), (1, "Ann", "book"), (25000, "annual", "阿杰丰"),
            (50000, None, "Ann's note"), (75000, "今天我们讨论了新的出差安排", ""),
            (100000, "阿杰", None)])
    return path


async def test_forget_batch_and_single_match_inline_across_wal(app, scan_path):
    spec = (["阿杰", "ann"], ("阿杰丰",), ["今天我们讨论了新的出差安排"], 0.8)
    item = (str(scan_path), "t", ("a", "b"), "id < 2 OR id >= 25000")
    items = [item, (str(scan_path), "t", ("a",), "id>0"),
             (str(scan_path), "empty", ("a",), ""), (str(scan_path), "missing", ("a",), "")]
    heavy = app.job_manager.heavy
    with closing(sqlite3.connect(scan_path, isolation_level=None)) as writer:
        for last in (100000, 100001):
            if last > 100000:
                writer.execute("INSERT INTO t VALUES(100001, '阿杰', NULL)")
            want = [-5, 1, 50000, 75000, 100000] + ([100001] if last > 100000 else [])
            assert hw.scan_hits(*item, spec) == want
            assert await heavy("forget_scan", "single", hw.scan_hits, *item, spec, 3) == want
            expected = hw.scan_hits_batch(items, spec)
            assert expected[item[1:]] == want
            assert expected[items[2][1:]] == expected[items[3][1:]] == []
            assert await heavy("forget_scan", "batch", hw.scan_hits_batch, items, spec, 3) == expected
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        await heavy("forget_scan", "missing", hw.scan_hits, *items[3], spec, 2)
    with pytest.raises(sqlite3.OperationalError, match="no such column"):
        await heavy("forget_scan", "bad", hw.scan_hits, str(scan_path), "empty", ("a",), "bad_column=1", spec, 2)


def _children(pid):
    return {int(child) for path in Path(f"/proc/{pid}/task").glob("*/children")
            for child in path.read_text(encoding="ascii").split()}


@pytest.mark.skipif(sys.platform != "linux", reason="检查 Linux /proc 中的实际进程树")
async def test_forget_idle_reclaim_has_no_grandchildren(app, scan_path, monkeypatch):
    before = _children(os.getpid())
    await app.job_manager.heavy("forget_scan", "idle", hw.scan_hits, str(scan_path), "t", ("a",), "", (["阿杰"], (), [], 0.8), 3)
    leaves = _children(os.getpid()) - before
    assert len(leaves) == 3 and all(not _children(pid) for pid in leaves)
    monkeypatch.setattr(to_process, "WORKER_MAX_IDLE_TIME", 0)
    reused = await to_process.run_sync(os.getpid)
    assert reused in leaves
    assert all(not Path(f"/proc/{pid}").exists() for pid in leaves - {reused})
    assert not _children(reused)
    print(f"idle: parent={os.getpid()} leaves={sorted(leaves)} reused={reused} grandchildren=0 orphans=0")


@pytest.mark.skipif(sys.platform != "linux", reason="检查 Linux 内核记录的父子进程和实际打开的 SQLite 文件")
@pytest.mark.parametrize("action", ["cancel", "stop"])
async def test_forget_scan_reaps_every_active_leaf(app, scan_path, action):
    # 每一段都在真实 SQLite 查询中停留到取消，不替换 worker，也不靠猜测冷启动时长。
    where = "(WITH RECURSIVE n(i) AS (VALUES(0) UNION ALL SELECT i+1 FROM n WHERE i<100000000) SELECT max(i) FROM n)>0"
    item = (str(scan_path), "t", ("a",), where)
    spec = (["阿杰"], (), [], 0.8)
    job = app.job_manager
    task = asyncio.create_task(job.heavy("forget_scan", action, hw.scan_hits_batch, [item], spec, 2))
    try:
        async with asyncio.timeout(30):
            while True:
                if task.done():
                    pytest.fail(f"未观察到两个扫描进程就已结束：{task.result()}")
                leaves = {pid for pid in _children(os.getpid())
                          if any(fd.resolve() == scan_path for fd in Path(f"/proc/{pid}/fd").iterdir())}
                if len(leaves) == 2:
                    break
                await asyncio.sleep(0.01)
        assert all(not _children(pid) for pid in leaves)
        if action == "stop":
            assert await job.stop_heavy() == {"cancelled": 1, "left": []}
        else:
            task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert all(not Path(f"/proc/{pid}").exists() for pid in leaves)
        print(f"{action}: parent={os.getpid()} leaves={sorted(leaves)} grandchildren=0 remaining=0")
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("legacy", [False, True])
def test_db_run_indexes_cover_queue_after_init_and_upgrade(tmp_path, legacy):
    path = tmp_path / "test.db"
    if legacy:
        with closing(sqlite3.connect(path)) as c:
            c.executescript("CREATE TABLE sessions(session_id TEXT PRIMARY KEY, kind TEXT, title TEXT, parent_id TEXT, "
                            "context TEXT, summary TEXT, pinned INTEGER, archived INTEGER, created_at REAL, updated_at REAL);"
                            "CREATE TABLE task_runs(run_id TEXT PRIMARY KEY, job_id TEXT, trigger TEXT, status TEXT, started_at REAL);"
                            "INSERT INTO task_runs VALUES ('old','j','manual','succeeded',1); PRAGMA user_version=2;")
    with closing(DB(path)) as db:
        plan = db.all("EXPLAIN QUERY PLAN SELECT r.* FROM task_runs r WHERE r.status='queued' AND r.ready_at<=?"
                      " AND NOT EXISTS(SELECT 1 FROM task_runs busy WHERE busy.job_id=r.job_id AND busy.status='running')"
                      " ORDER BY (r.trigger='manual') DESC,r.started_at,r.rowid", (5,))
        detail = " ".join(row["detail"] for row in plan)
        assert "ix_runs_queued_ready" in detail and "ix_runs_job_status" in detail, detail
        if legacy:
            assert db.one("SELECT status,ready_at FROM task_runs WHERE run_id='old'") == {"status": "succeeded", "ready_at": None}
        print(f"legacy={legacy}: {detail}")


async def test_sessions_snapshot_before_delete_and_archive_timestamp(app, monkeypatch):
    rpc = Rpc(app, background=asyncio.ensure_future)
    store = app.session_store
    sid = store.new_session("side", title="归档")
    child = store.new_session("subagent", parent_id=sid)
    mids = {store.add_message(s, "user", "测试消息") for s in (sid, child)}
    await rpc.call("session.archive", {"session_id": sid})
    page = (await rpc.call("sessions.list", {"archived": True}))["sessions"]
    assert next(s for s in page if s["session_id"] == sid)["archived_at"] == int(store.session(sid)["archived_at"] * 1000)
    await rpc.call("session.unarchive", {"session_id": sid})
    assert next(s for s in (await rpc.call("sessions.list", {}))["sessions"] if s["session_id"] == sid)["archived_at"] is None

    loop_thread = threading.get_ident()
    calls = []
    snap = {"ids": sorted(mids)}

    def snapshot(app, rows):
        assert threading.get_ident() != loop_thread
        assert {r["message_id"] for r in rows} == mids
        assert app.db.one("SELECT 1 FROM sessions WHERE session_id=?", (sid,))
        calls.append("snapshot")
        return snap

    async def judge(app, snapshot):
        assert snapshot is snap
        assert not app.db.one("SELECT 1 FROM sessions WHERE session_id IN (?,?)", (sid, child))
        calls.append("judge")

    monkeypatch.setattr(cascade, "snapshot", snapshot)
    monkeypatch.setattr(cascade, "judge_forget", judge)
    await rpc.call("session.delete", {"session_id": sid})
    await cascade.settle()
    assert calls == ["snapshot", "judge"]


async def test_sessions_new_delivery_during_snapshot_is_not_deleted(app, monkeypatch):
    sid = app.session_store.new_session("side")
    app.session_store.add_message(sid, "user", "原消息")
    loop = asyncio.get_running_loop()
    reading, resume = asyncio.Event(), threading.Event()

    def snapshot(app, rows):
        loop.call_soon_threadsafe(reading.set)
        assert resume.wait(10)

    monkeypatch.setattr(cascade, "snapshot", snapshot)
    rpc = Rpc(app, background=asyncio.ensure_future)
    delete = asyncio.create_task(rpc.call("session.delete", {"session_id": sid}))
    try:
        await asyncio.wait_for(reading.wait(), 10)
        mid = app.session_store.add_message(sid, "assistant", "新投递")
    finally:
        resume.set()
    with pytest.raises(RpcError) as error:
        await delete
    assert error.value.code == "busy"
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", (mid,))["content"] == "新投递"


async def test_artifacts_rpc_hash_memory_search_and_upkeep_off_loop(app, monkeypatch):
    loop_thread = threading.get_ident()
    ran = set()

    def track(obj, name):
        original = getattr(obj, name)

        def run(*args, **kwargs):
            assert threading.get_ident() != loop_thread, name
            ran.add(name)
            return original(*args, **kwargs)

        monkeypatch.setattr(obj, name, run)

    app.artifacts.create("示例一", "茶叶")
    app.artifacts.create("示例二", "咖啡")
    expected = app.artifacts.list_items()
    assert len(expected) >= 2
    path = app.artifacts.show(expected[0]["artifact_id"])["path"]
    assert expected[0]["sha256"] == hashlib.sha256(app.ws.path(path).read_bytes()).hexdigest()
    track(app.artifacts, "list_items")
    rpc = Rpc(app, background=asyncio.ensure_future)
    assert await rpc.call("artifacts.list", {"limit": 1}) == {"artifacts": expected[:1], "truncated": True}
    track(app.memory, "search_many")
    assert "hits" in await memory_search(app, None, {"queries": ["咖啡", "茶叶"], "top_k": 2})
    track(app.memory, "upkeep")
    await app.memory._consolidate()
    assert ran == {"list_items", "search_many", "upkeep"}


async def test_memory_search_file_write_incremental_only(app, monkeypatch):
    loop_thread = threading.get_ident()
    original = app.memory.reindex_files
    calls = []

    def index(rels):
        assert threading.get_ident() != loop_thread
        calls.append(rels)
        return original(rels)

    monkeypatch.setattr(app.memory, "reindex_files", index)
    monkeypatch.setattr(app.memory, "reindex", lambda: pytest.fail("单文件写入不应重建全库"))
    for rel in ("MEMORY.md", "memory/people/a.md", "memory/groups/g.md", "memory/2000-01-01.md",
                "memory/people/sub/nested.md", "memory/people/INDEX.md", "memory/a.txt"):
        app.ws.write(rel, "单文件索引检查\n")
        await after_write(app, rel)
    assert calls[0] == {"MEMORY.md"} and all(len(rels) == 1 and "memory/a.txt" not in rels for rels in calls)
    assert {r["ref"] for r in app.db.all("SELECT ref FROM memory_fts WHERE text LIKE '%单文件索引检查%'")} == {
        "MEMORY.md#0", "memory/people/a.md#0", "memory/groups/g.md#0"}


@pytest.mark.parametrize("cancel", [False, True])
async def test_memory_search_incremental_waits_for_full_snapshot(app, monkeypatch, cancel):
    from pam.mem import memory, memory_files

    reading, release = asyncio.Event(), asyncio.Event()
    queued, notified = asyncio.Event(), asyncio.Event()
    update_index, write = app.memory.areindex_files, memory.write_off_loop
    order = []

    async def enqueue(rels):
        queued.set()
        return await update_index(rels)

    async def ordered_write(fn, *args):
        order.append("incremental")
        return await write(fn, *args)

    async def rebuild(*args, **kwargs):
        old = app.ws.read("MEMORY.md")
        reading.set()
        await release.wait()
        with app.db.write() as c:
            c.execute("INSERT INTO memory_fts(ref,kind,text) VALUES('MEMORY.md#0','file',?)", (old,))
        order.append("full")
        return 1

    monkeypatch.setattr(hw, "submit", rebuild)
    monkeypatch.setattr(app.memory, "areindex_files", enqueue)
    monkeypatch.setattr(memory, "write_off_loop", ordered_write)
    monkeypatch.setattr(memory_files, "files_changed", lambda app, rel: notified.set())
    app.ws.write("MEMORY.md", "修改之前")
    full = asyncio.create_task(app.memory.areindex())
    await reading.wait()
    app.ws.write("MEMORY.md", "修改之后")
    update = asyncio.create_task(after_write(app, "MEMORY.md"))
    try:
        await asyncio.wait_for(queued.wait(), 5)
        assert not order
        if cancel:
            update.cancel()
            with pytest.raises(asyncio.CancelledError):
                await update
    finally:
        release.set()
    await full
    if not cancel:
        await update
    await asyncio.wait_for(notified.wait(), 5)
    assert order == ["full", "incremental"]
    assert app.db.all("SELECT text FROM memory_fts WHERE ref='MEMORY.md#0'") == [{"text": "修改之后"}]


def test_presentations_digest_reflects_item_states():
    new = {"status": "new", "button": {"action": "confirm"}, "seen": "出差安排"}
    done = {"status": "acted", "button": {"action": "go"}, "progress": {"state": "done"}}
    notice = {"status": "new", "button": {"action": "open"}, "exit": "done"}

    def heading(*items):
        return card_title("proactive_card", {"items": items})

    assert heading(new) == "出差安排"
    assert heading(new, new) == "待确认 · 2 条"
    assert heading(new, done, notice) == "共 3 条 · 待确认 1"
    assert heading(done, notice) == "已完成 · 2 条"
    assert heading(done, {**done, "progress": {"state": "failed"}}) == "主动发现 · 2 条"
    assert heading(notice, {**notice, "status": "declined"}) == "主动发现 · 2 条"
