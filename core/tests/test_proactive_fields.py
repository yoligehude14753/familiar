"""M48：主动域里原来按文字猜的地方，改读模型给的结构化字段。"""
from __future__ import annotations

from pam.phone.phone_knowledge import NO_CONSTRAINTS
from types import SimpleNamespace

import pytest

from pam.phone import phone_knowledge as pk
from pam.initiative import proactive_triggers as pt
from pam.tools.goal import goal_update as _goal_update
from pam.initiative.proactive_work import ProactiveWork


def test_judge_schema_has_no_risk_override_fields():
    props = pt.JUDGE["properties"]
    assert "risk_tier" not in props and "phishing" not in props and "risk_tier" not in props["more"]["items"]["properties"]


def test_brief_without_format_hint_has_no_format():
    assert ProactiveWork._norm_brief({"ask": "做一份汇报", "deliverable": "一份 pptx 汇报"})["format_hint"] is None
    assert ProactiveWork._norm_brief({"ask": "做一份汇报", "format_hint": "pptx"})["format_hint"] == "pptx"


def _kn(readonly=False):
    return pk.Use.start("看一下订单", None, NO_CONSTRAINTS, readonly)


def test_phone_readonly_not_change():
    kn = _kn(True)
    pk._record(kn, {"action": "tap", "node_id": "a"}, "")
    assert not pk._is_change(kn)


def test_phone_risky_action_is_change():
    kn = _kn(True)
    pk._record(kn, {"action": "tap", "risk": "outbound"}, "")
    assert pk._is_change(kn)
    kn = _kn()
    pk._record(kn, {"action": "steps", "steps": [{"action": "tap", "risk": "none"}, {"action": "tap", "risk": "money"}]}, "")
    assert pk._is_change(kn)


def test_phone_all_none_not_change_and_missing_is_change():
    kn = _kn()
    pk._record(kn, {"action": "tap", "risk": "none"}, "")
    assert not pk._is_change(kn)
    pk._record(kn, {"action": "tap"}, "")
    assert pk._is_change(kn)


@pytest.mark.asyncio
async def test_run_log_not_written():
    calls = []
    goals = SimpleNamespace(update=lambda gid, **kw: calls.append(kw) or {"goal_id": gid, "title": "t", "momentum": "m", "momentum_status": None, "status": "active"},
                            get=lambda gid: {"goal_id": gid, "title": "t", "momentum": "m", "momentum_status": None, "status": "active"})
    app = SimpleNamespace(goals=goals)
    ctx = SimpleNamespace(audience="worker", goal_id="g1")
    r = await _goal_update(app, ctx, {"momentum": "本次运行已提醒", "kind": "run_log"})
    assert r.get("skipped") == "run_log" and not calls
    await _goal_update(app, ctx, {"momentum": "等 HR 回复", "kind": "progress"})
    assert calls == [{"momentum": "等 HR 回复"}]


# ---------- 判断交的风险字段 ----------
from conftest import finish, step_of  # noqa: E402
from test_proactive_event_chain import _companion_defaults, _restore_design_state, phone, policy, publish  # noqa: E402,F401

SMS = "【示例银行】您的尾号1234信用卡因冻结异常已被限制使用，请核实"


def _bank_notice(text=SMS):
    return {"key": "0|com.example.bank|1", "package": "com.example.bank", "app_name": "示例银行", "title": "示例银行", "text": text, "messages": [],
            "ongoing": False, "posted_at": __import__("time").strftime("%Y-%m-%dT%H:%M:%S+08:00"), "actions": [], "can_reply": False}


def _judge(**fields):
    def r(m, role, tools):
        if step_of(m) == "proactive/judge":
            return finish(**{"exit": "quiet", "reason": "没什么", "topic": "银行短信", "claim_ids": [], **fields})
        return finish(outcome="no_change", reason="查过")
    return r


async def _run(app, fake_llm, **fields):
    fake_llm.responder = _judge(**fields)
    await publish(app, _bank_notice())
    r = await app.proactive.run_now()
    return r["results"][0]


async def test_account_risk_exit_and_weight_are_the_models(phone, fake_llm):
    r = await _run(phone, fake_llm, exit="suggest", weight="urgent", timely=True, seen="卡被限制使用", say="你的卡被银行限制了，要核实一下", plan="核实")
    assert r["outcome"] != "quiet" and r["weight"] == "urgent" and r["exit"] == "suggest"


async def test_scary_words_but_model_quiet_stays_quiet(phone, fake_llm):
    assert (await _run(phone, fake_llm))["outcome"] == "quiet"


async def test_model_weight_none_stays_quiet(phone, fake_llm):
    assert (await _run(phone, fake_llm, exit="suggest", weight="none", say="x", plan="x"))["outcome"] == "quiet"


async def test_notice_on_a_message_is_not_rewritten_to_quiet(phone, fake_llm):
    r = await _run(phone, fake_llm, exit="notice", weight="useful", seen="银行卡被限制", say="你的卡被银行限制了", button="知道了")
    assert r["outcome"] == "posted" and r["exit"] == "notice"
