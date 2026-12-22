#!/usr/bin/env python3
# 干什么：在一份库副本上度量「读写同抢一把库锁」到底卡不卡事件循环线程：一个线程模拟事件循环（跑 asyncio、同步调 db.one/all/kv_get），
#   几个后台线程按设定的节奏写库；同一份负载在「现状（读也拿 _lock）」和「读池（原型：读走独立只读连接，不拿 _lock）」下各跑一遍，
#   报读延迟 p50/p99/max、读等锁超过 50 ms 的次数（用 DB 自带的 lock_stats，M07 的等锁计数）。
# 怎么跑：cd core && uv run --frozen python scripts/bench_db_lock.py <库副本.db> [--seconds 20] [--out 结果.json]
#   库副本会被改（写的是 bench 自己建的 _bench_w 表和 kv 里的 bench.* 键），每次从干净副本拷；严禁对线上库或 pam-stable-* 直接跑。
# 负载档位：short = 3 个线程各约 100 次/s 的单行写（消息 / 用量 / 键值）；medium = 再加每秒一次 300 行的批量写事务；
#   long = 再加每 5 秒一次持锁 1.5 s 的大事务（拿它当「少数几个超长写事务」的最坏情形）。
from __future__ import annotations

import argparse
import asyncio
import json
import queue
import sqlite3
import statistics
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from pam.store.db import DB  # noqa: E402

READERS = 4


def attach_pool(db: DB) -> None:
    """读池原型（和 X21 任务书第 4 节同形）：N 个 query_only 连接放进 Queue；写事务所属线程的读仍走写连接。"""
    q: queue.Queue = queue.Queue()
    for _ in range(READERS):
        c = sqlite3.connect(str(db.path), isolation_level=None, check_same_thread=False, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA query_only=1")
        q.put(c)
    owner = {"tid": None}
    orig_write = db.write.__func__

    from contextlib import contextmanager

    @contextmanager
    def write(self):
        outer = owner["tid"] is None
        with orig_write(self) as c:
            if outer:
                owner["tid"] = threading.get_ident()
            try:
                yield c
            finally:
                if outer:
                    owner["tid"] = None

    def all_(self, sql, args=()):
        if owner["tid"] == threading.get_ident():
            with self._lock:
                return [dict(r) for r in self.conn.execute(sql, args).fetchall()]
        c = q.get()
        try:
            return [dict(r) for r in c.execute(sql, args).fetchall()]
        finally:
            q.put(c)

    def one_(self, sql, args=()):
        rows = all_(self, sql, args)
        return rows[0] if rows else None

    DB.write, DB.all, DB.one = write, all_, one_
    # kv_get 走 one，已跟着变


def read_mix(db: DB, session_ids: list[str], i: int) -> None:
    n = i % 4
    if n == 0:
        db.kv_get("bench.k%d" % (i % 50))
    elif n == 1:
        db.all("SELECT session_id, title, updated_at FROM sessions ORDER BY updated_at DESC LIMIT 50")
    elif n == 2:
        sid = session_ids[i % len(session_ids)]
        db.all("SELECT message_id, role, created_at FROM messages WHERE session_id=? ORDER BY created_at DESC LIMIT 40", (sid,))
    else:
        db.one("SELECT COUNT(*) n FROM _bench_w WHERE g=?", (i % 7,))


def run_case(path: Path, mode: str, profile: str, seconds: float) -> dict:
    db = DB(path)
    with db.write() as c:
        c.execute("CREATE TABLE IF NOT EXISTS _bench_w (id INTEGER PRIMARY KEY AUTOINCREMENT, g INTEGER, v TEXT)")
        c.execute("CREATE INDEX IF NOT EXISTS _bench_w_g ON _bench_w(g)")
    sess = [r["session_id"] for r in db.all("SELECT session_id FROM sessions ORDER BY updated_at DESC LIMIT 50")] or ["none"]
    db._stats.__init__()  # 建表那一笔要等刚拷完的 2 GB 落盘（fsync），不算负载：计数清零后再开始
    if mode == "pool":
        attach_pool(db)
    stop = threading.Event()
    wcount = {"n": 0}

    def short_writer(k: int) -> None:
        i = 0
        while not stop.is_set():
            i += 1
            with db.write() as c:
                c.execute("INSERT INTO _bench_w(g, v) VALUES(?,?)", (i % 7, "x" * 200))
                if i % 3 == 0:
                    c.execute("INSERT INTO kv(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", ("bench.k%d" % (i % 50), str(i)))
            wcount["n"] += 1
            time.sleep(0.01)

    def medium_writer() -> None:
        while not stop.is_set():
            with db.write() as c:
                c.executemany("INSERT INTO _bench_w(g, v) VALUES(?,?)", [(j % 7, "y" * 400) for j in range(300)])
            time.sleep(1.0)

    def long_writer() -> None:
        while not stop.is_set():
            time.sleep(5.0)
            with db.write() as c:
                t0 = time.perf_counter()
                while time.perf_counter() - t0 < 1.5 and not stop.is_set():
                    c.executemany("INSERT INTO _bench_w(g, v) VALUES(?,?)", [(j % 7, "z" * 400) for j in range(200)])

    ths = [threading.Thread(target=short_writer, args=(k,), daemon=True) for k in range(3)]
    if profile in ("medium", "long"):
        ths.append(threading.Thread(target=medium_writer, daemon=True))
    if profile == "long":
        ths.append(threading.Thread(target=long_writer, daemon=True))
    lat: list[float] = []
    loop_lag: list[float] = []

    async def loop_main() -> None:
        end = time.monotonic() + seconds
        i = 0
        while time.monotonic() < end:
            t0 = time.perf_counter()
            read_mix(db, sess, i)  # 同步读，和线上事件循环里直接调 db.one 一样
            lat.append((time.perf_counter() - t0) * 1000)
            i += 1
            t1 = time.monotonic()
            await asyncio.sleep(0.005)
            loop_lag.append((time.monotonic() - t1 - 0.005) * 1000)

    for t in ths:
        t.start()
    time.sleep(0.3)
    asyncio.run(loop_main())
    stop.set()
    for t in ths:
        t.join(timeout=5)
    st = db.lock_stats()
    lat.sort()
    out = {
        "mode": mode, "profile": profile, "reads": len(lat), "writes": wcount["n"],
        "read_p50_ms": round(statistics.median(lat), 3), "read_p99_ms": round(lat[int(len(lat) * 0.99) - 1], 2), "read_max_ms": round(lat[-1], 1),
        "reads_over_50ms": sum(1 for x in lat if x >= 50), "loop_lag_max_ms": round(max(loop_lag), 1),
        "lock_wait_count_loop": st["db_lock_wait_count_loop"], "lock_wait_count_other": st["db_lock_wait_count_other"],
        "lock_wait_max_ms": st["db_lock_wait_max_ms"], "write_hold_max_ms": st["db_write_hold_max_ms"],
    }
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("db")
    ap.add_argument("--seconds", type=float, default=20)
    ap.add_argument("--out", default="")
    ap.add_argument("--profiles", default="short,medium,long")
    a = ap.parse_args()
    results = []
    # 每个档位用单独子进程跑「现状 / 读池」（原型会改 DB 类，不能同进程混跑）
    if len(sys.argv) > 1 and "--case" in sys.argv:
        return
    import os
    import subprocess
    import tempfile
    import shutil
    for profile in a.profiles.split(","):
        for mode in ("current", "pool"):
            tmp = Path(tempfile.mkdtemp(prefix="benchdb-", dir=str(Path(a.db).parent)))
            try:
                for suf in ("", "-wal", "-shm"):
                    s = Path(a.db + suf)
                    if s.exists():
                        shutil.copy2(s, tmp / ("pam.db" + suf))
                os.sync()  # 副本刚拷完：先让脏页落盘，免得第一笔写的 fsync 背上整份库
                code = ("import sys,json;sys.argv=['x'];sys.path.insert(0,%r);import bench_db_lock as b;from pathlib import Path;"
                        "print('RESULT '+json.dumps(b.run_case(Path(%r),%r,%r,%r)))") % (str(Path(__file__).parent), str(tmp / "pam.db"), mode, profile, a.seconds)
                r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=os.environ, encoding="utf-8", errors="replace")
                line = [x for x in r.stdout.splitlines() if x.startswith("RESULT ")]
                if not line:
                    print(r.stdout, r.stderr[-2000:])
                    raise SystemExit(1)
                res = json.loads(line[0][7:])
                print(json.dumps(res, ensure_ascii=False), flush=True)
                results.append(res)
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
    if a.out:
        Path(a.out).write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
