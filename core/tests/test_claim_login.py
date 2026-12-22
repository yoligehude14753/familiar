"""一次性 owner claim 首次登录（proto/CONTRACT.md「登录」）：只认 Noise 连接本身，hello 带 claim。"""
import asyncio
import json

import pytest
from conftest import gw_tasks


@pytest.mark.asyncio
async def test_claim_set_and_verify(app):
    """设置 claim 并校验"""
    auth = app.auth
    claim = "test-claim-secret-1234567890"

    # 设置 claim
    auth.set_claim(claim, ttl_s=3600)
    assert auth.claim_pending() is True

    # 校验本身不再消费 claim（消费和签发在同一事务里做，见 Auth.redeem_claim）
    assert auth.verify_claim(claim) is True
    assert auth.claim_pending() is True

    # 兑换之后 claim 才用掉：只能用一次
    auth.redeem_claim(claim, "claim-dev", "macos")
    assert auth.claim_pending() is False
    assert auth.verify_claim(claim) is False


@pytest.mark.asyncio
async def test_claim_wrong_secret(app):
    """错误的 claim 会计次，5 次后作废"""
    auth = app.auth
    claim = "correct-secret-1234567890"
    auth.set_claim(claim, ttl_s=3600)

    # 前 4 次错误
    for _ in range(4):
        assert auth.verify_claim("wrong") is False
        assert auth.claim_pending() is True

    # 第 5 次错误后 claim 作废
    assert auth.verify_claim("wrong") is False
    assert auth.claim_pending() is False

    # 即使用正确的也不行
    assert auth.verify_claim(claim) is False


@pytest.mark.asyncio
async def test_claim_expires(app):
    """过期的 claim 无效"""
    auth = app.auth
    claim = "expiring-claim-1234567890"

    # 设置 1 秒过期
    auth.set_claim(claim, ttl_s=1)
    assert auth.claim_pending() is True

    import time
    time.sleep(1.1)

    # 过期后无效
    assert auth.claim_pending() is False
    assert auth.verify_claim(claim) is False


@pytest.fixture
async def client(app, tmp_path):
    from aiohttp.test_utils import TestClient, TestServer

    from pam.entry.gateway import Gateway

    web = tmp_path / "webdist"
    web.mkdir()
    (web / "index.html").write_text("<html>pam web</html>")
    gw = Gateway(app, web)
    c = TestClient(TestServer(gw.make_app()))
    await c.start_server()
    yield c
    for t in list(gw_tasks()):
        t.cancel()
    await c.close()


async def _noise_hello(client, hello: dict, headers=None):
    """真实 Noise_XX 握手（钉 core_pub），msg3 带 hello；返回 Core 回的第一帧。"""
    from pam.identity.noise import Handshake, NoiseChannel

    ws = await client.ws_connect("/v1/noise", headers=headers or {})

    class T:
        async def recv(self):
            m = await ws.receive()
            return m.data if m.type.name == "BINARY" else None

        async def send(self, b):
            await ws.send_bytes(b)

        async def close(self, code=1000):
            await ws.close(code=code)

    t = T()
    hs = Handshake(True, bytes(range(32)))
    await t.send(hs.write())
    hs.read(await t.recv())
    await t.send(hs.write(json.dumps(hello).encode()))
    tx, rx = hs.split()
    ch = NoiseChannel(t, tx, rx, hs.rs)
    f = await ch.recv()
    await ws.close()
    return json.loads(f[1]) if f else None


@pytest.mark.asyncio
async def test_claim_via_real_noise_hello_public(client, app):
    """真实 Noise 握手、hello 带 claim（公网来路、auto_login 关、没设口令）：hello_ok.auth 带令牌；claim 用掉；令牌可用"""
    app.cfg.auto_login = False
    claim = "real-noise-claim-1234567890abcdef"
    app.auth.set_claim(claim, ttl_s=3600)
    ok = await _noise_hello(client, {"type": "hello", "stream_modes": ["v2"], "claim": claim, "node_id": "mac-new", "platform": "macos",
                                     "display_name": "新 Mac", "last_seq": 0}, headers={"CF-Connecting-IP": "203.0.113.9"})
    assert ok["type"] == "hello_ok", ok
    a = ok["auth"]
    assert a["access_token"].startswith("pat_") and a["refresh_token"].startswith("prt_")
    assert a["owner_id"] == app.auth.owner_id() and a["core_pub"] == app.keys.pub_b64
    assert app.auth.check_access(a["access_token"])["node_id"] == "mac-new"
    assert app.auth.device("mac-new")
    assert app.auth.claim_pending() is False
    # 同一个 claim 再来一次：被拒
    again = await _noise_hello(client, {"type": "hello", "stream_modes": ["v2"], "claim": claim, "node_id": "mac-2", "platform": "macos", "last_seq": 0})
    assert again["type"] == "error" and again["error"]["code"] == "unauthorized"


@pytest.mark.asyncio
async def test_claim_wrong_via_noise_counts(client, app):
    """Noise hello 带错 claim：unauthorized，计次"""
    app.auth.set_claim("right-claim-1234567890abcdef", ttl_s=3600)
    bad = await _noise_hello(client, {"type": "hello", "stream_modes": ["v2"], "claim": "wrong-claim-xxxxxxxxxxxx", "node_id": "x", "platform": "macos", "last_seq": 0})
    assert bad["type"] == "error" and bad["error"]["code"] == "unauthorized"
    assert app.db.kv_get("owner.claim_fails") == "1"


@pytest.mark.asyncio
async def test_claim_plain_ws_hello_refused(client, app):
    """明文 /v1/ws 的 hello 带 claim：拒绝，claim 不消耗"""
    claim = "plain-ws-claim-1234567890abcdef"
    app.auth.set_claim(claim, ttl_s=3600)
    ws = await client.ws_connect("/v1/ws")
    await ws.send_str(json.dumps({"type": "hello", "stream_modes": ["v2"], "claim": claim, "node_id": "x", "platform": "macos", "last_seq": 0}))
    m = json.loads((await ws.receive()).data)
    assert m["type"] == "error" and m["error"]["code"] == "unauthorized"
    await ws.close()
    assert app.auth.claim_pending() is True


@pytest.mark.asyncio
async def test_claim_http_login_forged_header_refused(client, app):
    """明文 HTTP /v1/auth/login 带 claim、自己加 X-Pam-Noise / X-Pam-Via 头：一律 401，claim 不消耗"""
    claim = "forged-header-claim-1234567890"
    app.auth.set_claim(claim, ttl_s=3600)
    for h in ({"X-Pam-Noise": "1"}, {"X-Pam-Via": "noise", "X-Pam-Noise": "1"}, {}):
        r = await client.post("/v1/auth/login", json={"node_id": "evil", "platform": "macos", "claim": claim}, headers=h)
        assert r.status == 401
        assert (await r.json())["error"]["code"] == "unauthorized"
    assert app.auth.claim_pending() is True
    assert not app.auth.device("evil")


@pytest.mark.asyncio
async def test_tunnel_strips_client_pam_headers(app):
    """隧道转发前剥掉客户端自带的 X-Pam-* 头，只留 Core 自己加的 X-Pam-Via"""
    import struct

    from aiohttp import web as aweb
    from aiohttp.test_utils import TestServer

    from pam.mesh.tunnel import Tunnel

    seen = {}

    async def h(req):
        seen.update({k.lower(): v for k, v in req.headers.items()})
        return aweb.json_response({})

    wa = aweb.Application()
    wa.router.add_get("/v1/echo", h)
    srv = TestServer(wa)
    await srv.start_server()
    app.cfg.gw_port = srv.port

    class Ch:
        async def send_stream(self, b):
            pass

    class GW:
        pass

    gw = GW()
    gw.app = app
    t = Tunnel(gw, Ch(), False)
    head = {"method": "GET", "path": "/v1/echo", "headers": [["X-Pam-Noise", "1"], ["x-pam-whatever", "a"], ["X-Pam-Via", "lan"], ["Accept", "*/*"]]}
    await t.feed(struct.pack(">IB", 1, 1) + json.dumps(head).encode())
    for _ in range(100):
        if seen:
            break
        await asyncio.sleep(0.02)
    await t.close()
    await srv.close()
    assert seen.get("x-pam-via") == "noise"
    assert "x-pam-noise" not in seen and "x-pam-whatever" not in seen


@pytest.mark.asyncio
async def test_auto_login_still_works(app):
    """auto_login 的局域网行为不变"""
    # 开启 auto_login
    app.cfg.auto_login = True
    auth = app.auth

    # 不带 claim，空口令（局域网，allow_auto=True）
    result = auth.login("test-node-auto", "macos", allow_auto=True)

    assert "access_token" in result
    assert result["owner_id"] == auth.owner_id()


@pytest.mark.asyncio
async def test_health_claim_pending(app):
    """/v1/health 显示 claim_pending"""
    auth = app.auth

    # 没有 claim
    assert auth.claim_pending() is False

    # 设置 claim
    auth.set_claim("health-test-claim-1234567890", ttl_s=3600)
    assert auth.claim_pending() is True

    # 用掉 claim
    auth.clear_claim()
    assert auth.claim_pending() is False
