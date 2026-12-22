# 模型跨对话工具（B:session-tools）：chat.list_sessions / chat.create_session / chat.read_messages 增强版。
# 让模型能找到对话、开新对话、跨会话搜索消息与引用结论。
# 用法：handler 由 misc_tools 的 chat 工具引用
from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .base import jsonx
from .store.db import new_id
from .store.events import SESSIONS_UPDATED
from .chat.sessions import LIST_KINDS, TITLE_MAX, kinds_of, list_rows, snippet, unread_of

# 可见消息（meta.hidden 没写）：meta 读坏的行（world 种子把 meta 砍在半截）按「没有 hidden」算，不让 json_extract 抛 malformed JSON
_VISIBLE = f"COALESCE({jsonx.sql_meta('meta', '$.hidden')},0) IN (0,'false')"
_VISIBLE_M = f"COALESCE({jsonx.sql_meta('m.meta', '$.hidden')},0) IN (0,'false')"

CHAT_KINDS = (*LIST_KINDS, "idea", "task")
FILTER_KINDS = (*CHAT_KINDS, "discuss")  # kind 过滤参数：内部名之外也认契约名 discuss（返回里的 kind 就是它）


if TYPE_CHECKING:
    from .app import App
    from .base.tool_api import ToolContext


def S(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or []}


STR = {"type": "string"}
INT = {"type": "integer"}
STRS = {"type": "array", "items": STR}


async def _list_sessions(app: "App", ctx: "ToolContext", a: dict) -> dict:
    """chat.list_sessions：列会话（主聊天 + 旁聊 + 目标线程 + 点子执行 + 定时任务运行），
    支持 query 关键词过滤、kind 过滤、时间范围、分页；返回 session_id/kind/title/snippet/updated_at/未读。"""
    query = (a.get("query") or "").strip()
    kind_filter = a.get("kind")
    limit = max(1, min(int(a.get("limit") or 20), 100))
    offset = max(0, int(a.get("offset") or 0))
    archived = bool(a.get("archived"))
    if kind_filter and kind_filter not in FILTER_KINDS:
        return {"error": "kind 只能是 main、side、discuss（feed）、goal、idea 或 task"}

    # hidden=True 用来列点子执行 / 定时任务；仍须筛归档状态，不能把内部 worker 也列出来。
    all_rows = [r for r in list_rows(app, hidden=True, limit=None)
                if r["kind"] in CHAT_KINDS and bool(r["archived"]) == archived]
    if kind_filter:
        wanted = kinds_of(kind_filter)
        all_rows = [r for r in all_rows if r["kind"] in wanted]

    # query 查整段可见历史（被忘掉的行在遗忘时已从正文里删掉）。
    if query:
        query_low = query.lower()
        all_rows = [r for r in all_rows if query_low in (r["title"] or "").lower() or app.db.one(
            "SELECT 1 FROM messages m WHERE session_id=? AND role IN ('user','assistant')"
            f" AND {_VISIBLE} AND instr(lower(content),?)>0 LIMIT 1",
            (r["session_id"], query_low))]

    total = len(all_rows)
    paged = all_rows[offset:offset + limit]

    from .chat.sessions import KIND

    sessions = []
    for r in paged:
        last = app.db.one("SELECT message_id, content FROM messages WHERE session_id=? AND role IN ('user','assistant') AND content<>''"
                          f" AND {_VISIBLE} ORDER BY created_at DESC, rowid DESC LIMIT 1",
                          (r["session_id"],))
        content = last["content"] if last else ""
        sessions.append({
            "session_id": r["session_id"],
            "kind": KIND.get(r["kind"], r["kind"]),
            "title": r["title"] or "",
            "snippet": snippet(content),
            "updated_at": int(r["updated_at"] * 1000) if r.get("updated_at") else 0,
            "unread_count": unread_of(r),
            "archived": bool(r["archived"]),
            "pinned": bool(r.get("pinned")),
        })

    return {"sessions": sessions, "total": total, "limit": limit, "offset": offset}


async def _create_session(app: "App", ctx: "ToolContext", a: dict) -> dict:
    """chat.create_session：模型可开新旁聊、从某条消息分叉、指定父会话。返回新 session_id。"""
    from .chat import sidechat

    title = " ".join(str(a.get("title") or "").split())[:TITLE_MAX]
    kind = a.get("kind") or "side"
    parent_id = a.get("parent_id") or ctx.session_id
    forked_from_message = a.get("forked_from_message")

    if kind not in ("side", "goal"):
        return {"error": "kind 只能是 side 或 goal"}

    # 从消息分叉
    if forked_from_message:
        if kind != "side":
            return {"error": "从消息分叉只能创建 side 会话"}
        msg = app.db.one("SELECT session_id FROM messages WHERE message_id=?", (forked_from_message,))
        if not msg:
            return {"error": f"消息 {forked_from_message} 不存在"}
        if a.get("parent_id") and parent_id != msg["session_id"]:
            return {"error": "parent_id 必须是分叉消息所属的会话"}

        try:
            forked = sidechat.fork(app, msg["session_id"], forked_from_message)
        except (sidechat.MessageGone, KeyError) as e:
            return {"error": str(e)}
        new_sid = forked["session_id"]
        if title:
            from .chat.sessions import rename_session

            title = rename_session(app, new_sid, title)
        return {"session_id": new_sid, "kind": "side", "title": title or forked["title"], "parent_id": msg["session_id"]}

    try:
        app.session_store.session(parent_id)
    except KeyError as e:
        return {"error": str(e.args[0])}
    new_sid = new_id("side")
    ctx_obj = {"parent": parent_id} if parent_id and parent_id != "main" else {}
    app.session_store.new_session(kind, title=title, parent_id=parent_id, context=ctx_obj, session_id=new_sid, notify=False)  # 事件在下面发（契约 kind 同 KIND）

    from .chat.sessions import KIND

    app.bus.emit(SESSIONS_UPDATED, {"session_id": new_sid, "change": "created", "kind": KIND.get(kind, kind)})  # 事件里是契约 kind（goal → side），同 agent.new_session
    return {"session_id": new_sid, "kind": kind, "title": title, "parent_id": parent_id}


async def _read_messages_enhanced(app: "App", ctx: "ToolContext", a: dict) -> dict:
    """chat.read_messages 增强版：支持跨会话的「先搜后读」组合（session_id 可省，省略时按 query 在多个会话里搜并标明来源会话），
    并返回每条所属 session_id/role。"""
    query = (a.get("query") or "").strip()
    session_id = a.get("session_id")
    before_message_id = a.get("before_message_id")
    limit = max(1, min(int(a.get("limit") or 30), 100))
    before_sql, before_args = "", []
    if before_message_id:
        cursor = app.db.one("SELECT created_at, rowid AS message_row, session_id FROM messages WHERE message_id=?", (before_message_id,))
        if not cursor or (session_id and cursor["session_id"] != session_id):
            return {"error": "before_message_id 不属于要读取的对话或已不存在"}
        before_sql = " AND (m.created_at<? OR (m.created_at=? AND m.rowid<?))"
        before_args = [cursor["created_at"], cursor["created_at"], cursor["message_row"]]

    # 单会话模式：先筛可见消息再分页，压缩过的原文仍可读。
    if session_id:
        sid = session_id
        try:
            app.session_store.session(sid)
        except KeyError as e:
            return {"error": str(e.args[0])}
        rows = app.db.all("SELECT m.* FROM messages m WHERE m.session_id=? AND m.role IN ('user','assistant') AND m.content<>''"
                          f" AND {_VISIBLE_M}" + before_sql
                          + (" AND instr(lower(m.content),?)>0" if query else "") + " ORDER BY m.created_at DESC, m.rowid DESC LIMIT ?",
                          [sid, *before_args, *([query.lower()] if query else []), limit])
        rows = list(reversed(rows))
        from .guard import safety
        return {
            "session_id": sid,
            "messages": [
                {
                    "message_id": r["message_id"],
                    "session_id": sid,
                    "role": r["role"],
                    "content": safety.clip(r["content"] or "", 1500),
                    "compacted": bool(r["compacted"]),
                }
                for r in rows
                if r["role"] in ("user", "assistant") and r["content"]
            ],
        }

    # 跨会话搜索模式（query 必填）
    if not query:
        return {"error": "跨会话搜索时 query 必填"}

    # 在所有会话里搜
    from .chat.search import Search, terms_of, hits_all, body_of
    from .guard import safety

    terms = terms_of(query)
    if not terms:
        return {"messages": [], "session_count": 0, "query": query}

    # 预筛照全局搜索（Search._cond）：≥3 字走 trigram MATCH，<3 字（如「咖啡」）trigram 匹配不到，走 LIKE
    cond, args = Search._cond("messages_fts", ["content"], "m", terms)
    kinds = ",".join("?" * len(CHAT_KINDS))
    rows = app.db.all(
        f"SELECT m.message_id, m.session_id, m.role, m.content, m.created_at, s.title AS session_title FROM messages m "
        f"JOIN sessions s ON m.session_id = s.session_id WHERE m.role IN ('user', 'assistant') AND m.content <> '' "
        f"AND {_VISIBLE_M} "
        f"AND s.kind IN ({kinds}) AND {cond}" + before_sql + " ORDER BY m.created_at DESC, m.rowid DESC",
        [*CHAT_KINDS, *args, *before_args])

    # 二次过滤：hits_all（所有词都出现）
    matched = []
    for r in rows:
        body = body_of(r["role"], r["content"] or "")
        if hits_all(body, terms):
            matched.append(r)
        if len(matched) >= limit:
            break

    # 按会话分组统计
    session_ids = list(set(r["session_id"] for r in matched))

    return {
        "messages": [
            {
                "message_id": r["message_id"],
                "session_id": r["session_id"],
                "session_title": r["session_title"],
                "role": r["role"],
                "content": safety.clip(r["content"] or "", 1500),
                "created_at": int(r["created_at"] * 1000),
            }
            for r in matched
        ],
        "session_count": len(session_ids),
        "query": query,
    }
