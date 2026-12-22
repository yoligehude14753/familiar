"""规矩《付款确认》§2/§11（BRIEF 11-17「数据只来自模型」、11-18 21:45「金额走 A」）：金额 / 收银台识别里保留的正则只作校验、不作判定，不一致记「需二次确认」。

判定的位置只有读页模型：金额（total_minor）、页面类型（kind）。没有模型结果时正则读到的金额只放 regex_amount_minor 当线索，
金额读不到就不出卡不点；文字像收银台但模型没给类型，不由正则补 kind=pay。
"""
from __future__ import annotations

import json

import pytest

from pam.phone import pay_facts as pf
from pam.phone import phone_pay
from pam.phone.phone_use import Run
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext


def test_no_model_amount_is_a_hint_not_a_judgement():
    f = pf.parse("合计 ¥16.5 共1件\n提交订单")
    assert f.amount_minor is None and f.page_amount_minor == 1650 and f.issues == (pf.MODEL_MISSING,)
    assert pf.parse("没有任何金额的页面").issues == (pf.MODEL_MISSING,)


def test_regex_page_never_fills_total_or_kind():
    for text in ("合计 ¥16.5\n提交订单", "交易剩余时间 14:54\n¥16.46", "实付款 ¥25.80"):
        page = phone_pay.regex_page(text)
        assert page["total_minor"] is None and page["kind"] is None and page["paid"] is None


def test_model_amount_still_wins_and_mismatch_is_recorded():
    f = pf.parse("合计 ¥16.5", {"total_minor": 1650})
    assert f.amount_minor == 1650 and not f.issues
    g = pf.parse("合计 ¥16.5\n实付款 ¥18.0", {"total_minor": 1650})
    assert g.amount_minor == 1650 and pf.AMOUNT_MISMATCH in g.issues  # 两边不一致：采用模型的，只记录、卡上提醒


@pytest.mark.parametrize("model_kind", ["other", "cart", "pay", None])
async def test_read_page_kind_comes_from_model_despite_cashier_text(app, fake_llm, monkeypatch, model_kind):
    text = "交易剩余时间 14:54\n合计 ¥16.5\n提交订单"
    assert pf.CASHIER_PAGE.search(text)
    run = Run(token="test", run_id="regex-kind", node_id="phone-test", goal="看看订单", ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    monkeypatch.setattr(phone_pay, "_READS", {})
    monkeypatch.setattr(phone_pay, "_STATE", {})
    monkeypatch.setattr(phone_pay, "READ_RETRY_GAP_S", 0)
    fake_llm.responder = lambda m, r, t: json.dumps({"kind": model_kind, "total": "¥18.00"})
    page = await phone_pay.read_page(app, run, detail=text)
    assert fake_llm.calls
    assert page["kind"] == model_kind
    assert page["total_minor"] == 1800 and page["regex_amount_minor"] == 1650
    assert pf.AMOUNT_MISMATCH in page["fact_issues"]
