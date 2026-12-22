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
    return [r[0] for r in cur if hit(" ".join(str(x or "") for x in r[1:]))]


def scan_hits(db_path: str, table: str, cols: tuple[str, ...], where: str, spec: tuple, workers: int = 1) -> list[int]:
    """（子进程里）只读打开库，按 rowid 逐行比，返回命中的 rowid（升序）。比对输入是 forget_run.spec 给的 (说法, 遮掉的名字, 原文句子, 阈值)，
    备份包是 ("fp", 说法, 指纹)。workers > 1 且表够大：按 rowid 切成段，由 workers 个工作进程并行比（各段读自己的只读连接）。"""
    from .forget_run import make_hit

    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)
    try:
        lo, hi = (c.execute(f'SELECT MIN(rowid), MAX(rowid) FROM "{table}"').fetchone() or (None, None))
        if workers <= 1 or lo is None or hi - lo < PAR_MIN_ROWS:
            return _scan(c, make_hit(*spec), table, cols, where, None)
    finally:
        c.close()
    import concurrent.futures as cf
    import multiprocessing as mp

    n = workers * SEG_PER_WORKER
    step = -(-(hi - lo + 1) // n)
    segs = [(a, min(a + step, hi + 1)) for a in range(lo, hi + 1, step)]
    with cf.ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn"), initializer=_seg_init, initargs=(db_path, table, cols, where, spec)) as ex:
        return [r for part in ex.map(_seg_scan, segs) for r in part]


_SEG: dict[str, Any] = {}


def _seg_init(db_path: str, table: str, cols: tuple[str, ...], where: str, spec: tuple) -> None:
    """工作进程起来时做一次：造命中判断（指纹表、三字组索引只建一回）、开只读连接。"""
    from .forget_run import make_hit

    _SEG.update(c=sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=60), hit=make_hit(*spec), table=table, cols=cols, where=where)


def _seg_scan(seg: tuple[int, int]) -> list[int]:
    return _scan(_SEG["c"], _SEG["hit"], _SEG["table"], _SEG["cols"], _SEG["where"], seg)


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
    """备份包副本（本进程已经在重活子进程里）：表不大返回 None（调用方原地比），大表直接在这里分段并行比。"""
    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)
    try:
        top = c.execute(f'SELECT MAX(rowid) FROM "{table}"').fetchone()
    except sqlite3.Error:
        return None
    finally:
        c.close()
    if not top or (top[0] or 0) < SCAN_MIN_ROWS:
        return None
    return scan_hits(db_path, table, cols, where, spec, scan_workers())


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


