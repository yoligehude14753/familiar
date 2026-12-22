#!/usr/bin/env python3
# 干什么：本机压测 pam serve（子进程，临时 PAM_HOME，端口由测试 Familiar 助手选（tests/support/temp_core.py，避开线上口），地址全是假的），模型走 scripts/mock_llm.py 假模型；结果写 ../docs/load-test.md 与 ../docs/bench/load-test.json。
# 怎么跑：cd core && uv run --with psutil python scripts/load_test.py [--only chat,long,replay,sched,pipe,nodes,browser,slow] [--quick] [--smoke-real]
# 需要什么：只用本机回环；不连 heyi 实例、不调真模型（--smoke-real 例外：用默认 provider 跑 2 轮并发 ≤2）。云端浏览器用本机 headless Chromium（playwright）。
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import signal
import socket
import sqlite3
import statistics
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import aiohttp

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests" / "support"))
from mock_llm import MockLLM  # noqa: E402
import temp_core  # noqa: E402  测试 Familiar 助手：选端口、建目录、假地址、删前记 host_id、只清自己登记的（运行环境管理步 8）

CONCURRENCY = [int(x) for x in os.environ.get("LOAD_CONCURRENCY", "1,5,20,50").split(",")]
TURNS_PER_CLIENT = int(os.environ.get("LOAD_TURNS", 3))
TTFT_MS, TOKEN_MS, TOKENS = float(os.environ.get("MOCK_TTFT_MS", 300)), float(os.environ.get("MOCK_TOKEN_MS", 15)), int(os.environ.get("MOCK_TOKENS", 60))
LONG_TURNS = int(os.environ.get("LOAD_LONG_TURNS", 500))
REPLAY_N = int(os.environ.get("LOAD_REPLAY_N", 5000))
SCHED_N = int(os.environ.get("LOAD_SCHED_N", 50))
OUT_MD = ROOT.parent / "docs" / "load-test.md"
OUT_JSON = ROOT.parent / "docs" / "bench" / "load-test.json"
FAKE_SEARCH = textwrap.dedent('''
    import json, sys
    q = sys.argv[sys.argv.index("--query") + 1]
    print(json.dumps({"query": q, "answer": "fake", "webSearchResults": [
      {"title": "压测新闻", "url": "https://example.com/load-1", "preview": "Published: 2026-10-25\\n# 压测新闻\\n个人助理 agent 发布主动提醒。"}],
      "xposts": []}))
''')


# ---------------- Core 子进程里跑的插桩：DB 写锁等待 / 持有时间、事件循环卡顿 ----------------
def core_child() -> None:
    """--core-child：给 DB.write 计时、监测事件循环卡顿，每 0.5 s 写 $LOAD_STATS，然后照常跑 pam serve。SIGUSR1 清零。"""
    from contextlib import contextmanager

    from pam.store import db as dbm
    from pam.entry import gateway

    st = {"writes": 0, "lock_wait_s": 0.0, "lock_wait_max_ms": 0.0, "hold_s": 0.0, "hold_max_ms": 0.0, "busy_errors": 0,
          "lag_max_ms": 0.0, "lag_samples": [], "sites": {}}
    orig = dbm.DB.write

    def site() -> str:
        """谁开的写事务（属主函数 ← 上一层，嵌套并进外层的也算一次进入）：写库次数的归属表"""
        f, names = sys._getframe(2), []
        while f is not None and len(names) < 2:
            fn = f.f_code.co_filename
            if fn != __file__ and not fn.endswith(("contextlib.py", "threading.py")):
                names.append(f"{fn.rsplit('/src/', 1)[-1] if '/src/' in fn else fn.rsplit('/', 1)[-1]}:{f.f_code.co_name}")
            f = f.f_back
        return " <- ".join(names) or "?"

    @contextmanager
    def write(self):
        t0 = time.perf_counter()
        sk = site()
        try:
            with orig(self) as c:  # 锁等待 = 拿线程锁 + BEGIN IMMEDIATE（含 SQLite busy_timeout 等其他进程）
                t1 = time.perf_counter()
                yield c
        except sqlite3.OperationalError as e:
            if "locked" in str(e) or "busy" in str(e):
                st["busy_errors"] += 1
            raise
        t2 = time.perf_counter()
        st["writes"] += 1
        k = st["sites"]
        k[sk] = k.get(sk, 0) + 1
        st["lock_wait_s"] += t1 - t0
        st["lock_wait_max_ms"] = max(st["lock_wait_max_ms"], (t1 - t0) * 1000)
        st["hold_s"] += t2 - t1
        st["hold_max_ms"] = max(st["hold_max_ms"], (t2 - t1) * 1000)

    dbm.DB.write = write
    # cli.serve 之后会把 SIGUSR1 装成「准备重启（drain）」，盖掉下面的清零处理器，reset_stats 一发信号 Core 就停开新回合、聊天全卡住。这里跳过 cli 对 SIGUSR1 的注册。
    from pam.base import oscompat

    _on_posix = oscompat.on_posix_signal
    oscompat.on_posix_signal = lambda loop, name, fn: None if name == "SIGUSR1" else _on_posix(loop, name, fn)
    orig_serve = gateway.serve

    async def lag_monitor():
        while True:
            t = time.perf_counter()
            await asyncio.sleep(0.05)
            lag = (time.perf_counter() - t - 0.05) * 1000
            st["lag_max_ms"] = max(st["lag_max_ms"], lag)
            st["lag_samples"].append(lag)
            del st["lag_samples"][:-4000]

    async def serve(*a, **k):
        mon = asyncio.create_task(lag_monitor())
        try:
            await orig_serve(*a, **k)
        finally:
            mon.cancel()

    gateway.serve = serve
    path = Path(os.environ["LOAD_STATS"])

    def dump():
        while True:
            s = sorted(st["lag_samples"]) or [0]
            out = {k: (dict(v) if k == "sites" else v) for k, v in st.items() if k != "lag_samples"} | {"lag_p99_ms": s[int(len(s) * 0.99) - 1 if len(s) > 1 else 0]}
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(out), encoding="utf-8")
            tmp.replace(path)  # 原子替换：父进程不会读到半个文件
            time.sleep(0.5)

    def reset(*_):
        for k in st:
            st[k] = [] if k == "lag_samples" else {} if k == "sites" else 0

    signal.signal(signal.SIGUSR1, reset)
    threading.Thread(target=dump, daemon=True).start()
    from pam.cli import main

    sys.exit(main(sys.argv[sys.argv.index("--core-child") + 1:]))


# ---------------- 启动 Core（子进程）----------------
class Core:
    def __init__(self, llm_port: int | None, *, scheduler: bool = False, extra_toml: str = "", real: bool = False, env: dict | None = None):
        self.home = temp_core.make_home("pam-load-")
        self.dir, self.port = self.home.path, self.home.port
        self.stats_path = self.dir / "stats.json"
        search = self.dir / "fake_search.py"
        search.write_text(FAKE_SEARCH, encoding="utf-8")
        if real:
            prov = ""  # 用默认 provider（load_config 写默认配置）
        else:
            prov = (f'[[providers]]\nname = "mock"\nbase_url = "http://127.0.0.1:{llm_port}/v1"\ntoken_file = ""\nmodels = ["*"]\n\n'
                    '[relay]\nconnect_timeout_s = 5\nread_timeout_s = 60\ntotal_timeout_s = 300\nmax_retries = 1\n\n'
                    '[models]\nchat = "mock-model"\nfallback = []\n\n[models.effort]\n\n')
        sched = "" if "[schedule]" in extra_toml else "[schedule]\ntick_s = 1\n\n"
        toml = (prov + f'[search]\nscript = "{search}"\npython = "{sys.executable}"\n\n'
                '[feed]\ninclude_machine_status = false\n\n' + sched + extra_toml)
        if not real:
            (self.dir / "config.toml").write_text(toml, encoding="utf-8")
        self.scheduler = scheduler
        self.env = env or {}
        self.proc: subprocess.Popen | None = None

    async def start(self) -> "Core":
        if not (self.dir / "config.toml").exists():  # --smoke-real：先让 pam 写默认配置
            subprocess.run([sys.executable, "-m", "pam.cli", "--data-dir", str(self.dir), "doctor"], cwd=ROOT, capture_output=True,
                           env={**os.environ, "PYTHONPATH": str(ROOT / "src")})
        args = [sys.executable, __file__, "--core-child", "--data-dir", str(self.dir), "serve", "--host", "127.0.0.1", "--port", str(self.port)]
        if not self.scheduler:
            args.append("--no-scheduler")
        self.log = open(self.dir / "core.log", "w", encoding="utf-8")
        temp_core.check(self.dir)  # 带真地址的不许起
        self.proc = subprocess.Popen(args, cwd=ROOT, stdout=self.log, stderr=subprocess.STDOUT,
                                     env=temp_core.env_for(self.home, LOAD_STATS=str(self.stats_path), PYTHONPATH=str(ROOT / "src"), **self.env))
        temp_core.register_proc(self.home, self.proc.pid)
        async with aiohttp.ClientSession() as s:
            for _ in range(200):
                try:
                    async with s.get(f"{self.url}/v1/health") as r:
                        if r.status == 200:
                            break
                except aiohttp.ClientError:
                    pass
                await asyncio.sleep(0.1)
            else:
                raise RuntimeError(f"Core 没起来，看 {self.dir}/core.log")
        import psutil

        self.ps = psutil.Process(self.proc.pid)
        return self

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def db(self) -> sqlite3.Connection:
        c = sqlite3.connect(str(self.dir / "pam.db"), timeout=30)
        c.row_factory = sqlite3.Row
        return c

    async def token(self, node_id: str) -> str:
        async with aiohttp.ClientSession() as s:
            async with s.post(f"{self.url}/v1/auth/login", json={"node_id": node_id, "platform": "web", "display_name": node_id}) as r:
                return (await r.json())["access_token"]  # 不打印

    def reset_stats(self) -> None:
        os.kill(self.proc.pid, signal.SIGUSR1)

    def stats(self) -> dict:
        try:
            return json.loads(self.stats_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def resources(self) -> dict:
        procs = [self.ps] + self.ps.children(recursive=True)
        rss = sum(p.memory_info().rss for p in procs if p.is_running())
        return {"rss_mb": round(self.ps.memory_info().rss / 2**20, 1), "rss_tree_mb": round(rss / 2**20, 1), "children": len(procs) - 1,
                "cpu_s": sum(p.cpu_times().user + p.cpu_times().system for p in [self.ps])}

    def db_size(self) -> dict:
        c = self.db()
        try:
            n = c.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(payload)),0) FROM events").fetchone()
        finally:
            c.close()
        files = sum(f.stat().st_size for f in self.dir.glob("pam.db*"))
        return {"events": n[0], "event_bytes": n[1], "db_files_mb": round(files / 2**20, 2)}

    async def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            for _ in range(100):
                if self.proc.poll() is not None:
                    break
                await asyncio.sleep(0.1)
            else:
                self.proc.kill()
        self.log.close()
        temp_core.release_port(self.port)
        temp_core.cleanup(self.home, keep=os.environ.get("LOAD_KEEP") == "1")  # 先记 host_id 再删；LOAD_KEEP=1 保留数据目录


class CpuMeter:
    """场景内 Core 主进程 CPU：开始/结束各采一次 cpu_times，期间每 0.5 s 采 RSS 峰值。"""

    def __init__(self, core: Core):
        self.core, self.peak = core, 0.0

    async def __aenter__(self):
        self.t0, self.c0 = time.monotonic(), self.core.resources()["cpu_s"]
        self.task = asyncio.create_task(self._sample())
        return self

    async def _sample(self):
        while True:
            self.peak = max(self.peak, self.core.resources()["rss_tree_mb"])
            await asyncio.sleep(0.5)

    async def __aexit__(self, *a):
        self.task.cancel()
        dt = time.monotonic() - self.t0
        self.cpu_pct = round((self.core.resources()["cpu_s"] - self.c0) / dt * 100, 1) if dt else 0
        self.peak = max(self.peak, self.core.resources()["rss_tree_mb"])
        self.wall = dt


# ---------------- WS 客户端 ----------------
class Client:
    def __init__(self, core: Core, node_id: str):
        self.core, self.node_id = core, node_id
        self.frames: list[dict] = []
        self.waiters: list[tuple] = []
        self.n = 0
        self.closed = False
        self.on_frame = None

    async def connect(self, last_seq: int = 0, epoch: str | None = None) -> dict:
        self.sess = aiohttp.ClientSession()
        self.ws = await self.sess.ws_connect(f"{self.core.url}/v1/ws", max_msg_size=64 * 2**20, heartbeat=None)
        hello = {"type": "hello", "access_token": await self.core.token(self.node_id), "node_id": self.node_id, "platform": "web", "last_seq": last_seq}
        if epoch:
            hello["epoch"] = epoch
        await self.ws.send_json(hello)
        self.reader = asyncio.create_task(self._read())
        return await self.wait(lambda f: f.get("type") in ("hello_ok", "error"), 10)

    async def _read(self):
        try:
            async for m in self.ws:
                if m.type != aiohttp.WSMsgType.TEXT:
                    continue
                f = json.loads(m.data)
                f["_t"] = time.monotonic()
                self.frames.append(f)
                if self.on_frame:
                    await self.on_frame(self, f)
                for w in list(self.waiters):
                    if w[0](f) and not w[1].done():
                        w[1].set_result(f)
        finally:
            self.closed = True
            for w in self.waiters:
                if not w[1].done():
                    w[1].set_exception(ConnectionError("ws closed"))

    async def wait(self, pred, timeout: float = 60) -> dict:
        for f in self.frames:
            if pred(f):
                return f
        fut = asyncio.get_running_loop().create_future()
        w = (pred, fut)
        self.waiters.append(w)
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            self.waiters.remove(w)

    async def req(self, method: str, params: dict | None = None, timeout: float = 60) -> dict:
        self.n += 1
        rid = f"{self.node_id}-{self.n}"
        await self.ws.send_json({"type": "req", "id": rid, "method": method, "params": params or {}})
        return await self.wait(lambda f: f.get("type") == "res" and f.get("id") == rid, timeout)

    def drop(self, keep_last: int = 0) -> None:
        del self.frames[:len(self.frames) - keep_last]

    async def close(self) -> None:
        if not self.closed:
            await self.ws.close()
        self.reader.cancel()
        await self.sess.close()


def pct(xs: list[float], p: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    return round(s[min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))], 1)


async def turn(cl: Client, text: str, sid: str | None = None, side: bool = False, timeout: float = 180) -> dict:
    """一轮 chat.stream：返回 {ok, sid, ttft_ms, total_ms, status, err}。TTFT = 发送 → 该会话首个 delta.text_append。"""
    t0 = time.monotonic()
    p = {"text": text, **({"session_id": sid} if sid else {}), **({"side": True} if side else {})}
    try:
        r = await cl.req("chat.stream", p, timeout)
        if not r["ok"]:
            return {"ok": False, "err": r["error"]["code"], "sid": sid}
        sid = r["result"]["session_id"]
        first = await cl.wait(lambda f: f.get("event") in ("delta.text_append", "delta.turn_done") and f["payload"]["session_id"] == sid
                              and f["_t"] >= t0, timeout)  # 出错的轮没有正文：turn_done 先到就不必等满超时
        done = await cl.wait(lambda f: f.get("event") == "delta.turn_done" and f["payload"]["session_id"] == sid and f["_t"] >= t0, timeout)
        st = done["payload"]["status"]
        return {"ok": st == "done", "sid": sid, "ttft_ms": (first["_t"] - t0) * 1000, "total_ms": (done["_t"] - t0) * 1000, "status": st,
                "err": None if st == "done" else st}
    except (asyncio.TimeoutError, ConnectionError) as e:
        return {"ok": False, "err": type(e).__name__, "sid": sid}


def summarize(results: list[dict]) -> dict:
    ok = [r for r in results if r["ok"]]
    tt, tot = [r["ttft_ms"] for r in ok], [r["total_ms"] for r in ok]
    errs: dict[str, int] = {}
    for r in results:
        if not r["ok"]:
            errs[str(r["err"])] = errs.get(str(r["err"]), 0) + 1
    return {"turns": len(results), "errors": len(results) - len(ok), "error_rate": round((len(results) - len(ok)) / max(1, len(results)), 4),
            "error_kinds": errs, "ttft_p50": pct(tt, 50), "ttft_p95": pct(tt, 95), "ttft_p99": pct(tt, 99),
            "turn_p50": pct(tot, 50), "turn_p95": pct(tot, 95), "turn_p99": pct(tot, 99)}


# ---------------- 场景 1：并发聊天（含旁聊） ----------------
async def scenario_chat(llm: MockLLM, quick: bool) -> list[dict]:
    core = await Core(llm.port).start()
    out = []
    try:
        for n in CONCURRENCY:
            clients = [Client(core, f"c{n}_{i}") for i in range(n)]
            await asyncio.gather(*(c.connect() for c in clients))
            db0, frames0 = core.db_size(), 0
            core.reset_stats()
            await asyncio.sleep(0.6)
            results: list[dict] = []

            async def run(i: int, cl: Client):
                sid = "main" if i == 0 else None
                for k in range(TURNS_PER_CLIENT):
                    r = await turn(cl, f"压测第{k}轮：讲讲今天的安排", sid=sid, side=(sid is None))
                    sid = r.get("sid") or sid
                    results.append(r)
                    cl.drop()

            pc0 = time.process_time()
            async with CpuMeter(core) as m:
                await asyncio.gather(*(run(i, c) for i, c in enumerate(clients)))
            harness = round((time.process_time() - pc0) / m.wall * 100, 1)  # 压测进程自己（50 个客户端解析广播帧 + 假模型）
            await asyncio.sleep(0.6)
            st, db1 = core.stats(), core.db_size()
            frames = sum(len(c.frames) for c in clients)
            await asyncio.gather(*(c.close() for c in clients))
            row = {"clients": n, **summarize(results), "wall_s": round(m.wall, 1), "cpu_pct": m.cpu_pct, "harness_cpu_pct": harness, "rss_peak_mb": m.peak,
                   "events_added": db1["events"] - db0["events"], "events_per_turn": round((db1["events"] - db0["events"]) / max(1, len(results)), 1),
                   "event_bytes_added": db1["event_bytes"] - db0["event_bytes"], "db_mb": db1["db_files_mb"],
                   "db_writes": st.get("writes"), "lock_wait_max_ms": round(st.get("lock_wait_max_ms", 0), 2),
                   "hold_max_ms": round(st.get("hold_max_ms", 0), 2), "busy_errors": st.get("busy_errors"),
                   "loop_lag_max_ms": round(st.get("lag_max_ms", 0), 1), "loop_lag_p99_ms": round(st.get("lag_p99_ms", 0), 1)}
            print("chat", row, flush=True)
            top = sorted((st.get("sites") or {}).items(), key=lambda kv: -kv[1])[:int(os.environ.get("LOAD_SITES", 0))]
            for site_, cnt in top:  # LOAD_SITES=N：每路数下写库次数最多的 N 个属主函数（每轮平均）
                print(f"   writes/turn {cnt / max(1, len(results)):5.2f}  {site_}", flush=True)
            out.append(row)
    finally:
        await core.stop()
    return out


# ---------------- 场景 2：长会话 500 轮，触发多次 compaction ----------------
async def scenario_long(llm: MockLLM, quick: bool) -> dict:
    n = 60 if quick else LONG_TURNS
    core = await Core(llm.port, extra_toml="[agent]\ncompaction_chars = 6000\ncompaction_keep_recent = 10\n").start()
    try:
        cl = Client(core, "long")
        await cl.connect()
        calls0 = len(llm.prompt_chars)
        rss, lens, res = [], [], []
        t0 = time.monotonic()
        sid = None
        for k in range(n):
            r = await turn(cl, f"第{k}轮：记一下，今天第{k}件事是测压缩。" + "补充说明" * 20, sid=sid, side=sid is None)
            sid = r.get("sid") or sid
            res.append(r)
            cl.drop()
            if k % 25 == 0 or k == n - 1:
                rss.append((k, core.resources()["rss_mb"]))
        c = core.db()
        try:
            comp = c.execute("SELECT COUNT(*) FROM compactions WHERE session_id=?", (sid,)).fetchone()[0]
            live = c.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(content)),0) FROM messages WHERE session_id=? AND compacted=0", (sid,)).fetchone()
            total = c.execute("SELECT COUNT(*) FROM messages WHERE session_id=?", (sid,)).fetchone()[0]
        finally:
            c.close()
        lens = llm.prompt_chars[calls0:]
        out = {"turns": n, **summarize(res), "wall_s": round(time.monotonic() - t0, 1), "compactions": comp, "messages_total": total,
               "messages_live": live[0], "live_chars": live[1], "prompt_chars_max": max(lens) if lens else None,
               "prompt_chars_last50_max": max(lens[-50:]) if lens else None, "rss_mb": rss,
               "rss_growth_mb": round(rss[-1][1] - rss[0][1], 1) if rss else None}
        print("long", out, flush=True)
        await cl.close()
        return out
    finally:
        await core.stop()


# ---------------- 场景 3：离线事件续推 ----------------
def insert_events(core: Core, n: int, sid: str = "replay") -> None:
    """模拟“客户端离线期间 Core 产生的事件”：另一个进程直接写 events 表（Core 设计上支持跨进程写，见 gateway 注释）。"""
    c = core.db()
    try:
        rows = [("local", "delta.text_append", json.dumps({"session_id": sid, "message_id": f"m{i // 50}", "text": f"第{i}块：" + "离线文字" * 20},
                                                       ensure_ascii=False), time.time()) for i in range(n)]
        for i in range(0, n, 1000):
            with c:
                c.executemany("INSERT INTO events(origin_core,type,payload,ts) VALUES(?,?,?,?)", rows[i:i + 1000])
    finally:
        c.close()


async def scenario_replay(llm: MockLLM, quick: bool) -> dict:
    core = await Core(llm.port).start()
    out: dict = {}
    try:
        cl = Client(core, "rp")
        ok = await cl.connect()
        epoch, base = ok["epoch"], ok["seq"]
        await cl.close()
        for label, n, conc in (("5000", REPLAY_N, 1), ("20000_cap", REPLAY_N * 4, 1), ("5000x20", REPLAY_N, 20)):
            c = core.db()
            last = c.execute("SELECT MAX(seq) FROM events").fetchone()[0] or 0
            c.close()
            core.reset_stats()
            await asyncio.sleep(0.6)
            insert_events(core, n)
            c = core.db()
            top = c.execute("SELECT MAX(seq) FROM events").fetchone()[0]
            c.close()
            expect = list(range(max(last, top - 5000) + 1, top + 1))

            async def one(i):
                cl = Client(core, f"rp{label}_{i}")
                t0 = time.monotonic()
                await cl.connect(last_seq=last, epoch=epoch)
                await cl.wait(lambda f: f.get("type") == "event" and f.get("seq") == top, 120)  # hello_ok 也带 seq，要排除
                dt = time.monotonic() - t0
                got = [f["seq"] for f in cl.frames if f.get("type") == "event"]
                await cl.close()
                return dt, got

            async with CpuMeter(core) as m:
                res = await asyncio.gather(*(one(i) for i in range(conc)))
            correct = all(g == expect for _, g in res)
            await asyncio.sleep(0.6)  # 统计文件每 0.5 s 落盘
            st = core.stats()
            out[label] = {"offline_events": n, "replayed": len(res[0][1]), "expected": len(expect), "correct_order_no_dup": correct,
                          "first_seq": res[0][1][0] if res[0][1] else None, "clients": conc,
                          "p50_s": round(statistics.median(d for d, _ in res), 2), "max_s": round(max(d for d, _ in res), 2),
                          "cpu_pct": m.cpu_pct, "rss_peak_mb": m.peak, "loop_lag_max_ms": round(st.get("lag_max_ms", 0), 1)}
            print("replay", label, out[label], flush=True)
        out["base_seq"] = base
    finally:
        await core.stop()
    return out


# ---------------- 场景 4：50 个定时任务同时到点 + 对话并发 ----------------
async def scenario_sched(llm: MockLLM, quick: bool) -> dict:
    n = 10 if quick else SCHED_N
    core = Core(llm.port, scheduler=True)
    await core.start()
    try:
        c = core.db()
        with c:
            c.execute("UPDATE tasks SET enabled=0 WHERE is_heartbeat=1")  # 只看我们插的任务
            t = time.time()
            c.executemany("INSERT INTO tasks(job_id,title,kind,prompt,schedule_key,next_run_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                          [(f"job_load_{i}", f"压测任务{i}", "agent", f"压测任务{i}：总结一句话", "daily@09:00", t - 1, t, t) for i in range(n)])
        c.close()
        cl = Client(core, "sched-chat")
        await cl.connect()
        chat: list[dict] = []
        t0 = time.monotonic()
        async with CpuMeter(core) as m:
            while True:
                r = await turn(cl, "调度进行中聊一句", sid="main")
                chat.append(r)
                if r.get("err") == "busy":
                    await asyncio.sleep(0.2)
                cl.drop()
                c = core.db()
                rows = c.execute("SELECT status, started_at, finished_at FROM task_runs WHERE job_id LIKE 'job_load_%'").fetchall()
                c.close()
                done = [r for r in rows if r["status"] != "running"]
                if len(done) >= n or time.monotonic() - t0 > 600:
                    break
        starts = sorted(r["started_at"] for r in rows)
        ends = sorted(r["finished_at"] for r in rows if r["finished_at"])
        ev = sorted([(s, 1) for s in starts] + [(e, -1) for e in ends])
        cur = peak = 0
        for _, d in ev:
            cur += d
            peak = max(peak, cur)
        c = core.db()
        nxt = c.execute("SELECT COUNT(*) FROM tasks WHERE job_id LIKE 'job_load_%' AND next_run_at > ?", (time.time(),)).fetchone()[0]
        dup = c.execute("SELECT COUNT(*) FROM (SELECT job_id, COUNT(*) n FROM task_runs WHERE job_id LIKE 'job_load_%' GROUP BY job_id HAVING n>1)").fetchone()[0]
        c.close()
        out = {"tasks": n, "succeeded": sum(1 for r in rows if r["status"] == "succeeded"), "failed": sum(1 for r in rows if r["status"] == "failed"),
               "first_start_after_s": round(starts[0] - (t0 + time.time() - time.monotonic()), 2) if starts else None,
               "all_done_s": round(ends[-1] - starts[0], 1) if ends else None, "peak_concurrent_runs": peak,
               "rescheduled_next_run": nxt, "jobs_run_twice": dup, "chat_during": summarize(chat), "cpu_pct": m.cpu_pct, "rss_peak_mb": m.peak,
               "loop_lag_max_ms": round(core.stats().get("lag_max_ms", 0), 1)}
        print("sched", out, flush=True)
        await cl.close()
        return out
    finally:
        await core.stop()


# ---------------- 场景 5：feed / ideas 管线与对话并发 ----------------
async def chat_burst(core: Core, n: int, turns: int, tag: str) -> list[dict]:
    clients = [Client(core, f"{tag}{i}") for i in range(n)]
    await asyncio.gather(*(c.connect() for c in clients))
    res: list[dict] = []

    async def run(cl):
        sid = None
        for k in range(turns):
            r = await turn(cl, f"{tag} 第{k}轮", sid=sid, side=sid is None)
            sid = r.get("sid") or sid
            res.append(r)
            cl.drop()

    await asyncio.gather(*(run(c) for c in clients))
    await asyncio.gather(*(c.close() for c in clients))
    return res


async def scenario_pipe(llm: MockLLM, quick: bool) -> dict:
    core = await Core(llm.port).start()
    try:
        base = summarize(await chat_burst(core, 5, 3, "base"))
        ctl = Client(core, "pipe")
        await ctl.connect()
        await ctl.req("feed.prompt.update", {"prompt": "压测：个人助理 agent 的新闻，每天几条"})
        t0 = time.monotonic()

        async def feed():
            r = await ctl.req("feed.regenerate", {"kind": "adhoc"}, 600)
            return {"ok": r["ok"], "err": None if r["ok"] else r["error"], "s": round(time.monotonic() - t0, 1)}

        async def ideas():
            r = await ctl.req("ideas.generate", {}, 30)
            if not r["ok"]:
                return {"ok": False, "err": r["error"]}
            f = await ctl.wait(lambda f: f.get("event") == "ideas.updated" and f["payload"].get("change") in ("generated", "failed", "no_change")
                               or (f.get("event") == "job.progress" and f["payload"].get("workflow") == "ideas" and f["payload"].get("status") in ("done", "failed")), 600)
            return {"ok": True, "result": f["payload"].get("change") or f["payload"].get("status"), "s": round(time.monotonic() - t0, 1)}

        async with CpuMeter(core) as m:
            f_res, i_res, during = await asyncio.gather(feed(), ideas(), chat_burst(core, 5, 3, "pipe"))
        c = core.db()
        wf = [dict(r) for r in c.execute("SELECT workflow, status, outcome, (finished_at-started_at) AS s FROM workflow_runs").fetchall()]
        c.close()
        await ctl.close()
        out = {"chat_baseline": base, "chat_during_pipelines": summarize(during), "feed": f_res, "ideas": i_res, "workflow_runs": wf,
               "cpu_pct": m.cpu_pct, "rss_peak_mb": m.peak, "loop_lag_max_ms": round(core.stats().get("lag_max_ms", 0), 1)}
        print("pipe", out, flush=True)
        return out
    finally:
        await core.stop()


# ---------------- 场景 6：多个假节点并发 invoke（正常 / 超时 / 断开） ----------------
async def scenario_nodes(llm: MockLLM, quick: bool) -> dict:
    core = await Core(llm.port).start()
    try:
        kinds = {"ok": 6, "timeout": 2, "drop": 2}
        nodes = []
        for kind, k in kinds.items():
            for i in range(k):
                nid = f"node_{kind}_{i}"
                cl = Client(core, nid)
                await cl.connect()
                await cl.req("node.register", {"node_id": nid, "platform": "android", "display_name": nid,
                                               "commands": [{"name": "probe.run", "description": "压测", "timeout_ms": 2000}]})

                async def on(cl, f, kind=kind):
                    if f.get("type") != "invoke":
                        return
                    if kind == "ok":
                        await asyncio.sleep(0.05)
                        await cl.ws.send_json({"type": "req", "id": "res-" + f["id"], "method": "client.invoke.result",
                                               "params": {"invoke_id": f["id"], "ok": True, "result": {"ok": 1}}})
                    elif kind == "drop":
                        await asyncio.sleep(0.2)
                        asyncio.ensure_future(cl.ws.close())

                cl.on_frame = on
                nodes.append((nid, kind, cl))
        callers = [Client(core, f"caller{i}") for i in range(len(nodes))]
        await asyncio.gather(*(c.connect() for c in callers))
        core.reset_stats()

        async def call(cl, nid):
            t0 = time.monotonic()
            r = await turn(cl, f"调一下 [[invoke:{nid}:probe.run]]", side=True)
            tc = next((f for f in cl.frames if f.get("event") == "delta.tool_completed" and f["payload"]["session_id"] == r.get("sid")), None)
            return {"node": nid, "turn_ok": r["ok"], "tool_status": tc["payload"]["status"] if tc else None,
                    "tool_ms": round((tc["_t"] - t0) * 1000) if tc else None, "summary": tc["payload"]["summary"][:80] if tc else None}

        async with CpuMeter(core) as m:
            res = await asyncio.gather(*(call(c, nid) for c, (nid, _, _) in zip(callers, nodes)))
        await asyncio.sleep(0.3)
        hc = Client(core, "nodes-check")
        await hc.connect()
        devs = {d["node_id"]: d["online"] for d in (await hc.req("devices.list"))["result"]["devices"]}
        await hc.close()
        by = {}
        for (nid, kind, _), r in zip(nodes, res):
            by.setdefault(kind, []).append(r)
        out = {k: {"n": len(v), "tool_status": sorted({x["tool_status"] for x in v if x["tool_status"]}),
                   "tool_ms_max": max((x["tool_ms"] or 0) for x in v), "turn_ok": sum(x["turn_ok"] for x in v)} for k, v in by.items()}
        out["offline_after_drop"] = all(not devs.get(nid, True) for nid, kind, _ in nodes if kind == "drop")
        out["cpu_pct"], out["rss_peak_mb"] = m.cpu_pct, m.peak
        print("nodes", out, flush=True)
        for c in callers + [cl for _, _, cl in nodes]:
            await c.close()
        return out
    finally:
        await core.stop()


# ---------------- 场景 7：云端浏览器 3 个并发窗口（本机 headless）的资源与回收 ----------------
def chromium_procs(core: Core) -> list:
    return [p for p in core.ps.children(recursive=True) if "chrom" in (p.name() or "").lower() or "headless_shell" in (p.name() or "")]


async def scenario_browser(llm: MockLLM, quick: bool) -> dict:
    core = await Core(llm.port, env={"PAM_BROWSER_MODE": "headless"}).start()
    try:
        cl = Client(core, "br")
        await cl.connect()
        base = core.resources()
        t0 = time.monotonic()
        res = await asyncio.gather(*(cl.req("browser.lease", {"title": f"压测窗口{i}"}, 120) for i in range(3)))
        open_s = round(time.monotonic() - t0, 1)
        ok = [r for r in res if r["ok"]]
        ids = [r["result"]["browser_task_id"] for r in ok]
        await asyncio.sleep(1)
        up = core.resources()
        n_up = len(chromium_procs(core))
        rss_chrome = round(sum(p.memory_info().rss for p in chromium_procs(core)) / 2**20, 1)
        stops = await asyncio.gather(*(cl.req("browser_task.stop", {"browser_task_id": i}, 60) for i in ids))
        await asyncio.sleep(2)
        after = core.resources()
        n_after = len(chromium_procs(core))
        out = {"opened": len(ok), "errors": [r["error"] for r in res if not r["ok"]], "open_wall_s": open_s,
               "chromium_procs_open": n_up, "chromium_rss_mb": rss_chrome, "tree_rss_mb": {"before": base["rss_tree_mb"], "open": up["rss_tree_mb"],
                                                                                         "after_stop": after["rss_tree_mb"]},
               "stopped_ok": sum(1 for s in stops if s["ok"]), "chromium_procs_after_stop": n_after, "children_after_stop": after["children"]}
        print("browser", out, flush=True)
        await cl.close()
        return out
    finally:
        await core.stop()


# ---------------- 场景 8：慢客户端（握手后不读）对其他连接的影响 ----------------
async def scenario_slow(llm: MockLLM, quick: bool) -> dict:
    core = await Core(llm.port, extra_toml="[net]\nws_heartbeat_s = 5\n").start()
    try:
        socks = []
        for i in range(3):
            s = socket.socket()
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            s.connect(("127.0.0.1", core.port))
            key = base64.b64encode(os.urandom(16)).decode()
            s.sendall((f"GET /v1/ws HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                       "Sec-WebSocket-Version: 13\r\n\r\n").encode())
            hello = json.dumps({"type": "hello", "access_token": await core.token(f"slow{i}"), "last_seq": 0}).encode()
            mask = os.urandom(4)
            s.sendall(bytes([0x81, 0x80 | 126]) + len(hello).to_bytes(2, "big") + mask + bytes(b ^ mask[j % 4] for j, b in enumerate(hello)))
            socks.append(s)
        await asyncio.sleep(0.5)
        core.reset_stats()
        async with CpuMeter(core) as m:
            res = await chat_burst(core, 10, 3, "fast")
        st = core.stats()
        await asyncio.sleep(12)  # 心跳 5 s：约 7.5 s 内应关掉慢连接
        alive = 0
        for s in socks:
            s.setblocking(False)
            try:
                while s.recv(65536):  # 把积压读完：读到 EOF（b""）= 服务端已关
                    pass
            except BlockingIOError:
                alive += 1  # 没有 EOF、暂时没数据：还开着
            except OSError:
                pass  # RST：已关
            s.close()
        out = {"slow_clients": len(socks), "fast": summarize(res), "rss_peak_mb": m.peak, "loop_lag_max_ms": round(st.get("lag_max_ms", 0), 1),
               "slow_still_open_after_12s": alive}
        print("slow", out, flush=True)
        return out
    finally:
        await core.stop()


# ---------------- 真模型冒烟（并发 2） ----------------
async def smoke_real() -> dict:
    core = await Core(None, real=True).start()
    try:
        cl = Client(core, "smoke")
        await cl.connect()
        st = (await cl.req("core.status", {}, 30))["result"]
        if not st.get("relay_ok"):
            return {"skipped": "默认 provider 都不可用（relay_ok=false）", "models": st.get("models", {}).get("chat")}
        res = await asyncio.gather(turn(cl, "用一句话介绍你自己。", side=True), turn(cl, "1+1 等于几？只回答数字。", side=True))
        await cl.close()
        errs = [ln.split("ERROR", 1)[1].strip()[:200] for ln in (core.dir / "core.log").read_text(encoding="utf-8").splitlines() if "turn error" in ln]
        return {"model": st["models"]["chat"], **summarize(list(res)), "core_errors": errs}
    finally:
        await core.stop()


# ---------------- 报告 ----------------
def fmt(v) -> str:
    return "-" if v is None else str(v)


def render(res: dict) -> str:
    L = [f"## 结果（{res['when']}，mock 模型 TTFT {TTFT_MS:.0f} ms / 每 token {TOKEN_MS:.0f} ms × {TOKENS}）", ""]
    if "chat" in res:
        L += ["### 并发聊天（每客户端 %d 轮；客户端 0 用主聊天，其余开旁聊）" % TURNS_PER_CLIENT, "",
              "| 客户端 | 轮数 | 错误率 | TTFT p50/p95/p99 ms | 整轮 p50/p95/p99 ms | Core CPU %（压测进程 %） | RSS 峰值 MB | 事件/轮 | 事件字节 | DB 写锁等待 max ms | 写持有 max ms | 循环卡顿 max/p99 ms |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for r in res["chat"]:
            L.append(f"| {r['clients']} | {r['turns']} | {r['error_rate']:.2%} {r['error_kinds'] or ''} | {fmt(r['ttft_p50'])}/{fmt(r['ttft_p95'])}/{fmt(r['ttft_p99'])} | "
                     f"{fmt(r['turn_p50'])}/{fmt(r['turn_p95'])}/{fmt(r['turn_p99'])} | {r['cpu_pct']}（{r.get('harness_cpu_pct', '-')}） | {r['rss_peak_mb']} | {r['events_per_turn']} | "
                     f"{r['event_bytes_added']} | {r['lock_wait_max_ms']} | {r['hold_max_ms']} | {r['loop_lag_max_ms']}/{r['loop_lag_p99_ms']} |")
        L.append("")
    for key, title in (("long", "长会话"), ("replay", "离线事件续推"), ("sched", "定时任务同时到点"), ("pipe", "feed / ideas 管线与对话并发"),
                       ("nodes", "节点并发 invoke"), ("browser", "云端浏览器 3 并发（headless）"), ("slow", "慢客户端"), ("smoke_real", "真模型冒烟（并发 2）")):
        if key in res:
            L += [f"### {title}", "", "```json", json.dumps(res[key], ensure_ascii=False, indent=1), "```", ""]
    return "\n".join(L)


def write_report(res: dict) -> None:
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    old = json.loads(OUT_JSON.read_text(encoding="utf-8")) if OUT_JSON.exists() else {}
    old.update(res)  # --only 跑部分场景时保留其他场景上次的结果
    OUT_JSON.write_text(json.dumps(old, ensure_ascii=False, indent=1), encoding="utf-8")
    head = OUT_MD.read_text(encoding="utf-8").split("<!-- results -->")[0] if OUT_MD.exists() else "# 压测\n\n"
    OUT_MD.write_text(head.rstrip() + "\n\n<!-- results -->\n<!-- 以下由 scripts/load_test.py 生成，重跑会覆盖 -->\n\n" + render(old) + "\n", encoding="utf-8")


SCENARIOS = {"chat": scenario_chat, "long": scenario_long, "replay": scenario_replay, "sched": scenario_sched, "pipe": scenario_pipe,
             "nodes": scenario_nodes, "browser": scenario_browser, "slow": scenario_slow}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default=",".join(SCENARIOS))
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--smoke-real", action="store_true")
    a = ap.parse_args()
    llm = await MockLLM(0, TTFT_MS, TOKEN_MS, TOKENS).start()
    res: dict = {"when": time.strftime("%Y-%m-%d %H:%M")}
    try:
        for name in [x for x in a.only.split(",") if x]:
            try:
                res[name] = await SCENARIOS[name](llm, a.quick)
            except Exception as e:  # noqa: BLE001  一个场景挂了不影响其余
                res[name] = {"crashed": f"{type(e).__name__}: {e}"}
                print(name, "crashed", repr(e), flush=True)
            write_report(res)
        if a.smoke_real:
            res["smoke_real"] = await smoke_real()
            write_report(res)
    finally:
        await llm.stop()
    print(f"写入 {OUT_MD} / {OUT_JSON}")


if __name__ == "__main__":
    if "--core-child" in sys.argv:
        core_child()
    else:
        asyncio.run(main())
