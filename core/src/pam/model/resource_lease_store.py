"""独立、跨进程的本地资源租约 authority（纯 SQLite 文件）。

背景（只读核对到的两层根因，本模块不修改它们）：
- ``pam.model.model_gate.ModelGate._resource_lanes/_hard_ok`` 只在当前进程的
  ``self.lanes`` 内汇总同一 ``resource_id`` 的 inflight，两个 Core 进程互相看不到。
- ``pam.conf.config.ModelResource`` / ``config.py`` 把 ``max_inflight`` 说明为
  “当前 Core 内共享硬上限”，没有跨 Core 的持久 lease。

本模块只依赖标准库，使用独立 SQLite schema；不接入 ``db.py`` / ``tables.py``，
也不改路由或 ModelGate。所有写事务用 ``BEGIN IMMEDIATE`` 串行化，续租/释放用
带 owner、状态、到期时间条件的 UPDATE（CAS）并检查影响行数；到期租约按时间
过滤、在写事务里惰性标记为 expired，不占容量。
"""
from __future__ import annotations

import math
import os
import sqlite3
import time
import unicodedata
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Callable, Iterator

MAX_TTL_S = 3600.0
MAX_ID_LEN = 256
_MAX_SQLITE_INT = (1 << 63) - 1


class LeaseValidationError(ValueError):
    """字段校验失败（resource_id / owner / attempt / ttl_s / lease_id 等）。"""


class LeaseStatus(StrEnum):
    GRANTED = "granted"
    CAPACITY_UNAVAILABLE = "capacity_unavailable"
    ALREADY_ACTIVE = "already_active"
    RELEASED = "released"
    LEASE_LOST = "lease_lost"


@dataclass(frozen=True)
class ResourceConfig:
    resource_id: str
    capacity: int


@dataclass(frozen=True)
class LeaseResult:
    """租约操作结果。

    ``status`` 为 :class:`LeaseStatus`；``lease_id`` 只在本次操作确实持有/续租/
    释放了某张租约时给出（``already_active`` 的现有租约放在 ``active_*`` 字段，
    ``capacity_unavailable`` / ``lease_lost`` 的 ``lease_id`` 为 ``None``）。
    ``replayed`` 表示 acquire 命中了同 owner+attempt 的幂等重放（不延长原到期时间）；
    ``renewed`` 表示 renew 成功。
    """

    status: LeaseStatus
    resource_id: str | None
    lease_id: str | None
    owner_core: str | None
    owner_task: str | None
    attempt: int | None
    active_lease_id: str | None
    active_attempt: int | None
    expires_at: float | None = None
    capacity: int | None = None
    active_count: int | None = None
    replayed: bool = False
    renewed: bool = False
    active_expires_at: float | None = None

    @property
    def granted(self) -> bool:
        return self.status is LeaseStatus.GRANTED


SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS resource_capacities (
        resource_id TEXT PRIMARY KEY,
        capacity INTEGER NOT NULL CHECK (capacity >= 1),
        updated_at REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS resource_leases (
        lease_id TEXT PRIMARY KEY,
        resource_id TEXT NOT NULL,
        owner_core TEXT NOT NULL,
        owner_task TEXT NOT NULL,
        attempt INTEGER NOT NULL CHECK (attempt >= 1),
        issued_at REAL NOT NULL,
        expires_at REAL NOT NULL,
        renewed_at REAL,
        state TEXT NOT NULL CHECK (state IN ('active', 'released', 'expired')),
        closed_at REAL,
        FOREIGN KEY (resource_id) REFERENCES resource_capacities(resource_id)
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_resource_leases_attempt
        ON resource_leases(resource_id, owner_core, owner_task, attempt)
    """,
    # owner_task is the stable request_id from the dispatch protocol. It is
    # globally unique for one model-call attempt, so a retry from another peer
    # must observe the existing active lease instead of acquiring a second one.
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_resource_leases_active_task
        ON resource_leases(resource_id, owner_task)
        WHERE state = 'active'
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_resource_leases_expiry
        ON resource_leases(resource_id, state, expires_at)
    """,
    """
    CREATE TABLE IF NOT EXISTS resource_peer_nonces (
        peer_core TEXT NOT NULL,
        nonce TEXT NOT NULL,
        expires_at REAL NOT NULL,
        PRIMARY KEY (peer_core, nonce)
    )
    """,
)

SCHEMA = ";\n".join(statement.strip() for statement in SCHEMA_STATEMENTS) + ";\n"


def _validate_id(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise LeaseValidationError(f"{field} 必须是字符串")
    if not value or len(value) > MAX_ID_LEN:
        raise LeaseValidationError(f"{field} 不能为空且长度不能超过 {MAX_ID_LEN}")
    if value != value.strip() or any(ch.isspace() for ch in value):
        raise LeaseValidationError(f"{field} 不能包含空白或首尾空白")
    if any(unicodedata.category(ch).startswith("C") for ch in value):
        raise LeaseValidationError(f"{field} 不能包含控制/格式等不可见字符")
    return value


def _validate_positive_int(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise LeaseValidationError(f"{field} 必须是正整数")
    if value < 1 or value > _MAX_SQLITE_INT:
        raise LeaseValidationError(f"{field} 必须是 1..{_MAX_SQLITE_INT} 的正整数")
    return value


def _validate_ttl(value: object, max_ttl_s: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LeaseValidationError("ttl_s 必须是正数")
    try:
        ttl = float(value)
    except (OverflowError, TypeError, ValueError) as exc:
        raise LeaseValidationError("ttl_s 必须是有限正数") from exc
    if not math.isfinite(ttl) or ttl <= 0.0:
        raise LeaseValidationError("ttl_s 必须是有限正数")
    if ttl > max_ttl_s:
        raise LeaseValidationError(f"ttl_s 不能超过上限 {max_ttl_s:g} 秒")
    return ttl


def _positive_finite_number(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LeaseValidationError(f"{field} 必须是有限正数")
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError) as exc:
        raise LeaseValidationError(f"{field} 必须是有限正数") from exc
    if not math.isfinite(number) or number <= 0.0:
        raise LeaseValidationError(f"{field} 必须是有限正数")
    return number


class ResourceLeaseStore:
    """一个 SQLite 文件上的资源容量/租约 authority。

    每次操作独立开关连接，不在进程内缓存容量或租约，因此多个 Core 进程共享同一
    文件时看到的是同一份持久状态。
    """

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        clock: Callable[[], float] = time.time,
        max_ttl_s: float = MAX_TTL_S,
        busy_timeout_s: float = 30.0,
    ) -> None:
        raw = os.fspath(path) if isinstance(path, os.PathLike) else path
        if not isinstance(raw, str) or not raw.strip():
            raise LeaseValidationError("path 必须是非空文件路径")
        if raw == ":memory:" or raw.startswith("file:"):
            raise LeaseValidationError("path 必须是持久化 SQLite 文件，不能是内存库或 URI")
        if not callable(clock):
            raise LeaseValidationError("clock 必须可调用")
        self.path = Path(raw)
        if self.path.exists() and self.path.is_dir():
            raise LeaseValidationError("path 必须是文件而不是目录")
        self._clock = clock
        self._max_ttl_s = _positive_finite_number(max_ttl_s, "max_ttl_s")
        self._busy_timeout_s = _positive_finite_number(busy_timeout_s, "busy_timeout_s")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _now(self) -> float:
        raw = self._clock()
        if isinstance(raw, bool):
            raise LeaseValidationError("clock 必须返回有限数字")
        try:
            now = float(raw)
        except (OverflowError, TypeError, ValueError) as exc:
            raise LeaseValidationError("clock 必须返回有限数字") from exc
        if not math.isfinite(now):
            raise LeaseValidationError("clock 必须返回有限数字")
        return now

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.path),
            timeout=self._busy_timeout_s,
            isolation_level=None,
        )
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {int(self._busy_timeout_s * 1000)}")
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @contextmanager
    def _write_tx(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                try:
                    conn.execute("ROLLBACK")
                except (sqlite3.DatabaseError, OSError):
                    pass
                raise
            else:
                try:
                    conn.execute("COMMIT")
                except BaseException:
                    try:
                        conn.execute("ROLLBACK")
                    except (sqlite3.DatabaseError, OSError):
                        pass
                    raise
        finally:
            conn.close()

    def _initialize(self) -> None:
        with self._write_tx() as conn:
            for statement in SCHEMA_STATEMENTS:
                conn.execute(statement)

    @staticmethod
    def _reap_expired(conn: sqlite3.Connection, now: float) -> None:
        conn.execute(
            "UPDATE resource_leases "
            "SET state = 'expired', closed_at = expires_at "
            "WHERE state = 'active' AND expires_at <= ?",
            (now,),
        )

    @staticmethod
    def _capacity_value(conn: sqlite3.Connection, resource_id: str) -> int | None:
        row = conn.execute(
            "SELECT capacity FROM resource_capacities WHERE resource_id = ?",
            (resource_id,),
        ).fetchone()
        return int(row["capacity"]) if row is not None else None

    @staticmethod
    def _active_count(conn: sqlite3.Connection, resource_id: str, now: float) -> int:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM resource_leases "
            "WHERE resource_id = ? AND state = 'active' AND expires_at > ?",
            (resource_id, now),
        ).fetchone()
        return int(row["n"])

    def configure(self, resource_id: str, capacity: int) -> ResourceConfig:
        rid = _validate_id(resource_id, "resource_id")
        cap = _validate_positive_int(capacity, "capacity")
        now = self._now()
        with self._write_tx() as conn:
            conn.execute(
                "INSERT INTO resource_capacities(resource_id, capacity, updated_at) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(resource_id) DO UPDATE SET "
                "capacity = excluded.capacity, updated_at = excluded.updated_at",
                (rid, cap, now),
            )
        return ResourceConfig(resource_id=rid, capacity=cap)

    def acquire(
        self,
        resource_id: str,
        owner_core: str,
        owner_task: str,
        attempt: int,
        ttl_s: float,
    ) -> LeaseResult:
        rid = _validate_id(resource_id, "resource_id")
        core = _validate_id(owner_core, "owner_core")
        task = _validate_id(owner_task, "owner_task")
        att = _validate_positive_int(attempt, "attempt")
        ttl = _validate_ttl(ttl_s, self._max_ttl_s)
        now = self._now()

        with self._write_tx() as conn:
            self._reap_expired(conn, now)
            capacity = self._capacity_value(conn, rid)

            existing = conn.execute(
                "SELECT * FROM resource_leases "
                "WHERE resource_id = ? AND owner_core = ? AND owner_task = ? AND attempt = ?",
                (rid, core, task, att),
            ).fetchone()
            if existing is not None:
                if existing["state"] == "active" and float(existing["expires_at"]) > now:
                    return LeaseResult(
                        status=LeaseStatus.GRANTED,
                        resource_id=rid,
                        lease_id=existing["lease_id"],
                        owner_core=existing["owner_core"],
                        owner_task=existing["owner_task"],
                        attempt=int(existing["attempt"]),
                        active_lease_id=None,
                        active_attempt=None,
                        expires_at=float(existing["expires_at"]),
                        capacity=capacity,
                        active_count=self._active_count(conn, rid, now),
                        replayed=True,
                    )
                return LeaseResult(
                    status=LeaseStatus.LEASE_LOST,
                    resource_id=rid,
                    lease_id=None,
                    owner_core=core,
                    owner_task=None,
                    attempt=None,
                    active_lease_id=None,
                    active_attempt=None,
                    capacity=capacity,
                    active_count=self._active_count(conn, rid, now),
                )

            active = conn.execute(
                "SELECT * FROM resource_leases "
                "WHERE resource_id = ? AND owner_task = ? "
                "AND state = 'active' AND expires_at > ? "
                "ORDER BY attempt DESC LIMIT 1",
                (rid, task, now),
            ).fetchone()
            if active is not None:
                return LeaseResult(
                    status=LeaseStatus.ALREADY_ACTIVE,
                    resource_id=rid,
                    lease_id=None,
                    owner_core=core,
                    owner_task=task,
                    attempt=att,
                    active_lease_id=active["lease_id"],
                    active_attempt=int(active["attempt"]),
                    capacity=capacity,
                    active_count=self._active_count(conn, rid, now),
                    active_expires_at=float(active["expires_at"]),
                )

            active_count = self._active_count(conn, rid, now)
            if capacity is None or active_count >= capacity:
                return LeaseResult(
                    status=LeaseStatus.CAPACITY_UNAVAILABLE,
                    resource_id=rid,
                    lease_id=None,
                    owner_core=core,
                    owner_task=task,
                    attempt=att,
                    active_lease_id=None,
                    active_attempt=None,
                    capacity=capacity,
                    active_count=active_count,
                )

            lease_id = f"lease_{uuid.uuid4().hex}"
            expires_at = now + ttl
            conn.execute(
                "INSERT INTO resource_leases("
                "lease_id, resource_id, owner_core, owner_task, attempt, "
                "issued_at, expires_at, state"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, 'active')",
                (lease_id, rid, core, task, att, now, expires_at),
            )
            return LeaseResult(
                status=LeaseStatus.GRANTED,
                resource_id=rid,
                lease_id=lease_id,
                owner_core=core,
                owner_task=task,
                attempt=att,
                active_lease_id=None,
                active_attempt=None,
                expires_at=expires_at,
                capacity=capacity,
                active_count=active_count + 1,
            )

    def renew(self, lease_id: str, owner_core: str, ttl_s: float) -> LeaseResult:
        lid = _validate_id(lease_id, "lease_id")
        core = _validate_id(owner_core, "owner_core")
        ttl = _validate_ttl(ttl_s, self._max_ttl_s)
        now = self._now()

        with self._write_tx() as conn:
            self._reap_expired(conn, now)
            row = conn.execute(
                "SELECT * FROM resource_leases WHERE lease_id = ?",
                (lid,),
            ).fetchone()
            if (
                row is None
                or row["owner_core"] != core
                or row["state"] != "active"
                or float(row["expires_at"]) <= now
            ):
                return LeaseResult(
                    status=LeaseStatus.LEASE_LOST,
                    resource_id=row["resource_id"] if row is not None else None,
                    lease_id=None,
                    owner_core=core,
                    owner_task=None,
                    attempt=None,
                    active_lease_id=None,
                    active_attempt=None,
                )

            expires_at = now + ttl
            cur = conn.execute(
                "UPDATE resource_leases SET expires_at = ?, renewed_at = ? "
                "WHERE lease_id = ? AND owner_core = ? AND state = 'active' AND expires_at > ?",
                (expires_at, now, lid, core, now),
            )
            if cur.rowcount != 1:
                return LeaseResult(
                    status=LeaseStatus.LEASE_LOST,
                    resource_id=row["resource_id"],
                    lease_id=None,
                    owner_core=core,
                    owner_task=None,
                    attempt=None,
                    active_lease_id=None,
                    active_attempt=None,
                )
            rid = row["resource_id"]
            return LeaseResult(
                status=LeaseStatus.GRANTED,
                resource_id=rid,
                lease_id=lid,
                owner_core=core,
                owner_task=row["owner_task"],
                attempt=int(row["attempt"]),
                active_lease_id=None,
                active_attempt=None,
                expires_at=expires_at,
                capacity=self._capacity_value(conn, rid),
                active_count=self._active_count(conn, rid, now),
                renewed=True,
            )

    def release(self, lease_id: str, owner_core: str) -> LeaseResult:
        lid = _validate_id(lease_id, "lease_id")
        core = _validate_id(owner_core, "owner_core")
        now = self._now()

        with self._write_tx() as conn:
            self._reap_expired(conn, now)
            row = conn.execute(
                "SELECT * FROM resource_leases WHERE lease_id = ?",
                (lid,),
            ).fetchone()
            if (
                row is None
                or row["owner_core"] != core
                or row["state"] != "active"
                or float(row["expires_at"]) <= now
            ):
                return LeaseResult(
                    status=LeaseStatus.LEASE_LOST,
                    resource_id=row["resource_id"] if row is not None else None,
                    lease_id=None,
                    owner_core=core,
                    owner_task=None,
                    attempt=None,
                    active_lease_id=None,
                    active_attempt=None,
                )

            cur = conn.execute(
                "UPDATE resource_leases SET state = 'released', closed_at = ? "
                "WHERE lease_id = ? AND owner_core = ? AND state = 'active' AND expires_at > ?",
                (now, lid, core, now),
            )
            if cur.rowcount != 1:
                return LeaseResult(
                    status=LeaseStatus.LEASE_LOST,
                    resource_id=row["resource_id"],
                    lease_id=None,
                    owner_core=core,
                    owner_task=None,
                    attempt=None,
                    active_lease_id=None,
                    active_attempt=None,
                )
            rid = row["resource_id"]
            return LeaseResult(
                status=LeaseStatus.RELEASED,
                resource_id=rid,
                lease_id=lid,
                owner_core=core,
                owner_task=row["owner_task"],
                attempt=int(row["attempt"]),
                active_lease_id=None,
                active_attempt=None,
                expires_at=float(row["expires_at"]),
                capacity=self._capacity_value(conn, rid),
                active_count=self._active_count(conn, rid, now),
            )

    def active_count(self, resource_id: str) -> int:
        rid = _validate_id(resource_id, "resource_id")
        now = self._now()
        conn = self._connect()
        try:
            return self._active_count(conn, rid, now)
        finally:
            conn.close()

    def remember_peer_nonce(self, peer_core: str, nonce: str, *, ttl_s: float = 180.0) -> bool:
        """Atomically reject replayed authenticated peer requests across authority restarts."""
        peer = _validate_id(peer_core, "peer_core")
        value = _validate_id(nonce, "nonce")
        ttl = _validate_ttl(ttl_s, self._max_ttl_s)
        now = self._now()
        with self._write_tx() as conn:
            conn.execute("DELETE FROM resource_peer_nonces WHERE expires_at <= ?", (now,))
            try:
                conn.execute(
                    "INSERT INTO resource_peer_nonces(peer_core, nonce, expires_at) VALUES (?, ?, ?)",
                    (peer, value, now + ttl),
                )
            except sqlite3.IntegrityError:
                return False
        return True
