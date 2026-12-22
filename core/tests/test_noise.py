# Noise_XX_25519_AESGCM_SHA256：对官方测试向量（cacophony，tests/data/noise_xx_aesgcm_sha256.json）逐条比对密文与握手哈希；
# 帧通道的分块 / 二进制 / 篡改检测；server_accept 走一遍完整握手。web / Android / macOS 的实现用同一份向量。
import asyncio
import json
from pathlib import Path

import pytest

from pam.identity.noise import CHUNK, RELAY_ANDROID_TEXT_CHUNK, Handshake, NoiseChannel, NoiseError, pub_bytes, server_accept

VEC = json.loads((Path(__file__).parent / "data" / "noise_xx_aesgcm_sha256.json").read_text())


def test_official_vector():
    v = VEC[0]
    h = bytes.fromhex
    i = Handshake(True, h(v["init_static"]), h(v["init_prologue"]), h(v["init_ephemeral"]))
    r = Handshake(False, h(v["resp_static"]), h(v["resp_prologue"]), h(v["resp_ephemeral"]))
    send = recv = None
    for n, m in enumerate(v["messages"]):
        payload, want = h(m["payload"]), h(m["ciphertext"])
        if n < 3:
            a, b = (i, r) if n % 2 == 0 else (r, i)
            ct = a.write(payload)
            assert ct == want, f"msg{n + 1}"
            assert b.read(ct) == payload
            if n == 2:
                assert i.h.hex() == v["handshake_hash"] and r.h == i.h
                (it, ir), (rt, rr) = i.split(), r.split()
        else:
            tx, rx = (it, rr) if n % 2 == 0 else (rt, ir)
            ct = tx.encrypt(b"", payload)
            assert ct == want, f"transport {n}"
            assert rx.decrypt(b"", ct) == payload


class Pipe:
    def __init__(self):
        self.q: asyncio.Queue = asyncio.Queue()
        self.peer: "Pipe" = None  # type: ignore[assignment]

    async def recv(self):
        return await self.q.get()

    async def send(self, b):
        await self.peer.q.put(b)

    async def close(self, code=1000):
        await self.peer.q.put(None)


def pair():
    a, b = Pipe(), Pipe()
    a.peer, b.peer = b, a
    return a, b


async def client(t, s, hello, pin=None):
    hs = Handshake(True, s)
    await t.send(hs.write())
    info = json.loads(hs.read(await t.recv()))
    if pin is not None and hs.rs != pin:
        raise NoiseError("pin mismatch")
    await t.send(hs.write(json.dumps(hello).encode()))
    tx, rx = hs.split()
    return NoiseChannel(t, tx, rx, hs.rs), info


async def test_handshake_and_frames():
    srv_s, cli_s = bytes(range(32)), bytes(range(1, 33))
    a, b = pair()
    srv = asyncio.create_task(server_accept(b, srv_s, {"v": 1, "core_id": "heyi"}, lambda c: asyncio.wait_for(c, 5)))
    ch, info = await client(a, cli_s, {"type": "hello", "stream_modes": ["v2"], "access_token": "pat_x"}, pin=pub_bytes(srv_s))
    sch, hello = await srv
    assert info == {"v": 1, "core_id": "heyi"} and hello["access_token"] == "pat_x" and sch.remote_static == pub_bytes(cli_s)
    big = "汉" * (CHUNK * 2)  # 拆成多块
    await ch.send_text(big)
    assert await sch.recv() == ("text", big)
    await sch.send_bytes(b"\x01\x02")
    assert await ch.recv() == ("binary", b"\x01\x02")
    await sch.send_text("")
    assert await ch.recv() == ("text", "")


async def test_pin_mismatch_and_tamper():
    a, b = pair()
    srv = asyncio.create_task(server_accept(b, bytes(range(32)), {}, lambda c: asyncio.wait_for(c, 5)))
    with pytest.raises(NoiseError):
        await client(a, bytes(range(1, 33)), {}, pin=b"\x00" * 32)  # 公钥不对：不发 msg3，令牌不出去
    srv.cancel()
    a, b = pair()
    srv = asyncio.create_task(server_accept(b, bytes(range(32)), {}, lambda c: asyncio.wait_for(c, 5)))
    ch, _ = await client(a, bytes(range(1, 33)), {})
    sch, _ = await srv
    ct = ch.tx.encrypt(b"", b"\x01hi")
    await b.q.put(ct[:-1] + bytes([ct[-1] ^ 1]))  # 改一位
    with pytest.raises(NoiseError):
        await sch.recv()


class LockedPipe(Pipe):
    """发送要先排一把共享锁（同中继 RelayLink._lock）：锁被别人占着时 send 卡在排队上。"""

    def __init__(self, gate: asyncio.Lock):
        super().__init__()
        self.gate = gate

    async def send(self, b):
        async with self.gate:
            await self.peer.q.put(b)


async def test_cancel_while_relay_locked_keeps_nonce_in_sync():
    """r2 S05-F1：send_stream 在排中继锁时被取消（RESET / idle_timeout），以前密文没发出、nonce 已烧，之后每块都解密失败。
    现在这一帧照样发完再把取消抛给调用方，对端收到的块序号连续。"""
    srv_s, cli_s = bytes(range(32)), bytes(range(1, 33))
    a, b = pair()
    srv = asyncio.create_task(server_accept(b, srv_s, {}, lambda c: asyncio.wait_for(c, 5)))
    ch, _ = await client(a, cli_s, {})
    sch, _ = await srv
    gate = asyncio.Lock()
    locked = LockedPipe(gate)
    locked.peer = a  # 服务端发出的块进客户端那一头的队列
    sch.t = locked
    await gate.acquire()  # 中继锁被别的虚拟连接占着
    sending = asyncio.create_task(sch.send_stream(b"first"))
    await asyncio.sleep(0.01)
    sending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await sending
    gate.release()
    await sch.send_stream(b"second")
    await sch.send_text("after")
    assert await asyncio.wait_for(ch.recv(), 1) == ("stream", b"first")
    assert await asyncio.wait_for(ch.recv(), 1) == ("stream", b"second")
    assert await asyncio.wait_for(ch.recv(), 1) == ("text", "after")


class RecordingPipe(Pipe):
    def __init__(self):
        super().__init__()
        self.sent_lengths: list[int] = []

    async def send(self, b):
        self.sent_lengths.append(len(b))
        await super().send(b)


async def test_text_chunk_size_splits_only_text_frames():
    assert RELAY_ANDROID_TEXT_CHUNK == 8 * 1024
    srv_s, cli_s = bytes(range(32)), bytes(range(1, 33))
    a, b = Pipe(), RecordingPipe()
    a.peer, b.peer = b, a
    srv = asyncio.create_task(server_accept(b, srv_s, {}, lambda c: asyncio.wait_for(c, 5)))
    ch, _ = await client(a, cli_s, {})
    sch, _ = await srv
    assert sch.text_chunk_size == CHUNK  # 每通道默认仍按通用 CHUNK
    b.sent_lengths.clear()
    sch.text_chunk_size = 100
    await sch.send_text("x" * 250)
    assert b.sent_lengths == [117, 117, 67]  # 100/100/50 + 标志 1 字节 + GCM tag 16 字节
    assert await asyncio.wait_for(ch.recv(), 1) == ("text", "x" * 250)
    b.sent_lengths.clear()
    await sch.send_bytes(b"y" * 250)
    assert b.sent_lengths == [1 + 250 + 16]  # binary 不受 text_chunk_size 影响
    assert await asyncio.wait_for(ch.recv(), 1) == ("binary", b"y" * 250)
    b.sent_lengths.clear()
    await sch.send_text("")
    assert b.sent_lengths == [1 + 16]  # 空帧仍带末块标志
    assert await asyncio.wait_for(ch.recv(), 1) == ("text", "")
