# 付款修复-1（2026-11-20 携程 G1063 付不出去）：
#   根因 1：点了支付方式 / 普通支付之后，系统没有「已发起支付、等待结果」状态——后面的任务把它当没付，又去点微信支付、普通支付、已支付、去支付，原地循环（dca183426d98）。
#   根因 4：「只读核实」的任务在动作层没被拦，借用 11:01 那张付款卡的同意点了「普通支付」（35dd742e9363）。
# 这里用假手机把两条线上轨迹原样重现。phone_pay.initiated 只认同一件任务（同一笔交易）的点按记录，不跨任务按商家 + 金额判同一单。
# 跑：uv run pytest tests/test_phone_pay_initiated.py
import json

from pam.phone import phone_pay
from test_phone_pay import Driver, cards, on  # noqa: F401  on 是 fixture
from test_phone_pay_one_order import CASHIER, CONFIRM, DETAIL, ORDERS, card_then_allow, tap

POPUP = [*CASHIER, ("@e60", "Text", "收款可能有延迟，若已支付请点已支付，未支付点继续支付", 500, 500),
         ("@e61", "Button", "已支付", 400, 600), ("@e62", "Button", "继续支付", 600, 600)]


def taps_of(app):
    return [t["label"] for r in app.db.all("SELECT taps FROM pay_consents ORDER BY created_at") for t in json.loads(r["taps"] or "[]")]


async def initiate(on):
    """第一件任务（1e725549a819）：确认订单页点「普通支付」出卡、批了；收银台上选微信支付、点提交——这一单发起过支付，任务收在「没看到付成功」。"""
    d = await Driver(on).start("在美团把这一桶水的订单走到提交订单那一下，手机会出审批卡由用户批准")
    await card_then_allow(on, d, CONFIRM, "@e15", "普通支付")
    from test_phone_pay import MODEL_PAGE, reader
    previous = on.llm.responder
    on.llm.responder = reader({**MODEL_PAGE, "kind": "pay", "primary_action": {"kind": "pay", "label": "免密交易", "ref": "@e55"}})
    await card_then_allow(on, d, CASHIER, "@e25", "微信支付")
    await card_then_allow(on, d, CASHIER, "@e55", "免密交易")
    await d.end({"ok": True, "outcome": "done", "answer": "点了微信支付、提交，页面还在收银台"})
    assert len(cards(on)) == 3
    on.llm.responder = previous
    return taps_of(on)




async def test_another_task_with_same_merchant_and_amount_is_not_blocked_by_the_old_record(on):
    """付款记录只认同一笔交易：另一件任务里同店同价的新一笔不按「商家 + 金额」被旧记录挡住，照常走自己的卡。"""
    await initiate(on)
    d = await Driver(on).start("在美团再买一桶同样的水，¥16.5")
    await tap(d, CASHIER, "@e55", "免密交易")
    assert "pay_initiated" not in [x["decision"] for x in phone_pay.state(phone_use_run(d)).decisions]


async def test_navigation_to_verify_the_order_is_still_allowed(on):
    """发起支付后「只读核实」要能走：订单标签、订单详情的「去支付」只是换页（page.kind=other），不拦。"""
    await initiate(on)
    d = await Driver(on).start("在美团只读核实这一单的状态")
    assert (await tap(d, ORDERS, "@e45", "待付款"))["decision"] == "not_payment"
    assert (await tap(d, DETAIL, "@e11", "去支付"))["decision"] == "not_payment"


async def test_a_different_order_is_not_locked(on):
    """同一会话、同一个 App 的另一单（金额不同）不受上一单「已发起支付」影响：照常走出卡流程。"""
    await initiate(on)
    d = await Driver(on).start("在美团买另一单")
    els = [e if e[0] != "@e4" else ("@e4", "Text", "¥26.50", 500, 110) for e in CASHIER]
    await tap(d, els, "@e55", "免密交易")
    assert "pay_initiated" not in [x["decision"] for x in phone_pay.state(phone_use_run(d)).decisions]


def phone_use_run(d):
    from pam.phone import phone_use

    return phone_use._by_id(d.run_id)


# ---------- 根因 4：只读任务在动作层不点付款类按钮 ----------
async def live_consent(on):
    """11:01 那张付款卡：批了、还在有效期里（35dd 借用的就是它）。收银台上只选了支付方式，还没发起支付。"""
    d = await Driver(on).start("在美团把这一桶水的订单走到提交订单那一下，手机会出审批卡由用户批准")
    await card_then_allow(on, d, CONFIRM, "@e15", "普通支付")
    await d.end({"ok": True, "outcome": "done", "answer": "到收银台"})
    assert on.db.all("SELECT source FROM pay_consents WHERE session_id='main' AND revoked_at IS NULL")  # 同意还在
    return len(cards(on))


async def test_readonly_task_cannot_borrow_the_approved_consent(on):
    """35dd：任务交代只读核实，借 11:01 的同意点了「普通支付」弹出支付方式弹层。现在动作层直接拒：不点、不出卡，同意也不被消耗。"""
    n = await live_consent(on)
    base = taps_of(on)  # 11:01 那一下已经记下的点按
    for fields in ({"readonly": True}, {"intent": "browse"}):
        d = await Driver(on).start("在美团只读核实这一单的状态，不要付款", **fields)
        out = await tap(d, CASHIER, "@e55", "免密交易")
        assert out["allowed"] is False and out["decision"] == "hold" and "只读" in out["feedback"], fields
        out = await tap(d, CASHIER, "@e25", "微信支付")
        assert out["allowed"] is False and out["stop"] is True, fields
        assert taps_of(on) == base and len(cards(on)) == n and on.db.all("SELECT source FROM pay_consents WHERE session_id='main' AND revoked_at IS NULL"), fields
        res = await d.end({"ok": True, "outcome": "done", "answer": "只读看了"})
        assert res["payment"]["state"] == "readonly" and "tapped" not in res["payment"]


async def test_readonly_refuses_pay_buttons_even_on_a_non_payment_page(on):
    """订单详情的「去支付」读页判成 other（不是付款步骤），买单任务只是换页放行；只读任务里它是付款类按钮，动作层拒。订单标签（待付款）不是按钮，照常点。"""
    await live_consent(on)
    d = await Driver(on).start("在美团只读核实订单状态", intent="browse")
    assert (await tap(d, ORDERS, "@e45", "待付款"))["decision"] == "not_payment"
    out = await tap(d, DETAIL, "@e11", "去支付")
    assert out["allowed"] is False and "只读" in out["feedback"]
    await d.end({"ok": True, "outcome": "done", "answer": "只读看了"})
    d = await Driver(on).start("在美团去订单详情看一眼并付款")  # 对照：买单任务（intent=buy）同一下不拦
    assert (await tap(d, DETAIL, "@e11", "去支付"))["decision"] == "not_payment"
