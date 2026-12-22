# 归档等于先停（T-154）与删除、归档的组合（T-299）：归档在干活的对话先问件数、确认后一起停；排队加删除 / 归档、手机任务加删除 / 归档、
# 删除超时、二层子任务、内部会话不能改名归档、列表上限；完成通知不往已归档会话里起回合。
# 跑：PYTHONPATH=src:../diary/src pytest tests/test_archive_stop.py；需要 conftest 的 app / fake_llm 夹具，不连网。
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio

import pytest

from pam.phone import phone_use
from pam.store.db import now
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.chat.sessions import busy_work, sub_sessions


def rpc_of(app):
    return Rpc(app, background=lambda c: asyncio.ensure_future(c))


async def start_blocking_turn(app, fake_llm, sid):
    started = asyncio.Event()

    async def hook(messages):
        started.set()
        await asyncio.sleep(30)

    fake_llm.hook = hook
    t = asyncio.ensure_future(app.agent.run_turn("写一段很长的", session_id=sid))
    await asyncio.wait_for(started.wait(), 5)
    return t


async def test_archive_busy_asks_count_then_stops_reply_and_queued(app, fake_llm):
    """归档正在回复、又排着一句话的旁聊：不带 confirmed 只回件数不归档；确认后归档、这一轮停下、排着的话不再回，也不往里起新回合。"""
    rpc = rpc_of(app)
    ag = app.agent
    ag.app.session_store.main_session_id()
    sid = ag.app.session_store.new_session("side", title="在忙")
    ag.app.session_store.add_message(sid, "user", "旧问题")
    t = await start_blocking_turn(app, fake_llm, sid)
    ag.queue.queue_input(sid, "顺便再查一下", {})

    r = await rpc.call("session.archive", {"session_id": sid})
    assert r["archived"] is False and r["needs_confirm"] == "busy"
    assert r["busy"]["reply"] == 1 and r["busy"]["queued"] == 1 and r["busy_count"] == 2
    assert not ag.app.session_store.session(sid)["archived"] and ag.busy(sid)

    n_calls = len(fake_llm.calls)
    r = await rpc.call("session.archive", {"session_id": sid, "confirmed": True})
    assert r == {"archived": True, "stopped": 2}
    await asyncio.wait_for(t, 5)
    fake_llm.hook = None
    await asyncio.sleep(0.05)
    assert ag.app.session_store.session(sid)["archived"] and not ag.busy(sid)
    assert app.db.one("SELECT status FROM hybrid_inputs WHERE session_id=?", (sid,))["status"] == "cancelled"
    assert len(fake_llm.calls) == n_calls  # 排着的那句没有起回合


async def test_archive_idle_session_needs_no_confirm(app):
    rpc = rpc_of(app)
    ag = app.agent
    sid = ag.app.session_store.new_session("side", title="闲着")
    ag.app.session_store.add_message(sid, "user", "你好")
    assert await rpc.call("session.archive", {"session_id": sid}) == {"archived": True, "stopped": 0}
    assert await rpc.call("session.archive", {"session_id": sid}) == {"archived": True}  # 幂等


async def test_archive_stops_phone_task_workflow_and_voids_cards(app, monkeypatch):
    """归档加手机任务：这个对话（含它派出的子任务）发起的手机任务停下；工作流停下；剩下待批的卡按超时作废。"""
    rpc = rpc_of(app)
    ag = app.agent
    sid = ag.app.session_store.new_session("side", title="派了手机任务")
    ag.app.session_store.add_message(sid, "user", "帮我在手机上办")
    sub = ag.app.session_store.new_session("subagent", parent_id=sid)
    on_phone = {sid: 1, sub: 1}
    stopped: list[tuple[str, str]] = []
    monkeypatch.setattr(phone_use, "active", lambda node_id=None, session_id=None, queued=False: [object()] * on_phone.get(session_id, 0))

    def user_stopped(app_, s, why="用户按了停止"):
        stopped.append((s, why))
        return on_phone.pop(s, 0)

    monkeypatch.setattr(phone_use, "user_stopped", user_stopped)
    t = now()
    with app.db.write() as c:
        c.execute("INSERT INTO wf_runs(run_id,session_id,name,script_sha,script_path,status,created_at) VALUES('wf1',?,'整理','x','x','running',?)", (sid, t))
        c.execute("INSERT INTO approvals(approval_id,tool,payload,session_id,status,created_at) VALUES('ap1','fs.write','{}',?,'pending',?)", (sub, t))

    busy = busy_work(app, sid)
    assert busy["phone"] == 2 and busy["workflows"] == 1 and busy["reply"] == 0
    r = await rpc.call("session.archive", {"session_id": sid})
    assert r["needs_confirm"] == "busy" and r["busy_count"] == 3 and not ag.app.session_store.session(sid)["archived"]

    r = await rpc.call("session.archive", {"session_id": sid, "confirmed": True})
    assert r == {"archived": True, "stopped": 3}
    assert {s for s, _ in stopped} == {sid, sub} and all(w == "发起它的对话被归档了" for _, w in stopped)
    assert app.db.one("SELECT status FROM wf_runs WHERE run_id='wf1'")["status"] == "cancelled"
    assert app.db.one("SELECT status FROM approvals WHERE approval_id='ap1'")["status"] == "timed_out"


async def test_delete_stops_phone_tasks_of_whole_tree(app, monkeypatch):
    """删除加手机任务：删对话时，它和各层子任务发起的手机任务都停，理由写删除。"""
    rpc = rpc_of(app)
    ag = app.agent
    sid = ag.app.session_store.new_session("side", title="要删")
    a = ag.app.session_store.new_session("subagent", parent_id=sid)
    b = ag.app.session_store.new_session("subagent", parent_id=a)
    stopped: list[tuple[str, str]] = []
    monkeypatch.setattr(phone_use, "user_stopped", lambda app_, s, why="": stopped.append((s, why)) or 0)
    await rpc.call("session.delete", {"session_id": sid})
    assert {s for s, _ in stopped} == {sid, a, b} and all(w == "发起它的对话被删掉了" for _, w in stopped)


async def test_two_level_subtasks_deleted_and_counted(app):
    """二层子任务：子任务再派的子任务也算这个对话的，删除时一起删干净（以前只删一层，孙一级的会话和消息留成孤儿）。"""
    rpc = rpc_of(app)
    ag = app.agent
    sid = ag.app.session_store.new_session("side", title="上层")
    a = ag.app.session_store.new_session("subagent", parent_id=sid)
    b = ag.app.session_store.new_session("subagent", parent_id=a)
    other = ag.app.session_store.new_session("side", title="别的")
    for s in (sid, a, b, other):
        ag.app.session_store.add_message(s, "user", "内容")
    assert sub_sessions(app, sid) == [a, b]
    await rpc.call("session.delete", {"session_id": sid})
    q = "SELECT COUNT(*) AS n FROM {} WHERE session_id IN (?,?,?)"
    assert app.db.one(q.format("sessions"), (sid, a, b))["n"] == 0
    assert app.db.one(q.format("messages"), (sid, a, b))["n"] == 0
    assert app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (other,))


async def test_queue_then_delete_runs_nothing(app, fake_llm):
    """排队加删除：回复中又排了一句，删掉对话后那句不会在已删的会话里起回合，排队记录随会话删掉。"""
    rpc = rpc_of(app)
    ag = app.agent
    sid = ag.app.session_store.new_session("side", title="排队后删")
    ag.app.session_store.add_message(sid, "user", "旧问题")
    t = await start_blocking_turn(app, fake_llm, sid)
    ag.queue.queue_input(sid, "再加一句", {})
    n_calls = len(fake_llm.calls)
    await rpc.call("session.delete", {"session_id": sid})
    await asyncio.wait_for(t, 5)
    fake_llm.hook = None
    await asyncio.sleep(0.05)
    assert len(fake_llm.calls) == n_calls
    assert not app.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE session_id=?", (sid,))
    assert not app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,))


async def test_delete_aborts_when_turn_does_not_settle_in_time(app, monkeypatch):
    """删除超时（块4 改的口径）：那一轮在时限内没收尾（取消被挡住）→ 严格中止回 busy，会话一条不删、不发 deleted 事件；
    停稳之后再删才真的删。以前这里写的是「照样删」（T-154「删除不卡住」），结果是收尾写回一个已经没了的会话。"""
    rpc = rpc_of(app)
    ag = app.agent
    sid = ag.app.session_store.new_session("side", title="停不下")
    ag.app.session_store.add_message(sid, "user", "内容")
    from conftest import hold_turn

    holder = hold_turn(ag, sid, input_message_id="msg_x", state={})  # 收尾一直没走到：这次运行一直占着会话
    real = ag.stop_and_wait
    waited: list[bool] = []

    async def quick(sids, timeout_s=5.0, why="发起它的对话被删掉了"):
        ok = await real(sids, timeout_s=0.01, why=why)
        waited.append(ok)
        return ok

    monkeypatch.setattr(ag, "stop_and_wait", quick)
    with pytest.raises(RpcError) as e:
        await asyncio.wait_for(rpc.call("session.delete", {"session_id": sid}), 5)
    assert e.value.code == "busy"
    assert waited == [False]
    assert app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,))  # 停不稳：一条不删
    assert not app.db.one("SELECT 1 AS x FROM events WHERE type='sessions.updated' AND json_extract(payload,'$.change')='deleted'"
                          " AND json_extract(payload,'$.session_id')=?", (sid,))
    ag.turns.finish(holder, "cancelled")
    monkeypatch.setattr(ag, "stop_and_wait", real)  # 收尾了，再点一次删除
    await asyncio.wait_for(rpc.call("session.delete", {"session_id": sid}), 5)
    assert not app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,))
    assert app.db.one("SELECT 1 AS x FROM events WHERE type='sessions.updated' AND json_extract(payload,'$.change')='deleted'"
                      " AND json_extract(payload,'$.session_id')=?", (sid,))


async def test_internal_kinds_cannot_be_renamed_or_archived(app):
    """内部种类（子 agent、工作流）：改名、归档、置顶、删除都回 bad_request；模型工具 chat.archive 同样不让。"""
    rpc = rpc_of(app)
    ag = app.agent
    parent = ag.app.session_store.new_session("side", title="上层")
    for kind in ("subagent", "workflow"):
        sid = ag.app.session_store.new_session(kind, parent_id=parent)
        for m, extra in (("session.rename", {"title": "改名"}), ("session.archive", {}), ("session.pin", {}), ("session.delete", {})):
            with pytest.raises(RpcError) as e:
                await rpc.call(m, {"session_id": sid, **extra})
            assert e.value.code == "bad_request"
        assert not ag.app.session_store.session(sid)["archived"]
    from pam.tools.chat import _archiver
    from pam.base.tool_api import ToolContext

    out = await _archiver(True)(app, ToolContext(session_id=parent, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"session_id": sid})
    assert "error" in out and not ag.app.session_store.session(sid)["archived"]


async def test_sessions_list_is_capped(app):
    """列表上限：sessions.list 最多回 200 条（主聊天在内），模型工具 chat.list 的 limit 封顶 100。"""
    rpc = rpc_of(app)
    ag = app.agent
    ag.app.session_store.main_session_id()
    t = now()
    with app.db.write() as c:
        for i in range(205):
            c.execute("INSERT INTO sessions(session_id,kind,title,created_at,updated_at,seen_at) VALUES(?,?,?,?,?,?)", (f"s{i}", "side", f"旁聊{i}", t, t + i, t + i))
            c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES(?,?,?,?,?)", (f"m{i}", f"s{i}", "user", "你好", t))
    lst = (await rpc.call("sessions.list", {}))["sessions"]
    assert len(lst) == 200 and lst[0]["session_id"] == "main" and lst[1]["session_id"] == "s204"
    from pam.session_tools import _list_sessions
    from pam.base.tool_api import ToolContext

    out = await _list_sessions(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"limit": 500})
    assert out["limit"] == 100 and len(out["sessions"]) == 100 and out["total"] >= 205


async def test_completions_start_no_turn_in_archived_session(app, fake_llm):
    """完成通知不往已归档会话里起回合：子任务交回、清单续跑、工作流完成通知、会话间投递都只留着，恢复后下一轮读到。"""
    ag = app.agent
    sid = ag.app.session_store.new_session("side", title="归档了")
    ag.app.session_store.add_message(sid, "user", "你好")
    from pam.chat.sessions import set_archived

    set_archived(app, sid, True)
    t = now()
    with app.db.write() as c:
        c.execute("INSERT INTO subagents(agent_id,parent_session_id,session_id,depth,title,task,status,result,delivered,created_at,finished_at)"
                  " VALUES('sub1',?,'ses_child',1,'查资料','查','succeeded','查到了',0,?,?)", (sid, t, t))
        c.execute("INSERT INTO todos(session_id,items,updated_at) VALUES(?,?,?)", (sid, '[{"text":"第二步","status":"pending"}]', t))
    n_calls = len(fake_llm.calls)
    assert await ag.recovery.run_handoff(sid) is None
    assert await ag.recovery.run_todo_continue(sid) is None
    assert await ag.recovery.run_restart_resume(sid) is None
    await app.workflows._direct_notice(sid, "wf_x", "工作流做完了")
    assert app.comm.pump(sid) is None
    assert len(fake_llm.calls) == n_calls
    assert app.db.one("SELECT delivered FROM subagents WHERE agent_id='sub1'")["delivered"] == 0  # 留着没交回
    assert app.db.one("SELECT 1 AS x FROM messages WHERE session_id=? AND content='工作流做完了'", (sid,))
