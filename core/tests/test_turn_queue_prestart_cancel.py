# 同一轮事件循环内抢占刚创建的任务，并对照模型已开始执行时的抢占。
# 在 core 下运行 pytest -q tests/test_turn_queue_prestart_cancel.py。
# 使用 conftest 的 App、SQLite 和可控模型，走真实收话和后台任务入口。
import asyncio
import inspect

import pytest

from pam.chat import user_input
from pam.store.events import DELTA_TURN_DONE
from test_chat_queue import events, idle


@pytest.mark.parametrize("prestart", [True, False], ids=["before-first-step", "mid-turn"])
async def test_steer_settles_once_and_runs_follow_up(app, fake_llm, monkeypatch, prestart):
    sid = app.session_store.main_session_id()
    turns = app.agent.turns
    monkeypatch.setattr(turns, "limit", lambda sid: 1)
    entered = asyncio.Event()

    async def hold_first_call(messages):
        if fake_llm.calls[-1]["role"] == "chat" and not entered.is_set():
            entered.set()
            await asyncio.Event().wait()

    if not prestart:
        fake_llm.hook = hold_first_call
    fake_llm.push("已处理新问题。")
    first = user_input.take(app, sid, "第一个问题", via=user_input.TYPED)["message_id"]
    handle, = turns.active_handles(sid)
    task = turns.task_of(handle)
    if not prestart:
        await asyncio.wait_for(entered.wait(), 5)

    # 启动前路径到这里没有一次 await。用同步收话入口触发真实的入队、选中目标和 cancel。
    follow = user_input.take(app, sid, "先回答新问题", via=user_input.TYPED, busy_mode="steer")
    assert follow["preempted"] == handle.turn_id and follow["queued"]
    assert handle.cancelled and turns.active_handles(sid) == [handle]
    if prestart:
        assert inspect.getcoroutinestate(task.get_coro()) == inspect.CORO_CREATED
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        assert (await task)["status"] == "cancelled"

    def settled(mid):
        return app.db.one(
            "SELECT t.status, t.settled_at, t.stop_how, h.status AS input_status FROM turns t "
            "JOIN hybrid_inputs h ON h.message_id=t.input_message_id WHERE t.input_message_id=?", (mid,))

    old = settled(first)
    assert old["settled_at"] is not None, old
    assert (old["status"], old["stop_how"], old["input_status"]) == ("cancelled", "follow_up", "succeeded")
    await idle(app, sid)
    new = settled(follow["message_id"])
    assert new["settled_at"] is not None and (new["status"], new["input_status"]) == ("done", "succeeded")
    assert turns.active_count(sid) == 0 and turns.task_of(handle) is None
    done = [e for e in events(app, DELTA_TURN_DONE) if e["session_id"] == sid]
    assert [(e["turn_id"], e["status"], e.get("how")) for e in done] == [
        (first, "cancelled", "follow_up"), (follow["message_id"], "done", None)]
    assert app.db.one("SELECT content FROM messages WHERE reply_to=? AND role='assistant'", (follow["message_id"],)) == {
        "content": "已处理新问题。"}
