# 乘车人纳入「任务要求 vs 页面实际」的校验（plan/tasks/乘车人校验.md）：假手机脚本，乘车人姓名全是假数据。
# 一致放行；不一致 / 读不到：付款卡标红、同一单批过后后续付款点按不自动放行。
# 跑：uv run pytest tests/test_phone_pay_passenger.py
import asyncio

from pam.phone import pay_facts, phone_pay, phone_use

from test_phone_pay import cards, on  # noqa: F401  on 是 fixture
from test_pay_flow import CASHIER, CASHIER_PAGE as _CASHIER_BARE, CONFIRM, CONFIRM_PAGE, TRIP, Op, _card, reader

BUY = "在铁路12306买 11月14日 G886 北京南到上海虹桥 二等座一张，乘车人张三，一路走到付完"
CASHIER_PAGE = {**_CASHIER_BARE, "trip": CONFIRM_PAGE["trip"], "items": CONFIRM_PAGE["items"]}


def _pages(people):
    trip = {**TRIP, "people": people}
    return {"提交订单": {**CONFIRM_PAGE, "trip": trip}, "立即支付": {**CASHIER_PAGE, "trip": trip}}


def _view(on, rows):
    return on.sentinel.view(rows[0])["card"]


def _warn(card):
    return [r for r in card["rows"] if r.get("tone") == "warn" and r["label"] == "乘车人核对"]


# ---------- 纯函数 ----------
def test_passenger_check_states():
    c = pay_facts.passenger_check
    assert c(["张三"], ["张三"])[0] == pay_facts.PAX_OK
    assert c(["张三"], ["张*"])[0] == pay_facts.PAX_OK  # 页面打码：同长度、非 * 的字相同算同一人
    assert c(["张三三"], ["张*"])[0] == pay_facts.PAX_MISMATCH  # 长度不同不算
    assert c(["张三三"], ["张*三"])[0] == pay_facts.PAX_OK
    assert c(["张三"], ["李四"])[0] == pay_facts.PAX_MISMATCH
    assert c(["张三"], ["张三", "李四"])[0] == pay_facts.PAX_MISMATCH  # 多选了同行人
    assert c(["张三", "李四"], ["张三"])[0] == pay_facts.PAX_MISMATCH  # 少选
    assert c(["张三"], [])[0] == pay_facts.PAX_UNREAD and c(None, None)[0] == pay_facts.PAX_UNREAD
    assert c([], ["张三"])[0] == pay_facts.PAX_UNASKED  # 任务没点名：不核对


# ---------- 假手机脚本 ----------


async def test_mismatched_passenger_makes_red_card_and_is_never_auto_allowed(on):
    on.llm.responder = reader(_pages(["李四"]))  # 页面选的是别人
    op = await Op(on).start(BUY, passengers=["张三"])
    task, rows = await _card(on, op, CONFIRM, "提交订单", "@e7")
    card = _view(on, rows)
    assert _warn(card) and "不一致" in _warn(card)[0]["value"] and "请核对" in _warn(card)[0]["value"]
    run = next(r for r in phone_use.RUNS.values() if r.run_id == op.run_id)
    page = {"shop": None, "items": [], "trip": {**TRIP, "people": ["李四"]}}
    assert any("乘车人" in x for x in phone_pay.card_facts(phone_pay.wanted_of(run), "提交订单", page)["mismatch"])
    on.sentinel.decide(rows[0]["approval_id"], "allow_once")
    assert (await asyncio.wait_for(task, 3))["allowed"] is True
    # 用户批过这张红卡以后，收银台上的付款点按不自动放行：必须重新出卡
    t2 = asyncio.ensure_future(op.tap(CASHIER, "立即支付", "@e5"))
    for _ in range(300):
        if len(cards(on, op.run_id)) >= 2:
            break
        await asyncio.sleep(0.01)
    assert len(cards(on, op.run_id)) == 2 and not t2.done()
    assert _warn(on.sentinel.view(cards(on, op.run_id)[1])["card"])
    t2.cancel()


async def test_unread_passenger_makes_red_card_and_is_never_auto_allowed(on):
    on.llm.responder = reader(_pages([]))  # 页面读不到乘车人
    op = await Op(on).start(BUY, passengers=["张三"])
    task, rows = await _card(on, op, CONFIRM, "提交订单", "@e7")
    card = _view(on, rows)
    assert _warn(card) and "未读到" in _warn(card)[0]["value"]
    on.sentinel.decide(rows[0]["approval_id"], "allow_once")
    assert (await asyncio.wait_for(task, 3))["allowed"] is True
    t2 = asyncio.ensure_future(op.tap(CASHIER, "立即支付", "@e5"))
    for _ in range(300):
        if len(cards(on, op.run_id)) >= 2:
            break
        await asyncio.sleep(0.01)
    assert len(cards(on, op.run_id)) == 2 and not t2.done()
    t2.cancel()


async def test_unread_passenger_is_red_even_when_task_named_nobody(on):
    on.llm.responder = reader(_pages([]))
    op = await Op(on).start(BUY)  # 主模型没填 passengers
    task, rows = await _card(on, op, CONFIRM, "提交订单", "@e7")
    assert _warn(_view(on, rows)) and not task.done()
    task.cancel()


async def test_task_named_nobody_and_page_has_people_is_not_checked(on):
    on.llm.responder = reader(_pages(["张三"]))
    op = await Op(on).start(BUY)  # 没点名：和店、商品一样不核对
    task, rows = await _card(on, op, CONFIRM, "提交订单", "@e7")
    assert _warn(_view(on, rows)) == []
    task.cancel()
