# 补推表 events 的瘦身与保留（资源审计 2026-11-12 A1 / B1，docs/design/storage.md）。参数在 policies/retention.toml。
# 1. slim_event_in：0.3.9.38 以前的 event.in 把观察原文整段（单条最长 10 万字）写进 payload；原文本来就在 observations，按 obs_id 查。
#    升级后在后台按 seq 分批把旧行改成瘦身后的样子（inbox.wire_event，幂等），进度记 kv，不挡 Core 启动。
# 2. backfill_session_ids：events.session_id 列（删会话 / 删消息按它走索引，不再在写事务里 json_extract 扫全表）。旧行分批补，补完再建索引。
# 3. prune_events：至少留 keep_rows 行，并且 keep_days 天内的都留；更早的按 seq 从小往大每批 batch 行一个短事务删，批间让出。
#    按 seq 前缀删：一个会话最后一条 delta.message_start 还在，它之后的 delta.turn_done 也一定还在（agent.recovery.recover_turns 照常）；
#    断线重连只补最近 replay_max 条（gateway），keep_rows 要比它大。删完不 VACUUM：空页留给新写入重用（db_maint 照它自己的阈值归还）。
#    每批经主库 db.write() 一个短事务，批间释放库锁：主连接上的写者在库锁上公平排队，不在 SQLite busy 上干等。剩余欠账（过期条数、最早事件时间）由 events_backlog 进每小时 core.stats。
# 2. checkpoint：每轮 wal_checkpoint(PASSIVE)；没有回合在跑时 TRUNCATE。WAL 上限 journal_size_limit 由 db.DB 在开库时设。
# 3. 每天一次：工作区 tmp/ 里 7 天没动的文件删掉；升级前 / 迁移前快照超过 migration_backups.keep_days（默认 7）天自动清掉。
#    每轮：本机 Core 的 pam-core.log 超过 20 MB 就轮转（留 3 份）。
# 4. 每天一次：auth_tokens 里过期超过 keep_days_after_expiry 天（默认 7）的行删掉（policies/retention.toml [auth_tokens]；R-13 / M-14）。
# 5. prune_tables：登记表里写了 keep（store/tables.py 的 Keep）的表——workflow_steps / workflow_runs / task_runs / proactive_log——每小时一轮：
#    老过 blank_days 的行只清正文（行留着），老过 delete_days 的行整行删；每批 tables.batch 行一个短事务、批间让出，一轮最多 tables.max_batches 批。
#    每个 latest 分组（每个任务、每个工作流、每个 item_key）最新的一行永远留；guard 不满足的行（还在等复看的）不动。天数用户可在 familiar.env 改（PAM_KEEP_*，经 set_days_source 由 runtime.vars 登记读取）。
#    不在 Keep 里的表（usage 用量账、approvals / pay_* 审批付款、login_events）不清：账务与审计要用户拍板，见 docs/design/storage.md「高增长表保留期」。
# 其余都用单独的连接、在线程里跑（同 db_maint），主连接上的读照常，写最多等一批。
from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from ..base import design
from . import agent_sessions
from .db import journal_size_limit
from .tables import TABLES

if TYPE_CHECKING:
    from .db import DB
    from ..app import App

log = logging.getLogger("pam.db")

SID_INDEX = "ix_events_session"
DAILY_KEY = "storage.daily_at"
SIDECHAT_START_KEY = "storage.sidechat_retention_started_at"
SHOTS_DIR = "computer/shots"  # tools/computer/tool.py _save_b64 写截图的目录


def pol(key: str, default):
    return design.policy("retention").get(key, default)


def _connect(path: Path) -> sqlite3.Connection:
    c = sqlite3.connect(str(path), isolation_level=None, timeout=5, check_same_thread=False)
    c.execute("PRAGMA busy_timeout=5000")
    c.execute(f"PRAGMA journal_size_limit={journal_size_limit()}")
    return c


def _kv(c: sqlite3.Connection, key: str) -> str | None:
    r = c.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
    return r[0] if r else None


def _kv_set(c: sqlite3.Connection, key: str, value: str) -> None:
    c.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def _pause() -> None:
    time.sleep(float(pol("events.pause_ms", 50)) / 1000)


def _events_bounds(db: "DB", now: float) -> tuple[int, float]:
    """(seq 上界, ts 上界)：seq ≤ 前者且 ts < 后者的事件算过期。"""
    keep_days, keep_rows = float(pol("events.keep_days", 14)), int(pol("events.keep_rows", 50000))
    top = db.one("SELECT MAX(seq) AS top FROM events")["top"] or 0
    return top - keep_rows, now - keep_days * 86400


def prune_events(db: "DB", now: float, stop: Callable[[], bool] = lambda: False) -> dict:
    """删 keep_days 天以前、且不在最新 keep_rows 行里的事件。返回 {deleted, batches, upto}。
    每批经主库 db.write() 一个短事务，批间在锁外停 pause_ms：别的写者在库锁上排队、轮到就写，不在 SQLite busy 上干等。"""
    batch = int(pol("events.batch", 5000))
    bound, cutoff = _events_bounds(db, now)
    deleted = batches = 0
    upto = None
    while not stop():
        with db.write() as c:
            first = c.execute("SELECT seq, ts FROM events ORDER BY seq LIMIT 1").fetchone()
            if not first or first[0] > bound or first[1] >= cutoff:
                break
            hi = min(bound, first[0] + batch - 1)
            removed = c.execute("DELETE FROM events WHERE seq<=? AND ts<?", (hi, cutoff)).rowcount
        batches += 1
        if not removed:
            break
        deleted, upto = deleted + removed, hi
        _pause()
    return {"deleted": deleted, "batches": batches, "upto": upto}


def events_backlog(db: "DB", now: float) -> dict:
    """保留欠账（每小时 core.stats 报）：还没删掉的过期事件条数、库里最早一条事件的时间（没有事件为 None）。"""
    bound, cutoff = _events_bounds(db, now)
    row = db.one("SELECT COUNT(*) AS n FROM events WHERE seq<=? AND ts<?", (bound, cutoff))
    first = db.one("SELECT ts FROM events ORDER BY seq LIMIT 1")
    return {"events_expired_backlog": row["n"], "events_oldest_ts": first["ts"] if first else None}


def core_db_stats(db: "DB") -> dict:
    """每小时 core.stats 的库字段（loop_monitor 的 db_stats）：库锁度量 + 事件保留欠账。"""
    return {**db.lock_stats(), **events_backlog(db, time.time())}


_days_source: Callable[[str], int | None] | None = None


def set_days_source(fn: Callable[[str], int | None]) -> None:
    """保留天数的用户设置从哪里读：配置表在更高一层（conf / runtime），本模块不能 import，由 runtime.vars 加载时登记进来（同 diskspace.set_var_source）。
    fn(变量名) 返回 familiar.env 里写的（并且合格的）天数，没写返回 None。"""
    global _days_source
    _days_source = fn


def keep_days(var: str, default: int) -> int:
    """一个保留天数：用户在 familiar.env 里写了的优先，否则用登记表里的默认值；0 = 不清。"""
    v = _days_source(var) if var and _days_source else None
    return default if v is None else int(v)


def _stale(c: sqlite3.Connection, name: str, keep, cutoff: float, now: float, cols: list[str] | None) -> tuple[str, dict]:
    """哪些行该动：老过 cutoff、不是每个分组里最新的一行、guard 满足；cols 不空 = 只要还没清过正文的行。"""
    t = TABLES[name]
    fill = dict(t.blank_vals)
    where, args = [f'"{keep.col}"<:cut'], {"cut": cutoff, "now": now}
    if keep.latest:
        where.append(f'rowid NOT IN (SELECT rowid FROM (SELECT rowid, ROW_NUMBER() OVER (PARTITION BY "{keep.latest}" ORDER BY "{keep.col}" DESC, rowid DESC) AS rn FROM "{name}") WHERE rn=1)')
    if keep.guard:
        where.append(keep.guard)
    if cols is not None:
        todo = []
        for i, col in enumerate(cols):
            if fill.get(col) is None:
                todo.append(f'"{col}" IS NOT NULL')
            else:
                todo.append(f'("{col}" IS NOT NULL AND "{col}"<>:v{i})')
                args[f"v{i}"] = fill[col]
        where.append("(" + " OR ".join(todo) + ")")
    return " AND ".join(where), args


def prune_tables(path: Path, now: float, stop: Callable[[], bool] = lambda: False) -> dict:
    """按登记表（tables.Keep）清高增长表。返回 {表名: {blanked, deleted}}；没动的表不出现。"""
    batch, max_batches = int(pol("tables.batch", 1000)), int(pol("tables.max_batches", 100))
    out: dict = {}
    c = _connect(path)
    left = max_batches
    try:
        have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for name, t in TABLES.items():
            k = t.keep
            if k is None or name not in have:
                continue
            cols = [x[1] for x in c.execute(f'PRAGMA table_info("{name}")')]
            if k.col not in cols or (k.latest and k.latest not in cols):
                continue
            text = [x for x in t.text_cols if x in cols]
            fill = dict(t.blank_vals)
            dd, bd = keep_days(k.delete_var, k.delete_days), keep_days(k.blank_var, k.blank_days)
            for kind, days in (("deleted", dd), ("blanked", bd if text else 0)):  # 先删老的，免得白清一遍马上要删的正文
                if days <= 0:
                    continue
                if kind == "blanked" and dd and days >= dd:  # 清正文的天数不比整行删的早，就没有「只清正文」这一段
                    continue
                cond, args = _stale(c, name, k, now - days * 86400, now, text if kind == "blanked" else None)
                if kind == "blanked":
                    sets = ", ".join(f'"{x}"=:s{i}' for i, x in enumerate(text))
                    args.update({f"s{i}": fill.get(x) for i, x in enumerate(text)})
                    sql = f'UPDATE "{name}" SET {sets} WHERE rowid IN (SELECT rowid FROM "{name}" WHERE {cond} LIMIT :n)'
                else:
                    sql = f'DELETE FROM "{name}" WHERE rowid IN (SELECT rowid FROM "{name}" WHERE {cond} LIMIT :n)'
                args["n"] = batch
                while left > 0 and not stop():
                    c.execute("BEGIN IMMEDIATE")
                    try:
                        n = c.execute(sql, args).rowcount
                    except BaseException:
                        c.execute("ROLLBACK")
                        raise
                    c.execute("COMMIT")
                    if n <= 0:
                        break
                    left -= 1
                    out.setdefault(name, {}).setdefault(kind, 0)
                    out[name][kind] += n
                    _pause()
        return out
    finally:
        c.close()


def checkpoint(path: Path, idle: bool) -> list:
    """WAL 并回主库：平时 PASSIVE（不等读者、不挡写）；没有回合在跑时 TRUNCATE，WAL 文件缩回去。"""
    c = _connect(path)
    try:
        c.execute("PRAGMA busy_timeout=200")
        return list(c.execute(f"PRAGMA wal_checkpoint({'TRUNCATE' if idle else 'PASSIVE'})").fetchone())
    finally:
        c.close()


def sweep_tmp(root: Path, now: float, days: float | None = None, *, anchor: Path | None = None) -> dict:
    """工作区 tmp/ 里 days 天没动过的文件删掉（不跟符号链接、删之前不提交），删空了的子目录一起删。返回 {files, bytes}。"""
    days = float(pol("workspace.tmp_days", 7)) if days is None else days
    out = {"files": 0, "bytes": 0}
    if days <= 0 or root.is_symlink() or not root.is_dir():
        return out
    if anchor is not None:
        # os.walk does not follow child links, but it follows links leading to its start directory.
        relative_root = root.relative_to(anchor)
        if root.resolve() != anchor.resolve() / relative_root:
            return out
    cutoff = now - days * 86400
    for d, dirs, files in os.walk(root, topdown=False):
        for f in files:
            p = os.path.join(d, f)
            try:
                st = os.lstat(p)
                if st.st_mtime < cutoff:
                    os.unlink(p)
                    out["files"] += 1
                    out["bytes"] += st.st_size
            except OSError:
                continue
        if d != str(root):
            try:
                if not os.listdir(d) and os.lstat(d).st_mtime < cutoff:
                    os.rmdir(d)
            except OSError:
                pass
    return out


_ROTATE_WARNED: set[str] = set()


def rotate_log(path: Path | None, max_mb: float | None = None, keep: int | None = None) -> bool:
    """本机 Core 的 stdout / stderr 日志（launchd、Windows 客户端把它接到 <数据目录>/pam-core.log，只追加）：超过 max_mb 就
    依次挪成 .1 … .keep（最旧的丢掉），原文件截成 0。复制后截断（不换文件）：打开它的进程是追加写，截完接着从头写。
    先拿到可写句柄（= 确认能截）再挪名、复制：Windows 上 cmd 的重定向占着文件时拿不到，这时什么都不动（不白复制、不丢最旧的备份），
    同一个文件整个进程只记一次原因。"""
    max_b = int(float(pol("core_log.max_mb", 20) if max_mb is None else max_mb) * (1 << 20))
    keep = int(pol("core_log.keep", 3) if keep is None else keep)
    try:
        if path is None or not path.is_file() or path.stat().st_size <= max_b:
            return False
        try:
            f = open(path, "r+b")
        except OSError as e:
            if str(path) not in _ROTATE_WARNED:
                _ROTATE_WARNED.add(str(path))
                log.warning("%s 被别的进程占着、截不断，不轮转（由启动它的客户端在下次启动前轮转）：%s", path.name, e)
            return False
        with f:
            for i in range(keep - 1, 0, -1):
                old = path.with_name(f"{path.name}.{i}")
                if old.exists():
                    old.replace(path.with_name(f"{path.name}.{i + 1}"))
            if keep > 0:
                shutil.copyfile(path, path.with_name(f"{path.name}.1"))
            f.truncate(0)
        path.with_name(f"{path.name}.{keep + 1}").unlink(missing_ok=True)
        return True
    except OSError:
        log.warning("%s 轮转失败", path.name if path else "日志", exc_info=True)
        return False


def core_log(app: "App") -> Path | None:
    cfg = getattr(app, "cfg", None)
    return Path(cfg.data_dir) / "pam-core.log" if cfg is not None else None


def daily(app: "App", db: "DB", now: float) -> dict | None:
    """一天一次（kv storage.daily_at 记上次）：清工作区 tmp/、清后台命令的输出文件（<数据目录>/work/out/，保留期同 tmp/）、
    清过期很久的登录令牌、清过期的升级前 / 迁移前快照。"""
    last = float(db.kv_get(DAILY_KEY) or 0)
    if now - last < 86400:
        return None
    ws = getattr(app, "ws", None)
    workspace = Path(ws.root) if ws is not None else None
    out = {"tmp": sweep_tmp(workspace / "tmp", now, anchor=workspace) if workspace is not None else {"files": 0, "bytes": 0}}
    # C09-05：computer.* 截图落在 computer/shots/，只清这个 Core 自己写的目录，过期才删
    out["shots"] = sweep_tmp(workspace / SHOTS_DIR, now, float(pol("workspace.shots_days", 3)), anchor=workspace) if workspace is not None else {"files": 0, "bytes": 0}
    cfg = getattr(app, "cfg", None)
    data_dir = Path(cfg.data_dir) if cfg is not None else None
    out["cmd_out"] = sweep_tmp(data_dir / "work" / "out", now, anchor=data_dir) if data_dir is not None else {"files": 0, "bytes": 0}
    out["migration_backups"] = (
        agent_sessions.prune_upgrade_copies(data_dir, now, float(pol("migration_backups.keep_days", 7)))
        if data_dir is not None else {"removed": 0, "bytes": 0}
    )
    out["auth_tokens"] = app.auth.purge_expired(now)
    # 只记首次启用时间。会话清理由事件循环执行，不能在线程里操作运行中的回合。
    started = db.kv_get(SIDECHAT_START_KEY)
    if not started:
        started = str(now)
        db.kv_set(SIDECHAT_START_KEY, started)
    out["sidechat_started_at"] = float(started)
    db.kv_set(DAILY_KEY, str(now))
    if out["auth_tokens"]["deleted"]:
        log.info("登录令牌清理：删了 %d 行（过期超过 %s 天）", out["auth_tokens"]["deleted"], pol("auth_tokens.keep_days_after_expiry", 7))
    if out["tmp"]["files"]:
        log.info("工作区 tmp/ 清理：删了 %d 个文件，%.1f MB", out["tmp"]["files"], out["tmp"]["bytes"] / (1 << 20))
    if out["cmd_out"]["files"]:
        log.info("命令输出文件清理：删了 %d 个文件，%.1f MB", out["cmd_out"]["files"], out["cmd_out"]["bytes"] / (1 << 20))
    if out["migration_backups"]["removed"]:
        log.info("升级前 / 迁移前快照清理：删了 %d 份，释放 %.1f MB",
                 out["migration_backups"]["removed"], out["migration_backups"]["bytes"] / (1 << 20))
    return out


def _idle(app: "App") -> bool:
    return not app.agent.user_turn_active()


def tick(app: "App", db: "DB", stop: Callable[[], bool], now: float | None = None) -> dict:
    """db_maint 每小时调一次：清 events、checkpoint。有用户回合在跑就只做 checkpoint(PASSIVE)，删留到下一轮。"""
    out: dict = {}
    t = time.time() if now is None else now
    if _idle(app):
        out["prune"] = prune_events(db, t, stop)
        if out["prune"]["deleted"]:
            log.info("事件保留：删了 %d 条（seq ≤ %s，%d 批）", out["prune"]["deleted"], out["prune"]["upto"], out["prune"]["batches"])
        out["tables"] = prune_tables(db.path, t, stop)
        for name, r in out["tables"].items():
            log.info("表保留期：%s 清了正文 %d 行，删了 %d 行", name, r.get("blanked", 0), r.get("deleted", 0))
        if (d := daily(app, db, t)) is not None:
            out["daily"] = d
    out["checkpoint"] = checkpoint(db.path, _idle(app))
    out["core_log"] = rotate_log(core_log(app))
    return out
