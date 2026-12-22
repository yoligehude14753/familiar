# 手机这一下能不能点（phone.task.approve）的出口复查（DEC-20）：入口按 phone_control 拦过之后，里面还要复核模型、读屏、等卡；
# 等的工夫里「替你操作手机」被关，哪条放行路径（复核判无害、只打开入口、卡被批准）都不能再回 allowed。
# 跑：uv run pytest tests/test_phone_approve_module_off.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import pytest

from pam.base.tool_api import ToolContext
from pam.entry.rpc import Rpc
from pam.modules.halt import REASON
from pam.phone import llm_proxy, phone_risk, phone_use

from test_phone_tasks import Conn, Phone, drain, until


@pytest.fixture(autouse=True)
def _waits_for_result(monkeypatch):
    monkeypatch.setattr(phone_use, "detached", lambda app, sid: False)


@pytest.fixture
def on(app, monkeypatch):
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    phone_use._SEEN_NODES.clear()
    phone_use.CENTERS.clear()
    phone_use.CAPS.clear()
    app.sentinel.poll_s = 0.02
    monkeypatch.setattr(phone_use, "_wait_s", lambda app: 5)
    return app


def _outbound_task(rpc, answers):
    async def task(ph, params):
        ph.running = params["run_id"]
        p = {"run_token": params["run_token"], "risk": "outbound", "label": "发送", "app": "com.example.chat", "app_name": "某聊天",
             "detail": "明天见", "approve_key": "k1"}
        answers.append(await rpc.call("phone.task.approve", p, Conn({"phone-1"})))
        ph.running = None
        return {"ok": True, "result": {"ok": False, "outcome": "stopped", "message": "停下了", "engine": "mika", "steps": 1}}
    return task


async def _start(app, monkeypatch, answers):
    rpc = Rpc(app, background=lambda c: None)
    monkeypatch.setattr(app, "nodes", Phone(_outbound_task(rpc, answers)))
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    return await app.tools.get("phone.use").handler(app, ctx, {"action": "run", "goal": "给某人发「明天见」"})


async def test_module_turned_off_during_recheck_does_not_let_the_tap_through(on, monkeypatch):
    answers: list = []

    async def recheck_then_off(app, run, p):
        app.modules.set("phone", False)  # 复核模型还没回，另一端把手机操作关了
        return "allow", "只是选一下"

    monkeypatch.setattr(phone_risk, "recheck_outbound", recheck_then_off)
    await _start(on, monkeypatch, answers)
    assert await until(lambda: answers)
    assert answers[0]["allowed"] is False and answers[0]["stop"] is True
    assert REASON["zh"] in answers[0]["message"]
    await drain()


async def test_card_approved_then_module_off_before_reply_is_not_executed(on, monkeypatch):
    answers: list = []
    got = await _start(on, monkeypatch, answers)
    assert got["status"] == "waiting_approval"
    real_decide = on.sentinel.decide

    def decide_then_off(approval_id, decision, *a, **kw):
        out = real_decide(approval_id, decision, *a, **kw)
        on.modules.set("phone", False)  # 用户点了允许，同一刻另一端关了功能
        return out

    decide_then_off(got["approval_id"], "allow_once")
    assert await until(lambda: answers)
    assert answers[0]["allowed"] is False
    await drain()


async def test_module_on_keeps_harmless_tap_allowed(on, monkeypatch):
    answers: list = []

    async def harmless(app, run, p):
        return "allow", "只是选一下"

    monkeypatch.setattr(phone_risk, "recheck_outbound", harmless)
    await _start(on, monkeypatch, answers)
    assert await until(lambda: answers)
    assert answers[0]["allowed"] is True
    await drain()
