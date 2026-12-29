"""0.6.4.2 W2 gates / proactive / ingest regression coverage (targeted, no external network)."""
from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from pam.base.tool_api import ALLOW_ALL, ToolContext
from pam.conf.config import ModelResource
from pam.entry import participant_http
from pam.guard import credentials
from pam.jobs import admission
from pam.model import model_gate as mg
from pam.store.db import now
from pam.team import participant as participant_store


# ---------- Issue 1: capacity / delegated hard cap / release wake / cooldown retry ----------
def _gate(app, monkeypatch, n=4, shared=2):
    from pam.model import concurrency

    monkeypatch.setattr(concurrency, "n_of", lambda a: n)
    monkeypatch.setattr(concurrency, "main_backend", lambda a: object())
    app.compute_share.shared_cap = shared
    gate = app.job_manager.gate
    gate.tickets.clear()
    gate._swept = float("inf")
    return gate


def test_capacity_restores_max_factor_and_delegated_respects_total_cap(app, monkeypatch):
    gate = _gate(app, monkeypatch, n=4, shared=2)
    cap = gate.capacity()
    assert (cap.best_own, cap.max_concurrency, cap.total_cap) == (2, 4, 8)
    for i in range(8):
        assert gate.request("loop", f"t{i}", f"t{i}", rank="routine") is True
    assert gate.request("scheduled", "remind", "提醒", rank="delegated") is False  # 交办也不能越过总在办硬上限
    assert gate.tickets["remind"].state == admission.WAITING and gate.tickets["remind"].reason == "full"
    gate.release("t0")
    assert gate.request("scheduled", "remind", "提醒", rank="delegated") is True and gate.in_flight() == 8
    # 小容量：best=2/friends=1 → best_own 1 → 最大并发 2（不被压扁到 1）→ 总上限 4
    gate2 = _gate(app, monkeypatch, n=2, shared=1)
    assert gate2.capacity().max_concurrency == 2 and gate2.capacity().total_cap == 4
    assert gate2.background_max() == 2


async def test_model_gate_release_notifies_admission_and_threadsafe_notify(app, monkeypatch):
    gate = app.job_manager.gate
    gate.tickets.clear()
    g = mg.ModelGate()
    gate.mgate = g
    monkeypatch.setattr(app.llm, "gate", g, raising=False)
    gate.attach()
    p = SimpleNamespace(name="p", concurrency=4, sign=None, user=False, base_url="", pref_concurrency=None,
                        auto_concurrency=None, engine_gpus=None)
    ln = g.lane(p)
    e = mg.Entry(mg.IDLE, owner=None, friend=False, lane=ln, clk=lambda: 0.0)
    ln.inflight.append(e)
    gate.tickets["wait1"] = admission.Ticket("loop", "wait1", "w", admission.ROUTINE, admission.WAITING, 1.0)
    woke = []
    gate.on_free(lambda: woke.append(1), ("loop",))
    g.release(p, e)
    assert woke == [1]
    # 后台线程里 _notify 不能直接跨线程 Event.set：必须回事件循环线程执行
    gate._wake.clear()
    main = threading.get_ident()
    seen = []
    gate.on_free(lambda: seen.append(threading.get_ident()), ("loop",))
    gate._loop = asyncio.get_running_loop()

    def worker():
        gate._notify()

    await asyncio.to_thread(worker)
    for _ in range(50):
        if gate._wake.is_set() and seen:
            break
        await asyncio.sleep(0.01)
    assert gate._wake.is_set() and seen and seen[-1] == main


async def test_user_turn_done_schedules_cooldown_tick(app, monkeypatch):
    gate = app.job_manager.gate
    gate.tickets.clear()
    fired = asyncio.Event()

    async def fake_tick(*a, **k):
        fired.set()
        return 0

    monkeypatch.setattr(app.loops, "tick", fake_tick)
    monkeypatch.setattr(app.background, "recent_user", lambda within: True)
    real_policy = admission.design.policy
    monkeypatch.setattr(admission.design, "policy", lambda domain: {"background.yield_recent_s": 0.02} if domain == "goals" else real_policy(domain))
    gate.user_turn_done()
    await asyncio.wait_for(fired.wait(), 1.0)
    # 不在冷却期内不挂延迟 tick
    fired.clear()
    monkeypatch.setattr(app.background, "recent_user", lambda within: False)
    gate.user_turn_done()
    await asyncio.sleep(0.08)
    assert not fired.is_set()


# ---------- Issue 2: explicit_resource cap / lease recheck/cancel/deadline / request_id ----------
def test_explicit_resource_accepts_full_range():
    for cap in (1, 64, 65, 4096):
        p = SimpleNamespace(resource=ModelResource("r", cap))
        assert mg.explicit_resource(p) is not None
    for cap in (0, 4097, True, "64"):
        p = SimpleNamespace(resource=ModelResource("r", cap))
        assert mg.explicit_resource(p) is None


class _LeaseMgr:
    def __init__(self, *, ttl=30.0, gate_event=None, grants=None):
        self.manages = lambda rid: True
        self.ttl = ttl
        self.gate_event = gate_event
        self.grants = list(grants or [])
        self.owner_tasks = []
        self.released = []
        self.calls = 0

    async def acquire(self, resource_id, owner_task, attempt):
        self.calls += 1
        self.owner_tasks.append(owner_task)
        if self.gate_event is not None:
            await self.gate_event.wait()
        if self.grants:
            grant = self.grants.pop(0)
        else:
            grant = mg.ResourceLeaseGrant(resource_id, f"lease{self.calls}", "core", owner_task, attempt, self.ttl, False)
        return grant

    async def release(self, grant):
        self.released.append(grant)
        return True


def _res_prov(name="p", cap=1):
    p = SimpleNamespace(name=name, concurrency=cap, sign=None, user=False, base_url=f"http://{name}.local/v1",
                        pref_concurrency=None, auto_concurrency=None, engine_gpus=None)
    p.resource = ModelResource(f"res-{name}", cap)
    return p


async def test_lease_deadline_releases_granted_lease(monkeypatch):
    monkeypatch.setattr(mg, "pol", lambda k, d: {"poll_s": 0.01}.get(k, d))
    g = mg.ModelGate()
    mgr = _LeaseMgr(ttl=-1.0)
    g.resource_leases = mgr
    p = _res_prov()
    with pytest.raises(mg.ResourceLeaseUnavailable):
        await g.acquire(p, mg.IDLE)
    assert len(mgr.released) == 1  # 过期不能在 finally 漏还租约


async def test_lease_recheck_after_acquire_returns_lease_when_lane_changed(monkeypatch):
    monkeypatch.setattr(mg, "pol", lambda k, d: {"poll_s": 0.01}.get(k, d))
    g = mg.ModelGate()
    go = asyncio.Event()
    mgr = _LeaseMgr(ttl=30.0, gate_event=go)
    g.resource_leases = mgr
    p = _res_prov(cap=1)
    task = asyncio.create_task(g.acquire(p, mg.IDLE))
    await asyncio.sleep(0.03)
    ln = g.lane(p)
    blocker = mg.Entry(mg.USER, lane=ln, clk=lambda: 0.0)
    ln.inflight.append(blocker)  # 等租约期间名额被占：拿到的租约必须还掉重排
    go.set()
    await asyncio.sleep(0.05)
    assert mgr.released  # 第一次授予的租约被释放
    ln.inflight.remove(blocker)
    ln.wake()
    mk = await asyncio.wait_for(task, 1.0)
    assert mk.lane is ln and len(mgr.released) >= 1


async def test_acquire_cancel_releases_late_granted_lease(monkeypatch):
    monkeypatch.setattr(mg, "pol", lambda k, d: {"poll_s": 0.01}.get(k, d))
    g = mg.ModelGate()
    go = asyncio.Event()
    mgr = _LeaseMgr(ttl=30.0, gate_event=go)
    g.resource_leases = mgr
    p = _res_prov(cap=1)
    task = asyncio.create_task(g.acquire(p, mg.IDLE))
    await asyncio.sleep(0.03)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    go.set()
    for _ in range(50):
        if mgr.released:
            break
        await asyncio.sleep(0.01)
    assert mgr.released  # 取消后才授予的租约由 drop_late_lease 还掉


@pytest.mark.parametrize("when", ["call", "keeper", "release", "released", "error", "normal"])
async def test_lease_cleanup_always_returns_local_slot(when):
    gate = mg.ModelGate()
    mgr = gate.resource_leases = _LeaseMgr()
    p = _res_prov()
    pause = asyncio.Event()

    async def barrier():
        pause.set()
        await asyncio.Event().wait()

    async def call():
        if when == "call":
            await barrier()
        return "ok"

    async def keep(entry, task):
        try:
            await asyncio.Event().wait()
        finally:
            await barrier()

    async def release(grant):
        if when == "release":
            await barrier()
        mgr.released.append(grant)
        if when == "released":
            await barrier()
        if when == "error":
            raise RuntimeError("release failed")
        return True

    with pytest.MonkeyPatch.context() as patch:
        if when == "keeper":
            patch.setattr(gate, "_keep_resource_lease", keep)
        patch.setattr(mgr, "release", release)
        task = asyncio.create_task(gate.run(p, call, prio=mg.USER))
        if when == "normal":
            assert await task == "ok"
        elif when == "error":
            with pytest.raises(RuntimeError, match="release failed"):
                await task
        else:
            await asyncio.wait_for(pause.wait(), 1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    assert gate.total() == 0 and gate._hard_ok(gate.lane(p))
    if when != "release":
        assert len(mgr.released) == 1
    assert await asyncio.wait_for(gate.run(p, lambda: asyncio.sleep(0, result="next")), 1) == "next"


async def test_redo_uses_fresh_request_id(monkeypatch):
    monkeypatch.setattr(mg, "pol", lambda k, d: {"poll_s": 0.01, "max_redo": 2}.get(k, d))
    g = mg.ModelGate()
    mgr = _LeaseMgr(ttl=30.0)
    g.resource_leases = mgr
    p = _res_prov(cap=1)
    started = asyncio.Event()
    calls = {"n": 0}

    async def call():
        calls["n"] += 1
        started.set()
        await asyncio.sleep(5)
        return "ok"

    low = asyncio.create_task(g.run(p, call, prio=mg.IDLE))
    await asyncio.wait_for(started.wait(), 1.0)
    high = asyncio.create_task(g.run(p, lambda: asyncio.sleep(0, result="hi"), prio=mg.USER))
    await asyncio.sleep(0.05)
    low.cancel()
    high.cancel()
    await asyncio.gather(low, high, return_exceptions=True)
    assert len(set(mgr.owner_tasks)) == len(mgr.owner_tasks)  # 每次重排都是新 request_id，不会撞上旧租约 ALREADY_ACTIVE


# ---------- Issue 3: ingest missing_table / forget state / summarize alive+stable id ----------
def test_ingest_missing_table_import_and_state_cleanup(app):
    from pam.ingest import missing_table as imported_missing_table
    from pam import ingest as ingest_mod

    assert ingest_mod.missing_table is imported_missing_table
    app.modules.set("ingest", True)
    app.modules.set("agent_ingest", True)
    app.ingest.register_source("agent.codex", platform="core", origin_kind="agent_runtime")
    st = {"cwd": "/secret/proj", "branch": "secret-branch", "pending": [{"text": "x"}], "privacy_files": ["/p/a"],
          "title": "标题", "files": ["x"], "turns": 2, "tools": {"read": 1}, "sid": "keep"}
    with app.agent_db.write() as c:
        c.execute("INSERT INTO agent_ingest_files(path,source_id,agent,size,mtime,offset,state,closed,observations,seen_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  ("/tmp/a.jsonl", "codex", "codex", 1, 2.0, 3, json.dumps(st), 1, 5, 7.0, 8.0))
    app.ingest.reset_imports_agent()
    got = json.loads(app.agent_db.one("SELECT state FROM agent_ingest_files")["state"])
    assert got["pending"] == [] and got["privacy_files"] == [] and got["cwd"] == "" and got["branch"] == ""
    assert got["title"] == "" and got["sid"] == "keep"


async def test_agent_summary_not_resurrected_and_stable_id(app, monkeypatch):
    app.modules.set("ingest", True)
    app.modules.set("agent_ingest", True)
    app.ingest.register_source("agent.codex", platform="core", origin_kind="agent_runtime")
    app.ingest.put_observations("agent.codex", [
        {"kind": "agent.intent", "text": "观察一", "dedup_key": "a"},
        {"kind": "agent.intent", "text": "观察二", "dedup_key": "b"},
    ])
    rows = app.agent_db.all("SELECT o.*, b.text FROM agent_observations o JOIN agent_observation_bodies b ON b.obs_id=o.id ORDER BY o.id")
    ids = [r["id"] for r in rows]
    spec_a = [{"text": "摘要一", "refs": ids, "kind": "agent.intent"}]
    spec_b = [{"text": "摘要一改写", "refs": list(reversed(ids)), "kind": "agent.intent"}]
    n1, p1 = app.ingest._write_items("agent_runtime:agent.codex", rows, spec_a, lambda t: False, source="agent.codex")
    with app.agent_db.write() as c:
        c.execute("UPDATE agent_observations SET summarized_at=NULL")
    n2, p2 = app.ingest._write_items("agent_runtime:agent.codex", rows, spec_b, lambda t: False, source="agent.codex")
    assert n1 == 1 and n2 == 0 and p1 == 2 and p2 == 2
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_items")["n"] == 1  # 输出次序 / refs 次序漂移不重复，也不依赖 si
    item_id = app.db.one("SELECT item_id FROM memory_items")["item_id"]

    # 写回期间观察被遗忘：写回复核 / 提交后复核应撤回 memory_item，不能复活已遗忘内容
    with app.agent_db.write() as c:
        c.execute("UPDATE agent_observations SET summarized_at=NULL")
    with app.db.write() as c:
        c.execute("DELETE FROM memory_items")
    real_put = app.memory.item_put

    def put_then_forget(vals, c=None):
        real_put(vals, c=c)
        with app.agent_db.write() as ac:
            ac.execute("DELETE FROM agent_observations WHERE source='agent.codex'")

    monkeypatch.setattr(app.memory, "item_put", put_then_forget)
    n3, p3 = app.ingest._write_items("agent_runtime:agent.codex", rows, spec_b, lambda t: False, source="agent.codex")
    assert n3 == 0 and p3 == 0
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_items WHERE item_id=?", (item_id,))["n"] == 0


async def test_ingest_nested_gate_skips_inner_ticket(app, monkeypatch):
    app.ingest.register_source("android.sms", platform="android", origin_kind="message")
    app.ingest.put_observations("android.sms", [{"kind": "sms", "text": "验证码已到", "dedup_key": "nested"}])
    called = []

    async def summarize(app_, obs):
        called.append(len(obs))
        return []

    app.ingest.register_summarizer(summarize, sources=["android.sms"])
    gate = app.job_manager.gate
    gate.tickets.clear()
    seen = []
    real_request = gate.request

    def record(kind, key, *a, **k):
        seen.append((kind, key))
        return real_request(kind, key, *a, **k)

    monkeypatch.setattr(gate, "request", record)
    with mg.task_scope("sched:heartbeat-ingest-summarize"):
        await app.ingest.observations_to_items()
    assert called == [1]
    assert not any(key.startswith("ingest:") for _, key in seen)


# ---------- Issue 4: Tasks.run doesn't hold gate while waiting slot; migration chain; MCP approval ----------
async def test_tasks_run_does_not_hold_gate_while_waiting_slot(app, monkeypatch):
    app.tasks.ensure_builtin()
    jid = "heartbeat-memory"

    async def execute(*a, **k):
        return "ok", None

    monkeypatch.setattr(app.tasks, "_execute", execute)
    release_slot = asyncio.Event()
    entered = asyncio.Event()

    class FakeSlot:
        resource_id = "scheduled"

        async def acquire(self):
            entered.set()
            await release_slot.wait()

        def release(self):
            pass

    monkeypatch.setattr(app.tasks, "slot_for", lambda task, rid: FakeSlot())
    rid = app.tasks.claim_run(jid, "manual")
    assert rid
    gate = app.job_manager.gate
    gkey = f"sched:{jid}"
    run_task = asyncio.create_task(app.tasks.run(rid))
    try:
        await asyncio.wait_for(entered.wait(), 1.0)
        await asyncio.sleep(0.05)
        assert gkey not in gate.tickets  # 等执行位时不能先占着准入票
        release_slot.set()
        out = await asyncio.wait_for(run_task, 3.0)
        assert out["status"] != "queued"
    finally:
        release_slot.set()
        if not run_task.done():
            run_task.cancel()
        await asyncio.gather(run_task, return_exceptions=True)


def test_automation_migration_keeps_interrupted_and_approved_chains(app):
    from pam.tasking.tasks import AUTOMATION_MIGRATION_KEY

    app.db.kv_del(AUTOMATION_MIGRATION_KEY)
    task = app.tasks.create("链任务", "做", "interval@1h")
    jid = task["job_id"]
    with app.db.write() as c:
        for rid, trig, st, at in (("r_sched", "scheduled", "failed", 1000.0), ("r_int", "interrupted", "queued", 1010.0),
                                  ("r_appr", "approved", "queued", 1020.0), ("r_retry", "retry", "queued", 1030.0),
                                  ("r_manual", "manual", "succeeded", 1040.0)):
            c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,attempt,started_at) VALUES(?,?,?,?,?,?)",
                      (rid, jid, trig, st, 1, at))
    assert app.tasks._migrate_automation_v1() is True
    rows = {r["run_id"]: r for r in app.db.all("SELECT * FROM task_runs")}
    assert rows["r_sched"]["root_run_id"] == "r_sched"
    for rid, parent in (("r_int", "r_sched"), ("r_appr", "r_int"), ("r_retry", "r_appr")):
        assert rows[rid]["continues_run_id"] == parent and rows[rid]["root_run_id"] == "r_sched"
    assert rows["r_manual"]["root_run_id"] == "r_manual"


async def test_builtin_free_readonly_mcp_is_not_approval_ask(tmp_path):
    from pam.mcp_tools import McpState, register_mcp_tools
    from pam.tools import ToolRegistry

    (tmp_path / "mcp_servers.toml").write_text('''
[servers.fli]
transport = "stdio"
command = "echo"
catalog = "fli"

[servers.external]
transport = "stdio"
command = "echo"
''')
    app = SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path), mcp=McpState())
    client = SimpleNamespace(
        start=lambda: asyncio.sleep(0),
        list_tools=lambda: asyncio.sleep(0, result=[{"name": "search_flights", "description": "flights", "inputSchema": {"type": "object"}, "readOnlyHint": True},
                                                    {"name": "run_query", "description": "q", "inputSchema": {"type": "object"}}]),
        call_tool=lambda n, a: asyncio.sleep(0, result={}),
        stop=lambda: asyncio.sleep(0),
    )
    reg = ToolRegistry()
    with patch("pam.mcp_tools.MCPClient", return_value=client):
        assert await register_mcp_tools(reg, app) == ["fli", "external"]
    assert reg.get("mcp.fli.search_flights").approval == "never"
    assert reg.get("mcp.fli.run_query").approval == "never"
    assert reg.get("mcp.external.search_flights").approval == "ask"


# ---------- Issue 5: phone auth / readonly prompts / recover ----------
async def test_goal_loop_schedule_authorizes_phone_run(app):
    from pam.phone import phone_use

    g = app.goals.create("目标下单", source="user_goal")
    with app.db.write() as c:
        c.execute("UPDATE goals SET loop='active', status='active' WHERE goal_id=?", (g["goal_id"],))
    ctx = ToolContext(session_id="main", origin="schedule", goal_id=g["goal_id"], turn_id="turn_1", allow=ALLOW_ALL)
    assert phone_use._authorization(app, ctx, {"action": "run", "goal": "去美团买水"}) is None
    # 系统目标 / 非活跃目标仍 fail closed
    sysg = app.goals.create_preset("系统目标", "sys", "preset_x", {})
    with app.db.write() as c:
        c.execute("UPDATE goals SET loop='active', status='active' WHERE goal_id=?", (sysg,))
    ctx2 = ToolContext(session_id="main", origin="schedule", goal_id=sysg, turn_id="turn_2", allow=ALLOW_ALL)
    assert phone_use._authorization(app, ctx2, {"action": "run", "goal": "买水"}) is not None


async def test_phone_recover_outcome_unknown_allows_retry(app, monkeypatch):
    from pam.base.outcome import OutcomeUnknown
    from pam.phone import phone_use

    phone_use._SEEN_NODES.discard("n-retry")
    phone_use._RECOVERING.discard("n-retry")
    calls = []

    async def recover(app_, node, names=None):
        calls.append(node)
        if len(calls) == 1:
            raise OutcomeUnknown("unknown", "status timeout")

    monkeypatch.setattr(phone_use, "recover", recover)
    await phone_use._recover_bg(app, "n-retry", {"phone.task.status"}, mark_seen=True)
    assert "n-retry" not in phone_use._SEEN_NODES
    await phone_use._recover_bg(app, "n-retry", {"phone.task.status"}, mark_seen=True)
    assert calls == ["n-retry", "n-retry"] and "n-retry" in phone_use._SEEN_NODES
    phone_use._SEEN_NODES.discard("n-retry")


def test_phone_prompts_require_structured_readonly():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "src" / "pam" / "prompts" / "blocks"
    for rel in ("venue/phone_ready.md", "shared/phone_routing.md", "shared/phone_routing_detached.md"):
        text = (root / rel).read_text()
        assert "readonly=true" in text, rel


# ---------- Issue 6: strong-context credential masking / vault spread ----------
def test_strong_context_path_slug_masked_and_spread(app):
    for raw, secret in (
        ("DB_PASSWORD=correct-horse-battery-staple", "correct-horse-battery-staple"),
        ("API_KEY=/AbCdEfGhIjKlMnOp", "/AbCdEfGhIjKlMnOp"),
        ("WEBHOOK_SECRET_URL=https://hooks.example.test/a", "https://hooks.example.test/a"),
        ("CLIENT_SECRET_ENDPOINT=https://api.example.test/b", "https://api.example.test/b"),
    ):
        out = credentials.redact_secrets(raw)
        assert secret not in out and "[已隐去]" in out, (raw, out)
    # 强上下文认出的路径样式值再次单独出现也要遮住（不能被路径/slug 过滤器跳过）
    value = "correct-horse-battery-staple"
    first = app.redactor.redact(f"DB_PASSWORD={value}")
    assert value not in first
    second = app.redactor.redact(f"后来他又贴了一次 {value} 给我")
    assert value not in second
    # 普通路径 / 非密钥尾节不被误判
    for plain in ("secret_path=/Users/me/proj", "key_file=guard/x.py", "api_key_env=OPENAI_API_KEY"):
        assert credentials.secret_spans(plain) == []


# ---------- Issue 7: housekeep single flight / self_goals / feeds cancel / events nonblocking / participant ----------
def test_housekeep_single_flight_and_work_update_marks_queue(app):
    ex = app.proactive_exits
    assert ex._housekeep_lock.acquire(blocking=False)
    try:
        assert ex.housekeep() == {}
    finally:
        ex._housekeep_lock.release()
    w = app.proactive.enqueue_work({"kind": "material", "key": "gate:wq", "origin": "upload", "title": "t"}, [], {"topic": "t", "title": "t"})
    app.proactive_work._maybe_queued = False
    app.proactive.work_update(w["work_id"], status="queued")
    assert app.proactive_work._maybe_queued is True


async def test_feed_gen_cancel_resets_seed_to_todo(app):
    from pam.feeds.feed_gen import FeedGen

    with app.db.write() as c:
        c.execute("INSERT INTO harvest_items(item_id,source,url,title,summary,fetched_at,seed_kind,seed_state) "
                  "VALUES('hv_cancel','s','https://x.example','t','s',?, 'explainer','todo')", (now(),))
    gen = FeedGen(app.feed_stream)
    started = asyncio.Event()

    async def slow(wf, seeds):
        started.set()
        await asyncio.sleep(30)

    gen._run = slow
    task = asyncio.create_task(gen.run(None))
    await asyncio.wait_for(started.wait(), 1.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert app.db.one("SELECT seed_state FROM harvest_items WHERE item_id='hv_cancel'")["seed_state"] == "todo"


async def test_events_emit_does_not_block_loop_on_write_lock(app):
    app.bus.subscribe()
    seen = []
    app.bus.observe(lambda ev: seen.append(ev) if ev.get("event") == "feed.updated" and ev.get("payload", {}).get("nb") else None)
    loop = asyncio.get_running_loop()
    locked, release = asyncio.Event(), threading.Event()

    def hold():
        with app.db.write():
            loop.call_soon_threadsafe(locked.set)
            release.wait(5)

    holder = asyncio.create_task(asyncio.to_thread(hold))
    try:
        await asyncio.wait_for(locked.wait(), 2.0)
        t0 = loop.time()
        ev = app.bus.emit("feed.updated", {"nb": 1})
        assert loop.time() - t0 < 0.2 and ev.get("pending") is True
    finally:
        release.set()
        await asyncio.wait_for(holder, 3.0)
    for _ in range(100):
        if ev.get("seq") is not None and seen:
            break
        await asyncio.sleep(0.01)
    assert ev["seq"] is not None and seen and seen[0]["seq"] == ev["seq"]


async def test_participant_inline_csp_and_hybrid_forward_with_app(app):
    participant_store.ensure_schema(app.db)
    app.session_store.new_session(kind="side", title="分享会话", session_id="sess-v0642-w2", notify=False)
    app.agent.queue._hold_queue = lambda sid: True
    wa = web.Application()
    participant_http.add_routes(wa.router, app)
    client = TestClient(TestServer(wa))
    await client.start_server()
    try:
        owner = app.auth.login("owner-w2", "web", "Owner")["access_token"]
        r = await client.post("/v1/participant/invite", json={"session_id": "sess-v0642-w2"}, headers={"Authorization": f"Bearer {owner}"})
        inv = json.loads(await r.text())
        r = await client.post("/v1/participant/redeem", json={"invite_token": inv["token"], "display_name": "访客"})
        guest = json.loads(await r.text())
        ptok = guest["participant_token"]
        # inline=1 的 HTML 附件带 sandbox CSP
        file_id = "upl_w2_html"
        body = b"<html><body>hi</body></html>"
        rel = "uploads/w2.html"
        pth = app.ws.path(rel)
        pth.parent.mkdir(parents=True, exist_ok=True)
        pth.write_bytes(body)
        app.uploads.put({"file_id": file_id, "session_id": "sess-v0642-w2", "name": "x.html", "mime": "text/html",
                         "size": len(body), "path": rel, "created_at": 100.0, "scope": "session"})
        app.session_store.add_message("sess-v0642-w2", "user", "", message_id="msg_w2_att", meta={"attachments": [{"file_id": file_id}]},
                                      created_at=now())
        r = await client.get(f"/v1/participant/files/{file_id}?inline=1", headers={"Authorization": f"Bearer {ptok}"})
        assert r.status == 200 and "sandbox" in r.headers.get("Content-Security-Policy", "")
        # 混合模式：会话归另一个持有者时转发，不在本地落消息
        forwarded = []

        class FakeHybrid:
            enabled = True

            async def handle_chat(self, params, conn, rpc):
                forwarded.append(params)
                return {"message_id": "m_remote", "session_id": params["session_id"]}

        app.hybrid = FakeHybrid()
        before = app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id='sess-v0642-w2'")["n"]
        r = await client.post("/v1/participant/messages", json={"text": "转发过去", "client_message_id": "w2-forward-1"},
                              headers={"Authorization": f"Bearer {ptok}"})
        out = json.loads(await r.text())
        assert r.status == 200 and out["message_id"] == "m_remote" and forwarded and forwarded[0]["text"] == "转发过去"
        assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE session_id='sess-v0642-w2'")["n"] == before
    finally:
        await client.close()
