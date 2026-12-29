# agent_sessions.db（v2->v3 拆库，W3-T1）：其他 AI 工具会话的观察 / 正文 / 来源水位 / 文件水位独立成库（user_version=1）。
# 同时负责 pam.db v2 -> v3 的一次性无损迁移：强制成对备份（pam.db + agent_sessions.db 或 .absent + manifest）、
# 构建并校验外库、在 pam.db 单笔事务里删除已搬走的行并应用 v3 schema / 回填、原子换入；任何失败都恢复成对快照并中止。
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import shutil
import sqlite3
import stat
import threading
import time
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from .db import (
    _DBShared,
    _DB_LOCK_RANK_AGENT_SESSIONS,
    _dual_db_check_acquire,
    _dual_db_mark_acquired,
    _dual_db_mark_released,
)
from ..base.outcome import best_effort
from ..base import oscompat

log = logging.getLogger("pam.agent_sessions")

AGENT_SCHEMA_VERSION = 1
AGENT_DB_NAME = "agent_sessions.db"
JOURNAL_NAME = "agent_sessions.migration.json"
RESTORE_INTENT = "agent_sessions.restore.json"
_DB_SUFFIXES = ("", "-wal", "-shm", "-journal")
_INIT_LOCK = threading.RLock()
_locked_dirs: set[Path] = set()
MIGRATION_PREFIX = "migration-v2-v3-"
AGENT_TABLE_NAMES = ("agent_observations", "agent_observation_bodies", "agent_ingest_files", "agent_ingest_sources")
PRE_UPGRADE_KEPT = 2
SNAPSHOT_KEEP_DAYS = 7.0  # 迁移前快照保留期：7 天内不按「只留 2 份」提前删还没到期的副本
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
        super().__init__(f"agent_sessions.db 是更新版本的 Familiar 写的（库版本 {found}，当前版本只认到 {AGENT_SCHEMA_VERSION}），没有打开它。")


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
    if oscompat.WINDOWS:
        # Windows 的 CRT 不能用 os.open 打开目录。直接以目录句柄提交，错误同样上报。
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        k32.FlushFileBuffers.argtypes = k32.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = k32.CreateFileW(str(path), 0x40000000, 7, None, 3, 0x02000000, None)
        if handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not k32.FlushFileBuffers(handle):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            k32.CloseHandle(handle)
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _fsync_file(path: Path) -> None:
    with open(path, "r+b") as f:
        os.fsync(f.fileno())


def _regular_size(path: Path) -> int | None:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise AgentMigrationError(f"拒绝操作非普通数据库文件：{path}")
    return info.st_size


def _check_live_path(path: Path) -> None:
    size = _regular_size(path)
    if size == 0 or (size is None and any(_regular_size(Path(str(path) + s)) is not None for s in _DB_SUFFIXES[1:])):
        raise AgentMigrationError(f"{path.name} 为空或缺失，已保留原文件及旁路文件")


@contextmanager
def _storage_lock(directory: Path, *, restoring: bool = False) -> Iterator[dict | None]:
    """同线程建主库时允许嵌套建外库。开库、恢复、隔离坏库共用目录互斥。"""
    directory = directory.resolve()
    with _INIT_LOCK:
        if directory in _locked_dirs:
            yield
            return
        with (directory / ".storage.lock").open("a+b") as lock:
            if not oscompat.lock_nb(lock.fileno()):
                raise AgentMigrationError("数据目录正在开库或恢复")
            _locked_dirs.add(directory)
            try:
                parked = None
                if _regular_size(directory / RESTORE_INTENT) is not None:
                    parked = _recover_swap(directory, restoring=restoring)
                yield parked
            finally:
                _locked_dirs.remove(directory)


def _require_idle(path: Path) -> None:
    # 目录锁阻止新增连接。独立锁文件上的共享读事务随实际连接存活，进程退出由系统解锁。
    with closing(sqlite3.connect(str(path) + ".open", timeout=0)) as gate:
        gate.execute("BEGIN EXCLUSIVE")


@contextmanager
def _opening_db(db: _DBShared) -> Iterator[None]:
    path = db.path
    db._lease = None
    if path.name not in ("pam.db", AGENT_DB_NAME):
        with _INIT_LOCK:
            yield
        return
    with _storage_lock(path.parent):
        _check_live_path(path)
        try:
            yield
            db._lease = sqlite3.connect(str(path) + ".open", check_same_thread=False, timeout=0)
            db._lease.execute("BEGIN")
            db._lease.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except BaseException:
            if db._lease is not None:
                db._lease.close()
            if getattr(db, "conn", None) is not None:
                db.conn.close()
            raise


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


class _OrderedAgentLock:
    """agent_sessions.db 的锁（rank 2）：沿用 RLock 的可重入语义，同时登记到全进程共享的双库锁层级。
    同一线程持有本锁时再去申请 pam.db 的锁，由 db._dual_db_check_acquire 在等待前立刻拒绝。"""

    __slots__ = ("_l",)

    def __init__(self) -> None:
        self._l = threading.RLock()

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if timeout == -1:
            got = self._l.acquire(blocking)
        else:
            got = self._l.acquire(blocking, timeout)
        if got:
            _dual_db_mark_acquired(_DB_LOCK_RANK_AGENT_SESSIONS)
        return got

    def release(self) -> None:
        self._l.release()
        _dual_db_mark_released(_DB_LOCK_RANK_AGENT_SESSIONS)

    def locked(self) -> bool:
        return self._l._is_owned()  # type: ignore[attr-defined]

    def __enter__(self) -> "_OrderedAgentLock":
        _dual_db_check_acquire(_DB_LOCK_RANK_AGENT_SESSIONS)
        self.acquire()
        return self

    def __exit__(self, *exc) -> None:
        self.release()


class AgentSessionsDB(_DBShared):
    """独立 agent_sessions.db 的访问层：1 个写连接 + 读锁快照，接口与 store.db.DB 的核心方法对齐。"""

    _init_lock = _INIT_LOCK

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = _OrderedAgentLock()
        self._tx_owner: int | None = None
        self._snap_owner: int | None = None
        self._after_commit: list[Callable[[], None]] = []
        self._closed = False
        self._tl = threading.local()
        with _opening_db(self):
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
                if self._lease is not None:
                    self._lease.close()
            finally:
                self.conn = None

    @staticmethod
    def rollback(data_dir: Path, *, mode: str = "reverse") -> dict:
        """公共回滚入口：同模块级 rollback（供持有 AgentSessionsDB 的调用方/入口直接调）。"""
        return rollback(Path(data_dir), mode=mode)

    @staticmethod
    def rollback_reverse(data_dir: Path) -> dict:
        return rollback(Path(data_dir), mode="reverse")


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
    c = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)
    try:
        result = [tuple(r) for r in c.execute("PRAGMA quick_check").fetchall()]
    finally:
        c.close()
    return "ok" if result == [("ok",)] else str(result[:3])


def _valid_agent_db(path: Path) -> bool:
    """agent_sessions.db 是不是一份完整的库：非空、quick_check 通过、四张表齐全。
    0 字节或只建了半张表的文件不能当作「有效空库」放行（会把已有 agent 会话静默变没）。"""
    try:
        if not _regular_size(path):
            return False
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as c:
            version = c.execute("PRAGMA user_version").fetchone()[0]
            if version > AGENT_SCHEMA_VERSION:
                raise AgentSchemaTooNew(path, version)
            if version < 1:
                return False
            have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return set(AGENT_TABLE_NAMES) <= have and _quick_check(path) == "ok"
    except sqlite3.DatabaseError as exc:
        from .db_salvage import _corrupt
        if not _corrupt(exc):
            raise
        return False


def _sqlite_backup(src: Path, dst: Path) -> None:
    s = sqlite3.connect(src.absolute().as_uri() + "?mode=ro", uri=True, timeout=30)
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
    """按目标表全列投影源库行：pam.db 缺少后增列（如 ingest_sources.deleted_at / observations.event_class）时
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
    c = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)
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
                # 按旧表 rowid 顺序搬：拆库后新外库的 rowid 与旧表顺序一致，people_graph 游标才能精确校准。
                cur = pam.execute(f"SELECT {sel} FROM observations WHERE source GLOB 'agent.*' ORDER BY rowid")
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
            bc = sqlite3.connect((pair / "pam.db").absolute().as_uri() + "?mode=ro", uri=True)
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
    if set(m["files"]) not in ({"pam.db", AGENT_DB_NAME}, {"pam.db", AGENT_DB_NAME + ".absent"}):
        return False
    want_counts, want_digests = m.get("counts"), m.get("digests")
    if not isinstance(want_counts, dict) or not isinstance(want_digests, dict):
        return False
    for name, info in m["files"].items():
        p = pair / name
        if _regular_size(p) is None or not isinstance(info, dict):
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
        c = sqlite3.connect((pair / "pam.db").absolute().as_uri() + "?mode=ro", uri=True)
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
    cutoff = time.time() - SNAPSHOT_KEEP_DAYS * 86400
    for old in sorted((p for p in backups.glob(MIGRATION_PREFIX + "*") if p.is_dir()),
                      key=lambda p: (p.stat().st_mtime, p.name)):
        try:
            created = _snapshot_created_at(old)
            if created is not None and created < cutoff:
                oscompat.rmtree(old, ignore_errors=True)
        except OSError:
            continue


def _free_backup_base(base: Path) -> Path:
    candidate = base
    n = 0
    while any(os.path.lexists(str(candidate) + tag + suffix)
              for tag in ("", ".hold") for suffix in _DB_SUFFIXES):
        n += 1
        candidate = base.with_name(f"{base.name}.{n}")
    return candidate


def _group_path(base: Path, suffix: str) -> Path:
    return base.with_name(base.name + suffix)


def _swap_note(exc: BaseException, detail: str, error: OSError) -> None:
    message = f"恢复回滚失败 (rollback failed)：{detail}（{error}）"
    log.error("%s", message)
    exc.add_note(message)


def _undo_group(directory: Path, group: dict, exc: BaseException) -> bool:
    live = directory / group["live"]
    old = directory / group["backup"]
    hold = _group_path(old, ".hold")
    members = group["members"]
    try:
        if group["absent"] and group["stage"] and not (directory / group["stage"]).exists():
            live.unlink(missing_ok=True)
        for suffix in members:
            original = _group_path(live, suffix)
            backup = _group_path(old, suffix)
            if backup.exists():
                os.replace(backup, original)
            elif not original.exists():
                os.link(_group_path(hold, suffix), original, follow_symlinks=False)
        return True
    except OSError as error:
        _swap_note(exc, f"放回 {live}，保留文件组 {old}", error)
        # 正式名不能暴露缺 WAL 的主文件。先用完整保护组补齐备份，再撤下已放回的部分。
        if len(members) > 1 and all(_group_path(hold, s).is_file() for s in members):
            for suffix in members:
                backup = _group_path(old, suffix)
                if not backup.exists():
                    try:
                        os.link(_group_path(hold, suffix), backup, follow_symlinks=False)
                    except OSError as err:
                        _swap_note(exc, f"归集失败，完整文件组保留在 {hold}", err)
            for suffix in members:
                try:
                    _group_path(live, suffix).unlink(missing_ok=True)
                except OSError as err:
                    _swap_note(exc, f"撤销正式名 {live}{suffix}", err)
        return False


def _finish_swap(directory: Path, intent: dict, cause: BaseException | None = None) -> None:
    """先撤回所有组。目录同步之前，旧组和保护链接都仍然可用。"""
    committed = intent["committed"]
    groups = intent["groups"]
    if not committed:
        failure = cause or AgentMigrationError("未能撤回中断的换库，已保留恢复记录")
        failed = []
        for group in groups:
            if cause is not None and group.get("parked"):
                # 显式重做恢复之前，这一组已完整隔离。换入再次失败时不能消费上次留下的原件。
                if group["stage"] and not (directory / group["stage"]).exists():
                    try:
                        (directory / group["live"]).unlink(missing_ok=True)
                    except OSError as err:
                        _swap_note(failure, group["live"], err)
                failed.append(group)
            else:
                try:
                    if not _undo_group(directory, group, failure):
                        failed.append(group)
                except OSError as err:
                    _swap_note(failure, group["live"], err)
                    failed.append(group)
        if failed:
            if cause is None:
                raise failure
            if all(not os.path.lexists(directory / (g["live"] + s)) for g in failed for s in _DB_SUFFIXES):
                _fsync_dir(directory)
                oscompat.write_atomic(directory / RESTORE_INTENT, json.dumps({
                    **intent, "detached": [g["live"] for g in failed]}))
                _fsync_dir(directory)
            return
    _fsync_dir(directory)
    cleanup = []
    for group in groups:
        backup = directory / group["backup"]
        for suffix in group["members"]:
            if not committed or not group["keep"]:
                cleanup.append(_group_path(backup, suffix))
            if len(group["members"]) > 1 and not (committed and group.get("parked")):
                cleanup.append(_group_path(backup, ".hold" + suffix))
        if group["stage"]:
            stage = directory / group["stage"]
            cleanup.extend(_group_path(stage, s) for s in _DB_SUFFIXES)
    errors = []
    for path in cleanup:
        try:
            path.unlink(missing_ok=True)
        except OSError as err:
            errors.append((path, err))
    if errors:
        for path, err in errors:
            if cause is not None:
                _swap_note(cause, f"清理 {path}", err)
            else:
                log.warning("换库已%s，清理 %s 失败：%s", "提交" if committed else "撤回", path, err)
        return
    _fsync_dir(directory)
    (directory / RESTORE_INTENT).unlink()
    _fsync_dir(directory)


def _recover_swap(directory: Path, *, restoring: bool) -> dict | None:
    intent = json.loads((directory / RESTORE_INTENT).read_text(encoding="utf-8"))
    if not isinstance(intent["committed"], bool) or not intent["groups"]:
        raise AgentMigrationError("换库记录不完整")
    for group in intent["groups"]:
        live, backup, stage = group["live"], group["backup"], group["stage"]
        if (Path(live).name != live or not live.endswith(".db") or Path(backup).name != backup
                or not backup.startswith((live + ".restore-old", live + ".corrupt-", live + ".rolled-back-"))
                or stage not in (None, live + ".restore-new", live + ".migrating", live + ".rollback")
                or any(s not in _DB_SUFFIXES for s in group["members"])
                or group["absent"] != ("" not in group["members"])):
            raise AgentMigrationError("换库记录中的文件组不完整")
        _require_idle(directory / live)
        if intent["committed"] and stage and not _regular_size(directory / live):
            raise AgentMigrationError(f"已提交的 {live} 缺失，保留恢复记录和原件")
    if restoring and not intent["committed"] and intent.get("detached"):
        # 仅显式恢复可接续完全撤下的组。正常开库仍先把上一次的两组原件放回。
        return {g["live"]: g for g in intent["groups"] if g["live"] in intent["detached"]}
    _finish_swap(directory, intent)
    if (directory / RESTORE_INTENT).exists():
        raise AgentMigrationError("上次换库清理未完成，已保留恢复记录")
    return None


def _swap_groups(directory: Path, changes: list[tuple[Path, Path | None, Path | None]],
                 *, parked: dict | None = None) -> list[Path]:
    """目录锁内按主文件、WAL、SHM、journal 的顺序搬移。指定留存名时整组保留。"""
    with ExitStack() as locks:
        for live, _, keep_as in changes:
            _require_idle(live)
            size = _regular_size(live)
            if size == 0:
                raise AgentMigrationError(f"{live.name} 为空，已保留原文件及旁路文件")
            if size is None or (keep_as and keep_as.name.startswith(live.name + ".corrupt-")):
                continue
            # 直连 SQLite 的写者没有登记 .open。排他锁覆盖文件清点到移走正式名，关闭时不合并 WAL。
            conn = locks.enter_context(closing(sqlite3.connect(live.absolute().as_uri() + "?mode=rw",
                                                               uri=True, timeout=0, isolation_level=None)))
            conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
            conn.execute("PRAGMA locking_mode=EXCLUSIVE")
            conn.execute("BEGIN EXCLUSIVE")
        if oscompat.WINDOWS:
            locks.close()  # Windows 不允许改名打开的文件，目录锁继续阻止新开库。
        return _install_groups(directory, changes, parked, locks)


def _install_groups(directory: Path, changes: list[tuple[Path, Path | None, Path | None]],
                    parked: dict | None, locks: ExitStack) -> list[Path]:
    groups = []
    for live, stage, keep_as in changes:
        backup = _free_backup_base(keep_as or _group_path(live, ".restore-old"))
        members = [s for s in _DB_SUFFIXES if _regular_size(_group_path(live, s)) is not None]
        if stage is not None:
            if not _regular_size(stage):
                raise AgentMigrationError(f"换入文件缺失或为空：{stage}")
            _fsync_file(stage)
        if parked and live.name in parked and not members:
            groups.append({**parked[live.name], "stage": stage.name if stage else None, "keep": True, "parked": True})
        else:
            groups.append(dict(live=live.name, backup=backup.name, stage=stage.name if stage else None,
                               absent="" not in members, members=members, keep=bool(keep_as or "" not in members)))
    intent = {"committed": False, "groups": groups}
    record = directory / RESTORE_INTENT
    if parked is None and _regular_size(record) is not None:
        raise AgentMigrationError("前一次换库尚未清理完成")
    oscompat.write_atomic(record, json.dumps(intent))
    _fsync_dir(directory)
    try:
        moving = [g for g in groups if not g.get("parked")]
        for group in moving:
            if len(group["members"]) > 1:
                for s in group["members"]:
                    os.link(directory / (group["live"] + s), directory / (group["backup"] + ".hold" + s),
                            follow_symlinks=False)
        _fsync_dir(directory)
        for group in moving:
            for s in group["members"]:
                os.replace(directory / (group["live"] + s), directory / (group["backup"] + s))
        locks.close()
        _fsync_dir(directory)
        for live, stage, _ in changes:
            if stage is not None:
                os.replace(stage, live)
        _fsync_dir(directory)
        oscompat.write_atomic(record, json.dumps({**intent, "committed": True}))
    except BaseException as exc:
        locks.close()
        try:
            _finish_swap(directory, intent, exc)
        except OSError as err:
            _swap_note(exc, "同步撤回结果", err)
        raise
    intent["committed"] = True
    _finish_swap(directory, intent)
    return [directory / g["backup"] for g in groups]


def _staged_digest(source: Path, stage: Path) -> str:
    """对照快照的整库摘要。backup 只会重写库头的变更计数、schema cookie 和写入版本。"""
    with source.open("rb") as original, stage.open("rb") as copy:
        header = original.read(100)
        copied = bytearray(copy.read(100))
        for start, end in ((24, 28), (40, 44), (92, 100)):
            copied[start:end] = header[start:end]
        digest = hashlib.sha256(copied)
        while chunk := copy.read(1 << 20):
            digest.update(chunk)
        return digest.hexdigest()


def _restore_pair_to_dir(pair: Path, data_dir: Path) -> None:
    from .db import PreUpgradeBackupError

    with _storage_lock(data_dir, restoring=True) as parked:
        pam, agent = data_dir / "pam.db", data_dir / AGENT_DB_NAME
        _require_idle(pam)
        _require_idle(agent)
        src_pam, src_agent = pair / pam.name, pair / agent.name
        marker = pair / (agent.name + ".absent")
        absent = _regular_size(marker) is not None
        if (not _regular_size(src_pam) or absent == (_regular_size(src_agent) is not None)
                or (absent and marker.stat().st_size != 0)):
            raise PreUpgradeBackupError(f"成对快照缺失或外库标记冲突：{pair}")
        originals = {p: os.lstat(p) for p in (src_pam, marker if absent else src_agent)}
        manifest = _pair_manifest(pair)
        if _regular_size(pair / "manifest.json") is not None and (not manifest or not _verify_pair_dir(pair)):
            raise PreUpgradeBackupError(f"迁移前成对快照校验失败：{pair}")
        stages = [_group_path(pam, ".restore-new"), _group_path(agent, ".restore-new")]
        for stage in stages:
            for suffix in _DB_SUFFIXES:
                _group_path(stage, suffix).unlink(missing_ok=True)
        try:
            for src, stage in zip((src_pam, src_agent), stages):
                if src == src_agent and absent:
                    continue
                _sqlite_restore_file(src, stage)
                if not _regular_size(stage) or _quick_check(stage) != "ok":
                    raise PreUpgradeBackupError(f"暂存副本校验失败：{src}")
                expected = manifest["files"][src.name] if manifest else _file_info(src)
                if stage.stat().st_size != expected["size"] or _staged_digest(src, stage) != expected["sha256"]:
                    raise PreUpgradeBackupError(f"暂存副本与快照内容不符：{src.name}")
            for path, before in originals.items():
                after = os.lstat(path)
                if not os.path.samestat(before, after) or before.st_mtime_ns != after.st_mtime_ns:
                    raise PreUpgradeBackupError(f"校验后快照源已改变：{path}")
            _swap_groups(data_dir, [(pam, stages[0], None), (agent, None if absent else stages[1], None)],
                         parked=parked)
        except BaseException as exc:
            if not (data_dir / RESTORE_INTENT).exists():
                for stage in stages:
                    for s in _DB_SUFFIXES:
                        try:
                            _group_path(stage, s).unlink(missing_ok=True)
                        except OSError as err:
                            _swap_note(exc, f"清理 {stage}{s}", err)
            raise


def _sqlite_restore_file(src: Path, dst: Path) -> None:
    """已存在的目标由 SQLite 在线还原，旁路文件只交给 SQLite 管理。"""
    if not _regular_size(src):
        raise AgentMigrationError(f"快照源缺失或为空：{src}")
    _check_live_path(dst)
    if dst.exists():
        with closing(sqlite3.connect(src.absolute().as_uri() + "?mode=ro", uri=True)) as source:
            with closing(sqlite3.connect(dst.absolute().as_uri() + "?mode=rw", uri=True, isolation_level=None)) as target:
                source.backup(target)
                busy, _, _ = target.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
                if busy:
                    raise sqlite3.OperationalError("database is locked")
    else:
        _sqlite_backup(src, dst)
    _fsync_file(dst)
    _fsync_dir(dst.parent)


def _journal_path(data_dir: Path) -> Path:
    return Path(data_dir) / JOURNAL_NAME


def _write_journal(data_dir: Path, payload: dict) -> None:
    p = _journal_path(data_dir)
    oscompat.write_atomic(p, json.dumps(payload, ensure_ascii=False, indent=2))
    _fsync_dir(p.parent)


def _read_journal(data_dir: Path) -> dict | None:
    try:
        v = json.loads(_journal_path(data_dir).read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else None
    except FileNotFoundError:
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
        # 旧库有 AFTER UPDATE 触发器时，相关子查询会逐行重扫全库排名。
        # 从消息取会话（含缺少父记录的消息），每组沿 ix_messages_session 排一次，再按 rowid 写回。
        session_ids = c.execute(f"SELECT DISTINCT session_id FROM {T_MSG}").fetchall()
        c.executemany(
            f"UPDATE {T_MSG} SET session_seq = t.rn FROM ("
            " SELECT rowid AS rid, ROW_NUMBER() OVER (ORDER BY created_at, rowid) AS rn"
            f" FROM {T_MSG} WHERE session_id IS ?"
            f") AS t WHERE {T_MSG}.rowid = t.rid AND {T_MSG}.session_seq IS NOT t.rn",
            session_ids)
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
    if not _valid_agent_db(agent_path):
        return False, "agent_sessions.db missing"
    try:
        counts, digests = _agent_file_counts_and_digests(agent_path)
    except sqlite3.DatabaseError as e:
        from .db_salvage import _corrupt
        if not _corrupt(e):
            raise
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
        old_people_cur: int | None = None
        agent_rows_before_cur = 0
        agent_rows_total = 0
        if "kv" in tables:
            row = c.execute("SELECT value FROM kv WHERE key='people_graph.obs_rowid'").fetchone()
            if row is not None and str(row[0] or "").strip():
                try:
                    old_people_cur = int(str(row[0]).strip())
                except ValueError:
                    old_people_cur = None
        if old_people_cur is not None and T_OBS1 in tables:
            agent_rows_total = int(c.execute(f"SELECT COUNT(*) FROM {T_OBS1} WHERE source GLOB 'agent.*'").fetchone()[0])
            agent_rows_before_cur = int(c.execute(
                f"SELECT COUNT(*) FROM {T_OBS1} WHERE source GLOB 'agent.*' AND rowid<=?", (old_people_cur,)).fetchone()[0])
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
        if old_people_cur is not None and agent_rows_total > 0 and "kv" in tables:
            # 拆库把 agent.* 观察搬去了外库的新 rowid：主库游标按走 prefix 校准，外库游标按旧 rowid 顺序
            # 对应到新的 agent_observations rowid，避免重数旧观察或跳过还没数的。
            main_cur = 0
            try:
                r = c.execute("SELECT MAX(rowid) FROM observations WHERE rowid<=?", (old_people_cur,)).fetchone()
                main_cur = int(r[0] or 0) if r is not None else 0
            except sqlite3.DatabaseError:
                main_cur = 0
            agent_cur = 0
            if agent_rows_before_cur > 0:
                try:
                    ac = sqlite3.connect(agent_path.absolute().as_uri() + "?mode=ro", uri=True)
                    try:
                        r = ac.execute("SELECT rowid FROM agent_observations ORDER BY rowid LIMIT 1 OFFSET ?",
                                       (agent_rows_before_cur - 1,)).fetchone()
                        if r is not None:
                            agent_cur = int(r[0] or 0)
                    finally:
                        ac.close()
                except (sqlite3.DatabaseError, OSError):
                    agent_cur = 0
            c.execute("INSERT INTO kv(key,value) VALUES('people_graph.obs_rowid',?)"
                      " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(main_cur),))
            c.execute("INSERT INTO kv(key,value) VALUES('people_graph.agent_obs_rowid',?)"
                      " ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(agent_cur),))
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


def _backup_before_v2(data_dir: Path, pre_upgrade: Path | None, found: int) -> Path | None:
    """给 user_version < 2 的库留一份 pre-upgrade-v<found>-*.db。"""
    if pre_upgrade is not None:
        return pre_upgrade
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
    cutoff = time.time() - SNAPSHOT_KEEP_DAYS * 86400
    for old in sorted(backups.glob("pre-upgrade-v*.db"), key=lambda x: x.stat().st_mtime):
        try:
            if old.stat().st_mtime < cutoff:
                old.unlink(missing_ok=True)
        except OSError:
            pass
    return dst


def migrate(data_dir: Path, *, pre_upgrade: Path | None = None) -> dict:
    with _storage_lock(Path(data_dir)):
        return _migrate_locked(Path(data_dir), pre_upgrade)


def _migrate_locked(data_dir: Path, pre_upgrade: Path | None) -> dict:
    """一次性把所有 agent.* 行与 agent_ingest_files 搬进 agent_sessions.db，并把 pam.db 升到 v3。
    幂等；带 journal / 成对备份 / 失败原子回滚；pam v3 已提交但 agent 缺失时 fail closed 不造空库。"""
    pam_path = data_dir / "pam.db"
    agent_path = data_dir / AGENT_DB_NAME
    _check_live_path(pam_path)
    if not pam_path.exists():
        return {"skipped": True, "reason": "no_pam_db"}
    # 先读版本（避免在只读场景碰写锁）
    probe = sqlite3.connect(pam_path.absolute().as_uri() + "?mode=ro", uri=True, timeout=30)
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
            if state in ("preparing", "agent_ready", "pam_committed"):
                if j.get("counts") or j.get("digests"):
                    ok_agent, why = _verify_agent_db_file(agent_path, j)
                else:
                    ok_agent, why = _valid_agent_db(agent_path), "agent_sessions.db missing"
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
                if pair and pair_ok:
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
        if not _valid_agent_db(agent_path):
            raise AgentMigrationError("pam.db v3 缺少或损坏 agent_sessions.db，已保留现有主库和迁移快照")
        if j and j.get("state") == "done":
            _clear_journal(data_dir)
        return {"skipped": True, "from_version": found, "to_version": 3, "agent_schema_version": AGENT_SCHEMA_VERSION}
    if not has_sessions:
        # 空文件 / 没有业务表：不属于既有用户库升级（fresh DB 由 DB.__init__ 的 SCHEMA 建）
        return {"skipped": True, "reason": "no_sessions_table", "from_version": found}

    # v0 / v1 / v2 升级到 v3
    _require_idle(pam_path)
    _require_idle(agent_path)
    _check_live_path(agent_path)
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
            _backup_before_v2(data_dir, pre_upgrade, found)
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
        # 恢复路径同样保留 v0 / v1 的升级前副本。
        if found < 2:
            _backup_before_v2(data_dir, pre_upgrade, found)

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
        _swap_groups(data_dir, [(agent_path, tmp, None)])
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
    """构建 v2 的 pam.db.rollback：把当前 agent 库最新行并回 observations/bodies/sources/agent_ingest_files。"""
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
        a = sqlite3.connect(agent_path.absolute().as_uri() + "?mode=ro", uri=True)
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
        now_counts, _ = _agent_file_counts_and_digests(agent_path)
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
    """反向合并保留迁移后的写入。只有显式选择 snapshot 才回到迁移前。"""
    if mode not in ("reverse", "snapshot"):
        raise ValueError("mode 只能是 reverse 或 snapshot")
    data_dir = Path(data_dir)
    with _storage_lock(data_dir):
        pam, agent = data_dir / "pam.db", data_dir / AGENT_DB_NAME
        _require_idle(pam)
        _require_idle(agent)
        if mode == "reverse":
            if not _regular_size(pam) or not _regular_size(agent):
                raise AgentMigrationError("缺少 pam.db 或 agent_sessions.db，无法反向合并")
            merged = _reverse_merge(pam, agent)
            aside = _group_path(agent, ".rolled-back-" + time.strftime("%Y%m%d-%H%M%S"))
            _, moved = _swap_groups(data_dir, [(pam, merged, None), (agent, None, aside)])
            _clear_journal(data_dir)
            return {"mode": mode, "from_version": 3, "to_version": 2, "agent_moved_to": str(moved)}
        pair = _latest_pair_dir(data_dir)
        if pair is None:
            j = _read_journal(data_dir)
            if j and j.get("pair") and Path(j["pair"]).is_dir():
                pair = Path(j["pair"])
        if pair is None or not (pair / "manifest.json").is_file():
            raise AgentMigrationError("没有通过校验的 migration-v2-v3-* 成对迁移前快照，无法回滚")
        _restore_pair_to_dir(pair, data_dir)
        _clear_journal(data_dir)
        return {"mode": mode, "from_version": 3, "to_version": 2, "pair": str(pair)}


def rollback_reverse(data_dir: Path) -> dict:
    """把拆库后的最新 agent 数据并回 pam.db 并退回 v2。"""
    return rollback(Path(data_dir), mode="reverse")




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
    """test.world_seed：把快照中 observations 或 agent_* 表里的 agent.* 观察 / 正文灌进 agent_sessions.db。"""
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
           "AgentSchemaTooNew", "AgentMigrationError", "migrate", "rollback", "rollback_reverse", "verify_pair",
           "clear_world", "seed_world"]
