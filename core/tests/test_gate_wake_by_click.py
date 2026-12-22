# 等卡的叫醒约定（M65 回归）：主回合里送审（gate_for_turn）他点卡 / 说话马上叫醒；后台任务送审（gate_for_task）不被说话叫醒，只由决定叫醒；
# 没放行时对外写的原因只按真实决定写，不把「他刚说了话」写成「他没同意」。
from pam.base.tool_api import ALLOW_ALL

import asyncio

from _switches import mail_send_on, send_tool  # noqa: F401  message.use 发邮件归「发邮件」模块（默认关）

from pam.base.tool_api import ToolContext

ARGS = {"recipient": "bob@example.com", "subject": "hi", "body": "你好"}


def ctx(**kw):
    return ToolContext("main", origin="chat", audience="chat", turn={}, turn_id="t-1", **{'allow': ALLOW_ALL, **kw})


async def card(app):
    for _ in range(100):
        rows = app.db.all("SELECT approval_id FROM approvals WHERE status='pending'")
        if rows:
            return rows[0]["approval_id"]
        await asyncio.sleep(0.02)
    raise AssertionError("没出卡")


async def test_turn_gate_is_woken_by_click_and_task_gate_is_not(app):
    tool = send_tool(app)
    t = asyncio.create_task(app.sentinel.gate_for_turn(tool, ARGS, ctx()))
    aid = await card(app)
    app.sentinel.user_spoke("main")
    g = await asyncio.wait_for(t, 3)
    assert not g.allowed and g.decision == app.sentinel.USER_SPOKE
    app.sentinel.decide(aid, "deny")
    t = asyncio.create_task(app.sentinel.gate_for_task(tool, {**ARGS, "subject": "task"}, ctx()))
    aid = await card(app)
    app.sentinel.user_spoke("main")
    await asyncio.sleep(0.2)
    assert not t.done()  # 后台任务的卡不因用户说话而醒
    app.sentinel.decide(aid, "deny")  # 点拒绝（approval.decide）叫醒它
    g = await asyncio.wait_for(t, 3)
    assert not g.allowed and g.decision != app.sentinel.USER_SPOKE


async def test_side_and_task_audience_rules(app):
    tool = send_tool(app)
    t = asyncio.create_task(app.sentinel.gate_for_turn(tool, ARGS, ToolContext("main", origin="chat", audience="task", turn={}, turn_id="t-2", allow=ALLOW_ALL)))
    aid = await card(app)
    app.sentinel.user_spoke("main")
    await asyncio.sleep(0.2)
    assert not t.done()  # 没人在场的回合（定时 / 后台）不被说话叫醒
    app.sentinel.decide(aid, "deny")
    await asyncio.wait_for(t, 3)


async def test_connector_write_gate_wakes_only_on_click(app):
    """连接器写操作的卡（用户 11-29 定）：聊天里说话不算「用户在场」、不叫醒它；只有点卡上的按钮才叫醒。"""
    from pam.mesh.connector_proxy import ConnectorProxy

    p = ConnectorProxy(app)
    info = {"ctx": ctx(), "remote": None}
    t = asyncio.create_task(p._gate(info, "tok", {"id": "mail", "name": "邮箱"}, ["send", "x"]))
    aid = await card(app)
    app.sentinel.user_spoke("main")
    await asyncio.sleep(0.2)
    assert not t.done()  # 说话不叫醒，卡还在等
    app.sentinel.decide(aid, "deny")  # 点拒绝叫醒
    msg = await asyncio.wait_for(t, 3)
    assert "没有运行" in msg and "user_spoke" not in msg


def test_refusal_wording_follows_the_real_decision():
    from pam.jobs.approval_card import GateResult

    def g(d):
        return GateResult(False, {}, d, "原因", None, "")

    assert "还在等" in g("user_spoke").refusal() and "没有同意" not in g("user_spoke").refusal()
    assert "过期" in g("timed_out").refusal()
    assert "没有同意" in g("deny").refusal()
