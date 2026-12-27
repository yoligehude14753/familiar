# S1 基座回归：按组加载、逐动作开关、旧名执行、子 agent 后台交回与补指示。
# 跑：cd core && uv run pytest tests/test_s1_harness.py
# FakeLLM + 临时 App，无网络和真实模型调用。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json

from pam.base.turn_context import CURRENT_SESSION
from pam.base.tool_api import ToolContext
from conftest import agent_tasks
from _switches import tracking_on


def schemas(app, ctx):
    return {s["function"]["name"]: s["function"] for s in app.tools.openai_schemas(
        audience=ctx.audience, depth=ctx.depth, app=app, ctx=ctx, lazy=True)}


async def test_lazy_group_loads_next_step_and_survives_turn(app, monkeypatch):
    tracking_on(monkeypatch)  # tracking 工具跟追踪开关下发（默认关）：这里借它演示按需加载
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    before = schemas(app, ctx)
    assert {"file", "exec", "tool_search", "context", "device", "memory"} <= before.keys()
    # todo、subagent 等六个用得很少的在聊天里改成按需（policies/tools.toml deferred_chat）：不常驻，在 tool_search 的说明里露一句话
    assert not {"todo", "subagent"} & before.keys() and "todo：" in before["tool_search"]["description"] and "subagent：" in before["tool_search"]["description"]
    # 0.3.9.5 起 cron、artifact 组常驻（policies/tools.toml [loading]）；goal 组跟着常驻（建目标 / 开 loop 和 cron 是同一层的选择），懒加载的例子用 tracking 组
    assert {"cron", "artifact", "goal"} <= before.keys() and "tracking" not in before
    assert "loop_start" in before["goal"]["parameters"]["properties"]["action"]["enum"]
    assert "tracking：" in before["tool_search"]["description"] and "goal：" not in before["tool_search"]["description"]
    load = await app.tool_executor.exec_tool("load", "tool_search", {"action": "load", "groups": ["tracking"]}, ctx, "msg")
    assert load["status"] == "ok"
    after = schemas(app, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL))
    assert "tracking" in after and "create" in after["tracking"]["parameters"]["properties"]["action"]["enum"]
    # 别的会话不继承加载状态；关闭模块/动作后，已加载的组也不能绕过开关。
    other = app.session_store.new_session()
    assert "tracking" not in schemas(app, ToolContext(other, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL))
    app.modules.set_tool("tracking.add_entry", False)
    assert "add_entry" not in schemas(app, ctx)["tracking"]["parameters"]["properties"]["action"]["enum"]
    app.modules.set_tool("goal.dismiss_lead", False)
    assert "dismiss_lead" not in schemas(app, ctx)["goal"]["parameters"]["properties"]["action"]["enum"]


async def test_wire_name_executes_and_cannot_bypass_switch(app):
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    app.ws.write("note.txt", "已核实的内容")
    out = await app.tool_executor.exec_tool("read", "file__read", {"path": "note.txt"}, ctx, "msg")
    assert out["name"] == "file.read" and out["status"] == "ok"
    assert "已核实的内容" in json.loads(out["content"])["content"]
    app.modules.set_tool("file.read", False)
    denied = await app.tool_executor.exec_tool("blocked", "file.read", {"path": "note.txt"}, ctx, "msg")
    assert denied["status"] == "error" and app.tools.get("file.read") is None
    assert app.tools.get("file.write") is not None


async def test_missing_action_parameters_do_not_reach_handler(app):
    out = await app.tool_executor.exec_tool("missing", "file", {"action": "write", "path": "x.txt"}, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "msg")
    assert out["status"] == "error" and "content" in json.loads(out["content"])["error"]
    assert not app.ws.path("x.txt").exists()


async def test_researcher_schema_and_execution_match(app):
    from pam.tools.subagent.subagents import allow_of

    ctx = ToolContext("main", depth=1, audience="subagent", agent_type="researcher", allow=allow_of("researcher"), origin=Origin.CHAT, turn_id=NO_TURN)
    ss = schemas(app, ctx)
    assert ss["file"]["parameters"]["properties"]["action"]["enum"] == ["read"]
    assert "exec" not in ss and "subagent" not in ss
    out = await app.tool_executor.exec_tool("blocked", "file", {"action": "write", "path": "x.txt", "content": "no"}, ctx, "msg")
    assert out["status"] == "error" and not app.ws.path("x.txt").exists()
    sid = app.session_store.new_session("subagent", depth=1, context={"agent_type": "researcher"})
    system = app.agent.prompt.build_system(sid, "查资料", None)
    assert "researcher 类型" in system and "file.read" in system


def test_spawn_depth_and_audience(app):
    leaf = schemas(app, ToolContext("main", depth=2, audience="subagent", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL))
    assert "spawn" not in leaf["subagent"]["parameters"]["properties"]["action"]["enum"]
    for audience in ("worker", "delivery"):
        assert "subagent" not in schemas(app, ToolContext("main", audience=audience, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL))


async def test_parent_returns_before_child_then_receives_handoff(app, fake_llm):
    started, release = asyncio.Event(), asyncio.Event()
    root_calls = 0

    async def hook(messages):
        if app.session_store.session(CURRENT_SESSION.get())["kind"] == "subagent":
            started.set()
            await release.wait()

    def respond(messages, role, tools):
        nonlocal root_calls
        if role == "subagent":
            return "资料已核对：42。"
        root_calls += 1
        if root_calls == 1:
            return {"tool_calls": [("subagent", {"action": "spawn", "task": "读取已给的资料"})]}
        return "已派出资料核对任务。" if root_calls == 2 else "核对完成，结果是 42。"

    fake_llm.hook, fake_llm.responder = hook, respond
    turn = await asyncio.wait_for(app.agent.run_turn("派出资料核对任务", session_id="main"), 5)
    await asyncio.wait_for(started.wait(), 1)
    row = app.subagents.list("main")[0]
    assert turn["status"] == "done" and row["status"] == "running" and not release.is_set()
    assert not app.agent.busy("main")
    # 主会话空闲时结果会自行开 handoff 回合，模型不用轮询。
    release.set()
    await asyncio.wait_for(app.subagents.tasks[row["agent_id"]], 5)
    if agent_tasks():
        await asyncio.wait_for(asyncio.gather(*list(agent_tasks())), 5)
    row = app.subagents.list("main")[0]
    assert row["status"] == "succeeded" and row["delivered"] == 1
    assert any("结果是 42" in r["content"] for r in app.session_store.history("main"))


async def test_send_arriving_during_final_step_resumes_same_child(app, fake_llm):
    started, release = asyncio.Event(), asyncio.Event()
    app.agent.recovery.handoff_ready = lambda sid: None  # 本测试只观察子任务，不启动父回合消耗假模型队列。

    async def hook(messages):
        if "[子任务]" in str(messages[-1]["content"]):
            started.set()
            await release.wait()

    fake_llm.hook = hook
    fake_llm.responder = lambda messages, role, tools: "补充已处理" if "[补充指示]" in str(messages[-1]["content"]) else "初稿"
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    spawned = await app.subagents.spawn(ctx, "整理已有资料", target_node_id=None)
    aid = spawned["agent_id"]
    await asyncio.wait_for(started.wait(), 2)
    sent = app.subagents.send(ctx, aid, "补上第二项")
    assert sent["status"] == "running"
    release.set()
    await asyncio.wait_for(app.subagents.tasks[aid], 5)
    row = app.subagents.list("main")[0]
    assert row["session_id"] == spawned["session_id"] and row["result"] == "补充已处理"
    assert any("补上第二项" in r["content"] for r in app.session_store.history(row["session_id"]))
    resumed = app.subagents.resume(ctx, aid, "再核对一遍")
    assert resumed["status"] == "running"
    await asyncio.wait_for(app.subagents.tasks[aid], 5)
    assert app.subagents.list("main")[0]["session_id"] == spawned["session_id"]


def test_web_fetch_budget_keys_include_action_and_page_arguments(app):
    from pam.turn.turn_tools import canon_args

    first = {"url": "https://example.com/path/#top", "action": "open", "offset": 0, "page": 1, "ref": "r1", "max_chars": 100}
    normalized = {**first, "url": "https://example.com/path", "max_chars": 9000}
    assert canon_args("web_fetch.open", first) == canon_args("web_fetch.open", normalized)
    for key, value in (("offset", 20), ("page", 2), ("ref", "r2")):
        changed = {**first, key: value}
        assert canon_args("web_fetch.open", first) != canon_args("web_fetch.open", changed)

    find = {"url": "https://example.com/path/", "action": "find", "offset": 10, "pattern": "captcha", "quote": "select images"}
    assert canon_args("web_fetch.find", find) != canon_args("web_fetch.find", {**find, "pattern": "login"})
    assert canon_args("web_fetch.cite", find) != canon_args("web_fetch.cite", {**find, "quote": "another passage"})
    assert all(app.tools.trait(n, "read_only") for n in ("web_fetch.find", "web_fetch.cite"))


async def test_close_stops_child_without_delivery(app, fake_llm):
    started = asyncio.Event()

    async def hook(messages):
        started.set()
        await asyncio.Event().wait()

    fake_llm.hook = hook
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    row = await app.subagents.spawn(ctx, "等待取消", target_node_id=None)
    aid = row["agent_id"]
    await asyncio.wait_for(started.wait(), 2)
    assert "error" in app.subagents.close(ToolContext(app.session_store.new_session(), origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), aid)
    closed = app.subagents.close(ctx, aid, "用户取消")
    await asyncio.wait_for(asyncio.gather(app.subagents.tasks[aid], return_exceptions=True), 3)
    assert closed["status"] == "cancelled" and not app.subagents.undelivered("main")
    assert app.subagents.list("main")[0]["delivered"] == 1
