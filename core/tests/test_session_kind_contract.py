# 会话 kind 与 CONTRACT 的一致性（ARCHITECTURE_FEATURE_LEDGER「Core 已知问题」复核，2026-11-06）。
# CONTRACT「Session」：kind ∈ main / side（旁聊和目标线程）/ discuss（动态讨论）/ idea / task / subagent。
# 库里存内部 kind（feed / goal），凡是出给端上和模型的地方都要换成契约 kind（sessions.KIND），接受过滤参数时契约 kind 也要认。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio

from pam.store.events import SESSIONS_UPDATED
from pam.entry.rpc import Rpc
from pam.session_tools import _create_session, _list_sessions
from pam.base.tool_api import ToolContext


def rpc(app):
    return Rpc(app, lambda coro: asyncio.ensure_future(coro))


def _discuss(app) -> str:
    """同 feed.discuss_session：内部 kind=feed 的动态讨论会话，补一条可见消息让它进默认列表。"""
    sid = app.session_store.new_session("feed", title="一篇帖子", context={"unit_id": "unit_x"})
    app.session_store.add_message(sid, "user", "聊聊这篇")
    app.session_store.add_message(sid, "assistant", "好啊")
    return sid


async def test_discuss_kind_in_rpc_outputs(app):
    app.modules.set("search", True)  # search 默认关（MVP V0.1）
    sid = _discuss(app)
    r = rpc(app)
    assert app.db.one("SELECT kind FROM sessions WHERE session_id=?", (sid,))["kind"] == "feed"  # 库里仍是内部 kind
    by = {s["session_id"]: s for s in (await r.call("sessions.list", {}))["sessions"]}
    assert by[sid]["kind"] == "discuss"
    assert (await r.call("sessions.get", {"session_id": sid}))["kind"] == "discuss"
    created = [e["payload"] for e in app.bus.since(0, 10000) if e["event"] == SESSIONS_UPDATED and e["payload"].get("change") == "created"]
    assert [e["kind"] for e in created if e["session_id"] == sid] == ["discuss"]
    hits = [g for g in (await r.call("search", {"query": "聊聊这篇", "types": ["side"]}))["groups"] if g["type"] == "side"]
    assert hits and all(i["session_kind"] == "discuss" for i in hits[0]["items"] if i["session_id"] == sid)


async def test_chat_list_sessions_discuss_kind_filter(app):
    """模型工具 chat.list_sessions：返回契约 kind discuss，过滤参数也认 discuss（内部名 feed 兼容）。"""
    sid = _discuss(app)
    ctx = ToolContext(session_id="main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    out = await _list_sessions(app, ctx, {})
    assert {s["session_id"]: s["kind"] for s in out["sessions"]}[sid] == "discuss"
    for k in ("discuss", "feed"):
        got = await _list_sessions(app, ctx, {"kind": k})
        assert "error" not in got, got
        assert [s["session_id"] for s in got["sessions"]] == [sid] and got["sessions"][0]["kind"] == "discuss"
    assert "error" in await _list_sessions(app, ctx, {"kind": "nope"})


async def test_comm_list_sessions_uses_contract_kind(app):
    """模型工具 comm.list_sessions：kind 用契约名（discuss / side），和 comm.history、sessions.list 一致；过滤参数认契约名也认内部名。"""
    app.modules.set("session_comm", True)
    sid = _discuss(app)
    goal = app.session_store.new_session("goal", title="学吉他")
    app.session_store.add_message(goal, "user", "开始")
    kinds = {x["session_id"]: x["kind"] for x in app.comm.list_for("main")}
    assert kinds[sid] == "discuss" and kinds[goal] == "side"
    assert {x["session_id"] for x in app.comm.list_for("main", kind="discuss")} == {sid}
    assert {x["session_id"] for x in app.comm.list_for("main", kind="feed")} == {sid}
    assert goal in {x["session_id"] for x in app.comm.list_for("main", kind="side")}
    assert {x["session_id"] for x in app.comm.list_for("main", kind="goal")} == {goal}


async def test_chat_create_session_goal_emits_contract_kind(app):
    """模型工具 chat.create_session{kind:"goal"}：sessions.updated{change:"created"} 的 kind 是契约名 side（同 agent.new_session）。"""
    ctx = ToolContext(session_id="main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    s0 = app.bus.last_seq()
    out = await _create_session(app, ctx, {"kind": "goal", "title": "练口语"})
    assert "error" not in out
    ev = [e["payload"] for e in app.bus.since(s0) if e["event"] == SESSIONS_UPDATED and e["payload"].get("change") == "created"]
    assert ev and ev[-1]["session_id"] == out["session_id"] and ev[-1]["kind"] == "side"
    assert (await rpc(app).call("sessions.get", {"session_id": out["session_id"]}))["kind"] == "side"
