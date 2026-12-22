# 目标推进时发进聊天的话要有头有尾（用户 11-12 23:05：「为什么又冒出来了没头没尾的对话」）：
# 每一圈的输入里有这个目标是怎么来的（他自己开的 / Familiar 自己接过来的，后者另带来路）、就这件事往他对话里发过几条；
# 提示词说清读者和写法、句数按主动消息的长度设置；写长了在句子边界上收短，原文记进目标的进展；
# 聊天里这类消息顶上的标签见 test_msg_label.py。
# 假模型；时间只用 now()。
from __future__ import annotations
from task_run_helpers import run_task

import asyncio
from datetime import datetime

import pytest
from conftest import tool_call

from pam.initiative import proactive_settings
from pam.store.db import now
from pam.mem.history_loop import ORIGIN


@pytest.fixture(autouse=True)
def no_presets(app):
    app.loops.segments.clear()
    with app.db.write() as c:
        c.execute("DELETE FROM goals WHERE source='system'")
    return app


@pytest.fixture
def idle(app, monkeypatch):
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    monkeypatch.setattr("pam.initiative.quiet_hours.in_quiet", lambda at: False)
    return app


async def spin(app) -> None:
    await app.loops.tick(now())
    while ts := [t for t in app.loops.running if not t.done()]:  # 只等还没结束的：刚结束还没拿掉的再 gather 会当场返回、原地空转
        await asyncio.gather(*ts, return_exceptions=True)


def round_call(fake_llm) -> dict:
    """最近一次带「这一圈的输入」的模型调用。"""
    for c in reversed(fake_llm.calls):
        if any(m["role"] == "user" and "[目标推进]" in str(m["content"]) for m in c["messages"]):
            return c
    return {"messages": []}


def round_input(fake_llm) -> str:
    return next((str(m["content"]) for m in reversed(round_call(fake_llm)["messages"]) if m["role"] == "user" and "[目标推进]" in str(m["content"])), "")


def said(app) -> list[dict]:
    return [m for m in app.session_store.history("main") if m["role"] == "assistant"]


async def one_round(app, fake_llm, gid, *steps) -> None:
    fake_llm.push(*steps)
    app.loops.run_now(gid)
    await spin(app)


async def test_round_is_told_how_the_goal_came_and_whether_he_was_told_before(idle, fake_llm):
    app = idle
    gid = app.goals.create("盯快递到签收")["goal_id"]
    app.loops.start(gid, done_when="物流显示已签收", first="7d")
    await one_round(app, fake_llm, gid, tool_call("goal.loop_save", progress="到了广州分拨中心", next="两小时后再查"),
                    tool_call("goal.loop_tell", text="你让我盯的那个快递到广州分拨中心了，明天应该能到。"), "说了。")
    text = round_input(fake_llm)
    assert "怎么来的：他自己开的。" in text and "就这件事找过他：还没有" in text
    assert "来路（" not in text  # 他自己开的没有「接过来」那一段
    assert [m["content"] for m in said(app)] == ["你让我盯的那个快递到广州分拨中心了，明天应该能到。"]

    await one_round(app, fake_llm, gid, tool_call("nothing_to_do", reason="物流没更新"))
    at = datetime.fromtimestamp(said(app)[0]["created_at"], tz=app.tasks.tz).strftime("%Y-%m-%d %H:%M")
    assert f"就这件事找过他：1 次，最近一次 {at}" in round_input(fake_llm)

    # 怎么写这段话在这一圈的系统提示里：读者、先说哪件事、不出现他没见过的编号、句数取主动消息的长度设置
    system = "\n".join(str(m["content"]) for m in round_call(fake_llm)["messages"] if m["role"] == "system")
    n = int(proactive_settings.pol().get("card.message_max_sentences", 3))
    assert f"不超过 {n} 句" in system and "他这时没在想这件事" in system and "第一句从他认得的那一层说起" in system and "正文不再报这些" in system and "他没见过的编号" in system


async def test_picked_up_goal_round_is_told_it_was_not_his_ask_and_where_it_came_from(idle, fake_llm):
    app = idle
    gid = app.goals.create("给记账小工具补导出")["goal_id"]
    app.loops.start(gid, done_when="只差最后一步", origin=ORIGIN, first="7d", meta={"project": "/p/bookkeeping", "tool": "Claude Code"})
    await one_round(app, fake_llm, gid, tool_call("nothing_to_do", reason="还没开始"))
    text = round_input(fake_llm)
    assert "怎么来的：你自己发现的，他没交代过" in text
    assert "来路（" in text and "Claude Code" in text and "bookkeeping" in text  # 哪个工具、哪个项目、什么时候接的：按记录填


async def test_long_message_is_cut_at_sentence_ends_and_full_text_stays_on_the_goal(idle, fake_llm, monkeypatch):
    app = idle
    n = int(proactive_settings.pol().get("card.message_max_sentences", 3))
    gid = app.goals.create("整理报销单")["goal_id"]
    app.loops.start(gid, done_when="全部贴好票", first="7d")
    parts = [f"第 {i + 1} 件事要你看一下。" for i in range(n + 3)]
    await one_round(app, fake_llm, gid, tool_call("goal.loop_save", progress="贴了一半", blocked="缺两张发票"),
                    tool_call("goal.loop_tell", text="".join(parts)), "说了。")
    assert [m["content"] for m in said(app)] == ["".join(parts[:n])]
    ups = app.db.all("SELECT title, summary FROM goal_updates WHERE goal_id=?", (gid,))
    assert [u["summary"] for u in ups if u["title"] == "发给你的那条消息的原文"] == ["".join(parts)]

    # 没超的原样发，也不往进展里记
    gid2 = app.goals.create("盯摇号结果")["goal_id"]
    app.loops.start(gid2, done_when="出结果", first="7d")
    await one_round(app, fake_llm, gid2, tool_call("goal.loop_finish", result="摇号结果出来了，这期没中。"), "完了。")
    assert said(app)[-1]["content"].startswith("摇号结果出来了，这期没中。") and "已完成" in said(app)[-1]["content"]  # 他自己的目标做完：原文后面带一句怎么确认
    assert not app.db.all("SELECT 1 FROM goal_updates WHERE goal_id=? AND title='发给你的那条消息的原文'", (gid2,))


# ---------- 同一类：定时任务的结果也会自己冒进聊天 ----------
async def task_input(app, fake_llm, jid: str) -> tuple[str, str]:
    """跑一次，返回 worker 第一次调模型时的（系统提示, 输入）。"""
    n = len(fake_llm.calls)
    fake_llm.push(tool_call("nothing_to_do", reason="物流没更新"))
    await run_task(app, jid, trigger='scheduled')
    msgs = fake_llm.calls[n]["messages"]
    return "\n".join(str(m["content"]) for m in msgs if m["role"] == "system"), str(msgs[-1]["content"])


async def test_task_worker_is_told_whether_he_asked_for_it_or_familiar_started_it(app, fake_llm, monkeypatch):
    from pam import prompts

    inputs = []
    render = prompts.render

    def capture(name, **kw):
        if name == "task_run":
            inputs.append(kw)
        return render(name, **kw)

    monkeypatch.setattr(prompts, "render", capture)
    # 他自己建的
    mine = app.tasks.create("每天看一眼汇率", "查今天美元兑人民币的汇率，有大变化告诉我", "daily@09:00")["job_id"]
    _, text = await task_input(app, fake_llm, mine)
    assert app.tasks.get(mine)["created_by"] == "user"
    assert inputs[-1]["origin"] and inputs[-1]["origin"] in text

    # Familiar 自己建的跟进：当时看到了什么、建它的那张工作单记下的来路（哪项功能、在哪、什么时候）一起给
    with app.db.write() as c:
        c.execute("INSERT INTO proactive_work(work_id,trigger_id,kind,status,trigger,claim_ids,brief,claims,fp,attempts,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,0,?,?)",
                  ("pw_t1", "tg_t1", "material", "succeeded", "{}", "[]", '{"title":"耳机快递","from":{"feature":"短信","where":"手机短信 · 快递通知","when":"11-12 09:30"}}', "{}", "fp_t1", now(), now()))
    own = app.tasks.track("跟进耳机快递", "去购物 App 的订单页看耳机的物流", "interval@4h", done_when="物流显示已签收", object_key="耳机",
                          source={"by": "proactive_work", "work_id": "pw_t1", "trigger_summary": "短信说耳机已发货"}, announce=False)["job_id"]
    _, text = await task_input(app, fake_llm, own)
    assert app.tasks.get(own)["created_by"] == "assistant"
    assert inputs[-1]["origin"] in text
    for value in ("短信说耳机已发货", "手机短信 · 快递通知", "11-12 09:30"):
        assert value in inputs[-1]["origin"] and value in text

    # 没记下来路的（对话里后台建的）只说是自己建的，不补
    bare = app.tasks.track("跟进摇号结果", "去官网看这期摇号结果", "daily@10:00", done_when="结果公布", object_key="摇号", announce=False)["job_id"]
    _, text = await task_input(app, fake_llm, bare)
    assert app.tasks.get(bare)["created_by"] == "assistant"
    assert inputs[-1]["origin"] and inputs[-1]["origin"] in text
    assert "短信说耳机已发货" not in text and "手机短信 · 快递通知" not in text
