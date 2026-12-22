"""中继虚拟连接积压满了：只断这一条，整条中继照常转发（以前 QueueFull 冒出 _loop，所有经中继的连接一起断）。"""
import asyncio
from unittest.mock import MagicMock

import aiohttp
import pytest

import pam.mesh.relay_link as rl
from pam.mesh.relay_link import CLOSE, DATA, OPEN, RelayLink


class FakeWS:
    def __init__(self, frames):
        self.frames, self.sent, self.closed = frames, [], False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.frames:
            raise StopAsyncIteration
        m = MagicMock(); m.type = aiohttp.WSMsgType.BINARY; m.data = self.frames.pop(0)
        return m

    async def send_bytes(self, b):
        self.sent.append(b)


def _no_serve(monkeypatch):
    def spawn(coro, *, name="", **kw):
        if name == "relay.serve":
            coro.close()
            return None
        return asyncio.ensure_future(coro)

    monkeypatch.setattr(rl.bg, "spawn", spawn)


@pytest.mark.asyncio
async def test_full_backlog_closes_only_that_connection(tmp_path, monkeypatch):
    _no_serve(monkeypatch)  # 只驱动 _loop，不真的起会话任务；真正的 CLOSE 通知任务照常运行
    tok = tmp_path / "t"; tok.write_text("x")
    gw = MagicMock()
    gw.app.cfg.relay_url = "https://relay.example.com"; gw.app.cfg.relay_token_file = str(tok); gw.app.keys.host_id = "h"
    link = RelayLink(gw)
    slow, ok = b"a" * 16, b"b" * 16
    frames = [bytes([OPEN]) + slow + b"{}", bytes([OPEN]) + ok + b"{}"]
    frames += [bytes([DATA]) + slow + b"x"] * 300  # 超过 maxsize=256
    frames += [bytes([DATA]) + ok + b"hello"]
    ws = FakeWS(frames); link.ws = ws
    await link._loop(ws)  # 以前这里抛 QueueFull
    for _ in range(100):
        if any(b[0] == CLOSE and b[1:17] == slow for b in ws.sent):
            break
        await asyncio.sleep(0.01)  # CLOSE 通知由受管理异步任务写出
    assert slow not in link.conns
    assert any(b[0] == CLOSE and b[1:17] == slow for b in ws.sent)
    v = link.conns[ok]
    assert await asyncio.wait_for(v.recv(), 1) == b"hello"


@pytest.mark.asyncio
async def test_relay_close_on_full_queue(tmp_path, monkeypatch):
    """G03-F1：队列刚好满时收到 CLOSE，以前 put_nowait(None) 抛 QueueFull、整条中继断；现在走 _Virtual.abort()，只结束这一条。"""
    _no_serve(monkeypatch)
    tok = tmp_path / "t"; tok.write_text("x")
    gw = MagicMock()
    gw.app.cfg.relay_url = "https://relay.example.com"; gw.app.cfg.relay_token_file = str(tok); gw.app.keys.host_id = "h"
    link = RelayLink(gw)
    full, other = b"c" * 16, b"d" * 16
    ws = FakeWS([bytes([OPEN]) + full + b"{}", bytes([OPEN]) + other + b"{}"]); link.ws = ws
    await link._loop(ws)
    stuck = link.conns[full]
    while not stuck.q.full():
        stuck.q.put_nowait(b"x")
    ws.frames = [bytes([CLOSE]) + full + b"\x03\xe8", bytes([DATA]) + other + b"still"]
    await link._loop(ws)  # 以前这里抛 QueueFull
    assert full not in link.conns and stuck.closed
    assert await asyncio.wait_for(stuck.recv(), 1) is None
    assert await asyncio.wait_for(link.conns[other].recv(), 1) == b"still"
