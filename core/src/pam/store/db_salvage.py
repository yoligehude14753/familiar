# 数据库坏了自动抢救（决定 DEC-133；account-data.md「恢复与重置」）：打开 pam.db 时 SQLite 报库损坏（不是数据库、磁盘映像损坏），
# 把坏文件连同 -wal/-shm 挪成 pam.db.corrupt-<时间>，新建一个空库，按表把坏库里还读得出的行拷过去（列取交集，读不出的行跳过并计数）。
# 抢救结果记 kv data.salvage，Core 起来后主聊天说救回多少、丢了多少；一行都抢不出来就空库起来，说明里指去「自动备份」选一份恢复。
# 用法：db, salvaged = open_db(path)（App.__init__）；announce(app, salvaged)（App.open 在 init 之后）。
from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from .db import DB, SCHEMA_VERSION, now

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.db_salvage")
SALVAGE_KV = "data.salvage"
SALVAGE_BATCH = 2000  # 抢救时每批读、写多少行
ROW_PROBE_MAX = 2_000_000  # 整表读不出时逐行探的上限（按 rowid）：再大的表只救前面这些，剩下的算丢
# 主聊天说「丢了哪些」时用的叫法；不在表里的只算总数
NAMES = {"messages": "聊天消息", "sessions": "会话", "claims": "记忆", "goals": "目标", "tasks": "定时任务", "ideas": "点子",
         "artifacts": "产物", "observations": "摄取记录", "presentations": "卡片", "reminders": "提醒", "relationships": "关系"}


def _corrupt(e: Exception) -> bool:
    m = str(e).lower()
    return isinstance(e, sqlite3.DatabaseError) and ("malformed" in m or "not a database" in m or "corrupt" in m or "disk image" in m)


def open_db(path: Path) -> tuple[DB, dict | None]:
    try:
        return DB(path), None
    except sqlite3.DatabaseError as e:
        if not _corrupt(e):
            raise
        log.error("数据库损坏（%s），挪开坏文件并抢救", e)
    bad = _move_aside(Path(path))
    db = DB(path)
    try:
        res = salvage(bad, db)
    except Exception as e:  # 抢救本身出错：空库起来，说明里指去备份
        log.exception("抢救坏库失败")
        res = {"copied": 0, "lost": 0, "tables": {}, "unreadable": ["*"], "error": type(e).__name__}
    res = {**res, "file": bad.name, "at": int(now() * 1000), "ok": res.get("copied", 0) > 0}
    db.kv_set(SALVAGE_KV, json.dumps(res, ensure_ascii=False))
    db.kv_del("search_index_v1")  # 搜索索引、身份基线按抢救后的数据重建
    db.kv_del("identity_hash")
    return db, res


def _pam_user_version(pam: Path) -> int | None:
    try:
        c = sqlite3.connect(f"file:{pam}?mode=ro", uri=True)
        try:
            return int(c.execute("PRAGMA user_version").fetchone()[0])
        finally:
            c.close()
    except sqlite3.DatabaseError:
        return None


def open_agent_db(path: Path):
    """打开 agent_sessions.db：坏了就挪开 bad 文件、新建空库，把读得出的行按表抢救过去（返回 (AgentSessionsDB, report|None)）。
    pam.db 已经是 v3 时外库缺失必须 fail closed（恢复最新成对快照或抛错），绝不静默新建空外库把已有 agent 数据变没。"""
    from .agent_sessions import AgentSessionsDB, AgentSchemaTooNew, AgentMigrationError

    path = Path(path)
    if not path.exists():
        pam = path.parent / "pam.db"
        if pam.is_file() and (_pam_user_version(pam) or 0) >= SCHEMA_VERSION:
            from . import agent_sessions
            agent_sessions.migrate(path.parent)  # 校验失败 / 缺外库会恢复成对快照并抛错
            if not path.exists():
                raise AgentMigrationError("pam.db 已是 v3 但缺少 agent_sessions.db，拒绝新建空外库")

    try:
        return AgentSessionsDB(path), None
    except AgentSchemaTooNew:
        raise
    except sqlite3.DatabaseError as e:
        if not _corrupt(e):
            raise
        log.error("agent_sessions.db 损坏（%s），挪开坏文件并抢救", e)
    bad = _move_aside(Path(path))
    adb = AgentSessionsDB(path)
    try:
        res = salvage(bad, adb)
    except (sqlite3.DatabaseError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as e:
        log.exception("抢救坏 agent_sessions.db 失败")
        res = {"copied": 0, "lost": 0, "tables": {}, "unreadable": ["*"], "error": type(e).__name__}
    res = {**res, "file": bad.name, "at": int(now() * 1000), "ok": res.get("copied", 0) > 0, "database": "agent_sessions"}
    return adb, res


def record_agent_salvage(app: "App", res: dict) -> None:
    """把 agent_sessions.db 的抢救结果并进 pam.db 的 data.salvage（data.backups.list.salvage 读这一份）。"""
    from ..base.outcome import best_effort

    with best_effort("记录 agent_sessions.db 抢救结果失败不影响已经打开的库与抢救返回值", log):
        raw = app.db.kv_get(SALVAGE_KV)
        cur = json.loads(raw) if raw else None
        if isinstance(cur, dict):
            merged = {**cur, "agent_sessions": res}
        else:
            merged = dict(res)
        app.db.kv_set(SALVAGE_KV, json.dumps(merged, ensure_ascii=False))


def _move_aside(path: Path) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    bad = path.with_name(f"{path.name}.corrupt-{stamp}")
    n = 1
    while bad.exists():
        bad = path.with_name(f"{path.name}.corrupt-{stamp}-{n}")
        n += 1
    for suf in ("-wal", "-shm"):
        side = path.with_name(path.name + suf)
        if side.exists():
            side.rename(bad.with_name(bad.name + suf))
    path.rename(bad)
    return bad


def _tables(c: sqlite3.Connection) -> list[str]:
    return _plain(c.execute("SELECT name, sql FROM sqlite_master WHERE type='table'").fetchall())


def _plain(rows) -> list[str]:
    """普通表：跳过 sqlite_ 内部表、虚表（全文索引，之后重建）和它们的影子表。"""
    virt = [n for n, sql in rows if (sql or "").upper().startswith("CREATE VIRTUAL TABLE")]
    return [n for n, sql in rows if not n.startswith("sqlite_") and n not in virt and not any(n.startswith(v + "_") for v in virt)]


def salvage(bad: Path, db: DB) -> dict:
    """把 bad 里读得出的行拷进 db（新建的空库）。回 {copied, lost, tables: {表: 丢的行数}, unreadable: [整表读不出的表]}。"""
    src = sqlite3.connect(f"file:{bad}?mode=ro", uri=True)
    copied = lost = 0
    per: dict[str, int] = {}
    unreadable: list[str] = []
    try:
        try:
            theirs = set(_tables(src))
        except sqlite3.DatabaseError:
            return {"copied": 0, "lost": 0, "tables": {}, "unreadable": ["*"]}
        for t in _plain(db.table_defs()):
            if t not in theirs:
                continue
            try:
                have = {r[1] for r in src.execute(f'PRAGMA table_info("{t}")')}
            except sqlite3.DatabaseError:
                unreadable.append(t)
                continue
            cols = [n for n in db.table_columns(t) if n in have]
            if not cols:
                continue
            sql = f'INSERT OR IGNORE INTO "{t}" ({", ".join(chr(34) + c + chr(34) for c in cols)}) VALUES ({", ".join("?" for _ in cols)})'
            got, miss, dead = 0, 0, False
            for rows, lost_n in _read(src, t, cols):  # 分批读、分批写：不把整张表（observations 有 1.3 GB）一次读进内存
                if rows is None:
                    dead = True
                    break
                miss += lost_n
                if rows:
                    with db.write() as c:
                        c.executemany(sql, rows)
                    got += len(rows)
            if dead:
                unreadable.append(t)
                continue
            copied += got
            if miss:
                per[t] = miss
                lost += miss
    finally:
        src.close()
    return {"copied": copied, "lost": lost, "tables": per, "unreadable": unreadable}


def _read(src: sqlite3.Connection, t: str, cols: list[str]):
    """分批读一张表，逐批 yield (行, 这一批之外又丢了几行)；整表一行都读不出 yield (None, 0)。
    读到一半报损坏：接着按 rowid 逐行探（已读完的行不再读，没有主键的表也不会重复）；连 rowid 都拿不到，已读的留下、剩下的记丢 1 处。"""
    q = ", ".join(f'"{c}"' for c in cols)
    has_rowid, last, n = True, 0, 0
    try:
        try:
            cur = src.execute(f'SELECT rowid, {q} FROM "{t}" ORDER BY rowid')
        except sqlite3.OperationalError:  # WITHOUT ROWID 表：没有 rowid，按存储顺序读，读断了没法接着探
            has_rowid = False
            cur = src.execute(f'SELECT {q} FROM "{t}"')
        while batch := cur.fetchmany(SALVAGE_BATCH):
            if has_rowid:
                last = batch[-1][0]
                batch = [r[1:] for r in batch]
            n += len(batch)
            yield batch, 0
        return
    except sqlite3.DatabaseError:
        pass
    if not has_rowid:
        yield ([], 1) if n else (None, 0)
        return
    try:
        top = src.execute(f'SELECT max(rowid) FROM "{t}"').fetchone()[0] or 0
    except sqlite3.DatabaseError:
        yield ([], 1) if n else (None, 0)
        return
    rows, miss = [], 0
    stop = min(top, last + ROW_PROBE_MAX)
    for rid in range(last + 1, stop + 1):
        try:
            r = src.execute(f'SELECT {q} FROM "{t}" WHERE rowid=?', (rid,)).fetchone()
        except sqlite3.DatabaseError:
            miss += 1
            continue
        if r is not None:
            rows.append(r)
            if len(rows) >= SALVAGE_BATCH:
                yield rows, 0
                rows = []
    yield rows, miss + max(0, top - stop)


def note_text(res: dict, has_backup: bool) -> str:
    where = "设置 › 数据控制 › 自动备份"
    if not res.get("ok"):
        tail = f"可以到 {where} 里选一份「用这份恢复」。" if has_backup else "主机上没有自动备份；如果你下载过数据，可以到 设置 › 数据控制 用「从下载的数据恢复」。"
        return f"Familiar 的数据库文件坏了，没能抢救出内容，现在是从空的开始。坏文件留在数据目录里（{res.get('file')}）。{tail}"
    named = [f"{NAMES[t]} {n} 条" for t, n in sorted((res.get("tables") or {}).items(), key=lambda x: -x[1]) if t in NAMES][:4]
    gone = [NAMES[t] for t in res.get("unreadable") or [] if t in NAMES]
    lost = res.get("lost", 0)
    parts = []
    if lost:
        parts.append(f"有 {lost} 条读不出来丢了" + (f"（{'、'.join(named)}）" if named else ""))
    if res.get("unreadable"):
        parts.append("有些内容整类读不出来" + (f"（{'、'.join(gone)}）" if gone else ""))
    lossy = "，".join(parts) if parts else "没有发现丢失"
    tail = f"如果丢的东西重要，可以到 {where} 里选一份「用这份恢复」。" if parts and has_backup else ""
    return f"Familiar 的数据库文件坏了，已经自动抢救：救回 {res.get('copied', 0)} 条，{lossy}。坏文件留在数据目录里（{res.get('file')}）。{tail}"


def announce(app: "App", res: dict, backups: Callable[["App"], list]) -> None:
    """backups：收 app、返回备份列表的函数（调用方传 data_controls.list_backups；本模块不能 import 它）。"""
    try:
        has_backup = bool(backups(app))
    except Exception:  # noqa: BLE001
        has_backup = False
    try:
        app.session_store.post_agent_message(app.session_store.main_session_id(), note_text(res, has_backup), meta={"source": "data_salvage"})
    except Exception:  # 说不出来也已经抢救过了，数据控制页还会提示
        log.exception("抢救后发主聊天说明失败")
