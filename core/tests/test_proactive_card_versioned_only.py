# 主动卡执行只剩版本化一条路（开发清单工单 C）：confirm / go 必须带 card_revision + request_id；历史卡（版本 0）先 review 建第 1 版；
# 目标页「替我做」和聊天里口头同意都走同一个 attempt 认领，执行只读认领时冻结的快照。
from __future__ import annotations

import asyncio

import pytest
from card_click import click
from test_proactive_exits import daytime, post  # noqa: F401  daytime：白天，卡直接进主聊天
from test_reply_tools import CARD, call

from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc


def confirm_card(app, **overrides):
    return post(app, **{**CARD, **overrides})


def queued_inputs(app, item_id):
    return app.db.one("SELECT COUNT(*) AS n FROM hybrid_inputs WHERE json_extract(meta, '$.proactive_item')=?", (item_id,))["n"]


def attempts(app, item_id):
    return app.db.all("SELECT attempt_id, card_revision, via, message_id, snapshot FROM proactive_action_attempts WHERE item_id=?", (item_id,))


def make_historical(app, item_id):
    """把卡变回升级前留下的样子：版本 0、没有快照。"""
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET card_revision=0, action_snapshot=NULL WHERE item_id=?", (item_id,))


@pytest.mark.parametrize("identity", [{}, {"card_revision": 1}, {"request_id": "only-request"}])
async def test_confirm_without_revision_and_request_is_rejected_and_nothing_queued(app, identity):
    item = confirm_card(app)
    act = Rpc(app, background=lambda c: None).handler("proactive.card.act")
    with pytest.raises(RpcError) as raised:
        await act({"item_id": item["item_id"], "action": "confirm", **identity}, None)
    assert raised.value.code == "bad_request" and "更新 App" in str(raised.value)
    assert app.proactive_exits.get(item["item_id"])["status"] == "new"
    assert queued_inputs(app, item["item_id"]) == 0 and attempts(app, item["item_id"]) == []


async def test_new_card_starts_at_revision_one_with_visible_snapshot(app):
    item = confirm_card(app)
    assert item["card_revision"] == 1
    snapshot = item["action_snapshot"]
    assert snapshot["instruction"] == CARD["do"] and snapshot["button_label"] == CARD["button"][0]
    assert snapshot["actor"] == "LL" and snapshot["action"] == "confirm"


async def test_historical_card_cannot_execute_until_reviewed(app):
    ex = app.proactive_exits
    iid = confirm_card(app)["item_id"]
    make_historical(app, iid)
    historical = ex.get(iid)
    assert historical["card_revision"] == 0 and historical["action_snapshot"] is None

    refused = await click(ex, iid, card_revision=0)
    assert not refused["accepted"] and refused["reason"] == "needs_review"
    assert queued_inputs(app, iid) == 0 and attempts(app, iid) == [] and ex.get(iid)["status"] == "new"

    reviewed = await Rpc(app, background=lambda c: None).handler("proactive.card.review")({"item_id": iid}, None)
    assert reviewed["reviewed"] and reviewed["item"]["card_revision"] == 1
    assert reviewed["item"]["action_snapshot"]["instruction"] == CARD["do"]

    accepted = await click(ex, iid, card_revision=reviewed["item"]["card_revision"])
    assert accepted["accepted"] and queued_inputs(app, iid) == 1


async def test_review_creates_revision_one_only_once_under_concurrency(app):
    ex = app.proactive_exits
    iid = confirm_card(app)["item_id"]
    make_historical(app, iid)
    results = await asyncio.gather(*(asyncio.to_thread(ex.review, iid) for _ in range(6)))
    assert sum(1 for result in results if result["reviewed"]) == 1
    assert {result["item"]["card_revision"] for result in results} == {1}
    assert ex.review(iid)["reviewed"] is False  # 已有版本的再 review 原样返回


async def test_review_does_not_touch_acted_cards(app):
    ex = app.proactive_exits
    iid = confirm_card(app)["item_id"]
    await click(ex, iid)
    make_historical(app, iid)
    result = ex.review(iid)
    assert not result["reviewed"] and result["item"]["card_revision"] == 0


async def test_card_mutated_after_display_cannot_execute_old_revision(app):
    ex = app.proactive_exits
    shown = confirm_card(app)
    updated = ex.update_card(shown["item_id"], seen="LL 又说：改到明天下午四点")
    assert updated["card_revision"] == shown["card_revision"] + 1

    stale = await click(ex, shown["item_id"], card_revision=shown["card_revision"])
    assert not stale["accepted"] and stale["reason"] == "stale_card"
    assert queued_inputs(app, shown["item_id"]) == 0

    current = await click(ex, shown["item_id"], card_revision=updated["card_revision"])
    [attempt] = attempts(app, shown["item_id"])
    assert current["accepted"] and attempt["card_revision"] == updated["card_revision"]
    snapshot = ex.attempt_snapshot(attempt["attempt_id"])
    assert snapshot["seen"] == "LL 又说：改到明天下午四点"
    # 认领之后卡行再被改，执行侧读到的仍是认领时冻结的那一版
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET do='别的事' WHERE item_id=?", (shown["item_id"],))
    context = ex.confirm_context(shown["item_id"], attempt["attempt_id"])
    assert CARD["do"] in context["said"] and "别的事" not in context["text"]


async def test_verbal_accept_claims_an_attempt_with_the_visible_snapshot(app):
    item = confirm_card(app)
    out, ctx = await call(app, "proactivity", said="好，就这么办", action="card_accept", item_id=item["item_id"])
    assert out["accepted"] and out["do"] == CARD["do"]
    [attempt] = attempts(app, item["item_id"])
    assert attempt["via"] == "chat" and attempt["card_revision"] == item["card_revision"]
    assert attempt["message_id"] == ctx.turn["input_id"]  # 借用他这句话的消息，不另排点击消息
    assert queued_inputs(app, item["item_id"]) == 0
    assert ctx.turn["proactive"]["attempt_id"] == attempt["attempt_id"]
    assert app.proactive_exits.attempt_snapshot(attempt["attempt_id"])["instruction"] == CARD["do"]


async def test_verbal_accept_refused_when_card_changed_after_he_saw_it(app):
    item = confirm_card(app)
    with app.db.write() as c:  # 卡在他看过之后被改了，对话里那条还是旧的一版
        c.execute("UPDATE proactive_exits SET card_revision=card_revision+1 WHERE item_id=?", (item["item_id"],))
    out, ctx = await call(app, "proactivity", said="好", action="card_accept", item_id=item["item_id"])
    assert out["error"] == "card_version_unclear" and "proactive" not in ctx.turn
    assert attempts(app, item["item_id"]) == [] and app.proactive_exits.get(item["item_id"])["status"] == "new"


async def test_verbal_accept_refused_for_historical_card(app):
    item = confirm_card(app)
    make_historical(app, item["item_id"])
    out, _ = await call(app, "proactivity", said="好", action="card_accept", item_id=item["item_id"])
    assert out.get("error") and attempts(app, item["item_id"]) == []
