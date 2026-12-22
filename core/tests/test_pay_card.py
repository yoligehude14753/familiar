"""付款卡展示行（pay_card.py）：库里存的卡经 sentinel.view 补上 rows / review_on，和跨端契约样例 proto/fixtures/approval_cards/cards.json 一致；
web（web/test/payCard.test.ts）和 Android（PayCardContractTest）拿同一份样例断言渲染出的文字。"""
import json
import time
from pathlib import Path

import pytest

from pam.phone import pay_card

FIXTURE = Path(__file__).resolve().parents[2] / "proto" / "fixtures" / "approval_cards" / "cards.json"
CASES = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]


def _row(case: dict) -> dict:
    a = case["approval"]
    return {"approval_id": a["approval_id"], "tool": "device.invoke", "payload": json.dumps({"node_id": "n", "command": "phone.task.tap", "params": {}}),
            "scope": "{}", "origin": "chat", "session_id": "main", "status": a["status"], "decision": a["decision"], "edited_payload": None,
            "created_at": time.time(), "decided_at": None, "card": json.dumps(case["stored_card"], ensure_ascii=False), "message_id": None, "job_id": None, "idea_id": None}


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_view_adds_the_same_rows_as_the_contract(app, case):
    card = app.sentinel.view(_row(case))["card"]
    assert card["rows"] == case["approval"]["card"]["rows"]
    assert card["review_on"] == case["approval"]["card"]["review_on"]
    # 端上要显示的每一行都在 rows 里：标签按 key 换语言，值照 Core 原文
    assert [(r["key"], r["value"]) for r in card["rows"]] == [(r["key"], r["value"]) for r in case["expect"]["rows"]]


def test_four_items_always_come_first_on_phone_cards():
    for case in CASES:
        keys = [r["key"] for r in case["approval"]["card"]["rows"]]
        if case["approval"]["card"]["review_on"] == "phone":
            assert keys[:4] == ["items", "amount", "address", "eta"], case["name"]
        assert keys.count("amount") == 1  # 老卡 fields 里的「金额」不重复列


def test_unread_parts_are_marked_warn_and_estimates_say_so():
    rows = pay_card.rows({"kind": "payment", "phone_run": "p", "items": [], "amount_minor": None, "fields": []})
    assert {r["key"]: r.get("tone") for r in rows} == {"items": "warn", "amount": "warn", "address": "warn", "eta": "warn"}
    from pam.phone import phone_pay
    assert phone_pay.eta_text({"eta": {"text": "约 1 小时", "estimated": True}}).endswith(pay_card.ESTIMATED)
    assert phone_pay.eta_text({}) == pay_card.NO_ETA


def test_money_formats():
    assert pay_card.money(1646, "CNY") == "¥16.46"
    assert pay_card.money(5900, "usd") == "$59.00"
    assert pay_card.money(500, "JPY") == "¥500"
    assert pay_card.money(1234, "XYZ") == "12.34 XYZ"
    assert pay_card.money(None, "", 12.5) == "12.5"
    assert pay_card.money(None, "CNY") == ""


def test_edited_lines_show_only_what_is_kept():
    rows = pay_card.rows({"kind": "payment", "phone_run": "p", "amount_minor": 600, "currency": "CNY",
                          "lines": [{"name": "甲", "qty": 2, "keep": True}, {"name": "乙", "spec": "大", "qty": 1, "keep": False}]})
    assert rows[0] == {"key": "items", "label": "商品", "value": "甲 ×2"}


def test_has_amount():
    assert pay_card.has_amount({"amount_minor": 100}) and pay_card.has_amount({"amount": 9.9})
    assert not pay_card.has_amount({}) and not pay_card.has_amount({"amount_minor": 100, "amount_missing": True})
    assert not pay_card.has_amount({"amount_minor": True})
