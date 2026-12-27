# agent_sessions.db（v2->v3 拆库，W3-T1）：其他 AI 工具会话的观察 / 正文 / 来源水位 / 文件水位独立成库（user_version=1）。
# 同时负责 pam.db v2 -> v3 的一次性无损迁移：强制成对备份（pam.db + agent_sessions.db 或 .absent + manifest）、
# 构建并校验外库、在 pam.db 单笔事务里删除已搬走的行并应用 v3 schema / 回填、原子换入；任何失败都恢复成对快照并中止。
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from .db import _DBShared
from ..base.outcome import best_effort
from ..base import oscompat

log = logging.getLogger("pam.agent_sessions")

AGENT_SCHEMA_VERSION = 1
AGENT_DB_NAME = "agent_sessions.db"
JOURNAL_NAME = "agent_sessions.migration.json"
MIGRATION_PREFIX = "migration-v2-v3-"
AGENT_TABLE_NAMES = ("agent_observations", "agent_observation_bodies", "agent_ingest_files", "agent_ingest_sources")
PRE_UPGRADE_KEPT = 2
PRE_UPGRADE_MARGIN = 256 * 1024 * 1024
BACKUP_MARGIN = PRE_UPGRADE_MARGIN
MEMORY_FTS_COLS = ("ref", "kind", "text", "topic", "bigrams")

AGENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_ingest_files (
  path TEXT PRIMARY KEY, source_id TEXT NOT NULL, agent TEXT NOT NULL,
  size INTEGER NOT NULL DEFAULT 0, mtime REAL NOT NULL DEFAULT 0,
  offset INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT '{}',
  closed INTEGER NOT NULL DEFAULT 0, observations INTEGER NOT NULL DEFAULT 0,
  error TEXT, seen_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_agent_ingest_files_src ON agent_ingest_files(source_id, mtime);
CREATE INDEX IF NOT EXISTS ix_agent_session_gate ON agent_ingest_files(agent, path)
  WHERE closed=1 AND CASE WHEN json_valid(state) THEN json_extract(state,'$.turns')>0 END;
CREATE INDEX IF NOT EXISTS ix_agent_ingest_files_progress ON agent_ingest_files(
  agent, path, observations, closed, source_id, mtime,
  CASE WHEN json_valid(state) THEN json_extract(state,'$.sid') END,
  CASE WHEN json_valid(state) THEN json_extract(state,'$.first_ts') END,
  CASE WHEN json_valid(state) THEN state ->> '$.more' END);

CREATE TABLE IF NOT EXISTS agent_observations (
  id TEXT PRIMARY KEY, source TEXT NOT NULL, kind TEXT NOT NULL, observed_at REAL NOT NULL,
  entities TEXT NOT NULL DEFAULT '[]', raw_ref TEXT, device_id TEXT,
  content_hash TEXT NOT NULL UNIQUE, created_at REAL NOT NULL, ttl_until REAL,
  summarized_at REAL, event_class TEXT, event TEXT);
CREATE TABLE IF NOT EXISTS agent_observation_bodies (obs_id TEXT PRIMARY KEY, text TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_agent_observations_source ON agent_observations(source, observed_at);
CREATE INDEX IF NOT EXISTS ix_agent_observations_tally ON agent_observations(source, device_id, summarized_at, observed_at);
CREATE INDEX IF NOT EXISTS ix_agent_observations_agent_kind ON agent_observations(source, kind) WHERE source GLOB 'agent.*';
CREATE INDEX IF NOT EXISTS ix_agent_observations_session_ref ON agent_observations(source, raw_ref COLLATE NOCASE) WHERE raw_ref IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_agent_observations_agent_sid ON agent_observations(source,
  CASE WHEN json_valid(entities) THEN json_extract(entities,'$[0].sid') END)
  WHERE kind GLOB 'agent.*' AND raw_ref IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_agent_observations_pending ON agent_observations(summarized_at);
CREATE INDEX IF NOT EXISTS ix_agent_observations_ttl ON agent_observations(ttl_until);
CREATE INDEX IF NOT EXISTS ix_agent_observations_created ON agent_observations(created_at);
CREATE INDEX IF NOT EXISTS ix_agent_observations_transcript ON agent_observations(raw_ref) WHERE kind='agent.transcript';

CREATE TABLE IF NOT EXISTS agent_ingest_sources (
  source TEXT PRIMARY KEY, platform TEXT NOT NULL, origin TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'idle', permission TEXT NOT NULL DEFAULT 'not_required',
  read_enabled INTEGER NOT NULL DEFAULT 1, sync_enabled INTEGER NOT NULL DEFAULT 1,
  cursor TEXT, last_synced_at REAL, items_count INTEGER NOT NULL DEFAULT 0, error TEXT,
  created_at REAL NOT NULL, updated_at REAL NOT NULL, deleted_at REAL);
"""


class AgentSchemaTooNew(RuntimeError):
    """agent_sessions.db 的 user_version 比这个 Core 认的新。"""

    def __init__(self, path: Path, found: int):
        self.path, self.found = Path(path), int(found)
        super().__init__(f"agent_sessions.db 是更新版本的 Familiar 写的（库版本 {found}，这个 Core 只认到 {AGENT_SCHEMA_VERSION}），没有打开它。")


class AgentMigrationError(RuntimeError):
    """拆库迁移 / 回滚校验失败（已经恢复成对快照或保持原样）。"""


def _statements(ddl: str | list[str]) -> list[str]:
    out: list[str] = []
    for chunk in ([ddl] if isinstance(ddl, str) else ddl):
        buf = ""
        for line in chunk.splitlines(keepends=True):
            buf += line
            if sqlite3.complete_statement(buf):
                if buf.strip().strip(";").strip():
                    out.append(buf)
                buf = ""
        if buf.strip().strip(";").strip():
            out.append(buf)
    return out


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(str(path), os.O_RDONLY)
        try:
            try:
                os.fsync(fd)
            except OSError:
                pass
        finally:
            os.close(fd)
    except OSError:
        pass


def _fsync_file(path: Path) -> None:
    try:
        with open(path, "rb") as f:
            os.fsync(f.fileno())
    except OSError:
        pass


def _backup_dirs(data_dir: Path) -> list[Path]:
    return [Path(data_dir) / "backups"]


def _delete_upgrade_copies(data_dir: Path) -> int:
    """删除升级前 / 迁移前快照（pre-upgrade-v*.db* 与 backups/migration-v2-v3-* 目录）。返回删掉的顶层项数。"""
    n = 0
    for d in _backup_dirs(data_dir):
        if not d.is_dir():
            continue
        for p in list(d.glob("pre-upgrade-v*.db*")):
            try:
                if p.is_dir() and not p.is_symlink():
                    oscompat.rmtree(p)
                else:
                    p.unlink(missing_ok=True)
                n += 1
            except OSError:
                log.warning("升级前副本 %s 删不掉", p.name, exc_info=True)
        for p in list(d.glob(MIGRATION_PREFIX + "*")):
            try:
                if p.is_dir() and not p.is_symlink():
                    oscompat.rmtree(p)
                else:
                    p.unlink(missing_ok=True)
                n += 1
            except OSError:
                log.warning("迁移快照 %s 删不掉", p.name, exc_info=True)
    return n


def _snapshot_created_at(path: Path) -> float | None:
    """快照时间：优先 manifest.json 的 created_at（ISO-8601 或 epoch 秒 / 毫秒），没有就取文件系统 mtime。"""
    if path.is_dir() and not path.is_symlink():
        manifest = path / "manifest.json"
        if manifest.is_file():
            try:
                payload = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                payload = None
            if isinstance(payload, dict):
                raw = payload.get("created_at")
                if isinstance(raw, str):
                    text = raw.strip()
                    if text.endswith("Z"):
                        text = text[:-1] + "+00:00"
                    try:
                        moment = datetime.fromisoformat(text)
                    except ValueError:
                        moment = None
                    if moment is not None:
                        if moment.tzinfo is None:
                            moment = moment.replace(tzinfo=timezone.utc)
                        ts = moment.timestamp()
                        if math.isfinite(ts):
                            return ts
                elif isinstance(raw, (int, float)) and not isinstance(raw, bool):
                    ts = float(raw)
                    if math.isfinite(ts):
                        return ts / 1000.0 if abs(ts) >= 1e11 else ts
    try:
        return path.lstat().st_mtime
    except OSError:
        return None


def _snapshot_bytes(path: Path) -> int:
    """快照占用字节数（目录递归统计普通文件，不跟随符号链接）。"""
    try:
        if path.is_dir() and not path.is_symlink():
            total = 0
            for root, _dirs, files in os.walk(path):
                for name in files:
                    item = Path(root) / name
                    try:
                        if not item.is_symlink():
                            total += item.lstat().st_size
                    except OSError:
                        continue
            return total
        if path.is_symlink():
            return 0
        return path.lstat().st_size
    except OSError:
        return 0


def prune_upgrade_copies(data_dir: Path, now: float, keep_days: float = 7.0) -> dict[str, int]:
    """清掉超过 keep_days 天的升级前 / 迁移前快照（backups/pre-upgrade-v*.db* 与 backups/migration-v2-v3-*）。

    keep_days <= 0 不自动清；跳过进行中的 *.tmp；返回 {"removed": 删掉的顶层项数, "bytes": 释放的字节数}。
    """
    if keep_days <= 0:
        return {"removed": 0, "bytes": 0}
    removed = 0
    freed = 0
    cutoff = now - keep_days * 86400
    for directory in _backup_dirs(data_dir):
        if directory.is_symlink() or not directory.is_dir():
            continue
        candidates = list(directory.glob(MIGRATION_PREFIX + "*")) + list(directory.glob("pre-upgrade-v*.db*"))
        for item in candidates:
            if item.is_symlink():
                continue
            if item.name.endswith(".tmp"):
                continue
            created = _snapshot_created_at(item)
            if created is None or created > cutoff:
                continue
            size = _snapshot_bytes(item)
            try:
                if item.is_dir() and not item.is_symlink():
                    oscompat.rmtree(item)
                else:
                    item.unlink(missing_ok=True)
            except OSError:
                log.warning("升级前 / 迁移前快照 %s 删不掉", item.name, exc_info=True)
                continue
            removed += 1
            freed += size
    return {"removed": removed, "bytes": freed}


class AgentSessionsDB(_DBShared):
    """独立 agent_sessions.db 的访问层：1 个写连接 + 读锁快照，接口与 store.db.DB 的核心方法对齐。"""

    _init_lock = threading.RLock()

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._tx_owner: int | None = None
        self._snap_owner: int | None = None
        self._after_commit: list[Callable[[], None]] = []
        self._closed = False
        self._tl = threading.local()
        with AgentSessionsDB._init_lock:
            self.conn = sqlite3.connect(str(self.path), isolation_level=None, check_same_thread=False, timeout=30)
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA journal_mode=WAL")
            try:
                from .db import journal_size_limit
                self.conn.execute(f"PRAGMA journal_size_limit={journal_size_limit()}")
            except (ImportError, AttributeError, sqlite3.DatabaseError, OSError):
                pass
            self.conn.execute("PRAGMA busy_timeout=30000")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.execute("PRAGMA secure_delete=ON")
            found = int(self.conn.execute("PRAGMA user_version").fetchone()[0])
            if found > AGENT_SCHEMA_VERSION:
                self.conn.close()
                raise AgentSchemaTooNew(self.path, found)
            if found < AGENT_SCHEMA_VERSION:
                try:
                    self.conn.execute("BEGIN IMMEDIATE")
                    for stmt in _statements(AGENT_SCHEMA):
                        self.conn.execute(stmt)
                    self.conn.execute(f"PRAGMA user_version={AGENT_SCHEMA_VERSION}")
                    self.conn.execute("COMMIT")
                except BaseException:
                    if self.conn.in_transaction:
                        self.conn.execute("ROLLBACK")
                    self.conn.close()
                    raise

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self.conn.in_transaction:
                yield self.conn
                return
            self.conn.execute("BEGIN IMMEDIATE")
            self._tx_owner = threading.get_ident()
            callbacks: list[Callable[[], None]] = []
            try:
                try:
                    yield self.conn
                except BaseException:
                    if self.conn.in_transaction:
                        self.conn.execute("ROLLBACK")
                    raise
                else:
                    try:
                        self.conn.execute("COMMIT")
                    except sqlite3.DatabaseError:
                        if self.conn.in_transaction:
                            self.conn.execute("ROLLBACK")
                        raise
            finally:
                callbacks, self._after_commit = self._after_commit, []
                self._tx_owner = None
        for cb in callbacks:
            cb()

    def in_write(self) -> bool:
        return self._tx_owner == threading.get_ident()

    @contextmanager
    def snapshot(self) -> Iterator[None]:
        with self._lock:
            if self.conn.in_transaction or getattr(self._tl, "snap", False):
                yield
                return
            self.conn.execute("BEGIN")
            self._tl.snap = True
            try:
                yield
            finally:
                self._tl.snap = False
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")

    def _fetch(self, sql: str, args, one: bool):
        cur = self.conn.execute(sql, args)
        if one:
            r = cur.fetchone()
            return dict(r) if r else None
        return [dict(r) for r in cur.fetchall()]

    def all(self, sql: str, args: tuple | list = ()) -> list[dict]:
        with self._lock:
            return self._fetch(sql, args, False)

    def one(self, sql: str, args: tuple | list = ()) -> dict | None:
        with self._lock:
            return self._fetch(sql, args, True)

    def ensure(self, ddl: str | list[str], columns: dict[str, dict[str, str]] | None = None) -> None:
        if ddl == AGENT_SCHEMA and not columns:
            return
        with self.write() as c:
            for stmt in _statements(ddl):
                c.execute(stmt)
            if columns:
                for table, cols in columns.items():
                    have = {r[1] for r in c.execute(f"PRAGMA table_info({table})").fetchall()}
                    for col, decl in cols.items():
                        if col not in have:
                            c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")

    def control_read(self, fn: Callable, /, *args, **kwargs):
        """同步只读入口（与公共契约签名一致）：agent_sessions.db 没有 FTS 清盘，直接执行。"""
        return fn(*args, **kwargs)

    def drop_upgrade_copies(self) -> int:
        return _delete_upgrade_copies(self.path.parent)

    def scrub(self, vacuum: bool = False) -> bool:
        with self._lock:
            if self.conn.in_transaction:
                return False
            try:
                self.conn.execute("PRAGMA busy_timeout=1000")
                if vacuum:
                    self.conn.execute("VACUUM")
                row = self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                return not bool(row and row[0])
            except sqlite3.DatabaseError:
                log.warning("agent_sessions.db 清盘没做成（%s）", self.path.name, exc_info=True)
                return False
            finally:
                try:
                    self.conn.execute("PRAGMA busy_timeout=30000")
                except sqlite3.DatabaseError:
                    pass

    def close(self) -> None:
        self._closed = True
        with self._lock:
            if self.conn is None:
                return
            try:
                if self.conn.in_transaction:
                    self.conn.execute("ROLLBACK")
                try:
                    self.conn.execute("PRAGMA busy_timeout=1000")
                    self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except sqlite3.DatabaseError:
                    pass
                self.conn.close()
            finally:
                self.conn = None


# ---------------------------------------------------------------- 迁移辅助

def _is_agent_source_sql(col: str = "source") -> str:
    return f"{col} GLOB 'agent.*'"


def _existing_tables(c: sqlite3.Connection) -> set[str]:
    return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}


def _table_columns(c: sqlite3.Connection, table: str) -> list[str]:
    try:
        return [r[1] for r in c.execute(f'PRAGMA table_info("{table}")').fetchall()]
    except sqlite3.DatabaseError:
        return []


def _canon_digest_rows(rows) -> tuple[int, str]:
    h = hashlib.sha256()
    n = 0
    for row in rows:
        vals = []
        for v in row:
            if isinstance(v, bytes):
                vals.append(v.hex())
            else:
                vals.append(v)
        line = json.dumps(vals, ensure_ascii=False, separators=(",", ":"))
        h.update(line.encode("utf-8"))
        h.update(b"\n")
        n += 1
    return n, h.hexdigest()


def _canon_digest_cursor(cur) -> tuple[int, str]:
    """流式规范化摘要（大表不能 fetchall 进内存）。"""
    h = hashlib.sha256()
    n = 0
    while batch := cur.fetchmany(1000):
        for row in batch:
            vals = [v.hex() if isinstance(v, bytes) else v for v in row]
            line = json.dumps(vals, ensure_ascii=False, separators=(",", ":"))
            h.update(line.encode("utf-8"))
            h.update(b"\n")
            n += 1
    return n, h.hexdigest()


def _file_info(path: Path, *, absent: bool = False) -> dict:
    if absent:
        data = b""
        return {"sha256": hashlib.sha256(data).hexdigest(), "size": 0, "quick_check": "absent"}
    h = hashlib.sha256()
    size = 0
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
            size += len(chunk)
    return {"sha256": h.hexdigest(), "size": size, "quick_check": _quick_check(path)}


def _quick_check(path: Path) -> str:
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        result = [tuple(r) for r in c.execute("PRAGMA quick_check").fetchall()]
    finally:
        c.close()
    return "ok" if result == [("ok",)] else str(result[:3])


def _sqlite_backup(src: Path, dst: Path) -> None:
    s = sqlite3.connect(str(src), timeout=30)
    try:
        d = sqlite3.connect(str(dst))
        try:
            s.backup(d)
        finally:
            d.close()
    finally:
        s.close()


def _unique_pair_dir(backups: Path) -> Path:
    base = backups / (MIGRATION_PREFIX + time.strftime("%Y%m%d-%H%M%S"))
    candidate, i = base, 1
    while candidate.exists():
        candidate = base.with_name(f"{base.name}-{i}")
        i += 1
    return candidate


_AGENT_INGEST_SQL_DEFAULTS = {
    "size": "0", "mtime": "0.0", "offset": "0", "state": "'{}'",
    "closed": "0", "observations": "0", "error": "NULL",
}
_AGENT_OBS_SQL_DEFAULTS = {
    "entities": "'[]'", "raw_ref": "NULL", "device_id": "NULL",
    "ttl_until": "NULL", "summarized_at": "NULL", "event_class": "NULL", "event": "NULL",
}
_AGENT_SOURCE_SQL_DEFAULTS = {
    "state": "'idle'", "permission": "'not_required'", "read_enabled": "1",
    "sync_enabled": "1", "cursor": "NULL", "last_synced_at": "NULL",
    "items_count": "0", "error": "NULL", "deleted_at": "NULL",
}


def _canonical_source_select(cols: tuple[str, ...], have: set[str], defaults: dict[str, str]) -> str:
    """按目标表全列投影源库行：旧版 pam.db 缺少后增列（如 ingest_sources.deleted_at / observations.event_class）时
    用与 AGENT_SCHEMA 完全一致的默认值补齐，保证源摘要与迁移后的 agent_sessions.db 摘要逐列一致。"""
    return ", ".join(f'"{x}"' if x in have else defaults.get(x, "NULL") for x in cols)


def _source_counts_and_digests(c: sqlite3.Connection) -> tuple[dict[str, int], dict[str, str]]:
    """迁移前源库（pam.db）里要搬走的四类数据的行数 + canonical sha256。"""
    tables = _existing_tables(c)
    counts: dict[str, int] = {}
    digests: dict[str, str] = {}

    # agent_ingest_files: whole table, ordered by path (primary key)
    if "agent_ingest_files" in tables:
        have = set(_table_columns(c, "agent_ingest_files"))
        if "path" in have:
            sel = _canonical_source_select(_AGENT_INGEST_COLS, have, _AGENT_INGEST_SQL_DEFAULTS)
            n, d = _canon_digest_cursor(c.execute(f'SELECT {sel} FROM agent_ingest_files ORDER BY path'))
        else:
            n, d = 0, _canon_digest_rows([])[1]
    else:
        n, d = 0, _canon_digest_rows([])[1]
    counts["agent_ingest_files"], digests["agent_ingest_files"] = n, d

    # agent observations moved from observations WHERE source GLOB 'agent.*', ordered by id
    obs_tables = _existing_tables(c)
    if "observations" in obs_tables:
        have = set(_table_columns(c, "observations"))
        if "id" in have and "source" in have:
            sel = _canonical_source_select(_AGENT_OBS_COLS, have, _AGENT_OBS_SQL_DEFAULTS)
            n, d = _canon_digest_cursor(c.execute(f"SELECT {sel} FROM observations WHERE {_is_agent_source_sql()} ORDER BY id"))
        else:
            n, d = 0, _canon_digest_rows([])[1]
    else:
        n, d = 0, _canon_digest_rows([])[1]
    counts["agent_observations"], digests["agent_observations"] = n, d

    # bodies: matching agent observations from observation_bodies, else old observations.text
    if "observation_bodies" in obs_tables and "observations" in obs_tables:
        n, d = _canon_digest_cursor(c.execute(
            "SELECT b.obs_id, b.text FROM observation_bodies b JOIN observations o ON o.id=b.obs_id "
            "WHERE o.source GLOB 'agent.*' ORDER BY b.obs_id"))
    elif "observations" in obs_tables and "text" in set(_table_columns(c, "observations")):
        n, d = _canon_digest_cursor(c.execute("SELECT id, COALESCE(text,'') FROM observations WHERE source GLOB 'agent.*' ORDER BY id"))
    else:
        n, d = _canon_digest_rows([])
    counts["agent_observation_bodies"], digests["agent_observation_bodies"] = n, d

    # agent ingest_sources WHERE source GLOB 'agent.*', ordered by source
    if "ingest_sources" in obs_tables:
        have = set(_table_columns(c, "ingest_sources"))
        if "source" in have:
            sel = _canonical_source_select(_AGENT_SOURCE_COLS, have, _AGENT_SOURCE_SQL_DEFAULTS)
            n, d = _canon_digest_cursor(c.execute(f"SELECT {sel} FROM ingest_sources WHERE {_is_agent_source_sql()} ORDER BY source"))
        else:
            n, d = 0, _canon_digest_rows([])[1]
    else:
        n, d = 0, _canon_digest_rows([])[1]
    counts["agent_ingest_sources"], digests["agent_ingest_sources"] = n, d
    return counts, digests


_AGENT_INGEST_COLS = ("path", "source_id", "agent", "size", "mtime", "offset", "state", "closed", "observations", "error", "seen_at", "updated_at")
_AGENT_OBS_COLS = ("id", "source", "kind", "observed_at", "entities", "raw_ref", "device_id", "content_hash", "created_at", "ttl_until", "summarized_at", "event_class", "event")
_AGENT_SOURCE_COLS = ("source", "platform", "origin", "state", "permission", "read_enabled", "sync_enabled", "cursor", "last_synced_at", "items_count", "error", "created_at", "updated_at", "deleted_at")


def _agent_file_counts_and_digests(path: Path) -> tuple[dict[str, int], dict[str, str]]:
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        counts: dict[str, int] = {}
        digests: dict[str, str] = {}
        for table, cols, order in (
            ("agent_ingest_files", _AGENT_INGEST_COLS, "path"),
            ("agent_observations", _AGENT_OBS_COLS, "id"),
            ("agent_observation_bodies", ("obs_id", "text"), "obs_id"),
            ("agent_ingest_sources", _AGENT_SOURCE_COLS, "source"),
        ):
            have = set(_table_columns(c, table))
            if not have:
                counts[table], digests[table] = 0, _canon_digest_rows([])[1]
                continue
            cs = [x for x in cols if x in have]
            sel = ", ".join(f'"{x}"' for x in cs)
            n, d = _canon_digest_cursor(c.execute(f'SELECT {sel} FROM "{table}" ORDER BY "{order}"'))
            counts[table], digests[table] = n, d
        return counts, digests
    finally:
        c.close()


def _build_agent_db(pam_conn: sqlite3.Connection, dst_path: Path) -> dict:
    """从 pam.db（尚未删除任何行）构建 agent_sessions.db（DELETE journal，流式分批，校验后才换入）。"""
    tmp = dst_path.with_name(dst_path.name + ".migrating")
    for p in (tmp, Path(str(tmp) + "-journal"), Path(str(tmp) + "-wal"), Path(str(tmp) + "-shm")):
        p.unlink(missing_ok=True)
    counts: dict[str, int] = {}
    digests: dict[str, str] = {}
    T_FILES, T_OBS, T_BODIES, T_SRC = "agent_ingest_files", "agent_observations", "agent_observation_bodies", "agent_ingest_sources"
    out = sqlite3.connect(str(tmp), isolation_level=None)
    try:
        out.execute("PRAGMA journal_mode=DELETE")
        out.execute("PRAGMA synchronous=FULL")
        for stmt in _statements(AGENT_SCHEMA):
            out.execute(stmt)

        tables = _existing_tables(pam_conn)
        pam = sqlite3.connect(str(pam_conn.execute("PRAGMA database_list").fetchone()[2]))
        try:
            # agent_ingest_files
            if "agent_ingest_files" in tables:
                have = set(_table_columns(pam, "agent_ingest_files"))
                cols = [x for x in _AGENT_INGEST_COLS if x in have]
                if cols:
                    sel = ", ".join(f'"{x}"' for x in cols)
                    cur = pam.execute(f'SELECT {sel} FROM agent_ingest_files ORDER BY path')
                    n = 0
                    out.execute("BEGIN")
                    ins = f'INSERT OR IGNORE INTO {T_FILES} ({sel}) VALUES ({",".join("?" for _ in cols)})'
                    while batch := cur.fetchmany(1000):
                        out.executemany(ins, [tuple(r) for r in batch])
                        n += len(batch)
                    out.execute("COMMIT")
                    counts["agent_ingest_files"] = n
                else:
                    counts["agent_ingest_files"] = 0
            else:
                counts["agent_ingest_files"] = 0

            # agent_observations
            obs_have = set(_table_columns(pam, "observations"))
            obs_cols = [x for x in _AGENT_OBS_COLS if x in obs_have]
            if "observations" in tables and obs_cols:
                sel = ", ".join(f'"{x}"' for x in obs_cols)
                defaults = {
                    "entities": "[]", "raw_ref": None, "device_id": None, "ttl_until": None,
                    "summarized_at": None, "event_class": None, "event": None,
                }
                missing = [x for x in _AGENT_OBS_COLS if x not in obs_cols]
                cols = list(obs_cols) + missing
                insert_cols = ", ".join(f'"{x}"' for x in cols)
                marks = ",".join("?" for _ in cols)
                cur = pam.execute(f"SELECT {sel} FROM observations WHERE source GLOB 'agent.*' ORDER BY id")
                n = 0
                out.execute("BEGIN")
                while batch := cur.fetchmany(1000):
                    vals = []
                    for r in batch:
                        row = list(r)
                        row += [defaults.get(x, None) for x in missing]
                        vals.append(tuple(row))
                    out.executemany(f'INSERT OR IGNORE INTO {T_OBS} ({insert_cols}) VALUES ({marks})', vals)
                    n += len(batch)
                out.execute("COMMIT")
                counts["agent_observations"] = n
            else:
                counts["agent_observations"] = 0

            # bodies: observation_bodies or old observations.text
            n = 0
            out.execute("BEGIN")
            if "observation_bodies" in tables and "observations" in tables:
                cur = pam.execute(
                    "SELECT b.obs_id, b.text FROM observation_bodies b JOIN observations o ON o.id=b.obs_id "
                    "WHERE o.source GLOB 'agent.*' ORDER BY b.obs_id")
                while batch := cur.fetchmany(1000):
                    out.executemany(f"INSERT OR IGNORE INTO {T_BODIES}(obs_id, text) VALUES(?,?)", [tuple(r) for r in batch])
                    n += len(batch)
            elif "observations" in tables and "text" in obs_have:
                cur = pam.execute("SELECT id, COALESCE(text,'') FROM observations WHERE source GLOB 'agent.*' ORDER BY id")
                while batch := cur.fetchmany(1000):
                    out.executemany(f"INSERT OR IGNORE INTO {T_BODIES}(obs_id, text) VALUES(?,?)", [tuple(r) for r in batch])
                    n += len(batch)
            out.execute("COMMIT")
            counts["agent_observation_bodies"] = n

            # agent_ingest_sources
            n = 0
            if "ingest_sources" in tables:
                have = set(_table_columns(pam, "ingest_sources"))
                cols = [x for x in _AGENT_SOURCE_COLS if x in have]
                if cols:
                    sel = ", ".join(f'"{x}"' for x in cols)
                    cur = pam.execute(f"SELECT {sel} FROM ingest_sources WHERE source GLOB 'agent.*' ORDER BY source")
                    out.execute("BEGIN")
                    ins = f'INSERT OR IGNORE INTO {T_SRC} ({sel}) VALUES ({",".join("?" for _ in cols)})'
                    while batch := cur.fetchmany(1000):
                        out.executemany(ins, [tuple(r) for r in batch])
                        n += len(batch)
                    out.execute("COMMIT")
            counts["agent_ingest_sources"] = n
            out.execute(f"PRAGMA user_version={AGENT_SCHEMA_VERSION}")
        finally:
            pam.close()
    finally:
        out.close()
    _fsync_file(tmp)
    # verify quick_check and canonical digests against source
    qc = _quick_check(tmp)
    if qc != "ok":
        tmp.unlink(missing_ok=True)
        raise AgentMigrationError(f"agent_sessions.db 迁移副本自检失败：{qc}")
    target_counts, target_digests = _agent_file_counts_and_digests(tmp)
    if target_counts != counts:
        tmp.unlink(missing_ok=True)
        raise AgentMigrationError(f"agent_sessions.db 迁移副本行数不一致：{target_counts} != {counts}")
    return {"tmp": tmp, "counts": counts, "digests": target_digests}


def _copy_whole_table(c: sqlite3.Connection, src: sqlite3.Connection, src_table: str, dst_table: str, cols: list[str], where: str = "", args=()) -> int:
    have = set(_table_columns(src, src_table))
    cs = [x for x in cols if x in have]
    if not cs:
        return 0
    sel = ", ".join(f'"{x}"' for x in cs)
    ins = f'INSERT OR REPLACE INTO "{dst_table}" ({sel}) VALUES ({",".join("?" for _ in cs)})'
    cur = src.execute(f'SELECT {sel} FROM "{src_table}"' + (f" WHERE {where}" if where else ""), tuple(args))
    n = 0
    while batch := cur.fetchmany(2000):
        c.executemany(ins, [tuple(r) for r in batch])
        n += len(batch)
    return n


def _make_pair_backup(data_dir: Path, pam_path: Path, agent_path: Path, from_version: int,
                      counts: dict[str, int], digests: dict[str, str]) -> Path:
    """强制成对备份：容量 / 写 / 校验任一失败 ⇒ PreUpgradeBackupError，原文件保持不动。"""
    from .db import PreUpgradeBackupError

    backups = Path(data_dir) / "backups"
    need = sum(p.stat().st_size for p in (pam_path, Path(str(pam_path) + "-wal"), agent_path, Path(str(agent_path) + "-wal")) if p.exists())
    try:
        backups.mkdir(parents=True, exist_ok=True)
        os.chmod(backups, 0o700)
        free = shutil.disk_usage(backups).free
    except OSError as e:
        raise PreUpgradeBackupError(f"库从版本 {from_version} 升到 3：无法确认备份目录 / 磁盘空间（{e}），已中止升级") from e
    if free < need + BACKUP_MARGIN:
        raise PreUpgradeBackupError(
            f"库从版本 {from_version} 升到 3：磁盘只剩 {free >> 20} MB，不够留迁移前成对副本（要 {(need + BACKUP_MARGIN) >> 20} MB），已中止升级")
    pair = _unique_pair_dir(backups)
    try:
        pair.mkdir(parents=True, exist_ok=False)
        os.chmod(pair, 0o700)
        tmp = pair / "pam.db.part"
        _sqlite_backup(pam_path, tmp)
        if not tmp.is_file() or tmp.stat().st_size == 0:
            raise PreUpgradeBackupError(f"库从版本 {from_version} 升到 3：迁移前 pam.db 副本为空，已中止升级")
        if _quick_check(tmp) != "ok":
            raise PreUpgradeBackupError(f"库从版本 {from_version} 升到 3：迁移前 pam.db 副本校验失败，已中止升级")
        tmp.replace(pair / "pam.db")
        files: dict[str, dict] = {}
        files["pam.db"] = _file_info(pair / "pam.db")
        # 在备份文件本身上重算源数据行数 / 摘要，和调用方传入的源库清单逐项核对（不能只信写入前的源值）
        try:
            bc = sqlite3.connect(f"file:{pair / 'pam.db'}?mode=ro", uri=True)
            try:
                backup_counts, backup_digests = _source_counts_and_digests(bc)
            finally:
                bc.close()
        except sqlite3.DatabaseError as e:
            raise PreUpgradeBackupError(f"库从版本 {from_version} 升到 3：迁移前 pam.db 副本数据清单读不出来（{e}），已中止升级") from e
        if backup_counts != counts or backup_digests != digests:
            raise PreUpgradeBackupError(f"库从版本 {from_version} 升到 3：迁移前 pam.db 副本行数 / 摘要与源库不一致，已中止升级")
        agent_backup: dict | None = None
        if agent_path.exists():
            tmp2 = pair / "agent_sessions.db.part"
            _sqlite_backup(agent_path, tmp2)
            if not tmp2.is_file() or tmp2.stat().st_size == 0:
                raise PreUpgradeBackupError(f"库从版本 {from_version} 升到 3：迁移前 agent_sessions.db 副本为空，已中止升级")
            if _quick_check(tmp2) != "ok":
                raise PreUpgradeBackupError(f"库从版本 {from_version} 升到 3：迁移前 agent_sessions.db 副本校验失败，已中止升级")
            tmp2.replace(pair / "agent_sessions.db")
            files["agent_sessions.db"] = _file_info(pair / "agent_sessions.db")
            try:
                acounts, adigests = _agent_file_counts_and_digests(pair / "agent_sessions.db")
            except sqlite3.DatabaseError as e:
                raise PreUpgradeBackupError(f"库从版本 {from_version} 升到 3：迁移前 agent_sessions.db 副本数据清单读不出来（{e}），已中止升级") from e
            agent_backup = {"counts": acounts, "digests": adigests}
        else:
            absent = pair / "agent_sessions.db.absent"
            absent.write_bytes(b"")
            _fsync_file(absent)
            files["agent_sessions.db.absent"] = _file_info(absent, absent=True)
        # 再核一次文件 sha256（大文件写完落盘后再算，防写入静默损坏）
        for name, info in files.items():
            p = pair / name
            if not p.is_file() or p.stat().st_size != info["size"]:
                raise PreUpgradeBackupError(f"库从版本 {from_version} 升到 3：迁移前成对备份 {name} 校验失败，已中止升级")
            if name.endswith(".db"):
                if info.get("quick_check") != "ok":
                    raise PreUpgradeBackupError(f"库从版本 {from_version} 升到 3：迁移前成对备份 {name} 自检失败，已中止升级")
        manifest = {
            "from_version": int(from_version),
            "to_version": 3,
            "agent_schema_version": AGENT_SCHEMA_VERSION,
            "created_at": int(time.time() * 1000),
            "files": files,
            "counts": {
                **backup_counts,
                "observations": backup_counts.get("agent_observations", 0),
                "observation_bodies": backup_counts.get("agent_observation_bodies", 0),
                "ingest_sources": backup_counts.get("agent_ingest_sources", 0),
            },
            "digests": backup_digests,
            **({"agent_backup": agent_backup} if agent_backup is not None else {}),
        }
        mtmp = pair / "manifest.json.part"
        mtmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        _fsync_file(mtmp)
        mtmp.replace(pair / "manifest.json")
        _fsync_dir(pair)
        # 写完再核一遍 sha256（baseline + 落盘后各算一次，任何不一致都中止升级）
        for name, info in files.items():
            p = pair / name
            h = hashlib.sha256()
            with open(p, "rb") as f:
                while chunk := f.read(1 << 20):
                    h.update(chunk)
            if h.hexdigest() != info["sha256"]:
                raise PreUpgradeBackupError(f"库从版本 {from_version} 升到 3：迁移前成对备份 {name} SHA-256 校验失败，已中止升级")
    except PreUpgradeBackupError:
        oscompat.rmtree(pair, ignore_errors=True)
        _fsync_dir(backups)
        raise
    except (OSError, sqlite3.DatabaseError) as e:
        oscompat.rmtree(pair, ignore_errors=True)
        _fsync_dir(backups)
        raise PreUpgradeBackupError(f"库从版本 {from_version} 升到 3：迁移前成对备份没写成，已中止升级（{e}）") from e
    return pair


def _pair_manifest(pair: Path) -> dict | None:
    try:
        m = json.loads((pair / "manifest.json").read_text(encoding="utf-8"))
        return m if isinstance(m, dict) else None
    except (OSError, ValueError):
        return None


def _verify_pair_dir(pair: Path) -> bool:
    if not pair.is_dir():
        return False
    m = _pair_manifest(pair)
    if not m or not isinstance(m.get("files"), dict):
        return False
    want_counts, want_digests = m.get("counts"), m.get("digests")
    if not isinstance(want_counts, dict) or not isinstance(want_digests, dict):
        return False
    for name, info in m["files"].items():
        p = pair / name
        if not p.is_file() or not isinstance(info, dict):
            return False
        if info.get("size") != p.stat().st_size:
            return False
        if name.endswith(".db"):
            if info.get("quick_check") != "ok" or _quick_check(p) != "ok":
                return False
        h = hashlib.sha256()
        with open(p, "rb") as f:
            while chunk := f.read(1 << 20):
                h.update(chunk)
        if h.hexdigest() != info.get("sha256"):
            return False
    # 备份文件本身必须能复算出 manifest 登记的行数 / 摘要（防 manifest 与备份内容不一致、或被改过的备份）
    try:
        c = sqlite3.connect(f"file:{pair / 'pam.db'}?mode=ro", uri=True)
        try:
            got_counts, got_digests = _source_counts_and_digests(c)
        finally:
            c.close()
    except sqlite3.DatabaseError:
        return False
    for t in AGENT_TABLE_NAMES:
        if int(got_counts.get(t, 0)) != int(want_counts.get(t, 0)):
            return False
        if want_digests.get(t) != got_digests.get(t):
            return False
    if "observations" in want_counts and int(want_counts["observations"]) != int(got_counts.get("agent_observations", 0)):
        return False
    if "observation_bodies" in want_counts and int(want_counts["observation_bodies"]) != int(got_counts.get("agent_observation_bodies", 0)):
        return False
    if "ingest_sources" in want_counts and int(want_counts["ingest_sources"]) != int(got_counts.get("agent_ingest_sources", 0)):
        return False
    if "agent_backup" in m and (pair / "agent_sessions.db").is_file():
        ab = m.get("agent_backup")
        if not isinstance(ab, dict) or not isinstance(ab.get("counts"), dict) or not isinstance(ab.get("digests"), dict):
            return False
        try:
            acounts, adigests = _agent_file_counts_and_digests(pair / "agent_sessions.db")
        except sqlite3.DatabaseError:
            return False
        for t in AGENT_TABLE_NAMES:
            if int(acounts.get(t, 0)) != int(ab["counts"].get(t, 0)):
                return False
            if ab["digests"].get(t) != adigests.get(t):
                return False
    return True


def _latest_pair_dir(data_dir: Path) -> Path | None:
    backups = Path(data_dir) / "backups"
    if not backups.is_dir():
        return None
    dirs = [p for p in backups.glob(MIGRATION_PREFIX + "*") if p.is_dir()]
    return max(dirs, key=lambda p: (p.stat().st_mtime, p.name)) if dirs else None


def _prune_pairs(data_dir: Path) -> None:
    backups = Path(data_dir) / "backups"
    if not backups.is_dir():
        return
    dirs = sorted((p for p in backups.glob(MIGRATION_PREFIX + "*") if p.is_dir()), key=lambda p: (p.stat().st_mtime, p.name))
    for old in dirs[:-PRE_UPGRADE_KEPT]:
        oscompat.rmtree(old, ignore_errors=True)


def _restore_pair_to_dir(pair: Path, data_dir: Path) -> None:
    """把成对备份原子换回数据目录（pam.db + agent_sessions.db / 删除外库），并清掉旁路 WAL/SHM/临时文件。"""
    from .db import PreUpgradeBackupError

    src_pam = pair / "pam.db"
    if not src_pam.is_file():
        raise PreUpgradeBackupError(f"迁移前成对备份缺失 pam.db：{pair}")
    data_dir = Path(data_dir)
    pam = data_dir / "pam.db"
    agent = data_dir / AGENT_DB_NAME
    _sqlite_restore_file(src_pam, pam)
    src_agent = pair / "agent_sessions.db"
    with AgentSessionsDB._init_lock:
        if src_agent.is_file():
            _sqlite_restore_file(src_agent, agent)
        else:
            for p in (agent, Path(str(agent) + "-wal"), Path(str(agent) + "-shm"), Path(str(agent) + "-journal")):
                p.unlink(missing_ok=True)
    for name in (AGENT_DB_NAME + ".migrating", AGENT_DB_NAME + ".rolled-back", "pam.db.rollback", "pam.db.rollback-journal"):
        (data_dir / name).unlink(missing_ok=True)
    for p in data_dir.glob(AGENT_DB_NAME + ".migrating*"):
        p.unlink(missing_ok=True)
    _fsync_dir(data_dir)


def _sqlite_restore_file(src: Path, dst: Path) -> None:
    """用 sqlite backup 把 src 恢复进 dst：dst 已存在时直接 backup 进现有库（由 SQLite 自己处理 WAL/SHM 与事务原子性），
    绝不在替换主库之前删掉仍然活着的 -wal/-shm；dst 不存在时先写 .restore-part 并 fsync，再清旁路文件后原子改名。"""
    dst = Path(dst)
    if dst.exists():
        s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
        try:
            d = sqlite3.connect(str(dst), timeout=30, isolation_level=None)
            try:
                d.execute("PRAGMA busy_timeout=30000")
                s.backup(d)
                try:
                    d.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except sqlite3.DatabaseError:
                    pass
            finally:
                d.close()
        finally:
            s.close()
        _fsync_file(dst)
        # 主库已经由 backup 原子写完并关闭：此时残留的旁路文件不再是活 WAL，清掉避免下次打开回放到旧内容
        for suf in ("-wal", "-shm", "-journal"):
            Path(str(dst) + suf).unlink(missing_ok=True)
        _fsync_dir(dst.parent)
        return
    tmp = dst.with_name(dst.name + ".restore-part")
    tmp.unlink(missing_ok=True)
    _sqlite_backup(src, tmp)
    _fsync_file(tmp)
    # dst 不存在就没有活 WAL 可丢：先清掉可能残留的同名旁路，再原子换上主库
    for suf in ("-wal", "-shm", "-journal"):
        Path(str(dst) + suf).unlink(missing_ok=True)
    tmp.replace(dst)
    _fsync_dir(dst.parent)


def _journal_path(data_dir: Path) -> Path:
    return Path(data_dir) / JOURNAL_NAME


def _write_journal(data_dir: Path, payload: dict) -> None:
    p = _journal_path(data_dir)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    _fsync_file(tmp)
    tmp.replace(p)
    _fsync_dir(p.parent)


def _read_journal(data_dir: Path) -> dict | None:
    try:
        v = json.loads(_journal_path(data_dir).read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else None
    except (OSError, ValueError):
        return None


def _clear_journal(data_dir: Path) -> None:
    _journal_path(data_dir).unlink(missing_ok=True)
    _fsync_dir(Path(data_dir))


def verify_pair(data_dir: Path) -> bool:
    """校验最新一份 migration-v2-v3-* 成对备份（文件存在、大小 / sha256、quick_check）。"""
    pair = _latest_pair_dir(Path(data_dir))
    return bool(pair and _verify_pair_dir(pair))


# ---------------------------------------------------------------- pam.db v3 应用

def _apply_v3_schema(c: sqlite3.Connection) -> None:
    """在 pam.db 的当前事务里应用 v3 schema（保留旧 memory_fts 行、回收 memory_vectors、建新索引）。"""
    from .db import SCHEMA, DB

    # 1) 先把旧 v1 observations.text 无损迁到冷表（仅剩的非 agent 行；agent 行已被删）
    tables = _existing_tables(c)
    if "observations" in tables:
        ocols = set(_table_columns(c, "observations"))
        if "text" in ocols:
            add = {"entities": "TEXT NOT NULL DEFAULT '[]'", "raw_ref": "TEXT", "device_id": "TEXT",
                   "ttl_until": "REAL", "summarized_at": "REAL", "event_class": "TEXT", "event": "TEXT"}
            for col, decl in add.items():
                if col not in ocols:
                    c.execute(f"ALTER TABLE observations ADD COLUMN {col} {decl}")
            if "observation_bodies" not in tables:
                for stmt in DB._statements(SCHEMA):
                    if "observation_bodies" in stmt and stmt.lstrip().startswith("CREATE TABLE"):
                        c.execute(stmt)
                        break
            T_BODIES0, T_OBS0 = "observation_bodies", "observations"
            c.execute(f"INSERT OR IGNORE INTO {T_BODIES0}(obs_id, text) SELECT id, COALESCE(text, '') FROM {T_OBS0}")
            for idx in c.execute("PRAGMA index_list(observations)").fetchall():
                if idx["origin"] != "c":
                    continue
                used = {r["name"] for r in c.execute(f'PRAGMA index_info("{idx["name"]}")')}
                if "text" in used:
                    c.execute(f'DROP INDEX IF EXISTS "{idx["name"]}"')
            c.execute("ALTER TABLE observations DROP COLUMN text")
    # 2) 补 v3 列
    def add_cols(table: str, cols: dict[str, str]) -> None:
        if table not in _existing_tables(c):
            return
        have = set(_table_columns(c, table))
        for col, decl in cols.items():
            if col not in have:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    add_cols("messages", {"session_seq": "INTEGER NOT NULL DEFAULT 0"})
    add_cols("sessions", {"next_message_seq": "INTEGER NOT NULL DEFAULT 1", "settled_turn_seq": "INTEGER NOT NULL DEFAULT 0"})
    add_cols("compactions", {"first_seq": "INTEGER", "last_seq": "INTEGER"})
    # 3) old memory_fts 行保留；重建为 5 列 schema（新表 DDL 来自 DB.SCHEMA，只在这里出现一次）
    T_FTS, T_VEC = "memory_fts", "memory_vectors"
    have_tables = _existing_tables(c)
    keep: list = []
    recreate_fts = False
    if "memory_fts" in have_tables:
        old_cols = _table_columns(c, "memory_fts")
        if tuple(old_cols) != MEMORY_FTS_COLS:
            if old_cols:
                sel = [x if x in old_cols else "''" for x in ("ref", "kind", "text")]
                keep = c.execute(f"SELECT {', '.join(sel)} FROM {T_FTS}").fetchall()
            c.execute(f"DROP TABLE IF EXISTS {T_FTS}")
            recreate_fts = True
    else:
        recreate_fts = True
    c.execute(f"DROP TABLE IF EXISTS {T_VEC}")
    # 4) 其余 SCHEMA 建表 / 索引
    # agent-only 索引 v3 起只在 agent_sessions.db 上；旧 pam.db 的 observations 上建过的三条必须显式删掉
    # （旧 SCHEMA 在本版本已经去掉它们，但升级到 v3 的库里可能还留着）。
    for idx in ("ix_observations_agent_kind", "ix_observations_agent_sid", "ix_observations_transcript"):
        c.execute(f"DROP INDEX IF EXISTS {idx}")
    for stmt in DB._statements(SCHEMA):
        c.execute(stmt)
    if recreate_fts and keep:
        c.executemany(f"INSERT INTO {T_FTS}(ref, kind, text, topic, bigrams) VALUES(?,?,?,?,?)",
                      [(r[0], r[1], r[2], "", "") for r in keep])
    # 5) 回填 session_seq：每个 session 按 (created_at, rowid) 唯一排序（重复 created_at 用 rowid 破平）
    T_MSG, T_SES, T_CMP = "messages", "sessions", "compactions"
    if T_MSG in _existing_tables(c) and "session_seq" in set(_table_columns(c, T_MSG)):
        c.execute(
            f"UPDATE {T_MSG} SET session_seq = ("
            " SELECT rn FROM ("
            f"  SELECT rowid AS rid, ROW_NUMBER() OVER (PARTITION BY session_id ORDER BY created_at, rowid) AS rn FROM {T_MSG}"
            f" ) t WHERE t.rid = {T_MSG}.rowid)")
    if T_SES in _existing_tables(c) and "next_message_seq" in set(_table_columns(c, T_SES)):
        c.execute(
            f"UPDATE {T_SES} SET "
            f" next_message_seq = COALESCE((SELECT MAX(session_seq) FROM {T_MSG} WHERE session_id={T_SES}.session_id), 0) + 1,"
            f" settled_turn_seq = COALESCE((SELECT MAX(session_seq) FROM {T_MSG} WHERE session_id={T_SES}.session_id), 0)")
    if T_CMP in _existing_tables(c) and "first_seq" in set(_table_columns(c, T_CMP)):
        c.execute(
            f"UPDATE {T_CMP} SET first_seq = COALESCE(first_seq, (SELECT session_seq FROM {T_MSG} WHERE message_id={T_CMP}.first_message_id))")
        c.execute(
            f"UPDATE {T_CMP} SET last_seq = COALESCE(last_seq, (SELECT session_seq FROM {T_MSG} WHERE message_id={T_CMP}.last_message_id))")
    c.execute("PRAGMA user_version=3")


def _verify_agent_db_file(agent_path: Path, journal: dict) -> tuple[bool, str]:
    if not agent_path.is_file():
        return False, "agent_sessions.db missing"
    try:
        if _quick_check(agent_path) != "ok":
            return False, "agent_sessions.db quick_check failed"
        counts, digests = _agent_file_counts_and_digests(agent_path)
    except sqlite3.DatabaseError as e:
        return False, str(e)
    want_counts = journal.get("counts") or {}
    want_digests = journal.get("digests") or {}
    for t in AGENT_TABLE_NAMES:
        if int(counts.get(t, 0)) != int(want_counts.get(t, 0)):
            return False, f"agent_sessions.db count mismatch {t}"
        if want_digests.get(t) and digests.get(t) != want_digests.get(t):
            return False, f"agent_sessions.db digest mismatch {t}"
    return True, "ok"


def _apply_pam_transaction(pam_path: Path, agent_path: Path, journal: dict) -> dict[str, int]:
    c = sqlite3.connect(str(pam_path), isolation_level=None, timeout=30)
    c.row_factory = sqlite3.Row
    deleted: dict[str, int] = {}
    try:
        c.execute("BEGIN IMMEDIATE")
        ok, why = _verify_agent_db_file(agent_path, journal)
        if not ok:
            raise AgentMigrationError(f"应用迁移前复核 agent_sessions.db 失败：{why}")
        # 提交删除前再核对当前 pam.db 的源数据清单，防止构建外库之后源库又变了而被静默删掉没搬走的行
        src_counts, src_digests = _source_counts_and_digests(c)
        want_counts = {k: int(v) for k, v in (journal.get("counts") or {}).items() if k in AGENT_TABLE_NAMES}
        want_digests = {k: v for k, v in (journal.get("digests") or {}).items() if k in AGENT_TABLE_NAMES}
        for t in AGENT_TABLE_NAMES:
            if want_counts and int(src_counts.get(t, 0)) != want_counts.get(t, 0):
                raise AgentMigrationError(f"提交迁移前复核 pam.db 源行数不一致：{t} {src_counts.get(t)} != {want_counts.get(t)}")
            if want_digests.get(t) and src_digests.get(t) != want_digests.get(t):
                raise AgentMigrationError(f"提交迁移前复核 pam.db 源摘要不一致：{t}")
        # 旧库里残留的僵尸触发器（引用的表已被删）会在 UPDATE messages 等 DML 准备阶段报 no such table；
        # 本事务里临时摘掉，应用完 v3 后恢复它们，交给 DB._migrate 的 _drop_stale_triggers 按既有口径记录并删除。
        from .db import _trigger_targets
        tables_all = _existing_tables(c)
        stale_triggers: list[tuple[str, str]] = []
        for name, sql in c.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger'").fetchall():
            if any(t not in tables_all for t in _trigger_targets(sql)):
                stale_triggers.append((name, sql))
                c.execute(f'DROP TRIGGER IF EXISTS "{name}"')
        tables = _existing_tables(c)
        # 记录删除前计数用于结果
        T_OBS1, T_BODIES1, T_SRC1, T_FILES1 = "observations", "observation_bodies", "ingest_sources", "agent_ingest_files"
        if T_OBS1 in tables:
            n_obs = c.execute(f"SELECT COUNT(*) FROM {T_OBS1} WHERE source GLOB 'agent.*'").fetchone()[0]
            if T_BODIES1 in tables:
                n_bodies = c.execute(f"SELECT COUNT(*) FROM {T_BODIES1} WHERE obs_id IN (SELECT id FROM {T_OBS1} WHERE source GLOB 'agent.*')").fetchone()[0]
                c.execute(f"DELETE FROM {T_BODIES1} WHERE obs_id IN (SELECT id FROM {T_OBS1} WHERE source GLOB 'agent.*')")
                deleted["observation_bodies"] = int(n_bodies)
            c.execute(f"DELETE FROM {T_OBS1} WHERE source GLOB 'agent.*'")
            deleted["observations"] = int(n_obs)
        if T_SRC1 in tables:
            n_src = c.execute(f"SELECT COUNT(*) FROM {T_SRC1} WHERE source GLOB 'agent.*'").fetchone()[0]
            c.execute(f"DELETE FROM {T_SRC1} WHERE source GLOB 'agent.*'")
            deleted["ingest_sources"] = int(n_src)
        if T_FILES1 in tables:
            n_files = c.execute(f"SELECT COUNT(*) FROM {T_FILES1}").fetchone()[0]
            c.execute(f"DROP TABLE IF EXISTS {T_FILES1}")
            deleted["agent_ingest_files"] = int(n_files)
        # 删除行数必须与迁移清单逐项相符；少删 / 多删都说明现库和 journal 不是同一份数据，整笔回滚
        expected = {
            "observations": int(want_counts.get("agent_observations", src_counts.get("agent_observations", 0))),
            "ingest_sources": int(want_counts.get("agent_ingest_sources", src_counts.get("agent_ingest_sources", 0))),
            "agent_ingest_files": int(want_counts.get("agent_ingest_files", src_counts.get("agent_ingest_files", 0))),
        }
        if "observation_bodies" in deleted:
            expected["observation_bodies"] = int(want_counts.get("agent_observation_bodies", src_counts.get("agent_observation_bodies", 0)))
        for key, got in deleted.items():
            if key in expected and int(got) != expected[key]:
                raise AgentMigrationError(f"迁移删除行数与清单不一致：{key} 删了 {got}，清单是 {expected[key]}")
        _apply_v3_schema(c)
        for name, sql in stale_triggers:
            try:
                c.execute(sql)
            except sqlite3.DatabaseError:
                log.warning("迁移后重建旧触发器 %s 失败（交给后续升级步骤处理）", name)
        c.execute("COMMIT")
        return deleted
    except BaseException:
        if c.in_transaction:
            c.execute("ROLLBACK")
        raise
    finally:
        c.close()


def _restore_legacy_pre_if_needed(data_dir: Path, legacy_pre: Path | None, found: int) -> Path | None:
    """给 user_version < 2 的旧库留一份 pre-upgrade-v<found>-*.db（兼容既有测试 / 旧流程）。"""
    if legacy_pre is not None:
        return legacy_pre
    if found >= 2:
        return None
    pam = Path(data_dir) / "pam.db"
    backups = Path(data_dir) / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    dst = backups / f"pre-upgrade-v{found}-{time.strftime('%Y%m%d-%H%M%S')}.db"
    tmp = dst.with_suffix(".part")
    try:
        _sqlite_backup(pam, tmp)
        if _quick_check(tmp) != "ok":
            raise RuntimeError("pre-upgrade copy quick_check failed")
        tmp.replace(dst)
    except BaseException as e:
        tmp.unlink(missing_ok=True)
        from .db import PreUpgradeBackupError
        raise PreUpgradeBackupError(f"库从版本 {found} 升到 3：升级前副本校验失败（{e}），已中止升级") from e
    for old in sorted(backups.glob("pre-upgrade-v*.db"), key=lambda x: x.stat().st_mtime)[:-PRE_UPGRADE_KEPT]:
        old.unlink(missing_ok=True)
    return dst


def migrate(data_dir: Path, *, legacy_pre: Path | None = None) -> dict:
    """一次性把所有 agent.* 行与 agent_ingest_files 搬进 agent_sessions.db，并把 pam.db 升到 v3。
    幂等；带 journal / 成对备份 / 失败原子回滚；pam v3 已提交但 agent 缺失时 fail closed 不造空库。"""
    from .db import PreUpgradeBackupError

    data_dir = Path(data_dir)
    pam_path = data_dir / "pam.db"
    agent_path = data_dir / AGENT_DB_NAME
    if not pam_path.exists():
        return {"skipped": True, "reason": "no_pam_db"}
    # 先读版本（避免在只读场景碰写锁）
    probe = sqlite3.connect(str(pam_path), timeout=30)
    try:
        found = int(probe.execute("PRAGMA user_version").fetchone()[0])
        has_sessions = bool(probe.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone())
    finally:
        probe.close()
    if found >= 3:
        j = _read_journal(data_dir)
        if j:
            state = str(j.get("state") or "")
            pair = Path(j.get("pair") or "") if j.get("pair") else None
            def _pam_v3_clean() -> bool:
                c = sqlite3.connect(str(pam_path), timeout=30)
                try:
                    if int(c.execute("PRAGMA user_version").fetchone()[0]) != 3:
                        return False
                    have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if "agent_ingest_files" in have:
                        return False
                    if "observations" in have and c.execute("SELECT 1 FROM observations WHERE source GLOB 'agent.*' LIMIT 1").fetchone():
                        return False
                    if "ingest_sources" in have and c.execute("SELECT 1 FROM ingest_sources WHERE source GLOB 'agent.*' LIMIT 1").fetchone():
                        return False
                    if "memory_fts" in have:
                        cols = tuple(_table_columns(c, "memory_fts"))
                        if cols != MEMORY_FTS_COLS:
                            return False
                    return True
                finally:
                    c.close()
            if state in ("preparing", "agent_ready", "pam_committed", "done"):
                if j.get("counts") or j.get("digests"):
                    ok_agent, why = _verify_agent_db_file(agent_path, j)
                else:
                    ok_agent, why = agent_path.is_file(), "agent_sessions.db missing"
                pair_ok = (not pair) or _verify_pair_dir(pair)
                if ok_agent and _pam_v3_clean() and pair_ok:
                    _write_journal(data_dir, {**j, "state": "done"})
                    _clear_journal(data_dir)
                    if state in ("preparing", "agent_ready"):
                        _prune_pairs(data_dir)
                        recovered = "agent_ready_committed" if state == "agent_ready" else "finalized"
                        return {"from_version": j.get("from_version"), "to_version": 3, "counts": j.get("counts") or {},
                                "digests": j.get("digests") or {}, "pair": str(j.get("pair") or ""), "recovered": recovered}
                    return {"skipped": True, "from_version": j.get("from_version"), "to_version": 3,
                            "pair": str(pair) if pair else None, "recovered": "finalized"}
                if pair and _verify_pair_dir(pair):
                    if not ok_agent or state in ("preparing", "agent_ready"):
                        # agent 缺失 / 校验失败，或 agent_ready 阶段但 pam v3 状态不干净：回滚成对快照，绝不留下半拆状态
                        _restore_pair_to_dir(pair, data_dir)
                        _clear_journal(data_dir)
                        raise AgentMigrationError(f"pam.db 已是 v3 但恢复复核失败（{why if not ok_agent else 'pam v3 状态不一致'}），已恢复成对迁移前快照")
                    _restore_pair_to_dir(pair, data_dir)
                    _clear_journal(data_dir)
                    raise AgentMigrationError(f"pam.db 已是 v3 但迁移校验失败：{why}")
                raise AgentMigrationError(f"pam.db 已是 v3 但迁移校验失败：{why}")
        # 无 journal / v3 已正常
        if not agent_path.is_file():
            # 不创建空 agent 库；有迁移快照则恢复并报错
            pair = Path(j["pair"]) if j and j.get("pair") and _verify_pair_dir(Path(j["pair"])) else _latest_pair_dir(data_dir)
            if pair and _verify_pair_dir(pair):
                _restore_pair_to_dir(pair, data_dir)
                _clear_journal(data_dir)
                raise AgentMigrationError("pam.db v3 缺少 agent_sessions.db，已恢复成对迁移前快照")
            raise AgentMigrationError("pam.db v3 缺少 agent_sessions.db，且没有可恢复的迁移前成对快照")
        return {"skipped": True, "from_version": found, "to_version": 3, "agent_schema_version": AGENT_SCHEMA_VERSION}
    if not has_sessions:
        # 空文件 / 没有业务表：不属于既有用户库升级（fresh DB 由 DB.__init__ 的 SCHEMA 建）
        return {"skipped": True, "reason": "no_sessions_table", "from_version": found}

    # v0 / v1 / v2 升级到 v3
    j = _read_journal(data_dir)
    pair: Path | None = None
    counts: dict[str, int] = {}
    digests: dict[str, str] = {}
    if j and j.get("state") in ("preparing", "agent_ready") and j.get("pair"):
        cand = Path(j["pair"])
        if _verify_pair_dir(cand):
            pair = cand
            counts = dict(j.get("counts") or {})
            digests = dict(j.get("digests") or {})
    if pair is None:
        if found < 2:
            _restore_legacy_pre_if_needed(data_dir, legacy_pre, found)
        # 读取源库（用只读连接算 digest；不写）
        probe = sqlite3.connect(str(pam_path), timeout=30)
        try:
            counts, digests = _source_counts_and_digests(probe)
        finally:
            probe.close()
        try:
            pair = _make_pair_backup(data_dir, pam_path, agent_path, found, counts, digests)
        except BaseException:
            # 备份失败：原文件未动；清理可能残留的 journal
            _clear_journal(data_dir)
            raise
        _write_journal(data_dir, {
            "state": "preparing", "from_version": int(found), "to_version": 3,
            "agent_schema_version": AGENT_SCHEMA_VERSION, "pair": str(pair),
            "counts": counts, "digests": digests,
            "started_at": int(time.time() * 1000),
        })
    else:
        # 恢复路径：确保旧库 legacy pre 也有（如果适用）
        if found < 2:
            _restore_legacy_pre_if_needed(data_dir, legacy_pre, found)

    # 构建外库（若 journal=agent_ready 且现有 agent_sessions.db 校验通过则重用）
    reused_agent = False
    if j and j.get("state") == "agent_ready" and agent_path.is_file():
        # 重用已有外库前，先重新核对当前 pam.db 源数据清单与 journal 一致（防止构建之后源库又变了却被静默删掉）
        probe_src = sqlite3.connect(str(pam_path), timeout=30)
        try:
            cur_counts, cur_digests = _source_counts_and_digests(probe_src)
        finally:
            probe_src.close()
        if cur_counts != counts or cur_digests != digests:
            _clear_journal(data_dir)
            raise AgentMigrationError("pam.db 源数据在构建 agent_sessions.db 后发生变化，已中止升级")
        ok, _why = _verify_agent_db_file(agent_path, {"counts": counts, "digests": digests})
        if ok:
            reused_agent = True
    if not reused_agent:
        probe = sqlite3.connect(str(pam_path), timeout=30)
        try:
            built = _build_agent_db(probe, agent_path)
        except BaseException:
            # 构建失败：还没碰 pam / 现役 agent，删除临时文件，保留原样并抛错
            for p in (agent_path.with_name(agent_path.name + ".migrating"),):
                p.unlink(missing_ok=True)
            _clear_journal(data_dir)
            raise
        finally:
            probe.close()
        tmp = built["tmp"]
        # 再核对源 digest（防构建期间源变化 / 旧 observations.text 分支）
        probe2 = sqlite3.connect(str(pam_path), timeout=30)
        try:
            src_counts, src_digests = _source_counts_and_digests(probe2)
        finally:
            probe2.close()
        if src_counts != built["counts"] or {k: built["digests"].get(k) for k in built["counts"]} != src_digests:
            tmp.unlink(missing_ok=True)
            _clear_journal(data_dir)
            raise AgentMigrationError("agent_sessions.db 迁移副本与 pam.db 源数据摘要不一致，已中止升级")
        counts = built["counts"]
        digests = built["digests"]
        # 原子换入
        try:
            # 换入新外库时先清掉可能残留的旧旁路文件，避免旧 WAL 回放到新库上；初始化锁覆盖并发打开
            with AgentSessionsDB._init_lock:
                for suf in ("-wal", "-shm", "-journal"):
                    Path(str(agent_path) + suf).unlink(missing_ok=True)
                os.replace(tmp, agent_path)
                for suf in ("-wal", "-shm", "-journal"):
                    Path(str(agent_path) + suf).unlink(missing_ok=True)
                _fsync_dir(data_dir)
        except OSError:
            tmp.unlink(missing_ok=True)
            _clear_journal(data_dir)
            raise
    journal = _read_journal(data_dir) or {"from_version": int(found), "pair": str(pair)}
    journal.update({"state": "agent_ready", "counts": counts, "digests": digests, "pair": str(pair)})
    _write_journal(data_dir, journal)

    # 应用 pam.db v3（单事务）
    try:
        deleted = _apply_pam_transaction(pam_path, agent_path, journal)
    except BaseException as e:
        with best_effort("迁移失败后恢复成对快照也失败时保留原始迁移异常，不让清理错误覆盖它", log):
            _restore_pair_to_dir(pair, data_dir)
            _clear_journal(data_dir)
        raise e
    _write_journal(data_dir, {**journal, "state": "pam_committed", "deleted": deleted})
    # 提交后复核：pam v3 + agent 校验通过才算完成
    try:
        c2 = sqlite3.connect(str(pam_path), timeout=30)
        try:
            v = int(c2.execute("PRAGMA user_version").fetchone()[0])
            if v != 3:
                raise AgentMigrationError(f"pam.db 升级后 user_version={v}，应为 3")
            if _quick_check(pam_path) != "ok":
                raise AgentMigrationError("pam.db 升级后 quick_check 失败")
        finally:
            c2.close()
        ok, why = _verify_agent_db_file(agent_path, journal)
        if not ok:
            raise AgentMigrationError(f"agent_sessions.db 升级后校验失败：{why}")
    except BaseException:
        with best_effort("迁移后复核失败且恢复成对快照也失败时保留原始异常，不让清理错误覆盖它", log):
            _restore_pair_to_dir(pair, data_dir)
            _clear_journal(data_dir)
        raise
    _write_journal(data_dir, {**journal, "state": "done", "deleted": deleted})
    _clear_journal(data_dir)
    _prune_pairs(data_dir)
    return {"from_version": int(found), "to_version": 3, "agent_schema_version": AGENT_SCHEMA_VERSION,
            "counts": counts, "digests": digests, "pair": str(pair), "deleted": deleted}


# ---------------------------------------------------------------- 回滚

def _create_tbl(c: sqlite3.Connection, table: str, body: str) -> None:
    if table not in _existing_tables(c):
        c.execute(f'CREATE TABLE "{table}" ({body})')


def _reverse_merge(pam_path: Path, agent_path: Path) -> Path:
    """构建 v2 兼容的 pam.db.rollback：把当前 agent 库最新行并回 observations/bodies/sources/agent_ingest_files。"""
    rollback = pam_path.with_name("pam.db.rollback")
    for p in (rollback, Path(str(rollback) + "-journal"), Path(str(rollback) + "-wal"), Path(str(rollback) + "-shm")):
        p.unlink(missing_ok=True)
    _sqlite_backup(pam_path, rollback)
    c = sqlite3.connect(str(rollback), isolation_level=None)
    try:
        c.execute("BEGIN IMMEDIATE")
        # 确保目标旧表存在
        _create_tbl(c, "agent_ingest_files", """path TEXT PRIMARY KEY, source_id TEXT NOT NULL, agent TEXT NOT NULL,
          size INTEGER NOT NULL DEFAULT 0, mtime REAL NOT NULL DEFAULT 0,
          offset INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT '{}',
          closed INTEGER NOT NULL DEFAULT 0, observations INTEGER NOT NULL DEFAULT 0,
          error TEXT, seen_at REAL NOT NULL, updated_at REAL NOT NULL""")
        # 旧索引
        c.execute("CREATE INDEX IF NOT EXISTS ix_agent_ingest_files_src ON agent_ingest_files(source_id, mtime)")
        a = sqlite3.connect(f"file:{agent_path}?mode=ro", uri=True)
        a.row_factory = sqlite3.Row
        try:
            counts = {}
            counts["agent_ingest_files"] = _copy_whole_table(c, a, "agent_ingest_files", "agent_ingest_files", list(_AGENT_INGEST_COLS))
            _create_tbl(c, "observations", """id TEXT PRIMARY KEY, source TEXT NOT NULL, kind TEXT NOT NULL, observed_at REAL NOT NULL,
              entities TEXT NOT NULL DEFAULT '[]', raw_ref TEXT, device_id TEXT, content_hash TEXT NOT NULL UNIQUE,
              created_at REAL NOT NULL, ttl_until REAL, summarized_at REAL, event_class TEXT, event TEXT""")
            c.execute("CREATE INDEX IF NOT EXISTS ix_observations_source ON observations(source, observed_at)")
            c.execute("CREATE INDEX IF NOT EXISTS ix_observations_tally ON observations(source, device_id, summarized_at, observed_at)")
            c.execute("CREATE INDEX IF NOT EXISTS ix_observations_pending ON observations(summarized_at)")
            c.execute("CREATE INDEX IF NOT EXISTS ix_observations_ttl ON observations(ttl_until)")
            c.execute("CREATE INDEX IF NOT EXISTS ix_observations_created ON observations(created_at)")
            counts["agent_observations"] = _copy_whole_table(c, a, "agent_observations", "observations", list(_AGENT_OBS_COLS))
            _create_tbl(c, "observation_bodies", "obs_id TEXT PRIMARY KEY, text TEXT NOT NULL")
            counts["agent_observation_bodies"] = _copy_whole_table(c, a, "agent_observation_bodies", "observation_bodies", ["obs_id", "text"])
            _create_tbl(c, "ingest_sources", """source TEXT PRIMARY KEY, platform TEXT NOT NULL, origin TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'idle',
              permission TEXT NOT NULL DEFAULT 'not_required', read_enabled INTEGER NOT NULL DEFAULT 1, sync_enabled INTEGER NOT NULL DEFAULT 1,
              cursor TEXT, last_synced_at REAL, items_count INTEGER NOT NULL DEFAULT 0, error TEXT,
              created_at REAL NOT NULL, updated_at REAL NOT NULL, deleted_at REAL""")
            counts["agent_ingest_sources"] = _copy_whole_table(c, a, "agent_ingest_sources", "ingest_sources", list(_AGENT_SOURCE_COLS))
        finally:
            a.close()
        # 校验合并结果：agent 库的行数须全部进入 rollback 表（至少覆盖 agent 行）
        ac = sqlite3.connect(f"file:{agent_path}?mode=ro", uri=True)
        try:
            now_counts, _ = _agent_file_counts_and_digests(agent_path)
        finally:
            ac.close()
        for t in AGENT_TABLE_NAMES:
            if int(counts.get(t, 0)) != int(now_counts.get(t, 0)):
                raise AgentMigrationError(f"反向合并行数不一致：{t} {counts.get(t)} != {now_counts.get(t)}")
        # 降到 v2 schema：尽量去掉 v3 新列 / 索引，memory_fts 还原 3 列（保留行）
        c.execute("DROP INDEX IF EXISTS ix_messages_session_seq")
        c.execute("DROP INDEX IF EXISTS ix_messages_active_seq")
        for table, cols in (("messages", ("session_seq",)), ("sessions", ("next_message_seq", "settled_turn_seq")),
                            ("compactions", ("first_seq", "last_seq"))):
            have = set(_table_columns(c, table))
            for col in cols:
                if col in have:
                    try:
                        c.execute(f'ALTER TABLE "{table}" DROP COLUMN "{col}"')
                    except sqlite3.DatabaseError:
                        pass
        tables = _existing_tables(c)
        # 去掉 agent-only 索引（它们在旧库上由旧 SCHEMA 再建；留着无妨，但保持 v2 干净）
        if "observations" in tables:
            for idx in ("ix_observations_agent_kind", "ix_observations_agent_sid", "ix_observations_transcript"):
                c.execute(f"DROP INDEX IF EXISTS {idx}")
        T_FTS2 = "memory_fts"
        if T_FTS2 in tables:
            cols = _table_columns(c, T_FTS2)
            if tuple(cols) != ("ref", "kind", "text"):
                rows = c.execute(f"SELECT ref, kind, text FROM {T_FTS2}").fetchall()
                c.execute(f"DROP TABLE IF EXISTS {T_FTS2}")
                c.execute(f"CREATE VIRTUAL TABLE {T_FTS2} USING fts5(ref, kind, text, tokenize='trigram')")
                if rows:
                    c.executemany(f"INSERT INTO {T_FTS2}(ref,kind,text) VALUES(?,?,?)", rows)
        c.execute("PRAGMA user_version=2")
        c.execute("COMMIT")
        if _quick_check(rollback) != "ok":
            raise AgentMigrationError("回滚副本 quick_check 失败")
        return rollback
    except BaseException:
        if c.in_transaction:
            c.execute("ROLLBACK")
        rollback.unlink(missing_ok=True)
        raise
    finally:
        c.close()


def rollback(data_dir: Path, *, mode: str = "reverse") -> dict:
    """把拆库迁回 v2：mode='reverse' 先把 agent 库最新行并回 pam.db（失败自动退回 snapshot），
    mode='snapshot' 直接用最新成对迁移前快照恢复。成功返回 {mode, from_version, to_version, counts?}。"""
    if mode not in ("reverse", "snapshot"):
        raise ValueError("mode 只能是 reverse 或 snapshot")
    data_dir = Path(data_dir)
    pam_path = data_dir / "pam.db"
    agent_path = data_dir / AGENT_DB_NAME
    if mode == "reverse":
        try:
            if not pam_path.is_file() or not agent_path.is_file():
                raise AgentMigrationError("缺少 pam.db 或 agent_sessions.db，无法反向合并")
            rollback = _reverse_merge(pam_path, agent_path)
            # 校验后原子换回：agent 库挪到 rolled-back-*
            stamp = time.strftime("%Y%m%d-%H%M%S")
            aside = data_dir / f"{AGENT_DB_NAME}.rolled-back-{stamp}"
            n = 1
            while aside.exists():
                aside = data_dir / f"{AGENT_DB_NAME}.rolled-back-{stamp}-{n}"
                n += 1
            _sqlite_restore_file(rollback, pam_path)
            rollback.unlink(missing_ok=True)
            if agent_path.exists():
                for suf in ("-wal", "-shm"):
                    side = Path(str(agent_path) + suf)
                    if side.exists():
                        side.unlink(missing_ok=True)
                agent_path.replace(aside) if not aside.exists() else None
            _clear_journal(data_dir)
            _fsync_dir(data_dir)
            return {"mode": "reverse", "from_version": 3, "to_version": 2, "agent_moved_to": str(aside) if aside.exists() else None}
        except (sqlite3.DatabaseError, OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError) as e:
            log.warning("反向回滚失败（%s），改用成对快照恢复", e)
            mode = "snapshot"
    # snapshot
    pair = _latest_pair_dir(data_dir)
    if pair is None:
        j = _read_journal(data_dir)
        if j and j.get("pair") and Path(j["pair"]).is_dir():
            pair = Path(j["pair"])
    if pair is None or not _verify_pair_dir(pair):
        raise AgentMigrationError("没有通过校验的 migration-v2-v3-* 成对迁移前快照，无法回滚")
    _restore_pair_to_dir(pair, data_dir)
    _clear_journal(data_dir)
    return {"mode": "snapshot", "from_version": 3, "to_version": 2, "pair": str(pair)}




def clear_world(app: Any) -> None:
    """评测 reset_case(clear_world=True) / 测试辅助：清空 agent_sessions.db 里的观察与正文（逻辑 observations / observation_bodies 的外库副本）。"""
    adb = getattr(app, "agent_db", None)
    if adb is None:
        return
    t_obs, t_bodies = "agent_observations", "agent_observation_bodies"
    try:
        with adb.write() as ac:
            ac.execute(f"DELETE FROM {t_obs}")
            ac.execute(f"DELETE FROM {t_bodies}")
    except sqlite3.OperationalError as e:
        if "no such table" not in str(e).lower():
            raise


def seed_world(app: Any, path: Path, cutoff: float, as_of: float) -> dict[str, int]:
    """test.world_seed：把快照里的 agent.* 观察 / 正文灌进 agent_sessions.db（兼容单库快照 observations 或新快照 agent_* 表）。"""
    adb = getattr(app, "agent_db", None)
    if adb is None or not adb.path.exists():
        return {}
    t_obs, t_bodies = "agent_observations", "agent_observation_bodies"
    counts: dict[str, int] = {}
    with adb.exclusive() as ac:
        try:
            ac.execute("ATTACH DATABASE ? AS world", (str(path),))
        except sqlite3.DatabaseError:
            return {}
        try:
            world_tables = {r[0] for r in ac.execute("SELECT name FROM world.sqlite_master WHERE type='table'")}
            local_obs = [r[1] for r in ac.execute(f"PRAGMA main.table_info({t_obs})")]
            with adb.write():
                if t_obs in world_tables:
                    wcols = {r[1] for r in ac.execute(f"PRAGMA world.table_info({t_obs})")}
                    cols = [c for c in local_obs if c in wcols]
                    if cols:
                        cl = ",".join(f'"{c}"' for c in cols)
                        cur = ac.execute(f'INSERT OR IGNORE INTO main.{t_obs}({cl}) SELECT {cl} FROM world.{t_obs}')
                        counts["observations"] = cur.rowcount or 0
                elif "observations" in world_tables:
                    wcols = {r[1] for r in ac.execute("PRAGMA world.table_info(observations)")}
                    cols = [c for c in local_obs if c in wcols]
                    if cols and "source" in cols:
                        cl = ",".join(f'"{c}"' for c in cols)
                        where = ["source GLOB 'agent.*'"]
                        args: list = []
                        for col in ("created_at",):
                            if col in cols:
                                where.append(f'("{col}" IS NULL OR "{col}" <= ?)')
                                args.append(as_of)
                        if "observed_at" in cols:
                            planned = (" OR source IN ('android.calendar','ios.calendar','android.alarms','ios.reminders')"
                                       if {"source", "created_at"} <= set(cols) else "")
                            where.append(f'("observed_at" <= ?{planned})')
                            args.append(as_of)
                            where.append('"observed_at" > ?')
                            args.append(cutoff)
                        cur = ac.execute(f'INSERT OR IGNORE INTO main.{t_obs}({cl}) SELECT {cl} FROM world.observations WHERE ' + " AND ".join(where), args)
                        counts["observations"] = cur.rowcount or 0
                if t_bodies in world_tables:
                    cur = ac.execute(f"INSERT OR IGNORE INTO main.{t_bodies}(obs_id,text) SELECT b.obs_id,b.text FROM world.{t_bodies} b JOIN main.{t_obs} m ON m.id=b.obs_id")
                    counts["observation_bodies"] = cur.rowcount or 0
                elif "observation_bodies" in world_tables and "observations" in world_tables:
                    wcols = {r[1] for r in ac.execute("PRAGMA world.table_info(observations)")}
                    if "source" in wcols:
                        cur = ac.execute(f"INSERT OR IGNORE INTO main.{t_bodies}(obs_id,text) SELECT b.obs_id,b.text FROM world.observation_bodies b JOIN world.observations o ON o.id=b.obs_id WHERE o.source GLOB 'agent.*' AND b.obs_id IN (SELECT id FROM main.{t_obs})")
                        counts["observation_bodies"] = cur.rowcount or 0
        finally:
            try:
                ac.execute("DETACH DATABASE world")
            except sqlite3.DatabaseError:
                pass
    return counts


__all__ = ["AGENT_SCHEMA_VERSION", "AGENT_SCHEMA", "AGENT_TABLE_NAMES", "AgentSessionsDB",
           "AgentSchemaTooNew", "AgentMigrationError", "migrate", "rollback", "verify_pair",
           "clear_world", "seed_world"]
