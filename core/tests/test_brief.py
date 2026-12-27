# 任务理解（docs/design/intent.md）：brief.write 存取、注入、事件，原话不被改写；brief.get / revise；派子 agent 时带上理解。
# 端上那条只在这件事正在做的回合里显示：回合结束（做完、被停下、出错）brief.get 回 null 并发 brief.updated{brief:null}。
# 用法：cd core && uv run pytest tests/test_brief.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json

import pytest

from pam import prompts
from pam.store.events import BRIEF_UPDATED
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError

from conftest import tool_call, prompt_of

BRIEF = {"kind": "dev", "goal": "给博客加 RSS 订阅", "deliverables": ["/rss.xml 路由"], "acceptance": ["pytest 通过", "feed 校验器无报错"],
         "constraints": ["不引入新依赖"], "assumptions": [{"item": "条目数", "default": "最近 20 篇"}]}


def _rpc(app):
    return Rpc(app, lambda c: asyncio.ensure_future(c))


def _events(app):
    return [json.loads(r["payload"]) for r in app.db.all("SELECT payload FROM events WHERE type=? ORDER BY seq", (BRIEF_UPDATED,))]


def _system(call) -> str:
    return prompt_of(call["messages"])


async def _working(app, fake_llm, text="博客加个rss吧", sid="main", fail=False):
    """起一轮并停在「理解已写下、活还没干完」（模型拿到 brief.write 的结果后卡在下一次调用上）。返回 (回合, 放行)；fail：放行后这次调用报错。"""
    wrote, go = asyncio.Event(), asyncio.Event()

    async def hook(messages):
        if not go.is_set() and any(m.get("role") == "tool" for m in messages):
            wrote.set()
            await go.wait()
            if fail:
                raise RuntimeError("模型调用失败")

    fake_llm.hook = hook
    fake_llm.push(tool_call("brief", action="write", **BRIEF), "做完了，文件在这。")
    turn = asyncio.ensure_future(app.agent.run_turn(text, session_id=sid))
    await asyncio.wait_for(wrote.wait(), 5)
    return turn, go


async def test_write_in_turn_keeps_original_and_stops_injecting_after_done(app, fake_llm):
    fake_llm.push(tool_call("brief", action="write", **BRIEF), "先看一下路由。")
    original = "博客加个rss吧，别装新包"
    await app.agent.run_turn(original, session_id="main")
    b = app.briefs.get("main")
    assert b["goal"] == "给博客加 RSS 订阅" and b["by"] == "familiar" and b["revision"] == 1
    assert b["input_message_id"]  # 记下是哪条输入
    users = [m for m in app.db.all("SELECT content, meta FROM messages WHERE session_id='main' AND role='user'") if "hidden" not in (m["meta"] or "")]
    assert [m["content"] for m in users] == [original]  # 原话原样入库，不被改写
    evs = _events(app)
    assert evs[0]["session_id"] == "main" and evs[0]["brief"]["assumptions"] == [{"item": "条目数", "default": "最近 20 篇"}]
    assert evs[-1] == {"session_id": "main", "brief": None}  # 回合结束：条收起（模型没写 status=done 也一样）
    assert app.briefs.get("main")["status"] == "done"  # 这一轮做完了：这件事结束，后面的回合不再注入（G-D10-12）
    await app.agent.run_turn("好了吗", session_id="main")
    sysmsg = _system(fake_llm.calls[-1])
    assert "给博客加 RSS 订阅" not in sysmsg and "先写下你理解成了什么" in sysmsg


async def test_done_hides_and_stops_injecting(app, fake_llm):
    app.briefs.write("main", BRIEF)
    fake_llm.push(tool_call("brief", action="write", **{**BRIEF, "status": "done"}), "做完了。")
    await app.agent.run_turn("交付吧", session_id="main")
    assert app.briefs.shown("main") is None and all(e["brief"] is None for e in _events(app))
    assert app.briefs.text("main") == "（无）"


@pytest.mark.parametrize("bad, msg", [({"goal": " "}, "goal"), ({"goal": "x", "kind": "plan"}, "kind"),
                                      ({"goal": "x", "acceptance": [str(i) for i in range(9)]}, "最多"), ({"goal": "x", "status": "paused"}, "status")])
async def test_write_validation_goes_back_to_model(app, fake_llm, bad, msg):
    fake_llm.push(tool_call("brief", action="write", **bad), "好")
    await app.agent.run_turn("做个东西", session_id="main")
    tool_msgs = [m for m in fake_llm.calls[-1]["messages"] if m.get("role") == "tool"]
    assert msg in tool_msgs[-1]["content"] and app.briefs.get("main") is None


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
    assert await rpc.call("brief.get", {}) == {"brief": None}
    turn, go = await _working(app, fake_llm, fail=end == "error")
    got = (await rpc.call("brief.get", {"session_id": "main"}))["brief"]
    assert got["goal"] == BRIEF["goal"] and not {"status", "hidden", "input_message_id"} & set(got)
    assert _events(app)[-1]["brief"]["goal"] == BRIEF["goal"]
    if end == "cancelled":
        assert app.agent.cancel("main")
    go.set()
    assert (await turn)["status"] == end
    assert await rpc.call("brief.get", {}) == {"brief": None}  # 模型没写 status=done：回合结束照样不显示
    assert _events(app)[-1] == {"session_id": "main", "brief": None}
    if end == "error":  # 出错多半要重试：理解留着
        assert app.briefs.get("main")["status"] == "active" and "给博客加 RSS 订阅" in app.briefs.text("main")
    else:  # 做完、被他停下：这件事结束，不再注入
        assert app.briefs.get("main")["status"] == "done" and app.briefs.text("main") == "（无）"


async def test_next_message_does_not_show_previous_brief(app, fake_llm):
    """他说了下一句、新的理解还没写出来：上一件事的理解不显示（库里以前留下的 active 记录也一样，不用清库）。"""
    rpc = _rpc(app)
    app.db.kv_set("brief:main", json.dumps({**BRIEF, "status": "active", "revision": 3, "updated_at": 1, "by": "familiar", "input_message_id": "msg_old"}))
    assert await rpc.call("brief.get", {}) == {"brief": None}
    seen, go = asyncio.Event(), asyncio.Event()

    async def hook(messages):
        seen.set()
        await go.wait()

    fake_llm.hook = hook
    turn = asyncio.ensure_future(app.agent.run_turn("顺便问下，明天下雨吗", session_id="main"))
    await asyncio.wait_for(seen.wait(), 5)
    assert app.agent.busy("main") and await rpc.call("brief.get", {}) == {"brief": None}
    assert "给博客加 RSS 订阅" in _system(fake_llm.calls[-1])  # 照样注入：他接着改原来那件事时不用重讲
    go.set()
    await turn
    assert _events(app) == []  # 这一轮没写理解：端上什么都没收到


async def test_hidden_turn_does_not_show(app, fake_llm):
    """隐藏的续跑回合不亮工作状态，条也不亮（同 agent.status）。"""
    fake_llm.push(tool_call("brief", action="write", **BRIEF), "接着做完了。")
    await app.agent.run_turn("（续跑提示）", session_id="main", origin="todo", hidden_input=True, buffered=True)
    assert app.briefs.get("main")["goal"] == BRIEF["goal"] and all(e["brief"] is None for e in _events(app))


async def test_get(app, fake_llm):
    rpc = _rpc(app)
    turn, go = await _working(app, fake_llm)
    assert (await rpc.call("brief.get", {}))["brief"]["goal"] == BRIEF["goal"]
    assert "给博客加 RSS 订阅" in app.briefs.text("main")
    with pytest.raises(RpcError) as e:
        await rpc.call("brief.get", {"session_id": "nope"})
    assert e.value.code == "not_found"
    go.set()
    await turn


async def test_revise_sends_visible_user_message_and_marks_user_version(app, fake_llm):
    rpc = _rpc(app)
    with pytest.raises(RpcError) as e:
        await rpc.call("brief.revise", {"goal": "x"})
    assert e.value.code == "not_found"
    app.briefs.write("main", BRIEF)
    fake_llm.push("按新的来。")
    n = len(_events(app))
    r = await rpc.call("brief.revise", {"assumptions": [{"item": "条目数", "default": "全部文章"}], "note": "标题用中文"})
    assert r["session_id"] == "main" and r["message_id"]
    for _ in range(100):
        if not app.agent.busy("main"):
            break
        await asyncio.sleep(0.02)
    b = app.briefs.get("main")
    assert b["by"] == "user" and b["goal"] == BRIEF["goal"] and b["assumptions"] == [{"item": "条目数", "default": "全部文章"}]
    assert b["input_message_id"] == r["message_id"]
    # 条跟着重来的这一轮：存下时旧的不显示，新一轮开工亮起来（按他改的），回合结束收起
    assert [e["brief"] and e["brief"]["by"] for e in _events(app)[n:]] == [None, "user", None]
    msg = app.db.one("SELECT content FROM messages WHERE message_id=?", (r["message_id"],))["content"]
    assert msg.startswith("按这个理解重新来：") and "条目数：全部文章" in msg and "补充：标题用中文" in msg
    assert r["user_text"] == msg
    assert "他自己改过" in _system(fake_llm.calls[-1])


async def test_revise_stops_running_turn_first(app, fake_llm):
    rpc = _rpc(app)
    app.briefs.write("main", BRIEF)
    gate = asyncio.Event()

    async def hook(messages):
        if not gate.is_set():
            gate.set()
            await asyncio.sleep(30)  # 第一轮卡在模型调用上，等 revise 来停

    fake_llm.hook = hook
    first = asyncio.ensure_future(app.agent.run_turn("做吧", session_id="main"))
    await asyncio.wait_for(gate.wait(), 5)
    assert app.agent.busy("main")
    r = await asyncio.wait_for(rpc.call("brief.revise", {"goal": "只加 Atom，不要 RSS"}), 15)
    assert (await first)["status"] == "cancelled"
    for _ in range(100):
        if app.db.one("SELECT 1 FROM messages WHERE message_id=?", (r["message_id"],)):
            break
        await asyncio.sleep(0.02)
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", (r["message_id"],))["content"].startswith("按这个理解重新来：\n目的：只加 Atom")


async def test_session_delete_clears_brief(app):
    sid = app.session_store.new_session("side", title="t")
    app.briefs.write(sid, BRIEF)
    await _rpc(app).call("session.delete", {"session_id": sid})
    assert app.db.kv_get(f"brief:{sid}") is None


async def test_subagent_gets_parent_brief(app, fake_llm):
    from pam.base.tool_api import ToolContext

    fake_llm.responder = lambda messages, role, tools: "核对完"
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    plain = await app.subagents.spawn(ctx, "先看路由", target_node_id=None)  # 还没有理解：任务原样
    await asyncio.wait_for(app.subagents.tasks[plain["agent_id"]], 5)
    assert "整体任务" not in app.session_store.history(plain["session_id"])[0]["content"]
    app.briefs.write("main", BRIEF)
    r = await app.subagents.spawn(ctx, "查 feed 校验器怎么跑", target_node_id=None)
    await asyncio.wait_for(app.subagents.tasks[r["agent_id"]], 5)
    first = app.session_store.history(r["session_id"])[0]["content"]
    assert first.startswith("[子任务]\n查 feed 校验器怎么跑") and "给博客加 RSS 订阅" in first and "不引入新依赖" in first and "最近 20 篇" in first
    assert app.db.one("SELECT task FROM subagents WHERE agent_id=?", (r["agent_id"],))["task"] == "查 feed 校验器怎么跑"  # 列表里的任务不带理解
    app.briefs.write("main", {**BRIEF, "status": "done"})
    assert app.briefs.handoff("main") == ""


async def test_brief_waiting_on_question_keeps_injecting(app, fake_llm):
    fake_llm.push(tool_call("brief", action="write", **BRIEF, question="要不要全文输出"), "要全文还是摘要？")
    await app.agent.run_turn("博客加个rss吧", session_id="main")
    assert app.briefs.get("main")["status"] == "active"  # 还在等他回答：这件事没完


async def test_brief_stays_until_delegated_work_returns(app, fake_llm):
    """派出去的子任务没回来：这件事没完，交回那一轮照样读到理解（交回时按它取舍）；交回那一轮结束才算完"""
    from pam.base.tool_api import ToolContext

    gate = asyncio.Event()

    async def hook(messages):
        if any("[子任务]" in (m.get("content") or "") for m in messages):
            await gate.wait()

    fake_llm.hook = hook
    fake_llm.responder = lambda messages, role, tools: "核对完"
    app.briefs.write("main", BRIEF, input_id="msg_x")
    r = await app.subagents.spawn(ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "查 feed 校验器怎么跑", target_node_id=None)
    app.briefs.turn_ended("main", ["msg_x"], "done")
    assert app.briefs.get("main")["status"] == "active" and app.briefs.get("main")["delegated"]
    gate.set()
    await asyncio.wait_for(app.subagents.tasks[r["agent_id"]], 10)
    app.briefs.turn_ended("main", ["msg_handoff"], "done")
    assert app.briefs.get("main")["status"] == "done"


async def test_revise_busy_leaves_nothing_saved(app, fake_llm, monkeypatch):
    """G-D10-13：停不下来回 busy 时，改过的理解不留在库里（不出现已存未发）"""
    from pam.turn import brief as brief_mod

    rpc = _rpc(app)
    turn, go = await _working(app, fake_llm)
    before = app.db.kv_get("brief:main")
    monkeypatch.setattr(app.agent, "cancel", lambda sid, **kw: None)  # 这一轮停不下来
    monkeypatch.setattr(brief_mod, "_pol", lambda k, d: 2 if k == "revise.wait_steps" else d)
    with pytest.raises(RpcError) as e:
        await rpc.call("brief.revise", {"goal": "只加 Atom"})
    assert e.value.code == "busy"
    assert app.db.kv_get("brief:main") == before and "只加 Atom" not in app.briefs.text("main")
    go.set()
    await turn


async def test_revise_send_failure_rolls_back(app, fake_llm, monkeypatch):
    rpc = _rpc(app)
    app.briefs.write("main", BRIEF)
    before = app.db.kv_get("brief:main")

    async def boom(p, conn):
        raise RpcError("bad_request", "发不出去")

    import dataclasses

    monkeypatch.setitem(rpc._table._routes, "chat.stream", dataclasses.replace(rpc.route("chat.stream"), fn=boom))  # 简报直调 chat.stream 的处理函数（rpc.route(名).fn）
    rpc._table._cache.pop("chat.stream", None)
    with pytest.raises(RpcError):
        await rpc.call("brief.revise", {"goal": "只加 Atom"})
    assert app.db.kv_get("brief:main") == before


async def test_model_cannot_overwrite_user_version_in_same_turn(app, fake_llm):
    """G-D10-14：按他改的理解重来的那一轮，模型再 brief.write 不能盖掉他的版本；只能标做完"""
    rpc = _rpc(app)
    app.briefs.write("main", BRIEF)
    fake_llm.push(tool_call("brief", action="write", **{**BRIEF, "goal": "模型自己的理解"}), "好。")
    r = await rpc.call("brief.revise", {"goal": "只加 Atom"})
    for _ in range(200):
        if not app.agent.busy("main"):
            break
        await asyncio.sleep(0.02)
    tool_msgs = [m for m in fake_llm.calls[-1]["messages"] if m.get("role") == "tool"]
    assert "他刚在卡上改过" in tool_msgs[-1]["content"]
    b = app.briefs.get("main")
    assert b["goal"] == "只加 Atom" and b["by"] == "user" and b["input_message_id"] == r["message_id"]


async def test_revise_interrupts_only_this_round(app, fake_llm):
    """T-148：「打断」只停这一轮：不写停止汇报，派出去的子任务照跑"""
    from pam.base.tool_api import ToolContext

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
    await asyncio.wait_for(rpc.call("brief.revise", {"goal": "只加 Atom"}), 15)
    assert (await first)["status"] == "cancelled"
    assert not app.subagents.tasks[sub["agent_id"]].done()  # 交出去的不动
    said = [m["content"] or "" for m in app.session_store.history("main") if m["role"] == "assistant"]
    assert not any("已停止" in s or "停下" in s for s in said)  # 不写停止汇报
    sub_gate.set()
    await asyncio.wait_for(app.subagents.tasks[sub["agent_id"]], 10)
