# 主动工作单的时间上限只算真正在跑的时间，模型门里排队不算（11-15 sunny 第二轮）：
# 名额只有 1 的后端上，从别的 AI 工具接过来的闲时调用占着唯一名额，排在它后面的主动工作单不会因为干等而超时。
# 优先级规则不动：主动单排在用户当面和交办后面、事件 / 目标 / 闲时前面，不抢占在途调用（见 test_proactive_priority.py）。
from __future__ import annotations

import asyncio

import pytest
from test_model_gate import Fake, prov, settle

from pam.model import model_gate as mg
from pam.jobs import run_clock


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    vals = {"poll_s": 0.02, "age_promote_s": 120}
    monkeypatch.setattr(mg, "pol", lambda k, d: vals.get(k, d))


async def test_gate_queue_time_does_not_count_against_work_limit(app, monkeypatch):
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    hold = asyncio.create_task(g.run(p, f.call("hold"), prio=mg.IDLE))  # 别处接过来的闲时调用占着唯一的名额
    await settle()

    async def run_turn(*a, **kw):
        out = await g.run(p, f.call("work"), prio=mg.PROACTIVE)
        return {"status": "ok", "text": out}

    monkeypatch.setattr(app.agent, "run_turn", run_turn)
    work = asyncio.create_task(app.proactive_work._worker_turn("s1", "t", limit=0.5, event=True))
    await asyncio.sleep(0.9)  # 排队 0.9 秒 > 上限 0.5 秒
    assert not work.done() and "start work" not in f.log and "cancel hold" not in f.log  # 干等着，也不撤在途的闲时调用
    f.release("hold")
    await settle(3)
    assert "start work" in f.log
    f.release("work")
    out = await work
    await hold
    assert out == {"status": "ok", "text": "work"}


async def test_work_limit_still_counts_real_running_time(app, monkeypatch):
    async def run_turn(*a, **kw):
        await asyncio.sleep(2)
        return {"status": "ok", "text": "late"}

    monkeypatch.setattr(app.agent, "run_turn", run_turn)
    out = await app.proactive_work._worker_turn("s2", "t", limit=0.4, event=True)
    assert out["status"] == "timeout" and "超过 0.4 秒" in out["error"]


async def test_queue_then_running_only_the_running_part_counts(app, monkeypatch):
    async def run_turn(*a, **kw):
        with run_clock.waiting_resource():
            await asyncio.sleep(0.6)
        await asyncio.sleep(1.5)  # 排完队真跑了 1.5 秒，上限 0.8 秒：照样超时
        return {"status": "ok", "text": "late"}

    monkeypatch.setattr(app.agent, "run_turn", run_turn)
    out = await app.proactive_work._worker_turn("s3", "t", limit=0.8)
    assert out["status"] == "timeout"
    assert run_clock.CLOCK.get() is None  # 建任务时挂的钟不外漏
