# 唯一入口：并发占位、手动优先、接续迁移与对象还原。
# 运行：UV_OFFLINE=1 uv run pytest tests/test_single_entry.py -q。
# 依赖：本仓库 app / fake_llm 夹具，无外部服务。
import ast
import asyncio
import json
from pathlib import Path

import pytest

from pam.chat import user_input
from pam.model import concurrency
from pam.store.db import dumps, now
from pam.tasking.tasks import Scheduler
from pam.turn.turn_registry import Busy


@pytest.fixture
def one_slot(monkeypatch):
    """只给需要占满主聊天名额的用例固定单槽。"""
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 1)


async def test_concurrent_run_serializes_and_returns_own_result(app, monkeypatch, one_slot):
    started, release = asyncio.Event(), asyncio.Event()
    active = peak = 0
    seen = []

    async def turn(text, **kw):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        seen.append(text)
        if len(seen) == 1:
            started.set()
            await release.wait()
        active -= 1
        return {"status": "done", "text": text}

    monkeypatch.setattr(app.agent, "run_turn", turn)
    first = asyncio.create_task(user_input.run(app, "main", "one", via="cli"))
    await started.wait()
    second = asyncio.create_task(user_input.run(app, "main", "two", via="cli"))
    await asyncio.sleep(0)
    assert not second.done() and seen == ["one"]
    release.set()
    results = await asyncio.wait_for(asyncio.gather(first, second), 3)
    assert peak == 1 and [r["text"] for r in results] == ["one", "two"]


async def test_direct_turn_claims_before_first_await(app, monkeypatch, one_slot):
    entered, release = asyncio.Event(), asyncio.Event()
    original = app.agent._card_and_venue

    async def delayed(*args):
        entered.set()
        await release.wait()
        return await original(*args)

    monkeypatch.setattr(app.agent, "_card_and_venue", delayed)
    task = asyncio.create_task(app.agent.run_turn("first", session_id="main"))
    await entered.wait()
    with pytest.raises(Busy):
        await app.agent.run_turn("collision", session_id="main")
    release.set()
    await task
    assert not app.agent.busy("main")


async def test_background_turn_waits_in_user_queue(app, one_slot):
    from conftest import hold_turn

    blocker = asyncio.get_running_loop().create_future()
    holder = hold_turn(app.agent, "main", blocker)
    task = asyncio.create_task(app.agent.queue.submit("background", session_id="main", hidden_input=True, origin="handoff"))
    await asyncio.sleep(0)
    assert not task.done()
    row = app.db.one("SELECT * FROM hybrid_inputs WHERE session_id='main'")
    assert row["status"] == "queued" and json.loads(row["meta"])["hidden"]
    app.agent.turns.finish(holder, "done")
    app.agent.queue.open("main")
    assert (await asyncio.wait_for(task, 5))["status"] == "done"


async def test_run_steered_input_receives_the_current_turn_result(app, fake_llm, one_slot):
    from conftest import tool_call

    entered, release = asyncio.Event(), asyncio.Event()

    async def hook(messages):
        if not entered.is_set():
            entered.set()
            await release.wait()

    fake_llm.hook = hook
    fake_llm.push(tool_call("file.read", path="USER.md"), "combined result")
    first = asyncio.create_task(user_input.run(app, "main", "first", via="cli"))
    await entered.wait()
    # 满额时点选项仍并入当前回合，普通 CLI 插话会抢占后另开一轮。
    second = asyncio.create_task(user_input.run(app, "main", "extra", via="click", ref={"option_id": "extra"}, busy_mode="steer"))
    await asyncio.sleep(0)
    assert not second.done()
    release.set()
    a, b = await asyncio.wait_for(asyncio.gather(first, second), 5)
    assert a["text"] == b["text"] == "combined result"
    assert len([c for c in fake_llm.calls if c["role"] == "chat"]) == 2
    meta = json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (b["message_id"],))["meta"])
    assert meta["steer"]["state"] == "delivered"


async def test_manual_queues_ahead_of_claimed_automatic(app, monkeypatch):
    task = app.tasks.create("one", "do", "interval@1h")
    jid = task["job_id"]
    automatic = app.tasks.claim_run(jid, "scheduled", due_at=task["next_run_at"])
    assert app.tasks.running_run(jid) == automatic
    manual = app.tasks.claim_run(jid, "manual")
    assert manual and manual != automatic
    assert app.db.one("SELECT status FROM task_runs WHERE run_id=?", (manual,))["status"] == "queued"
    assert app.tasks.claim_run(jid, "scheduled", due_at=app.tasks.get(jid)["next_run_at"]) is None
    Scheduler(app, app.db, app.cfg, concurrency=1)
    blocker = await app.job_manager.resources.acquire("scheduled", "blocker-run")
    seen = []

    async def execute(task, trigger, rid, scheduled):
        seen.append(trigger)
        return trigger, None

    monkeypatch.setattr(app.tasks, "_execute", execute)
    auto_waiter = asyncio.create_task(app.tasks.run(automatic))
    manual_waiter = asyncio.create_task(app.tasks.run(manual))
    await asyncio.sleep(0)
    assert app.tasks.run_tasks.keys() >= {automatic, manual}
    assert not seen
    app.job_manager.resources.release(blocker)
    await asyncio.wait_for(asyncio.gather(auto_waiter, manual_waiter), 3)
    assert seen == ["manual", "scheduled"]


async def test_queued_stop_does_not_stop_running_sibling(app, monkeypatch):
    task = app.tasks.create("one", "do", "interval@1h")
    automatic = app.tasks.claim_run(task["job_id"], "scheduled", due_at=task["next_run_at"])
    manual = app.tasks.claim_run(task["job_id"], "manual")
    assert app.tasks.stop_run(manual)
    assert app.db.one("SELECT status FROM task_runs WHERE run_id=?", (automatic,))["status"] == "queued"
    assert app.db.one("SELECT status FROM task_runs WHERE run_id=?", (manual,))["status"] == "cancelled"


def test_stopping_queued_once_finishes_the_schedule(app):
    from datetime import datetime, timedelta

    when = (datetime.now(app.tasks.tz) + timedelta(days=1)).isoformat(timespec="minutes")
    task = app.tasks.create("once", "do", f"runonce@{when}")
    rid = app.tasks.claim_run(task["job_id"], "scheduled", due_at=task["next_run_at"])
    assert app.tasks.stop_run(rid)
    assert app.tasks.get(task["job_id"])["enabled"] == -1


def test_continuation_migration_is_atomic_and_idempotent(app):
    task = app.tasks.create("retry", "do", "interval@1h")
    jid = task["job_id"]
    parent = app.tasks.claim_run(jid, "scheduled", due_at=task["next_run_at"])
    with app.db.write() as c:
        c.execute("UPDATE task_runs SET status='failed' WHERE run_id=?", (parent,))
        c.execute("UPDATE tasks SET pending_trigger='retry',retry_count=1,next_run_at=123 WHERE job_id=?", (jid,))
    approved_task = app.tasks.create("approved", "do", "interval@1h")
    approved_parent = app.tasks.claim_run(approved_task["job_id"], "manual")
    sid = app.session_store.new_session("task", parent_id=approved_task["job_id"], context={"idem": {"run": approved_parent, "root": approved_parent}})
    with app.db.write() as c:
        c.execute("UPDATE task_runs SET status='succeeded' WHERE run_id=?", (approved_parent,))
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,created_at,job_id,later) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  ("old_approved", "message.use", "{}", "{}", "schedule", sid, "approved", now(), approved_task["job_id"],
                   dumps({"sid": sid, "parked_at": 1, "resumed": 2})))
    app.db.kv_del("tasks.continuations.v1")
    app.tasks._migrate_continuations()
    app.tasks._migrate_continuations()
    retries = app.db.all("SELECT * FROM task_runs WHERE continues_run_id=?", (parent,))
    assert len(retries) == 1 and retries[0]["status"] == "queued" and retries[0]["ready_at"] == 123
    assert retries[0]["root_run_id"] == parent and retries[0]["attempt"] == 2
    assert app.tasks.get(jid)["retry_count"] == 1
    approval = json.loads(app.db.one("SELECT later FROM approvals WHERE approval_id='old_approved'")["later"])
    continuation = app.db.one("SELECT * FROM task_runs WHERE run_id=?", (approval["continuation_id"],))
    assert continuation["continues_run_id"] == approved_parent and continuation["trigger"] == "approved"
    assert continuation["status"] == "queued" and app.tasks.running_run(approved_task["job_id"]) == continuation["run_id"]


def test_continuation_migration_skips_orphans_instead_of_blocking_startup(app):
    """0.4.1 daheng 宕机：旧版批准卡没记 run_id、会话里也找不回，迁移抛错让 Core 起不来。现在只跳过、照常写完成标记。"""
    orphan_task = app.tasks.create("orphan retry", "do", "interval@1h")
    with app.db.write() as c:
        c.execute("UPDATE tasks SET pending_trigger='retry',next_run_at=123 WHERE job_id=?", (orphan_task["job_id"],))
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,created_at,job_id,later) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  ("orphan_approved", "message.use", "{}", "{}", "schedule", "no_such_session", "approved", now(), orphan_task["job_id"],
                   dumps({"sid": "no_such_session", "parked_at": 1})))
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,created_at,job_id,later) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  ("dangling_run", "message.use", "{}", "{}", "schedule", "s", "approved", now(), orphan_task["job_id"],
                   dumps({"run_id": "run_gone", "parked_at": 1})))
    app.db.kv_del("tasks.continuations.v1")
    app.tasks._migrate_continuations()
    assert app.db.kv_get("tasks.continuations.v1")
    task = app.tasks.get(orphan_task["job_id"])
    assert task["pending_trigger"] is None and task["next_run_at"] != 123
    assert not app.db.all("SELECT 1 FROM task_runs WHERE job_id=? AND trigger='failed'", (orphan_task["job_id"],))
    for approval_id in ("orphan_approved", "dangling_run"):
        assert "continuation_id" not in json.loads(app.db.one("SELECT later FROM approvals WHERE approval_id=?", (approval_id,))["later"])


def test_continuation_migration_backfills_root_for_every_run(app):
    task = app.tasks.create("plain", "do", "interval@1h")
    runs = []
    for _ in range(3):
        run_id = app.tasks.claim_run(task["job_id"], "manual")
        with app.db.write() as c:
            c.execute("UPDATE task_runs SET status='succeeded' WHERE run_id=?", (run_id,))
        runs.append(run_id)
    with app.db.write() as c:
        c.execute("UPDATE task_runs SET root_run_id=NULL")
    app.db.kv_del("tasks.continuations.v1")
    app.tasks._migrate_continuations()
    for run_id in runs:
        assert app.db.one("SELECT root_run_id FROM task_runs WHERE run_id=?", (run_id,))["root_run_id"] == run_id


def test_recovery_counts_retry_and_keeps_explicit_chain(app):
    task = app.tasks.create("retry", "do", "interval@1h")
    parent = app.tasks.claim_run(task["job_id"], "manual")
    with app.db.write() as c:
        c.execute("UPDATE task_runs SET status='running' WHERE run_id=?", (parent,))
    assert app.tasks.recover() == 1
    row = app.db.one("SELECT * FROM task_runs WHERE continues_run_id=?", (parent,))
    assert row["root_run_id"] == parent and row["attempt"] == 2 and row["trigger"] == "interrupted"
    assert app.tasks.get(task["job_id"])["retry_count"] == 1
    assert app.tasks.recover() == 0
    assert app.tasks.add_continuation(parent, "interrupted", ready_at=now()) == row["run_id"]


def test_recovery_and_failure_share_the_retry_limit(app):
    task = app.tasks.create("bounded", "do", "interval@1h")
    parent = app.tasks.claim_run(task["job_id"], "scheduled", due_at=task["next_run_at"])
    for attempt in range(1, 4):
        with app.db.write() as c:
            c.execute("UPDATE task_runs SET status='running' WHERE run_id=?", (parent,))
        app.tasks.recover()
        child = app.db.one("SELECT * FROM task_runs WHERE continues_run_id=?", (parent,))
        if attempt < 3:
            assert child["attempt"] == attempt + 1
            parent = child["run_id"]
        else:
            assert child is None


async def test_approved_continuation_owns_task_slot(app, monkeypatch):
    Scheduler(app, app.db, app.cfg, concurrency=2)
    task = app.tasks.create("approved", "do", "interval@1h")
    parent = app.tasks.claim_run(task["job_id"], "manual")
    with app.db.write() as c:
        c.execute("UPDATE task_runs SET status='succeeded' WHERE run_id=?", (parent,))
    child = app.tasks.add_continuation(parent, "approved", ready_at=now())
    entered, release = asyncio.Event(), asyncio.Event()

    async def execute(*args):
        entered.set()
        await release.wait()
        return "done", None

    monkeypatch.setattr(app.tasks, "_execute", execute)
    running = asyncio.create_task(app.tasks.run(child))
    await entered.wait()
    assert app.tasks.claim_run(task["job_id"], "manual") is None
    assert app.job_manager.resources.has_room("scheduled")  # 两个执行位只占了一个，但同一任务仍不能并发。
    release.set()
    assert (await running)["status"] == "succeeded"


async def test_deleting_queued_message_finishes_result_waiter(app, one_slot):
    from conftest import hold_turn

    blocker = asyncio.get_running_loop().create_future()
    holder = hold_turn(app.agent, "main", blocker)
    waiting = asyncio.create_task(user_input.run(app, "main", "queued", via="cli"))
    await asyncio.sleep(0)
    mid = next(iter(app.agent.queue.waiting_ids("main")))
    app.agent.queue.drop_input(mid)
    assert (await asyncio.wait_for(waiting, 2))["status"] == "cancelled"
    app.agent.turns.finish(holder, "cancelled")


async def test_phone_revival_keeps_params_and_context(app, monkeypatch):
    from pam.phone import phone_tasks, phone_use

    monkeypatch.setattr(phone_use, "_enlist", lambda *a: None)
    monkeypatch.setattr(phone_use, "_limit", lambda *a: None)
    monkeypatch.setattr(phone_use, "main_only_app", lambda limit, hint: hint == "WeChat")
    monkeypatch.setattr(phone_use.phone_card, "relink", lambda *a: None)
    params = {"goal": "read", "readonly": True, "constraints": ["never buy"], "app_hint": "WeChat", "_tier": 2,
              "_context": {"job_id": "job", "unattended": True}, "_runtime": {"message_id": "msg"}}
    phone_tasks.record(app, "prun_test", "phone", "main", "schedule", "read", "WeChat", params=params)
    row = app.db.one("SELECT * FROM phone_runs WHERE run_id='prun_test'")
    row["token"] = "token"
    try:
        queued = phone_use._revive(app, row, phone_use.QUEUED)
        adopted = phone_use._revive(app, row, phone_use.RUNNING)
        assert queued.params == adopted.params
        assert adopted.params["readonly"] and adopted.params["constraints"] == ["never buy"]
        assert adopted.main_only and adopted.ctx.job_id == "job" and adopted.ctx.unattended
        assert adopted.tier == 2 and adopted.message_id == "msg"
    finally:
        phone_use.RUNS.pop("q:prun_test", None)
        phone_use.RUNS.pop("token", None)


def test_browser_restores_identity_and_constraints(app):
    from pam.browser.manager import BrowserManager

    mgr = app._mk(BrowserManager)
    entry = mgr._new_entry("main", "browser", owner_kind="cron", origin="schedule", started_by="user",
                           unattended=True, profile="default", target="cloud", device_id=None)
    restored = mgr._entry_of(app.db.one("SELECT * FROM browser_windows WHERE task_id=?", (entry.task.task_id,)))
    assert restored.task.started_by == "user" and restored.unattended
    assert restored.origin == "schedule" and restored.task.task_id == entry.task.task_id


async def test_workflow_step_uses_start_and_persisted_context(app, monkeypatch):
    calls = []
    original = app.subagents._start

    def start(aid, *args, **kwargs):
        row = app.db.one("SELECT * FROM subagents WHERE agent_id=?", (aid,))
        calls.append(row)
        return original(aid, *args, **kwargs)

    monkeypatch.setattr(app.subagents, "_start", start)
    result = await app.subagents.run_step("main", "say hello", "step", run_id="workflow")
    assert result["status"] == "succeeded" and len(calls) == 1
    assert app.db.one("SELECT delivered FROM subagents WHERE agent_id=?", (calls[0]["agent_id"],))["delivered"] == 1


def test_start_keywords_have_one_owner():
    root = Path(__file__).resolve().parents[1] / "src" / "pam"
    rules = {
        "INSERT INTO task_runs": {("tasking/tasks.py", "claim_run")},
    }
    for path in root.rglob("*.py"):
        source = path.read_text()
        if not any(keyword in source for keyword in rules):
            continue
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant):
                continue
            text = str(node.value)
            for keyword, owners in rules.items():
                if keyword not in text:
                    continue
                functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.lineno <= node.lineno <= n.end_lineno]
                owner = min(functions, key=lambda n: n.end_lineno - n.lineno).name
                assert (path.relative_to(root).as_posix(), owner) in owners
    for file, constructor, owner in [("phone/phone_use.py", "Run", "_revive"), ("browser/manager.py", "Entry", "_entry_of"),
                                      ("browser/manager.py", "BrowserTask", "_entry_of")]:
        tree = ast.parse((root / file).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == constructor:
                functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.lineno <= node.lineno <= n.end_lineno]
                assert min(functions, key=lambda n: n.end_lineno - n.lineno).name == owner
    web = (root.parents[2] / "web/src/lib/chat.ts").read_text()
    send = web.index("async send(")
    resend = web.index("async resend(", send)
    retry = web.index("async queueRetry(", resend)
    end = web.index("async queueSendNow(", retry)
    assert "private async enqueue(" not in web
    assert web[send:resend].count("const params:") == 1
    assert "const params:" not in web[resend:end]
    assert "this.send(" in web[resend:retry] and "this.send(" in web[retry:end]
