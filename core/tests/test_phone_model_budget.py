# 手机模型调用的三件根因（LLM 盘点 D 组 D-01 / D-02 / D-03）：
#   - D-02 一次手机任务里所有模型调用（主调用、读页、重问、核对、事后学笔记）都按任务自己的档（run.gate_tier），由统一入口一次设置，不是各调用点各写；
#   - D-03 phone.tap_effect / phone.app_notes 和别的手机小调用一样不跟「思考模式」开关（think=False），额度够；
#   - D-01 一次手机模型请求有总预算（PAM_PHONE_MODEL_BUDGET_S），请求里的每次模型调用只用剩下的时间；手机超时重发同一个请求不开第二份、不重复计数。
# 跑：uv run pytest tests/test_phone_model_budget.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin
from pam.phone.phone_knowledge import NO_CONSTRAINTS

import asyncio
import json

import pytest

from pam.base.tool_api import ToolContext
from pam.conf import config_table
from pam.entry.rpc import Rpc
from pam.model import llm_kinds, model_gate
from pam.model.llm import LLMError
from pam.phone import llm_proxy, phone_risk, phone_use
from pam.base.turn_context import PRIORITY


REAL_EFFECT = phone_risk._model_effect  # conftest 的 autouse 会把它换成「模型没接上」，这里测真的


class Conn:
    def __init__(self, node_ids):
        self.node_ids = set(node_ids)
        self.who = {}


class Job:
    def done(self):
        return False


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


@pytest.fixture
def on(app, monkeypatch):
    monkeypatch.setattr(phone_risk, "_model_effect", REAL_EFFECT)
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    return app


def mk(tier=None):
    run = phone_use.Run(token="t1", run_id="prun_budget", node_id="phone-1", goal="查一下车次", ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    run.job = Job()
    run.tier = tier
    phone_use.RUNS["t1"] = run
    llm_proxy.GRANTS["t1"] = llm_proxy.Grant("phone-1", "main", "phone.task", expires=9e12)
    return run


def req(n=1):
    return {"run_token": "t1", "system": "你是手机操作器。", "messages": [{"role": "user", "content": f"第 {n} 步。前台：com.x\n当前屏幕：\n@e1 Text \"订票\" (1,2)"}]}


@pytest.fixture
def follow_up(monkeypatch, on):
    """请求里主调用之后的第二次模型调用（读页：phone.pay_facts 走同一个 kind_chat）；失败按读页自己的处理吞掉，交回主调用的回复。"""
    from pam.model.llm_kinds import kind_cfg
    from pam.phone import phone_vision

    async def gate_pay(app, run, text):
        try:
            await phone_vision.kind_chat(app, kind_cfg(app, "phone.pay_facts"), [{"role": "user", "content": "读页"}])
        except LLMError:
            pass
        return text

    monkeypatch.setattr(phone_risk, "gate_pay", gate_pay)


TAP = json.dumps({"action": "tap", "ref": "@e1", "label": "订票"}, ensure_ascii=False)


# ---------- D-02：档位 ----------
async def test_every_model_call_in_one_request_uses_the_runs_tier(on, fake_llm, follow_up):
    mk(tier=model_gate.SCHEDULED)
    seen = []

    async def hook(messages):
        seen.append(PRIORITY.get())

    fake_llm.hook = hook
    fake_llm.responder = lambda m, r, t: TAP
    out = await rpc(on).call("llm.proxy", req(), Conn({"phone-1"}))
    assert out["text"]
    assert len(seen) >= 2, "点按会再读一次页，主调用之外至少还有一次模型调用"  # 否则这条用例没有测到「其余调用」
    assert set(seen) == {model_gate.SCHEDULED}, seen


async def test_approve_recheck_and_task_job_use_the_runs_tier(on, fake_llm, monkeypatch):
    run = mk(tier=model_gate.SCHEDULED)
    seen = []

    async def hook(messages):
        seen.append(PRIORITY.get())

    fake_llm.hook = hook
    fake_llm.responder = lambda m, r, t: '{"effect": "none", "why": "选日期"}'
    wrapped = llm_proxy.task_call(on, lambda p, c: REAL_EFFECT(on, run, {"label": "选日期"}))
    with model_gate.level(model_gate.USER):  # 调用时碰巧在用户档的上下文里（原来的错乱就是这样来的）；走公开入口设档，出来还原
        assert (await wrapped({"run_token": "t1"}, None)) == {"effect": "none", "why": "选日期"}
    assert seen == [model_gate.SCHEDULED]
    seen.clear()
    with llm_proxy.task_scope(run):  # phone_use._execute 里的同一个入口
        await REAL_EFFECT(on, run, {"label": "选日期"})
    assert seen == [model_gate.SCHEDULED]


def test_execute_runs_under_the_task_scope():
    import inspect

    src = inspect.getsource(phone_use._execute)
    assert "task_scope(run)" in src and "_execute_run" in src


# ---------- D-03：思考开关 ----------
async def test_tap_effect_does_not_follow_the_thinking_switch(on, fake_llm):
    run = mk()
    fake_llm.responder = lambda m, r, t: '{"effect": "none", "why": "x"}'
    await REAL_EFFECT(on, run, {"label": "选日期"})
    assert fake_llm.calls[-1]["think"] is False


async def test_app_notes_does_not_follow_the_thinking_switch(on, fake_llm):
    from pam.phone import app_knowledge as ak

    fake_llm.responder = lambda m, r, t: "NOTHING"
    entry = ak.store().by_name("wechat")
    await ak.draft(on, entry=entry, package=entry.packages[0], kind="done", goal="发消息", said="", steps=[{"act": "点", "effect": "ok"}], current=None, run_id="r1")
    assert fake_llm.calls and fake_llm.calls[-1]["think"] is False


def test_tap_effect_quota_is_enough_for_a_model_that_cannot_turn_thinking_off():
    assert llm_kinds.BUILTIN["phone.tap_effect"]["params"]["max_tokens"] >= 512


# ---------- D-01：总预算 ----------
def test_budget_is_registered_and_shorter_than_the_phone_timeout():
    v = config_table.var("PAM_PHONE_MODEL_BUDGET_S")
    assert v and v["kind"] == "seconds" and v["readers"] == ["core"]
    assert 0 < float(v["default"]) < 120  # PhoneTask.kt MODEL_TIMEOUT_MS = 120_000


async def test_budget_is_read_from_familiar_env(on):
    assert llm_proxy.budget_s(on) == 90.0
    (on.cfg.data_dir / "familiar.env").write_text("PAM_PHONE_MODEL_BUDGET_S=45\n", encoding="utf-8")
    assert llm_proxy.budget_s(on) == 45.0


async def test_slow_follow_up_calls_use_up_the_budget_and_do_not_hang(on, fake_llm, monkeypatch, follow_up):
    mk()
    monkeypatch.setattr(llm_proxy, "budget_s", lambda app: 0.4)
    n = 0

    async def hook(messages):
        nonlocal n
        n += 1
        if n > 1:  # 主调用快，后面读页 / 重问慢到永远
            await asyncio.sleep(30)

    fake_llm.hook = hook
    fake_llm.responder = lambda m, r, t: TAP
    out = await asyncio.wait_for(rpc(on).call("llm.proxy", req(), Conn({"phone-1"})), 5)
    assert out["text"] and n >= 2  # 后面那次调用被预算截掉，主调用的回复照交


async def test_main_call_over_budget_fails_with_model_error_not_cap_on_tokens(on, fake_llm, monkeypatch):
    mk()
    monkeypatch.setattr(llm_proxy, "budget_s", lambda app: 0.2)

    async def hook(messages):
        await asyncio.sleep(30)

    fake_llm.hook = hook
    with pytest.raises(Exception) as e:
        await asyncio.wait_for(rpc(on).call("llm.proxy", req(), Conn({"phone-1"})), 5)
    assert getattr(e.value, "code", "") == "model_error"
    assert "max_tokens" not in fake_llm.calls[0]  # 超时不靠砍输出 token 上限


async def test_within_budget_without_a_request_budget_is_a_no_op():
    async def f():
        return 1

    assert await llm_proxy.within_budget(f()) == 1
    tok = llm_proxy.BUDGET.set(0.0)
    try:
        with pytest.raises(LLMError) as e:
            await llm_proxy.within_budget(f())
        assert e.value.kind == "timeout"
    finally:
        llm_proxy.BUDGET.reset(tok)


# ---------- D-01：幂等 ----------
async def test_resend_while_original_is_running_shares_one_call(on, fake_llm):
    mk()
    gate = asyncio.Event()

    async def hook(messages):
        await gate.wait()

    fake_llm.hook = hook
    fake_llm.responder = lambda m, r, t: "好的"
    c = Conn({"phone-1"})
    a = asyncio.ensure_future(rpc(on).call("llm.proxy", req(), c))
    await asyncio.sleep(0.05)
    b = asyncio.ensure_future(rpc(on).call("llm.proxy", req(), c))  # 手机 120 秒没等到，原样重发
    await asyncio.sleep(0.05)
    a.cancel()  # 手机断开了第一条连接：原请求不跟着作废
    gate.set()
    out = await b
    assert out["text"] == "好的"
    assert len(fake_llm.calls) == 1
    assert llm_proxy.GRANTS["t1"].calls == 1  # 次数也只算一次


async def test_resend_after_the_original_finished_undelivered_gets_the_result(on, fake_llm):
    mk()
    gate = asyncio.Event()

    async def hook(messages):
        await gate.wait()

    fake_llm.hook = hook
    fake_llm.responder = lambda m, r, t: "好的"
    c = Conn({"phone-1"})
    a = asyncio.ensure_future(rpc(on).call("llm.proxy", req(), c))
    await asyncio.sleep(0.05)
    a.cancel()  # 手机放弃了，没收到
    gate.set()
    await asyncio.sleep(0.1)  # 原请求在 Core 里跑完了
    out = await rpc(on).call("llm.proxy", req(), c)
    assert out["text"] == "好的" and len(fake_llm.calls) == 1


async def test_same_request_after_delivery_is_a_new_one_and_different_requests_are_not_merged(on, fake_llm):
    mk()
    fake_llm.responder = lambda m, r, t: "好的"
    c = Conn({"phone-1"})
    await rpc(on).call("llm.proxy", req(1), c)
    await rpc(on).call("llm.proxy", req(2), c)
    assert len(fake_llm.calls) == 2
    await rpc(on).call("llm.proxy", req(2), c)  # 交出去之后同样的请求是新的一次
    assert len(fake_llm.calls) == 3


async def test_failed_request_is_not_remembered(on, fake_llm):
    mk()
    state = {"n": 0}

    def responder(m, r, t):
        state["n"] += 1
        if state["n"] == 1:
            raise LLMError("上游挂了", 500, "upstream")
        return "好的"

    fake_llm.responder = responder
    c = Conn({"phone-1"})
    with pytest.raises(Exception):
        await rpc(on).call("llm.proxy", req(), c)
    out = await rpc(on).call("llm.proxy", req(), c)  # 重发重新做
    assert out["text"] == "好的"


async def test_resend_does_not_run_the_state_changing_steps_twice(on, fake_llm, monkeypatch):
    """kn.left / missed / scrolled 的计数在 on_request / on_reply 里改：重发不能让它们跑第二遍。"""
    from pam.phone import phone_knowledge

    mk()
    seen = {"request": 0, "reply": 0}
    real_req, real_reply = phone_knowledge.on_request, phone_knowledge.on_reply

    def on_request(*a, **k):
        seen["request"] += 1
        return real_req(*a, **k)

    async def on_reply(*a, **k):
        seen["reply"] += 1
        return await real_reply(*a, **k)

    monkeypatch.setattr(phone_knowledge, "on_request", on_request)
    monkeypatch.setattr(phone_knowledge, "on_reply", on_reply)
    phone_use.by_token("t1").kn = phone_knowledge.Use.start("查车次", None, NO_CONSTRAINTS, False)  # 有 kn 才走 on_reply
    gate = asyncio.Event()

    async def hook(messages):
        await gate.wait()

    fake_llm.hook = hook
    fake_llm.responder = lambda m, r, t: TAP
    c = Conn({"phone-1"})
    a = asyncio.ensure_future(rpc(on).call("llm.proxy", req(), c))
    await asyncio.sleep(0.05)
    b = asyncio.ensure_future(rpc(on).call("llm.proxy", req(), c))
    await asyncio.sleep(0.05)
    gate.set()
    ra, rb = await asyncio.gather(a, b, return_exceptions=True)
    assert seen["request"] == 1 and seen["reply"] <= 1
    assert not isinstance(ra, Exception) and ra == rb
