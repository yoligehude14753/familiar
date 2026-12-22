# trash 工具：回收站（只放产物）。（X35 拆分，纯搬家）
from __future__ import annotations

from typing import TYPE_CHECKING

from ...base.tool_api import Action, ToolContext, action_tool
from .. import ToolRegistry
from .._schema import STR
from ..proactivity import fmt_time

if TYPE_CHECKING:
    from ...app import App
    from ...base.tool_api import ToolContext
    from .. import ToolRegistry


CS = frozenset({"chat", "side"})  # 写类 / 只在用户对话里
BOOL = {"type": "boolean"}


def _kind_ok(a: dict) -> dict | None:
    return None if str(a.get("kind") or "artifact") == "artifact" else {"error": "kind 现在只有 artifact；旁聊会话用 chat.archive"}


async def _trash_list(app: "App", ctx: "ToolContext", a: dict) -> dict:
    if (e := _kind_ok(a)):
        return e
    return {"items": [{**x, "kind": "artifact", "artifact_kind": x["kind"], "trashed_at": fmt_time(app, x["trashed_at"]), "purge_after": fmt_time(app, x["purge_after"])}
                      for x in app.artifacts.trashed()]}


async def _trash_put(app: "App", ctx: "ToolContext", a: dict) -> dict:
    """旧入口：和 artifact.delete 是同一个动作（只在他的对话里、模型判断他说了删并带 confirmed 才删，否则先问）。"""
    from ...works.builders import tool_delete

    return _kind_ok(a) or await tool_delete(app, ctx, {"artifact_id": a.get("id"), "confirmed": a.get("confirmed")})


async def _trash_restore(app: "App", ctx: "ToolContext", a: dict) -> dict:
    """旧入口：和 artifact.restore 是同一个动作（恢复后聊天里的卡片跟着刷新）。"""
    from ...works.builders import tool_restore

    return _kind_ok(a) or await tool_restore(app, ctx, {"artifact_id": a.get("id")})


def register(reg: ToolRegistry) -> None:
    T = reg.register
    T(action_tool("trash", "回收站（现在只放产物）：看里面有什么。删除和恢复用 artifact.delete / artifact.restore。", {
        "list": Action(_trash_list, {"kind": {"type": "string", "enum": ["artifact"]}}, description="列出回收站里的产物和多久后会被清掉。"),
        # 旧入口（hidden）：照常能调，不下发；删除和恢复只教 artifact 那一对
        "put": Action(_trash_put, {"id": STR, "confirmed": BOOL}, ["id"], hidden=True),
        "restore": Action(_trash_restore, {"id": STR}, ["id"], hidden=True),
    }, audiences=CS, summary="回收站：看里面有哪些产物、多久后清掉", read_only=("list",), approval="never"))
