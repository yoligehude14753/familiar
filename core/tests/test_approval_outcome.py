# 批准之后的结果写回卡上（T-184）：已发出 / 已付 / 没付成（原因）/ 结果不明；喊停、归档、任务结束收掉的卡写「已作废」不写「已过期」。
# 假模型，不连真服务。
from __future__ import annotations

import asyncio

from _switches import mail_send_on  # noqa: F401  message.use 发邮件归「发邮件」模块（默认关）
import json
from types import SimpleNamespace

from test_sentinel import _ctx, _msg_tool, send, wait_pending

from pam.phone import phone_pay
from pam.browser.manager import BrowserManager
from pam.store.db import dumps, now


def view(app, aid):
    return app.sentinel.view(app.db.one("SELECT * FROM approvals WHERE approval_id=?", (aid,)))


def approved(app, aid="apr_x", kind="send", channel="email", tool="message.use", turn="t1"):
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id, tool, payload, status, decision, created_at, decided_at, card, turn_id, session_id)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?)", (aid, tool, "{}", "approved", "allow_once", now(), now(), dumps({"kind": kind, "channel": channel}), turn, "main"))
    return aid


async def test_send_result_written_back_after_approval(app, fake_llm):
    fake_llm.push(send(), "好了。")
    t = asyncio.create_task(app.agent.run_turn("给 bob 发个消息", session_id="main"))
    [r] = await wait_pending(app)
    assert "outcome" not in view(app, r["approval_id"])  # 待批的卡没有
    app.sentinel.decide(r["approval_id"], "allow_once")
    await asyncio.wait_for(t, 5)
    ob = app.db.one("SELECT status, error FROM outbox")
    o = view(app, r["approval_id"])["outcome"]
    if ob["status"] == "sent":
        assert o == {"state": "sent", "note": "", "label": "已发出"}
    else:  # 测试环境没配邮箱：发不出去，卡上写原因
        assert o["state"] == "unsent" and o["label"].startswith("没发出：") and o["note"]
    ev = [e for e in app.bus.since(0, 10000) if e["event"] == "approval.decided" and e["payload"].get("outcome")]
    assert ev  # 结果写上后整张卡再推一次


def test_after_run_states(app):
    app.sentinel.after_run(approved(app, "apr_s"), "ok", {"status": "sent"})
    assert view(app, "apr_s")["outcome"]["label"] == "已发出"
    app.sentinel.after_run(approved(app, "apr_d"), "ok", {"status": "draft"})
    assert "outcome" not in view(app, "apr_d")
    app.sentinel.after_run(approved(app, "apr_u"), "error", {"outcome": "unknown", "error": "节点没回话"})
    assert view(app, "apr_u")["outcome"]["state"] == "unknown"
    app.sentinel.after_run(approved(app, "apr_p", kind="payment", channel="", tool="pay.charge"), "ok", {"ok": True})
    assert view(app, "apr_p")["outcome"]["label"] == "已付"
    app.sentinel.after_run(approved(app, "apr_pf", kind="payment", channel="", tool="pay.charge"), "error", {"error": "余额不足"})
    assert view(app, "apr_pf")["outcome"]["label"] == "没付成：余额不足"
    app.sentinel.after_run(approved(app, "apr_w", channel="web", tool="browser.submit"), "ok", {"ok": True})
    assert "outcome" not in view(app, "apr_w")  # 网页提交成功不多说
    app.sentinel.after_run(approved(app, "apr_wf", channel="web", tool="browser.submit"), "error", {"error": "页面打不开"})
    assert view(app, "apr_wf")["outcome"]["label"] == "没做成：页面打不开"
    # 拒了的、自动放行的审计行不写
    with app.db.write() as c:
        c.execute("UPDATE approvals SET status='denied' WHERE approval_id='apr_d'")
    app.sentinel.set_outcome("apr_d", "sent")
    assert "outcome" not in view(app, "apr_d")


async def test_stopped_turn_voids_card_not_expired(app, fake_llm):
    fake_llm.push(send(), "停了。")
    t = asyncio.create_task(app.agent.run_turn("给 bob 发个消息", session_id="main"))
    [r] = await wait_pending(app)
    app.agent.cancel("main")
    await asyncio.gather(t, return_exceptions=True)
    v = view(app, r["approval_id"])
    assert v["status"] == "timed_out"
    assert v["outcome"] == {"state": "voided", "via": "stopped", "label": "已作废：停下了，没有执行"}
    assert app.db.one("SELECT COUNT(*) AS n FROM outbox")["n"] == 0


async def test_natural_timeout_stays_expired(app, fake_llm):
    app.sentinel.timeout_s = 0.2
    fake_llm.push(send(), "超时了。")
    await app.agent.run_turn("发", session_id="main")
    [a] = app.sentinel.list(None)
    assert a["status"] == "timed_out" and "outcome" not in view(app, a["approval_id"])


async def test_archiving_chat_voids_waiting_card(app):
    from pam.chat.sessions import set_archived

    sid = app.session_store.new_session("side", title="帮我发消息")
    g = asyncio.create_task(app.sentinel.gate(_msg_tool(app), {"recipient": "bob@example.com", "subject": "hi", "body": "你好"},
                                              SimpleNamespace(**{**_ctx(app).__dict__, "session_id": sid})))
    [r] = await wait_pending(app)
    set_archived(app, sid, True)
    res = await asyncio.wait_for(g, 5)
    assert not res.allowed
    assert view(app, r["approval_id"])["outcome"]["label"] == "已作废：对话归档了，没有执行"


def test_phone_payment_outcome(app, monkeypatch):
    run = SimpleNamespace(answer="")
    monkeypatch.setattr(phone_pay, "_seen_text", lambda run, p=None: "")
    allowed = {"button": "确认支付", "decision": "card_allowed", "approval_id": "apr_pp", "amount_minor": 990}

    def st(*more, verdict=None):
        return SimpleNamespace(decisions=[allowed, *more], verdict=verdict)
    approved(app, "apr_pp", kind="payment", channel="", tool="phone.pay")
    phone_pay._card_outcome(app, run, st(), {"outcome": "done", "page": {"kind": "order", "paid": True}})
    assert view(app, "apr_pp")["outcome"]["label"] == "已付"
    # 点了付款、任务做完，但结束页没读到已付：不当付成，记结果不明（付完要先核实订单）
    approved(app, "apr_p0", kind="payment", channel="", tool="phone.pay")
    phone_pay._card_outcome(app, run, st({**allowed, "approval_id": "apr_p0"}), {"outcome": "done", "page": {"kind": "order"}})
    assert view(app, "apr_p0")["outcome"]["state"] == "unknown"
    # 点了付款、停在收银台没看到付成：结果不明
    approved(app, "apr_p2", kind="payment", channel="", tool="phone.pay")
    phone_pay._card_outcome(app, run, st({**allowed, "approval_id": "apr_p2"}), {"outcome": "done", "page": {"kind": "pay"}})
    assert view(app, "apr_p2")["outcome"]["state"] == "unknown"
    # 改了单、还没点就被停下：没付成
    approved(app, "apr_p3", kind="payment", channel="", tool="phone.pay")
    edited = {**allowed, "decision": "card_allowed_edited", "approval_id": "apr_p3"}
    phone_pay._card_outcome(app, run, SimpleNamespace(decisions=[edited], verdict=None), {"outcome": "stopped", "message": "用户按了停止"})
    assert view(app, "apr_p3")["outcome"]["label"] == "没付成：用户按了停止"


def test_browser_checkout_outcome(app):
    mgr = BrowserManager.__new__(BrowserManager)
    mgr.app, mgr.db, mgr.cfg, mgr.ws, mgr.bus = app, app.db, app.cfg, app.ws, app.bus

    def entry(tid, co_status):
        return SimpleNamespace(task=SimpleNamespace(task_id=tid), checkouts={"co_1": {"status": co_status}})
    for tid, co, report, status, want in (("brw_a", "submitted", {"outcome": "placed"}, "succeeded", "paid"),
                                          ("brw_b", "submitted", {"outcome": "unknown"}, "succeeded", "unknown"),
                                          ("brw_c", "submitted", {}, "cancelled", "unknown"),
                                          ("brw_e", "submission_unknown", {"outcome": "placed"}, "succeeded", "unknown"),
                                          ("brw_f", "submission_unknown", {}, "cancelled", "unknown"),
                                          ("brw_d", "ready", {"summary": "页面报错，没提交"}, "succeeded", "unpaid")):
        approved(app, f"apr_{tid}", kind="payment", channel="", tool="checkout.submit", turn=tid)
        mgr._pay_outcome(entry(tid, co), report, status)
        assert view(app, f"apr_{tid}")["outcome"]["state"] == want, tid
    assert json.loads(app.db.one("SELECT outcome FROM approvals WHERE approval_id='apr_brw_d'")["outcome"])["note"] == "页面报错，没提交"


def test_edited_then_approved_payment_has_unknown_outcome_without_receipt(app):
    # 改单后的批准只在实际点过付款时算已点；结束页没核实付款结果则记 unknown。
    run = SimpleNamespace(answer="")
    allowed = {"button": "确认支付", "decision": "card_allowed_edited", "approval_id": "apr_e1", "amount_minor": 990}
    # 改单批准后点过付款（card_approved）：算已点；结束页没读到已付 → 结果不明
    approved(app, "apr_e1", kind="payment", channel="", tool="phone.pay")
    phone_pay._card_outcome(app, run, SimpleNamespace(decisions=[allowed, {"button": "确认支付", "decision": "card_approved"}], verdict=None),
                            {"outcome": "done", "page": {"kind": "order"}})
    assert view(app, "apr_e1")["outcome"]["state"] == "unknown"
