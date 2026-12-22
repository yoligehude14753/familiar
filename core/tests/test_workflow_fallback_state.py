# Verify workflow fallback preserves research state and the remaining tool budget.
# Run: pytest -q tests/test_workflow_fallback_state.py
# Requires the standard Core app and fake_llm fixtures.
from conftest import finish, schema_names, tool_call
from pam.jobs.pipeline import Workflow, obj


async def test_fallback_continues_research_and_reuses_completed_request(app, fake_llm, monkeypatch):
    app.cfg.fallback = ["fallback-model"]
    request = tool_call("memory__search", queries=["上海"])
    fake_llm.push(request, finish(n="invalid"), finish(n="invalid"), request,
                  tool_call("memory__search", queries=["杭州"]), finish(n=2))
    original_chat = fake_llm.chat
    original_execute = app.tools.execute
    executions = []
    fallback_context = []

    async def chat(*args, **kwargs):
        result = await original_chat(*args, **kwargs)
        number = len(fake_llm.calls)
        if number in (1, 4):
            result.request_id = "same-completed-request"
            result.tool_calls[0].id = "same-call"
        if number == 4:
            fallback_context.extend(args[0])
            assert "memory.search" in schema_names(kwargs["tools"])
        return result

    async def execute(call_id, name, args, ctx, mid):
        executions.append(args["queries"])
        return await original_execute(call_id, name, args, ctx, mid)

    monkeypatch.setattr(fake_llm, "chat", chat)
    monkeypatch.setattr(app.tools, "execute", execute)
    wf = Workflow(app, "fallback_state")
    result = await wf.model("find", role="chat", task="查记忆", schema=obj({"n": {"type": "integer"}}),
                            tools=["memory.search"], max_tool_rounds=3)
    assert result == {"n": 2}
    assert executions == [["上海"], ["杭州"]]
    assert any(message["role"] == "tool" for message in fallback_context)
    assert "memory.search" not in schema_names(fake_llm.calls[-1]["tools"] or [])
    wf.end("ok")


async def test_fallback_cannot_reset_exhausted_research_budget(app, fake_llm):
    app.cfg.fallback = ["fallback-model"]
    fake_llm.push(tool_call("memory__search", queries=["上海"]),
                  finish(n="invalid"), finish(n="invalid"), finish(n=1))
    wf = Workflow(app, "fallback_budget")
    result = await wf.model("find", role="chat", task="查记忆", schema=obj({"n": {"type": "integer"}}),
                            tools=["memory.search"], max_tool_rounds=1)
    assert result == {"n": 1}
    assert "memory.search" not in schema_names(fake_llm.calls[-1]["tools"] or [])
    assert any(message["role"] == "tool" for message in fake_llm.calls[-1]["messages"])
    wf.end("ok")


async def test_fallback_keeps_tool_gate_and_stops_remaining_tools_on_cancel(app, fake_llm, monkeypatch):
    import asyncio
    import pytest

    app.cfg.fallback = ["fallback-model"]
    fake_llm.push(tool_call("memory__search", queries=["denied"]),
                  finish(n="invalid"), finish(n="invalid"),
                  {"tool_calls": [("memory__search", {"queries": ["allowed"]}),
                                  ("memory__search", {"queries": ["must-not-run"]})]})
    gates = []
    executions = []
    original_execute = app.tools.execute

    def gate(name, args):
        gates.append(args["queries"])
        return "not allowed" if args["queries"] == ["denied"] else None

    async def execute(call_id, name, args, ctx, mid):
        result = await original_execute(call_id, name, args, ctx, mid)
        executions.append(args["queries"])
        asyncio.current_task().cancel()
        return result

    monkeypatch.setattr(app.tools, "execute", execute)
    wf = Workflow(app, "fallback_cancel")
    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(wf.model("find", role="chat", task="查记忆",
                                          schema=obj({"n": {"type": "integer"}}),
                                          tools=["memory.search"], max_tool_rounds=2, tool_gate=gate))
    assert gates == [["denied"], ["allowed"]]
    assert executions == [["allowed"]]
    wf.fail("cancelled")
