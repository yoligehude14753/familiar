# 「做完告诉我」记在派出去的那件事上（T-058，push.py tell_requests）：交回时推一次，没做成推「没做成：…」；没派东西当场答完的推那轮回复。
# M45：用户的话里有没有「做完告诉我」由模型听，听懂了调 task.tell_me（reply_tools.tell_me）；代码不再扫用户的话。
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from pam.phone import phone_use
from pam.initiative import push
from pam.turn.agent import Agent
from pam.base.turn_context import CURRENT_SESSION
from conftest import agent_tasks


@pytest.fixture(autouse=True)
def _awake(monkeypatch):
    monkeypatch.setattr(push, "_quiet", lambda app: False)


def replies(app, sid="main", source="reply"):
    out = []
    for e in app.db.all("SELECT payload FROM events WHERE type='bot_message' ORDER BY seq"):
        p = json.loads(e["payload"])
        if p.get("session_id") == sid and p.get("source") == source:
            out.append(p)
    return out


async def settle(app, aid):
    await asyncio.wait_for(app.subagents.tasks[aid], 5)
    for _ in range(5):
        if not agent_tasks():
            break
        await asyncio.wait_for(asyncio.gather(*list(agent_tasks())), 5)


def tell_then(text, sub="核对完成：42。"):
    """模型这一轮先调 task.tell_me（听懂了「做完告诉我」），再写回复。"""
    n = {"i": 0}

    def respond(messages, role, tools):
        if role == "subagent":
            return sub
        n["i"] += 1
        return {"tool_calls": [("task", {"action": "tell_me"})]} if n["i"] == 1 else text
    return respond


def spawn_script(app, fake_llm, sub_text="核对完成：42。", fail=False, tell=False):
    started, release = asyncio.Event(), asyncio.Event()
    root = 0

    async def hook(messages):
        if app.session_store.session(CURRENT_SESSION.get())["kind"] == "subagent":
            started.set()
            await release.wait()
            if fail:
                raise RuntimeError("资料打不开")

    def respond(messages, role, tools):
        nonlocal root
        if role == "subagent":
            return sub_text
        root += 1
        if root == 1:
            return {"tool_calls": [*([("task", {"action": "tell_me"})] if tell else []), ("subagent", {"action": "spawn", "task": "核对资料"})]}
        return "派出去了。" if root == 2 else ("没核对成，资料打不开。" if fail else "核对完了，结果是 42。")

    fake_llm.hook, fake_llm.responder = hook, respond
    return started, release


async def test_tell_follows_the_dispatched_subagent(app, fake_llm):
    started, release = spawn_script(app, fake_llm, tell=True)
    turn = await asyncio.wait_for(app.agent.run_turn("帮我核对一下资料，做完告诉我", session_id="main"), 5)
    assert turn["status"] == "done"
    await asyncio.wait_for(started.wait(), 1)
    aid = app.subagents.list("main")[0]["agent_id"]
    assert app.db.one("SELECT ref FROM tell_requests WHERE ref=?", (f"sub:{aid}",))
    assert replies(app)[-1]["push"] is None  # 派出去那句「派出去了」不推：要推的是交回的结果
    # 他在这之后又说了别的，最新一句不再是「做完告诉我」：交回的结果照样推
    app.session_store.add_message("main", "user", "顺便看看明天天气")
    release.set()
    await settle(app, aid)
    last = replies(app)[-1]
    assert "42" in last["preview"] and last["push"]["cls"] == "asked" and last["push"]["alert"] is True
    assert app.db.one("SELECT told_at FROM tell_requests WHERE ref=?", (f"sub:{aid}",))["told_at"]


async def test_handoff_without_tell_stays_in_app(app, fake_llm):
    started, release = spawn_script(app, fake_llm)
    await asyncio.wait_for(app.agent.run_turn("帮我核对一下资料，做完告诉我", session_id="main"), 5)  # 用户写了，模型没调 task.tell_me：不登记
    await asyncio.wait_for(started.wait(), 1)
    aid = app.subagents.list("main")[0]["agent_id"]
    assert not app.db.one("SELECT ref FROM tell_requests WHERE ref=?", (f"sub:{aid}",)) if app.db.one("SELECT name FROM sqlite_master WHERE name='tell_requests'") else True
    app.session_store.add_message("main", "user", "做完告诉我")  # 只是最新一句这么说过、没在那一轮派东西：不认
    release.set()
    await settle(app, aid)
    assert "42" in replies(app)[-1]["preview"] and replies(app)[-1]["push"] is None


async def test_failed_subagent_pushes_not_done(app, fake_llm):
    started, release = spawn_script(app, fake_llm, fail=True, tell=True)
    await asyncio.wait_for(app.agent.run_turn("核对资料，弄完告诉我", session_id="main"), 5)
    await asyncio.wait_for(started.wait(), 1)
    aid = app.subagents.list("main")[0]["agent_id"]
    release.set()
    await settle(app, aid)
    assert app.subagents.list("main")[0]["status"] != "succeeded"
    last = replies(app)[-1]
    assert last["push"]["cls"] == "asked" and last["notify_body"].startswith("没做成：")


async def test_answered_on_the_spot_pushes_that_reply(app, fake_llm):
    fake_llm.responder = tell_then("查好了：明天晴。")
    await app.agent.run_turn("查一下明天天气，查到告诉我", session_id="main")
    assert replies(app)[-1]["push"]["cls"] == "asked"
    fake_llm.responder = lambda m, role, t: "好的。"
    await app.agent.run_turn("谢谢", session_id="main")
    assert replies(app)[-1]["push"] is None


async def test_tell_marks_things_already_in_flight(app, fake_llm):
    started, release = spawn_script(app, fake_llm)
    await asyncio.wait_for(app.agent.run_turn("帮我核对一下资料", session_id="main"), 5)
    await asyncio.wait_for(started.wait(), 1)
    aid = app.subagents.list("main")[0]["agent_id"]
    fake_llm.responder = tell_then("好，做完告诉你。")
    await app.agent.run_turn("那个弄完了告诉我一声", session_id="main")
    assert replies(app)[-1]["push"] is None  # 这句只是应下来：推的是那件事交回时
    fake_llm.responder = lambda m, role, t: "核对完成：42。" if role == "subagent" else "核对完了，结果是 42。"
    release.set()
    await settle(app, aid)
    assert replies(app)[-1]["push"]["cls"] == "asked"


def test_loop_end_pushes_once(app):
    loop = lambda: replies(app, source="goal_loop")[-1]  # noqa: E731
    push.ask_tell(app, "loop:g1", "main", "m1")
    app.loops._post("main", [{"goal_id": "g1", "text": "这一圈有进展了", "run_id": "r1"}], 0)
    assert loop().get("push") is None  # 中途的进展不推
    app.loops._post("main", [{"goal_id": "g1", "text": "做完了：找到三家。", "run_id": "r2", "end": "done"}], 0)
    assert loop()["push"]["cls"] == "asked"
    app.loops._post("main", [{"goal_id": "g1", "text": "又做完了一次", "run_id": "r3", "end": "done"}], 0)
    assert loop().get("push") is None  # 一次「做完告诉我」只推一次
    push.ask_tell(app, "loop:g2", "main", "m2")
    app.loops._post("main", [{"goal_id": "g2", "text": "连着出错三次，先停下了。", "run_id": "r4", "end": "failed"}], 0)
    assert loop()["notify_body"].startswith("没做成：")


def test_phone_handoff_counts_only_when_ended():
    going = SimpleNamespace(run_id="p1", phase=phone_use.RUNNING, result=None)
    done = SimpleNamespace(run_id="p2", phase=phone_use.ENDED, result={"outcome": "done"})
    failed = SimpleNamespace(run_id="p3", phase=phone_use.ENDED, result={"outcome": "failed"})
    from pam.base import handoff
    from pam.tools.subagent import subagents

    sub, phone = subagents.HandoffSource(None), phone_use.HandoffSource()
    refs = Agent._handed_refs([handoff.Entry(sub, {"agent_id": "s1", "status": "lost"})] +
                              [handoff.Entry(phone, i) for i in [{"id": "p1#1", "run": going}, {"id": "p2#2", "run": done}, {"id": "p3#3", "run": failed},
                                                                 {"id": "p4#restart", "row": {"run_id": "p4"}}]])
    assert refs == [("sub:s1", True), ("phone:p2", False), ("phone:p3", True), ("phone:p4", True)]


def test_phone_stopped_not_by_user_says_not_done(app, monkeypatch):
    posted = []
    monkeypatch.setattr(app.session_store, "post_agent_message", lambda sid, text, meta=None: posted.append((sid, text, meta)))
    run = SimpleNamespace(run_id="p9", session_id="main", goal="交电费", result={"message": "付款没确认"}, stop_why="付款收尾")
    phone_use._tell_stopped(app, run)
    assert not posted  # 没说过「做完告诉我」：不补
    push.ask_tell(app, "phone:p9", "main", "m9")
    phone_use._tell_stopped(app, run)
    sid, text, meta = posted[0]
    assert text.startswith("没做成：") and "交电费" in text and meta["push_cls"] == "asked" and meta["push_key"] == "tell:phone:p9"
