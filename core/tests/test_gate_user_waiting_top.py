# 用户在等的调用（当面 + 交办）永远不被低档挡；档位由来源推出；变慢判定不含排队。
# 只用假后端，不连任何真实模型。跑：uv run pytest tests/test_gate_user_waiting_top.py
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from test_model_gate import Fake, prov, settle

from pam.model import model_gate as mg

VALS = {"poll_s": 0.02, "age_promote_s": 0, "total_max": 24, "max_redo": 3, "log_wait_s": 0}


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    vals = dict(VALS)
    monkeypatch.setattr(mg, "pol", lambda k, d: vals.get(k, d))
    return vals


@pytest.mark.parametrize("tier", [mg.SCHEDULED, mg.EVENT, mg.GOAL, mg.IDLE])
async def test_delegated_not_blocked_by_unpreemptable_low_call(tier):
    """W2-T3：低档调用已经在吐字（撤不掉）占满名额时，交办也排队等真实释放（无超额放行）。"""
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    low = asyncio.create_task(g.run(p, f.call("low"), prio=tier, preemptible=lambda: False))
    await settle()
    d = asyncio.create_task(g.run(p, f.call("d"), prio=mg.DELEGATED))
    await settle()
    assert "start d" not in f.log and "cancel low" not in f.log
    f.release("low")
    await settle()
    assert "start d" in f.log
    f.release("d")
    await asyncio.gather(low, d)


async def test_delegated_not_blocked_when_capacity_shrunk_to_one():
    """降档到 1 个名额，后台独占唯一名额且撤不掉：交办排队，释放后立刻开工。"""
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=3)
    g.step_down(p, "error")
    assert g.lane_view(p)["now"] == 1
    low = asyncio.create_task(g.run(p, f.call("low"), prio=mg.IDLE, preemptible=lambda: False))
    await settle()
    ds = [asyncio.create_task(g.run(p, f.call("d1"), prio=mg.DELEGATED))]
    await settle()
    assert "start d1" not in f.log
    f.release("low")
    await settle()
    assert "start d1" in f.log
    f.release("d1")
    await asyncio.gather(low, *ds)


async def test_user_waiting_calls_still_bounded_by_capacity_among_themselves():
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    d1 = asyncio.create_task(g.run(p, f.call("d1"), prio=mg.DELEGATED))
    await settle()
    d2 = asyncio.create_task(g.run(p, f.call("d2"), prio=mg.DELEGATED))
    await settle()
    assert "start d2" not in f.log  # 用户在等的事之间仍按名额排，不无限多开
    f.release("d1")
    await settle()
    f.release("d2")
    await asyncio.gather(d1, d2)


async def test_no_overshoot_regardless_of_old_policy_key(fast):
    fast["waiting_overshoot"] = True  # 旧开关已删：名称出现也不再有超额放行
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    low = asyncio.create_task(g.run(p, f.call("low"), prio=mg.IDLE, preemptible=lambda: False))
    await settle()
    d = asyncio.create_task(g.run(p, f.call("d"), prio=mg.DELEGATED))
    await settle()
    assert "start d" not in f.log
    f.release("low")
    await settle()
    f.release("d")
    await asyncio.gather(low, d)


async def test_low_tier_still_waits_behind_higher_priority_waiting():
    """名额按总在途算：不可抢占的低档占满时，低档之间和低档之后都照排队；释放后先放高档。"""
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    low = asyncio.create_task(g.run(p, f.call("low"), prio=mg.IDLE, preemptible=lambda: False))
    await settle()
    d = asyncio.create_task(g.run(p, f.call("d"), prio=mg.DELEGATED))
    await settle()
    low2 = asyncio.create_task(g.run(p, f.call("low2"), prio=mg.SCHEDULED))
    await settle()
    assert "start d" not in f.log and "start low2" not in f.log
    f.release("low")
    await settle()
    assert "start d" in f.log and "start low2" not in f.log
    f.release("d")
    await settle()
    assert "start low2" in f.log
    f.release("low2")
    await asyncio.gather(low, d, low2)


# ---------- 档位由来源推出 ----------
@pytest.mark.parametrize("source", sorted(mg.WAITING_SOURCES))
def test_waiting_sources_are_at_least_delegated_without_ambient(source):
    assert mg.source_tier(source) == mg.DELEGATED
    assert mg.user_waiting(mg.source_tier(source, mg.USER))  # 从用户回合派出：交办，不是更低
    assert mg.source_tier(source, mg.IDLE) == mg.IDLE  # 系统发起的链路不被抬高


def test_serving_sets_and_restores_tier():
    assert mg.priority() is None
    with mg.serving("browser") as p:
        assert p == mg.DELEGATED == mg.priority() and mg.guess("anything_unknown") == mg.DELEGATED
    assert mg.priority() is None
    with mg.level(mg.GOAL), mg.serving("phone") as p:
        assert p == mg.GOAL  # 目标派出去的手机任务仍是目标档


def test_source_table_other_origins_follow_origins_tier():
    assert mg.source_tier("chat") == mg.USER and mg.source_tier("schedule") == mg.SCHEDULED
    assert mg.source_tier("proactive") == mg.IDLE and mg.source_tier("unknown-thing") == mg.SCHEDULED


# ---------- 变慢判定不含排队 ----------
def _result(toks):
    return SimpleNamespace(usage={"completion_tokens": toks})


def test_observe_without_first_token_is_not_a_speed_sample():
    """没有首字时刻（整次用时含预填充 / 排队后的等待）不当解码速度记，也不触发降档。"""
    g, p = mg.ModelGate(), prov(concurrency=3)
    for _ in range(12):
        g.observe(p, _result(100), 100.0, True)  # 100 token 用了 100 s：若当速度记，必判变慢
    ln = g.lane(p)
    assert not ln.rates and not ln.solo and g.lane_view(p)["now"] == 3


async def test_queue_wait_never_counts_as_slow():
    """排队 5 s（假钟）、解码速度正常：不降档。（解码速度只从首字起算）"""
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=3)
    for _ in range(8):
        g.observe(p, _result(200), 0.5, True, gen_s=1.0, ttft=0.1)  # 200 tok/s
    for _ in range(6):
        g.observe(p, _result(200), 30.0, False, active=1.0, gen_s=1.0, ttft=29.0)  # 前面等了 29 s，解码仍 200 tok/s
    assert g.lane_view(p)["now"] == 3
    for _ in range(6):
        g.observe(p, _result(200), 30.0, False, active=1.0, gen_s=30.0, ttft=0.1)  # 真的解码慢 30 倍
    assert g.lane_view(p)["now"] < 3
