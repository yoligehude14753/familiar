# 遗忘 / 级联删除的唯一编排入口（U10）：「忘掉 X」、删会话、删消息、删设备数据、清备份包都走 run(app, scope, cx)。
# 它只编排，不直接写别的单元的表：
#   1. 登记表（pam.tables）里 on_hit / on_session / on_message / on_device 写 delete / blank / null 的表，由这里的通用执行器按规则清；
#   2. 写 hook 的表，调属主模块里的 forget(app, scope, cx)（同一个钩子只调一次），属主自己知道怎么清自己的表；
#   3. 键值里按会话的前缀（KvPrefix.per_session）删会话时按前缀清。
# 事务：分批短事务，不是一个大事务。每个钩子（或通用执行器的每一批）自己开 db.write()；某个钩子抛异常：已提交的不回滚，
#   失败的记进 ForgetReport（表名 + 异常类型），run 继续跑后面的，整次遗忘可以重跑（钩子必须幂等）。
#   cx 不为 None 是备份包的副本连接（archive=True）：只许动这条连接、不碰文件，由调用方在外层提交一次；副本里没有的表 / 列跳过并记进报告。
# 钩子签名：forget(app, scope, cx) -> dict[str, int]（层 → 条数；层名同 forget.SWEEP_LABEL 那一套）。钩子拿到的 scope 带命中判断
#   （scope.hit）、连接（scope.conn(app, cx)）、收尾回调（scope.after）这些工具，所以低层模块不用 import 这个文件。
# 命中判断和按 rowid 分批扫描从原来的 forget_sweep 原样搬来。
from __future__ import annotations

import functools
import hashlib
import itertools
import json
import logging
import math
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator

from ..store import tables as tb
from ..store.db import dumps, new_id, now
from ..base import oscompat

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.forget_run")
# W3-T1 把 agent.* 观察/登记拆进 agent_sessions.db：这些表名在活库上路由到 app.agent_db。
# T1 还没合入时用同一组名字兜底，保证策略一致；T1 合入后以 store.agent_sessions.AGENT_TABLE_NAMES 为准（取并集）。
_AGENT_TABLE_FALLBACK = frozenset(("agent_observations", "agent_observation_bodies", "agent_ingest_files", "agent_ingest_sources"))
AGENT_TABLE_NAMES: frozenset[str] = _AGENT_TABLE_FALLBACK


def _agent_table_names() -> frozenset[str]:
    """当前认作 agent_sessions.db 的表名：兜底集合 + T1 声明的 AGENT_TABLE_NAMES（有则并进来）。"""
    names = set(_AGENT_TABLE_FALLBACK) | set(AGENT_TABLE_NAMES)
    try:
        from ..store import agent_sessions
    except (ImportError, AttributeError):
        return frozenset(names)
    declared = getattr(agent_sessions, "AGENT_TABLE_NAMES", None)
    if declared:
        try:
            names |= {str(x) for x in declared}
        except TypeError:
            pass
    return frozenset(names)


def agent_db_of(app: Any):
    """活库的 agent_sessions.db 包装（T1 提供 app.agent_db）；没有 / 测试未接时返回 None。"""
    if app is None:
        return None
    db = getattr(app, "agent_db", None)
    return db if db is not None else None


def _agent_fallback_tables() -> dict[str, tb.Table]:
    """T1 还没合入（tables.py 还没登记 agent_* 表）时的兜底登记：名字 / 原文字段与 T1 的登记保持一致。"""
    return {
        "agent_observations": tb.Table("U11", "ingest", "user", text_cols=("entities", "event", "raw_ref"),
                                       on_hit="delete", on_device="delete", device_col="device_id",
                                       user_visible=True, user_category="background", forget_mode="delete"),
        "agent_observation_bodies": tb.Table("U11", "ingest", "user", text_cols=("text",), on_hit="delete",
                                              user_visible=True, user_category="background", forget_mode="delete"),
        "agent_ingest_files": tb.Table("U11", "agent_ingest.scanner", "source", text_cols=("state",), on_hit="blank",
                                       blank_vals=(("state", "{}"),), on_device="delete",
                                       user_visible=True, user_category="background", forget_mode="blank"),
        "agent_ingest_sources": tb.Table("U11", "ingest", "source", text_cols=(), on_hit="none",
                                         user_visible=True, user_category="background", forget_mode="none"),
    }


def _main_has_agent_tables(app: Any) -> bool:
    db = getattr(app, "db", None) if app is not None else None
    if db is None:
        return False
    try:
        rows = db.all("SELECT name FROM sqlite_master WHERE type='table' AND name IN ('agent_observations','agent_observation_bodies','agent_ingest_files','agent_ingest_sources')")
    except (sqlite3.DatabaseError, AttributeError, TypeError):
        return False
    return bool(rows)


def _table_registry(app: Any = None) -> dict[str, tb.Table]:
    out = dict(tb.all_tables())
    if agent_db_of(app) is not None or _main_has_agent_tables(app):
        for name, t in _agent_fallback_tables().items():
            out.setdefault(name, t)
    return out


def _category(name: str) -> str:
    try:
        return tb.category(name)
    except KeyError:
        return "background"


REMOVED_ZH, REMOVED_EN = "（已按你的要求删去）", "(Removed at your request)"
REDACTED_QUERY = "（已删去）"  # 「忘掉」计划那次工具调用里的说法换成它
SCAN_BATCH = 5000
BATCH = 500

# 清掉的行算用户看到的哪一类：清册（store/tables.py 的 FACE）写的那个词（tb.category），没写的算后台记录。
# 原来这里有一张 LAYER + forget.SWEEP_LABEL 的第二份口径，块4 起一律问清册。


# ======================================================================== 数据面生命周期锁（遗忘 ↔ 数据操作共用）
_OWNER: ContextVar[str | None] = ContextVar("pam_data_lifecycle_owner", default=None)


class DataLifecycleLock:
    """遗忘与 data_operations（备份 / 恢复 / 换库 / 换库后的回放）共用的同一把数据面生命周期锁：同一时间只有一方在改数据面。

    * 同步侧（遗忘在记忆操作线程里同步跑完）：`with DATA_LIFECYCLE.hold("forget"):`；
    * 异步侧（数据操作在事件循环里）：`async with DATA_LIFECYCLE:`（内部把阻塞等待放到线程池，事件循环不被按住）；
    * 同一逻辑持有者的嵌套（topic → execute、数据操作里调 forget）：认出自己，只加一层计数，不会自己锁死自己。
      认人的口径：异步侧用 contextvar（跟着这次调用走），同步侧用线程本地（跟着这个线程走）。
    """

    def __init__(self, name: str = "data-lifecycle"):
        self.name = name
        self._cond = threading.Condition()
        self._seq = itertools.count(1)
        self._local = threading.local()
        self.owner: str | None = None
        self.depth = 0
        self.waits = 0  # 真等过几次（诊断 / 测试看串行）：等过一次就说明另一方在持有

    # ---- 认人 ----
    def token(self) -> str | None:
        tok = _OWNER.get()
        return tok if tok is not None else getattr(self._local, "token", None)

    # ---- 同步侧 ----
    def _enter(self, who: str) -> str:
        tok = self.token()
        with self._cond:
            if self.owner is not None and tok is not None and self.owner == tok:
                self.depth += 1
                return tok
            while self.owner is not None:
                self.waits += 1
                self._cond.wait()
            tok = tok or f"{who}#{next(self._seq)}"
            self.owner, self.depth = tok, 1
            return tok

    def _exit(self) -> None:
        with self._cond:
            self.depth -= 1
            if self.depth <= 0:
                self.owner, self.depth = None, 0
                self._cond.notify_all()

    def hold(self, who: str = "data-lifecycle") -> "_Hold":
        """`with DATA_LIFECYCLE.hold("forget"):` / `async with DATA_LIFECYCLE:` 都是它：每次给一个新的持有对象，
        嵌套时各自记账（同一个锁对象上不共享状态）。"""
        return _Hold(self, who)

    def __enter__(self) -> str:
        return _Push(self, "data-lifecycle").__enter__()

    def __exit__(self, *exc) -> None:
        _pop_sync()

    async def __aenter__(self) -> str:
        return await _Push(self, "data-lifecycle").__aenter__()

    async def __aexit__(self, *exc) -> None:
        await _pop_async()

    def locked(self) -> bool:
        return self.owner is not None

    def __repr__(self) -> str:  # pragma: no cover - 诊断
        return f"<DataLifecycleLock {self.name} owner={self.owner} depth={self.depth} waits={self.waits}>"


class _Hold:
    """一次持有：同步用 __enter__ / __exit__，异步用 __aenter__ / __aexit__（阻塞等待放线程池，事件循环不被按住）。"""

    def __init__(self, lock: DataLifecycleLock, who: str):
        self.lock = lock
        self.who = who
        self.tok = ""
        self._reset = None
        self._local_prev: str | None = None

    # ---- 同步 ----
    def __enter__(self) -> str:
        self._local_prev = getattr(self.lock._local, "token", None)
        self.tok = self.lock._enter(self.who)
        if self._local_prev is None:
            self.lock._local.token = self.tok
        return self.tok

    def __exit__(self, *exc) -> None:
        self.lock._exit()
        if self._local_prev is None:
            self.lock._local.token = None

    # ---- 异步 ----
    async def __aenter__(self) -> str:
        import asyncio

        prev = _OWNER.get()
        self.tok = await asyncio.get_running_loop().run_in_executor(None, self.lock._enter, self.who)
        if prev is None:  # 最外层在这里落名字：嵌套的那几层沿用它
            self._reset = _OWNER.set(self.tok)
        return self.tok

    async def __aexit__(self, *exc) -> None:
        if self._reset is not None:
            _OWNER.reset(self._reset)
            self._reset = None
        self.lock._exit()


_PUSHED: ContextVar[tuple] = ContextVar("pam_data_lifecycle_pushed", default=())


class _Push:
    """`with lock:` / `async with lock:` 用：持有对象按任务 / 线程压栈，退出时弹自己那一个（嵌套不乱）。"""

    def __init__(self, lock: DataLifecycleLock, who: str):
        self.hold = _Hold(lock, who)

    def __enter__(self) -> str:
        tok = self.hold.__enter__()
        _PUSHED.set(_PUSHED.get() + (self.hold,))
        return tok

    async def __aenter__(self) -> str:
        tok = await self.hold.__aenter__()
        _PUSHED.set(_PUSHED.get() + (self.hold,))
        return tok


def _pop_sync() -> None:
    stack = _PUSHED.get()
    if not stack:
        return
    _PUSHED.set(stack[:-1])
    stack[-1].__exit__(None, None, None)


async def _pop_async() -> None:
    stack = _PUSHED.get()
    if not stack:
        return
    _PUSHED.set(stack[:-1])
    await stack[-1].__aexit__(None, None, None)


DATA_LIFECYCLE = DataLifecycleLock()  # 全进程一把：遗忘与数据操作互斥的唯一锁


# ======================================================================== 不可逆墓碑 / 补偿队列 / 只追加审计
# 三张表一起建（db.ensure 是属主建表的唯一入口）：
#   forget_tombstones：删过一次的东西的墓碑。说法（≥2 字，term 列）和结论编号两类；reindex 之后、恢复旧备份之后都按它回放，
#                      删掉的内容不会从索引或旧备份里回来。隐私表：换库时和包里的取并集，重置不删。
#   forget_compensation：文件清理失败的持久补偿队列（重试到成功为止；墓碑还在，所以没跑完之前也不会漏出来）。
#   data_audit_log：只追加的删除审计（时间 / 类别 / 条数 / 摘要哈希，不含原文）。两个触发器禁止 UPDATE 和 DELETE。
# 只追加：改由触发器挡住；删由「一行的摘要里带着上一行的摘要」这条链发现（verify_audit）。
# 一条 DELETE 触发器在这里拦不住：备份快照（data_controls._snapshot_db）会在副本里整片删掉 KEEP_TABLES 的行，
# 触发器跟着复制进副本，备份就做不成了；所以「删过」改成留痕——链断了就是被动过，谁也别想悄悄删一条。
MAX_ATTEMPTS = 5  # 补偿队列一条最多试几次：还是失败就留在 failed 里（verified_clean 照样是 False，不假装成功）
AUDIT_HEAD_KV = "forget.audit_head"  # 审计链头（只追加的那条链的当前末端摘要）
_READY: set[str] = set()
RECOVERABLE = (sqlite3.DatabaseError, OSError, ValueError, KeyError, RuntimeError)
"""回放 / 清理里「这一次没跑成、下次还能再跑」的那一类错：库忙 / 磁盘满（sqlite3.DatabaseError、OSError）、
数据本身对不上（ValueError、KeyError）、运行时状态不对（RuntimeError）。
编程错误（AttributeError、TypeError、NameError、AssertionError…）**不在**这一类里：那是代码坏了，
得带 traceback 按 error 报出来、并让「没做成」成为可见状态，不能当成「可恢复」静默吞掉
（V7：DB 包装传进墓碑读取 → AttributeError 被吞 → 换库后墓碑根本没回放、已删内容复活）。"""


def ready(db) -> None:
    """建好三张表（每个库一次）：任何一条遗忘 / 恢复 / 删除路径先用它，别处不用关心建表。"""
    key = str(getattr(db, "path", "") or f"db@{id(db)}")
    if key in _READY:
        return
    # 建表在 store/db.py 的 SCHEMA 里（属主登记 created_in=store.db）：这里只做一次性就绪标记，
    # 避免同一张表在属主模块再建一遍（重复建表会被 table_owners 门禁判红）。
    _READY.add(key)


def _digest(*parts: str) -> str:
    """摘要哈希：只留 16 位十六进制，用来对「是不是同一批」和下审计，不含原文。"""
    h = hashlib.sha256()
    for p in parts:
        h.update(str(p).encode("utf-8"))
        h.update(b"\x1f")
    return h.hexdigest()[:16]


def _has(table: str, db, c=None) -> bool:
    sql = "SELECT 1 AS x FROM sqlite_master WHERE type='table' AND name=?"
    row = c.execute(sql, (table,)).fetchone() if c is not None else db.one(sql, (table,))
    return bool(row)


# ---- 审计 ----
def audit(db, op: str, category: str, items: int, *, digest: str = "", detail: dict | None = None, session_id: str | None = None) -> str:
    """写一条删除审计（不存原文：只有时间、类别、条数、摘要哈希和各项条数）。返回 audit_id。
    这张表有触发器挡着 UPDATE / DELETE，遗忘清单里它是 keep，所以自己也不清它、不改它。"""
    ready(db)
    aid = new_id("aud")
    detail_s = dumps(detail or {})
    at = now()
    with db.write() as c:
        prev = c.execute("SELECT chain FROM data_audit_log ORDER BY rowid DESC LIMIT 1").fetchone()
        prev = prev[0] if prev else ""
        chain = _digest(prev, aid, f"{at:.6f}", op, category, str(int(items)), digest, detail_s)[:32]
        c.execute("INSERT INTO data_audit_log(audit_id, at, op, category, items, digest, detail, session_id, prev, chain)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?)", (aid, at, op, category, int(items), digest, detail_s, session_id, prev, chain))
    db.kv_set(AUDIT_HEAD_KV, chain)  # 链头单独记一笔：最后一行被删也看得出来（只看行内 prev 发现不了）
    return aid


def verify_audit(db) -> tuple[bool, str]:
    """审计算一遍：每一行记着上一行的链值，链头另存一份。返回 (ok, 第一个对不上的 op)。
    删一行 / 改一行 / 删最后一行，链都对不上——「只追加」是看得见的，不是靠谁自觉。"""
    ready(db)
    prev, last = "", ""
    for row in db.all("SELECT audit_id, at, op, category, items, digest, detail, prev, chain FROM data_audit_log ORDER BY rowid"):
        want = _digest(prev, row["audit_id"], f"{row['at']:.6f}", row["op"], row["category"], str(int(row["items"])),
                       row["digest"] or "", row["detail"] or "")[:32]
        if (row["prev"] or "") != prev or (row["chain"] or "") != want:
            return False, str(row["op"] or "")
        prev = last = row["chain"] or ""
    head = db.kv_get(AUDIT_HEAD_KV)
    if head is not None and head != last:
        return False, "tail"
    return True, ""


def audit_scope(db, scope: "ForgetScope", reports: list["ForgetReport"], *, op: str | None = None, session_id: str | None = None) -> list[str]:
    """一次遗忘 / 一次会话删除的各层条数分别入账（类别 = 清册里的类别）。不给条数的操作也记一条 0。"""
    rows = [(rep.name, rep.layers) for rep in reports if rep.layers or rep.error]
    if not rows and op:
        rows = [("", {})]
    out = []
    for name, layers in rows:
        cat = _category(name)
        n = sum(layers.values())
        ids = sorted(k for k, v in layers.items() if v)
        out.append(audit(db, op or _op_of(scope), cat, n, digest=_digest(name, *ids), detail={"table": name, "layers": {k: v for k, v in layers.items() if v}}))
    return out


def _op_of(scope: "ForgetScope") -> str:
    if scope.sessions:
        return "session_delete"
    if scope.messages or scope.files:
        return "message_delete"
    if scope.device:
        return "device_delete"
    if scope.source:
        return "source_delete"
    return "forget"


# ---- 墓碑 ----
def tombstone(conn, terms=(), claims=(), *, category: str = "memory", label: str = "", session_id: str | None = None,
              audit_id: str | None = None) -> int:
    """写墓碑（同一事务里由调用方一起删索引）。说法只收 ≥2 字的：单字挡不住任何东西，还会把整句话都算命中。"""
    ts = [str(t).strip().lower() for t in terms if len(str(t or "").strip()) >= 2]
    cs = [str(x) for x in claims if x]
    rows = [(f"tomb:term:{_digest(t)}", "term", t, None) for t in dict.fromkeys(ts)] + \
           [(f"tomb:claim:{_digest(x)}", "claim", "", x) for x in dict.fromkeys(cs)]
    if not rows:
        return 0
    for (tid, kind, term, claim_id) in rows:  # 编号是内容哈希：同一件事记两次还是一条，换库取并集也不会重复
        conn.execute("INSERT INTO forget_tombstones(tombstone_id, kind, term, claim_id, category, label, session_id, created_at, audit_id)"
                     " VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(tombstone_id) DO UPDATE SET category=excluded.category,"
                     # 又忘一次 = 重新开始挡（A17-001）：解禁过的墓碑在这里回到「还在屏蔽」，不然第二次遗忘挡不住新内容
                     " label=excluded.label, session_id=excluded.session_id, released_at=NULL",
                     (tid, kind, term, claim_id, category, label, session_id, now(), audit_id))
    return len(rows)


def release(conn, terms, *, at: float | None = None) -> int:
    """解禁墓碑里这些说法（A17-001，Forget.unblock 调）：写上解禁时刻。返回改到的行数。
    解禁只代表「以后可以再记」：解禁之前记下的内容仍按墓碑挡（mem/forget_block.py 的 fence_hit 比 created_at 与解禁时刻），
    按编号点名的墓碑（kind='claim'）不受影响——删掉的那几条永远不回来。"""
    ts = [str(t).strip().lower() for t in terms if len(str(t or "").strip()) >= 2]
    if not ts:
        return 0
    t = now() if at is None else float(at)
    n = 0
    for k in range(0, len(ts), 500):  # 一条 SQL 的参数个数有上限：分批
        part = ts[k:k + 500]
        n += conn.execute(f"UPDATE forget_tombstones SET released_at=? WHERE kind='term' AND term IN ({','.join('?' * len(part))})",
                          (t, *part)).rowcount or 0
    return n


def unrelease(conn, terms) -> int:
    """撤销解禁（Forget.undo_unblock 调）：这些说法回到「还在屏蔽」，解禁之前／之后的内容都挡。返回改到的行数。"""
    ts = [str(t).strip().lower() for t in terms if len(str(t or "").strip()) >= 2]
    if not ts:
        return 0
    n = 0
    for k in range(0, len(ts), 500):
        part = ts[k:k + 500]
        n += conn.execute(f"UPDATE forget_tombstones SET released_at=NULL WHERE kind='term' AND term IN ({','.join('?' * len(part))})",
                          tuple(part)).rowcount or 0
    return n


def raw_conn(conn, where: str) -> sqlite3.Connection:
    """墓碑这几条读的是**原始 sqlite3 连接**（.execute/.fetchall），不是 DB 包装（只有 one/all）。
    口径写在这里：传错了当场说清楚——不传错则在 SELECT 那行炸成 AttributeError，跟「库忙」一起被当成可恢复吞掉
    （V7 换库后遗忘墓碑没回放、已删除内容复活的那条根因）。"""
    if isinstance(conn, sqlite3.Connection):
        return conn
    raise TypeError(f"{where} 要原始 sqlite3 连接（`with db.write() as c` 里的 c；db 包装只有 one/all），拿到的是 {type(conn).__name__}")


def tombstone_terms(conn: sqlite3.Connection) -> list[str]:
    """还在屏蔽的墓碑说法（解禁过的回去了：解禁之后记下的内容不该被这一条再删、再挡）。conn：原始 sqlite3 连接。"""
    rows = raw_conn(conn, "tombstone_terms").execute(
        "SELECT term FROM forget_tombstones WHERE kind='term' AND term<>'' AND released_at IS NULL"
        " ORDER BY created_at").fetchall()
    return [r[0] for r in rows if len(r[0] or "") >= 2]


def tombstone_claims(conn: sqlite3.Connection) -> list[str]:
    """墓碑点过名的结论编号。conn：原始 sqlite3 连接（同 tombstone_terms）。"""
    return [r[0] for r in raw_conn(conn, "tombstone_claims").execute(
        "SELECT claim_id FROM forget_tombstones WHERE kind='claim' AND claim_id IS NOT NULL").fetchall()]


def replay(app: "App") -> int:
    """按墓碑把索引再清一遍：reindex 从还活着的源重建时会重新写进来的那些行，这里是唯一的出口。
    （memory_fts 是 fts5 虚表，SQLite 不许在虚表上建触发器，所以回放只能落在写入之后的这一步。）"""
    ready(app.db)
    with app.db.write() as c:
        n = _replay_in(app.db, c)
    return n


def _replay_in(db, c) -> int:
    if not _has("memory_fts", db, c):
        return 0
    n = 0
    claims = [x for x in tombstone_claims(c) if x]
    for part in chunks(claims, 200):
        n += c.execute(f"DELETE FROM memory_fts WHERE ref IN ({','.join('?' * len(part))})", part).rowcount or 0
    fts_cols = {r[1] for r in c.execute("PRAGMA table_info(memory_fts)").fetchall()}
    search_cols = [col for col in ("text", "topic", "bigrams") if col in fts_cols]
    if not search_cols:
        return n
    for t in [x for x in tombstone_terms(c) if len(x) >= 2]:
        like = "%" + t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        cond = " OR ".join(f'"{col}" LIKE ? ESCAPE \'\\\'' for col in search_cols)
        n += c.execute(f"DELETE FROM memory_fts WHERE {cond}", (like,) * len(search_cols)).rowcount or 0
    return n


# ---- 补偿队列 ----
def compensate(db, kind: str, target: str, payload: dict | None = None, *, claim_id: str | None = None, error: str = "") -> str:
    """文件没清干净：入持久队列（同一目标只留一条，次数往上加）。只记路径、行号和摘要哈希，不存原文。"""
    ready(db)
    jid = f"cmp:{kind}:{_digest(target)}"
    with db.write() as c:
        c.execute("INSERT INTO forget_compensation(job_id, kind, target, payload, claim_id, attempt, state, last_error, created_at, updated_at)"
                  " VALUES(?,?,?,?,?,1,'pending',?,?,?) ON CONFLICT(job_id) DO UPDATE SET attempt=forget_compensation.attempt+1,"
                  " state='pending', last_error=excluded.last_error, payload=excluded.payload, updated_at=excluded.updated_at",
                  (jid, kind, target, dumps(payload or {}), claim_id, error[:200], now(), now()))
    return jid


def compensations(db, *, claim_id: str | None = None) -> list[dict]:
    ready(db)
    if claim_id:
        return db.all("SELECT * FROM forget_compensation WHERE claim_id=? ORDER BY created_at", (claim_id,))
    return db.all("SELECT * FROM forget_compensation WHERE state IN ('pending','failed') ORDER BY created_at")


def settled(db, job_id: str) -> None:
    with db.write() as c:
        c.execute("DELETE FROM forget_compensation WHERE job_id=?", (job_id,))


def failed_again(db, job_id: str, error: str) -> None:
    with db.write() as c:
        c.execute("UPDATE forget_compensation SET state='failed', attempt=attempt+1, last_error=?, updated_at=? WHERE job_id=?",
                  (error[:200], now(), job_id))


def drain(app: "App", *, forget=None) -> dict[str, Any]:
    """把队列里的文件清理重试一遍（下一次遗忘 / 恢复备份之后都会调它）。返回 {done, failed, jobs}。
    done 的从队列删掉，仍然失败的留着重试——verified_clean 由队列是否空着决定，所以不会「返回 0 假装成功」。"""
    ready(app.db)
    forget = forget if forget is not None else getattr(app, "forget", None)
    done, failed = 0, 0
    jobs = [j for j in compensations(app.db) if int(j["attempt"] or 0) < MAX_ATTEMPTS]  # 试够次数就留在 failed 里报出来，不无限重试
    for job in jobs:
        ok = False
        try:
            ok = bool(forget and forget.retry_compensation(job))
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, sqlite3.DatabaseError):  # 一条重试失败不挡别的，留着重试
            log.exception("补偿队列 %s 重试失败", job["job_id"])
        if ok:
            settled(app.db, job["job_id"])
            done += 1
        else:
            failed_again(app.db, job["job_id"], "still_failing")
            failed += 1
    return {"done": done, "failed": failed, "jobs": jobs}




# ---------- 范围与报告 ----------
@dataclass
class ForgetScope:
    """这一次要清什么。几个维度可以同时给（备份包的一条遗忘记录就同时带说法、会话、消息、附件）。"""
    terms: tuple[str, ...] = ()                    # 遗忘说法
    texts: tuple[str, ...] = ()                    # 没有说法时的整句文字（记忆页删行）：字面重合度 ≥ forget.sweep_overlap 算命中
    fps: tuple[tuple[str, ...], ...] = ()          # 文字指纹（备份包不存原话，靠「说法 + 指纹」匹配；archive=True 时命中判断走它）
    exclude: tuple[str, ...] = ()                  # archive 的指纹匹配用：含这些说法的地方不算命中
    chain: frozenset[str] = frozenset()            # 要忘掉的结论链（claim_id）
    fence: frozenset[str] = frozenset()            # 进了围栏的来源消息（动态提及、触发的 refs 也算命中）
    sessions: tuple[str, ...] = ()                 # 删会话
    messages: tuple[str, ...] = ()                 # 删消息（调用方已把连带的工具结果一起列进来）
    files: tuple[str, ...] = ()                    # 删消息 / 会话后可能没人用的附件
    device: str | None = None                      # 删一台设备的数据
    keys: dict[str, tuple] = field(default_factory=dict)  # 设备 / 主题删除：每张表只删 plan 里点名的主键（plan 之后才出现的行不动）
    fence_reason: str = "forget"                   # 围栏里的来源消息记什么原因（forget / memory_page）
    origin: str | None = None                      # 删整个来源：记忆条目、结论的 origin
    source: str | None = None                      # 删整个来源：数据源名
    people: tuple[str, ...] = ()                   # 忘掉的人物页 slug
    names: tuple[str, ...] = ()                    # 忘掉的人名
    request_session: str | None = None             # 发出这次遗忘请求的会话（plan 那次工具调用的参数要换成占位）
    archive: bool = False                          # True：在备份包副本连接上做
    pause: float = 0.0                             # 分批之间让一下（设备删除）
    lang: str = "zh"
    result: dict[str, Any] = field(default_factory=dict)  # 钩子留给调用方的话（删掉了哪些附件、手机任务 id……）
    hit: Callable[[str], bool] = field(default=lambda s: False, repr=False)
    spec_fn: Callable[[], tuple] | None = field(default=None, repr=False)  # 活库范围才有：给大表扫描（子进程）用的可序列化命中输入，要用时才取
    hit_cache: dict | None = field(default=None, repr=False)  # 备份包预查和重写共用：(表, 列, 条件) → 命中的行号，重写那一遍不再整表比一遍
    _after: list[Callable[[], None]] = field(default_factory=list, repr=False)

    @property
    def placeholder(self) -> str:
        return REMOVED_EN if self.lang == "en" else REMOVED_ZH

    @property
    def matching(self) -> bool:
        """有可以拿来比对文字的说法 / 句子 / 指纹（没有的话 hit 恒为假，不用扫表）。"""
        return bool(self.terms or self.texts or self.fps)

    @property
    def content(self) -> bool:
        return bool(self.matching or self.chain or self.fence or self.people or self.names or self.origin or self.source or (self.keys and not self.device))

    @staticmethod
    def sql_sets(sets: dict) -> tuple[str, list]:
        return sql_sets(sets)

    @staticmethod
    def row_text(r: dict, keys) -> str:
        return row_text(r, keys)

    @staticmethod
    def chunks(xs, n: int = BATCH) -> list[list]:
        return list(chunks(xs, n))

    def after(self, fn: Callable[[], None]) -> None:
        """钩子提交之后才做的事（发事件、删磁盘文件）：run 在这个钩子返回后执行。"""
        self._after.append(fn)

    def conn(self, app: "App", cx=None) -> "Conn":
        return Conn(app, cx)

    def hit_rows(self, d: "Conn", table: str, cols, extra=(), where: str = "") -> list[dict]:
        """table 里 cols 拼起来写到这件事的行（带 _rid 和 extra 列）；表或列不存在就跳过（备份包里可能没有）。"""
        have = d.cols(table)
        cs = [c for c in cols if c in have]
        if not cs:
            return []
        ex = [c for c in extra if c in have and c not in cs]
        sel = ", ".join([*cs, *ex])
        key = (table, tuple(cs), where)
        rids = big_hits(d, self, table, cs, where)  # 大表：先在子进程里扫出命中的行号，这里只按行号取回来
        if rids is None and self.hit_cache is not None:
            rids = self.hit_cache.get(key)
        if rids is not None:
            # 分段查到行号与回取之间也可能发生替换。只处理仍满足原条件、文字仍命中的行。
            extra_where = f" AND ({where})" if where else ""
            return [r for part in chunks(rids)
                    for r in d.all(f'SELECT rowid AS _rid, {sel} FROM "{table}" WHERE rowid IN ({",".join("?" * len(part))}){extra_where}', part)
                    if self.hit(row_text(r, cs))]
        # 大表和批量预扫都按原始条件建键，由同一个子进程判定。只有本地逐行读才用 SQL 缩小结果集。
        where = prefilter(self, cs, where)
        out = []
        for r in (d.scan_where(sel, f'"{table}"', where) if where else d.scan(sel, f'"{table}"')):
            if self.hit(row_text(r, cs)):
                out.append(r)
        if self.hit_cache is not None:
            self.hit_cache[key] = [r["_rid"] for r in out]
        return out

    def blank_sets(self, d: "Conn", table: str, cols, overrides: dict | None = None) -> dict[str, Any]:
        """把这些列清空时各填什么：可空列 NULL，非空列用默认值，没有默认值用空串（overrides 优先）。表里没有的列不出现。"""
        have = d.cols(table)
        return {c: _blank_value(d, table, c, overrides or {}) for c in cols if c in have}

    def blank_work(self, d: "Conn", table: str, blank: dict, cols_hit: tuple[str, ...] = ()) -> int:
        """工作单表（proactive_work）：命中的行把 blank 里的列清空；还没做的（queued / running）直接作废（cancelled，原因 forgotten）、不再往下做。"""
        have = d.cols(table)
        if not have or "work_id" not in have:
            return 0
        bl = {k: v for k, v in blank.items() if k in have}
        keys = [k for k in (*bl, "error", *cols_hit) if k in have]
        rows = [r for r in d.all(f"SELECT work_id, status, {', '.join(keys)} FROM {table}") if self.hit(row_text(r, keys))]
        with d.write() as c:
            for r in rows:
                live = r["status"] in ("queued", "running")
                sets = {**bl, **({"error": "已按遗忘取消" if live else ""} if "error" in have else {}),
                        **({"status": "cancelled", **({"reason_code": "forgotten"} if "reason_code" in have else {})} if live else {})}
                sql, args = sql_sets(sets)
                c.execute(f"UPDATE {table} SET {sql} WHERE work_id=?", (*args, r["work_id"]))
        return len(rows)

    def line_scrub(self, text: str | None) -> str:
        """长文本（日记、摘要）按 \\n 切行，写到这件事的整行删掉，不留占位（同 forget_block.keep_lines 的切法）。
        不按句号切：「node.js」会被「.」切成两段、两段都不含整个说法，原句就漏掉了（G05-F3）。"""
        return "\n".join(ln for ln in (text or "").split("\n") if not self.hit(ln))


@dataclass
class ForgetReport:
    name: str                                      # 表名或钩子路径
    layers: dict[str, int] = field(default_factory=dict)
    error: str | None = None                       # 失败：「表名: 异常类型」
    skipped: str | None = None                     # 副本里没有这张表 / 列

    @property
    def total(self) -> int:
        return sum(self.layers.values())


def layers(reports: list[ForgetReport]) -> dict[str, int]:
    """汇总成原来 sweep 返回的 {层: 条数}（只列有清到的）。"""
    out: dict[str, int] = {}
    for r in reports:
        for k, n in r.layers.items():
            if n:
                out[k] = out.get(k, 0) + n
    return out


def by_table(reports: list[ForgetReport]) -> dict[str, int]:
    """按表 / 钩子分开数（不并成类别）：整主题遗忘的回执要按表点名（步骤、触发、事件各几条）。"""
    out: dict[str, int] = {}
    for r in reports:
        if r.total:
            out[r.name] = out.get(r.name, 0) + r.total
    return out


def failed(reports: list[ForgetReport]) -> list[str]:
    return [r.error for r in reports if r.error]


# ---------- 连接：活库用 app.db，备份包副本用传进来的连接 ----------
class _Cur:
    def __init__(self, cx):
        self.cx = cx

    def execute(self, sql, params=()):
        return self.cx.execute(sql, params)

    def executemany(self, sql, seq):
        return self.cx.executemany(sql, seq)


class _DualWrite:
    """同一个 `with d.write() as c:` 里可能写主库或 agent 库：按每条 SQL 的表名懒开对应库的写事务。
    两个库各自一个事务，退出时一起提交 / 一起回滚（跨库不是单事务，但每个库内保持原子）。"""

    def __init__(self, conn: "Conn"):
        self.conn = conn
        self._stack: list[tuple[Any, Any]] = []
        self._by_key: dict[int, Any] = {}

    def __enter__(self):
        return self

    def _c(self, sql: str):
        db = self.conn._db_for_sql(sql)
        key = id(db)
        if key not in self._by_key:
            cm = db.write()
            c = cm.__enter__()
            self._by_key[key] = c
            self._stack.append((cm, c))
        return self._by_key[key]

    def execute(self, sql, params=()):  # default-ok: 空元组 = SQL 没有占位参数（sqlite3.execute 的常态，None 不被接受）
        return self._c(sql).execute(sql, params)

    def executemany(self, sql, seq):
        return self._c(sql).executemany(sql, seq)

    def __exit__(self, exc_type, exc, tb):
        err = None
        for cm, c in reversed(self._stack):
            try:
                cm.__exit__(exc_type, exc, tb)
            except (sqlite3.DatabaseError, OSError, RuntimeError, ValueError, TypeError, AttributeError) as e:  # 提交失败要抛回调用方
                if err is None:
                    err = e
        self._stack.clear()
        self._by_key.clear()
        if err is not None and exc_type is None:
            raise err
        return False


_SQL_TABLE = re.compile(r'\b(?:FROM|JOIN|UPDATE|INTO|TABLE)\s+["\'`]?([A-Za-z_][A-Za-z0-9_]*)', re.IGNORECASE)


class Conn:
    def __init__(self, app: "App", cx=None):
        self.app, self.cx = app, cx
        self.db = None if app is None else getattr(app, "db", None)  # 备份包副本上 app 是 None（只读 cx，不碰库）
        self.agent_db = agent_db_of(app) if cx is None else None
        self._info: dict[tuple[int, str], list[dict]] = {}
        self._tables: dict[int, set[str]] = {}
        self._agent_tables = _agent_table_names()

    @property
    def archive(self) -> bool:
        return self.cx is not None

    @staticmethod
    def _table_from_sql(sql: str) -> str:
        sql = sql or ""
        m = re.search(r'PRAGMA\s+\w+\s*\(\s*["\'`]?([A-Za-z_][A-Za-z0-9_]*)', sql, re.IGNORECASE)
        if not m:
            m = _SQL_TABLE.search(sql)
        return m.group(1).lower() if m else ""

    def _db_for_table(self, table: str):
        if self.agent_db is not None and str(table).lower() in self._agent_tables:
            return self.agent_db
        return self.db

    def _db_for_sql(self, sql: str):
        return self._db_for_table(self._table_from_sql(sql))

    def _rows(self, sql: str, params=()) -> list[dict]:
        if self.cx is not None:
            cur = self.cx.execute(sql, params)
            names = [x[0] for x in cur.description or ()]
            return [dict(zip(names, r)) for r in cur.fetchall()]
        if self.agent_db is not None:
            db = self._db_for_sql(sql)
        else:
            db = self.db
        return db.all(sql, params)

    def all(self, sql: str, params=()) -> list[dict]:
        return self._rows(sql, params)

    def one(self, sql: str, params=()) -> dict | None:
        rows = self._rows(sql, params)
        return rows[0] if rows else None

    @contextmanager
    def write(self, table: str | None = None) -> Iterator[Any]:
        if self.cx is not None:
            yield _Cur(self.cx)
            return
        if table is not None:
            with self._db_for_table(table).write() as c:
                yield c
            return
        if self.agent_db is None:
            with self.db.write() as c:
                yield c
            return
        with _DualWrite(self) as c:
            yield c

    def _tables_on(self, db) -> set[str]:
        key = id(db)
        if key not in self._tables:
            self._tables[key] = {r["name"] for r in db.all("SELECT name FROM sqlite_master WHERE type='table'")}
        return self._tables[key]

    def has(self, table: str) -> bool:
        if self.cx is not None:
            key = id(self.cx)
            if key not in self._tables:
                self._tables[key] = {r["name"] for r in self._rows("SELECT name FROM sqlite_master WHERE type='table'")}
            return table in self._tables[key]
        db = self._db_for_table(table)
        if db is None:
            return False
        return table in self._tables_on(db)

    def info(self, table: str) -> list[dict]:
        if self.cx is not None:
            key = (id(self.cx), table)
            if key not in self._info:
                self._info[key] = self._rows(f'PRAGMA table_info("{table}")') if self.has(table) else []
            return self._info[key]
        db = self._db_for_table(table)
        if db is None:
            return []
        key = (id(db), table)
        if key not in self._info:
            self._info[key] = db.all(f'PRAGMA table_info("{table}")') if self.has(table) else []
        return self._info[key]

    def cols(self, table: str) -> set[str]:
        return {r["name"] for r in self.info(table)}

    def kv_get(self, key: str) -> str | None:
        r = self.one("SELECT value FROM kv WHERE key=?", (key,)) if self.has("kv") else None
        return r["value"] if r else None

    def kv_set(self, key: str, value: str | None) -> None:
        if not self.has("kv"):
            return
        with self.write() as c:
            if value is None:
                c.execute("DELETE FROM kv WHERE key=?", (key,))
            else:
                c.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))

    def drop_key(self, key: str) -> None:
        if self.has("kv"):
            with self.write() as c:
                c.execute("DELETE FROM kv WHERE key=?", (key,))

    def kv_rows(self, prefix: str) -> list[tuple[str, str]]:
        """某前缀下的全部 (键, 值)（字面前缀，不用 LIKE）。属主钩子读自己名下带文本的键用。"""
        if not self.has("kv"):
            return []
        return [(r["key"], r["value"]) for r in self._rows("SELECT key, value FROM kv WHERE key >= ? AND key < ? ORDER BY key", (prefix, prefix + "\U0010ffff"))]

    def kv_keys(self, prefix: str, sid: str) -> list[str]:
        """prefix + 会话号（后面还可以接 :xxx）的键。"""
        if not self.has("kv"):
            return []
        like = re.sub(r"([\\%_])", r"\\\1", prefix + sid) + ":%"
        return [r["key"] for r in self._rows("SELECT key FROM kv WHERE key=? OR key LIKE ? ESCAPE '\\'", (prefix + sid, like))]

    def scan_where(self, cols: str, table: str, where: str, batch: int = SCAN_BATCH) -> Iterator[dict]:
        last = -1 << 63
        while True:
            rows = self._rows(f"SELECT rowid AS _rid, {cols} FROM {table} WHERE rowid>? AND ({where}) ORDER BY rowid LIMIT ?", (last, batch))
            yield from rows
            if len(rows) < batch:
                return
            last = rows[-1]["_rid"]

    def scan(self, cols: str, table: str, batch: int = SCAN_BATCH) -> Iterator[dict]:
        """大表按 rowid 分批读：整表一次读出来要一直占着库锁（事件表 78 万行约 2 s），事件循环里的读全排在后面。几十万行的大表比对不走这里（big_hits → 子进程）；这里只留小表和备份包副本。"""
        last = -1 << 63
        while True:
            rows = self._rows(f"SELECT rowid AS _rid, {cols} FROM {table} WHERE rowid>? ORDER BY rowid LIMIT ?", (last, batch))
            yield from rows
            if len(rows) < batch:
                return
            last = rows[-1]["_rid"]


def chunks(xs, n: int = BATCH) -> Iterator[list]:
    xs = list(xs)
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def prefilter(scope: ForgetScope, cols, where: str = "") -> str:
    """只有「说法」（没有指纹 / 原文句子）的范围：说法是命中的必要条件（小写后文字里含它），先在库里用 instr 筛，筛出来的行照旧逐行 term_hit，结果不变（forget.maybe_hit_sql）。
    有指纹 / 原文句子时没法在库里筛（要切三字组比对），原样返回 where。"""
    if scope.fps or scope.texts or not scope.terms or not cols:
        return where
    from .forget import terms_where

    expr = " || ' ' || ".join(f"COALESCE(\"{c}\",'')" for c in cols)
    cond = terms_where(list(scope.terms), expr)
    if not cond:
        return where
    return f"({where}) AND {cond}" if where else cond


def _scan_rids_on(app: Any, db: Any, table: str, cols: tuple[str, ...], where: str, spec: tuple) -> list[int] | None:
    """大表命中行号在指定库（agent_sessions.db）的子进程里比出来：heavy_workers.scan_rids 只看 app.db。"""
    from . import heavy_workers

    try:
        top = db.one(f'SELECT MAX(rowid) AS n FROM "{table}"')
    except sqlite3.DatabaseError:
        return None
    if not top or (top["n"] or 0) < heavy_workers.SCAN_MIN_ROWS:
        return None
    path = getattr(db, "path", None)
    if not path:
        return None
    key = f"{table}:" + hashlib.sha1(json.dumps([cols, where, spec], ensure_ascii=False, default=str).encode()).hexdigest()[:12]
    return heavy_workers.heavy_sync(app, "forget_scan", key, heavy_workers.scan_hits, str(path), table, tuple(cols), where, spec,
                                    heavy_workers.scan_workers(), label=f"遗忘扫描 {table}")


def big_hits(d: "Conn", scope: ForgetScope, table: str, cols, where: str = "") -> list[int] | None:
    """大表的命中行号在子进程里比出来（再分段并行，heavy_workers.scan_hits）：
    活库经重活入口（forget_scan）；备份包副本（本进程已经在重活子进程里）直接分段并行比。
    表不大、没有重活入口、范围没有可序列化的命中输入时返回 None，调用方照旧在本线程里扫。预查和重写共用 scope.hit_cache，同一张表只比一遍。"""
    if scope.spec_fn is None:
        return None
    key = (table, tuple(cols), where)
    if scope.hit_cache is not None and key in scope.hit_cache:
        return list(scope.hit_cache[key])
    from . import heavy_workers

    if d.cx is None:
        if d.app is None:
            return None
        db = d._db_for_table(table)
        if db is not d.db and db is not None:
            rids = _scan_rids_on(d.app, db, table, tuple(cols), where, scope.spec_fn())
        else:
            rids = heavy_workers.scan_rids(d.app, table, tuple(cols), where, scope.spec_fn())
    else:
        path = next((r[2] for r in d.cx.execute("PRAGMA database_list") if r[1] == "main"), "")
        rids = heavy_workers.scan_file(path, table, tuple(cols), where, scope.spec_fn()) if path else None
    if rids is not None and scope.hit_cache is not None:
        scope.hit_cache[key] = list(rids)
    return rids


def row_text(r: dict, keys) -> str:
    return " ".join(str(r.get(k) or "") for k in keys)


# ---------- 命中判断（从 forget_sweep 原样搬来） ----------
_ANCHOR_MAX = 24  # 锚点总数超过这个就不用快速排除（每行要找的次数多了反而慢）
_NORM = re.compile(r"[\s\W_]+")  # 和 ideas.trigrams 的规范化一致


class Near:
    """s 和 texts 里任一句「t in s 或 forget.overlap(s, t) >= thr」，结果与逐句比相同，但一行只算一次三字组，按倒排表一次数出和每句的重合数。
    逐句比时一行要和每句各算一次（记忆页删一条常连带出上百句，事件表几十万行：线上一次 215 s）。
    t 是 s 的子串时 t 的三字组都在 s 里，重合度是 1，不用另查；只有规范化后不够三个字的 t（三字组就是它自己）按原文出现算。"""

    def __init__(self, texts: list[str], thr: float):
        from ..feeds.ideas import trigrams

        self.thr = thr
        self.grams = trigrams.__wrapped__  # 逐行的文字各不相同：不进三字组缓存，免得把画像、遗忘反复用的那些挤出去
        self.short = [t for t in texts if len(next(iter(trigrams(t)), "")) < 3]
        self.sizes: list[int] = []
        index: dict[str, list[int]] = {}
        for i, t in enumerate(texts):
            y = trigrams(t)
            self.sizes.append(len(y))
            for g in y:
                index.setdefault(g, []).append(i)
        self.index, self.keys = index, frozenset(index)
        # 长行的快速排除：一行要和第 i 句「重合度 ≥ thr」，在这一行的不同三字组数 ≥ 这句的三字组数 m 时，必须含有这句至少 thr×m 个三字组，
        # 所以这句任取 floor((1-thr)×m)+1 个三字组（锚点），一个都不含就不可能命中。锚点用 `in` 在规范化后的整行里找（C 里的子串查找），比切出整行三字组快一个量级。
        # 只在句子不多（锚点总数小）时用；一行的不同三字组数不好直接知道，用「不同字数 / 3」估下界（每个不同的字至少在一个三字组里，一个三字组最多带 3 个不同的字）。
        self.anchors: list[str] = []
        self.maxm = max(self.sizes, default=0)
        if texts and not self.short and 0 < thr < 1:
            for i, t in enumerate(texts):
                self.anchors += sorted(trigrams(t))[: int((1 - thr) * self.sizes[i] + 1e-9) + 1]
            if len(self.anchors) > _ANCHOR_MAX:
                self.anchors = []

    def __call__(self, s: str) -> bool:
        if self.short and any(t in s for t in self.short):
            return True
        if self.anchors:
            norm = _NORM.sub("", s.lower())
            if -(-len(set(norm)) // 3) >= self.maxm and not any(a in norm for a in self.anchors):
                return False
        x = self.grams(s)
        common = x & self.keys
        if not common:
            return False
        cnt: dict[int, int] = {}
        for g in common:
            for i in self.index[g]:
                cnt[i] = cnt.get(i, 0) + 1
        nx = len(x)
        return any(c / max(1, min(nx, self.sizes[i])) >= self.thr for i, c in cnt.items())


# ---------- 高速预筛：先便宜地排除不可能命中的行，只有候选行才进精确 term_hit / Near ----------
# 零漏删：预筛是精确判定的必要条件（Unicode / 大小写 / 标点归一化语义完全按 trigrams 的 lower + 去 [\s\W_]+）。
# 大表（agent_sessions.db 8GB / 35 万行、每行上万字）逐行做 Python 正则归一分钟起；这里先用
# 「去掉非字母数字后的三字组必含」做预筛：对足够多样的行（不同字符数 ≥ maxm + 2 ⇒ 不同三字组数 ≥ maxm），
# 按 ceil(thr*m) 计数，命中必须至少有 cmin 个目标三字组在行里；按稀有度排序逐个搜，
# 缺得超过 m-cmin 个立即排除。低多样性的短/重复行（不同字符数不够）才回退精确 Near。两字以下的短句按原文子串判。
_ASCII_FREQ = dict(zip(
    "abcdefghijklmnopqrstuvwxyz",
    (8.17, 1.49, 2.78, 4.25, 12.7, 2.23, 2.02, 6.09, 6.97, 0.15, 0.77, 4.03, 2.41,
     6.75, 7.51, 1.93, 0.10, 5.99, 6.33, 9.06, 2.76, 0.98, 2.36, 0.15, 1.97, 0.07),
))
# 单个数字本身常见，但具体「字母+数字」三字组在普通文本里远比常见字母三字组稀有（实测：带数字的排在前面先试，几行就能排除）。
_ASCII_FREQ.update({ch: 0.3 for ch in "0123456789"})
_COMMON_TRIGRAMS = frozenset({
    "the", "and", "ing", "ent", "ion", "her", "for", "tha", "nth", "int", "ere", "tio", "ter", "est", "ers",
    "ati", "hat", "ate", "all", "eth", "hes", "ver", "his", "oft", "ith", "fth", "oth", "res", "ont", "get",
    "val", "org", "ame", "ine", "tin", "nti", "ets", "sen", "nel", "rge", "eva", "alf", "lfo", "mev",
})
_PREFILTER_MAX_GRAMS = 1024  # 目标文本三字组超过这个数就不建逐组预筛（退回精确比对，保住正确性）
_PREFILTER_SEP = r"[\s\W_]*+"


def _gram_rank(g: str) -> float:
    """三字组稀有度排序（越小越可能不在无关行里出现）：非 ASCII 的具体字串在混合文本里通常更稀有；
    ASCII 用字母频率和常见三字组惩罚项粗排。排序只影响速度，不影响正确性。"""
    if any(ord(ch) > 127 for ch in g):
        return -1000.0 + sum(ord(ch) % 97 for ch in g) * 0.01
    score = sum(_ASCII_FREQ.get(ch, 30.0) for ch in g)
    if g in _COMMON_TRIGRAMS:
        score += 100.0
    return score


def _is_case_invariant_gram(g: str) -> bool:
    """全部是 CJK 统一表意文字或 ASCII 数字的三字组：Unicode 规范中不存在任何字符 .lower() 后会落到该区间，
    可以直接在原串 s 上做子串查找而不必先把几十 KB 整行 lower() 拷贝一遍，零漏判。"""
    return all((0x4E00 <= ord(ch) <= 0x9FFF) or ("0" <= ch <= "9") for ch in g)


def _term_anchors(terms: list[str]) -> list[Callable]:
    """以不变大小写的字开头找必要子串，避免为无关的长正文整行 lower。命中仍由 term_hit 决定。"""
    searches = []
    for term in terms:
        anchor = re.search(r"[一-鿿0-9]", term)
        if not anchor or not all(ch.isascii() or _is_case_invariant_gram(ch) for ch in term):
            return []
        tail = re.escape(term[anchor.end():])
        searches.append(re.compile(anchor[0] + f"(?i:{tail})").search)
    return searches


def _disjoint_prefix(grams: frozenset[str], misses: int) -> Callable[[str], bool] | None:
    """两边各有超过 misses 个独有三字组时，连较短的一边也达不到重合阈值。"""
    masks: dict[str, int] = {}
    for i, gram in enumerate(sorted(grams)):
        # 数字本身和相邻两字符在日志里都很常见，数字开头时可直接核对完整的三字组。
        if gram.isascii() and gram[0].isdigit():
            masks[gram] = 1 << i
        for j, ch in enumerate(gram):
            if _is_case_invariant_gram(ch):
                masks[ch] = masks.get(ch, 0) | (1 << i)
                if j < 2 and (gram[j + 1].isascii() or _is_case_invariant_gram(gram[j + 1])):
                    pair = gram[j:j + 2]
                    masks[pair] = masks.get(pair, 0) | (1 << i)
    # 先试能排除最多三字组的汉字，再试数字。位图确保重叠的三字组只扣一次。
    anchors = []
    covered = 0
    while masks and len(anchors) < _ANCHOR_MAX:
        key = max(masks, key=lambda x: (not x[0].isascii(), len(x) == 3, (masks[x] & ~covered).bit_count(), len(x)))
        bits = masks.pop(key)
        pattern = _PREFILTER_SEP.join([key[0], *(f"(?i:{ch})" for ch in key[1:])])
        anchors.append((key[0], bits, re.compile(pattern).search if len(key) > 1 else None))
        covered |= bits
    if covered.bit_count() <= misses:
        return None

    # 同批材料的 JSON 开头大量重复。只复用本次比对的前缀判定，整行命中不能复用。
    @functools.lru_cache(maxsize=1024)
    def enough(prefix: str) -> bool:
        if "Σ" in prefix:  # Σ 的小写取决于后文
            return False
        norm = _NORM.sub("", prefix.lower())
        unique = {norm[i:i + 3] for i in range(min(len(norm) - 2, misses + 6))}
        return len(unique - grams) > misses

    def reject(s: str) -> bool:
        absent = 0
        for ch, bits, search in anchors:
            if absent & bits == bits:
                continue
            if ch not in s or (search and not search(s)):
                absent |= bits
                if absent.bit_count() > misses:
                    return enough(s[:2 * misses + 24])
        return False

    return reject


def _normalized_diversity_at_least(raw: str, need: int) -> bool:
    r"""文字 lower 后去掉 [\s\W_]+ 后，不同三字组数是否至少 need（与 ideas.trigrams 同口径）。
    分片早停：只在每个 256B 分片上做 lower + 去标点，长行前 256 字节即凑够，不必为几十 KB 整行分配 lower 拷贝；
    短行 / 低多样性行扫完后回退精确 Near，保证零漏删。"""
    if need <= 0:
        return True
    seen: set[str] = set()
    prev = ""
    n = len(raw)
    pos = 0
    step = 256
    while pos < n:
        piece = raw[pos : pos + step]
        if "Σ" in piece:
            return False  # 分片 lower 可能把 σ 变成词尾 ς，不能据此高估三字组数
        chunk = _NORM.sub("", piece.lower())
        pos += step
        if step < 4096:
            step *= 4
        if not chunk:
            continue
        buf = prev + chunk
        blen = len(buf)
        if blen >= 3:
            for i in range(blen - 2):
                seen.add(buf[i : i + 3])
                if len(seen) >= need:
                    return True
            prev = buf[-2:]
        else:
            prev = buf
    return False


def make_prefilter(terms: list[str], exclude, texts, thr: float) -> Callable[[str], bool] | None:
    """给精确判定（term_hit / Near）造一个只放行候选行的必要条件预筛；筛不了（thr<=0 / 文本过长）返回 None。"""
    term_list = [t for t in terms if isinstance(t, str) and t]
    if any("\x00" in t for t in term_list):
        return None
    if exclude is not None and any(not isinstance(x, str) or not x for x in exclude):
        return None  # 空串遮罩会改写整段文字，跳过预筛交给精确判定
    texts = list(texts or ())
    if not term_list and not texts:
        return None
    short_texts: list[str] = []
    specs: list[tuple[list[tuple[str, re.Pattern[str] | None, bool]], int]] = []
    reject = None
    maxm = 0
    try:
        thr_v = float(thr)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(thr_v):
        return None
    for t in texts:
        from ..feeds.ideas import trigrams

        grams = trigrams(t)
        first = next(iter(grams), "")
        if len(first) < 3:  # 和 Near.short 同一口径：原文子串判
            short_texts.append(t)
            continue
        m = len(grams)
        maxm = max(maxm, m)
        if thr_v <= 0:
            return None  # 任意公共三字组都算命中：不预筛
        if thr_v > 1 or m > _PREFILTER_MAX_GRAMS:
            # thr > 1：非短句永远不可能命中，忽略这条文本；三字组太多：不预筛（保正确、不建巨量正则）
            if thr_v > 1:
                continue
            return None
        cmin = math.ceil(thr_v * m - 1e-9)
        while cmin > 0 and (cmin - 1) / m >= thr_v:
            cmin -= 1
        while cmin <= m and cmin / m < thr_v:
            cmin += 1
        if cmin <= 0:
            return None
        if len(texts) == 1:
            reject = _disjoint_prefix(grams, m - cmin)
        ordered = sorted(grams, key=_gram_rank)
        entries = []
        for g in ordered:
            # 非 ASCII 三字组（中文等）用有序字查找即可：不命中一定是没命中，命中多算几个只会多送候选，不漏删。
            # ASCII 三字组必须再按「中间只允许非字母数字」核一次，免得常见字母组合把无关行都放进来。
            regex = (re.compile(re.escape(g[0]) + _PREFILTER_SEP + re.escape(g[1]) + _PREFILTER_SEP + re.escape(g[2]))
                     if all(ord(ch) < 128 for ch in g) else None)
            entries.append((g, regex, _is_case_invariant_gram(g)))
        specs.append((entries, m - cmin))
    if not term_list and not short_texts and not specs:
        return None
    searches = _term_anchors(term_list)

    def pre(s: str) -> bool:
        if not s or not s.strip():
            return False
        low: str | None = None
        if searches:
            if any(search(s) for search in searches):
                return True
        elif term_list:
            low = s.lower()
            if any(t in low for t in term_list):
                return True
        # Near 还会比较规范化后不足三个字的整行，不能只查原文子串。
        if short_texts and (any(t in s for t in short_texts) or len(_NORM.sub("", s[:16].lower())) < 3):
            return True
        if not specs:
            return False
        if reject is not None and reject(s):
            return False
        # 不同字符数不够（短行 / 重复行）时不同三字组数可能少于目标长度，计数不成立，交给精确 Near。
        if not _normalized_diversity_at_least(low if low is not None else s, maxm):
            return True
        for entries, max_absent in specs:
            absent = 0
            for g, regex, ci in entries:
                # 归一化后文字含这个三字组 ⇒ lower 后的原文里三个字按顺序出现（中间只夹非字母数字）。
                # 纯 CJK / 数字三字组大小写不变，直接在原串 s 上找，避免为大行分配整串 lower()。
                hay = s if (ci and low is None) else (low if low is not None else (low := s.lower()))
                p = hay.find(g[0])
                if p >= 0:
                    p = hay.find(g[1], p + 1)
                    if p >= 0 and hay.find(g[2], p + 1) >= 0 and (regex is None or regex.search(hay)):
                        continue
                absent += 1
                if absent > max_absent:
                    break
            else:
                return True  # 全部三字组都点完，缺的不超过上限 ⇒ 可能命中
        return False

    return pre


def _forget(app: "App"):
    return app.forget


def spec(app: "App", terms: list[str], texts: list[str] | tuple = ()) -> tuple:
    """命中判断要用的全部输入 (说法, 遮掉的名字, 原文句子, 重合度阈值)：能序列化，子进程照它造出同样的 hit（heavy_workers.scan_hits）。"""
    from .forget import pol

    texts = [t for t in (x.strip() for x in texts) if len(t) >= 4]
    return list(terms), tuple(getattr(_forget(app), "_exclude", ())), texts, float(pol("forget.sweep_overlap", 0.8))


def make_hit(terms, exclude, texts, thr, page_cap: int = 0) -> Callable[[str], bool]:
    """只有预览的单表分段探查设每进程上限。执行、独立核验和备份始终完整匹配。"""
    hit = _make_hit(terms, exclude, texts, thr)
    if not page_cap:
        return hit

    def limited(s: str) -> bool:
        nonlocal page_cap
        if page_cap and hit(s):
            page_cap -= 1
            return True
        return False

    return limited


def _make_hit(terms: list[str], exclude: tuple, texts: list[str], thr: float) -> Callable[[str], bool]:
    from .forget import term_hit

    near = Near(texts, thr) if texts else None
    pre = make_prefilter(terms, exclude, texts, thr)

    def hit(s: str) -> bool:
        s = s or ""
        if not s.strip():
            return False
        if pre is not None and not pre(s):
            return False
        if terms and term_hit(s, terms, exclude):
            return True
        return near is not None and near(s)
    return hit


def matcher(app: "App", terms: list[str], texts: list[str] | tuple = ()) -> Callable[[str], bool]:
    """进程内用：遮罩名单每次比对时才读（forget._exclude 在建范围之后才会更新）；子进程里用 spec + make_hit。"""
    from .forget import pol

    f = _forget(app)
    thr = float(pol("forget.sweep_overlap", 0.8))
    texts = [t for t in (x.strip() for x in texts) if len(t) >= 4]
    near = Near(texts, thr) if texts else None
    pre = make_prefilter(terms, (), texts, thr)

    def hit(s: str) -> bool:
        s = s or ""
        if not s.strip():
            return False
        if pre is not None and not pre(s):
            return False
        if terms and f._hit(s, terms):
            return True
        return near is not None and near(s)
    return hit


def make_scope(app: "App", terms=(), *, texts=(), chain=(), fence=(), **kw) -> ForgetScope:
    """活库用的范围：命中 = 遗忘说法（含别人的名字遮罩），或和 texts 里任一句字面重合度够高。"""
    zh = app.memory.lang() != "en" if getattr(app, "memory", None) else True
    s = ForgetScope(terms=tuple(terms or ()), texts=tuple(texts or ()), chain=frozenset(chain or ()), fence=frozenset(fence or ()),
                    lang="zh" if zh else "en", **kw)
    # 同一次遗忘里预查 / 钩子 / 兜底清扫 / 核验反复查同一张表同一组列：命中行号只比一次，后续按行号取回并复判。
    if s.hit_cache is None:
        s.hit_cache = {}
    s.hit = matcher(app, list(s.terms), s.texts)
    s.spec_fn = lambda: spec(app, list(s.terms), s.texts)
    return s


# ---------- 通用执行器 ----------
def _blank_value(d: Conn, table: str, col: str, override: dict) -> Any:
    if col in override:
        return override[col]
    for r in d.info(table):
        if r["name"] == col:
            if not r["notnull"]:
                return None
            if r["dflt_value"] is not None:
                v = str(r["dflt_value"])
                return v[1:-1] if len(v) >= 2 and v[0] == v[-1] == "'" else v
            return ""
    return None


# 「=」开头的值是 SQL 表达式，只来自表注册（store/tables.py blank_vals）：限字面量（'…'）、列名、NULL、数字和 ||（C12-12），别的一律拒绝。
_SAFE_EXPR = tb.SAFE_BLANK_EXPR  # 同一个正则，登记时（tables.Table.__post_init__）已按它校验


def sql_sets(sets: dict) -> tuple[str, list]:
    """UPDATE 的 SET 段：值以 "=" 开头的是 SQL 表达式（白名单形状，见 _SAFE_EXPR），其余是参数。"""
    parts, args = [], []
    for k, v in sets.items():
        if '"' in str(k):
            raise ValueError(f"unsafe column name: {k!r}")
        if isinstance(v, str) and v.startswith("="):
            if not _SAFE_EXPR.match(v[1:]):
                raise ValueError(f"unsafe SQL expression for {k}: {v!r}")
            parts.append(f'"{k}"={v[1:]}')
        else:
            parts.append(f'"{k}"=?')
            args.append(v)
    return ", ".join(parts), args


def _blank_sets(d: Conn, table: str, cols: list[str], t: tb.Table) -> dict[str, Any]:
    ov = dict(t.blank_vals)
    have = d.cols(table)
    return {**{c: _blank_value(d, table, c, ov) for c in cols}, **{k: v for k, v in ov.items() if k in have and k not in cols}}  # 状态之类不是原文的列也跟着改


def _split_status(sets: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """blank_vals 里的状态列（units.deleted：清空之后标成「系统收掉」）摘出来单独写：原文照清，
    但用户亲手删的那行（deleted=2，语义「不放回」）不能被改写成 1——改写了，产物从回收站恢复时就会被放回来（台账 A4）。"""
    if "deleted" not in sets:
        return sets, {}
    return {k: v for k, v in sets.items() if k != "deleted"}, {"deleted": sets["deleted"]}


def _blank_write(c, table: str, sets: dict[str, Any], where: str, ids) -> int:
    """按 sets 清一批行（where 里是已拼好的 IN / 主键条件，ids 是它的参数）：原文列一条 UPDATE，
    状态列另起一条带守卫的——当前值就是用户删的（>= USER_DELETED）那几行保持原值。返回原文那条改了几行。"""
    text_sets, status_sets = _split_status(sets)
    n = 0
    if text_sets:
        sql, args = sql_sets(text_sets)
        n = c.execute(f'UPDATE "{table}" SET {sql} WHERE {where}', (*args, *ids)).rowcount or 0
    if status_sets:
        sql, args = sql_sets(status_sets)
        c.execute(f'UPDATE "{table}" SET {sql} WHERE {where} AND COALESCE("deleted",0)<?', (*args, *ids, tb.USER_DELETED))
    return n


def _exec_content(d: Conn, scope: ForgetScope, name: str, t: tb.Table, rep: ForgetReport) -> None:
    have = d.cols(name)
    cols = [c for c in t.text_cols if c in have]
    msgc = t.message_col if t.message_col in have else None
    if not cols and not msgc:
        return
    if not (scope.matching or (msgc and scope.fence)):
        return
    sel = ", ".join([*cols, *([msgc] if msgc and msgc not in cols else [])])
    rids = []
    where = prefilter(scope, cols) if not (msgc and scope.fence) else ""  # 围栏里的消息不管文字都要，不能筛
    big = big_hits(d, scope, name, cols, where) if scope.matching and cols else None
    if big is not None:  # 先扫后删：大表（事件表几十万行）的比对在子进程里做，这里只收行号
        rids = list(big)
        if msgc and scope.fence:
            for part in chunks(sorted(scope.fence)):
                rids += [r["rowid"] for r in d.all(f'SELECT rowid FROM "{name}" WHERE "{msgc}" IN ({",".join("?" * len(part))})', part)]
        rids = sorted(set(rids))
    elif scope.hit_cache is not None and (name, tuple(cols), where) in scope.hit_cache:
        rids = list(scope.hit_cache[(name, tuple(cols), where)])
    else:
        for r in (d.scan_where(sel, f'"{name}"', where) if where else d.scan(sel, f'"{name}"')):
            text = row_text(r, cols) if scope.matching else ""
            if (text.strip() and scope.hit(text)) or (msgc and scope.fence and r.get(msgc) in scope.fence):
                rids.append(r["_rid"])
        if scope.hit_cache is not None:
            scope.hit_cache[(name, tuple(cols), where)] = list(rids)
    if not rids:
        return
    sets = _blank_sets(d, name, cols, t) if t.on_hit == "blank" else {}
    fallback_agent = name in _agent_fallback_tables() and name not in tb.all_tables()
    for part in chunks(rids):
        q = ",".join("?" * len(part))
        with d.write(name) as c:
            if t.on_hit == "delete":
                if fallback_agent and name == "agent_observation_bodies":
                    ids = [r[0] for r in c.execute(f'SELECT obs_id FROM "agent_observation_bodies" WHERE rowid IN ({q})', part).fetchall()]
                elif fallback_agent and name == "agent_observations":
                    ids = [r[0] for r in c.execute(f'SELECT id FROM "agent_observations" WHERE rowid IN ({q})', part).fetchall()]
                else:
                    ids = []
                c.execute(f'DELETE FROM "{name}" WHERE rowid IN ({q})', part)
                if ids:
                    iq = ",".join("?" * len(ids))
                    if name == "agent_observation_bodies":
                        c.execute(f'DELETE FROM "agent_observations" WHERE id IN ({iq})', ids)
                    elif name == "agent_observations":
                        c.execute(f'DELETE FROM "agent_observation_bodies" WHERE obs_id IN ({iq})', ids)
            else:
                _blank_write(c, name, sets, f"rowid IN ({q})", part)
        if scope.pause:
            time.sleep(scope.pause)
    k = _category(name)
    rep.layers[k] = rep.layers.get(k, 0) + len(rids)


def _exec_by_col(d: Conn, scope: ForgetScope, name: str, col: str, ids, how: str, where: str = "", sets: dict | None = None) -> int:
    """按某一列的取值清：delete 删行、null 把这一列置空、blank 把 sets 里的列清成给定值（行留着）。ids 分批进 IN。"""
    return _exec_by_cols(d, scope, name, (col,), ids, how, where, sets)


def _exec_by_cols(d: Conn, scope: ForgetScope, name: str, cols: tuple[str, ...], ids, how: str, where: str = "", sets: dict | None = None) -> int:
    """按一组列的任一取值命中清行（同组 column 之间 OR；不同表仍各自清）。"""
    n = 0
    step = max(1, min(BATCH, 500 // max(1, len(cols))))
    for part in chunks(ids, step):
        q = ",".join("?" * len(part))
        extra = f" AND ({where})" if where else ""
        cond = " OR ".join(f'"{col}" IN ({q})' for col in cols)
        args = tuple(part) * len(cols)
        with d.write(name) as c:
            if how == "delete":
                n += c.execute(f'DELETE FROM "{name}" WHERE ({cond}){extra}', args).rowcount or 0
            elif how == "blank":
                n += _blank_write(c, name, sets or {}, f'({cond}){extra}', args)
            else:
                sets_null = {col: None for col in cols}
                n += _blank_write(c, name, sets_null, f'({cond}){extra}', args)
        if scope.pause:
            time.sleep(scope.pause)
    return n


def _exec_keys(d: Conn, scope: ForgetScope, name: str, keys: tuple, how: str, where: str = "") -> int:
    """设备 / 主题删除：只删 plan 里点名的主键。"""
    pk = [r["name"] for r in d.info(name) if r["pk"]]
    col = pk[0] if len(pk) == 1 else "rowid"
    return _exec_by_col(d, scope, name, col, keys, how, where)


def _hook(path: str) -> Callable:
    import importlib

    mod, _, fn = path.partition(":")
    return getattr(importlib.import_module(mod), fn)


# 删会话时这些放后面：先删消息，附件才看得出还有没有人用；混合执行的副本表最后（删消息会让它们的触发器又记一笔）
def _order(name: str, t: tb.Table) -> tuple[int, int]:
    return (2 if t.host else 1 if name == "uploads" else 0, 0)


def _rule(t: tb.Table, scope: ForgetScope, kind: str) -> str:
    return {"content": t.on_hit, "session": t.on_session, "message": t.on_message, "device": t.on_device}[kind]


# ======================================================================== 升级 / 迁移快照清理与统一核验
def _backup_dirs(app: Any) -> list[Path]:
    """主库 / agent 库 / 数据目录下的 backups 目录（去重，顺序稳定）。"""
    dirs: list[Path] = []
    if app is None:
        return dirs
    for key in ("db", "agent_db"):
        db = getattr(app, key, None)
        path = getattr(db, "path", None) if db is not None else None
        if path:
            try:
                dirs.append(Path(path).parent / "backups")
            except (TypeError, ValueError):
                pass
    cfg = getattr(app, "cfg", None)
    data_dir = getattr(cfg, "data_dir", None) if cfg is not None else None
    if data_dir:
        try:
            dirs.append(Path(data_dir) / "backups")
        except (TypeError, ValueError):
            pass
    return list(dict.fromkeys(dirs))


def _looks_like_method(fn: Any, name: str) -> bool:
    """只把真实实现（不是测试注入替换的 lambda）当作可信任的清理器，下面才补旧 db.py 不认识的迁移快照。"""
    func = getattr(fn, "__func__", None)
    if func is None:
        return False
    return str(getattr(func, "__qualname__", "")).split(".")[-1] == name


def _positive(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return value > 0
    if isinstance(value, (list, tuple, set, dict)):
        return len(value) > 0
    return False


def _result_deleted(scope: ForgetScope) -> bool:
    """钩子把实际删掉的行数留在 scope.result（claims / items / labels / raw_files…），不都走 report.layers。"""
    for key in ("claims", "items", "labels", "raw_files", "files", "index_rows", "people_removed"):
        if _positive(scope.result.get(key)):
            return True
    return False


def deletions_occurred(reports: list[ForgetReport] | None = None, scope: ForgetScope | None = None,  # default-ok: None = 不检查 scope 侧证据，只按报告/清理记录/文件判断是否删过东西（调用点只传已有维度）
                       cleared: dict | None = None, files_deleted: bool = False) -> bool:
    """这一次是否真的删掉过东西：报告层 / 钩子 scope.result / 文件层 cleared / 工作区文件。
    用来决定要不要清升级前整库快照（快照里有全部原文，只有真的删过才需要动）。"""
    if any(r.total for r in (reports or ())):
        return True
    if scope is not None and _result_deleted(scope):
        return True
    if cleared and any(_positive(v) for v in cleared.values()):
        return True
    return bool(files_deleted)


def drop_upgrade_copies(app: Any) -> list[str]:
    """升级前 / 迁移前整库快照里有全部原文：主库 + agent 库一起清；返回清理失败项（空 = 都清成了）。
    两库各自清理升级副本，再检查备份目录里是否还有 migration-v2-v3-* 配对快照。"""
    errors: list[str] = []
    callables: list[Any] = []
    for label, db in (("db", getattr(app, "db", None)), ("agent_db", getattr(app, "agent_db", None))):
        if db is None:
            continue
        fn = getattr(db, "drop_upgrade_copies", None)
        if not callable(fn):
            continue
        callables.append(fn)
        try:
            fn()
        except (OSError, sqlite3.DatabaseError, RuntimeError, ValueError, TypeError, AttributeError) as e:
            log.exception("%s.drop_upgrade_copies 失败", label)
            errors.append(f"{label}.drop_upgrade_copies: {type(e).__name__}")
    if callables and not errors and all(_looks_like_method(fn, "drop_upgrade_copies") for fn in callables):
        for d in _backup_dirs(app):
            if not d.is_dir():
                continue
            for p in sorted(d.glob("migration-v2-v3-*")):
                try:
                    if p.is_dir() and not p.is_symlink():
                        oscompat.rmtree(p)
                    else:
                        p.unlink()
                except OSError as e:
                    log.warning("迁移快照 %s 删不掉", p, exc_info=True)
                    errors.append(f"migration_snapshot {p}: {type(e).__name__}")
    return errors


def migration_snapshots(app: Any) -> list[str]:
    """仍留在盘上的升级 / 迁移快照路径（pre-upgrade-v* / migration-v2-v3-*）。"""
    out: list[str] = []
    for d in _backup_dirs(app):
        if not d.exists():
            continue
        for pat in ("pre-upgrade-v*", "migration-v2-v3-*"):
            for p in sorted(d.glob(pat)):
                out.append(str(p))
    return sorted(dict.fromkeys(out))


def _frontmatter_len(rows: list[str]) -> int:
    if not rows or rows[0].strip() != "---":
        return 0
    return next((i + 1 for i in range(1, len(rows)) if rows[i].strip() == "---"), 0)


def _file_verify(app: Any, scope: ForgetScope) -> list[str]:
    """按清册的文件面（lines / rows）和人 / 圈子 INDEX.md 复扫命中行；与执行器共用 scope.hit。"""
    if not scope.matching:
        return []
    ws = getattr(app, "ws", None)
    cfg = getattr(app, "cfg", None)
    if ws is None or cfg is None:
        return []
    bad: list[str] = []
    for s in tb.file_surfaces():
        if s.forget_mode not in ("lines", "rows"):
            continue
        root = ws.root if s.root == "ws" else cfg.data_dir
        seen: set[str] = set()
        for pat in s.paths:
            for p in sorted(Path(root).glob(pat)):
                if not p.is_file():
                    continue
                rel = p.relative_to(root).as_posix()
                if p.name in s.exclude or rel in s.exclude or rel in seen:
                    continue
                seen.add(rel)
                try:
                    lines = p.read_text(encoding="utf-8").splitlines()
                except (OSError, UnicodeError, ValueError):
                    bad.append(rel)
                    bad.append(f"{rel}:unreadable")
                    continue
                skip = _frontmatter_len(lines) if s.forget_mode == "lines" else 0
                hit = False
                for i, ln in enumerate(lines, 1):
                    fm_ok = s.user_category == "people" and i <= skip and ln.startswith("summary:")
                    if (i <= skip and not fm_ok) or ln.startswith("#") or not ln.strip():
                        continue
                    if scope.hit(ln):
                        hit = True
                        break
                if hit:
                    bad.append(rel)
    try:
        from ..store.workspace import GROUPS_INDEX, PEOPLE_INDEX
    except ImportError:
        GROUPS_INDEX, PEOPLE_INDEX = "memory/groups/INDEX.md", "memory/people/INDEX.md"
    for rel in (PEOPLE_INDEX, GROUPS_INDEX):
        try:
            text = ws.read(rel)
        except (OSError, ValueError, UnicodeError):
            bad.append(rel)
            bad.append(f"{rel}:unreadable")
            continue
        if any(scope.hit(ln) for ln in text.splitlines() if ln.strip() and not ln.startswith("#")):
            bad.append(rel)
    return bad


def _snap_residue(d: "Conn", scope: ForgetScope, snap: dict | None, bad: list[str], specs: dict[str, tb.Table]) -> None:
    if not isinstance(snap, dict):
        return

    def cols_of(table: str) -> list[str]:
        if not d.has(table):
            return []
        t = specs.get(table)
        wanted = t.text_cols if t is not None else ()
        have = d.cols(table)
        return [c for c in wanted if c in have]

    def rows_by(table: str, pk: str, ids, cols: list[str]) -> list[dict]:
        part = [str(x) for x in ids if x]
        if not part or not d.has(table) or pk not in d.cols(table):
            return []
        sel = ", ".join([f'"{pk}"', *[f'"{c}"' for c in cols]])
        out: list[dict] = []
        for p in chunks(sorted(set(part)), 200):
            q = ",".join("?" * len(p))
            out += d.all(f'SELECT {sel} FROM "{table}" WHERE "{pk}" IN ({q})', p)
        return out

    claims_ids = snap.get("claims") or []
    if claims_ids and d.has("memory_claims"):
        cols = cols_of("memory_claims")
        text_cols = [c for c in cols if c not in ("status", "target")]
        for r in rows_by("memory_claims", "claim_id", claims_ids, ["status", *text_cols]):
            if r.get("status") != "forgotten" or any(str(r.get(c) or "") for c in text_cols):
                bad.append("memory_claims")
                break
    items_ids = snap.get("items") or []
    if items_ids and d.has("memory_items"):
        if rows_by("memory_items", "item_id", items_ids, []):
            bad.append("memory_items")
    if scope.matching:
        msg_ids = []
        for key in ("summaries", "messages", "tool_msgs"):
            msg_ids += list(snap.get(key) or [])
        if msg_ids and d.has("messages"):
            cols = cols_of("messages")
            if cols and any(scope.hit(row_text(r, cols)) for r in rows_by("messages", "message_id", msg_ids, cols)):
                bad.append("messages")
        for key, (table, pk) in (("goals", ("goals", "goal_id")), ("tasks", ("tasks", "job_id")),
                                 ("ideas", ("ideas", "idea_id")), ("sessions", ("sessions", "session_id"))):
            spec = specs.get(table)
            if spec is not None and spec.on_hit == "keep":
                continue  # 后续事项表有意保留（清册 keep）：不是残留
            ids = snap.get(key) or []
            if not ids:
                continue
            cols = cols_of(table)
            if cols and any(scope.hit(row_text(r, cols)) for r in rows_by(table, pk, ids, cols)):
                bad.append(table)
        obs_ids = snap.get("observations") or []
        if obs_ids:
            for table in ("observations", "agent_observations"):
                if not d.has(table):
                    continue
                cols = [c for c in cols_of(table) if c != "text"]
                if "raw_ref" in d.cols(table) and "raw_ref" not in cols:
                    cols.append("raw_ref")
                if cols and any(scope.hit(row_text(r, cols)) for r in rows_by(table, "id", obs_ids, cols)):
                    bad.append(table)


def verify_scope(app: "App", scope: ForgetScope, snap: dict | None = None, audit_id: str | None = None) -> list[str]:  # default-ok: None = 不做审计号过滤，核验补偿队列全部待处理项
    """按统一清册复扫所有用户可见表（含 agent_sessions.db 的 agent_* 表）、文件面、快照点名的编号、
    补偿队列和升级 / 迁移快照。返回残留清单（空 = clean）；Forget._verify 直接复用它。"""
    if app is None:
        return []
    bad: list[str] = []
    d = Conn(app)
    specs = _table_registry(app)
    saved_cache = scope.hit_cache
    scope.hit_cache = None  # 核验必须独立复扫，绝不复用首遍缓存行号（防并发新增/变更漏检）
    try:
        return _verify_scope_inner(app, scope, d, specs, snap, audit_id)
    finally:
        scope.hit_cache = saved_cache


def _verify_scope_inner(app: "App", scope: ForgetScope, d: "Conn", specs: dict, snap: dict | None, audit_id: str | None) -> list[str]:
    bad: list[str] = []
    for name, t in specs.items():
        if not t.user_visible or not t.text_cols or t.data == "privacy" or t.on_hit == "keep":
            continue
        if not d.has(name):
            continue
        have = d.cols(name)
        cols = [c for c in t.text_cols if c in have]
        if name in ("observations", "agent_observations") and "raw_ref" in have and "raw_ref" not in cols:
            cols.append("raw_ref")
        if not cols:
            continue
        if scope.matching and scope.hit_rows(d, name, cols):
            bad.append(name)
    if scope.matching and d.has("memory_fts"):
        has_cols = d.cols("memory_fts")
        cols = [c for c in ("text", "topic", "bigrams") if c in has_cols]
        if cols:
            for r in d.scan(", ".join(cols), "memory_fts"):
                if scope.hit(row_text(r, cols)):
                    bad.append("memory_fts")
                    break
    _snap_residue(d, scope, snap, bad, specs)
    bad += _file_verify(app, scope)
    try:
        jobs = compensations(app.db, claim_id=audit_id) if audit_id else compensations(app.db)
        if jobs:
            bad.append("compensation")
    except (sqlite3.DatabaseError, AttributeError, TypeError) as e:
        log.exception("遗忘核验：补偿队列读不出来")
        bad.append("compensation")
        bad.append(f"compensation:unreadable:{type(e).__name__}")
    bad += migration_snapshots(app)
    return sorted(set(bad))


def _sweep_agent_obs(app: Any, scope: ForgetScope, d: "Conn", reports: list[ForgetReport], cx=None) -> None:
    """agent_sessions.db 观察表的兜底清扫：T4 引擎在属主钩子（T1 的 ingest.forget）之后复扫命中的 agent 观察 /
    正文（按同一 scope.hit 与 keys），已清掉就是 0 条；属主钩子报错时不动，留给 verify_scope 报残留。"""
    if cx is not None:
        return
    if any(r.name == "pam.ingest:forget" and r.error for r in reports):
        return
    obs_keys = {str(x) for x in (scope.keys.get("agent_observations") or ())}
    if not (scope.matching or obs_keys):
        return
    if not (d.has("agent_observations") and d.has("agent_observation_bodies")):
        return
    ids = set(obs_keys)
    if scope.matching:
        for name, cols, extra in (("agent_observations", ("entities", "event", "raw_ref"), ("id",)),
                                  ("agent_observation_bodies", ("text",), ("obs_id",))):
            have = [c for c in cols if c in d.cols(name)]
            if not have:
                continue
            try:
                rows = scope.hit_rows(d, name, have, extra=extra)
            except sqlite3.DatabaseError:
                continue
            for r in rows:
                key = r.get("obs_id") if name == "agent_observation_bodies" else r.get("id")
                if key is not None:
                    ids.add(str(key))
    if not ids:
        return
    rep = ForgetReport("agent_observations")
    try:
        n = 0
        for part in chunks(sorted(ids)):
            q = ",".join("?" * len(part))
            with d.write("agent_observations") as c:
                n += c.execute(f"SELECT COUNT(*) FROM agent_observations WHERE id IN ({q})", part).fetchone()[0] or 0
                c.execute(f"DELETE FROM agent_observations WHERE id IN ({q})", part)
                c.execute(f"DELETE FROM agent_observation_bodies WHERE obs_id IN ({q})", part)
        if n:
            rep.layers[_category("agent_observations")] = n
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, sqlite3.DatabaseError) as e:  # best-effort: 清 agent 观察失败记进 rep.error，不挡其他表清理，整次可重跑
        log.exception("遗忘 agent_observations 失败")
        rep.error = f"agent_observations: {type(e).__name__}"
    if rep.total or rep.error:
        reports.append(rep)


def run(app: "App", scope: ForgetScope, cx=None) -> list[ForgetReport]:
    """按登记表清一遍。返回每张表 / 每个钩子一条报告；失败的带 error，不影响后面的。
    活库上进行中时，全文索引的后台合并先不动（fts_hold）：删一个目标会连着跑十几次，合并抢库锁会把每次都拖慢。"""
    if cx is not None:
        return _run(app, scope, cx)
    with app.db.fts_hold():
        return _run(app, scope, cx)


def _prefetch_big_hits(app: Any, d: Conn, scope: ForgetScope) -> None:
    """活库内容遗忘前，把全部大表（含主库与 agent_sessions.db）合并成一次 heavy_sync(scan_hits_batch) 并行预扫，
    结果写入 scope.hit_cache；后续各属主钩子与通配表清理直接命中缓存，避免 17 次串行重活登记与库写竞争。
    核验阶段（verify_scope）仍会临时清空 hit_cache 独立重扫，绝不降低核验严谨度。"""
    if app is None or d.cx is not None or scope.hit_cache is None or scope.spec_fn is None or not scope.matching:
        return
    from . import heavy_workers

    # 收集通用表 + 大表属主钩子的精确 (table, cols, where) 组合
    specs = _table_registry(app)
    wanted: list[tuple[str, str, tuple[str, ...], str]] = []
    seen: set[tuple[str, tuple[str, ...], str]] = set()

    def add_target(table: str, cols: tuple[str, ...], where: str = "") -> None:
        if not cols or not d.has(table):
            return
        have = d.cols(table)
        use = tuple(c for c in cols if c in have)
        if not use:
            return
        k = (table, use, where)
        if k in seen or k in scope.hit_cache:
            return
        db = d._db_for_table(table)
        path = getattr(db, "path", None)
        if not path:
            return
        try:
            top = db.one(f'SELECT MAX(rowid) AS n FROM "{table}"')
        except sqlite3.DatabaseError:
            return
        if not top or (top["n"] or 0) < heavy_workers.SCAN_MIN_ROWS:
            return
        seen.add(k)
        wanted.append((str(path), table, use, where))

    for name, t in specs.items():
        if t.on_hit in ("none", "keep", "hook") or not t.text_cols or not d.has(name):
            continue
        have = d.cols(name)
        cols = tuple(c for c in t.text_cols if c in have)
        msgc = t.message_col if t.message_col in have else None
        where = prefilter(scope, cols) if not (msgc and scope.fence) else ""
        add_target(name, cols, where)
    # 属主钩子扫描的大表（与 ingest / memory_source / sessions / history_loop 完全同口径）
    add_target("observations", ("entities", "event", "raw_ref"))
    add_target("observation_bodies", ("text",))
    add_target("agent_observations", ("entities", "event", "raw_ref"))
    add_target("agent_observation_bodies", ("text",))
    add_target("agent_ingest_files", ("state",))
    add_target("memory_claims", ("text", "quote"))
    add_target("memory_claims", ("topic",), "status='forgotten' AND topic IS NOT NULL AND topic<>''")
    add_target("memory_items", ("text",))
    add_target("memory_corrections", ("text", "topic"))
    add_target("sessions", ("title", "summary"))
    add_target("messages", ("content",), "meta LIKE '%\"compaction\": true%'")
    add_target("messages", ("content",), "COALESCE(meta, '') NOT LIKE '%\"compaction\": true%'")
    add_target("messages", ("tool_calls",), "tool_calls IS NOT NULL")
    add_target("messages", ("meta",))
    add_target("history_projects", ("name", "goal", "progress", "blocker", "next", "open"))
    if d.has("memory_fts"):
        fts_have = d.cols("memory_fts")
        add_target("memory_fts", ("text", "topic") if {"topic", "bigrams"} <= fts_have else ("text",))

    if len(wanted) < 2:
        return
    sp = scope.spec_fn()
    key = "batch:" + hashlib.sha1(json.dumps([[(t, c, w) for _, t, c, w in wanted], sp], ensure_ascii=False, default=str).encode()).hexdigest()[:12]
    try:
        res = heavy_workers.heavy_sync(app, "forget_scan", key, heavy_workers.scan_hits_batch, wanted, sp,
                                       heavy_workers.scan_workers(), label=f"遗忘批量扫描 {len(wanted)} 表")
    except (OSError, RuntimeError, ValueError, TypeError, sqlite3.DatabaseError):  # best-effort: 批量预扫异常时退回逐表扫描，不阻断遗忘
        log.warning("遗忘批量预扫失败，退回逐表扫描", exc_info=True)
        return
    if isinstance(res, dict):
        for k, rids in res.items():
            scope.hit_cache[k] = list(rids)


def _run(app: "App", scope: ForgetScope, cx=None) -> list[ForgetReport]:
    d = Conn(app, cx)
    archive = cx is not None and app is None
    hook_cx = cx if archive else None
    if not archive:
        ready(app.db)  # 墓碑 / 补偿队列 / 审计三张表先建好：这一次的每一步都要往里记
    scope.archive = scope.archive or archive
    kinds = [k for k, on in (("content", scope.content), ("session", bool(scope.sessions)), ("message", bool(scope.messages or scope.files)),
                             ("device", bool(scope.device))) if on]
    reports: list[ForgetReport] = []
    hooks_done: set[str] = set()
    mem = getattr(app, "memory", None) if cx is None and scope.content else None
    if mem is not None:
        mem.mark_reindex_pending()  # 先留标记：索引按新的源重建没做完（后台没跑完 / 进程重启）也会补上，不留「删了源、索引还有」的窗口

    def call_hook(path: str, name: str) -> None:
        if path in hooks_done:
            return
        hooks_done.add(path)
        rep = ForgetReport(path)
        try:
            out = _hook(path)(app, scope, hook_cx) or {}
            rep.layers = dict(out) if isinstance(out, dict) else {}
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, sqlite3.DatabaseError) as e:  # 一个钩子失败不挡后面的：记下来，整次可以重跑
            log.exception("遗忘钩子 %s 失败", path)
            rep.error = f"{name}: {type(e).__name__}"
        reports.append(rep)
        pending, scope._after = scope._after, []
        for fn in pending:
            try:
                fn()
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, sqlite3.DatabaseError) as e:  # 原 best-effort 捕获，收窄后记进报告
                log.exception("遗忘钩子 %s 的收尾失败", path)
                if not rep.error:
                    rep.error = f"{path}:after:{type(e).__name__}"

    if not archive and "content" in kinds:
        _prefetch_big_hits(app, d, scope)
    for kind in kinds:
        for name, t in sorted(_table_registry(app).items(), key=lambda kv: _order(*kv)):
            how = _rule(t, scope, kind)
            if how in ("none", "keep"):
                continue
            if not d.has(name):
                reports.append(ForgetReport(name, skipped="没有这张表"))
                continue
            if how == "hook":
                if t.hook:
                    call_hook(t.hook, name)
                continue
            rep = ForgetReport(name)
            try:
                if kind == "content":
                    if scope.keys.get(name) is not None and how == "delete":
                        n = _exec_keys(d, scope, name, scope.keys[name], "delete")
                        if n:
                            rep.layers[_category(name)] = n
                    _exec_content(d, scope, name, t, rep)
                elif kind == "session":
                    col = t.session_col
                    if col not in d.cols(name):
                        rep.skipped = f"没有列 {col}"
                    else:
                        cols = tuple(c for c in (col, *t.related_cols) if c in d.cols(name))
                        n = _exec_by_cols(d, scope, name, cols, scope.sessions, how, t.session_where)
                        rep.layers[_category(name)] = n
                elif kind == "message":
                    col = t.message_col
                    if col not in d.cols(name):
                        rep.skipped = f"没有列 {col}"
                    else:
                        sets = _blank_sets(d, name, [x for x in t.text_cols if x in d.cols(name)], t) if how == "blank" else None
                        rep.layers[_category(name)] = _exec_by_col(d, scope, name, col, scope.messages, how, sets=sets)
                else:
                    keys = scope.keys.get(name)
                    if keys is not None:
                        n = _exec_keys(d, scope, name, tuple(keys), "delete")
                    else:
                        n = _exec_by_col(d, scope, name, t.device_col, [scope.device], "delete") if t.device_col in d.cols(name) else 0
                    rep.layers[_category(name)] = n
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, sqlite3.DatabaseError) as e:  # 原 best-effort 捕获，收窄后保持静默
                log.exception("遗忘 %s 失败", name)
                rep.error = f"{name}: {type(e).__name__}"
            reports.append(rep)
        if kind == "session":
            _kv_sessions(d, scope, reports)
        if kind == "content":
            for prefix, kp in tb.all_kv().items():
                if kp.hook:
                    call_hook(kp.hook, prefix)
            for path in tb.STORE_HOOKS:
                call_hook(path, path)
            _sweep_agent_obs(app, scope, d, reports, hook_cx)
    if not archive:
        if deletions_occurred(reports, scope):
            for err in drop_upgrade_copies(app):  # 升级前 / 迁移前快照里还有这些原文：主库 + agent 库一起清
                reports.append(ForgetReport("migration_snapshots", error=err))
        # 删完把 WAL 里的旧页赶走（secure_delete 管空闲页，这里管 WAL）；全文索引都开了 FTS5 secure-delete 时删行当下词项就清掉，
        # 只有没开的索引（SQLite 低于 3.42）才记账交后台重建（不在这里同步做：大库一次几十秒到几分钟；账记在持久标记里，进程退出下次接着做）
        if mem is not None:
            mem.mark_reindex_pending()  # 收尾再记一次：遗忘进行中起的重建可能在源删净之前就读完了，它清不掉这一次的编号
        db = app.db
        if scope.content:
            replay(app)  # 按墓碑把刚被写回索引的行再清一遍（fts5 虚表上不能建触发器，回放只能在这里做）
        # 常规删除/遗忘只做增量删除 + WAL 落盘；不再传 vacuum=True 触发全表索引重建和整库 VACUUM。
        db.scrub(vacuum=False)
        adb = getattr(app, "agent_db", None)
        if adb is not None:
            adb.scrub(vacuum=False)
        tables = db.fts_tables_for({r.name for r in reports if r.total or r.error})
        if tables:  # 只重建删过行、且还没开 FTS5 secure-delete 的索引，交后台线程
            db.fts_owe(tables)
        audit_scope(db, scope, reports)  # 独立只追加的审计：时间 / 类别 / 条数 / 摘要哈希，不含原文
    return reports


def _kv_sessions(d: Conn, scope: ForgetScope, reports: list[ForgetReport]) -> None:
    """删会话：登记表里按会话的键值前缀（brief:、stop:、resume: …）一起删。"""
    rep = ForgetReport("kv")
    try:
        for prefix, kp in tb.all_kv().items():
            if not kp.per_session:
                continue
            for sid in scope.sessions:
                for key in d.kv_keys(prefix, sid):
                    d.drop_key(key)
                    rep.layers["background"] = rep.layers.get("background", 0) + 1
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, sqlite3.DatabaseError) as e:  # 原 best-effort 捕获，收窄后保持静默
        log.exception("遗忘按会话的键值失败")
        rep.error = f"kv: {type(e).__name__}"
    reports.append(rep)
