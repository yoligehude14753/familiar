# 登录加固（T-120 Core、T-121、T-122、T-123，口令时代之后）：被移除的设备先回 device_removed 再谈别的；
# 令牌被成批吊销 / 自然到期 / 移除设备时已连着的连接立刻断开（普通 WS 和 Noise 连接都算）；
# 移除设备时它生成的加入码和设备凭据一并作废。
# 口令连错等待、按来源限流、6 位跨设备确认申请都在本轮物理删除，对应用例已删。
import asyncio
import json
import time

import pytest

from test_gateway import client, connect, login  # noqa: F401  client 是 fixture


async def test_removed_checked_before_anything_else(client, app):
    """被移除的设备先看移除标记：不带 rejoin 一律 403 device_removed（端上进「已移除」全屏）；带 rejoin 才算重新连接。"""
    await login(client, app, "ph1", "android")
    app.auth.remove_device("ph1")
    r = await client.post("/v1/auth/login", json={"node_id": "ph1", "platform": "android"})
    assert r.status == 403 and (await r.json())["error"]["code"] == "device_removed"
    r = await client.post("/v1/auth/login", json={"node_id": "ph1", "platform": "android", "rejoin": True})
    assert r.status == 200 and app.auth.device("ph1")["removed_at"] is None


async def test_removed_device_comes_back_only_with_a_join_link(client, app):
    """被移除的设备：拿加入链接（用户明确要把它加回来）才算重新连接、removed_at 清掉；链接照样一次性消费。"""
    app.auth.upsert_device("ph1", "android", "手机")
    app.auth.remove_device("ph1")
    token = app.auth.create_pairing("mac1")["token"]
    out = app.auth.redeem_pairing(token, "ph1", "android")
    assert app.auth.check_access(out["access_token"])["node_id"] == "ph1"
    assert app.auth.device("ph1")["removed_at"] is None and app.auth.pairing_pending() == 0


async def test_revoke_closes_connections(client, app):
    tok = await login(client, app, "mac1")
    w, ok = await connect(client, tok["access_token"])
    assert ok["type"] == "hello_ok"
    app.auth._revoke_everyone_but(None)  # 退出所有其他设备 / 终端重置：旧令牌全部作废
    app.auth.revoked()  # 库里已经吊销：连着的连接立刻断（先回 unauthorized 帧再 4401）
    msg = await asyncio.wait_for(w.ws.receive(), 5)
    assert '"unauthorized"' in str(msg.data)
    await asyncio.wait_for(w.ws.receive(), 5)
    assert w.ws.closed and w.ws.close_code == 4401


async def test_expired_token_closes_unless_refreshed(client, app, monkeypatch):
    tok = await login(client, app, "mac1")
    w, _ = await connect(client, tok["access_token"])
    tok2 = await login(client, app, "mac2")
    w2, _ = await connect(client, tok2["access_token"], node_id="mac2")
    r = await client.post("/v1/auth/refresh", json={"refresh_token": tok2["refresh_token"], "node_id": "mac2"})
    assert r.status == 200
    t = time.time() + app.cfg.access_ttl_s + 1
    monkeypatch.setattr("pam.entry.gateway.db_now", lambda: t)
    # mac2 换过令牌：新令牌也过期前它的连接照用；mac1 没换：断
    with app.db.write() as c:
        c.execute("UPDATE auth_tokens SET expires_at=? WHERE token_hash=?", (t + 3600, __import__("pam.identity.auth", fromlist=["_h"])._h((await r.json())["access_token"])))
    assert await client.gw.revalidate() == 1
    assert (await asyncio.wait_for(w.ws.receive(), 5)) and not w2.ws.closed


async def _noise_connect(client, token, node_id):
    """经 /v1/noise 走 Noise_XX 握手连上（同 test_gateway.test_noise_ws_end_to_end），返回 (ch, hello_ok)。"""
    from pam.identity.noise import Handshake, NoiseChannel

    class T:
        def __init__(self, ws):
            self.ws = ws

        @property
        def closed(self):
            return self.ws.closed

        async def recv(self):
            m = await self.ws.receive()
            return m.data if m.type.name == "BINARY" else None

        async def send(self, b):
            await self.ws.send_bytes(b)

        async def close(self, code=1000):
            await self.ws.close(code=code)

    t = T(await client.ws_connect("/v1/noise"))
    hs = Handshake(True, bytes(range(32)))
    await t.send(hs.write())
    hs.read(await t.recv())
    await t.send(hs.write(json.dumps({"type": "hello", "stream_modes": ["v2"], "access_token": token, "node_id": node_id, "platform": "android", "last_seq": 0}).encode()))
    tx, rx = hs.split()
    ch = NoiseChannel(t, tx, rx, hs.rs)
    return ch, json.loads((await asyncio.wait_for(ch.recv(), 5))[1])


async def _until_closed(ws):
    while not ws.closed:
        await asyncio.wait_for(ws.receive(), 5)
    return ws.close_code


async def test_revalidate_mixes_ws_and_noise(client, app):
    """普通 WS 和 Noise 连接同时在：Noise 连接上的 ws 也有 closed，复查不出错；只断被吊销的那条，其它不受影响。"""
    tok_mac = await login(client, app, "mac1")
    w, ok = await connect(client, tok_mac["access_token"])
    assert ok["type"] == "hello_ok"
    tok_ph = await login(client, app, "ph1", "android")
    ch, ok = await _noise_connect(client, tok_ph["access_token"], "ph1")
    assert ok["type"] == "hello_ok"
    tok_ph2 = await login(client, app, "ph2", "android")
    ch2, ok = await _noise_connect(client, tok_ph2["access_token"], "ph2")
    assert ok["type"] == "hello_ok"
    noise_conns = [c for c in client.gw.conns if c.who.get("node_id") in ("ph1", "ph2")]
    assert len(noise_conns) == 2 and all(type(c.ws).__name__ == "NoiseSender" and c.ws.closed is False for c in noise_conns)

    assert await client.gw.revalidate() == 0  # 都有效：一条不断
    assert not w.ws.closed and not ch.closed and not ch2.closed

    from pam.identity.auth import _h
    with app.db.write() as c:  # 只吊销 ph1 那条 Noise 连接的令牌（直接改库，不走 revoke 的即时断开，专测定时复查这条路）
        c.execute("UPDATE auth_tokens SET revoked=1 WHERE token_hash=?", (_h(tok_ph["access_token"]),))
    assert await client.gw.revalidate() == 1
    assert await _until_closed(ch.t.ws) == 4401
    await asyncio.sleep(0.05)
    assert not w.ws.closed and not ch2.closed  # 普通 WS 和另一条 Noise 都还在
    await ch2.send_text('{"type":"req","id":"r1","method":"core.status","params":{}}')
    while True:
        f = json.loads((await asyncio.wait_for(ch2.recv(), 5))[1])
        if f.get("id") == "r1":
            break
    assert f["ok"]
    assert await client.gw.revalidate() == 0  # 已断的那条不再算


async def test_revalidate_one_bad_conn_does_not_stop_round(client, app, caplog):
    """有一条连接复查时出错：记 warning 跳过，后面被吊销的照样断。"""
    tok_bad = await login(client, app, "mac0")
    wb, _ = await connect(client, tok_bad["access_token"], node_id="mac0")
    tok = await login(client, app, "mac1")
    w, _ = await connect(client, tok["access_token"])

    class Broken:
        @property
        def closed(self):
            raise AttributeError("boom")

    class Ordered(list):  # 让出错的那条排在最前（conns 是 set，顺序不定）
        def add(self, x):
            if x not in self:
                self.append(x)

        def discard(self, x):
            if x in self:
                self.remove(x)

    bad = next(c for c in client.gw.conns if c.who.get("node_id") == "mac0")
    client.gw.conns = Ordered([bad, *(c for c in client.gw.conns if c is not bad)])
    real_ws, bad.ws = bad.ws, Broken()
    from pam.identity.auth import _h
    with app.db.write() as c:
        c.execute("UPDATE auth_tokens SET revoked=1 WHERE token_hash=?", (_h(tok["access_token"]),))
    with caplog.at_level("WARNING", logger="pam.entry.gateway"):
        assert await client.gw.revalidate() == 1
    assert "复查连接令牌失败" in caplog.text
    assert await _until_closed(w.ws) == 4401
    bad.ws = real_ws
    assert not wb.ws.closed


def test_remove_device_voids_pairings_and_device_secrets(app):
    """移除设备：它生成的加入码一并作废，别的设备的加入码不受影响，它的设备凭据一起废（凭据能换令牌）。"""
    app.cfg.auto_login = True
    tok = app.auth.login("ph1", "android")
    app.auth.create_pairing("ph1")
    keep = app.auth.create_pairing("mac1")
    app.auth.remove_device("ph1")
    assert app.auth.pairing_pending() == 1  # 只剩 mac1 那条
    assert keep["token"]
    assert app.auth.device_secret_owner(tok["device_secret"]) is None
