# 跨会话通信工具 comm（暂缓单元「会话协作」，原地不动，只登记）。其余原先在这里的对话 / 形象 / 主动 / 回收站 / 权限 / 反馈 / 遗忘工具已按业务拆进 tools/ 各包（X35）。
# 用法：register_misc_tools(reg)（tool_assembly.install 调用）
from __future__ import annotations

from . import comm
from .base.tool_api import Action, action_tool
from .tools import ToolRegistry
from .tools._schema import INT, STR

BOOL = {"type": "boolean"}


def register_misc_tools(reg: ToolRegistry) -> None:
    T = reg.register
    T(action_tool("comm", "和别的会话互发消息（跨会话通信）。", {
        "list": Action(comm._list_sessions, {"query": STR, "kind": STR, "limit": INT},
                       description="列出能发消息的其他会话：address（comm.send 的 to 用它）、标题、类型、是否在忙。query 按标题或地址过滤。"),
        "send": Action(comm._send, {"to": STR, "message": STR, "summary": STR, "notify_when_idle": BOOL}, ["to", "message"],
                       description="给另一个会话发一条消息。对方空闲就马上处理，在忙就排在当前这轮之后；结果只说投递状态，不等对方回答。"
                                   "to = address、session_id 或 parent。对方要回复会自己再发回来。notify_when_idle=true：对方这轮（含排队的）全部结束时通知你一次。"
                                   "不能带附件，不要把凭据或凭据替身写进消息。"),
        "read": Action(comm._read, {"session_id": STR, "limit": INT, "before": STR}, ["session_id"],
                       description="只读：看另一个会话最近的公开消息。session_id 可以是 address、session_id 或 parent。"),
    }, summary="跨会话通信：列出其他会话、给它们发消息、看它们最近说了什么", read_only=("list", "read"), approval="never"))
