# 公共驱动与会话、作业真实入口的回归（pytest tests/test_loop_contract_hooks.py）。
from __future__ import annotations

from typing import Any

import pytest

from pam.base.loop_contract import (
    SESSION_OWNER,
    WORKFLOW_OWNER,
    CompletedToolLedger,
    LoopContext,
    LoopSignal,
    StepPlan,
    ToolCallRef,
    ToolResult,
    never_cancelled,
    preflight,
    run_loop,
)


# ---------------------------------------------------------------------------
# 测试用存根
# ---------------------------------------------------------------------------


class _TraceHooks:
    """每步记一条 trace，外部通过 accept_sequence 控制流转信号。"""

    def __init__(
        self,
        *,
        accept_sequence: list[Any] | None = None,
        after_tools_sequence: list[LoopSignal] | None = None,
    ) -> None:
        self.trace: list[str] = []
        self._accept_seq = list(accept_sequence or [LoopSignal.DONE])
        self._after_seq = list(after_tools_sequence or [])

    async def before_step(self, ctx: LoopContext) -> LoopSignal:
        self.trace.append(f"before_step:{ctx.step_index}")
        return LoopSignal.CONTINUE

    async def prepare(self, ctx: LoopContext) -> StepPlan:
        self.trace.append(f"prepare:{ctx.step_index}")
        return StepPlan(messages=[], tools=[], budget_remaining=ctx.budget_remaining, context_refs={})

    async def request(self, ctx: LoopContext, plan: StepPlan) -> Any:
        self.trace.append(f"request:{ctx.step_index}")
        return {}

    async def accept(self, ctx: LoopContext, response: Any) -> list[ToolCallRef] | LoopSignal:
        self.trace.append(f"accept:{ctx.step_index}")
        return self._accept_seq.pop(0) if self._accept_seq else LoopSignal.DONE

    async def execute(self, ctx: LoopContext, call: ToolCallRef) -> ToolResult:
        self.trace.append(f"execute:{ctx.step_index}:{call.name}")
        return ToolResult(call.call_id, call.name, "ok", call.name)

    async def record_tool(self, ctx: LoopContext, result: ToolResult) -> None:
        self.trace.append(f"record_tool:{ctx.step_index}:{result.content}:{result.replayed}")

    async def after_tools(self, ctx: LoopContext) -> LoopSignal:
        self.trace.append(f"after_tools:{ctx.step_index}")
        return self._after_seq.pop(0) if self._after_seq else LoopSignal.CONTINUE


def _ctx(budget: int, cancel: bool = False) -> LoopContext:
    return LoopContext(
        state_owner=SESSION_OWNER,
        state_key="test-sid",
        budget_total=budget,
        cancel_requested=(lambda: cancel),
    )


# ---------------------------------------------------------------------------
# A. preflight
# ---------------------------------------------------------------------------


def test_preflight_continue_when_budget_and_no_cancel():
    ctx = _ctx(budget=3)
    assert preflight(ctx) is LoopSignal.CONTINUE


def test_preflight_skip_when_budget_zero():
    ctx = _ctx(budget=0)
    assert preflight(ctx) is LoopSignal.SKIP


def test_preflight_skip_when_budget_exhausted_after_steps():
    ctx = _ctx(budget=2)
    ctx.step_index = 2
    assert preflight(ctx) is LoopSignal.SKIP


def test_preflight_cancel_beats_budget_exhaustion():
    ctx = _ctx(budget=0, cancel=True)
    assert preflight(ctx) is LoopSignal.CANCEL


def test_preflight_cancel_when_cancel_requested():
    ctx = _ctx(budget=10, cancel=True)
    assert preflight(ctx) is LoopSignal.CANCEL


# ---------------------------------------------------------------------------
# A. run_loop 正常终止
# ---------------------------------------------------------------------------


async def test_run_loop_done_on_first_accept():
    hooks = _TraceHooks(accept_sequence=[LoopSignal.DONE])
    ctx = _ctx(budget=5)
    result = await run_loop(hooks, ctx)
    assert result is LoopSignal.DONE
    assert ctx.step_index == 0
    assert "before_step:0" in hooks.trace
    assert "accept:0" in hooks.trace
    assert all("execute" not in t for t in hooks.trace)


async def test_run_loop_done_after_tools():
    tool_ref = ToolCallRef(call_id="c0", name="my_tool", arguments="{}")
    hooks = _TraceHooks(
        accept_sequence=[[tool_ref]],
        after_tools_sequence=[LoopSignal.DONE],
    )
    ctx = _ctx(budget=5)
    result = await run_loop(hooks, ctx)
    assert result is LoopSignal.DONE
    assert any("execute:0" in t for t in hooks.trace)
    assert any("record_tool:0" in t for t in hooks.trace)


async def test_run_loop_next_advances_step_index():
    hooks = _TraceHooks(accept_sequence=[LoopSignal.NEXT, LoopSignal.DONE])
    ctx = _ctx(budget=5)
    result = await run_loop(hooks, ctx)
    assert result is LoopSignal.DONE
    assert ctx.step_index == 1
    assert hooks.trace.count("before_step:0") == 1
    assert hooks.trace.count("before_step:1") == 1


async def test_run_loop_tool_then_continue_then_done():
    tool_ref = ToolCallRef(call_id="ca", name="tool_a", arguments="{}")
    hooks = _TraceHooks(
        accept_sequence=[[tool_ref], LoopSignal.DONE],
        after_tools_sequence=[LoopSignal.CONTINUE],
    )
    ctx = _ctx(budget=5)
    result = await run_loop(hooks, ctx)
    assert result is LoopSignal.DONE
    assert ctx.step_index == 1


# ---------------------------------------------------------------------------
# A. run_loop 预算 / 取消
# ---------------------------------------------------------------------------


async def test_run_loop_skip_on_zero_budget():
    hooks = _TraceHooks()
    ctx = _ctx(budget=0)
    result = await run_loop(hooks, ctx)
    assert result is LoopSignal.SKIP
    assert hooks.trace == []


async def test_run_loop_cancel_via_callback_before_first_step():
    hooks = _TraceHooks(accept_sequence=[LoopSignal.DONE])
    ctx = LoopContext(
        state_owner=SESSION_OWNER,
        state_key="sid",
        budget_total=10,
        cancel_requested=lambda: True,
    )
    result = await run_loop(hooks, ctx)
    assert result is LoopSignal.CANCEL
    assert hooks.trace == []


async def test_run_loop_before_step_can_return_skip():
    class SkipHooks(_TraceHooks):
        async def before_step(self, ctx: LoopContext) -> LoopSignal:
            await super().before_step(ctx)
            return LoopSignal.SKIP

    hooks = SkipHooks()
    ctx = _ctx(budget=5)
    result = await run_loop(hooks, ctx)
    assert result is LoopSignal.SKIP
    assert any("before_step:0" in t for t in hooks.trace)
    assert all("prepare" not in t for t in hooks.trace)


async def test_run_loop_budget_exhaustion_mid_run():
    steps_seen: list[int] = []

    class InfiniteNextHooks(_TraceHooks):
        async def accept(self, ctx: LoopContext, response: Any) -> list[ToolCallRef] | LoopSignal:
            steps_seen.append(ctx.step_index)
            return LoopSignal.NEXT

    ctx = _ctx(budget=2)
    result = await run_loop(InfiniteNextHooks(), ctx)
    assert result is LoopSignal.SKIP
    assert len(steps_seen) == 2


async def test_run_loop_cancel_mid_run_via_flag():
    cancel_flag = [False]

    class FlagCancelHooks(_TraceHooks):
        async def accept(self, ctx: LoopContext, response: Any) -> list[ToolCallRef] | LoopSignal:
            cancel_flag[0] = True
            return LoopSignal.NEXT

    ctx = LoopContext(
        state_owner=SESSION_OWNER,
        state_key="sid",
        budget_total=10,
        cancel_requested=lambda: cancel_flag[0],
    )
    result = await run_loop(FlagCancelHooks(), ctx)
    assert result is LoopSignal.CANCEL


# ---------------------------------------------------------------------------
# A. CompletedToolLedger
# ---------------------------------------------------------------------------


def test_ledger_split_all_pending_when_empty():
    ledger = CompletedToolLedger()
    calls = [ToolCallRef("c1", "tool", "{}"), ToolCallRef("c2", "tool", "{}")]
    pending, replayed = ledger.split(calls)
    assert len(pending) == 2 and len(replayed) == 0


def test_ledger_split_dedupes_within_same_batch():
    ledger = CompletedToolLedger()
    pending, replayed = ledger.split([
        ToolCallRef("c1", "tool", "{}"),
        ToolCallRef("c1", "tool", "{}"),
    ])
    assert len(pending) == 1 and len(replayed) == 1


def test_ledger_complete_and_replay():
    ledger = CompletedToolLedger()
    original = ToolCallRef("c1", "tool", '{"x":1}')
    result = ToolResult(call_id="c1", name="tool", status="ok", content="original-content")
    ledger.complete([original], [result])

    replayed = ledger.replay(ToolCallRef("c1", "tool", '{"x":1}'))
    assert replayed is not None
    assert replayed.replayed is True
    assert replayed.content == "original-content"
    assert replayed.call_id == "c1"


def test_ledger_replays_same_request_but_not_new_request_reusing_call_id():
    ledger = CompletedToolLedger()
    original = ToolCallRef("call_0", "tool", '{"q":"hello"}', request_id="request-one")
    ledger.complete([original], [ToolResult(call_id="call_0", name="tool", status="ok", content="cached")])

    exact_repeat = ToolCallRef("call_0", "tool", '{"q":"hello"}', request_id="request-one")
    pending, replayed = ledger.split([exact_repeat])
    assert len(pending) == 0 and len(replayed) == 1
    assert ledger.replay(exact_repeat).replayed is True
    new_request = ToolCallRef("call_0", "tool", '{"q":"hello"}', request_id="request-two")
    assert ledger.split([new_request]) == ([new_request], [])
    assert ledger.replay(new_request) is None


def test_ledger_different_call_id_same_name_and_args_is_new_pending():
    # call_id 不同 → fingerprint 不同 → 是新调用，走 pending，不回放。
    # 这是与 agent.StepBudget.seen() 的关键语义差之一：
    # agent 缓存只读结果，ledger 只在同一模型请求内认同一个调用。
    ledger = CompletedToolLedger()
    original = ToolCallRef("call_0", "tool", '{"q":"hello"}')
    ledger.complete([original], [ToolResult(call_id="call_0", name="tool", status="ok", content="cached")])

    different_id = ToolCallRef("call_1", "tool", '{"q":"hello"}')
    pending, replayed = ledger.split([different_id])
    assert len(pending) == 1 and len(replayed) == 0


def test_ledger_distinct_fingerprints_both_pending():
    ledger = CompletedToolLedger()
    pending, _ = ledger.split([
        ToolCallRef("c1", "tool", '{"n":1}'),
        ToolCallRef("c2", "tool", '{"n":2}'),
    ])
    assert len(pending) == 2


def test_ledger_complete_does_not_overwrite_first_result():
    ledger = CompletedToolLedger()
    call = ToolCallRef("c1", "tool", "{}")
    ledger.complete([call], [ToolResult(call_id="c1", name="tool", status="ok", content="first")])
    ledger.complete([call], [ToolResult(call_id="c1", name="tool", status="ok", content="second")])
    assert ledger.replay(call).content == "first"


def test_ledger_is_completed_after_complete():
    ledger = CompletedToolLedger()
    call = ToolCallRef("c1", "tool", "{}")
    assert not ledger.is_completed(call)
    ledger.complete([call], [ToolResult(call_id="c1", name="tool", status="ok", content="")])
    assert ledger.is_completed(call)


def test_ledger_replayed_result_carries_original_status_and_name():
    ledger = CompletedToolLedger()
    call = ToolCallRef("c1", "search", '{"q":"foo"}')
    ledger.complete([call], [ToolResult(call_id="c1", name="search", status="error", content="err")])
    replay = ledger.replay(ToolCallRef("c1", "search", '{"q":"foo"}'))
    assert replay.status == "error" and replay.name == "search"


# ---------------------------------------------------------------------------
# A. LoopContext
# ---------------------------------------------------------------------------


def test_loop_context_budget_remaining_decrements():
    ctx = _ctx(budget=5)
    assert ctx.budget_remaining == 5
    ctx.step_index = 3
    assert ctx.budget_remaining == 2


def test_loop_context_budget_remaining_never_negative():
    ctx = _ctx(budget=2)
    ctx.step_index = 10
    assert ctx.budget_remaining == 0


def test_loop_context_rejects_invalid_state_owner():
    with pytest.raises(ValueError, match="state_owner"):
        LoopContext(state_owner="unknown_owner", state_key="k", budget_total=5)


def test_loop_context_accepts_known_owners():
    for owner in (SESSION_OWNER, WORKFLOW_OWNER):
        ctx = LoopContext(state_owner=owner, state_key="k", budget_total=5)
        assert ctx.state_owner == owner


def test_never_cancelled_always_false():
    assert never_cancelled() is False


async def test_same_provider_id_distinct_calls_recorded_in_order():
    one = ToolCallRef("call_0", "one", "{}")
    two = ToolCallRef("call_0", "two", "{}")
    hooks = _TraceHooks(accept_sequence=[[one, two, one]], after_tools_sequence=[LoopSignal.DONE])
    await run_loop(hooks, _ctx(1))
    assert [v for v in hooks.trace if v.startswith(("execute", "record_tool"))] == [
        "execute:0:one", "record_tool:0:one:False", "execute:0:two",
        "record_tool:0:two:False", "record_tool:0:one:True",
    ]


async def test_same_request_redelivery_replays_completed_call():
    call = ToolCallRef("call_0", "write", "{}", request_id="same-request")
    hooks = _TraceHooks(accept_sequence=[[call, call], [call]],
                        after_tools_sequence=[LoopSignal.NEXT, LoopSignal.DONE])
    assert await run_loop(hooks, _ctx(2)) is LoopSignal.DONE
    assert [t for t in hooks.trace if t.startswith(("execute", "record_tool"))] == [
        "execute:0:write", "record_tool:0:write:False", "record_tool:0:write:True",
        "record_tool:1:write:True",
    ]


@pytest.mark.parametrize("provider_id", [None, "call_0"])
async def test_new_model_request_reads_written_content_despite_reused_tool_id(tmp_path, provider_id):
    import json

    from pam.model.llm import StreamAccumulator

    path = tmp_path / "value.txt"
    path.write_text("old")
    requests = [("read", {}), ("write", {"content": "new"}), ("read", {})]
    recorded = []
    executed = []
    request_ids = []

    class FileHooks(_TraceHooks):
        async def request(self, ctx, plan):
            name, args = requests[ctx.step_index]
            accumulator = StreamAccumulator()
            call = {"index": 0, "function": {"name": name, "arguments": json.dumps(args)}}
            if provider_id is not None:
                call["id"] = provider_id
            accumulator.feed({"choices": [{"delta": {"tool_calls": [call]}}]})
            response = accumulator.result()
            assert accumulator.result().request_id == response.request_id
            request_ids.append(response.request_id)
            return response

        async def accept(self, ctx, response):
            return [ToolCallRef(tc.id, tc.name, tc.arguments, request_id=response.request_id)
                    for tc in response.tool_calls]

        async def execute(self, ctx, call):
            executed.append(call.name)
            if call.name == "write":
                path.write_text(json.loads(call.arguments)["content"])
            return ToolResult(call.call_id, call.name, "ok", path.read_text())

        async def record_tool(self, ctx, result):
            recorded.append((result.content, result.replayed))

    hooks = FileHooks(after_tools_sequence=[LoopSignal.NEXT, LoopSignal.NEXT, LoopSignal.DONE])
    assert await run_loop(hooks, _ctx(3)) is LoopSignal.DONE
    assert len(set(request_ids)) == 3
    assert executed == ["read", "write", "read"]
    assert recorded == [("old", False), ("new", False), ("new", False)]


async def test_unscoped_hooks_isolate_each_request_and_retry_previous_error():
    call = ToolCallRef("call_0", "tool", "{}")
    results = []

    class RetryHooks(_TraceHooks):
        async def execute(self, ctx, call):
            return ToolResult(call.call_id, call.name, "error" if ctx.step_index == 0 else "ok", "result")

        async def record_tool(self, ctx, result):
            results.append((result.status, result.replayed))

    hooks = RetryHooks(accept_sequence=[[call, call], [call]],
                       after_tools_sequence=[LoopSignal.NEXT, LoopSignal.DONE])
    assert await run_loop(hooks, _ctx(2)) is LoopSignal.DONE
    assert results == [("error", False), ("error", True), ("ok", False)]


async def test_cancel_between_tools_keeps_first_result():
    stop = False

    class StopAfterOne(_TraceHooks):
        async def record_tool(self, ctx, result):
            nonlocal stop
            await super().record_tool(ctx, result)
            stop = True

    hooks = StopAfterOne(accept_sequence=[[ToolCallRef("1", "one", "{}"), ToolCallRef("2", "two", "{}")]])
    ctx = LoopContext(SESSION_OWNER, "main", 3, cancel_requested=lambda: stop)
    assert await run_loop(hooks, ctx) is LoopSignal.CANCEL
    assert ctx.ledger.completed_ids() == {"1"}
    assert all("two" not in trace for trace in hooks.trace)


async def test_session_and_workflow_use_driver_and_execute_duplicate_once(app, fake_llm, monkeypatch):
    from conftest import finish, tool_call
    from pam.base import loop_contract
    from pam.jobs.pipeline import Workflow, obj

    owners = []
    original_chat = fake_llm.chat
    original_execute = app.tool_executor.exec_tool
    executed = []

    async def count_execution(call_id, name, args, ctx, message_id, **kwargs):
        executed.append((ctx.session_id, call_id))
        return await original_execute(call_id, name, args, ctx, message_id, **kwargs)


    async def same_call_id(*args, **kwargs):
        res = await original_chat(*args, **kwargs)
        for call in res.tool_calls:
            call.id = "repeated_call"
        return res

    async def trace(hooks, ctx):
        owners.append(ctx.state_owner)
        return await run_loop(hooks, ctx)

    monkeypatch.setattr(app.tool_executor, "exec_tool", count_execution)
    monkeypatch.setattr(fake_llm, "chat", same_call_id)
    monkeypatch.setattr(loop_contract, "run_loop", trace)
    request = {"tool_calls": [("memory__search", {"queries": ["上海"]}),
                              ("memory__search", {"queries": ["上海"]})]}
    fake_llm.push(request, "查完了。")
    turn = await app.agent.run_turn("查记忆", session_id="main")
    assert turn["status"] == "done" and len(turn["tool_calls"]) == 2
    assert any(m["role"] == "tool" for m in fake_llm.calls[-1]["messages"])

    wf = Workflow(app, "loop_test")
    wf_sid = f"wf:{wf.run_id}"
    fake_llm.push(request, finish(n=1))
    assert await wf.model("find", role="chat", task="查记忆", schema=obj({"n": {"type": "integer"}}),
                          tools=["memory.search"]) == {"n": 1}
    assert any(m["role"] == "tool" for m in fake_llm.calls[-1]["messages"])
    assert owners == [SESSION_OWNER, WORKFLOW_OWNER]
    assert executed == [("main", "repeated_call"), (wf_sid, "repeated_call")]
    assert app.db.one("SELECT 1 FROM sessions WHERE session_id=?", (wf_sid,)) is None
    events = app.bus.since(0, 10000)
    sessions = [e["payload"]["session_id"] for e in events if e["event"] == "delta.tool_started"]
    assert sessions.count("main") == 1
    assert all(e["payload"].get("session_id") != wf_sid for e in events if e["event"] in ("agent.status", "turn.status"))
    wf.end("ok")


async def test_workflow_model_fallback_reuses_completed_research(app, fake_llm):
    from conftest import finish, tool_call
    from pam.jobs.pipeline import Workflow, obj

    app.cfg.fallback = ["fallback-model"]
    checks = []

    def on_tool(name, args):
        checks.append(name)
        return None

    fake_llm.push(tool_call("memory__search", queries=["上海"]), "bad", "bad", finish(n=2))
    wf = Workflow(app, "fallback_test")
    assert await wf.model("find", role="chat", task="查记忆", schema=obj({"n": {"type": "integer"}}),
                          tools=["memory.search"], max_tool_rounds=1, tool_gate=on_tool) == {"n": 2}
    assert len(fake_llm.calls) == 4 and checks == ["memory.search"]
    assert any(m["role"] == "tool" for m in fake_llm.calls[-1]["messages"])
    wf.end("ok")


async def test_workflow_rejects_unlisted_call_and_gated_call(app, fake_llm):
    from conftest import finish
    from pam.jobs.pipeline import Workflow, obj

    fake_llm.push({"tool_calls": [("file__read", {"path": "x"}), ("memory__search", {"queries": ["上海"]})]},
                  finish(n=3))
    wf = Workflow(app, "denied_research")
    assert await wf.model("find", role="chat", task="查记忆", schema=obj({"n": {"type": "integer"}}),
                          tools=["memory.search"], tool_gate=lambda name, args: "此次不可查") == {"n": 3}
    replies = [m for m in fake_llm.calls[-1]["messages"] if m["role"] == "tool"]
    assert len(replies) == 1 and "此次不可查" in replies[0]["content"]
    assert not [e for e in app.bus.since(0, 10000) if e["event"] == "delta.tool_started"]
    wf.end("ok")


async def test_session_cancel_after_first_tool_stops_remaining_calls(app, fake_llm, monkeypatch):
    import asyncio

    fake_llm.push({"tool_calls": [("memory__search", {"queries": ["杭州"]}),
                                  ("memory__search", {"queries": ["上海"]})]})
    executed = []
    original = app.tool_executor.exec_tool

    async def stop_after_first(call_id, name, args, ctx, mid, *, progress=None):
        out = await original(call_id, name, args, ctx, mid, progress=progress)
        executed.append(args["queries"])
        asyncio.current_task().cancel()
        return out

    monkeypatch.setattr(app.tool_executor, "exec_tool", stop_after_first)
    turn = await app.agent.run_turn("查记忆", session_id="main")
    assert turn["status"] == "cancelled" and executed == [["杭州"]]
    assert len(app.db.all("SELECT 1 FROM messages WHERE session_id='main' AND role='tool'")) == 1


async def test_zero_step_session_keeps_budget_terminal_state(app, fake_llm):
    turn = await app.agent.run_turn("查记忆", session_id="main", max_steps=0)
    assert turn["status"] == "max_steps" and fake_llm.calls == []


async def test_pending_task_cancellation_prevents_next_synchronous_tool():
    import asyncio

    class CancelAfterOne(_TraceHooks):
        async def record_tool(self, ctx, result):
            await super().record_tool(ctx, result)
            asyncio.current_task().cancel()

    hooks = CancelAfterOne(accept_sequence=[[ToolCallRef("1", "one", "{}"), ToolCallRef("2", "two", "{}")]])
    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(run_loop(hooks, _ctx(1)))
    assert all("two" not in trace for trace in hooks.trace)


async def test_workflow_without_tools_offers_and_executes_no_business_tool(app, fake_llm, monkeypatch):
    from conftest import finish, tool_call
    from pam.jobs.pipeline import Workflow, obj

    executed = []

    async def record_execution(*args, **kwargs):
        executed.append(args)
        raise AssertionError("tools=[] 的作业不该执行任何工具")

    monkeypatch.setattr(app.tool_executor, "exec_tool", record_execution)
    fake_llm.push(tool_call("memory__search", queries=["上海"]), finish(n=1))
    wf = Workflow(app, "no_tools")
    assert await wf.model("find", role="chat", task="查记忆", schema=obj({"n": {"type": "integer"}}), tools=[]) == {"n": 1}
    offered = {schema["function"]["name"] for call in fake_llm.calls for schema in call["tools"] or []}
    assert offered <= {"pam__finish_step"}
    assert executed == []
    wf.end("ok")


async def test_finish_step_in_research_batch_never_reaches_executor(app, fake_llm, monkeypatch):
    from pam.jobs.pipeline import Workflow, obj

    executed = []
    original = app.tool_executor.exec_tool

    async def record_execution(call_id, name, args, ctx, message_id, **kwargs):
        executed.append(name)
        return await original(call_id, name, args, ctx, message_id, **kwargs)

    monkeypatch.setattr(app.tool_executor, "exec_tool", record_execution)
    fake_llm.push({"tool_calls": [("memory__search", {"queries": ["上海"]}), ("pam__finish_step", {"n": 2})]})
    wf = Workflow(app, "finish_with_research")
    assert await wf.model("find", role="chat", task="查记忆", schema=obj({"n": {"type": "integer"}}),
                          tools=["memory.search"]) == {"n": 2}
    assert all("finish_step" not in name.replace("__", ".") for name in executed)
    wf.end("ok")
