# 回合生命周期只有一个入口（run_turn）：占住 → 执行 → finish 交还 → 收尾广播 → 通知排队取下一条。
# 验：同一会话连发三条严格按先后各跑一轮；第一条的结束事件发出、它的收尾全部走完之后，第二条的占位仍在；过期句柄 finish 是空操作。
# 跑：cd core && uv run pytest tests/test_turn_lifecycle.py -q
from __future__ import annotations

import asyncio
import pytest
import json
import time

from pam.chat import user_input
from pam.store.events import DELTA_TURN_DONE

TEXTS = ("第一句", "第二句", "第三句")


async def until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "等不到条件成立"
        await asyncio.sleep(0.01)


def which_message(messages) -> str | None:
    last_user = json.dumps(messages[-1], ensure_ascii=False)
    return next((text for text in TEXTS if text in last_user), None)


def queue_status(app, message_id: str) -> str:
    return app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (message_id,))["status"]


async def test_three_messages_run_in_order_and_end_event_never_clears_next_claim(app, fake_llm):
    agent = app.agent
    order: list[str] = []
    holder_during_call: dict[str, object] = {}
    holder_at_end_events: list[object] = []
    second_reached, release_second = asyncio.Event(), asyncio.Event()

    async def hook(messages):
        if fake_llm.calls[-1]["role"] != "chat":
            return
        text = which_message(messages)
        order.append(text)
        holder_during_call[text] = agent.turns.holder("main")
        if text == "第二句":
            second_reached.set()
            await release_second.wait()

    fake_llm.hook = hook
    fake_llm.responder = lambda messages, role, tools: f"回复：{which_message(messages)}" if role == "chat" else "好的。"
    app.bus.observe(lambda event: event["event"] == DELTA_TURN_DONE and holder_at_end_events.append(agent.turns.holder("main")))

    acks = [user_input.take(app, "main", text, via="typed") for text in TEXTS]
    assert [bool(ack.get("queued")) for ack in acks] == [False, True, True]

    await asyncio.wait_for(second_reached.wait(), 5)
    await until(lambda: queue_status(app, acks[0]["message_id"]) == "succeeded")  # 第一条的 run_input 收尾也全部走完了
    await asyncio.sleep(0.05)
    second_handle = holder_during_call["第二句"]
    assert len(holder_at_end_events) == 1  # 第一条的结束事件已经发出
    assert agent.turns.holder("main") == second_handle and agent.busy("main")  # 第二条的占位没被第一条的收尾清掉
    assert queue_status(app, acks[2]["message_id"]) == "queued"  # 第三条还在排，没有和第二条并行开轮

    first_handle = holder_during_call["第一句"]
    assert first_handle != second_handle
    assert agent.turns.finish(first_handle, "done") is False  # 第一条的句柄已过期：再交还一次也是空操作
    assert agent.turns.holder("main") == second_handle

    release_second.set()
    await until(lambda: not agent.busy("main") and queue_status(app, acks[2]["message_id"]) == "succeeded")
    assert order == list(TEXTS)
    assert len({holder_during_call[text] for text in TEXTS}) == 3  # 每条一次独立的运行
    replies = [m["content"] for m in app.session_store.history("main") if m["role"] == "assistant"]
    assert replies == [f"回复：{text}" for text in TEXTS]
    assert len(holder_at_end_events) == 3


async def test_stale_handle_cannot_clear_the_current_run(app):
    turns = app.agent.turns
    first = turns.claim("main", "run_first")
    assert turns.finish(first, "done") is True
    second = turns.claim("main", "run_second")
    assert turns.finish(first, "done") is False
    assert turns.bind(first, None, "msg_stale", {}, visible=True, run=None) is False
    assert turns.holder("main") == second and turns.busy("main") and turns.running_input("main") is None
    assert turns.finish(second, "done") is True and not turns.busy("main")


@pytest.fixture(autouse=True)
def _single_slot_dynamic_limit(monkeypatch):
    """这些用例覆盖单槽下的排队 / 顺序语义：把动态并发上限固定为 1（多槽并发由 test_v0642_d1_main_concurrency 覆盖）。"""
    from pam.model import concurrency
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 1)
