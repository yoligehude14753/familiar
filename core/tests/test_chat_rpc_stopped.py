"""旁聊停止后重新读取历史，校验输入、部分回复和引用的归属。
运行：.venv/bin/pytest -q tests/test_chat_rpc_stopped.py
依赖：临时 App、SQLite 和持久消息事件。
"""
import asyncio

import pytest

from pam.entry.rpc import Rpc
from pam.store.events import DELTA_MESSAGE_START


@pytest.mark.parametrize("body", ["", "梨花刚开"])
async def test_sidechat_stopped_turn_keeps_its_owner_in_history(app, body):
    store = app.session_store
    sid = store.new_session()
    a = store.add_message(sid, "user", "写云层")
    b = store.add_message(sid, "user", "写梨花")
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "reply_b", "role": "assistant",
                                       "reply_to_message_id": b, "turn_id": b})
    store.add_message(sid, "user", "补充一句", meta={"stopped": True, "steer": {"turn_id": "turn_b", "state": "delivered"}})
    # agent._close_partial 保存半截回复时不带 reply_to，思考内容可能是唯一输出。
    store.add_message(sid, "assistant", body, message_id="reply_b",
                      meta={"partial": True, "status": "cancelled", "reasoning": [{"id": "r", "text": "构思"}]})
    store.message_meta_merge(b, {"stopped": True})
    hidden = store.add_message(sid, "user", "停止说明", meta={"hidden": True, "runtime": "stopped"})
    answer_a = store.add_message(sid, "assistant", "云层", reply_to=a)
    for text in ("C", "D"):
        mid = store.add_message(sid, "user", text)
        store.add_message(sid, "assistant", text + " 已答", reply_to=mid)

    history = await Rpc(app, asyncio.ensure_future).call("chat.history", {"session_id": sid})
    rows = {m["message_id"]: m for m in history["messages"]}
    assert hidden not in rows
    assert [mid for mid, m in rows.items() if m.get("stopped")] == [b]
    assert rows[answer_a]["reply_to_message_id"] == a and "status" not in rows[answer_a]
    interrupted = [m for m in rows.values() if m.get("status") == "interrupted"]
    assert [(m["reply_to_message_id"], m["text"]) for m in interrupted] == ([(b, body)] if body else [])
    assert ("reply_b" in rows) == bool(body)


@pytest.mark.parametrize("how", ["follow_up", "interrupt"])
async def test_redirect_does_not_create_standalone_stop_on_reload(app, how):
    store = app.session_store
    sid = store.new_session()
    uid = store.add_message(sid, "user", "旧话题", meta={"stopped": True})
    turns = app.agent.turns
    turn = turns.claim(sid, "run_redirect", input_message_id=uid)
    assert turns.cancel(turn, how)
    turns.finish(turn, "cancelled")
    history = await Rpc(app, asyncio.ensure_future).call("chat.history", {"session_id": sid})
    assert [m["message_id"] for m in history["messages"]] == [uid]
    assert "stopped" not in history["messages"][0]
