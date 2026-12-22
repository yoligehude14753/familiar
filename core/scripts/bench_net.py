#!/usr/bin/env python3
# 干什么：测 端↔Core↔模型 的网络体验：TTFT（发送→首个 delta）、每 token 推送延迟、整轮耗时、帧数/线上字节、断线恢复、半开连接检出、模型链路连接复用与多路径切换；可注入延迟和丢包。
# 怎么跑：cd core && uv run --with msgpack --with cbor2 python scripts/bench_net.py --label after [--policy new] [--quick]；结果写 ../docs/bench/net-<label>.json 并打印表格。
# 需要什么：只用本机回环。假模型（SSE）+ Python TCP 中继（延迟/丢包/断线/黑洞）+ 进程内 Core 网关；不改系统网络、不碰 Clash/Tailscale/SSH 隧道。
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import statistics
import sys
import tempfile
import time
import zlib
from pathlib import Path

import aiohttp
from aiohttp import web

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

TOKENS = int(os.environ.get("BENCH_TOKENS", 300))       # 每轮回复 token 数（每 token 2 个汉字，便于按长度换算 token 序号）
TOKEN_MS = float(os.environ.get("BENCH_TOKEN_MS", 15))   # 模型出 token 间隔（≈66 tok/s，接近 heyi Qwen3.8-Flash 实测量级）
PREFILL_MS = float(os.environ.get("BENCH_PREFILL_MS", 300))
MODEL_LINK_MS = float(os.environ.get("BENCH_MODEL_LINK_MS", 10))  # Core→模型链路单向延迟（模拟 SSH 隧道）
CONDITIONS = [(0, 0.0), (100, 0.0), (0, 0.02), (100, 0.02)]       # (附加 RTT ms, 丢包率)
PW = "bench passphrase 123"
MSS = 1400
now = time.monotonic


# ---------------- 损伤中继：每段按丢包率决定是否“重传”（等 RTO 再送达，且阻塞后续数据 = TCP 队头阻塞） ----------------
class Relay:
    def __init__(self, upstream_port: int, rtt_ms: float = 0, loss: float = 0.0):
        self.up = upstream_port
        self.rtt, self.loss = rtt_ms / 1000, loss
        self.conns: list[dict] = []
        self.down_bytes = 0
        self.accepted = 0
        self.server: asyncio.base_events.Server | None = None

    @property
    def port(self) -> int:
        return self.server.sockets[0].getsockname()[1]

    async def start(self) -> "Relay":
        self.server = await asyncio.start_server(self._on, "127.0.0.1", 0)
        return self

    def rto(self) -> float:
        return max(0.2, 1.5 * self.rtt + 0.05)  # Linux 最小 RTO 200 ms

    async def _on(self, cr: asyncio.StreamReader, cw: asyncio.StreamWriter) -> None:
        self.accepted += 1
        await asyncio.sleep(self.rtt)  # 三次握手一个 RTT
        try:
            ur, uw = await asyncio.open_connection("127.0.0.1", self.up)
        except OSError:
            cw.close()
            return
        c = {"cw": cw, "uw": uw, "black": False, "alive": True}
        self.conns.append(c)
        await asyncio.gather(self._pipe(cr, uw, c, down=False), self._pipe(ur, cw, c, down=True), return_exceptions=True)
        c["alive"] = False
        for w in (cw, uw):
            w.close()

    async def _pipe(self, r: asyncio.StreamReader, w: asyncio.StreamWriter, c: dict, down: bool) -> None:
        q: asyncio.Queue = asyncio.Queue()
        last = [0.0]

        async def writer():
            try:
                await _write()
            except (ConnectionError, OSError):
                pass

        async def _write():
            while True:
                at, data = await q.get()
                if data is None:
                    w.close()
                    return
                d = at - now()
                if d > 0:
                    await asyncio.sleep(d)
                if c["black"]:
                    continue  # 黑洞：数据静默丢弃，连接不断（Wi-Fi→4G 后旧路径就是这样）
                w.write(data)
                if down:
                    self.down_bytes += len(data)
                await w.drain()

        wt = asyncio.create_task(writer())
        try:
            while True:
                data = await r.read(65536)
                if not data:
                    break
                segs = max(1, -(-len(data) // MSS))
                lost = sum(1 for _ in range(segs) if random.random() < self.loss)
                at = max(now() + self.rtt / 2 + lost * self.rto(), last[0])  # 保序：不早于前一块
                last[0] = at
                q.put_nowait((at, data))
        except (ConnectionError, OSError):
            pass
        q.put_nowait((now(), None))
        await asyncio.wait({wt}, timeout=5)

    def kill(self) -> None:
        for c in self.conns:
            if c["alive"]:
                c["cw"].transport.abort()
                c["uw"].transport.abort()

    def blackhole(self) -> None:
        for c in self.conns:
            c["black"] = True

    async def close(self) -> None:
        self.kill()
        self.server.close()


# ---------------- 假模型：OpenAI 兼容 SSE；记录每个 token 的发出时刻 ----------------
class FakeModel:
    def __init__(self):
        self.emit: list[float] = []
        self.tokens = TOKENS

    def make(self) -> web.Application:
        a = web.Application()
        a.router.add_post("/v1/chat/completions", self.h_chat)
        a.router.add_get("/v1/models", self.h_models)
        return a

    async def h_models(self, req):
        return web.json_response({"data": [{"id": "bench-model"}]})

    async def h_chat(self, req):
        body = await req.json()
        n = 4 if body.get("max_tokens") == 8 else self.tokens
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(req)
        await asyncio.sleep(PREFILL_MS / 1000 if n > 4 else 0.01)
        self.emit = []
        for i in range(n):
            tok = "测" + chr(0x4E00 + i % 2000)
            self.emit.append(now())
            await resp.write(f"data: {json.dumps({'model': 'bench-model', 'choices': [{'index': 0, 'delta': {'content': tok}}]})}\n\n".encode())
            await asyncio.sleep(TOKEN_MS / 1000)
        await resp.write(b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
        return resp


async def dead_server(mode: str) -> asyncio.base_events.Server:
    """reset：接受后立刻断（SSH 隧道本地端口在、上游没起）；hang：读完请求不回（上游卡住）。"""
    async def on(r, w):
        if mode == "hang":
            await r.read(65536)
            await asyncio.sleep(3600)
        w.transport.abort()
    return await asyncio.start_server(on, "127.0.0.1", 0)


# ---------------- 进程内 Core（真网关 + 真 LLMClient），模型经 model-link 中继 ----------------
async def start_core(tmp: Path, providers: list[tuple[str, int]], coalesce_ms: float | None = None, read_timeout: float = 10):
    from pam.app import App
    from pam.conf.config import load_config
    from pam.entry.gateway import Gateway

    d = tmp / f"pam{random.randrange(1 << 30)}"
    d.mkdir(parents=True)
    prov = "".join(f'[[providers]]\nname = "{n}"\nbase_url = "http://127.0.0.1:{p}/v1"\ntoken_file = ""\nmodels = ["*"]\n\n' for n, p in providers)
    (d / "config.toml").write_text(prov + f'[relay]\nconnect_timeout_s = 5\nread_timeout_s = {read_timeout}\ntotal_timeout_s = 120\nmax_retries = 2\n\n'
                                   '[models]\nchat = "bench-model"\nfallback = []\n\n[models.effort]\n', encoding="utf-8")
    cfg = load_config(d)
    if coalesce_ms is not None and hasattr(cfg, "delta_coalesce_ms"):
        cfg.delta_coalesce_ms = coalesce_ms
    app = App(cfg)
    app.init()
    app.auth.set_passphrase(PW)
    token = app.auth.login(PW, "bench", "web", "bench")["access_token"]  # 不打印
    gw = Gateway(app, None)
    runner = web.AppRunner(gw.make_app(), access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return app, gw, runner, port, token


# ---------------- 客户端重连策略（照三端代码；new = 本次改后的三端行为） ----------------
POLICIES = {
    # web 旧：10 s 发 ping、不查 pong；断开后 1,2,4… s 退避（client.ts scheduleRetry）
    "old_web": {"delays": [1, 2, 4, 8, 16, 30], "ping": 10, "pong_timeout": None, "stall": None, "rx_alive": False},
    # Android 旧：30 s ping、15 s 无 pong 判死；1 s 起 ×2 退避（CoreClient.kt / Backoff.kt）
    "old_android": {"delays": [1, 2, 4, 8, 16, 30], "ping": 30, "pong_timeout": 15, "stall": None, "rx_alive": False},
    # 新（三端一致）：断开后立即重连一次再 0.5,1,2… 退避；任何入站帧都算存活；回复进行中 2 s 没收到帧就补发 ping，3 s 无回应判死
    "new": {"delays": [0, 0.5, 1, 2, 4, 8, 15], "ping": 25, "pong_timeout": 3, "stall": 2, "rx_alive": True},
}


class BenchClient:
    def __init__(self, port: int, token: str, policy: str):
        self.port, self.token, self.p = port, token, POLICIES[policy]
        self.last_seq = 0
        self.frames: list[tuple[float, dict]] = []
        self.raw: list[str] = []
        self.connected = asyncio.Event()
        self.hello_times: list[float] = []
        self.detect_times: list[float] = []
        self.pending: dict[str, asyncio.Future] = {}
        self.turn_active = False
        self.closed = False
        self.n = 0
        self.ws = None

    async def start(self) -> None:
        self.http = aiohttp.ClientSession()
        self.task = asyncio.create_task(self._run())
        await asyncio.wait_for(self.connected.wait(), 30)

    async def stop(self) -> None:
        self.closed = True
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        await self.http.close()

    async def _run(self) -> None:
        attempt = 0
        while not self.closed:
            ok = await self._once()
            if ok:
                attempt = 0
            ds = self.p["delays"]
            await asyncio.sleep(ds[min(attempt, len(ds) - 1)])
            attempt += 1

    async def _once(self) -> bool:
        got_hello = False
        try:
            ws = await self.http.ws_connect(f"http://127.0.0.1:{self.port}/v1/ws", compress=15, autoping=True)  # 浏览器 / OkHttp 都协商 permessage-deflate
        except (aiohttp.ClientError, OSError):
            return False
        self.ws = ws
        await ws.send_str(json.dumps({"type": "hello", "access_token": self.token, "node_id": "bench", "platform": "web", "last_seq": self.last_seq}))
        st = {"rx": now(), "pong": now(), "ping_at": None, "last_ping": now()}

        async def watchdog():
            while True:
                await asyncio.sleep(0.1)
                t = now()
                alive = max(st["pong"], st["rx"]) if self.p["rx_alive"] else st["pong"]
                if st["ping_at"] and alive >= st["ping_at"]:
                    st["ping_at"] = None
                if st["ping_at"] is None:
                    stall = self.p["stall"] and self.turn_active and t - st["rx"] >= self.p["stall"]
                    if t - st["last_ping"] >= self.p["ping"] or stall:
                        st["last_ping"] = st["ping_at"] = t
                        await ws.send_str('{"type":"ping"}')
                elif self.p["pong_timeout"] and t - st["ping_at"] > self.p["pong_timeout"]:
                    self.detect_times.append(t)
                    ws._response.close()  # 判死：直接断 TCP（不走关闭握手）
                    return

        wd = asyncio.create_task(watchdog())
        try:
            async for m in ws:
                if m.type != aiohttp.WSMsgType.TEXT:
                    continue
                t = now()
                st["rx"] = t
                f = json.loads(m.data)
                ty = f.get("type")
                if ty == "pong":
                    st["pong"] = t
                elif ty == "hello_ok":
                    got_hello = True
                    self.hello_times.append(t)
                    self.connected.set()
                elif ty == "res":
                    fut = self.pending.pop(f.get("id"), None)
                    if fut and not fut.done():
                        fut.set_result(f)
                elif ty == "event":
                    s = f.get("seq") or 0
                    if s <= self.last_seq:
                        continue
                    self.last_seq = s
                    self.frames.append((t, f))
                    self.raw.append(m.data)
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError):
            pass
        finally:
            wd.cancel()
            self.ws = None
        if not self.detect_times or self.detect_times[-1] < (self.hello_times[-1] if self.hello_times else 0):
            self.detect_times.append(now())  # 关闭被直接感知（RST / close 帧）
        return got_hello

    async def req(self, method: str, params: dict, timeout: float = 30) -> dict:
        while self.ws is None:
            await asyncio.sleep(0.005)
        self.n += 1
        rid = f"b{self.n}"
        fut = asyncio.get_running_loop().create_future()
        self.pending[rid] = fut
        await self.ws.send_str(json.dumps({"type": "req", "id": rid, "method": method, "params": params}))
        return await asyncio.wait_for(fut, timeout)

    def text_since(self, i0: int, sid: str) -> str:
        return "".join(f["payload"]["text"] for _, f in self.frames[i0:] if f["event"] == "delta.text_append" and f["payload"].get("session_id") == sid)

    async def wait_done(self, i0: int, sid: str, timeout: float = 120) -> tuple[float, dict]:
        end = now() + timeout
        while now() < end:
            for t, f in self.frames[i0:]:
                if f["event"] == "delta.turn_done" and f["payload"].get("session_id") == sid:
                    return t, f
            await asyncio.sleep(0.005)
        raise TimeoutError("turn_done 没来")


def expected_text(n: int) -> str:
    return "".join("测" + chr(0x4E00 + i % 2000) for i in range(n))


def pct(xs: list[float], p: float) -> float:
    if not xs:
        return float("nan")
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


async def one_turn(cl: BenchClient, model: FakeModel, app, relay: Relay) -> dict:
    i0, b0, s0 = len(cl.frames), relay.down_bytes, app.bus.last_seq()
    cl.turn_active = True
    t0 = now()
    r = await cl.req("chat.stream", {"text": "测一下"})
    sid = r["result"]["session_id"]
    t_done, _ = await cl.wait_done(i0, sid)
    cl.turn_active = False
    deltas = [(t, f) for t, f in cl.frames[i0:] if f["event"] == "delta.text_append" and f["payload"].get("session_id") == sid]
    lat, got = [], 0
    for t, f in deltas:
        new = got + len(f["payload"]["text"]) // 2
        for k in range(got, min(new, len(model.emit))):
            lat.append((t - model.emit[k]) * 1000)
        got = new
    text = cl.text_since(i0, sid)
    return {"ttft_ms": (deltas[0][0] - t0) * 1000 if deltas else None, "turn_ms": (t_done - t0) * 1000,
            "tok_p50_ms": pct(lat, 50), "tok_p95_ms": pct(lat, 95), "frames": len(cl.frames) - i0, "delta_frames": len(deltas),
            "down_bytes": relay.down_bytes - b0, "db_rows": app.bus.last_seq() - s0, "complete": text == expected_text(model.tokens)}


async def scenario_turns(tmp: Path, policy: str, runs: int, coalesce: float | None) -> list[dict]:
    out = []
    model = FakeModel()
    mr = web.AppRunner(model.make(), access_log=None)
    await mr.setup()
    ms = web.TCPSite(mr, "127.0.0.1", 0)
    await ms.start()
    mport = ms._server.sockets[0].getsockname()[1]
    mlink = await Relay(mport, rtt_ms=2 * MODEL_LINK_MS).start()
    app, gw, runner, port, token = await start_core(tmp, [("bench", mlink.port)], coalesce)
    try:
        for rtt, loss in CONDITIONS:
            relay = await Relay(port, rtt, loss).start()
            cl = BenchClient(relay.port, token, policy)
            await cl.start()
            await asyncio.sleep(0.2)
            rs = [await one_turn(cl, model, app, relay) for _ in range(runs)]
            await cl.stop()
            await relay.close()
            agg = {"rtt_ms": rtt, "loss": loss, "runs": runs}
            for k in ("ttft_ms", "turn_ms", "tok_p50_ms", "tok_p95_ms", "frames", "delta_frames", "down_bytes", "db_rows"):
                agg[k] = round(statistics.median(r[k] for r in rs), 1)
            agg["complete"] = all(r["complete"] for r in rs)
            out.append(agg)
            print(f"  turns rtt={rtt} loss={loss}: {agg}", flush=True)
        cl_raw = []
        relay = await Relay(port).start()  # 编码对比用：0 损伤下一轮的原始帧
        cl = BenchClient(relay.port, token, policy)
        await cl.start()
        await one_turn(cl, model, app, relay)
        cl_raw = list(cl.raw)
        await cl.stop()
        await relay.close()
    finally:
        await runner.cleanup()
        await mlink.close()
        await mr.cleanup()
        await app.close()
    return out, cl_raw


async def scenario_fault(tmp: Path, policy: str, fault: str, rtt: float, loss: float, at_s: float = 1.5, cap_s: float = 60) -> dict:
    """回复进行中注入故障：kill = 连接被 RST（切网 / NAT 超时被回收）；blackhole = 旧路径静默丢包、连接不断（Wi-Fi→4G 常见）。
    量：故障→端判死、故障→重新 hello_ok、用户看到的停顿（故障前最后一个 delta → 恢复后第一个 delta）、文本是否完整无重复。"""
    model = FakeModel()
    model.tokens = 600  # ≈9 s 的长回复，保证故障发生在流中
    mr = web.AppRunner(model.make(), access_log=None)
    await mr.setup()
    ms = web.TCPSite(mr, "127.0.0.1", 0)
    await ms.start()
    mport = ms._server.sockets[0].getsockname()[1]
    app, gw, runner, port, token = await start_core(tmp, [("bench", mport)])
    relay = await Relay(port, rtt, loss).start()
    cl = BenchClient(relay.port, token, policy)
    try:
        await cl.start()
        await asyncio.sleep(0.3)
        i0 = len(cl.frames)
        cl.turn_active = True
        r = await cl.req("chat.stream", {"text": "长一点"})
        sid = r["result"]["session_id"]
        await asyncio.sleep(at_s)
        hellos = len(cl.hello_times)
        t_f = now()
        relay.kill() if fault == "kill" else relay.blackhole()
        while len(cl.hello_times) <= hellos and now() - t_f < cap_s:
            await asyncio.sleep(0.01)
        if len(cl.hello_times) <= hellos:
            return {"policy": policy, "fault": fault, "rtt_ms": rtt, "loss": loss, "detect_s": None, "rehello_s": None, "stall_s": None,
                    "complete": False, "note": f">{cap_s:.0f}s 未检出"}
        t_h = cl.hello_times[-1]
        try:
            await cl.wait_done(i0, sid, timeout=60)
        except TimeoutError:
            pass
        ds = [t for t, f in cl.frames[i0:] if f["event"] == "delta.text_append"]
        last_before = max((t for t in ds if t < t_h), default=t_f)  # 用户看到的最后一个字
        first_after = min((t for t in ds if t >= t_h), default=None)  # 恢复后补推的第一个字
        det = [t for t in cl.detect_times if t >= t_f]
        return {"policy": policy, "fault": fault, "rtt_ms": rtt, "loss": loss, "detect_s": round((det[0] if det else t_h) - t_f, 2),
                "rehello_s": round(t_h - t_f, 2), "stall_s": round(first_after - last_before, 2) if first_after else None,
                "complete": cl.text_since(i0, sid) == expected_text(model.tokens)}
    finally:
        cl.turn_active = False
        await cl.stop()
        await relay.close()
        await runner.cleanup()
        await mr.cleanup()
        await app.close()


async def scenario_model_link(tmp: Path) -> dict:
    """Core→模型：10 次连续短调用（agent 工具循环就是这样一步一调）的平均耗时与新建 TCP 连接数；链路 RTT 40 ms（隧道/LAN 量级）。"""
    from pam.model.llm import LLMClient

    model = FakeModel()
    mr = web.AppRunner(model.make(), access_log=None)
    await mr.setup()
    ms = web.TCPSite(mr, "127.0.0.1", 0)
    await ms.start()
    mport = ms._server.sockets[0].getsockname()[1]
    link = await Relay(mport, rtt_ms=40).start()
    app, gw, runner, port, token = await start_core(tmp, [("bench", link.port)])
    try:
        llm: LLMClient = app.llm
        ts = []
        for _ in range(10):
            t0 = now()
            await llm.chat([{"role": "user", "content": "hi"}], role="chat", max_tokens=8)
            ts.append((now() - t0) * 1000)
        res = {"calls": 10, "mean_ms": round(statistics.mean(ts[1:]), 1), "first_ms": round(ts[0], 1), "tcp_connects": link.accepted}
        if hasattr(llm, "aclose"):
            await llm.aclose()
        return res
    finally:
        await runner.cleanup()
        await link.close()
        await mr.cleanup()
        await app.close()


async def scenario_multipath(tmp: Path, mode: str) -> dict:
    """两条路：第一条坏（reset = 隧道端口在但上游没起；hang = 上游不回），第二条好。量第一次与第二次调用耗时。"""
    model = FakeModel()
    mr = web.AppRunner(model.make(), access_log=None)
    await mr.setup()
    ms = web.TCPSite(mr, "127.0.0.1", 0)
    await ms.start()
    mport = ms._server.sockets[0].getsockname()[1]
    dead = await dead_server(mode)
    dport = dead.sockets[0].getsockname()[1]
    app, gw, runner, port, token = await start_core(tmp, [("tunnel", dport), ("direct", mport)], read_timeout=10)
    try:
        out = {"mode": mode}
        for k in ("first_ms", "second_ms"):
            t0 = now()
            try:
                r = await app.llm.chat([{"role": "user", "content": "hi"}], role="chat", max_tokens=8)
                out[k] = round((now() - t0) * 1000, 1)
                out[k.replace("ms", "via")] = r.provider
            except Exception as e:  # noqa: BLE001
                out[k] = None
                out[k.replace("ms", "via")] = type(e).__name__
        if hasattr(app.llm, "aclose"):
            await app.llm.aclose()
        return out
    finally:
        await runner.cleanup()
        dead.close()
        await mr.cleanup()
        await app.close()


def codec_compare(raw: list[str]) -> dict:
    """同一轮的事件帧换编码：JSON / JSON+permessage-deflate（上下文接管，同浏览器默认）/ msgpack / msgpack+deflate / CBOR。单位：字节。"""
    objs = [json.loads(s) for s in raw]

    def deflate(blobs: list[bytes]) -> int:
        z = zlib.compressobj(zlib.Z_DEFAULT_COMPRESSION, zlib.DEFLATED, -15)
        return sum(len(z.compress(b) + z.flush(zlib.Z_SYNC_FLUSH)) - 4 for b in blobs)

    js = [s.encode() for s in raw]
    out = {"frames": len(raw), "json": sum(map(len, js)), "json_deflate": deflate(js)}
    try:
        import msgpack  # type: ignore

        mp = [msgpack.packb(o) for o in objs]
        out["msgpack"], out["msgpack_deflate"] = sum(map(len, mp)), deflate(mp)
    except ImportError:
        out["msgpack"] = out["msgpack_deflate"] = None
    try:
        import cbor2  # type: ignore

        out["cbor"] = sum(len(cbor2.dumps(o)) for o in objs)
    except ImportError:
        out["cbor"] = None
    t0 = time.perf_counter()
    for s in raw:
        json.loads(s)
    out["json_decode_us_per_frame"] = round((time.perf_counter() - t0) / max(1, len(raw)) * 1e6, 2)
    return out


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True, help="结果名：baseline / after …")
    ap.add_argument("--policy", default=None, help="客户端重连策略：new / old（old = old_web 与 old_android 都跑）；缺省按 label 推断")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--coalesce-ms", type=float, default=None, help="覆盖 Core 的 delta 合并窗口（新代码才有）")
    ap.add_argument("--quick", action="store_true", help="每条件 1 轮，跳过故障场景")
    ap.add_argument("--only", default="", help="逗号分隔：turns,fault,model,multipath")
    a = ap.parse_args()
    random.seed(7)
    policy = a.policy or ("old" if a.label.startswith("baseline") else "new")
    turn_policy = "new" if policy == "new" else "old_web"
    only = set(filter(None, a.only.split(","))) or {"turns", "fault", "model", "multipath"}
    res: dict = {"label": a.label, "policy": policy, "tokens": TOKENS, "token_ms": TOKEN_MS, "prefill_ms": PREFILL_MS,
                 "model_link_ms": MODEL_LINK_MS, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        if "turns" in only:
            print("== 回复流：TTFT / 每 token 延迟 / 整轮 / 帧数 / 字节", flush=True)
            res["turns"], raw = await scenario_turns(tmp, turn_policy, 1 if a.quick else a.runs, a.coalesce_ms)
            res["codec"] = codec_compare(raw)
            print("  codec:", res["codec"], flush=True)
        if "fault" in only and not a.quick:
            print("== 断线 / 半开连接恢复", flush=True)
            pols = ["new"] if policy == "new" else ["old_web", "old_android"]
            res["fault"] = []
            for pol in pols:
                for fault, rtt, loss in (("kill", 0, 0.0), ("kill", 100, 0.02), ("blackhole", 100, 0.02)):
                    r = await scenario_fault(tmp, pol, fault, rtt, loss)
                    res["fault"].append(r)
                    print("  ", r, flush=True)
        if "model" in only:
            print("== Core→模型 连接复用", flush=True)
            res["model_link"] = await scenario_model_link(tmp)
            print("  ", res["model_link"], flush=True)
        if "multipath" in only:
            print("== 多路径：坏路在前", flush=True)
            res["multipath"] = [await scenario_multipath(tmp, m) for m in ("reset", "hang")]
            for r in res["multipath"]:
                print("  ", r, flush=True)
    out = ROOT.parent / "docs" / "bench" / f"net-{a.label}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    if a.only and out.exists():  # 只重跑部分场景：合并进已有结果
        res = {**json.loads(out.read_text(encoding="utf-8")), **{k: v for k, v in res.items() if k not in ("label", "policy")}}
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"写入 {out}")


if __name__ == "__main__":
    asyncio.run(main())
