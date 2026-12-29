"""loop 唤醒/预设/摘要在待摘要检查上的稳定性回归：不阻塞事件循环、不丢不重唤醒、取消/异常/满池重试。"""
from __future__ import annotations

import asyncio
import threading

import pytest

from conftest import mk
from pam.ingest import summarize as sm
from pam.store.db import ControlReadBusy, dumps, now
from test_goal_loop import goal_row, idle, no_presets, spin, start  # noqa: F401  （夹具）


def _wake(app, why="new_data:android.photos"):
    app.loops._wakes = {("source", "android.photos"): (now(), why, None)}


# ---------- _on_event ----------
async def test_on_event_records_intent_without_querying_db(idle, monkeypatch):
    app = idle
    gid = start(app, on_new=["android.photos"], first="new_data")
    app.loops._wakes.clear()
    boom = lambda *a, **k: (_ for _ in ()).throw(AssertionError("事件观察者不应查库"))  # noqa: E731
    with monkeypatch.context() as m:
        m.setattr(app.db, "all", boom)
        m.setattr(app.db, "one", boom)
        app.loops._on_event({"event": "ingest.updated", "seq": 1, "payload": {"source": "android.photos", "added": 2}})
        assert ("source", "android.photos") in app.loops._wakes
        app.loops._on_event({"event": "goal.updated", "seq": 2, "payload": {"goal_id": gid}})
    if app.loops._waking is not None:
        app.loops._waking.cancel()
        await asyncio.gather(app.loops._waking, return_exceptions=True)
    app.loops._wakes.clear()


async def test_on_event_from_write_worker_is_delivered_after_commit(idle):
    app = idle
    gid = start(app, on_new=["android.photos"], first="new_data")
    app.loops._wakes.clear()

    def worker(fail=False):
        try:
            with app.db.write():
                app.loops._on_event({"event": "ingest.updated", "seq": 1, "payload": {"source": "android.photos", "added": 1}})
                if fail:
                    raise RuntimeError("rollback")
        except RuntimeError:
            return False
        return True

    assert await asyncio.to_thread(worker, True) is False  # 回滚不唤醒
    await asyncio.sleep(0.02)
    assert ("source", "android.photos") not in app.loops._wakes and goal_row(app, gid)["loop_wake_at"] is None
    assert await asyncio.to_thread(worker) is True
    for _ in range(50):
        if goal_row(app, gid)["loop_wake_at"]:
            break
        await asyncio.sleep(0.01)
    assert goal_row(app, gid)["loop_wake_why"] == "new_data:android.photos"
    assert not app.loops._wakes


async def test_custom_event_filters_follow_start_pause_resume(idle):
    app = idle
    gid = start(app, done_when="", on_event=[{"event": "custom.ping", "filter": {"kind": "a"}}])
    assert app.loops.watched() == {"custom.ping"}
    assert app.loops._event_filters[gid] == [{"event": "custom.ping", "filter": {"kind": "a"}}]
    app.loops.pause(gid)
    assert app.loops.watched() == set() and gid not in app.loops._event_filters
    app.loops.resume(gid)
    assert app.loops.watched() == {"custom.ping"}
    app.loops.stop(gid)
    assert app.loops.watched() == set()


# ---------- 唤醒落库 ----------
async def test_wake_flush_retries_after_busy_without_loss_or_duplicate(idle, monkeypatch):
    app = idle
    gid = start(app, on_new=["android.photos"], first="new_data")
    _wake(app)
    real = app.db.control_read
    calls = {"n": 0}

    async def flaky(read, *a, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ControlReadBusy("thread pool busy")
        return await real(read, *a, **kw)

    monkeypatch.setattr(app.db, "control_read", flaky)
    assert await app.loops._flush_wakes() is False
    assert ("source", "android.photos") in app.loops._wakes
    assert goal_row(app, gid)["loop_wake_at"] is None
    assert await app.loops._flush_wakes() is True
    g = goal_row(app, gid)
    assert g["loop_wake_at"] and g["loop_wake_why"] == "new_data:android.photos"
    assert not app.loops._wakes and calls["n"] == 2


async def test_wake_flush_restores_on_write_error_and_retries(idle, monkeypatch):
    app = idle
    gid = start(app, on_new=["android.photos"], first="new_data")
    _wake(app)
    real_write = app.loops._write_wakes
    n = {"i": 0}

    def flaky_write(hits):
        n["i"] += 1
        if n["i"] == 1:
            raise RuntimeError("disk full")
        return real_write(hits)

    monkeypatch.setattr(app.loops, "_write_wakes", flaky_write)
    with pytest.raises(RuntimeError, match="disk full"):
        await app.loops._flush_wakes()
    assert ("source", "android.photos") in app.loops._wakes
    assert goal_row(app, gid)["loop_wake_at"] is None
    assert await app.loops._flush_wakes() is True
    assert goal_row(app, gid)["loop_wake_why"] == "new_data:android.photos"
    assert n["i"] == 2


@pytest.mark.parametrize("phase", ["poll", "preset"])
async def test_tick_write_failure_keeps_watermark_and_propagates(idle, monkeypatch, phase):
    app = idle
    loops = app.loops
    at = now()
    loops._polled = loops._presets_at = 0

    def fail(*args):
        raise RuntimeError("disk full")

    if phase == "poll":
        monkeypatch.setattr(loops, "_poll_sources", lambda *_: [object()])
        monkeypatch.setattr(loops, "_write_wakes", fail)
    else:
        monkeypatch.setattr(loops, "_preset_changes", lambda: ["portrait"])
        monkeypatch.setattr(loops, "_install_presets", fail)
    with pytest.raises(RuntimeError, match="disk full"):
        await loops.tick(at)
    assert (loops._polled if phase == "poll" else loops._presets_at) == 0
    assert loops._kick and not loops._kick.cancelled()


async def test_event_storm_yields_to_tick_and_retains_latest_match(idle, monkeypatch):
    app = idle
    loops = app.loops
    gid = start(app, first="new_data", on_event=[{"event": "custom.ping", "filter": {"kind": "a"}}])
    entered, resume = asyncio.Event(), asyncio.Event()
    real = app.db.control_read
    batches = []

    async def blocked(read, *args, **kw):
        if read == loops._match_wakes:
            batches.append(len(args[0]))
            if len(batches) == 1:
                entered.set()
                await resume.wait()
        return await real(read, *args, **kw)

    monkeypatch.setattr(app.db, "control_read", blocked)
    loops._on_event({"event": "ingest.updated", "seq": 1, "payload": {"source": "other", "added": 1}})
    await asyncio.wait_for(entered.wait(), 2)
    drain = loops._waking
    for seq in range(2, 1002):
        loops._on_event({"event": "custom.ping", "seq": seq, "payload": {"kind": "a" if seq % 2 == 0 else "b"}})
    assert loops._waking is drain and list(loops._wakes) == [("goal", gid)]
    resume.set()
    await drain
    assert batches == [1] and loops._kick is not None
    assert await loops._flush_wakes()
    assert goal_row(app, gid)["loop_wake_why"] == "event:custom.ping"
    assert batches == [1, 1] and not loops._wakes


async def test_wake_flush_cancel_during_read_restores_intent(idle, monkeypatch):
    app = idle
    start(app, on_new=["android.photos"], first="new_data")
    _wake(app)
    entered, gate = asyncio.Event(), asyncio.Event()
    real = app.db.control_read

    async def blocked(read, *a, **kw):
        entered.set()
        await gate.wait()
        return await real(read, *a, **kw)

    monkeypatch.setattr(app.db, "control_read", blocked)
    task = asyncio.create_task(app.loops._flush_wakes())
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ("source", "android.photos") in app.loops._wakes
    gate.set()


async def test_wake_flush_cancel_during_write_commits_once_and_does_not_replay(idle, monkeypatch):
    app = idle
    gid = start(app, on_new=["android.photos"], first="new_data")
    _wake(app)
    loop = asyncio.get_running_loop()
    locked, release = asyncio.Event(), threading.Event()
    entered = asyncio.Event()

    def hold():
        with app.db.write():
            loop.call_soon_threadsafe(locked.set)
            return release.wait(5)

    real_write = app.loops._write_wakes

    def observed(hits):
        loop.call_soon_threadsafe(entered.set)
        return real_write(hits)

    monkeypatch.setattr(app.loops, "_write_wakes", observed)
    holder = asyncio.create_task(asyncio.to_thread(hold))
    try:
        await asyncio.wait_for(locked.wait(), 2)
        task = asyncio.create_task(app.loops._flush_wakes())
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()  # 等已交给线程的写提交
    finally:
        release.set()
        assert await holder
    with pytest.raises(asyncio.CancelledError):
        await task
    assert goal_row(app, gid)["loop_wake_why"] == "new_data:android.photos"
    assert not app.loops._wakes  # 提交了就不回放，避免写两次


# ---------- tick / 预设的读写在登记线程，忙时重试 ----------
async def test_tick_does_not_claim_a_rescheduled_goal(idle, monkeypatch):
    app = idle
    gid = start(app)
    real = app.db.control_read

    async def reschedule(read, *args, **kw):
        rows = await real(read, *args, **kw)
        if read == app.loops.due:
            assert len(rows) == 1
            app.loops.set_next(gid, "2h")
        return rows

    async def execute(g, rnd):
        return "", "quiet"

    monkeypatch.setattr(app.db, "control_read", reschedule)
    monkeypatch.setattr(app.loops, "_execute", execute)
    assert await spin(app) == 0
    assert not app.loops.runs(gid) and goal_row(app, gid)["loop_next_at"] > now() + 7100
    assert gid not in app.job_manager.gate.tickets and gid not in app.background.active


async def test_tick_claim_failure_rolls_back_wake_and_releases_tickets(idle):
    app = idle
    gid = start(app)
    before = goal_row(app, gid)
    with app.db.write() as c:
        c.execute("CREATE TRIGGER fail_start BEFORE INSERT ON goal_loop_runs BEGIN SELECT RAISE(ABORT, 'start failed'); END")
    import sqlite3

    with pytest.raises(sqlite3.IntegrityError, match="start failed"):
        await spin(app)
    row = goal_row(app, gid)
    assert row["loop_next_at"] == before["loop_next_at"] and row["loop_seen_at"] == before["loop_seen_at"]
    assert gid not in app.loops.rounds and gid not in app.job_manager.gate.tickets and gid not in app.background.active


async def test_tick_cancel_waits_for_claim_and_dispatches_committed_round_once(idle, monkeypatch):
    app = idle
    gid = start(app)
    loop = asyncio.get_running_loop()
    main = threading.get_ident()
    entered, release = asyncio.Event(), threading.Event()
    real = app.goals.claim_loop
    calls = []

    def claim(*args):
        assert threading.get_ident() != main
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(3)
        return real(*args)

    async def execute(g, rnd):
        calls.append(rnd.run_id)
        return "", "quiet"

    monkeypatch.setattr(app.goals, "claim_loop", claim)
    monkeypatch.setattr(app.loops, "_execute", execute)
    task = asyncio.create_task(app.loops.tick())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done() and gid in app.background.active
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.gather(*app.loops.running)
    [run] = app.loops.runs(gid)
    assert calls == [run["run_id"]]
    assert gid not in app.loops.rounds and gid not in app.job_manager.gate.tickets and gid not in app.background.active


async def test_tick_due_read_runs_off_loop(idle, monkeypatch):
    app = idle
    at = now()
    app.loops._polled = app.loops._presets_at = app.loops._swept = app.loops._retire_checked = at
    entered, release = asyncio.Event(), threading.Event()
    real_due = app.loops.due

    def slow_due(at_):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(3)
        return real_due(at_)

    monkeypatch.setattr(app.loops, "due", slow_due)
    loop = asyncio.get_running_loop()
    task = asyncio.create_task(app.loops.tick(at))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        t0 = loop.time()
        await asyncio.sleep(0.03)
        assert loop.time() - t0 < 0.25
        assert not task.done()
    finally:
        release.set()
    assert await task == 0


async def test_tick_retries_when_control_read_busy(idle, monkeypatch):
    app = idle
    at = now()
    app.loops._polled = app.loops._presets_at = app.loops._swept = app.loops._retire_checked = at
    real = app.db.control_read
    calls = {"due": 0}

    async def busy(read, *a, **kw):
        if getattr(read, "__name__", "") == "due":
            calls["due"] += 1
            if calls["due"] == 1:
                raise ControlReadBusy("thread pool busy")
        return await real(read, *a, **kw)

    monkeypatch.setattr(app.db, "control_read", busy)
    assert await app.loops.tick(at) == 0
    assert calls["due"] == 1
    assert await app.loops.tick(at) == 0
    assert calls["due"] == 2


async def test_tick_preset_install_off_loop_and_idempotent_under_write_lock(idle):
    app = idle
    at = now() + 1  # 预设第一圈延迟 60s，这一拍只建目标不跑圈

    async def seg(app_, rnd):
        return ""

    app.loops.register_segment("portrait", "images", seg, sources=["android.photos"])
    app.loops._polled = app.loops._swept = app.loops._retire_checked = 0
    app.loops._presets_at = 0
    loop = asyncio.get_running_loop()
    locked, release = asyncio.Event(), threading.Event()

    def hold():
        with app.db.write():
            loop.call_soon_threadsafe(locked.set)
            return release.wait(5)

    holder = asyncio.create_task(asyncio.to_thread(hold))
    try:
        await asyncio.wait_for(locked.wait(), 2)
        task = asyncio.create_task(app.loops.tick(at))
        await asyncio.sleep(0.05)  # 让 tick 走到写预设，卡在写锁上；事件循环应仍可跑
        t0 = loop.time()
        await asyncio.sleep(0.03)
        assert loop.time() - t0 < 0.25 and not task.done()
        release.set()
        assert await task == 0
    finally:
        release.set()
        assert await holder
    goals = app.goals.list("active", source="system")
    assert len(goals) == 1 and goals[0]["preset"] == "portrait"
    assert goal_row(app, goals[0]["goal_id"])["loop_next_at"] is not None
    app.loops._polled = app.loops._presets_at = at
    assert await app.loops.tick(at + 1) == 0
    assert len(app.goals.list("active", source="system")) == 1



async def test_event_wakes_coalesce_and_spin_starts_one_round(idle, fake_llm):
    from conftest import tool_call

    app = idle
    gid = start(app, done_when="", on_new=["android.photos"], first="new_data")
    app.bus.emit("ingest.updated", {"source": "android.photos", "added": 1, "change": "observations"})
    app.bus.emit("ingest.updated", {"source": "android.photos", "added": 2, "change": "observations"})
    await asyncio.sleep(0)
    fake_llm.push(tool_call("goal.loop_wake", when="new_data"), "归好了。")
    assert await spin(app) == 1
    g = goal_row(app, gid)
    assert g["loop"] == "active" and g["loop_wake_at"] is None and g["loop_next_at"] is None
    assert app.loops.runs(gid)[0]["trigger"] == "wake" and len(app.loops.runs(gid)) == 1


async def test_tick_keeps_reserved_slot_when_started_round_finishes_mid_tick(idle, monkeypatch):
    from pam.model.concurrency import set_override

    app = idle
    loops = app.loops
    set_override({"runs.background": 3})  # 两圈并发、另留一个工单位，不能依赖测试模型的默认容量。
    assert app.background.free() == 3
    ids = [start(app, title=f"自己开的事 {i}") for i in range(3)]
    at = now() + 1
    loops._polled = loops._presets_at = loops._swept = loops._retire_checked = at
    monkeypatch.setattr(loops, "_work_waiting", lambda: 1)  # 一张排着的工单先占一个位子

    async def execute(g, rnd):
        return "", "quiet"

    monkeypatch.setattr(loops, "_execute", execute)
    first_done = threading.Event()
    real_leave = app.background.leave

    def leave(key):
        real_leave(key)
        if key == ids[0]:
            first_done.set()

    monkeypatch.setattr(app.background, "leave", leave)
    real_claim = loops._claim_round

    def claim(g, *args):
        if g["goal_id"] == ids[1]:
            assert first_done.wait(3)  # 第二圈认领时，第一圈已经在等写锁期间跑完并让出了位子
        return real_claim(g, *args)

    monkeypatch.setattr(loops, "_claim_round", claim)
    assert await loops.tick(at) == 2  # 这一拍仍只开两个：给排着的工单留一个位子
    await asyncio.gather(*loops.running, return_exceptions=True)
    assert first_done.is_set() and [len(loops.runs(gid)) for gid in ids] == [1, 1, 0]


# ---------- summarize：待摘要探测在登记线程 SELECT 1 LIMIT 1 ----------
class _Ing:
    def __init__(self):
        self.pending_calls = 0
        self.runs = 0

    async def observations_to_items(self):
        self.runs += 1
        return {"observations": 0, "items": 0}

    async def run(self, job="", trigger=""):
        return await self.observations_to_items()

    def pending(self):
        self.pending_calls += 1
        raise AssertionError("摘要器不应再同步调用 ing.pending()")


def _add_pending(app):
    t = now()
    with app.db.write() as c:
        c.execute("INSERT INTO observations(id,source,kind,observed_at,content_hash,created_at) VALUES(?,?,?,?,?,?)",
                  ("obs_pending", "file.macos", "file", t, "h_pending", t))
        c.execute("INSERT INTO observation_bodies(obs_id, text) VALUES(?,?)", ("obs_pending", "待摘要"))


async def test_summarize_probes_pending_off_loop_with_limit_1_and_keeps_count(idle, monkeypatch):
    app = idle
    _add_pending(app)
    ing = _Ing()
    app.ingest = ing
    s = mk(app, sm.Summarizer)
    main = threading.get_ident()
    seen = []
    real_one = app.db.one

    def observe(sql, *a, **kw):
        if "summarized_at IS NULL" in sql:
            seen.append((threading.get_ident(), sql))
        return real_one(sql, *a, **kw)

    monkeypatch.setattr(app.db, "one", observe)
    await s.run_now()
    assert s._timer is not None
    assert ing.runs == 1 and ing.pending_calls == 0
    assert seen and all(tid != main for tid, _ in seen)
    assert all("LIMIT 1" in sql and "COUNT" not in sql.upper() for _, sql in seen)
    assert app.db.one("SELECT COUNT(*) AS n FROM observations WHERE summarized_at IS NULL")["n"] == 1
    assert app.ingest.pending_calls == 0
    s._timer.cancel()


async def test_summarize_busy_yield_probes_pending_off_loop_and_arms_retry(idle, monkeypatch):
    app = idle
    _add_pending(app)
    ing = _Ing()
    app.ingest = ing
    s = mk(app, sm.Summarizer)
    monkeypatch.setattr(sm, "busy_ahead", lambda app_: "work_waiting")
    await s.run_now()
    assert ing.runs == 0 and ing.pending_calls == 0
    assert s._timer is not None and s._timer.when() - asyncio.get_running_loop().time() > 1
    s._timer.cancel()


async def test_summarize_pending_probe_busy_still_schedules_retry(idle, monkeypatch):
    app = idle
    _add_pending(app)
    ing = _Ing()
    app.ingest = ing
    s = mk(app, sm.Summarizer)

    async def busy(*a, **kw):
        raise ControlReadBusy("thread pool busy")

    monkeypatch.setattr(app.db, "control_read", busy)
    await s.run_now()
    assert ing.runs == 1 and s._timer is not None and s._timer.when() - asyncio.get_running_loop().time() > 1
    s._timer.cancel()


async def test_summarize_manual_kick_during_pending_probe_is_not_swallowed(idle, monkeypatch):
    app = idle
    _add_pending(app)
    ing = _Ing()
    app.ingest = ing
    s = mk(app, sm.Summarizer)
    real = app.db.control_read
    entered, gate = asyncio.Event(), asyncio.Event()

    async def blocked(read, *a, **kw):
        if getattr(read, "__name__", "") == "_has_pending":
            entered.set()
            await gate.wait()
        return await real(read, *a, **kw)

    monkeypatch.setattr(app.db, "control_read", blocked)
    monkeypatch.setattr(sm, "busy_ahead", lambda app_: "work_waiting")
    task = asyncio.create_task(s.run_now())
    await asyncio.wait_for(entered.wait(), 2)
    s.kick()
    gate.set()
    await task
    assert s.kicked and s._timer is not None
    assert s._timer.when() <= asyncio.get_running_loop().time() + 0.2
    s._timer.cancel()


# ---------- tick / 收尾的同步写库挪出事件循环（写锁被占时循环仍能跑） ----------
def _hold_writer(app, loop):
    locked = asyncio.Event()
    locked_t = threading.Event()
    release = threading.Event()
    write = app.db.write

    def hold():
        with write():
            locked_t.set()
            loop.call_soon_threadsafe(locked.set)
            return release.wait(5)

    return locked, locked_t, release, hold


async def test_run_finally_release_and_settle_off_loop_under_writer(idle, monkeypatch):
    """_run 收尾的准入释放 / 后台位离开 / 落库都在登记线程：写锁被占时事件循环不被冻住，放开后这一圈照常收尾。"""
    app = idle
    loops = app.loops
    gid = start(app, every="interval@1h", first="7d")
    at = now() + 1
    loops._polled = loops._presets_at = loops._swept = loops._retire_checked = at
    loops.run_now(gid)
    entered, finish = asyncio.Event(), asyncio.Event()

    async def execute(g, rnd):
        entered.set()
        await finish.wait()
        return "", "quiet"

    monkeypatch.setattr(loops, "_execute", execute)
    assert await loops.tick(at) == 1
    await asyncio.wait_for(entered.wait(), 2)
    round_task = next(t for t in loops.running if not t.done())

    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    locked, locked_t, release, hold = _hold_writer(app, loop)
    write = app.db.write
    attempted = asyncio.Event()
    loop_writes = []

    holder = asyncio.create_task(asyncio.to_thread(hold))
    await asyncio.wait_for(locked.wait(), 2)

    def observe():
        if locked_t.is_set() and not release.is_set():
            if threading.get_ident() == loop_thread:
                loop_writes.append(threading.current_thread().name)
            else:
                loop.call_soon_threadsafe(attempted.set)
        return write()

    monkeypatch.setattr(app.db, "write", observe)
    finish.set()
    try:
        await asyncio.wait_for(attempted.wait(), 2)
        t0 = loop.time()
        await asyncio.sleep(0.03)
        assert loop.time() - t0 < 0.25
        assert not round_task.done()
    finally:
        release.set()
        assert await holder
    await asyncio.wait_for(round_task, 3)
    assert not loop_writes
    [run] = loops.runs(gid)
    assert run["status"] == "succeeded" and not loops.rounds
    assert gid not in app.job_manager.gate.tickets and gid not in app.background.active


async def test_run_finally_cancel_during_writer_wait_still_settles(idle, monkeypatch):
    """收尾等写锁时被取消：事件循环不被冻住，等锁放开后仍把这一圈记成 cancelled 并清干净准入 / 后台位。"""
    app = idle
    loops = app.loops
    gid = start(app, every="interval@1h", first="7d")
    at = now() + 1
    loops._polled = loops._presets_at = loops._swept = loops._retire_checked = at
    loops.run_now(gid)
    entered = asyncio.Event()

    async def execute(g, rnd):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(loops, "_execute", execute)
    assert await loops.tick(at) == 1
    await asyncio.wait_for(entered.wait(), 2)
    round_task = next(t for t in loops.running if not t.done())

    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    locked, locked_t, release, hold = _hold_writer(app, loop)
    write = app.db.write
    attempted = asyncio.Event()
    loop_writes = []

    holder = asyncio.create_task(asyncio.to_thread(hold))
    await asyncio.wait_for(locked.wait(), 2)

    def observe():
        if locked_t.is_set() and not release.is_set():
            if threading.get_ident() == loop_thread:
                loop_writes.append(threading.current_thread().name)
            else:
                loop.call_soon_threadsafe(attempted.set)
        return write()

    monkeypatch.setattr(app.db, "write", observe)
    round_task.cancel()
    try:
        await asyncio.wait_for(attempted.wait(), 2)
        t0 = loop.time()
        await asyncio.sleep(0.03)
        assert loop.time() - t0 < 0.25
        assert not round_task.done()
    finally:
        release.set()
        assert await holder
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(round_task, 3)
    [run] = loops.runs(gid)
    assert (run["status"], run["error"]) == ("cancelled", "interrupted")
    assert not loop_writes
    assert not loops.rounds and gid not in app.job_manager.gate.tickets and gid not in app.background.active


@pytest.mark.parametrize("phase", ["flush_tells", "sweep", "drop_unreadable"])
async def test_tick_direct_write_paths_run_off_loop_under_writer(idle, monkeypatch, phase):
    """tick 里的存着的进展 / 到期清扫 / 不可读来源收起都不在事件循环线程同步写库。"""
    from pam.mem import history_loop
    from pam.tasking.loops import HELD_KV

    app = idle
    loops = app.loops
    at = now() + 10
    loops._polled = loops._presets_at = loops._swept = loops._retire_checked = at
    if phase == "flush_tells":
        gid = start(app, first="7d")
        app.db.kv_set(HELD_KV, dumps([{"goal_id": gid, "text": "积压的一条进展", "run_id": None,
                                       "state": "progress", "due": at - 1}]))
    elif phase == "sweep":
        gid = start(app, until_at=now() + 5, first="7d")
        loops._retire_checked = at
        loops._swept = 0
    else:
        gid = start(app, first="7d")
        with app.db.write() as c:
            c.execute("UPDATE goals SET loop_cfg=? WHERE goal_id=?", (dumps({
                "done_when": "x", "on_new": [], "origin": history_loop.ORIGIN,
                "origin_from": "gone", "started_at": now()}), gid))
        monkeypatch.setattr(history_loop, "readable", lambda *a, **k: False)

    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    locked, locked_t, release, hold = _hold_writer(app, loop)
    write = app.db.write
    attempted = asyncio.Event()
    loop_writes = []

    holder = asyncio.create_task(asyncio.to_thread(hold))
    await asyncio.wait_for(locked.wait(), 2)

    def observe():
        if locked_t.is_set() and not release.is_set():
            if threading.get_ident() == loop_thread:
                loop_writes.append(threading.current_thread().name)
            else:
                loop.call_soon_threadsafe(attempted.set)
        return write()

    monkeypatch.setattr(app.db, "write", observe)
    task = asyncio.create_task(loops.tick(at))
    try:
        await asyncio.wait_for(attempted.wait(), 2)
        t0 = loop.time()
        await asyncio.sleep(0.03)
        assert loop.time() - t0 < 0.25
        assert not task.done()
    finally:
        release.set()
        assert await holder
    await asyncio.wait_for(task, 3)
    assert not loop_writes
    assert gid not in loops.rounds and gid not in app.job_manager.gate.tickets and gid not in app.background.active
    if phase == "flush_tells":
        assert app.db.kv_get(HELD_KV) in (None, "[]")
        assert app.db.one("SELECT content FROM messages WHERE content=?", ("积压的一条进展",))
    elif phase == "sweep":
        assert (goal_row(app, gid)["loop"], goal_row(app, gid)["loop_reason"]) == ("finished", "deadline")
    else:
        assert (goal_row(app, gid)["loop"], goal_row(app, gid)["loop_reason"]) == ("finished", "stopped")


async def test_failed_settle_propagates_without_success_and_can_recover(idle, monkeypatch):
    import sqlite3
    from pam.tasking.loops import Round

    app, loops = idle, idle.loops
    monkeypatch.setattr(loops, "kick", lambda: None)
    gid = start(app)
    g = goal_row(app, gid)
    rnd = Round(loops, gid, "failed-settle", "start")
    assert loops._claim_round(g, now() + 1, rnd.run_id, rnd.trigger)
    loops.rounds[gid] = rnd
    seen = []
    app.bus.observe(lambda ev: seen.append(ev["payload"]["status"]) if ev.get("event") == "goal.updated"
                    and ev["payload"].get("run_id") == rnd.run_id else None)

    async def execute(g, rnd):
        return "done", "succeeded"

    monkeypatch.setattr(loops, "_execute", execute)
    with app.db.write() as c:
        c.execute("""CREATE TEMP TRIGGER fail_settle BEFORE UPDATE OF status ON goal_loop_runs
                     WHEN OLD.run_id='failed-settle' BEGIN SELECT RAISE(ABORT,'failed settle'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="failed settle"):
        await loops._run(g, rnd)
    await asyncio.sleep(0)
    assert seen == ["running"] and gid not in loops.rounds
    assert loops.runs(gid)[0]["status"] == "running"
    with app.db.write() as c:
        c.execute("DROP TRIGGER fail_settle")
    assert loops.recover() == 1
    assert loops.runs(gid)[0]["status"] == "cancelled"
    assert goal_row(app, gid)["loop_wake_why"] == "resume"
