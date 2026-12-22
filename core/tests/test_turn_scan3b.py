# 补扫核心 3b（turn/ 目录）三组根因修复的回归：
#  1. 同参数回放缓存：非只读调用不管成没成（超时、出错也可能已改东西）都要作废，只有被拦下没执行的（denied）不动；
#  2. 分条回复「等入库」的登记按回合归属，回合收尾必走的出口一次放开（收尾中途出错也不留永远等不到的登记）；
#  3. 排队的话轮到时这一轮自己崩了，队列记 failed（reason_code=crashed），不再记成「处理过了」。
# 用法：cd core && uv run pytest tests/test_turn_scan3b.py
from __future__ import annotations

import pytest

from pam.store.db import new_id
from pam.turn.turn_tools import StepBudget

pytestmark = pytest.mark.asyncio


def claim_turn(app, sid: str):
    """队列开一轮前先占住会话（TurnRegistry 公开入口），句柄交给 run_input。"""
    handle = app.agent.turns.claim(sid, new_id("run"))
    assert not isinstance(handle, BaseException), handle
    return handle


# ---------- 1. 回放缓存 ----------
async def test_failed_write_still_drops_replay_cache(app):
    b = StepBudget(12, "zh", ws=app.ws, tools=app.tools)
    b.record("memory.search", {"query": "房租"}, "旧结果", "ok")
    assert b.seen("memory.search", {"query": "房租"}) is not None
    assert not app.tools.trait("exec.run", "read_only", {"command": "echo"})
    b.record("exec.run", {"command": "make deploy"}, '{"error":"timeout"}', "error")  # 超时：命令可能已经改了东西
    assert b.seen("memory.search", {"query": "房租"}) is None  # 修之前：只有 status=ok 才清缓存，这里还会回放旧结果


async def test_denied_call_keeps_replay_cache_and_ok_write_still_drops(app):
    b = StepBudget(12, "zh", ws=app.ws, tools=app.tools)
    b.record("memory.search", {"query": "房租"}, "旧结果", "ok")
    b.record("exec.run", {"command": "rm -rf x"}, '{"error":"审批未通过"}', "denied")  # 没执行：不动
    assert b.seen("memory.search", {"query": "房租"}) is not None
    b.record("exec.run", {"command": "touch x"}, "{}", "ok")
    assert b.seen("memory.search", {"query": "房租"}) is None


async def test_failed_edit_drops_cached_file_read(app):
    p = app.ws.path("note.txt")
    p.write_text("v1")
    b = StepBudget(12, "zh", ws=app.ws, tools=app.tools)
    b.record("file.read", {"path": "note.txt"}, "v1", "ok")
    assert b.seen("file.read", {"path": "note.txt"}) is not None
    b.record("file.edit", {"path": "note.txt", "old": "v1", "new": "v2"}, '{"error":"写到一半出错"}', "error")
    assert b.seen("file.read", {"path": "note.txt"}) is None


async def test_failed_read_is_not_cached(app):
    b = StepBudget(12, "zh", ws=app.ws, tools=app.tools)
    b.record("memory.search", {"query": "房租"}, '{"error":"x"}', "error")
    assert b.seen("memory.search", {"query": "房租"}) is None


# ---------- 2. 分条回复等入库的登记 ----------
async def test_release_turn_releases_only_that_turns_segments(app):
    rx = app.reactions
    rx.hold("m_a1", "turn_a")
    rx.hold("m_a2", "turn_a")
    rx.hold("m_b1", "turn_b")
    assert rx.release_turn("turn_a") == 2
    assert not rx.is_held("m_a1") and not rx.is_held("m_a2") and rx.is_held("m_b1")
    assert rx.release_turn("turn_a") == 0
    rx.release("m_b1")
    assert not rx.is_held("m_b1") and rx.release_turn("turn_b") == 0  # 单段放开后归属一起清掉


async def test_held_segments_released_when_close_out_crashes(app, fake_llm, monkeypatch):
    seen = {}

    def boom(turn_id):
        app.reactions.hold("seg_stuck", turn_id)  # 流到一半的分段登记了等入库，随后收尾出错
        seen["turn_id"] = turn_id
        raise RuntimeError("收尾里某一步坏了")

    monkeypatch.setattr(app.sentinel, "end_turn", boom)
    fake_llm.push("答案")
    with pytest.raises(RuntimeError):
        await app.agent.run_turn("问个问题", session_id="main")
    assert seen["turn_id"]
    assert not app.reactions.is_held("seg_stuck")  # 修之前：放开那一行在 end_turn 之后，抛错就走不到，登记永远留着（引用这一段的消息一直被回「忙」）


async def test_split_reply_segments_not_left_held_after_normal_turn(app, fake_llm):
    fake_llm.push("第一段<message_break/>第二段")
    res = await app.agent.run_turn("说两段", session_id="main")
    assert res["status"] == "done"
    assert not app.reactions._pending and not app.reactions._owner


# ---------- 3. 排队的话轮到时这一轮崩了 ----------
def _status(app, mid):
    return app.db.one("SELECT status, reason_code FROM hybrid_inputs WHERE message_id=?", (mid,))


async def test_queued_input_marked_failed_when_turn_crashes(app, monkeypatch):
    q = app.agent.queue
    sid = "main"
    mid = q.queue_input(sid, "帮我查一下", {})

    async def crash(*a, **k):
        raise RuntimeError("回合自己崩了")

    monkeypatch.setattr(app.agent, "run_turn", crash)
    row = q._take_input(sid)
    assert row and _status(app, mid)["status"] == "running"
    with pytest.raises(RuntimeError):
        await q.run_input(sid, row, claim_turn(app, sid))
    got = _status(app, mid)
    assert (got["status"], got["reason_code"]) == ("failed", "crashed")  # 修之前记成 succeeded：队列里看是处理过了，聊天里却一句回复都没有
    q.retry_input(sid, mid)  # 用户点重试：放回排队
    assert _status(app, mid)["status"] in ("queued", "running")


async def test_queued_input_marked_succeeded_when_turn_returns(app, fake_llm):
    q = app.agent.queue
    sid = "main"
    fake_llm.push("好的")
    mid = q.queue_input(sid, "你好", {})
    row = q._take_input(sid)
    res = await q.run_input(sid, row, claim_turn(app, sid))
    assert res["status"] == "done"
    got = _status(app, mid)
    assert (got["status"], got["reason_code"]) == ("succeeded", None)


async def test_queued_input_marked_failed_when_crash_happens_before_turn_starts(app, monkeypatch):
    q = app.agent.queue
    sid = "main"
    mid = q.queue_input(sid, "帮我查一下", {}, queued=True)

    def boom(*a, **k):
        raise RuntimeError("挪时间戳写不进去")

    monkeypatch.setattr(app.session_store, "message_patch", boom)
    row = q._take_input(sid)
    # 让「有消息夹在中间」成立，走到 message_patch
    app.session_store.add_message(sid, "assistant", "夹在中间的一条", created_at=row["created_at"] + 1e-4)
    with pytest.raises(RuntimeError):
        await q.run_input(sid, row, claim_turn(app, sid))
    got = _status(app, mid)
    assert (got["status"], got["reason_code"]) == ("failed", "crashed")
