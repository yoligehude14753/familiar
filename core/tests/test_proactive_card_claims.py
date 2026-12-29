# 卡片身份与原子认领（开发清单工单 C 验收断言）
from __future__ import annotations
from card_click import click, retry_click  # noqa: F401

import asyncio
import sqlite3

import pytest
from test_proactive_exits import daytime, post  # noqa: F401  daytime: 白天，卡直接进主聊天

from pam.store.db import dumps, new_id

CARD = dict(
    exit="one_step",
    topic="回复开会",
    kind="event:message",
    seen="LL：明天下午三点开会，收到回一下",
    did="要我回 LL 说收到吗？",
    do="给 bob@example.com 发消息：收到，明天三点见",
    button=("好，回她", "confirm"),
    dismiss="不用",
    payload={"actor": "LL", "conversation": "LL", "body": "明天下午三点开会，收到回一下"},
)


def make_card(app, **overrides):
    return post(app, **{**CARD, **overrides})


def count_attempts(app):
    return app.db.one("SELECT COUNT(*) AS n FROM proactive_action_attempts")["n"]


def count_requests(app):
    return app.db.one("SELECT COUNT(*) AS n FROM proactive_action_requests")["n"]


def count_queued_inputs_for_card(app, item_id):
    return app.db.one(
        "SELECT COUNT(*) AS n FROM hybrid_inputs WHERE json_extract(meta, '$.proactive_item')=?",
        (item_id,),
    )["n"]


def count_click_messages_for_card(app, item_id):
    return app.db.one(
        "SELECT COUNT(*) AS n FROM messages WHERE json_extract(meta, '$.proactive_item')=?",
        (item_id,),
    )["n"]


def current_max_event_seq(app):
    row = app.db.one("SELECT MAX(seq) AS max_seq FROM events")
    return row["max_seq"] if row else None


# ---------- 场景 1：提交失败无残留 ----------


async def test_commit_failure_leaves_no_residue_in_any_table(app, monkeypatch):
    """最外层提交失败（hybrid_inputs 写入前注入 ABORT 触发器）：
    proactive_exits 状态不变（status='new'）、proactive_action_attempts 和
    proactive_action_requests 均无新行、事件序号不增、队列和点击消息都是零。"""
    item = make_card(app)
    item_id = item["item_id"]

    seq_before = current_max_event_seq(app)

    with app.db.write() as cursor:
        cursor.execute(
            "CREATE TRIGGER abort_hybrid_insert BEFORE INSERT ON hybrid_inputs "
            "BEGIN SELECT RAISE(ABORT, 'injected commit failure'); END"
        )

    with pytest.raises(sqlite3.IntegrityError, match="injected commit failure"):
        await click(app.proactive_exits, item_id, "confirm")

    with app.db.write() as cursor:
        cursor.execute("DROP TRIGGER abort_hybrid_insert")

    exit_row = app.db.one("SELECT status, run_state FROM proactive_exits WHERE item_id=?", (item_id,))
    assert exit_row["status"] == "new", "失败后 proactive_exits 不应变为 acted"
    assert exit_row["run_state"] is None, "失败后 run_state 不应被改写"

    assert count_attempts(app) == 0, "失败后 proactive_action_attempts 不应有任何行"
    assert count_requests(app) == 0, "失败后 proactive_action_requests 不应有任何行"

    assert count_queued_inputs_for_card(app, item_id) == 0, "失败后 hybrid_inputs 不应有队列行"
    assert count_click_messages_for_card(app, item_id) == 0, "失败后 messages 不应有点击消息"

    seq_after = current_max_event_seq(app)
    assert seq_after == seq_before, "失败后 events 表序号不应新增"


async def test_success_after_injected_failure_has_exactly_one_queue_row(app):
    """注入失败后，触发器删掉、再次 act() 成功：只产生一条 hybrid_inputs 队列行。"""
    item = make_card(app)
    item_id = item["item_id"]

    with app.db.write() as cursor:
        cursor.execute(
            "CREATE TRIGGER abort_hybrid_insert BEFORE INSERT ON hybrid_inputs "
            "BEGIN SELECT RAISE(ABORT, 'injected commit failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        await click(app.proactive_exits, item_id, "confirm")
    with app.db.write() as cursor:
        cursor.execute("DROP TRIGGER abort_hybrid_insert")

    await click(app.proactive_exits, item_id, "confirm")

    assert count_queued_inputs_for_card(app, item_id) == 1, "成功后 hybrid_inputs 应只有一条队列行"


# ---------- 场景 2：并发点击同版 ----------


def overlap_claims(monkeypatch, app):
    """两个调用先读到同一张卡，再竞争真实的认领事务。"""
    claim = app.proactive_exits._claim
    barrier = asyncio.Barrier(2)

    async def enter_together(*args, **kwargs):
        await asyncio.wait_for(barrier.wait(), timeout=5)
        return await claim(*args, **kwargs)

    monkeypatch.setattr(app.proactive_exits, "_claim", enter_together)


async def test_concurrent_clicks_same_revision_share_one_attempt(app, monkeypatch):
    """两个不同 request_id 并发点击同一 card_revision：
    最终只有一个 attempt 行、一条点击消息和一条队列行；
    两者拿到相同的 attempt_id 和 message_id。"""
    item = make_card(app)
    item_id = item["item_id"]
    revision = app.db.one("SELECT card_revision FROM proactive_exits WHERE item_id=?", (item_id,))["card_revision"]
    if revision == 0:
        with app.db.write() as c:
            c.execute("UPDATE proactive_exits SET card_revision=1 WHERE item_id=?", (item_id,))
        revision = 1
    request_id_a = new_id("req")
    request_id_b = new_id("req")

    with monkeypatch.context() as patch:
        overlap_claims(patch, app)
        result_a, result_b = await asyncio.gather(*(
            app.proactive_exits.act(item_id, "confirm", request_id=rid, card_revision=revision)
            for rid in (request_id_a, request_id_b)
        ))

    assert count_attempts(app) == 1, "同版并发点击只应产生一个 attempt"
    assert count_queued_inputs_for_card(app, item_id) == 1, "同版并发点击只应产生一条队列行"

    winner = result_a if result_a.get("accepted") else result_b
    loser = result_b if result_a.get("accepted") else result_a
    assert winner.get("accepted") is True, "赢方应返回 accepted=True"
    assert loser["accepted"] is False
    assert loser["reason"] == "already_claimed"
    assert loser["attempt_id"] == winner["attempt_id"]
    assert loser["message_id"] == winner["message_id"]
    replay = await app.proactive_exits.act(item_id, "confirm", request_id=loser["request_id"], card_revision=revision)
    assert replay == {**loser, "item": app.proactive_exits.get(item_id)}


async def test_failed_card_projection_without_failed_attempt_cannot_be_retried(app):
    """卡上投影写着没办成、attempt 却没有确定失败（例如结果待核实）：retry_of 也不能再执行，不从卡行推断失败。"""
    iid = make_card(app)["item_id"]
    ex = app.proactive_exits
    first = await click(ex, iid, request_id="initial")
    with app.db.write() as connection:
        connection.execute("UPDATE proactive_exits SET run_state='failed' WHERE item_id=?", (iid,))
    retry = await click(ex, iid, request_id="retry", retry_of=first["attempt_id"])
    assert not retry["accepted"] and retry["reason"] == "stale_attempt"
    assert count_queued_inputs_for_card(app, iid) == 1


async def test_retry_after_running_card_update_uses_current_revision(app, monkeypatch):
    monkeypatch.setattr(app.agent, "busy", lambda sid: True)
    ex = app.proactive_exits
    card = make_card(app)
    iid, revision = card["item_id"], card["card_revision"]
    first = await ex.act(iid, "confirm", card_revision=revision, request_id="initial")
    ex.turn_started(iid, first["attempt_id"])
    updated = ex.update_card(iid, seen="LL 又说：仍是明天下午三点，地点换到二楼")
    assert updated["card_revision"] > revision
    ex.turn_ended(iid, "error", None, attempt_id=first["attempt_id"])

    stale = await ex.act(iid, "confirm", card_revision=revision, request_id="old-version", retry_of=first["attempt_id"])
    assert not stale["accepted"] and stale["reason"] == "stale_card"
    retry = await ex.act(iid, "confirm", card_revision=updated["card_revision"], request_id="retry", retry_of=first["attempt_id"])
    assert retry["accepted"]
    assert retry["attempt_id"] != first["attempt_id"]
    attempts = app.db.all("SELECT card_revision, state, retry_of FROM proactive_action_attempts WHERE item_id=? ORDER BY rowid", (iid,))
    assert attempts == [
        {"card_revision": revision, "state": "failed", "retry_of": None},
        {"card_revision": updated["card_revision"], "state": "queued", "retry_of": first["attempt_id"]},
    ]

    repeated = await ex.act(iid, "confirm", card_revision=updated["card_revision"], request_id="second-retry", retry_of=first["attempt_id"])
    assert not repeated["accepted"] and repeated["reason"] == "already_retried"
    assert repeated["attempt_id"] == retry["attempt_id"]
    assert count_queued_inputs_for_card(app, iid) == 2


async def test_retry_needs_failed_parent_and_concurrent_retries_make_one_child(app, monkeypatch):
    # 只测试两次认领竞争同一条排队记录。暂停主聊出队，避免执行线程先将它改成 running。
    app.agent.queue.hold_queue(app.session_store.main_session_id(), True)
    iid = make_card(app)["item_id"]
    ex = app.proactive_exits
    first = await click(ex, iid, request_id="initial")
    parent = first["attempt_id"]
    revision = first["card_revision"]
    retry = {"card_revision": revision, "request_id": "too-early", "retry_of": parent}
    assert (await ex.act(iid, "confirm", **retry))["reason"] == "stale_attempt"
    with app.db.write() as connection:
        ex.apply_attempt_report(connection, iid, parent, first["message_id"], "failed", {})

    with monkeypatch.context() as patch:
        overlap_claims(patch, app)
        one, other = await asyncio.gather(
            click(ex, iid, request_id="retry-a", retry_of=parent), click(ex, iid, request_id="retry-b", retry_of=parent))
    winner = one if one["accepted"] else other
    attempts = app.db.all("SELECT attempt_id, state FROM proactive_action_attempts WHERE retry_of=?", (parent,))
    assert attempts == [{"attempt_id": winner["attempt_id"], "state": "queued"}]
    assert app.db.one("SELECT state FROM proactive_action_attempts WHERE attempt_id=?", (parent,))["state"] == "failed"
    assert (await ex.act(iid, "confirm", **retry))["reason"] == "stale_attempt"
    assert count_queued_inputs_for_card(app, iid) == 2


async def test_duplicate_request_id_with_different_card_returns_bad_request(app):
    """同一 request_id 换了卡或动作应返回 bad_request（请求身份与本次参数不符）。"""
    item_a = make_card(app, topic="卡 A")
    item_b = make_card(app, topic="卡 B")
    rev_a = app.db.one("SELECT card_revision FROM proactive_exits WHERE item_id=?", (item_a["item_id"],))["card_revision"]
    if rev_a == 0:
        with app.db.write() as c:
            c.execute("UPDATE proactive_exits SET card_revision=1 WHERE item_id=?", (item_a["item_id"],))
        rev_a = 1
    request_id = new_id("req")

    await app.proactive_exits.act(item_a["item_id"], "confirm", request_id=request_id, card_revision=rev_a)

    rev_b = app.db.one("SELECT card_revision FROM proactive_exits WHERE item_id=?", (item_b["item_id"],))["card_revision"]
    if rev_b == 0:
        with app.db.write() as c:
            c.execute("UPDATE proactive_exits SET card_revision=1 WHERE item_id=?", (item_b["item_id"],))
        rev_b = 1
    with pytest.raises(Exception, match="request_id|bad_request"):
        await app.proactive_exits.act(item_b["item_id"], "confirm", request_id=request_id, card_revision=rev_b)


# ---------- 场景 3：超时重发找回原 ACK ----------


async def test_timeout_retry_with_same_request_id_returns_original_ack(app):
    """即使原尝试已经失败，相同 request_id 重发应返回与初次相同的 ACK（attempt_id / message_id）。"""
    item = make_card(app)
    item_id = item["item_id"]
    revision = app.db.one("SELECT card_revision FROM proactive_exits WHERE item_id=?", (item_id,))["card_revision"]
    if revision == 0:
        with app.db.write() as c:
            c.execute("UPDATE proactive_exits SET card_revision=1 WHERE item_id=?", (item_id,))
        revision = 1
    request_id = new_id("req")

    first_result = await app.proactive_exits.act(item_id, "confirm", request_id=request_id, card_revision=revision)

    app.proactive_exits.turn_started(item_id, app.proactive_exits.get(item_id)["active_attempt_id"])
    app.proactive_exits.turn_ended(item_id, "error", "turn_x")

    retry_result = await app.proactive_exits.act(item_id, "confirm", request_id=request_id, card_revision=revision)

    assert first_result["item"]["progress"]["state"] == "queued"
    assert retry_result["item"] == app.proactive_exits.get(item_id)
    assert retry_result["item"]["progress"]["state"] == "failed"
    assert retry_result["attempt_id"] == first_result["attempt_id"], "重发应返回原 attempt_id"
    assert retry_result["message_id"] == first_result["message_id"], "重发应返回原 message_id"

    assert count_attempts(app) == 1, "重发不应新建 attempt"
    assert count_queued_inputs_for_card(app, item_id) == 1, "重发不应新建队列行"


# ---------- 场景 4：并发重试同父 ----------


async def test_concurrent_explicit_retries_of_same_parent_create_one_child_attempt(app, monkeypatch):
    """两端同时对同一已证实失败的 attempt 明确重试（retry_of 指向同一父）：
    只创建一个子 attempt；重放最初点击始终返回父尝试。"""
    item = make_card(app)
    item_id = item["item_id"]
    revision = app.db.one("SELECT card_revision FROM proactive_exits WHERE item_id=?", (item_id,))["card_revision"]
    if revision == 0:
        with app.db.write() as c:
            c.execute("UPDATE proactive_exits SET card_revision=1 WHERE item_id=?", (item_id,))
        revision = 1
    parent_request_id = new_id("req")

    parent_result = await app.proactive_exits.act(item_id, "confirm", request_id=parent_request_id, card_revision=revision)
    parent_attempt_id = parent_result["attempt_id"]

    app.proactive_exits.turn_started(item_id, app.proactive_exits.get(item_id)["active_attempt_id"])
    app.proactive_exits.turn_ended(item_id, "error", "turn_x")
    with app.db.write() as c:
        c.execute("UPDATE proactive_action_attempts SET state='failed' WHERE attempt_id=?", (parent_attempt_id,))
        c.execute("UPDATE proactive_exits SET run_state='failed', run_note=NULL WHERE item_id=?", (item_id,))

    retry_request_id_a = new_id("req")
    retry_request_id_b = new_id("req")

    with monkeypatch.context() as patch:
        overlap_claims(patch, app)
        result_a, result_b = await asyncio.gather(*(
            app.proactive_exits.act(item_id, "confirm", request_id=rid, card_revision=revision, retry_of=parent_attempt_id)
            for rid in (retry_request_id_a, retry_request_id_b)
        ))

    child_attempts = app.db.all(
        "SELECT attempt_id FROM proactive_action_attempts WHERE retry_of=?",
        (parent_attempt_id,),
    )
    assert len(child_attempts) == 1, "并发重试只应产生一个子 attempt"
    winner_retry = result_a if result_a.get("accepted") else result_b
    loser_retry = result_b if result_a.get("accepted") else result_a
    assert loser_retry["accepted"] is False
    assert loser_retry["reason"] == "already_claimed"
    assert loser_retry["attempt_id"] == winner_retry["attempt_id"]
    assert loser_retry["message_id"] == winner_retry["message_id"]
    assert winner_retry.get("accepted") is True, "赢方重试应返回 accepted=True"
    child_attempt_id = child_attempts[0]["attempt_id"]
    assert winner_retry.get("attempt_id") == child_attempt_id, "赢方应得到子 attempt_id"

    replay_result = await app.proactive_exits.act(
        item_id, "confirm", request_id=parent_request_id, card_revision=revision
    )
    assert replay_result["attempt_id"] == parent_attempt_id, "重放最初点击应返回父 attempt_id"


# ---------- 场景 5：outcome_unknown 不可再执行 ----------
# TODO: attempt state 机器（outcome_unknown 状态）及 act() 对 attempt state 的检查未实现。


async def test_outcome_unknown_attempt_cannot_be_re_executed_via_direct_click(app):
    """已处于 outcome_unknown 状态的尝试不能经直接点击再执行。"""
    item = make_card(app)
    item_id = item["item_id"]
    revision = app.db.one("SELECT card_revision FROM proactive_exits WHERE item_id=?", (item_id,))["card_revision"]
    if revision == 0:
        with app.db.write() as c:
            c.execute("UPDATE proactive_exits SET card_revision=1 WHERE item_id=?", (item_id,))
        revision = 1
    request_id = new_id("req")

    result = await app.proactive_exits.act(item_id, "confirm", request_id=request_id, card_revision=revision)
    attempt_id = result["attempt_id"]

    with app.db.write() as cursor:
        cursor.execute(
            "UPDATE proactive_action_attempts SET state='outcome_unknown' WHERE attempt_id=?",
            (attempt_id,),
        )
        cursor.execute("UPDATE proactive_exits SET status='acted' WHERE item_id=?", (item_id,))

    second_result = await app.proactive_exits.act(item_id, "confirm", request_id=new_id("req"), card_revision=revision)
    assert second_result.get("accepted") is False, "outcome_unknown 状态下直接点击应返回 accepted=False"
    assert second_result["reason"] == "already_attempted"
    assert count_attempts(app) == 1, "outcome_unknown 拦截后不应新增 attempt"


# ---------- 场景 6：旧版点击不入队 ----------
# TODO: delivered_at=NULL 时旧版拦截逻辑及 card_revision 比对未在 act() 中实现。


async def test_stale_revision_click_is_not_queued_when_newer_version_exists(app):
    """delivered_at=NULL 且离线期间产生新版：旧版 card_revision 点击不入队。"""
    item = make_card(app)
    item_id = item["item_id"]

    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET card_revision=1 WHERE item_id=?", (item_id,))
    stale_revision = 1

    with app.db.write() as cursor:
        cursor.execute(
            "UPDATE proactive_exits SET card_revision=card_revision+1 WHERE item_id=?",
            (item_id,),
        )

    result = await app.proactive_exits.act(
        item_id, "confirm", request_id=new_id("req"), card_revision=stale_revision
    )
    assert result.get("accepted") is False, "旧版点击应返回 accepted=False"
    assert "stale" in result.get("reason", ""), f"原因应含 stale，实际: {result.get('reason')}"

    assert count_queued_inputs_for_card(app, item_id) == 0, "旧版点击不应产生队列行"
    assert count_attempts(app) == 0, "旧版点击不应产生 attempt 行"
