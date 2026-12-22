# 主动性场景线上实测（2026-11-11 §6）的三处修正，假模型：
# S1 / G28 办成了写回记忆（task_done）：「已办成」入记忆、同一件事的「还没买」收掉，主动判断看得到已办成；
# S2 / G29 短信里的银行账户风险判要紧：进主聊天、按时效推一次，卡片引用最新最要紧的那条；钓鱼短信不按要紧；
# G30 短信按发件人分会话（一个发件人一个触发）。
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest
from conftest import bg_tasks, finish, prompt_of, step_of
from test_proactive_pipeline import _companion_defaults, _restore_design_state, at, policy  # noqa: F401

from pam.tasking import task_done
from pam.ingest.inbox import row_event
from pam.entry.rpc import Rpc


class Conn:
    node_ids = {"phone-1"}


def iso(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S+08:00", time.localtime(t))


def sms(mid: str, who: str, body: str, t: float | None = None, name: str | None = None) -> dict:
    return {"message_id": mid, "thread_id": who, "address": who, "contact_name": name, "direction": "in", "body": body,
            "timestamp_local": iso(t or time.time()), "has_attachments": False, "attachment_ids": []}


async def publish(app, source, *items):
    return await Rpc(app, background=lambda c: None).call("device.data.publish", {"device_id": "phone-1", "source": source, "items": list(items)}, Conn())


@pytest.fixture
def phone(app, monkeypatch):
    app.modules.set("phone", True)
    policy(app, "[triggers]\nevent_debounce_seconds = 3600\ndebounce_seconds = 3600\n[quiet_hours]\nlearn = false\n")
    at(app, monkeypatch, 15)
    return app


def claim(app, text: str, kind: str = "state") -> str:
    cid = f"clm_{abs(hash(text)) % 10**10}"
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,status,created_at,target) VALUES(?,?,?,?,?,?,?)",
                  (cid, kind, text, "test", "kept", time.time() - 1800, "memory"))
    return cid


# ---------- G30：短信按发件人分会话 ----------
async def test_sms_split_into_conversations_by_sender(phone):
    t = time.time()
    await publish(phone, "sms", sms("m1", "95588", "您尾号1234的卡交易未成功", t - 60), sms("m2", "10086", "您本月话费账单已出", t - 30),
                  sms("m3", "95588", "您尾号1234的卡已暂停使用", t))
    rows = phone.db.all("SELECT origin, payload FROM proactive_triggers WHERE kind='event' ORDER BY origin")
    assert [r["origin"] for r in rows] == ["event:android.sms:10086", "event:android.sms:95588"]
    assert json.loads(rows[1]["payload"])["count"] == 2
    # 0.3.9.33 以前入库的短信行没有会话：按正文补出发件人
    ev = row_event({"id": "obs_x", "source": "android.sms", "kind": "sms", "text": "短信来自 95588：卡已暂停使用", "observed_at": t, "created_at": t, "event": '{"cls": "message"}'})
    assert ev["conversation"] == "95588" and ev["body"] == "卡已暂停使用" and ev["direction"] == "in"


# ---------- G29：银行账户风险判要紧 ----------
def _bank_judge(seen: dict, **risk):
    """模型按提示词给的判断：低估成 useful / suggest；出口和要紧程度都由它定，代码不改。"""
    def r(m, role, tools):
        if step_of(m) == "proactive/judge":
            seen["prompt"] = prompt_of(m)
            return finish(**{"exit": "suggest", "weight": "useful", "timely": False, "reason": "涉及资金账户安全", "topic": "银行卡核实", "seen": "95588：卡已暂停使用",
                             "plan": "提醒你转发短信给 95588 核实", "button": "帮我核实", "standing": "open", "claim_ids": [], **risk})
        return finish(outcome="no_change", reason="")
    return r


async def _judge_bank_sms(phone, fake_llm, **risk) -> dict:
    fake_llm.responder = _bank_judge({}, **risk)
    await publish(phone, "sms", sms("b2", "95588", "您尾号1234的卡因交易异常已暂停使用，请致电95588核实", time.time()))
    return (await phone.proactive.run_now())["results"][0]


def test_judge_prompt_has_no_risk_override_fields():
    from pathlib import Path

    import pam
    text = (Path(pam.__file__).parent / "prompts/steps/proactive_judge.md").read_text()
    assert "risk_tier" not in text and "phishing" not in text


@pytest.mark.parametrize("fields, urgent", [
    ({"weight": "urgent", "timely": True}, True),
    ({"weight": "useful", "timely": False}, False),
])
async def test_account_risk_weight_comes_from_the_model(phone, fake_llm, fields, urgent):
    fake_llm.responder = _bank_judge({}, **fields)
    await publish(phone, "sms", sms("b2", "95588", "您尾号1234的卡因交易异常已暂停使用，请致电95588核实", time.time()))
    r = (await phone.proactive.run_now())["results"][0]
    assert (r["weight"] == "urgent") is urgent
    assert r["exit"] == "suggest"


async def test_bank_risk_sms_becomes_urgent_main_chat_card(phone, fake_llm):
    fake_llm.responder = _bank_judge({}, weight="urgent", timely=True)
    t = time.time()
    # 同一批上报，后发生的「已暂停使用」先到：触发里最新一句仍按发生时间排在最前
    await publish(phone, "sms", sms("b2", "95588", "您尾号1234的卡因交易异常已暂停使用，请致电95588核实", t),
                  sms("b1", "95588", "您尾号1234的卡消费交易未成功，请转发本短信至95588核实", t - 60))
    trg = phone.db.one("SELECT * FROM proactive_triggers WHERE kind='event'")
    assert trg["detail"].split("\n")[0].endswith("已暂停使用，请致电95588核实") and "暂停使用" in trg["title"]
    res = await phone.proactive.run_now()
    assert res["results"][0]["weight"] == "urgent" and res["results"][0]["exit"] == "suggest"
    [c] = phone.db.all("SELECT * FROM proactive_exits")
    assert c["timely"] == 1 and "暂停使用" in c["seen"] and c["message_id"]  # seen 是模型写的，程序不再换成短信原句
    msg = phone.db.one("SELECT * FROM messages WHERE message_id=?", (c["message_id"],))
    assert msg["session_id"] == phone.session_store.main_session_id()
    assert json.loads(msg["meta"])["priority"] == "high"  # push.classify：出口卡 priority=high 算「要紧」，站外推一次


# ---------- G28：办成了写回记忆 ----------
async def test_done_task_writes_back_and_closes_not_yet_claim(phone, fake_llm):
    old = claim(phone, "LL 要买的水到今天还没买")
    other = claim(phone, "猫粮快吃完了，要买猫粮")
    asked = {}

    def r(m, role, tools):
        if step_of(m) == "memory/done":
            asked["prompt"] = prompt_of(m)
            return finish(done=True, text="已办成：在外卖 App 给 LL 买了桶装水并付款", close_ids=[old, "clm_not_listed"])
        if step_of(m) == "proactive/judge":
            asked.setdefault("judges", []).append(prompt_of(m))
            return finish(exit="quiet", reason="水已经买过了", topic="买桶装水")
        return finish(outcome="no_change", reason="")
    fake_llm.responder = r
    out = await task_done.record(phone, what="在美团给 LL 买桶装水", where="美团", detail="支付成功", ref="phone:run_1")
    assert old in asked["prompt"] and other in asked["prompt"]
    assert out["closed"] == [old]
    st = {x["claim_id"]: x["status"] for x in phone.db.all("SELECT claim_id, status FROM memory_claims")}
    assert st[old] == "superseded" and st[other] == "kept" and st[out["claim_id"]] == "accepted"
    assert (await task_done.record(phone, what="在美团给 LL 买桶装水", ref="phone:run_1")) == {"skipped": "recorded"}
    # 主动判断：LL 再问买水，判断提示里看得到已办成，「还没买」那条不在背景里
    t = time.time()
    await publish(phone, "notifications", {"key": "0|com.tencent.mm|LL", "package": "com.tencent.mm", "app_name": "微信", "title": "LL", "text": "是不是要买水了",
                                           "conversation": "LL", "is_group": False, "messages": [{"sender": "LL", "text": "是不是要买水了", "timestamp_local": iso(t)}],
                                           "category": "msg", "ongoing": False, "posted_at": iso(t), "actions": [], "can_reply": True})
    await phone.proactive.run_now()
    [judge] = asked["judges"]  # 写回的「已办成」不另起一个「新背景」触发
    assert "是不是要买水了" in judge and "已办成：在外卖 App 给 LL 买了桶装水并付款" in judge
    assert "到今天还没买" not in judge


def test_phone_done_only_looks_at_facts():
    """值不值得拿去问「办成了没有」只看事实（F-08）：结局、停在哪一页、点没点付款；任务里写没写「只查」「付款前停」交给模型看。"""
    run = lambda goal: SimpleNamespace(goal=goal, params={}, app="美团")  # noqa: E731
    assert task_done.phone_done(run("在美团买桶装水，付款前停下等他确认"), {"outcome": "done", "page": {"kind": "pay"}}) is False
    assert task_done.phone_done(run("在美团买桶装水，付款前停下等他确认"), {"outcome": "done", "payment": {"tapped": {"button": "免密支付"}}}) is True
    assert task_done.phone_done(run("只查一下订单到哪了"), {"outcome": "done"}) is True  # 是不是只看了一眼由模型判断，不按「只查」认
    assert task_done.phone_done(run("给 LL 发微信说水买好了"), {"outcome": "done"}) is True
    assert task_done.phone_done(run("给 LL 发微信说水买好了"), {"outcome": "failed"}) is False


async def test_lookup_phone_task_is_asked_and_not_recorded_when_model_says_no(phone, fake_llm):
    claim(phone, "LL 要买的水到今天还没买")
    asked = []

    def r(m, role, tools):
        if step_of(m) == "memory/done":
            asked.append(prompt_of(m))
            return finish(done=False, text="", close_ids=[])
        return finish(outcome="no_change", reason="")
    fake_llm.responder = r
    run = SimpleNamespace(goal="看一下订单到哪了", params={}, app="购物 App", run_id="run_look", session_id=None, stopping=None,
                          result={"outcome": "done", "answer": "订单还在运输中"})
    task_done.from_phone(phone, run)
    import asyncio

    await asyncio.gather(*list(bg_tasks("task_done.")))
    assert "交给手机去做的任务，已经做完：看一下订单到哪了" in asked[0] and "订单还在运输中" in asked[0]
    assert not phone.db.one("SELECT 1 AS x FROM memory_claims WHERE origin=?", (task_done.ORIGIN,))


async def test_paid_order_notification_writes_done(phone, fake_llm):
    """订单类通知的原文交给模型看（F-08，不再按「支付成功」筛）：它说办成了才记；说的是发货这类中途进展就不记。"""
    import asyncio

    claim(phone, "猫粮快吃完了")  # 不带「还没 / 要买」的条目也给模型看
    asked = []

    def r(m, role, tools):
        if step_of(m) == "memory/done":
            asked.append(prompt_of(m))
            paid = "钱已经扣了" in asked[-1]
            return finish(done=paid, text="已办成：在清泉送水付了一桶水的钱" if paid else "", close_ids=[])
        return finish(outcome="no_change", reason="")
    fake_llm.responder = r
    for ev in ({"obs_id": "obs_ship1", "cls": "order", "app": "美团", "conversation": "清泉送水", "body": "骑手已取货，正在配送"},
               {"obs_id": "obs_pay1", "cls": "order", "app": "美团", "conversation": "清泉送水", "body": "钱已经扣了，商家开始备货"}):
        for fn in phone.inbox._subs:
            fn(ev)
        await asyncio.gather(*list(bg_tasks("task_done.")))
    assert len(asked) == 2 and "收到的一条订单通知：清泉送水：骑手已取货，正在配送" in asked[0] and "猫粮快吃完了" in asked[0]
    rows = phone.db.all("SELECT * FROM memory_claims WHERE origin=?", (task_done.ORIGIN,))
    assert len(rows) == 1 and rows[0]["kind"] == "action" and "清泉送水" in rows[0]["text"] and rows[0]["source_ref"] == "obs:obs_pay1"
