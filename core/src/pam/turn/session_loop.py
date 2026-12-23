"""会话回合的单步状态，供 Agent._loop 交给公共驱动。"""
from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace
from typing import Any

from ..base import clock, locale as i18n, toolresult
from ..base.loop_contract import LoopSignal, StepPlan, ToolCallRef, ToolResult
from ..model.llm import ToolCall
from ..store.db import new_id
from . import honest, loopguard, outcome, overflow_retry

# ---------- 派发即收尾（W8 / R3 状态语义 §5、§8）----------
# 「已经把这件事交给别人去做、结果这一轮不等」也是一条有后果的事实：手机任务（phone.use run 回到 working / queued）、
# 子 agent（subagent.spawn 回到 running / queued）。以前它只活在提示词里（phone_use.DISPATCHED 那段话）：
# 代码里没有任何一处因「已经交出去了」结束本轮，于是模型接着发 status、接着 memory.note / goal.create / cron.add，
# 把一件还没回来结果的活写成已经做完的事实，下一轮的记忆整理再把它当既成事实记下来。
# 这里按结果办，不经模型：
#   state["dispatch"] = {tool, family, audience, handoff, run_id? / agent_id?}
#   state["end_reason"] = "dispatched"    这一轮以「派出去了」结束（进 turn_done 回执与 chat.history 的 turn 记录）
#   state["dispatch_held"] = [name, …]   派出去之后才到、因此没有执行的记忆 / 目标 / 提醒类调用（逐个记名字）
END_DISPATCHED = "dispatched"
HELD_FAMILIES = frozenset({"memory", "forget", "goal", "tracking", "cron"})  # 派发后本轮不再往下写：记忆、目标 / 追踪项、定时任务 / 到点提醒

HELD_NOTE = {
    "zh": ("这一轮已经把事派给{who}去做了（{what}），结果还没回来：这一次没有执行，也不会执行。"
           "派出去之后不要再写记忆、建目标 / 追踪项、加定时任务或提醒——那些要等结果回来、按结果办。"
           "现在只需要用一句话告诉用户已经开始做了；做完、或要他选 / 批 / 亲手做时会在这个对话里告诉他。不要轮询，也不要等它。"),
    "en": ("This turn already handed the job to {who} ({what}) and the result has not come back, so this call did not run and will not run. "
           "After a dispatch, do not write memories, create goals / trackers, or add schedules / reminders — those wait for the result and follow it. "
           "Just tell the user in one sentence that the work has started; the result (or a choice / approval / hands-on step) comes back into this conversation. "
           "Do not poll it and do not wait for it."),
}
_WHO = {"phone": {"zh": "手机", "en": "the phone"}, "subagent": {"zh": "子 agent", "en": "a subagent"}}

# 工具结果正文是 JSON 字符串（可能被 safety.wrap_external 包了来源标记）：去掉标记再解，和 turn/vet 读的是同一份
_MARK = re.compile(r"<<<[^>\n]*>>>|^来源：.*$", re.M)


def body_of(content: Any) -> Any:
    """工具结果的正文 → 结构（不是 JSON 返回 None）。"""
    if isinstance(content, dict):
        return content
    try:
        return json.loads(_MARK.sub("", str(content or "")).strip())
    except ValueError:
        return None


def dispatch_of(name: str, args: dict, body: Any) -> dict | None:
    """这一条工具结果算不算「已经派出去了、结果这一轮不等」：是就返回这一轮结束要记下的事实，不是返回 None。
    只看结构、不看措辞（R3 §6：业务结论在信封里）：手机任务的视图回到 working / queued、子 agent 回到 running / queued。
    phone.use 的 status / stop / reply 不在此列——那是问进度、停下、把话送进已经在做的任务，不是这一轮刚派出去。"""
    if not isinstance(body, dict) or not isinstance(args, dict):
        return None
    fam = str(name or "").split(".")[0]
    action = str(args.get("action") or "")
    if fam == "phone":
        if name != "phone.use" or action not in ("", "run"):
            return None
        env = toolresult.normalize(name, body)
        if env.business_status != toolresult.IN_PROGRESS or not (env.effect or {}).get("handoff"):
            return None
        return {"tool": name, "family": fam, "audience": "phone", "handoff": True,
                **({"run_id": str(body["run_id"])} if body.get("run_id") else {}),
                **({"goal": str(args.get("goal") or "")[:120]} if args.get("goal") else {})}
    if name in ("subagent.spawn", "subagent.resume"):  # 派一个新的 / 让已经停下的在原会话再跑：都是交出去
        if str(body.get("status") or "") not in ("running", "queued"):
            return None
        return {"tool": name, "family": fam, "audience": "subagent", "handoff": True,
                **({"agent_id": str(body["agent_id"])} if body.get("agent_id") else {}),
                **({"task": str(args.get("task") or "")[:120]} if args.get("task") else {})}
    return None


def holds_after_dispatch(name: str) -> bool:
    """派出去之后再调它，这一轮不执行：记忆（memory / forget）、目标 / 追踪项（goal / tracking）、定时任务与到点提醒（cron）。"""
    return str(name or "").split(".")[0] in HELD_FAMILIES


def held_note(lang: str, dispatch: dict) -> str:
    """「这一步没执行」的说明（给模型看，不是给用户看）：说清派了什么、为什么停下、接下来别做什么。"""
    who = _WHO.get(str(dispatch.get("audience") or ""), _WHO["phone"])
    what = str(dispatch.get("goal") or dispatch.get("task") or dispatch.get("run_id") or dispatch.get("agent_id") or dispatch.get("tool") or "")
    tpl = HELD_NOTE.get(lang) or HELD_NOTE["zh"]
    return tpl.format(who=who.get(lang) or who["zh"], what=what or dispatch.get("tool") or "")


class SessionLoop:
    def __init__(self, agent, turn):
        self.agent = agent
        self.turn = turn
        self.executor = agent.executor

    async def before_step(self, ctx):
        await self.agent._step_gate(self.turn, ctx.step_index)
        # 回合中途历史超过压缩阈值：同步压本轮输入之前的部分（docs/design/context-budget.md §7.1），本轮自己的工具交互不压。
        # 第 0 步不在这里压：回合开头归 before_turn 管，只有超过 hard 才同步压，没到 hard 的让用户这一轮先调主模型、收尾后后台压
        if ctx.step_index > 0:
            await self.agent.compaction.before_step(self.turn.sid, self.turn.uid)
        return LoopSignal.CONTINUE

    async def prepare(self, ctx):
        tools, self.labels, messages, self.last = self.agent._step_messages(self.turn, ctx.step_index)
        self.plan = StepPlan(messages, tools, ctx.budget_remaining, {"session_id": ctx.state_key}, self.last)
        return self.plan

    async def request(self, ctx, plan):
        """服务商报上下文超长时：强制压缩一次、按压缩后的历史重新拼这一步的消息再发一次（§8.2，每回合最多一次）。"""
        attempt = {"plan": plan}

        async def step_call():
            return await self.agent._request_step(self.turn, ctx.step_index, attempt["plan"], self.labels)

        async def compact_then_replan():
            await self.agent.maybe_compact(self.turn.sid, force=True, trigger="overflow")
            attempt["plan"] = await self.prepare(ctx)

        return await overflow_retry.call_with_overflow_retry(step_call, compact_then_replan, state=self.turn.state)

    async def accept(self, ctx, response):
        res, stream = response
        self.agent._confirm_notes(self.turn.state)
        # Once the first segment is committed, land the remaining segments before cancellation cleanup.
        landing = asyncio.create_task(self.agent._land_reply(
            self.turn, ctx.step_index, self.plan.tools, self.labels, res, stream))
        try:
            self.landed = await asyncio.shield(landing)
        except asyncio.CancelledError:
            await landing
            raise
        if self.landed is None:
            return LoopSignal.DONE
        if not res.tool_calls:
            done = await self.agent._finish_reply(self.turn, self.landed, self.last)
            return LoopSignal.DONE if done else LoopSignal.NEXT
        await self.agent._announce_tools(self.turn, self.landed)
        return [ToolCallRef(tc.id, tc.name, tc.arguments, raw=tc, request_id=res.request_id) for tc in res.tool_calls]

    async def execute(self, loop, call):
        r, landed, tc = self.turn, self.landed, call.raw
        ctx, state, budget, mid = r.ctx, r.state, r.budget, landed.mid
        args = tc.args()
        dname = self.agent.app.tools.display(tc.name, args)
        cached = budget.seen(dname, args)
        again = outcome.blocked(ctx, dname, args, i18n.effective(self.agent.app))
        held = None if cached is not None or again else self.executor.pre_block(dname, args, ctx, state)
        late_write = None if cached is not None or again or held else self._held_after_dispatch(dname, args, ctx)
        if cached is not None:  # 本轮已经用同样参数调过的只读工具：不再执行，回放结果并提醒
            out = {"id": tc.id, "name": dname, "args": args, "status": "ok", "content": cached}
        elif again:  # 同一条命令本轮已发到设备、结果未知（M15）：不重发
            out = {"id": tc.id, "name": dname, "args": args, "status": "error",
                   "content": json.dumps({"error": again, "outcome": "unknown", "not_resent": True}, ensure_ascii=False)}
        elif late_write:  # 派发即收尾：这一轮已经把事交给手机 / 子 agent 了，记忆 / 目标 / 提醒不再往下写（不执行、不报错）
            state.setdefault("dispatch_held", []).append(dname)
            out = {"id": tc.id, "name": dname, "args": args, "status": "ok",
                   "content": json.dumps({"dispatch_held": late_write, "held": dname, "end_reason": END_DISPATCHED}, ensure_ascii=False)}
        elif held:  # 代码拦下没执行（循环保护、旧承诺要先问、shell 字面量、写进他正在统计的目录；_pre_block）
            out = {"id": tc.id, "name": dname, "args": args, "status": "error",
                   "content": json.dumps({"error": held, "not_run": True}, ensure_ascii=False)}
        else:
            out = await self.executor.exec_tool(tc.id, tc.name, args, ctx, mid, progress=self.agent)
            budget.record(out["name"], tc.args(), out["content"], out["status"])
            outcome.verified(ctx, out, tc.args())
            outcome.record(ctx, out, tc.args())
            self._note_dispatch(state, dname, args, out)
            if honest.acting(self.agent.app.tools, out["name"], tc.args()) and not self.executor.silent(tc.name, tc.args()):
                lg = loopguard.after(ctx, out["name"], tc.args(), out, i18n.effective(self.agent.app))
                if lg:
                    landed.loop_notes.append(lg)
        return ToolResult(tc.id, out["name"], out["status"], out["content"], raw=out)

    def _held_after_dispatch(self, dname: str, args: dict, ctx) -> str | None:
        """已经派出去了：这一步要不要按「本轮不再往下写」拦下（返回说明；不拦返回 None）。
        只拦有后果的那几类（读记忆、查目标照常）；子 agent 受众不管这件事（它派出去照旧等结果、照常接着写自己的报告）。"""
        dispatch = self.turn.state.get("dispatch")
        if not dispatch or ctx.audience == "subagent" or not holds_after_dispatch(dname):
            return None
        if self.agent.app.tools.trait(dname, "read_only", args):  # 读记忆 / 查目标 / 看任务列表：只读，不拦
            return None
        return held_note(i18n.effective(self.agent.app), dispatch)

    def _note_dispatch(self, state: dict, dname: str, args: dict, out: dict) -> None:
        """这一条结果是不是「派出去了」：是就定下这一轮的结束理由（同一轮只认第一次），交给 _after_tools 收口。"""
        if state.get("dispatch") or self.turn.ctx.audience == "subagent":
            return
        info = dispatch_of(dname, args, body_of(out.get("content")))
        if not info:
            return
        state["dispatch"] = info
        state["end_reason"] = END_DISPATCHED

    async def record_tool(self, loop, result):
        r = self.turn
        sid, state = r.sid, r.state
        out = result.raw
        if result.replayed:
            # A remotely committed result can carry its first assistant's message ID.
            out = {key: value for key, value in out.items() if key != "_message_id"}
        state["tool_calls"].append(out)
        if out["status"] == "ok" and out["name"] in ("exec.run", "file.write", "file.edit") and (out.get("args") or {}).get("device_id"):
            self.executor.load_eyes(sid)
        tmeta = {"status": out["status"], **({"outcome": out["outcome"]} if out.get("outcome") else {}), **({"web": out["web"]} if out.get("web") else {}),
                 **({"phone": out["phone"]} if out.get("phone") else {})}
        tmid = out.get("_message_id") or self.agent.app.session_store.add_message(sid, "tool", out["content"], tool_call_id=result.call_id, name=out["name"], meta=tmeta)
        state["all_ids"].append(tmid)

    async def after_tools(self, ctx):
        if getattr(self.turn, "annual_accept", False) or "annual_report_year" in (self.turn.ctx.turn.get("proactive") or {}):
            await self.finish_annual(ctx)
            return LoopSignal.DONE
        done = self.agent._after_tools(self.turn, self.landed, self.last)
        return LoopSignal.DONE if done else LoopSignal.NEXT

    async def finish_annual(self, loop):
        """首屏专用入口和旧年度邀请都直接调用生成工具，不让主模型猜测是否执行。"""
        r, app = self.turn, self.agent.app
        pc = r.ctx.turn.get("proactive") or {}
        direct_trigger = bool(r.ctx.turn.get("annual_report_trigger"))
        year = r.ctx.turn.get("annual_report_trigger_year") if direct_trigger else pc.get("annual_report_year")
        en = i18n.effective(app) == "en"
        chat_accept = getattr(r, "annual_accept", False)
        step = loop.step_index + int(chat_accept)
        invalid = (year != clock.now_local().year)
        if direct_trigger:
            invalid = invalid or r.sid != "main" or not r.ctx.turn.get("input_id")
        else:
            invalid = (invalid or (chat_accept and (not r.state["tool_calls"] or r.state["tool_calls"][-1]["status"] != "ok"))
                       or pc.get("annual_report_message_id") != r.uid
                       or pc != app.proactive_exits.confirm_context(pc["item_id"], pc["attempt_id"]))
        if invalid:
            text = "This invitation is no longer valid. I didn't generate a report." if en else "这次确认已失效，未生成年度总结。"
            self.agent._annual_message(r, step, text)
            return

        # 若同一轮的前一步已经尝试过生成，失败也不自动重试。
        out = next((c for c in r.state["tool_calls"] if c["name"] == "annual_report.generate"), None)
        if out is None:
            tc = ToolCall(new_id("call"), "annual_report", json.dumps({"action": "generate"}))
            call = {"id": tc.id, "type": "function", "function": {"name": tc.name, "arguments": tc.arguments}}
            r.ctx.turn.update(step_no=step, worked=True)
            mid = self.agent._annual_message(r, step, "", call=call)
            self.landed = SimpleNamespace(mid=mid, loop_notes=[])
            result = await self.execute(loop, ToolCallRef(tc.id, tc.name, tc.arguments, raw=tc))
            out = result.raw
            await self.record_tool(loop, result)
        body = body_of(out.get("content"))
        cards = []
        if (out["status"] == "ok" and isinstance(body, dict) and body.get("ok") is True and not body.get("error")
                and body.get("year") == year and body.get("transport_ok", True) is True
                and body.get("business_status", toolresult.SUCCEEDED) == toolresult.SUCCEEDED):
            cards = self.agent._annual_cards(r.sid, body)
        if cards:
            text = f"Your {year} annual report is ready." if en else f"{year} 年的年度总结做好了。"
            if body.get("version_error"):
                text += " This copy isn't in version history." if en else "这份文件已保存，但没有记入版本历史。"
        elif (out["status"] == "ok" and isinstance(body, dict) and body.get("ok") is True
              and body.get("background") is True and not body.get("error") and body.get("year") == year):
            progress = body.get("progress")
            if en:
                text = (f"Your {year} annual report is continuing in the background ({progress}). Check progress in the task bar above the composer; the card will appear here when ready."
                        if progress else f"Your {year} annual report is continuing in the background. Check progress in the task bar above the composer; the card will appear here when ready.")
            else:
                text = (f"{year} 年度总结已转入后台继续生成（{progress}），可在输入框上方「交办的事」查看进度，做好后会自动把报告卡片发到这个对话。"
                        if progress else f"{year} 年度总结已转入后台继续生成，可在输入框上方「交办的事」查看进度，做好后会自动把报告卡片发到这个对话。")
        elif isinstance(body, dict) and body.get("ok") is False and body.get("reason") == "llm_unavailable" and body.get("note"):
            text = str(body["note"])
        else:
            text = (f"I couldn't deliver the annual report. Send “Generate my {year} AI year in review” to try again."
                    if en else f"这次没能交付年度总结。请重新发送「帮我生成 {year} AI 年报」再试一次。")
        self.agent._annual_message(r, step + 1, text, cards=cards)
