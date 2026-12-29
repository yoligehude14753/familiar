# 工具执行：这一轮给模型哪些工具、执行前拦不拦、执行、同一调用不重复执行、步数预算、把写成文字的假工具调用转成真的。
# 外部在用的名字不带下划线（exec_tool 保持原名）。只读等属性由各工具注册时自己声明（M56），这里不再持有工具名清单。
from __future__ import annotations

from ..base.outcome import OperationFailed, OutcomeUnknown
from ..base.rpc_base import RpcError
from ..group_core.errors import GroupError
from ..base.tool_api import ALLOW_ALL

import asyncio
import json
import logging
import re
from typing import TYPE_CHECKING, Any, Protocol

from ..tasking import bg_guard
from ..base import design, oscompat, steplabel, toolfail, locale as i18n
from ..base import toolresult
from .. import prompts
from ..runtime import capabilities
from ..guard import safety, shell_warn, substitution
from ..tools import unknown as tool_unknown, allowed, authorize, stage, widget as widget_tools
from ..tools.mcp.mcp_client import MCPError
from . import honest
from ..tasking import lan_guard
from . import loopguard, outcome
from ..phone import phone_card
from ..jobs import run_clock, run_ledger, stop_report
from ..tasking import sentinel
from ..tools.web import steps as websteps
from ..store.db import new_id, now
from ..store.events import DELTA_TOOL_COMPLETED, DELTA_TOOL_STARTED
from ..model.inline_calls import InlineCalls
from ..mesh.nodes import rouse_named
from ..chat.persona import segments
from ..tasking.sentinel import effective_approval
from ..base.textclip import tool_result_limits
from ..base.tool_api import ToolContext, canonical, group_of
from ..entry import test_sandbox
from .project_binding import bind_if_project

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.turn_tools")

def runtime_text(name: str, seg: str, **kw: object) -> str:
    """blocks/runtime/<name>.md 里 <!-- seg --> 那一段（给模型的运行时说明，登记在 REGISTRY，线上可覆盖）。提示词不翻译，英文实例也用这一份。"""
    return prompts.fill(segments(f"blocks/runtime/{name}").get(seg, ""), kw)


def deny_hint(decision: str) -> str:
    """审批没通过时给模型的提示（blocks/runtime/approval_denied.md，按 gate.decision）；deny_repeat = 本回合同一对象已被拒绝或过期，代码直接拦下（MVP E13）。"""
    if decision == sentinel.HELD:
        return sentinel.HELD_HINT
    return runtime_text("approval_denied", decision) or runtime_text("approval_denied", "deny")



class TurnProgress(Protocol):
    def emit_status(self, sid: str) -> None: ...
    def turn_phase(self, sid: str, phase: str, text: str, tool_call_id: str) -> None: ...


class ToolExecutor:
    def __init__(self, app: "App", cfg, ws, db, bus):
        self.app = app
        self.cfg, self.ws, self.db, self.bus = cfg, ws, db, bus
        self._read: dict[str, dict[str, str]] = {}  # 会话里 file.read 过的路径 -> 读到 / 自己写下的内容指纹（覆盖前要求先读且没被别处改过，H1、T-028）
        self._step: dict[str, str] = {}  # 正在执行的工具调用里模型自己写的 step（agent.status.step）
        self._turn_tool: dict[str, tuple[str, str]] = {}  # 正在跑的工具（摘要, tool_call_id）：审批结束后 turn.status 回到它
        self.app.sentinel.resume_request = self.resume_request
        self._approval_contexts: dict[str, ToolContext] = {}


    async def resume_request(self, request_id: str) -> dict:
        """Core 接续保存的原调用，不让模型拼工具或参数。"""
        row = self.db.one("SELECT * FROM approvals WHERE approval_id=?", (request_id,))
        if not row or row["execution_state"] != "ready":
            return {"status": "not_ready", "request_id": request_id}
        replaces = json.loads(row.get("card") or "{}").get("replaces")
        ctx = self._approval_contexts.pop(replaces or request_id, None)
        if ctx is None:
            saved = json.loads(row.get("request_context") or "{}")
            # 旧记录里不限写成 None（或没有这个键），新记录写 "all"；都还原成显式的 ALLOW_ALL
            saved_allow = saved.pop("allow", None)
            saved["allow"] = ALLOW_ALL if saved_allow in (None, ALLOW_ALL.value) else frozenset(saved_allow)
            ctx = ToolContext(session_id=row["source_session_id"], origin=row["origin"], job_id=row["job_id"],
                              idea_id=row["idea_id"], turn_id=row["owner_id"], **saved)
        context = self.app.session_store.session(ctx.session_id)["context"]
        # 项目旁聊的工具绑定只走这一个入口（无 Group 版里整段跳过，见 turn/project_binding.py）
        bind_if_project(self.app, ctx, context, {"from_node": ctx.turn.get("project_node"),
                                                "project_member": ctx.turn.get("project_member")})
        ctx.turn["resume_request_id"] = request_id
        args = json.loads(row["execution_payload"])
        if row["execution_tool"] == row["tool"] and row.get("edited_payload"):
            args = json.loads(row["edited_payload"])
        try:
            result = await self.exec_tool(row["invocation_id"], row["execution_tool"], args, ctx, row["message_id"])
            if ctx.turn.get("project_id"):  # 审批恢复走项目账本的唯一提交入口（带 model、查模块开关、提交后清空待写集）
                from ..project.chat import submit_project_writes

                submit_project_writes(self.app, ctx, ctx.session_id)
            self.app.sentinel.fail_unstarted_request(request_id)
            self.app.session_store.post_agent_message(row["source_session_id"], result["content"],
                                                     meta={"approval_id": request_id, "tool_call_id": row["invocation_id"]})
            return result
        finally:
            ctx.turn.pop("resume_request_id", None)

    def mark_read(self, sid: str, rel: str, digest: str = "") -> None:
        self._read.setdefault(sid, {})[rel] = digest

    def was_read(self, sid: str, rel: str) -> bool:
        return rel in self._read.get(sid, {})

    def read_digest(self, sid: str, rel: str) -> str:
        """这个会话上次读到（或自己写下）的内容指纹；没读过或没记指纹为空串。"""
        return self._read.get(sid, {}).get(rel, "")

    def current_step(self, sid: str) -> str:
        return self._step.get(sid, "")

    def current_tool(self, sid: str) -> tuple[str, str] | None:
        return self._turn_tool.get(sid)

    def clear_tool(self, sid: str) -> None:
        self._turn_tool.pop(sid, None)

    def clear_step(self, sid: str) -> None:
        self._step.pop(sid, None)

    def forget_reads(self, sid: str) -> None:
        self._read.pop(sid, None)

    def load_eyes(self, sid: str) -> None:
        """在 Mac 上动过手：从下一步起带上 computer（懒加载组），改完能直接读屏 / 截图核实，不用先想到 tool_search。"""
        t = self.app.tools.get("computer")  # 模块关着时是 None
        if t is not None:
            self.app.tools.load_groups(self.app, sid, [t.group])

    def pre_block(self, name: str, args: dict, ctx: ToolContext, state: dict) -> str | None:
        """执行前由代码拦下、不执行的调用，返回给模型的说明；放行返回 None。按顺序：
        循环保护已叫停（N2）→ 主动投递里答应过的事要先问他 / 要在他设备上动手（N1）→ file.write 内容是 shell 语法（N1）→ 写进他正在统计的目录（N2）。"""
        lang = i18n.effective(self.app)
        a = args or {}
        msg = loopguard.blocked(ctx, name, a, lang) or bg_guard.check(self.app, name, a, ctx, state, lang)
        if msg:
            return msg
        pol = design.policy("tools")
        on_device = bool(a.get("device_id") or a.get("node_id")) or name == "device.invoke"
        if pol.get("outputs.proactive_confirm", True) and honest.acting(self.app.tools, name, a) and not self.silent(name, a):
            why = ctx.turn.get("confirm_first")
            if not why and ctx.origin == "proactive" and on_device and name in ("exec.run", "file.write", "file.edit", "device.invoke"):
                why = runtime_text("pre_block", "why.device")
            if (not why and ctx.origin == "proactive" and name in ("file.write", "file.edit") and self._ws_exists(str(a.get("path") or ""))
                    and not self._made_this_turn(str(a.get("path") or ""), state)):
                why = runtime_text("pre_block", "why.overwrite")
            override = pol.get("outputs.proactive_ask_first")  # 策略里写了名单就按它；空 = 用各工具自己声明的 proactive_ask_first
            if (not why and ctx.origin == "proactive"
                    and any((n in override) if override else self.app.tools.trait(n, "proactive_ask_first") for n in (name, *widget_tools.entries(self.app, name, a)))  # 经 widget.result 出同一种东西一样拦
                    and not (name.startswith("file.") and str(a.get("path") or "").removeprefix("./").startswith("memory/"))
                    and not (name == "artifact.export" and str(a.get("to") or "original").lower() == "original")):
                # 草稿里"等他回话"的事，模型直接替他做了（0.3.9.12：提醒回合里 artifact.edit 把产物改了两版）。记忆 / 日记不算；
                # artifact.export 另存 PDF、打包会做出新文件，和 artifact.invoke export_pdf 一样拦，to=original 只是给已有的文件出下载卡，不拦
                why = runtime_text("pre_block", "why.unasked")
            if why:
                return runtime_text("pre_block", "proactive_confirm", why=why)
        if name == "file.write" and pol.get("outputs.shell_literal_guard", True):
            lit = honest.shell_literal(str(a.get("path") or ""), str(a.get("content") or ""))
            key = f"{a.get('device_id') or ''}|{a.get('path')}|{a.get('content')}"
            seen = ctx.turn.setdefault("shell_literal_warned", set())
            if lit and key not in seen:
                seen.add(key)
                return runtime_text("pre_block", "shell_literal", lit=lit)
        return None

    @staticmethod
    def _made_this_turn(rel: str, state: dict) -> bool:
        """这一轮自己刚建出来的文件（goal.create 给的 GOAL.md、本轮 file.write 新写的）：接着补写不算覆盖他已有的东西。"""
        def norm(p) -> str:
            return str(p or "").strip().removeprefix("./")
        rel = norm(rel)
        for c in state.get("tool_calls") or []:
            if c.get("status") != "ok":
                continue
            if c.get("name") == "file.write" and not (c.get("args") or {}).get("device_id") and norm((c.get("args") or {}).get("path")) == rel:
                return True
            if c.get("name") == "goal.create":
                try:
                    made = json.loads(c.get("content") or "{}").get("goal_file")
                except (TypeError, ValueError):
                    made = None
                if made and norm(made) == rel:
                    return True
        return False

    def _ws_exists(self, rel: str) -> bool:
        if not rel or rel.startswith(("~", "/")):
            return False
        try:
            return self.ws.path(rel).is_file()
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 路径不合法照常交给工具报错
            return False

    def attach_outputs(self, sid: str, mid: str, text: str, ctx: ToolContext, state: dict | None = None, always: bool = True) -> list[dict]:
        """回复结束：本轮写出的用户可见文件登记成产物 + 文件卡（artifacts.collect），连同正文引用的卡、本轮没写 token 的文件卡一起挂到这条回复。
        子 agent 会话：本轮写出的文件登记成卡建在用户看得到的会话里（visible_session），token 记进 turn.published 随交回结果带给父会话；
        它自己交回的孙级结果里的 token 也一并带上。子 agent 的消息用户看不到，所以这里不绑定任何卡（留给可见会话那一轮挂）。每轮只做一次。"""
        t0 = ctx.turn.get("t0") or now()
        sub = self.app.session_store.session(sid)["kind"] == "subagent"
        handoffs = [r["content"] for r in self.db.all(
            f"SELECT content FROM messages WHERE message_id IN ({','.join('?' * len(state['all_ids']))}) AND meta LIKE '%\"handoff\"%'",
            tuple(state["all_ids"]))] if state and state.get("all_ids") else []
        if not ctx.turn.get("outputs_done") and not ctx.turn.get("project_id"):
            ctx.turn["outputs_done"] = True
            try:
                made = self.app.artifacts.collect(self.app.session_store.visible_session(sid) if sub else sid, t0, ctx.turn.get("written") or set())
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:  # 登记失败不影响回复本身
                log.warning("collect outputs: %r", e)
                made = []
            if sub:
                pub = ctx.turn.setdefault("published", [])
                from ..chat.presentations import TOKEN
                for t in [p["embed_token"] for p in made] + [f"[[widget:{i}]]" for h in handoffs for i in TOKEN.findall(h)]:
                    if t not in pub:
                        pub.append(t)
        if sub:
            return []
        if handoffs:  # 本轮交回的子 agent 结果里带的文件卡 token（artifact.publish / 子 agent 写的文件）：模型没抄进回复也挂上
            text = "\n".join([text or "", *handoffs])
        events = self.app.presentations.bind(sid, mid, text, since=t0, always=always)
        if ids := ctx.turn.get("attach_ids"):
            # 年报的文件和预览由 RPC 建在会话外。正文已认领的只补会话，其余挂到本轮回复。
            events += self.app.presentations.attach_ids(ids, sid, mid)
        return events


    def tools_for(self, ctx: ToolContext) -> list[dict]:
        """这一步下发的工具（懒加载：常驻组 + 本会话已加载的组，其余列进 tool_search 说明）。白名单（Bot、任务类别、子 agent 取交集）
        已在 ctx.allow 里，openai_schemas 按它过滤，和执行时 authorize 查的是同一份。"""
        return self._with_step_arg(self.app.tools.openai_schemas(audience=ctx.audience, depth=ctx.depth, app=self.app, ctx=ctx, lazy=True))

    def _with_step_arg(self, tools: list[dict]) -> list[dict]:
        """policies/tools.toml step_arg.groups 里的工具加可选参数 step（这一步在干什么），执行前取出来发 agent.status{step}。"""
        pol = design.policy("tools")
        groups = set(pol.get("step_arg.groups", []) or [])
        if not groups:
            return tools
        lang = i18n.effective(self.app)
        n = int(pol.get("step_arg.max_chars", 80))
        desc = (f"可选：一句话说这一步在做什么（≤{n} 字，给用户看，如“打开订单页找发票”）" if lang == "zh"
                else f"Optional: one short sentence (≤{n} chars) telling the user what this step does, e.g. \"Opening the orders page to find the invoice\"")
        out = []
        for t in tools:
            p = t["function"].get("parameters") or {}
            props = p.get("properties")
            tool = self.app.tools.resolve(t["function"]["name"])[0] if isinstance(props, dict) and "step" not in props else None
            if tool is not None and tool.group in groups:
                t = {**t, "function": {**t["function"], "parameters": {**p, "properties": {**props, "step": {"type": "string", "description": desc}}}}}
            out.append(t)
        return out

    def _device_name(self, args: dict) -> str:
        nid = (args or {}).get("device_id") or (args or {}).get("node_id")
        if not nid:
            return ""
        r = self.db.one("SELECT display_name FROM nodes WHERE node_id=?", (nid,))
        return (r and r["display_name"]) or str(nid)

    def _core_place(self, cname: str, tool: Any) -> str:
        """在 Core 这台机器上跑的命令、读写的工作区文件：活动行写「在云电脑上 / 在这台电脑上」（T7-1：用户看得出活落在哪）。
        设备命令（device.invoke、computer）由 _device_name 写设备名，这里不管。"""
        if not (cname.startswith(("exec.", "artifact.")) or cname in ("file.write", "file.edit")) or (tool is not None and tool.location != "core"):
            return ""
        from ..works.workplace import label

        return label(self.app)

    def _take_step(self, tool: Any, args: dict) -> str:
        """取出模型写的 step（不交给工具本身）；工具自己声明了 step 参数的不动。"""
        if "step" not in args or (tool is not None and "step" in ((tool.parameters or {}).get("properties") or {})):
            return ""
        s = args.pop("step")
        n = int(design.policy("tools").get("step_arg.max_chars", 80))
        s = re.sub(r"\s+", " ", s if isinstance(s, str) else "").strip()
        return s[:n - 1] + "…" if len(s) > n else s

    def silent(self, name: str, args: dict | None = None) -> bool:
        """不显示的工具：Tool.silent（chat 的 react 动作）或 soul 的 avatar.* 前缀（RC-TOOL-6）。按 args.action 解析到动作。"""
        return self.app.tools.silent(name, args)

    def note_phone_use(self, name: str, args: dict, ctx: ToolContext) -> None:
        """只记账：本轮调过 phone.use（回复核对的事实表看它）。模型选了什么工具就用什么，不退回、不改写（R4）。"""
        if self.app.tools.display(name, args) == "phone.use":
            ctx.turn["phone_used"] = True

    def unseen_call(self, tool: Any, name: str, args: dict, ctx: ToolContext, cname: str) -> dict | None:
        """调了按需加载、还没加载的组（模型没看到它的 schema）：先替他加载，下一步起就带完整 schema；参数已经齐的照常执行，
        缺的把完整用法放进报错交回，照着再调一次（不靠提示词让他记得先 tool_search）。"""
        reg = self.app.tools
        if ctx.origin == "workflow" or not reg.unseen(tool, self.app, ctx):
            return None
        reg.load_groups(self.app, ctx.session_id, [tool.group])
        # 别名参数在 Tool.prepare 里才换成现名的（message.send 的 recipient），按 missing_required 的口径不算缺
        miss = reg.missing_required(name, args) if tool.base or canonical(name) in reg.aliases() else \
            [k for k in ((tool.parameters or {}).get("required") or []) if k not in args]
        base = reg._tools.get(tool.base or tool.name)
        if not miss or base is None:
            return None
        return {"error": f"{cname} 的说明刚加载好，缺参数 {', '.join(miss)}，按下面的用法再调一次：\n{reg.guide(base, ctx.audience, ctx.depth, self.app, ctx)}"}

    async def exec_tool(self, call_id: str, name: str, args: dict, ctx: ToolContext, message_id: str, *,
                        progress: TurnProgress | None = None) -> dict:
        if ctx.origin == "participant":  # Participant 只参与对话：执行入口自身硬拦，不能靠上层不下发工具
            fail = toolfail.make(toolfail.Kind.DENIED, tool=name, detail="Participant 不能调用工具")
            result = {**self._fail_result(fail), "not_run": True}
            content = json.dumps(self._seal_exit(name, result), ensure_ascii=False, default=str)
            return {"id": call_id, "name": name, "args": {}, "status": "denied", "content": content}
        args = self.app.tools.fill_action(name, args)  # 漏填 action（exec{command}、file{path}、file{read:{…}}）：从参数认出动作，不白走一步
        self.note_phone_use(name, args, ctx)
        reg = self.app.tools
        tool = reg.get(name, args)
        args = dict(reg.coerce_scalars(name, reg.decode_json_args(name, args)))
        if tool is not None and not ctx.turn.get("project_id"):  # file / exec 没给 device_id 时落在哪台设备：选路层定（venue.aim），之后的显示、核验、记录都按补好的参数走
            from . import venue

            args = venue.aim(self.app, ctx, tool.name, args)
            # 点名的设备没答心跳、连接还在：先试一次，醒了照常执行，没醒由工具照实报「没响应」（没点名设备的工具在各自选设备前试）
            await rouse_named(self.app, str(args.get("device_id") or args.get("node_id") or "").strip())
        step = self._take_step(tool, args)
        cname = tool.name if tool else self.app.tools.display(name, args)
        lang = i18n.effective(self.app)
        ctx.turn["doing"] = loopguard.doing(cname, self.app.redactor.redact_obj(args, lang), self._device_name(args) or self._core_place(cname, tool),
                                            loopguard.repeats(ctx, cname, args) + 1, lang)
        step = step or ctx.turn["doing"]  # 模型没写 step：顶栏显示命令摘要（N2：12 分钟只看到「正在处理…」）
        if progress and step and not self.silent(name, args):
            self._step[ctx.session_id] = step
            progress.emit_status(ctx.session_id)
        try:
            return await self._exec_tool(call_id, name, args, ctx, message_id, tool, progress)
        finally:
            if progress and step and self._step.get(ctx.session_id) == step:
                self._step.pop(ctx.session_id, None)
                progress.emit_status(ctx.session_id)

    async def _emit_tool_event(self, kind: str, payload: dict) -> None:
        """事件一旦开始提交，等写入与派发结算后再传递取消，避免半对事件。"""
        task = asyncio.create_task(self.bus.emit_async(kind, payload))
        cancelled = None
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError as exc:
                cancelled = exc
        task.result()
        if cancelled is not None:
            raise cancelled

    async def _exec_tool(self, call_id: str, name: str, args: dict, ctx: ToolContext, message_id: str, tool: Any, progress: TurnProgress | None) -> dict:
        try:
            return await self.exec_tool_body(call_id, name, args, ctx, message_id, tool, progress)
        except asyncio.CancelledError:
            rt = ctx.turn.get("running_tool") or {}
            if ctx.origin != "workflow" and rt.get("id") == call_id:  # 已发过 tool_started、没跑完就被停下：补一个 cancelled，端上不把它当成成功（K9）
                await self._emit_tool_event(DELTA_TOOL_COMPLETED, {"session_id": ctx.session_id, "message_id": message_id, "tool_call_id": call_id, "name": rt.get("name"),
                                                     "status": "cancelled", "summary": i18n.t("tool.cancelled", i18n.effective(self.app))})
            raise

    def _idem_key(self, tool, ctx: ToolContext, cname: str, args: dict) -> tuple[str, str, str] | None:
        """定时任务运行里的对外动作（要审批的发送 / 付款）→ (重试链根, 本次运行 id, 幂等键 cname)；不是这类 / 查不到链 = None。"""
        if ctx.origin != "schedule" or not ctx.job_id or tool is None:
            return None
        approval = effective_approval(tool.name, tool.approval_fn(self.app, args) if tool.approval_fn else tool.approval)
        if not run_ledger.tracked(cname, approval, args):
            return None
        chain = run_ledger.chain_root(self.app, ctx)
        return (chain[0], chain[1], cname) if chain else None

    def _idem_done(self, tool, ctx: ToolContext, cname: str, args: dict) -> dict | None:
        k = self._idem_key(tool, ctx, cname, args)
        return run_ledger.seen(self.db, k[0], cname, args, k[1]) if k else None

    def _idem_record(self, tool, ctx: ToolContext, cname: str, args: dict, status: str, shown_args: dict, result: Any = None) -> None:
        unsure = tool_unknown.is_outward_unknown(result)  # 超时、结果不确定：也记一笔（state=unknown），重试时不重发（F-2）
        tried = status == "error" and not unsure and self._is_send(tool, cname, args)  # 发送类动作真失败：工具结果如实记失败，但已经尝试过，重试时不自动重发
        k = self._idem_key(tool, ctx, cname, args)
        if k:
            run_ledger.record(self.db, k[0], k[1], cname, args, steplabel.label(cname, shown_args, status="ok", lang="zh"),
                              state=tool_unknown.STATE if unsure else tool_unknown.ATTEMPTED if tried or status != "ok" else "")

    def _is_send(self, tool, cname: str, args: dict) -> bool:
        try:
            return run_ledger.send_kind(cname, effective_approval(tool.name, tool.approval_fn(self.app, args) if tool.approval_fn else tool.approval), args)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 原 best-effort 捕获，收窄后保持静默
            return False

    async def _prepare(self, tool: Any, ctx: ToolContext, args: dict) -> dict | None:
        """送审前补全参数（Tool.prepare）：就地换成补好的参数，审批卡和执行都用它；不该出卡时返回给模型的结果。"""
        from ..base.tool_api import Refused

        try:
            new = await tool.prepare(self.app, ctx, dict(args))
        except Refused as e:
            return e.result
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:  # 补不全就不出卡：卡上没写全的不能批
            log.exception("tool prepare %s", tool.name)
            return {"error": f"送审前没能确认收件人（{type(e).__name__}），没有发；稍后再试"}
        args.clear()
        args.update(new)
        return None

    def _scope_error(self, tool: Any, ctx: ToolContext, cname: str) -> "toolfail.Fail | None":
        """这次调用在范围上允不允许（受众 / 深度 / 子 agent 白名单）。本地执行和转发到另一台 Core 之前都过这同一道：
        受限的上下文不能因为「这一步在远端跑」就拿到比本地更宽的工具范围。
        返回结构（不是一句话）：受众 / 深度不放行是 audience_denied，白名单不放行是 denied——和 tools.resolve_fail 同一套 kind，
        免得两处措辞再次分叉（R4）。"""
        if tool is None or ctx.origin == "workflow":
            return None
        if ctx.audience not in tool.audiences or not tool.depth_ok(ctx.depth):
            return toolfail.make(toolfail.Kind.AUDIENCE_DENIED, tool=cname, subject=str(ctx.audience),
                                 detail=f"{cname} 在这类会话里不可用")
        if ctx.allow is not ALLOW_ALL and tool.actions is None and not allowed(ctx.allow, cname):
            return toolfail.make(toolfail.Kind.DENIED, tool=cname, subject=str(ctx.agent_type or ""),
                                 detail=f"{cname} 不在你这类子 agent（{ctx.agent_type}）能用的工具里，做不了的写进结果交回")
        return None

    def _fail_result(self, f: "toolfail.Fail", *, groups: list[str] | None = None) -> dict:
        """失败结果的唯一造法：error 一句事实 + fail 结构 + user_wording（toolfail.guidance 的唯一出口）+ hint（按 kind 分段）。
        模型不该从措辞里猜原因，所以 kind 一定在结构里；用户话术也只有这一份。"""
        hint = runtime_text("tool_unavailable", str(f.kind), subject=f.subject or f.tool, module=f.subject or f.tool,
                            tool=f.tool, kind=str(f.kind))
        if f.kind == toolfail.Kind.UNKNOWN_TOOL and groups:
            hint = f"{hint}\n可用的组：{', '.join(groups)}（没看到说明的组先用 tool_search 加载）" if hint else \
                f"未知工具 {f.tool}，可用的组：{', '.join(groups)}（没看到说明的组先用 tool_search 加载）"
        return toolfail.result(f, hint=hint)

    def _bind_secrets(self, cname: str, args: dict) -> "safety.SecretBinding":
        """结构化 Secret 传递（C5-15）：把参数里的 SECRET_ 代号绑成「参数模板 + 受控真值通道」，就地换掉 args。
        卡上、审批记录、执行用的都是同一份模板；真值只在执行那一下随 oscompat.secret_env_scope 进子进程环境，
        不再用 reveal_obj 把明文插进 shell 命令文本（那样含 ; | $() 的密码就能改掉命令结构）。"""
        bound = self.app.redactor.bind(cname, args)
        if bound.bound and isinstance(bound.args, dict):
            new = dict(bound.args)  # 只把 args 换成**模板**（真值不进参数）：卡、审批记录、哈希都看这一份
            args.clear()
            args.update(new)
        return bound

    def _approval_digest_problem(self, cname: str, args: dict, approval_id: str | None) -> str | None:
        """执行前强验一致（C5-15）：审批记录里的「工具 + 参数模板 + 密文引用集」必须与此刻要执行的那一份逐项一致，否则拒绝执行。
        三处对齐：库里那张卡自己的 execution_payload（sentinel 保存送审参数的那一列）、送审时写进卡里的规范哈希、
        以及此刻即将交给 handler 的参数模板。用户在卡上改过参数时（edited_payload）以库里那份为准——改后的就是新的授权。"""
        red = self.app.redactor
        now = red.approval_digest(cname, args)
        if not approval_id:
            return None
        row = self.db.one("SELECT tool, execution_tool, execution_payload, payload, edited_payload, card FROM approvals WHERE approval_id=?", (approval_id,))
        if not row:
            return "审批记录不存在，已拒绝执行"
        try:
            stored = json.loads(row["execution_payload"] or row["payload"] or "{}")
            card = json.loads(row["card"] or "{}")
        except (TypeError, ValueError):
            return "审批记录里的执行参数读不出来，已拒绝执行"
        if red.approval_digest(row["execution_tool"] or row["tool"], stored) != now:
            return "执行参数与审批记录不一致（工具 / 参数模板 / 密文引用集任一不同），已拒绝执行"
        sealed = card.get("sec_digest") if isinstance(card, dict) else None
        if sealed and sealed != now:
            # 编辑过的卡（R5）：用户在卡上改过参数之后，sentinel 造的替换行把**旧卡**整个带过来（replaces），旧卡的 sec_digest
            # 是改之前那份模板的哈希，而替换行的 edited_payload 是 NULL。拿旧哈希判「不一致」等于说「这张卡改过就永远执行不了」
            # ——卡已经批过、grant 也写了，功能上成了硬故障。改后的参数（execution_payload，上面已强验与此刻要执行的一份相同）
            # 就是新的授权：把规范哈希按它重算并写回卡上，下一次比对看的就是这一份。
            if row.get("edited_payload") or (isinstance(card, dict) and card.get("replaces")):
                self._reseal_approval_digest(approval_id, card, now)
            else:
                return "参数模板的规范哈希与送审时不一致，已拒绝执行"
        return None

    def _reseal_approval_digest(self, approval_id: str, card: dict, digest: str) -> None:
        """把编辑后重算的规范哈希写回卡上（R5）：卡、审批记录、执行参数三处继续指向同一份模板。
        写不上不影响这次执行（上面已经逐项验过），下一次比对仍会按「编辑过」放行并再试一次写回。"""
        try:
            from ..tasking import sentinel as _sentinel
            _sentinel.reseal_card_digest(self.db, approval_id, card, digest)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 只是把哈希对齐，写不上不该把已批准的调用拦下
            log.warning("审批卡规范哈希写回失败 approval=%s", approval_id, exc_info=True)

    def _seal_exit(self, cname: str, result: Any, *, whole: bool = False) -> Any:
        """工具结果的**唯一封章处**（X2-04 / R5）：本机回包与远端回包都从这里过 `toolresult.normalize`。
        whole=False：普通工具回包，按回包形状算业务结论（退出码 + 正文报错信号 / 节点回包的 ok + outcome）。
        whole=True：远端工具记录（{id,name,args,status,content}），正文是字符串——按 content 里的回包算，信封盖在记录顶层。
        以前远端这条是直返（`return await hybrid.…`），回来的是「ok:true + result.outcome:failed」却没有任何
        business_status，正是 X2-04 要治的「节点回包被判成功」。远端回包一律盖章（不只是「有话要说」时）。"""
        if not whole:
            return toolresult.seal(cname, result)
        if not isinstance(result, dict):
            return result
        st = str(result.get("status") or "")
        body: Any = result.get("content")
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except ValueError:
                body = None
        if isinstance(body, dict):
            env = toolresult.normalize(cname, body)  # 云端已经盖过章的照章读（normalize 幂等）
        elif st in ("error", "cancelled", "denied"):
            env = toolresult.failed_envelope(str(result.get("content") or result.get("error") or "远端没有交回结果"),
                                             transport_ok=st != "denied")
        else:
            env = toolresult.Envelope(business_status=toolresult.SUCCEEDED)
        return toolresult.stamp(result, env)

    async def _remote_exit(self, call_id: str, cname: str, record: dict, ctx: ToolContext, shown_args: dict, message_id: str, quiet: bool) -> dict:
        """远端正文已经处理过。工具事件与本机一样由执行器配对，参数以本机发起调用时的安全副本为准。"""
        out = self._seal_exit(cname, record, whole=True)
        ctx.turn.pop("running_tool", None)
        if not quiet:
            await self._emit_tool_event(DELTA_TOOL_COMPLETED, {"session_id": ctx.session_id, "message_id": message_id,
                                           "tool_call_id": call_id, "name": cname, "status": out.get("status", "error"),
                                           "summary": str(out.get("content", ""))[:300]})
            if self._turn_tool.get(ctx.session_id, ("", ""))[1] == call_id:
                self._turn_tool.pop(ctx.session_id, None)
        return {**out, "id": out.get("id") or call_id, "args": shown_args}

    async def exec_tool_body(self, call_id: str, name: str, args: dict, ctx: ToolContext, message_id: str, tool: Any, progress: TurnProgress | None) -> dict:
        cname = tool.name if tool else self.app.tools.display(name, args)  # 显示名 工具.动作（file.read）：事件、审批、活动显示都用它
        lang = i18n.effective(self.app)
        bound = self._bind_secrets(cname, args)
        # 带密文代号的「没执行」（R5）：单引号里的槽 shell 不展开（命令拿到字面量却回成功）、代号在本地库里查不到。
        # 两条都在**执行与远端转发之前**拒，并且走同一个出口（下面 early → 出口封章），不再各写一个裸 return。
        early: tuple[str, dict] | None = None
        refusal = safety.secret_refusal(bound, lang)
        if refusal is not None:
            early = ("denied", refusal)
        scope_err = None if early else self._scope_error(tool, ctx, cname)  # 范围判断在选择本地 / 远端之前：远端不是旁路
        # 替换任务闸放在**远端转发之前**（C5-14）：混合模式以前在这一步直接 return，本机登记的「能力不在」缺口远端看不见，
        # 模型照样换一个工具把同一件事做掉。现在本地 / 远端走同一个判定点，远端不是旁路。
        sub_block = substitution.check(self.app, tool, args, ctx, cname) if scope_err is None else None
        quiet = ctx.origin == "workflow" or self.silent(name, args)  # avatar.*、chat.react：不发工具事件，不进任何活动显示
        shown_args = self.app.redactor.redact_obj(args, i18n.effective(self.app))  # S-PV-10：推到端上和返回入库的参数遮掉已知密钥值
        # shell_warn 只是**界面风险标注**（卡上 / 事件里的一句提示），不再充当安全闸门：真正的闸门是审批（exec_ask_all 默认每条弹窗）
        # 与 credpaths 的硬拒绝。所以这里只记日志、随 delta.tool_started 的 warnings 发出去，不改 status、不拦执行。
        warns = shell_warn.of_call(cname, args, i18n.effective(self.app))
        if warns:
            log.warning("exec 命令看起来危险（%s）session=%s：%s", "；".join(warns), ctx.session_id, str(args.get("command", ""))[:200])
        web = websteps.step(cname, shown_args, sess=websteps.session_of(self.app, ctx.session_id))  # 搜了什么 / 打开哪个网址（B8 过程看得见）
        if not quiet:
            ctx.turn["running_tool"] = {"id": call_id, "name": cname, "args": shown_args}  # 停止汇报写“停下时正在做”；正常返回时清掉，被取消时留着
            doing = ctx.turn.pop("doing", "")  # 在哪台设备上跑什么、第几次（loopguard.doing）：工具卡上显示，不只「正在处理…」
            say = steplabel.label(cname, shown_args, web=web, lang=i18n.effective(self.app), device=self._device_name(args) or "")  # 一行人话：正在搜索：…
            # 同步 emit 在写锁忙时会排队，快速工具可能先落下完成事件。
            await self._emit_tool_event(DELTA_TOOL_STARTED, {"session_id": ctx.session_id, "message_id": message_id, "tool_call_id": call_id, "name": cname,
                                               "args": preview_args_whole(shown_args), **({"warnings": warns} if warns else {}), **({"doing": doing} if doing else {}),
                                               **({"web": web} if web else {}), "label": say, **({"step": ctx.turn["step_no"]} if "step_no" in ctx.turn else {})})
            if progress:
                self._turn_tool[ctx.session_id] = (say, call_id)
                progress.turn_phase(ctx.session_id, "tool", say, call_id)
        status, result, extra = "ok", None, {}
        # 评测沙箱（PAM_TEST_MODE=1 且 PAM_TEST_NO_WEB=1）：UI / 出网类工具直接回结构化的 unsupported_in_sandbox，
        # 不执行、不重试、不换别的工具顶替。非测试模式 unsupported_tool_result() 恒 None，这条分支一次都不进。
        sandbox_blocked = test_sandbox.unsupported_tool_result(self.app, cname, args)
        remote: dict | None = None  # 远端回包（已成形的工具记录）：正文已是字符串，出口只盖封章，不再序列化一遍
        hybrid = getattr(self.app, "hybrid", None)
        if sandbox_blocked is None and not ctx.turn.get("project_id") and not early and scope_err is None and sub_block is None and tool and hybrid and hybrid.should_remote(tool, args, ctx):
            from ..hybrid.remote import RemoteError
            if bound.bound:  # 远端 Core 拿不到这里的受控环境变量：带密钥的调用不跨节点执行（宁可换本机，也不发明文）
                early = ("denied", {"error": "这次调用要用密钥代号，跨节点执行拿不到受控真值通道：改在本机执行，或让用户重新给值",
                                    "code": "secret_remote_refused", "not_run": True,
                                    "user_wording": "这一步要用密钥，跨设备执行拿不到密钥，所以没有执行；改成在这台机器上做就行。",
                                    "hint": "不要换一种说法再调一次：跨节点拿不到受控真值通道，改用本机同类工具。"})
            else:
                try:
                    remote = await hybrid.execute(call_id, tool, args, ctx, message_id)
                except asyncio.CancelledError:
                    if hybrid.sleeping:  # 休眠交给云端继续执行，不发本机取消结果。
                        ctx.turn.pop("running_tool", None)
                    raise
                except RemoteError as e:
                    early = ("error", {"error": f"{e.code}: {e}"})
        if early is not None:  # 带密文代号的拒绝（R5）：不是失败，是没做；照样从出口出去（business_status=not_run）
            status, result = early
        elif sandbox_blocked is not None:
            status, result = "error", sandbox_blocked
        elif remote is not None:  # 远端回包：同一个封章函数，远端「ok:true + result.outcome:failed」不再被判成功（X2-04 / R5）
            return await self._remote_exit(call_id, cname, remote, ctx, shown_args, message_id, quiet)
        elif tool is None:
            # 用不了 / 没有它：由注册表说清是哪一种（没注册 / 模块关 / 模块没开放 / 工具开关 / 受众），不再压成一句「未知工具」（R4）
            _, why = self.app.tools.resolve_fail(name, ctx, args, modules=self.app.modules)
            why = why or toolfail.make(toolfail.Kind.UNKNOWN_TOOL, tool=name, detail=f"未知工具 {name}")
            status = "error"
            sens = self.app.modules.sensitive_off(cname, args)  # 高敏手机能力按用途归属（比前缀归属更准）：告诉模型是哪一项没打开
            if sens is not None and why.kind != toolfail.Kind.AUDIENCE_DENIED:
                result = self.app.modules.off_result(sens)
            elif why.module:  # 模块关着 / 没开放：模块层出结果（kind + subject + 按 kind 分的 hint），和别的模块闸同一份
                result = self.app.modules.off_result(why.module)
            else:
                groups = sorted({t.group for t in self.app.tools.for_audience(ctx.audience, ctx.depth)})
                result = self._fail_result(why, groups=groups if why.kind == toolfail.Kind.UNKNOWN_TOOL else None)
        elif scope_err is not None:  # 范围（受众 / 深度 / 白名单）的判断和远端选择之前是同一份，先报它
            status, result = "error", self._fail_result(scope_err)
        elif (refused_why := authorize(self.app, ctx, tool, cname, args)) is not None:
            status, result = "error", self._fail_result(toolfail.make(toolfail.Kind.DENIED, tool=cname, detail=refused_why))
        elif (shut := next((n for n in widget_tools.entries(self.app, cname, args) if not self.app.modules.tool_ok(n)), None)):
            status, result = "error", {"error": f"这类结果现在出不了：{shut} 已在设置里关掉"}  # 开关按实际出的东西判，新旧入口一致
        elif (late := self.unseen_call(tool, name, args, ctx, cname)) is not None:
            status, result = "error", late
        elif (missing := self.app.tools.missing_required(name, args)):
            status, result = "error", {"error": f"{cname} 缺少参数：{', '.join(missing)}"}
        elif (off := self.app.modules.call_off(cname, args)) is not None:  # 这次调用按用途归的功能关着（通用入口也受模块管，DEC-20）
            status, result = "error", self.app.modules.off_result(off)
        elif sub_block is not None:  # 本轮有「能力不在」的缺口，这一步却换工具做同一件事：先由用户选定，不替他换（判定在远端转发之前，见上）
            status, result = "error", sub_block
        elif (staged := stage(self.app, ctx, tool, cname, args)) is not None:
            # 同意分级（W2）：这个动作会留下长期的东西（effect=commit / follow-up），而这一轮他的话只够听方案 / 根本没有他的话——
            # 不执行，落成一条提议（卡已经出了）。按成功回执交回（status=ok，结果里 staged=true），不是报错：
            # 模型照常写回复，只是不能再说「已经建好了」。位置：authorize 之后（被拒的调用不留提议）、参数与开关校验之后
            # （缺参数 / 模块关着的不该变成一张卡）、prepare 与 sentinel.gate 之前（否则先出审批卡再出提议卡 = 双卡）。
            status, result = "ok", staged
        elif tool.prepare and (refused := await self._prepare(tool, ctx, args)) is not None:
            status, result = "error", refused
        elif (idem := self._idem_done(tool, ctx, cname, args)) is not None:  # 定时任务重试：同一条重试链里更早那次已经做成了同样的对外动作，不重复做、不再出卡（R-04）
            status, result = tool_unknown.replay(idem, cname)
        else:
            approval = tool.approval_fn(self.app, args) if tool.approval_fn else tool.approval
            if approval != tool.approval:
                from dataclasses import replace

                tool_for_gate = replace(tool, approval=approval)
            else:
                tool_for_gate = tool
            # 审批记录里存的是「工具 + 参数模板 + 密文引用集」这一份（args 已绑定成模板）：digest 是它的规范哈希，
            # 恢复 / 编辑 / 换设备之后都拿它强验一次，参数被换掉就不执行（C5-15）
            ctx.turn["approval_execution"] = {"tool": cname, "args": args, "digest": bound.digest}
            ctx.turn["tool_call_id"] = call_id  # comm.send 用它做 client_msg_id（工具重试不重复投递）
            ctx.turn["message_id"] = message_id  # 发起这次调用的助手消息：浏览器任务送审时把卡挂在它后面（cards-approval CA-04）
            card_extra = {"sec_digest": bound.digest} if bound.bound else None  # 审批记录里也存一份规范哈希（走卡那一列，不改表结构）
            if approval == "never" and (lan_extra := await lan_guard.card_extra(self.app, ctx, cname, args, i18n.effective(self.app))):
                card_extra = {**(card_extra or {}), **lan_extra}
                from dataclasses import replace

                tool_for_gate, approval = replace(tool, name=lan_guard.TOOL, approval="ask"), "ask"  # 读过外来内容后命令访问内网 / 本机：先出卡问
            act = stop_report.begin(ctx, cname, args, effective_approval(tool.name, approval))  # 停止汇报要读的本轮有后果动作
            gate = await self.app.sentinel.gate_for_turn(tool_for_gate, args, ctx, message_id=message_id, card_extra=card_extra, later_ok=True)  # 等卡时用户说话（打字或点卡）要能马上交给模型（M65）
            stop_report.gated(act, gate.decision, gate.allowed, gate.approval_id)
            extra = {"approval": {"decision": gate.decision, "reason": gate.reason, "approval_id": gate.approval_id}, "_gate": gate}
            if not gate.allowed:
                status = "denied"
                result = sentinel.blocked_result(gate, hint=deny_hint(gate.decision))
            elif (off := self.app.modules.call_off(cname, gate.args)) is not None:  # 等批准的工夫里功能被关了：批了也不做（DEC-20）
                from ..modules.halt import reason as halt_reason

                status, result = "error", {**self.app.modules.off_result(off), "error": f"{halt_reason(self.app)}（{off}）"}
            else:
                k = self._idem_key(tool_for_gate, ctx, cname, gate.args)
                claimed = run_ledger.claim(self.db, k[0], k[1], cname, gate.args, "待执行：" + cname, state=tool_unknown.STATE) if k else None
                if claimed is not None:  # 闸门等批期间账上已有异 run 记录或 pending：不执行、不覆盖赢家，走原 replay
                    status, result = tool_unknown.replay(claimed, cname)
                    stop_report.finished(act, status, result)
                else:
                    try:
                        if gate.approval_id:
                            ctx.turn["approved_dispatch"] = {"request_id": gate.approval_id, "invocation_id": call_id,
                                                             "execution": ctx.turn["approval_execution"]}
                        limit = tool.timeout_s or self.cfg.tool_timeout_s
                        # 执行前强验一致（C5-15）：卡上 / 审批记录里那份「工具 + 参数模板 + 密文引用集」必须与此刻要执行的一模一样
                        mismatch = self._approval_digest_problem(cname, gate.args, gate.approval_id)
                        if mismatch:
                            status, result = "denied", {"error": mismatch, "not_run": True, "approval_id": gate.approval_id}
                        else:
                            # 这次调用自己的钟：只扣它自己里面等审批 / 等资源的时间（danger.gate 在 exec.run 里等卡），本轮之前批卡等的时间不顺延它
                            # 真值只走受控环境变量（shell 工具的命令文本里是 "${PAM_SECRET_…}" 槽），不再把明文插进参数（C5-15）
                            live = self.app.redactor.bind(cname, gate.args)  # 按最终批准的参数重绑：编辑过的卡拿到的是编辑后的真值
                            # 密文真值只在这条执行链自己的 task 上生效（R5）：作用域在子任务内部挂（secret_call），
                            # 所以创建子任务的那一层从头到尾没有真值——作用域里 await 期间 bg.spawn / 看门狗起的后台作业
                            # 拿到的是 ContextVar 副本，但持有者不是它们，child_env 不给真值。
                            target_app = self.app
                            if ctx.turn.get("project_id"):
                                from ..project.chat import file_app
                                target_app = file_app(self.app, ctx, cname, live.exec_args)
                            result = await run_clock.run_child(lambda: oscompat.secret_call(live.env, lambda: tool.handler(target_app, ctx, live.exec_args)), limit)
                            if target_app is not self.app and isinstance(result, dict) and result.get("path") and not outcome.failed(result):
                                ctx.turn["project_reads" if cname == "file.read" else "project_writes"].add(result["path"])
                            # 唯一出口盖业务层信封（X2-04）：节点 / 手机 / 命令三条路径同一判据，Mac 的 exec 回包也能被判成 failed
                            result = self._seal_exit(cname, result)
                        # 顶层 error 有内容就算失败（带不带别的说明键都一样）：见 outcome.failed
                        # （bugs-0.3.8 C5：节点工具全部离线时工具卡显示成功；goal.loop_start / browser.stop 同类）
                        if outcome.failed(result):
                            status = "error"
                    except (GroupError, RpcError) as exc:
                        status, result = "denied", {"code": exc.code, "error": exc.message if isinstance(exc, GroupError) else str(exc)}
                    except run_clock.Overdue:
                        status, result = "error", tool_unknown.timeout(cname, limit, tool_unknown.outward(tool_for_gate, approval))
                    except OutcomeUnknown as e:
                        status, result = tool_unknown.replay({"state": tool_unknown.STATE, "label": cname}, cname)
                        result["error"] = str(e)
                    except MCPError as e:
                        status, result = "error", {"error": str(e) or "MCP 工具调用失败", "code": "mcp_error",
                                                   "reason": getattr(e, "kind", "other")}
                    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:  # 原 best-effort 捕获，收窄后保持静默
                        status, result = "error", {"error": f"{type(e).__name__}: {e}"}
                    if isinstance(result, dict) and result.get("not_run") and result.get("decision"):
                        # 工具内的审批发生在外层放行之后，这次实际决定要跟随内层卡。
                        status = "denied"
                        extra["approval"] = {k: result[k] for k in ("decision", "reason", "approval_id")}
                        stop_report.gated(act, result["decision"], False, result["approval_id"])
                    else:
                        stop_report.finished(act, status, result)
                    try:
                        self._idem_record(tool_for_gate, ctx, cname, gate.args, status, shown_args, result)
                    except OperationFailed as e:
                        status, result = tool_unknown.replay({"state": tool_unknown.STATE, "label": cname}, cname)
                        result["error"] = f"{e}；动作可能已执行，本次运行禁止自动重试，请用户确认"
                        stop_report.finished(act, status, result)
                try:
                    self.app.sentinel.after_run(gate.approval_id, status, result)  # 卡上「已批准」后面写结果（T-184）
                except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 写不上卡不影响这次调用
                    log.exception("approval outcome %s", gate.approval_id)
        pending = self.db.one("SELECT approval_id FROM approvals WHERE source_session_id=? AND owner_id=? AND invocation_id=? AND execution_state IN ('pending','ready')",
                              (ctx.session_id, ctx.turn_id or ctx.session_id, call_id))
        if pending:
            from dataclasses import replace
            self._approval_contexts[pending["approval_id"]] = replace(ctx, turn=dict(ctx.turn))
        receipt = False
        if tool is not None and status != "denied":
            from ..tasking.sentinel import receipt_only

            receipt = receipt_only(tool, extra.get("_gate"))
            hint = getattr(extra.get("_gate"), "hint", None)
            if hint and status == "ok" and isinstance(result, dict) and self.app.modules.enabled("permissions"):
                result = {**result, "permission_hint": hint}
        extra.pop("_gate", None)
        if isinstance(result, dict):  # 工具结果出口：先盖业务层信封（唯一出口，X2-04），再失败补上 kind 结构、登记能力缺口给替换任务闸
            result = self._seal_exit(cname, result)
            fail_ = toolfail.normalize(cname, result, status=status)
            if not fail_.ok:
                result = toolfail.attach(result, fail_)
                # 失败回包与 manifest 同源（CORE-ARCH-6）：原生没连但手机通道开着时，把 channels / fallback_hint
                # 写进回包本身，别让「这版还没开放」跟同一轮的「这一轮每个领域走哪条通道」在一个上下文里打架。
                result = capabilities.annotate_failure(self.app, cname, result, audience=ctx.audience, depth=ctx.depth)
                substitution.note(ctx, cname, result, int(ctx.turn.get("step_no") or 0))
        raw = result
        result = self.app.redactor.redact_obj(result, lang)  # S-PV-10：序列化之前按原值遮（值里有引号、反斜杠时转义后就对不上了）
        content = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
        content = self.app.redactor.redact(content, lang)  # 再按转义形式遮一遍；summary 推到端上，先遮再截
        label = safety.external_label(cname, args, lang, raw) if status in ("ok", "error") and tool is not None else None
        if label:  # S-IJ-8：外部来源的结果（出错时的错误文字也可能带页面原文）包随机 id 标记；大小在包完之后计，标记也属于模型看到的正文
            content = safety.wrap_external(content, label, lang)
            if not receipt:  # 真读到了外来内容（包了标记的才算）：之后这一轮建定时 / 触发等先问（sentinel.outside_seen 读它，T-042）
                ctx.turn.setdefault("outside_read", label)
            ctx.turn.setdefault("external_seen", label)  # 后台这一轮读过外部内容：之后不在用户设备上动手（bg_guard，T-047）
            lan_guard.mark(ctx.turn, cname, args, label)  # 之后命令访问内网 / 本机要先问
        limit_bytes = tool_result_limits()["max_bytes"]
        size_bytes = len(content.encode("utf-8"))
        if size_bytes > limit_bytes:
            hints = {
                "file.read": "用 file.read 减小 limit，按 next_offset 接着读；单行过长用 exec.run 按字节分段取。",
                "memory.get": "文件 ref 用具体的 #L起-L止 缩小范围；chat/claim 用 memory.search 缩小检索范围。",
                "exec.run": "用 head、sed -n 或 grep 缩小输出；若有 output_path，用 file.read 分页读取，不要重复执行有副作用的命令。",
            }
            result = {"error": "result_too_large", "code": "result_too_large",
                      "message": "结果超过单条上限，正文没有交给模型。请分段读取或缩小输出范围。",
                      "size_bytes": size_bytes, "limit_bytes": limit_bytes,
                      "how_to_continue": hints.get(cname, "缩小查询范围或使用工具的分页参数重新读取。")}
            if isinstance(raw, dict):
                result.update({k: raw[k] for k in ("exit_code", "returncode", "output_path", "proc_id") if k in raw})
            result = self.app.redactor.redact_obj(result, lang)
            content = self.app.redactor.redact(json.dumps(result, ensure_ascii=False, default=str), lang)
            status = "error"
        summary = content[:300]
        if web:
            web = websteps.step(cname, shown_args, result, websteps.session_of(self.app, ctx.session_id))
            if status != "ok" and "error" not in web:
                web["error"] = status
            extra["web"] = web
        if cname == "phone.use" and (ph := phone_card.final(self.app, raw)):  # 手机任务卡这次调用结束时的样子（同 web，刷新后照它画）
            extra["phone"] = self.app.redactor.redact_obj(ph, lang)
        ctx.turn.pop("running_tool", None)
        if not quiet:
            done_say = steplabel.label(cname, shown_args, status=status, why=steplabel.reason(result) if status == "error" else "",  # 没做成：说没做成什么、原因一句话
                                       web=extra.get("web"), lang=lang, device=self._device_name(args) or "")
            await self._emit_tool_event(DELTA_TOOL_COMPLETED, {"session_id": ctx.session_id, "message_id": message_id, "tool_call_id": call_id, "name": cname,
                                             "status": status, "summary": summary, **extra, "label": done_say})
            if self._turn_tool.get(ctx.session_id, ("", ""))[1] == call_id:
                self._turn_tool.pop(ctx.session_id, None)
        ctx.turn.pop("approved_dispatch", None)
        known = {"_device": dev} if (dev := outcome.device_of(raw)) and raw.get("online") is not False else {}
        if outcome.is_unknown(raw):
            known["outcome"] = raw["outcome"]
        return {"id": call_id, "name": cname, "args": shown_args, "status": status, "content": content, **extra, **known}

SEARCHES = ("web_search", "browser.search")
QUERY_PUNCT = ".,;:!?\"'()[]{}<>，。；：！？、“”‘’（）《》【】"  # 查询词两端去掉的标点（中间的 + # . 保留：C++、C#、node.js）
OPENS = ("web_fetch.open", "browser.open")
WEB_FETCH_LOOKUPS = ("web_fetch.find", "web_fetch.cite")
WRAP_AT = 3  # 剩这么多步时要求停止搜索、开始收尾
NOTE_FROM = 4  # 第 5 步起附每步摘要（短回合不受影响）


# 出处：nanoMuse nanomuse/server/webui.py _preview_args（GPL-3.0-or-later，commit f86708a）；改为逐层截字符串、保留结构
def preview_args_whole(v: Any, limit: int = 400) -> Any:
    """delta.tool_started 的参数预览：超过 limit 的字符串截断并注明还剩多少字（file.write 的整篇正文不再整条推给所有端、留进 events 表）。"""
    if isinstance(v, str):
        return v[:limit] + f"… [+{len(v) - limit} chars]" if len(v) > limit else v
    if isinstance(v, dict):
        return {k: preview_args_whole(x, limit) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [preview_args_whole(x, limit) for x in v]
    return v


def canon_args(name: str, args: dict) -> str:
    """去重键：搜索按归一化查询词（小写、去标点、词排序），打开网页按 URL（去掉片段和末尾斜杠），其余按参数 JSON 保留正文读取范围。"""
    if name in SEARCHES:
        # TA-F5：按空白切词、只去两端标点（\w+ 会把 C++ 切成 c、和 C 搜索撞成同一个键）
        words = (w.strip(QUERY_PUNCT) for w in str(args.get("query", "")).lower().split())
        return " ".join(sorted(w for w in words if w))
    if name in OPENS or name in WEB_FETCH_LOOKUPS:
        key = {"url": str(args.get("url", "")).split("#")[0].rstrip("/")}
        fields = ["action", "offset", "page", "ref"]
        if name in WEB_FETCH_LOOKUPS:
            fields.extend(("pattern", "quote"))
        key.update({k: args[k] for k in fields if k in args})
        return json.dumps(key, sort_keys=True, ensure_ascii=False)
    return json.dumps({k: v for k, v in args.items() if k not in ("max_results", "top_k", "action", "step")}, sort_keys=True, ensure_ascii=False)



class StepBudget:
    """一轮 agent 循环的步数预算（点子执行 / 定时任务常用满 12 步：实测是不停开新搜索、新网页，同一 URL 换参数重开，且不知道还剩几步）。
    - seen/record：只读工具同参数（归一化后）本轮第二次调用时不执行，回放第一次的结果并提示；
    - note：第 5 步起（或剩 WRAP_AT 步时）把已做过的搜索/打开列成摘要并给出剩余步数；剩 WRAP_AT 步时要求停止研究、用已有材料交付；最后一步由调用方去掉工具。"""

    def __init__(self, max_steps: int, lang: str, loop: bool = False, ws: Any = None, tools: Any = None):
        self.max_steps, self.lang, self.loop = max_steps, lang, loop  # loop：目标 loop 的一圈，步数用完下一圈接着做（存状态，不赶着交付）
        self.ws = ws  # 工作区：file.read 的回放键带上文件的修改时间和大小，后台命令改过的文件再读就是新内容
        self.tools = tools  # 工具注册表：只读 / 结果易变由工具自己声明（Tool.read_only / volatile_read）；不给 = 没有只读工具，什么都不回放
        self.cache: dict[tuple[str, str], str] = {}
        self.log: list[str] = []

    def _read_only(self, n: str, args: dict) -> bool:
        return self.tools is not None and self.tools.trait(n, "read_only", args)

    def _key(self, n: str, args: dict) -> str | None:
        """回放键；None = 这次结果可能和上次不同，不回放也不记。"""
        if self.tools.trait(n, "volatile_read", args):
            return None
        key = canon_args(n, args)
        if n == "file.read":
            if args.get("device_id") or self.ws is None:  # Mac 上的文件看不到改没改
                return None
            try:
                st = self.ws.path(str(args.get("path") or args.get("file_path") or "")).stat()
            except (OSError, ValueError):
                return None
            key += f"|{st.st_mtime_ns}:{st.st_size}"
        return key

    @staticmethod
    def _cname(name: str) -> str:
        """调用方传显示名（app.tools.display）；这里只做归一，旧名原样认。"""
        from ..base.tool_api import canonical
        return canonical(name)

    def seen(self, name: str, args: dict) -> str | None:
        n = self._cname(name)
        if not self._read_only(n, args) or (key := self._key(n, args)) is None:
            return None
        hit = self.cache.get((n, key))
        if hit is None:
            return None
        msg = runtime_text("step_budget", "repeat") + "\n"
        self.log.append(f"{n}（重复，已跳过）" if self.lang == "zh" else f"{n} (repeat, skipped)")
        return msg + hit

    def record(self, name: str, args: dict, content: str, status: str) -> None:
        n = self._cname(name)
        if self._read_only(n, args):
            if status == "ok" and (key := self._key(n, args)) is not None:
                self.cache[(n, key)] = content
        elif status != "denied":  # 不是只读的调用，不管成没成（超时、中途出错也可能已经改了东西）都不再信之前读到的；只有被拦下没执行的（denied）不动
            self.cache.clear()
        key = args.get("query") or args.get("url") or args.get("path") or args.get("title") or ""
        self.log.append(f"{n} {str(key)[:80]}".strip() + ("" if status == "ok" else f" [{status}]"))

    def note(self, step: int) -> str:
        left = self.max_steps - step
        if step < NOTE_FROM and left > WRAP_AT:
            return ""
        done = "\n".join(f"- {x}" for x in self.log[-20:]) or "-"
        kind = "loop" if self.loop else "turn"  # 话术在 blocks/runtime/step_budget.md，不翻译（同 task_run）
        tail = "last" if left <= 1 else "wrap" if left <= WRAP_AT else "more"
        return runtime_text("step_budget", f"{kind}.head", step=step + 1, max=self.max_steps, left=left, done=done) + "\n" + runtime_text("step_budget", f"{kind}.{tail}")


def convert_pseudo_calls(res: Any, allowed: set[str], parsed: InlineCalls | None = None) -> None:
    """把正文里的伪工具调用转成 res.tool_calls（只认本轮可用的工具），正文只留第一个调用之前、去掉孤立标签的部分。
    parsed：流式时已经喂过同一段正文的解析器；没给或和 res.text 对不上就重新解析。上游已解析出的调用保留，正文里的同名同参不重复加。"""
    from ..model.llm import ToolCall
    from ..base.tool_api import canonical

    def key(tc: Any) -> tuple[str, str]:
        return canonical(tc.name), json.dumps(tc.args(), ensure_ascii=False, sort_keys=True)

    p = parsed if parsed is not None and parsed.raw == (res.text or "") else InlineCalls.parse(res.text or "")
    have = {key(tc) for tc in res.tool_calls or []}
    calls = []
    for name, args in p.calls:
        cname = canonical(name)
        base, _, action = cname.rpartition(".")
        if cname in allowed or name in allowed:
            tc = ToolCall(id=new_id("call"), name=cname if cname in allowed else name, arguments=json.dumps(args, ensure_ascii=False))
        elif base in allowed and action:
            # 显示名写法（file.read）：工具按「工具名 + action」注册，允许集合里只有 file
            tc = ToolCall(id=new_id("call"), name=base, arguments=json.dumps({**args, "action": args.get("action") or action}, ensure_ascii=False))
        else:
            continue
        if key(tc) not in have:
            have.add(key(tc))
            calls.append(tc)
    if p.stripped:
        res.text = p.head.rstrip() if p.after else p.head
    if calls:
        res.tool_calls = list(res.tool_calls or []) + calls
