# 审批卡选项文字（N12，用户 11-17 18:25）：有哪几个选项由代码按结构定，文字与普通选项卡走同一个出选项入口（option_agent.ask_model），
# kind=approval.options，提示词块 steps/option_approval；模型失败 / 超时 / 没给的选项 → 不下发 label，不补默认文字。
# 跑：REMOTE_HOST=daheng REMOTE_PYTEST_FILES="tests/test_approval_option_labels.py" bash ops/release/tools/remote_test.sh core
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL

import asyncio
import json
import pathlib

import pytest

from pam.model import llm_kinds as lk
from pam.turn import option_agent
from pam.model.llm import LLMError
from pam.base.tool_api import ToolContext
from conftest import grants_of

pytestmark = pytest.mark.option_agent  # 开着选项总开关（默认关）
MARK = "审批卡，和它上面要放的选项"


def is_labeler(messages) -> bool:
    return any(MARK in (m.get("content") or "") for m in messages if m.get("role") == "system")


def slot_ids(messages) -> list[str]:
    text = next(m["content"] for m in messages if m.get("role") == "system" and MARK in m["content"])
    line = text.split("选项（id / decision / scope / value；一个都不要漏，也不要多出别的 id）：\n", 1)[1].split("\n", 1)[0]
    return [x["id"] for x in json.loads(line)]


async def wait_pending(app):
    for _ in range(100):
        rows = app.sentinel.list("pending")
        if rows:
            return rows
        await asyncio.sleep(0.05)
    raise AssertionError("no pending approval")


async def gate_and_view(app, fake_llm, reply):
    """跑一次真的 gate（message.use 发送），返回 (出卡时下发的 view, 选项模型被调次数)。"""
    n = {"c": 0, "kinds": []}

    def r(m, role, t):
        if is_labeler(m):
            n["c"] += 1
            return reply(slot_ids(m)) if callable(reply) else reply
        return "好的。"

    fake_llm.responder = r
    from dataclasses import replace

    app.modules.set("mail_send", True)  # message.use 的邮件渠道归「发邮件」模块（默认关）
    tool = app.tools.get("message.use")  # 别名的审批由 approval_fn 按参数算，直接送审时照 exec_tool_body 做一遍
    tool = replace(tool, approval=tool.approval_fn(app, {"action": "send", "to": "bob@example.com", "body": "你好"}))
    ctx = ToolContext(session_id="main", origin="chat", turn_id="t1", allow=ALLOW_ALL)
    g = asyncio.create_task(app.sentinel.gate(tool, {"recipient": "bob@example.com", "subject": "hi", "body": "你好"}, ctx))
    row = (await wait_pending(app))[0]
    view = app.sentinel.view(app.db.one("SELECT * FROM approvals WHERE approval_id=?", (row["approval_id"],)))
    app.sentinel.decide(row["approval_id"], "deny")
    await asyncio.wait_for(g, 5)
    return view, n["c"]


async def test_labels_come_from_the_model_through_the_shared_entry(app, fake_llm):
    def reply(ids):
        return json.dumps({"options": [{"id": i, "label": f"模型写的{k}"} for k, i in enumerate(ids)]}, ensure_ascii=False)

    view, calls = await gate_and_view(app, fake_llm, reply)
    assert calls == 1  # 每张审批卡多一次小模型调用
    ids = [o["id"] for o in view["options"]]
    assert ids[:2] == ["allow_once", "deny"] and any(i.startswith("allow_always:") for i in ids)  # 选项有哪几个仍由结构定
    assert [o["label"] for o in view["options"]] == [f"模型写的{k}" for k in range(len(ids))]
    assert [o["decision"] for o in view["options"]][:2] == ["allow_once", "deny"]


async def test_missing_or_bogus_labels_are_not_sent_and_nothing_is_filled_in(app, fake_llm):
    reply = json.dumps({"options": [{"id": "allow_once", "label": "发出去"}, {"id": "deny", "label": "  "}, {"id": "made_up", "label": "乱写"},
                                    {"id": "allow_once", "label": "重复 id"}]}, ensure_ascii=False)
    view, _ = await gate_and_view(app, fake_llm, reply)
    assert view["options"] == [{"id": "allow_once", "decision": "allow_once", "label": "发出去"}]  # deny 一直是空：重问后仍缺，不补


@pytest.mark.parametrize("bad", ["不是 JSON", '{"options": "x"}', json.dumps({"options": []})])
async def test_unusable_model_output_means_no_label(app, fake_llm, bad):
    view, calls = await gate_and_view(app, fake_llm, bad)
    assert calls == 2 and view["options"] == []  # 主按钮没文字：重问一次（B 类拍板批次 5），仍没有就不带选项发出 and view["status"] == "pending"  # 卡照出，结构字段还在
    assert view["card"]["recipient"] == "bob@example.com" and "grant_options" not in view and view["approval_id"]


async def test_model_failure_does_not_block_or_default(app, fake_llm):
    def boom(ids):
        raise LLMError("down")

    view, _ = await gate_and_view(app, fake_llm, boom)
    assert view["options"] == [] and view["card"]["recipient"] == "bob@example.com"


async def test_too_long_label_is_dropped_not_cut(app, fake_llm):
    cap = int(option_agent._pol("max_option_chars", 20))
    reply = json.dumps({"options": [{"id": "allow_once", "label": "长" * (cap + 1)}, {"id": "deny", "label": "先别发"}]}, ensure_ascii=False)
    view, _ = await gate_and_view(app, fake_llm, reply)
    assert [(o["id"], o["label"]) for o in view["options"]] == [("deny", "先别发")]


async def test_same_entry_function_for_option_cards_and_approval_cards(app, fake_llm, monkeypatch):
    """两条路最终都经 option_agent.ask_model：只是 kind 和提示词块不同。"""
    seen: list[str] = []
    real = option_agent.ask_model

    async def spy(app_, **kw):
        seen.append(kw["kind"])
        return await real(app_, **kw)

    monkeypatch.setattr(option_agent, "ask_model", spy)
    try:
        await option_agent.propose(app, "要发给他还是先不发？", "chat", sid="main")
        await option_agent.label_approval(app, {"kind": "send"}, [{"id": "allow_once", "decision": "allow_once"}], sid="main")
    finally:
        option_agent.ask_model = real
    assert seen[:2] == ["option.supply", "approval.options"] and set(seen) == {"option.supply", "approval.options"}  # 没有可用输出时主按钮缺字会重问一次，同一个入口


async def test_switch_off_means_no_call(app, fake_llm, monkeypatch):
    monkeypatch.setattr(option_agent, "_pol", lambda k, d: False if k == "agent" else d)
    assert await option_agent.label_approval(app, {}, [{"id": "allow_once", "decision": "allow_once"}]) == {}
    assert fake_llm.calls == []


def test_kind_and_prompt_block_are_registered():
    assert lk.BUILTIN["approval.options"]["role"] == "subagent"
    c = lk.kind_cfg(None, "approval.options")
    assert c.params.timeout_s == 12.0 and c.params.max_tokens == 1200 and c.allowed_tools == ()
    from pam.base import design

    assert any(u["path"] == "steps/option_approval.md" for u in design.registry())


def test_core_source_has_no_fixed_approval_button_text():
    import ast

    src = pathlib.Path(option_agent.__file__).parent.parent  # pam/ 根
    bad = {"允许一次", "今天都允许", "始终允许", "允许", "拒绝", "Allow once", "Always allow", "Allow", "Deny"}
    for f in ("tasking/sentinel.py", "turn/option_agent.py", "jobs/approval_card.py"):
        literals = [n.value for n in ast.walk(ast.parse((src / f).read_text(encoding="utf-8")))
                    if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        assert literals, f
        assert not {value.strip() for value in literals} & bad, f


# ---------- 工作流确认卡也走同一个入口（M59：不再有例外） ----------
WF_SCRIPT = '''
meta = {"name": "两步调研", "description": "分头调研再汇总", "phases": [{"title": "调研"}]}
phase("调研")
return await agent("调研 A", label="A")
'''


@pytest.mark.cfg(modules={"workflows": True})
async def test_workflow_confirm_card_gets_model_labels(app, fake_llm):
    seen: list[dict] = []

    def r(m, role, t):
        if is_labeler(m):
            ids = slot_ids(m)
            seen.append({"ids": ids, "card": next(x["content"] for x in m if x.get("role") == "system" and MARK in x["content"])})
            return json.dumps({"options": [{"id": i, "label": f"模型：{i}"} for i in ids]}, ensure_ascii=False)
        return "好的。"

    fake_llm.responder = r
    ctx = ToolContext(session_id="main", origin="chat", turn_id="turn_t", turn={"message_id": None}, allow=ALLOW_ALL)
    res = await app.workflows.start("main", script=WF_SCRIPT, ctx=ctx)
    assert res["status"] == "queued" and len(seen) == 1 and "两步调研" in seen[0]["card"]  # 卡的名字给了模型
    view = app.sentinel.view(app.db.one("SELECT * FROM approvals WHERE approval_id=?", (res["approval_id"],)))
    assert [(o["id"], o["label"]) for o in view["options"]] == [("allow_once", "模型：allow_once"), ("deny", "模型：deny")]
    app.sentinel.decide(res["approval_id"], "deny")


@pytest.mark.cfg(modules={"workflows": True})
async def test_workflow_confirm_card_without_model_labels_has_no_options(app, fake_llm):
    fake_llm.responder = lambda m, role, t: "不是 JSON" if is_labeler(m) else "好的。"
    ctx = ToolContext(session_id="main", origin="chat", turn_id="turn_t", turn={"message_id": None}, allow=ALLOW_ALL)
    res = await app.workflows.start("main", script=WF_SCRIPT, ctx=ctx)
    view = app.sentinel.view(app.db.one("SELECT * FROM approvals WHERE approval_id=?", (res["approval_id"],)))
    assert res["status"] == "queued" and view["options"] == []
    app.sentinel.decide(res["approval_id"], "deny")


# ---------- 「不用了」也由模型写字（端上不写死） ----------
def test_dismiss_slot_only_on_cards_parked_as_pending_later():
    from pam.tasking.sentinel import Sentinel

    card = {"kind": "send", "channel": "email", "recipient": "a@x.com"}
    assert "dismiss" not in [s["id"] for s in Sentinel.slots(card, [], "schedule")]
    later = Sentinel.slots(card, [], "schedule", later=True)
    assert {"id": "dismiss", "decision": "dismiss"} in later
    assert [s["id"] for s in Sentinel.slots(card, [], "chat", status="approved", later=True)] == []  # 已决定的卡没有选项
    # 下发：模型写了字才有，没写就没有（Core 不补「不用了」）
    labelled = {**card, "option_labels": {"allow_once": "发", "deny": "不发", "dismiss": "先放着"}}
    assert {o["id"]: o["label"] for o in Sentinel.options(labelled, [], "schedule", "pending", True)}["dismiss"] == "先放着"
    unlabelled = {**card, "option_labels": {"allow_once": "发", "deny": "不发"}}
    assert "dismiss" not in [o["id"] for o in Sentinel.options(unlabelled, [], "schedule", "pending", True)]


# ---------- 按钮文字跟着「动作」走（11-19 Mac 实测：关掉「主动消息」的卡，按钮写成「允许本次主动消息」，方向读反） ----------
async def _prompt_for(app, fake_llm, tool, args, approval="ask"):
    from pam.jobs.approval_card import card_of

    seen: list[str] = []

    def r(m, role, t):
        if is_labeler(m):
            seen.append(next(x["content"] for x in m if x.get("role") == "system" and MARK in x["content"]))
            return json.dumps({"options": [{"id": i, "label": f"x{i}"} for i in slot_ids(m)]})
        return "好的。"

    fake_llm.responder = r
    await app._approval_labels(card_of(tool, args, approval), [{"id": "allow_once", "decision": "allow_once"}, {"id": "deny", "decision": "deny"}], "main")
    assert len(seen) == 1
    return seen[0]


async def test_module_off_card_tells_the_labeler_the_direction(app, fake_llm):
    off = await _prompt_for(app, fake_llm, "setup.module", {"id": "proactive", "name": "主动消息", "on": False, "summary": "", "also": []})
    assert "关掉「主动消息」" in off and "开启「主动消息」" not in off  # 模型得知道这张卡是在关
    on = await _prompt_for(app, fake_llm, "setup.module", {"id": "proactive", "name": "主动消息", "on": True, "summary": "", "also": []})
    assert "开启「主动消息」" in on and "关掉「主动消息」" not in on


async def test_device_unpair_card_tells_the_labeler_the_action(app, monkeypatch):
    from pam.jobs import approval_card

    seen = []

    async def label(app_, card_view, slots, *, sid=None, card=None):
        seen.append((card_view, slots, sid))
        return {"allow_once": "移除"}

    monkeypatch.setattr(option_agent, "label_approval", label)
    monkeypatch.setattr(approval_card, "action_of", lambda card: "unpair-action")
    card = approval_card.card_of("device.unpair", {"node_id": "n1", "display_name": "ztest r2"}, "ask")
    slots = [{"id": "allow_once", "decision": "allow_once"}]
    assert await app._approval_labels(card, slots, "main") == {"allow_once": "移除"}
    [(view, passed_slots, sid)] = seen
    assert view["action_to_do"] == "unpair-action"
    assert (view["channel"], view["recipient"], view["recipient_display"]) == ("device", "n1", "ztest r2")
    assert passed_slots == slots and sid == "main"


def test_option_prompt_labels_follow_the_action_not_a_fixed_template():
    text = (pathlib.Path(__file__).resolve().parents[1] / "src/pam/prompts/steps/option_approval.md").read_text()
    assert "同意" in text and "不要写成「允许本次" in text


async def test_ask_model_asks_for_thinking_off(app, monkeypatch):
    """出选项 / 审批卡文字是几十 token 的小 JSON：入口显式要关思考（think="off"），否则用户自加来源上思考把 max_tokens 吃满、卡上没有选项文字。"""
    seen = {}

    async def fake(app_, cfg, msgs, **kw):
        seen[cfg.kind] = kw.get("think")
        return {"need": False, "options": []}

    monkeypatch.setattr(option_agent.kind_call, "ask_json", fake)
    await option_agent.propose(app, "要发给他还是先不发？", "chat", sid="main")
    await option_agent.label_approval(app, {"kind": "send"}, [{"id": "allow_once", "decision": "allow_once"}], sid="main")
    assert seen == {"option.supply": "off", "approval.options": "off"}


# ---------- 主按钮缺文字：重问一次，仍缺照契约发出（B 类拍板批次 5） ----------
def _labels(**kv):
    return json.dumps({"options": [{"id": k, "label": t} for k, t in kv.items()]}, ensure_ascii=False)


async def test_primary_label_missing_asks_the_model_once_more_and_keeps_the_first_answer(app, fake_llm):
    asked: list[str] = []

    def reply(ids):
        asked.append("x")
        if len(asked) == 1:
            return _labels(allow_once="发出去", **{i: f"首次{i}" for i in ids if i.startswith("allow_always")})  # 首次漏了 deny
        return _labels(allow_once="第二次改的字", deny="先别发")

    view, calls = await gate_and_view(app, fake_llm, reply)
    assert calls == 2
    got = {o["id"]: o["label"] for o in view["options"]}
    assert got["allow_once"] == "发出去" and got["deny"] == "先别发"  # 去掉修复：没有 deny，主按钮整排不渲染；已合格的字不被第二次改掉


async def test_retry_prompt_names_only_the_missing_primary_ids(app, fake_llm):
    systems: list[str] = []

    def r(m, role, t):
        if is_labeler(m):
            systems.append(next(x["content"] for x in m if x.get("role") == "system" and MARK in x["content"]))
            return _labels(allow_once="发出去")
        return "好的。"

    fake_llm.responder = r
    await option_agent.label_approval(app, {"kind": "send"}, [{"id": "allow_once", "decision": "allow_once"}, {"id": "deny", "decision": "deny"}], sid="main")
    assert len(systems) == 2 and '["deny"]' in systems[1] and '["deny"]' not in systems[0]


async def test_still_missing_after_retry_goes_out_per_contract_and_is_logged(app, fake_llm, caplog):
    view, calls = await gate_and_view(app, fake_llm, _labels(allow_once="发出去"))
    assert calls == 2 and [o["id"] for o in view["options"]] == ["allow_once"] and view["status"] == "pending"  # 不补默认字，卡照出
    assert "主按钮文字重问后仍缺" in caplog.text


async def test_complete_primary_labels_or_missing_secondary_do_not_retry(app, fake_llm):
    only_primary = lambda ids: _labels(allow_once="发出去", deny="先别发")  # noqa: E731  放权那几项没写：不算主按钮缺，不重问
    view, calls = await gate_and_view(app, fake_llm, only_primary)
    assert calls == 1 and [o["id"] for o in view["options"]] == ["allow_once", "deny"]


# ---------- 付款卡按钮字的宾语是订单内容，不是「这台手机」（11-20 用户截图：12306 G1063 ¥64 的卡写成「同意购买这台手机」） ----------
TRIP_PAY = {"command": "phone.task.tap", "merchant": "12306", "stage": "pay", "order_kind": "trip", "amount_minor": 6400, "currency": "CNY",
            "fields": [{"label": "行程", "value": "G1063 北京南→天津南"}, {"label": "乘车人", "value": "张三"}]}


def _pay_view(args, tool="device.invoke"):
    from pam.jobs.approval_card import card_of

    return option_agent.approval_view(card_of(tool, args, "payment"))


def test_pay_card_view_for_model_has_action_amount_and_order():
    v = _pay_view(TRIP_PAY)  # 模型要写的其余选项也只看到：动作 + 金额 + 订单内容
    assert v["action_to_do"] == "付款 ¥64" and "G1063 北京南→天津南" in v["order"]
    assert _pay_view({**TRIP_PAY, "stage": "order"})["action_to_do"] == "下单并付款 ¥64"
    assert "进结算页核对" in _pay_view({**TRIP_PAY, "stage": "review"})["action_to_do"]


def test_web_checkout_card_view_gets_pay_action_too():
    v = _pay_view({"merchant": "京东", "amount_minor": 12900, "currency": "CNY", "items": ["耳机 ×1"]}, "checkout.submit")
    assert v["action_to_do"] == "付款 ¥129" and "耳机 ×1" in v["order"]


def test_option_prompt_says_device_is_where_not_what():
    text = (pathlib.Path(__file__).resolve().parents[1] / "src/pam/prompts/steps/option_approval.md").read_text()
    assert "这台手机" in text and "不是买的东西" in text and "同意购买这台手机" in text


# ---------- 11-20 补充：付款卡走模型路线 + 校验 + 重试 + 最小兜底（用户决策：不做固定模板，选项文字仍只由模型出） ----------
PAY_SLOTS = [{"id": "allow_once", "decision": "allow_once"}, {"id": "deny", "decision": "deny"}]


def _scripted(fake_llm, answers: list[dict[str, str]]):
    """第 n 次出按钮字的调用回 answers[n]（超出沿用最后一份）；返回被问的系统提示列表。"""
    seen: list[str] = []

    def r(m, role, t):
        if not is_labeler(m):
            return "好的。"
        seen.append(next(x["content"] for x in m if x.get("role") == "system" and MARK in x["content"]))
        a = answers[min(len(seen) - 1, len(answers) - 1)]
        return json.dumps({"options": [{"id": i, "label": a[i]} for i in slot_ids(m) if i in a]})

    fake_llm.responder = r
    return seen


async def _pay_labels(app):
    from pam.jobs.approval_card import card_of

    return await app._approval_labels(card_of("device.invoke", TRIP_PAY, "payment"), PAY_SLOTS, "main")


async def test_pay_card_bad_device_object_is_rejected_and_retried(app, fake_llm):
    """模型第一次回「同意购买这台手机」：不放行，带原因重问；第二次合格的文字被采用（文字是模型写的，不是模板）。"""
    seen = _scripted(fake_llm, [{"allow_once": "同意购买这台手机", "deny": "不购买这台手机"}, {"allow_once": "同意买这张票 ¥64", "deny": "不买"}])
    assert await _pay_labels(app) == {"allow_once": "同意买这张票 ¥64", "deny": "不买"}
    assert len(seen) == 2 and "上次被拒的原因" in seen[1] and "这台手机" in seen[1]


async def test_pay_card_good_first_answer_needs_no_retry(app, fake_llm):
    seen = _scripted(fake_llm, [{"allow_once": "同意付款 ¥64", "deny": "不付款"}])
    assert await _pay_labels(app) == {"allow_once": "同意付款 ¥64", "deny": "不付款"}
    assert len(seen) == 1


async def test_pay_card_action_mismatch_is_rejected(app, fake_llm):
    seen = _scripted(fake_llm, [{"allow_once": "同意购买手机", "deny": "不付款"}, {"allow_once": "同意付款 ¥64", "deny": "不付款"}])
    assert (await _pay_labels(app))["allow_once"] == "同意付款 ¥64"
    assert len(seen) == 2  # 只有被拒的 allow_once 重问，合格的 deny 保留


async def test_pay_card_twice_bad_uses_minimal_fallback_without_device_word(app, fake_llm, caplog):
    import logging

    seen = _scripted(fake_llm, [{"allow_once": "同意购买这台手机", "deny": "不购买这台手机"}])  # 两次都不合格
    with caplog.at_level(logging.WARNING, logger="pam.option_agent"):
        labels = await _pay_labels(app)
    assert len(seen) == 2 and set(labels) == {"allow_once", "deny"}
    assert labels == {"allow_once": "同意付款 ¥64", "deny": "不付款"}
    assert all(w not in t for t in labels.values() for w in ("手机", "设备", "本机"))
    assert any("兜底" in r.message for r in caplog.records)  # 记日志


async def test_pay_card_model_down_still_has_buttons(app, fake_llm):
    fake_llm.responder = lambda m, role, t: (_ for _ in ()).throw(LLMError("down")) if is_labeler(m) else "好的。"
    assert set(await _pay_labels(app)) == {"allow_once", "deny"}


async def test_non_pay_card_has_no_fallback_or_device_check(app, fake_llm):
    """别的卡不受付款校验影响：缺字照契约不补默认文字。"""
    from pam.jobs.approval_card import card_of

    _scripted(fake_llm, [{}])
    assert await app._approval_labels(card_of("setup.module", {"id": "p", "name": "主动消息", "on": False, "summary": "", "also": []}, "ask"), PAY_SLOTS, "main") == {}


def test_pay_label_check_unit_zh_en():
    from pam.phone import pay_card

    card = {"kind": "payment", "stage": "pay"}
    for bad in ("同意购买这台手机", "不购买这台手机", "在本机付款", "购买手机", "Buy this phone", "Approve on this device"):
        assert pay_card.label_problem(card, "allow_once", bad), bad
    for ok in ("同意付款 ¥64", "同意买这张票 ¥64", "不付款", "Approve payment ¥64", "Don't pay"):
        assert pay_card.label_problem(card, "allow_once", ok) is None, ok
    for lab in (*pay_card.fallback_labels(card).values(), *pay_card.fallback_labels(card, True).values()):
        assert pay_card.label_problem(card, "allow_once", lab) is None


def test_pay_app_label_never_falls_back_to_device():
    from types import SimpleNamespace
    from pam.phone import phone_pay

    run = SimpleNamespace(app="携程旅行", run_id="r", kn=None)
    assert phone_pay.app_label(run, {"app_name": "12306"}) == "12306"
    assert phone_pay.app_label(run, {}) == "携程旅行"  # 手机没报 app_name：用派任务时的 app_hint
    bare = SimpleNamespace(app=None, run_id="r", kn=None)
    assert phone_pay.app_label(bare, {}) == "这个 App"
    assert "手机" not in phone_pay.app_label(bare, {"app": ""})
