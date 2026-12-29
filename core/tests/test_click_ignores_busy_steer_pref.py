# 主动卡要独立记执行结果，必须排队；普通点击可以插入。
from __future__ import annotations
from card_click import click, retry_click  # noqa: F401

import json
import pytest

from test_chat_steer import idle, rpc, running_turn


async def test_proactive_card_click_is_queued_not_steered_even_when_pref_is_steer(app, fake_llm):
    from test_proactive_card_run import card

    r, _a, release = await running_turn(app, fake_llm, first="第一句的回复")
    app.db.kv_set("reply.busy_send", "steer")
    it = card(app)
    sid = app.session_store.main_session_id()
    await click(app.proactive_exits, it["item_id"], "confirm")
    [mid] = app.agent.queue.waiting_ids(sid)
    row = app.db.one("SELECT meta, run FROM hybrid_inputs WHERE message_id=?", (mid,))
    run = json.loads(row["run"])
    assert not run.get("steer"), "点主动卡的主按钮被并进了正在跑的那一轮：隐藏说明和卡 id 丢了，卡停在排队中"
    assert "card_do" not in json.loads(row["meta"]) and json.loads(row["meta"])["proactive_item"] == it["item_id"]
    release.set()
    await idle(app)
    got = app.db.one("SELECT run_state FROM proactive_exits WHERE item_id=?", (it["item_id"],))
    assert got["run_state"] != "queued", "那一轮开工后卡不该还停在排队中"


async def test_plain_typed_message_under_steer_pref_preempts_when_full(app, fake_llm):
    r, a, release = await running_turn(app, fake_llm, first="第一句的回复")
    app.db.kv_set("reply.busy_send", "steer")
    holder = app.agent.turns.holder("main")
    c = await r.call("chat.stream", {"text": "补一句"})
    # Steer 新语义：并发满时高优先级待入槽并定向抢占最后一个在跑的用户 turn（不再并入旧回合）
    assert c["delivery"] == "queue" and c["queued"] is True and c["admission"] == "preempt"
    assert c["preempted"] == holder.turn_id and holder.cancelled
    release.set()
    await idle(app)


async def test_steer_now_refuses_a_queued_card_click(app, fake_llm):
    from test_proactive_card_run import card

    r, _a, release = await running_turn(app, fake_llm, first="第一句的回复")
    it = card(app)
    sid = app.session_store.main_session_id()
    await click(app.proactive_exits, it["item_id"], "confirm")  # 设置是 queue：排着
    [mid] = app.agent.queue.waiting_ids(sid)
    out = await r.call("chat.queue.steer_now", {"session_id": sid, "message_id": mid})
    assert out["delivery"] == "queue" and out["steer"] == {"state": "rejected"}
    assert not json.loads(app.db.one("SELECT meta, run FROM hybrid_inputs WHERE message_id=?", (mid,))["run"]).get("steer")
    release.set()
    await idle(app)


async def test_deleting_the_queued_card_click_settles_the_card_and_it_can_be_clicked_again(app, fake_llm):
    """F2：点主动卡排进队列的那一句被删了：卡不能一直停在「排队中」（点不了也不会变）。"""
    from pam.chat.sessions import delete_message
    from test_proactive_card_run import card

    r, _a, release = await running_turn(app, fake_llm, first="第一句的回复")
    it = card(app)
    sid = app.session_store.main_session_id()
    await click(app.proactive_exits, it["item_id"], "confirm")
    [mid] = app.agent.queue.waiting_ids(sid)
    assert app.proactive_exits.get(it["item_id"])["progress"]["state"] == "queued"
    delete_message(app, mid)
    assert not app.agent.queue.waiting_ids(sid)
    prog = app.proactive_exits.get(it["item_id"])["progress"]
    assert prog["state"] == "failed", "排着的那句被删了，卡还停在排队中"
    out = await retry_click(app.proactive_exits, it["item_id"])  # 和没办成一样：以失败的那次为父显式再做一次
    assert out["session_id"] == sid and len(app.agent.queue.waiting_ids(sid)) == 1
    release.set()
    await idle(app)


@pytest.fixture(autouse=True)
def _single_slot_dynamic_limit(monkeypatch):
    """这些用例覆盖单槽下的排队 / 顺序语义：把动态并发上限固定为 1（多槽并发由 test_v0642_d1_main_concurrency 覆盖）。"""
    from pam.model import concurrency
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 1)
