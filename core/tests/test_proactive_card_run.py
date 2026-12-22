# 主动卡确认之后（T-055 / T-056 / T-057）：点确认直接做、对外动作照常过审批（点卡不免卡，M60 删了「内容和卡上一致就免卡」）；
# 主聊天正忙排在后面；卡上跟着写 排队中 / 在做 / 办成了 / 没办成（被停、出错、没批准、超时、手机 / 浏览器的结果）；没办成可以再点。
# 一类连着没理只静 7 天、到期自动恢复、聊天里接着回算理了、设置里列出来可以手动恢复。正在判的那条会话又来一句：另起一条，不被吞。
# 假模型、改 now() 推时间，不连真服务。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin
from card_click import click, retry_click  # noqa: F401

import asyncio

from _switches import mail_send_on, send_tool  # noqa: F401  message.use 发邮件归「发邮件」模块（默认关）
import sqlite3

import pytest
from conftest import tool_call
from test_proactive_exits import daytime, post  # noqa: F401  daytime：白天，卡直接进主聊天
from test_sentinel import wait_pending

from pam.initiative import proactive_settings as ps
from pam.store.db import now

CARD = dict(exit="one_step", topic="回复开会", kind="event:message", seen="LL：明天下午三点开会，收到回一下",
            did="要我回 LL 说收到吗？", do="给 bob@example.com 发消息：收到，明天三点见", button=("好，回她", "confirm"), dismiss="不用",
            payload={"actor": "LL", "conversation": "LL", "body": "明天下午三点开会，收到回一下"})


def card(app, **kw):
    return post(app, **{**CARD, **kw})


def progress(app, iid):
    return app.proactive_exits.get(iid)["progress"]


async def run_of(app, iid):
    """等做这张卡的回合收尾（卡上记了回合结果）。"""
    for _ in range(200):
        r = app.db.one("SELECT run_refs FROM proactive_exits WHERE item_id=?", (iid,))
        if '"_turn"' in (r["run_refs"] or ""):
            return
        await asyncio.sleep(0.05)
    raise AssertionError("回合没收尾")


def send(body):
    return tool_call("message.use", action="send", to="bob@example.com", subject="hi", body=body)


async def allow_the_card(app):
    rows = await wait_pending(app)
    app.sentinel.decide(rows[0]["approval_id"], "allow_once")


async def click_the_card(app, fake_llm, *after, decision="allow_once"):
    """对外动作出了审批卡：点卡走接口 → 点击消息 → 主模型调 approval.decide；after 是批准后模型接着的几步（重新调原工具、收尾话）。"""
    from approval_helpers import click

    [row] = await wait_pending(app)
    return await click(app, fake_llm, {"approval_id": row["approval_id"], "decision": decision}, after=list(after))


# ---------- T-055 确认之后 ----------
async def test_confirm_still_asks_even_when_content_matches_the_card(app, fake_llm):
    it = card(app)
    fake_llm.push(send("收到，明天三点见"), "发好了。")
    r = await click(app.proactive_exits, it["item_id"], "confirm")
    assert r["item"]["status"] == "acted"
    await allow_the_card(app)  # 内容和卡上一致也出审批卡
    await run_of(app, it["item_id"])
    assert not app.sentinel.list("pending")
    [a] = app.sentinel.list(None)
    assert a["decision"] != "auto_allow"
    p = progress(app, it["item_id"])
    assert p["state"] == "done" and p["label"] == "办成了"


async def test_confirm_bubble_contains_task_reference(app, fake_llm):
    """用户与模型读取同一份正文，不再补隐藏消息。"""
    it = card(app, do="给 bob@example.com 发消息：收到，明天三点见，收货地址是示例小区一期")
    fake_llm.push(send("收到，明天三点见"), "发好了。")
    await click(app.proactive_exits, it["item_id"], "confirm")
    await allow_the_card(app)
    await run_of(app, it["item_id"])
    import json

    rows = [(r["content"], json.loads(r["meta"] or "{}")) for r in app.db.all("SELECT content, meta FROM messages WHERE session_id='main' AND role='user' ORDER BY created_at, rowid")]
    shown = [c for c, m in rows if not m.get("hidden")]
    assert shown[-1].startswith("好，回她\n\n<<<外部内容") and "示例小区" in shown[-1]
    hid = [c for c, m in rows if m.get("runtime") == "card_do"]
    assert not hid
    sent = "\n".join(str(m.get("content")) for c in fake_llm.calls for m in c["messages"])  # 模型看得到要做的事
    assert "收货地址是示例小区一期" in sent
    assert progress(app, it["item_id"])["state"] == "done"


async def test_content_not_on_card_still_asks_and_deny_goes_back_to_card(app, fake_llm):
    it = card(app)
    fake_llm.push(send("顺便问下周末要不要一起吃饭"), "没发。")
    params = {"card_revision": it["card_revision"], "request_id": "first-click"}
    first = await app.proactive_exits.act(it["item_id"], "confirm", **params)
    rows = await wait_pending(app)  # 卡上没写的内容：照常出审批卡
    assert progress(app, it["item_id"])["state"] == "running"
    app.sentinel.decide(rows[0]["approval_id"], "deny")
    await run_of(app, it["item_id"])
    p = progress(app, it["item_id"])
    assert p["state"] == "failed" and "没批准" in p["label"]
    # 没办成：同一次点击的重传只取回原回执，不再做；再做一次要显式 retry_of
    fake_llm.push(send("收到，明天三点见"), "发好了。")
    current = app.proactive_exits.get(it["item_id"])
    assert current["active_attempt_id"] == first["attempt_id"]
    replay = await app.proactive_exits.act(it["item_id"], "confirm", **params)
    assert replay["item"]["progress"] == p and replay["attempt_id"] == first["attempt_id"]
    params.update(request_id="retry-click", retry_of=current["active_attempt_id"])
    retry = await app.proactive_exits.act(it["item_id"], "confirm", **params)
    assert retry["accepted"] and retry["attempt_id"] != first["attempt_id"]
    app.proactive_exits.turn_ended(it["item_id"], "error", None, attempt_id=first["attempt_id"])
    assert progress(app, it["item_id"])["state"] != "failed"
    await allow_the_card(app)
    await run_of(app, it["item_id"])
    assert progress(app, it["item_id"])["state"] == "done"


async def test_clicking_a_card_never_skips_the_approval_card(app):
    """M60 删了 sentinel.card_confirmed：点卡那一轮带着这张卡（ctx.turn["proactive"]），内容和收件人都和卡上一致的对外动作也照常出审批卡（点卡不免卡，M65）。"""
    from pam.tasking import sentinel
    from pam.base.tool_api import ToolContext

    assert not hasattr(sentinel, "card_confirmed")
    ctx = ToolContext(session_id="main", origin="chat", turn_id="t_card", turn={"proactive": {"item_id": "pi_x", "text": "给 alice@example.com 发消息：收到，明天三点见"}}, allow=ALLOW_ALL)
    tool = send_tool(app)
    g = asyncio.create_task(app.sentinel.gate(tool, {"recipient": "alice@example.com", "subject": "", "body": "收到，明天三点见"}, ctx))
    rows = await wait_pending(app)
    assert len(rows) == 1 and not g.done()  # 卡出来了，在等他批
    app.sentinel.decide(rows[0]["approval_id"], "deny")
    assert (await asyncio.wait_for(g, 5)).allowed is False


async def test_busy_main_chat_queues_instead_of_error(app, monkeypatch):
    it = card(app)
    monkeypatch.setattr(app.agent, "busy", lambda sid: True)
    r = await click(app.proactive_exits, it["item_id"], "confirm")
    assert r["session_id"] == app.session_store.main_session_id()
    p = progress(app, it["item_id"])
    assert p["state"] == "queued" and p["label"] == "排队中"
    q = app.db.one("SELECT * FROM hybrid_inputs WHERE session_id=? ORDER BY rowid DESC LIMIT 1", (app.session_store.main_session_id(),))
    assert q and it["item_id"] in q["meta"] and q["text"].startswith("好，回她") and "收到，明天三点见" in q["text"]


async def test_rejected_click_can_be_sent_again_without_losing_or_duplicating_work(app, monkeypatch):
    ex = app.proactive_exits
    iid = card(app)["item_id"]
    monkeypatch.setattr(app.agent, "busy", lambda sid: True)
    with app.db.write() as c:
        c.execute("CREATE TRIGGER reject_click BEFORE INSERT ON hybrid_inputs BEGIN SELECT RAISE(ABORT, 'queue rejected'); END")
    with pytest.raises(sqlite3.IntegrityError, match="queue rejected"):
        await click(ex, iid, "confirm")
    assert ex.get(iid)["status"] == "new"
    assert not app.db.one("SELECT 1 FROM messages WHERE json_extract(meta, '$.proactive_item')=?", (iid,))

    with app.db.write() as c:
        c.execute("DROP TRIGGER reject_click")
    first = await click(ex, iid, "confirm")
    repeat = await click(ex, iid, "confirm")  # 另一次点击：绑定已有尝试，不再入队
    assert first["session_id"] == app.session_store.main_session_id()
    assert repeat["accepted"] is False and repeat["reason"] == "already_attempted" and repeat["attempt_id"] == first["attempt_id"]
    assert first["item"]["progress"]["state"] == "queued"
    assert len(app.db.all("SELECT message_id FROM hybrid_inputs WHERE json_extract(meta, '$.proactive_item')=?", (iid,))) == 1


@pytest.mark.parametrize("status, text, state, note", [
    ("cancelled", "", "failed", "被停下了"),
    ("error", "", "failed", "中途出错了"),
    ("done", "要我现在就发吗？", "done", None),  # 问号不再算「等你回话」：模型没调 card_wait 就按办成了写
    ("done", "发好了。", "done", None),
])
async def test_turn_end_written_back(app, status, text, state, note):
    ex, it = app.proactive_exits, card(app)
    ex.turn_started(it["item_id"], (await click(ex, it["item_id"]))["attempt_id"])
    assert progress(app, it["item_id"])["label"] == "在做"
    ex.turn_ended(it["item_id"], status, "turn_x", text)
    p = progress(app, it["item_id"])
    assert p["state"] == state and (note is None or note in p["label"])


async def test_model_marked_waiting_is_written_back(app):
    ex, it = app.proactive_exits, card(app)
    ex.turn_started(it["item_id"], (await click(ex, it["item_id"]))["attempt_id"])
    ex.waiting(it["item_id"])  # 模型调 proactivity.card_wait
    ex.turn_ended(it["item_id"], "done", "turn_x", "要我现在就发吗？")
    p = progress(app, it["item_id"])
    assert p["state"] == "running" and "等你回话" in p["label"]


async def test_phone_and_browser_runs_hold_the_card(app):
    ex, it = app.proactive_exits, card(app)
    iid = it["item_id"]
    ex.turn_started(iid, (await click(ex, iid))["attempt_id"])
    ex.attach_run(iid, "prun_1", "phone")
    ex.attach_run(iid, "bt_1", "browser")
    ex.turn_ended(iid, "done", "turn_x", "手机和浏览器都在办了。")
    assert progress(app, iid)["state"] == "running"  # 派出去的还在做
    ex.run_ended(iid, "prun_1", "done", None)
    assert progress(app, iid)["state"] == "running"
    ex.run_ended(iid, "bt_1", "waiting", "等你登录")
    assert progress(app, iid)["state"] == "running" and "等你登录" in progress(app, iid)["label"]
    ex.run_ended(iid, "bt_1", "failed", "被停下了")
    p = progress(app, iid)
    assert p["state"] == "failed" and "被停下了" in p["label"]
    ex.run_ended(iid, "prun_1", "done", None)  # 收尾之后来的不再改
    assert progress(app, iid)["state"] == "failed"


async def test_phone_outcome_mapping(app):
    from pam.phone import phone_use
    from pam.base.tool_api import ToolContext

    ex = app.proactive_exits
    cases = [({"outcome": "done"}, {}, "done", None), ({"outcome": "failed"}, {"decision": "deny"}, "failed", "你没批准"),
             ({"outcome": "failed"}, {"decision": "timed_out"}, "failed", "超时"), ({"outcome": "stopped"}, {}, "failed", "被停下了"),
             ({"outcome": "unconfirmed"}, {}, "failed", "结果不明")]
    for i, (res, last, state, note) in enumerate(cases):
        it = card(app, topic=f"手机{i}")
        ex.turn_started(it["item_id"], (await click(ex, it["item_id"]))["attempt_id"])
        ex.attach_run(it["item_id"], f"prun_{i}", "phone")
        ex.turn_ended(it["item_id"], "done", None, "在手机上办了。")
        run = type("R", (), {"ctx": ToolContext(session_id="main", turn={"proactive": {"item_id": it["item_id"]}}, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "result": res, "last_card": last, "run_id": f"prun_{i}"})()
        ex.run_ended_card(it["item_id"], run.run_id, phone_use.card_outcome(run))
        p = progress(app, it["item_id"])
        assert p["state"] == state and (note is None or note in p["label"]), (res, last, p)


async def test_yes_right_after_card_in_chat_runs_that_card(app, fake_llm):
    # 回「好」算不算同意由主模型判断、调 proactivity.card_accept；之后同一轮里的对外动作照常出审批卡
    it = card(app)
    fake_llm.push(tool_call("proactivity", action="card_accept", item_id=it["item_id"]), send("收到，明天三点见"), "发好了。")
    t = asyncio.create_task(app.agent.run_turn("好", session_id=app.session_store.main_session_id()))
    await allow_the_card(app)
    await asyncio.wait_for(t, 10)
    r = app.proactive_exits.get(it["item_id"])
    assert r["status"] == "acted" and r["progress"]["state"] == "done"
    assert app.sentinel.list(None)[0]["decision"] != "auto_allow"


# ---------- T-056「一类连着没理先静 7 天」删了（P-04，11-13）：连着没理不影响这一类 ----------
def test_unanswered_cards_do_not_quiet_the_kind_and_old_restore_is_accepted(app):
    for i in range(7):
        card(app, topic=f"没理{i}")
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET delivered_at=?", (now() - 30 * 3600,))
    assert ps.settings(app)["quiet_kinds"] == []  # 留给旧端读，恒空
    assert ps.update(app, {"restore_kinds": ["event:message"]})["quiet_kinds"] == []  # 旧端还会发：照收、不做事
    with pytest.raises(ValueError):
        ps.update(app, {"restore_kinds": "media"})


# ---------- T-057 判着的那条会话又来一句 ----------
async def test_new_line_while_judging_is_not_swallowed(app, monkeypatch):
    from test_proactive_event_chain import notif, publish
    from test_proactive_pipeline import at, policy

    app.modules.set("phone", True)
    policy(app, "[triggers]\nevent_debounce_seconds = 3600\ndebounce_seconds = 3600\n[quiet_hours]\nlearn = false\n")
    at(app, monkeypatch, 15)
    await publish(app, notif(text="明天帮我订个会议室"))
    [t] = app.db.all("SELECT * FROM proactive_triggers WHERE kind='event'")
    app.proactive.judging.add(t["trigger_id"])
    await publish(app, notif(text="算了不用了", key="0|com.tencent.mm|LL2"))
    rows = app.db.all("SELECT * FROM proactive_triggers WHERE kind='event' ORDER BY created_at, rowid")
    assert len(rows) == 2
    assert rows[0]["detail"] == t["detail"]  # 正在判的那条不动
    assert rows[1]["detail"].splitlines() == ["- LL：算了不用了", "- LL：明天帮我订个会议室"]  # 新的一句在前，前面的当上下文
    app.proactive.judging.discard(t["trigger_id"])
    await publish(app, notif(text="谢谢", key="0|com.tencent.mm|LL3"))
    assert len(app.db.all("SELECT 1 FROM proactive_triggers WHERE kind='event'")) == 2  # 之后的照常并进最新那条
