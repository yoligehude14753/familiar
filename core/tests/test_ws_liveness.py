# 网关 WS 存活判定（ws_liveness.py）：手机 / Mac 被系统挂起时回不了 PONG——连接不关、记成睡眠、醒了接着用；其余端照旧关。
# 前半是 Liveness 本身（假时钟，不等真实时间），后半走真网关（心跳调到 0.2 s，客户端关掉自动回 PONG 来模拟被冻结的进程）。
# 怎么跑：cd core && uv run pytest -q tests/test_ws_liveness.py
import asyncio
import json
import logging
import time

import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from pam.entry import status_rpc
from pam.entry.gateway import Gateway
from pam.mesh.ws_liveness import Liveness
from conftest import TEST_LOCAL_TOKEN, gw_tasks


class Clock:
    """假时钟：sleep 只拨表、让出一次事件循环。"""

    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, d: float) -> None:
        self.now += d
        await asyncio.sleep(0)


class Peer:
    """假对端：记 PING 次数；answer=True 时每次 PING 都回音。"""

    def __init__(self, answer=False):
        self.pings, self.aborted, self.answer, self.live = 0, False, answer, None
        self.events: list = []

    async def ping(self) -> None:
        self.pings += 1
        if self.answer:
            self.live.rx()

    def abort(self) -> None:
        self.aborted = True


def make(platform: str, answer=False, sleep_max=1800.0):
    clock, peer = Clock(), Peer(answer)
    live = Liveness(peer.ping, peer.abort, 20, 10, sleep_max, clock=clock, sleep=clock.sleep)
    peer.live = live
    live.bind(platform, lambda: peer.events.append("sleep"), lambda slept: peer.events.append(("wake", round(slept))))
    return clock, peer, live


async def spin(pred, turns=20000):
    for _ in range(turns):
        if pred():
            return
        await asyncio.sleep(0)
    raise AssertionError("条件一直没成立")


async def test_answering_peer_stays_awake():
    clock, peer, live = make("android", answer=True)
    task = asyncio.create_task(live.run())
    await spin(lambda: peer.pings >= 5)
    task.cancel()
    assert not peer.aborted and not live.asleep and peer.events == []
    assert clock.now - 1000 >= 5 * 20  # 空闲满 20 s 才发一次，不是连着发


async def test_web_without_pong_is_dropped_after_timeout():
    clock, peer, live = make("web")
    await asyncio.wait_for(live.run(), 5)
    assert peer.aborted and peer.pings == 1 and peer.events == []
    assert clock.now - 1000 == 30  # 空闲 20 s + 等回音 10 s
    assert isinstance(live.reason, asyncio.TimeoutError) and "No PONG" in str(live.reason)


async def test_phone_without_pong_sleeps_and_wakes_on_any_frame():
    clock, peer, live = make("android")
    task = asyncio.create_task(live.run())
    await spin(lambda: peer.pings >= 4)
    assert live.asleep and not peer.aborted
    assert peer.events == ["sleep"]  # 只报一次，不是每次没回音都报
    live.rx()  # 进程解冻：发来任何一帧
    assert not live.asleep and peer.events[1][0] == "wake" and peer.events[1][1] >= 20
    n = peer.pings
    peer.answer = True
    await spin(lambda: peer.pings >= n + 2)
    task.cancel()
    assert not peer.aborted and len(peer.events) == 2


async def test_phone_asleep_too_long_is_dropped():
    clock, peer, live = make("android", sleep_max=120)
    await asyncio.wait_for(live.run(), 5)
    assert peer.aborted and peer.events == ["sleep"]
    assert 120 <= clock.now - 1000 <= 150
    assert "asleep" in str(live.reason)


async def test_sleep_disabled_drops_phone_like_web():
    clock, peer, live = make("android", sleep_max=0)
    await asyncio.wait_for(live.run(), 5)
    assert peer.aborted and peer.events == [] and "No PONG" in str(live.reason)


async def test_ping_stuck_in_send_buffer_counts_as_no_answer():
    """对端不读、发送缓冲满了：ping 自己就卡住。限时后按没回音算，不会一直卡着不判。"""
    aborted = []

    async def stuck_ping():
        await asyncio.sleep(3600)

    live = Liveness(stuck_ping, lambda: aborted.append(1), 0.05, 0.05, 0)
    live.bind("web", lambda: None, lambda s: None)
    await asyncio.wait_for(live.run(), 5)
    assert aborted == [1]


# ---------- 走真网关 ----------
@pytest.fixture
async def client(app):
    gw = Gateway(app, None)
    status_rpc.prime_relay(gw.app)  # 不去探模型服务（同 test_robustness.py）
    c = TestClient(TestServer(gw.make_app()))
    await c.start_server()
    c.gw = gw
    yield c
    for t in list(gw_tasks()):
        t.cancel()
    await c.close()


class Frozen:
    """关掉自动回 PONG 的客户端：读得到帧，但不回协议级 PONG，等同进程被冻结。thaw 之后恢复回音。"""

    def __init__(self, ws):
        self.ws, self.frames, self.frozen, self.closed = ws, [], True, False
        self.task = asyncio.create_task(self._read())

    async def _read(self):
        while True:
            m = await self.ws.receive()
            if m.type == WSMsgType.PING:
                if not self.frozen:
                    await self.ws.pong(m.data)
            elif m.type == WSMsgType.TEXT:
                self.frames.append(json.loads(m.data))
            elif m.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR):
                self.closed = True
                return

    async def send(self, frame):
        await self.ws.send_str(json.dumps(frame))


async def until(pred, what: str, cap_s: float = 30.0):
    end = time.monotonic() + cap_s
    while not (v := pred()):
        assert time.monotonic() < end, f"[{what}] {cap_s:.0f}s 内没等到"
        await asyncio.sleep(0.02)
    return v


async def join(client, app, node_id: str, platform: str) -> tuple[Frozen, object]:
    tok = app.auth.login(node_id, platform, node_id)["access_token"]
    w = Frozen(await client.ws_connect("/v1/ws", autoping=False))
    await w.send({"type": "hello", "stream_modes": ["v2"], "access_token": tok, "node_id": node_id, "platform": platform, "last_seq": 0})
    await until(lambda: any(f.get("type") == "hello_ok" for f in w.frames), "hello_ok")
    conn = next(c for c in client.gw.conns if c.who.get("node_id") == node_id and not c.asleep)
    return w, conn


async def register(w: Frozen, node_id: str, platform: str):
    await w.send({"type": "req", "id": "reg", "method": "node.register",
                  "params": {"node_id": node_id, "platform": platform, "commands": [{"name": "x", "timeout_ms": 2000}]}})
    await until(lambda: any(f.get("id") == "reg" for f in w.frames), "node.register")


@pytest.mark.cfg(ws_heartbeat_s=0.2, ws_sleep_max_s=600)
async def test_frozen_phone_keeps_connection_and_resumes(client, app, caplog):
    caplog.set_level(logging.INFO, logger="pam.entry.gateway")
    w, conn = await join(client, app, "phone", "android")
    await register(w, "phone", "android")
    assert app.nodes.online("phone") and "phone" in client.gw.online_nodes()

    await until(lambda: conn.asleep, "进入睡眠")
    assert conn in client.gw.conns and not w.closed, "睡眠时连接应留着"
    assert not app.nodes.online("phone") and "phone" not in client.gw.online_nodes()  # 期间当离线：节点命令不发给它
    app.bus.emit("feed.updated", {"change": "x", "i": 7})  # 睡着期间来的事件

    await asyncio.sleep(1.0)  # 再过几个心跳周期：还是同一条连接
    assert conn in client.gw.conns and conn.asleep and not w.closed

    w.frozen = False  # 解冻：端发来一帧应用层 ping
    await w.send({"type": "ping"})
    await until(lambda: any(f.get("type") == "pong" for f in w.frames), "原连接上收到 pong")
    assert not conn.asleep and app.nodes.online("phone") and "phone" in client.gw.online_nodes()
    await until(lambda: any(f.get("event") == "feed.updated" and f["payload"].get("i") == 7 for f in w.frames), "睡着期间的事件")
    assert sum(1 for c in client.gw.conns if c.who.get("node_id") == "phone") == 1
    text = caplog.text
    assert "ws 睡眠 node=phone" in text and "ws 醒来 node=phone" in text and "ws 断开" not in text


@pytest.mark.cfg(ws_heartbeat_s=0.2)
async def test_silent_web_client_is_closed(client, app, caplog):
    caplog.set_level(logging.INFO, logger="pam.entry.gateway")
    w, conn = await join(client, app, "tab", "web")
    await until(lambda: conn not in client.gw.conns, "web 连接被关")
    assert not conn.asleep
    await until(lambda: w.closed, "客户端看到断开")
    assert "No PONG received after 0.2 seconds" in caplog.text


@pytest.mark.cfg(ws_heartbeat_s=0.2, ws_sleep_max_s=1.0)
async def test_phone_asleep_past_limit_is_closed(client, app, caplog):
    caplog.set_level(logging.INFO, logger="pam.entry.gateway")
    w, conn = await join(client, app, "phone", "android")
    await register(w, "phone", "android")
    await until(lambda: conn.asleep, "进入睡眠")
    left = app.nodes._left["phone"]
    await until(lambda: conn not in client.gw.conns, "睡过上限后被关")
    await asyncio.sleep(0.05)
    assert "asleep for" in caplog.text
    assert app.nodes._left["phone"] == left  # 离线从入睡那一刻算：关连接时不再摘一次、不把「刚断开」的时间往后刷


@pytest.mark.cfg(ws_heartbeat_s=0.2, ws_sleep_max_s=600)
async def test_reconnect_replaces_asleep_connection(client, app):
    """端在睡眠期间其实已经换了连接（比如链路断了、它重连）：新连接一上来，旧的睡眠连接立即清掉，不占到睡眠上限。"""
    w1, old = await join(client, app, "phone", "android")
    await register(w1, "phone", "android")
    await until(lambda: old.asleep, "进入睡眠")
    w2, new = await join(client, app, "phone", "android")
    w2.frozen = False
    await register(w2, "phone", "android")
    await until(lambda: old not in client.gw.conns, "旧连接被清")
    assert new in client.gw.conns and not new.asleep and app.nodes.online("phone")


@pytest.mark.cfg(ws_heartbeat_s=0.2, ws_sleep_max_s=600)
async def test_reconnect_on_other_channel_keeps_asleep_connection(client, app):
    """Mac 上原生层（Noise）和页面（明文）各一条连接、同一个 node_id：页面那条重连，不把原生层睡着的那条断掉。"""
    w1, old = await join(client, app, "mac", "macos")
    await until(lambda: old.asleep, "进入睡眠")
    old.noise = True  # 当它是原生层那条（Noise 通道）
    w2, new = await join(client, app, "mac", "macos")
    w2.frozen = False
    await asyncio.sleep(0.5)
    assert old in client.gw.conns and old.asleep and not w1.closed
    w1.frozen = False
    await w1.send({"type": "ping"})
    await until(lambda: not old.asleep, "原连接醒来")


@pytest.mark.cfg(ws_heartbeat_s=0.2, ws_sleep_max_s=600)
async def test_frozen_mac_over_noise_sleeps_and_wakes(client, app):
    """Noise 通道（手机 / Mac 原生端走的那条）同样按睡眠处理：存活判定挂在外层 WS 上，密文帧到了就算醒。"""
    import base64

    from pam.identity.noise import Handshake, NoiseChannel

    tok = await (await client.post("/v1/auth/login", json={"node_id": "mac", "platform": "macos"},
                                   headers={"X-Pam-Local": TEST_LOCAL_TOKEN})).json()
    ws = await client.ws_connect("/v1/noise", autoping=False)

    class T:
        async def recv(self):
            while True:
                m = await ws.receive()
                if m.type != WSMsgType.PING:  # 不回 PONG：进程被挂起
                    return m.data if m.type == WSMsgType.BINARY else None

        async def send(self, b):
            await ws.send_bytes(b)

        async def close(self, code=1000):
            await ws.close(code=code)

    t = T()
    hs = Handshake(True, bytes(range(32)))
    await t.send(hs.write())
    hs.read(await t.recv())
    assert hs.rs == base64.urlsafe_b64decode(tok["core_pub"] + "==")
    await t.send(hs.write(json.dumps({"type": "hello", "stream_modes": ["v2"], "access_token": tok["access_token"], "node_id": "mac", "last_seq": 0}).encode()))
    ch = NoiseChannel(t, *hs.split(), hs.rs)
    assert json.loads((await ch.recv())[1])["type"] == "hello_ok"
    conn = next(c for c in client.gw.conns if c.who.get("node_id") == "mac")
    await until(lambda: conn.asleep, "进入睡眠")
    assert conn in client.gw.conns
    await ch.send_text(json.dumps({"type": "ping"}))  # 醒来
    while json.loads((await asyncio.wait_for(ch.recv(), 10))[1]).get("type") != "pong":
        pass
    assert not conn.asleep and conn in client.gw.conns
    await ws.close()
