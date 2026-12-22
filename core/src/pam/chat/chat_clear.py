# 清空对话（会话级「从这里重新开始」，设计 docs/design/chat-clear.md；接口 proto/CONTRACT.md chat.clear.* / chat.cleared）。
# 不删消息、不换会话 id：在 sessions.context 里记一个分界点 clear = {id, at, t, by, prev?, todos?}（at = 秒，created_at 不大于它的消息算清空前）。
# 默认的历史（chat.history）和模型上下文（Agent.history）只取分界点之后，压缩只压之后的，旧的压缩摘要在分界点之前所以也不带；
# 搜索、导出、按设备删、保留期照旧看全部消息。清空 = 主聊天一条不剩（用户 11-13 19:1x）：主动卡、目标消息、还没办完的手机 / 浏览器任务卡、
# 在跑的工作流、等确认的卡，都不再带到清空后的界面（kept 恒为空，字段留着给旧端）；后台的事照常跑或等着，等审批的照样在审批列表里。
# 主动卡在目标页「主动发现」里照常列（只看卡本身的状态，和清没清空无关），之后被触发时照常发到主聊天最新的位置。
# 存在已有的 JSON 列里，不加表不加列，旧版 Core 照常打开。
from __future__ import annotations

import asyncio
import inspect
import json
import logging
from typing import TYPE_CHECKING, Any, Callable

from ..base import design
from ..store.db import dumps, new_id, now
from ..store.events import CHAT_CLEARED, SESSIONS_UPDATED
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.chat_clear")

KINDS = ("main", "side", "feed", "idea", "goal")  # 用户能看到聊天的会话（agent.VISIBLE_KINDS）；群会话的工作在各 Bot 的会话里，不在这里清


def _pol(key: str, default: Any) -> Any:
    return design.policy("reply").get(f"clear.{key}", default)


def _ctx(raw: str | None) -> dict:
    try:
        c = json.loads(raw or "{}")
    except ValueError:
        return {}
    return c if isinstance(c, dict) else {}


def state(db, sid: str) -> dict | None:
    """这个会话现在的分界点；没清空过（或撤销回了没清空过）返回 None。"""
    r = db.one("SELECT context FROM sessions WHERE session_id=?", (sid,))
    s = _ctx(r["context"]).get("clear") if r else None
    return s if isinstance(s, dict) and isinstance(s.get("at"), (int, float)) else None


def cut(db, sid: str) -> float:
    """分界点（秒）：created_at 不大于它的消息是清空前的；没有分界点为 0。"""
    s = state(db, sid)
    return float(s["at"]) if s else 0.0


def undo_left_ms(rec: dict | None) -> int:
    """这次清空还能撤销多久（毫秒，0 = 不能了）。给剩余时长而不是截止时刻：端上按自己的钟倒数，不受两边时钟差影响。"""
    if not rec:
        return 0
    return max(0, int((float(rec.get("t") or 0) + float(_pol("undo_s", 600)) - now()) * 1000))


# ---------- 待办清单（todos 表的属主：别的模块读写清单都调这里） ----------
def todos_replace(app: "App", sid: str, items: list, *, c=None, db=None) -> None:
    """这个会话的待办清单整个换成 items（没有这行就建）。"""
    def go(cx) -> None:
        cx.execute("INSERT INTO todos(session_id,items,updated_at) VALUES(?,?,?) ON CONFLICT(session_id) DO UPDATE SET items=excluded.items, updated_at=excluded.updated_at",
                   (sid, dumps(items), now()))
    if c is not None:
        go(c)
    else:
        with (db or app.db).write() as cx:
            go(cx)


def todos_drop(app: "App", sid: str, *, c=None) -> None:
    """删这个会话的待办清单行。"""
    if c is not None:
        c.execute("DELETE FROM todos WHERE session_id=?", (sid,))
        return
    with app.db.write() as cx:
        cx.execute("DELETE FROM todos WHERE session_id=?", (sid,))


def todos_upsert_row(app: "App", row: dict, *, c=None) -> None:
    """桌面混合执行的镜像行：只收白名单里的列（session_id items updated_at），未知列丢弃。"""
    keys = [k for k in row if k in ("session_id", "items", "updated_at")]
    if not keys:
        return
    def go(cx) -> None:
        cx.execute(f"INSERT OR REPLACE INTO todos({','.join(keys)}) VALUES({','.join('?' for _ in keys)})", [row[k] for k in keys])
    if c is not None:
        go(c)
    else:
        with app.db.write() as cx:
            go(cx)


def _write(app: "App", sid: str, rec: dict | None) -> None:
    with app.db.write() as c:
        row = c.execute("SELECT context FROM sessions WHERE session_id=?", (sid,)).fetchone()
        ctx = _ctx(row[0] if row else None)
        if rec:
            ctx["clear"] = rec
        else:
            ctx.pop("clear", None)
        app.session_store.session_patch(sid, context=dumps(ctx), c=c)


def kept(app: "App", sid: str, at: float | None = None) -> list[str]:
    """清空时带到新界面的消息：恒为空（清空 = 主聊天一条不剩，用户 11-13）。chat.clear / chat.cleared / chat.history 的 kept 字段留着给旧端，
    在跑的手机 / 浏览器任务、工作流、等确认的卡在后台照常跑或等着，只是不再画回清空后的对话。"""
    return []


def shown(app: "App", mid: str) -> bool:
    """这条消息现在在不在他对话里（chat.history 不带 cleared 时返回的范围）：消息还在，而且在分界点之后。"""
    m = app.db.one("SELECT session_id, created_at FROM messages WHERE message_id=?", (mid,))
    if not m:
        return False
    at = cut(app.db, m["session_id"])
    return not at or m["created_at"] > at


def pending_approvals(app: "App", sid: str) -> int:
    return app.db.one("SELECT COUNT(*) AS n FROM approvals WHERE session_id=? AND status='pending'", (sid,))["n"]


def preview(app: "App", sid: str) -> dict:
    """确认框要说的几件事：有没有一轮在回、排着几条、几件等审批的（照样在审批列表里；清空不再把别的卡带到新界面，open 只数等审批的）。"""
    ag = app.agent
    s = ag.app.session_store.session(sid)
    if s["kind"] not in KINDS:
        raise ValueError("这种会话不能清空")
    return {"session_id": sid, "busy": ag.busy(sid), "queued": len(ag.queue.queue_items(sid)), "open": pending_approvals(app, sid)}


async def clear(app: "App", sid: str, *, stop=None, by: str | None = None) -> dict:
    """清空：正在回的这一轮先停（stop 是 chat.cancel，带混合模式和谁停的日志），排着的话先不取，记分界点，再放开排队接着发。
    返回 {session_id, clear_id, cleared_at(毫秒), kept, undo_left_ms}；这一轮约 stop_wait_s 秒内没停下抛 TimeoutError（RPC 回 busy）。"""
    ag = app.agent
    s = ag.app.session_store.session(sid)  # 不存在 -> KeyError -> not_found
    if s["kind"] not in KINDS:
        raise ValueError("这种会话不能清空")
    rec, at = await with_session_stopped(app, sid, lambda: _mark_cleared(app, sid, by), stop=stop)
    keep = kept(app, sid, at)
    out = {"session_id": sid, "clear_id": rec["id"], "cleared_at": int(at * 1000), "kept": keep, "undo_left_ms": undo_left_ms(rec)}
    app.bus.emit(CHAT_CLEARED, out)
    app.bus.emit(SESSIONS_UPDATED, {"session_id": sid, "change": "cleared"})
    log.info("清空对话 %s（%s）", sid, rec["id"])
    return out


async def with_session_stopped(app: "App", sid: str, fn: Callable[[], Any], *, stop=None) -> Any:
    """会话级改动（清空、/compact、非主聊天的 /clear）的唯一入口（04 根因 D，G06-F7）：正在回的这一轮先停、等它真停下，
    排着的话先不取，再调 fn()（可以是协程），最后放开排队。约 stop_wait_s 秒内没停下抛 TimeoutError，fn 不执行。
    stop 是 chat.cancel（带混合模式和谁停的日志）；不给就本机直接取消。"""
    ag = app.agent
    ag.queue.hold_queue(sid, True)
    try:
        if ag.busy(sid):
            if stop is not None:
                await stop()
            else:
                ag.cancel(sid, how="host")
            t0 = now()
            while ag.busy(sid) and now() - t0 < float(_pol("stop_wait_s", 10)):
                await asyncio.sleep(0.05)
            if ag.busy(sid):
                raise TimeoutError("正在回复的这一轮没停下来")
        elif stop is not None and sid in getattr(app.hybrid, "proxy_sessions", ()):  # 混合模式这一轮在云端跑：本机看不到忙不忙，照样叫停（停空闲会话无副作用）
            await stop()
        result = fn()
        return await result if inspect.isawaitable(result) else result
    finally:
        ag.queue.hold_queue(sid, False)


def _mark_cleared(app: "App", sid: str, by: str | None) -> tuple[dict, float]:
    """记分界点、收起待办和一次性说明；返回 (这次清空的记录, 分界时间)。调用方已停好回合、扣住排队。"""
    from .sessions import mark_seen

    ag = app.agent
    waiting = ag.queue.waiting_ids(sid)
    # 最后一条「不是排队中」的消息的时间：让库去取 MAX，不把长对话的全部 id 和时间读进来（json_each 不受绑定变量个数限制）
    row = app.db.one("SELECT MAX(created_at) AS t FROM messages WHERE session_id=? AND message_id NOT IN (SELECT value FROM json_each(?))",
                     (sid, json.dumps(sorted(waiting))))
    last = (row["t"] if row else None) or 0.0
    at = max(now(), float(last)) + 1e-6
    prev = state(app.db, sid)
    todo = app.db.one("SELECT items FROM todos WHERE session_id=?", (sid,))
    items = json.loads(todo["items"]) if todo and todo["items"] else []
    rec: dict[str, Any] = {"id": new_id("clr"), "at": at, "t": now(), **({"by": by} if by else {}),
                           **({"prev": {k: v for k, v in prev.items() if k != "prev"}} if prev else {}), **({"todos": items} if items else {})}
    _write(app, sid, rec)
    if items:  # 这段对话的待办清单也算上下文：收起来（撤销时放回），不然回合收尾会接着续跑旧清单
        todos_drop(app, sid)
    ag.drop_turn_notes(sid)  # 给下一轮的一次性说明（被打断续跑、刚压缩过）说的是清空前的事
    mark_seen(app, sid, at)
    return rec, at


def undo(app: "App", sid: str, clear_id: str) -> dict:
    """撤销最近这次清空：分界点回到清空前（上一次清空的位置，或没有），收起的待办放回。不是这次的 id 回 KeyError，过了 undo_s 回 TimeoutError。"""
    app.session_store.session(sid)
    cur = state(app.db, sid)
    if not cur or cur.get("id") != clear_id:
        raise KeyError("这次清空已经撤销过，或之后又清空过")
    if now() - float(cur.get("t") or 0) > float(_pol("undo_s", 600)):
        raise TimeoutError("清空已经过了能撤销的时间")
    prev = cur.get("prev") if isinstance(cur.get("prev"), dict) else None
    _write(app, sid, prev)
    items = cur.get("todos") or []
    if items and not app.db.one("SELECT 1 AS x FROM todos WHERE session_id=? AND items NOT IN ('', '[]')", (sid,)):
        todos_replace(app, sid, items)
    out = {"session_id": sid, "clear_id": prev.get("id") if prev else None, "cleared_at": int(float(prev["at"]) * 1000) if prev else None,
           "kept": kept(app, sid, float(prev["at"])) if prev else [], "undo_left_ms": undo_left_ms(prev), "undone": True}
    app.bus.emit(CHAT_CLEARED, out)
    app.bus.emit(SESSIONS_UPDATED, {"session_id": sid, "change": "cleared"})
    log.info("撤销清空 %s（%s）", sid, clear_id)
    return out


def routes(app, rpc) -> "list[Route]":
    from ..base.rpc_base import RpcError, need

    def _sid(p: dict) -> str:
        return p.get("session_id") or app.session_store.main_session_id()

    async def chat_clear(p, conn):
        sid = _sid(p)
        if app.freeze.on():
            raise RpcError("busy", "数据正在恢复，稍后再清空")
        who = conn.who.get("node_id") if conn is not None and isinstance(getattr(conn, "who", None), dict) else None
        try:
            return await clear(app, sid, stop=lambda: rpc.route("chat.cancel").fn({"session_id": sid}, conn, how="host"), by=who)
        except TimeoutError as e:
            raise RpcError("busy", str(e)) from e

    async def chat_clear_preview(p, conn):
        return preview(app, _sid(p))

    async def chat_clear_undo(p, conn):
        need(p, "clear_id")
        try:
            return undo(app, _sid(p), str(p["clear_id"]))
        except TimeoutError as e:
            raise RpcError("expired", str(e)) from e

    return [
        Route("chat.clear", chat_clear, owner="U14-session-persona", kind="write"),
        Route("chat.clear.preview", chat_clear_preview, owner="U14-session-persona", kind="read"),
        Route("chat.clear.undo", chat_clear_undo, owner="U14-session-persona", kind="write")]
