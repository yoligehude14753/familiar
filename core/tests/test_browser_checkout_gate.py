# 网页结账的付款闸门（G07 / G13）：付款判定来自页面事实（付款页 + 会扣款的按钮），不靠模型点击时自报的 effect；
# 已提交订单的放行绑订单身份（商家、商品、金额、来源任务，pay_facts.order_identity），付过或有了新订单就作废。
# 假运行时、假页面，不调真模型、不碰真网站。跑：uv run pytest tests/test_browser_checkout_gate.py
import pytest

from pam.browser.agent import BrowserWorker, CheckoutSpecialist
from pam.phone import pay_facts
from test_browser_effect import PlainRuntime, _act, _click, _setup  # noqa: F401
from test_browser_own_fields import mgr  # noqa: F401  mgr 是 fixture

PAY_PAGE = "T 恤 x1\n合计 ¥99.00\n下单"
BTN = {"button": True, "submit": False, "in_form": False, "composer": False, "composer_box": False}


class Btn(PlainRuntime):
    info = BTN


def _co(**kw):
    return {"tab": "t1", "merchant_name": "示例商店", "final_amount_minor": 9900, "currency": "CNY", "line_item_names": ["T 恤"], **kw}


# ---------- G07：effect 标 none 的付款点击 ----------
@pytest.mark.parametrize("effect", ["none", "register"])
@pytest.mark.parametrize("label", ["提交订单", "Place your order", "确认支付"])
async def test_g07_pay_button_on_pay_page_is_stopped_even_when_labelled_none(mgr, effect, label):
    e, _, calls = await _setup(mgr, Btn, label=label, text=PAY_PAGE)
    out = await CheckoutSpecialist(mgr, e, {"instruction": "买"}).t_browser_act(_act(_click(effect)))
    assert out["error"] == "needs_approval" and "checkout.submit" in out["detail"] and calls == []
    out = await BrowserWorker(mgr, e).t_browser_act(_act(_click(effect)))
    assert out["error"] == "needs_approval" and "browser.pay" in out["detail"] and calls == []


async def test_g07_form_submit_button_on_pay_page_is_stopped_for_checkout_specialist(mgr):
    class Form(PlainRuntime):
        info = {**BTN, "submit": True, "in_form": True}

    e, _, calls = await _setup(mgr, Form, label="继续", text=PAY_PAGE)  # 文字不像付款也一样：type=submit 在付款页上就是会扣款
    out = await CheckoutSpecialist(mgr, e, {"instruction": "买"}).t_browser_act(_act(_click("none")))
    assert out["error"] == "needs_approval" and calls == []


async def test_g07_page_with_only_the_recorded_amount_counts_as_pay_page(mgr):
    e, _, calls = await _setup(mgr, Btn, label="Pay now", text="Items: T-shirt\nTotal due $99.00")  # 没有中文关键词，靠任务里记下的金额认出
    e.checkouts["c1"] = _co(status="ready", checkout_id="c1", currency="USD")
    out = await CheckoutSpecialist(mgr, e, {"instruction": "买"}).t_browser_act(_act(_click("none")))
    assert out["error"] == "needs_approval" and calls == []


async def test_g07_not_over_blocking(mgr):
    e, rt, calls = await _setup(mgr, Btn, label="+", text=PAY_PAGE)  # 付款页上的数量加减、改地址：带文字的普通按钮照做
    sp = CheckoutSpecialist(mgr, e, {"instruction": "买"})
    assert "error" not in await sp.t_browser_act(_act(_click("none")))
    rt.label = "提交订单"
    rt.texts = ["商品列表\n加入购物车"]  # 不是付款页：同名按钮不拦
    assert "error" not in await sp.t_browser_act(_act(_click("none")))
    assert len(calls) == 2


# ---------- G13：已提交订单的放行 ----------
async def _after_submit(mgr, text=PAY_PAGE):
    e, rt, calls = await _setup(mgr, Btn, label="确认支付", text=text)
    sp = CheckoutSpecialist(mgr, e, {"instruction": "买"})
    co = _co(status="submitted", checkout_id="c1")
    co["order_id"] = pay_facts.order_identity(co["merchant_name"], co["line_item_names"], co["final_amount_minor"], e.task.task_id)
    e.checkouts["c1"] = co
    return e, rt, calls, sp


async def test_g13_cashier_of_the_submitted_order_goes_through_a_few_times_then_is_used_up(mgr):
    e, _, calls, sp = await _after_submit(mgr)
    for _ in range(3):
        assert "error" not in await sp.t_browser_act(_act(_click("pay")))
    out = await sp.t_browser_act(_act(_click("pay")))  # 用完：不再按「已批过」放行
    assert out["error"] == "needs_approval" and len(calls) == 3 and e.checkouts["c1"]["consumed"] is True


async def test_g13_second_order_with_the_same_amount_is_gated(mgr):
    e, _, calls, sp = await _after_submit(mgr)
    e.checkouts["c2"] = _co(status="ready", checkout_id="c2")  # 又记了一单，金额一样
    out = await sp.t_browser_act(_act(_click("pay")))
    assert out["error"] == "needs_approval" and calls == []


async def test_g13_other_tab_or_other_amount_is_gated(mgr):
    e, _, calls, sp = await _after_submit(mgr)
    e.checkouts["c1"]["tab"] = "t2"
    assert (await sp.t_browser_act(_act(_click("pay"))))["error"] == "needs_approval"
    e.checkouts["c1"]["tab"], e.checkouts["c1"]["final_amount_minor"] = "t1", 12300  # 页面上是 ¥99，批的是 ¥123
    assert (await sp.t_browser_act(_act(_click("pay"))))["error"] == "needs_approval" and calls == []


def test_order_identity_is_shared_and_not_amount_only():
    a = pay_facts.order_identity("甲店", ["牛肉面", "可乐"], 2500, "run1")
    assert a == pay_facts.order_identity(" 甲店 ", ["可乐", "牛肉面"], 2500, "run1")
    assert a != pay_facts.order_identity("甲店", ["牛肉面", "可乐"], 2500, "run2")  # 同价同商品，来源任务不同是另一单
    assert a != pay_facts.order_identity("乙店", ["牛肉面", "可乐"], 2500, "run1")
    assert a != pay_facts.order_identity("甲店", ["牛肉面", "可乐"], 2501, "run1")  # 金额精确相等，不算差额
