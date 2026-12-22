"""中继虚连接终止生命周期：统一入口、首个关闭原因、读协程唤醒、CLOSE 码/畸形负载、host_down、Gateway/Noise 分层诊断。"""
from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

import pam.mesh.relay_link as rl
from pam.entry.gateway import Gateway
from pam.entry.gateway_conn import Conn, NoiseSender
from pam.identity.noise import Cipher, NoiseChannel


def _gw(tmp_path):
    tok = tmp_path / "tok"
    tok.write_text("t")
    gw = MagicMock()
    gw.app.cfg.relay_url = "https://relay.example"
    gw.app.cfg.relay_token_file = str(tok)
    gw.app.keys.host_id = "h"
    gw.app.access.mode.return_value = "both"
    return gw


class FakeWS:
    def __init__(self, frames=None, *, block_send: asyncio.Event | None = None, on_data=None, cid: bytes = b""):
        self.frames = list(frames or [])
        self.sent: list[bytes] = []
        self.closed = False
        self.block_send = block_send
        self.send_started = asyncio.Event()
        self.on_data, self.cid = on_data, cid

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.frames:
            raise StopAsyncIteration
        m = MagicMock()
        m.type, m.data = aiohttp.WSMsgType.BINARY, self.frames.pop(0)
        return m

    async def send_bytes(self, b):
        self.send_started.set()
        if self.block_send is not None:
            await self.block_send.wait()
        frame = bytes(b)
        self.sent.append(frame)
        if self.on_data is not None and frame[0] == rl.DATA and frame[1:17] == self.cid:
            self.on_data(frame[17:])


def _open(link, ws, cid, body=b"{}"):
    ws.frames.append(bytes([rl.OPEN]) + cid + body)


def _no_spawn(monkeypatch):
    """测试只屏蔽模拟 `_serve` 会话任务；真正的 CLOSE 通知任务（relay.close）照常运行。"""
    spawned: list = []

    def spawn(coro, *, name="", **kw):
        if name == "relay.serve":
            spawned.append(coro)
            coro.close()
            return None
        return asyncio.ensure_future(coro)

    monkeypatch.setattr(rl.bg, "spawn", spawn)
    return spawned


async def _open_one(tmp_path, monkeypatch, cid: bytes = b"a" * 16, **ws_kw):
    _no_spawn(monkeypatch)
    link = rl.RelayLink(_gw(tmp_path))
    ws = FakeWS(**ws_kw)
    link.ws = ws
    _open(link, ws, cid)
    await link._loop(ws)
    return link, ws, link.conns[cid]


@pytest.mark.parametrize("code", [1000, 1006, 1011])
async def test_worker_close_preserves_code_and_source_without_echo(tmp_path, monkeypatch, code):
    cid = b"a" * 16
    link, ws, v = await _open_one(tmp_path, monkeypatch, cid)
    ws.frames = [bytes([rl.DATA]) + cid + b"queued", bytes([rl.CLOSE]) + cid + code.to_bytes(2, "big")]
    await link._loop(ws)
    assert v.closed and cid not in link.conns
    assert (v.close_source, v.close_code, v.close_detail) == ("worker_close", code, None)
    assert v.why() == (code, "worker_close")
    assert v.closed_at is not None and v.closed_at >= v.opened_at
    assert await asyncio.wait_for(v.recv(), 1) is None  # 积压被清掉，结束标记先唤醒
    assert await asyncio.wait_for(v.recv(), 1) is None  # 后续 recv 稳定返回结束状态
    assert ws.sent == []  # 不把 Worker 的 CLOSE（含 1006 诊断码）回发成普通 CLOSE 帧
    with pytest.raises(ConnectionError):
        await v.send(b"after-close")


@pytest.mark.parametrize("payload, word", [(b"", "missing"), (b"\x03", "malformed"), (b"\x03\xe8\x00", "malformed"), (b"\xff\xff\xff", "malformed")])
async def test_malformed_worker_close_keeps_unknown_code_and_isolates_cid(tmp_path, monkeypatch, payload, word):
    _no_spawn(monkeypatch)
    link = rl.RelayLink(_gw(tmp_path))
    bad, good = b"b" * 16, b"c" * 16
    ws = FakeWS()
    link.ws = ws
    _open(link, ws, bad)
    _open(link, ws, good)
    await link._loop(ws)
    vb, vg = link.conns[bad], link.conns[good]
    ws.frames = [bytes([rl.CLOSE]) + bad + payload, bytes([rl.DATA]) + good + b"ok"]
    await link._loop(ws)
    assert vb.closed and bad not in link.conns
    assert (vb.close_source, vb.close_code) == ("worker_close", None)
    assert vb.close_detail and word in vb.close_detail
    assert vb.why()[0] is None and "worker_close" in vb.why()[1]
    assert await asyncio.wait_for(vg.recv(), 1) == b"ok"
    assert not vg.closed and link.conns.get(good) is vg
    assert ws.sent == []


async def test_relay_queue_full_keeps_1013_and_source_and_closes_only_target(tmp_path, monkeypatch):
    cid, ok = b"d" * 16, b"e" * 16
    _no_spawn(monkeypatch)
    link = rl.RelayLink(_gw(tmp_path))
    ws = FakeWS()
    link.ws = ws
    _open(link, ws, cid)
    _open(link, ws, ok)
    await link._loop(ws)
    slow = link.conns[cid]
    ws.frames = [bytes([rl.DATA]) + cid + b"x"] * 300 + [bytes([rl.DATA]) + ok + b"hello"]
    await link._loop(ws)
    await asyncio.sleep(0)  # 通知任务由 bg.spawn 交给事件循环
    assert slow.closed and cid not in link.conns
    assert (slow.close_source, slow.close_code) == ("relay_queue_full", 1013)
    assert slow.close_detail and "300" not in slow.close_detail
    closes = [b for b in ws.sent if b[0] == rl.CLOSE and b[1:17] == cid]
    assert len(closes) == 1 and closes[0][17:19] == (1013).to_bytes(2, "big")
    assert await asyncio.wait_for(slow.recv(), 1) is None
    assert await asyncio.wait_for(link.conns[ok].recv(), 1) == b"hello"
    assert not any(b[0] == rl.CLOSE and b[1:17] == ok for b in ws.sent)
    with pytest.raises(ConnectionError):
        await slow.send(b"after")


async def test_queue_full_blocked_close_keeps_reading_other_cid_and_cleanup_does_not_cancel_or_resend(tmp_path, monkeypatch):
    """P1-05：过载 cid 的 CLOSE 写阻塞时，host 读循环继续处理其他 cid 的 DATA / Worker CLOSE；
    `_serve` 的 cleanup 不能取消已领取的通知，也不能再发一次。"""
    bad, ok = b"q" * 16, b"r" * 16
    gate = asyncio.Event()
    _no_spawn(monkeypatch)
    gw = _gw(tmp_path)

    async def fake_noise_session(v, ip, public, via, why=lambda: (None, None)):
        pass

    gw.noise_session = fake_noise_session
    link = rl.RelayLink(gw)
    ws = FakeWS(block_send=gate)
    link.ws = ws
    _open(link, ws, bad)
    _open(link, ws, ok)
    await link._loop(ws)
    slow, other = link.conns[bad], link.conns[ok]
    for _ in range(slow.q.maxsize):
        slow.q.put_nowait(b"x")

    ws.frames = [bytes([rl.DATA]) + bad + b"overflow"]
    await link._loop(ws)
    await asyncio.wait_for(ws.send_started.wait(), 1)  # 通知任务已拿到共享锁，卡在 ws.send_bytes
    assert slow.closed and bad not in link.conns
    assert (slow.close_source, slow.close_code) == ("relay_queue_full", 1013)
    assert not [b for b in ws.sent if b[0] == rl.CLOSE]

    ws.frames = [bytes([rl.DATA]) + ok + b"hello"]
    await asyncio.wait_for(link._loop(ws), 1)
    assert await asyncio.wait_for(other.recv(), 1) == b"hello"
    ws.frames = [bytes([rl.CLOSE]) + ok + (1000).to_bytes(2, "big")]
    await asyncio.wait_for(link._loop(ws), 1)
    assert other.closed and (other.close_source, other.close_code) == ("worker_close", 1000)
    assert await asyncio.wait_for(other.recv(), 1) is None
    assert not [b for b in ws.sent if b[0] == rl.CLOSE and b[1:17] == ok]

    await asyncio.wait_for(link._serve(slow, "1.2.3.4"), 0.2)  # cleanup 立即返回，不等待也不取消通知任务
    assert (slow.close_source, slow.close_code, slow.close_detail) == ("relay_queue_full", 1013, f"inbound queue full ({slow.q.maxsize} frames)")
    gate.set()
    for _ in range(100):
        if [b for b in ws.sent if b[0] == rl.CLOSE and b[1:17] == bad]:
            break
        await asyncio.sleep(0.01)
    closes = [b for b in ws.sent if b[0] == rl.CLOSE and b[1:17] == bad]
    assert len(closes) == 1 and closes[0][17:19] == (1013).to_bytes(2, "big")
    await slow.close(1013, source="relay_queue_full")  # 重复清理/关闭不再发
    await asyncio.sleep(0.01)
    assert len([b for b in ws.sent if b[0] == rl.CLOSE and b[1:17] == bad]) == 1


async def test_queue_full_notify_dropped_after_host_reconnect(tmp_path, monkeypatch):
    cid = b"s" * 16
    _no_spawn(monkeypatch)
    link = rl.RelayLink(_gw(tmp_path))
    old_ws, new_ws = FakeWS(), FakeWS()
    link.ws = old_ws
    _open(link, old_ws, cid)
    await link._loop(old_ws)
    slow = link.conns[cid]
    for _ in range(slow.q.maxsize):
        slow.q.put_nowait(b"x")
    await link._lock.acquire()
    old_ws.frames = [bytes([rl.DATA]) + cid + b"overflow"]
    await link._loop(old_ws)
    await asyncio.sleep(0)  # 通知任务已发起但卡在共享锁
    link.ws = new_ws
    link._lock.release()
    await asyncio.sleep(0.02)
    assert not old_ws.sent and not new_ws.sent


async def test_queue_full_notify_dropped_after_cid_takeover(tmp_path, monkeypatch):
    cid = b"t" * 16
    _no_spawn(monkeypatch)
    link = rl.RelayLink(_gw(tmp_path))
    ws = FakeWS()
    link.ws = ws
    _open(link, ws, cid)
    await link._loop(ws)
    slow = link.conns[cid]
    for _ in range(slow.q.maxsize):
        slow.q.put_nowait(b"x")
    await link._lock.acquire()
    ws.frames = [bytes([rl.DATA]) + cid + b"overflow"]
    await link._loop(ws)
    await asyncio.sleep(0)
    replacement = rl._Virtual(link, cid)
    link.conns[cid] = replacement
    link._lock.release()
    await asyncio.sleep(0.02)
    assert not ws.sent
    assert not replacement.closed and link.conns.get(cid) is replacement


async def test_local_close_wakes_recv_before_blocked_remote_notify_and_sends_once(tmp_path, monkeypatch):
    cid = b"f" * 16
    gate = asyncio.Event()
    link, ws, v = await _open_one(tmp_path, monkeypatch, cid, block_send=gate)
    waiter = asyncio.create_task(v.recv())
    await asyncio.sleep(0)
    assert not waiter.done()
    closing = asyncio.create_task(v.close(1013, source="gateway_write_failure", detail="send timeout"))
    await asyncio.wait_for(ws.send_started.wait(), 1)
    assert v.closed and v.closed_at is not None
    assert (v.close_source, v.close_code, v.close_detail) == ("gateway_write_failure", 1013, "send timeout")
    assert await asyncio.wait_for(waiter, 1) is None  # 远端 CLOSE 发送还阻塞着，本地读协程已经退出
    assert not closing.done()
    await v.close(1013, source="cleanup")  # 重复入口：不覆盖首个原因，也不重发
    gate.set()
    await asyncio.wait_for(closing, 1)
    assert len([b for b in ws.sent if b[0] == rl.CLOSE]) == 1
    assert ws.sent[0][1:17] == cid and ws.sent[0][17:19] == (1013).to_bytes(2, "big")


async def test_first_reason_wins_and_stale_virtual_cannot_remove_replacement(tmp_path, monkeypatch):
    cid = b"g" * 16
    link, ws, v = await _open_one(tmp_path, monkeypatch, cid)
    await v.close(1013, source="gateway_write_failure", detail="send timeout")
    assert (v.close_source, v.close_code) == ("gateway_write_failure", 1013)
    v.note_close("worker_close", code=1000, detail="late")
    v.terminate("worker_close", 1000, "late")
    await v.close(1000, source="cleanup")
    assert (v.close_source, v.close_code, v.close_detail) == ("gateway_write_failure", 1013, "send timeout")
    assert len([b for b in ws.sent if b[0] == rl.CLOSE]) == 1
    assert ws.sent[0][17:19] == (1013).to_bytes(2, "big")

    # 同 cid 被新虚连接登记后，旧对象终止只移除自己，不误删新对象
    new = rl._Virtual(link, cid)
    link.conns[cid] = new
    old = rl._Virtual(link, cid)
    old.terminate("worker_close", 1000)
    assert link.conns.get(cid) is new and not new.closed


async def test_note_close_records_noise_error_then_close_supplies_code_once(tmp_path, monkeypatch):
    cid = b"h" * 16
    link, ws, v = await _open_one(tmp_path, monkeypatch, cid)
    assert v.note_close("noise_error", detail="handshake: NoiseError('short message')") is True
    assert v.note_close("core_close", code=4400) is False
    assert v.close_source == "noise_error" and not v.closed
    assert v.why() == (None, "noise_error: handshake: NoiseError('short message')")
    await v.close(4400)
    assert (v.close_source, v.close_code) == ("noise_error", 4400)
    assert len([b for b in ws.sent if b[0] == rl.CLOSE]) == 1
    assert ws.sent[0][17:19] == (4400).to_bytes(2, "big")


async def test_send_after_close_raises_and_late_send_cannot_pass_lock(tmp_path, monkeypatch):
    cid = b"i" * 16
    link, ws, v = await _open_one(tmp_path, monkeypatch, cid)
    await link._lock.acquire()
    late = asyncio.create_task(v.send(b"late"))
    await asyncio.sleep(0)
    v.terminate("core_close", detail="local close")
    link._lock.release()
    with pytest.raises(ConnectionError):
        await asyncio.wait_for(late, 1)
    assert ws.sent == []  # 关闭后没有 DATA 穿过发送锁写出去
    with pytest.raises(ConnectionError):
        await v.send(b"more")


async def test_send_logs_lock_wait_and_write_duration(tmp_path, monkeypatch, caplog):
    cid = b"j" * 16
    monkeypatch.setattr(rl, "SLOW_SEND_S", 0.0)
    link, ws, v = await _open_one(tmp_path, monkeypatch, cid)
    with caplog.at_level(logging.INFO, logger="pam.relay"):
        await v.send(b"payload")
    assert "中继发送慢" in caplog.text and "等锁" in caplog.text and "写出" in caplog.text
    assert ws.sent and ws.sent[-1][:17] == bytes([rl.DATA]) + cid and ws.sent[-1][17:] == b"payload"


async def test_gateway_write_failure_marks_virtual_and_wakes_reader(tmp_path):
    cid = b"k" * 16
    _no_spawn_ctx = pytest.MonkeyPatch()
    _no_spawn_ctx.setattr(rl.bg, "spawn", lambda coro, **kw: coro.close() or None)
    try:
        link = rl.RelayLink(_gw(tmp_path))
        ws = FakeWS()
        link.ws = ws
        _open(link, ws, cid)
        await link._loop(ws)
        v = link.conns[cid]
    finally:
        _no_spawn_ctx.undo()
    # 恢复真实 bg.spawn，走 Gateway Conn._drop_conn → _close_quiet → NoiseSender.close → _Virtual.close
    sender = NoiseSender(NoiseChannel(v, Cipher(), Cipher(), b""))
    conn = Conn(MagicMock(), sender, {"node_id": "n"})
    waiter = asyncio.create_task(v.recv())
    await asyncio.sleep(0)
    conn._drop_conn("send timeout")
    for _ in range(100):
        if v.closed:
            break
        await asyncio.sleep(0.01)
    assert v.closed and await asyncio.wait_for(waiter, 1) is None
    assert (v.close_source, v.close_code, v.close_detail) == ("gateway_write_failure", 1013, "send timeout")
    closes = [b for b in ws.sent if b[0] == rl.CLOSE]
    assert len(closes) == 1 and closes[0][17:19] == (1013).to_bytes(2, "big")
    conn._drop_conn("write failed")  # 重复失败不覆盖首个原因
    assert (v.close_source, v.close_code) == ("gateway_write_failure", 1013)


async def test_noise_handshake_failure_records_noise_error_and_why(tmp_path, monkeypatch, caplog):
    cid = b"l" * 16
    link, ws, v = await _open_one(tmp_path, monkeypatch, cid)
    v.q.put_nowait(b"x")  # 不足 32 字节的 Noise msg1
    gw = SimpleNamespace(
        app=SimpleNamespace(keys=SimpleNamespace(noise_priv=b"\x01" * 32)),
        noise_info=lambda: {"v": 1, "core_id": "c", "host_id": "h"},
    )
    with caplog.at_level(logging.INFO, logger="pam.entry.gateway"):
        await Gateway.noise_session(gw, v, "relay", True, "relay", v.why)
    assert v.closed
    assert (v.close_source, v.close_code) == ("noise_error", 4400)
    assert v.close_detail and "handshake" in v.close_detail
    assert v.why()[0] == 4400 and "noise_error" in v.why()[1]
    assert [b[17:19] for b in ws.sent if b[0] == rl.CLOSE] == [(4400).to_bytes(2, "big")]
    assert "握手失败" in caplog.text and "noise_error" in caplog.text


async def test_noise_decrypt_failure_notes_source_and_passes_why_to_session(tmp_path, monkeypatch, caplog):
    from test_noise import client as noise_client

    cid = b"m" * 16
    _no_spawn(monkeypatch)
    srv_s, cli_s = bytes(range(32)), bytes(range(1, 33))
    link = rl.RelayLink(_gw(tmp_path))
    v = rl._Virtual(link, cid)
    link.conns[cid] = v
    client_q: asyncio.Queue[bytes] = asyncio.Queue()

    class ClientSide:
        closed = False

        async def recv(self):
            return await client_q.get()

        async def send(self, b):
            v.q.put_nowait(bytes(b))

        async def close(self, code=1000):
            pass

    ws = FakeWS(on_data=client_q.put_nowait, cid=cid)
    link.ws = ws
    seen: dict = {}

    async def fake_session(_ws, _hello, frames, _peer, _public, _via, why=lambda: (None, None), **kw):
        seen["session_why"] = why
        async for _ in frames:
            pass
        seen["why_after"] = why()

    gw = SimpleNamespace(
        app=SimpleNamespace(keys=SimpleNamespace(noise_priv=srv_s)),
        noise_info=lambda: {"v": 1, "core_id": "c", "host_id": "h"},
        session=fake_session,
    )
    server = asyncio.create_task(Gateway.noise_session(gw, v, "relay", True, "relay", v.why))
    channel, _ = await noise_client(ClientSide(), cli_s, {"type": "hello", "x": 1}, pin=__import__("pam.identity.noise", fromlist=["pub_bytes"]).pub_bytes(srv_s))
    ct = channel.tx.encrypt(b"", b"\x01hi")
    await ClientSide().send(ct[:-1] + bytes([ct[-1] ^ 1]))  # 改一位 → 服务端解密失败
    with caplog.at_level(logging.INFO, logger="pam.entry.gateway"):
        await asyncio.wait_for(server, 3)
    assert seen["why_after"] == (None, "noise_error: decrypt: NoiseError('decrypt failed')")
    assert not v.closed
    await v.close(1000, source="cleanup")  # _serve finally 的清理：保持首个 noise_error，补发一次 1000
    assert (v.close_source, v.close_code) == ("noise_error", 1000)
    assert [b[17:19] for b in ws.sent if b[0] == rl.CLOSE] == [(1000).to_bytes(2, "big")]
    assert "解密失败" in caplog.text and "noise_error" in caplog.text


async def test_host_disconnect_marks_each_virtual_host_down_without_fake_close(tmp_path):
    cid1, cid2 = b"n" * 16, b"o" * 16
    close_host = asyncio.Event()

    async def host(req):
        ws = web.WebSocketResponse()
        await ws.prepare(req)
        await ws.send_bytes(bytes([rl.OPEN]) + cid1 + b'{"ip":"1.1.1.1"}')
        await ws.send_bytes(bytes([rl.OPEN]) + cid2 + b'{"kind":"bulk"}')
        await close_host.wait()
        await ws.close(code=1011)
        return ws

    app = web.Application()
    app.router.add_get("/host/{hid}", host)
    srv = TestServer(app)
    await srv.start_server()
    gw = _gw(tmp_path)
    gw.app.cfg.relay_url = str(srv.make_url("")).rstrip("/")
    seen: dict = {}

    async def noise_session(v, ip, public, via, why=lambda: (None, None)):
        seen[v.cid] = v
        await v.recv()
        seen[("why", v.cid)] = why()

    gw.noise_session = noise_session
    link = rl.RelayLink(gw)
    sent: list[tuple[int, bytes]] = []
    real_send = link.send

    async def recording_send(kind, cid, payload, *, alive=None):
        sent.append((kind, cid))
        await real_send(kind, cid, payload, alive=alive)

    link.send = recording_send
    session = aiohttp.ClientSession()
    stop = asyncio.Event()
    st = {"delay": 1.0, "idx": 0, "fails": 0}
    beat = asyncio.create_task(link._beat(stop, [None], {None: session}, st))
    try:
        for _ in range(200):
            if cid1 in seen and cid2 in seen:
                break
            await asyncio.sleep(0.02)
        assert cid1 in seen and cid2 in seen
        close_host.set()
        await asyncio.wait_for(beat, 5)
        for cid in (cid1, cid2):
            v = seen[cid]
            assert v.closed and v.close_source == "host_down"
            assert v.close_code is None  # 不伪造每个客户端收到同一个 Worker CLOSE
            assert v.close_detail and "host" in v.close_detail and "1011" in v.close_detail
            assert await asyncio.wait_for(v.recv(), 1) is None
            assert seen[("why", cid)][0] is None and "host_down" in seen[("why", cid)][1]
        assert not any(kind == rl.CLOSE for kind, _ in sent)
        assert not link.conns
    finally:
        if not beat.done():
            beat.cancel()
            await asyncio.gather(beat, return_exceptions=True)
        await session.close()
        await srv.close()


async def test_serve_passes_why_and_cleanup_keeps_first_reason(tmp_path):
    gw = _gw(tmp_path)
    calls: list = []

    async def noise_session(v, ip, public, via, why=lambda: (None, None)):
        calls.append((ip, public, via, why))

    gw.noise_session = noise_session
    link = rl.RelayLink(gw)
    cid = b"p" * 16
    ws = FakeWS()
    link.ws = ws
    v = rl._Virtual(link, cid)
    link.conns[cid] = v
    await link._serve(v, "1.2.3.4")
    assert calls[0][:3] == ("1.2.3.4", True, "relay") and callable(calls[0][3])
    assert (v.close_source, v.close_code) == ("cleanup", 1000)
    assert len(ws.sent) == 1 and ws.sent[0][0] == rl.CLOSE and ws.sent[0][17:19] == (1000).to_bytes(2, "big")

    async def noise_session_closes(v, ip, public, via, why=lambda: (None, None)):
        await v.close(4401, source="core_close", detail="auth failed")

    gw.noise_session = noise_session_closes
    v2 = rl._Virtual(link, cid)
    link.conns[cid] = v2
    await link._serve(v2, "1.2.3.4")
    assert (v2.close_source, v2.close_code, v2.close_detail) == ("core_close", 4401, "auth failed")
    assert [b[17:19] for b in ws.sent if b[0] == rl.CLOSE] == [(1000).to_bytes(2, "big"), (4401).to_bytes(2, "big")]


def test_parse_close_payload_accepts_only_two_bytes():
    assert rl.parse_close_payload(b"\x03\xe8") == (1000, None)
    assert rl.parse_close_payload(b"\x03\xee") == (1006, None)
    code, detail = rl.parse_close_payload(b"")
    assert code is None and "missing" in detail
    code, detail = rl.parse_close_payload(b"\x03")
    assert code is None and "malformed" in detail
    code, detail = rl.parse_close_payload(b"\x03\xe8\x00")
    assert code is None and "malformed" in detail
