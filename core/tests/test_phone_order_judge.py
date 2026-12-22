# 下单前先查账里有没有同一单（11-20 携程 G1063：占座成功的订单还在倒计时，聊天按旧信息又派了「订一张火车票」，只因导航失败才没重复占座）。
# 用 test_phone_pay 的假操作器回放：先有一个任务在详情页读到「G1063 待付款、支付剩余 07分23秒」，它收尾后，新任务走到确认订单页点提交主按钮（立即预订）——
# 不点，告诉操作器这一单已经下过、去订单页核实 / 付款；同一任务第二次再点就停下交回。别的车次不受影响。
# 跑：uv run pytest tests/test_phone_order_judge.py
import asyncio

import pytest

from pam.phone import phone_pay
from test_phone_pay import Driver, PKG, TICKET_HEAD, cards, on, reader, wait_cards  # noqa: F401  on 是 fixture

TRIP = {"code": "G1063", "date": "11月21日 周六", "from": "北京南 09:28", "to": "天津南 10:02", "seat": "二等", "people": ["示例乘客"]}
ITEMS = [{"name": "G1063 二等", "spec": "示例乘客", "qty": 1, "subtotal": "64", "checked": True, "wanted": True}]
DETAIL = {"kind": "pay", "total": "64", "pay_button": "普通支付", "charges_now": True, "trip": TRIP, "items": ITEMS, "pay_left": "07分23秒",
          "primary_action": {"kind": "pay", "ref": None, "label": "普通支付"}}
BOOK = {"kind": "checkout", "total": "64", "pay_button": "立即预订", "charges_now": False, "trip": TRIP, "items": ITEMS,
        "primary_action": {"kind": "submit_order", "ref": None, "label": "立即预订"}}
OTHER = {**BOOK, "trip": {**TRIP, "code": "G748", "date": "11月22日 周日"}, "items": [{**ITEMS[0], "name": "G748 二等"}]}
PAY_EL = TICKET_HEAD + [("@e65", "Button", "普通支付", 850, 950)]
BOOK_EL = TICKET_HEAD + [("@e66", "Button", "立即预订", 850, 950)]


async def first_task_reads_the_unpaid_order(on):
    """1e72：下单成功后在待付款详情页点「普通支付」，出了付款卡，任务收尾；订单账里记下 G1063 待付款、剩余 07分23秒。"""
    on.llm.responder = reader(DETAIL)
    a = await Driver(on).start("付款")
    task = asyncio.ensure_future(a.tap(PAY_EL, "@e65", "普通支付"))
    await wait_cards(on, a.run_id)
    task.cancel()
    await a.end({"ok": True, "outcome": "needs_user", "message": "等你在付款卡上批"})
    (o,) = [x for x in phone_pay.orders(on) if x["status"] == "pending"]
    assert 0 < o["deadline"] - phone_pay.now() <= 443 and o["facts"]["trip"]["code"] == "G1063"
    return a


async def test_submitting_an_order_that_already_exists_unpaid_is_stopped(on):
    await first_task_reads_the_unpaid_order(on)
    on.llm.responder = reader(BOOK)
    b = await Driver(on).start("订一张火车票 G1063 2026-11-21")
    n = len(cards(on))
    out = await b.tap(BOOK_EL, "@e66", "立即预订")
    assert out["allowed"] is False and "已经下过、还没付" in out["feedback"] and "不要重新下单" in out["feedback"] and "支付剩余约" in out["feedback"]
    assert len(cards(on)) == n and not out.get("stop")  # 没出卡、没点；先让操作器去订单页核实 / 付款
    again = await b.tap(BOOK_EL, "@e66", "立即预订")
    assert again["allowed"] is False and again["stop"] is True  # 第二次还点：停下交回，不让它在提交订单上打转
    res = await b.end({"ok": False, "outcome": "stopped", "message": "停下"})
    assert res["payment"]["state"] == "duplicate_order"


async def test_a_different_train_is_not_stopped(on):
    await first_task_reads_the_unpaid_order(on)
    on.llm.responder = reader(OTHER)
    b = await Driver(on).start("订一张火车票 G748 2026-11-22")
    out = await b.tap(BOOK_EL, "@e66", "立即预订")
    assert out["allowed"] is True and out["decision"] == "not_payment"


async def test_same_train_for_another_passenger_is_not_stopped(on):
    await first_task_reads_the_unpaid_order(on)
    on.llm.responder = reader({**BOOK, "trip": {**TRIP, "people": ["另一位乘客"]}})
    b = await Driver(on).start("再给另一位订一张 G1063 2026-11-21")
    out = await b.tap(BOOK_EL, "@e66", "立即预订")
    assert out["allowed"] is True and out["decision"] == "not_payment", out


async def test_an_order_whose_countdown_ran_out_can_be_booked_again(on, monkeypatch):
    await first_task_reads_the_unpaid_order(on)
    real = phone_pay.now
    monkeypatch.setattr(phone_pay, "now", lambda: real() + 3600)  # 倒计时早已到点：订单已被取消，不再拦重新下单
    on.llm.responder = reader(BOOK)
    b = await Driver(on).start("订一张火车票 G1063 2026-11-21")
    out = await b.tap(BOOK_EL, "@e66", "立即预订")
    assert out["allowed"] is True and out["decision"] == "not_payment"
