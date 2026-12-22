# S-07：主动卡正文的代码层兜底——金额 / 账号（别人发来的消息类）和工具名（所有卡）命中就把那一行降级成不展示细节的话。
from __future__ import annotations

import json

import pytest

from test_proactive_exits import post, row  # noqa: F401  （app 夹具随 test_proactive_exits 的 conftest 来）

from pam.initiative import card_guard

DETAIL = "不展示细节" 


@pytest.mark.parametrize("text,kind", [
    ("房东：这个月房租 ¥3200，转到 6222021234567890123", {"money", "account"}),
    ("订单 128 元，已发货", {"money"}),
    ("付款 $45.50", {"money"}),
    ("对方发了银行卡 6222 0212 3456 7890", {"account"}),
    ("尾号 8899 的卡有一笔支出", {"account"}),
    ("账号：88776655", {"account"}),
])
def test_money_and_account_hits(text, kind):
    assert set(card_guard.hits(text, details=True, tools=set())) == kind
    assert card_guard.hits(text, details=False, tools=set()) == []  # 不是别人发来的消息类：不查金额账号


@pytest.mark.parametrize("text", [
    "对方在问你周末去不去", "订单有变化", "共 3 件，明天到", "周六 10:30 在 3 号楼", "版本 1.2.3 发布了", "手机号后四位 5566",
    "你有 2 条新消息", "水快喝完了，订两桶", "https://example.com/a.txt",
])
def test_plain_text_is_not_flagged(text):
    assert card_guard.hits(text, details=True, tools={"file.write", "web_search"}) == []


def test_tool_names_are_found_by_registry_not_by_shape():
    tools = {"file.write", "browser.open", "web_search"}
    assert card_guard.hits("我用 file.write 写了一份", details=False, tools=tools) == ["tool"]
    assert card_guard.hits("调了 web_search 查了一下", details=False, tools=tools) == ["tool"]
    assert card_guard.hits("发给你一个 notes.txt 和 a.com", details=False, tools=tools) == []
    assert card_guard.hits("prefile.writer 不算", details=False, tools=tools) == []


def test_guard_downgrades_only_the_hit_line(app):
    seen, did, found = card_guard.guard(app, kind="event:message", origin="event:wechat:LL", seen="LL：房租 ¥3200，转 6222021234567890123", did="要我提醒你周五前转吗？")
    assert "细节" in seen and "3200" not in seen and did == "要我提醒你周五前转吗？" and set(found) == {"seen"}
    seen, did, found = card_guard.guard(app, kind="event:order", origin="", seen="快递到了", did="订单合计 128 元，要我取件码发你吗？")
    assert seen == "快递到了" and "细节" in did and "128" not in did and set(found) == {"did"}
    seen, did, found = card_guard.guard(app, kind="event:message", origin="", seen="朋友问周末去不去", did="要我回一句吗？")
    assert (seen, did, found) == ("朋友问周末去不去", "要我回一句吗？", {})
    # 不是别人发来的消息类（自己办成的事）：金额不查；工具名照查
    seen, did, found = card_guard.guard(app, kind="material", origin="", seen="整理了报价", did="共 5 项，合计 1280 元，已存成表格")
    assert found == {} and "1280" in did
    seen, did, found = card_guard.guard(app, kind="material", origin="", seen="整理了报价", did="用 file.write 存成了表格")
    assert "细节" in did and set(found) == {"did"}


def test_post_applies_guard_and_records_kinds_only(app):
    it = post(app, exit="one_step", topic="房租", kind="event:message", seen="房东：房租 ¥3200，转 6222021234567890123", did="要我提醒你周五前转吗？",
              button=("好，提醒", "confirm"))
    r = row(app, it["item_id"])
    assert "3200" not in r["seen"] and "6222" not in r["seen"] and "细节" in r["seen"] and r["did"] == "要我提醒你周五前转吗？"
    pl = json.loads(r["payload"])
    assert pl["guarded"] == {"seen": ["money", "account"]}  # 只记种类，不记原文
    ok = post(app, exit="one_step", topic="水", kind="event:message", seen="室友：水快喝完了", did="要我订两桶吗？", button=("好", "confirm"))
    assert row(app, ok["item_id"])["seen"] == "室友：水快喝完了" and "guarded" not in json.loads(row(app, ok["item_id"])["payload"])
