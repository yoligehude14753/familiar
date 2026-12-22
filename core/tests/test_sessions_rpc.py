# 会话管理接口（sessions-rpc）：sessions.list 字段/排序/归档过滤、archive/pin/rename/delete、已读指针与 unread_count、迁移不亮点。
# 跑：uv run pytest tests/test_sessions_rpc.py
# 需要：conftest 的 app 夹具（假 LLM），不连网。
import asyncio

import pytest

from pam.store.db import now
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


async def turn_done(app, sid):
    for _ in range(200):
        if not app.agent.busy(sid):
            return
        await asyncio.sleep(0.02)


async def test_personal_side_retention_dates_and_restore(app, monkeypatch):
    from pam.chat import session_store, sessions
    from pam.store import retention

    day = 86400
    start = now()
    clock = [start]
    monkeypatch.setattr(session_store, "now", lambda: clock[0])
    monkeypatch.setattr(sessions, "now", lambda: clock[0])
    store = app.session_store
    stop = asyncio.Event()
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))

    def side(age, archived=None):
        sid = store.new_session("side")
        store.add_message(sid, "user", "聊天内容")
        store.session_patch(sid, updated_at=start - age * day, archived=int(archived is not None),
                            archived_at=start - archived * day if archived is not None else None)
        return sid

    stale, recent = side(30), side(29)
    old, manual, restore = side(100, 60), side(90, 29), side(90, 29)
    child = store.new_session("subagent", parent_id=manual)
    store.add_message(child, "user", "子任务")
    first = retention.daily(app, app.db, start)["sidechat_started_at"]
    await store.maintain_side_chats(first, stop)
    assert store.session(stale)["archived_at"] == start
    assert not store.session(recent)["archived"]
    assert store.session(old)["archived_at"] == start - 60 * day
    assert (await rpc.call("sessions.list", {"archived": True, "limit": 1}))["personal_retention_days"] == 30
    assert "personal_retention_days" not in await rpc.call("sessions.list", {})
    await rpc.call("session.unarchive", {"session_id": restore})

    clock[0] += day
    assert retention.daily(app, app.db, clock[0])["sidechat_started_at"] == first
    await store.maintain_side_chats(first, stop)
    assert not store.session(restore)["archived"]
    assert store.session(recent)["archived_at"] == clock[0]
    assert not app.db.one("SELECT 1 FROM sessions WHERE session_id IN (?,?)", (manual, child))
    assert not app.db.one("SELECT 1 FROM messages WHERE session_id IN (?,?)", (manual, child))
    assert app.db.one("SELECT 1 FROM events WHERE type='sessions.updated' AND json_extract(payload,'$.session_id')=?"
                      " AND json_extract(payload,'$.change')='deleted'", (manual,))

    clock[0] = start + 30 * day - 1
    await store.maintain_side_chats(first, stop)
    assert store.session(old)["archived"] and store.session(stale)["archived"]
    clock[0] += 1
    await store.maintain_side_chats(first, stop)
    assert not app.db.one("SELECT 1 FROM sessions WHERE session_id IN (?,?)", (old, stale))
    assert store.session(recent)["archived"]


@pytest.mark.parametrize("archived", [False, True])
async def test_personal_side_retention_skips_protected_sessions(app, archived):
    from conftest import hold_turn

    t = now()
    old = t - 31 * 86400
    store = app.session_store

    def protected(kind="side", context=None, **patch):
        sid = store.new_session(kind, context=context)
        store.add_message(sid, "user", "需保留")
        store.session_patch(sid, updated_at=old, archived=int(archived), archived_at=old if archived else None, **patch)
        return sid

    keep = [protected(kind) for kind in ("main", "goal", "feed", "task", "idea", "group")]
    keep += [protected(context={key: "x"}) for key in ("project_id", "project_chat", "origin_kind", "bot_id", "inspiration", "team_id")]
    keep.append(protected(pinned=1))
    if archived:
        missing = protected()
        store.session_patch(missing, archived_at=None)
        keep.append(missing)
    pending, busy = protected(), protected()
    child = store.new_session("subagent", parent_id=pending)
    draft, sending, receiving, leased = protected(), protected(), protected(), protected()
    keep += [draft, sending, receiving, leased]
    receiver = store.new_session("workflow", parent_id=receiving)
    remote = store.new_session("subagent", parent_id=leased)
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,session_id,status,created_at)"
                  " VALUES('retention_ap','fs.write','{}',?,'pending',?)", (child, t))
        c.execute("INSERT INTO uploads(file_id,session_id,name,mime,size,path,created_at)"
                  " VALUES('draft',?,'draft.txt','text/plain',1,'uploads/draft.txt',?)", (draft, t - 29 * 86400))
        c.executemany("INSERT INTO comm_deliveries(delivery_id,from_session,to_session,status,created_at)"
                      " VALUES(?,?,?,'queued',?)", [("out", sending, "main", old), ("in", "main", receiver, old)])
        c.execute("INSERT INTO session_owner(session_id,owner,epoch,lease_until) VALUES(?,'mac',1,?)", (remote, t + 60))
    holder = hold_turn(app.agent, busy)
    try:
        await store.maintain_side_chats(t - 90 * 86400, asyncio.Event())
        for sid in [*keep, busy, pending]:
            assert bool(store.session(sid)["archived"]) is archived
        assert app.agent.busy(busy)
        assert app.db.one("SELECT status FROM approvals WHERE approval_id='retention_ap'")["status"] == "pending"
        assert app.db.one("SELECT 1 FROM uploads WHERE file_id='draft'")
        assert app.db.one("SELECT COUNT(*) AS n FROM comm_deliveries WHERE status='queued' AND delivery_id IN ('in','out')")["n"] == 2
    finally:
        app.agent.turns.finish(holder, "cancelled")


async def test_sessions_manage(app):
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    call = rpc.call
    ag = app.agent
    ag.app.session_store.main_session_id()
    a = ag.app.session_store.new_session("side", title="甲")
    b = ag.app.session_store.new_session("side", title="乙")
    ag.app.session_store.add_message(a, "user", "你好")
    ag.app.session_store.add_message(b, "user", "**粗体**\n第二行")

    lst = (await call("sessions.list", {}))["sessions"]
    assert lst[0]["session_id"] == "main" and lst[0]["is_primary"] and not lst[0]["is_thread"]
    assert {"status", "snippet", "created_at", "archived", "pinned", "unread_count"} <= set(lst[1])
    assert next(x for x in lst if x["session_id"] == b)["snippet"] == "粗体 第二行"
    assert all(x["unread_count"] == 0 for x in lst)

    # 置顶排在主聊天之后；归档清置顶，默认列表没有，archived:true 里有
    await call("session.pin", {"session_id": a})
    ids = [x["session_id"] for x in (await call("sessions.list", {}))["sessions"]]
    assert ids[:2] == ["main", a]
    await call("session.archive", {"session_id": a})
    await call("session.archive", {"session_id": a})  # 幂等
    assert a not in [x["session_id"] for x in (await call("sessions.list", {}))["sessions"]]
    arc = (await call("sessions.list", {"archived": True}))["sessions"]
    assert [x["session_id"] for x in arc] == [a] and arc[0]["archived"] and not arc[0]["pinned"]
    with pytest.raises(RpcError) as e:
        await call("session.pin", {"session_id": a})
    assert e.value.code == "bad_request"

    # 主聊天不能归档/重命名/删除；不存在 not_found；重命名空串报错
    for m, extra in (("session.archive", {}), ("session.rename", {"title": "x"}), ("session.delete", {})):
        with pytest.raises(RpcError) as e:
            await call(m, {"session_id": "main", **extra})
        assert e.value.code == "bad_request"
    with pytest.raises(RpcError) as e:
        await call("session.archive", {"session_id": "ses_nope"})
    assert e.value.code == "not_found"
    with pytest.raises(RpcError) as e:
        await call("session.rename", {"session_id": b, "title": "  \n "})
    assert e.value.code == "bad_request"
    assert (await call("session.rename", {"session_id": b, "title": "  新\n名字 " + "长" * 80}))["title"] == ("新 名字 " + "长" * 80)[:60]

    # 未读：agent 消息 +1；mark_seen 归零；mark_unread 变 1；chat.unread_count 不含已归档
    ag.app.session_store.post_agent_message(b, "有新进展")
    ag.app.session_store.post_agent_message(a, "归档里的消息")
    assert next(x for x in (await call("sessions.list", {}))["sessions"] if x["session_id"] == b)["unread_count"] == 1
    assert (await call("chat.unread_count", {})) == {"unread_count": 1, "sessions": {b: 1}}
    assert (await call("sessions.list", {"archived": True}))["sessions"][0]["unread_count"] == 1  # agent 消息不恢复归档
    assert (await call("chat.mark_seen", {"session_id": b}))["unread_count"] == 0
    assert (await call("session.mark_unread", {"session_id": b}))["unread_count"] == 1
    assert (await call("chat.mark_seen", {"session_id": b}))["unread_count"] == 0

    # 在已归档会话里发消息：自动恢复并标已读（发消息前有 1 条未读）
    assert (await call("sessions.list", {"archived": True}))["sessions"][0]["unread_count"] == 1
    r = await call("chat.stream", {"session_id": a, "text": "继续"})
    s = next(x for x in (await call("sessions.list", {}))["sessions"] if x["session_id"] == a)
    assert not s["archived"] and s["unread_count"] == 0
    await turn_done(app, a)

    # 删除：消息、子会话、目标线程引用清掉，产物保留
    sub = ag.app.session_store.new_session("subagent", parent_id=b)
    ag.app.session_store.add_message(sub, "user", "子任务")
    t = now()
    with app.db.write() as c:
        # pending 审批（本会话和子会话各一条）先按 deny 结案、再随会话删掉；session 级授权删掉，长期授权保留
        for aid, ss in (("ap_b", b), ("ap_sub", sub)):
            c.execute("INSERT INTO approvals(approval_id,tool,payload,session_id,status,created_at) VALUES(?,'fs.write','{}',?,'pending',?)", (aid, ss, t))
        c.execute("INSERT INTO grants(grant_id,tool,effect,scope_kind,lifetime,session_id,created_at) VALUES('gr_s','fs.write','allow','tool','session',?,?)", (b, t))
        c.execute("INSERT INTO grants(grant_id,tool,effect,scope_kind,lifetime,session_id,created_at) VALUES('gr_d','fs.write','allow','tool','durable',?,?)", (b, t))
        c.execute("INSERT INTO goals(goal_id,title,thread_session_id,created_at,updated_at) VALUES('g1','目标',?,?,?)", (b, t, t))
        c.execute("INSERT INTO artifacts(artifact_id,title,kind,path,session_id,created_at) VALUES('art1','产物','file','outputs/a.md',?,?)", (b, t))
    await call("session.delete", {"session_id": b})
    assert not app.db.one("SELECT 1 AS x FROM sessions WHERE session_id IN (?,?)", (b, sub))
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE session_id IN (?,?)", (b, sub))
    assert app.db.one("SELECT thread_session_id FROM goals WHERE goal_id='g1'")["thread_session_id"] is None
    assert app.db.one("SELECT session_id FROM artifacts WHERE artifact_id='art1'") == {"session_id": None}
    assert {x["approval_id"]: x["status"] for x in app.db.all("SELECT approval_id,status FROM approvals WHERE approval_id IN ('ap_b','ap_sub')")} == {}  # 先按 deny 结案（撤掉各端通知），随后 forget_run 按登记表（approvals on_session=delete）把这两行连同载荷一起删（M25）
    assert [x["grant_id"] for x in app.db.all("SELECT grant_id FROM grants WHERE grant_id IN ('gr_s','gr_d')")] == ["gr_d"]
    assert r["session_id"] == a


async def test_delete_while_replying_and_events_purged(app, fake_llm):
    """删正在回复的旁聊：先停稳再删，收尾不写回孤立消息；补推表里这条旁聊的正文增量 / 表情等都清掉（R-08）。"""
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    ag = app.agent
    ag.app.session_store.main_session_id()
    sid = ag.app.session_store.new_session("side", title="丙")
    ag.app.session_store.add_message(sid, "user", "旧问题")
    app.bus.emit("message.reaction", {"session_id": sid, "message_id": "m_x", "emoji": "👍"})
    started = asyncio.Event()

    async def hook(messages):
        started.set()
        await asyncio.sleep(30)

    fake_llm.hook = hook
    t = asyncio.ensure_future(ag.run_turn("写一段很长的", session_id=sid))
    await asyncio.wait_for(started.wait(), 5)
    await rpc.call("session.delete", {"session_id": sid})
    await asyncio.wait_for(t, 5)
    fake_llm.hook = None
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE session_id=?", (sid,))
    assert not app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,))
    left = [r["type"] for r in app.db.all("SELECT type FROM events WHERE json_extract(payload,'$.session_id')=?", (sid,))]
    assert left and set(left) == {"sessions.updated"}
