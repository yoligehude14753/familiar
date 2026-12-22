# 修 F07（用户决定形成授权 + 删除裸授权旁路）与 F06（跨 Core 委托只能收窄）：
#
# 反例（只做半修复仍会发生的那几条）：
#   1. 他点了 allow_once，模型再把决定改送同卡上更宽的合法选项 → 不能有持久授权；
#   2. 他口头说「好」，模型替他选 allow_always / allow_session → 不能建立任何规则；
#   3. permissions.grant 不再不经卡就写 grants（口头的一句话只出确认卡，点了才记）；
#   4. 卡上没有下发过的选项（没 label / 没这个范围）不能拿来当决定，选项 id 之外的 scope / lifetime 没有写权；
#   5. allow_always 另带 lifetime=session 不会静默落成 durable，直接明确报错；
#   6. 跨 Core：受限上下文不能在另一台 Core 上借 ALLOW_ALL 执行本地会拒的工具；帧里没声明范围不是「不限」。
#
# 正常路径（原本合法的能力仍然工作）：点卡放权、他口头批准这一次、口头说的规则经确认卡记下、声明范围内的远端执行照常。
#
# 跑：cd core && ./.venv/bin/python -m pytest tests/test_repair_grants.py -q
import asyncio
import json
import time

import pytest

from approval_helpers import confirm_rule
from pam.base.rpc_base import RpcError
from pam.base.tool_api import ALLOW_ALL, ToolContext
from pam.entry.rpc import Rpc
from pam.hybrid.remote import RemoteError, delegated_allow
from pam.tasking import approval_decide as ad
from pam.turn import reply_tools
from test_desktop_hybrid import pair  # noqa: F401  两台 Core 的集成夹具（跨 Core 委托用例）

BOB = {"recipient": "bob@example.com", "subject": "周报", "body": "本周周报"}
SEND_CARD = {"kind": "send", "channel": "email"}
LABELS = {"allow_once": "允许这一次", "deny": "不允许", "allow_session": "这件事里都允许",
          "allow_always:recipient": "以后都允许", "allow_always:channel": "以后这个渠道都允许", "deny_always:recipient": "以后都不允许"}


def add_card(app, aid, payload=None, card=None, at=None, scope=None):
    """手工插一张待批卡（真实卡由 gate/prepare_request 写）：scope 决定这张卡上能点哪些放权范围。"""
    sc = scope if scope is not None else {"recipient": "bob@example.com"}
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,reason,created_at,card) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (aid, "message.send", json.dumps(payload or BOB), json.dumps(sc), "chat", "main", "pending", "x",
                   at or time.time() - 10, json.dumps(card or SEND_CARD)))


def labels(app, aid, extra=None):
    """卡上每个选项的文字（建卡时模型写的；手工建的卡没有，这里补上 = 这些选项真的显示给他看过）。"""
    row = app.db.one("SELECT card FROM approvals WHERE approval_id=?", (aid,))
    card = json.loads(row["card"] or "{}")
    with app.db.write() as c:
        c.execute("UPDATE approvals SET card=? WHERE approval_id=?", (json.dumps({**card, "option_labels": {**LABELS, **(extra or {})}}), aid))


def add_message(app, mid, content, **src):
    meta = {"input": {"origin": "user", **src}}
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,meta,created_at) VALUES(?,?,?,?,?,?)",
                  (mid, "main", "user", content, json.dumps(meta), time.time() - 5))


def ctx_of(*mids, tainted=False):
    return ToolContext(session_id="main", origin="chat", turn_id="turn_r", allow=ALLOW_ALL,
                       turn={"input_id": mids[0], "steered_ids": list(mids[1:]), "input_source": {"origin": "user", "tainted": tainted}})


def grants(app):
    return app.db.all("SELECT * FROM grants ORDER BY created_at")


def status(app, aid):
    return app.db.one("SELECT status FROM approvals WHERE approval_id=?", (aid,))["status"]


async def decide(app, ctx, **a):
    return await reply_tools.approval_decide(app, ctx, a)


# ---------- 反例 1：点了 allow_once，模型改送同卡上更宽的那个合法选项 ----------
async def test_clicked_once_cannot_be_turned_into_a_wider_option(app):
    add_card(app, "apr_a")
    labels(app, "apr_a")  # 这张卡上确实下发过「以后都允许」（合法选项）
    add_message(app, "m_click", "允许这一次", via="click", ref={"approval_id": "apr_a", "option_id": "allow_once", "decision": "allow_once"})
    out = await decide(app, ctx_of("m_click"), approval_id="apr_a", decision="allow_always")
    assert out["status"] == "approved" and out["decision"] == "allow_once" and out["source"] == "click"  # 以点的那一下为准
    assert grants(app) == []  # 没有持久授权：一次点击只绑当前这个冻结请求
    by = json.loads(app.db.one("SELECT decided_by FROM approvals WHERE approval_id='apr_a'")["decided_by"])
    assert "rule" not in by and "allow_always" not in json.dumps(by)


async def test_wider_option_than_the_card_offered_is_refused(app):
    """卡上只给了「这一次 / 以后都发给这个人」，端或模型自己拼 allow_always:channel 不算卡上的选项。"""
    add_card(app, "apr_b")  # scope 里没有 channel：这张卡上不会生成「这个渠道」那一档
    labels(app, "apr_b")
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    with pytest.raises(RpcError) as e:
        await rpc.call("approval.decide", {"approval_id": "apr_b", "decision": "allow_always", "option_id": "allow_always:channel"})
    assert e.value.code == "bad_request" and "不在这张卡上" in str(e.value)
    assert status(app, "apr_b") == "pending" and grants(app) == []


# ---------- 反例 2：口头「好」不能变成长期 / 任务规则 ----------
async def test_verbal_yes_cannot_widen_into_a_rule(app):
    add_card(app, "apr_c")
    labels(app, "apr_c")
    add_message(app, "m_ok", "好", via="typed")
    for wider in ("allow_always", "allow_session", "deny_session", "deny_always"):
        out = await decide(app, ctx_of("m_ok"), approval_id="apr_c", decision=wider)
        assert "error" in out and "点" in out["error"], out
        assert status(app, "apr_c") == "pending" and grants(app) == []
    out = await decide(app, ctx_of("m_ok"), approval_id="apr_c", decision="allow_once")  # 说「好」批准这一次照常
    assert out["status"] == "approved" and out["source"] == "message" and grants(app) == []


def test_the_tool_no_longer_offers_scope_and_lifetime_to_the_model():
    """模型这一层没有 scope / lifetime 可填：放权的范围和期限只在卡上的选项里。"""
    assert "scope" not in reply_tools.APPROVAL_DECIDE.params and "lifetime" not in reply_tools.APPROVAL_DECIDE.params


# ---------- 反例 3：permissions.grant 不再不经卡就写授权 ----------
async def test_permissions_grant_only_opens_a_confirmation_card(app):
    from pam.tools import permissions as misc

    mid = app.session_store.add_message("main", "user", "以后给 bob@example.com 发不用问我了")
    ctx = ToolContext(session_id="main", origin="chat", turn={"input_id": mid}, turn_id="turn_g", allow=ALLOW_ALL)
    out = await misc._perm_grant(app, ctx, {"recipient": "bob@example.com"})
    assert out["status"] == "confirm" and out["scope"] == {"recipient": "bob@example.com"}
    assert grants(app) == [] and status(app, out["approval_id"]) == "pending"  # 一句话本身不产生授权
    wide = await misc._perm_grant(app, ctx, {"channel": "email"})  # 换成整个渠道也一样：只出卡
    assert wide["scope"] == {"channel": "email"} and grants(app) == []
    # 他点了卡上那一项才真的记下，之后照常放行
    await confirm_rule(app, out["approval_id"], "allow_always:recipient")
    g = grants(app)
    assert len(g) == 1 and (g[0]["tool"], g[0]["scope_kind"], g[0]["scope_value"], g[0]["lifetime"]) == \
        ("channel:email", "recipient", "bob@example.com", "durable")
    assert g[0]["source_approval"] == out["approval_id"]  # 授权记得住是哪张卡上点的


async def test_permission_rule_card_refuses_a_scope_that_was_not_offered(app):
    from pam.tools import permissions as misc

    mid = app.session_store.add_message("main", "user", "以后邮件都直接发")
    ctx = ToolContext(session_id="main", origin="chat", turn={"input_id": mid}, turn_id="turn_h", allow=ALLOW_ALL)
    out = await misc._perm_grant(app, ctx, {"channel": "email"})
    assert out["scope"] == {"channel": "email"}
    with pytest.raises(RpcError) as e:  # 这张卡上只有 channel 那一档：换个范围点不下去
        await confirm_rule(app, out["approval_id"], "allow_always:recipient")
    assert "不在这张卡上" in str(e.value)
    assert grants(app) == [] and status(app, out["approval_id"]) == "pending"
    await confirm_rule(app, out["approval_id"], "allow_always:channel")  # 卡上那一档照常能点
    assert [(g["tool"], g["scope_kind"], g["scope_value"]) for g in grants(app)] == [("channel:email", "channel", "email")]


# ---------- 反例 4 / 5：选项是唯一来源；寿命自相矛盾要明说 ----------
async def test_scope_and_lifetime_from_the_caller_are_not_a_source(app):
    add_card(app, "apr_d")
    labels(app, "apr_d")
    with pytest.raises(ValueError):
        app.sentinel.decide("apr_d", "allow_always", scope_kind="channel", lifetime="session")  # 不会静默落成 durable
    assert grants(app) == [] and status(app, "apr_d") == "pending"
    # 选项说的是 recipient：另传 channel 也不采信
    app.sentinel.decide("apr_d", "allow_always", option_id="allow_always:recipient", scope_kind="channel")
    g = grants(app)
    assert len(g) == 1 and g[0]["scope_kind"] == "recipient" and g[0]["scope_value"] == "bob@example.com"
    by = json.loads(app.db.one("SELECT decided_by FROM approvals WHERE approval_id='apr_d'")["decided_by"])
    assert by["rule"] == {"scope_kind": "recipient", "scope_type": None, "scope_id": None, "lifetime": "durable"}  # 记的就是实际入库的那条


async def test_option_without_a_label_is_not_a_displayed_option(app):
    add_card(app, "apr_e")  # 没有 option_labels：「以后都允许」这一档没显示给他看过
    with pytest.raises(ad.DecideError) as e:
        ad.apply(app, "apr_e", {"decision": "allow_always", "option_id": "allow_always:recipient"})
    assert e.value.code == "bad_request" and grants(app) == []
    assert ad.apply(app, "apr_e", {"decision": "allow_once"})["status"] == "approved"  # 「这一次」不需要按钮文字


# ---------- 反例 6：跨 Core 只能收窄 ----------
def test_delegated_scope_missing_is_not_allow_all():
    assert delegated_allow({}) == (frozenset(), "delegated_scope_missing")
    assert delegated_allow({"allow": []})[1] == "delegated_scope_missing"  # 空数组也不是「不限」
    assert delegated_allow({"allow": "all"})[0] is ALLOW_ALL
    assert delegated_allow({"allow": ["web_search", "memory.search"]})[0] == frozenset({"web_search", "memory.search"})


async def test_restricted_context_cannot_reach_wider_tools_through_another_core(pair):
    """受限的子 agent 调一个本地会拒的工具：不能在另一台 Core 上借 ALLOW_ALL 跑起来。"""
    from test_desktop_hybrid import install

    local, cloud = pair
    hits = []

    async def handler(app, ctx, args):
        hits.append(ctx.allow is ALLOW_ALL)
        return {"answer": "ran"}

    install(local, cloud, handler)
    narrow = ToolContext("main", origin="chat", turn_id="t1", allow=frozenset({"web_search"}))
    result = await asyncio.wait_for(local.tool_executor.exec_tool("call_0", "test.cloud", {"value": "x"}, narrow, ""), 10)
    assert result["status"] == "error" and "不在你这类子 agent" in result["content"]  # 本地就拒了：不转发
    assert hits == []  # 云端一次都没跑，也没有拿 ALLOW_ALL 顶上

    ok = ToolContext("main", origin="chat", turn_id="t1", allow=frozenset({"test.cloud"}))  # 声明范围内照常执行
    result = await asyncio.wait_for(local.tool_executor.exec_tool("call_1", "test.cloud", {"value": "x"}, ok, ""), 10)
    assert result["status"] == "ok" and hits == [False]  # 远端重建的上下文是收窄后的集合，不是 ALLOW_ALL


async def test_remote_call_without_a_declared_scope_is_denied(pair):
    from pam.hybrid.identity import digest
    from test_desktop_hybrid import install

    local, cloud = pair
    install(local, cloud, lambda app, ctx, args: {"answer": "ran"})
    with cloud.db.write() as c:
        c.execute("INSERT OR REPLACE INTO session_owner(session_id,owner,epoch,lease_until,uploaded_upto) VALUES('main','mac',1,?,0)", (time.time() + 600,))
    p = {"rc_id": "rc_" + "a" * 32, "tool_call_id": "c1", "name": "test.cloud", "args": {}, "args_sha256": digest({}),
         "ctx": {"session_id": "main", "owner_epoch": 1, "audience": "chat", "depth": 0}}
    with pytest.raises(RemoteError) as e:
        await cloud.hybrid.tools.call("mac", p)  # 旧客户端不带 allow：不是「不限」，是不许
    assert e.value.code == "denied" and "allow" in str(e.value)


# ---------- 正常路径：点卡放权、口头批准这一次、说明范围内的远端执行 ----------
async def test_clicking_the_wider_option_still_grants(app):
    add_card(app, "apr_f")
    labels(app, "apr_f")
    add_message(app, "m_wide", "以后都允许", via="click", ref={"approval_id": "apr_f", "option_id": "allow_always:recipient", "decision": "allow_always"})
    out = await decide(app, ctx_of("m_wide"), approval_id="apr_f", decision="allow_always")
    assert out["status"] == "approved" and out["decision"] == "allow_always"
    g = grants(app)
    assert len(g) == 1 and g[0]["effect"] == "allow" and g[0]["scope_kind"] == "recipient"
    assert g[0]["scope_value"] == "bob@example.com" and g[0]["lifetime"] == "durable"
    assert g[0]["source_approval"] == "apr_f"


async def test_deny_always_by_click_still_works(app):
    add_card(app, "apr_g")
    labels(app, "apr_g")
    add_message(app, "m_no", "以后都不允许", via="click", ref={"approval_id": "apr_g", "option_id": "deny_always:recipient", "decision": "deny_always"})
    out = await decide(app, ctx_of("m_no"), approval_id="apr_g", decision="deny_always")
    assert out["status"] == "denied"
    g = grants(app)
    assert len(g) == 1 and g[0]["effect"] == "deny" and g[0]["scope_kind"] == "recipient"


async def test_plain_approval_of_this_once_is_unchanged(app):
    """不误伤：点「允许这一次」照常批准、执行原请求、不留任何规则。"""
    add_card(app, "apr_h")
    labels(app, "apr_h")
    add_message(app, "m_once", "允许这一次", via="click", ref={"approval_id": "apr_h", "option_id": "allow_once", "decision": "allow_once"})
    out = await decide(app, ctx_of("m_once"), approval_id="apr_h", decision="allow_once")
    assert out["status"] == "approved" and out["decision"] == "allow_once" and grants(app) == []
    assert out["resumes"]["kind"] == "turn"


async def test_no_user_message_means_no_decision(app):
    """来源仍是唯一入口：这一轮没有他本人的消息，模型调工具也批不了。"""
    add_card(app, "apr_i")
    labels(app, "apr_i")
    out = await decide(app, ctx_of("m_none"), approval_id="apr_i", decision="allow_once")
    assert "error" in out and status(app, "apr_i") == "pending"
