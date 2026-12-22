# R21 验收的 WS 客户端与 fixture：两个端（macos / android）各自登录、hello、收帧；req/res、等事件、回 invoke。
# 用法：由 e2e/run.sh 设置 E2E_URL / E2E_PASS_FILE / E2E_DATA_DIR / E2E_CORE / E2E_RESULTS 后跑 pytest；令牌和口令不打印。
# 设备表：Client 默认以 internal 身份登录（照常签发令牌、不进 devices.list，CONTRACT「登录」）；要验设备页行为的才 internal=False，
#   这些 node_id 在全部测试跑完、连接关闭后由 pytest_sessionfinish 逐个 devices.remove，不在被测实例里留测试设备行；PAM_E2E_KEEP_DEVICES=1 跳过清理。
# 依赖：aiohttp、pytest（e2e/pyproject.toml 锁版本）
from __future__ import annotations

import asyncio
import atexit
import contextlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

import aiohttp
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ops"))
from core_tunnel import core_url, local_login_headers  # noqa: E402

URL = os.environ.get("E2E_URL", "http://127.0.0.1:18840")
# 外部 Core 不在本机又没口令：E2E_SSH=<Core 机器> 经 ssh 隧道走它的回环登录（局域网来的 internal 免口令会 401，见 ops/core_tunnel.py）
if SSH := os.environ.get("E2E_SSH", ""):
    _TUNNEL = contextlib.ExitStack()
    URL = _TUNNEL.enter_context(core_url(ssh=SSH, port=urlsplit(URL).port or 18810))
    atexit.register(_TUNNEL.close)
PASS_FILE = os.environ.get("E2E_PASS_FILE", "")
DATA_DIR = os.environ.get("E2E_DATA_DIR", "")
CORE = os.environ.get("E2E_CORE", "")
RESULTS = os.environ.get("E2E_RESULTS", "")
PROVENANCE = os.environ.get("E2E_PROVENANCE", "")   # run.sh 起跑闸（provider 探活）的结论文件，合并进结果 json
MARKS = ("browser", "approval", "device", "model")   # 环境类用例的 marker（E-08）：skip 时按 env 单列，不记产品缺陷
EXTERNAL = os.environ.get("E2E_EXTERNAL") == "1"  # 连外部（在用的）Core：不读本地库、不跑 CLI、测完清理本次建的东西
SESSIONS: set[str] = set()  # 本次测试开过的会话（外部模式收尾时拒掉这些会话留下的待审批）
CREATED_JOBS: set[str] = set()  # 本次测试建的定时任务（外部模式收尾时删掉还在的）
DEVICE_NODES: set[str] = set()  # 本次以真设备身份（internal=False）登录过的 node_id，收尾时逐个 devices.remove
LOGGED_NODES: set[str] = set()  # 本次登录过的全部 node_id（含 internal）：新库第一次 devices.list 会从 auth_tokens 回填，internal 登录也会被带进设备表，收尾时一并清
KEEP_DEVICES = os.environ.get("PAM_E2E_KEEP_DEVICES") == "1"  # 保留测试设备行（排查设备页时用）
TRANSIENT = re.compile(r"429|502|503|rate.?limit|overloaded|Connection refused|ReadTimeout|RemoteProtocolError", re.I)

LOOP = asyncio.new_event_loop()


def run(coro, timeout: float = 600) -> Any:
    return LOOP.run_until_complete(asyncio.wait_for(coro, timeout))


class Client:
    """一个端：一条 WS 连接，后台读帧进 frames；invoke 帧交给 handlers[command]。"""

    def __init__(self, http: aiohttp.ClientSession, node_id: str, platform: str, url: str = "", internal: bool = True):
        self.http, self.node_id, self.platform = http, node_id, platform
        self.url = url or URL  # 冒烟按入口逐条连：每个 Client 可以指向不同入口
        self.internal = internal  # True：登录不进 devices.list；False：按真设备登录（验设备页行为），收尾时自动 devices.remove
        self.token = ""
        self.ws: aiohttp.ClientWebSocketResponse | None = None
        self.frames: list[dict] = []
        self.hello: dict = {}
        self.handlers: dict[str, Callable[[dict], Any]] = {}
        self.invokes: list[dict] = []
        self._cond = asyncio.Condition()
        self._reader: asyncio.Task | None = None
        self._n = 0

    async def login(self) -> None:
        # 只有明确指定的本机数据目录可提供登录头，凭据绝不发往隧道或其它入口。
        headers = local_login_headers(self.url, DATA_DIR) if DATA_DIR and not SSH else {}
        body = {"node_id": self.node_id, "platform": self.platform, "display_name": f"e2e-{self.platform}"}
        if self.internal:
            body["internal"] = True
        r = await self.http.post(self.url + "/v1/auth/login", json=body, headers=headers, allow_redirects=False)
        body = await r.json()
        assert r.status == 200, f"登录失败 HTTP {r.status} {body.get('error')}"
        self.token = body["access_token"]
        LOGGED_NODES.add(self.node_id)
        if not self.internal:
            DEVICE_NODES.add(self.node_id)

    async def connect(self, last_seq: int = 0, epoch: str | None = None) -> dict:
        self.ws = await self.http.ws_connect(self.url.replace("http", "ws", 1) + "/v1/ws", heartbeat=None)
        hello = {"type": "hello", "stream_modes": ["v2"], "access_token": self.token, "node_id": self.node_id, "platform": self.platform, "last_seq": last_seq}
        if epoch:
            hello["epoch"] = epoch
        await self.ws.send_json(hello)
        self.frames = []
        self._reader = asyncio.ensure_future(self._read())
        self.hello = await self.wait(lambda f: f.get("type") in ("hello_ok", "error"), 10, start=0)
        assert self.hello["type"] == "hello_ok", self.hello
        return self.hello

    async def close(self) -> None:
        if self.ws:
            await self.ws.close()
        if self._reader:
            await asyncio.wait({self._reader}, timeout=5)

    async def _read(self) -> None:
        async for m in self.ws:
            if m.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING):
                print(f"    [{self.platform}] WS {m.type.name} data={str(m.data)[:200]} extra={m.extra}")
            if m.type != aiohttp.WSMsgType.TEXT:
                continue
            f = json.loads(m.data)
            if f.get("type") == "invoke":
                self.invokes.append(f)
                asyncio.ensure_future(self._answer(f))
            async with self._cond:
                self.frames.append(f)
                self._cond.notify_all()
        async with self._cond:
            self._cond.notify_all()

    async def _answer(self, f: dict) -> None:
        h = self.handlers.get(f.get("command"))
        try:
            ok, res, err = (True, h(f.get("params") or {}), None) if h else (False, None, {"code": "unknown_command", "message": f["command"]})
        except Exception as e:  # noqa: BLE001
            ok, res, err = False, None, {"code": "internal", "message": str(e)}
        await self.req("client.invoke.result", {"invoke_id": f["id"], "ok": ok, "result": res, **({"error": err} if err else {})})

    def mark(self) -> int:
        return len(self.frames)

    async def wait(self, pred: Callable[[dict], bool], timeout: float, start: int = 0) -> dict:
        end = time.monotonic() + timeout
        i = start
        async with self._cond:
            while True:
                while i < len(self.frames):
                    f = self.frames[i]
                    i += 1
                    if pred(f):
                        return f
                left = end - time.monotonic()
                if left <= 0:
                    tail = [f.get("event") or f.get("type") for f in self.frames[-12:]]
                    raise TimeoutError(f"[{self.platform}] {timeout:.0f}s 内没等到期望的帧；最近：{tail}")
                if self.ws.closed and i >= len(self.frames):
                    raise ConnectionError(f"[{self.platform}] 连接已关闭 code={self.ws.close_code} exc={self.ws.exception()!r}")
                try:
                    await asyncio.wait_for(self._cond.wait(), left)
                except asyncio.TimeoutError:
                    pass

    async def event(self, name: str, timeout: float, start: int = 0, **match) -> dict:
        def pred(f: dict) -> bool:
            return f.get("event") == name and all(f["payload"].get(k) == v for k, v in match.items())
        return await self.wait(pred, timeout, start)

    async def req(self, method: str, params: dict | None = None, timeout: float = 60) -> dict:
        self._n += 1
        rid = f"{self.platform}-{self._n}"
        start = self.mark()
        await self.ws.send_json({"type": "req", "id": rid, "method": method, "params": params or {}})
        res = await self.wait(lambda f: f.get("type") == "res" and f.get("id") == rid, timeout, start)
        if not res["ok"]:
            raise RpcFail(method, res["error"])
        return res["result"]

    def text_of(self, sid: str, start: int = 0, message_id: str | None = None) -> str:
        return "".join(f["payload"]["text"] for f in self.frames[start:] if f.get("event") == "delta.text_append"
                       and f["payload"].get("session_id") == sid and (message_id is None or f["payload"].get("message_id") == message_id))

    def events(self, name: str, start: int = 0, **match) -> list[dict]:
        return [f for f in self.frames[start:] if f.get("event") == name and all(f["payload"].get(k) == v for k, v in match.items())]


class RpcFail(AssertionError):
    def __init__(self, method: str, error: dict):
        super().__init__(f"{method} 失败：{error.get('code')} {error.get('message')}")
        self.error = error


async def turn(c: Client, text: str, timeout: float, session_id: str | None = None, side: bool = False, retries: int = 2) -> dict:
    """发一条消息并等本会话 turn_done；遇到 429/502 这类临时错误重试。返回 {sid, mid, done, text, start}。"""
    for attempt in range(retries + 1):
        start = c.mark()
        params: dict = {"text": text}
        if session_id:
            params["session_id"] = session_id
        if side:
            params["side"] = True
            params["origin_kind"] = "test"  # 测试开的旁聊带标记：不进用户的旁聊列表（D-TST-02/04），清理失败也不污染
        r = await c.req("chat.stream", params)
        sid = r["session_id"]
        SESSIONS.add(sid)
        done = await c.event("delta.turn_done", timeout, start, session_id=sid)
        err = str(done["payload"].get("error") or "")
        if done["payload"]["status"] == "error" and TRANSIENT.search(err) and attempt < retries:
            print(f"    [retry] {err[:120]}")
            await asyncio.sleep(10 * (attempt + 1))
            session_id, side = sid, False
            continue
        return {"sid": sid, "mid": r["message_id"], "done": done, "text": c.text_of(sid, start), "start": start}
    raise AssertionError("unreachable")


class Step:
    """记录每步耗时（打印到 pytest 输出，供 REPORT.md）。"""

    def __init__(self, name: str):
        self.name, self.t0 = name, time.monotonic()

    def __call__(self, label: str) -> None:
        print(f"    [{self.name}] {label}  +{time.monotonic() - self.t0:.1f}s")


@pytest.fixture(scope="session")
def clients():
    async def setup():
        http = aiohttp.ClientSession(trust_env=False)
        a = Client(http, "e2e-mac-" + os.urandom(3).hex(), "macos")  # 只拿令牌调 RPC：internal 登录，不进设备表
        # B 按真设备登录：test_6 要在 devices.list 里看到它在线（devices.list 只读 devices 表，node.register 不写入），收尾时自动移除
        b = Client(http, "e2e-android-" + os.urandom(3).hex(), "android", internal=False)
        for c in (a, b):
            await c.login()
            await c.connect()
        return http, a, b

    http, a, b = run(setup(), 30)
    tasks0 = {t["job_id"] for t in run(a.req("tasks.list"))["tasks"]} if EXTERNAL else set()
    yield a, b

    async def cleanup():
        """外部模式：删本次建的、还在的定时任务，拒掉本次会话留下的待审批；其余新增任务只报告不删。"""
        for t in (await a.req("tasks.list"))["tasks"]:
            if t["job_id"] not in tasks0 and t["job_id"] in CREATED_JOBS:
                await a.req("tasks.delete", {"job_id": t["job_id"]})
                print(f"    [cleanup] 删除定时任务 {t['job_id']} {t['name']}")
        left = [t for t in (await a.req("tasks.list"))["tasks"] if t["job_id"] not in tasks0]
        if left:
            print(f"    [cleanup] 测试期间新增但未确认归属、未删除的任务：{[(t['job_id'], t['name']) for t in left]}")
        for ap in (await a.req("approvals.list"))["approvals"]:
            if ap["session_id"] in SESSIONS:
                await a.req("approval.decide", {"approval_id": ap["approval_id"], "decision": "deny"})
                print(f"    [cleanup] 拒绝待审批 {ap['approval_id']} {ap['tool']}")
        # 删掉本次开的旁聊 / 点子 / 讨论会话，不在用户的旁聊列表里留测试会话（F39，sidechat S-20）；session.delete 由 sessions-rpc 提供
        for sid in sorted(SESSIONS - {"main"}):
            try:
                await a.req("session.delete", {"session_id": sid})
                print(f"    [cleanup] 删除会话 {sid}")
            except RpcFail as e:
                print(f"    [cleanup] 删除会话 {sid} 失败：{e}")

    if EXTERNAL:
        run(cleanup(), 120)

    async def teardown():
        for c in (a, b):
            await c.close()
        await http.close()

    run(teardown(), 30)


@pytest.fixture
def step(request):
    return Step(request.node.name)


_results: dict[str, dict] = {}


def pytest_runtest_logreport(report):
    # call 阶段 / setup 非通过的都要记；skip 在 call 里发生（pytest.skip 写在测试体内）也算
    if report.when == "call" or (report.when == "setup" and report.outcome != "passed"):
        marks = sorted(k for k in (report.keywords or {}) if k in MARKS)
        _results[report.nodeid] = {"outcome": report.outcome, "duration_s": round(report.duration, 1),
                                   "marks": marks,
                                   "error": str(report.longrepr.reprcrash.message)[:600] if report.failed and hasattr(report.longrepr, "reprcrash") else
                                   (str(report.longrepr)[-300:] if report.skipped else None)}


def _provenance() -> dict:
    """起跑闸结论（provider 可用性）。没有就明确写 null，不留「看起来验过了」的假象。"""
    if PROVENANCE and Path(PROVENANCE).is_file():
        try:
            got = json.loads(Path(PROVENANCE).read_text(encoding="utf-8"))
            return {**got, "file": PROVENANCE}
        except (OSError, json.JSONDecodeError) as e:
            return {"ok": None, "error": f"{type(e).__name__}: {e}", "file": PROVENANCE}
    return {"ok": None, "note": "没有起跑闸结论（直接跑 pytest / 旧 run.sh）：本批 provider 可用性未验证", "file": ""}


def _summary(results: dict[str, dict]) -> dict:
    """excluded（skip / 环境不可用）与 fail 分列（E-08）：环境类失败不进 fail 分子。"""
    passed = [k for k, r in results.items() if r["outcome"] == "passed"]
    failed = [k for k, r in results.items() if r["outcome"] == "failed"]
    skipped = [k for k, r in results.items() if r["outcome"] == "skipped"]
    return {
        "total": len(results), "passed": len(passed), "failed": len(failed),
        "excluded": {"n": len(skipped),
                     "items": [{"test": k, "marks": results[k].get("marks") or [],
                                "why": (results[k].get("error") or "")[:200]} for k in skipped]},
        "fail": {"n": len(failed),
                 "items": [{"test": k, "marks": results[k].get("marks") or [],
                            "error": (results[k].get("error") or "")[:300]} for k in failed]},
        "scored": len(passed) + len(failed),
        "pass_rate": (len(passed) / (len(passed) + len(failed))) if (passed or failed) else None,
    }


async def _remove_test_devices() -> None:
    """以真设备身份登录（internal 令牌不能移除设备，T-364），逐个 devices.remove 本次真设备登录过的节点；再看一眼 devices.list，本次登录过的
    其他 node_id 若也在表里（新库回填把 internal 登录带进来了）一并移除；最后移除自己。只动本次登录过的 node_id，单条失败只告警。"""
    async with aiohttp.ClientSession(trust_env=False) as http:
        me = Client(http, "e2e-cleanup-" + os.urandom(3).hex(), "web", internal=False)
        await me.login()
        await me.connect()
        try:
            async def remove(nid: str, why: str) -> None:
                try:
                    await me.req("devices.remove", {"node_id": nid}, timeout=20)
                    print(f"    [cleanup] 移除测试设备 {nid}{why}")
                except Exception as e:  # noqa: BLE001  清不掉不算测试失败，留给 ops/cleanup_test_devices.py
                    print(f"    [cleanup] warning: 移除测试设备 {nid} 失败：{type(e).__name__} {e}")

            for nid in sorted(DEVICE_NODES - {me.node_id}):  # 自己留到最后：先删自己会断掉这条连接
                await remove(nid, "")
            try:
                left = {d["node_id"] for d in (await me.req("devices.list", timeout=20))["devices"]} & (LOGGED_NODES - DEVICE_NODES)
            except Exception as e:  # noqa: BLE001
                left = set()
                print(f"    [cleanup] warning: 复查 devices.list 失败：{type(e).__name__} {e}")
            for nid in sorted(left):
                await remove(nid, "（internal 登录被设备表回填带入）")
            try:
                await me.req("devices.remove", {"node_id": me.node_id}, timeout=20)  # 移除自己（吊销令牌、删设备行）；Core 随即以 4401 关本连接，响应可能收不到
            except Exception:  # noqa: BLE001
                pass
        finally:
            await me.close()


@pytest.hookimpl(trylast=True)  # 排在 runner 的 session fixture 收尾之后：此时测试客户端都已关闭，devices.remove 的 4401 不会打断测试
def pytest_sessionfinish(session, exitstatus):
    if RESULTS:
        # 结果 json v2：provenance（起跑闸）+ summary（excluded 与 fail 分列）+ tests（逐条）
        payload = {"version": 2, "provenance": _provenance(), "summary": _summary(_results), "tests": _results}
        with open(RESULTS, "w") as f:
            json.dump(payload, f, ensure_ascii=False, indent=1)
        print(f"\n结果 json：{RESULTS}")
        print(f"  批次：{payload['summary']['total']} 条，pass {payload['summary']['passed']} / fail {payload['summary']['failed']}"
              f" / excluded {payload['summary']['excluded']['n']}（环境不可用或跳过，不进 fail 分子）")
        for it in payload["summary"]["excluded"]["items"]:
            print(f"  excluded {it['test']} {it['marks'] or ''}：{it['why'][:120]}")
        pv = payload["provenance"]
        print(f"  provenance：{pv.get('source') or pv.get('note') or '（空）'}")
    if LOGGED_NODES and not KEEP_DEVICES:
        try:
            run(_remove_test_devices(), 60)
        except Exception as e:  # noqa: BLE001
            print(f"    [cleanup] warning: 清理测试设备未完成（{sorted(DEVICE_NODES)}）：{type(e).__name__} {e}")
    elif DEVICE_NODES:
        print(f"    [cleanup] PAM_E2E_KEEP_DEVICES=1，保留测试设备 {sorted(DEVICE_NODES)}")
