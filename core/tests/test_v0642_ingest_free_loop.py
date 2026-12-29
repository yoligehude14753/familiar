"""空位只恢复排队中的来源摘要，空批次不生成下一次任务。
在 core 运行 .venv/bin/pytest -q tests/test_v0642_ingest_free_loop.py。
使用 App 自带的接线、任务调度、登记表和两份临时 SQLite 库。
"""
import asyncio
import json
import sqlite3
import threading

import pytest

from conftest import hold_turn
from pam.entry import app_wiring
from pam.ingest import imports
from pam.ingest.summarize import JOB
from pam.jobs import bg
from pam.jobs.admission import HELD, WAITING, Admission
from pam.jobs.registry import Registry
from pam.model import model_gate

MAIN, AGENT = "mac.chrome_history", "agent.codex"
SOURCES = (AGENT, "agent.antigravity", "agent.cursor", MAIN)


@pytest.fixture
def consolidations(monkeypatch):
    calls = []

    async def collect(app, asked):
        calls.append(asked)

    monkeypatch.setattr(imports, "_consolidate", collect)
    return calls


def fill_and_queue(app, sources):
    gate = app.job_manager.gate
    for i in range(gate.capacity().total_cap):
        assert gate.request("loop", f"slot{i}", rank="delegated")
    for src in sources:
        agent = src.startswith("agent.")
        app.ingest.register_source(src, platform="core" if agent else "macos", origin_kind="agent_runtime" if agent else "browser")
        assert not gate.request("ingest", f"ingest:{src}", src)
        assert gate.tickets[f"ingest:{src}"].reason == "full"
    return gate


def next_update(app, prefix):
    # 写锁正忙时 EventBus 会延后落盘并派发，观察实际收到事件那一刻的去抖状态。
    event = asyncio.get_running_loop().create_future()

    def observed(ev):
        if not event.done() and ev["event"] == "ingest.updated" and ev["payload"]["source"].startswith(prefix) and ev["payload"]["added"]:
            s = app.ingest_summarizer
            event.set_result((s.kicked, s.ready()))

    app.bus.observe(observed)
    return event


async def add_note(app, src, text, device=None):
    updated = next_update(app, src)
    assert app.ingest.put_observations(src, [{"kind": "note", "text": text}], device_id=device) == 1
    await asyncio.wait_for(updated, 2)


def runs(app, job=JOB):
    return app.db.all("SELECT trigger,status,result FROM task_runs WHERE job_id=?", (job,))


async def settle(app):
    s = app.ingest_summarizer
    async with asyncio.timeout(5):
        await app.job_manager.registry.flush()
        await asyncio.sleep(0)  # flush 等落盘，after_save 的通知在完成回调里
        wake = s._gate_wake
        assert wake is not None
        await wake
        await asyncio.gather(*bg.pending("ingest.consolidate"))
        await app.job_manager.registry.flush()
        await asyncio.sleep(0)
    assert s._gate_wake is wake and not s._rerun and not s.kicked
    assert s._timer is None or s._timer.when() > asyncio.get_running_loop().time() + 1


async def test_restored_empty_tickets_coalesce_without_manual_runs(app, monkeypatch):
    jm = app.job_manager
    gate = fill_and_queue(app, SOURCES)
    assert not gate.request("loop", "keep", rank="routine")
    await jm.registry.flush()
    jm._registry = Registry(app, boot_id="next")
    jm._gate = gate = Admission(app)
    app_wiring.jobs(app)
    assert len(gate.waiting()) == 5 and all(t.touched == 0 for t in gate.waiting())
    for i in range(3):
        assert gate.request("loop", f"other{i}", rank="delegated")
    checks = []
    main_thread = threading.get_ident()
    original = app.ingest._waiting_work

    def inspect(sources):
        checks.append((threading.get_ident(), set(sources)))
        return original(sources)

    monkeypatch.setattr(app.ingest, "_waiting_work", inspect)
    gate.release("other0")
    gate.release("other1")
    await settle(app)
    assert len(checks) == 1 and checks[0][0] != main_thread and checks[0][1] == set(SOURCES)
    assert list(gate.tickets) == ["keep", "other2"]
    wake = app.ingest_summarizer._gate_wake
    gate.release("other2")
    await jm.registry.flush()
    assert app.ingest_summarizer._gate_wake is wake and len(checks) == 1
    assert not runs(app) and not runs(app, imports.MEMORY_JOB)
    jm._registry = Registry(app, boot_id="again")
    assert list(Admission(app).tickets) == ["keep"]


@pytest.mark.parametrize("pending", [(MAIN,), (AGENT,), (MAIN, AGENT)])
async def test_full_gate_resumes_only_real_work_once(app, monkeypatch, consolidations, pending):
    gate = fill_and_queue(app, SOURCES)
    for src in pending:
        await add_note(app, src, f"我在整理来自 {src} 的读书笔记")
    assert not app.ingest_summarizer.ready()
    seen = []
    original = app.ingest._write_items

    def write(origin, obs, specs, looks_secret, *, source):
        seen.append((source, model_gate.current_task(), gate.counted(), gate.tickets[f"ingest:{source}"].state))
        return original(origin, obs, specs, looks_secret, source=source)

    monkeypatch.setattr(app.ingest, "_write_items", write)
    gate.release("slot0")
    await settle(app)
    assert sorted(seen) == sorted((src, f"sched:{JOB}", gate.capacity().total_cap, WAITING) for src in pending)
    assert not gate.waiting() and app.ingest.pending() == 0
    assert app.ingest_summarizer._timer is None and consolidations == [False]
    assert {r["text"] for r in app.db.all("SELECT text FROM memory_items")} == {f"我在整理来自 {src} 的读书笔记" for src in pending}
    gate.release("slot1")
    await app.job_manager.registry.flush()
    [row] = runs(app)
    assert (row["trigger"], row["status"]) == ("manual", "succeeded")
    result = json.loads(row["result"])
    assert result["items"] == result["observations"] == len(pending) and result["pending"] == 0


async def test_user_import_wins_during_background_check(app, monkeypatch, consolidations):
    gate = fill_and_queue(app, [MAIN])
    s = app.ingest_summarizer
    entered, resume = asyncio.Event(), asyncio.Event()
    original = app.db.control_read

    async def blocked(read, *args, **kwargs):
        result = await original(read, *args, **kwargs)
        if read == app.ingest._waiting_work and not entered.is_set():
            entered.set()
            await resume.wait()
        return result

    monkeypatch.setattr(app.db, "control_read", blocked)
    gate.release("slot0")
    await asyncio.wait_for(entered.wait(), 2)
    try:
        updated = next_update(app, "import.")
        batch = imports.import_paste(app, "- 我周末去游泳")
        assert await asyncio.wait_for(updated, 2) == (True, True)
        async with asyncio.timeout(3):
            while s._running is None:
                await asyncio.sleep(0)
            await s._running
        assert app.ingest.pending(batch["source"]) == 0
    finally:
        resume.set()
    await settle(app)
    assert consolidations == [True] and len(runs(app)) == 1 and not gate.waiting()


async def test_gate_resumes_only_authorized_waiters_after_quiet_period(app, consolidations):
    gate = fill_and_queue(app, [MAIN, AGENT])
    await add_note(app, MAIN, "这批浏览记录尚未获准读取")
    await add_note(app, AGENT, "下周准备进行项目复盘")
    app.ingest.register_source(MAIN, platform="macos", origin_kind="browser", permission="denied")
    app.ingest_summarizer.last_update -= 3600
    assert app.ingest_summarizer.ready()
    gate.release("slot0")
    await settle(app)
    assert app.ingest.pending(MAIN) == 1 and app.ingest.pending(AGENT) == 0
    assert [t.key for t in gate.waiting()] == [f"ingest:{MAIN}"]
    assert len(runs(app)) == 1 and consolidations == [False]


async def test_new_release_during_probe_serves_renewed_ticket(app, monkeypatch, consolidations):
    gate = fill_and_queue(app, [MAIN])
    await add_note(app, MAIN, "周末要去天文馆")
    entered, resume = asyncio.Event(), asyncio.Event()
    original = app.db.control_read

    async def blocked(read, *args, **kwargs):
        result = await original(read, *args, **kwargs)
        if read == app.ingest._waiting_work and not entered.is_set():
            entered.set()
            await resume.wait()
        return result

    monkeypatch.setattr(app.db, "control_read", blocked)
    gate.release("slot0")
    await asyncio.wait_for(entered.wait(), 2)
    assert gate.request("loop", "took_slot", rank="delegated")
    assert not gate.request("ingest", f"ingest:{MAIN}", MAIN)
    gate.release("took_slot")
    await app.job_manager.registry.flush()
    await asyncio.sleep(0)
    resume.set()
    await settle(app)
    assert not gate.waiting() and app.ingest.pending() == 0 and len(runs(app)) == 1


async def test_import_survives_cancellation_of_gate_run(app, consolidations):
    gate = fill_and_queue(app, [MAIN])
    await add_note(app, MAIN, "我周末要复习日语")
    s = app.ingest_summarizer
    started = asyncio.Event()

    async def pause(owner, obs):
        started.set()
        await asyncio.Event().wait()

    app.ingest.register_summarizer(pause, sources=[MAIN])
    gate.release("slot0")
    await asyncio.wait_for(started.wait(), 3)
    background = s._running
    app.ingest.register_summarizer(s.summarize, sources=[MAIN])
    batch = imports.import_paste(app, "- 我喜欢看科幻小说")
    async with asyncio.timeout(3):
        while not s._rerun:
            await asyncio.sleep(0)
        background.cancel()
        with pytest.raises(asyncio.CancelledError):
            await background
        assert s.kicked and not s._rerun and (s._timer is not None or s._running is not background)
        while s._running is background:
            await asyncio.sleep(0)
        await s._running
    await asyncio.gather(*bg.pending("ingest.consolidate"))
    assert app.ingest.pending(batch["source"]) == 0 and consolidations == [True]
    assert sorted(r["status"] for r in runs(app)) == ["cancelled", "succeeded"]


@pytest.mark.parametrize("other", [False, True])
async def test_original_debounce_expiring_during_gate_run(app, monkeypatch, consolidations, other):
    from pam.ingest import summarize

    gate = fill_and_queue(app, [MAIN])
    policy = summarize.pol
    monkeypatch.setattr(summarize, "pol", lambda key, default: 0.5 if key == "debounce.quiet_s" else policy(key, default))
    await add_note(app, MAIN, "周日去山里露营")
    if other:
        app.ingest.register_source(AGENT, platform="core", origin_kind="agent_runtime")
        await add_note(app, AGENT, "另一个尚未排队的项目")
    s = app.ingest_summarizer
    deadline = s._timer.when()

    async def cross_deadline(owner, obs):
        assert asyncio.get_running_loop().time() < deadline
        await asyncio.sleep(deadline - asyncio.get_running_loop().time())
        return await s.summarize(owner, obs)

    app.ingest.register_summarizer(cross_deadline, sources=[MAIN])
    gate.release("slot0")
    if other:
        async with asyncio.timeout(3):
            await app.job_manager.registry.flush()
            await asyncio.sleep(0)
            await s._gate_wake
            while s._running is s._gate_wake:
                await asyncio.sleep(0)
            await s._running
            await asyncio.gather(*bg.pending("ingest.consolidate"))
        assert app.ingest.pending() == 0 and len(runs(app)) == 2 and consolidations == [False, False]
        return
    await settle(app)
    assert s._running is s._gate_wake and s._timer is None
    assert app.ingest.pending() == 0 and len(runs(app)) == 1 and consolidations == [False]


@pytest.mark.parametrize("block", ["read", "busy", "source", "device", "missing_db"])
async def test_blocked_sources_stay_waiting_until_a_real_release(app, monkeypatch, consolidations, block):
    gate = fill_and_queue(app, [MAIN])
    await add_note(app, MAIN, "我打算骑车去西湖", "phone")
    ticket = gate.tickets[f"ingest:{MAIN}"]
    with monkeypatch.context() as patch:
        if block == "read":
            original = app.agent_db.one

            def fail(sql, args=()):
                if "summarized_at IS NULL" in sql:
                    raise sqlite3.OperationalError("read failed")
                return original(sql, args)

            patch.setattr(app.agent_db, "one", fail)
        elif block == "busy":
            turn = hold_turn(app.agent, "main", asyncio.get_running_loop().create_future(), visible=True)
        elif block == "source":
            app.ingest.set_switches(MAIN, read_enabled=False)
        elif block == "device":
            app.ingest.set_device_switch(MAIN, "phone", False)
        else:
            patch.setattr(app, "agent_db", None)
        gate.release("slot0")
        await settle(app)
        assert not runs(app) and not consolidations and app.ingest.pending(MAIN) == 1
        assert gate.tickets[ticket.key] is ticket and ticket.state == WAITING
        if block == "busy":
            app.agent.turns.finish(turn, "done")
        elif block == "source":
            app.ingest.set_switches(MAIN, read_enabled=True)
        elif block == "device":
            app.ingest.set_device_switch(MAIN, "phone", True)
    gate.release("slot1")
    await settle(app)
    assert len(runs(app)) == 1 and app.ingest.pending() == 0 and ticket.key not in gate.tickets


@pytest.mark.parametrize("change", ["renew", "replace", "new_data", "yield", "cancel"])
async def test_outer_run_keeps_new_or_unfinished_request(app, consolidations, change):
    gate = app.job_manager.gate
    fixed = gate.clock()
    gate.clock = lambda: fixed  # 同一时刻再次请求，即使 enq 和 touched 都没变，也要保留新请求
    fill_and_queue(app, [])
    ing = app.ingest
    ing.register_source(MAIN, platform="macos", origin_kind="browser")
    await add_note(app, MAIN, "我在为周末的徒步做准备")
    assert (await ing.observations_to_items())["pending"] == 1
    key = f"ingest:{MAIN}"
    old = gate.tickets[key]
    s = app.ingest_summarizer
    started = asyncio.Event()

    async def during_run(owner, obs):
        assert gate.tickets[f"sched:{JOB}"].state == HELD and gate.tickets[key] is old
        started.set()
        if change == "cancel":
            await asyncio.Event().wait()
        if change == "yield":
            turn = hold_turn(app.agent, "main", asyncio.get_running_loop().create_future(), visible=True)
            try:
                return await s.summarize(owner, obs)
            finally:
                app.agent.turns.finish(turn, "done")
        if change == "replace":
            gate.drop_waiting(key)
        if change == "new_data":
            await add_note(app, MAIN, "我还要带上相机")
        assert not gate.request("ingest", key, MAIN)
        return await s.summarize(owner, obs)

    ing.register_summarizer(during_run, sources=[MAIN])
    gate.release("slot0")
    await asyncio.wait_for(started.wait(), 3)
    if change == "cancel":
        s._running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await s._running
        await app.job_manager.registry.flush()
        assert s._gate_wake is s._running
    else:
        await settle(app)
    assert len(runs(app)) == 1 and gate.tickets[key].state == WAITING
    assert ing.pending(MAIN) == int(change in ("new_data", "yield", "cancel"))
    if change in ("renew", "replace", "new_data"):
        assert gate.tickets[key] is not old and gate.tickets[key].enq == old.enq
    assert consolidations == ([] if change in ("yield", "cancel") else [False])
    ing.register_summarizer(s.summarize, sources=[MAIN])
    gate.release("slot1")
    await settle(app)
    assert key not in gate.tickets and ing.pending() == 0
    assert len(runs(app)) == (2 if change in ("new_data", "yield", "cancel") else 1)


async def test_scheduled_outer_reconciles_even_sources_missing_from_pending_rows(app, monkeypatch):
    jm = app.job_manager
    fill_and_queue(app, SOURCES)
    await jm.registry.flush()
    jm._registry = Registry(app, boot_id="scheduled")
    jm._gate = gate = Admission(app)
    app_wiring.jobs(app)
    app.ingest.set_switches(MAIN, read_enabled=False)
    at_release = []
    release = gate.release

    def observe(key):
        if key == f"sched:{JOB}":
            at_release.append([t.key for t in gate.waiting()])
        release(key)

    monkeypatch.setattr(gate, "release", observe)
    rid = app.tasks.claim_run(JOB, "scheduled", due_at=app.tasks.get(JOB)["next_run_at"])
    assert rid is not None
    assert (await app.tasks.run(rid))["status"] == "succeeded"
    await jm.registry.flush()
    assert at_release == [[f"ingest:{MAIN}"]]
    assert app.ingest_summarizer._gate_wake is None
    assert [r["trigger"] for r in runs(app)] == ["scheduled"]
