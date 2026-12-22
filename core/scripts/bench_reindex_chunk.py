"""重建检索索引的分块大小怎么选（M41）：在数据目录副本上，每个 N 先删掉一批索引行造出「要补」的量，
再起子进程跑 reindex_fts(chunk=N)，同时本进程每 20 ms 抢一次写锁（BEGIN IMMEDIATE + 写 kv + COMMIT）记等待时间。
输出每个 N 的总耗时和写锁等待最大 / p99。用法：python bench_reindex_chunk.py <数据目录> [--drop 30000] [--sizes 500,1000,2000,5000]
数据目录只读副本即可（脚本直接改它的 memory_fts 和 kv：用副本！）。"""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import sqlite3
import statistics
import threading
import time
from pathlib import Path


def run_reindex(db: str, ws: str, chunk: int, q) -> None:
    from pam.mem import heavy_workers

    t0 = time.monotonic()
    n = heavy_workers.reindex_fts(db, ws, (), chunk)
    q.put((n, time.monotonic() - t0))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("data")
    ap.add_argument("--drop", type=int, default=30000)
    ap.add_argument("--sizes", default="500,1000,2000,5000")
    a = ap.parse_args()
    db = str(Path(a.data) / "pam.db")
    ws = str(Path(a.data) / "workspace")
    out = []
    for n in [int(x) for x in a.sizes.split(",")]:
        c = sqlite3.connect(db, isolation_level=None, timeout=60)
        c.execute("PRAGMA busy_timeout=60000")
        c.execute("CREATE TABLE IF NOT EXISTS bench_kv(k TEXT PRIMARY KEY, v TEXT)")
        # 线上待整理条目占索引九成多；这份快照的条目都整理过（不进索引），所以先把 drop 条标成待整理（副本里），每个 N 前清空条目索引，让重建要补 drop 行
        c.execute("UPDATE memory_items SET consolidated=0 WHERE rowid IN (SELECT rowid FROM memory_items LIMIT ?)", (a.drop,))
        c.execute("DELETE FROM memory_fts WHERE kind='item'")
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        waits: list[float] = []
        stop = threading.Event()

        def probe() -> None:
            p = sqlite3.connect(db, isolation_level=None, timeout=60)
            p.execute("PRAGMA busy_timeout=60000")
            i = 0
            while not stop.is_set():
                t = time.monotonic()
                p.execute("BEGIN IMMEDIATE")
                waits.append(time.monotonic() - t)
                p.execute("INSERT OR REPLACE INTO bench_kv(k,v) VALUES('x',?)", (str(i),))
                p.execute("COMMIT")
                i += 1
                time.sleep(0.02)
            p.close()

        th = threading.Thread(target=probe)
        th.start()
        time.sleep(0.3)
        ctx = mp.get_context("spawn")
        q = ctx.Queue()
        proc = ctx.Process(target=run_reindex, args=(db, ws, n, q))
        proc.start()
        rows, secs = q.get()
        proc.join()
        stop.set()
        th.join()
        c.close()
        ws_ms = sorted(w * 1000 for w in waits)
        r = {"chunk": n, "dropped": a.drop, "reindex_s": round(secs, 1), "probe_writes": len(waits),
             "wait_max_ms": round(ws_ms[-1]), "wait_p99_ms": round(ws_ms[int(len(ws_ms) * 0.99) - 1]), "wait_median_ms": round(statistics.median(ws_ms), 1)}
        print(json.dumps(r, ensure_ascii=False), flush=True)
        out.append(r)
    Path("bench_reindex_chunk.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
