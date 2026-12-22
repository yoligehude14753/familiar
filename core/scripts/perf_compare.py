#!/usr/bin/env python3
# 薄封装：复用 scripts/load_test.py 的 Core/Client/turn/MockLLM，只补「启动到可用、空闲内存、列表接口 p50/p95」三项量测。
# 用法：cd core && python scripts/perf_compare.py <label> <out.json>
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import load_test as lt  # noqa: E402

if "--core-child" in sys.argv:
    lt.core_child()  # SIGUSR1 与 drain 冲突已在 load_test.core_child 里处理
lt.__file__ = __file__

LISTS = [("sessions.list", {}), ("goals.list", {"status": "active", "limit": 20}), ("goals.list", {"status": "all", "limit": 500}),
         ("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary"], "limit": 100})]


async def main() -> None:
    label, out = sys.argv[1], sys.argv[2]
    llm = await lt.MockLLM(0, lt.TTFT_MS, lt.TOKEN_MS, lt.TOKENS).start()
    res: dict = {"label": label}
    core = lt.Core(llm.port)
    t0 = time.monotonic()
    await core.start()  # 返回时 /v1/health 已 200
    res["startup_to_health_s"] = round(time.monotonic() - t0, 2)
    try:
        await asyncio.sleep(15)  # 空闲
        r = core.resources()
        res["idle_rss_mb"], res["idle_rss_tree_mb"], res["idle_children"] = r["rss_mb"], r["rss_tree_mb"], r["children"]
        c0 = r["cpu_s"]
        await asyncio.sleep(10)
        res["idle_cpu_pct_10s"] = round((core.resources()["cpu_s"] - c0) / 10 * 100, 2)
        st = core.stats()
        res["idle_loop_lag_max_ms"] = round(st.get("lag_max_ms", 0), 1)
        cl = lt.Client(core, "perf")
        await cl.connect()

        async def list_bench(tag: str) -> dict:
            o = {}
            for m, p in LISTS:
                ts, err = [], 0
                for _ in range(40):
                    t = time.monotonic()
                    rr = await cl.req(m, p, 30)
                    ts.append((time.monotonic() - t) * 1000)
                    err += 0 if rr.get("ok") else 1
                o[f"{m}{json.dumps(p, sort_keys=True)[:40]}"] = {"p50": lt.pct(ts, 50), "p95": lt.pct(ts, 95), "max": round(max(ts), 1), "err": err}
            return o
        res["lists_empty"] = await list_bench("empty")
        # 造一个模拟库：聊 40 轮（主会话 + 旁聊）
        core.reset_stats()
        sid = None
        tr = []
        for k in range(40):
            tr.append(await lt.turn(cl, f"模拟库第{k}轮：讲讲今天的安排", sid=sid, side=sid is None))
            sid = tr[-1].get("sid") or sid
            cl.drop()
        res["lists_after_40_turns"] = await list_bench("after")
        # 单客户端串行 turn：Core 自身开销 = turn_total - 假模型耗时（TTFT 300ms + 60 token×15ms）
        core.reset_stats()
        await asyncio.sleep(0.6)
        tr = []
        for k in range(20):
            tr.append(await lt.turn(cl, f"串行第{k}轮", sid=sid))
            cl.drop()
        s = lt.summarize(tr)
        s["model_sim_ms"] = lt.TTFT_MS + lt.TOKEN_MS * lt.TOKENS
        s["core_overhead_p50_ms"] = round(s["turn_p50"] - s["model_sim_ms"], 1) if s["turn_p50"] else None
        s["core_overhead_p95_ms"] = round(s["turn_p95"] - s["model_sim_ms"], 1) if s["turn_p95"] else None
        s["ttft_overhead_p50_ms"] = round(s["ttft_p50"] - lt.TTFT_MS, 1) if s["ttft_p50"] else None
        await asyncio.sleep(0.6)
        st = core.stats()
        s |= {"db_writes": st.get("writes"), "lock_wait_max_ms": round(st.get("lock_wait_max_ms", 0), 2), "lock_wait_total_s": round(st.get("lock_wait_s", 0), 3),
              "hold_max_ms": round(st.get("hold_max_ms", 0), 2), "hold_total_s": round(st.get("hold_s", 0), 3), "busy_errors": st.get("busy_errors"),
              "loop_lag_max_ms": round(st.get("lag_max_ms", 0), 1), "loop_lag_p99_ms": round(st.get("lag_p99_ms", 0), 1)}
        res["serial_turns"] = s
        await cl.close()
        # 并发聊天
        res["chat"] = []
        for n in (5, 20):
            clients = [lt.Client(core, f"cc{n}_{i}") for i in range(n)]
            await asyncio.gather(*(c.connect() for c in clients))
            core.reset_stats()
            await asyncio.sleep(0.6)
            results = []

            async def run(i, c):
                sd = None
                for k in range(3):
                    r_ = await lt.turn(c, f"并发第{k}轮", sid=sd, side=True)
                    sd = r_.get("sid") or sd
                    results.append(r_)
                    c.drop()
            async with lt.CpuMeter(core) as m:
                await asyncio.gather(*(run(i, c) for i, c in enumerate(clients)))
            await asyncio.sleep(0.6)
            st = core.stats()
            await asyncio.gather(*(c.close() for c in clients))
            res["chat"].append({"clients": n, **lt.summarize(results), "cpu_pct": m.cpu_pct, "rss_peak_mb": m.peak, "db_writes": st.get("writes"),
                                "lock_wait_max_ms": round(st.get("lock_wait_max_ms", 0), 2), "lock_wait_total_s": round(st.get("lock_wait_s", 0), 3),
                                "hold_max_ms": round(st.get("hold_max_ms", 0), 2), "busy_errors": st.get("busy_errors"),
                                "loop_lag_max_ms": round(st.get("lag_max_ms", 0), 1), "loop_lag_p99_ms": round(st.get("lag_p99_ms", 0), 1)})
        res["data_dir"] = str(core.dir)
        os.system(f"cp -a {core.dir}/pam.db* /tmp/perf-simlib-{label}/ 2>/dev/null || (mkdir -p /tmp/perf-simlib-{label} && cp -a {core.dir}/pam.db* /tmp/perf-simlib-{label}/)")
    finally:
        await core.stop()
        await llm.stop()
    Path(out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))


asyncio.run(main())
