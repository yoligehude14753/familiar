# 「提交订单」只生成待支付订单、还没扣款：不出付款卡、不停，手机直接继续；只在真正扣款那一刻（收银台、支付按钮、charges_now=true）出一张卡（用户 2026-11-19 定）。
# 按页面类型判（page.kind + charges_now），没有 App 分支；charges_now 读不出（null）保持原来的安全行为，仍出卡。
# 跑：uv run pytest tests/test_phone_pay_submit_order.py
import asyncio

import pytest

from test_phone_pay import cards, on  # noqa: F401  on 是 fixture
from test_pay_flow import CASHIER, CASHIER_PAGE as _CASHIER_BARE, CONFIRM, CONFIRM_PAGE, Op, _card, reader

BUY = "在铁路12306买 11月14日 G886 北京南到上海虹桥 二等座一张，乘车人张三，一路走到付完"


# 收银台读得出这一单买的什么（行程和明细），否则会先被「读不出买什么」那道闸挡住
CASHIER_PAGE = {**_CASHIER_BARE, "trip": CONFIRM_PAGE["trip"], "items": CONFIRM_PAGE["items"]}


def _confirm(charges_now):
    return {**CONFIRM_PAGE, "charges_now": charges_now}


async def test_submit_order_page_that_does_not_charge_makes_no_card_and_does_not_stop(on):
    on.llm.responder = reader({"提交订单": _confirm(False), "立即支付": CASHIER_PAGE})
    op = await Op(on).start(BUY)
    out = await asyncio.wait_for(op.tap(CONFIRM, "提交订单", "@e7"), 5)  # 没修好时这里会卡在等批准，超时即红
    assert out["allowed"] is True and out["decision"] == "not_payment" and not out.get("stop") and cards(on, op.run_id) == []




async def test_checkout_page_that_charges_now_makes_one_card(on):
    on.llm.responder = reader({"提交订单": _confirm(True)})
    op = await Op(on).start(BUY)
    task, rows = await _card(on, op, CONFIRM, "提交订单", "@e7")
    assert len(rows) == 1 and not task.done()
    task.cancel()


async def test_unknown_charges_now_keeps_the_safe_behaviour_and_still_makes_a_card(on):
    on.llm.responder = reader({"提交订单": _confirm(None)})
    op = await Op(on).start(BUY)
    task, rows = await _card(on, op, CONFIRM, "提交订单", "@e7")
    assert len(rows) == 1 and not task.done()
    task.cancel()


@pytest.mark.parametrize("kind", ["pay"])
async def test_cashier_page_is_never_downgraded_by_charges_now_false(on, kind):
    on.llm.responder = reader({"立即支付": {**CASHIER_PAGE, "charges_now": False}})
    op = await Op(on).start(BUY)
    task, rows = await _card(on, op, CASHIER, "立即支付", "@e5")
    assert len(rows) == 1
    task.cancel()
