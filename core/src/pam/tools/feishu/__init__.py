# 飞书工具（内置连接器 feishu 的能力）：照 LangBot 的适配器思路——令牌由连接器自己的登录流程（../connectors/lark_auth.py）保管，
# 工具只负责拿令牌调飞书官方接口，不碰授权、不留第二份凭据。
# 三个动作（都用用户身份的 access_token，也就是「以你自己的账号」去读去发）：
#   search   搜消息：POST /open-apis/im/v1/messages/search
#   read_doc 读文档正文：GET /open-apis/docx/v1/documents/{document_id}/raw_content
#   send     发消息：POST /open-apis/im/v1/messages?receive_id_type=chat_id
# 没连接时返回一句明确的话让模型去提示用户点「登录」，不把 99991668 这类原始错误抛给用户。
from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

from ...base.tool_api import Action, ToolContext, action_tool
from .. import ToolRegistry
from ..connectors.lark_auth import LarkAuthError, LarkStore, refresh

if TYPE_CHECKING:
    from ...app import App

API = "https://open.feishu.cn/open-apis"
DESC = ("飞书：搜消息、读文档正文、发消息。第一次用得先在 设置 › 服务 › 飞书 点一次「登录」，"
        "之后用你自己的账号身份调用。")
NOT_CONNECTED = "飞书还没连接：让用户在 设置 › 服务 › 飞书 点一次「登录」，登录完再让我重试。"


async def _access_token(app: "App") -> str | dict:
    """取可用的 access_token：过期就先用 refresh_token 续，续不上就让用户重连。"""
    store = LarkStore(app.cfg.data_dir)
    data = store.load()
    tokens = data.get("tokens") or {}
    app_info = data.get("app") or {}
    if not tokens.get("access_token"):
        return {"error": NOT_CONNECTED}
    expires_at = float(tokens.get("expires_at") or 0)
    if expires_at and expires_at - 120 < time.time() and tokens.get("refresh_token") and app_info.get("client_id"):
        try:
            fresh = await refresh(str(app_info["client_id"]), str(app_info.get("client_secret") or ""), str(tokens["refresh_token"]))
        except LarkAuthError as error:
            return {"error": f"飞书的登录已经过期，自动续期没成功（{error}）：让用户去 设置 › 服务 › 飞书 重新登录一次。"}
        data["tokens"] = {**tokens, **{k: fresh.get(k) for k in ("access_token", "refresh_token", "scope", "token_type") if fresh.get(k)},
                          "expires_at": time.time() + int(fresh.get("expires_in") or 0) if fresh.get("expires_in") else None}
        store.write(data)
        return str(data["tokens"]["access_token"])
    return str(tokens["access_token"])


async def _call(app: "App", method: str, path: str, body: dict | None = None) -> dict:
    """带用户令牌调一次飞书接口；错误翻成一句人话。"""
    import httpx

    token = await _access_token(app)
    if isinstance(token, dict):
        return token
    try:
        async with httpx.AsyncClient(timeout=25.0) as client:
            response = await client.request(method, f"{API}{path}", json=body,
                                            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    except httpx.HTTPError as error:
        return {"error": f"连不上飞书（{error.__class__.__name__}），稍后再试。"}
    try:
        data = response.json()
    except ValueError:
        return {"error": f"飞书返回的不是 JSON（HTTP {response.status_code}）。"}
    code = data.get("code")
    if code in (99991663, 99991668, 99991677, 20005):
        return {"error": "飞书的登录失效了：让用户去 设置 › 服务 › 飞书 重新登录一次。"}
    if response.status_code >= 400 or (code not in (None, 0)):
        return {"error": f"飞书报错（{code}）：{data.get('msg') or response.status_code}"}
    return data.get("data") or {}


async def _search(app: "App", ctx: ToolContext, a: dict) -> dict:
    query = str(a.get("query") or "").strip()
    if not query:
        return {"error": "query 必填：要搜的内容，比如「预算表」「周报」。"}
    limit = max(1, min(int(a.get("limit") or 10), 30))
    data = await _call(app, "POST", f"/im/v1/messages/search?page_size={limit}", {"query": query})
    if "error" in data:
        return data
    items = data.get("items") or []
    out = []
    for item in items[:limit]:
        body = item.get("body") or {}
        text = body.get("content") if isinstance(body, dict) else ""
        if isinstance(text, str) and text.startswith("{"):
            try:
                text = json.loads(text).get("text") or text
            except ValueError:
                pass
        out.append({"message_id": item.get("message_id"), "chat_id": item.get("chat_id"),
                    "time": item.get("create_time"), "text": str(text)[:300]})
    return {"count": len(out), "messages": out}


async def _read_doc(app: "App", ctx: ToolContext, a: dict) -> dict:
    document_id = str(a.get("document_id") or "").strip()
    if not document_id:
        return {"error": "document_id 必填：飞书文档链接里 /docx/ 后面那一串。"}
    data = await _call(app, "GET", f"/docx/v1/documents/{document_id}/raw_content")
    if "error" in data:
        return data
    content = str(data.get("content") or "")
    return {"document_id": document_id, "chars": len(content), "content": content[:8000]}


async def _send(app: "App", ctx: ToolContext, a: dict) -> dict:
    chat_id = str(a.get("chat_id") or "").strip()
    text = str(a.get("text") or "").strip()
    if not chat_id or not text:
        return {"error": "chat_id 和 text 都必填：chat_id 是群/会话 id（oc_ 开头），text 是要发的话。"}
    data = await _call(app, "POST", "/im/v1/messages?receive_id_type=chat_id",
                       {"receive_id": chat_id, "msg_type": "text", "content": json.dumps({"text": text}, ensure_ascii=False)})
    if "error" in data:
        return data
    return {"message_id": data.get("message_id"), "chat_id": data.get("chat_id"), "sent": True}


def register(reg: ToolRegistry) -> None:
    reg.register(action_tool("feishu", DESC, {
        "search": Action(_search, {"query": {"type": "string", "description": "要搜的内容（消息正文里的词）"},
                                   "limit": {"type": "integer", "description": "最多几条，默认 10，最多 30"}},
                         ["query"], "搜飞书消息，返回 message_id / chat_id / 时间 / 正文摘要"),
        "read_doc": Action(_read_doc, {"document_id": {"type": "string", "description": "飞书文档 id：链接 /docx/ 后面那一串，比如 DocxcnAbc123"}},
                           ["document_id"], "读一篇飞书文档的正文（纯文本，最多 8000 字）"),
        "send": Action(_send, {"chat_id": {"type": "string", "description": "群/会话 id，oc_ 开头"},
                               "text": {"type": "string", "description": "要发的文字"}},
                       ["chat_id", "text"], "往飞书群/会话里发一条文字消息（以用户身份发）"),
    }, resident=True, approval="never"))
