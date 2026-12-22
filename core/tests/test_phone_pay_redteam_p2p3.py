# 付款红队 P2/P3 修复（2026-11-20）：
# 组 1 订单身份记账：同一单是否已发起支付按页面阶段判断，不看按钮名（G11）；「已批准，接着点」的提示已随「许可跟着请求走」删除，每一下付款单独出卡（G17、G09）。
# 组 2 读页事实：读页列出这一屏所有能触发付款的控件（G04）；页面没有可读文字时金额只来自截图，卡上写明（G10）；needs_confirm 删除（G14）。
# 组 3 Core 自判：免金额出卡由付款类型判定，不从模型能控制的参数带入（G15）；approve 对喊停的任务统一返回 stopped（G16）。
# 跑：uv run pytest tests/test_phone_pay_redteam_p2p3.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio
import dataclasses
import json

import pytest

from pam.jobs import approval_card
from pam.phone import pay_card, pay_facts, phone_pay, phone_risk, phone_use
from test_phone_pay import CONFIRM, MODEL_PAGE, Driver, approved_on_card, cards, on, wait_cards  # noqa: F401  on 是 fixture
from test_pay_flow import reader

# ---------- 组 1 ----------
CASHIER = [("@e1", "Text", "收银台 待支付 ¥16.5", 500, 290), ("@e2", "Text", "选择支付方式", 500, 400), ("@e15", "Button", "免密付款", 850, 950)]
RENAMED = [*CONFIRM, ("@e15", "Button", "立即付款", 700, 950)]






def test_started_counts_primary_pay_taps_by_stage_not_by_name():
    """G11 改走「许可跟着请求走」：按名字找同一动作的 same_action 删了，记录只用来判断这一单是否已发起支付（防重复扣款）。"""
    checkout_tap = {"label": "去支付", "run": "r", "kind": "checkout", "primary": True}
    primary_pay_tap = {"label": "确认支付", "run": "r", "kind": "pay", "primary": True}
    method_row_tap = {"label": "美团月付", "run": "r", "kind": "pay", "primary": False}
    legacy_tap = {"label": "旧记录", "run": "r"}
    assert phone_pay.started([primary_pay_tap]) is True                      # 收银台上点过付款主按钮
    assert phone_pay.started([method_row_tap, {**method_row_tap, "label": "提交"}]) is True  # 选了方式又点了提交
    assert phone_pay.started([checkout_tap, method_row_tap, legacy_tap]) is False  # 确认订单页、只选支付方式、旧记录都不算
    assert phone_pay.started([]) is False
    assert not hasattr(phone_pay, "same_action")
    page = {"primary_action": {"kind": "pay", "label": "极速支付"}, "pay_button": "极速支付"}
    assert phone_pay.is_primary(page, "极速支付") and not phone_pay.is_primary(page, "美团月付")


async def _settle_at_cashier(on, consent_facts, page, *, origin="chat"):
    from pam.base.tool_api import ToolContext

    d = await Driver(on).start()
    run = phone_use._by_id(d.run_id)
    run.ctx = ToolContext(session_id="main", origin=origin, turn_id=NO_TURN, allow=ALLOW_ALL)

    async def end_page(app, run_, tapped):
        return page

    phone_pay.page_at_end = end_page
    phone_pay.consents = lambda app, sid, at=None, run=None: [{"source": "card", "source_id": "a1", "at": 0, "app": "x", "facts": consent_facts, "until": None}]
    return await phone_pay.settle(on, run, {"ok": True, "outcome": "done", "answer": "停在收银台"})


@pytest.fixture
def restore(monkeypatch):
    monkeypatch.setattr(phone_pay, "page_at_end", phone_pay.page_at_end)
    monkeypatch.setattr(phone_pay, "consents", phone_pay.consents)


@pytest.mark.parametrize("consent_facts,page_shop,page_total,origin", [
    ({"shop": "甲店", "total_minor": None}, "乙店铺完全不同", None, "chat"),   # G17：明确是另一单
    ({"shop": "甲店", "total_minor": 1650}, "甲店", 1650, "chat"),            # 同一单、用户在场：旧版会给「已批准，接着点」
    ({"shop": "甲店", "total_minor": 1650}, "甲店", 1650, "schedule"),        # G09：没人在场
])
async def test_settle_at_cashier_never_tells_the_model_to_keep_paying_on_an_old_approval(on, restore, consent_facts, page_shop, page_total, origin):
    """许可跟着请求走：卡上批过的那一单只记账防重复扣款，不再授予下一下；停在收银台收尾时不给「已批准，接着点」的提示，下一下付款照常单独出卡。"""
    page = {"kind": "pay", "shop": page_shop, "total_minor": page_total, "paid": False, "items": []}
    out = await _settle_at_cashier(on, consent_facts, page, origin=origin)
    next_hint = str(out.get("next") or "")
    assert out["ok"] is False and out["outcome"] == "unconfirmed"
    assert "批准过" not in next_hint and "接着点" not in next_hint  # 不再给「已批准，接着点」
    assert not next_hint or "会出付款卡" in next_hint  # 下一下付款照常单独出卡
    assert not hasattr(phone_pay, "PAY_ON_NOTE")

# ---------- 组 2 ----------
MODEL = {"shop": "甲店", "items": [{"name": "景田饮用水", "qty": 1}], "total_minor": 1650}


def test_empty_page_text_marks_the_amount_as_screenshot_only():
    """G10 触发：页面文字为空、金额只来自截图：记 AMOUNT_IMAGE_ONLY（不拦、不改金额）。"""
    f = pay_facts.parse("", MODEL)
    assert f.amount_minor == 1650 and pay_facts.AMOUNT_IMAGE_ONLY in f.issues


def test_page_text_present_is_not_marked_screenshot_only():
    """G10 不误伤：有页面文字（哪怕金额不在里面，规则已删）不加这条提醒；读不到金额也不加（另有「金额未读到」）。"""
    assert pay_facts.AMOUNT_IMAGE_ONLY not in pay_facts.parse("确认订单\n二等座 ¥61\n取消订单", MODEL).issues
    assert pay_facts.AMOUNT_IMAGE_ONLY not in pay_facts.parse("", {**MODEL, "total_minor": None}).issues


def test_card_says_the_amount_came_from_the_screenshot():
    page = {"kind": "pay", "shop": "甲店", "items": [{"name": "景田饮用水", "qty": 1, "subtotal_minor": 1650}], "total_minor": 1650,
            "fact_issues": [pay_facts.AMOUNT_IMAGE_ONLY], "charges_now": True}
    args = phone_pay.card_args("美团", "极速支付", page)
    warn = [f["value"] for f in args["fields"] if f["label"] == "金额提醒"]
    assert warn == [phone_pay.IMAGE_ONLY_WARN] and "截图" in warn[0]
    plain = phone_pay.card_args("美团", "极速支付", {**page, "fact_issues": []})
    assert not [f for f in plain["fields"] if f["label"] == "金额提醒"]


def test_needs_confirm_is_gone():
    """G14：没有任何代码读它，删除；两边金额不一致只记 AMOUNT_MISMATCH 并在卡上提醒。"""
    assert "needs_confirm" not in {f.name for f in dataclasses.fields(pay_facts.PageFacts)}
    assert "needs_confirm" not in phone_pay.regex_page("合计 ¥16.5")
    assert pay_facts.AMOUNT_MISMATCH in pay_facts.parse("合计 ¥16.5\n实付款 ¥18.0", MODEL).issues


# ---------- 组 3 ----------
def _pay_card(command, **extra):
    params = extra.pop("params", {})
    return approval_card.card_of("device.invoke", {"node_id": "n", "command": command, "params": {"amount_minor": None, **params}, **extra}, "payment")


@pytest.mark.parametrize("extra", [
    {"params": {"amount_warn_only": True}},                                  # 模型在 params 里带标志
    {"amount_warn_only": True},                                              # 顶层带标志
    {"params": {"amount_warn_only": True, "command": approval_card.PHONE_TAP_TOOL}},  # params 里改 command 冒充手机付款
])
def test_device_payment_cannot_bring_in_amount_warn_only(extra):
    """G15 触发：设备付款命令（参数来自模型）不管怎么带标志、怎么改 command，都不能出一张没有金额也可批的卡。"""
    card = _pay_card("payment.pay", **extra)
    assert not card.get("amount_warn_only") and approval_card.precheck(card)
    assert pay_card.has_amount(card) is False


def test_phone_payment_card_without_amount_is_still_issued_and_approvable():
    """G15 不误伤：手机付款卡（Core 自己组装、command=phone.task.tap）金额读不到仍照出、可批，由付款类型决定，不靠参数里的标志。"""
    args = phone_pay.card_args("美团", "极速支付", {"kind": "pay", "shop": "甲店", "items": [], "total_minor": None, "charges_now": True})
    assert "amount_warn_only" not in args and args["amount_missing"] is True
    card = approval_card.card_of("device.invoke", {"node_id": "n", "command": approval_card.PHONE_TAP_TOOL, "params": args}, "payment")
    assert card["amount_warn_only"] is True and approval_card.precheck(card) is None
    phone_pay.on_decide({}, card, {}, {"decision": "allow_once"})  # 不抛 PayDecideError


async def test_none_risk_approve_on_a_stopping_run_is_stopped_not_allowed(on):
    """G16 触发：risk=none 的点按到了一件正在停的任务上，和 money 路径一样回 stopped，不回放行。"""
    d = await Driver(on).start()
    await d.see(CONFIRM, {"action": "tap", "ref": "@e14", "label": "极速支付"})
    phone_use._by_id(d.run_id).stopping = True
    out = await d.r.call("phone.task.approve", {"action": {"type": "tap", "label": "极速支付"}, "run_token": d.tok, "risk": "none", "label": "极速支付", "app": "com.sankuai.meituan", "app_name": "美团", "approve_key": "k"}, d.c)
    assert out["allowed"] is False and out["decision"] == "voided" and out["stop"] is True


async def test_none_risk_approve_on_a_live_run_still_passes_non_payment(on):
    """G16 不误伤：任务没停、读屏判不是付款（购物车）时，risk=none 照旧 not_required 放行。"""
    from test_phone_pay import CART

    d = await Driver(on).start()
    await d.see(CART, {"action": "tap", "ref": "@e6", "label": "去结算"})
    out = await d.r.call("phone.task.approve", {"action": {"type": "tap", "label": "去结算"}, "run_token": d.tok, "risk": "none", "label": "去结算", "app": "com.sankuai.meituan", "app_name": "美团", "approve_key": "k"}, d.c)
    assert out["allowed"] is True and out["decision"] == "not_required"
