# 任务理解（docs/design/intent.md）：brief.write 存取、注入、事件，原话不被改写；brief.get / revise；派子 agent 时带上理解。
# brief.get 和 brief.updated 只含仍在执行的前台回合，按输入编号修订。
# 用法：cd core && uv run pytest tests/test_brief.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, Tool, ToolContext

import asyncio
import json

import pytest

from pam import prompts
from pam.store.events import BRIEF_UPDATED
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

from conftest import hold_turn, tool_call, prompt_of

BRIEF = {"kind": "dev", "goal": "给博客加 RSS 订阅", "deliverables": ["/rss.xml 路由"], "acceptance": ["pytest 通过", "feed 校验器无报错"],
         "constraints": ["不引入新依赖"], "assumptions": [{"item": "条目数", "default": "最近 20 篇"}]}


def _rpc(app):
    return Rpc(app, lambda c: asyncio.ensure_future(c))


def _events(app):
    return [json.loads(r["payload"]) for r in app.db.all("SELECT payload FROM events WHERE type=? ORDER BY seq", (BRIEF_UPDATED,))]


def _system(call) -> str:
    return prompt_of(call["messages"])


def _target(app):
    [b] = app.briefs.snapshot("main")["briefs"]
    return b["input_message_id"]


async def _working(app, fake_llm, text="博客加个rss吧", sid="main", fail=False, brief=BRIEF):
    """起一轮并停在「理解已写下、活还没干完」（模型拿到 brief.write 的结果后卡在下一次调用上）。返回 (回合, 放行)；fail：放行后这次调用报错。"""
    wrote, go = asyncio.Event(), asyncio.Event()

    async def hook(messages):
        if not wrote.is_set() and any(m.get("role") == "tool" for m in messages):
            wrote.set()
            await go.wait()
            if fail:
                raise RuntimeError("模型调用失败")

    fake_llm.hook = hook
    fake_llm.push(tool_call("brief", action="write", **brief))
    turn = asyncio.ensure_future(app.agent.run_turn(text, session_id=sid))
    await asyncio.wait_for(wrote.wait(), 5)
    return turn, go


async def test_write_in_turn_keeps_original_and_stops_injecting_after_done(app, fake_llm):
    fake_llm.push(tool_call("brief", action="write", **BRIEF), "先看一下路由。")
    original = "博客加个rss吧，别装新包"
    await app.agent.run_turn(original, session_id="main")
    [b] = _events(app)[0]["briefs"]
    assert b["goal"] == "给博客加 RSS 订阅" and b["by"] == "familiar" and b["revision"] == 1
    assert b["input_message_id"]  # 记下是哪条输入
    users = [m for m in app.db.all("SELECT content, meta FROM messages WHERE session_id='main' AND role='user'") if "hidden" not in (m["meta"] or "")]
    assert [m["content"] for m in users] == [original]  # 原话原样入库，不被改写
    evs = _events(app)
    assert evs[0]["session_id"] == "main" and evs[0]["briefs"][0]["assumptions"] == [{"item": "条目数", "default": "最近 20 篇"}]
    assert evs[-1] == {"session_id": "main", "briefs": []}  # 回合结束：条收起（模型没写 status=done 也一样）
    assert app.db.kv_get("brief:main") is None  # 这一轮做完了：这件事结束，后面的回合不再注入（G-D10-12）
    await app.agent.run_turn("好了吗", session_id="main")
    sysmsg = _system(fake_llm.calls[-1])
    assert "给博客加 RSS 订阅" not in sysmsg and "先写下你理解成了什么" in sysmsg


async def test_done_hides_and_stops_injecting(app, fake_llm):
    fake_llm.push(tool_call("brief", action="write", **BRIEF), tool_call("brief", action="write", **{**BRIEF, "status": "done"}), "做完了。")
    await app.agent.run_turn("交付吧", session_id="main")
    assert [len(e["briefs"]) for e in _events(app)] == [1, 0]
    assert app.briefs.text("main", "next") == "（无）"


@pytest.mark.parametrize("bad, msg", [({"goal": " "}, "goal"), ({"goal": "x", "kind": "plan"}, "kind"),
                                      ({"goal": "x", "acceptance": [str(i) for i in range(9)]}, "最多"), ({"goal": "x", "status": "paused"}, "status")])
async def test_write_validation_goes_back_to_model(app, fake_llm, bad, msg):
    fake_llm.push(tool_call("brief", action="write", **bad), "好")
    await app.agent.run_turn("做个东西", session_id="main")
    tool_msgs = [m for m in fake_llm.calls[-1]["messages"] if m.get("role") == "tool"]
    assert msg in tool_msgs[-1]["content"] and app.db.kv_get("brief:main") is None


def test_layouts_only_user_facing():
    assert "user_chat/task_brief" in prompts.blocks_of("user_chat") and "user_chat/task_brief" in prompts.blocks_of("side_chat")
    for lay in ("subagent", "scheduler_worker", "proactive_delivery", "pipeline_step"):
        assert "user_chat/task_brief" not in prompts.blocks_of(lay)


async def test_tool_not_given_to_background_audiences(app):
    t = app.tools._tools["brief"]
    assert t.resident and set(t.audiences) == {"chat", "side"}


@pytest.mark.parametrize("end", ["done", "cancelled", "error"])
async def test_shown_only_while_its_turn_runs(app, fake_llm, end):
    """用户投诉（0.3.9.8）：任务几小时前就交付了，「我理解为…」还挂在输入框上方。只在写下它的那一轮还在跑时显示。"""
    rpc = _rpc(app)
    assert await rpc.call("brief.get", {}) == {"briefs": []}
    turn, go = await _working(app, fake_llm, fail=end == "error")
    got = (await rpc.call("brief.get", {"session_id": "main"}))["briefs"][0]
    assert got["goal"] == BRIEF["goal"] and got["input_message_id"] and not {"status", "hidden", "resume"} & set(got)
    assert _events(app)[-1]["briefs"][0]["goal"] == BRIEF["goal"]
    if end == "cancelled":
        assert app.agent.cancel("main")
    go.set()
    assert (await turn)["status"] == end
    assert await rpc.call("brief.get", {}) == {"briefs": []}  # 模型没写 status=done：回合结束照样不显示
    assert _events(app)[-1] == {"session_id": "main", "briefs": []}
    if end == "error":  # 出错多半要重试：理解留着
        assert "给博客加 RSS 订阅" in app.briefs.text("main", "next")
    else:  # 做完、被他停下：这件事结束，不再注入
        assert app.db.kv_get("brief:main") is None and app.briefs.text("main", "next") == "（无）"


async def test_next_message_does_not_show_previous_brief(app, fake_llm):
    """他说了下一句、新的理解还没写出来：上一件事的理解不显示（库里以前留下的 active 记录也一样，不用清库）。"""
    rpc = _rpc(app)
    app.briefs.write("main", BRIEF, input_id="msg_old")
    app.briefs.turn_ended("main", "msg_old", "error")
    before = _events(app)
    assert await rpc.call("brief.get", {}) == {"briefs": []}
    seen, go = asyncio.Event(), asyncio.Event()

    async def hook(messages):
        seen.set()
        await go.wait()

    fake_llm.hook = hook
    turn = asyncio.ensure_future(app.agent.run_turn("顺便问下，明天下雨吗", session_id="main"))
    await asyncio.wait_for(seen.wait(), 5)
    assert app.agent.busy("main") and await rpc.call("brief.get", {}) == {"briefs": []}
    assert "给博客加 RSS 订阅" in _system(fake_llm.calls[-1])  # 照样注入：他接着改原来那件事时不用重讲
    go.set()
    await turn
    assert _events(app) == before  # 这一轮没写理解：端上什么都没收到


async def test_hidden_turn_does_not_show(app, fake_llm):
    """隐藏的续跑回合不亮工作状态，条也不亮（同 agent.status）。"""
    fake_llm.push(tool_call("brief", action="write", **BRIEF), "接着做完了。")
    await app.agent.run_turn("（续跑提示）", session_id="main", origin="todo", hidden_input=True, buffered=True)
    assert app.db.kv_get("brief:main") is None and all(e["briefs"] == [] for e in _events(app))


async def test_get(app, fake_llm):
    rpc = _rpc(app)
    turn, go = await _working(app, fake_llm)
    assert (await rpc.call("brief.get", {}))["briefs"][0]["goal"] == BRIEF["goal"]
    assert "给博客加 RSS 订阅" in app.briefs.text("main", _target(app))
    with pytest.raises(RpcError) as e:
        await rpc.call("brief.get", {"session_id": "nope"})
    assert e.value.code == "not_found"
    go.set()
    await turn


async def test_revise_sends_visible_user_message_and_marks_user_version(app, fake_llm):
    rpc = _rpc(app)
    with pytest.raises(RpcError) as e:
        await rpc.call("brief.revise", {"input_message_id": "missing", "goal": "x"})
    assert e.value.code == "not_found"
    first, _ = await _working(app, fake_llm)
    fake_llm.push("按新的来。")
    n = len(_events(app))
    r = await rpc.call("brief.revise", {"input_message_id": _target(app), "assumptions": [{"item": "条目数", "default": "全部文章"}], "note": "标题用中文"})
    assert r["session_id"] == "main" and r["message_id"]
    for _ in range(100):
        if not app.agent.busy("main"):
            break
        await asyncio.sleep(0.02)
    assert (await first)["status"] == "cancelled"
    [b] = _events(app)[n + 1]["briefs"]
    assert b["by"] == "user" and b["goal"] == BRIEF["goal"] and b["assumptions"] == [{"item": "条目数", "default": "全部文章"}]
    assert b["input_message_id"] == r["message_id"]
    # 条跟着重来的这一轮：存下时旧的不显示，新一轮开工亮起来（按他改的），回合结束收起
    assert [e["briefs"] for e in _events(app)[n:]] == [[], [b], []]
    msg = app.db.one("SELECT content FROM messages WHERE message_id=?", (r["message_id"],))["content"]
    assert msg.startswith("按这个理解重新来：") and "条目数：全部文章" in msg and "补充：标题用中文" in msg
    assert r["user_text"] == msg
    assert "他自己改过" in _system(fake_llm.calls[-1])


async def test_revise_stops_running_turn_first(app, fake_llm):
    rpc = _rpc(app)
    first, _ = await _working(app, fake_llm)
    assert app.agent.busy("main")
    r = await asyncio.wait_for(rpc.call("brief.revise", {"input_message_id": _target(app), "goal": "只加 Atom，不要 RSS"}), 15)
    assert (await first)["status"] == "cancelled"
    for _ in range(100):
        if app.db.one("SELECT 1 FROM messages WHERE message_id=?", (r["message_id"],)):
            break
        await asyncio.sleep(0.02)
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", (r["message_id"],))["content"].startswith("按这个理解重新来：\n目的：只加 Atom")


async def test_revise_first_of_two_visible_turns_while_second_keeps_running(app, fake_llm, monkeypatch):
    monkeypatch.setattr(app.agent.turns, "limit", lambda sid: 2)
    rpc = _rpc(app)
    first, _ = await _working(app, fake_llm)
    other = {**BRIEF, "goal": "核对周报"}
    second, release = await _working(app, fake_llm, text="核对周报吧", brief=other)
    snapshot = await rpc.call("brief.get", {})
    a, b = snapshot["briefs"]
    aid, bid = a["input_message_id"], b["input_message_id"]
    assert aid != bid and [a["goal"], b["goal"]] == [BRIEF["goal"], other["goal"]]
    assert snapshot == {"briefs": [a, b]} and _events(app)[-1] == {"session_id": "main", **snapshot}
    assert BRIEF["goal"] in app.briefs.text("main", aid) and other["goal"] not in app.briefs.handoff("main", aid)
    assert other["goal"] in app.briefs.handoff("main", bid) and BRIEF["goal"] not in app.briefs.text("main", bid)
    for params, code in [({}, "bad_request"), ({"input_message_id": "stale"}, "not_found")]:
        with pytest.raises(RpcError) as error:
            await rpc.call("brief.revise", {**params, "goal": "不该发送"})
        assert error.value.code == code
    assert not first.done() and not second.done()
    started, finish = asyncio.Event(), asyncio.Event()

    async def revised(messages):
        started.set()
        await finish.wait()

    fake_llm.hook = revised
    # 另一轮即使在等审批也不能截走这条修订。
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=app.agent.turns.holder("main").turn_id, turn={"input_id": bid}, allow=ALLOW_ALL)
    approval = app.sentinel.prepare_request(Tool("message.send", "", {}, None, approval="send"), {}, {}, ctx, "发送周报")
    try:
        ack = await asyncio.wait_for(rpc.call("brief.revise", {"input_message_id": aid, "goal": "改用 Atom"}), 5)
        await asyncio.wait_for(started.wait(), 5)
        assert (await first)["status"] == "cancelled" and not second.done()
        assert [r["approval_id"] for r in app.sentinel.pending_for("main")] == [approval]
        assert ack["delivery"] == "start" and not ack["queued"]
        sibling, replacement = (await rpc.call("brief.get", {}))["briefs"]
        assert sibling == b and replacement["input_message_id"] == ack["message_id"]
        assert replacement["goal"] == "改用 Atom" and replacement["by"] == "user"
        assert set(json.loads(app.db.kv_get("brief:main"))) == {bid, ack["message_id"]}
        assert _events(app)[-2]["briefs"] == [b] and _events(app)[-1]["briefs"] == [b, replacement]
        result = asyncio.create_task(app.agent.queue.result_of(ack["message_id"]))
        finish.set()
        await asyncio.wait_for(result, 5)
        assert await rpc.call("brief.get", {}) == {"briefs": [b]}
    finally:
        finish.set()
        release.set()
        await second
    assert await rpc.call("brief.get", {}) == {"briefs": []}
    assert app.db.kv_get("brief:main") is None


async def test_unanswered_question_cannot_leak_into_an_already_running_sibling(app, fake_llm, monkeypatch):
    monkeypatch.setattr(app.agent.turns, "limit", lambda sid: 2)
    first, finish = await _working(app, fake_llm, brief={**BRIEF, "question": "输出全文吗？"})
    started, release = asyncio.Event(), asyncio.Event()

    async def hold(messages):
        started.set()
        await release.wait()

    fake_llm.hook = hold
    second = asyncio.create_task(app.agent.run_turn("核对周报", session_id="main"))
    try:
        await asyncio.wait_for(started.wait(), 5)
        mid = app.agent.turns.active_slots("main")[1].input_message_id
        finish.set()
        assert (await first)["status"] == "done"
        assert app.briefs.handoff("main", mid) == ""
        assert app.briefs.text("main", mid) == "（无）"
    finally:
        release.set()
        await second
    assert "输出全文吗" in app.briefs.text("main", "next")


async def test_rejected_chat_intake_does_not_stop_the_original_turn(app, fake_llm, monkeypatch):
    from pam.chat import user_input

    async def reject(*args):
        raise RpcError("denied", "无权发送")

    first, finish = await _working(app, fake_llm)
    mid = _target(app)
    monkeypatch.setattr(user_input, "route_hybrid", reject)
    with pytest.raises(RpcError, match="无权发送"):
        await _rpc(app).call("brief.revise", {"input_message_id": mid, "goal": "只加 Atom"})
    assert not first.done() and _target(app) == mid
    finish.set()
    assert (await first)["status"] == "done"


async def test_session_delete_clears_brief(app):
    sid = app.session_store.new_session("side", title="t")
    app.briefs.write(sid, BRIEF, input_id="msg_side")
    await _rpc(app).call("session.delete", {"session_id": sid})
    assert app.db.kv_get(f"brief:{sid}") is None


async def test_subagent_gets_parent_brief(app, fake_llm):
    fake_llm.responder = lambda messages, role, tools: "核对完"
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    plain = await app.subagents.spawn(ctx, "先看路由", target_node_id=None)  # 还没有理解：任务原样
    await asyncio.wait_for(app.subagents.tasks[plain["agent_id"]], 5)
    assert "整体任务" not in app.session_store.history(plain["session_id"])[0]["content"]
    ctx.turn["input_id"] = "msg_parent"
    app.briefs.write("main", BRIEF, input_id="msg_parent")
    r = await app.subagents.spawn(ctx, "查 feed 校验器怎么跑", target_node_id=None)
    await asyncio.wait_for(app.subagents.tasks[r["agent_id"]], 5)
    first = app.session_store.history(r["session_id"])[0]["content"]
    assert first.startswith("[子任务]\n查 feed 校验器怎么跑") and "给博客加 RSS 订阅" in first and "不引入新依赖" in first and "最近 20 篇" in first
    assert app.db.one("SELECT task FROM subagents WHERE agent_id=?", (r["agent_id"],))["task"] == "查 feed 校验器怎么跑"  # 列表里的任务不带理解
    app.briefs.write("main", {**BRIEF, "status": "done"}, input_id="msg_parent")
    assert app.briefs.handoff("main", "msg_parent") == ""


async def test_brief_waiting_on_question_keeps_injecting(app, fake_llm):
    fake_llm.push(tool_call("brief", action="write", **BRIEF, question="要不要全文输出"), "要全文还是摘要？")
    await app.agent.run_turn("博客加个rss吧", session_id="main")
    assert "要不要全文输出" in app.briefs.text("main", "next")  # 还在等他回答：这件事没完


@pytest.mark.parametrize("own_child", [True, False])
async def test_brief_stays_until_delegated_work_returns(app, fake_llm, monkeypatch, own_child):
    """只有本轮派出的子任务还在执行，交回时才需要沿用本轮的理解。"""
    monkeypatch.setattr(app.agent.turns, "limit", lambda sid: 2)
    first, finish = await _working(app, fake_llm)
    mid = _target(app)
    app.briefs.write("main", BRIEF, input_id=mid, by="user")
    first_handle = app.agent.turns.holder("main")
    sibling = hold_turn(app.agent, "main", input_message_id="msg_b")
    gate = asyncio.Event()

    async def hook(messages):
        if any("[子任务]" in (m.get("content") or "") for m in messages):
            await gate.wait()

    fake_llm.hook = hook
    fake_llm.responder = lambda messages, role, tools: "核对完"
    parent = first_handle if own_child else sibling
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=parent.turn_id,
                      turn={"input_id": mid if own_child else "msg_b"}, allow=ALLOW_ALL)
    r = await app.subagents.spawn(ctx, "查 feed 校验器怎么跑", target_node_id=None)
    try:
        finish.set()
        assert (await first)["status"] == "done"
        assert not app.subagents.tasks[r["agent_id"]].done()
        if own_child:
            assert BRIEF["goal"] in app.briefs.text("main", "msg_handoff")
        else:
            assert app.briefs.text("main", "msg_c") == "（无）"
            assert app.db.kv_get("brief:main") is None
    finally:
        gate.set()
        await asyncio.wait_for(app.subagents.tasks[r["agent_id"]], 10)
        app.agent.turns.finish(sibling, "done")
    app.briefs.turn_ended("main", "msg_handoff", "done")
    assert app.db.kv_get("brief:main") is None


async def test_resumed_subagent_belongs_to_resuming_turn(app, fake_llm, monkeypatch):
    monkeypatch.setattr(app.agent.turns, "limit", lambda sid: 2)
    fake_llm.responder = lambda messages, role, tools: "核对完"
    first = hold_turn(app.agent, "main", input_message_id="msg_a")
    app.briefs.write("main", BRIEF, input_id="msg_a", by="user")
    ctx_a = ToolContext("main", origin=Origin.CHAT, turn_id=first.turn_id, turn={"input_id": "msg_a"}, allow=ALLOW_ALL)
    child = await app.subagents.spawn(ctx_a, "检查订阅源", target_node_id=None)
    aid = child["agent_id"]
    await app.subagents.tasks[aid]
    assert app.subagents.list("main")[0]["status"] == "succeeded"

    second = hold_turn(app.agent, "main", input_message_id="msg_b")
    ctx_b = ToolContext("main", origin=Origin.CHAT, turn_id=second.turn_id, turn={"input_id": "msg_b"}, allow=ALLOW_ALL)
    assert app.subagents.resume(ctx_b, aid, "另查周报")["status"] == "running"
    try:
        # 续跑尚未交回，A 收尾时不能把自己的目标留给 C。
        app.agent.turns.finish(first, "done")
        app.briefs.turn_ended("main", "msg_a", "done")
        assert app.briefs.text("main", "msg_c") == "（无）"
        assert app.briefs._delegated("main", "msg_b")
    finally:
        await app.subagents.tasks[aid]
        app.agent.turns.finish(second, "done")


async def _queued_revision(app, fake_llm, monkeypatch, rpc):
    first, _ = await _working(app, fake_llm)
    monkeypatch.setattr(app.agent.queue, "draining", lambda: True)
    ack = await rpc.call("brief.revise", {"input_message_id": _target(app), "goal": "只加 Atom"})
    assert (await first)["status"] == "cancelled" and ack["queued"]
    mid = ack["message_id"]
    assert "只加 Atom" in app.briefs.text("main", mid)
    return mid


async def test_edit_queued_revision_drops_pinned_goal_before_dequeue(app, fake_llm, monkeypatch):
    rpc = _rpc(app)
    with monkeypatch.context() as patch:
        mid = await _queued_revision(app, fake_llm, patch, rpc)
        await rpc.call("chat.queue.edit", {"message_id": mid, "text": "核对周报"})
        assert app.agent.queue.queued_row(mid)["text"] == "核对周报"
        assert app.db.kv_get("brief:main") is None
    fake_llm.calls.clear()
    await app.agent.queue.open("main")
    call = next(c for c in fake_llm.calls if c["role"] == "chat")
    assert "核对周报" in call["messages"][-1]["content"]
    assert "只加 Atom" not in _system(call)
    assert "这一版是他自己改过的，以它为准" not in _system(call)


@pytest.mark.parametrize("action", ["messages.delete", "chat.queue.to_side", "drop_pending", "drop", "forget"])
async def test_remove_queued_revision_clears_only_its_brief(app, fake_llm, monkeypatch, action):
    rpc = _rpc(app)
    mid = await _queued_revision(app, fake_llm, monkeypatch, rpc)
    sibling = hold_turn(app.agent, "main", input_message_id="msg_b")
    try:
        app.briefs.write("main", BRIEF, input_id="msg_b")
        if action == "drop_pending":
            assert app.agent.queue.drop_pending(["main"]) == 1
        elif action == "drop":
            assert app.agent.queue.drop(ids=[mid]) == 1
        elif action == "forget":
            from pam.mem import forget_run

            reports = forget_run.run(app, forget_run.ForgetScope(fence=frozenset([mid])))
            assert not forget_run.failed(reports)
        else:
            await rpc.call(action, {"message_id": mid})
        assert mid not in app.agent.queue.waiting_ids("main")
        assert set(json.loads(app.db.kv_get("brief:main"))) == {"msg_b"}
    finally:
        app.agent.turns.finish(sibling, "done")


@pytest.mark.parametrize("during_setup", [False, True])
async def test_cancel_dequeued_revision_before_model_starts(app, fake_llm, monkeypatch, during_setup):
    from pam.turn import venue

    with monkeypatch.context() as patch:
        mid = await _queued_revision(app, fake_llm, patch, _rpc(app))
    starting = asyncio.Event()

    async def wait_for_device(app):
        starting.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(venue, "decide", wait_for_device)
    task = app.agent.queue.open("main")
    if during_setup:
        await asyncio.wait_for(starting.wait(), 5)
    assert app.agent.cancel("main")
    with pytest.raises(asyncio.CancelledError):
        await task
    assert mid not in app.agent.queue.waiting_ids("main")
    assert app.db.kv_get("brief:main") is None


async def test_revise_busy_leaves_nothing_saved(app, fake_llm, monkeypatch):
    """G-D10-13：停不下来回 busy 时，改过的理解不留在库里（不出现已存未发）"""
    from pam.turn import brief as brief_mod

    rpc = _rpc(app)
    turn, go = await _working(app, fake_llm)
    before = app.db.kv_get("brief:main")
    monkeypatch.setattr(app.agent.queue, "preempt_handle", lambda handle, **kw: True)  # 这一轮停不下来
    monkeypatch.setattr(brief_mod, "_pol", lambda k, d: 2 if k == "revise.wait_steps" else d)
    with pytest.raises(RpcError) as e:
        await rpc.call("brief.revise", {"input_message_id": _target(app), "goal": "只加 Atom"})
    assert e.value.code == "busy"
    assert app.db.kv_get("brief:main") == before and "只加 Atom" not in app.briefs.text("main", _target(app))
    go.set()
    await turn


async def test_revise_send_failure_rolls_back(app, fake_llm, monkeypatch):
    rpc = _rpc(app)
    first, _ = await _working(app, fake_llm)
    write = app.briefs.write

    def boom(*args, **kwargs):
        write(*args, **kwargs)
        raise RpcError("bad_request", "发不出去")

    monkeypatch.setattr(app.briefs, "write", boom)
    with pytest.raises(RpcError, match="发不出去"):
        await rpc.call("brief.revise", {"input_message_id": _target(app), "goal": "只加 Atom"})
    assert (await first)["status"] == "cancelled"
    assert app.db.kv_get("brief:main") is None
    assert not app.db.one("SELECT 1 FROM messages WHERE role='user' AND content LIKE '%只加 Atom%'")
    assert not app.agent.queue.waiting_ids("main")


async def test_model_cannot_overwrite_user_version_in_same_turn(app, fake_llm):
    """G-D10-14：按他改的理解重来的那一轮，模型再 brief.write 不能盖掉他的版本；只能标做完"""
    rpc = _rpc(app)
    first, _ = await _working(app, fake_llm)
    fake_llm.push(tool_call("brief", action="write", **{**BRIEF, "goal": "模型自己的理解"}), "好。")
    r = await rpc.call("brief.revise", {"input_message_id": _target(app), "goal": "只加 Atom"})
    for _ in range(200):
        if not app.agent.busy("main"):
            break
        await asyncio.sleep(0.02)
    tool_msgs = [m for m in fake_llm.calls[-1]["messages"] if m.get("role") == "tool"]
    assert "他刚在卡上改过" in tool_msgs[-1]["content"]
    assert (await first)["status"] == "cancelled"
    [b] = _events(app)[-2]["briefs"]
    assert b["goal"] == "只加 Atom" and b["by"] == "user" and b["input_message_id"] == r["message_id"]


async def test_revise_interrupts_only_this_round(app, fake_llm):
    """T-148：「打断」只停这一轮：不写停止汇报，派出去的子任务照跑"""
    rpc = _rpc(app)
    sub_gate, gate = asyncio.Event(), asyncio.Event()

    async def hook(messages):
        if any("[子任务]" in (m.get("content") or "") for m in messages):
            await sub_gate.wait()
        elif not gate.is_set() and any(m.get("role") == "tool" for m in messages):
            gate.set()  # 这一轮已经做完一步（有这一步时按停止会写「已停止。停下之前做了…」）
            await asyncio.sleep(30)

    fake_llm.hook = hook
    fake_llm.responder = lambda messages, role, tools: "好"
    sub = await app.subagents.spawn(ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "查 feed 校验器怎么跑", target_node_id=None)
    fake_llm.push(tool_call("brief", action="write", **BRIEF))
    first = asyncio.ensure_future(app.agent.run_turn("做吧", session_id="main"))
    await asyncio.wait_for(gate.wait(), 5)
    await asyncio.wait_for(rpc.call("brief.revise", {"input_message_id": _target(app), "goal": "只加 Atom"}), 15)
    assert (await first)["status"] == "cancelled"
    assert not app.subagents.tasks[sub["agent_id"]].done()  # 交出去的不动
    said = [m["content"] or "" for m in app.session_store.history("main") if m["role"] == "assistant"]
    assert not any("已停止" in s or "停下" in s for s in said)  # 不写停止汇报
    sub_gate.set()
    await asyncio.wait_for(app.subagents.tasks[sub["agent_id"]], 10)
