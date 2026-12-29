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
from typing import TYPE_CHECKING, Any, Callable

from .db import DB, SCHEMA_VERSION, now

if TYPE_CHECKING:
    from ..app import App
    from .agent_sessions import AgentSessionsDB

log = logging.getLogger("pam.db_salvage")
SALVAGE_KV = "data.salvage"
SALVAGE_BATCH = 2000  # 抢救时每批读、写多少行
ROW_PROBE_MAX = 2_000_000  # 整表读不出时逐行探的上限（按 rowid）：再大的表只救前面这些，剩下的算丢
_BODIES = {"observations": "observation_bodies", "agent_observations": "agent_observation_bodies"}
_PARENTS = {body: parent for parent, body in _BODIES.items()}
# 主聊天说「丢了哪些」时用的叫法；不在表里的只算总数
NAMES = {"messages": "聊天消息", "sessions": "会话", "claims": "记忆", "goals": "目标", "tasks": "定时任务", "ideas": "点子",
         "artifacts": "产物", "observations": "摄取记录", "presentations": "卡片", "reminders": "提醒", "relationships": "关系"}


def _valid_obs_id(value: Any) -> bool:
    """有效观察 ID：仅非空字符串可 JOIN 正文；NULL 与空串同样计丢弃 / 丢失，绝不写进父表。"""
    return isinstance(value, str) and value != ""


def _corrupt(e: Exception) -> bool:
    code = getattr(e, "sqlite_errorcode", None)
    return isinstance(e, sqlite3.DatabaseError) and code is not None and (code & 0xff) in (
        sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB)


def open_db(path: Path) -> tuple[DB, dict | None]:
    from .agent_sessions import _storage_lock

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _storage_lock(path.parent):
        return _open_primary(path)


def _open_primary(path: Path) -> tuple[DB, dict | None]:
    try:
        return DB(path), None
    except sqlite3.DatabaseError as e:
        if not _corrupt(e):
            raise
        # DB 构造还会打开外库和迁移快照。只有主库本身也确证损坏，才有权隔离它。
        from .agent_sessions import _quick_check
        try:
            healthy = _quick_check(path) == "ok"
        except sqlite3.DatabaseError as check:
            if not _corrupt(check):
                raise
            healthy = False
        if healthy:
            raise
        log.error("数据库损坏（%s），挪开坏文件并抢救", e)
    bad = _move_aside(path)
    db = DB(path)
    res = _salvage_on_open(bad, db)
    res = {**res, "file": bad.name, "at": int(now() * 1000), "ok": res.get("copied", 0) > 0}
    db.kv_set(SALVAGE_KV, json.dumps(res, ensure_ascii=False))
    db.kv_del("search_index_v1")  # 搜索索引、身份基线按抢救后的数据重建
    db.kv_del("identity_hash")
    return db, res


def _pam_user_version(pam: Path) -> int | None:
    try:
        c = sqlite3.connect(pam.absolute().as_uri() + "?mode=ro", uri=True)
        try:
            return int(c.execute("PRAGMA user_version").fetchone()[0])
        finally:
            c.close()
    except sqlite3.DatabaseError as e:
        if not _corrupt(e):
            raise
        return None


def open_agent_db(path: Path):
    """打开 agent_sessions.db：坏了就挪开 bad 文件、新建空库，把读得出的行按表抢救过去（返回 (AgentSessionsDB, report|None)）。
    pam.db 已经是 v3 时外库缺失不能静默新建空外库。"""
    from .agent_sessions import _storage_lock

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _storage_lock(path.parent):
        return _open_external(path)


def _open_external(path: Path):
    from .agent_sessions import AgentSessionsDB, AgentMigrationError
    from .agent_sessions import _check_live_path, _valid_agent_db

    _check_live_path(path)
    if not path.exists():
        pam = path.parent / "pam.db"
        if pam.is_file() and (_pam_user_version(pam) or 0) >= SCHEMA_VERSION:
            from . import agent_sessions
            agent_sessions.migrate(path.parent)
            if not path.exists():
                raise AgentMigrationError("pam.db 已是 v3 但缺少 agent_sessions.db，拒绝新建空外库")

    forced_bad = False
    if path.exists() and not _valid_agent_db(path):
        pam = path.parent / "pam.db"
        if pam.is_file() and (_pam_user_version(pam) or 0) >= SCHEMA_VERSION:
            from . import agent_sessions
            agent_sessions.migrate(path.parent)
            if not _valid_agent_db(path):
                raise AgentMigrationError("agent_sessions.db 是空文件或缺少必要的表，拒绝当作有效空库")
        log.error("agent_sessions.db 不完整或损坏，挪开坏文件并抢救")
        forced_bad = True
    if not forced_bad:
        return AgentSessionsDB(path), None
    bad = _move_aside(path)
    adb = AgentSessionsDB(path)
    res = _salvage_on_open(bad, adb)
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
    from .agent_sessions import _storage_lock, _swap_groups

    with _storage_lock(path.parent):
        bad = path.with_name(f"{path.name}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}")
        return _swap_groups(path.parent, [(path, None, bad)])[0]


def _tables(c: sqlite3.Connection) -> list[str]:
    return _plain(c.execute("SELECT name, sql FROM sqlite_master WHERE type='table'").fetchall())


def _plain(rows) -> list[str]:
    """普通表：跳过 sqlite_ 内部表、虚表（全文索引，之后重建）和它们的影子表。"""
    virt = [n for n, sql in rows if (sql or "").upper().startswith("CREATE VIRTUAL TABLE")]
    return [n for n, sql in rows if not n.startswith("sqlite_") and n not in virt and not any(n.startswith(v + "_") for v in virt)]


def _salvage_on_open(bad: Path, db: DB | AgentSessionsDB) -> dict:
    progress: dict = {}
    try:
        return salvage(bad, db, _progress=progress)
    except (sqlite3.Error, OSError, RuntimeError) as exc:
        log.exception("抢救 %s 中断，已提交 %d 行", bad.name, progress["copied"])
        progress["error"] = type(exc).__name__
        progress["unreadable"].append("*")
        return progress


def salvage(bad: Path, db: DB | AgentSessionsDB, agent_db: Any = None, *, _progress: dict | None = None) -> dict:
    """按源表的物理行计数。内联观察算一行，分表观察与正文各算一行，提交后才计入 copied。"""
    per: dict[str, int] = {}
    unreadable: list[str] = []
    result = _progress if _progress is not None else {}
    result.update(copied=0, lost=0, tables=per, unreadable=unreadable)

    def _account(table: str, *, read: int = 0, committed: int = 0) -> None:
        # 先登记已读的行，只有退出 write() 成功才销账。异常时未配对和整批回滚的行仍计损。
        result["copied"] += committed
        result["lost"] += read - committed
        per[table] = per.get(table, 0) + read - committed
        if not per[table]:
            del per[table]

    def _error(table: str, reason: str, count: int) -> None:
        if count:
            errors = result.setdefault("errors", {})
            key = f"{table}.{reason}"
            errors[key] = errors.get(key, 0) + count

    src = sqlite3.connect(bad.absolute().as_uri() + "?mode=ro", uri=True)
    own_adb = None
    db_path = getattr(db, "path", None)
    is_main = db_path is not None and Path(db_path).name == "pam.db"
    if agent_db is None and is_main:
        agent_path = Path(db_path).parent / "agent_sessions.db"
        if agent_path.exists() or agent_path.is_symlink():
            try:
                from .agent_sessions import AgentSessionsDB, _valid_agent_db
                if _valid_agent_db(agent_path):
                    agent_db = own_adb = AgentSessionsDB(agent_path)
                else:
                    bad_agent = _move_aside(agent_path)
                    agent_db = own_adb = AgentSessionsDB(agent_path)
                    report = _salvage_on_open(bad_agent, own_adb)
                    result["agent_sessions"] = dict(report, file=bad_agent.name, database="agent_sessions",
                                                    at=int(now() * 1000), ok=report["copied"] > 0)
            except (sqlite3.DatabaseError, OSError, TypeError, ValueError, RuntimeError):
                log.warning("抢救坏 pam.db 时外库打不开", exc_info=True)
                unreadable.append("agent_sessions")
    try:
        try:
            theirs = set(_tables(src))
        except sqlite3.DatabaseError:
            unreadable.append("*")
            return result

        pam_tables = set(_plain(db.table_defs()))
        agent_tables = set(_plain(agent_db.table_defs())) if agent_db is not None and agent_db is not db else set()
        split = is_main or (agent_db is not None and agent_db is not db)

        # 每个 (源父表, 目标连接, 目标父表) 一张临时表，id 是第四维。
        # temp 属于本次只读源连接，既不改坏库文件，也没有任何未配对的父行对目标库可见。
        staged: dict[tuple[str, Any, str], str] = {}
        columns: dict[tuple[str, Any, str], list[str]] = {}

        def _insert_sql(table: str, cols: list[str]) -> str:
            names = ", ".join(f'"{col}"' for col in cols)
            return f'INSERT OR IGNORE INTO "{table}" ({names}) VALUES ({", ".join("?" for _ in cols)})'

        def _stage(key: tuple[str, Any, str], rows: list[tuple]) -> None:
            cols = columns[key]
            if key not in staged:
                scratch = f"salvage_parents_{len(staged)}"
                names = ", ".join(f'"{col}"' for col in cols)
                src.execute(f'CREATE TEMP TABLE "{scratch}" ({names}, inline_text, PRIMARY KEY ("id")) WITHOUT ROWID')
                staged[key] = scratch
            src.executemany(_insert_sql(staged[key], [*cols, "inline_text"]), rows)

        def _write_pairs(key: tuple[str, Any, str], pairs: list[tuple[tuple, Any]], body_source: str | None) -> None:
            source, dest, parent = key
            body = _BODIES[parent]
            if body not in (pam_tables if dest is db else agent_tables):
                _error(source, "missing_target_body_table", len(pairs))
                return
            cols = columns[key]
            insert_parent = _insert_sql(parent, cols)
            insert_body = _insert_sql(body, ["obs_id", "text"])
            index = cols.index("id")
            written = conflicts = 0
            with dest.write() as c:
                for values, text in pairs:
                    c.execute("SAVEPOINT salvage_pair")
                    if c.execute(insert_parent, values).rowcount != 1:
                        # 本次没有插入父行，绝不碰已有正文。
                        c.execute("ROLLBACK TO salvage_pair")
                    elif c.execute(insert_body, (values[index], text)).rowcount != 1:
                        c.execute("ROLLBACK TO salvage_pair")
                        conflicts += 1
                    else:
                        written += 1
                    c.execute("RELEASE salvage_pair")
            _account(source, committed=written)
            if body_source is not None:
                _account(body_source, committed=written)
            _error(source, "body_conflict", conflicts)
            _error(source, "parent_rejected", len(pairs) - written - conflicts)

        def _route(t: str, row: dict) -> list[tuple[Any, str]]:
            """一行源数据 → [(目标库, 目标表)]；旧单库的 agent.* 与 agent_ingest_files 分流进外库。"""
            if t in ("observations", "agent_observations"):
                if not _valid_obs_id(row.get("id")):  # NULL / 空串都无法用它 JOIN 正文，禁止写进父表。
                    return []
                if split:
                    if t == "observations":
                        is_agent = str(row.get("source") or "").startswith("agent.")
                        if is_agent and "agent_observations" in agent_tables:
                            return [(agent_db, "agent_observations")]
                        if not is_agent and "observations" in pam_tables:
                            return [(db, "observations")]
                        return []
                    if "agent_observations" in agent_tables:
                        return [(agent_db, "agent_observations")]
                    if "agent_observations" in pam_tables:
                        return [(db, "agent_observations")]
                    return []
                if t in pam_tables:
                    return [(db, t)]
                if agent_db is not None and t in agent_tables:
                    return [(agent_db, t)]
                return []

            if split and t == "ingest_sources" and "source" in row:
                is_agent = str(row.get("source") or "").startswith("agent.")
                if is_agent and "agent_ingest_sources" in agent_tables:
                    return [(agent_db, "agent_ingest_sources")]
                if not is_agent and "ingest_sources" in pam_tables:
                    return [(db, "ingest_sources")]
                return []
            if t in ("agent_ingest_files", "agent_ingest_sources"):
                if t in agent_tables:
                    return [(agent_db, t)]
                if t in pam_tables:
                    return [(db, t)]
                return []
            if t in pam_tables:
                return [(db, t)]
            if agent_db is not None and t in agent_tables:
                return [(agent_db, t)]
            return []

        def _wanted(t: str) -> bool:
            if split and t == "observations":
                return "observations" in pam_tables or "agent_observations" in agent_tables
            if split and t == "observation_bodies":
                return "observation_bodies" in pam_tables or "agent_observation_bodies" in agent_tables
            if split and t == "ingest_sources":
                return "ingest_sources" in pam_tables or "agent_ingest_sources" in agent_tables
            if t in ("agent_ingest_files", "agent_observations", "agent_observation_bodies", "agent_ingest_sources"):
                return t in pam_tables or t in agent_tables
            return t in pam_tables or (agent_db is not None and t in agent_tables)

        # 两类父表都先读。即使只抢救外库，正文也必须消费同一源父表暂存的那一行。
        order = sorted((t for t in theirs if _wanted(t)), key=lambda t: (0 if t in _BODIES else 1 if t in _PARENTS else 2, t))
        for t in order:
            try:
                info = src.execute(f'PRAGMA table_info("{t}")').fetchall()
                have = {r[1] for r in info}
            except sqlite3.DatabaseError:
                unreadable.append(t)
                continue
            if ((t in _BODIES and "id" not in have)
                    or (split and t == "observations" and "source" not in have)
                    or (t in _PARENTS and not {"obs_id", "text"} <= have)):
                unreadable.append(t)
                continue
            inline = t in _BODIES and "text" in have
            ambiguous = set()
            if t in _BODIES or t in _PARENTS:
                ident = "id" if t in _BODIES else "obs_id"
                if [r[1] for r in info if r[5]] != [ident]:
                    # 残表丢了主键时，分流前确认同一源表里的 ID 仍有唯一归属。
                    try:
                        ambiguous = {r[0] for r in src.execute(
                            f'SELECT "{ident}" FROM "{t}" GROUP BY "{ident}" HAVING count(*) > 1')}
                    except sqlite3.DatabaseError:
                        unreadable.append(t)
                        continue
                    _error(t, "ambiguous_id", len(ambiguous))
            if t in _BODIES and not inline and _BODIES[t] not in theirs:
                unreadable.append(_BODIES[t])
            cols = sorted(have)
            if not cols:
                continue
            for rows, lost_n in _read(src, t, cols, unreadable=unreadable):
                if rows is None:
                    if t not in unreadable:
                        unreadable.append(t)
                    break
                _account(t, read=len(rows) + lost_n)
                if t in _PARENTS:
                    paired: dict[tuple[str, Any, str], list[tuple[tuple, Any]]] = {}
                    id_index, text_index = cols.index("obs_id"), cols.index("text")
                    for row in rows:
                        oid = row[id_index]
                        if not _valid_obs_id(oid) or oid in ambiguous or not isinstance(row[text_index], str):
                            continue
                        for key, scratch in staged.items():
                            if key[0] != _PARENTS[t]:
                                continue
                            parent = src.execute(
                                f'DELETE FROM temp."{scratch}" WHERE id=? RETURNING *', (oid,)
                            ).fetchone()
                            if parent is not None:
                                if parent[-1] is not None and parent[-1] != row[text_index]:
                                    _error(key[0], "inline_body_conflict", 1)
                                paired.setdefault(key, []).append((tuple(parent[:-1]), row[text_index]))
                                break
                    for key, pairs in paired.items():
                        _write_pairs(key, pairs, t)
                    continue

                batches: dict[tuple[str, Any, str], list[dict]] = {}
                for values in rows:
                    record = dict(zip(cols, values))
                    if t in _BODIES and record["id"] in ambiguous:
                        continue
                    for dest, table in _route(t, record):
                        batches.setdefault((t, dest, table), []).append(record)
                for key, records in batches.items():
                    _, dest, table = key
                    if key not in columns:
                        columns[key] = [col for col in dest.table_columns(table) if col in have]
                    target_cols = columns[key]
                    if not target_cols or (t in _BODIES and "id" not in target_cols):
                        continue
                    values_batch = [tuple(row[col] for col in target_cols) for row in records]
                    if inline and _BODIES[t] not in theirs:
                        _write_pairs(key, [(v, row["text"] if row["text"] is not None else "")
                                           for v, row in zip(values_batch, records)], None)
                    elif t in _BODIES:
                        _stage(key, [(*v, row.get("text")) for v, row in zip(values_batch, records)])
                    else:
                        with dest.write() as c:
                            written = c.executemany(_insert_sql(table, target_cols), values_batch).rowcount
                        _account(t, committed=written)

        for key, scratch in staged.items():
            source = key[0]
            # 分表中没有可用正文的行，才使用同一源父行的内联正文。NULL 不是空正文。
            remaining = src.execute(f'SELECT * FROM temp."{scratch}" WHERE typeof(inline_text)=\'text\'')
            while rows := remaining.fetchmany(SALVAGE_BATCH):
                _write_pairs(key, [(tuple(r[:-1]), r[-1]) for r in rows], None)
            missing = src.execute(f'SELECT count(*) FROM temp."{scratch}" WHERE typeof(inline_text)!=\'text\'').fetchone()[0]
            _error(source, "missing_body", missing)
    finally:
        src.close()
        if own_adb is not None:
            own_adb.close()
    return result


def _read(src: sqlite3.Connection, t: str, cols: list[str], *, unreadable: list[str] | None = None):
    """分批读一张表，逐批 yield (行, 这一批之外又丢了几行)；整表一行都读不出 yield (None, 0)。
    读到一半报损坏：接着按 rowid 逐行探（已读完的行不再读，没有主键的表也不会重复）；连 rowid 都拿不到，已读的留下、剩下的记丢 1 处。"""
    q = ", ".join(f'"{c}"' for c in cols)
    has_rowid, last, n = True, 0, 0
    try:
        try:
            cur = src.execute(f'SELECT rowid, {q} FROM "{t}" ORDER BY rowid')
        except sqlite3.OperationalError as exc:  # WITHOUT ROWID 表按存储顺序读
            if "no such column: rowid" not in str(exc).lower():
                raise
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
        log.warning("抢救时读取表 %s 出错", t, exc_info=True)
        if unreadable is not None:
            unreadable.append(t)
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


def note_text(res: dict, has_backup: bool, *, lang: str = "zh") -> str:
    if lang == "en":
        where = "Settings › Backup & reset"
        restore = f" Choose a backup in {where} › Automatic backups and select Restore."
        if not res.get("ok"):
            tail = restore if has_backup else f" No automatic backup is available. You can restore a downloaded copy in {where}."
            lost = int(res.get("lost") or 0)
            lossy = f" Lost records: {lost}." if lost else ""
            if res.get("unreadable"):
                lossy += " Some data could not be read reliably."
            return "Familiar could not recover the damaged data and started with an empty database." + lossy + tail
        names = {"messages": "messages", "sessions": "chats", "claims": "memories", "goals": "goals", "tasks": "scheduled tasks",
                 "ideas": "ideas", "artifacts": "artifacts", "observations": "imported records", "presentations": "cards",
                 "reminders": "reminders", "relationships": "relationships"}
        parts = [f"Familiar recovered {res.get('copied', 0)} records from the damaged database."]
        if res.get("lost"):
            counts = [f"{names[t]}: {n}" for t, n in sorted((res.get("tables") or {}).items(), key=lambda x: -x[1]) if t in names][:4]
            parts.append(f"Lost records: {res['lost']}" + (f" ({', '.join(counts)})" if counts else "") + ".")
        if res.get("unreadable"):
            gone = [names[t] for t in res["unreadable"] if t in names]
            parts.append("Some data could not be read reliably" + (f" ({', '.join(gone)})" if gone else "") + ".")
        if len(parts) == 1:
            parts.append("No data loss was detected.")
        elif has_backup:
            parts.append(restore.strip())
        return " ".join(parts)
    where = "设置 › 备份与重置 › 自动备份"
    if not res.get("ok"):
        tail = f"可以到 {where} 里选一份「用这份恢复」。" if has_backup else "Agent Computer 上没有自动备份。如果你下载过数据，可到设置 › 备份与重置选择「从下载的数据恢复」。"
        lost = int(res.get("lost") or 0)
        lossy = f"，有 {lost} 条读不出来丢了" if lost else ""
        unread = "，部分数据读取时出错" if res.get("unreadable") else ""
        return f"Familiar 的数据库文件坏了，没能抢救出内容{lossy}{unread}，现在是从空的开始。坏文件留在数据目录里（{res.get('file')}）。{tail}"
    named = [f"{NAMES[t]} {n} 条" for t, n in sorted((res.get("tables") or {}).items(), key=lambda x: -x[1]) if t in NAMES][:4]
    gone = [NAMES[t] for t in res.get("unreadable") or [] if t in NAMES]
    lost = res.get("lost", 0)
    parts = []
    if lost:
        parts.append(f"有 {lost} 条读不出来丢了" + (f"（{'、'.join(named)}）" if named else ""))
    if res.get("unreadable"):
        parts.append("部分数据读取时出错" + (f"（{'、'.join(gone)}）" if gone else ""))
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
        app.session_store.post_agent_message(app.session_store.main_session_id(), note_text(res, has_backup, lang=app.cfg.language), meta={"source": "data_salvage"})
    except Exception:  # 说不出来也已经抢救过了，数据控制页还会提示
        log.exception("抢救后发主聊天说明失败")
