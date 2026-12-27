# 旁聊（A2:sidechat，specs/sidechat.md）：标题取首句、旁聊列表的可见性规则、从某条消息分叉出旁聊。
# 用法：side_title(text)；listed_sql()；fork(app, session_id, message_id=None) -> {session_id, title}
# 依赖 session_store.new_session / add_message；只读写 sessions、messages 两张表。
from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING

from ..store.events import SESSIONS_UPDATED
from ..store.session_tags import untagged_sql

if TYPE_CHECKING:
    from ..app import App

TITLE_MAX = 40  # 自动取首句当标题的最长字数（比手动改名的 sessions.TITLE_MAX=60 短，是有意的：自动标题只是占位，用户改名才给更长余地），超出截断加「…」
FORK_MAX = 40  # 分叉时最多复制锚点及之前多少条可见文字消息
LISTED_KINDS = ("side", "feed", "goal")  # 旁聊列表里的会话种类：普通旁聊、动态讨论、目标线程；task/idea/subagent 不列
# 测试 / 调试标记（D-TST-04）：统一放在 sessions.context.origin_kind 一个字段。带标记的会话不进旁聊列表和搜索，
# sessions.list 传 include_hidden 才返回；冒烟、探针、e2e 开旁聊时由调用方在 chat.stream 里带 origin_kind
ORIGIN_KINDS = ("test", "probe", "dev")

_QUOTE = re.compile(r"\A(?:[ \t]*>[^\n]*\n)+\s*")
_MD = re.compile(r"[*`~#]+|(?<![A-Za-z0-9])_+|_+(?![A-Za-z0-9])|!?\[([^\]]*)\]\([^)]*\)")
_END = re.compile(r"[。！？!?…\n]|\.(?=\s|$)")
_TAG = re.compile(r"\A(?:\s*\[[^\[\]\n]{1,16}\])+\s*")  # 开头的方括号系统前缀（[已隐藏]、[已隐去]、[图片] 这类），不进标题（G7-03）；正文中间的方括号照留


def side_title(text: str) -> str:
    """去掉开头的引用块、markdown 记号和开头的方括号系统前缀，取第一句；超过 TITLE_MAX 截断加「…」；没有内容就是空串。"""
    t = _QUOTE.sub("", (text or "").lstrip() + "\n", count=1) if (text or "").lstrip().startswith(">") else (text or "")
    t = _MD.sub(lambda m: m.group(1) or "", t).strip()
    t = _TAG.sub("", t, count=1).strip()
    m = _END.search(t)
    first = (t[: m.start()] if m else t).strip()
    return first[:TITLE_MAX] + "…" if len(first) > TITLE_MAX else first


def visible_sql(alias: str = "m") -> str:
    """一条“可见消息”：用户或助手、有正文、不是隐藏消息。"""
    return f"{alias}.role IN ('user','assistant') AND {alias}.content!='' AND ({alias}.meta NOT LIKE '%\"hidden\": true%' AND {alias}.meta NOT LIKE '%\"hidden\":true%')"


def listed_sql(alias: str = "s", archived: bool = False) -> str:
    """旁聊列表的过滤条件（S-15）：side/feed/goal（未归档；archived=True 时是已归档），至少有一条可见消息，且不是带 origin_kind 标记的测试会话（D-TST-02/04）。"""
    kinds = ",".join(f"'{k}'" for k in LISTED_KINDS)
    return (f"{alias}.kind IN ({kinds}) AND {alias}.archived={1 if archived else 0} AND {untagged_sql(alias)}"
            f" AND EXISTS (SELECT 1 FROM messages m WHERE m.session_id={alias}.session_id AND {visible_sql('m')})")


def origin_kind_of(v) -> str | None:
    """chat.stream 的 origin_kind 参数：只认 ORIGIN_KINDS 里的值，其余（含空）当普通会话；不认识的值报错由调用方决定。"""
    return v if isinstance(v, str) and v in ORIGIN_KINDS else None


def tagged_sessions(app: "App") -> list[dict]:
    """所有带 origin_kind 标记的会话（测试 / 探针 / 调试）。"""
    return app.db.all("SELECT session_id, kind, title, json_extract(context,'$.origin_kind') AS origin_kind, updated_at FROM sessions"
                      " WHERE kind<>'main' AND COALESCE(json_extract(context,'$.origin_kind'),'')<>'' ORDER BY updated_at")


def purge_tagged(app: "App", apply: bool = False) -> list[dict]:
    """清理测试会话：默认 dry-run，只列出；apply=True 才删。只删带 origin_kind 标记的会话，
    没有标记的会话（包括标题看起来像测试的）一律不碰——按内容猜会误删用户的真实对话。"""
    rows = tagged_sessions(app)
    if apply:
        for r in rows:  # 带标记的会话从没进过端上列表，删了也不发 sessions.updated（同 EventBus._prepare 的规则）
            app.session_store.delete_session(r["session_id"])
    return rows


def fill_title(app: "App", sid: str, text: str) -> bool:
    """标题为空的旁聊，第一条用户消息落库时按首句补标题（S-04 第 4 条）；已有标题（含用户改过名的）不覆盖。"""
    t = side_title(text)
    if not t:
        return False
    return app.session_store.session_title_if_empty(sid, t, ("side", "feed", "goal"))


class MessageGone(LookupError):
    """分叉锚点消息不在了（被删 / 隐藏），聊天本身还在：rpc 映射成 message_gone，端上不说「找不到这段聊天」。"""


def fork(app: "App", session_id: str, message_id: str | None = None) -> dict:
    """从 session_id 的 message_id（省略 = 最新一条可见消息）分叉出一条旁聊（S-13）。
    复制锚点及之前最近 FORK_MAX 条可见文字消息，保留原 created_at，meta 记 forked_from；新会话 parent_id = 来源会话。"""
    ag = app.agent
    src = ag.app.session_store.session(session_id)  # 不存在 -> KeyError -> not_found
    rows = app.db.all(f"SELECT message_id, role, content, meta, created_at FROM messages m WHERE session_id=? AND {visible_sql('m')}"
                      " ORDER BY created_at, rowid", (session_id,))
    rows = [r for r in rows if not json.loads(r["meta"] or "{}").get("compaction")]
    from .chat_clear import cut

    c = cut(app.db, session_id)
    if message_id:
        idx = next((i for i, r in enumerate(rows) if r["message_id"] == message_id), None)
        if idx is None:
            raise MessageGone("这条消息已不在聊天记录里")
        rows = rows[: idx + 1]
        if rows[-1]["created_at"] > c:  # 从清空后的消息分：只带清空后的；从搜到的清空前那条分才带那时的上下文
            rows = [r for r in rows if r["created_at"] > c]
    else:
        rows = [r for r in rows if r["created_at"] > c]
    # 正在回复时也能分叉：流式中的那条还没落库，这里只拿到已完成的消息
    rows = rows[-FORK_MAX:]
    users = [r for r in rows if r["role"] == "user"]
    title = side_title(users[-1]["content"]) if users else ""
    if not title and src["kind"] != "main":
        title = src["title"] or ""
    src_title = "" if src["kind"] == "main" else (src["title"] or "")
    anchor = rows[-1]["message_id"] if rows else None
    ctx = {"forked_from": {"session_id": session_id, "message_id": anchor, "title": src_title, "main": src["kind"] == "main"}}
    if origin_kind := src["context"].get("origin_kind"):
        ctx["origin_kind"] = origin_kind
    sid = ag.app.session_store.new_session("side", title=title, parent_id=session_id, context=ctx)
    fk = {"session_id": session_id, "message_id": None}
    with app.db.write() as c:
        for r in rows:
            meta = {"forked_from": {**fk, "message_id": r["message_id"]}}
            ag.app.session_store.add_message(sid, r["role"], r["content"], meta=meta, created_at=r["created_at"], touch=False, c=c)
        ag.app.session_store.session_touch(sid, c=c)
    if rows and not ctx.get("origin_kind"):
        app.bus.emit(SESSIONS_UPDATED, {"session_id": sid, "change": "listed"})
    return {"session_id": sid, "title": title}


def fork_vars(context: dict, lang: str = "zh") -> dict:
    """拼提示词用：分叉旁聊给 forked=1 和来源的说法（主要聊天 / 「标题」 / 另一条旁聊）；普通会话给空。提示词正文是中文，说法也用中文。"""
    f = (context or {}).get("forked_from")
    if not f:
        return {"forked": "", "forked_source": ""}
    src = "主要聊天" if f.get("main") else (f"「{f['title']}」" if f.get("title") else "另一条旁聊")
    return {"forked": "1", "forked_source": src}
