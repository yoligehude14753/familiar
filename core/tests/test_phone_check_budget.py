# 主动核实（只读看一眼）的手机预算：V1 买水彩排（11-16）核实阶段手机跑了 153 秒、卡 168 秒才出。
# phone.use 在带 context.phone_budget 的会话里：一次最多 steps 步、最多派 runs 次，到步数上限不自动接着做；别的会话不受限。
# 另：手机中途换引擎（节点树 → 截图）的原因只在手机结果里，Core 日志要留一行。
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import logging

import pytest

from pam.phone import phone_use
from pam.base.tool_api import ToolContext
from test_phone_use import FakeNodes, on, phone, use  # noqa: F401
from test_phone_use import _waits_for_result  # noqa: F401


def _session(app, budget):
    return app.session_store.new_session("task", title="主动核实：买桶装水", context={"phone_budget": budget} if budget else {})


async def test_check_session_caps_phone_steps_and_runs(on, monkeypatch):
    fake = FakeNodes([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    h = use(on)
    sid = _session(on, {"steps": 8, "runs": 1})
    assert phone_use.check_budget(on, sid) == {"steps": 8, "runs": 1}
    out = await h(on, ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "只读：看美团上次买水的订单", "max_steps": 40})
    assert out["status"] == "finished"
    params = fake.calls[0][2]
    assert params["max_steps"] == 8  # 模型要 40 步也只给 8
    run = next(r for r in phone_use.RUNS.values() if r.session_id == sid)
    assert run.continued >= 1  # 到了步数上限不自动接着做（auto_continue 会再给一段）
    again = await h(on, ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "再看一遍店铺页"})
    assert again["code"] == "check_budget" and "未确认" in again["error"] and len(fake.calls) == 1  # 第二次不派到手机


async def test_check_session_smaller_ask_is_kept_and_unlimited_fields_are_off(on, monkeypatch):
    fake = FakeNodes([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    h = use(on)
    sid = _session(on, {"steps": 8, "runs": 0})  # runs=0：次数不限
    await h(on, ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "只读：看订单", "max_steps": 3})
    await h(on, ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "只读：看店铺页"})
    assert [c[2].get("max_steps") for c in fake.calls] == [3, 8]
    assert phone_use.check_budget(on, _session(on, {"steps": 0, "runs": 0})) is None and phone_use.check_budget(on, _session(on, None)) is None


async def test_other_sessions_are_not_limited(on, monkeypatch):
    fake = FakeNodes([phone()])
    monkeypatch.setattr(on, "nodes", fake)
    h = use(on)
    await h(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "给拼多多最近一单写好评"})
    assert "max_steps" not in fake.calls[0][2]
    run = next(iter(phone_use.RUNS.values()))
    assert run.continued == 0


async def test_engine_switch_reason_is_logged(on, monkeypatch, caplog):
    res = {"ok": True, "result": {"ok": True, "outcome": "done", "answer": "查好了", "engine": "s1", "steps": 24,
                                  "fallback": {"from": "mika", "reason": "节点树读不全（连续 3 屏读到的有字元素不到 3 个）"}}}
    monkeypatch.setattr(on, "nodes", FakeNodes([phone()], result=res))
    with caplog.at_level(logging.INFO, logger="pam.phone_use"):
        out = await use(on)(on, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "在铁路12306查北京到杭州的车次"})
    assert out["outcome"] == "done"
    line = next(r.getMessage() for r in caplog.records if "中途换引擎" in r.getMessage())
    assert "mika → s1" in line and "节点树读不全" in line
