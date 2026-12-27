# 扫描层结果缓存（CONTRACT v4.2 §6.1）：按「文件指纹 + 源 + 年份」把 `list[Session]` 落在 SQLite 里，
# 二次扫盘时同一个文件直接读回，不再重新解析 1.5GB 的会话文件。
#
# 口径（逐条照抄契约 §6.1，不许自己加字段名）：
#   - 幂等键 = `(schema_ver, source_id, path, size, mtime_ns, year)`：**六项全等**才算命中；
#     `mtime_ns` 用 `st_mtime_ns`（秒级浮点 mtime 在 APFS 上会把同一秒内反复写的文件判成同一条，命中脏数据）；
#   - 序列化只走 `types.slices_to_dicts` / `Session.from_dict`：切片与 `usage` 一份真相源，缓存里**不再另存**
#     第二份 usage（`Session.as_dict()` 自带的 `usage` 就是 `usage_of(slices)` 的结果，读回时由 `from_dict` 还原）；
#   - 命中判定只看 `load()`：拿到 `None` = 未命中（要重解析），拿到 `list` = 命中（**空列表也是合法命中**，
#     「这个文件在目标年里一条会话都没有」同样是值得缓存的事实）；
#   - 损坏 / `schema_ver` 不符 / 只读目录 / 任何 `sqlite3` 异常：一律静默降级成直连解析，**绝不往上抛**
#     （缓存坏掉的代价只该是「多扫一次盘」，不该让年度报告整条路径报错）；
#   - `cache=None`：四个函数全部等价直通，`get_or_parse` 就是 `parse()`；
#   - 并发：每次操作开一个短连接（`check_same_thread=False` + `timeout` + WAL），写冲突交给 SQLite 的
#     busy 等待；写失败就丢掉那次写，绝不串数据（每行是独立的 (source_id, path, year) 主键，`INSERT OR REPLACE` 原子）。
#
# 辅助面（契约签名之外，只为本模块自证与 census §6.4 的 `scan.cache_hit / cache_miss` 取证）：
#   `stats()` / `reset_stats()` 是进程内计数器；`store_many()` 是批量写（一次事务写多行，扫盘收尾时可选）。
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from .types import ProjectIdentity, ProjectIdentityProvenance, Session, slices_to_dicts

log = logging.getLogger(__name__)

# 缓存结构版本：形状一变就 +1，老库在下次打开时整表清空（不清就会把旧行读成新结构 → 脏数据）。
# 第 3 版重新解析含写缓存的 DSH 用量，旧切片已丢失源总量，无法就地还原。
# 第 4 版：Session 新增 `project_identity` / `project_identity_provenance` 且每片保存来源字段证据
# （usage_evidence）；旧行缺这些结构或证据时整表重建，不能把目录名读成项目、也不能把未知当已上报。
# v5：解析结果新增逐段目录来源/隐私占位/逐条原话时间；旧 v4 行缺这些归属事实，必须整表失效重解析。
# v7：Familiar 活跃库改走事件边界直读并跳过文件缓存；清掉旧口径可能含控制输入/旧 usage 的行。
# v14：Codex 迟到 last 补齐首轮与嵌套缓存回执（input_tokens_details.cached_tokens）修正计量；
# 旧缓存可能带着修复前的 usage/切片证据，必须整表失效重解析，不能复用旧计量。
# v15：按轮区分 Codex 的相同用量，失效文件级旧计量。
CACHE_SCHEMA = 15

DB_NAME = "scan_cache.sqlite"
STATE_SUBDIR = "annual_report"  # 与 rpc.state_path 同一个落盘目录（<data_dir>/annual_report/）

_TIMEOUT_S = 15.0  # 写锁等待：多进程并发写同一个库时充分等待，超时降级跳过本次写（绝不当坏库隔离）
_BUSY_TIMEOUT_MS = int(_TIMEOUT_S * 1000)
_CORRUPT_CODES = frozenset({
    getattr(sqlite3, "SQLITE_CORRUPT", 11),
    getattr(sqlite3, "SQLITE_NOTADB", 26),
})
_BUSY_CODES = frozenset({
    getattr(sqlite3, "SQLITE_BUSY", 5),
    getattr(sqlite3, "SQLITE_LOCKED", 6),
})
_TABLE = "scan_cache"
_META = "scan_cache_meta"

_COLS = "schema_ver, size, mtime_ns, payload"

# 失败面（缓存坏掉的代价只该是「多扫一次盘」）：
#   `SQLITE_ERRORS`：库层的真实异常面。**刻意不写 `sqlite3.Error`** —— 它就是 `DatabaseError` 的别名，
#     吞错棘轮按宽捕获计，所以按子类逐条列；
#   `DB_ERRORS`：开连接还会撞文件系统（目录没权限 / 路径是目录）；
#   `CACHE_ERRORS`：整条缓存层兜底（读回 / 序列化 / 反序列化 / 指纹），把坏行、脏 payload、宿主畸形也算进来。
# 一律不写 `Exception`。
SQLITE_ERRORS = (sqlite3.DatabaseError, sqlite3.InterfaceError)
DB_ERRORS = (*SQLITE_ERRORS, OSError)
CACHE_ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RuntimeError,
                UnicodeError, LookupError, ArithmeticError, *SQLITE_ERRORS)

_prepare_lock = threading.Lock()
_prepared: set[str] = set()  # 本进程里已经建过表 / 校过版本戳的库（省掉每次操作前的 DDL 与 PRAGMA）

# 本线程复用的连接：macOS 上 WAL 库「建连接 + 首条语句 + 关连接」实测 ~3ms（要开 -shm 并抢 shm 锁），
# 命中路径要压到 <1ms 就必须复用连接；复用后单次 SELECT 是 ~0.007ms。
_local = threading.local()

_stats_lock = threading.Lock()
_stats = {"hit": 0, "miss": 0, "skip": 0}


# ---------------------------------------------------------------- 位置与指纹

def cache_path(data_dir: Path | None = None) -> Path:
    """缓存库的位置：`<data_dir>/annual_report/scan_cache.sqlite`。

    `data_dir` 为空时按 Familiar 的老规矩推（`PAM_HOME` → `~/.pam`），只算路径、不建目录、不建库。
    """
    if data_dir is None:
        base = Path(os.environ.get("PAM_HOME") or "~/.pam")
    else:
        base = Path(data_dir)
    return base.expanduser() / STATE_SUBDIR / DB_NAME


def _resolve(cache: Any) -> Path | None:
    """把调用方传进来的 `cache` 收敛成库路径：`None` → 直通；Path/str → 它自己；对象 → 它的 path 字段。

    `None` 是契约里的「关掉缓存」开关；认不出的对象也按关掉处理（宁可多扫一次，不许抛）。
    """
    if cache is None:
        return None
    if isinstance(cache, (str, os.PathLike)):
        return Path(cache)
    for attr in ("path", "db_path", "sqlite_path"):
        value = getattr(cache, attr, None)
        if isinstance(value, (str, os.PathLike)):
            return Path(value)
    return None


def _fingerprint(path: Path | str) -> tuple[int, int] | None:
    """文件的 `(size, mtime_ns)`；读不到（不存在 / 权限）→ `None`（这次既不命中也不写）。"""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return int(st.st_size), int(st.st_mtime_ns)


def _count(kind: str) -> None:
    with _stats_lock:
        _stats[kind] = _stats.get(kind, 0) + 1


def stats() -> dict[str, int]:
    """进程内计数：`{"hit": 命中次数, "miss": 未命中次数, "skip": 缓存不可用而直通的次数}`（census §6.4 取证用）。"""
    with _stats_lock:
        return dict(_stats)


def reset_stats() -> None:
    """清零计数器（每次扫盘开始时调一次，`scan.cache_hit / cache_miss` 就是这一轮的数）。"""
    with _stats_lock:
        for key in _stats:
            _stats[key] = 0


# ---------------------------------------------------------------- 连接与建表

def _is_busy_error(exc: BaseException) -> bool:
    """区分瞬时锁争用（BUSY/LOCKED）与文件损坏：锁争用绝不能触发坏库隔离。"""
    code = getattr(exc, "sqlite_errorcode", None)
    if code in _BUSY_CODES:
        return True
    msg = str(exc).lower()
    return "locked" in msg or "busy" in msg


def _is_corrupt_error(exc: BaseException) -> bool:
    """只有明确的 SQLite 损坏/非库文件错误才允许隔离挪走旧库。"""
    if _is_busy_error(exc):
        return False
    code = getattr(exc, "sqlite_errorcode", None)
    if code in _CORRUPT_CODES:
        return True
    msg = str(exc).lower()
    return any(tok in msg for tok in ("malformed", "not a database", "corrupt", "file is encrypted"))


def _connect(db: Path) -> sqlite3.Connection | None:
    try:
        conn = sqlite3.connect(str(db), timeout=_TIMEOUT_S, check_same_thread=False)
        conn.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
        return conn
    except DB_ERRORS as exc:  # 目录没权限 / 路径是目录 / 驱动下不来：当作缓存不可用
        log.debug("scan_cache 打不开 %s：%r", db, exc)
        return None


def _is_schema_current(conn: sqlite3.Connection) -> bool:
    """纯只读检查：父进程已建好表且版本一致时，worker 跳过 WAL/DDL/DELETE 写事务，避免多进程首开撞锁。"""
    try:
        row = conn.execute(f"SELECT value FROM {_META} WHERE key='schema_ver'").fetchone()
        if row is None or str(row[0]) != str(CACHE_SCHEMA):
            return False
        tbl = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (_TABLE,)).fetchone()
        return tbl is not None
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return False
        raise


def _prepare(conn: sqlite3.Connection, *, force_wal: bool = False) -> None:
    """建表 + 校版本戳；`schema_ver` 与 `CACHE_SCHEMA` 不符就把旧行整表清掉。任何 sqlite3 错误往上抛，由 `_open` 兜。"""
    conn.execute("PRAGMA synchronous=NORMAL")
    if not force_wal and _is_schema_current(conn):
        return
    conn.execute("PRAGMA journal_mode=WAL")  # 读写不互斥：扫盘并发命中时读不会被写锁住
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {_TABLE} ("
        " source_id TEXT NOT NULL,"
        " path TEXT NOT NULL,"
        " year INTEGER NOT NULL,"
        " schema_ver INTEGER NOT NULL,"
        " size INTEGER NOT NULL,"
        " mtime_ns INTEGER NOT NULL,"
        " payload TEXT NOT NULL,"
        " stored_at REAL NOT NULL,"
        " PRIMARY KEY (source_id, path, year))"
    )
    conn.execute(f"CREATE TABLE IF NOT EXISTS {_META} (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    row = conn.execute(f"SELECT value FROM {_META} WHERE key='schema_ver'").fetchone()
    want = str(CACHE_SCHEMA)
    if row is None or str(row[0]) != want:
        # 老库（没有版本戳）或版本不符：整表重建，免得同一主键下混着两种结构的 payload
        if row is not None:
            log.debug("scan_cache 版本 %s → %s，整表重建：%s", row[0], want, "")
        conn.execute(f"DELETE FROM {_TABLE}")
        conn.execute(f"INSERT OR REPLACE INTO {_META}(key, value) VALUES('schema_ver', ?)", (want,))
    conn.execute(f"DELETE FROM {_TABLE} WHERE schema_ver<>?", (CACHE_SCHEMA,))  # 清掉版本戳对、行却过期的残留
    conn.commit()


def prepare_cache(cache: Any) -> bool:
    """由父进程在启动扫描进程池前单次初始化 WAL 与 schema，避免多 worker 首开并发 DDL/切 WAL 撞锁。"""
    db = _resolve(cache)
    if db is None:
        return False
    conn = _open(db, heal=True, force_wal=True)
    if conn is None:
        return False
    _close(conn)
    return True


def _quarantine(db: Path) -> bool:
    """把确认已损坏的库改名挪开（连同 `-wal` / `-shm`），下一轮从空库重建。失败就当没这回事。"""
    try:
        if db.exists() and db.stat().st_size > 0:
            target = db.with_name(f"{db.name}.corrupt-{int(time.time())}")
            db.rename(target)
            log.debug("scan_cache 文件已坏，挪到 %s 后重建", target)
        for suffix in ("-wal", "-shm"):
            side = db.with_name(db.name + suffix)
            if side.exists():
                side.unlink()
        return True
    except OSError as exc:
        log.debug("scan_cache 坏库挪不动（%s）：%r", db, exc)
        return False


def _open(db: Path, *, heal: bool = True, force_wal: bool = False) -> sqlite3.Connection | None:
    """开连接；第一次见到这个库时建表 + 校版本（本进程内只做一次）。仅在明确损坏时隔离重建，锁冲突绝不隔离。"""
    key = str(db)
    with _prepare_lock:
        ready = (not force_wal) and (key in _prepared)
    if not ready:
        try:
            db.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:  # 只读目录 / 路径被占：缓存不可用，直连解析
            log.debug("scan_cache 建不了目录 %s：%r", db.parent, exc)
            return None
    conn = _connect(db)
    if conn is None:
        return None
    if ready:
        return conn
    last_exc: BaseException | None = None
    for attempt in range(3):
        try:
            _prepare(conn, force_wal=force_wal)
            last_exc = None
            break
        except SQLITE_ERRORS as exc:
            last_exc = exc
            if _is_busy_error(exc) and attempt < 2:
                time.sleep(0.05 * (attempt + 1))
                continue
            break
    if last_exc is not None:
        conn.close()
        log.debug("scan_cache 建表/校版本失败 %s：%r", db, last_exc)
        if not heal or not _is_corrupt_error(last_exc) or not _quarantine(db):
            return None
        conn = _connect(db)
        if conn is None:
            return None
        try:
            _prepare(conn, force_wal=True)
        except SQLITE_ERRORS as exc2:
            conn.close()
            log.debug("scan_cache 重建仍失败 %s：%r", db, exc2)
            return None
    with _prepare_lock:
        _prepared.add(key)
    return conn


def _close(conn: sqlite3.Connection | None) -> None:
    if conn is None:
        return
    try:
        conn.close()
    except SQLITE_ERRORS:  # 关不掉不影响结果
        pass


_MAX_PINNED_CONNS = 4


def _pinned() -> dict[str, tuple[int, sqlite3.Connection]]:
    """本线程的连接表（`路径 → (pid, 连接)`，按最近使用顺序保底上限 `_MAX_PINNED_CONNS`）。
    fork 出来的子进程 pid 变了，旧句柄一律不用；切到新库超过上限时主动关闭最久未用连接，避免 FD 泄漏。"""
    table = getattr(_local, "conns", None)
    if table is None:
        table = {}
        _local.conns = table
    return table


def _acquire(db: Path) -> sqlite3.Connection | None:
    """取本线程的库连接（没有就建）。建不出来 → `None`（调用方按缓存不可用处理）。"""
    key = str(db)
    pid = os.getpid()
    table = _pinned()
    entry = table.get(key)
    if entry is not None:
        if entry[0] == pid:
            table[key] = table.pop(key)  # 移到 LRU 尾部
            return entry[1]
        table.pop(key, None)  # fork 前留下的句柄：父进程的 fd，不许用
    conn = _open(db)
    if conn is None:
        return None
    while len(table) >= _MAX_PINNED_CONNS:
        oldest_key = next(iter(table))
        oldest = table.pop(oldest_key)
        if oldest[0] == pid:
            _close(oldest[1])
    table[key] = (pid, conn)
    return conn


def _forget(db: Path) -> None:
    """库出问题（读坏 / 被外部换掉 / 被别的进程重建）后：丢掉「已准备过」标记与本线程的连接，下次重新开 + 校版本。"""
    key = str(db)
    with _prepare_lock:
        _prepared.discard(key)
    conn = _pinned().pop(key, None)
    if conn is not None:
        _close(conn[1])


# ---------------------------------------------------------------- 序列化

def _dump(sessions: Sequence[Session]) -> str:
    """`list[Session]` → 一行 JSON。切片走 `types.slices_to_dicts`，字段名与 `Session.as_dict` 完全一致。"""
    rows: list[dict[str, Any]] = []
    for session in sessions:
        row = session.as_dict()
        row["slices"] = slices_to_dicts(session.slices)  # 唯一序列化入口（契约 §1.1）
        rows.append(row)
    return json.dumps(rows, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _loads(payload: Any) -> list[Session] | None:
    """JSON → `list[Session]`；结构不对 / 解不开 → `None`（当作未命中）。坏行由 `Session.from_dict` 自己退默认值。"""
    if not isinstance(payload, str):
        return None
    try:
        rows = json.loads(payload)
    except (ValueError, TypeError):
        return None
    if not isinstance(rows, list):
        return None
    out: list[Session] = []
    for row in rows:
        if not isinstance(row, dict):
            return None
        # 结构闸：当前版本的行必须显式带 identity + provenance 两键（哪怕值都是 null）。
        # 只升版本戳而 payload 仍是旧结构的残留 / 手工改过的坏行，同样按未命中重解析。
        if "project_identity" not in row or "project_identity_provenance" not in row:
            return None
        if row.get("project_identity") is not None and ProjectIdentity.from_dict(row.get("project_identity")) is None:
            return None
        if (row.get("project_identity_provenance") is not None
                and ProjectIdentityProvenance.from_dict(row.get("project_identity_provenance")) is None):
            return None
        try:
            out.append(Session.from_dict(row))
        except (TypeError, ValueError):  # 兜一层：from_dict 已经尽力柔软，真解不开就算这次没缓存
            return None
    return out


# ---------------------------------------------------------------- 公开面

def load(cache: Any, *, source_id: str, path: Path, year: int) -> list[Session] | None:
    """读缓存：六项键全等 → `list[Session]`（可能是空列表）；未命中 / 缓存不可用 → `None`。"""
    db = _resolve(cache)
    if db is None:
        _count("skip")
        return None
    stamp = _fingerprint(path)
    if stamp is None:
        _count("skip")
        return None
    size, mtime_ns = stamp
    conn = _acquire(db)
    if conn is None:
        _count("skip")
        return None
    try:
        row = conn.execute(
            f"SELECT {_COLS} FROM {_TABLE} WHERE source_id=? AND path=? AND year=?",
            (str(source_id), str(path), int(year)),
        ).fetchone()
    except SQLITE_ERRORS as exc:
        if not _is_busy_error(exc):
            _forget(db)  # 非锁冲突：断开重开（仅确认损坏时由 `_open` 隔离重建）
        log.debug("scan_cache 读失败 %s：%r", db, exc)
        _count("skip")
        return None
    if row is None:
        _count("miss")
        return None
    schema_ver, row_size, row_mtime_ns, payload = row
    if int(schema_ver or 0) != CACHE_SCHEMA or int(row_size or 0) != size or int(row_mtime_ns or 0) != mtime_ns:
        _count("miss")  # 文件被改过 / 老版本行：重解析后由 store 覆盖写
        return None
    sessions = _loads(payload)
    if sessions is None:
        _count("miss")
        return None
    _count("hit")
    return sessions


def store(cache: Any, *, source_id: str, path: Path, year: int, sessions: list[Session]) -> None:
    """写缓存：按 `(source_id, path, year)` 覆盖写一行，六项键全部落库。任何失败都咽掉（缓存写不进去不影响结果）。"""
    db = _resolve(cache)
    if db is None:
        return
    stamp = _fingerprint(path)
    if stamp is None:
        return
    size, mtime_ns = stamp
    try:
        payload = _dump(sessions)
    except (TypeError, ValueError) as exc:  # 序列化不出来（极端脏数据）：这一条不缓存
        log.debug("scan_cache 序列化失败 %s：%r", path, exc)
        return
    conn = _acquire(db)
    if conn is None:
        return
    for attempt in range(2):
        try:
            conn.execute(
                f"INSERT OR REPLACE INTO {_TABLE} (source_id, path, year, schema_ver, size, mtime_ns, payload, stored_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (str(source_id), str(path), int(year), CACHE_SCHEMA, size, mtime_ns, payload, time.time()),
            )
            conn.commit()
            return
        except SQLITE_ERRORS as exc:
            if _is_busy_error(exc):
                if conn.in_transaction:
                    try:
                        conn.rollback()
                    except SQLITE_ERRORS:
                        pass
                if attempt == 0:
                    time.sleep(0.05)
                    continue
                log.debug("scan_cache 写锁忙跳过 %s：%r", db, exc)
                return
            _forget(db)
            log.debug("scan_cache 写失败 %s：%r", db, exc)
            return


def clear(cache: Any) -> None:
    """隐私范围变化 / 屏蔽生效时清空解析缓存，旧正文、原话与来源不能再留在磁盘缓存里。"""
    db = _resolve(cache)
    if db is None:
        return
    conn = _acquire(db)
    if conn is None:
        return
    try:
        conn.execute(f"DELETE FROM {_TABLE}")
        conn.commit()
    except SQLITE_ERRORS:
        _forget(db)


def discard(cache: Any, *, source_id: str, path: Path, year: int) -> None:
    """删除一条不再符合当前屏蔽范围的缓存行（只为清掉旧内容；任何库错误静默降级）。"""
    db = _resolve(cache)
    if db is None:
        return
    conn = _acquire(db)
    if conn is None:
        return
    try:
        conn.execute(
            f"DELETE FROM {_TABLE} WHERE source_id=? AND path=? AND year=?",
            (str(source_id), str(path), int(year)),
        )
        conn.commit()
    except SQLITE_ERRORS as exc:
        _forget(db)
        log.debug("scan_cache 清理失败 %s：%r", db, exc)


def get_or_parse(cache: Any, *, source_id: str, path: Path, year: int,
                 parse: Callable[[], list[Session]],
                 keep: Callable[[list[Session]], bool] | None = None,
                 sanitize: Callable[[list[Session]], list[Session]] | None = None,
                 bypass_cache: bool = False) -> list[Session]:
    """缓存命中就读回，未命中就 `parse()` 并按当前指纹回写。

    `keep` 是隐私过滤谓词：被屏蔽 cwd 的内容不落缓存；旧缓存命中时若已不合规，先清掉该行。
    `bypass_cache=True`：跳过旧缓存读取、强制重新解析并把最新结果写回缓存（force 重扫用）。
    全程静默降级：本函数只可能因为 `parse()` 自己抛而抛。
    """
    if _resolve(cache) is None:  # cache=None：等价直通（不打库、不计命中）
        return list(parse() or [])

    if bypass_cache:
        _count("miss")
        cached = None
    else:
        try:
            cached = load(cache, source_id=source_id, path=path, year=year)
        except CACHE_ERRORS as exc:  # load 自己已兜到底，这里再兜一层：缓存层的坏库 / 坏行 / 脏 payload 都不许打断扫盘
            log.debug("scan_cache 命中检查异常 %s：%r", path, exc)
            cached = None
    if cached is not None:
        if keep is None or keep(cached):
            return list(sanitize(cached)) if sanitize is not None else cached
        try:
            discard(cache, source_id=source_id, path=path, year=year)
        except CACHE_ERRORS as exc:
            log.debug("scan_cache 清理不合规缓存异常 %s：%r", path, exc)
        return cached

    sessions = list(parse() or [])
    if sanitize is not None:
        # 只把清洗后的安全段落盘；本次返回完整解析结果，由聚合层统一过滤并计入 blocked_sessions。
        safe = list(sanitize(sessions))
        if safe:
            try:
                store(cache, source_id=source_id, path=path, year=year, sessions=safe)
            except CACHE_ERRORS as exc:
                log.debug("scan_cache 回写异常 %s：%r", path, exc)
        return sessions
    if keep is not None and not keep(sessions):
        return sessions
    try:
        store(cache, source_id=source_id, path=path, year=year, sessions=sessions)
    except CACHE_ERRORS as exc:  # 同上：序列化 / 库写失败只丢缓存
        log.debug("scan_cache 回写异常 %s：%r", path, exc)
    return sessions


def store_many(cache: Any, entries: Iterable[tuple[str, Path, int, list[Session]]]) -> None:
    """批量写（可选）：一次事务写多行，参数是 `(source_id, path, year, sessions)` 的可迭代。失败同样静默。"""
    db = _resolve(cache)
    if db is None:
        return
    rows: list[tuple] = []
    for source_id, path, year, sessions in entries:
        stamp = _fingerprint(path)
        if stamp is None:
            continue
        try:
            payload = _dump(sessions)
        except (TypeError, ValueError):
            continue
        rows.append((str(source_id), str(path), int(year), CACHE_SCHEMA, stamp[0], stamp[1], payload, time.time()))
    if not rows:
        return
    conn = _acquire(db)
    if conn is None:
        return
    for attempt in range(2):
        try:
            conn.executemany(
                f"INSERT OR REPLACE INTO {_TABLE} (source_id, path, year, schema_ver, size, mtime_ns, payload, stored_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            conn.commit()
            return
        except SQLITE_ERRORS as exc:
            if _is_busy_error(exc):
                if conn.in_transaction:
                    try:
                        conn.rollback()
                    except SQLITE_ERRORS:
                        pass
                if attempt == 0:
                    time.sleep(0.05)
                    continue
                log.debug("scan_cache 批量写锁忙跳过 %s：%r", db, exc)
                return
            _forget(db)
            log.debug("scan_cache 批量写失败 %s：%r", db, exc)
            return
