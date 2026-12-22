# 同一件事的后续和办成之后（T-212 / T-210）：同一来源的后续短信改原来那张卡、判断看得到还开着的卡并能交 update；
# 一件事办成了（手机 / 浏览器 / 他在聊天里说买好了）收齐：卡写「已经办好了」、工作单取消、自建跟进结束、自建目标完成。
# 假模型，不连真服务。
from __future__ import annotations

import asyncio
import json
import time

from conftest import bg_tasks, finish, prompt_of, step_of, tool_call
from test_proactive_exits import daytime, post  # noqa: F401  daytime：白天，卡直接进主聊天
from test_proactive_fixes_0399 import iso, phone, publish, sms  # noqa: F401

from pam.tasking import task_done
from pam.store.db import now
from pam.initiative.proactive_exits import SELF_GOALS

RENEW = dict(exit="one_step", topic="续费宽带", kind="event:message", origin="event:android.sms:10010", button=("去续费", "confirm"),
             seen="10010：您的宽带将于 11 月 20 日到期，请及时续费", did="要我去续费宽带吗？", do="在联通 App 续费宽带一年")


def renew(app, **kw):
    return post(app, **{**RENEW, **kw})


async def drain():
    await asyncio.gather(*list(bg_tasks("task_done.")))


# ---------- T-212 同一件事的后续改原来那张卡 ----------
def test_same_origin_followup_updates_open_card(app, daytime):
    it = renew(app)
    n = app.db.one("SELECT COUNT(*) AS n FROM messages")["n"]
    again = renew(app, topic="宽带到期", seen="10010：您的宽带将于 11 月 20 日到期，请尽快续费以免停机")
    assert again["item_id"] == it["item_id"]
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_exits")["n"] == 1
    assert "以免停机" in again["seen"] and again["updated_at"]
    assert app.db.one("SELECT COUNT(*) AS n FROM messages")["n"] == n  # 就地刷新，不另发一条
    # 别的号码、别的事：照常出新卡
    other = renew(app, topic="话费账单", origin="event:android.sms:10086", seen="10086：您本月话费账单已出，共 58 元")
    assert other["item_id"] != it["item_id"]


def test_handled_card_is_not_reopened(app, daytime):
    it = renew(app)
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET status='dismissed' WHERE item_id=?", (it["item_id"],))
    assert app.proactive_exits.update_card(it["item_id"], seen="新消息") is None


async def test_judge_sees_open_cards_and_update_exit_edits_card(phone, fake_llm):
    it = renew(phone)
    asked = {}

    def r(m, role, tools):
        if step_of(m) == "proactive/judge":
            asked["prompt"] = prompt_of(m)  # 换了个号码发、换了个说法：模型认出是同一件事
            return finish(exit="update", card_id=it["item_id"], weight="useful", reason="还是宽带续费那件事", topic="宽带续费",
                          seen="联通客服：宽带 3 天后到期", plan="", button="", standing="open", claim_ids=[])
        return finish(outcome="no_change", reason="")
    fake_llm.responder = r
    await publish(phone, "sms", sms("x1", "1065502010", "【中国联通】尊敬的用户，您的宽带还有 3 天到期，回复 KD 续费"))
    res = await phone.proactive.run_now()
    assert res["results"][0]["outcome"] == "updated" and res["results"][0]["card_id"] == it["item_id"]
    assert f"[{it['item_id']}]" in asked["prompt"] and "续费宽带" in asked["prompt"]
    [c] = phone.db.all("SELECT * FROM proactive_exits")
    assert c["seen"] == "联通客服：宽带 3 天后到期" and c["did"] == RENEW["did"]  # 做法没变就不动


async def test_update_pointing_at_closed_card_posts_new_one(phone, fake_llm):
    it = renew(phone)
    phone.proactive_exits.close_done(it["item_id"], "已办成：续了宽带")

    def r(m, role, tools):
        if step_of(m) == "proactive/judge":
            return finish(exit="update", card_id=it["item_id"], weight="useful", reason="同一件事", topic="宽带续费新",
                          seen="联通：宽带续费失败，请重新办理", plan="要我重新续费吗？", button="重新续费", do="在联通 App 重新续费", standing="open", claim_ids=[])
        return finish(outcome="no_change", reason="")
    fake_llm.responder = r
    await publish(phone, "sms", sms("x2", "1065502010", "【中国联通】您的宽带续费失败，请重新办理"))
    await phone.proactive.run_now()
    [w] = phone.db.all("SELECT topic FROM proactive_work")  # 当新的一件事去备
    assert w["topic"] == "宽带续费新"
    assert phone.proactive_exits.get(it["item_id"])["seen"] == RENEW["seen"]  # 收掉的卡不动


# ---------- T-210 办成了收齐 ----------
def _work(app, topic: str, status: str = "queued") -> str:
    wid = f"pwk_{abs(hash(topic)) % 10**8}"
    with app.db.write() as c:
        c.execute("INSERT INTO proactive_work(work_id, trigger_id, kind, origin, topic, brief, status, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                  (wid, f"trg_{wid}", "event", "event:android.sms:10010", topic, "{}", status, now(), now()))
    return wid


def _follow(app, title: str) -> str:
    return app.tasks.create(title, f"看看{title}办好没", "daily@09:00", created_by="assistant", done_when="办好")["job_id"]


def _self_goal(app, title: str) -> str:
    g = app.goals.create(title=title)
    app.db.kv_set(SELF_GOALS, json.dumps([{"goal_id": g["goal_id"], "until": time.time() + 86400, "at": time.time()}]))
    return g["goal_id"]


async def test_done_closes_card_work_follow_and_goal(app, fake_llm, daytime):
    it = renew(app)
    wid, jid, gid = _work(app, "续费宽带"), _follow(app, "宽带续费"), _self_goal(app, "宽带续上")
    mine = app.tasks.create("他自己建的提醒", "提醒他", "daily@09:00")
    asked = {}

    def r(m, role, tools):
        if step_of(m) == "memory/done":
            asked["prompt"] = prompt_of(m)
            return finish(done=True, text="已办成：在联通 App 续了宽带一年", close_ids=[it["item_id"], wid, jid, gid, mine["job_id"]])
        return finish(outcome="no_change", reason="")
    fake_llm.responder = r
    out = await task_done.record(app, what="在联通 App 续费宽带", where="联通", detail="支付成功", ref="phone:run_9")
    for x in (it["item_id"], wid, jid, gid):
        assert f"[{x}]" in asked["prompt"]
    assert mine["job_id"] not in asked["prompt"]  # 他自己建的不给挑
    assert set(out["closed"]) == {it["item_id"], wid, jid, gid}
    c = app.proactive_exits.get(it["item_id"])
    assert c["status"] == "expired" and c["progress"]["label"] == "已经办好了"
    assert app.proactive.get_work(wid)["status"] == "cancelled"
    assert app.db.one("SELECT enabled, finished_reason FROM tasks WHERE job_id=?", (jid,)) == {"enabled": -1, "finished_reason": "condition_met"}
    assert app.db.one("SELECT enabled FROM tasks WHERE job_id=?", (mine["job_id"],))["enabled"] == 1
    assert app.db.one("SELECT status FROM goals WHERE goal_id=?", (gid,))["status"] == "completed"
    # 收掉的单做完了也不改回去、做出来的不再出卡
    app.proactive.work_update(wid, status="succeeded")
    assert app.proactive.get_work(wid)["status"] == "cancelled"
    assert app.proactive_exits._from_work({"work_id": wid, "title": "续费宽带"}) is None
    # 聊天里那张卡刷新了，按钮不再能点
    assert app.proactive_exits.update_card(it["item_id"], seen="新消息") is None


async def test_saying_bought_in_chat_closes_open_card(app, fake_llm, daytime):
    """他在聊天里说「买好了」：是不是办成了由主模型判断、调 task.mark_done 收；程序不再按词表筛，也不再另问一次模型。"""
    it = renew(app)
    fake_llm.push(tool_call("task", action="mark_done", what="自己续好了宽带", ids=[it["item_id"]]), "好的，记下了。")
    await app.agent.run_turn("宽带我自己续好了", session_id=app.session_store.main_session_id())
    await drain()
    assert app.proactive_exits.get(it["item_id"])["progress"]["state"] == "closed"
    assert app.db.one("SELECT 1 AS x FROM memory_claims WHERE origin=?", (task_done.ORIGIN,))
    assert not [c for c in fake_llm.calls if step_of(c["messages"]) == "memory/done"]


async def test_chat_words_alone_change_nothing_without_the_model_calling_the_tool(app, fake_llm, daytime):
    """词表没了：「买好了」这几个字本身不收任何东西；「搞定这事要多久」这类，模型不调工具就什么都不变。"""
    it = renew(app)
    fake_llm.push("好的。", "大概两天。")
    await app.agent.run_turn("买好了", session_id=app.session_store.main_session_id())
    await app.agent.run_turn("搞定这事要多久", session_id=app.session_store.main_session_id())
    await drain()
    assert app.proactive_exits.get(it["item_id"])["status"] == "new"
    assert not app.db.one("SELECT 1 AS x FROM memory_claims WHERE origin=?", (task_done.ORIGIN,))


async def test_unjudged_is_not_recorded_unless_the_program_is_sure(app, fake_llm, daytime):
    """模型不可用、或没有任何还开着的东西可收：程序自己确定办成了的（点了付款、批过对外动作）照记已办成；其余来源不记。"""
    def boom(m, role, tools):
        raise RuntimeError("model down")
    fake_llm.responder = boom
    assert (await task_done.record(app, what="订单已发货", ref="obs:x0")) == {"skipped": "nothing_open"} and fake_llm.calls == []
    renew(app)
    assert (await task_done.record(app, what="订单已发货", ref="obs:x1")) == {"skipped": "unjudged"}
    out = await task_done.record(app, what="在购物 App 买一箱矿泉水", where="购物 App", detail="点了付款按钮。", ref="phone:x2", sure=True)
    assert out["text"].startswith("已办成：在购物 App 买一箱矿泉水") and out["closed"] == []


async def test_saying_bought_without_open_things_records_nothing(app, fake_llm):
    fake_llm.responder = lambda m, role, tools: "好的。"
    await app.agent.run_turn("买好了", session_id=app.session_store.main_session_id())
    await drain()
    assert not app.db.one("SELECT 1 AS x FROM memory_claims WHERE origin=?", (task_done.ORIGIN,))


async def test_browser_task_counts_only_when_approved_outward_action(app, fake_llm, daytime):
    it = renew(app)
    fake_llm.responder = lambda m, role, tools: (finish(done=True, text="已办成：在浏览器续了宽带", close_ids=[it["item_id"]])
                                                if step_of(m) == "memory/done" else finish(outcome="no_change", reason=""))
    task_done.from_browser(app, "brw_1", "续费宽带", {"status": "completed", "summary": "已支付"})  # 没批过对外动作：只是看看
    await drain()
    assert app.proactive_exits.get(it["item_id"])["status"] == "new"
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id, tool, payload, status, created_at, turn_id) VALUES('apv_b','browser.act','{}','approved',?,'brw_1')", (now(),))
    task_done.from_browser(app, "brw_1", "续费宽带", {"status": "failed", "summary": "页面打不开"})
    await drain()
    assert app.proactive_exits.get(it["item_id"])["status"] == "new"
    task_done.from_browser(app, "brw_1", "续费宽带", {"status": "completed", "summary": "已支付"})
    await drain()
    assert app.proactive_exits.get(it["item_id"])["progress"]["label"] == "已经办好了"
