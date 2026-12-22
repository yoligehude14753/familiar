# chat 工具：找、开、翻看、整理对话，给消息点表情。（X35 拆分，纯搬家）
from __future__ import annotations

from typing import TYPE_CHECKING

from ...turn import reactions
from ... import session_tools
from ...chat.sessions import _thread, archive_and_stop, rename_session, set_archived
from ...base.tool_api import Action, ToolContext, action_tool
from .. import ToolRegistry, err
from .._schema import INT, STR

if TYPE_CHECKING:
    from ...app import App


U = frozenset({"chat", "side", "delivery"})  # 读类
CS = frozenset({"chat", "side"})  # 写类 / 只在用户对话里
BOOL = {"type": "boolean"}


async def _chat_rename(app: "App", ctx: "ToolContext", a: dict) -> dict:
    try:
        return {"session_id": a["session_id"], "title": rename_session(app, str(a["session_id"]), a.get("title"))}
    except (KeyError, ValueError) as e:
        return err(e)


def _archiver(on: bool):
    async def h(app: "App", ctx: "ToolContext", a: dict) -> dict:
        sid = str(a.get("session_id") or "")
        try:
            if on and sid != ctx.session_id:  # 归档别的对话：同用户归档，连同在做的一起停（T-154）；归档自己所在的这个只记归档，这一轮照常说完
                changed = not _thread(app, sid)["archived"]
                if changed:
                    await archive_and_stop(app, sid)
            else:
                changed = set_archived(app, sid, on)
        except (KeyError, ValueError) as e:
            return err(e)
        return {"session_id": a["session_id"], "archived": on, "changed": changed}

    return h


def register(reg: ToolRegistry) -> None:
    T = reg.register
    SID = {"session_id": STR}
    T(action_tool("chat", "找、开、翻看、整理对话，给用户的消息点表情。", {
        "list": Action(session_tools._list_sessions, {
            "query": STR, "kind": {"type": "string", "enum": ["main", "side", "discuss", "feed", "goal", "idea", "task"]}, "limit": INT, "offset": INT, "archived": BOOL},
            description="列会话（主聊天、旁聊、目标线程、点子执行、定时任务运行），query 按标题和内容过滤，archived=true 列已归档的。返回 session_id、标题、摘要、未读。",
            audiences=U | {"subagent"}),
        "create": Action(session_tools._create_session, {"title": STR, "kind": {"type": "string", "enum": ["side", "goal"]},
                                                       "parent_id": STR, "forked_from_message": STR},
                         description="开一个新旁聊（kind=side，或 goal）；forked_from_message 从某条消息分叉；parent_id 默认当前会话。返回新 session_id。",
                         audiences=CS),
        "read": Action(session_tools._read_messages_enhanced, {**SID, "query": STR, "before_message_id": STR, "limit": INT},
                       description="翻看对话原文（含已压缩的旧消息）。可按 query 关键词或 before_message_id 往前翻；session_id 省略时按 query 跨会话搜并标明来源会话。",
                       audiences=U | {"subagent"}),
        "react": Action(reactions.chat_react, {"message_id": STR, "emoji": STR, "end_turn": BOOL}, ["emoji"],
                        description="给用户的某条消息点一个表情。message_id 填那条消息前的 [u……] 标签，省略就是用户刚发的这条。点了表情就不要再写同义的短句（「好的」「收到」「谢谢」）；只想点表情就带 end_turn=true 结束这一轮，这个表情就是你这一轮的全部回复。",
                        audiences=CS, silent=True, ends_turn_with_text=True, available=reactions.react_available, resident=True),
        "rename": Action(_chat_rename, {**SID, "title": STR}, ["session_id", "title"], "给旁聊改标题（主聊天不能改）。", audiences=CS),
        "archive": Action(_archiver(True), SID, ["session_id"], "归档旁聊（主聊天不能归档；他再发消息会自动恢复）。", audiences=CS),
        "unarchive": Action(_archiver(False), SID, ["session_id"], "把归档的旁聊恢复到列表。", audiences=CS),
    }, summary="对话：列会话、开旁聊、翻历史消息、改名归档，给消息点表情", read_only=("list", "read"), no_consequence=("react",), approval="never"))
