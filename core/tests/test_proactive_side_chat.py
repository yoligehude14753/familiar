# 他没点卡、在旁聊里自己办同一件事（主动性场景 §7.6 断点 3）：旁聊开头说的是哪张还没处理的卡，挂到那张卡上（卡写「在做：在旁聊里办」、带 side_session_id 给端上跳转）；
# 旁聊里办成了（他说办好了 / 浏览器任务批过对外动作做完）按 T-210 收齐，原卡写「已经办好了」；旁聊归档 / 删掉、事没办成，卡回到没处理。假模型，不连真服务。
from __future__ import annotations

import asyncio

from conftest import finish, step_of, tool_call
from test_proactive_exits import daytime, post  # noqa: F401  daytime：白天，卡直接进主聊天
from test_proactive_followup import RENEW, drain

from pam.initiative import proactive_exits as pe
from pam.chat import sessions
from pam.store.db import now

CLOUD = dict(exit="one_step", topic="云主机续订", kind="event:message", origin="event:android.sms:1069365451479879", button=("帮我看续订", "confirm"),
             seen="天翼云：您在华北2的云主机已于11-02停用，请于11-18前续订，过期将释放", did="要我去查这台云主机的续订价格吗？",
             do="找到华北2这台已停用的云主机，确认续订价格，停在付款前")


def card(app, **kw):
    return post(app, **{**CLOUD, **kw})


async def side_say(app, sid: str, text: str):
    await app.agent.run_turn(text, session_id=sid)
    await drain()
    await asyncio.gather(*list(pe._SIDE_PENDING))


def reply(steps: list[str], side_card: str | None = None, done_ids: list[str] | None = None):
    def r(m, role, tools):
        s = step_of(m)
        if s:
            steps.append(s)
        if s == "proactive/side_card":
            return finish(card_id=side_card or "")
        if s == "memory/done":
            return finish(done=True, text="已办成：续订了云主机", close_ids=done_ids or [])
        if s:
            return finish(outcome="no_change", reason="")
        return "好的，我来看。"
    return r


async def test_side_chat_with_card_text_links_card(app, fake_llm, daytime):
    it, other = card(app), post(app, **RENEW)
    steps: list[str] = []
    fake_llm.responder = reply(steps)
    sid = app.session_store.new_session("side", title="场景复测-天翼云")
    await side_say(app, sid, f"好，去办：{CLOUD['do']}。做到付款前停下，不付款、不下单")
    c = app.proactive_exits.get(it["item_id"])
    assert c["status"] == "acted" and c["side_session_id"] == sid
    assert c["progress"] == {"state": "running", "note": "在旁聊里办", "label": "在做：在旁聊里办"}
    assert "proactive/side_card" not in steps  # 重合得多：直接认，不问模型
    assert app.proactive_exits.get(other["item_id"])["status"] == "new"
    # 主聊天那张卡跟着刷新
    pres = app.presentations.get(app.db.one("SELECT presentation_id FROM proactive_exits WHERE item_id=?", (it["item_id"],))["presentation_id"])
    assert pres["data"]["items"][0]["side_session_id"] == sid
    # 还开着：判断材料里看得到它在旁聊里办着，同一件事的后续照样改这张
    assert app.proactive_exits.is_open(c)
    assert any(i == it["item_id"] and "在旁聊里办" in line for i, line in app.proactive.open_items())
    # 旁聊里说办好了：主模型判断后调 task.mark_done，挂着的卡收掉
    fake_llm.push(tool_call("task", action="mark_done", what="续好了", ids=[it["item_id"]]), "好，记下了。")
    await side_say(app, sid, "续好了")
    c = app.proactive_exits.get(it["item_id"])
    assert c["progress"]["label"] == "已经办好了" and c["side_session_id"] == sid
    assert app.db.one("SELECT 1 AS x FROM memory_claims WHERE origin='familiar_action'")


async def test_fuzzy_side_chat_asks_model(app, fake_llm, daytime):
    it = card(app)
    steps: list[str] = []
    fake_llm.responder = reply(steps, side_card="")
    sid = app.session_store.new_session("side", title="t")
    await side_say(app, sid, "天翼云那台续订要多少钱")
    assert "proactive/side_card" in steps
    assert app.proactive_exits.get(it["item_id"])["status"] == "new"  # 模型拿不准：不挂
    fake_llm.responder = reply(steps, side_card=it["item_id"])
    await side_say(app, sid, "天翼云那台云主机帮我看下续订")
    assert app.proactive_exits.get(it["item_id"])["side_session_id"] == sid


async def test_unrelated_or_late_or_main_chat_not_linked(app, fake_llm, daytime):
    it = card(app)
    steps: list[str] = []
    fake_llm.responder = reply(steps, side_card="x")
    sid = app.session_store.new_session("side", title="t")
    await side_say(app, sid, "周末去哪玩好")
    assert "proactive/side_card" not in steps  # 一点不沾：不问模型
    for s in ("今天天气", "推荐本书", "随便聊聊"):
        await side_say(app, sid, s)
    await side_say(app, sid, f"好，去办：{CLOUD['do']}")  # 聊开了（第 5 句）才提：不认
    assert app.proactive_exits.get(it["item_id"])["status"] == "new"
    main = app.session_store.main_session_id()
    await app.agent.run_turn(f"顺便说下：{CLOUD['do']}", session_id=main)  # 主聊天不走这条（主聊天紧跟着回「好」由主模型调 card_accept）
    assert app.proactive_exits.get(it["item_id"])["side_session_id"] is None


async def test_two_equally_close_cards_go_to_model(app, fake_llm, daytime):
    a = card(app)
    b = card(app, topic="云主机续订2", origin="event:android.sms:10000", seen="天翼云：您在华北2的另一台云主机已于11-02停用，请于11-18前续订")
    steps: list[str] = []
    fake_llm.responder = reply(steps, side_card=b["item_id"])
    sid = app.session_store.new_session("side", title="t")
    await side_say(app, sid, f"去办：{CLOUD['do']}")
    assert "proactive/side_card" in steps
    assert app.proactive_exits.get(b["item_id"])["side_session_id"] == sid and app.proactive_exits.get(a["item_id"])["status"] == "new"


async def test_archive_or_delete_side_chat_puts_card_back(app, fake_llm, daytime):
    it = card(app)
    fake_llm.responder = reply([])
    sid = app.session_store.new_session("side", title="t")
    await side_say(app, sid, f"好，去办：{CLOUD['do']}")
    assert app.proactive_exits.get(it["item_id"])["status"] == "acted"
    sessions.set_archived(app, sid, True)
    c = app.proactive_exits.get(it["item_id"])
    assert c["status"] == "new" and c["progress"] is None and c["side_session_id"] is None
    # 办好了的卡：旁聊删掉后不再指向它
    sid2 = app.session_store.new_session("side", title="t2")
    await side_say(app, sid2, f"好，去办：{CLOUD['do']}")
    fake_llm.push(tool_call("task", action="mark_done", what="续好了", ids=[it["item_id"]]), "好，记下了。")
    await side_say(app, sid2, "续好了")
    assert app.proactive_exits.get(it["item_id"])["progress"]["state"] == "closed"
    sessions.purge_session(app, sid2)
    c = app.proactive_exits.get(it["item_id"])
    assert c["progress"]["state"] == "closed" and c["side_session_id"] is None


async def test_browser_task_from_side_chat_subsession_closes_card(app, fake_llm, daytime):
    it = card(app)
    fake_llm.responder = reply([])
    sid = app.session_store.new_session("side", title="t")
    await side_say(app, sid, f"好，去办：{CLOUD['do']}")
    child = app.session_store.new_session("subagent", title="worker", parent_id=sid)
    assert app.proactive_exits.side_card(child) == it["item_id"]
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id, tool, payload, status, created_at, turn_id) VALUES('apv_s','browser.act','{}','approved',?,'brw_s')", (now(),))
    from pam.tasking import task_done

    task_done.from_browser(app, "brw_s", "续订云主机", {"status": "completed", "summary": "已支付"}, child)
    await drain()
    assert app.proactive_exits.get(it["item_id"])["progress"]["label"] == "已经办好了"
