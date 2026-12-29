# 会话与消息的仓库（U14）：主会话、建 / 取 / 删 / 列会话，读历史、写消息、以 AI 身份发一条消息。
# 回合单元（U13）的状态不在这里：「这个会话回合是否在跑」「删会话时清它的读文件记录」由 Agent 启动时登记进来（is_busy / on_delete），
# 本模块不 import agent。装配名 app.session_store。
from __future__ import annotations

import asyncio
import json
import re
import sqlite3
from contextlib import contextmanager
from typing import TYPE_CHECKING, Callable

from ..base import jsonx
from ..base import locale as i18n
from ..turn import reply
from . import sidechat
from ..store import tables
from ..store.db import dumps, esc_like, new_id, now
from ..store.events import BOT_MESSAGE, DELTA_MESSAGE_DONE, DELTA_MESSAGE_START, DELTA_TURN_DONE, SESSIONS_UPDATED

if TYPE_CHECKING:
    from ..app import App

MAIN = "main"
MAIN_TITLE = "主要聊天"  # 主聊天名字固定（sessions-rpc R-06）；客户端按语言本地化显示
VISIBLE_KINDS = ("main", "side", "feed", "idea", "goal")
SESSION_COLS = frozenset(tables.TABLES["sessions"].mirror_cols) - {"session_id"}  # session_patch 的列白名单（表加列时随登记表走）
MESSAGE_COLS = frozenset(tables.TABLES["messages"].mirror_cols) - {"message_id"}  # message_patch 的列白名单
_META_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
# 消息不属于被用户停止的那一轮输入（messages 别名 m；meta.stopped 由 _mark_stopped 写）。meta 读坏的行（world 种子把它砍在半截）按「没记 stopped」算，
# 不让裸 json_extract 抛 sqlite3.OperationalError: malformed JSON（2026-12-10 ds 线跑批：这种行冒成 turn error 记成环境错误）
STOPPED_SQL = f"COALESCE({jsonx.sql_meta('m.meta', '$.stopped')},0)=0"
HISTORY_ALL = 100_000  # 单次 history 的行数上限，压缩用 before 逐页读取；端上一页的上限在 rpc.py 的 Schema(page_max)


def _table_columns(cx, table: str) -> set[str]:
    """当前表实际有哪些列（写事务里用连接查；T1 的 session_seq/next_message_seq/... 未落地时静态回退）。"""
    try:
        return {str(r[1]) for r in cx.execute(f"PRAGMA table_info({table})").fetchall()}
    except (sqlite3.DatabaseError, AttributeError, TypeError):
        return set()


def _history_limit(limit: "int | None") -> int:
    """history 的 limit 归一：None → 一页默认；负数（内部「全部」哨兵）→ HISTORY_ALL；0 与超大值钳到 [1, HISTORY_ALL]。"""
    n = 50 if limit is None else int(limit)
    if n < 0:
        return HISTORY_ALL
    return max(1, min(n, HISTORY_ALL))


def message_patch_in(db, mid: str, *, c=None, **cols) -> int:
    """没有 app 也能用的 message_patch：遗忘钩子在备份包副本上改消息（forget_run 传 app=None）时调这个；db 是 scope.conn(...) 给的库，c 是已开着的写事务。"""
    sets, args = SessionStore._sets(cols, MESSAGE_COLS, "messages")
    if c is not None:
        return c.execute(f"UPDATE messages SET {sets} WHERE message_id=?", (*args, mid)).rowcount
    with db.write() as cx:
        return cx.execute(f"UPDATE messages SET {sets} WHERE message_id=?", (*args, mid)).rowcount


def compaction_summary_in(db, compaction_id: str, text: str, *, c=None) -> int:
    """没有 app 也能用：遗忘钩子改压缩记录里的摘要文字（备份包副本上 app 是 None）。db 是 scope.conn(...) 给的库，c 是已开着的写事务。"""
    sql = "UPDATE compactions SET summary_text=? WHERE compaction_id=?"
    if c is not None:
        return c.execute(sql, (text, compaction_id)).rowcount
    with db.write() as cx:
        return cx.execute(sql, (text, compaction_id)).rowcount


class SessionStore:
    def __init__(self, app: "App", db, bus):
        self.app = app
        self.db = db
        self.bus = bus
        self.enforce: Callable[[str, str], str] = lambda sid, text: text  # 回合单元登记：回复入库前的兜底（Agent._enforce：签名 emoji 冷却）
        self.is_busy: Callable[[str], bool] = lambda sid: False  # 回合单元登记：这个会话此刻有回合在跑（Agent.busy）
        self._on_delete: list[Callable[[str], None]] = []  # 回合单元登记：会话被删时清自己按会话记的东西
        self.deleting: set[str] = set()  # 异步删除分批提交期间，不能再往这棵会话树里写新消息或挂子会话。

    def on_delete(self, fn: Callable[[str], None]) -> None:
        self._on_delete.append(fn)

    @contextmanager
    def _w(self, c=None, db=None):
        """写事务：调用方已经开着一个（c）就接着用，让几张表的写入还在同一个事务里；否则自己开一个（db 缺省是主库，遗忘钩子传备份包副本）。"""
        if c is not None:
            yield c
        else:
            with (db or self.db).write() as cx:
                yield cx

    @staticmethod
    def _sets(cols: dict, allowed: frozenset, what: str) -> tuple[str, list]:
        bad = set(cols) - allowed
        if bad:
            raise ValueError(f"{what} 不能改这些列：{sorted(bad)}")
        if not cols:
            raise ValueError(f"{what} 没有要改的列")
        return ", ".join(f"{k}=?" for k in cols), list(cols.values())

    # ---------- 会话 ----------
    def main_session_id(self) -> str:
        if not self.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (MAIN,)):
            t = now()
            with self.db.write() as c:
                c.execute("INSERT OR IGNORE INTO sessions(session_id,kind,title,created_at,updated_at,seen_at) VALUES(?,?,?,?,?,?)", (MAIN, "main", MAIN_TITLE, t, t, t))
        return MAIN

    def new_session(self, kind: str = "side", title: str | None = None, parent_id: str | None = None, context: dict | None = None, depth: int = 0, *,
                    session_id: str | None = None, archived: int = 0, seen: bool = True, notify: bool = True, c=None) -> str:
        """seen=False：seen_at 留空（没人看过的内部会话）；notify=False：不发 sessions.updated（对端镜像 / 内部影子会话）；c：调用方已开着的写事务。"""
        sid = session_id or new_id("ses")
        t = now()
        with self._w(c) as cx:
            if parent_id in self.deleting:
                raise KeyError("会话不存在")
            cx.execute("INSERT INTO sessions(session_id,kind,title,parent_id,context,depth,archived,created_at,updated_at,seen_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (sid, kind, title, parent_id, dumps(context or {}), depth, archived, t, t, t if seen else None))
            if notify:
                self.bus.emit(SESSIONS_UPDATED, {"session_id": sid, "change": "created", "kind": {"feed": "discuss", "goal": "side"}.get(kind, kind)})  # 契约 kind
        return sid

    def session_patch(self, sid: str, *, change: str | None = None, c=None, db=None, **cols) -> int:
        """改会话的列（白名单 SESSION_COLS，白名单外直接抛错）；返回改到的行数。给了 change 才发 sessions.updated。"""
        sets, args = self._sets(cols, SESSION_COLS, "sessions")
        with self._w(c, db) as cx:
            n = cx.execute(f"UPDATE sessions SET {sets} WHERE session_id=?", (*args, sid)).rowcount
            if change and n:
                self.bus.emit(SESSIONS_UPDATED, {"session_id": sid, "change": change})
        return n

    def session_touch(self, sid: str, at: float | None = None, *, c=None) -> None:
        with self._w(c) as cx:
            cx.execute("UPDATE sessions SET updated_at=? WHERE session_id=?", (at or now(), sid))

    def session_seen(self, sid: str, at: float, *, c=None) -> None:
        """读到哪：seen_at 只往后走，同时放掉手动标的未读。"""
        with self._w(c) as cx:
            cx.execute("UPDATE sessions SET seen_at=MAX(COALESCE(seen_at,0),?), manual_unread=0 WHERE session_id=?", (at, sid))

    def session_title_if_empty(self, sid: str, title: str, kinds: tuple[str, ...], *, c=None) -> bool:
        """标题还空的会话补一个标题（用户改过名的不覆盖）；补上了返回 True。"""
        with self._w(c) as cx:
            n = cx.execute(f"UPDATE sessions SET title=? WHERE session_id=? AND kind IN ({','.join('?' * len(kinds))}) AND COALESCE(title,'')=''",
                           (title, sid, *kinds)).rowcount
        return bool(n)

    def session_delete(self, sids: list[str], *, c=None, db=None) -> int:
        """只删 sessions 行；消息、卡片等其它表由遗忘编排（forget_run）和 purge_session 各自处理。"""
        sids = list(sids)
        n = 0
        with self._w(c, db) as cx:
            for i in range(0, len(sids), 500):
                part = sids[i:i + 500]
                n += cx.execute(f"DELETE FROM sessions WHERE session_id IN ({','.join('?' * len(part))})", part).rowcount or 0
        return n

    def session_upsert_row(self, row: dict, *, c=None) -> None:
        """桌面混合执行的镜像行：只收白名单里的列，未知列丢弃。"""
        self._upsert("sessions", SESSION_COLS | {"session_id"}, row, c)

    def _upsert(self, table: str, allowed: frozenset, row: dict, c=None) -> None:
        keys = [k for k in row if k in allowed]
        if not keys:
            return
        with self._w(c) as cx:
            have = {r[1] for r in cx.execute(f"PRAGMA table_info({table})")}
            # 序列列是 schema 新增列：表里已有就收下（T1 把列加进 mirror 白名单前也能镜像 / 分配）。
            seq_cols = {"session_seq", "next_message_seq", "settled_turn_seq"} if table in ("messages", "sessions") else set()
            keys = [k for k in [*keys, *(k for k in seq_cols if k in row and k not in keys)] if k in have]
            if table == "messages" and "session_seq" in have:
                sid = row.get("session_id")
                seq = row.get("session_seq")
                if seq is None and sid:
                    seq = self._allocate_seq(cx, sid, have_sessions="next_message_seq" in _table_columns(cx, "sessions"))
                    if "session_seq" not in keys:
                        keys.append("session_seq")
                    row = {**row, "session_seq": seq}
                elif seq is not None and sid:
                    ses_cols = _table_columns(cx, "sessions")
                    if "next_message_seq" in ses_cols:
                        cx.execute("UPDATE sessions SET next_message_seq=MAX(COALESCE(next_message_seq,1),?) WHERE session_id=?",
                                   (int(seq) + 1, sid))
            if not keys:
                return
            if table == "sessions":
                cx.execute(f"INSERT OR REPLACE INTO sessions({','.join(keys)}) VALUES({','.join('?' for _ in keys)})", [row[k] for k in keys])
            else:
                cx.execute(f"INSERT OR REPLACE INTO messages({','.join(keys)}) VALUES({','.join('?' for _ in keys)})", [row[k] for k in keys])

    def _allocate_seq(self, cx, sid: str, *, have_sessions: bool) -> int:
        """会话内分配下一个 session_seq（调用方已在 BEGIN IMMEDIATE 写事务里）。"""
        if have_sessions:
            row = cx.execute("SELECT next_message_seq FROM sessions WHERE session_id=?", (sid,)).fetchone()
            if row is not None:
                seq = max(1, int(row[0] or 1))
                cx.execute("UPDATE sessions SET next_message_seq=? WHERE session_id=?", (seq + 1, sid))
                return seq
        row = cx.execute("SELECT COALESCE(MAX(session_seq),0) FROM messages WHERE session_id=?", (sid,)).fetchone()
        return int(row[0] or 0) + 1

    def _side_visible(self, sid: str, text: str) -> None:
        """旁聊写入一条可见用户消息：标题为空就按首句补（titled）；这是第一条可见消息就通知列表（listed，sidechat S-15）。"""
        if sid == MAIN:
            return
        if sidechat.fill_title(self.app, sid, text):
            self.bus.emit(SESSIONS_UPDATED, {"session_id": sid, "change": "titled"})
        n = self.db.one(f"SELECT COUNT(*) AS n FROM messages m WHERE session_id=? AND {sidechat.visible_sql('m')}", (sid,))["n"]
        if n == 1:
            self.bus.emit(SESSIONS_UPDATED, {"session_id": sid, "change": "listed"})

    def session(self, sid: str) -> dict:
        s = self.db.one("SELECT * FROM sessions WHERE session_id=?", (sid,))
        if not s:
            raise KeyError("会话不存在")  # 不带 id（sidechat S-10）；客户端按 not_found 出文案
        s["context"] = json.loads(s["context"] or "{}")
        return s

    def delete_session(self, sid: str, *, retract_memories: bool = True, prepared: bool = False) -> None:
        """删除会话及其消息、子 agent 会话（产物保留）；goals.delete 等复用（sessions-rpc R-08）。"""
        from .sessions import purge_session

        purge_session(self.app, sid, retract_memories=retract_memories, prepared=prepared)

    def notify_deleted(self, sid: str) -> None:
        for fn in self._on_delete:
            fn(sid)

    async def maintain_side_chats(self, started_at: float, stop: asyncio.Event) -> None:
        """每日清理普通旁聊。只处理已经空闲的会话，不主动停任务或替人撤掉审批。"""
        from ..datalife.cascade import busy_lines
        from .sessions import PERSONAL_RETENTION_DAYS, busy_work, personal_side, set_archived, sub_sessions

        if self.app.hybrid.local and self.app.cfg.core_role == "hybrid":
            return  # 混合模式的本机副本不单独清理
        period = PERSONAL_RETENTION_DAYS * 86400
        cutoff = now() - period
        due = ("s.kind='side' AND s.pinned=0 AND ((s.archived=0 AND s.updated_at<=?)"
               " OR (s.archived=1 AND s.archived_at>0 AND s.archived_at<=?))"
               f" AND EXISTS (SELECT 1 FROM messages m WHERE m.session_id=s.session_id AND {sidechat.visible_sql()})")
        rows = self.db.all(f"SELECT s.session_id FROM sessions s WHERE {due}", (cutoff, cutoff))
        for row in rows:
            await asyncio.sleep(0)
            if stop.is_set():
                break
            sid = row["session_id"]
            # 逐条重读，避免目前已恢复、已置顶或刚发了消息的会话仍按旧快照处理。
            with self.db.write():
                s = self.db.one(f"SELECT s.* FROM sessions s WHERE s.session_id=? AND {due}", (sid, cutoff, cutoff))
                if not s:
                    continue
                try:
                    s["context"] = json.loads(s["context"])
                except (ValueError, TypeError):
                    continue
                if not personal_side(s):
                    continue
                # 升级时就已过期的历史归档再留 30 天。新近手动归档仍按真实归档时间算。
                if s["archived"] and s["archived_at"] <= started_at - period and cutoff < started_at:
                    continue
                tree = [sid, *sub_sessions(self.app, sid)]
                if any(self.app.hybrid.owners.get(member)["owner"] != "cloud" for member in tree):
                    continue
                # 附件上传早于发送，尚未发出的草稿不会更新会话时间。跨会话投递另有独立队列。
                slots = ",".join("?" * len(tree))
                if self.db.one(f"SELECT 1 FROM uploads WHERE session_id IN ({slots}) AND created_at>? LIMIT 1", (*tree, cutoff)):
                    continue
                if self.db.one(f"SELECT 1 FROM comm_deliveries WHERE status='queued' AND "
                               f"(from_session IN ({slots}) OR to_session IN ({slots})) LIMIT 1", (*tree, *tree)):
                    continue
                if any(busy_work(self.app, sid).values()) or busy_lines(self.app, sids=tree):
                    continue
                if s["archived"]:
                    # 旁聊到期只清会话数据，保留长期记忆和人物页。
                    self.delete_session(sid, retract_memories=False)
                    self.bus.emit(SESSIONS_UPDATED, {"session_id": sid, "change": "deleted"})
                else:
                    set_archived(self.app, sid, True)

    def sessions(self, include_hidden: bool = False) -> list[dict]:
        sql = "SELECT s.*, (SELECT COUNT(*) FROM messages m WHERE m.session_id=s.session_id) AS n FROM sessions s"
        if not include_hidden:
            sql += f" WHERE kind IN ({','.join(repr(k) for k in VISIBLE_KINDS)})"
        return self.db.all(sql + " ORDER BY (session_id='main') DESC, updated_at DESC")

    def history(self, sid: str, limit: int = 50, include_compacted: bool = False, before: str | None = None, query: str | None = None,
                since: float | None = None) -> list[dict]:
        """since：只取 created_at 大于它的；不给时模型上下文（include_compacted=False）从清空对话的分界点之后取（chat_clear），全量读取不限。
        before：上一页最早那一条的 message_id，按 (created_at, rowid) 复合比较往前翻——同一秒入库的多条消息不会在页边界上被跳过，
        也不再重复（C6-11）。before 在这个会话里查不到（被删 / 拼错 / 游标过期）→ KeyError（网关映射 not_found），
        绝不退化成「第一页」（C6-12）。limit：负值钳到 HISTORY_ALL，其余钳到 [1, HISTORY_ALL]（压缩已改用 before 分页，不靠负值一次读完）。"""
        from .chat_clear import cut

        n = _history_limit(limit)
        with self.db.snapshot():
            cols = tables.columns_of(self.db, "messages")
            seq_mode = "session_seq" in cols
            order_key = "session_seq" if seq_mode else "created_at"
            sql, args = "SELECT * FROM messages WHERE session_id=?", [sid]
            if not include_compacted:
                sql += " AND compacted=0"
            if since is None and not include_compacted:
                since = cut(self.db, sid)
            if since:
                sql += " AND created_at>?"
                args.append(since)
            if query:
                sql += " AND content LIKE ? ESCAPE '\\'"
                args.append(f"%{esc_like(query)}%")
            if before:
                # 同一时间/同一序号先按 rowid 定位，再取更早的消息，避免遇到大量同时间戳时每页从头扫描。
                b = self.db.one(f"SELECT {order_key} AS key_val, rowid AS at_row FROM messages WHERE message_id=? AND session_id=?",
                                (str(before).removeprefix("msg:"), sid))  # 对外句柄是 msg:<message_id>（comm.read 回的那一列），游标两种写法都收
                if not b:
                    raise KeyError("往前翻的那条消息不在了")
                rows = self.db.all(sql + f" AND {order_key} = ? AND rowid < ? ORDER BY {order_key} DESC, rowid DESC LIMIT ?",
                                   (*args, b["key_val"], b["at_row"], n))
                if len(rows) < n:
                    rows.extend(self.db.all(sql + f" AND {order_key} < ? ORDER BY {order_key} DESC, rowid DESC LIMIT ?",
                                            (*args, b["key_val"], n - len(rows))))
            else:
                rows = self.db.all(sql + f" ORDER BY {order_key} DESC, rowid DESC LIMIT ?", (*args, n))
        rows.reverse()
        return rows

    def add_message(self, sid: str, role: str, content: str = "", *, tool_calls: list | None = None, tool_call_id: str | None = None,
                    name: str | None = None, meta: dict | None = None, message_id: str | None = None, reply_to: str | None = None,
                    created_at: float | None = None, reply_target: str | None = None, touch: bool = True, on_conflict: str | None = None,
                    session_seq: int | None = None, c=None) -> str:  # default-ok: None = 自动分配下一个 session_seq（要固定序号时调用方显式传）
        """reply_to = 本轮在回哪条输入（轮次链接）；reply_target = 引用的那条消息（B:react-core RC-DATA-2）。
        touch：同时更新会话的 updated_at；on_conflict：同一个 message_id 已有时 "ignore" 跳过、"update" 只改 content 和 meta（混合执行补写工具结果用）；
        c：调用方已经开着的写事务（和别的表的写入放在一起）。"""
        mid = message_id or new_id("msg")
        t = now() if created_at is None else created_at
        content = self.app.redactor.redact(content, i18n.effective(self.app))  # DEC-130：所有角色入库前遮密钥（用户贴的、模型写的、工具读到的），按格式认出的换成代号
        if tool_calls:  # S-PV-10：模型写进工具参数的密钥值也遮（入库后每轮回放）；执行时用的是原参数
            tool_calls = self.app.redactor.redact_obj(tool_calls, i18n.effective(self.app))
        verb = "INSERT OR IGNORE" if on_conflict == "ignore" else "INSERT"
        tail = " ON CONFLICT(message_id) DO UPDATE SET content=excluded.content,meta=excluded.meta" if on_conflict == "update" else ""
        with self._w(c) as cx:
            if sid in self.deleting:
                raise KeyError("会话不存在")
            msg_cols = _table_columns(cx, "messages")
            if "session_seq" in msg_cols:
                have_ses = "next_message_seq" in _table_columns(cx, "sessions")
                if session_seq is not None:
                    seq = int(session_seq)
                    if have_ses:
                        cx.execute("UPDATE sessions SET next_message_seq=MAX(COALESCE(next_message_seq,1),?) WHERE session_id=?",
                                   (seq + 1, sid))
                else:
                    seq = self._allocate_seq(cx, sid, have_sessions=have_ses)
                cx.execute(f"{verb} INTO messages(message_id,session_id,role,content,tool_calls,tool_call_id,name,reply_to,meta,created_at,reply_target,session_seq)"
                           f" VALUES(?,?,?,?,?,?,?,?,?,?,?,?){tail}",
                           (mid, sid, role, content, dumps(tool_calls) if tool_calls else None, tool_call_id, name, reply_to, dumps(meta or {}), t, reply_target, seq))
            else:
                cx.execute(f"{verb} INTO messages(message_id,session_id,role,content,tool_calls,tool_call_id,name,reply_to,meta,created_at,reply_target)"
                           f" VALUES(?,?,?,?,?,?,?,?,?,?,?){tail}",
                           (mid, sid, role, content, dumps(tool_calls) if tool_calls else None, tool_call_id, name, reply_to, dumps(meta or {}), t, reply_target))
            if touch:
                cx.execute("UPDATE sessions SET updated_at=? WHERE session_id=?", (now(), sid))
        return mid

    def reallocate_seq(self, mid: str, *, c=None) -> int | None:
        """把一条已有消息挪到会话序列的尾巴（排队输入开轮 / steer 并入 / T5 复用已有输入时调用）；返回新的 session_seq。
        顺序键是 session_seq，创建时间 created_at 也一并挪到此刻：chat_clear 的 since=cut 和按 created_at 的旧路径
        才不会把排过队的这条输入当成清空前的旧消息过滤掉。表还没有 session_seq 列（T1 未落地的老 schema）时返回 None；
        已经在队尾只把时间推到此刻并返回原序号（重复调用不白涨序号）。"""
        with self._w(c) as cx:
            if "session_seq" not in _table_columns(cx, "messages"):
                return None
            row = cx.execute("SELECT session_id, session_seq, rowid, created_at FROM messages WHERE message_id=?", (mid,)).fetchone()
            if row is None:
                return None
            sid, current, own_row = row[0], int(row[1] or 0), row[2]
            old_t = float(row[3] or 0)
            # 时间只往前推：离线合并的消息 created_at 已经排在会话尾部（可能比此刻大一个缓冲量），
            # 挪到队尾时不能把它改回此刻而插到前面那段离线消息之前。
            t = max(now(), old_t)
            tail = cx.execute("SELECT session_seq, rowid FROM messages WHERE session_id=? ORDER BY session_seq DESC, rowid DESC LIMIT 1",
                              (sid,)).fetchone()
            if tail is not None and int(tail[0] or 0) == current and tail[1] == own_row:
                if t > old_t:
                    cx.execute("UPDATE messages SET created_at=? WHERE message_id=?", (t, mid))
                return current
            ses_cols = _table_columns(cx, "sessions")
            seq = self._allocate_seq(cx, sid, have_sessions="next_message_seq" in ses_cols)
            cx.execute("UPDATE messages SET session_seq=?, created_at=? WHERE message_id=?", (seq, t, mid))
            return seq

    def deliver_steered(self, sid: str, mids: list[str], steer: dict, note: str, *, c=None) -> list[str]:
        """排着的用户消息并进了正在跑的这一轮（M39）：时间改成此刻（排在上一步的工具结果之后），meta.steer 记下并进哪一轮的哪一步；
        随后补一条隐藏的运行时说明。给了 c 就和调用方（队列认领）在同一笔写事务里提交，任一步失败整批回滚；
        只按 message_id 改行，不按正文匹配。返回按顺序写入的消息 id（并入的几条 + 说明）。"""
        done = []
        with self._w(c) as cx:
            has_seq = "session_seq" in _table_columns(cx, "messages")
            have_ses = "next_message_seq" in _table_columns(cx, "sessions")
            for mid in mids:
                row = cx.execute("SELECT meta FROM messages WHERE message_id=?", (mid,)).fetchone()
                if not row:
                    continue
                if has_seq:
                    seq = self._allocate_seq(cx, sid, have_sessions=have_ses)
                    cx.execute("UPDATE messages SET created_at=?, meta=?, session_seq=? WHERE message_id=?",
                               (now(), dumps({**jsonx.loads_obj(row["meta"], {}), "steer": steer}), seq, mid))
                else:
                    cx.execute("UPDATE messages SET created_at=?, meta=? WHERE message_id=?",
                               (now(), dumps({**jsonx.loads_obj(row["meta"], {}), "steer": steer}), mid))
                done.append(mid)
            note_id = self.add_message(sid, "user", note, reply_to=done[-1] if done else None,
                                       meta={"hidden": True, "runtime": "steer"}, c=cx)
        return done + [note_id]

    def mark_stopped(self, mids: list[str]) -> None:
        """这些用户消息记 meta.stopped（用户停止的那一轮里并进来的消息跟着这一轮一起算被停）。"""
        with self.db.write() as c:
            for mid in mids:
                row = c.execute("SELECT meta FROM messages WHERE message_id=?", (mid,)).fetchone()
                if row:
                    c.execute("UPDATE messages SET meta=? WHERE message_id=?", (dumps({**jsonx.loads_obj(row[0], {}), "stopped": True}), mid))

    def message_patch(self, mid: str, *, c=None, db=None, **cols) -> int:
        """改一条消息的列（白名单 MESSAGE_COLS，白名单外直接抛错）；全文索引由触发器跟着变。"""
        sets, args = self._sets(cols, MESSAGE_COLS, "messages")
        with self._w(c, db) as cx:
            return cx.execute(f"UPDATE messages SET {sets} WHERE message_id=?", (*args, mid)).rowcount

    def compaction_add(self, row: dict, *, c=None) -> None:
        """记一次压缩（早前对话换成摘要）：compaction_id / session_id / first_message_id / last_message_id / replaced / summary_message_id / summary_text / flushed / model / created_at。"""
        with self._w(c) as cx:
            have = _table_columns(cx, "compactions")
            allowed = set(tables.TABLES["compactions"].mirror_cols) | {"first_seq", "last_seq"}
            bad = set(row) - allowed
            if bad:
                raise ValueError(f"compactions 没有这些列：{sorted(bad)}")
            ks = [k for k in row if k in have]  # 老 schema（T1 未落地）没有 first_seq/last_seq 时跳过这两列
            cx.execute(f"INSERT INTO compactions({','.join(ks)}) VALUES({','.join('?' * len(ks))})", tuple(row[k] for k in ks))

    def message_patch_many(self, mids: list[str], *, c=None, db=None, **cols) -> int:
        """同一组列值写给多条消息（compacted=1、content='' 这类）。"""
        mids = [m for m in mids if m]
        if not mids:
            return 0
        sets, args = self._sets(cols, MESSAGE_COLS, "messages")
        with self._w(c, db) as cx:
            return sum(cx.execute(f"UPDATE messages SET {sets} WHERE message_id=?", (*args, m)).rowcount for m in mids)

    def message_meta_merge(self, mid: str, patch: dict, *, role: str | None = None, c=None) -> bool:
        """meta 里加 / 改几个键，其余原样；消息不在（或不是这个 role）返回 False。"""
        with self._w(c) as cx:
            row = cx.execute("SELECT meta FROM messages WHERE message_id=?" + (" AND role=?" if role else ""), (mid, role) if role else (mid,)).fetchone()
            if not row:
                return False
            meta = {**jsonx.loads_obj(row[0], {}), **patch}
            cx.execute("UPDATE messages SET meta=? WHERE message_id=?", (json.dumps(meta, ensure_ascii=False), mid))
        return True

    def message_meta_set(self, mids: list[str], values: dict, *, role: str | None = None, c=None) -> int:
        """meta 里设几个顶层键（SQL json_set，单条 UPDATE 读改写原子，meta 为空按 {} 算）；role 给了只改这个角色的消息。
        值是 dict / list 的按 JSON 结构写入（不是字符串）；其余标量原样绑定。"""
        mids = [m for m in mids if m]
        if not mids or not values:
            return 0
        if not all(_META_KEY.match(k) for k in values):
            raise ValueError(f"meta 键名不合法：{sorted(values)}")
        sets = ",".join(f"'$.{k}',json(?)" if isinstance(v, (dict, list)) else f"'$.{k}',?" for k, v in values.items())
        values = {k: json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v for k, v in values.items()}
        n = 0
        with self._w(c) as cx:
            for m in mids:
                n += cx.execute(f"UPDATE messages SET meta=json_set(CASE WHEN json_valid(meta) THEN meta ELSE '{{}}' END,{sets}) WHERE message_id=?" + (" AND role=?" if role else ""),
                                (*values.values(), m, *([role] if role else []))).rowcount
        return n

    def message_delete(self, mids: list[str], *, no_tool_calls: bool = False, c=None, db=None) -> int:
        """删消息行（全文索引由触发器跟着删）；no_tool_calls：带工具调用的不删。"""
        mids = [m for m in mids if m]
        n = 0
        with self._w(c, db) as cx:
            for m in mids:
                n += cx.execute("DELETE FROM messages WHERE message_id=?" + (" AND tool_calls IS NULL" if no_tool_calls else ""), (m,)).rowcount or 0
        return n

    def message_redact(self, mids: list[str], fn: Callable[[dict], dict | None], *, c=None, db=None) -> int:
        """遗忘改 content / tool_calls：fn(行) 返回要改的列值（没变化返回 None / 空），返回改了几条。"""
        n = 0
        with self._w(c, db) as cx:
            for m in mids:
                r = cx.execute("SELECT message_id, content, tool_calls FROM messages WHERE message_id=?", (m,)).fetchone()
                if not r:
                    continue
                new = fn({"message_id": r[0], "content": r[1], "tool_calls": r[2]})
                if new:
                    sets, args = self._sets(new, MESSAGE_COLS, "messages")
                    cx.execute(f"UPDATE messages SET {sets} WHERE message_id=?", (*args, m))
                    n += 1
        return n

    def messages_compact_since(self, sid: str, since: float, *, c=None) -> int:
        """这个时间点之后的非用户消息和隐藏输入移出模型上下文（重启后重做这一轮前清掉上一轮的残留）。"""
        with self._w(c) as cx:
            return cx.execute(f"UPDATE messages SET compacted=1 WHERE session_id=? AND created_at>=? AND (role!='user' OR {jsonx.sql_meta('meta', '$.hidden')})",
                              (sid, since)).rowcount

    def session_clear_context(self, sid: str, *, c=None) -> None:
        """/clear 的轻量版：全部消息移出上下文、会话摘要清空。"""
        with self._w(c) as cx:
            cx.execute("UPDATE messages SET compacted=1 WHERE session_id=?", (sid,))
            cx.execute("UPDATE sessions SET summary='' WHERE session_id=?", (sid,))

    def todos_replace(self, sid: str, items: list, *, c=None, db=None) -> None:
        """待办清单整个换成 items（清单行的属主是 chat_clear；这里只是给别的单元一个不用 import 它的入口）。"""
        from .chat_clear import todos_replace

        todos_replace(self.app, sid, items, c=c, db=db)

    def todos_upsert_row(self, row: dict, *, c=None) -> None:
        """桌面混合执行的镜像行（待办）：交给 chat_clear 写。"""
        from .chat_clear import todos_upsert_row

        todos_upsert_row(self.app, row, c=c)

    def message_upsert_row(self, row: dict, *, c=None) -> None:
        """桌面混合执行的镜像行：只收白名单里的列，未知列丢弃。"""
        self._upsert("messages", MESSAGE_COLS | {"message_id"}, row, c)

    def post_agent_message(self, sid: str, text: str, meta: dict | None = None) -> str:
        """非对话触发（定时任务等）的 agent 消息：写入会话并按 delta 事件推送，客户端无需区分来源。
        主动投递回合正在缓冲输出时也照常推（只缓冲投递回合自己的输出）。"""
        muted = self.bus.is_muted(sid)
        if muted:
            self.bus.unmute(sid)
        try:
            return self._post_agent_message(sid, text, meta)
        finally:
            if muted:
                self.bus.mute(sid)

    def _post_agent_message(self, sid: str, text: str, meta: dict | None = None) -> str:
        """一条文字按 <message_break/> 拆成几段（B:reply-style，docs/design/reply.md），每段一条消息；返回第一段的 message_id（文件卡改挂到它后面）。
        meta 里的 notify_title / notify_text / notify_kind / push_cls / push_key 只给系统通知用（emit_bot_message），不进消息 meta。"""
        meta = dict(meta or {})
        notify = {k: meta.pop(k) for k in ("notify_title", "notify_text", "notify_kind", "push_cls", "push_key") if meta.get(k)}
        split = reply.policy_enabled() and self.session(sid)["kind"] in VISIBLE_KINDS
        segs = reply.split_breaks(text) if split else [reply.strip_breaks(text).strip()]
        mids = [new_id("msg") for _ in segs]
        for i, mid in enumerate(mids):
            seg = segs[i] = self.enforce(sid, segs[i])  # 和对话回合同一套兜底：签名 emoji 冷却；逐段入库，后一段的冷却看得到前一段
            m = {**(meta or {}), **({"segment": i} if len(segs) > 1 else {})}
            if i:  # 定时任务结果的小标签与「查看运行记录」只跟第一段
                m.pop("job_id", None), m.pop("run_id", None)
            self.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": mid, "role": "assistant", "meta": m, **({"segment": i} if i else {})})
            self.add_message(sid, "assistant", seg, meta=m, message_id=mid)
            self.app.presentations.bind(sid, mid, seg)  # 只挂正文里写了 token 的卡；没有 since，不兜底挂 option
            self.bus.emit(DELTA_MESSAGE_DONE, {"session_id": sid, "message_id": mid, "status": "complete", "summary": seg[:120], "text": seg})
        text = "\n\n".join(segs)
        mid = mids[0]
        if not self.is_busy(sid):  # 会话正在回复（例如定时任务结果插进主聊天）：不发 turn_done，否则端上提前结束“回复中”，真正那轮的 turn_done 会收尾
            self.bus.emit(DELTA_TURN_DONE, {"session_id": sid, "status": "done", "source": (meta or {}).get("source", "system")})
        self.bus.emit(SESSIONS_UPDATED, {"session_id": sid, "change": "message"})
        m = meta or {}
        from . import msg_label

        lab = msg_label.for_meta(self.app, m, mid)  # Familiar 自己发起的那几类带上标签：通知标题用它的 text（哪一类 · 哪一件 · 状态）
        # title 一律是助理名字；任务名只在标签里（系统内置任务的名字不进标签，F02）
        self.emit_bot_message(sid, mid, self.app.persona.identity()["name"], text, job_id=m.get("job_id"), run_id=m.get("run_id"), source=m.get("source"),
                              **({"label": lab} if lab else {}), **notify, **{k: m[k] for k in ("route", "category", "priority") if m.get(k)})  # route=in_app：端上不弹系统通知
        return mid

    def emit_bot_message(self, sid: str, mid: str, title: str, text: str, *, job_id: str | None = None, run_id: str | None = None,
                         source: str | None = None, notify_title: str | None = None, notify_text: str | None = None, **extra) -> None:
        """后台（定时任务 / 主动推送）发进会话的消息：给端上弹通知用；job_id/run_id 用于“查看运行记录”。主动推送另带 category、priority。
        notify_title / notify_text：系统通知里给用户看的标题（这件事 / 产物名，没有就不带）和一句摘要（不给就从正文取第一句）。"""
        from .presentations import notify_body, notify_kind, notify_line, plain_preview

        nt = notify_line(notify_title, 40) if notify_title else ""
        # 聊天回复（source=reply）的通知就是回复本身、到点提醒就是提醒的事：都不只取第一句（关键内容不被截掉）
        if extra.get("notify_kind") == "reminder":
            body = notify_line(notify_text or text, 100, first_sentence=False)
        elif source == "reply" and not notify_text:
            body = notify_line(text, 300, first_sentence=False)
        else:
            body = notify_line(notify_text or text)
        src = source or ("task" if job_id else "proactive")
        self.bus.emit(BOT_MESSAGE, {"session_id": sid, "message_id": mid, "title": title, "preview": plain_preview(text),
                                    "notify_body": notify_body(notify_kind(src, extra.get("notify_kind")), body, text), **({"notify_title": nt} if nt else {}),
                                    "job_id": job_id, "run_id": run_id, "source": src, **extra})

    def recent_transcript(self, hours: float = 24, limit: int = 40, kinds: tuple = VISIBLE_KINDS, roles: tuple = ("user", "assistant"),
                          skip_stopped: bool = False) -> str:
        """skip_stopped：用户按停止的那几轮整轮不要（那条输入、回它的助手消息、被打断的半截、停止汇报），承诺扫描用（bugs-0.3.8 A2）。"""
        q, rq = ",".join("?" * len(kinds)), ",".join("?" * len(roles))
        stopped = (f" AND {STOPPED_SQL} AND COALESCE({jsonx.sql_meta('m.meta', '$.status')},'')!='cancelled'"
                   f" AND COALESCE({jsonx.sql_meta('m.meta', '$.stop_report')},0)=0"
                   f" AND (m.reply_to IS NULL OR m.reply_to NOT IN (SELECT message_id FROM messages m WHERE NOT {STOPPED_SQL}))") if skip_stopped else ""
        rows = self.db.all(
            f"SELECT m.role, m.content, m.created_at FROM messages m JOIN sessions s ON s.session_id=m.session_id"
            f" WHERE m.role IN ({rq}) AND m.content!='' AND m.created_at>=? AND s.kind IN ({q}) AND (m.meta NOT LIKE '%\"hidden\": true%' AND m.meta NOT LIKE '%\"hidden\":true%')"
            f"{stopped}"
            f" ORDER BY m.created_at DESC LIMIT ?", (*roles, now() - hours * 3600, *kinds, limit))
        return "\n".join(f"{r['role']}: {r['content'][:300]}" for r in reversed(rows))

    def archived(self, sid: str) -> bool:
        """已归档（或已删）的会话：完成通知、交回、清单续跑、排着的话都不再往里起回合（T-154），恢复后下一轮照常读到没交回的结果。"""
        r = self.db.one("SELECT archived FROM sessions WHERE session_id=?", (sid,))
        return not r or bool(r["archived"])

    def visible_session(self, sid: str) -> str:
        """用户看得到的会话：卡、通知、回答都挂在这里。子 agent 会话往上找父会话；task 会话（主动核实 / 主动产出 / 定时任务：它的 parent_id 是任务 id 不是会话）
        落到主聊天。以前只认 subagent，task 会话的卡建在用户看不到的会话里，点通知报「消息不存在」（11-19 prun_526b0）。其余种类（可见的、群会话）原样返回。"""
        for _ in range(8):
            s = self.session(sid)
            if s["kind"] == "subagent" and s.get("parent_id"):
                sid = s["parent_id"]
                continue
            return self.main_session_id() if s["kind"] == "task" else sid
        return sid


HIDDEN_KINDS = ("task", "subagent")  # 用户看不到聊天的会话种类：卡 / 通知不该以它们为宿主（Presentations.put 检查），要用 visible_session


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("core.epoch", "U14-session-persona", "recover", "db.ensure_epoch"),
            Service("session_store.main_session", "U14-session-persona", "recover", "session_store.main_session_id")]


def last_user_text(db, sid: str) -> str:
    """这个对话里用户最近一条可见的话（隐藏的运行时说明不算）；没有返回 ""。手机任务选 App 时当作他说的话。"""
    for m in db.all("SELECT content, meta FROM messages WHERE session_id=? AND role='user' ORDER BY created_at DESC LIMIT 6", (sid,)):
        if not jsonx.loads_obj(m["meta"], {}).get("hidden"):  # meta 读坏的行按「没写 hidden」算（别的写法在这里抛 JSONDecodeError）
            return str(m["content"] or "")
    return ""

# ---------------------------------------------------------------- 会话 context（属主写入口）
# context 是「会话的可见性 / 项目 / 成员 / 迭代归属」这类键值袋，多个域（iteration 的降级与 RPC、share_sync 的闸）都会写。
# 唯一写入口只有下面两个：读-改-写一律在同一个写事务里（DB.write 就是 BEGIN IMMEDIATE），否则两路并发各自
# 「先读整份、改一个键、再整份写回」必丢对方的键（Lost Update，FIX-02 §2.2 反例）。


def _context_of(raw) -> dict:
    """读回来的 context：空值 / 坏 JSON / 不是对象一律按空字典算（一行脏数据不该让整条写路径抛）。"""
    return jsonx.loads_obj(raw, {})


def _merge_context(old: dict, patch: dict) -> dict:
    """浅合并 `{**old, **patch}`。

    语义（FIX-02 明确写下来的两条）：
    1. **嵌套 dict 整体替换，不深合并**：context 的每个键在语义上是一个值（visibility / project_id / member_id /
       iteration / origin_kind），不是「可以分片更新的子文档」；深合并会让「换掉整份 project_meta」变成不可表达，
       也会让并发两路各写同一子键的不同孙键时互相复活对方的旧值（真丢数据的情形从一层变成两层）。浅合并的
       行为可预测：谁写这个键谁负责给全值。要改子键就显式把整个子 dict 读出来改好再写回。
    2. **`None` 写成 JSON null，不删键**：调用方用 None 表达「这一路没有这个值」很常见（例如可选 project_id），
       把 None 当删除会让另一次并发里刚写进去的字段静默消失——正是本次要消灭的那类丢失。要清空就把值写成
       None / "" 让读取方按缺省兜底（现有读取方都是 `ctx.get("visibility") or "team"` 这种写法）。
    """
    return {**dict(old), **dict(patch)}


def _write_context(cx, sid: str, value: dict) -> int:
    """把 value 整份写进 sessions.context（调用方负责开事务）；返回改到的行数。"""
    cur = cx.execute("UPDATE sessions SET context=? WHERE session_id=?",
                     (json.dumps(value, ensure_ascii=False), sid))
    return int(cur.rowcount or 0)


def update_session_context(db, sid: str, patch: dict) -> dict:
    """在 SQLite BEGIN IMMEDIATE 事务里 SELECT context → merge → UPDATE，返回合并后的完整字典。

    「改一个字段」的唯一正确入口：读旧值和写新值在同一个写事务里，别的写者在中间插不进来，
    所以两路并发各改各的键时谁的键都不会丢。会话不在 → KeyError（网关映射 not_found）。
    合并语义见 `_merge_context`（浅合并；嵌套 dict 整体替换；None 写成 null）。
    """
    if not isinstance(patch, dict):
        raise TypeError(f"patch 必须是 dict，收到 {type(patch).__name__}")
    with db.write() as cx:  # BEGIN IMMEDIATE：下面这三步是一个原子单元
        row = cx.execute("SELECT context FROM sessions WHERE session_id=?", (sid,)).fetchone()
        if row is None:
            raise KeyError(f"没有会话 {sid}")
        merged = _merge_context(_context_of(row[0]), patch)
        _write_context(cx, sid, merged)
    return merged


def resolve_session_visibility(context: dict | None, *, sid: str) -> str:
    """会话可见性的**唯一读取口径**（WP-02 迁移读取）。

    共享项目内 100% 全共享，单会话 Private 已下线：所以这里只回答 `team`（全共享）或 `redacted`（正文已脱敏）。
    老库里 `context.visibility == "private"` 的记录按 `team` 处理，并记一次迁移日志（同一来源只记一次，永不抛）。

    `sid` 是必填的：迁移日志要靠它标明「哪一份 context 读到旧值」，缺省成空串就等于
    让所有来源挤在同一个 `session.context` 标签下、只记第一条（其余静默）。

    调用方（iteration/rpc.py 的 sessions.read、iteration/pipeline、archiver）都从这里取，不自己写
    `ctx.get("visibility")`：一处写错就是「升级后旧项目读不了」或「已下线语义偷偷复活」。
    """
    from ..group_core.visibility import VisibilityResolver

    ctx = context if isinstance(context, dict) else {}
    return VisibilityResolver.effective(ctx, None, where=f"session.context:{sid}")


def set_session_context(db, sid: str, context: dict) -> int:
    """把某个会话的 context 整体替换。**整体替换，慎用；要改单个字段用 `update_session_context`。**

    整体替换意味着调用方拿的那份 ctx 里没有的键会被抹掉：并发下两路各持一份旧快照就会互相覆盖（Lost Update）。
    留在这里是为了老的调用方（持有完整快照、确实想整份换掉）行为不变；写仍然走同一个写事务封装
    （`_write_context`），与 `update_session_context` 共享事务语义，只是不做合并。返回改到的行数（会话不在为 0）。
    """
    with db.write() as cx:
        return _write_context(cx, sid, context)
