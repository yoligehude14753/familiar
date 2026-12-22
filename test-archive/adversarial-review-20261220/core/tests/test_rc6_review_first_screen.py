"""W27 整改回归：首屏一次性资格、专用队列项旁聊边界、交付事实与重试语义。

在 core/ 下运行：PYTHONPATH=src:../diary/src .venv/bin/python -m pytest -q tests/test_rc6_review_first_screen.py
全部使用项目 app、临时数据库和离线盘面，不读取本机对话、不调用外部模型。
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
from conftest import hold_turn
from test_first_screen import rpc

from pam.annual_report import census, rpc as annual_rpc
from pam.base import clock
from pam.base.rpc_base import RpcError
from pam.onboarding import state as onboarding


@pytest.fixture
def offline_census(monkeypatch):
    monkeypatch.setattr(annual_rpc, "_caller_for", lambda module, app: None)
    data = json.loads((Path(__file__).parent / "annual_report" / "fixtures" / "census_real_2026.json").read_text())
    data["year"] = clock.now_local().year
    data["censused_with"] = census.CENSUS_VERSION
    monkeypatch.setattr(census, "scan", Mock(return_value=data))
    return data


async def wait_idle(app, sid: str = "main", timeout: float = 10.0) -> None:
    end = time.monotonic() + timeout
    while app.agent.busy(sid) or app.db.one(
            "SELECT 1 AS x FROM hybrid_inputs WHERE session_id=? AND status IN ('queued','running')", (sid,)):
        assert time.monotonic() < end, "等不到会话空闲"
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.05)


def annual_tool_count(app) -> int:
    return app.db.one("SELECT COUNT(*) AS n FROM messages WHERE role='tool' AND name='annual_report.generate'")["n"]


def home_updates(app) -> list[dict]:
    rows = app.db.all("SELECT payload FROM events WHERE type='home.updated' ORDER BY seq")
    return [json.loads(r["payload"]) for r in rows]


async def annual_reply_and_card(app, user_message_id: str) -> tuple[str, dict]:
    reply = app.db.one(
        "SELECT message_id FROM messages WHERE session_id='main' AND role='assistant' AND reply_to=? AND content!='' ORDER BY rowid DESC",
        (user_message_id,),
    )
    assert reply is not None
    [card] = app.presentations.for_message(reply["message_id"])
    assert card["kind"] == "html_widget" and card["data"]["annual_report"] is True
    return reply["message_id"], card


def add_upload(app, file_id: str = "upl_w27") -> str:
    path = app.ws.path(f"uploads/{file_id}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("附件", encoding="utf-8")
    with app.db.write() as c:
        c.execute("INSERT INTO uploads(file_id,session_id,name,mime,size,path,created_at) VALUES(?,?,?,?,?,?,?)",
                  (file_id, None, "素材.txt", "text/plain", 12, f"uploads/{file_id}", time.time()))
    return app.uploads.resolve([file_id])[0]["file_id"]


async def test_first_screen_rejections_are_specific_and_never_fall_back(app, fake_llm, offline_census):
    client = rpc(app)
    await client.call("onboarding.complete", {"version": 2})
    starter = app.first_screen.ideas()[0]
    year = clock.now_local().year

    changed = f"帮我生成 {year} 年个人计划"
    with pytest.raises(RpcError) as changed_err:
        await client.call("chat.stream", {"text": changed, "first_screen_id": starter["id"],
                                           "client_message_id": "w27-changed-0001"})
    assert changed_err.value.code == "expired"
    assert changed_err.value.extra.get("reason") == "text_or_id_mismatch"
    assert onboarding.first_screen_pending(app) and not app.db.one("SELECT 1 FROM messages WHERE message_id='w27-changed-0001'")

    file_id = add_upload(app)
    with pytest.raises(RpcError) as attach_err:
        await client.call("chat.stream", {
            "items": [{"type": "text", "text": starter["prompt"]}, {"type": "file", "file_id": file_id}],
            "first_screen_id": starter["id"], "client_message_id": "w27-attach-00001",
        })
    assert attach_err.value.code == "expired" and attach_err.value.extra.get("reason") == "attachments"
    assert onboarding.first_screen_pending(app)

    with pytest.raises(RpcError) as side_err:
        await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": starter["id"], "side": True,
                                           "client_message_id": "w27-side-000001"})
    assert side_err.value.code == "expired" and side_err.value.extra.get("reason") == "side_chat"
    assert app.db.one("SELECT COUNT(*) AS n FROM sessions WHERE kind='side'")["n"] == 0
    assert fake_llm.calls == [] and annual_tool_count(app) == 0

    request = {"text": starter["prompt"], "first_screen_id": starter["id"], "client_message_id": "w27-valid-000001"}
    ack = await client.call("chat.stream", request)
    await wait_idle(app)
    duplicate = await client.call("chat.stream", request)
    assert duplicate["duplicate"] is True and duplicate["message_id"] == ack["message_id"]
    assert annual_tool_count(app) == 1 and census.scan.call_count == 1 and fake_llm.calls == []
    assert home_updates(app).count({"change": "first_screen_consumed"}) == 1

    with pytest.raises(RpcError) as stale_err:
        await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": starter["id"],
                                           "client_message_id": "w27-stale-000001"})
    assert stale_err.value.code == "expired" and stale_err.value.extra.get("reason") == "already_consumed"
    assert annual_tool_count(app) == 1 and census.scan.call_count == 1 and fake_llm.calls == []


async def test_concurrent_annual_trigger_consumes_once_and_emits_one_home_update(app, fake_llm, offline_census):
    client = rpc(app)
    await client.call("onboarding.complete", {"version": 2})
    starter = app.first_screen.ideas()[0]

    async def click(cmid: str):
        try:
            return await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": starter["id"],
                                                      "client_message_id": cmid})
        except RpcError as exc:
            return exc

    results = await asyncio.gather(click("w27-race-a-0001"), click("w27-race-b-0001"))
    acks = [r for r in results if isinstance(r, dict)]
    errors = [r for r in results if isinstance(r, RpcError)]
    assert len(acks) == 1 and len(errors) == 1
    assert errors[0].code == "expired" and errors[0].extra.get("reason") == "already_consumed"
    await wait_idle(app)
    assert annual_tool_count(app) == 1 and census.scan.call_count == 1 and fake_llm.calls == []
    assert home_updates(app).count({"change": "first_screen_consumed"}) == 1
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE role='user' AND session_id='main'")["n"] == 1


async def test_first_main_consumption_emits_home_updated_only_after_commit(app, fake_llm, monkeypatch):
    client = rpc(app)
    await client.call("onboarding.complete", {"version": 2})
    queue = app.agent.queue
    original = queue._collect_post_commit_effects

    def rollback_after_writing(*args, **kwargs):
        original(*args, **kwargs)
        raise RuntimeError("force rollback after effects collected")

    monkeypatch.setattr(queue, "_collect_post_commit_effects", rollback_after_writing)
    with pytest.raises(RuntimeError):
        await client.call("chat.stream", {"text": "第一条主聊输入", "client_message_id": "w27-first-main-0001"})
    assert onboarding.first_screen_pending(app)
    assert app.db.kv_get(onboarding.KV_FIRST_SCREEN_SEEN) != "1"
    assert not app.db.one("SELECT 1 FROM messages WHERE message_id='w27-first-main-0001'")
    assert home_updates(app) == []

    monkeypatch.setattr(queue, "_collect_post_commit_effects", original)
    fake_llm.push("第一条回复。", "第二条回复。")
    await client.call("chat.stream", {"text": "第一条主聊输入", "client_message_id": "w27-first-main-0001"})
    await wait_idle(app)
    assert home_updates(app) == [{"change": "first_screen_consumed"}]
    assert not onboarding.first_screen_pending(app)
    assert app.db.kv_get(onboarding.KV_FIRST_SCREEN_SEEN) == "1"

    await client.call("chat.stream", {"text": "第二条主聊输入", "client_message_id": "w27-second-main-01"})
    await wait_idle(app)
    assert home_updates(app) == [{"change": "first_screen_consumed"}]


async def test_queued_first_message_deleted_still_consumes_and_notifies(app, fake_llm):
    client = rpc(app)
    await client.call("onboarding.complete", {"version": 2})
    held = asyncio.get_running_loop().create_future()
    holder = hold_turn(app.agent, "main", held)
    try:
        ack = await client.call("chat.stream", {"text": "首条入队后被删除", "client_message_id": "w27-delete-queued-01"})
        assert ack["queued"] is True
        assert not onboarding.first_screen_pending(app)
        assert app.first_screen.ideas() == []
        assert home_updates(app) == [{"change": "first_screen_consumed"}]
        await client.call("messages.delete", {"message_id": ack["message_id"]})
        assert not app.db.one("SELECT 1 FROM messages WHERE message_id=?", (ack["message_id"],))
        assert not app.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE message_id=?", (ack["message_id"],))
        assert not onboarding.first_screen_pending(app)
        assert app.first_screen.ideas() == []
        assert home_updates(app) == [{"change": "first_screen_consumed"}]
        assert fake_llm.calls == []
    finally:
        held.cancel()
        app.agent.turns.finish(holder, "cancelled")


async def test_unedited_annual_queue_item_cannot_move_to_side_until_edited(app, fake_llm, offline_census):
    client = rpc(app)
    await client.call("onboarding.complete", {"version": 2})
    starter = app.first_screen.ideas()[0]
    held = asyncio.get_running_loop().create_future()
    holder = hold_turn(app.agent, "main", held)
    try:
        ack = await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": starter["id"],
                                                 "client_message_id": "w27-queue-side-01"})
        assert ack["queued"] is True
        mid = ack["message_id"]
        sessions_before = app.db.one("SELECT COUNT(*) AS n FROM sessions")["n"]
        with pytest.raises(RpcError) as rejected:
            await client.call("chat.queue.to_side", {"message_id": mid})
        assert rejected.value.code == "not_supported" and rejected.value.extra.get("reason") == "annual_report_trigger"
        assert app.db.one("SELECT COUNT(*) AS n FROM sessions")["n"] == sessions_before
        assert app.db.one("SELECT COUNT(*) AS n FROM sessions WHERE kind='side'")["n"] == 0
        assert app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (mid,))["status"] == "queued"
        assert app.db.one("SELECT content FROM messages WHERE message_id=?", (mid,))["content"] == starter["prompt"]
        items = (await client.call("chat.queue.list", {}))["items"]
        assert items == [{"message_id": mid, "text": starter["prompt"], "delivery": "queue", "annual_report_trigger": True}]

        await client.call("chat.queue.edit", {"message_id": mid, "text": starter["prompt"]})
        assert (await client.call("chat.queue.list", {}))["items"][0].get("annual_report_trigger") is True
        edited = "帮我列一下这周要做的事"
        await client.call("chat.queue.edit", {"message_id": mid, "text": edited})
        assert "annual_report_trigger" not in (await client.call("chat.queue.list", {}))["items"][0]
        fake_llm.push("好的，列一下。")
        moved = await client.call("chat.queue.to_side", {"message_id": mid})
        side_sid = moved["session_id"]
        assert side_sid not in ("main", None) and moved["message_id"] != mid
        assert app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=? AND kind='side'", (side_sid,))
        assert not app.db.one("SELECT 1 FROM messages WHERE message_id=?", (mid,))
        assert not app.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE message_id=?", (mid,))
        await wait_idle(app, side_sid)
        assert fake_llm.calls and edited in json.dumps(fake_llm.calls[-1]["messages"], ensure_ascii=False)
        assert annual_tool_count(app) == 0 and census.scan.call_count == 0
    finally:
        held.cancel()
        app.agent.turns.finish(holder, "cancelled")


async def test_delivered_retry_rejected_after_card_deleted_without_regeneration(app, fake_llm, offline_census):
    client = rpc(app)
    await client.call("onboarding.complete", {"version": 2})
    starter = app.first_screen.ideas()[0]
    ack = await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": starter["id"],
                                             "client_message_id": "w27-delete-card-01"})
    await wait_idle(app)
    reply_id, card = await annual_reply_and_card(app, ack["message_id"])
    message_meta = json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (ack["message_id"],))["meta"])
    queue_meta = json.loads(app.db.one("SELECT meta FROM hybrid_inputs WHERE message_id=?", (ack["message_id"],))["meta"])
    for meta in (message_meta, queue_meta):
        assert meta["delivery"]["annual_report"]["delivered"] is True
        assert meta["delivery"]["annual_report"]["presentation_id"] == card["presentation_id"]

    deleted = await client.call("messages.delete", {"message_id": reply_id, "presentation_id": card["presentation_id"]})
    assert deleted["ok"] is True and app.presentations.for_message(reply_id) == []
    with pytest.raises(RpcError) as denied:
        await client.call("chat.retry", {"session_id": "main", "message_id": ack["message_id"]})
    assert denied.value.code == "delivered" and denied.value.extra.get("reason") == "annual_report"
    await wait_idle(app)
    assert annual_tool_count(app) == 1 and census.scan.call_count == 1
    assert app.db.one("SELECT COUNT(*) AS n FROM presentations WHERE message_id IS NOT NULL")["n"] == 0


async def test_failed_annual_delivery_allows_retry_then_records_delivered(app, fake_llm, offline_census, monkeypatch):
    from pam.annual_report import render

    real_render = render.render_html
    attempts = []

    def flaky(*args, **kwargs):
        attempts.append(1)
        return "" if len(attempts) == 1 else real_render(*args, **kwargs)

    monkeypatch.setattr(render, "render_html", flaky)
    client = rpc(app)
    await client.call("onboarding.complete", {"version": 2})
    starter = app.first_screen.ideas()[0]
    ack = await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": starter["id"],
                                             "client_message_id": "w27-retry-marker-01"})
    await wait_idle(app)
    assert annual_tool_count(app) == 1 and census.scan.call_count == 1
    queue_meta = json.loads(app.db.one("SELECT meta FROM hybrid_inputs WHERE message_id=?", (ack["message_id"],))["meta"])
    assert queue_meta["delivery"]["annual_report"]["delivered"] is False

    retry = await client.call("chat.retry", {"session_id": "main", "message_id": ack["message_id"]})
    assert retry == {"message_id": ack["message_id"], "session_id": "main"}
    await wait_idle(app)
    assert annual_tool_count(app) == 2 and census.scan.call_count >= 1
    reply_id, card = await annual_reply_and_card(app, ack["message_id"])
    queue_meta = json.loads(app.db.one("SELECT meta FROM hybrid_inputs WHERE message_id=?", (ack["message_id"],))["meta"])
    message_meta = json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (ack["message_id"],))["meta"])
    for meta in (message_meta, queue_meta):
        assert meta["delivery"]["annual_report"]["delivered"] is True
        assert meta["delivery"]["annual_report"]["presentation_id"] == card["presentation_id"]

    with pytest.raises(RpcError) as denied:
        await client.call("chat.retry", {"session_id": "main", "message_id": ack["message_id"]})
    assert denied.value.code == "delivered" and denied.value.extra.get("reason") == "annual_report"
    assert annual_tool_count(app) == 2
    assert len(app.presentations.for_message(reply_id)) == 1


async def test_legacy_delivered_row_without_marker_still_rejects_retry(app, fake_llm, offline_census):
    client = rpc(app)
    await client.call("onboarding.complete", {"version": 2})
    starter = app.first_screen.ideas()[0]
    ack = await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": starter["id"],
                                             "client_message_id": "w27-legacy-row-01"})
    await wait_idle(app)
    await annual_reply_and_card(app, ack["message_id"])
    with app.db.write() as c:
        for table in ("messages", "hybrid_inputs"):
            raw = c.execute(f"SELECT meta FROM {table} WHERE message_id=?", (ack["message_id"],)).fetchone()["meta"]
            meta = json.loads(raw or "{}")
            meta.pop("delivery", None)
            c.execute(f"UPDATE {table} SET meta=? WHERE message_id=?", (json.dumps(meta, ensure_ascii=False), ack["message_id"]))
    with pytest.raises(RpcError) as denied:
        await client.call("chat.retry", {"session_id": "main", "message_id": ack["message_id"]})
    assert denied.value.code == "delivered" and denied.value.extra.get("reason") == "annual_report"
    assert annual_tool_count(app) == 1 and census.scan.call_count == 1
