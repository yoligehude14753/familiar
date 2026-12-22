# 传输连接（X41）：没有 https 入口的端，大文件走第二条加密连接（hello.mode = "bulk"），只开隧道。
# 票据（trust.issue_ticket / redeem_ticket）、网关的 bulk_session、中继虚拟连接的分开计数。全部确定性：假模型、本机网关、没有真中继。
import asyncio
import base64
import json
import os
import struct

import pytest
from aiohttp.test_utils import TestClient, TestServer

from pam.base import limits
from pam.identity import trust
from conftest import TEST_LOCAL_TOKEN, gw_tasks
from pam.entry.gateway import Gateway
from pam.identity.noise import Handshake, NoiseChannel
from pam.mesh.relay_link import DATA, OPEN, RelayLink


@pytest.fixture
async def client(app, tmp_path):
    web = tmp_path / "webdist"
    web.mkdir()
    (web / "index.html").write_text("<html>pam web</html>")
    gw = Gateway(app, web)
    c = TestClient(TestServer(gw.make_app()))
    await c.start_server()
    c.gw = gw
    app.cfg.gw_port = c.server.port
    yield c
    for t in list(gw_tasks()):
        t.cancel()
    await c.close()


class _T:
    def __init__(self, ws):
        self.ws = ws

    async def recv(self):
        m = await self.ws.receive()
        return m.data if m.type.name == "BINARY" else None

    async def send(self, b):
        await self.ws.send_bytes(b)

    async def close(self, code=1000):
        await self.ws.close(code=code)


async def noise(client, tok, hello: dict, seed=1):
    """开一条 /v1/noise、握手、发 hello，返回 (ws, 通道, 第一帧)。"""
    ws = await client.ws_connect("/v1/noise")
    t = _T(ws)
    hs = Handshake(True, bytes([seed]) * 32)
    await t.send(hs.write())
    hs.read(await t.recv())
    assert hs.rs == base64.urlsafe_b64decode(tok["core_pub"] + "==")
    await t.send(hs.write(json.dumps(hello).encode()))
    tx, rx = hs.split()
    ch = NoiseChannel(t, tx, rx, hs.rs)
    return ws, ch


async def first_text(ch, timeout=5):
    while True:
        kind, data = await asyncio.wait_for(ch.recv(), timeout)
        if kind == "text":
            return json.loads(data)


async def chat_conn(client, tok, node="phone"):
    ws, ch = await noise(client, tok, {"type": "hello", "stream_modes": ["v2"], "access_token": tok["access_token"], "node_id": node, "platform": "android", "last_seq": 0})
    assert (await first_text(ch))["type"] == "hello_ok"
    return ws, ch


async def rpc(ch, method, params=None, rid="r1"):
    await ch.send_text(json.dumps({"type": "req", "id": rid, "method": method, "params": params or {}}))
    while True:
        f = await first_text(ch)
        if f.get("id") == rid:
            return f


async def ticket_of(ch, rid="t"):
    f = await rpc(ch, "bulk.ticket", rid=rid)
    assert f["ok"], f
    return f["result"]


async def bulk_conn(client, tok, ticket, node="phone", seed=2):
    ws, ch = await noise(client, tok, {"type": "hello", "stream_modes": ["v2"], "mode": "bulk", "ticket": ticket, "node_id": node, "proto": 1}, seed)
    return ws, ch


async def login(client, node="phone"):
    # 本机回环免登录只认「带对 core.json 本机口令（X-Pam-Local）的直连」：这里显式带测试口令，不靠 TestClient 全局头。
    return await (await client.post("/v1/auth/login", json={"node_id": node, "platform": "android"},
                                     headers={"X-Pam-Local": TEST_LOCAL_TOKEN})).json()


async def put_file(client, tok, size):
    h = {"Authorization": "Bearer " + tok["access_token"]}
    data = os.urandom(size)
    begun = await (await client.post("/v1/uploads", json={"name": "big.bin", "size": len(data)}, headers=h)).json()
    for i in range(0, len(data), 1 << 20):
        r = await client.put(f"/v1/uploads/{begun['upload_id']}?offset={i}", data=data[i:i + (1 << 20)], headers=h)
        assert r.status == 200
    return (await r.json())["file"]["file_id"], data, h


async def download(ch, fid, h, sid=1, flow=True):
    await ch.send_stream(struct.pack(">IB", sid, 1) + json.dumps(
        {"method": "GET", "path": f"/v1/files/{fid}", "headers": [["Authorization", h["Authorization"]]], "body": False, "flow": flow}).encode())
    got, status, acked = bytearray(), None, 0
    while True:
        kind, f = await asyncio.wait_for(ch.recv(), 10)
        if kind != "stream" or struct.unpack(">I", f[:4])[0] != sid:
            continue
        k = f[4]
        if k == 4:
            status = json.loads(f[5:])["status"]
        elif k == 5:
            got.extend(f[5:])
            if len(got) - acked >= 256 * 1024:
                await ch.send_stream(struct.pack(">IBI", sid, 8, len(got) - acked))
                acked = len(got)
        elif k == 6:
            return status, bytes(got)
        elif k == 7:
            raise AssertionError(f"RESET {f[5:]}")


async def test_ticket_then_bulk_connection_carries_a_big_download(client, app):
    tok = await login(client)
    fid, data, h = await put_file(client, tok, 3 << 20)
    cws, cch = await chat_conn(client, tok)
    t = await ticket_of(cch)
    assert t["expires_in"] == 60 and len(t["ticket"]) >= 20
    bws, bch = await bulk_conn(client, tok, t["ticket"])
    ok = await first_text(bch)
    assert ok["type"] == "hello_ok" and ok["mode"] == "bulk" and ok["idle_s"] == 60
    status, got = await download(bch, fid, h)
    assert status == 200 and got == data
    await bws.close()
    await cws.close()


async def test_bulk_connection_is_not_an_online_device_and_gets_no_events(client, app):
    tok = await login(client)
    cws, cch = await chat_conn(client, tok)
    gw = client.gw
    before = dict(gw.online_nodes()), len(gw.conns)
    bws, bch = await bulk_conn(client, tok, (await ticket_of(cch))["ticket"])
    assert (await first_text(bch))["type"] == "hello_ok"
    assert (dict(gw.online_nodes()).keys(), len(gw.conns)) == (before[0].keys(), before[1])  # 名册、在线设备没有变
    assert len(gw.bulks) == 1
    app.bus.emit("feed.updated", {"change": "x"})
    await asyncio.sleep(0.2)
    with pytest.raises(asyncio.TimeoutError):  # 传输连接上不推事件
        await asyncio.wait_for(bch.recv(), 0.3)
    f = await first_text(cch)
    while f.get("event") != "feed.updated":
        f = await first_text(cch)
    await bws.close()
    await asyncio.sleep(0.2)
    assert len(gw.bulks) == 0
    await cws.close()


async def test_request_frame_on_bulk_connection_is_refused_and_closed(client, app):
    tok = await login(client)
    cws, cch = await chat_conn(client, tok)
    bws, bch = await bulk_conn(client, tok, (await ticket_of(cch))["ticket"])
    await first_text(bch)
    await bch.send_text(json.dumps({"type": "req", "id": "x", "method": "core.status", "params": {}}))
    f = await first_text(bch)
    assert f["ok"] is False and f["error"]["code"] == "bad_request"
    m = await asyncio.wait_for(bws.receive(), 3)
    while m.type.name not in ("CLOSE", "CLOSING", "CLOSED"):
        m = await asyncio.wait_for(bws.receive(), 3)
    assert bws.close_code == 4400
    await cws.close()


async def test_chat_stream_keeps_going_when_the_bulk_connection_is_cut(client, app, fake_llm):
    tok = await login(client)
    fid, data, h = await put_file(client, tok, 6 << 20)
    cws, cch = await chat_conn(client, tok)
    bws, bch = await bulk_conn(client, tok, (await ticket_of(cch))["ticket"])
    await first_text(bch)
    # 大文件开始下（窗口 4 MB，不回 ACK 就停在半路），这时聊天开一轮
    await bch.send_stream(struct.pack(">IB", 1, 1) + json.dumps({"method": "GET", "path": f"/v1/files/{fid}", "headers": [["Authorization", h["Authorization"]]],
                                                               "body": False, "flow": True}).encode())
    fake_llm.push("好的，聊天照常。")
    r = await rpc(cch, "chat.stream", {"text": "你好"}, rid="c1")
    assert r["ok"]
    await bws.close()  # 传输连接被强行断开
    done = None
    while done is None:
        f = await first_text(cch)
        if f.get("event") == "delta.turn_done":
            done = f
    assert done["payload"]["session_id"] == "main"
    assert (await rpc(cch, "core.status", rid="c2"))["ok"]  # 聊天连接没动
    await asyncio.sleep(0.2)
    assert len(client.gw.bulks) == 0 and any(c.who.get("node_id") == "phone" for c in client.gw.conns)
    await cws.close()


async def test_ticket_is_single_use_and_replay_is_refused(client, app):
    tok = await login(client)
    cws, cch = await chat_conn(client, tok)
    ticket = (await ticket_of(cch))["ticket"]
    ws1, ch1 = await bulk_conn(client, tok, ticket)
    assert (await first_text(ch1))["type"] == "hello_ok"
    ws2, ch2 = await bulk_conn(client, tok, ticket, seed=3)  # 同一张票再用
    f = await first_text(ch2)
    assert f["type"] == "error" and f["error"]["code"] == "unauthorized"
    await ws1.close()
    await cws.close()


async def test_ticket_expired_is_refused(client, app, monkeypatch):
    tok = await login(client)
    cws, cch = await chat_conn(client, tok)
    ticket = (await ticket_of(cch))["ticket"]
    trust._TICKETS[ticket].expires -= 61  # 过了 60 秒
    ws, ch = await bulk_conn(client, tok, ticket)
    f = await first_text(ch)
    assert f["type"] == "error" and f["error"]["code"] == "unauthorized"
    assert ticket not in trust._TICKETS  # 过期的也不留
    await cws.close()


async def test_ticket_from_another_device_is_refused(client, app):
    tok1, tok2 = await login(client, "phone"), await login(client, "tablet")
    cws, cch = await chat_conn(client, tok1, "phone")
    ticket = (await ticket_of(cch))["ticket"]
    ws, ch = await noise(client, tok2, {"type": "hello", "stream_modes": ["v2"], "mode": "bulk", "ticket": ticket, "node_id": "tablet", "proto": 1})  # 别的设备拿着这张票
    f = await first_text(ch)
    assert f["type"] == "error" and f["error"]["code"] == "unauthorized"
    assert ticket not in trust._TICKETS  # 烧掉了：真正的主人也得重新要
    await cws.close()


async def test_ticket_without_credentials_or_with_revoked_token_is_refused(client, app):
    tok = await login(client)
    cws, cch = await chat_conn(client, tok)
    ws, ch = await bulk_conn(client, tok, "no-such-ticket")
    assert (await first_text(ch))["error"]["code"] == "unauthorized"
    ticket = (await ticket_of(cch))["ticket"]
    with app.db.write() as c:  # 签发后令牌被吊销（登出 / 改口令）
        c.execute("UPDATE auth_tokens SET revoked=1 WHERE kind='access'")
    ws2, ch2 = await bulk_conn(client, tok, ticket, seed=3)
    assert (await first_text(ch2))["error"]["code"] == "unauthorized"
    await cws.close()


async def test_bulk_ticket_only_for_logged_in_owner_devices(client, app):
    tok = await login(client)
    w = await client.ws_connect("/v1/ws")  # 明文 /v1/ws 上的登录设备也能取票（票只能在 Noise 上用）
    await w.send_json({"type": "hello", "stream_modes": ["v2"], "access_token": tok["access_token"], "node_id": "phone", "platform": "android", "last_seq": 0})
    await w.receive_json()
    await w.send_json({"type": "req", "id": "a", "method": "bulk.ticket", "params": {}})
    r = await w.receive_json()
    assert r["ok"] and r["result"]["ticket"]
    with pytest.raises(Exception):
        trust.issue_ticket(app, None, "x")  # 进程内调用没有身份：不签
    await w.close()


async def test_bulk_connection_refused_when_lan_only(client, app, monkeypatch):
    tok = await login(client)
    cws, cch = await chat_conn(client, tok)
    ticket = (await ticket_of(cch))["ticket"]
    gw = client.gw
    orig = trust.admit

    def deny(app_, origin, **kw):
        if origin.host is not None:  # HTTP 升级那一步照常放行；会话里（host 已清空）才拒
            return orig(app_, origin, **kw)
        raise trust.Denied(403, trust.LAN_ONLY_CODE, trust.LAN_ONLY_MESSAGE)

    monkeypatch.setattr(trust, "admit", deny)
    try:
        ws, ch = await bulk_conn(client, tok, ticket)
        f = await first_text(ch)
    finally:
        trust.admit = orig
    assert f["error"]["code"] == trust.LAN_ONLY_CODE
    assert ticket in trust._TICKETS  # 准入不放行时不烧票
    await cws.close()


async def test_bulk_connection_closes_itself_when_idle(client, app, monkeypatch):
    tok = await login(client)
    cws, cch = await chat_conn(client, tok)
    b = limits.bulk()
    monkeypatch.setattr(limits, "bulk", lambda: type(b)(**{**b.__dict__, "idle_s": 1.0}))
    bws, bch = await bulk_conn(client, tok, (await ticket_of(cch))["ticket"])
    assert (await first_text(bch))["mode"] == "bulk"
    m = await asyncio.wait_for(bws.receive(), 5)
    while m.type.name not in ("CLOSE", "CLOSING", "CLOSED"):
        m = await asyncio.wait_for(bws.receive(), 5)
    assert bws.close_code == 4408
    assert len(client.gw.bulks) == 0
    await cws.close()


async def test_bulk_connections_are_capped_separately_from_chat(client, app, monkeypatch):
    tok = await login(client)
    cws, cch = await chat_conn(client, tok)
    b = limits.bulk()
    monkeypatch.setattr(limits, "bulk", lambda: type(b)(**{**b.__dict__, "conn_max": 1}))
    ws1, ch1 = await bulk_conn(client, tok, (await ticket_of(cch, "t1"))["ticket"])
    assert (await first_text(ch1))["type"] == "hello_ok"
    ws2, ch2 = await bulk_conn(client, tok, (await ticket_of(cch, "t2"))["ticket"], seed=3)
    assert (await first_text(ch2))["error"]["code"] == "overloaded"
    cws2, cch2 = await chat_conn(client, tok, "phone")  # 聊天连接照样能开
    assert (await rpc(cch2, "core.status"))["ok"]
    await cws.close()


def test_tickets_per_device_are_capped(app):
    who = {"node_id": "phone", "platform": "android"}
    cap = limits.bulk().tickets_max
    first = trust.issue_ticket(app, who, "h")["ticket"]
    for _ in range(cap):
        trust.issue_ticket(app, who, "h")
    mine = [k for k, v in trust._TICKETS.items() if v.node_id == "phone" and v.app_id == id(app)]
    assert len(mine) == cap and first not in trust._TICKETS


# ---- 中继虚拟连接：聊天连接和传输连接各按自己的队列上限（OPEN 负载里的 kind） ----
async def test_relay_virtual_connections_have_separate_queues(tmp_path):
    from unittest.mock import MagicMock

    import aiohttp

    tokf = tmp_path / "t"
    tokf.write_text("x")
    gw = MagicMock()
    gw.app.cfg.relay_url, gw.app.cfg.relay_token_file, gw.app.keys.host_id = "https://relay.example.com", str(tokf), "h"
    gw.background = lambda c: c.close()  # 不起 noise_session：没人读，队列积压
    link = RelayLink(gw)
    chat, bulk = b"c" * 16, b"b" * 16

    class FakeWS:
        def __init__(self, frames):
            self.frames, self.sent, self.closed = frames, [], False

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self.frames:
                raise StopAsyncIteration
            m = MagicMock()
            m.type, m.data = aiohttp.WSMsgType.BINARY, self.frames.pop(0)
            return m

        async def send_bytes(self, b):
            self.sent.append(b)

    chat_q, bulk_q = limits.relay_queue(False), limits.relay_queue(True)
    assert bulk_q > chat_q
    n = chat_q + 10  # 超过聊天的上限、没到传输的上限
    ws = FakeWS([bytes([OPEN]) + chat + b"{}", bytes([OPEN]) + bulk + b'{"ip":"1.2.3.4","kind":"bulk"}'] + [bytes([DATA]) + chat + b"x"] * n + [bytes([DATA]) + bulk + b"y"] * n)
    link.ws = ws
    await link._loop(ws)
    assert chat not in link.conns and bulk in link.conns  # 聊天那条积压满了断开；传输那条同样多的积压没事
    assert link.conns[bulk].bulk and link.conns[bulk].q.qsize() == n
    assert limits.STATS.seen.get("relay_chat_queue_full", 0) >= 1 and "relay_bulk_queue_full" not in limits.STATS.seen
    ws2 = FakeWS([bytes([DATA]) + bulk + b"z"] * (bulk_q + 5))
    await link._loop(ws2)
    assert bulk not in link.conns and limits.STATS.seen.get("relay_bulk_queue_full", 0) >= 1  # 传输连接超过自己的上限也只断这一条
