# subagent 工具：派出、管理后台子 agent。（X35 拆分，纯搬家）
from __future__ import annotations

from typing import TYPE_CHECKING

from ...base import design
from ...base.tool_api import Action, action_tool
from ...jobs import task_steer
from .. import ToolRegistry

if TYPE_CHECKING:
    from ...app import App
    from ...base.tool_api import ToolContext


async def _spawn(app: "App", ctx: "ToolContext", a: dict) -> dict:
    task = (a.get("task") or "").strip()
    if not task:
        return {"error": "task 不能为空"}
    title = (a.get("title") or "").strip() or None
    agent_type = (a.get("agent_type") or "general").strip().lower()
    items = a.get("items")
    target_node_id = (a.get("target_node_id") or "").strip() or None
    return await app.subagents.spawn(ctx, task, title=title, agent_type=agent_type, items=items,
                                     target_node_id=target_node_id)


async def _send(app: "App", ctx: "ToolContext", a: dict) -> dict:
    agent_id = (a.get("agent_id") or "").strip()
    message = (a.get("message") or "").strip()
    if not agent_id:
        return {"error": "agent_id 不能为空"}
    if not message:
        return {"error": "message 不能为空"}
    raw_src = str(a.get("source_message_id") or "").strip() or None
    if raw_src and task_steer.resolve_source_message(app, ctx, raw_src) is None:
        return {"error": "source_message_id 不是本轮这个对话里的用户消息；回执没有记，也没有把话转出去", "code": "bad_request"}
    return app.subagents.send(ctx, agent_id, message, source_message_id=raw_src)


async def _list(app: "App", ctx: "ToolContext", a: dict) -> dict:
    rows = app.subagents.list(ctx.session_id)
    out = []
    for r in rows:
        out.append({
            "agent_id": r["agent_id"],
            "title": r["title"],
            "status": r["status"],
            "agent_type": r.get("agent_type") or "general",
            "result": r["result"] if r["status"] == "succeeded" else None,
            "error": r["error"] if r["status"] in ("failed", "cancelled") else None,
        })
    return {"subagents": out}


async def _resume(app: "App", ctx: "ToolContext", a: dict) -> dict:
    agent_id = (a.get("agent_id") or "").strip()
    message = (a.get("message") or "").strip() or None
    if not agent_id:
        return {"error": "agent_id 不能为空"}
    return app.subagents.resume(ctx, agent_id, message)


async def _close(app: "App", ctx: "ToolContext", a: dict) -> dict:
    agent_id = (a.get("agent_id") or "").strip()
    reason = (a.get("reason") or "").strip()
    if not agent_id:
        return {"error": "agent_id 不能为空"}
    raw_src = str(a.get("source_message_id") or "").strip() or None
    src = task_steer.resolve_source_message(app, ctx, raw_src)
    if raw_src and src is None:
        return {"error": "source_message_id 不是本轮这个对话里的用户消息；没有关闭任务", "code": "bad_request"}
    out = app.subagents.close(ctx, agent_id, reason)
    if "error" not in out:
        row = app.db.one("SELECT * FROM subagents WHERE agent_id=? AND parent_session_id=?", (agent_id, ctx.session_id))
        if row:
            from .subagents import SubagentSteerTarget

            task_steer.mark(app, ctx, SubagentSteerTarget(app, row), "", task_steer.STOP, task_steer.DELIVERED, source_message_id=src)
    return out


def _spawn_depth() -> int:
    return min(2, int(design.policy("subagent").get("max_depth", 2))) - 1


def register(reg: ToolRegistry) -> None:
    """注册 subagent 工具（T20，常驻）。"""
    from .subagents import agent_types

    def types_desc() -> str:
        ts = agent_types()
        lines = [f"- {k}：{v.get('description', '')}" for k, v in ts.items()]
        return "\n".join(lines) if lines else "general"

    def _spawn_params() -> dict:
        return {
            "properties": {
                "task": {"type": "string", "description": "任务描述：做什么、哪些文件或区域、什么算做完"},
                "title": {"type": "string", "description": "简短标题（可选，默认取任务前 40 字）"},
                "agent_type": {"type": "string", "enum": list(agent_types().keys()), "description": "子 agent 类型（可选，默认 general）"},
                "target_node_id": {"type": "string", "description": "用户明确指定执行设备时填写；离线时任务留在该设备队列"},
                "items": {"type": "array", "description": "可选，附加内容：文字接在任务后，文件作为附件。每条 {type:\"text\", text} 或 {type:\"file\", file_id}",
                          "items": {"type": "object"}},
            },
            "required": ["task"],
        }

    reg.register(action_tool(
        "subagent",
        "派出、管理子 agent（后台并行任务）",
        {
            "spawn": Action(
                _spawn,
                params_fn=_spawn_params,  # 类型表跟 policy 走：热更后每次下发现取，不在注册时冻结
                desc_fn=lambda: "派一个子 agent 后台做任务。" + types_desc(),
                max_depth=_spawn_depth,
            ),
            "send": Action(
                _send,
                params={
                    "agent_id": {"type": "string"},
                    "message": {"type": "string", "description": "补充指示"},
                    "source_message_id": {"type": "string", "description": "这句话来自本轮哪条用户消息（chat 历史里的用户消息 id）；本轮并入多条用户消息、要指明回执记在哪一条时填，只有一条可省略"},
                },
                required=["agent_id", "message"],
                description="给运行中的子 agent 补一条指示（下一步读到）；已结束的等同 resume",
            ),
            "list": Action(
                _list,
                params={},
                required=[],
                description="列出本会话派出的子 agent",
            ),
            "resume": Action(
                _resume,
                params={
                    "agent_id": {"type": "string"},
                    "message": {"type": "string", "description": "可选，补充指示"},
                },
                required=["agent_id"],
                description="对 failed / cancelled / 已完成的子 agent 在原会话再跑一轮，结果照常交回",
            ),
            "close": Action(
                _close,
                params={
                    "agent_id": {"type": "string"},
                    "reason": {"type": "string", "description": "关闭原因（可选）"},
                    "source_message_id": {"type": "string", "description": "这次关闭来自本轮哪条用户消息（chat 历史里的用户消息 id）；只有一条可省略"},
                },
                required=["agent_id"],
                description="取消子 agent（记 cancelled、不再交回）。看起来慢不是关的理由。",
            ),
        },
        resident=True,
        audiences=frozenset({"chat", "side", "subagent"}),
        summary="派出、管理后台子 agent",
        read_only=("list",), volatile=("list",), approval="never",
    ))
