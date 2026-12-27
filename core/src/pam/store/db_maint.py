# 库文件归还空闲页（bugs-0.3.9.1 K1）：入库清理删了 42 万行，pam.db 425 MB 里 393 MB 是空闲页，每日备份都按 425 MB 算。
# 1. 还是 auto_vacuum=NONE 的库：空闲页过半且超过 CONVERT_MIN_MB 时切到 INCREMENTAL（要一次 VACUUM）。在用的数据不超过 CONVERT_NOW_MAX_MB 时随时做
#    （daheng 线上库副本实测：在用 31.5 MB，VACUUM 0.14 s，405 MiB → 26.7 MiB；期间另一连接的写最长等 68 ms，读不受影响），更大的库只在深夜 WINDOW 里做。
# 2. 已是 INCREMENTAL：空闲页超过 INCR_MIN_MB 就 incremental_vacuum 分批归还（每批 INCR_PAGES 页一个短写事务，批间让出；副本实测每批 8–13 ms）。
# 做完 wal_checkpoint(TRUNCATE)，库文件和 WAL 才真的变小；有读者占着就留到下次。
# 用单独的连接在后台线程里跑：主连接（DB._lock）上的读照常，写最多等一批或一次 VACUUM。
# 外部内容全文索引（messages_fts 等）按 rowid 对应原表：VACUUM 只给「没有 INTEGER PRIMARY KEY 也没有任何索引」的表重排 rowid，这些原表都有主键索引；哪张不满足就不做 VACUUM。
from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
import time
from datetime import datetime, tzinfo
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from . import retention

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.db")

MB = 1 << 20
CONVERT_MIN_MB = 100
CONVERT_MIN_RATIO = 0.5
CONVERT_NOW_MAX_MB = 128
WINDOW = (3, 5)  # 本地时间 [3:00, 5:00)
INCR_MIN_MB = 16
INCR_PAGES = 1024
PAUSE_S = 0.05
FIRST_DELAY_S = 300
INTERVAL_S = 3600
CHECKPOINT_INTERVAL_S = 5.0
_CONTENT = re.compile(r"""content\s*=\s*['"]([^'"]+)['"]""", re.I)


def stats(c: sqlite3.Connection) -> dict:
    ps, pages, free, av = (c.execute(f"PRAGMA {p}").fetchone()[0] for p in ("page_size", "page_count", "freelist_count", "auto_vacuum"))
    return {"page_size": ps, "pages": pages, "free": free, "auto_vacuum": av,
            "free_mb": round(free * ps / MB, 1), "used_mb": round((pages - free) * ps / MB, 1)}


def _keeps_rowid(c: sqlite3.Connection, table: str) -> bool:
    if c.execute(f'PRAGMA index_list("{table}")').fetchall():
        return True
    pk = [r for r in c.execute(f'PRAGMA table_info("{table}")').fetchall() if r[5]]
    return len(pk) == 1 and (pk[0][2] or "").upper() == "INTEGER"


def rowid_unsafe(c: sqlite3.Connection) -> list[str]:
    """外部内容全文索引的原表里，VACUUM 会重排 rowid 的（没有 INTEGER PRIMARY KEY 也没有索引）。"""
    out = []
    for (sql,) in c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND sql LIKE 'CREATE VIRTUAL TABLE%'").fetchall():
        m = _CONTENT.search(sql or "")
        if m and c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (m.group(1),)).fetchone() and not _keeps_rowid(c, m.group(1)):
            out.append(m.group(1))
    return out


def run(path: Path, tz: tzinfo | None = None, stop: Callable[[], bool] = lambda: False, at: datetime | None = None) -> dict:
    """查一次、该做就做。返回 {action: none|wait_window|skipped|vacuum|incremental, before, after?, seconds?, batches?}。"""
    c = sqlite3.connect(str(path), isolation_level=None, timeout=5, check_same_thread=False)
    try:
        s = stats(c)
        out: dict = {"before": s}
        t0 = time.monotonic()
        if s["auto_vacuum"] == 0:
            if s["free_mb"] < CONVERT_MIN_MB or s["free"] < CONVERT_MIN_RATIO * s["pages"]:
                return {**out, "action": "none"}
            hour = (at or datetime.now(tz)).hour
            if s["used_mb"] > CONVERT_NOW_MAX_MB and not WINDOW[0] <= hour < WINDOW[1]:
                return {**out, "action": "wait_window"}
            bad = rowid_unsafe(c)
            if bad:
                log.warning("库维护：%s 没有主键索引，VACUUM 会打乱全文索引的 rowid，不做", bad)
                return {**out, "action": "skipped", "tables": bad}
            c.execute("PRAGMA auto_vacuum=INCREMENTAL")
            c.execute("VACUUM")
            out["action"] = "vacuum"
        elif s["auto_vacuum"] == 2 and s["free_mb"] >= INCR_MIN_MB:
            n = 0
            for _ in range(s["free"] // INCR_PAGES + 2):
                if stop():
                    break
                c.execute("BEGIN IMMEDIATE")
                try:
                    c.execute(f"PRAGMA incremental_vacuum({INCR_PAGES})").fetchall()
                except BaseException:
                    c.execute("ROLLBACK")
                    raise
                c.execute("COMMIT")
                n += 1
                if not c.execute("PRAGMA freelist_count").fetchone()[0]:
                    break
                time.sleep(PAUSE_S)
            out.update(action="incremental", batches=n)
        else:
            return {**out, "action": "none"}
        out["seconds"] = round(time.monotonic() - t0, 2)
        c.execute("PRAGMA busy_timeout=200")  # TRUNCATE 等读者时占着写锁：等不到就留到下次，不卡主连接的写
        out["checkpoint"] = list(c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone())
        out["after"] = stats(c)
        return out
    finally:
        c.close()


def ws_gc(app: "App", at: datetime | None = None) -> bool:
    """深夜 WINDOW 里请工作区版本库整理一次（workspace.gc：每周最多一次、在它自己的提交线程里做，不等结果）。"""
    if not WINDOW[0] <= (at or datetime.now(app.tasks.tz)).hour < WINDOW[1]:
        return False
    app.ws.gc()
    return True


class Maint:
    """低频的空间整理、事件保留和 VACUUM，不占用检查点循环。"""

    def __init__(self, app: "App", stop: asyncio.Event):
        self.app, self.stop = app, stop

    async def beat(self) -> float:
        app = self.app
        db, jobs = app.db, app.job_manager
        errs = []
        try:
            ws_gc(app)
        except Exception as e:  # noqa: BLE001  版本库整理出错不拖死这条循环（下面两步照常做）
            errs.append(e)
        try:
            result = await jobs.thread(retention.tick, app, db, self.stop.is_set, kind="db_maint")
            if result and "daily" in result and not self.stop.is_set():
                await app.session_store.maintain_side_chats(result["daily"]["sidechat_started_at"], self.stop)
        except Exception as e:  # noqa: BLE001
            errs.append(e)
        adb = getattr(app, "agent_db", None)
        for path in [db.path] + ([adb.path] if adb is not None and adb.path != db.path and adb.path.exists() else []):
            try:
                r = await jobs.thread(run, path, app.tasks.tz, self.stop.is_set, kind="db_maint")
            except Exception as e:  # noqa: BLE001
                errs.append(e)
                continue
            if r["action"] in ("vacuum", "incremental"):
                b, a = r["before"], r["after"]
                log.info("库维护 %s（%s）：%.1f s，%s MB → %s MB（空闲 %s MB → %s MB）", r["action"], path.name, r["seconds"],
                         round(b["pages"] * b["page_size"] / MB, 1), round(a["pages"] * a["page_size"] / MB, 1), b["free_mb"], a["free_mb"])
        if errs:
            raise errs[0]
        return INTERVAL_S


async def checkpoint(app: "App") -> None:
    """检查点单独调度（pam.db + agent_sessions.db）；失败交给 Jobs 登记，主写连接不接管。"""
    adb = getattr(app, "agent_db", None)
    paths = [app.db.path] + ([adb.path] if adb is not None and adb.path != app.db.path and adb.path.exists() else [])
    busy_any = False
    for path in paths:
        busy, _, _ = await app.job_manager.thread(retention.checkpoint, path, False, kind="db_checkpoint")
        busy_any = busy_any or bool(busy)
    if busy_any:
        log.debug("后台 WAL 检查点遇到活跃读写，下拍再试")


def start(app: "App", stop: asyncio.Event) -> "asyncio.Task":
    """两个循环共用服务停止信号，由 JobManager 等待各自工作线程退出。"""
    db, jobs = app.db, app.job_manager
    if str(db.path) != ":memory:":
        jobs.loop("db_checkpoint_loop", lambda: checkpoint(app), every_s=CHECKPOINT_INTERVAL_S,
                  stop=stop, mode="wait", grace_s=5.0)
        db.delegate_checkpoints()
    return jobs.loop("db_maint_loop", Maint(app, stop).beat, every_s=INTERVAL_S,
                     first_delay_s=FIRST_DELAY_S, stop=stop, mode="wait", grace_s=5.0)
