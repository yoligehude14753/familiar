# 四处重活的落脚点（M41）：子进程里跑的模块顶层函数都在这里，调用方经 app.job_manager.heavy(kind, key, fn, *args) 提交（策略表 runs.toml [work.kinds.*]）。
# 这些函数只收路径 / 小参数、自己开库连接、只回小结果（命中的行号、条数、状态词）；业务逻辑各归原单元：
#   scan_hits      遗忘扫描（forget_run 的命中判断）            kind = forget_scan
#   reindex_fts    重建检索索引（memory 的 reindex，分块提交）    kind = memory_reindex
# 同步调用方（记忆操作线程里的钩子、reindex）经 heavy_sync 提交：把协程交回事件循环、本线程等结果，事件循环不被占。
# replay = safe 的类型（memory_reindex）：M33 重启后只把登记放回 queued、不落盘函数和参数，要靠调用方重新提交同一 (kind, key) 才接上——
#   索引是「只删改了的、补缺的」，幂等：下一次任何一次 reindex（启动时 app 的那一次、下一次写记忆）会把它补齐，不需要专门的重提。
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import hashlib
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("pam.heavy_workers")

SCAN_MIN_ROWS = 4000      # 表里行（按最大 rowid）少于这个数不值得起子进程：在本线程里扫
REINDEX_CHUNK = 1000      # 重建索引每提交一次的行数（daheng 实测补 3 万行：500 → 20 s、写锁最长等 0.37 s；1000 → 10.5 s、0.6 s；2000 → 9.4 s、0.68 s；5000 → 5.6 s、0.77 s；选 1000：耗时减半、等锁不到 0.6 s）
REINDEX_PAUSE_S = 0.12    # 块与块之间让出写锁的时间：SQLite 等锁的人隔一会儿（最长 100 ms）才再试，刚提交完马上又拿锁的话他们一直抢不到


async def submit(app: Any, kind: str, key: str, fn: Callable[..., Any], *args: Any, label: str = "") -> Any:
    """重活的唯一提交口（异步）：转给 app.job_manager.heavy。调用方都经这里，免得每处各写一遍 app.job_manager。"""
    return await app.job_manager.heavy(kind, key, fn, *args, label=label)


def off_loop(app: Any) -> "asyncio.AbstractEventLoop | None":
    """本线程不是事件循环线程、而且 app 的事件循环在跑：返回那个循环（可以把协程交给它、本线程等）；其余情况（脚本、测试、本身就在循环线程里）返回 None。"""
    loop = getattr(getattr(app, "bus", None), "_loop", None)
    if loop is None or not loop.is_running():
        return None
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return loop
    return None


def heavy_sync(app: Any, kind: str, key: str, fn: Callable[..., Any], *args: Any, label: str = "") -> Any:
    """同步代码（记忆操作线程、to_thread）里用：把重活交给事件循环里的重活执行器，本线程等结果。
    没有在跑的事件循环（脚本、测试）或本身就在事件循环线程里（不能自己等自己）：原样在本线程里做。"""
    loop = off_loop(app)
    if loop is None:
        return fn(*args)
    return asyncio.run_coroutine_threadsafe(submit(app, kind, key, fn, *args, label=label), loop).result()


# ---------- 1. 遗忘扫描 ----------
PAR_MIN_ROWS = 50000      # 行数（按最大 rowid）少于这个数不分段并行：起工作进程的开销（每个要 import 一遍 pam）大于省下的
SEG_PER_WORKER = 4        # 每个工作进程分到几段：段数多一点，各段文字长短不一也能均衡


def scan_workers() -> int:
    """大表比对一次开几个工作进程：min(CPU 核数的一半, 策略表 [work] scan_workers，至多 8)，至少 1。用户的机器核数少，所以取一半、有上限，不让一次遗忘把机器占满。"""
    import os

    from ..jobs import policy

    try:
        cap = int(policy.work("scan_workers", 4))
    except (TypeError, ValueError):
        cap = 4
    return max(1, min((os.cpu_count() or 2) // 2, cap, 8))


def _sql(table: str, cols: tuple[str, ...], where: str, ranged: bool) -> str:
    sel = ", ".join(f'"{x}"' for x in cols)
    conds = [f"({where})"] if where else []
    if ranged:
        conds.append("rowid >= ? AND rowid < ?")
    return f'SELECT rowid, {sel} FROM "{table}"' + (" WHERE " + " AND ".join(conds) if conds else "")


def _scan(c: sqlite3.Connection, hit: Callable[[str], bool], table: str, cols: tuple[str, ...], where: str, seg: tuple[int, int] | None) -> list[int]:
    cur = c.execute(_sql(table, cols, where, seg is not None), seg or ())
    if len(cols) == 1:  # 单列（观察正文冷表）别每行再造一次 " ".join 的临时串
        return [r[0] for r in cur if hit(str(r[1] or ""))]
    return [r[0] for r in cur if hit(" ".join(str(x or "") for x in r[1:]))]


_ScanItem = tuple[str, str, tuple[str, ...], str]
_Segment = tuple[int, _ScanItem, tuple[int, int] | None]


def scan_plan(items: list[_ScanItem], workers: int, batch: bool) -> list[list[_Segment]]:
    """只在叶进程里探查边界。各表分段交错分给至多 workers 个进程，不让一个进程独占一张大表。"""
    tasks: list[_Segment] = []
    for idx, item in enumerate(items):
        db_path, table, _, _ = item
        with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)) as c:
            try:
                lo, hi = c.execute(f'SELECT (SELECT MIN(rowid) FROM "{table}"), (SELECT MAX(rowid) FROM "{table}")').fetchone()
            except sqlite3.OperationalError as exc:
                if batch and str(exc).startswith("no such table:"):  # 部分库没有这张表
                    continue
                raise
        if lo is None and batch:
            continue
        if workers <= 1 or lo is None or hi - lo < PAR_MIN_ROWS:
            tasks.append((idx, item, None))
            continue
        step = -(-(hi - lo + 1) // (workers * SEG_PER_WORKER))
        for start in range(lo, hi + 1, step):
            tasks.append((idx, item, (start, min(start + step, hi + 1))))
    return [tasks[i::workers] for i in range(min(workers, len(tasks)))]


def scan_bundle(segments: list[_Segment], spec: tuple) -> list[tuple[int, list[int]]]:
    """每包只构造一次命中判断。每段重新开只读短连接，核验时能看见 WAL 的最新提交。"""
    from .forget_run import make_hit

    hit = make_hit(*spec)
    parts = []
    for idx, (db_path, table, cols, where), seg in segments:
        with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=60)) as c:
            parts.append((idx, _scan(c, hit, table, cols, where, seg)))
    return parts


def merge_hits(items: list[_ScanItem], parts: list[tuple[int, list[int]]]) -> dict[tuple[str, tuple[str, ...], str], list[int]]:
    keys = [(table, tuple(cols), where) for _, table, cols, where in items]
    out: dict[tuple[str, tuple[str, ...], str], list[int]] = {k: [] for k in keys}
    for idx, rows in parts:
        out[keys[idx]].extend(rows)
    for rows in out.values():
        rows.sort()
    return out


def scan_hits(db_path: str, table: str, cols: tuple[str, ...], where: str, spec: tuple, workers: int = 1) -> list[int]:
    """同步调用（包括已在子进程里的备份核验）原地扫描。并行调度只在 Core 的 Heavy 入口做。"""
    item = (db_path, table, cols, where)
    return scan_bundle([(0, item, None)], spec)[0][1]


def scan_hits_batch(items: list[_ScanItem], spec: tuple, workers: int = 1) -> dict[tuple[str, tuple[str, ...], str], list[int]]:
    """同步批量核验不创建进程，和并行路径共用分段、命中判断和结果合并。"""
    parts = []
    for bundle in scan_plan(items, max(1, workers), True):
        parts.extend(scan_bundle(bundle, spec))
    return merge_hits(items, parts)


def scan_rids(app: Any, table: str, cols: tuple[str, ...], where: str, spec: tuple) -> list[int] | None:
    """大表（行数 ≥ SCAN_MIN_ROWS）的命中行号，经 forget_scan 在子进程里比（大表再分段并行）；不大返回 None（调用方在本线程里扫）。"""
    try:
        top = app.db.one(f'SELECT MAX(rowid) AS n FROM "{table}"')
    except sqlite3.Error:
        return None
    if not top or (top["n"] or 0) < SCAN_MIN_ROWS:
        return None
    key = f"{table}:" + hashlib.sha1(json.dumps([cols, where, spec], ensure_ascii=False, default=str).encode()).hexdigest()[:12]
    return heavy_sync(app, "forget_scan", key, scan_hits, str(app.db.path), table, cols, where, spec, scan_workers(), label=f"遗忘扫描 {table}")


def scan_file(db_path: str, table: str, cols: tuple[str, ...], where: str, spec: tuple) -> list[int] | None:
    """备份包副本（本进程已经在重活子进程里）：表不大返回 None（调用方原地比），大表直接在这里比，不再派生子进程。"""
    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)
    try:
        top = c.execute(f'SELECT MAX(rowid) FROM "{table}"').fetchone()
    except sqlite3.Error:
        return None
    finally:
        c.close()
    if not top or (top[0] or 0) < SCAN_MIN_ROWS:
        return None
    return scan_hits(db_path, table, cols, where, spec)


# ---------- 2. 重建检索索引 ----------
def reindex_fts(db_path: str, ws_root: str, diary_rels: tuple[str, ...], chunk: int = REINDEX_CHUNK) -> int:
    """（子进程里）重建检索索引：自己开写连接，每 chunk 行提交一次。返回索引行数。"""
    from .memory import index_rows, sync_index

    c = sqlite3.connect(db_path, isolation_level=None, timeout=30)
    try:
        c.execute("PRAGMA busy_timeout=30000")
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        io = _SubIo(c)
        rows = index_rows(Path(ws_root), diary_rels, io.read)
        return sync_index(rows, io.read, io.write, chunk, REINDEX_PAUSE_S)
    finally:
        c.close()


class _SubIo:
    """子进程里的读写：读直接用连接，写每次 BEGIN IMMEDIATE … COMMIT（一块一个事务）。"""

    def __init__(self, c: sqlite3.Connection):
        self.c = c

    def read(self, sql: str, args: tuple | list = ()) -> list[tuple]:
        return self.c.execute(sql, args).fetchall()

    def write(self):
        from contextlib import contextmanager

        @contextmanager
        def cm():
            self.c.execute("BEGIN IMMEDIATE")
            try:
                yield self.c
            except BaseException:
                self.c.execute("ROLLBACK")
                raise
            self.c.execute("COMMIT")
        return cm()
