#!/usr/bin/env python3
# 干什么：复现 / 排除「多条 WS 同时 1006 断开」（e2e/REPORT.md 线上 heyi 观察 1，docs/ws-1006-investigation.md）。
#   临时 PAM_HOME 起一个本机 `pam serve`（模型走 scripts/mock_llm.py 假模型），开 N 条 WS，制造大广播（chat.stream 的 delta 流、
#   ideas.generate、直接往 events 表塞大 payload 事件），同时让其中一条连接「读得很慢 / 半关闭」，或在服务端 ping 刚发出时 SIGSTOP 冻住 Core
#   模拟事件循环卡死，或 SIGTERM 模拟部署重启，看其余健康连接会不会被连带断开。每种场景可重复跑多次，输出每条连接的 close_code /
#   客户端异常 / 收到的帧数，以及 Core 日志里的「ws 断开」行。
# 怎么跑：cd core && uv run python scripts/ws_broadcast_stress.py [--scenario baseline,slow,halfclose,stall,restart] [--clients 4] [--repeat 3]
#         [--heartbeat 6] [--stall-s 5] [--big-kb 512 --big-n 10] [--tokens 400] [--ideas] [--json out.json]
# 需要什么：只用本机回环（不连 heyi、不调真模型）；aiohttp（core 依赖里有）。退出码：非 stall/restart 场景出现健康连接被连带断开时为 1。
from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import aiohttp

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests" / "support"))
from mock_llm import MockLLM  # noqa: E402
import temp_core  # noqa: E402  测试 Familiar 助手：选端口、建目录、假地址、删前记 host_id（运行环境管理步 8）


# ---------------- 临时 Core ----------------
class Core:
    """临时 PAM_HOME 里的 `pam serve` 子进程：假模型 provider、不跑调度器、心跳按参数。"""

    def __init__(self, llm_port: int, heartbeat_s: float, reuse_dir: Path | None = None, port: int | None = None):
        self.home = temp_core.make_home("pam-ws1006-", home=reuse_dir, port=port or True)
        self.dir, self.port = self.home.path, self.home.port
        (self.dir / "config.toml").write_text(
            f'[[providers]]\nname = "mock"\nbase_url = "http://127.0.0.1:{llm_port}/v1"\ntoken_file = ""\nmodels = ["*"]\n\n'
            '[relay]\nconnect_timeout_s = 5\nread_timeout_s = 60\ntotal_timeout_s = 300\nmax_retries = 1\n\n'
            '[models]\nchat = "mock-model"\nfallback = []\n\n[models.effort]\n\n'
            '[feed]\ninclude_machine_status = false\n\n'
            f"[net]\nws_heartbeat_s = {heartbeat_s}\ndelta_coalesce_ms = 0\n\n", encoding="utf-8")
        self.proc: subprocess.Popen | None = None
        self.log_path = self.dir / "serve.log"

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    async def start(self) -> "Core":
        args = [sys.executable, "-m", "pam.cli", "--data-dir", str(self.dir), "serve", "--host", "127.0.0.1", "--port", str(self.port), "--no-scheduler"]
        self._log = open(self.log_path, "w", encoding="utf-8")
        temp_core.check(self.dir)
        self.proc = subprocess.Popen(args, cwd=ROOT, stdout=self._log, stderr=subprocess.STDOUT,
                                     env=temp_core.env_for(self.home, PYTHONPATH=str(ROOT / "src")))
        temp_core.register_proc(self.home, self.proc.pid)
        async with aiohttp.ClientSession() as s:
            for _ in range(300):
                if self.proc.poll() is not None:
                    raise RuntimeError(f"pam serve 退出 rc={self.proc.returncode}，看 {self.log_path}")
                try:
                    async with s.get(f"{self.url}/v1/health") as r:
                        if r.status == 200:
                            return self
                except aiohttp.ClientError:
                    pass
                await asyncio.sleep(0.1)
        raise RuntimeError(f"Core 没起来，看 {self.log_path}")

    def db(self) -> sqlite3.Connection:
        c = sqlite3.connect(str(self.dir / "pam.db"), timeout=30)
        c.row_factory = sqlite3.Row
        return c

    def inject_events(self, n: int, kb: int, type_: str = "ideas.updated") -> list[int]:
        """另一个进程直接写 events 表（CLI 也是这么写的）：网关的 _pump 1 s 兜底轮询会推给每条连接。payload 约 kb KB。"""
        blob = "点" * (kb * 1024 // 3)  # 一个汉字 3 字节 UTF-8
        seqs = []
        c = self.db()
        try:
            with c:
                for i in range(n):
                    cur = c.execute("INSERT INTO events(origin_core,type,payload,ts) VALUES(?,?,?,?)",
                                    ("local", type_, json.dumps({"change": "stress", "i": i, "blob": blob}, ensure_ascii=False), time.time()))
                    seqs.append(cur.lastrowid)
        finally:
            c.close()
        return seqs

    def log_offset(self) -> int:
        p = self.dir / "logs" / "core.log"
        return p.stat().st_size if p.exists() else 0

    def disconnect_lines(self, offset: int) -> list[str]:
        """Core 日志里 offset 之后新增的「ws 断开 / ws 错误 / 后台任务失败」行（服务端看到的 close_code 与异常）。"""
        p = self.dir / "logs" / "core.log"
        if not p.exists():
            return []
        with open(p, "rb") as f:
            f.seek(offset)
            text = f.read().decode("utf-8", errors="replace")
        return [ln.split(" pam.entry.gateway ", 1)[-1][:220] for ln in text.splitlines() if "ws 断开" in ln or "ws 错误" in ln or "后台任务失败" in ln]

    async def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                os.kill(self.proc.pid, signal.SIGCONT)  # stall 场景中途退出时别留下冻住的进程
            except ProcessLookupError:
                pass
            self.proc.send_signal(signal.SIGTERM)
            for _ in range(100):
                if self.proc.poll() is not None:
                    break
                await asyncio.sleep(0.1)
            else:
                self.proc.kill()
        self._log.close()


# ---------------- WS 客户端 ----------------
class Client:
    """一条 WS：后台读帧；记录关闭码、客户端异常、收到的事件数、最大 seq。"""

    def __init__(self, http: aiohttp.ClientSession, core: Core, name: str):
        self.http, self.core, self.name = http, core, name
        self.ws: aiohttp.ClientWebSocketResponse | None = None
        self.frames = 0
        self.events = 0
        self.bytes = 0
        self.max_seq = 0
        self.by_event: dict[str, int] = {}
        self.closed_at: float | None = None
        self.close_code: int | None = None
        self.exc: str | None = None
        self.send_err: str | None = None
        self.res: dict[str, dict] = {}
        self._n = 0
        self._reader: asyncio.Task | None = None
        self.t0 = time.monotonic()
        self.pinged = asyncio.Event()  # 收到服务端 ping（自己回 pong）：stall 场景用它对齐 SIGSTOP 时机
        self.pings = 0
        self.on_ping = None  # 收到 ping、回 pong 之前调用（stall 场景：先冻住 Core，再让 pong 进它的内核缓冲）

    async def connect(self) -> dict:
        async with self.http.post(f"{self.core.url}/v1/auth/login", json={"node_id": self.name, "platform": "web", "display_name": self.name}) as r:
            tok = (await r.json())["access_token"]
        self.ws = await self.http.ws_connect(f"ws://127.0.0.1:{self.core.port}/v1/ws", heartbeat=None, autoping=False, max_msg_size=64 * 2**20)
        await self.ws.send_json({"type": "hello", "access_token": tok, "node_id": self.name, "platform": "web", "last_seq": 0})
        m = await self.ws.receive(timeout=10)
        hello = json.loads(m.data)
        assert hello.get("type") == "hello_ok", hello
        self.t0 = time.monotonic()
        self._reader = asyncio.ensure_future(self._read())
        return hello

    async def _read(self) -> None:
        try:
            async for m in self.ws:
                if m.type == aiohttp.WSMsgType.TEXT:
                    self.frames += 1
                    self.bytes += len(m.data)
                    f = json.loads(m.data)
                    if f.get("type") == "event":
                        self.events += 1
                        self.by_event[f["event"]] = self.by_event.get(f["event"], 0) + 1
                        if f.get("seq"):
                            self.max_seq = max(self.max_seq, f["seq"])
                    elif f.get("type") == "res":
                        self.res[f["id"]] = f
                elif m.type == aiohttp.WSMsgType.PING:  # autoping=False：自己回 pong，顺便记下时间
                    self.pings += 1
                    if self.on_ping:
                        self.on_ping()
                    try:
                        await self.ws.pong(m.data)
                    except Exception:  # noqa: BLE001
                        pass
                    self.pinged.set()
                elif m.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED):
                    break
        finally:
            self.closed_at = time.monotonic() - self.t0
            self.close_code = self.ws.close_code
            self.exc = repr(self.ws.exception()) if self.ws.exception() else None

    async def req(self, method: str, params: dict | None = None, timeout: float = 60) -> dict:
        self._n += 1
        rid = f"{self.name}-{self._n}"
        try:
            await self.ws.send_json({"type": "req", "id": rid, "method": method, "params": params or {}})
        except Exception as e:  # noqa: BLE001  客户端侧的 Cannot write to closing transport 就在这里出现
            self.send_err = f"{type(e).__name__}: {e}"
            raise
        end = time.monotonic() + timeout
        while rid not in self.res:
            if self.ws.closed or time.monotonic() > end:
                raise ConnectionError(f"{self.name} 等 {method} 响应失败 closed={self.ws.closed} code={self.ws.close_code}")
            await asyncio.sleep(0.02)
        return self.res[rid]

    def pause_reading(self) -> bool:
        """读得很慢：停掉 TCP 读（内核接收缓冲填满后服务端 write 进入背压；ping 也收不到、pong 也发不出）。"""
        tr = None
        try:
            tr = self.ws._response.connection.transport  # noqa: SLF001
        except AttributeError:
            try:
                tr = self.ws._conn.transport  # noqa: SLF001
            except AttributeError:
                pass
        if tr is None:
            return False
        tr.pause_reading()
        return True

    def half_close(self) -> bool:
        """半关闭：客户端 shutdown(SHUT_WR)，不再往服务端写（服务端 receive 读到 EOF），自己还在读。"""
        try:
            sock = self.ws._response.connection.transport.get_extra_info("socket")  # noqa: SLF001
            sock.shutdown(socket.SHUT_WR)
            return True
        except (AttributeError, OSError):
            return False

    async def close(self) -> None:
        if self.ws and not self.ws.closed:
            try:
                await asyncio.wait_for(self.ws.close(), 3)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                pass
        if self._reader:
            await asyncio.wait({self._reader}, timeout=3)

    def summary(self) -> dict:
        return {"name": self.name, "frames": self.frames, "events": self.events, "kb": round(self.bytes / 1024), "max_seq": self.max_seq,
                "pings": self.pings, "closed_at_s": round(self.closed_at, 1) if self.closed_at is not None else None, "close_code": self.close_code,
                "exc": self.exc, "send_err": self.send_err, "events_by_type": dict(sorted(self.by_event.items(), key=lambda x: -x[1])[:6])}


# ---------------- 场景 ----------------
async def run_once(core: Core, a: argparse.Namespace, scenario: str, rep: int) -> dict:
    log_off = core.log_offset()
    hb = a.heartbeat
    async with aiohttp.ClientSession() as http:
        clients = [Client(http, core, f"stress-{scenario}-{rep}-{i}") for i in range(a.clients)]
        for c in clients:
            await c.connect()
        bad = clients[0] if scenario in ("slow", "halfclose") else None
        good = [c for c in clients if c is not bad]
        notes: list[str] = []

        # 1) 大广播源：一条连接起 chat.stream（假模型按 --tokens 吐 delta，广播给所有连接）
        driver = good[-1]
        r = await driver.req("chat.stream", {"text": f"压测 {scenario} {rep}", "side": True})
        sid = r.get("result", {}).get("session_id")
        notes.append(f"chat.stream ok={r.get('ok')} sid={sid}")
        # 2) 大 payload 事件：直接写 events 表（_pump 1 s 内推给每条连接），模拟点子生成完成后的大广播
        if a.big_n:
            seqs = core.inject_events(a.big_n, a.big_kb)
            notes.append(f"注入 {a.big_n} 条 {a.big_kb} KB 事件 seq {seqs[0]}…{seqs[-1]}")
        # 3) ideas.generate（假模型按 schema 给最小 JSON；成功或失败都会发 ideas.updated）
        if a.ideas:
            r = await driver.req("ideas.generate", {})
            notes.append(f"ideas.generate {r.get('ok')} {r.get('result') or r.get('error')}")
        await asyncio.sleep(0.5)

        if scenario == "slow":
            notes.append(f"{bad.name} pause_reading={bad.pause_reading()}（之后不再读）")
        elif scenario == "halfclose":
            notes.append(f"{bad.name} half_close={bad.half_close()}")
        elif scenario == "stall":
            # 模拟「ping 刚发出去，事件循环就被同步工作卡住、跨过 pong 期限」：一条空闲连接收到服务端 ping 时先 SIGSTOP Core，
            # 再回 pong（pong 进了 Core 的内核缓冲但循环没机会读），冻 stall_s 后 SIGCONT。各连接的 ping 定时器按整秒对齐，
            # 同一秒建立的连接 ping 会同时发出，所以预期：所有「ping 在飞」的连接一起 1006 No PONG，客户端看到无 close 帧的断开。
            probe = good[0]
            probe.pinged.clear()
            probe.on_ping = lambda: os.kill(core.proc.pid, signal.SIGSTOP)
            try:
                await asyncio.wait_for(probe.pinged.wait(), hb + 2)
                t_stop = time.monotonic()
                await asyncio.sleep(a.stall_s)
                os.kill(core.proc.pid, signal.SIGCONT)
                notes.append(f"{probe.name} 收到 ping → SIGSTOP Core {time.monotonic() - t_stop:.1f}s → 回 pong → SIGCONT（heartbeat={hb}s，pong 期限={hb / 2}s）")
            except asyncio.TimeoutError:
                notes.append("没等到服务端 ping（连接都在活跃收发，心跳被 _reset_heartbeat 一直推后）")
            probe.on_ping = None
        elif scenario == "restart":
            # 线上 heyi 的部署 / systemd restart 走的是 SIGTERM：看客户端是收到 close 帧（1001）还是裸 TCP 断开（1006）
            core.proc.send_signal(signal.SIGTERM)
            t_term = time.monotonic()
            while core.proc.poll() is None and time.monotonic() - t_term < 40:
                await asyncio.sleep(0.1)
            notes.append(f"SIGTERM Core，{time.monotonic() - t_term:.1f}s 后退出 rc={core.proc.returncode}")
        # 冻结 / 慢读期间继续有广播：再起一轮 chat.stream + 注入事件
        if scenario == "restart":
            await asyncio.sleep(2)
            for c in clients:
                try:
                    await c.req("core.status", {}, timeout=3)
                except Exception as e:  # noqa: BLE001
                    c.send_err = c.send_err or f"{type(e).__name__}: {e}"
            for c in clients:
                await c.close()
            return {"scenario": scenario, "rep": rep, "heartbeat_s": hb, "notes": notes, "clients": [c.summary() for c in clients],
                    "server_log": core.disconnect_lines(log_off), "good_collateral_1006": [c.name for c in clients if c.close_code == 1006], "bad_closed": None}
        try:
            await asyncio.sleep(0.2)
            r = await driver.req("chat.stream", {"text": f"压测 {scenario} {rep} 第二轮", "side": True}, timeout=30)
            notes.append(f"第二轮 chat.stream ok={r.get('ok')}")
        except Exception as e:  # noqa: BLE001
            notes.append(f"第二轮 chat.stream 失败：{type(e).__name__}: {e}")
        if a.big_n:
            core.inject_events(a.big_n, a.big_kb)
        # 观察窗口：覆盖 heartbeat + pong 期限 再加余量（慢读的那条应在 1.5×hb 内被服务端关掉）
        await asyncio.sleep(hb * 1.5 + 6)
        # 每条健康连接再发一个请求：客户端侧「Cannot write to closing transport」在这里暴露
        for c in good:
            try:
                r = await c.req("core.status", {}, timeout=10)
                if not r.get("ok"):
                    c.send_err = f"core.status error {r.get('error')}"
            except Exception as e:  # noqa: BLE001
                c.send_err = c.send_err or f"{type(e).__name__}: {e}"
        await asyncio.sleep(0.5)
        for c in clients:
            await c.close()
        await asyncio.sleep(0.3)
        out = {"scenario": scenario, "rep": rep, "heartbeat_s": hb, "notes": notes, "clients": [c.summary() for c in clients],
               "server_log": core.disconnect_lines(log_off)}
        collateral = [c.name for c in good if c.close_code not in (None, 1000) or (c.send_err and "closing transport" in c.send_err)]
        out["good_collateral_1006"] = collateral
        out["bad_closed"] = (bad.close_code, bad.exc) if bad else None
        return out


async def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--scenario", default="baseline,slow,halfclose,stall,restart",
                    help="baseline 只广播；slow 一条连接停止读；halfclose 一条连接 shutdown(SHUT_WR)；stall 收到 ping 后 SIGSTOP Core 跨过 pong 期限；restart SIGTERM Core")
    ap.add_argument("--clients", type=int, default=4, help="每轮开几条 WS（2–5）")
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--heartbeat", type=float, default=6, help="[net] ws_heartbeat_s（heyi 是 20；小一点跑得快，机制一样）")
    ap.add_argument("--stall-s", type=float, default=None, help="stall 场景 SIGSTOP 多久；默认 heartbeat/2 + 2（刚好跨过 pong 期限）")
    ap.add_argument("--big-kb", type=int, default=512, help="注入事件的 payload 大小 KB")
    ap.add_argument("--big-n", type=int, default=10, help="每轮注入几条大事件（0 = 不注入）")
    ap.add_argument("--ideas", action="store_true", help="每轮也调 ideas.generate（假模型；慢，默认不开）")
    ap.add_argument("--tokens", type=int, default=400, help="假模型每轮吐多少 token（delta 事件数量级）")
    ap.add_argument("--json", default="", help="结果另存 JSON")
    a = ap.parse_args()
    if a.stall_s is None:
        a.stall_s = a.heartbeat / 2 + 2
    llm = await MockLLM(0, ttft_ms=100, token_ms=5, tokens=a.tokens).start()
    core = await Core(llm.port, a.heartbeat).start()
    print(f"Core {core.url} PAM_HOME={core.dir} heartbeat={a.heartbeat}s mock_llm=127.0.0.1:{llm.port}", flush=True)
    results = []
    rc = 0
    try:
        for scenario in [s.strip() for s in a.scenario.split(",") if s.strip()]:
            for rep in range(1, a.repeat + 1):
                if core.proc.poll() is not None:  # 上一轮 restart 场景把 Core 停了：起一个新的（同一 PAM_HOME）
                    core = await Core(llm.port, a.heartbeat, reuse_dir=core.dir, port=core.port).start()
                r = await run_once(core, a, scenario, rep)
                results.append(r)
                print(f"\n=== {scenario} #{rep} ===")
                for n in r["notes"]:
                    print("  -", n)
                for c in r["clients"]:
                    print(f"  {c['name']:<28} frames={c['frames']:<5} events={c['events']:<5} {c['kb']:>6}KB pings={c['pings']} closed_at={c['closed_at_s']} "
                          f"code={c['close_code']} exc={c['exc']} send_err={c['send_err']}")
                print(f"  服务端：{r['server_log'] or '（没有断开记录）'}")
                verdict = "健康连接被连带断开：" + ",".join(r["good_collateral_1006"]) if r["good_collateral_1006"] else "健康连接未受影响"
                if scenario == "stall":
                    verdict += "（stall 场景预期：全部 1006 + No PONG）"
                print("  结论：", verdict, flush=True)
                if scenario == "restart":
                    verdict += "（restart 场景：看客户端拿到的是 1001 close 帧还是 1006 裸断开）"
                if scenario not in ("stall", "restart") and r["good_collateral_1006"]:
                    rc = 1
    finally:
        await core.stop()
        await llm.stop()
    if a.json:
        Path(a.json).write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"\n结果写入 {a.json}")
    temp_core.cleanup(core.home, keep=True)  # 保留给人看 logs/core.log；想删：python3 tests/support/temp_core.py down <目录>
    print(f"\nPAM_HOME 保留在 {core.dir}（看 logs/core.log）")
    return rc


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
