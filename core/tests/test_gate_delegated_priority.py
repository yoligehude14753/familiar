# 交办档优先于系统自己发起的后台调用（用户 2026-11-19 再拍板）：交办（手机、浏览器、子任务）排到队头、名额被第 3–6 档占满时，
# 自动让最晚开始、还没吐字、能重做的那个让路（复用当面说话的撤下 / 排回原位 / 重做 / max_redo）。
# 只用假后端，不连任何真实模型。跑：uv run pytest tests/test_gate_delegated_priority.py
from __future__ import annotations

import asyncio
import logging

import pytest
from test_model_gate import Fake, prov, settle

from pam.model import model_gate as mg

VALS = {"poll_s": 0.02, "age_promote_s": 0, "total_max": 24, "max_redo": 3, "log_wait_s": 0}


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    vals = dict(VALS)
    monkeypatch.setattr(mg, "pol", lambda k, d: vals.get(k, d))
    return vals


@pytest.mark.parametrize("tier", [mg.IDLE, mg.GOAL, mg.EVENT, mg.SCHEDULED])
async def test_delegated_does_not_wait_for_running_system_call(tier):
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    bg = asyncio.create_task(g.run(p, f.call("bg"), prio=tier))
    await settle()
    phone = asyncio.create_task(g.run(p, f.call("phone"), prio=mg.DELEGATED))
    await settle()
    assert "cancel bg" in f.log and "start phone" in f.log  # 不等后台跑完
    assert g.preempted == 1
    f.release("phone")
    await settle()
    assert f.log.count("start bg") == 2  # 被撤的排回去，交办做完就从头重做
    f.release("bg")
    assert await phone == "phone" and await bg == "bg"


async def test_lowest_and_latest_call_yields_first():
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=2)
    ev = asyncio.create_task(g.run(p, f.call("ev"), prio=mg.EVENT))
    await settle()
    idle = asyncio.create_task(g.run(p, f.call("idle"), prio=mg.IDLE))
    await settle()
    phone = asyncio.create_task(g.run(p, f.call("phone"), prio=mg.DELEGATED))
    await settle()
    assert "cancel idle" in f.log and "cancel ev" not in f.log  # 最低档先让
    for t in ("phone", "ev", "idle"):
        f.release(t)
    await asyncio.gather(ev, idle, phone)


async def test_redo_cap_stops_repeated_kicks(fast):
    fast["max_redo"] = 1
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    bg = asyncio.create_task(g.run(p, f.call("bg"), prio=mg.IDLE))
    await settle()
    d1 = asyncio.create_task(g.run(p, f.call("d1"), prio=mg.DELEGATED))
    await settle()
    f.release("d1")
    await settle()
    assert f.log.count("cancel bg") == 1 and f.log.count("start bg") == 2
    d2 = asyncio.create_task(g.run(p, f.call("d2"), prio=mg.DELEGATED))  # 重做过 1 次了，不再被踢
    await settle()
    assert f.log.count("cancel bg") == 1 and "start d2" not in f.log  # W2-T3：撤不了就排队，不再超额放行
    f.release("bg")
    await settle()
    assert "start d2" in f.log
    f.release("d2"), f.release("d1")
    assert await bg == "bg" and await d1 == "d1" and await d2 == "d2" and g.preempted == 1


async def test_no_victim_means_plain_queue():
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    u = asyncio.create_task(g.run(p, f.call("u"), prio=mg.USER))
    await settle()
    d = asyncio.create_task(g.run(p, f.call("d"), prio=mg.DELEGATED))
    await settle()
    assert "cancel u" not in f.log and "start d" not in f.log
    f.release("u")
    await settle()
    f.release("d")
    assert await u == "u" and await d == "d" and g.preempted == 0


async def test_delegated_never_kicks_delegated_or_streaming_call():
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    d1 = asyncio.create_task(g.run(p, f.call("d1"), prio=mg.DELEGATED))
    await settle()
    d2 = asyncio.create_task(g.run(p, f.call("d2"), prio=mg.DELEGATED))
    await settle()
    assert "cancel d1" not in f.log and "start d2" not in f.log
    f.release("d1")
    await settle()
    streaming = asyncio.create_task(g.run(p, f.call("s"), prio=mg.IDLE, preemptible=lambda: False))  # 已经在吐字
    await settle()
    f.release("d2")
    await settle()
    d3 = asyncio.create_task(g.run(p, f.call("d3"), prio=mg.DELEGATED))
    await settle()
    assert "cancel s" not in f.log
    f.release("s"), f.release("d3")
    await asyncio.gather(d1, d2, streaming, d3)


async def test_friend_request_never_kicks_local_background():
    """朋友经中继来的请求最高按第 3 档排：不会借交办档去撤分享方本机的后台。"""
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    bg = asyncio.create_task(g.run(p, f.call("bg"), prio=mg.IDLE))
    await settle()

    async def friend():
        with mg.as_friend():
            return await g.run(p, f.call("fr"), prio=mg.DELEGATED)

    fr = asyncio.create_task(friend())
    await settle()
    assert "cancel bg" not in f.log and "start fr" not in f.log
    f.release("bg")
    await settle()
    f.release("fr")
    assert await bg == "bg" and await fr == "fr"


async def test_user_still_goes_first_and_wait_log_names_who_holds(caplog):
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    with caplog.at_level(logging.INFO, logger="pam.model_gate"):
        u = asyncio.create_task(g.run(p, f.call("u"), prio=mg.USER, role="chat"))
        await settle()
        d = asyncio.create_task(g.run(p, f.call("d"), prio=mg.DELEGATED, role="phone"))
        await settle()
        f.release("u")
        await settle()
        f.release("d")
        await asyncio.gather(u, d)
    line = next(r.getMessage() for r in caplog.records if "delegated档排了" in r.getMessage())
    assert "user=1" in line and "user:chat:-:" in line  # 看得出在途的是谁（档:role:任务:已跑秒）


async def test_delegated_holder_shown_with_role_and_task(caplog):
    """用户在等的调用自己之间满了才排队（低档不算），日志里看得出占着的是谁。"""
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    with caplog.at_level(logging.INFO, logger="pam.model_gate"):
        async def holder():
            with mg.task_scope("phone-run"):
                return await g.run(p, f.call("h"), prio=mg.DELEGATED, role="phone", preemptible=lambda: False)

        b = asyncio.create_task(holder())
        await settle()
        d = asyncio.create_task(g.run(p, f.call("d"), prio=mg.DELEGATED, role="subagent"))
        await settle()
        f.release("h")
        await settle()
        f.release("d")
        await asyncio.gather(b, d)
    line = [r.getMessage() for r in caplog.records if "delegated档排了" in r.getMessage()][-1]
    assert "delegated=1" in line and "delegated:phone:phone-run:" in line
