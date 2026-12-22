"""浏览器 agent / 专家的单步状态，交给公共驱动 run_loop（开发清单 D+E）。

步数规则：每次模型请求消耗一步（run_loop 在 NEXT 和工具批之后加一）。等子任务、用户占用时让路都在 hook 里 await，
不在驱动外空转；等待换来子任务结果回流时，按「每个子任务结果只交一次」这一一次性状态返还那一步，所以等待不耗工作步数，
而返还次数以本循环启动过的子任务数为上限（启动本身要消耗一步），整个循环有界。"""
from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from ..base.loop_contract import LoopContext, LoopSignal, StepPlan, ToolCallRef, ToolResult
from ..base.tool_api import canonical
from ..model import model_gate, thinking
from ..store import ledger

if TYPE_CHECKING:
    from ..jobs import JobProgress
    from .agent import Loop

REPORT_REMINDER = "[运行时] 正文不能结束浏览器任务。请调用 browser.report，按实际结果填写 status、summary 和 reason。"
HANDED_BACK_NOTE = "[运行时] 用户刚才操作过浏览器，现在交还给你。页面可能已经变了：先 observe 当前 tab，再决定下一步，不要重复结果不确定的动作。"
NO_REPORT_AFTER_REMINDER = {"status": "blocked", "reason": "browser_failure", "summary": "浏览器 agent 提醒后仍未调用 browser.report。"}
FINISHED_BATCH_NOTE = {"error": "本轮已结束，后续工具未执行"}
INTERRUPTED_NOTE = {"error": "browser_failure", "detail": "本轮被中断，工具未完成"}


class BrowserStep:
    def __init__(self, browser_loop: "Loop", progress: "JobProgress"):
        self.browser_loop = browser_loop
        self.progress = progress
        self.report: dict | None = None
        self.reminded_to_report = False
        self.unanswered_calls: list[ToolCallRef] = []
        self.batch_names: list[str] = []

    async def before_step(self, ctx: LoopContext) -> LoopSignal:
        browser_loop = self.browser_loop
        self.progress.done = browser_loop.max_steps - ctx.budget_remaining
        self.progress.emit("browse", title=browser_loop.entry.task.title)
        browser_loop._take_steer_notes()
        browser_loop._inject_finished()
        if await browser_loop.mgr.wait_if_user_controls(browser_loop.entry):
            browser_loop.msgs.append({"role": "user", "content": HANDED_BACK_NOTE})
            browser_loop.log("user", HANDED_BACK_NOTE, meta={"hidden": True})
        return LoopSignal.CONTINUE

    async def prepare(self, ctx: LoopContext) -> StepPlan:
        from ..model.llm_kinds import kind_cfg

        browser_loop = self.browser_loop
        kind_config = kind_cfg(browser_loop.app, "browser.agent")  # 全空 = 现状；model / temperature / max_tokens / 超时 / 重试 / 工具白名单来自配置
        messages = [{"role": "system", "content": browser_loop.system}] + browser_loop.msgs
        pinned_model = await browser_loop.vision_pinned_model(kind_config, messages)  # 上下文里有截图而配的模型看不了图：退回默认并记日志
        return StepPlan(messages, browser_loop._allowed_schemas(kind_config), ctx.budget_remaining,
                        {"browser_task_id": ctx.state_key},
                        extras={"kind_config": kind_config, "pinned_model": pinned_model})

    async def request(self, ctx: LoopContext, plan: StepPlan) -> Any:
        from .agent import ROLE

        browser_loop = self.browser_loop
        # 用户交办的浏览器任务：排在用户当面说话后面
        with model_gate.serving("browser"), ledger.scope(session_id=browser_loop.entry.task.worker_session_id, origin="browser"):
            return await browser_loop.vision_chat(plan.extras["kind_config"], plan.messages, role=ROLE,
                                                  model=plan.extras["pinned_model"] or None, tools=plan.tools,
                                                  think=thinking.browser_steps())

    async def accept(self, ctx: LoopContext, response: Any) -> list[ToolCallRef] | LoopSignal:
        browser_loop = self.browser_loop
        wire_calls = [{"id": tc.id, "type": "function", "function": {"name": tc.name, "arguments": tc.arguments}}
                      for tc in response.tool_calls]
        browser_loop.msgs.append({"role": "assistant", "content": response.text or "", **({"tool_calls": wire_calls} if wire_calls else {})})
        browser_loop.log("assistant", response.text or "", tool_calls=wire_calls or None,
                         meta={"model": response.model, "step": ctx.step_index})
        if response.tool_calls:
            browser_loop._screenshots.clear()
            self.unanswered_calls = [ToolCallRef(tc.id, canonical(tc.name), tc.arguments, raw=tc, request_id=response.request_id)
                                     for tc in response.tool_calls]
            self.batch_names = [call.name for call in self.unanswered_calls]
            return list(self.unanswered_calls)
        if browser_loop._has_running_specialists():
            await browser_loop._wait_first_specialist()
            self._credit_if_delivered(ctx)
            return LoopSignal.NEXT
        if self._credit_if_delivered(ctx):  # 模型请求期间刚结束的孩子，先交结果
            return LoopSignal.NEXT
        if self.reminded_to_report:
            self.report = NO_REPORT_AFTER_REMINDER
            return LoopSignal.DONE
        browser_loop.msgs.append({"role": "user", "content": REPORT_REMINDER})
        browser_loop.log("user", REPORT_REMINDER, meta={"hidden": True})
        self.reminded_to_report = True
        return LoopSignal.NEXT

    async def execute(self, ctx: LoopContext, call: ToolCallRef) -> ToolResult:
        from .agent import Stop

        browser_loop = self.browser_loop
        if self.report is not None:
            output: Any = FINISHED_BATCH_NOTE
        else:
            arguments = call.raw.args()
            try:
                output = browser_loop._same_again(call.name, arguments, await browser_loop.exec(call.name, arguments))
            except Stop as stop:
                self.report, output = stop.report, {"ok": True, "finished": True}
        failed = isinstance(output, dict) and "error" in output
        return ToolResult(call.call_id, call.name, "error" if failed else "ok",
                          json.dumps(output, ensure_ascii=False, default=str), raw=output)

    async def record_tool(self, ctx: LoopContext, result: ToolResult) -> None:
        self.browser_loop._tool_msg(result.call_id, result.name, result.raw)
        answered_index = next(index for index, call in enumerate(self.unanswered_calls) if call.call_id == result.call_id)
        del self.unanswered_calls[answered_index]

    async def after_tools(self, ctx: LoopContext) -> LoopSignal:
        browser_loop = self.browser_loop
        self.close_batch()
        if self.report is not None:
            return LoopSignal.DONE
        only_polled_specialists = all(name == "browser.specialists" for name in self.batch_names)
        if browser_loop._waiting_on_user() and only_polled_specialists:
            # 专家在等他接管（登录 / 验证可能要好几分钟），planner 只是在看做完没：在这里等到有结果或他交还
            await browser_loop._idle_while_user()
            self._credit_if_delivered(ctx)
        return LoopSignal.NEXT

    def close_batch(self) -> None:
        """补齐这一批里没交结果的工具（取消、中断），不留悬空 tool_call；截图等整批结束后再附。"""
        for call in self.unanswered_calls:
            self.browser_loop._tool_msg(call.call_id, call.name, INTERRUPTED_NOTE)
        self.unanswered_calls = []
        self.browser_loop._flush_screenshots()

    def _credit_if_delivered(self, ctx: LoopContext) -> bool:
        """等待换来了子任务结果：交给模型，并返还这次等待占的那一步。每个子任务的结果只交一次，所以返还次数有上限。"""
        delivered = self.browser_loop._inject_finished()
        if delivered:
            ctx.budget_total += 1
        return delivered
