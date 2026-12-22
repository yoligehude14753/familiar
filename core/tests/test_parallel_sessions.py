# MVP 核心集 B10：本机多个任务同时跑互不卡死。主聊天一个回合卡在模型调用上，两个旁聊照常跑完（含工具调用），卡住的那个放开后也跑完；
# 各会话的回复、历史和模型输入互不串。假模型、临时 Core。
from __future__ import annotations

import asyncio
import json

from pam.entry.rpc import Rpc


def _last_user(messages) -> str:
    return next((str(m.get("content")) for m in reversed(messages) if m.get("role") == "user"), "")


async def _idle(app, sid, n: int, timeout=5.0):
    """等这个会话写出第 n 条回复、且回合已结束（chat.stream 先回 ack，回合在后台起）。"""
    for _ in range(int(timeout / 0.02)):
        if len(_replies(app, sid)) >= n and not app.agent.busy(sid):
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"{sid} 的第 {n} 条回复 {timeout}s 内没出来：{_replies(app, sid)}")


def _replies(app, sid) -> list[str]:
    return [r["content"] for r in app.db.all("SELECT content FROM messages WHERE session_id=? AND role='assistant' AND content!='' ORDER BY created_at", (sid,))]


async def test_parallel_sessions_do_not_block_each_other(app, fake_llm):
    r = Rpc(app, lambda coro: asyncio.ensure_future(coro))
    gate, stuck = asyncio.Event(), asyncio.Event()

    async def hook(messages):
        if "任务甲" in _last_user(messages):
            stuck.set()
            await gate.wait()

    def respond(messages, role, tools):
        u, after_tool = _last_user(messages), messages[-1].get("role") == "tool"
        if "任务甲" in u:
            return "甲做完了"
        if "任务乙" in u:
            return f"乙做完了：{u[u.index('任务乙'):]}" if after_tool else {"text": "", "tool_calls": [("memory.search", {"queries": ["乙"]})]}
        if "任务丙" in u:
            return "丙做完了"
        return "好的。"

    fake_llm.hook, fake_llm.responder = hook, respond
    main = app.session_store.main_session_id()
    await r.call("chat.stream", {"session_id": main, "text": "任务甲：写一份很长的报告"})
    await asyncio.wait_for(stuck.wait(), 5)
    b = (await r.call("chat.stream", {"side": True, "text": "任务乙：查一下记忆"}))["session_id"]
    c = (await r.call("chat.stream", {"side": True, "text": "任务丙：列个清单"}))["session_id"]
    assert len({main, b, c}) == 3
    await _idle(app, b, 1)
    await _idle(app, c, 1)
    assert app.agent.busy(main)  # 甲还卡着，乙丙已经做完
    assert _replies(app, b) == ["乙做完了：任务乙：查一下记忆"] and _replies(app, c) == ["丙做完了"]
    await r.call("chat.stream", {"session_id": b, "text": "任务乙：再查一次"})  # 甲没完，同一个旁聊接着发也照常
    await _idle(app, b, 2)
    assert _replies(app, b)[-1] == "乙做完了：任务乙：再查一次" and app.agent.busy(main)
    tools = [t["name"] for m in (await r.call("chat.history", {"session_id": b}))["messages"] for t in m.get("tools") or []]
    assert tools == ["memory.search", "memory.search"]  # 乙两轮的工具调用都留在乙的记录里
    gate.set()
    await _idle(app, main, 1)
    assert _replies(app, main) == ["甲做完了"]
    for sid, own, others in ((main, "任务甲", ("任务乙", "任务丙")), (b, "任务乙", ("任务甲", "任务丙")), (c, "任务丙", ("任务甲", "任务乙"))):
        hist = json.dumps((await r.call("chat.history", {"session_id": sid}))["messages"], ensure_ascii=False)
        assert own in hist and not any(x in hist for x in others), sid
    for call in fake_llm.calls:
        sent = json.dumps(call["messages"], ensure_ascii=False)
        assert sum(x in sent for x in ("任务甲", "任务乙", "任务丙")) == 1, sent[-400:]  # 每次模型调用只带一个会话的话
