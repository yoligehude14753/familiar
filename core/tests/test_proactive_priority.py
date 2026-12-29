# 主动消息链路整条停在第 3 档（用户 11-13「系统的或者说 app 主动发起的任务优先级都低，都低于用户的，在 3 以下」）：
# 投递回合、它和工作单回合派出去的子任务 / 手机 / 浏览器、中继转发都是 scheduled，不进 1、2 档也不掉回 4–6 档；
# 用户当面和交办排在它前面、不被它撤；它排在事件、目标、闲时前面。只用假后端和假模型。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio
import contextvars

import pytest
from test_model_gate import Fake, prov, settle

from pam.model import model_gate as mg
from pam.phone import phone_use
from pam.base.tool_api import ToolContext


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    vals = {"poll_s": 0.02, "age_promote_s": 120}
    monkeypatch.setattr(mg, "pol", lambda k, d: vals.get(k, d))


class _Stop(Exception):
    pass


def _cands():
    return [{"key": "item:1", "id": "item:1", "title": "快递到了", "detail": "快递到楼下了", "evidence": "短信", "source": "producer",
             "category": "W"}]


def _msg():
    return {"items": ["item:1"], "handoff": "快递到了", "priority": "high", "kind": "heads_up", "action": "", "urgent": False}


def test_delivery_source_without_tier_would_be_idle():
    # 来源表不动（手机让路、审批按来源判）：投递回合靠调用处显式给档才到第 3 档
    assert mg.turn_priority("proactive", buffered=True) == mg.IDLE
    assert mg.turn_priority("proactive", buffered=True, tier=mg.PROACTIVE) == mg.PROACTIVE


# ---------- ② 工作单：不是他这边的事引出的、trigger 缺 kind 的，不再落成 manual → 交办 ----------
async def test_work_without_kind_is_idle_not_delegated(app, monkeypatch):
    from pam.initiative import proactive_work

    tiers: list = []

    class Rec:
        def __init__(self, app, workflow, trigger="manual", polite=False, tier=None):
            tiers.append((trigger, tier))
            raise _Stop

    pw = app.proactive_work
    monkeypatch.setattr(proactive_work, "Workflow", Rec)
    for trig in ({}, {"kind": "material"}, {"kind": "event"}, {"kind": "calendar"}):
        monkeypatch.setattr(pw, "get", lambda wid, t=trig: {"trigger": t, "brief": {}, "claims": [], "claim_ids": []})
        with pytest.raises(_Stop):
            await pw._run_one("w1")
    assert tiers == [("manual", mg.IDLE), ("material", mg.IDLE), ("event", mg.PROACTIVE), ("calendar", mg.PROACTIVE)]


# ---------- ④ 派生调用：跟着第 3 档走，不被抬到交办、不掉回闲时 ----------
def test_derived_calls_stay_at_proactive_tier():
    def inside():
        mg.enter_turn("proactive_work", background="low", tier=mg.PROACTIVE)
        sub = mg.turn_priority("subagent")  # 子任务跟着发起它的那一轮
        with mg.at_least(mg.DELEGATED) as browser:  # 浏览器任务 / 工作流 agent 步骤
            pass
        return sub, browser, mg.priority()

    sub, browser, cur = contextvars.copy_context().run(inside)
    assert sub == browser == cur == mg.PROACTIVE
    run = phone_use.Run(token="t", run_id="r", node_id="n", goal="g", ctx=ToolContext(session_id="s", origin="proactive_work", turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None,
                        tier=mg.PROACTIVE, params={})  # 派它那一轮的档（phone_use 里 run.tier = PRIORITY.get()）
    assert run.gate_tier == mg.PROACTIVE and run.background  # 调模型排第 3 档；手机上仍给他自己的手机任务让路


def test_user_derived_calls_still_delegated():
    def inside():
        mg.enter_turn("chat")
        return mg.turn_priority("subagent")

    assert contextvars.copy_context().run(inside) == mg.DELEGATED


# ---------- c：用户 1、2 档排在主动链路前面、不被它撤 ----------
async def test_user_and_delegated_go_before_proactive():
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    hold = asyncio.create_task(g.run(p, f.call("hold"), prio=mg.USER))  # 占着名额的是当面（在途是闲时档时交办会撤它让路，见 test_gate_delegated_priority）
    await settle()
    tasks = [asyncio.create_task(g.run(p, f.call("pro"), prio=mg.PROACTIVE))]
    await settle(2)
    tasks.append(asyncio.create_task(g.run(p, f.call("deleg"), prio=mg.DELEGATED)))
    await settle(2)
    for tag in ("hold", "deleg", "pro"):
        f.release(tag)
        await settle()
    await asyncio.gather(hold, *tasks)
    assert [x[6:] for x in f.log if x.startswith("start ")] == ["hold", "deleg", "pro"]


async def test_proactive_never_cancels_user_and_user_does_not_wait_on_it():
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    user = asyncio.create_task(g.run(p, f.call("user"), prio=mg.USER))
    await settle()
    pro = asyncio.create_task(g.run(p, f.call("pro"), prio=mg.PROACTIVE))
    await settle()
    assert "cancel user" not in f.log and "start pro" not in f.log  # 名额被当面占着：主动链路排着，不撤它
    f.release("user")
    await settle()
    assert "start pro" in f.log
    user2 = asyncio.create_task(g.run(p, f.call("user2"), prio=mg.USER))  # 唯一名额先让给用户，主动调用排回原位
    await settle()
    assert f.log == ["start user", "end user", "start pro", "cancel pro", "start user2"]
    assert g.busy(g.lane(p)) == 1 and not pro.done()
    f.release("user2")
    await settle()
    assert f.log[-2:] == ["end user2", "start pro"] and g.preempted == 1
    assert g.busy(g.lane(p)) == 1
    f.release("pro")
    assert await asyncio.gather(user, pro, user2) == ["user", "pro", "user2"]
    assert g.busy(g.lane(p)) == 0


# ---------- 主动链路排在事件、目标、闲时前面；它自己不撤后台 ----------
async def test_proactive_goes_before_event_goal_idle_and_does_not_preempt():
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    hold = asyncio.create_task(g.run(p, f.call("hold"), prio=mg.IDLE))
    await settle()
    tasks = []
    for tag, prio in (("idle", mg.IDLE), ("goal", mg.GOAL), ("event", mg.EVENT), ("pro", mg.PROACTIVE)):
        tasks.append(asyncio.create_task(g.run(p, f.call(tag), prio=prio)))
        await settle(2)
    assert "cancel hold" not in f.log  # 只有当面说话会撤后台档
    for tag in ("hold", "pro", "event", "goal", "idle"):
        f.release(tag)
        await settle()
    await asyncio.gather(hold, *tasks)
    assert [x[6:] for x in f.log if x.startswith("start ")] == ["hold", "pro", "event", "goal", "idle"]


# ---------- d：中继转发 ----------
def test_wire_tier_for_proactive_chain():
    assert mg.wire_name(mg.PROACTIVE) == "scheduled" and mg.tier_of("scheduled") == mg.PROACTIVE
    ctx = contextvars.copy_context()
    assert ctx.run(lambda: (mg.enter_turn("handoff", tier=mg.PROACTIVE), mg.wire_name(mg.guess("share")))[1]) == "scheduled"  # llm._once 发的 pam_tier
    assert mg.tier_of("something-new") == mg.DELEGATED and mg.tier_of(None) == mg.DELEGATED and mg.tier_of(3) == mg.DELEGATED  # 认不出不报错
