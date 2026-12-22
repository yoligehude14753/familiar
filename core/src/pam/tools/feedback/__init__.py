# feedback 工具：生成问题报告并保存在本地。（X35 拆分，纯搬家）
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from ...base.tool_api import Action, ToolContext, action_tool
from .. import ToolRegistry, err, source_error
from .._schema import STR, STRS

if TYPE_CHECKING:
    from ...app import App
    from ...base.tool_api import ToolContext
    from .. import ToolRegistry


CS = frozenset({"chat", "side"})  # 写类 / 只在用户对话里
BOOL = {"type": "boolean"}


async def _feedback_send(app: "App", ctx: "ToolContext", a: dict) -> dict:
    from ...datalife.data_controls import create_report

    if blocked := source_error(app, ctx, "feedback.send", "生成问题报告"):
        return {"error": blocked}
    try:
        # upload=False：这条工具是助理替他存的（他说「生成报告」），没有界面上的「同步上传脱敏日志」勾选就不外发；
        # 上传只走 reports.create 的 upload 参数（W07 / A05 的开关）和 reports.upload（失败重试）。
        report = await asyncio.to_thread(create_report, app, {"description": a.get("text"), "include_logs": a.get("include_logs") is True,
                                                            "file_ids": a.get("file_ids") or [], "upload": False})
        return {**report, "status": "saved_locally", "sent": False, "note": "问题报告已保存在 Familiar 本地，尚未发送给开发者。"}
    except (KeyError, ValueError) as e:
        return err(e)


def register(reg: ToolRegistry) -> None:
    T = reg.register
    T(action_tool("feedback", "生成问题报告并保存在 Familiar 本地，当前不会发送给开发者。", {
        "send": Action(_feedback_send, {"text": STR, "include_logs": BOOL, "file_ids": STRS}, ["text"],
                       description="他要报告问题或提建议时用：在 Familiar 本地保存报告，不会外发。text 写清他说的问题；include_logs=true 附最近日志（他同意才带）；file_ids 是他上传的截图。"),
    }, audiences=CS, summary="报告问题：把用户描述的问题（可带日志、截图）保存在 Familiar 本地，尚未发送", approval="never"))
