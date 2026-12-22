# approval.decide 把「一次点击 / 一句话」绑到某一张卡（付款红队 G06）：
# 点了 A 卡，模型再对 B 卡调批准不能放行；一句话批了一张卡就用掉了，不能再批第二张；他自己点的、对这张卡说的，照旧能批。
# 跑：uv run pytest tests/test_approval_decide_binding.py
from pam.base.tool_api import ALLOW_ALL

import json

from pam.base.tool_api import ToolContext
from pam.turn import reply_tools
from test_approval_click_tainted import add_card, add_user_message, click, status


def ctx_of(*message_ids):
    """普通的用户回合（没有外来内容）：触发这一轮的是这些用户消息。"""
    return ToolContext(session_id="main", origin="chat", turn_id="turn_b",
                       turn={"input_id": message_ids[0], "steered_ids": list(message_ids[1:]), "input_source": {"origin": "user"}}, allow=ALLOW_ALL)


async def decide(app, ctx, **a):
    return await reply_tools.approval_decide(app, ctx, a)


async def test_click_on_a_cannot_decide_b(app):
    add_card(app, "apr_a")
    add_card(app, "apr_b")
    click(app, "m_click", "apr_a", "allow_once")
    ctx = ctx_of("m_click")
    out = await decide(app, ctx, approval_id="apr_b", decision="allow_once")
    assert "别的审批卡" in out["error"] and status(app, "apr_b") == "pending"
    out = await decide(app, ctx, approval_id="apr_a", decision="allow_once")  # 点的那张照旧能批
    assert out["status"] == "approved" and out["source"] == "click"


async def test_typed_after_the_click_still_decides_b(app):
    """不误伤：点了 A，之后又单独说了一句，那句话可以决定 B。"""
    add_card(app, "apr_a")
    add_card(app, "apr_b")
    click(app, "m_click", "apr_a", "allow_once")
    add_user_message(app, "m_typed", "第二个也好", via="typed")
    out = await decide(app, ctx_of("m_click", "m_typed"), approval_id="apr_b", decision="allow_once")
    assert out["status"] == "approved" and out["source"] == "message" and status(app, "apr_b") == "approved"


async def test_verbal_decide_two_pending_asks(app):
    """debug #19 P1-3：两张卡同时待批、他只说了「好」，不替他挑任何一张，回 ambiguous 让模型问清楚；两张都还是待批。"""
    add_card(app, "apr_a")
    add_card(app, "apr_b")
    add_user_message(app, "m_ok", "好", via="typed")
    out = await decide(app, ctx_of("m_ok"), approval_id="apr_a", decision="allow_once")
    assert out["code"] == "ambiguous" and {c["approval_id"] for c in out["candidates"]} == {"apr_a", "apr_b"}
    assert status(app, "apr_a") == "pending" and status(app, "apr_b") == "pending"


async def test_single_pending_sentence_still_decides(app):
    """不误伤：只有一张待批时一句话照常批，decided_by 记下是哪句话。"""
    add_card(app, "apr_a")
    add_user_message(app, "m_ok", "好", via="typed")
    assert (await decide(app, ctx_of("m_ok"), approval_id="apr_a", decision="allow_once"))["status"] == "approved"
    assert json.loads(app.db.one("SELECT decided_by FROM approvals WHERE approval_id='apr_a'")["decided_by"])["message_id"] == "m_ok"
