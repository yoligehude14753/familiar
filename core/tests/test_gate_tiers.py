# 四档排在哪（gate 包第 1 块）：交回 / 点子执行 / 工作流交回按交办、答应过的提醒按交办、排太久的升档、手机侧直接用模型门的档、手机放行先放当面和交办的。
# 只用假后端和假时钟（ModelGate.clock），不连任何真实模型服务。
# 跑：~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_gate_tiers.py
from __future__ import annotations
from task_run_helpers import run_task

from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio
import contextvars
from datetime import timedelta
from types import SimpleNamespace

import pytest
from test_model_gate import Fake, prov, settle
from test_proactive_pipeline import at, responder  # noqa: F401

from conftest import modules_on
from pam.model import model_gate as mg
from pam.jobs import origins
from pam.phone import phone_center, phone_tasks, phone_use
from pam.phone.phone_center import QUEUED, RUNNING, Center, Limit
from pam.base.tool_api import ToolContext

_mods = modules_on("companion")


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    vals = {"poll_s": 0.02, "age_promote_s": 120}
    monkeypatch.setattr(mg, "pol", lambda k, d: vals.get(k, d))


# ---------- T-158 / T-269：交回、点子执行、工作流交回按交办 ----------
def test_handoff_turn_is_delegated_even_though_buffered():
    # Agent.run_handoff / run_todo_chain / workflows 交回 实际传的参数：origin 加 buffered=True（Agent._loop 里 _delivering 也是真）
    assert mg.turn_priority("handoff", buffered=True) == mg.DELEGATED
    assert mg.turn_priority("todo", buffered=True) == mg.DELEGATED
    assert mg.turn_priority("workflow_done", buffered=True) == mg.DELEGATED
    assert mg.turn_priority("proactive", buffered=True) == mg.IDLE  # 主动投递仍是后台
    assert mg.turn_priority("chat", buffered=True) == mg.DELEGATED  # 缓冲的回合没人盯着看字：不算当面
    ctx = contextvars.copy_context()  # enter_turn 设的是这一段的档，别漏到别的用例
    assert ctx.run(lambda: (mg.enter_turn("handoff", buffered=True), mg.priority())) == (mg.DELEGATED, mg.DELEGATED)


def test_idea_execution_is_delegated_not_background():
    assert mg.turn_priority("idea") == mg.DELEGATED
    assert not phone_tasks.background("idea")  # 点子派的手机任务不给后台让路
    assert origins.tier("proactive_work") == mg.IDLE


def test_explicit_tier_wins():
    assert mg.turn_priority("proactive", buffered=True, tier=mg.DELEGATED) == mg.DELEGATED  # 答应过的提醒
    assert mg.turn_priority("schedule", tier=mg.IDLE) == mg.IDLE  # 主动产出的核实 / 动手回合


# ---------- T-230：排太久的往前挪 ----------
class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _starts(f):
    return [x[6:] for x in f.log if x.startswith("start ")]


async def _drain(f, tasks, order):
    for tag in order:
        f.release(tag)
        await settle()
    await asyncio.gather(*tasks)


async def test_idle_never_jumps_ahead_of_new_delegated():
    """11-12：积压的整理调用排了几分钟升到交办、又比手机那一步先进队，手机首字等 25–45 s。闲时档排多久都不升（SCHED-IDLE 规则 4）。"""
    g, f, p, clk = mg.ModelGate(), Fake(), prov(concurrency=1), Clock()
    g.clock = clk
    first = asyncio.create_task(g.run(p, f.call("first"), prio=mg.DELEGATED))
    await settle()
    bg = asyncio.create_task(g.run(p, f.call("bg"), prio=mg.IDLE))
    await settle()
    clk.t += 10_000  # 排了近三小时
    assert g.tier_now(g.lanes["p"].waiting[0]) == mg.IDLE
    phone = asyncio.create_task(g.run(p, f.call("phone"), prio=mg.DELEGATED))
    await settle()
    assert g.status()["queued"] == {"user": 0, "delegated": 1, "scheduled": 0, "event": 0, "goal": 0, "background": 1}
    await _drain(f, [first, bg, phone], ["first", "phone", "bg"])
    assert _starts(f) == ["first", "phone", "bg"]  # 交办一停就轮到它：断续的交办饿不死闲时档


async def test_event_and_goal_age_up_to_scheduled_only():
    g, clk = mg.ModelGate(), Clock()
    g.clock = clk
    ev, goal = (mg.EVENT, 0, clk.t), (mg.GOAL, 1, clk.t)
    clk.t += 130
    assert (g.tier_now(ev), g.tier_now(goal)) == (mg.SCHEDULED, mg.EVENT)
    clk.t += 10_000
    assert (g.tier_now(ev), g.tier_now(goal)) == (mg.SCHEDULED, mg.SCHEDULED)
    assert g.tier_now((mg.SCHEDULED, 2, 0.0)) == mg.SCHEDULED and g.tier_now((mg.DELEGATED, 3, 0.0)) == mg.DELEGATED


async def test_six_tiers_in_order_and_idle_fifo():
    """一个名额：同时排着的按 当面 > 交办 > 到点 > 事件 > 他开的目标 > 闲时 放行；闲时档内先来先到。"""
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    hold = asyncio.create_task(g.run(p, f.call("hold"), prio=mg.DELEGATED))
    await settle()
    order = [("idle1", mg.IDLE), ("goal", mg.GOAL), ("idle2", mg.IDLE), ("event", mg.EVENT), ("sched", mg.SCHEDULED), ("deleg", mg.DELEGATED)]
    tasks = []
    for tag, prio in order:
        tasks.append(asyncio.create_task(g.run(p, f.call(tag), prio=prio)))
        await settle(2)
    await _drain(f, [hold, *tasks], ["hold", "deleg", "sched", "event", "goal", "idle1", "idle2"])
    assert _starts(f) == ["hold", "deleg", "sched", "event", "goal", "idle1", "idle2"]


async def test_idle_keeps_one_slot_free_for_someone_waiting():
    """规则 2：闲时档最多占名额 − 1 个。名额 2、一串整理在排：只进一个，交办的一步来了直接开工。"""
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=2)
    idle = [asyncio.create_task(g.run(p, f.call(f"i{i}"), prio=mg.IDLE)) for i in range(5)]
    await settle()
    assert _starts(f) == ["i0"]
    phone = asyncio.create_task(g.run(p, f.call("phone"), prio=mg.DELEGATED))
    await settle()
    assert _starts(f) == ["i0", "phone"]
    f.release("phone")
    await settle()
    assert _starts(f) == ["i0", "phone"]  # 空出的位子仍留着，不给第二个闲时调用
    await _drain(f, [*idle, phone], ["i0", "i1", "i2", "i3", "i4"])
    assert _starts(f) == ["i0", "phone", "i1", "i2", "i3", "i4"]  # 没丢活，先来先到


async def test_phone_step_does_not_wait_when_idle_saturated():
    """验收：后台被闲时档占满时，手机任务的一步最多等一个在途调用结束。名额 3：闲时占 2，目标占 1，后面还排着 20 个闲时。"""
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=3)
    tasks = [asyncio.create_task(g.run(p, f.call(f"i{i}"), prio=mg.IDLE)) for i in range(22)]
    await settle()
    tasks.append(asyncio.create_task(g.run(p, f.call("goal"), prio=mg.GOAL)))
    await settle()
    assert _starts(f) == ["i0", "i1", "goal"]
    tasks.append(asyncio.create_task(g.run(p, f.call("phone"), prio=mg.DELEGATED)))
    await settle()
    assert _starts(f)[-1] == "phone" and "cancel i1" in f.log  # 一个都不用等：交办让最低档、最晚开始的 i1 让路（用户 2026-11-19）
    await _drain(f, tasks, ["phone", "goal", "i0"] + [f"i{i}" for i in range(1, 22)])


async def test_user_reply_not_slowed_by_idle_saturation():
    """验收：用户说一句话，闲时档占满时首个调用照样马上进门。"""
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=2)
    idle = [asyncio.create_task(g.run(p, f.call(f"i{i}"), prio=mg.IDLE)) for i in range(4)]
    goal = asyncio.create_task(g.run(p, f.call("goal"), prio=mg.GOAL))
    await settle()
    user = asyncio.create_task(g.run(p, f.call("user"), prio=mg.USER))
    await settle()
    assert "start user" in f.log
    await _drain(f, [*idle, goal, user], ["user", "goal", "i0", "i1", "i2", "i3"])


async def test_idle_can_use_the_only_slot_of_a_single_slot_backend():
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    t = asyncio.create_task(g.run(p, f.call("i0"), prio=mg.IDLE))
    await settle()
    assert _starts(f) == ["i0"]
    await _drain(f, [t], ["i0"])


async def test_long_wait_is_logged_with_what_held_the_slots(monkeypatch, caplog):
    monkeypatch.setattr(mg, "pol", lambda k, d: {"poll_s": 0.02, "log_wait_s": 0.05}.get(k, d))
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=2)
    a = asyncio.create_task(g.run(p, f.call("i0"), prio=mg.DELEGATED, preemptible=lambda: False))  # 用户在等的两个占着名额（低档占着不挡交办，见 test_gate_user_waiting_top）
    b = asyncio.create_task(g.run(p, f.call("goal"), prio=mg.USER, preemptible=lambda: False))
    await settle()
    caplog.set_level("INFO", logger="pam.model_gate")
    phone = asyncio.create_task(g.run(p, f.call("phone"), prio=mg.DELEGATED))
    await asyncio.sleep(0.1)
    f.release("goal")
    await settle()
    lines = [r.getMessage() for r in caplog.records if "排了" in r.getMessage()]
    assert len(lines) == 1 and "delegated档" in lines[0] and "user=1" in lines[0] and "delegated=1" in lines[0]
    await _drain(f, [a, b, phone], ["phone", "i0"])
    assert len([r for r in caplog.records if "排了" in r.getMessage()]) == 1  # 闲时档排再久也不记（这里只是不重复记）


def test_tier_wire_names_stay_compatible():
    assert mg.TIERS[mg.IDLE] == "background" and mg.tier_of("background") == mg.IDLE
    assert mg.wire_name(mg.EVENT) == mg.wire_name(mg.GOAL) == "scheduled"  # 老版本分享方不认这两个名字
    assert mg.wire_name(mg.IDLE) == "background" and mg.wire_name(mg.DELEGATED) == "delegated"
    assert mg.turn_priority("schedule", background="low") == mg.IDLE  # Familiar 自己的常驻目标
    assert mg.turn_priority("schedule", background=True) == mg.GOAL  # 他开的目标


def test_scheduled_is_not_promoted():
    g, clk = mg.ModelGate(), Clock()
    g.clock = clk
    w = (mg.SCHEDULED, 0, clk.t)
    clk.t += 10_000
    assert g.tier_now(w) == mg.SCHEDULED


async def test_no_aging_when_disabled(monkeypatch):
    monkeypatch.setattr(mg, "pol", lambda k, d: {"poll_s": 0.02, "age_promote_s": 0}.get(k, d))
    g, clk = mg.ModelGate(), Clock()
    g.clock = clk
    w = (mg.EVENT, 0, clk.t)
    clk.t += 10_000
    assert g.tier_now(w) == mg.EVENT


async def test_reminder_task_turn_is_delegated(app, fake_llm, monkeypatch):
    seen: list = []

    async def spy(*a, **kw):
        seen.append(kw.get("tier"))
        return {"status": "done", "text": "到点了：喝水", "message_ids": []}

    monkeypatch.setattr(app.agent, "run_turn", spy)
    rem = app.tasks.create("喝水", "提醒我喝水", "interval@1h")
    other = app.tasks.create("看价格", "看 X 店耳机价格", "interval@2h")
    await run_task(app, rem['job_id'])
    await run_task(app, other['job_id'])
    assert seen == [mg.DELEGATED, None]


# ---------- T-231：手机侧直接用模型门的档 ----------
def _run(origin: str, tier: int | None) -> phone_use.Run:
    return phone_use.Run(token="t", run_id="r", node_id="n", goal="g", ctx=ToolContext(session_id="s", origin=origin, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, tier=tier, params={})


def test_phone_run_uses_the_turns_gate_tier():
    assert _run("chat", mg.USER).gate_tier == mg.DELEGATED and not _run("chat", mg.USER).background
    assert _run("feed", mg.USER).gate_tier == mg.DELEGATED  # 动态线程里他说的话：交办，不让路
    sched = _run("schedule", mg.SCHEDULED)  # 定时任务派的：调模型和让路都按定时档（和浏览器任务一致）
    assert sched.gate_tier == mg.SCHEDULED and sched.background
    work = _run("schedule", mg.IDLE)  # 主动产出的核实 / 动手回合派的
    assert work.gate_tier == mg.IDLE and work.background
    assert _run("todo", mg.DELEGATED).gate_tier == mg.DELEGATED and not _run("todo", mg.DELEGATED).background
    # 重启接回、事件里续起的没有档：按来源（同一张表）
    assert _run("schedule", None).gate_tier == mg.SCHEDULED and _run("proactive", None).gate_tier == mg.IDLE
    assert _run("chat", None).gate_tier == mg.DELEGATED and _run("idea", None).gate_tier == mg.DELEGATED


async def test_phone_operator_calls_go_through_gate_at_run_tier(monkeypatch):
    """llm_proxy 给手机操作器调模型时用 run.gate_tier。"""
    from pam.phone import llm_proxy

    src = open(llm_proxy.__file__, encoding="utf-8").read()
    # 档位由 task_scope 一处设置（run.gate_tier），llm.proxy 等入口都经 task_call 进来
    assert "model_gate.level(run.gate_tier)" in src and "task_call(app, proxy" in src


def _task(name: str, bg: bool, phase=QUEUED, t=0.0):
    return SimpleNamespace(name=name, background=bg, phase=phase, session_id=name, app=None, yielded=False, queued_at=t)


def test_phone_release_starts_user_tasks_before_background():
    c = Center("n", lambda: Limit(max=1, pausable=True))
    c.tasks = [_task("bg", True, t=1), _task("me", False, t=2)]
    out = c.next_ready()
    assert [t.name for t, _ in out] == ["me"]
    assert c.tasks[0].phase == QUEUED and c.tasks[1].phase == RUNNING


def test_phone_release_still_fifo_among_background():
    c = Center("n", lambda: Limit(max=1, pausable=True))
    c.tasks = [_task("bg1", True, t=1), _task("bg2", True, t=2)]
    assert [t.name for t, _ in c.next_ready()] == ["bg1"]
