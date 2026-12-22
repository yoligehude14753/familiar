"""N2/P0-02：真实 Core Gateway.noise_session 集成 — ping probe_id 回显、中继 Android 8 KiB 文本分块、其他通道策略不变。"""
from __future__ import annotations

import asyncio
import json

import pytest

from conftest import gw_tasks
from pam.entry.gateway import Gateway
from pam.identity.noise import CHUNK, RELAY_ANDROID_TEXT_CHUNK, pub_bytes
from test_noise import client as noise_client


class RecordingTransport:
    """测试传输适配器：只记录发送的密文块长度并模拟下行延迟，不改加密和重组。"""

    def __init__(self, *, delay: float = 0.0):
        self.q: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.peer: "RecordingTransport | None" = None
        self.recorded: list[int] = []
        self.delay = delay
        self.closed = False

    async def recv(self) -> bytes | None:
        item = await self.q.get()
        if item is None:
            self.closed = True
            return None
        return item

    async def send(self, b: bytes) -> None:
        if self.closed:
            raise ConnectionError("closed")
        self.recorded.append(len(b))
        if self.delay:
            await asyncio.sleep(self.delay)
        assert self.peer is not None
        await self.peer.q.put(bytes(b))

    async def close(self, code: int = 1000) -> None:
        self.closed = True
        assert self.peer is not None
        await self.peer.q.put(None)


@pytest.fixture
async def gateway(app):
    gw = Gateway(app)
    yield gw
    for t in list(gw_tasks()):
        t.cancel()
    await asyncio.gather(*gw_tasks(), return_exceptions=True)


async def _open_noise(gateway, app, *, node_id: str, platform: str, hello_platform: str, via: str, peer: str, public: bool, delay: float = 0.0):
    login = app.auth.login(node_id, platform)
    srv, cli = RecordingTransport(delay=delay), RecordingTransport()
    srv.peer, cli.peer = cli, srv
    task = asyncio.create_task(gateway.noise_session(srv, peer, public, via))
    hello = {"type": "hello", "stream_modes": ["v2"], "access_token": login["access_token"],
             "node_id": node_id, "platform": hello_platform, "last_seq": 0}
    ch, _info = await noise_client(cli, bytes(range(1, 33)), hello, pin=pub_bytes(app.keys.noise_priv))
    while True:
        kind, raw = await asyncio.wait_for(ch.recv(), 5)
        assert kind == "text"
        frame = json.loads(raw)
        if frame.get("type") == "error":
            raise AssertionError(f"hello failed: {frame}")
        if frame.get("type") == "hello_ok":
            return srv, cli, ch, task


async def _round_trip(ch, payload: dict) -> dict:
    await ch.send_text(json.dumps(payload))
    kind, raw = await asyncio.wait_for(ch.recv(), 5)
    assert kind == "text"
    return json.loads(raw)


@pytest.mark.parametrize(
    "via, peer, public, login_platform, hello_platform, node_id, expect_small",
    [
        ("relay", "203.0.113.5", True, "android", "android", "phone-relay", True),
        ("lan", "127.0.0.1", False, "android", "android", "phone-direct", False),
        ("relay", "203.0.113.5", True, "macos", "macos", "mac-relay", False),
        ("relay", "203.0.113.5", True, "macos", "android", "mac-hello-android", False),
    ],
)
async def test_real_noise_ping_and_history_chunking(app, gateway, via, peer, public, login_platform, hello_platform, node_id, expect_small):
    # 约 56 KiB 真实聊天历史响应（7 条约 8 KiB 的消息，实际序列化后约 58 KiB）
    sid = app.session_store.main_session_id()
    seeded = []
    for i in range(7):
        text = f"history-{i:02d}-" + "x" * (8 * 1024 - len(f"history-{i:02d}-"))
        seeded.append(text)
        app.session_store.add_message(sid, "user" if i % 2 == 0 else "assistant", text)

    srv, cli, ch, task = await _open_noise(gateway, app, node_id=node_id, platform=login_platform, hello_platform=hello_platform,
                                           via=via, peer=peer, public=public, delay=0.002 if expect_small else 0.0)
    try:
        # 普通 ping、合法编号 ping、无效编号：都正常应答且不关连接
        assert await _round_trip(ch, {"type": "ping"}) == {"type": "pong"}
        assert await _round_trip(ch, {"type": "ping", "probe_id": 42}) == {"type": "pong", "probe_id": 42}
        assert await _round_trip(ch, {"type": "ping", "probe_id": 9_007_199_254_740_991}) == {"type": "pong", "probe_id": 9_007_199_254_740_991}
        for bad in (0, -3, 9_007_199_254_740_992, "7", True, 1.5, None):
            assert await _round_trip(ch, {"type": "ping", "probe_id": bad}) == {"type": "pong"}

        srv.recorded.clear()
        await ch.send_text(json.dumps({"type": "req", "id": "hist-1", "method": "chat.history",
                                       "params": {"session_id": sid, "limit": 100}}))
        kind, raw = await asyncio.wait_for(ch.recv(), 5)
        assert kind == "text"
        frame = json.loads(raw)
        assert frame["ok"] and frame["id"] == "hist-1"
        assert [m["text"] for m in frame["result"]["messages"] if m.get("role") in ("user", "assistant")] == seeded
        wire_len = len(raw.encode("utf-8"))
        # 响应里的消息正文已接近 56 KiB（精确序列化含字段名和元数据，按 56 KiB 量级校验）
        assert 56 * 1024 <= wire_len <= 62 * 1024

        lengths = list(srv.recorded)  # 密文块长度 = 分块正文 + 1 字节标志 + 16 字节 GCM tag
        assert sum(length - 17 for length in lengths) == wire_len
        if expect_small:
            assert RELAY_ANDROID_TEXT_CHUNK == 8 * 1024
            chunks = (wire_len + 8 * 1024 - 1) // (8 * 1024)
            assert len(lengths) == chunks > 1
            assert all(length == 8 * 1024 + 17 for length in lengths[:-1])
            assert lengths[-1] == wire_len - 8 * 1024 * (chunks - 1) + 17
        else:
            # 直连 Android 与中继 macOS 不启用 8 KiB 粒度：默认 CHUNK 下整段 56 KiB 响应是一块
            assert CHUNK > 56 * 1024
            assert lengths == [wire_len + 17] and lengths[0] > 8 * 1024 + 17
    finally:
        await ch.close()
        await asyncio.wait_for(task, 5)
