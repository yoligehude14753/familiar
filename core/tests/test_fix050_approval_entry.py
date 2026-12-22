# 0.5.0 修复块 05（审批、卡片与主动产出）的回归：
#   R1 文本入口不靠「最新一条」猜对象：手机补话、旁聊挂卡在两个以上候选时不替他挑（口头批卡见 test_approval_decide_binding）；
#   R3 审批决定的检查都在唯一出口 ad.apply 里：dismiss 撞已决定的卡回 not_pending、跨 Core 持有时转发，内部登录发的聊天不能让模型代批付款；
#   R4 主动消息额度先占位再投递：占着的位子算数，几个出口同时来也不超发。
# 跑：uv run pytest tests/test_fix050_approval_entry.py
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from pam.base.rpc_base import RpcError
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.entry.rpc import Rpc
from pam.initiative import proactive_settings, restraint
from pam.phone import phone_use
from pam.tasking import approval_decide as ad
from pam.tasking.sentinel import NotPending
from pam.turn import reply_tools
from test_approval_click_tainted import PAY, PAY_CARD, add_card, status
from test_task_steer import Job, on, user_ctx  # noqa: F401  on 是 fixture


# ---------- R1 ----------
def live_run(sid: str, token: str, run_id: str, goal: str) -> phone_use.Run:
    run = phone_use.Run(token=token, run_id=run_id, node_id="phone-1", goal=goal,
                        ctx=ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
                        message_id=f"msg_{run_id}", card=(f"msg_{run_id}", "call_1"), app="淘宝", params={})
    run.job = Job()
    phone_use.RUNS[token] = run
    return run


async def test_phone_reply_two_live_runs_asks(on):
    sid = on.session_store.new_session("side", title="两件手机任务")
    first = live_run(sid, "t_a", "prun_a", "查抽纸订单")
    second = live_run(sid, "t_b", "prun_b", "查快递到哪了")
    ctx, _mid = user_ctx(on, sid, "改成两包")
    out = await phone_use._use(on, ctx, {"action": "reply", "text": "改成两包"})
    assert out["code"] == "ambiguous" and {c["run_id"] for c in out["candidates"]} == {"prun_a", "prun_b"}
    assert first.inbox.steers == [] and second.inbox.steers == []  # 谁都没收到这句话


async def test_phone_reply_single_live_run_still_goes_through(on):
    sid = on.session_store.new_session("side", title="一件手机任务")
    run = live_run(sid, "t_a", "prun_a", "查抽纸订单")
    ctx, _mid = user_ctx(on, sid, "改成两包")
    out = await phone_use._use(on, ctx, {"action": "reply", "text": "改成两包"})
    assert out.get("code") != "ambiguous" and out["receipt"] == "accepted" and run.inbox.steers


def side_cards(app, *items: tuple[str, str]) -> None:
    with app.db.write() as c:
        for iid, do in items:
            c.execute("INSERT INTO proactive_exits(item_id, exit, do, topic, status, created_at) VALUES(?,?,?,?,?,?)",
                      (iid, "one_step", do, do[:10], "new", time.time()))


SAME = "帮我在美团下单两桶农夫山泉送到家里"


def test_side_match_tie_goes_to_model(app):
    """两张卡都过 SIDE_SURE：不按分数猜，不自动挂（交给模型挑；这里没有事件循环，模型那一步不起）。"""
    side_cards(app, ("pe_a", SAME), ("pe_b", SAME + "吧"))
    sid = app.session_store.new_session("side", title="买水")
    assert app.proactive_exits.match_side(sid, SAME) is None
    assert not app.db.one("SELECT COUNT(*) AS n FROM proactive_exits WHERE side_session_id IS NOT NULL")["n"]


def test_side_match_single_sure_links(app):
    side_cards(app, ("pe_a", SAME), ("pe_b", "看看明天杭州的天气"))
    sid = app.session_store.new_session("side", title="买水")
    assert app.proactive_exits.match_side(sid, SAME) == "pe_a"


# ---------- R3 ----------
def parked_card(app, aid: str) -> None:
    add_card(app, aid)
    with app.db.write() as c:
        c.execute("UPDATE approvals SET later=? WHERE approval_id=?", (json.dumps({"sid": "main", "tk": "k", "parked_at": time.time()}), aid))


def test_dismiss_after_allow_returns_not_pending(app, monkeypatch):
    """检查通过之后、落库之前卡被别处批了：dismiss 不再悄悄回 ok（ApprovalDecide.lean:dismiss_after_allow_silent）。"""
    parked_card(app, "apr_d")
    real_check = ad.check

    def check_then_lose_race(app_, row, p, by=None):
        out = real_check(app_, row, p, by)
        app_.sentinel.decide("apr_d", "allow_once", by={"via": "card"})
        return out

    monkeypatch.setattr(ad, "check", check_then_lose_race)
    with pytest.raises(NotPending):
        ad.apply(app, "apr_d", {"decision": "dismiss"})
    assert status(app, "apr_d") == "approved"


async def test_dismiss_forwards_to_holder(app, monkeypatch):
    parked_card(app, "apr_f")
    sent = []

    async def forward(sid, p, conn):
        sent.append(p)
        return True

    monkeypatch.setattr(app.hybrid, "forward_click", forward)
    out = await Rpc(app, lambda c: None).call("approval.decide", {"approval_id": "apr_f", "decision": "dismiss"}, None)
    assert out["delivery"] == "forwarded" and sent == [{"approval_id": "apr_f", "decision": "dismiss"}]
    assert status(app, "apr_f") == "pending"  # 本地不动，等持有者决定


async def test_dismiss_not_parked_still_bad_request(app):
    add_card(app, "apr_plain")
    with pytest.raises(RpcError) as e:
        await Rpc(app, lambda c: None).call("approval.decide", {"approval_id": "apr_plain", "decision": "dismiss"}, None)
    assert e.value.code == "bad_request"


def typed_message(app, mid: str, identity: str) -> None:
    meta = {"input": {"origin": "user", "via": "typed"}, "identity": identity}
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,meta,created_at) VALUES(?,?,?,?,?,?)",
                  (mid, "main", "user", "批了", json.dumps(meta), time.time() - 5))


def ctx_of(mid: str) -> ToolContext:
    return ToolContext(session_id="main", origin="chat", turn_id="turn_i", turn={"input_id": mid, "input_source": {"origin": "user"}}, allow=ALLOW_ALL)


async def test_internal_identity_chat_cannot_approve_payment(app):
    """debug ACCESS-01：内部登录发的聊天里说「批了」，模型代调 approval.decide 也过不了身份限制（和点卡同一条规则）。"""
    add_card(app, "apr_pay", tool="checkout.submit", payload=PAY, card=PAY_CARD)
    typed_message(app, "m_internal", "internal")
    out = await reply_tools.approval_decide(app, ctx_of("m_internal"), {"approval_id": "apr_pay", "decision": "allow_once"})
    assert "本机运维登录" in out["error"] and status(app, "apr_pay") == "pending"


async def test_device_identity_chat_still_decides(app):
    add_card(app, "apr_send")
    typed_message(app, "m_device", "device")
    out = await reply_tools.approval_decide(app, ctx_of("m_device"), {"approval_id": "apr_send", "decision": "deny"})
    assert out["status"] == "denied"
    by = json.loads(app.db.one("SELECT decided_by FROM approvals WHERE approval_id='apr_send'")["decided_by"])
    assert by["identity"] == "device" and by["message_id"] == "m_device"


# ---------- R4 ----------
@pytest.fixture(autouse=True)
def outside_quiet_hours(monkeypatch):
    """额度用例不受跑测试时的钟点影响：安静时段里 reserve 直接先存着，占不到位。"""
    monkeypatch.setattr(restraint, "_quiet", lambda app: None)


def test_reserved_slot_counts_until_settled_or_released(app):
    proactive_settings.update(app, {"budget": "few"})
    cap = restraint.limit(app)
    slots = [restraint.reserve(app, f"k{i}", run_id=None, urgent=False, priority=None, category=None)[0] for i in range(cap)]
    assert all(slots) and restraint.used(app) == cap
    slot, held = restraint.reserve(app, "one_more", run_id=None, urgent=False, priority=None, category=None)
    assert slot is None and held[0] == restraint.BUDGET_HELD  # 前面的还在投递，位子已经占满
    restraint.release(app, slots[0])
    assert restraint.used(app) == cap - 1
    restraint.settle(app, slots[1], "nothing_to_do", None, priority=None)  # 没发出去的不占预算
    assert restraint.used(app) == cap - 2


def test_stale_reservation_stops_counting(app):
    proactive_settings.update(app, {"budget": "few"})
    slot, _ = restraint.reserve(app, "crashed", run_id=None, urgent=False, priority=None, category=None)
    with app.db.write() as c:
        c.execute("UPDATE proactive_log SET created_at=created_at-? WHERE id=?", (restraint.RESERVE_TTL_S + 1, slot))
    assert restraint.used(app) == 0


def test_budget_concurrent_exits_never_exceed(app):
    """G07-F2「额度 6 实测发 8 条」：几个出口同时占位，占上的条数不超过预算。"""
    proactive_settings.update(app, {"budget": "few"})
    cap = restraint.limit(app)
    with ThreadPoolExecutor(max_workers=8) as pool:
        got = list(pool.map(lambda i: restraint.reserve(app, f"exit{i}", run_id=None, urgent=False, priority=None, category=None)[0], range(cap * 3)))
    assert sum(1 for s in got if s) == cap and restraint.used(app) == cap
