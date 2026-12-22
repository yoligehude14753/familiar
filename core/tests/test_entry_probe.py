# ops/entry_probe.py 的握手：中继 / 入口在握手阶段回空、断开、回文本时要报具体原因，不能是 len(None) 的 TypeError（11-06 10:57 监控误报）。
# 用本机 aiohttp WS 服务模拟对端：几种坏情况各一个路由，再加一个真 Noise 响应方验证正常路径。
import base64
import importlib.util
import json
import os
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from pam.identity.noise import Handshake, NoiseChannel, pub_bytes

OPS = Path(__file__).resolve().parents[2] / "ops" / "entry_probe.py"


@pytest.fixture(scope="module")
def emp():
    spec = importlib.util.spec_from_file_location("entry_probe", OPS)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


SERVER_KEY = os.urandom(32)


async def _read_msg1(ws):
    m = await ws.receive()
    assert m.type == aiohttp.WSMsgType.BINARY


async def close_now(req):
    ws = web.WebSocketResponse()
    await ws.prepare(req)
    await _read_msg1(ws)
    await ws.close(code=1011, message=b"core offline")
    return ws


async def empty_binary(req):
    ws = web.WebSocketResponse()
    await ws.prepare(req)
    await _read_msg1(ws)
    await ws.send_bytes(b"")
    await ws.close()
    return ws


async def text_reply(req):
    ws = web.WebSocketResponse()
    await ws.prepare(req)
    await _read_msg1(ws)
    await ws.send_str("host offline")
    await ws.close()
    return ws


async def drop_tcp(req):
    ws = web.WebSocketResponse()
    await ws.prepare(req)
    await _read_msg1(ws)
    req.transport.close()  # 不发关闭帧，直接断 TCP
    return ws


async def noise_ok(req):
    ws = web.WebSocketResponse()
    await ws.prepare(req)
    hs = Handshake(False, SERVER_KEY)
    hs.read((await ws.receive()).data)
    await ws.send_bytes(hs.write(json.dumps({"v": 1, "core_id": "test", "host_id": "x"}).encode()))
    hello = json.loads(hs.read((await ws.receive()).data))
    tx, rx = hs.split()

    class T:
        async def recv(self):
            m = await ws.receive()
            return m.data if m.type == aiohttp.WSMsgType.BINARY else None

        async def send(self, b):
            await ws.send_bytes(b)

        async def close(self, code=1000):
            await ws.close(code=code)

    ch = NoiseChannel(T(), tx, rx, hs.rs)
    ok = hello.get("access_token") == "tok"
    await ch.send_text(json.dumps({"type": "hello_ok"} if ok else {"type": "error", "error": {"code": "unauthorized"}}))
    await ws.receive()
    return ws


@pytest.fixture
async def server():
    app = web.Application()
    for name, h in (("close", close_now), ("empty", empty_binary), ("text", text_reply), ("drop", drop_tcp), ("ok", noise_ok)):
        app.router.add_get(f"/{name}/v1/noise", h)
    srv = TestServer(app)
    await srv.start_server()
    yield srv
    await srv.close()


def cred(token="tok"):
    pub = pub_bytes(SERVER_KEY)
    return {"core_pub": base64.urlsafe_b64encode(pub).decode().rstrip("="), "access_token": token, "node_id": "entry-monitor-test"}


@pytest.mark.parametrize("path,want", [
    ("close", "对端关闭连接（close_code=1011"),
    ("empty", "空的二进制帧"),
    ("text", "文本帧而不是 Noise 消息：'host offline'"),
    ("drop", "对端关闭连接"),
])
async def test_bad_handshake_reports_reason(emp, server, path, want):
    async with aiohttp.ClientSession() as s:
        with pytest.raises(emp.HandshakeError) as ei:
            await emp.noise_open(s, f"http://{server.host}:{server.port}/{path}", cred())
    assert want in str(ei.value)
    assert "NoneType" not in str(ei.value)


async def test_good_handshake(emp, server):
    async with aiohttp.ClientSession() as s:
        ws, _ = await emp.noise_open(s, f"http://{server.host}:{server.port}/ok", cred())
        await ws.close()


async def test_hello_rejected_is_specific(emp, server):
    async with aiohttp.ClientSession() as s:
        with pytest.raises(RuntimeError, match="hello 被拒：unauthorized"):
            await emp.noise_open(s, f"http://{server.host}:{server.port}/ok", cred("bad"))


async def hang(req):
    """握手到一半不回（模拟中继 / 入口卡住）"""
    ws = web.WebSocketResponse()
    await ws.prepare(req)
    await ws.receive()
    await ws.receive()
    return ws


async def test_stuck_entry_only_fails_itself_and_says_where(emp, monkeypatch, capsys, tmp_path):
    """一条入口卡住：只这条记失败、写明卡在哪一步；后面的入口照测（11-06 11:27 整轮 840 s 超时、通过 0 条）。"""
    app = web.Application()
    app.router.add_get("/stuck/v1/noise", hang)
    async def ok_health(req):
        return web.json_response({"core_id": "test", "role": "primary"})

    for p in ("stuck", "close"):
        app.router.add_get(f"/{p}/v1/health", ok_health)
    app.router.add_get("/close/v1/noise", close_now)
    srv = TestServer(app)
    await srv.start_server()
    try:
        monkeypatch.setattr(emp, "PROGRESS", tmp_path / "p.json")
        monkeypatch.setitem(emp.LIMITS, "lan", (30, 1))  # 单次握手超时比单条时限长：靠单条时限收住
        base = f"http://{srv.host}:{srv.port}"
        res = {u: await emp.guarded(u, {**cred(), "core_id": "test"}, [], budget=1.5) for u in (base + "/stuck", base + "/close")}
    finally:
        await srv.close()
    out = capsys.readouterr().out
    assert res[base + "/stuck"] == "down"
    assert "没测完，卡在「握手 第 1 次」" in out
    assert res[base + "/close"] == "down"  # 卡住的那条没拖住后面这条
    assert "对端关闭连接" in out
    assert json.loads((tmp_path / "p.json").read_text())["step"].startswith("握手")


async def test_delete_not_found_is_not_failure(emp):
    """清理测试旁聊时 session.delete 回 not_found（已被删）：当作删好了（11-06 10:38）。"""
    class Ch:
        def __init__(self, code):
            self.code = code

        async def send_text(self, t):
            self.rid = json.loads(t)["id"]

        async def recv(self):
            return ("text", json.dumps({"type": "res", "id": self.rid, "ok": False, "error": {"code": self.code}}))

    left = ["ses_a"]
    await emp.delete_session(Ch("not_found"), "d", "ses_a", left)
    assert left == []
    with pytest.raises(RuntimeError, match="internal"):
        await emp.delete_session(Ch("internal"), "d", "ses_b", ["ses_b"])
