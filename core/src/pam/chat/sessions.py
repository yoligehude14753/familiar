# 会话管理（B:sessions-rpc）：sessions.list 字段与排序、归档/置顶/重命名/删除、已读指针与 unread_count。
# 用法：rpc.py 的 DOMAINS 调 routes(app) 登记；Agent.delete_session 调 purge_session；set_archived / rename_session 也给模型工具 chat.* 用（misc_tools）。
# 依据：pam-muse-ref/specs/sessions-rpc.md R-01..R-09（Muse 未取证的行为在规格里标“自定”）。
from __future__ import annotations

import asyncio
import json
import logging
import re
from functools import partial
from typing import TYPE_CHECKING
from weakref import WeakValueDictionary

from anyio import from_thread

from ..base import jsonx
from ..store.db import now
from . import sidechat
from ..store.events import SESSIONS_UPDATED
from ..base.timeconv import ms
from ..base.rpc_base import Route
from ..jobs import bg

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.sessions")

# 内部会话 kind -> 契约 kind（main/side/discuss/idea/task）
KIND = {"main": "main", "side": "side", "feed": "discuss", "goal": "side", "idea": "idea", "task": "task"}
LIST_KINDS = ("main", "side", "feed", "goal")  # 默认列表的内部 kind；点子执行、定时任务、子 agent 不列（sidechat S-15）
USER_KINDS = ("side", "feed", "goal", "idea", "task")  # 用户能归档、改名、删的会话；子 agent、工作流这类内部会话随发起它的对话处理
SNIPPET_LEN = 80
PERSONAL_RETENTION_DAYS = 30
TITLE_MAX = 60  # 手动改名的上限；自动取首句的 sidechat.TITLE_MAX=40 更短是有意的
_MD = re.compile(r"\[\[[^\]]*\]\]|[*_`#>~|]+|!\[[^\]]*\]\([^)]*\)")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")

# 未读：agent 发来的可见消息，晚于已读指针（R-02）
_UNREAD_SQL = ("SELECT COUNT(*) AS n FROM messages m WHERE m.session_id=s.session_id AND m.role='assistant' AND m.content<>''"
               f" AND COALESCE({jsonx.sql_meta('m.meta', '$.hidden')},0) IN (0,'false') AND m.created_at > COALESCE(s.seen_at, s.created_at)")


def meta_of(row: dict) -> dict:
    """消息行的 meta 列取成 dict（列里是 JSON 字符串；读坏、不是对象都给空 dict）。"""
    m = row.get("meta")
    if isinstance(m, str):
        try:
            m = json.loads(m or "{}")
        except ValueError:
            m = {}
    return m if isinstance(m, dict) else {}


def kinds_of(kind: str) -> tuple[str, ...]:
    """将契约 kind 过滤条件映射为内部 kind。"""
    return {"discuss": ("feed",), "side": ("side", "goal")}.get(kind, (kind,))


def unread_of(row: dict) -> int:
    n = int(row.get("unread") or 0)
    return 1 if (n == 0 and row.get("manual_unread")) else n


def limit_of(p: dict, default: int = 200) -> int:
    """RPC 参数里的 limit：正整数才算，其余（缺省、非数字、布尔、≤0）用 default。"""
    v = p.get("limit")
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 1 else default


def snippet(text: str) -> str:
    t = _LINK.sub(r"\1", text or "")
    t = _MD.sub("", t)
    return " ".join(t.split())[:SNIPPET_LEN]


def list_rows(app: "App", archived: bool = False, sid: str | None = None, hidden: bool = False, limit: int | None = 200) -> list[dict]:
    """默认：主聊天 + 有可见消息的 side/feed/goal（sidechat S-15）；archived：已归档的这些；sid：单个（隐藏的也取）；hidden：全部会话。
    limit=None 不设上限（总未读要数全部会话，R-07）。"""
    from .sidechat import listed_sql

    kinds = ",".join(repr(k) for k in LIST_KINDS)
    where = (f"s.kind IN ({kinds}) AND s.archived={1 if archived else 0} AND (s.kind='main' OR {listed_sql('s', archived=archived)})"
             " AND json_extract(s.context,'$.bot_id') IS NULL")  # 多 Bot 的主会话不进这个列表（抽屉「Bot」区用 bots.list）
    args: list = []
    if sid:
        where, args = "s.session_id=?", [sid]
    elif hidden:
        where = "1=1"
    order = ("COALESCE(s.archived_at, s.updated_at) DESC" if archived else
             "(s.session_id='main') DESC, s.pinned DESC, COALESCE(s.pinned_at,0) DESC, s.updated_at DESC")
    return app.db.all(f"SELECT s.*, ({_UNREAD_SQL}) AS unread, (s.kind='main' OR ({listed_sql('s')})) AS listed"
                      f" FROM sessions s WHERE {where} ORDER BY {order}" + (f" LIMIT {int(limit)}" if limit else ""), args)


def last_visible(app: "App", sid: str) -> str:
    from .chat_clear import cut

    r = app.db.one("SELECT content FROM messages WHERE session_id=? AND role IN ('user','assistant') AND content<>'' AND created_at>?"
                   f" AND COALESCE({jsonx.sql_meta('meta', '$.hidden')},0) IN (0,'false') ORDER BY created_at DESC, rowid DESC LIMIT 1", (sid, cut(app.db, sid)))
    return r["content"] if r else ""


def item(app: "App", r: dict) -> dict:
    primary = r["session_id"] == "main"
    return {"session_id": r["session_id"], "title": r["title"] or "", "kind": KIND.get(r["kind"], r["kind"]),
            # 工作状态归 chat-status（S02）：status = agent.status.activity，background = 后台件数
            "status": (st := app.agent.status_of(r["session_id"]))["activity"], "background": st["background"],
            "is_primary": primary, "is_thread": not primary, "snippet": snippet(last_visible(app, r["session_id"])),
            "created_at": ms(r["created_at"]), "updated_at": ms(r["updated_at"]),
            "archived_at": ms(r.get("archived_at")) if r["archived"] else None,
            "archived": bool(r["archived"]), "pinned": bool(r["pinned"]), "unread_count": unread_of(r),
            # sidechat：parent_id、listed（是否出现在默认列表）、forked_from（分叉来源，分隔行用）
            "parent_id": r.get("parent_id"), "listed": bool(r.get("listed")), **forked_of(r)}


def forked_of(r: dict) -> dict:
    f = (json.loads(r.get("context") or "{}") or {}).get("forked_from")
    return {"forked_from": {"session_id": f["session_id"], "title": f.get("title") or "", "main": bool(f.get("main"))}} if f else {}


def unread_count(app: "App", sid: str) -> int:
    rows = list_rows(app, sid=sid)
    return unread_of(rows[0]) if rows else 0


def mark_seen(app: "App", sid: str, at: float | None = None) -> None:
    """已读指针只前进不后退；同时清掉手动未读。发消息时也调（R-02）。"""
    t = at if at is not None else now()
    app.session_store.session_seen(sid, t)


def on_user_message(app: "App", sid: str) -> None:
    """用户在会话里发消息：标已读；已归档的自动恢复（R-04 自定）。"""
    s = app.db.one("SELECT archived FROM sessions WHERE session_id=?", (sid,))
    if not s:
        return
    mark_seen(app, sid)
    if s["archived"]:
        app.session_store.session_patch(sid, archived=0)
        app.bus.emit(SESSIONS_UPDATED, {"session_id": sid, "change": "unarchived"})


def sub_sessions(app: "App", sid: str) -> list[str]:
    """这个会话派出的子任务会话和工作流会话，往下每一层都算（子任务再派的子任务也在里面），删除、归档时一起停一起处理（SH-F4：工作流会话以前漏掉，留成孤儿）。"""
    out: list[str] = []
    level = [sid]
    while level:
        q = ",".join("?" * len(level))
        level = [r["session_id"] for r in app.db.all(f"SELECT session_id FROM sessions WHERE parent_id IN ({q}) AND kind IN ('subagent','workflow')", level)
                 if r["session_id"] != sid and r["session_id"] not in out]
        out += level
    return out


def _session_messages(app: "App", ids: list[str]) -> list[dict]:
    q = ",".join("?" * len(ids))
    return app.db.all(f"SELECT message_id, session_id, role, content, meta FROM messages WHERE session_id IN ({q})", ids)


def _stop_session_tree(app: "App", ids: list[str]) -> None:
    """停止、取消和浏览器窗口登记都属于调用方的事件循环。"""
    from ..browser.manager import close_session_windows, drop_session_windows
    from ..datalife import cascade

    close_session_windows(app, ids)
    cascade.drop_queued(app, ids)
    cascade.stop_phone_runs(app, cascade.phone_runs_of(sids=ids), "对话已删除")
    cascade.void_approvals(app, sids=ids)
    for s in ids:
        app.agent.cancel(s)
    drop_session_windows(app, ids)  # 要在 run 之前：窗口行删了就找不到它的目录了


def purge_session(app: "App", sid: str, *, retract_memories: bool = True, prepared: bool = False) -> None:
    """删除会话（R-08）：消息与会话附属数据、子 agent 会话一并删；产物保留（session_id 置空）；pending 审批按 deny 结案。
    补推表 events 里属于这些会话的事件（正文增量、表情、卡片、状态等）一并删，旧 last_seq 重连也补不回正文；
    sessions.updated 留着（客户端靠它重拉列表，删除这条 deleted 随后才发）。
    连带（cascade）：排着的话作废，没被别处用到的附件、手机任务过程文件删掉。默认由模型判断哪些记忆一并撤回，自动到期时跳过。"""
    from ..datalife import cascade
    from ..mem import forget_run

    ids = [sid, *sub_sessions(app, sid)]
    if not prepared:
        _stop_session_tree(app, ids)
    rows = _session_messages(app, ids)
    if retract_memories:
        cascade.remember_forget(app, rows)
    # 各表的清法在属主那里（登记表 tables.py 的 on_session / hook）；这里只点名「删哪些会话」：附件、手机任务、旁聊卡片、补推事件等都在各自的钩子里
    scope = forget_run.ForgetScope(sessions=tuple(ids), files=tuple(sorted(cascade.attachment_ids(rows))))
    forget_run.run(app, scope)
    app.goals.detach_thread(ids)  # goals 表只由 goals.py 写：挂着这些会话的目标清掉讨论线程指针
    if not prepared:
        _notify_session_tree_deleted(app, ids)


def _notify_session_tree_deleted(app: "App", ids: list[str]) -> None:
    """删除通知只发给根会话，子任务和工作流的上下文也要释放。"""
    for child in ids[1:]:
        app.agent.forget_session_context(child)
    app.session_store.notify_deleted(ids[0])


def _drop_side_cards(app: "App", sids: list[str]) -> None:
    """挂着主动卡的旁聊归档了：还没办成的卡回到没处理（还能点）。（删掉的由 proactive_exits.forget 钩子管。）"""
    ex = getattr(app, "proactive_exits", None)
    if ex is None:
        return
    try:
        ex.side_dropped(sids)
    except Exception:  # 卡写不上不挡归档 / 删除
        log.exception("side chat cards")




def _merged_steps(app: "App", sid: str, mid: str, steps: list[str], calls: list[str]) -> tuple[list[str], list[str]]:
    """chat.history 并进 mid 这条气泡的无正文助手步骤（规则同 rpc.chat_history 的 carry）：
    往前到上一条可见用户消息 / 有正文的回复为止；往后到下一条有正文的回复前，只有碰到可见用户消息或会话末尾才算这条的
    （碰到有正文的回复就是并进那条）。隐藏输入的回合没发话时，它的工具 chat.history 不挂，这里也不收。"""
    rows = app.db.all("SELECT message_id, role, content, tool_calls, meta, reply_to FROM messages WHERE session_id=? AND role IN ('user','assistant')"
                      " ORDER BY created_at, rowid", (sid,))
    at = next((i for i, x in enumerate(rows) if x["message_id"] == mid), None)
    if at is None:
        return steps, calls
    hidden_rows = {x["message_id"] for x in rows if meta_of(x).get("hidden")}
    hidden = {x["message_id"] for x in rows if x["role"] == "user" and x["message_id"] in hidden_rows}
    spoke = {x["reply_to"] for x in rows if x["role"] == "assistant" and (x["content"] or "").strip()}

    def visible_stop(x) -> bool:  # chat.history 里会清空 carry 的行：可见用户消息、可见且有正文的回复
        return x["message_id"] not in hidden_rows and (x["role"] == "user" or bool((x["content"] or "").strip()))

    def merged(x) -> bool:  # 无正文的助手步骤，且 chat.history 会把它并进别的气泡
        return x["role"] == "assistant" and not (x["content"] or "").strip() and not (x["tool_calls"] and x["reply_to"] in hidden and x["reply_to"] not in spoke)

    back = []
    for x in reversed(rows[:at]):
        if visible_stop(x):
            break
        if merged(x):
            back.append(x)
    fwd, ends_here = [], True
    for x in rows[at + 1:]:
        if visible_stop(x):
            ends_here = x["role"] == "user"
            break
        if merged(x):
            fwd.append(x)
    for x in back + (fwd if ends_here else []):
        steps.append(x["message_id"])
        calls += [tc["id"] for tc in json.loads(x["tool_calls"] or "[]")]
    return steps, calls


def _mark_cards_deleted(app: "App", *, message_ids=(), presentation_ids=()) -> None:
    ex = getattr(app, "proactive_exits", None)
    if ex is not None:
        ex.mark_deleted(message_ids=message_ids, presentation_ids=presentation_ids)


def delete_message(app: "App", mid: str) -> dict:
    """删单条消息（msg-delete，硬删除，做法同 purge_session）：消息行、它的表情、挂在它上面的卡片；带 tool_calls 的连同那几条工具结果；
    助手回复连同同一轮里并进它气泡的无正文工具步（及其结果、卡片）；摘录过它正文的表情说明隐藏行；
    补推表里带它正文的 delta.* / message.reaction 删掉，别的事件里引用它的 reply_to 改成 missing。
    搜索索引由 messages_fts_ad 触发器同步删。压缩摘要（compactions）不追溯。连带（cascade）：挂在它上面的手机任务停下、待批卡作废；
    没被别处用到的附件删掉；从它记下的记忆由模型判断哪些一并撤回。遗忘围栏不删（是忘过什么的记录）。
    错误：streaming（回合还在跑）、busy（排队里正在为它跑一轮）、not_found（KeyError）、not_deletable（隐藏 / 工具 / 系统 / 空正文）。

    块2（C2-07 / C2-11）：整段连带删除放进同一个写事务——排队记录（hybrid_inputs）在这一笔里锁查：
    正在为它跑一轮 → busy 拒删；还排着 → 消息行与排队记录一起删（同生同死）。消息没了、队列里还躺着正文的窗口不存在，
    队列也就不会在轮到时按原文把删掉的话写回聊天。"""
    from ..base.rpc_base import RpcError

    if app.agent.recovery.in_flight(mid):
        raise RpcError("streaming", "这条还在生成")
    with app.db.write() as cx:  # 同一笔：锁查排队记录、删消息、连带清理一起提交或一起回滚
        return _delete_message_tx(app, mid, cx)


def _delete_message_tx(app: "App", mid: str, cx) -> dict:
    """delete_message 的事务体：调用方已在写事务 cx 里（同一笔里的读也能看到自己刚写的状态）。"""
    from ..store.events import MESSAGE_DELETED
    from ..base.rpc_base import RpcError

    r = app.db.one("SELECT message_id, session_id, role, content, tool_calls, meta, reply_to FROM messages WHERE message_id=?", (mid,))
    if not r:
        raise KeyError(f"没有这条消息：{mid}")
    meta = meta_of(r)
    # 只发了附件的用户消息也能删（CONTRACT messages.delete「可见消息都能删」；可见判定同 reactions._ok，react-ui 审查第三轮）
    if r["role"] not in ("user", "assistant") or meta.get("hidden") or not ((r["content"] or "").strip() or (r["role"] == "user" and meta.get("attachments"))):
        raise RpcError("not_deletable", "这条消息不能删除")
    sid = r["session_id"]
    # 并进这条气泡的无正文步骤（只调工具 / 只挂卡）：chat.history 把它们的工具和卡记到下一条有正文的回复，没有就记到上一条（CONTRACT chat.history），
    # 算这条「带的工具调用」一起删；留着会变成挂在别的气泡上或 tools:tail / :tools 的空工具气泡，且空正文删不掉。
    # 按位置找、不按 reply_to：停止时入库的半截回复（_close_partial）没有 reply_to
    steps, calls = [mid], [tc["id"] for tc in json.loads(r["tool_calls"] or "[]")]
    if r["role"] == "assistant":
        steps, calls = _merged_steps(app, sid, mid, steps, calls)
    # 表情说明（隐藏 user 行，reactions.pending_note）里摘录过这条的正文：连说明一起删，不然下一轮模型还看得到原文；
    # 老数据没记 reaction_of，按摘录文字找
    notes = []
    if r["role"] == "assistant":
        from ..turn.reactions import excerpt, pol

        ex = excerpt(r["content"], int(pol().get("notice.excerpt_chars", 40)))
        for n in app.db.all("SELECT message_id, content, meta FROM messages WHERE session_id=? AND role='user' AND meta LIKE '%\"reaction_note\"%'", (sid,)):
            nm = meta_of(n)
            if not nm.get("reaction_note"):
                continue
            if mid in (nm.get("reaction_of") or []) or ("reaction_of" not in nm and ex and (f"“{ex}”" in n["content"] or f'"{ex}"' in n["content"])):
                notes.append(n["message_id"])
    gone = [*steps, *notes]
    qm = ",".join("?" * len(gone))
    from ..datalife import cascade
    from ..mem import forget_run

    # 挂在这条上的手机任务和待批卡（R3-01 之后派出去这一轮就结束，这条删得掉）：显式停下、作废，不留在手机上照跑
    _mark_cards_deleted(app, message_ids=gone)  # 他删的没处理的主动卡：记删除时间，进冷却（S-22）
    cascade.stop_phone_runs(app, cascade.phone_runs_of(mids=steps), "这条消息已删除")
    cascade.void_approvals(app, mids=steps)
    rows = app.db.all(f"SELECT message_id, session_id, role, content, meta FROM messages WHERE message_id IN ({qm})", gone)
    tools: list[str] = []
    if calls:  # 工具结果留着会成孤立 tool 消息（to_openai 会丢，但正文还在库里）
        tool_rows = app.db.all(f"SELECT message_id, session_id, role, content, meta FROM messages WHERE session_id=? AND role='tool' AND tool_call_id IN ({','.join('?' * len(calls))})",
                               (sid, *calls))
        rows += tool_rows
        tools = [x["message_id"] for x in tool_rows]
    if r["role"] == "user":  # 还排着的：排队记录在同一个写事务里一起删（块2）；要在遗忘钩子清 hybrid_inputs 之前做，待并入的才发得出 cancelled
        app.agent.queue.drop_input(mid, cx=cx)
    cascade.remember_forget(app, rows)
    # 遗忘围栏不删：它是「忘过什么」的记录（恢复备份后照它再忘一遍）。各表怎么删在属主（登记表 on_message / hook）；
    # 补推事件的清理（带它正文的 delta.* / message.reaction 删掉、别处引用它的 reply_to 改成 missing）在 events.forget 里，按 request_session 限定会话
    scope = forget_run.ForgetScope(messages=tuple((*gone, *tools)), files=tuple(sorted(cascade.attachment_ids(rows))), request_session=sid)
    forget_run.run(app, scope, cx=cx)
    log.info("删了一条消息：%s（会话 %s，连带 %d 行）", mid, sid, len(gone) - 1)  # 只记 id：查「这条怎么没了」用
    app.bus.emit(MESSAGE_DELETED, {"session_id": sid, "message_id": mid})
    app.bus.emit(SESSIONS_UPDATED, {"session_id": sid, "change": "message"})  # 侧栏摘要可能是这条
    return {"ok": True}


ACTIVE_BROWSER = ("queued", "starting", "running", "user_controlled")  # browser.lease：窗口任务还没结束的状态


def card_in_progress(app: "App", card: dict) -> bool:
    """这张卡代表的事还没结束（删了卡事还在后台跑 / 还在等他定）：运行中的工作流、浏览器任务，没点「忘掉」「不忘了」的遗忘预览。
    手机任务卡、审批卡不在 presentations 里：前者随它所在那条消息走（删消息会先停下），后者走 approvals.delete（待批的拒绝）。"""
    import time

    data, state = json.loads(card.get("data") or "{}"), json.loads(card.get("state") or "{}")
    if card["kind"] == "workflow_run":
        from ..workflows import ACTIVE

        r = app.db.one("SELECT status FROM wf_runs WHERE run_id=?", (data.get("run_id"),))
        return (r["status"] if r else state.get("status")) in ACTIVE
    if card["kind"] == "browser_task":
        return (data.get("browserTask") or {}).get("status") in ACTIVE_BROWSER
    if card["kind"] == "forget":
        from ..tasking.forget_card import FINAL

        if data.get("status") != "pending" or state.get("status") in FINAL:
            return False
        return state.get("status") == "forgetting" or time.time() * 1000 <= data.get("expires_at", 0)  # 过了预览有效期等于已过期
    return False


def delete_card(app: "App", mid: str, pid: str) -> dict:
    """删聊天里的一张卡（messages.delete 带 presentation_id）：mid 是端上这张卡所在的气泡（chat.history 的 message_id，卡可能挂在并进它的无正文步骤上）。
    只删卡（presentations 行、正文里它的 token、补推表里它的 delta.presentation），产物本身留在产物页；
    删完这条气泡就什么都不剩（没有正文、没有别的卡）时整条走 delete_message，删除的连带照普通删除。
    错误：streaming、not_found（KeyError）、not_deletable（用户消息、tools.toml widgets.undeletable_cards 里的 kind）、in_progress（卡上的事还在进行 / 等他定）。"""
    from ..base import design
    from ..store.events import PRESENTATION_DELETED
    from .presentations import TOKEN
    from ..base.rpc_base import RpcError

    if app.agent.recovery.in_flight(mid):
        raise RpcError("streaming", "这条还在生成")
    r = app.db.one("SELECT message_id, session_id, role, content, tool_calls FROM messages WHERE message_id=?", (mid,))
    if not r:
        raise KeyError(f"没有这条消息：{mid}")
    if r["role"] != "assistant":
        raise RpcError("not_deletable", "这条消息不能删除")
    sid = r["session_id"]
    steps, _ = _merged_steps(app, sid, mid, [mid], [tc["id"] for tc in json.loads(r["tool_calls"] or "[]")])
    q = ",".join("?" * len(steps))
    cards = app.db.all(f"SELECT presentation_id, kind, message_id, data, state FROM presentations WHERE message_id IN ({q})", steps)
    card = next((c for c in cards if c["presentation_id"] == pid), None)
    if not card:
        raise KeyError(f"这条消息上没有这张卡：{pid}")
    if card["kind"] in design.policy("tools").get("widgets.undeletable_cards", ["option"]):
        raise RpcError("not_deletable", "这张卡不能单独删除")
    if card_in_progress(app, card):  # 还在进行 / 等你定的卡（运行中的工作流、浏览器任务，没点的遗忘预览）：先停下或处理完再删，不然卡没了事还在跑
        raise RpcError("in_progress", "这件事还在进行，先停下或处理完再删")
    hosts = {x["message_id"]: x["content"] or "" for x in app.db.all(f"SELECT message_id, content FROM messages WHERE message_id IN ({q})", steps)}
    left = {m: TOKEN.sub(lambda t: "" if t.group(1) == pid else t.group(0), c) for m, c in hosts.items()}
    text = re.sub(r"\s+", "", TOKEN.sub("", re.sub(r"<message_break\s*/>", "", left.get(mid, ""))))
    meta = json.loads((app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,)) or {}).get("meta") or "{}") or {}
    own = card["message_id"] == mid and meta.get("category") == card["kind"]  # 为这张卡发的那条（主动卡）：正文只是卡的文字版，卡没了它也不该单独留下
    if (own or not text) and len(cards) == 1:
        return {**delete_message(app, mid), "message_deleted": True}
    _mark_cards_deleted(app, presentation_ids=[pid])  # 只删这一张卡（那条消息还留着）：也记删除时间
    with app.db.write() as c:
        app.presentations.drop([pid], c=c)
        for m, v in left.items():
            if v != hosts[m]:
                app.session_store.message_patch(m, content=v, c=c)
        app.bus.drop(types=("delta.presentation",), session_id=sid, json_paths=("$.presentation_id",), json_value=pid, c=c)
    log.info("删了一张卡：%s（%s，消息 %s，会话 %s）", pid, card["kind"], mid, sid)
    app.bus.emit(PRESENTATION_DELETED, {"session_id": sid, "message_id": mid, "presentation_id": pid})
    app.bus.emit(SESSIONS_UPDATED, {"session_id": sid, "change": "message"})
    return {"ok": True}


def message_preview(app: "App", mid: str) -> dict:
    """messages.delete_preview：这条（连同并进它气泡的步骤）上还挂着的手机任务、待批卡。不存在 KeyError。"""
    from ..datalife.cascade import busy_lines

    r = app.db.one("SELECT message_id, session_id, role, tool_calls FROM messages WHERE message_id=?", (mid,))
    if not r:
        raise KeyError(f"没有这条消息：{mid}")
    steps = [mid]
    if r["role"] == "assistant":
        steps, _ = _merged_steps(app, r["session_id"], mid, steps, [])
    return {"doing": busy_lines(app, mids=steps)}


def _thread(app: "App", sid: str) -> dict:
    s = app.session_store.session(sid)  # 不存在 -> KeyError
    if s["kind"] == "main":
        raise ValueError("主聊天不能这样操作")
    if s["kind"] not in USER_KINDS:
        raise ValueError("这是后台任务会话，不能这样操作")
    return s


def busy_work(app: "App", sid: str) -> dict[str, int]:
    """这个对话还有几件在做（归档前确认用，T-154）：正在回复、排着没回的话、子任务（含再往下派的和转后台的命令）、手机任务、浏览器任务、工作流。"""
    from ..phone import phone_use
    from ..workflows import ACTIVE

    ag = app.agent
    tree = [sid, *sub_sessions(app, sid)]
    q = ",".join("?" * len(tree))
    m = getattr(app, "_browser_manager", None)
    web = {e.agent_id for e in m.entries.values()} if m is not None else set()
    running = [r for s in tree for r in app.subagents.in_flight(s)]
    return {
        "reply": int(ag.busy(sid)),
        "queued": app.db.one("SELECT COUNT(*) AS n FROM hybrid_inputs WHERE session_id=? AND status='queued'", (sid,))["n"],
        "subtasks": sum(r["agent_id"] not in web for r in running) + sum(i["session_id"] in tree for i in app.procs.running()),
        "phone": sum(len(phone_use.active(session_id=s, queued=True)) for s in tree),
        "browser": sum(r["agent_id"] in web for r in running),
        "workflows": app.db.one(f"SELECT COUNT(*) AS n FROM wf_runs WHERE session_id IN ({q}) AND status IN ({','.join('?' * len(ACTIVE))})",
                                (*tree, *ACTIVE))["n"],
    }


async def archive_and_stop(app: "App", sid: str) -> dict[str, int]:
    """归档等于先停（T-154）：先记成已归档（之后完成的结果不再往里起回合），再走停止那条路——
    排着的话不再回、回复和各层子任务停下、手机任务停下（卡作废）、浏览器窗口关掉、工作流停下，剩下待批的卡作废（各端的审批通知随 approval.decided 撤掉）。
    返回停之前在做的件数。"""
    busy = busy_work(app, sid)
    tree = [sid, *sub_sessions(app, sid)]
    q = ",".join("?" * len(tree))
    set_archived(app, sid, True)
    wf = getattr(app, "workflows", None)
    if wf is not None:
        from ..workflows import ACTIVE

        for r in app.db.all(f"SELECT run_id FROM wf_runs WHERE session_id IN ({q}) AND status IN ({','.join('?' * len(ACTIVE))})", (*tree, *ACTIVE)):
            wf.stop(r["run_id"], "发起它的对话被归档了")
    await app.agent.stop_and_wait(tree, why="发起它的对话被归档了")
    for a in app.db.all(f"SELECT approval_id FROM approvals WHERE session_id IN ({q}) AND status='pending'", tree):
        try:
            app.sentinel.decide(a["approval_id"], "timed_out")
        except Exception:  # 收卡失败不挡归档，但要留下这张卡是哪张（否则它一直留在待批里没人知道）
            log.warning("归档对话时没能收掉待批卡 %s", a["approval_id"], exc_info=True)
    return busy


def personal_side(s: dict) -> bool:
    """只对普通旁聊及其分叉生效。项目、灵感、测试及其他专用会话有各自的归属。"""
    ctx = s["context"]
    return (s["kind"] == "side" and s["session_id"] != "main" and isinstance(ctx, dict)
            and ctx.keys() <= {"parent", "forked_from", "clear", "desktop_turn"}
            and ctx.get("desktop_turn") != "running")


def set_archived(app: "App", sid: str, on: bool) -> bool:
    """归档 / 恢复（session.archive / unarchive、模型工具 chat.archive / unarchive 共用）。主聊天抛 ValueError；返回是否真变了。"""
    s = _thread(app, sid)
    if bool(s["archived"]) == on:
        return False
    if on:
        app.session_store.session_patch(s["session_id"], archived=1, archived_at=now(), pinned=0)
    elif personal_side(s):
        # 恢复视作重新使用，避免下一次每日维护立即把旧旁聊归档。
        app.session_store.session_patch(s["session_id"], archived=0, updated_at=now())
    else:
        app.session_store.session_patch(s["session_id"], archived=0)
    if on:  # 归档的会话不会再回来收尾：它开的浏览器窗口一并关掉，还在等的审批卡作废
        from ..browser.manager import close_session_windows

        sids = [s["session_id"], *sub_sessions(app, s["session_id"])]
        close_session_windows(app, sids)
        for r in app.db.all(f"SELECT approval_id FROM approvals WHERE status='pending' AND session_id IN ({','.join('?' * len(sids))})", tuple(sids)):
            app.sentinel.void(r["approval_id"], "archived")
        _drop_side_cards(app, sids)
    app.bus.emit(SESSIONS_UPDATED, {"session_id": s["session_id"], "change": "archived" if on else "unarchived"})
    if not on:  # 归档期间回来的结果：代码拼好一句写进对话，不起模型回合（archive_return）
        from . import archive_return

        try:
            archive_return.tell(app, s["session_id"], s.get("archived_at"))
        except Exception:  # 说不出来不挡恢复：结果还留着，下一轮照常读到
            logging.getLogger("pam.sessions").exception("恢复归档后说归档期间的结果失败")
    return True


def rename_session(app: "App", sid: str, title: str) -> str:
    """改名（session.rename、chat.rename 共用）：压空白、截 TITLE_MAX。主聊天、空标题抛 ValueError。"""
    s = _thread(app, sid)
    title = " ".join(str(title or "").split())[:TITLE_MAX]
    if not title:
        raise ValueError("标题不能为空")
    app.session_store.session_patch(s["session_id"], title=title)
    app.bus.emit(SESSIONS_UPDATED, {"session_id": s["session_id"], "change": "renamed", "title": title})
    return title


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError, need

    def thread(p: dict) -> dict:
        need(p, "session_id")
        s = app.session_store.session(p["session_id"])  # 不存在 -> not_found
        if s["kind"] == "main":
            raise RpcError("bad_request", "主聊天不能这样操作")
        if s["kind"] not in USER_KINDS:
            raise RpcError("bad_request", "这是后台任务会话，不能这样操作")
        return s

    def emit(sid: str, change: str, **extra) -> None:
        app.bus.emit(SESSIONS_UPDATED, {"session_id": sid, "change": change, **extra})

    async def sessions_list(p, conn):
        lim = limit_of(p)  # 回包超限时 Rpc 把 limit 减半重跑（shrink="limit"）：这里真去读它，不然减半没效果
        archived = bool(p.get("archived"))
        read = partial(list_rows, app, archived=archived, hidden=bool(p.get("include_hidden")), limit=lim + 1)
        rows = await bg.current().thread(read, kind="history_read", name="sessions.list")
        page = [item(app, r) for r in rows[:lim]]
        more = len(rows) > lim
        # 4 个组合各自返回字面量：契约表的回包键靠静态分析看出来，攒到变量里会让 returns_unseen 变多（S0-01）
        if archived:
            if more:
                return {"sessions": page, "personal_retention_days": PERSONAL_RETENTION_DAYS, "truncated": True}
            return {"sessions": page, "personal_retention_days": PERSONAL_RETENTION_DAYS}
        if more:
            return {"sessions": page, "truncated": True}
        return {"sessions": page}

    async def archive(p, conn):
        s = thread(p)
        if s["archived"]:
            return {"archived": True}
        busy = busy_work(app, s["session_id"])
        n = sum(busy.values())
        if n and not p.get("confirmed"):  # 还有事在做：先回件数，端上确认一句再带 confirmed 重发
            return {"archived": False, "needs_confirm": "busy", "busy_count": n, "busy": busy}
        await archive_and_stop(app, s["session_id"])
        return {"archived": True, "stopped": n}

    async def unarchive(p, conn):
        set_archived(app, thread(p)["session_id"], False)
        return {}

    async def pin(p, conn):
        s = thread(p)
        if s["archived"]:
            raise RpcError("bad_request", "已归档的会话不能置顶，先恢复")
        if not s["pinned"]:
            app.session_store.session_patch(s["session_id"], pinned=1, pinned_at=now())
            emit(s["session_id"], "pinned")
        return {}

    async def unpin(p, conn):
        s = thread(p)
        if s["pinned"]:
            app.session_store.session_patch(s["session_id"], pinned=0)
            emit(s["session_id"], "unpinned")
        return {}

    async def rename(p, conn):
        s = thread(p)
        if not " ".join(str(p.get("title") or "").split()):
            raise RpcError("bad_request", "标题不能为空")
        return {"title": rename_session(app, s["session_id"], p.get("title"))}

    async def delete(p, conn):
        from ..datalife import cascade

        s = thread(p)
        sid = s["session_id"]
        ids = [sid, *sub_sessions(app, sid)]
        # 块4：停不稳就不删。以前 halt 失败也照样往下删（T-154「删除不卡住」），结果是回合收尾写回一个已经没了的会话、
        # 消息删到一半留下半个会话；现在严格中止回 busy，人再点一次。排着的作废、手机任务停掉、回合停稳都在 halt 里做完。
        if not await cascade.halt(app, ids):
            raise RpcError("busy", "这个对话里还有回合没停下来，稍后再删")

        def session_versions():
            q = ",".join("?" * len(ids))
            return app.db.all(f"SELECT session_id, next_message_seq FROM sessions WHERE session_id IN ({q}) ORDER BY session_id", ids)

        def read_snapshot():
            with app.db.snapshot():
                return cascade.snapshot(app, _session_messages(app, ids))

        versions = session_versions()  # 派发前定下水位，排队期间的新投递也不能删。
        snap = await bg.current().thread(read_snapshot, kind="history_read", name="session.delete.snapshot")
        store = app.session_store
        started = deleted = False

        def prepare():
            if not cascade._idle(app, ids):
                raise RpcError("busy", "这个对话刚有变化，请刷新后再删")
            app.bus.bind_loop()
            _stop_session_tree(app, ids)
            # procs.forget 还会摘除内存中的进程，先在循环里处理，线程只删账。
            for pid, proc in list(app.procs.items.items()):
                if proc.get("session_id") in ids:
                    if proc.get("status") == "running":
                        app.procs.stop(pid)
                    app.procs.items.pop(pid, None)

        def purge():
            nonlocal started, deleted
            # 与 add_message / new_session 共用写锁，版本核对与禁止新写入之间不能插入投递。
            # 回事件循环停任务前释放锁，forget_run 仍按原来的分批事务和 WAL 检查点执行。
            with app.db.write():
                if (not store.deleting.isdisjoint(ids) or len(versions) != len(ids)
                        or versions != session_versions() or ids[1:] != sub_sessions(app, sid)):
                    raise RpcError("busy", "这个对话刚有变化，请刷新后再删")
                store.deleting.update(ids)
                started = True
            from_thread.run_sync(prepare)
            store.delete_session(sid, retract_memories=False, prepared=True)
            deleted = True

        try:
            await bg.current().thread(purge, kind="db_write", name="session.delete.purge", settle=True)
        finally:
            if started:
                store.deleting.difference_update(ids)
            if deleted:  # settle 等写完才传播取消，已删的会话仍需通知。
                _notify_session_tree_deleted(app, ids)
                if snap is not None:
                    task = bg.spawn(cascade.judge_forget(app, snap), name="session.delete.judge_forget")
                    if task is not None:
                        cascade.PENDING.add(task)
                        task.add_done_callback(cascade.PENDING.discard)
                if not s["context"].get("origin_kind"):
                    emit(sid, "deleted")
        return {}

    async def delete_preview(p, conn):
        from ..datalife.cascade import busy_lines

        s = thread(p)
        return {"doing": busy_lines(app, sids=[s["session_id"], *sub_sessions(app, s["session_id"])])}

    # 同一会话的已读和手动未读按点击先后执行，避免较早的已读查库排队时被后一次点击抢先。
    seen_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()

    async def chat_mark_seen(p, conn):
        need(p, "session_id")
        sid = app.session_store.session(p["session_id"])["session_id"]
        at = now()
        if p.get("message_id"):
            m = app.db.one("SELECT created_at FROM messages WHERE message_id=? AND session_id=?", (p["message_id"], sid))
            if not m:
                raise KeyError(f"消息不存在：{p['message_id']}")
            at = m["created_at"]

        def update_seen():
            before = unread_count(app, sid)
            mark_seen(app, sid, at)
            after = unread_count(app, sid)
            if before != after:
                from_thread.run_sync(emit, sid, "seen")
            return after

        async with seen_locks.setdefault(sid, asyncio.Lock()):
            after = await bg.current().thread(update_seen, kind="db_write", name="chat.mark_seen", settle=True)
        return {"unread_count": after}

    async def mark_unread(p, conn):
        need(p, "session_id")
        sid = app.session_store.session(p["session_id"])["session_id"]
        async with seen_locks.setdefault(sid, asyncio.Lock()):
            app.session_store.session_patch(sid, manual_unread=1)
            emit(sid, "unread")
            count = await bg.current().thread(unread_count, app, sid, kind="history_read", name="session.mark_unread")
        return {"unread_count": count}

    async def chat_unread_count(p, conn):
        rows = await bg.current().thread(partial(list_rows, app, limit=None), kind="history_read", name="chat.unread_count")
        per = {r["session_id"]: unread_of(r) for r in rows}
        per = {k: v for k, v in per.items() if v}
        return {"unread_count": sum(per.values()), "sessions": per}

    async def presentations_opened(p: dict, conn) -> dict:
        """简报打开传 presentation_id，文件预览还须传 artifact_id 和布尔值 ok。"""
        need(p, "presentation_id")
        return {"presentation_id": p["presentation_id"], "state": app.presentations.opened(str(p["presentation_id"]), artifact_id=p.get("artifact_id"), ok=p.get("ok"))}

    async def sessions_get(p: dict, conn) -> dict:
        """单个会话（隐藏的也返回），旁聊页标题行用它（sidechat S-18）。字段同 sessions.list，另带 listed。"""
        need(p, "session_id")
        rows = await bg.current().thread(partial(list_rows, app, sid=str(p["session_id"])), kind="history_read", name="sessions.get")
        if not rows:
            raise RpcError("not_found", "会话不存在")
        return item(app, rows[0])

    async def session_fork(p: dict, conn) -> dict:
        """从某条消息分叉出旁聊（sidechat S-13）：{session_id, message_id?} -> {session_id, title}。"""
        need(p, "session_id")
        try:
            return sidechat.fork(app, str(p["session_id"]), p.get("message_id") or None)
        except sidechat.MessageGone as e:
            raise RpcError("message_gone", str(e)) from None

    return [
        Route("sessions.list", sessions_list, owner="U14-session-persona", kind="read", shrink="limit"),
        Route("session.archive", archive, owner="U14-session-persona", kind="write"),
        Route("session.unarchive", unarchive, owner="U14-session-persona", kind="write"),
        Route("session.pin", pin, owner="U14-session-persona", kind="write"),
        Route("session.unpin", unpin, owner="U14-session-persona", kind="write"),
        Route("session.rename", rename, owner="U14-session-persona", kind="write"),
        Route("session.delete", delete, owner="U14-session-persona", kind="write"),
        Route("session.delete_preview", delete_preview, owner="U14-session-persona", kind="read"),
        Route("session.mark_unread", mark_unread, owner="U14-session-persona", kind="write"),
        Route("chat.mark_seen", chat_mark_seen, owner="U14-session-persona", kind="write"),
        Route("chat.unread_count", chat_unread_count, owner="U14-session-persona", kind="read"),
        Route("presentations.opened", presentations_opened, owner="U25-entry-shell", kind="write"),
        Route("sessions.get", sessions_get, owner="U25-entry-shell", kind="read"),
        Route("session.fork", session_fork, owner="U25-entry-shell", kind="write")]



def session_text(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子（sessions 表的属主，清册里 sessions.title / sessions.summary 的失效面）：标题和摘要里写到这件事的那几行删掉。
    以前 plan 报的、实际删的、核验的都漏了这一面——忘掉之后聊天列表和侧栏的标题还挂着那件事。
    标题删空了留占位（列表总得有个名字），摘要删空了置空。返回 chats 这一层。"""
    d = scope.conn(app, cx)
    if not scope.matching or not d.has("sessions"):
        return {}
    cols = [c for c in ("title", "summary") if c in d.cols("sessions")]
    if not cols:
        return {}
    n = 0
    for r in scope.hit_rows(d, "sessions", tuple(cols), extra=("session_id",)):
        sets = {}
        for c in cols:
            cur = r.get(c) or ""
            if cur and scope.hit(cur):
                new = scope.line_scrub(cur).strip()
                sets[c] = new or ("(Removed at your request)" if scope.lang == "en" else "（已按你的要求删去）")
        if sets:
            sql, args = scope.sql_sets(sets)
            with d.write() as c:
                c.execute(f'UPDATE sessions SET {sql} WHERE session_id=?', (*args, r["session_id"]))
            n += 1
    return {"chats": n} if n else {}


def _scrub_meta_text(text: str, scope, *, as_key: bool = False) -> tuple[str, bool]:
    if not scope.hit(text):
        return text, False
    new = scope.line_scrub(text)
    if scope.hit(new) or (as_key and not new):
        new = scope.placeholder
    return new, new != text


def _scrub_meta_value(value, scope) -> tuple[object, bool]:
    if isinstance(value, str):
        return _scrub_meta_text(value, scope)
    if isinstance(value, list):
        changed = False
        out = []
        for item in value:
            new_item, item_changed = _scrub_meta_value(item, scope)
            out.append(new_item)
            changed = changed or item_changed
        return out, changed
    if isinstance(value, dict):
        changed = False
        out = {}
        for key, item in value.items():
            new_key = key
            if isinstance(key, str):
                new_key, key_changed = _scrub_meta_text(key, scope, as_key=True)
                changed = changed or key_changed
            new_item, item_changed = _scrub_meta_value(item, scope)
            changed = changed or item_changed
            out[new_key] = new_item
        return out, changed
    return value, False


def _scrub_meta(raw: str | None, scope) -> tuple[str, bool]:
    """messages.meta 的遗忘改写：合法 JSON 逐层清掉命中的字符串叶子并保留无关键和 JSON 结构；不是 JSON 的原文命中就按行清或换成占位。"""
    text = raw or ""
    try:
        value = json.loads(text)
    except ValueError:
        if not scope.hit(text):
            return text, False
        scrubbed = scope.line_scrub(text)
        if scope.hit(scrubbed):
            scrubbed = scope.placeholder
        return scrubbed, scrubbed != text
    new_value, changed = _scrub_meta_value(value, scope)
    if not changed:
        return text, False
    return json.dumps(new_value, ensure_ascii=False), True


def forget(app: "App", scope, cx=None) -> dict[str, int]:
    """遗忘钩子（forget_run，会话表的属主）：聊天原话、早前对话的摘要（压缩摘要消息和压缩记录）里写到这件事的行删掉，
    待办清单里写到的条目删掉，「忘掉」计划那次工具调用里的说法换成占位。返回 summaries / messages / todos 三层。"""
    from .chat_clear import todos_replace
    from .session_store import compaction_summary_in, message_patch_in
    from ..mem.forget_run import REDACTED_QUERY

    d = scope.conn(app, cx)  # 备份包副本上 app 可能是 None：这里只用 d，不碰 app
    out: dict[str, int] = {}
    if scope.matching:
        n = 0
        if d.has("messages"):  # 压缩摘要消息本身
            for r in scope.hit_rows(d, "messages", ("content",), extra=("message_id",), where="meta LIKE '%\"compaction\": true%'"):
                message_patch_in(d, r["message_id"], content=scope.line_scrub(r["content"]))
                n += 1
        if d.has("compactions"):  # 压缩记录里的摘要文字（同一份摘要的消息行同步改）
            for r in scope.hit_rows(d, "compactions", ("summary_text",), extra=("compaction_id", "summary_message_id")):
                new = scope.line_scrub(r["summary_text"])
                with d.write() as c:
                    compaction_summary_in(d, r["compaction_id"], new, c=c)
                    if r.get("summary_message_id") and d.has("messages"):
                        message_patch_in(d, r["summary_message_id"], content=new, c=c)
        if n:
            out["summaries"] = n
        said = 0
        if d.has("messages"):  # 聊天原话（拍板问题 1 选 (a)）：写到这件事的行删掉，聊天页也看不到；不再靠读侧围栏和打码挡
            for r in scope.hit_rows(d, "messages", ("content",), extra=("message_id", "role"),
                                    where="COALESCE(meta, '') NOT LIKE '%\"compaction\": true%'"):
                # 工具结果多是一整段 JSON：按行删会删坏格式，命中就整条换成占位
                new = scope.placeholder if r.get("role") == "tool" else scope.line_scrub(r["content"])
                message_patch_in(d, r["message_id"], content=new)
                said += 1
            for r in scope.hit_rows(d, "messages", ("tool_calls",), extra=("message_id",), where="tool_calls IS NOT NULL"):
                try:
                    calls = json.loads(r["tool_calls"] or "[]")
                except ValueError:
                    new_calls, changed = _scrub_meta(r["tool_calls"], scope)
                    if changed:
                        message_patch_in(d, r["message_id"], tool_calls=new_calls)
                        said += 1
                    continue
                if not isinstance(calls, list):
                    new_calls, changed = _scrub_meta(r["tool_calls"], scope)
                    if changed:
                        message_patch_in(d, r["message_id"], tool_calls=new_calls)
                        said += 1
                    continue
                changed = False
                for tc in calls:
                    fn = tc.get("function") if isinstance(tc, dict) else None
                    if not isinstance(fn, dict):
                        continue
                    name = str(fn.get("name") or "")
                    raw_args = fn.get("arguments")
                    if name.startswith("forget"):
                        # 遗忘计划 / 整主题遗忘（forget.topic）的工具调用参数里是用户原话：换成占位，保留 action。
                        try:
                            args = json.loads(raw_args or "{}")
                        except (TypeError, ValueError):
                            args = None
                        action = str(args.get("action") or "") if isinstance(args, dict) else ""
                        suffix = name.split(".", 1)[1] if "." in name else (name.split("__", 1)[1] if "__" in name else "")
                        kind = action or suffix
                        if kind == "confirm" or suffix == "confirm":
                            continue  # plan_id 不是原文
                        if kind in ("plan", "topic") or scope.hit(str(raw_args or "")):
                            new_args: dict = {"queries": [REDACTED_QUERY]}
                            if kind in ("plan", "topic"):
                                new_args["action"] = kind
                            new_raw = json.dumps(new_args, ensure_ascii=False)
                            if new_raw != raw_args:
                                fn["arguments"] = new_raw
                                changed = True
                        continue
                    if scope.hit(str(raw_args or "")):  # 调用参数里写到它的（记一笔、搜一下）：参数清掉
                        fn["arguments"] = json.dumps({"removed": True})
                        changed = True
                if changed:
                    message_patch_in(d, r["message_id"], tool_calls=json.dumps(calls, ensure_ascii=False))
                    said += 1
            for r in scope.hit_rows(d, "messages", ("meta",), extra=("message_id",)):
                new_meta, changed = _scrub_meta(r.get("meta"), scope)
                if changed:
                    message_patch_in(d, r["message_id"], meta=new_meta)
                    said += 1
        if said:
            out["messages"] = said
        t = 0
        if d.has("todos"):
            for r in d.scan("session_id, items", "todos"):
                try:
                    items = json.loads(r["items"] or "[]")
                except ValueError:  # 不是清单格式：整行有这件事就清空
                    items = None if not scope.hit(r["items"] or "") else []
                    if items == []:
                        t += 1
                        todos_replace(None, r["session_id"], [], db=d)
                    continue
                keep = [it for it in items if not scope.hit(str(it.get("text", "") if isinstance(it, dict) else it))]
                if len(keep) != len(items):
                    t += len(items) - len(keep)
                    todos_replace(None, r["session_id"], keep, db=d)
        if t:
            out["todos"] = t
    if scope.request_session and not scope.archive and scope.matching:
        from ..mem.forget_run import REDACTED_QUERY

        for r in d.all("SELECT message_id, tool_calls FROM messages WHERE session_id=? AND tool_calls LIKE '%forget%plan%'", (scope.request_session,)):
            calls = json.loads(r["tool_calls"])
            for tc in calls:
                fn = tc.get("function") or {}
                try:
                    act = (json.loads(fn.get("arguments") or "{}") or {}).get("action")
                except (ValueError, AttributeError):
                    act = None
                if fn.get("name") in ("forget__plan", "forget.plan") or (fn.get("name") == "forget" and act == "plan"):
                    fn["arguments"] = json.dumps({**({"action": "plan"} if act else {}), "queries": [REDACTED_QUERY]}, ensure_ascii=False)
            message_patch_in(d, r["message_id"], tool_calls=json.dumps(calls, ensure_ascii=False))
    return out


# 任务模块取消排着的交办根时要删那条根消息：高层把函数登记给低层（模块级、加载即登记，重复登记覆盖），任务模块不再反向 import 这里。
from ..jobs import control as _jobs_control  # noqa: E402

_jobs_control.on_cancel_root(delete_message)
