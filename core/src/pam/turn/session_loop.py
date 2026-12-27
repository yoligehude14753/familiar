"""会话回合的单步状态，供 Agent._loop 交给公共驱动。"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any

from ..base import locale as i18n, toolresult
from ..base.loop_contract import LoopSignal, StepPlan, ToolCallRef, ToolResult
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
_WHO = {"phone": {"zh": "手机", "en": "the phone"}, "subagent": {"zh": "子 agent", "en": "a subagent"},
        "browser": {"zh": "浏览器", "en": "the browser"}, "command": {"zh": "后台命令", "en": "a background command"},
        "workflow": {"zh": "工作流", "en": "a workflow"}}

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
    if name == "browser.browse" or (fam == "browser" and action == "browse"):
        # 新窗口已接受才算派出去；已有窗口的追加（queued / steer）是对在途任务说话，不是新派发。
        # browse 给已有窗口追加时回的是 reused/queued（或带 steer 的排队数），没有新窗口的 status=queued。
        reused = any(body.get(k) for k in ("reused", "appended", "steered", "already_running"))
        if (body.get("accepted") is True and body.get("task_id") and not reused
                and body.get("status") in (None, "queued") and "queued" not in body and "steer" not in body):
            return {"tool": name, "family": fam, "audience": "browser", "handoff": True,
                    "task_id": str(body["task_id"])}
        return None
    if name == "exec.run" or (fam == "exec" and action == "run"):
        if body.get("status") == "running_in_background" and body.get("proc_id"):
            return {"tool": name, "family": fam, "audience": "command", "handoff": True,
                    "proc_id": str(body["proc_id"])}
        return None
    if name == "workflow.run" or (fam == "workflow" and action == "run"):
        # 只有已启动的才算派出去；queued 是等审批确认卡，不是已在后台跑。
        if body.get("run_id") and body.get("status") == "running":
            return {"tool": name, "family": fam, "audience": "workflow", "handoff": True,
                    "run_id": str(body["run_id"])}
        return None
    return None


def holds_after_dispatch(name: str) -> bool:
    """派出去之后再调它，这一轮不执行：记忆（memory / forget）、目标 / 追踪项（goal / tracking）、定时任务与到点提醒（cron）。"""
    return str(name or "").split(".")[0] in HELD_FAMILIES


def held_note(lang: str, dispatch: dict) -> str:
    """「这一步没执行」的说明（给模型看，不是给用户看）：说清派了什么、为什么停下、接下来别做什么。"""
    who = _WHO.get(str(dispatch.get("audience") or ""), _WHO["phone"])
    what = str(dispatch.get("goal") or dispatch.get("task") or dispatch.get("run_id") or dispatch.get("agent_id")
               or dispatch.get("proc_id") or dispatch.get("task_id") or dispatch.get("tool") or "")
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
        """本地整包预算和服务商窗口共用一次压缩机会，重新拼包时保留本轮输入及后续工具交互。"""
        attempt = {"plan": plan}

        async def step_call():
            return await self.agent._request_step(self.turn, ctx.step_index, attempt["plan"], self.labels)

        async def compact_then_replan() -> bool:
            result = await self.agent.compaction.run(self.turn.sid, True, False, trigger="overflow", turn_input_id=self.turn.uid)
            if not result or not result.get("compacted"):
                return False
            attempt["plan"] = await self.prepare(ctx)
            # StepStream 在预检前已发出 message_start，换消息 ID 前先结清这条空流。
            cur = self.turn.state.get("_cur")
            if cur:
                await self.agent.streams.finish_message(self.turn.sid, cur["mid"], lambda c: None, "interrupted")
                self.turn.state.pop("_cur", None)
            return True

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
        if getattr(self.turn, "card_accept_direct", False):
            from ..chat import first_screen

            action = first_screen.direct_action_of_turn(self.turn.ctx.turn)
            if action is not None:
                await self.run_direct_action(ctx, action, chat_accept=True)
                return LoopSignal.DONE
        done = self.agent._after_tools(self.turn, self.landed, self.last)
        return LoopSignal.DONE if done else LoopSignal.NEXT

    async def run_direct_action(self, loop, action: dict | None = None, *, chat_accept: bool = False) -> bool:
        """通用直接动作执行：交给登记的 provider 执行器，消息 / 卡片 / 交付事实由通用层收口。"""
        from ..chat import first_screen

        action = action or first_screen.direct_action_of_turn(self.turn.ctx.turn)
        if not isinstance(action, dict) or not action.get("owner"):
            return False
        provider = first_screen.direct_action_provider(action.get("owner"))
        fn = getattr(provider, "execute", None) if provider is not None else None
        if not callable(fn):
            raise RuntimeError(f"直接动作 {action.get('owner')!r} 没有登记执行器")
        await fn(self, loop, action, chat_accept=chat_accept)
        return True
