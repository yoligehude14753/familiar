"""RC6 R3 首屏/队列继发回归：交付事实不被收尾异常抹掉、duplicate 幂等且无新事件。

在 core/ 下运行：
PYTHONPATH=src:../diary/src .venv/bin/python -m pytest -q tests/test_rc6_review_r3_first_screen.py
全部使用项目 app、临时数据库与离线盘面，不读取本机对话、不调用外部模型。
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from unittest.mock import Mock

import pytest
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


async def annual_reply_and_card(app, user_message_id: str) -> tuple[str, dict]:
    reply = app.db.one(
        "SELECT message_id FROM messages WHERE session_id='main' AND role='assistant' AND reply_to=? AND content!='' ORDER BY rowid DESC",
        (user_message_id,),
    )
    assert reply is not None
    [card] = app.presentations.for_message(reply["message_id"])
    assert card["kind"] == "html_widget" and card["data"]["annual_report"] is True
    return reply["message_id"], card


def stored_annual_delivery(app, mid: str) -> tuple[dict, dict]:
    message_meta = json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))["meta"])
    queue_meta = json.loads(app.db.one("SELECT meta FROM hybrid_inputs WHERE message_id=?", (mid,))["meta"])
    return message_meta["delivery"]["annual_report"], queue_meta["delivery"]["annual_report"]


async def start_annual(app) -> tuple[object, str, str]:
    client = rpc(app)
    await client.call("onboarding.complete", {"version": 2})
    starter = app.first_screen.ideas()[0]
    return client, starter["id"], starter["prompt"]


async def test_closeout_exception_after_card_attach_preserves_delivered_on_kept_and_deleted_card(app, fake_llm, offline_census, monkeypatch):
    client, starter_id, prompt = await start_annual(app)

    def boom(*args, **kwargs):
        raise RuntimeError("injected closeout failure after annual card persisted")

    monkeypatch.setattr(app.agent, "_close_out", boom)
    ack = await client.call("chat.stream", {
        "text": prompt, "first_screen_id": starter_id, "client_message_id": "r3-closeout-card-01",
    })
    await wait_idle(app)
    reply_id, card = await annual_reply_and_card(app, ack["message_id"])

    # 实际挂卡后查库确认的事实已持久化；收尾异常只能影响本轮收尾状态，不能把交付写成 false。
    for fact in stored_annual_delivery(app, ack["message_id"]):
        assert fact["delivered"] is True and fact["status"] == "delivered"
        assert fact["presentation_id"] == card["presentation_id"]
        assert fact["artifact_id"] == card["data"]["artifact_id"]
    assert annual_tool_count(app) == 1 and census.scan.call_count == 1

    # 卡仍在：重试被 delivered 拒绝，不重发生成。
    with pytest.raises(RpcError) as kept:
        await client.call("chat.retry", {"session_id": "main", "message_id": ack["message_id"]})
    assert kept.value.code == "delivered" and kept.value.extra.get("reason") == "annual_report"
    assert annual_tool_count(app) == 1 and census.scan.call_count == 1

    # 删掉展示卡：持久的结构化交付事实仍让重试拒绝，不复活、不重新生成。
    deleted = await client.call("messages.delete", {"message_id": reply_id, "presentation_id": card["presentation_id"]})
    assert deleted["ok"] is True and app.presentations.for_message(reply_id) == []
    with pytest.raises(RpcError) as deleted_retry:
        await client.call("chat.retry", {"session_id": "main", "message_id": ack["message_id"]})
    assert deleted_retry.value.code == "delivered" and deleted_retry.value.extra.get("reason") == "annual_report"
    await wait_idle(app)
    assert annual_tool_count(app) == 1 and census.scan.call_count == 1
    assert app.db.one("SELECT COUNT(*) AS n FROM presentations WHERE message_id IS NOT NULL")["n"] == 0
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE role='user' AND session_id='main'")["n"] == 1


async def test_true_initial_failure_without_card_remains_retryable(app, fake_llm, offline_census, monkeypatch):
    from pam.annual_report import render

    real_render = render.render_html
    attempts = []

    def flaky(*args, **kwargs):
        attempts.append(1)
        return "" if len(attempts) == 1 else real_render(*args, **kwargs)

    monkeypatch.setattr(render, "render_html", flaky)
    client, starter_id, prompt = await start_annual(app)
    ack = await client.call("chat.stream", {
        "text": prompt, "first_screen_id": starter_id, "client_message_id": "r3-real-failure-01",
    })
    await wait_idle(app)
    message_fact, queue_fact = stored_annual_delivery(app, ack["message_id"])
    assert message_fact["delivered"] is False and queue_fact["delivered"] is False
    assert annual_tool_count(app) == 1

    retry = await client.call("chat.retry", {"session_id": "main", "message_id": ack["message_id"]})
    assert retry == {"message_id": ack["message_id"], "session_id": "main"}
    await wait_idle(app)
    assert annual_tool_count(app) == 2
    message_fact, queue_fact = stored_annual_delivery(app, ack["message_id"])
    assert message_fact["delivered"] is True and queue_fact["delivered"] is True


async def test_completed_duplicate_replays_ack_without_events_or_generation(app, fake_llm, offline_census):
    client, starter_id, prompt = await start_annual(app)
    request = {"text": prompt, "first_screen_id": starter_id, "client_message_id": "r3-duplicate-complete-01"}
    ack = await client.call("chat.stream", request)
    await wait_idle(app)
    reply_id, card = await annual_reply_and_card(app, ack["message_id"])
    event_seq = app.db.one("SELECT COALESCE(MAX(seq), 0) AS seq FROM events")["seq"]
    message_count = app.db.one("SELECT COUNT(*) AS n FROM messages")["n"]
    presentations = len(app.presentations.for_message(reply_id))
    before = (annual_tool_count(app), census.scan.call_count, len(fake_llm.calls))

    duplicate = await client.call("chat.stream", request)
    assert duplicate["duplicate"] is True and duplicate["message_id"] == ack["message_id"]
    assert duplicate["session_id"] == "main"
    assert app.db.one("SELECT COALESCE(MAX(seq), 0) AS seq FROM events")["seq"] == event_seq
    assert app.db.one("SELECT COUNT(*) AS n FROM messages")["n"] == message_count
    assert len(app.presentations.for_message(reply_id)) == presentations
    assert (annual_tool_count(app), census.scan.call_count, len(fake_llm.calls)) == before == (1, 1, 0)
    assert (await client.call("chat.queue.list", {}))["items"] == []
    assert app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (ack["message_id"],))["status"] == "succeeded"
    assert card["presentation_id"] in [p["presentation_id"] for p in app.presentations.for_message(reply_id)]
