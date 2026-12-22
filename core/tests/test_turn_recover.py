# Core 在回合流式中途被杀：重启（同数据目录新建 App）后，补推表里有 delta.message_start 却没有 turn_done 的会话补发 delta.turn_done{status:interrupted}（不是他按的停止），
# 端上不会一直停在“回复中”；已收尾的会话、正在跑的会话不补，重复 init 不重复补。
# 跑：cd core && uv run pytest -q tests/test_turn_recover.py
from __future__ import annotations

import json

from pam.app import App


def done_events(app, sid):
    return [json.loads(r["payload"]) for r in app.db.all("SELECT payload FROM events WHERE type='delta.turn_done' AND json_extract(payload,'$.session_id')=? ORDER BY seq", (sid,))]


async def test_restart_closes_half_turn(app, fake_llm):
    sid = app.session_store.main_session_id()
    fake_llm.push("完整的一轮")
    await app.agent.run_turn("第一轮", session_id=sid)
    assert len(done_events(app, sid)) == 1
    # 模拟被杀：第二轮的用户消息和助手 message_start 已进补推表（正文只在内存消息流里），turn_done 没来得及发
    app.bus.emit("delta.message_start", {"session_id": sid, "message_id": "msg_u2", "role": "user", "text": "第二轮"})
    app.bus.emit("delta.message_start", {"session_id": sid, "message_id": "msg_a2", "role": "assistant", "origin": "chat"})
    side = app.session_store.new_session("side", title="旁聊")
    fake_llm.push("旁聊答完了")
    await app.agent.run_turn("旁聊一句", session_id=side)
    app.bus.emit("delta.message_start", {"session_id": "sess_gone", "message_id": "msg_x", "role": "assistant", "origin": "chat"})  # 会话已删：不补
    a2 = App(app.cfg, llm=fake_llm)
    a2.init()
    try:
        evs = done_events(a2, sid)
        assert len(evs) == 2 and evs[-1]["status"] == "interrupted" and evs[-1]["origin"] == "chat"
        a2.init()  # 幂等
        assert len(done_events(a2, sid)) == 2
        assert len(done_events(a2, side)) == 1  # 已收尾的不补
        assert done_events(a2, "sess_gone") == []
    finally:
        await a2.close()
