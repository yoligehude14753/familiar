# T-025：子任务 / 工作流的时限只算真正在跑的时间（排队、等批卡、等派出的下一层停表），排队太久和做太久分开交回；
# 子任务名额满了排队不报错、给出排在第几；运行中心看得出在排队。
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json

import pytest

from conftest import ui_rows
from pam.base import design
from pam.model import model_gate
from pam.jobs import run_center, run_clock
from pam.jobs.run_clock import (CLOCK, FINISHED, RUNNING, WAITING_APPROVAL, WAITING_CHILD, WAITING_RESOURCE, Overdue, RunClock,
                                 run_child, waiting_approval, waiting_resource, within)
from pam.base.tool_api import Tool, ToolContext
from conftest import tool_call
from test_sentinel import policy, wait_pending


def _policy(text):
    d = design.design_dir() / "policies"
    d.mkdir(parents=True, exist_ok=True)
    (d / "subagent.toml").write_text(text + "\n", encoding="utf-8")


class FakeMono:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def mono(monkeypatch):
    m = FakeMono()
    monkeypatch.setattr(run_clock.time, "monotonic", m)
    return m


def test_waiting_resource_and_approval_are_not_execution_time(mono):
    c = RunClock()
    mono.t += 10
    with c.waiting(WAITING_RESOURCE):
        assert c.state() == WAITING_RESOURCE
        mono.t += 100
    with c.waiting(WAITING_APPROVAL):
        assert c.state() == WAITING_APPROVAL
        mono.t += 50
    mono.t += 5
    assert c.state() == RUNNING
    assert c.active() == pytest.approx(15) and c.queued() == pytest.approx(100)
    c.finish()
    mono.t += 30
    assert c.state() == FINISHED and c.active() == pytest.approx(15)


def test_parallel_children_aggregate_by_interval_union(mono):
    parent = RunClock()
    with parent.waiting(WAITING_CHILD):
        first, second = RunClock(parent=parent), RunClock(parent=parent)
        mono.t += 60  # 两个子任务同时跑 60 秒
        first.finish()
        second.finish()
    assert first.active() == pytest.approx(60) and second.active() == pytest.approx(60)
    assert parent.active() == pytest.approx(60)


def test_parent_waiting_for_children_counts_only_while_a_child_executes(mono):
    parent = RunClock()
    with parent.waiting(WAITING_CHILD):
        first, second = RunClock(parent=parent), RunClock(parent=parent)
        with first.waiting(WAITING_RESOURCE):
            mono.t += 10  # 第二个在跑：父级算执行
            with second.waiting(WAITING_APPROVAL):
                mono.t += 30  # 都在等：父级不算
            mono.t += 5
        first.finish()
        second.finish()
        mono.t += 20  # 没有子任务在跑：父级在等，不算
    assert parent.state() == RUNNING and parent.active() == pytest.approx(15)


def test_parent_running_own_code_keeps_counting_while_child_waits(mono):
    parent = RunClock()
    child = RunClock(parent=parent)
    with child.waiting(WAITING_APPROVAL):
        mono.t += 40  # 父级没在等子任务，自己的代码在跑
    child.finish()
    assert parent.active() == pytest.approx(40) and child.active() == pytest.approx(0)


async def test_earlier_child_approval_does_not_extend_a_later_child_limit():
    async def approved_after_a_while():
        with waiting_approval():
            await asyncio.sleep(0.4)
        return "ok"

    turn = RunClock()
    tok = CLOCK.set(turn)
    try:
        assert await run_child(approved_after_a_while, 0.2) == "ok"  # 自己里面的等审批不算
        with pytest.raises(Overdue):
            await run_child(lambda: asyncio.sleep(0.5), 0.2)  # 前一个等的 0.4 秒不顺延这一个
    finally:
        CLOCK.reset(tok)


async def test_tool_call_limit_ignores_an_earlier_approval_in_the_same_turn(app, fake_llm):
    policy(conversation_window_s=0)

    async def quick(*_):
        return {"ok": True}

    async def slow(*_):
        await asyncio.sleep(0.6)
        return {"ok": True}

    params = {"type": "object", "properties": {"to": {"type": "string"}}}
    app.tools.register(Tool("demo.ask", "要批", params, quick, approval="ask"))
    app.tools.register(Tool("demo.slow", "慢", params, slow, timeout_s=0.3, approval="never"))
    fake_llm.push(tool_call("demo.ask", to="a"))
    fake_llm.push(tool_call("demo.slow", to="b"))
    fake_llm.push("好了")
    run = asyncio.create_task(app.agent.run_turn("做吧", session_id="main"))
    [card] = await wait_pending(app)
    await asyncio.sleep(0.8)  # 第一张卡等了 0.8 秒才批：以前会把下一个工具的截止顺延到 1.1 秒
    app.sentinel.decide(card["approval_id"], "allow_once")
    await run
    results = [json.loads(m["content"]) for m in fake_llm.calls[-1]["messages"] if m.get("role") == "tool"]
    assert results[0].get("ok") is True
    assert results[1]["status"] == "unknown" and results[1]["timeout_s"] == 0.3


async def test_within_ignores_queue_time_but_stops_long_runs():
    async def queued_then_quick():
        with waiting_resource():
            await asyncio.sleep(0.4)
        return "ok"

    c = RunClock()
    tok = CLOCK.set(c)
    try:
        assert await within(queued_then_quick(), c, limit=0.2) == "ok"  # 墙钟超过时限，但都在排队
    finally:
        CLOCK.reset(tok)

    c2 = RunClock()
    with pytest.raises(Overdue) as e:
        await within(asyncio.sleep(5), c2, limit=0.1)
    assert e.value.kind == "run" and e.value.message().startswith("做太久")

    async def stuck_in_queue():
        with waiting_resource():
            await asyncio.sleep(5)

    c3 = RunClock()
    tok = CLOCK.set(c3)
    try:
        with pytest.raises(Overdue) as e:
            await within(stuck_in_queue(), c3, limit=10, queue_limit=0.1)
    finally:
        CLOCK.reset(tok)
    assert e.value.kind == "queue" and e.value.message().startswith("排队太久")


async def test_model_gate_queue_pauses_the_callers_clock():
    gate = model_gate.ModelGate(capacity=lambda p: 1)
    first = await gate.acquire("prov", model_gate.DELEGATED)
    c = RunClock()
    seen = {}

    async def second():
        CLOCK.set(c)
        e = await gate.acquire("prov", model_gate.DELEGATED)
        gate.release("prov", e)

    t = asyncio.create_task(second())
    await asyncio.sleep(0.3)
    seen["state"], seen["active"] = c.state(), c.active()
    gate.release("prov", first)
    await asyncio.wait_for(t, 5)
    assert seen["state"] == WAITING_RESOURCE and seen["active"] < 0.1 and c.queued() >= 0.25 and c.state() == RUNNING


async def test_subagent_cap_queues_instead_of_error(app, fake_llm):
    _policy("max_children = 1")
    release = asyncio.Event()

    async def hook(msgs):
        if "第一件" in json.dumps(msgs, ensure_ascii=False):
            await release.wait()

    fake_llm.hook = hook
    fake_llm.push("第一件做完了", "第二件做完了")
    ctx = ToolContext(session_id="main", depth=0, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    try:
        await _two_in_one_slot(app, ctx, release)
    finally:
        release.set()


async def _two_in_one_slot(app, ctx, release):
    r1 = await app.subagents.spawn(ctx, "第一件", target_node_id=None)
    r2 = await app.subagents.spawn(ctx, "第二件", target_node_id=None)
    assert r1["status"] == "running"
    assert "error" not in r2 and r2["status"] == "queued" and r2["position"] == 1
    await asyncio.sleep(0.1)
    rows = {r["agent_id"]: r for r in app.subagents.list("main")}
    assert rows[r2["agent_id"]]["status"] == "queued" and rows[r2["agent_id"]]["position"] == 1
    q = [x for x in ui_rows(app) if x["kind"] == "subagent" and x["state"] == "queued"]
    assert q and q[0]["position"] == 1 and q[0]["session_id"] == "main"
    release.set()
    for _ in range(200):
        done = app.db.all("SELECT status FROM subagents WHERE parent_session_id='main'")
        if all(d["status"] == "succeeded" for d in done):
            break
        await asyncio.sleep(0.02)
    assert [d["status"] for d in done] == ["succeeded", "succeeded"]
    assert not app.subagents.waiting


async def test_subagent_overdue_is_reported_as_too_long(app, fake_llm):
    _policy("run_timeout_s = 0.2")

    async def hook(msgs):
        await asyncio.sleep(5)

    fake_llm.hook = hook
    r = await app.subagents.spawn(ToolContext(session_id="main", depth=0, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "很慢的事", target_node_id=None)
    await asyncio.wait_for(app.subagents.tasks[r["agent_id"]], 5)
    row = app.db.one("SELECT status, error FROM subagents WHERE agent_id=?", (r["agent_id"],))
    assert row["status"] == "failed" and row["error"].startswith("做太久"), dict(row)
