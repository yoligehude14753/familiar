# 改历史的会话级命令先停正在跑的那一轮（04 根因 D，G06-F7）：/compact 和非可见会话的 /clear 都走 chat_clear.with_session_stopped，
# 不在回合进行中压缩 / 清上下文；/stop 照旧不占会话。
# 运行：cd core && uv run pytest tests/test_slash_session_stop.py -q
from __future__ import annotations

import asyncio


async def _blocking_turn(app, fake_llm, sid):
    started = asyncio.Event()

    async def hook(messages):
        started.set()
        await asyncio.sleep(30)

    fake_llm.hook = hook
    task = asyncio.ensure_future(app.agent.run_turn("写一段很长的", session_id=sid))
    await asyncio.wait_for(started.wait(), 5)
    return task


async def test_compact_waits_running_turn(app, fake_llm, monkeypatch):
    sid = app.session_store.new_session("side", title="长对话")
    task = await _blocking_turn(app, fake_llm, sid)
    seen: list[bool] = []

    async def fake_compact(s, force=False, **kw):
        seen.append(app.agent.busy(s))
        return {"compacted": 3}

    monkeypatch.setattr(app.agent, "maybe_compact", fake_compact)
    out = await asyncio.wait_for(app.agent.run_turn("/compact", session_id=sid), 15)
    fake_llm.hook = None
    assert seen == [False]  # 压缩时那一轮已经停下
    assert "3" in out["text"]
    await asyncio.wait_for(task, 5)


async def test_clear_side_session_stops_turn(app, fake_llm, monkeypatch):
    """不在 chat_clear.KINDS 里的会话（子任务）：/clear 也先停回合再清上下文。"""
    parent = app.session_store.new_session("side", title="上层")
    sid = app.session_store.new_session("subagent", parent_id=parent)
    task = await _blocking_turn(app, fake_llm, sid)
    seen: list[bool] = []
    real = app.session_store.session_clear_context

    def spy(s):
        seen.append(app.agent.busy(s))
        return real(s)

    monkeypatch.setattr(app.session_store, "session_clear_context", spy)
    await asyncio.wait_for(app.agent.run_turn("/clear", session_id=sid), 15)
    fake_llm.hook = None
    assert seen == [False]
    await asyncio.wait_for(task, 5)
