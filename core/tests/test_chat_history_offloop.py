"""v0.6.4.2 chat.history 事件循环卡顿根治回归：
chat.history -> goal_under -> work_graph.snap 与 groups.with_bot_ids 的库读全部经 app.db.control_read 离环执行，
且同一次 chat.history 中 goal_under 与 msg_label 共用同一份 work_graph 快照。
"""
from __future__ import annotations

import asyncio
import threading
import time

from pam import groups as groups_mod
from pam.entry import chat_rpc, goals_rpc
from pam.entry.rpc import Rpc
from pam.jobs import bg as jobs_bg
from pam.mem import work_graph


def _rpc(app):
    return Rpc(app, lambda coro: asyncio.ensure_future(coro))


async def _measure_lag(coro):
    stop = asyncio.Event()
    max_lag = 0.0

    async def monitor():
        nonlocal max_lag
        last = time.monotonic()
        while not stop.is_set():
            await asyncio.sleep(0.005)
            now = time.monotonic()
            max_lag = max(max_lag, now - last - 0.005)
            last = now

    mon = asyncio.create_task(monitor())
    await asyncio.sleep(0.02)
    try:
        return await coro, max_lag
    finally:
        stop.set()
        await mon


async def test_chat_history_goal_under_and_work_graph_snap_run_off_loop(app, monkeypatch):
    monkeypatch.setattr(jobs_bg, "_current", app.job_manager.bg, raising=False)
    monkeypatch.setattr(work_graph, "on", lambda: True)

    sid = app.session_store.main_session_id()
    goal = app.goals.create("年度报告冷扫修复")
    gid = goal["goal_id"]
    nid = work_graph.add_node(app, "Familiar 发布", made_by="user")
    assert nid is not None
    assert work_graph.link(app, "goal", gid, [nid], basis="user")

    app.session_store.add_message(sid, "user", "目标进展怎么样？")
    app.session_store.add_message(
        sid,
        "assistant",
        "冷扫和主循环卡顿都修好了。",
        meta={"goal_id": gid, "source": "task"},
    )

    loop_tid = threading.get_ident()
    snap_calls: list[int] = []
    under_calls: list[int] = []
    real_snap = work_graph.snap
    real_under = chat_rpc.goal_under

    def slow_snap(app_):
        snap_calls.append(threading.get_ident())
        time.sleep(0.10)
        return real_snap(app_)

    def watched_under(app_, goal_id, cache):
        under_calls.append(threading.get_ident())
        return real_under(app_, goal_id, cache)

    monkeypatch.setattr(work_graph, "snap", slow_snap)
    monkeypatch.setattr(chat_rpc, "goal_under", watched_under)
    monkeypatch.setattr(goals_rpc, "goal_under", watched_under)

    res, max_lag = await _measure_lag(_rpc(app).call("chat.history", {"session_id": sid}))
    assistant_msgs = [m for m in res["messages"] if m["role"] == "assistant"]
    assert len(assistant_msgs) == 1
    assert assistant_msgs[0].get("under") == [{"node_id": nid, "name": "Familiar 发布"}]

    assert under_calls, "goal_under 未被调用"
    assert snap_calls, "work_graph.snap 未被调用"
    assert len(snap_calls) == 1, f"同一次 chat.history 应最多读一次 work_graph.snap，实际 {len(snap_calls)} 次"
    assert all(tid != loop_tid for tid in under_calls), f"goal_under 仍在事件循环线程执行：{under_calls}"
    assert all(tid != loop_tid for tid in snap_calls), f"work_graph.snap 仍在事件循环线程执行：{snap_calls}"
    assert max_lag < 0.20, f"chat.history 阻塞事件循环 {max_lag * 1000:.1f}ms"


async def test_groups_with_bot_ids_runs_off_loop(app, monkeypatch):
    monkeypatch.setattr(jobs_bg, "_current", app.job_manager.bg, raising=False)
    sid = app.session_store.main_session_id()
    mid = app.session_store.add_message(sid, "assistant", "群消息回复", meta={"bot_id": "bot_alpha"})

    loop_tid = threading.get_ident()
    all_tids: list[int] = []
    real_all = app.db.all

    def slow_all(sql, args=()):
        all_tids.append(threading.get_ident())
        time.sleep(0.10)
        return real_all(sql, args)

    monkeypatch.setattr(app.db, "all", slow_all)
    res, max_lag = await _measure_lag(groups_mod.with_bot_ids(app, {"messages": [{"message_id": mid}]}))
    assert res["messages"][0]["bot_id"] == "bot_alpha"
    assert all_tids and all(tid != loop_tid for tid in all_tids), f"with_bot_ids 仍在事件循环线程查库：{all_tids}"
    assert max_lag < 0.20, f"with_bot_ids 阻塞事件循环 {max_lag * 1000:.1f}ms"
