# 零选择首启的 5 条端到端黄金路径（plan「Worker 7 第 4 条」）：每一条都断言「直达真实流式首个内容 token，无需预热探针」。
#   ① 桌面有本机引擎      → 免登录（本机核 auto_login 恒真）→ 首屏 3 条一键首问 → chat.stream 首帧就是正文 token
#   ② 桌面无引擎、可装    → models.engine_plan 说可装 → 1 个按钮（models.autosetup）接上 → 首 token
#   ③ 低配带不动          → engine_plan 判不可装 + models.list 不可用（闸门：不进空聊）→ 一次性算力链接（30 天 / 人数 1）
#                           → 兑换成功 → 真流式首 token；同一链接第 2 台设备严格 429（退出 / 被踢后复兑也 429）
#   ④ 1 天一次性通用二维码 → devices.pairing.create（TTL 86400 + web_link=<https>#join=<b64u>）→ redeem_pairing 拿
#                           access/refresh/device_secret → POST /v1/auth/device（凭据 / cookie）换令牌 → 首 token
#   ⑤ migration.resolve    → keep_current（两份库都不动、标记落地）与 takeover_old（旧库上位、当前目录整份快照到
#                           .replaced-*、restart 标记）两条都走通
#
# 替身边界（哪里是真代码、哪里是假的）：
#   * 模型引擎：本文件里一个 aiohttp 假引擎（127.0.0.1 随机端口 + SSE 分块）。它是唯一的替身，替代 "本机装了 Strata/Ollama" 这件事。
#     真代码路径一行没替：engines.probe → engines.autosetup → model_sources.set（四项真请求）→ LLMClient（真 httpx 流）
#     → StreamAccumulator → on_text → stream v2 帧（MessageStream.append）→ 首帧正文。
#   * 安装脚本：②③ 把 engines.INSTALL_SCRIPT 指到临时目录里的一句 bash（只 echo 一份 plan JSON）。engine_plan / install_plan
#     的其余部分（起子进程、读最后一行 JSON、fail_code 归类、progress 合并）都是真代码。
#   * 算力分享：③ 用 tests/share_fake_relay.py 的本机假 relay（照 proto「共享算力 v1」实现）+ 假上游；分享方 Core、
#     compute_share.link、forward、store.join 的一次性判定全是真代码。
#   * 网络：Core 与引擎 / relay 之间是真的 loopback HTTP；不连公网（conftest 把代理指到 127.0.0.1:9）。
#
# 跑：cd core && .venv/bin/python -m pytest tests/test_e2e_onboarding_first_token.py -q -p no:cacheprovider
from __future__ import annotations

import asyncio
import base64
import json
import sqlite3
import time
import tomllib
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from conftest import TEST_LOCAL_TOKEN, bg_tasks, gw_tasks
from pam.app import App
from pam.base.rpc_base import RpcError
from pam.chat.first_screen import FIRST_ASK_MAX
from pam.compute_share import codes as share_codes
from pam.conf import deploy_config, pre_rename_migration, profile_seed
from pam.conf.config import Provider, load_config
from pam.entry.gateway import Gateway
from pam.entry.rpc import Rpc
from pam.model import engines
from pam.model.llm import LLMClient
from share_fake_relay import FakeRelay

CHUNKS = ("你", "好", "，我是这台机器上的模型。")
REPLY = "".join(CHUNKS)
WEATHER_Q = "上海今天天气怎么样？"  # adopt 的工具项检查用这句问（四端同一句）；真聊天不会问它


# ---------- 真流式假引擎（唯一的模型替身）----------
class FakeEngine:
    """OpenAI 兼容的假引擎：/v1/models 报一个聊天模型，/v1/chat/completions 按 SSE 分块流式吐 CHUNKS。

    行为按上游请求的形状分派，全部照 model_sources 的四项检查与 llm.chat 的真实请求来：
      response_format   → 回合法 JSON（json_schema 项）
      带 tools 且问天气 → 走 tool_calls（工具项）
      带 image_url       → 回颜色（看图项）
      其余（真聊天）     → SSE 逐块流式，首块就是第一个正文 token
    """

    def __init__(self, kind: str = "vllm", model: str = "qwen3-8b"):
        self.kind, self.model = kind, model
        self.calls: list[dict] = []
        self.url = ""
        self.runner: web.AppRunner | None = None

    async def h_models(self, _req):
        owner = {"ollama": "library", "vllm": "vllm", "llamacpp": "llamacpp"}.get(self.kind, "someone")
        return web.json_response({"object": "list", "data": [
            {"id": self.model, "object": "model", "owned_by": owner, "max_model_len": 32768}]})

    async def h_ps(self, _req):
        return web.Response(status=404)  # 只有 ollama 有 /api/ps

    async def h_chat(self, req):
        body = await req.json()
        self.calls.append(body)
        model = body.get("model") or self.model
        msgs = body.get("messages") or []
        if body.get("response_format"):
            return web.json_response({"model": model, "choices": [{"index": 0, "finish_reason": "stop",
                                    "message": {"role": "assistant", "content": '{"answer": 42, "unit": "个"}'}}],
                                      "usage": {"prompt_tokens": 30, "completion_tokens": 10}})
        if body.get("tools") and any(WEATHER_Q in _flat(m.get("content")) for m in msgs):
            return web.json_response({"model": model, "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
                "role": "assistant", "content": None, "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "get_weather", "arguments": '{"city": "上海"}'}}]}}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 10}})
        if any(isinstance(m.get("content"), list) and any(p.get("type") == "image_url" for p in m["content"]) for m in msgs):
            return web.json_response({"model": model, "choices": [{"index": 0, "finish_reason": "stop",
                                    "message": {"role": "assistant", "content": "红色"}}],
                                      "usage": {"prompt_tokens": 30, "completion_tokens": 2}})
        return await self._stream(req, model)

    async def _stream(self, req, model: str):
        """真 SSE：一块一块写出去（首块不等），末尾 usage 尾帧 + [DONE]。"""
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(req)
        for piece in CHUNKS:
            frame = {"model": model, "choices": [{"index": 0, "delta": {"content": piece}}]}
            await resp.write(f"data: {json.dumps(frame, ensure_ascii=False)}\n\n".encode())
            await asyncio.sleep(0.01)  # 让首块真的先到：这正是「第一个 chunk 就是内容 token」要测的东西
        await resp.write(b'data: {"choices":[],"usage":{"prompt_tokens":12,"completion_tokens":6}}\n\ndata: [DONE]\n\n')
        await resp.write_eof()
        return resp

    async def start(self) -> "FakeEngine":
        wa = web.Application()
        wa.router.add_get("/v1/models", self.h_models)
        wa.router.add_get("/api/ps", self.h_ps)
        wa.router.add_post("/v1/chat/completions", self.h_chat)
        self.runner = web.AppRunner(wa)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        return self

    async def stop(self) -> None:
        if self.runner is not None:
            await self.runner.cleanup()


def _flat(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    return ""


@pytest.fixture
async def engine(monkeypatch):
    """本机假引擎：把这台机器上「已经在跑的引擎」摆好（PORTS 指到它），不扫真局域网、不跑 detect 脚本。"""
    e = FakeEngine()
    await e.start()
    monkeypatch.setattr(engines, "PORTS", ((e.kind, e.port),))
    monkeypatch.setattr(engines, "SCRIPT", None)
    monkeypatch.setattr(engines, "lan_hosts", lambda: [])

    async def _no_selfcheck(app, sid):  # 登记后的后台 quick 自检不在这几条路径上（只替这一个函数，不动 jobs/bg 的公共入口）
        return None

    monkeypatch.setattr(engines, "_selfcheck", _no_selfcheck)
    yield e
    await e.stop()


@pytest.fixture
def plan_script(tmp_path, monkeypatch):
    """把 engines.INSTALL_SCRIPT 换成一句只 echo plan JSON 的 bash：engine_plan 的其余部分（子进程、解析、fail_code）全真跑。"""
    def write(plan: dict) -> Path:
        p = tmp_path / "install_engine_plan.sh"
        p.write_text("#!/bin/bash\necho " + json.dumps(json.dumps(plan, ensure_ascii=False)) + "\n", encoding="utf-8")
        monkeypatch.setattr(engines, "INSTALL_SCRIPT", p)
        return p

    return write


@pytest.fixture
async def engine_app(tmp_path, monkeypatch):
    """新装的用户机器：没有 provider、没有模型来源；Core 用真 LLMClient（出口是上面的假引擎）。"""
    monkeypatch.delenv("PAM_DEV_PROVIDERS", raising=False)
    cfg = load_config(tmp_path / "pam")
    cfg.probe_ttl_s, cfg.max_retries = 0, 0
    cfg.engine_autosetup = True  # 新装默认开：serve 启动就去找本机引擎
    cfg.auto_login = True  # 桌面「在这台电脑上安装并开始」= 独立本机核（deploy_config.SOLO_NODES）：只听回环，免登录恒开
    a = App(cfg, llm_factory=LLMClient)
    # 真实独立本机核由 cli.cmd_serve 在端口开好后把本机口令写进 core.json（core_lock.serve_ready），
    # 本机壳 / 命令行带 X-Pam-Local 才免登录；这里直接构造 App，就按同一条信任边界补上这枚口令。
    a.local_token = TEST_LOCAL_TOKEN
    a.init()  # 真首启：主会话、心跳任务、工作区、core.epoch（流式消息的 epoch 从这里来）
    yield a
    await settle_bg("engines.", "gateway.", "rpc.")
    await a.llm.aclose()
    await a.close()


async def settle_bg(*prefixes: str, timeout: float = 5.0) -> None:
    """收尾：先让后台任务自己跑完（回合收口、安装监视器），等不到的取消。不等直接取消会撞上「库已关」的噪声。"""
    tasks = [t for t in bg_tasks(*prefixes) if not t.done()]
    if not tasks:
        return
    done, pending = await asyncio.wait(tasks, timeout=timeout)
    for t in pending:
        t.cancel()
    await asyncio.gather(*pending, return_exceptions=True)


@pytest.fixture
async def client(engine_app, tmp_path):
    """真的 aiohttp 服务端（同一进程里跑 Gateway）：登录 / health / 配对 / 设备凭据走真 HTTP 路由。"""
    webdir = tmp_path / "webdist"
    webdir.mkdir()
    (webdir / "index.html").write_text("<html>familiar web</html>", encoding="utf-8")
    gw = Gateway(engine_app, webdir)
    # 这个客户端扮演“这台机器上的本机客户端”：回环直连 + core.json 里的本机口令才算免登录。
    c = TestClient(TestServer(gw.make_app()), headers={"X-Pam-Local": engine_app.local_token})
    await c.start_server()
    c.gw = gw
    yield c
    for t in list(gw_tasks()):
        t.cancel()
    await c.close()


# ---------- 共用小工具 ----------
class RpcHarness:
    """进程内 RPC（真 RouteTable / 真权限 / 真覆盖层链）。后台任务照网关的做法真起任务：chat.stream 的回合是后台跑的，
    丢弃协程就等于这一轮从没开始过（用 lambda c: None 时会看到用户消息进库、助手那边一片空白）。"""

    def __init__(self, app: App):
        self.app = app
        self.tasks: set[asyncio.Task] = set()

        def bg(coro):
            t = asyncio.ensure_future(coro)
            self.tasks.add(t)
            t.add_done_callback(self.tasks.discard)
            return t

        self.rpc = Rpc(app, background=bg)

    async def call(self, method: str, params: dict | None = None, conn=None):
        return await self.rpc.call(method, params or {}, conn)


def rpc(app: App) -> RpcHarness:
    return RpcHarness(app)


class WS:
    """网关客户端：缓存收到的帧，按条件等（同 tests/test_gateway.py 的写法，只留这里用得到的）。"""

    def __init__(self, ws):
        self.ws, self.frames, self.n = ws, [], 0

    async def send(self, frame):
        await self.ws.send_str(json.dumps(frame))

    async def until(self, pred, timeout=10.0):
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while True:
            for f in self.frames:
                if pred(f):
                    return f
            left = end - loop.time()
            if left <= 0:
                raise AssertionError(f"等不到帧；已收到 {[f.get('event') or f.get('type') for f in self.frames][-20:]}")
            msg = await asyncio.wait_for(self.ws.receive(), left)
            if msg.data is None or not isinstance(msg.data, str):
                raise AssertionError(f"连接关闭：{msg.type} {msg.extra}")
            self.frames.append(json.loads(msg.data))

    async def req(self, method, params=None, timeout=10.0):
        self.n += 1
        rid = f"r{self.n}"
        await self.send({"type": "req", "id": rid, "method": method, "params": params or {}})
        return await self.until(lambda f: f.get("type") == "res" and f.get("id") == rid, timeout)


async def connect(client, token, node_id="mac1", platform="macos"):
    w = WS(await client.ws_connect("/v1/ws"))
    await w.send({"type": "hello", "stream_modes": ["v2"], "access_token": token,
                  "node_id": node_id, "platform": platform, "last_seq": 0})
    ok = await w.until(lambda f: f.get("type") in ("hello_ok", "error"))
    assert ok["type"] == "hello_ok", ok
    return w


async def first_text_frame(frames: list[dict], timeout: float = 10.0) -> dict:
    """等流式正文的第一个增量帧（= 真实的首个内容 token）。"""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        got = next((f for f in frames if f.get("channel") == "text" and str(f.get("text") or "")), None)
        if got:
            return got
        await asyncio.sleep(0.01)
    raise AssertionError(f"没有等到正文增量帧（首 token）：{frames[-8:]}")


async def text_until(frames: list[dict], want: str, timeout: float = 10.0) -> str:
    """等到正文拼起来包含 want，返回拼起来的全文。"""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    got = ""
    while loop.time() < end:
        got = "".join(str(f.get("text") or "") for f in frames if f.get("channel") == "text")
        if want in got:
            return got
        await asyncio.sleep(0.01)
    raise AssertionError(f"等不到 {want!r}；收到 {got!r}")


async def turn_done(w: WS, session_id: str = "main", timeout: float = 10.0) -> dict:
    return await w.until(lambda f: f.get("event") == "delta.turn_done" and f["payload"]["session_id"] == session_id,
                         timeout=timeout)


def last_seq(app: App) -> int:
    """库里现在最大的事件编号（用来只看「接下来」发生的事）。"""
    return app.db.one("SELECT COALESCE(MAX(seq), 0) AS s FROM events")["s"]


async def wait_event(app: App, event: str, session_id: str = "main", *, after: int = 0, timeout: float = 10.0) -> dict:
    """等库里这条会话的某个事件（delta.message_done / delta.turn_done）的 payload。
    after：只看这个编号之后的事件（主键区间，不扫全表；多个事件要一起等时先记 last_seq）。"""
    base = after
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        # 事件表的 session_id 列不一定填（turn_done 只放在 payload 里）：按 payload 里的会话认，不靠列
        for row in app.db.all("SELECT payload FROM events WHERE seq>? AND type=? ORDER BY seq DESC LIMIT 20", (base, event)):
            payload = json.loads(row["payload"])
            if payload.get("session_id") == session_id:
                return payload
        await asyncio.sleep(0.05)
    raise AssertionError(f"等不到 {session_id} 的 {event}")


# =====================================================================================
# ① 桌面有本机引擎：0 问卷直进聊天，第一帧就是内容 token
# =====================================================================================
async def test_1_desktop_with_local_engine_reaches_first_token_without_questionnaire(engine_app, engine, client, stream_frames):
    app = engine_app

    # 0 问卷 / 0 口令：桌面「安装并开始」装出来的是独立本机核，deploy_config 给它写死 auto_login = true（只听回环）
    cfg_text, _ = deploy_config.render_config(deploy_config.SOLO_NODE)
    assert tomllib.loads(cfg_text)["auth"]["auto_login"] is True
    h = await (await client.get("/v1/health")).json()
    assert h["auto_login"] is True  # 带本机口令的回环客户端：/v1/health 直接说免登录可用
    assert "owner_configured" not in h  # 口令那套（含「配没配口令」）已随口令一起物理删除

    # 有本机引擎：serve 启动时 engines.attach 就会自动接入；这里走同一个真入口
    got = await rpc(app).call("models.autosetup", {})
    assert got["status"] == "ok" and got["adopted"]["model"] == engine.model, got
    lst = await rpc(app).call("models.list", {})
    assert lst["usable"] is True and lst["in_use"] == got["adopted"]["id"]

    # 免登录直接拿到令牌（没有口令、没有问卷、没有 6 位确认）
    r = await client.post("/v1/auth/login", json={"node_id": "mac1", "platform": "macos", "display_name": "我的 Mac"})
    assert r.status == 200, await r.text()
    tok = await r.json()
    assert tok["access_token"] and tok["device_secret"].startswith("pds_")

    # 端上收尾首启引导（点「开始使用 / 跳过」）时写 onboarding.complete；新用户的首屏三条随之挂出来
    done = await rpc(app).call("onboarding.complete", {"version": 2})
    assert done["completed"] is True
    # 首屏一键首问固定 3 条（FIRST_ASK_MAX）：首条年报专用 trigger、后两条普通 pick，每条都点一下就能直接发进主聊天
    ideas = app.first_screen.ideas()
    assert FIRST_ASK_MAX == 3 and len(ideas) == FIRST_ASK_MAX
    assert [i["kind"] for i in ideas] == ["annual_report", "pick", "pick"]
    assert [i["by"] for i in ideas] == ["trigger", "pick", "pick"]
    assert all(i["prompt"] == i["text"] for i in ideas)

    # 点第一条：直达流式首 token
    started = time.monotonic()
    res = await rpc(app).call("chat.stream", {"text": ideas[0]["prompt"]})
    assert res["session_id"] == "main" and str(res["message_id"]).startswith("msg_")
    first = await first_text_frame(stream_frames)
    assert first["text"] and REPLY.startswith(first["text"]), first  # 第一帧就是正文 token，不是空帧 / 预热探针
    assert first["session_id"] == "main" and first["message_id"] != res["message_id"]  # 帧属于助手那条回复
    assert await text_until(stream_frames, REPLY) == REPLY
    assert time.monotonic() - started < 5.0  # 全程没有预热探针：首 token 亚秒级
    turns = [c for c in engine.calls if len(c.get("messages") or []) > 1]  # 多项检查都是单条消息；真回合带系统提示 + 历史
    assert len(turns) == 1, turns  # 一次就够：没有先发一条空探针再发真的
    assert ideas[0]["prompt"] in json.dumps(turns[0]["messages"], ensure_ascii=False)


# =====================================================================================
# ② 桌面无引擎、可装：engine_plan 说可装 → 1 个按钮 → 首 token
# =====================================================================================
async def test_2_desktop_no_engine_but_installable_one_button_then_first_token(engine_app, engine, plan_script, stream_frames):
    app = engine_app
    plan_script({"ok": True, "model": "qwen3-8b", "size_gb": 5.2, "minutes": 6, "gpu": "Apple M3 Pro"})

    # 还没有模型来源：闸门关着，端上只会给「一键安装本机模型」这一个按钮
    assert (await rpc(app).call("models.list", {}))["usable"] is False
    plan = await rpc(app).call("models.engine_plan", {})
    assert plan["ok"] is True and plan["model"] == "qwen3-8b" and plan["size_gb"] == 5.2, plan
    assert plan["progress"]["state"] in ("idle", "failed")  # 还没装过：进度是空的（真读 <data>/logs/engine-install.log）

    # 1 个按钮：models.autosetup（装完 / 引擎起来后接上它），没有第二个选择
    got = await rpc(app).call("models.autosetup", {})
    assert got["status"] == "ok" and got["adopted"]["id"] and got["candidates"] == []
    lst = await rpc(app).call("models.list", {})
    assert lst["usable"] is True and lst["in_use"] == got["adopted"]["id"]

    # 直进聊天，首个 chunk 就是内容 token
    res = await rpc(app).call("chat.stream", {"text": "你好"})
    assert res["session_id"] == "main"
    first = await first_text_frame(stream_frames)
    assert len([c for c in engine.calls if len(c.get("messages") or []) > 1]) == 1  # 一次真回合请求，无预热
    assert first["text"] and REPLY.startswith(first["text"]) and first["session_id"] == res["session_id"]
    assert await text_until(stream_frames, REPLY) == REPLY


# =====================================================================================
# ③ 低配带不动 → 闸门不进空聊 → 一次性算力链接 → 兑换 → 首 token → 第 2 台设备 429
# =====================================================================================
@pytest.fixture
def tiny_quota(monkeypatch):
    """共享算力的额度按 token 预留（至少能回 256）：这里的假模型一次只有几十 token，放开这条下限。"""
    monkeypatch.setattr("pam.compute_share.forward.MIN_REPLY", 1)


async def _fake_upstream():
    """分享方那台机器上的模型（SSE 流式）：客户端（relay）收到的第一块就是正文 token。"""
    async def chat(req):
        await req.json()
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(req)
        for piece in CHUNKS:
            await resp.write(f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'content': piece}}]}, ensure_ascii=False)}\n\n".encode())
        await resp.write(b'data: {"choices":[],"usage":{"prompt_tokens":30,"completion_tokens":20}}\n\ndata: [DONE]\n\n')
        await resp.write_eof()
        return resp

    async def models(_r):
        return web.json_response({"data": []})

    a = web.Application()
    a.router.add_post("/v1/chat/completions", chat)
    a.router.add_get("/v1/models", models)
    runner = web.AppRunner(a)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return runner, f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/v1"


async def test_3_low_end_machine_gate_share_link_first_token_and_second_device_429(engine_app, plan_script, tiny_quota, stream_frames, monkeypatch):
    app = engine_app
    plan_script({"ok": False, "class": "memory", "reason": "内存不够（8 GB），跑不动本机模型", "next": "用一次性算力链接，或换一台机器"})

    # 闸门：带不动 → engine_plan 说不可装、models.list 不可用 → 端上不许进空聊天（只给算力链接输入框）
    plan = await rpc(app).call("models.engine_plan", {})
    assert plan["ok"] is False and plan["fail_code"] == "memory" and plan["fail_text"]
    lst = await rpc(app).call("models.list", {})
    assert lst["usable"] is False and lst["in_use"] is None  # 「usable=False」就是端上那道硬闸门的判据
    # 硬闸门关着还硬闯：Core 照收（不藏消息），但这一轮直接失败，一个正文 token 都不出——「空聊天」不会假装能用
    seq0 = last_seq(app)
    await rpc(app).call("chat.stream", {"text": "在吗"})
    done = await wait_event(app, "delta.message_done", "main", after=seq0)
    turn = await wait_event(app, "delta.turn_done", "main", after=seq0)
    assert done["status"] == "error" and turn["status"] == "error"
    assert turn["error_kind"] == "no_source" and turn["error_message"]  # 端上有一句人话可显示，不是空白失败
    assert not [f for f in stream_frames if f.get("channel") == "text"]

    # 分享方 Core（朋友那台机器）：本机假上游 + 本机假 relay
    up, base = await _fake_upstream()
    app.cfg.providers = [Provider(name="strata-local", base_url=base, models=["*"])]
    app.cfg.probe_ttl_s = 0
    app.llm = LLMClient(app.cfg)
    relay = FakeRelay()
    relay_url = await relay.start()
    svc = app.compute_share
    svc.relay = relay_url
    app.modules.set("compute_share", True)
    monkeypatch.setattr(svc, "model_ready", lambda: True)  # 分享方自己确实能聊（上面刚用假上游验证过）
    stop = asyncio.Event()
    link = asyncio.ensure_future(svc.link.run(stop))
    try:
        # 一次性算力链接：默认人数 1、默认 30 天、官方链接
        s = await rpc(app).call("share.create", {"label": "给低配那台"})
        assert share_codes.CODE_RE.match(s["code"])
        assert s["limits"]["max_members"] == 1
        assert abs(s["limits"]["expires_at"] - (time.time() + 30 * 86400)) < 60
        assert s["share_url"] == "https://familiar.yoliyoli.uk/s#" + s["code"]

        for _ in range(200):  # 等分享方 Core 连上 relay
            if svc.link.connected:
                break
            await asyncio.sleep(0.02)
        assert svc.link.connected

        # 低配那台兑换（relay 的 /share/redeem 会把 redeem 帧发给真分享方 Core）
        async with aiohttp.ClientSession() as h:
            r = await h.post(f"{relay_url}/share/redeem", json={"code": s["code"], "device_id": "low-end-mac"})
            assert r.status == 200, await r.text()
            token = (await r.json())["token"]

            # 兑换成功之后：第一块 SSE 就是内容 token
            body = {"messages": [{"role": "user", "content": "你好"}], "stream": True}
            r = await h.post(f"{relay_url}/share/v1/chat/completions", json=body, headers={"Authorization": f"Bearer {token}"})
            assert r.status == 200
            head = ""
            first_chunk = ""
            async for raw in r.content.iter_any():  # 按到达顺序读：第一块里就要有正文
                head += raw.decode("utf-8", "replace")
                for line in head.split("\n\n"):
                    if line.startswith("data: {") and '"choices"' in line:
                        chunk = json.loads(line[5:])["choices"]
                        if chunk and (chunk[0].get("delta") or {}).get("content"):
                            first_chunk = chunk[0]["delta"]["content"]
                            break
                if first_chunk:
                    break
            # 第一块到达的就是正文（分享方 Core 会把 50ms 内的增量并成一块：所以断言「非空且是正文开头」，不写死字数）
            assert first_chunk and REPLY.startswith(first_chunk), (first_chunk, head)

            # 同一链接的第 2 台设备：严格拒绝（一次性）
            r = await h.post(f"{relay_url}/share/redeem", json={"code": s["code"], "device_id": "second-mac"})
            assert r.status == 429, await r.text()
            assert "只给一台设备" in (await r.json())["error"]["message"]

            # 第 1 台退出（删掉共享来源）之后，座位空了但链接已经用掉：第 2 台仍然不能复兑
            member = _member_id(svc, s["share_id"])
            svc.store.leave(s["share_id"], member)
            r = await h.post(f"{relay_url}/share/redeem", json={"code": s["code"], "device_id": "second-mac"})
            assert r.status == 429 and "只给一台设备" in (await r.json())["error"]["message"]

            # 第 1 台被分享方踢掉：第 2 台照旧 429（不算「座位又空出来了」）
            svc.kick(s["share_id"], member)
            r = await h.post(f"{relay_url}/share/redeem", json={"code": s["code"], "device_id": "second-mac"})
            assert r.status == 429 and "只给一台设备" in (await r.json())["error"]["message"]

        # 库里始终只有一个成员（退出 / 被踢都没让第 2 台挤进来）
        assert app.db.one("SELECT COUNT(*) AS n FROM share_members WHERE share_id=?", (s["share_id"],))["n"] == 1
    finally:
        stop.set()
        await asyncio.wait_for(link, 5)
        await relay.stop()
        await up.cleanup()
        await app.llm.aclose()


def _member_id(svc, share_id: str) -> str:
    row = svc.store.db.one("SELECT member_id FROM share_members WHERE share_id=? ORDER BY rowid LIMIT 1", (share_id,))
    assert row, "第 1 台设备应该已经兑换过"
    return row["member_id"]


# =====================================================================================
# ④ 1 天一次性通用二维码 → redeem_pairing → /v1/auth/device → 首 token
# =====================================================================================
def _decode_web_link(web_link: str) -> dict:
    assert web_link.startswith("https://") and "#join=" in web_link
    raw = web_link.split("#join=", 1)[1]
    return json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))


async def test_4_one_day_universal_qr_to_first_token(engine_app, engine, client, stream_frames):
    app = engine_app
    got = await rpc(app).call("models.autosetup", {})  # 这台机器本来就有引擎（H5 只是换了个入口进来）
    assert got["status"] == "ok"

    # 通用链接要有个 https 入口（名册里没有 https 入口时 web_link 是空串，手机打不开网页）
    app.cfg.public_url, app.cfg.public_url_kind = "https://familiar.example.com", "public"
    app.cfg.internet_url, app.cfg.cn_url = "", ""
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1"], 18810

    r = await client.post("/v1/auth/login", json={"node_id": "mac1", "platform": "macos", "display_name": "我的 Mac"})
    assert r.status == 200
    owner_token = (await r.json())["access_token"]
    w = await connect(client, owner_token)
    try:
        pairing = (await w.req("devices.pairing.create", {}))["result"]
        assert pairing["expires_in"] == 86400  # 1 天一次性（PAIRING_TTL_S）
        assert pairing["web_link"].startswith("https://familiar.example.com#join=")
        payload = _decode_web_link(pairing["web_link"])
        assert payload["t"] == pairing["token"] and payload["h"] == app.keys.host_id
        assert pairing["link"].startswith(("familiar://join#", "familiar-gov://join#"))
    finally:
        await w.ws.close()

    # H5：擦掉地址栏 hash（hash 里就是这份 v/t/r/k/h）→ Noise 兑换（这里直接走 Noise 落地的那一个方法）
    assert payload["v"] == 1 and set(payload) >= {"v", "t", "r", "k", "h"}
    got_tok = app.auth.redeem_pairing(payload["t"], "h5-phone1", "web", "iPhone")
    assert got_tok["access_token"] and got_tok["refresh_token"] and got_tok["device_secret"].startswith("pds_")
    secret = got_tok["device_secret"]

    # POST /v1/auth/device：body 带凭据换一对新令牌，并种 HttpOnly cookie pam_device
    r = await client.post("/v1/auth/device", json={"secret": secret, "node_id": "h5-phone1", "platform": "web"})
    assert r.status == 200, await r.text()
    body = await r.json()
    assert body["node_id"] == "h5-phone1" and body["access_token"] != got_tok["access_token"]
    assert set(body) == {"access_token", "refresh_token", "expires_in", "owner_id", "roster", "core_pub", "host_id",
                         "device_secret", "node_id"}
    jar = [c for c in r.headers.getall("Set-Cookie", []) if c.startswith("pam_device=")]
    assert len(jar) == 1 and "HttpOnly" in jar[0] and "SameSite=Lax" in jar[0]

    # 只带 cookie（body 里没有 secret，模拟清掉 localStorage 之后的自动自愈）也能换令牌
    r = await client.post("/v1/auth/device", json={"node_id": "h5-phone1", "platform": "web"},
                          cookies={"pam_device": body["device_secret"]})
    assert r.status == 200, await r.text()
    healed = await r.json()
    assert healed["node_id"] == "h5-phone1" and healed["access_token"] not in (body["access_token"], got_tok["access_token"])

    # 拿换来的令牌连上 → 首 token
    w2 = await connect(client, healed["access_token"], node_id="h5-phone1", platform="web")
    try:
        res = (await w2.req("chat.stream", {"text": "你好"}))["result"]
        assert res["session_id"] == "main" and res["message_id"]
        await turn_done(w2)
        first = await first_text_frame(stream_frames)
        assert first["text"] and REPLY.startswith(first["text"]) and first["session_id"] == res["session_id"]
        assert REPLY in "".join(str(f.get("text") or "") for f in stream_frames if f.get("channel") == "text")
    finally:
        await w2.ws.close()


# =====================================================================================
# ⑤ migration.resolve：keep_current / takeover_old
# =====================================================================================
IDENT = json.loads((Path(__file__).resolve().parents[1] / "src/pam/data/pre_rename_identity.json").read_text(encoding="utf-8"))
NEW_DIR = ".familiar-official"  # 当前数据目录名 = .familiar + 档位后缀


def _old_dir_name() -> str:
    return next(n for n in IDENT["data_dirs"] if pre_rename_migration._dir_suffix(n) == "-official")


def _make_old_db(path: Path, sid: str = "old-1") -> None:
    """改名前的旧库：有表有行（这就是「用户真用过」的判据，pre_rename_migration._state_by_conn 按它判 content）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE sessions (sid TEXT PRIMARY KEY)")
    conn.execute("INSERT INTO sessions(sid) VALUES (?)", (sid,))
    conn.commit()
    conn.close()


def _insert_user_row(app: App, session_id: str) -> None:
    """当前库里也有一行用户数据（首启空壳之外的「两份都有数据」）：用户在这个 Core 上真的聊过。"""
    with app.db.write() as c:
        c.execute("INSERT INTO sessions(session_id, kind, created_at, updated_at) VALUES (?, 'main', 1, 1)", (session_id,))


def _sids(db: Path) -> list[str]:
    """这份库里 sessions 表有哪些行（当前库用 session_id、手写的旧库用 sid，两种形状都读）。"""
    conn = sqlite3.connect(db)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(sessions)")}
        col = "session_id" if "session_id" in cols else "sid"
        return [r[0] for r in conn.execute(f'SELECT "{col}" FROM sessions ORDER BY "{col}"')]
    finally:
        conn.close()


@pytest.fixture
async def two_databases(tmp_path, monkeypatch):
    """真实升级形状：旧数据目录里有用户数据，新目录里也已经有一条用户数据（两份都别动，等人选）。"""
    monkeypatch.setattr(pre_rename_migration, "_platform", lambda: "linux")  # 不碰真 launchd
    monkeypatch.setattr(pre_rename_migration, "_app_roots", lambda: [])
    monkeypatch.setattr(pre_rename_migration, "_launchctl", lambda args: (0, ""))
    seed = tmp_path / "BUILD_INFO.json"
    seed.write_text(json.dumps({"version": "0", "profile_id": "official-cn"}), encoding="utf-8")
    monkeypatch.setenv(profile_seed.SEED_ENV, str(seed))

    new = tmp_path / NEW_DIR
    a = App(load_config(new), llm_factory=LLMClient)
    _insert_user_row(a, "cur-1")
    old = tmp_path / _old_dir_name()
    _make_old_db(old / "pam.db", "old-1")
    # 首启那次迁移：两份都有数据 → 软阻塞 two-databases，两份库都不动
    first = pre_rename_migration.migrate(new, profile_id="official-cn")
    assert first["blocked_codes"] == ["two-databases"], first
    assert pre_rename_migration.blocked_codes(new) == ["two-databases"]
    yield SimpleNamespace(app=a, new=new, old=old, rpc=rpc(a))
    await a.llm.aclose()
    await a.close()


async def test_5a_migration_resolve_keep_current_keeps_both_databases(two_databases):
    w = two_databases
    out = await w.rpc.call("migration.resolve", {"action": "keep_current"})
    assert out["ok"] is True and out["changed"] is True and out["restart"] is False
    assert out["pending"] == ["two-databases"] and out["replaced"] == "" and out["blocked"] == []
    # 两份库一个字节没动
    assert "cur-1" in _sids(w.new / "pam.db") and "old-1" not in _sids(w.new / "pam.db")
    assert _sids(w.old / "pam.db") == ["old-1"]
    # 落地标记：以后不再自动接管旧目录；这次数据目录的阻塞记录清掉
    assert (w.new / pre_rename_migration.MARK_DIR).read_text(encoding="utf-8").startswith("kept: current")
    assert pre_rename_migration.blocked_codes(w.new) == []
    assert not list(w.new.parent.glob(f"{NEW_DIR}.replaced-*"))  # 没挪任何东西
    # 幂等：同一个决定重复下不再动
    again = await w.rpc.call("migration.resolve", {"action": "keep_current"})
    assert again["changed"] is False and again["pending"] == []
    # 不认识的 action：坏请求（不是默默接受）
    with pytest.raises(RpcError) as bad:
        await w.rpc.call("migration.resolve", {"action": "merge"})
    assert bad.value.code == "bad_request"


async def test_5b_migration_resolve_takeover_old_moves_current_aside_and_restarts(two_databases):
    w = two_databases
    out = await w.rpc.call("migration.resolve", {"action": "takeover_old"})
    assert out["ok"] is True and out["changed"] is True and out["restart"] is True  # 换过库：要重开才用得到新的那份
    assert out["pending"] == ["two-databases"] and out["blocked"] == [] and out["errors"] == []
    # 旧库上位：当前目录里现在是旧目录那份数据
    assert _sids(w.new / "pam.db") == ["old-1"] and "cur-1" not in _sids(w.new / "pam.db")
    assert (w.new / pre_rename_migration.MARK_DIR).exists()
    # 当前目录整份快照到旁边的 .replaced-*（一个字节不删，挪过去的还是原来那份）
    replaced = Path(out["replaced"])
    assert replaced.name.startswith(f"{NEW_DIR}.replaced-") and replaced.is_dir()
    assert "cur-1" in _sids(replaced / "pam.db")
    # 接管前的只读快照（BACKUP_DIR 里带 MANIFEST）
    backup = Path(out["backup"])
    assert backup.is_dir() and (backup / "MANIFEST.json").is_file()
    assert json.loads((backup / "MANIFEST.json").read_text(encoding="utf-8"))["db"]
    # 旧目录位置留墓碑，且阻塞记录清掉
    assert (w.old / pre_rename_migration.MARK_TAKEN).exists()
    assert pre_rename_migration.blocked_codes(w.new) == []
    # 幂等：再来一次不再挪（标记在）
    again = await w.rpc.call("migration.resolve", {"action": "takeover_old"})
    assert again["changed"] is False and again["pending"] == []
