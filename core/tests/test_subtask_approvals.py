# DEC-03 / T-024：子任务、工作流步骤碰到要批准的动作，卡出在发起它的可见对话里（照常能批、亮「等你确认」），子任务等着；
# 工作流运行详情能列出并直接批这次运行在等的卡。
from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio

from pam.base.tool_api import ToolContext


def _tool(app):
    """直接送审用的发送工具。message.use 的审批由 approval_fn 按参数算（exec_tool_body 在送审前替换），
    直接调 sentinel.gate 时这里照做一遍；邮件渠道归「发邮件」模块（默认关，04 TA-F3）。"""
    from dataclasses import replace

    app.modules.set("mail_send", True)
    tool = app.tools.get("message.use")
    return replace(tool, approval=tool.approval_fn(app, {"action": "send", "to": "a@example.com", "body": "hi", "channel": "email"}))


async def test_subagent_card_shows_in_parent_and_lights_needs_approval(app):
    side = app.session_store.new_session("side", title="旁聊")
    sub = app.session_store.new_session("subagent", title="查资料", parent_id=side, depth=1)
    worker = app.session_store.new_session("subagent", title="更深一层", parent_id=sub, depth=2)
    # 真派一个子任务时 app.subagents.spawn 会写这一行（subagents.status=running）：这是「这件子任务还在做」的账，
    # status_of 靠它（和那件子任务的回合账）区分「活着的卡」与「子任务做完之后留下的死卡」（块1，B1b 口径）。
    app.subagents.put({"agent_id": "sub_worker", "parent_session_id": sub, "session_id": worker, "depth": 2,
                       "title": "更深一层", "task": "查资料", "status": "running"})
    t = _tool(app)
    args = {"recipient": "a@example.com", "body": "hi", "channel": "email"}
    gate = asyncio.create_task(app.sentinel.gate(t, args, ToolContext(session_id=worker, origin="subagent", turn_id="turn_x", allow=ALLOW_ALL)))
    for _ in range(100):
        if app.sentinel.list():
            break
        await asyncio.sleep(0.01)
    row = app.sentinel.list()[0]
    assert row["session_id"] == side  # 沿 parent_id 找到可见的发起对话
    view = app.sentinel.view(row)
    assert view["card"]["via"] == {"kind": "subagent", "title": "更深一层", "session_id": worker}
    assert view["source"]["kind"] == "chat"  # 端上按会话落卡，不当成定时 / 主动那类进主聊天
    assert [r["approval_id"] for r in app.sentinel.for_session(side)] == [row["approval_id"]]
    assert app.agent.status_of(side)["activity"] == "needs_approval"  # 父对话没在回复也亮
    assert side in {s["session_id"] for s in app.agent.status_snapshot()}
    assert not gate.done()  # 子任务等着
    app.sentinel.decide(row["approval_id"], "allow_once")
    res = await asyncio.wait_for(gate, 5)
    assert res.allowed
    assert app.agent.status_of(side)["activity"] == "idle"


async def test_workflow_step_card_listed_on_run_detail(app):
    step = app.session_store.new_session("workflow", title="第二步", parent_id="main", depth=2, context={"workflow_run": "wfr_1"})
    aid = app.sentinel.prepare_request(_tool(app), {"recipient": "b@example.com", "body": "x", "channel": "email"},
                               {"recipient": "b@example.com", "channel": "email"}, ToolContext(session_id=step, origin="subagent", turn_id=NO_TURN, allow=ALLOW_ALL), "需要人工确认")
    row = app.db.one("SELECT session_id FROM approvals WHERE approval_id=?", (aid,))
    assert row["session_id"] == app.session_store.main_session_id()
    cards = app.workflows.pending_cards("wfr_1")
    assert [c["approval_id"] for c in cards] == [aid] and cards[0]["card"]["via"]["kind"] == "workflow"
    assert app.workflows.pending_cards("wfr_other") == []
    app.sentinel.decide(aid, "deny")
    assert app.workflows.pending_cards("wfr_1") == []


async def test_visible_session_card_unchanged(app):
    aid = app.sentinel.prepare_request(_tool(app), {"recipient": "c@example.com", "body": "x", "channel": "email"},
                               {"recipient": "c@example.com", "channel": "email"}, ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), "需要人工确认")
    r = app.sentinel.view(app.db.one("SELECT * FROM approvals WHERE approval_id=?", (aid,)))
    assert r["session_id"] == "main" and "via" not in r["card"]
