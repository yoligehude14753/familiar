# 主动卡回合（整轮因外来内容被标成非用户本人）里点审批卡：approval.decide 凭点击消息下发，决定以点击的结构化参数为准；
# 没有点击、只打字、点的是别的卡、付款卡的限制，都不因此放宽。
# 跑（只能在 daheng 上）：REMOTE_HOST=daheng REMOTE_PYTEST_FILES="tests/test_approval_click_tainted.py" bash ops/release/tools/remote_test.sh core
from pam.base.tool_api import ALLOW_ALL

import json
import time

from pam.turn import reply_tools
from pam.base.tool_api import ToolContext

BOB = {"recipient": "bob@example.com", "subject": "周报", "body": "本周周报"}
SEND_CARD = {"kind": "send", "channel": "email"}
PAY_CARD = {"kind": "payment", "merchant": "S", "amount_minor": 1650, "currency": "CNY", "items": []}
PAY = {"merchant": "S", "amount_minor": 1650, "currency": "CNY"}


def add_card(app, aid, tool="message.use", payload=BOB, card=SEND_CARD, at=None):
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,reason,created_at,card) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (aid, tool, json.dumps(payload), "{}", "chat", "main", "pending", "x", at or time.time() - 10, json.dumps(card)))


def add_user_message(app, mid, content, **src):
    meta = {"input": {"origin": "user", **src}}
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,meta,created_at) VALUES(?,?,?,?,?,?)", (mid, "main", "user", content, json.dumps(meta), time.time() - 5))


def click(app, mid, aid, decision="allow_once", **ref):
    add_user_message(app, mid, "允许这一次", via="click", ref={"approval_id": aid, "decision": decision, **ref})


def tainted_ctx(*message_ids):
    """主动卡回合：整轮的输入带外来内容（tainted），点卡的消息是之后并入这一轮的。"""
    return ToolContext(session_id="main", origin="chat", turn_id="turn_t",
                       turn={"input_id": message_ids[0], "steered_ids": list(message_ids[1:]), "input_source": {"origin": "user", "tainted": True, "via": "click"}}, allow=ALLOW_ALL)


def status(app, aid):
    return app.db.one("SELECT status FROM approvals WHERE approval_id=?", (aid,))["status"]


async def decide(app, ctx, **a):
    return await reply_tools.approval_decide(app, ctx, a)


async def test_click_on_tainted_turn_offers_tool_and_decides_by_the_click(app):
    add_card(app, "apr_a")
    add_user_message(app, "m_card", "好，回她", via="click", ref={"card": "i1"}, tainted=True)
    click(app, "m_click", "apr_a", "allow_once")
    ctx = tainted_ctx("m_card", "m_click")
    assert reply_tools.has_pending_approvals(app, ctx)
    out = await decide(app, ctx, approval_id="apr_a", decision="allow_once")
    assert out["status"] == "approved" and out["source"] == "click" and status(app, "apr_a") == "approved"


async def test_click_wins_over_what_the_model_fills_in(app):
    add_card(app, "apr_a")
    add_card(app, "apr_b")
    click(app, "m_click", "apr_a", "deny")
    ctx = tainted_ctx("m_click")
    out = await decide(app, ctx, approval_id="apr_a", decision="allow_once")  # 模型另填成批准：以点的「拒绝」为准
    assert out["status"] == "denied" and out["decision"] == "deny" and status(app, "apr_a") == "denied"
    out = await decide(app, ctx, approval_id="apr_b", decision="allow_once")  # 模型另填别的卡 id：这一下没点过它
    assert "error" in out and status(app, "apr_b") == "pending"


async def test_typed_yes_on_tainted_turn_is_still_refused(app):
    add_card(app, "apr_a")
    add_user_message(app, "m_card", "好，回她", via="click", ref={"card": "i1"}, tainted=True)
    add_user_message(app, "m_typed", "好", via="typed")
    ctx = tainted_ctx("m_card", "m_typed")
    assert not reply_tools.has_pending_approvals(app, ctx)
    out = await decide(app, ctx, approval_id="apr_a", decision="allow_once")
    assert "只能在用户的对话里做" in out["error"] and status(app, "apr_a") == "pending"


async def test_click_on_another_card_does_not_release_this_one(app):
    add_card(app, "apr_a")
    add_card(app, "apr_b")
    click(app, "m_click", "apr_b", "allow_once")
    ctx = tainted_ctx("m_click")
    out = await decide(app, ctx, approval_id="apr_a", decision="allow_once")
    assert "只能在用户的对话里做" in out["error"] and status(app, "apr_a") == "pending"
    assert (await decide(app, ctx, approval_id="apr_b", decision="allow_once"))["status"] == "approved"


async def test_click_before_the_card_does_not_count(app):
    add_card(app, "apr_a", at=time.time() + 10)
    click(app, "m_click", "apr_a", "allow_once")
    ctx = tainted_ctx("m_click")
    assert not reply_tools.has_pending_approvals(app, ctx)
    out = await decide(app, ctx, approval_id="apr_a", decision="allow_once")
    assert "error" in out and status(app, "apr_a") == "pending"


async def test_payment_card_still_only_takes_allow_once_or_deny(app):
    add_card(app, "apr_p", "checkout.submit", PAY, PAY_CARD)
    click(app, "m_click", "apr_p", "allow_always", scope="tool")
    ctx = tainted_ctx("m_click")
    out = await decide(app, ctx, approval_id="apr_p", decision="allow_once")  # 点的是放权：付款卡不收，也不被模型改填成 allow_once
    assert "付款卡只能批准这一次或拒绝" in out["error"] and status(app, "apr_p") == "pending"
    add_card(app, "apr_q", "checkout.submit", PAY, PAY_CARD)
    typed = ToolContext(session_id="main", origin="chat", turn_id="turn_u", turn={"input_id": "m_t", "input_source": {"origin": "user"}}, allow=ALLOW_ALL)
    add_user_message(app, "m_t", "随便付", via="typed")
    out = await decide(app, typed, approval_id="apr_q", decision="allow_always", scope="tool")
    assert "error" in out and status(app, "apr_q") == "pending"
    click(app, "m_ok", "apr_q", "allow_once")
    assert (await decide(app, tainted_ctx("m_ok"), approval_id="apr_q", decision="deny"))["status"] == "approved"
