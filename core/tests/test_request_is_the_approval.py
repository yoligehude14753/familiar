# 请求是唯一批准对象：一次批准只属于那一个请求；没有「允许一次」连带的本轮授权，也没有同对话免卡窗口；
# 子任务的上下文从派它的真实父上下文派生（来源、没人在场、工具范围），重启续跑据派出时记下的父上下文还原。
import asyncio

from pam.base.tool_api import ALLOW_ALL, ToolContext
from pam.jobs import origins
from pam.tools.subagent.subagents import parent_from_record, parent_record
from test_consent import args, asks, chat, decide, msg_tool


async def test_two_different_requests_do_not_share_one_approval(app):
    tool = msg_tool(app)
    first, _ = await decide(app, tool, args(body="第一条"), "allow_once", ctx=chat("same"))
    assert first.allowed
    assert await asks(app, tool, args(body="第二条"), chat("same"))


async def test_same_tool_with_changed_args_needs_a_new_approval(app):
    tool = msg_tool(app)
    approved, _ = await decide(app, tool, args(body="原文"), "allow_once", ctx=chat("t1"))
    assert approved.allowed
    assert await asks(app, tool, args(body="改过的正文"), chat("t1"))
    assert await asks(app, tool, args(recipient="eve@example.com", body="原文"), chat("t1"))


async def test_allow_once_creates_no_grant(app):
    tool = msg_tool(app)
    await decide(app, tool, args(), "allow_once", ctx=chat("turn-a"))
    assert app.db.all("SELECT * FROM grants") == []
    assert app.sentinel.active_rules() == []


async def test_no_conversation_auto_approve_for_the_same_recipient(app):
    tool = msg_tool(app)
    await decide(app, tool, args(body="上一轮"), "allow_once", ctx=chat("t1"))
    assert await asks(app, tool, args(body="下一轮"), chat("t2"))
    assert app.db.all("SELECT * FROM approvals WHERE decision='auto_allow'") == []


async def test_user_created_long_term_rule_still_applies(app):
    tool = msg_tool(app)
    await decide(app, tool, args(), "allow_always", ctx=chat("t1"), scope_kind="recipient")
    assert (await app.sentinel.gate(tool, args(body="新的一条"), chat("t2"))).decision == "grant_allow"


async def test_subagent_context_derives_from_the_real_parent(app, monkeypatch):
    seen: dict = {}

    async def capture(aid, sid, text, goal_id, rules, meta=None, hidden=False, clock=None):
        seen.update(unattended=origins.UNATTENDED.get(), goal_id=goal_id, rules=rules, sid=sid)

    monkeypatch.setattr(app.subagents, "_run", capture)
    parent = ToolContext(session_id="main", origin="schedule", turn_id="turn-p", allow=frozenset({"memory", "web_search"}),
                         unattended=True, goal_id="goal-1", acceptance_rules=[{"text": "给出证据"}])
    result = await app.subagents.spawn(parent, "查一下资料", target_node_id=None)
    await asyncio.sleep(0)
    await app.subagents.tasks[result["agent_id"]]
    context = app.session_store.session(result["session_id"])["context"]
    assert sorted(context["allow"]) == ["memory", "web_search"]
    assert seen == {"unattended": True, "goal_id": "goal-1", "rules": [{"text": "给出证据"}], "sid": result["session_id"]}
    revived = parent_from_record(context["parent"])
    assert (revived.origin, revived.turn_id, revived.unattended, revived.allow) == ("schedule", "turn-p", True, frozenset({"memory", "web_search"}))


def test_parent_record_roundtrip_keeps_unrestricted_scope_and_refuses_missing_record():
    parent = ToolContext(session_id="main", origin="chat", turn_id="t", allow=ALLOW_ALL)
    assert parent_from_record(parent_record(parent)).allow is ALLOW_ALL
    assert parent_from_record(None) is None and parent_from_record({}) is None
