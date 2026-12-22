#!/usr/bin/env python3
# 干什么：在一份数据副本上测「事件循环被同步重活卡住」：进程内起 App（不起网关、不连中继、不调模型），边调 RPC 边每 20 ms 量一次事件循环晚醒，
#   每个场景报 RPC 耗时、这段时间里事件循环最长卡了多久、超 300 ms 的次数；卡过 1 s 的把事件循环线程的栈写进 <out>.stacks.log。
# 怎么跑：cd core && uv run --frozen python scripts/bench_loop_stall.py <数据目录> --label before|after [--out 结果.json]
#   数据目录是线上数据的副本（会被改：撤回、遗忘、删会话都是真做），每次跑前从干净副本重拷一份。
# 需要什么：副本里有 pam.db / workspace；config.toml 只留语言，不配 provider（这里也不调模型：llm 用一个调了就抛错的桩）。
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

PROBE_S = 0.02
LAG_WARN_MS = 300


class NoLLM:
    calls = 0

    async def chat(self, *a, **kw):
        NoLLM.calls += 1
        raise RuntimeError("bench: 不调模型")


class Poller:
    """模拟端上在场景进行时照常拉列表：每 100 ms 在事件循环里调一次 sessions.list，记最慢一次（库锁、GIL 被后台线程占着时它会变慢）。"""

    def __init__(self, rpc):
        self.rpc, self.max_ms, self.n = rpc, 0.0, 0

    def mark(self) -> dict:
        out = {"poll_max_ms": round(self.max_ms), "polls": self.n}
        self.max_ms, self.n = 0.0, 0
        return out

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            t0 = time.monotonic()
            await self.rpc.call("sessions.list", {}, None)
            self.max_ms = max(self.max_ms, (time.monotonic() - t0) * 1000)
            self.n += 1
            await asyncio.sleep(0.1)


class Probe:
    """每 PROBE_S 醒一次，记晚醒；mark() 切一段，返回这段的最大晚醒与超阈值次数。"""

    def __init__(self):
        self.max_ms, self.over, self.samples = 0.0, 0, 0

    def mark(self) -> dict:
        out = {"loop_max_ms": round(self.max_ms), "loop_over_300ms": self.over}
        self.max_ms, self.over, self.samples = 0.0, 0, 0
        return out

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            t0 = time.monotonic()
            await asyncio.sleep(PROBE_S)
            lag = (time.monotonic() - t0 - PROBE_S) * 1000
            self.samples += 1
            self.max_ms = max(self.max_ms, lag)
            if lag >= LAG_WARN_MS:
                self.over += 1


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("data")
    ap.add_argument("--label", default="run")
    ap.add_argument("--out", default="")
    ap.add_argument("--only", default="", help="逗号分隔的场景名，空 = 全跑")
    ap.add_argument("--plan-timeout", type=float, default=300, help="备份包比对最多等几秒（改前的版本要几十分钟，到点只记超时）")
    a = ap.parse_args()
    os.environ["PAM_HOME"] = a.data
    os.environ.setdefault("PAM_ASR_AUTOSTAGE", "0")
    out_path = Path(a.out or f"bench-loop-{a.label}.json")
    stacks = out_path.with_suffix(".stacks.log")
    h = logging.FileHandler(stacks, mode="w")
    h.setLevel(logging.WARNING)
    logging.getLogger("pam.loop").addHandler(h)
    logging.getLogger("pam.loop").setLevel(logging.WARNING)
    logging.basicConfig(level=logging.ERROR)

    from pam.app import App
    from pam.conf.config import load_config
    from pam.runtime.loop_monitor import StallSampler
    from pam.entry.rpc import Rpc

    t = time.monotonic()
    cfg = load_config(Path(a.data))
    cfg.relay_auto = False
    cfg.include_machine_status = False
    app = App(cfg, llm=NoLLM())
    app.init()
    init_s = time.monotonic() - t
    bg: set = set()
    rpc = Rpc(app, lambda c: bg.add(asyncio.ensure_future(c)))

    stop = asyncio.Event()
    probe = Probe()
    sampler = StallSampler(1000, 0.05, max_per_hour=200, long_max_per_hour=200)
    sampler.start(threading.get_ident())

    async def beat():
        while not stop.is_set():
            sampler.beat()
            await asyncio.sleep(0.05)

    poller = Poller(rpc)
    ptask = asyncio.ensure_future(probe.run(stop))
    btask = asyncio.ensure_future(beat())
    qtask = asyncio.ensure_future(poller.run(stop))
    await asyncio.sleep(0.5)
    probe.mark()
    poller.mark()

    db = app.db
    kept = [r["claim_id"] for r in db.all("SELECT claim_id FROM memory_claims WHERE status='kept' AND text!='' ORDER BY claim_id")]
    retract_ids, forget_ids = kept[:3], kept[-2:]
    sess = [r["session_id"] for r in db.all(
        "SELECT s.session_id, COUNT(m.message_id) n FROM sessions s JOIN messages m ON m.session_id=s.session_id "
        "WHERE s.kind IN ('side','feed','goal','idea','task') GROUP BY s.session_id ORDER BY n DESC, s.session_id LIMIT 6")]

    results: list[dict] = []
    only = {x for x in a.only.split(",") if x}

    async def scen(name: str, method: str, params: dict, size=None) -> None:
        if only and name.split("#")[0] not in only:
            return
        sampler._last_stack = ""
        logging.getLogger("pam.loop").warning("==== %s %s %s", name, method, json.dumps(params, ensure_ascii=False, default=str))
        probe.mark()
        poller.mark()
        t0 = time.monotonic()
        err = None
        r = None
        try:
            r = await (rpc.call(method, params, None) if method != "-" else params["coro"])
        except Exception as e:  # noqa: BLE001
            err = f"{type(e).__name__}: {e}"[:200]
        ms = (time.monotonic() - t0) * 1000
        await asyncio.sleep(0.3)  # 收尾的后台活（提交、索引）落在这段里也算
        if method == "-":
            params = {}
        row = {"scenario": name, "method": method, "rpc_ms": round(ms), **probe.mark(), **poller.mark()}
        if size:
            row["size"] = size(r) if r is not None else None
        if err:
            row["error"] = err
        try:
            row["resp_bytes"] = len(json.dumps(r, ensure_ascii=False, default=str)) if r is not None else 0
        except Exception:  # noqa: BLE001
            pass
        results.append(row)
        print(json.dumps(row, ensure_ascii=False), flush=True)

    n_goals = lambda r: len(r.get("goals") or [])  # noqa: E731
    await scen("goals.list(active)", "goals.list", {"status": "active", "limit": 500}, n_goals)
    await scen("goals.list(active)#2", "goals.list", {"status": "active", "limit": 500}, n_goals)
    await scen("goals.list(all)", "goals.list", {"status": "all", "limit": 500}, n_goals)
    await scen("goals.list(page)", "goals.list", {"status": "active", "limit": 20}, n_goals)
    await scen("goals.list(lite)", "goals.list", {"status": "active", "view": "lite"}, n_goals)
    await scen("sessions.list", "sessions.list", {}, lambda r: len(r.get("sessions") or []))
    await scen("memory.page", "memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, lambda r: r.get("count"))
    for i, cid in enumerate(retract_ids):
        await scen(f"memory.retract#{i + 1}", "memory.retract", {"claim_id": cid})
    for i, cid in enumerate(forget_ids):
        await scen(f"memory.forget#{i + 1}", "memory.forget", {"claim_id": cid})
    if sess:
        await scen("session.delete", "session.delete", {"session_id": sess[min(5, len(sess) - 1)]})
    # 聊天里的遗忘工具（forget.plan → 用户回「好，忘掉吧」→ forget.confirm）：说法取一条记住的条目里的几个字，找到一个能执行的
    from pam.mem import forget as forget_mod
    from pam.store.db import new_id, now
    from pam.base.tool_api import ToolContext, ALLOW_ALL, NO_TURN

    ctx = ToolContext(session_id="bench-forget", origin="chat", audience="chat", turn_id=NO_TURN, allow=ALLOW_ALL)
    pid = None
    tries = 0
    for cid in kept[3:20]:
        text = "".join(ch for ch in (db.one("SELECT text FROM memory_claims WHERE claim_id=?", (cid,)) or {}).get("text") or "" if ch.isalnum())
        for word in dict.fromkeys(text[i:i + 4] for i in (4, 0, 8)):
            if len(word) < 4 or pid or tries >= 10:
                continue
            tries += 1
            holder: dict = {}

            async def planned_tool(word=word, holder=holder):
                holder["r"] = await forget_mod._plan(app, ctx, {"queries": [word]})
                return holder["r"]
            await scen("forget.tool.plan", "-", {"coro": planned_tool()})
            r = holder.get("r") or {}
            if r.get("plan_id") and r.get("card") == "pending":  # 预览卡列出了东西：确认会真做整套清理
                pid = r["plan_id"]
    if pid:
        with db.write() as c:
            c.execute("INSERT INTO messages(message_id, session_id, role, content, meta, created_at) VALUES(?,?,?,?,?,?)",
                      (new_id("msg"), "bench-forget", "user", "好的，忘掉吧", "{}", now() + 1))
        await scen("forget.tool.confirm", "-", {"coro": forget_mod._confirm(app, ctx, {"plan_id": pid})})
    # 整理一轮里的重建索引：一轮会写一笔日记（顺带 reindex）、并完一批再 reindex、收尾再 reindex
    mem = app.memory

    async def one_reindex() -> dict:
        mem.reindex()
        return {}

    async def round_sim() -> dict:
        def body() -> None:
            mem.append_diary(["- 压测：整理一轮写的一笔"], mem.header("upkeep"))
            mem.reindex()
            mem.reindex()
        if hasattr(mem, "reindex_batch"):
            async with mem.reindex_batch():
                body()
        else:
            body()
        return {}
    await scen("memory.reindex", "-", {"coro": one_reindex()})
    await scen("consolidate.round(reindex)", "-", {"coro": round_sim()})
    # 后台还在跑的（遗忘清扫、版本库提交）：等它们收尾，期间的卡顿单独记
    t0 = time.monotonic()
    while bg and time.monotonic() - t0 < 120:
        bg = {x for x in bg if not x.done()}
        await asyncio.sleep(0.2)
    await asyncio.sleep(2)
    results.append({"scenario": "tail(background)", "method": "-", "rpc_ms": round((time.monotonic() - t0) * 1000), **probe.mark(), **poller.mark()})
    print(json.dumps(results[-1], ensure_ascii=False), flush=True)
    stop.set()
    await asyncio.gather(ptask, btask, qtask)
    sampler.stop()
    summary = {"label": a.label, "init_s": round(init_s, 1), "llm_calls": NoLLM.calls, "db_lock_stats": db.lock_stats(), "results": results}
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"写入 {out_path}，栈 {stacks}", flush=True)
    os._exit(0)  # 超时的备份包比对线程还在跑：不等它


if __name__ == "__main__":
    asyncio.run(main())
