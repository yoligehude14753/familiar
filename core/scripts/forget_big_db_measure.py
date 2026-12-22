# 大库上做一次「忘掉」的耗时（daheng 上对线上库副本的临时拷贝跑，用完删拷贝）。
# 用法：<venv python> forget_big_db_measure.py <old|new> <数据目录（里面放 pam.db 副本）>
#   old：PYTHONPATH 指向基线代码（只有 2 秒同步合并预算的清盘）；new：本分支。
# 只打印耗时和条数，不打印任何库里的内容。
import asyncio
import collections
import os
import re
import sqlite3
import sys
import threading
import time

async def main():
    mode, datadir = sys.argv[1], sys.argv[2]
    dbp = os.path.join(datadir, "pam.db")

    # 选一个说法：条目里出现在 30~300 条里的四字中文片段（只用来造一次有真实命中的遗忘，不输出）
    c = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True)
    cnt = collections.Counter()
    for (t,) in c.execute("SELECT text FROM memory_items WHERE text IS NOT NULL LIMIT 20000"):
        seen = set(re.findall(r"[\u4e00-\u9fff]{4}", t or ""))
        cnt.update(seen)
    cands = [w for w, n in cnt.most_common(4000) if 30 <= n <= 300]
    term = cands[len(cands) // 2]
    hits = {
        "memory_items": c.execute("SELECT COUNT(*) FROM memory_items WHERE text LIKE ?", (f"%{term}%",)).fetchone()[0],
        "memory_fts": c.execute("SELECT COUNT(*) FROM memory_fts WHERE text LIKE ?", (f"%{term}%",)).fetchone()[0],
        "messages": c.execute("SELECT COUNT(*) FROM messages WHERE content LIKE ?", (f"%{term}%",)).fetchone()[0],
    }
    grams = [term[i:i + 3].encode() for i in range(len(term) - 2)]
    # 见证三字组：只出现在命中行里、不出现在任何没命中行里的三字组（词项本身的三字组在别的文本里本来就常见，用它们判残留会误报）。
    # 之后看索引段 / 库文件 / WAL 里它们还在不在；在，才是真残留。只在内存里用，不输出。
    def _grams(t):
        return {t[i:i + 3] for i in range(len(t or "") - 2)}
    _hit, _other = set(), set()
    for _tbl, _col in (("memory_items", "text"), ("messages", "content"), ("memory_claims", "text")):
        for (_t,) in c.execute(f"SELECT {_col} FROM {_tbl} WHERE {_col} IS NOT NULL"):
            (_hit if term in _t and _tbl != "messages" else _other).update(_grams(_t))  # 聊天消息遗忘时按设计保留（on_hit=keep），它们里的字不算残留
    for (_t,) in c.execute("SELECT text FROM memory_fts WHERE text IS NOT NULL"):
        if term not in _t:
            _other.update(_grams(_t))
    witness = sorted(_hit - _other)[:300]
    witness_b = [w.encode() for w in witness]
    print(f"[{mode}] 见证三字组（只在被遗忘的行里出现、聊天消息里也没有）：{len(witness)} 个", flush=True)
    c.close()
    print(f"[{mode}] 命中（说法本身不输出）：{hits}", flush=True)

    from pam.mem import forget_run  # noqa: E402
    from pam.app import App  # noqa: E402
    from pam.conf.config import load_config  # noqa: E402
    from pam.store import db as _dbmod  # noqa: E402

    if os.environ.get("BENCH_MERGE_PAGES") and hasattr(_dbmod, "FTS_MERGE_PAGES"):
        _dbmod.FTS_MERGE_PAGES = int(os.environ["BENCH_MERGE_PAGES"])  # 试不同的一步页数

    cfg = load_config(datadir)
    app = App(cfg)
    t0 = time.monotonic()
    app.init(recover=False)
    print(f"[{mode}] app.init（含启动时 reindex）{time.monotonic() - t0:.1f}s", flush=True)


    def terms_left() -> dict:
        out = {}
        for name in ("memory_fts", "messages_fts"):
            blob = b"\x00".join(r["block"] or b"" for r in app.db.all(f"SELECT block FROM {name}_data"))
            out[name] = sum(1 for g in witness_b if g in blob)  # 还能在索引块里找到的见证三字组个数
        for name in ("memory_fts", "messages_fts"):  # 词项在段里是前缀压缩存的，三字组不一定连续出现：再记各索引的块数（合成单段后明显变少）
            out[name + "_blocks"] = app.db.one(f"SELECT COUNT(*) AS n FROM {name}_data")["n"]
        return out


    print(f"[{mode}] 遗忘前索引：{terms_left()}", flush=True)

    # 在主线程里每 50ms 做一次最小读，记最长等待：看后台合并有没有挡住别的库调用
    lat, stop = [], threading.Event()


    wlat = []


    def probe():
        while not stop.is_set():
            s = time.monotonic()
            app.db.one("SELECT 1 AS x")
            lat.append((s, time.monotonic() - s))
            s = time.monotonic()
            app.db.kv_set("bench.probe", str(s))  # 写探针：要拿写锁，合并步占着锁时这里等
            wlat.append((s, time.monotonic() - s))
            time.sleep(0.05)


    steps = []
    _orig_step = getattr(app.db, "_fts_step", lambda name: False)


    def _timed_step(name):
        s = time.monotonic()
        try:
            return _orig_step(name)
        finally:
            steps.append((s, time.monotonic() - s))


    if hasattr(app.db, "_fts_step"):
        app.db._fts_step = _timed_step
    th = threading.Thread(target=probe, daemon=True)
    th.start()

    orig_run, orig_scrub = forget_run.run, app.db.scrub
    phase = {}


    def run(*a, **k):
        s = time.monotonic()
        try:
            return orig_run(*a, **k)
        finally:
            phase["forget_run.run"] = time.monotonic() - s


    def scrub(*a, **k):
        s = time.monotonic()
        try:
            return orig_scrub(*a, **k)
        finally:
            phase["db.scrub（同步部分）"] = time.monotonic() - s


    forget_run.run = run
    app.db.scrub = scrub
    t0 = time.monotonic()
    out = app.forget.execute(app.forget._terms([term]))
    t_sync_end = time.monotonic()
    sync = t_sync_end - t0
    print(f"[{mode}] forget.execute 同步总耗时 {sync:.1f}s；分段 { {k: round(v, 1) for k, v in phase.items()} }；清到 {sum(v for v in (out.get('cleared') or {}).values()) if isinstance(out.get('cleared'), dict) else '见返回'}", flush=True)
    print(f"[{mode}] 同步返回时索引段里还有词项：{terms_left()}", flush=True)
    if hasattr(app.db, "fts_settle"):
        t1 = time.monotonic()
        ok = app.db.fts_settle(3600)
        print(f"[{mode}] 后台清盘又用了 {time.monotonic() - t1:.1f}s（完成={ok}）；标记 {app.db.kv_get('storage.fts_scrub_pending')}", flush=True)
    else:
        time.sleep(1)
    print(f"[{mode}] 最终索引段里有词项：{terms_left()}", flush=True)
    stop.set()
    th.join()


    def pct(xs, q):
        xs = sorted(xs)
        return xs[max(0, int(len(xs) * q) - 1)] * 1000 if xs else 0


    during = [d for t, d in lat if t < t_sync_end]
    after = [d for t, d in lat if t >= t_sync_end]
    print(f"[{mode}] 同步遗忘期间最小读的等待：最长 {max(during or [0]) * 1000:.0f} ms，p99 {pct(during, .99):.0f} ms（{len(during)} 次）", flush=True)
    print(f"[{mode}] 后台清盘期间最小读的等待：最长 {max(after or [0]) * 1000:.0f} ms，p99 {pct(after, .99):.0f} ms（{len(after)} 次）", flush=True)
    wafter = [d for t, d in wlat if t >= t_sync_end]
    wduring = [d for t, d in wlat if t < t_sync_end]
    st = [d for t, d in steps]
    print(f"[{mode}] 写探针等待：同步遗忘期间最长 {max(wduring or [0]) * 1000:.0f} ms；后台合并期间最长 {max(wafter or [0]) * 1000:.0f} ms，p99 {pct(wafter, .99):.0f} ms（{len(wafter)} 次）", flush=True)
    print(f"[{mode}] 合并步 {len(st)} 步：最长 {max(st or [0]) * 1000:.0f} ms，p99 {pct(st, .99):.0f} ms，大于 200 ms 的 {sum(1 for d in st if d > 0.2)} 步", flush=True)
    app.db.scrub(vacuum=False)
    raw = b"".join(open(p, "rb").read() for p in (dbp, dbp + "-wal") if os.path.exists(p))
    left = [w for w in witness_b if w in raw]
    print(f"[{mode}] 见证三字组在库文件 + WAL 字节里还剩 {len(left)}/{len(witness_b)} 个", flush=True)
    if os.environ.get("BENCH_FAST"):
        await app.close()
        return
    live_hits = {t: app.db.one(f"SELECT COUNT(*) AS n FROM {t} WHERE {col} LIKE ?", (f"%{term}%",))["n"]
                 for t, col in (("memory_items", "text"), ("messages", "content"), ("memory_claims", "text"), ("memory_fts", "text"), ("messages_fts", "content"))}
    print(f"[{mode}] 遗忘后各表里仍含原说法的活行数：{live_hits}", flush=True)
    vac = os.path.join(datadir, "vac.db")
    if os.path.exists(vac):
        os.unlink(vac)
    app.db.conn.execute("VACUUM INTO ?", (vac,))  # 只含活数据的整库重写：和上面的字节检查比，差的部分就是空闲页 / WAL / 索引旧段里的残留
    vraw = open(vac, "rb").read()
    vleft = [w for w in witness_b if w in vraw]
    print(f"[{mode}] 只含活数据的重写副本里见证三字组 {len(vleft)}/{len(witness_b)} 个", flush=True)
    if vleft:  # 活数据里还有：逐表逐列找它们在哪（只打印表.列和行数）
        import sqlite3 as _s
        rx = re.compile("|".join(re.escape(w.decode()) for w in vleft))
        r = _s.connect(vac)
        for (tbl,) in r.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
            if re.search(r"_(data|idx|docsize|config|content)$", tbl) and tbl.rsplit("_", 1)[0] in {x[0] for x in r.execute("SELECT name FROM sqlite_master")}:
                continue
            try:
                cols = [x[1] for x in r.execute(f'PRAGMA table_info("{tbl}")')]
                hit = {c_: 0 for c_ in cols}
                for row in r.execute(f'SELECT * FROM "{tbl}"'):
                    for c_, v in zip(cols, row):
                        if isinstance(v, str) and rx.search(v):
                            hit[c_] += 1
                        elif isinstance(v, bytes) and rx.search(v.decode("utf-8", "ignore")):
                            hit[c_] += 1
                for c_, n in hit.items():
                    if n:
                        print(f"[{mode}]   活数据里仍含见证三字组：{tbl}.{c_} {n} 行", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"[{mode}]   {tbl} 跳过：{type(e).__name__}", flush=True)
        r.close()
    os.unlink(vac)
    await app.close()



if __name__ == "__main__":  # 重活子进程是 spawn 出来的，会把本脚本再当模块导入一遍：没有这个保护它们各跑一遍整个脚本
    asyncio.run(main())
