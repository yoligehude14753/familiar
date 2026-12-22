"""「重试」（chat.retry）：为聊天里已有的那句用户消息重新开一轮，聊天里不多一条（以前端上把原文再发一遍，重试 3 次聊天里就有 4 条一样的话）。"""
import asyncio

import pytest

from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


async def _idle(app, sid="main", rounds=400):
    for _ in range(rounds):
        await asyncio.sleep(0.01)
        if not app.agent.busy(sid) and not app.agent.queue.waiting_ids(sid):
            return
    raise AssertionError("会话一直没空下来")


def _users(app, sid="main"):
    return [r["content"] for r in app.db.all("SELECT content FROM messages WHERE session_id=? AND role='user' ORDER BY rowid", (sid,))]


async def test_retry_reruns_same_message_without_duplicating(app, fake_llm):
    asked = []

    async def hook(messages):
        if any(m["role"] == "system" for m in messages):
            asked.append(messages[-1]["content"] if isinstance(messages[-1]["content"], str) else "")
    fake_llm.hook = hook
    r = Rpc(app, lambda coro: asyncio.ensure_future(coro))
    ack = await r.call("chat.stream", {"text": "帮我看看明天的安排"})
    await _idle(app)
    n = len(asked)
    assert n >= 1
    for _ in range(3):
        got = await r.call("chat.retry", {"session_id": "main", "message_id": ack["message_id"]})
        assert got == {"message_id": ack["message_id"], "session_id": "main"}
        await _idle(app)
    assert _users(app) == ["帮我看看明天的安排"]
    assert len(asked) >= n + 3
    assert all("帮我看看明天的安排" in a for a in asked[n:])


async def test_empty_reply_is_visible_after_refresh_and_retried_only_on_request(app, fake_llm):
    r = Rpc(app, lambda coro: asyncio.ensure_future(coro))
    fake_llm.push("", "改到周五吗？")
    before = app.bus.last_seq()
    ack = await r.call("chat.stream", {"text": "问我一个问题"})
    await _idle(app)
    done = [e["payload"] for e in app.bus.since(before, limit=500) if e["event"] == "delta.turn_done"]
    assert len(done) == 1 and done[0]["status"] == "error" and done[0]["error_kind"] == "empty_reply"
    assert fake_llm.queue == ["改到周五吗？"]
    msgs = (await r.call("chat.history", {"session_id": "main"}))["messages"]
    assert [m["message_id"] for m in msgs] == [ack["message_id"]]
    error = msgs[0]["turn_error"]
    assert error["kind"] == "empty_reply" and error["message"] == done[0]["error_message"] and error["message"]
    await r.call("chat.retry", {"session_id": "main", "message_id": ack["message_id"]})
    await _idle(app)
    assert _users(app) == ["问我一个问题"]
    assert [m["content"] for m in app.session_store.history("main") if m["role"] == "assistant"] == ["改到周五吗？"]


async def test_retry_rejects_wrong_message_and_busy(app, fake_llm):
    r = Rpc(app, lambda coro: asyncio.ensure_future(coro))
    with pytest.raises(RpcError) as e:
        await r.call("chat.retry", {"session_id": "main", "message_id": "msg_nope"})
    assert e.value.code == "not_found"
    gate, entered = asyncio.Event(), asyncio.Event()

    async def hook(messages):
        if any(m["role"] == "system" for m in messages) and not gate.is_set():
            entered.set()
            await gate.wait()
    fake_llm.hook = hook
    ack = await r.call("chat.stream", {"text": "第一件"})
    await asyncio.wait_for(entered.wait(), 5)
    with pytest.raises(RpcError) as e:
        await r.call("chat.retry", {"session_id": "main", "message_id": ack["message_id"]})
    assert e.value.code == "busy"
    gate.set()
    await _idle(app)
    assert _users(app) == ["第一件"]
