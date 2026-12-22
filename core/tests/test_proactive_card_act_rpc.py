# RPC 路由层参数透传验证（test_proactive_card_act_rpc.py）
# 覆盖：proactive.card.act 路由把 card_revision / request_id / retry_of 正确透传到 ex.act()，
# 包括类型校验和旧端（不带新字段）兼容路径。
# 不重复 test_proactive_card_claims.py 里的 ex.act() 内部逻辑测试。
from __future__ import annotations

import sqlite3

import pytest
from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc
from pam.store.db import new_id
from test_proactive_exits import daytime, post  # noqa: F401  daytime fixture


CONFIRM_CARD = dict(
    exit="one_step",
    topic="回复开会",
    kind="event:message",
    seen="LL：明天下午三点开会，收到回一下",
    did="要我回 LL 说收到吗？",
    do="给 LL 回消息：收到，明天三点见",
    button=("好，回她", "confirm"),
    dismiss="不用",
)


def make_confirm_card(app):
    return post(app, **CONFIRM_CARD)


def rpc_handler(app):
    return Rpc(app, background=lambda c: None).handler("proactive.card.act")


def set_card_revision(app, item_id: str, revision: int) -> None:
    with app.db.write() as cursor:
        cursor.execute(
            "UPDATE proactive_exits SET card_revision=? WHERE item_id=?",
            (revision, item_id),
        )


# ---------- 非执行动作：契约不变 ----------


async def test_old_style_act_without_new_params_still_works(app):
    """非执行动作（open）不需要 card_revision / request_id，照原契约返回 item 和 file。"""
    aid = app.artifacts.create("测试产物", "# 内容", session_id=None)["artifact_id"]
    item = post(app, artifact_id=aid)

    result = await rpc_handler(app)({"item_id": item["item_id"], "action": "open"}, None)

    assert result["item"]["item_id"] == item["item_id"]
    assert result["item"]["status"] == "acted"
    assert result["file"]["artifact_id"] == aid


# ---------- card_revision 类型校验 ----------


@pytest.mark.parametrize("revision", ["not_a_number", 0.9, False])
async def test_non_integer_card_revision_returns_bad_request(app, revision):
    """card_revision 不是整数时 RPC 层直接报 bad_request，不进 ex.act()。"""
    item = make_confirm_card(app)

    with pytest.raises(RpcError) as exc_info:
        await rpc_handler(app)(
            {"item_id": item["item_id"], "action": "confirm", "card_revision": revision, "request_id": new_id("req")},
            None,
        )

    assert exc_info.value.code == "bad_request"
    assert app.proactive_exits.get(item["item_id"])["status"] == "new"


async def test_integer_string_card_revision_is_accepted(app):
    """card_revision 传了整数字符串 '1' 时，int() 转换成功，不报 bad_request。"""
    item = make_confirm_card(app)
    set_card_revision(app, item["item_id"], 1)

    result = await rpc_handler(app)(
        {
            "item_id": item["item_id"],
            "action": "confirm",
            "card_revision": "1",
            "request_id": new_id("req"),
        },
        None,
    )
    assert "item" in result


# ---------- request_id 长度校验 ----------


async def test_empty_request_id_returns_bad_request(app):
    """request_id 是空串时 RPC 层报 bad_request（长度须 1–128）。"""
    item = make_confirm_card(app)
    set_card_revision(app, item["item_id"], 1)

    with pytest.raises(RpcError) as exc_info:
        await rpc_handler(app)(
            {"item_id": item["item_id"], "action": "confirm", "card_revision": 1, "request_id": ""},
            None,
        )

    assert exc_info.value.code == "bad_request"


async def test_overlong_request_id_returns_bad_request(app):
    """request_id 超过 128 字符时 RPC 层报 bad_request。"""
    item = make_confirm_card(app)
    set_card_revision(app, item["item_id"], 1)

    with pytest.raises(RpcError) as exc_info:
        await rpc_handler(app)(
            {
                "item_id": item["item_id"],
                "action": "confirm",
                "card_revision": 1,
                "request_id": "x" * 129,
            },
            None,
        )

    assert exc_info.value.code == "bad_request"


async def test_max_length_request_id_is_accepted(app):
    """request_id 恰好 128 字符是合法的。"""
    item = make_confirm_card(app)
    set_card_revision(app, item["item_id"], 1)

    result = await rpc_handler(app)(
        {
            "item_id": item["item_id"],
            "action": "confirm",
            "card_revision": 1,
            "request_id": "a" * 128,
        },
        None,
    )
    assert "item" in result


# ---------- 原子认领路径：三个新字段全部传入 ex.act() ----------


async def test_card_revision_and_request_id_reach_claim_path(app):
    """card_revision + request_id 经路由透传后触发 _claim，返回 accepted/attempt_id/message_id。"""
    item = make_confirm_card(app)
    set_card_revision(app, item["item_id"], 1)
    request_id = new_id("req")

    result = await rpc_handler(app)(
        {"item_id": item["item_id"], "action": "confirm", "card_revision": 1, "request_id": request_id},
        None,
    )

    assert result.get("accepted") is True
    assert result.get("attempt_id") is not None
    assert result.get("message_id") is not None
    assert result["item"]["item_id"] == item["item_id"]


async def test_duplicate_request_id_returns_original_ack(app):
    """同一 request_id 第二次发送返回与第一次相同的 attempt_id 和 message_id（幂等）。"""
    item = make_confirm_card(app)
    item_id = item["item_id"]
    set_card_revision(app, item_id, 1)
    request_id = new_id("req")

    first = await rpc_handler(app)(
        {"item_id": item_id, "action": "confirm", "card_revision": 1, "request_id": request_id},
        None,
    )
    second = await rpc_handler(app)(
        {"item_id": item_id, "action": "confirm", "card_revision": 1, "request_id": request_id},
        None,
    )

    assert first["attempt_id"] == second["attempt_id"]
    assert first["message_id"] == second["message_id"]
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_action_attempts")["n"] == 1


async def test_replay_of_stale_card_stays_rejected_when_revision_matches(app):
    card = make_confirm_card(app)
    params = {"item_id": card["item_id"], "action": "confirm", "card_revision": 2, "request_id": new_id("req")}
    act = rpc_handler(app)

    rejected = await act(params, None)
    assert rejected["accepted"] is False
    assert rejected["reason"] == "stale_card"

    set_card_revision(app, card["item_id"], 2)
    replay = await act(params, None)
    assert replay == {**rejected, "item": replay["item"]}
    assert replay["item"]["card_revision"] == 2
    assert replay["item"]["status"] == "new"
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_action_attempts")["n"] == 0


async def test_retry_of_forwarded_with_nonexistent_parent_returns_stale_attempt(app):
    """retry_of 字段经路由透传到 ex.act()：传一个不存在的 attempt_id 时 _claim 返回 stale_attempt。"""
    item = make_confirm_card(app)
    item_id = item["item_id"]
    set_card_revision(app, item_id, 1)

    result = await rpc_handler(app)(
        {
            "item_id": item_id,
            "action": "confirm",
            "card_revision": 1,
            "request_id": new_id("req"),
            "retry_of": new_id("att"),
        },
        None,
    )

    assert result.get("accepted") is False
    assert result.get("reason") == "stale_attempt"


async def test_claim_rollback_does_not_publish_or_start_a_turn(app):
    card = make_confirm_card(app)
    sid = app.session_store.main_session_id()
    params = {"item_id": card["item_id"], "action": "confirm", "card_revision": card["card_revision"], "request_id": "rollback"}
    with app.db.write() as c:
        c.execute("CREATE TRIGGER abort_card_ack BEFORE INSERT ON proactive_action_requests "
                  "BEGIN SELECT RAISE(ABORT, 'late claim failure'); END")
    events = []
    app.bus.observe(events.append)
    assert not app.agent.busy(sid)
    with pytest.raises(sqlite3.IntegrityError, match="late claim failure"):
        await rpc_handler(app)(params, None)
    assert events == []
    assert not app.agent.busy(sid)
    assert app.agent.queue.queue_items(sid) == []
    assert app.db.one("SELECT count(*) n FROM messages WHERE json_extract(meta,'$.proactive_item')=?", (card["item_id"],))["n"] == 0
    assert app.db.one("SELECT count(*) n FROM proactive_action_attempts")["n"] == 0
    assert app.proactive_exits.get(card["item_id"])["status"] == "new"


async def test_committed_click_emits_one_accept_and_dropped_message_can_retry(app, monkeypatch):
    from pam.store.events import PROACTIVE_OFFER_ACTED

    card = make_confirm_card(app)
    sid = app.session_store.main_session_id()
    # 令新输入按真实排队路径等待，随后由用户从聊天删除。
    monkeypatch.setattr(app.agent.queue, "draining", lambda: True)
    offers = []
    starts = []
    def observe(event):
        if event["event"] == PROACTIVE_OFFER_ACTED and event["payload"].get("item_id") == card["item_id"]:
            offers.append(event["payload"]["action"])
        if event["event"] == "delta.message_start" and event["payload"].get("role") == "user":
            starts.append((event["payload"]["message_id"], app.db.in_write()))
    app.bus.observe(observe)
    rpc = Rpc(app, background=app.hybrid.background)
    act = rpc.handler("proactive.card.act")
    params = {"item_id": card["item_id"], "action": "confirm", "card_revision": card["card_revision"], "request_id": "first"}
    first = await act(params, None)
    assert first["accepted"] and first["message_id"] in app.agent.queue.waiting_ids(sid)
    assert (await act(params, None))["message_id"] == first["message_id"]
    await rpc.handler("messages.delete")({"message_id": first["message_id"]}, None)
    assert app.proactive_exits.get(card["item_id"])["progress"]["state"] == "failed"
    retry = await act({**params, "request_id": "retry", "retry_of": first["attempt_id"]}, None)
    assert retry["accepted"] and retry["attempt_id"] != first["attempt_id"]
    assert app.agent.queue.waiting_ids(sid) == {retry["message_id"]}
    assert offers == ["accepted"]
    assert starts == [(first["message_id"], False), (retry["message_id"], False)]


async def test_discovery_and_stale_ack_expose_current_revision(app):
    card = make_confirm_card(app)
    iid = card["item_id"]
    rpc = Rpc(app, background=lambda c: None)
    listing = rpc.handler("proactive.discover.list")
    shown = next(row for row in (await listing({}, None))["items"] if row["item_id"] == iid)
    assert shown["card_revision"] == 1 and shown["action_snapshot"]["instruction"] == card["action_snapshot"]["instruction"]
    app.proactive_exits.update_card(iid, seen="更新后的会议时间")
    item = next(row for row in (await listing({}, None))["items"] if row["item_id"] == iid)
    assert item["card_revision"] == 2 and item["action_snapshot"]["seen"] == "更新后的会议时间"
    ack = await rpc.handler("proactive.card.act")(
        {"item_id": iid, "action": "confirm", "card_revision": 1, "request_id": "outdated"}, None)
    assert ack["reason"] == "stale_card" and not ack["accepted"]
    assert ack["card_revision"] == 1 and ack["item"]["card_revision"] == item["card_revision"]
