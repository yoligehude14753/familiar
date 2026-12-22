# 共享执行循环契约（开发清单 D+E）：会话回合（Agent._loop）和后台管线（Workflow 研究轮）共用一个驱动 run_loop，
# 各自实现 LoopHooks 的七个口。状态归属不搬家：会话的消息、工具结果仍经 SessionStore 入库，管线的运行记录仍写 workflow_runs / workflow_steps；
# 契约只统一「每步怎么走」：先查取消与零预算 → before_step → prepare 出 StepPlan → request 调模型 → accept 判下一步 →
# execute 只跑没完成过的工具 → record_tool 记结果 → after_tools 判结束。ModelGate、provider 重试、工具审批、外部副作用核对都留在各自的 hook 实现里。
from __future__ import annotations

import asyncio
import enum
import secrets
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Protocol, Sequence

SESSION_OWNER = "session_store"
WORKFLOW_OWNER = "workflow_runs"
STATE_OWNERS = (SESSION_OWNER, WORKFLOW_OWNER)


class LoopSignal(str, enum.Enum):
    CONTINUE = "continue"
    SKIP = "skip"
    CANCEL = "cancel"
    NEXT = "next"
    DONE = "done"


@dataclass(frozen=True)
class ToolCallRef:
    call_id: str
    name: str
    arguments: str
    raw: Any = None
    request_id: str = ""

    @property
    def fingerprint(self) -> tuple[str, str, str, str]:
        return self.request_id, self.call_id, self.name, self.arguments


@dataclass
class ToolResult:
    call_id: str
    name: str
    status: str
    content: str
    replayed: bool = False
    raw: Any = None


@dataclass
class StepPlan:
    """一步发给模型的东西：输入消息、下发的工具、这一步开始时还剩几步、指向归属方状态的引用（会话号 / 运行号等，不带状态本身）。"""

    messages: list[dict]
    tools: list[dict]
    budget_remaining: int
    context_refs: dict[str, str]
    final_step: bool = False
    extras: dict[str, Any] = field(default_factory=dict)


class CompletedToolLedger:
    """按模型请求 + call_id + 名字 + 参数记完成的调用。
    同一请求重交付或同批重复只执行一次；新请求即使复用 call_0 也须执行。"""

    def __init__(self) -> None:
        self._results: dict[tuple[str, str, str, str], ToolResult] = {}
        self._fingerprints_by_id: dict[str, tuple[str, str, str, str]] = {}

    def is_completed(self, tool_call: ToolCallRef) -> bool:
        return tool_call.fingerprint in self._results

    def completed_ids(self) -> set[str]:
        return set(self._fingerprints_by_id)

    def split(self, tool_calls: Sequence[ToolCallRef]) -> tuple[list[ToolCallRef], list[ToolCallRef]]:
        """分成（要执行的，已完成要回放的）；回放的结果用 replay() 取。"""
        pending_calls: list[ToolCallRef] = []
        replayed_calls: list[ToolCallRef] = []
        pending_fingerprints: set[tuple[str, str, str, str]] = set()
        for tool_call in tool_calls:
            if tool_call.fingerprint in self._results or tool_call.fingerprint in pending_fingerprints:
                replayed_calls.append(tool_call)
            else:
                pending_fingerprints.add(tool_call.fingerprint)
                pending_calls.append(tool_call)
        return pending_calls, replayed_calls

    def replay(self, tool_call: ToolCallRef) -> ToolResult | None:
        earlier_result = self._results.get(tool_call.fingerprint)
        if earlier_result is None:
            return None
        return ToolResult(call_id=tool_call.call_id, name=earlier_result.name, status=earlier_result.status,
                          content=earlier_result.content, replayed=True, raw=earlier_result.raw)

    def complete(self, tool_calls: Sequence[ToolCallRef], results: Sequence[ToolResult]) -> None:
        calls_by_id = {tool_call.call_id: tool_call for tool_call in tool_calls}
        for result in results:
            tool_call = calls_by_id.get(result.call_id)
            if result.replayed or tool_call is None:
                continue
            self._results.setdefault(tool_call.fingerprint, result)
            self._fingerprints_by_id.setdefault(tool_call.call_id, tool_call.fingerprint)


def never_cancelled() -> bool:
    return False


@dataclass
class LoopContext:
    """驱动在各 hook 之间传的那一摊：归属方是谁（state_owner + state_key）、步数预算、取消检查、已完成工具账、各 hook 自用的暂存。"""

    state_owner: str
    state_key: str
    budget_total: int
    step_index: int = 0
    cancel_requested: Callable[[], bool] = never_cancelled
    ledger: CompletedToolLedger = field(default_factory=CompletedToolLedger)
    scratch: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.state_owner not in STATE_OWNERS:
            raise ValueError(f"state_owner 只能是 {STATE_OWNERS}，收到 {self.state_owner!r}")

    @property
    def budget_remaining(self) -> int:
        return max(self.budget_total - self.step_index, 0)


class LoopHooks(Protocol):
    async def before_step(self, ctx: LoopContext) -> LoopSignal: ...

    async def prepare(self, ctx: LoopContext) -> StepPlan: ...

    async def request(self, ctx: LoopContext, plan: StepPlan) -> Any: ...

    async def accept(self, ctx: LoopContext, response: Any) -> list[ToolCallRef] | LoopSignal: ...

    async def execute(self, ctx: LoopContext, call: ToolCallRef) -> ToolResult: ...

    async def record_tool(self, ctx: LoopContext, result: ToolResult) -> None: ...

    async def after_tools(self, ctx: LoopContext) -> LoopSignal: ...


def preflight(ctx: LoopContext) -> LoopSignal:
    """每步开头、调任何 hook 之前：已被叫停 → CANCEL；步数预算用完（含一开始就是 0）→ SKIP；否则 CONTINUE。"""
    if ctx.cancel_requested():
        return LoopSignal.CANCEL
    if ctx.budget_remaining <= 0:
        return LoopSignal.SKIP
    return LoopSignal.CONTINUE


async def run_loop(hooks: LoopHooks, ctx: LoopContext) -> LoopSignal:
    """跑到 DONE（正常结束）、SKIP（预算用完 / before_step 要跳过）或 CANCEL（被叫停）为止，返回停下的信号；收尾归调用方。"""
    while True:
        gate_signal = preflight(ctx)
        if gate_signal is LoopSignal.CONTINUE:
            gate_signal = await hooks.before_step(ctx)
        if gate_signal in (LoopSignal.SKIP, LoopSignal.CANCEL):
            return gate_signal
        plan = await hooks.prepare(ctx)
        request_id = secrets.token_hex(16)
        response = await hooks.request(ctx, plan)
        accepted = await hooks.accept(ctx, response)
        if accepted is LoopSignal.DONE:
            return LoopSignal.DONE
        if accepted is LoopSignal.NEXT:
            ctx.step_index += 1
            continue
        if not isinstance(accepted, list):
            raise TypeError(f"accept 只能交回工具调用列表、DONE 或 NEXT，收到 {accepted!r}")
        for call in accepted:
            # 没有提供请求身份的 hook 也按本次 request 隔离，不能跨模型步骤回放。
            if not call.request_id:
                call = replace(call, request_id=request_id)
            # 立即返回的 async 工具也必须在下一次动作前交还控制权，让 task.cancel() 生效。
            await asyncio.sleep(0)
            if ctx.cancel_requested():
                return LoopSignal.CANCEL
            result = ctx.ledger.replay(call)
            if result is None:
                result = await hooks.execute(ctx, call)
                ctx.ledger.complete([call], [result])
            await hooks.record_tool(ctx, result)
        if await hooks.after_tools(ctx) is LoopSignal.DONE:
            return LoopSignal.DONE
        ctx.step_index += 1
