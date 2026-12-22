# 0.3.8 冒烟 C2 / C4：回写时对端已断不冒未处理异常、不留连接；chat.stream 正文上限 text_too_long（主聊天 / 旁聊 / items / 群聊）
import asyncio
import logging

import pytest
from aiohttp import ClientConnectionResetError, web

from pam.entry.rpc import Rpc
from pam.chat.user_input import CHAT_TEXT_MAX
from pam.base.rpc_base import RpcError
from test_gateway import WS, client, connect, login  # noqa: F401  client 是 fixture


async def _settled(gw, n=50):
    for _ in range(n):  # 等服务端这条连接的处理函数跑完
        await asyncio.sleep(0.02)
        if not gw.conns:
            return


async def test_reject_first_frame_when_peer_gone(client, app, caplog, monkeypatch):
    """第一帧不是 hello、回错误帧时对端已断（C2）：只记一行 info，aiohttp 不打「Error handling request」堆栈。"""
    async def gone(self, *a, **k):
        raise ClientConnectionResetError("Cannot write to closing transport")

    monkeypatch.setattr(web.WebSocketResponse, "send_json", gone)
    caplog.set_level(logging.INFO)
    ws = await client.ws_connect("/v1/ws")
    await ws.send_str('{"type":"req","id":"x","method":"core.status"}')
    await ws.receive(timeout=5)  # 服务端处理函数结束，连接被关
    await _settled(client.gw)
    assert any("对端已断开" in r.getMessage() for r in caplog.records)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR], [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]


async def test_peer_gone_mid_session_cleans_up(client, app, caplog, monkeypatch):
    """hello_ok / pong 回写时对端已断：连接从 conns 里清掉，不报错。"""
    tok = await login(client, app)
    real = web.WebSocketResponse.send_str
    state = {"dead": False}

    async def send_str(self, *a, **k):
        if state["dead"]:
            raise ClientConnectionResetError("Cannot write to closing transport")
        return await real(self, *a, **k)

    monkeypatch.setattr(web.WebSocketResponse, "send_str", send_str)
    caplog.set_level(logging.INFO)
    # 已连上，回 pong 时断了
    w, ok = await connect(client, tok["access_token"])
    assert ok["type"] == "hello_ok" and len(client.gw.conns) == 1
    state["dead"] = True
    await w.send({"type": "ping"})
    await w.ws.receive(timeout=5)
    await _settled(client.gw)
    assert not client.gw.conns
    # hello_ok 就发不出去：不留在 conns 里
    ws = await client.ws_connect("/v1/ws")
    await ws.send_json({"type": "hello", "stream_modes": ["v2"], "access_token": tok["access_token"], "node_id": "mac1", "platform": "macos", "last_seq": 0})
    await asyncio.sleep(0.2)
    await ws.close()
    await _settled(client.gw)
    assert not client.gw.conns
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR], [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]


async def test_chat_stream_text_limit(client, app, fake_llm):
    """正文超过 CHAT_TEXT_MAX 字（C4）：text_too_long，不建会话、不入库、不开回合；刚好到上限照收。"""
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    n_sessions = app.db.one("SELECT COUNT(*) AS n FROM sessions")["n"]
    long = "测" * (CHAT_TEXT_MAX + 1)
    for params in ({"text": long}, {"text": long, "side": True},
                   {"items": [{"type": "text", "text": "测" * CHAT_TEXT_MAX}, {"type": "text", "text": "测"}]}):
        r = await w.req("chat.stream", params)
        assert r["ok"] is False and r["error"]["code"] == "text_too_long", r
        assert str(CHAT_TEXT_MAX) in r["error"]["message"] and "附件" in r["error"]["message"]
    assert app.db.one("SELECT COUNT(*) AS n FROM sessions")["n"] == n_sessions
    assert app.db.one("SELECT COUNT(*) AS n FROM messages")["n"] == 0
    assert not app.agent.busy("main")
    fake_llm.push("收到")
    r = await w.req("chat.stream", {"text": "测" * CHAT_TEXT_MAX})
    assert r["ok"], r
    await w.until(lambda f: f.get("event") == "delta.turn_done", timeout=20)


@pytest.mark.cfg(modules={"bots": True, "groups": True, "session_comm": True})
async def test_group_chat_text_limit(app):
    rpc = Rpc(app, background=asyncio.ensure_future)
    gsid = app.session_store.new_session("group", context={"group_id": "g"})
    with pytest.raises(RpcError) as e:
        await rpc.call("chat.stream", {"session_id": gsid, "text": "测" * (CHAT_TEXT_MAX + 1)})
    assert e.value.code == "text_too_long"


async def test_rpc_error_log_names_caller(client, app, caplog):
    """线上 213 条 not_found 日志没有来源、没有会话，无法归类：错误行要带 node / platform / session。"""
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    caplog.set_level(logging.INFO, logger="pam.entry.gateway")
    await w.send({"type": "req", "id": "h", "method": "chat.history", "params": {"session_id": "sess_gone_1", "limit": 5}})
    r = await w.until(lambda f: f.get("type") == "res" and f.get("id") == "h")
    assert r["error"]["code"] == "not_found"
    line = next(m for m in caplog.messages if m.startswith("rpc chat.history -> not_found"))
    assert "node=mac1" in line and "platform=macos" in line and "session=sess_gone_1" in line, line
