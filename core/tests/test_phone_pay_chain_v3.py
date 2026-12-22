# 付款链路三处修复（2026-11-20 用户定）：
# (1) 下一次点击是不是同一单：批准记录和现在这屏商家一致且金额一致才放行，任一边金额读不到或两边不一致就重新出卡；两边都读不到且商家一致算同一单；
#     同一件任务因金额读不到最多重新出一次卡，之后停下交给用户。
# (2) 没人在场（定时任务、主动消息…）命中批准记录也不放行。
# (3) 点过付款后收尾前读结束页：已付 / 在等用户 / 仍在收银台 / 看不出，不报已付。
# 跑：uv run pytest tests/test_phone_pay_chain_v3.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio
import json

import pytest

from pam.base.tool_api import ToolContext
from pam.phone import phone_pay, phone_use
from test_phone_pay import CONFIRM, Driver, approved_on_card, cards, confirm_with, on, wait_cards  # noqa: F401  on 是 fixture
from test_pay_flow import reader

SHOP = "甲店"


# ---------- (1) 规则边界表：每个格子一个用例 ----------
@pytest.mark.parametrize("seen,now,same", [
    ({"total_minor": 1650}, {"total_minor": 1650}, True),                       # 1 两边读到、一样
    ({"total_minor": 1650}, {"total_minor": 1750}, False),                      # 2 差 ¥1：没有容差，不等就是不一致
    ({"total_minor": 1650}, {"total_minor": 1651}, False),                      # 3 差 1 分也是不一致
    ({"total_minor": 20000}, {"total_minor": 20999}, False),                    # 4 差 4.99%：没有比例容差
    ({"total_minor": 20000}, {"total_minor": 19999}, False),                    # 5 少 1 分也是不一致
    ({"total_minor": 1650}, {"total_minor": None}, False),                      # 6 批的时候读到、现在读不到
    ({"total_minor": None}, {"total_minor": 1650}, False),                      # 7 批的时候读不到、现在读到
    ({"total_minor": None}, {"total_minor": None}, True),                       # 8 两边都读不到、商家一致：同一单（防死循环）
    ({"total_minor": None, "shop": SHOP}, {"total_minor": None, "shop": "乙店铺完全不同"}, False),  # 9 两边都读不到、商家不同
    ({"total_minor": 1650, "shop": SHOP}, {"total_minor": 1650, "shop": "乙店铺完全不同"}, False),  # 10 金额一致、商家不同
    ({"total_minor": 1650, "shop": SHOP}, {"total_minor": 1650, "shop": None}, True),              # 11 商家一边读不到不拦
])
def test_same_order_rule_table(seen, now, same):
    assert phone_pay.same_order(seen, now) is same


def test_user_edited_card_allows_a_smaller_amount_now():
    assert phone_pay.same_order({"total_minor": 3650, "total_at_most": True}, {"total_minor": 1650})


UNREAD = [e for e in CONFIRM if e[0] not in ("@e11", "@e12", "@e8", "@e9")]  # 看不到金额的确认订单页


async def test_approved_read_now_unread_recards_with_a_note(on):
    """批的时候 ¥16.5、现在读不到：不放行，出一张卡，卡上写明金额未读到。"""
    await approved_on_card(on)
    d = await Driver(on).start()
    task = asyncio.ensure_future(d.tap(UNREAD, "@e14", "极速支付"))
    (row,) = await wait_cards(on, d.run_id)
    assert not task.done() and "未读到" in json.dumps(on.sentinel.view(row)["card"], ensure_ascii=False)
    task.cancel()




async def test_approved_unread_now_read_recards(on):
    """批的时候读不到（卡上带着提醒批的）、现在读到了：金额不再一致可比，重新出卡。"""
    d = await Driver(on).start()
    task = asyncio.ensure_future(d.tap(UNREAD, "@e14", "极速支付", recheck=True))
    (row,) = await wait_cards(on, d.run_id)
    on.sentinel.decide(row["approval_id"], "allow_once")
    await asyncio.wait_for(task, 3)
    await d.end({"ok": True, "outcome": "done", "answer": "停在确认订单页"})
    d2 = await Driver(on).start()
    task = asyncio.ensure_future(d2.tap(CONFIRM, "@e14", "极速支付"))
    await wait_cards(on, d2.run_id)
    assert not task.done() and len(cards(on, d2.run_id)) == 1
    task.cancel()






# ---------- (2) 没人在场：命中批准记录也不放行 ----------
@pytest.mark.parametrize("origin", ["schedule", "proactive", "proactive_work", "hook"])
async def test_unattended_origin_hitting_a_consent_is_held_not_tapped(on, origin):
    await approved_on_card(on)
    d = await Driver(on).start()
    phone_use._by_id(d.run_id).ctx = ToolContext(session_id="main", origin=origin, turn_id=NO_TURN, allow=ALLOW_ALL)
    out = await d.tap(CONFIRM, "@e14", "极速支付")
    assert out["allowed"] is False and out["decision"] == "hold" and out["stop"] is True and cards(on, d.run_id) == []
    res = await d.end({"ok": False, "outcome": "stopped", "message": "停下了"})
    assert not out["allowed"] and cards(on, d.run_id) == []




# ---------- (3) 点过付款后的结束页 ----------
CHECKOUT = {"kind": "checkout", "shop": None, "items": [{"name": "景田饮用水18.9L/桶装水", "qty": 1, "checked": True, "subtotal": "15.5"}], "total": "16.5",
            "charges_now": True, "pay_button": "极速支付", "primary_action": {"kind": "pay", "ref": "@e14", "label": "极速支付"}, "items_complete": True}
END_PAID = [("@e1", "Text", "交易成功 ¥16.5", 500, 290)]
END_CASHIER = [("@e1", "Text", "收银台 待支付 ¥16.5", 500, 290), ("@e2", "Text", "选择支付方式", 500, 400)]
END_BLANK = [("@e1", "Text", "首页", 500, 290)]
PAGES = {"交易成功": {"kind": "other", "items": [], "total": None, "paid": True},  # 先匹配结束页（读页提示里带 App 知识，也会出现「极速支付」字样）
         "选择支付方式": {"kind": "pay", "items": CHECKOUT["items"], "total": "16.5", "paid": False},
         "极速支付": CHECKOUT}


async def _tapped_then_end(on, els, result):
    await approved_on_card(on)
    on.llm.responder = reader(PAGES)
    d = await Driver(on).start()
    task = asyncio.create_task(d.tap(CONFIRM, "@e14", "极速支付"))
    (row,) = await wait_cards(on, d.run_id)
    on.sentinel.decide(row["approval_id"], "allow_once")
    assert (await task)["allowed"]
    await d.see(els, {"action": "back"})
    res = await d.end(result)
    return res


async def test_end_page_paid_counts_as_paid(on):
    res = await _tapped_then_end(on, END_PAID, {"ok": True, "outcome": "done", "answer": "好了"})
    assert res["outcome"] == "done" and res["payment"]["end"] == "paid" and "算付完" in res["payment"]["verify"]


async def test_end_page_still_cashier_is_not_reported_paid_and_continues_free_pay(on):
    res = await _tapped_then_end(on, END_CASHIER, {"ok": True, "outcome": "done", "answer": "好了"})
    assert res["outcome"] == "unconfirmed" and res["payment"]["end"] == "free" and "不会再点" in res["next"] and "核实订单" in res["next"] and "verify" not in res["payment"]


async def test_end_page_unreadable_is_unconfirmed_and_asks_for_order_list_check(on):
    res = await _tapped_then_end(on, END_BLANK, {"ok": True, "outcome": "done", "answer": "好了"})
    assert res["outcome"] == "unconfirmed" and res["payment"]["end"] == "unconfirmed" and res["ok"] is False
    assert "订单列表" in res["next"] and "不要告诉用户已付" in res["next"] and "verify" not in res["payment"]


async def test_handed_to_user_for_password_is_left_as_needs_user(on):
    res = await _tapped_then_end(on, END_CASHIER, {"ok": False, "outcome": "needs_user", "question": "要输入支付密码，请你自己输入"})
    assert res["outcome"] == "needs_user" and res["payment"]["end"] == "user_input" and "密码" in res["question"]


@pytest.mark.parametrize("tapped,page,outcome,want", [
    (False, {"paid": True}, "done", None), (True, {"paid": True}, "done", "paid"), (True, {"kind": "pay"}, "done", "free"),
    (True, {"kind": "pay"}, "needs_user", "user_input"), (True, None, "done", "unconfirmed"), (True, {"kind": "other"}, "done", "unconfirmed"),
])
def test_pay_end_table(tapped, page, outcome, want):
    assert phone_pay.pay_end(tapped, page, outcome) == want


# ---------- G02：批准付成功后用掉 ----------
async def _paid_then_new_run(on, end_els, result):
    res = await _tapped_then_end(on, end_els, result)
    d2 = await Driver(on).start()
    task = asyncio.ensure_future(d2.tap(CONFIRM, "@e14", "极速支付"))
    for _ in range(100):
        if task.done() or cards(on, d2.run_id):
            break
        await asyncio.sleep(0.02)
    return res, d2, task


async def test_consent_is_used_up_after_paid_so_a_same_price_new_order_asks_again(on):
    res, d2, task = await _paid_then_new_run(on, END_PAID, {"ok": True, "outcome": "done", "answer": "好了"})
    assert res["payment"]["end"] == "paid"
    assert len(cards(on, d2.run_id)) == 1 and not task.done()  # 同价新单：重新出卡
    task.cancel()


async def test_uncertain_previous_result_does_not_authorize_next_request(on):
    """结束页看不出付没付成：批准不用掉（可能还要接着付），同一单后续点按照旧规则处理（点过的按钮不再点）。"""
    res, d2, task = await _paid_then_new_run(on, END_BLANK, {"ok": True, "outcome": "done", "answer": "好了"})
    assert res["payment"]["end"] == "unconfirmed" and len(cards(on, d2.run_id)) == 1 and not task.done()
    task.cancel()


async def test_consent_records_an_order_identity_from_core_facts(on):
    await approved_on_card(on)
    c = __import__("json").loads(on.db.one("SELECT facts FROM pay_consents WHERE session_id='main' AND revoked_at IS NULL ORDER BY created_at DESC")["facts"])
    assert c["origin_run"] and c["order_id"] == phone_pay.order_identity(c, c["origin_run"])
    assert phone_pay.order_identity({**c, "total_minor": 9900}, c["origin_run"]) != c["order_id"]


def test_no_difference_wording_or_trip_subtotal_warning():
    """不算差额：金额不一致的文字只写两个金额；出行票实付和票价行合计不再对比、不再提醒。"""
    page = {"total_minor": 7600, "fact_issues": [], "kind": "checkout", "trip": {"code": "G1"},
            "items": [{"name": "G1 二等", "spec": "甲", "qty": 1, "subtotal_minor": 6100, "checked": True}]}
    assert phone_pay.amount_warnings(page) == []
    txt = [x["text"] for x in phone_pay.diff({"total_minor": 1650}, {"total_minor": 1651})]
    assert txt == ["金额：你看到的是 ¥16.5，现在是 ¥16.51"] and not any("差" in t for t in txt)
    assert not hasattr(phone_pay, "TOLERANCE_MINOR") and not hasattr(phone_pay, "TOLERANCE_RATIO")
