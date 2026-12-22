"""J4 设备配对：uv run pytest tests/test_device_pairing.py；使用临时 Core 和真实 Noise 握手。"""
import asyncio
import base64
import json
import time

import pytest

try:
    import segno
except ImportError:  # 本机旧 venv 没装；CI 里装了才多验一层
    segno = None

from pam.identity.auth import AuthError
from test_gateway import client, connect, login  # noqa: F401


def decode_link(link):
    assert link.startswith("familiar://join#")
    raw = link.split("#", 1)[1]
    return json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))


def _lan_entry(app, host="192.168.5.9", port=18810):
    """给「发给别的设备的链接」一个真能连上的入口（局域网监听地址）。
    纯回环的核也出链接（名册里只有那条回环，见 test_rpc_pairing_create_on_loopback_core_gives_a_link_the_device_can_redeem）；
    这里给局域网入口是为了验「有别的入口时链接里只有它、绝不带回环」这一支。"""
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1", host], port
    return f"http://{host}:{port}"


async def noise_hello(client, hello, core_pub, headers=None):
    from pam.identity.noise import Handshake, NoiseChannel

    ws = await client.ws_connect("/v1/noise", headers=headers or {})

    class Transport:
        async def recv(self):
            message = await ws.receive()
            return message.data if message.type.name == "BINARY" else None

        async def send(self, data):
            await ws.send_bytes(data)

        async def close(self, code=1000):
            await ws.close(code=code)

    transport = Transport()
    try:
        handshake = Handshake(True, bytes(range(32)))
        await transport.send(handshake.write())
        handshake.read(await transport.recv())
        if handshake.rs != base64.urlsafe_b64decode(core_pub + "=" * (-len(core_pub) % 4)):
            raise ValueError("PIN_MISMATCH")
        await transport.send(handshake.write(json.dumps(hello).encode()))
        tx, rx = handshake.split()
        channel = NoiseChannel(transport, tx, rx, handshake.rs)
        frame = await asyncio.wait_for(channel.recv(), 5)
        return json.loads(frame[1]) if frame else None
    finally:
        await ws.close()


def test_create_and_redeem_once(app):
    pairing = app.auth.create_pairing("mac1")
    assert pairing["token"].startswith("ppt_") and pairing["expires_in"] == 86400
    assert app.auth.pairing_pending() == 1
    assert pairing["token"] not in app.db.kv_get("devices.pairing")
    auth = app.auth.redeem_pairing(pairing["token"], "phone1", "android", "Pixel", "phone")
    assert app.auth.check_access(auth["access_token"])["node_id"] == "phone1"
    assert app.auth.device("phone1")["device_family"] == "phone"
    assert app.auth.pairing_pending() == 0
    with pytest.raises(AuthError) as error:
        app.auth.redeem_pairing(pairing["token"], "phone2", "android")
    assert error.value.code == "unauthorized"
    assert not app.auth.device("phone2")


def test_same_device_can_replay_the_code_within_60_seconds(app, monkeypatch):
    """hello_ok 在网上丢了：同一台设备 60 秒内拿同一个码再来能进，新签一对令牌，丢掉的那一对作废；别的设备、超过 60 秒照旧被拒。"""
    monkeypatch.setattr("pam.identity.auth.now", lambda: 1000)
    token = app.auth.create_pairing("mac1")["token"]
    first = app.auth.redeem_pairing(token, "phone1", "android", "Pixel", "phone")
    monkeypatch.setattr("pam.identity.auth.now", lambda: 1030)
    again = app.auth.redeem_pairing(token, "phone1", "android", "Pixel", "phone")
    assert again["access_token"] != first["access_token"]
    assert app.auth.check_access(again["access_token"])["node_id"] == "phone1"
    with pytest.raises(AuthError):
        app.auth.check_access(first["access_token"])  # 那一对从没到过手机，作废
    with pytest.raises(AuthError) as other:
        app.auth.redeem_pairing(token, "phone2", "android")  # 换了设备
    assert other.value.code == "unauthorized" and not app.auth.device("phone2")
    with pytest.raises(AuthError):
        app.auth.redeem_pairing(token, "phone1", "ios")  # 同 node_id 换了 platform 也不放
    third = app.auth.redeem_pairing(token, "phone1", "android")  # 窗口按「首次兑换」算，重放不续命
    assert app.auth.check_access(third["access_token"])["node_id"] == "phone1"
    monkeypatch.setattr("pam.identity.auth.now", lambda: 1000 + 60.001)
    with pytest.raises(AuthError) as late:
        app.auth.redeem_pairing(token, "phone1", "android")
    assert late.value.code == "unauthorized"


def test_replay_does_not_record_a_second_join_event(app, monkeypatch):
    seen = []
    monkeypatch.setattr(app.auth, "joined", lambda *a, **k: seen.append(a[0]))
    token = app.auth.create_pairing("mac1")["token"]
    app.auth.redeem_pairing(token, "phone1", "android")
    app.auth.redeem_pairing(token, "phone1", "android")
    assert seen == ["phone1"]


@pytest.mark.parametrize("dispose", ["remove_device", "logout_others", "drop_device_secrets"])
def test_replay_refused_after_owner_disposed_the_device(app, monkeypatch, dispose):
    """v2 12-identity：兑换后 60 秒内主人移除设备 / 退出其他设备 / 作废设备凭据，同一个码重放不能把设备放回来、也不签新令牌。"""
    monkeypatch.setattr("pam.identity.auth.now", lambda: 1000)
    app.auth.upsert_device("mac1", "macos", "我的 Mac")
    app.auth._issue("mac1", "macos", "我的 Mac")
    token = app.auth.create_pairing("mac1")["token"]
    app.auth.redeem_pairing(token, "phone1", "android", "Pixel", "phone")
    monkeypatch.setattr("pam.identity.auth.now", lambda: 1030)
    if dispose == "remove_device":
        app.auth.remove_device("phone1")
    elif dispose == "logout_others":
        app.auth.logout_others("mac1")
    else:  # 设备凭据被作废（登出 / 移除都会走到这里）：重放也不能再放回来
        app.auth.logout("phone1")
    with pytest.raises(AuthError) as replay:
        app.auth.redeem_pairing(token, "phone1", "android", "Pixel", "phone")
    assert replay.value.code == "unauthorized"
    assert not app.auth.has_live_tokens("phone1")
    if dispose == "remove_device":
        assert app.auth.device("phone1")["removed_at"]


@pytest.mark.parametrize("elapsed,valid", [(86399.999, True), (86400, False), (86401, False)])
def test_expiry_boundary(app, monkeypatch, elapsed, valid):
    monkeypatch.setattr("pam.identity.auth.now", lambda: 1000)
    pairing = app.auth.create_pairing("mac1")
    monkeypatch.setattr("pam.identity.auth.now", lambda: 1000 + elapsed)
    if valid:
        assert app.auth.redeem_pairing(pairing["token"], "phone", "android")["access_token"]
    else:
        with pytest.raises(AuthError) as error:
            app.auth.redeem_pairing(pairing["token"], "phone", "android")
        assert error.value.code == "unauthorized"
        assert not app.auth.device("phone")


def test_wrong_token_and_bad_parameters_do_not_consume(app):
    pairing = app.auth.create_pairing("mac1")
    for token, node, platform, code in [("ppt_wrong", "phone", "android", "unauthorized"),
                                         ("", "phone", "android", "unauthorized"),
                                         (pairing["token"], "", "android", "bad_request"),
                                         (pairing["token"], "phone", "tv", "bad_request")]:
        with pytest.raises(AuthError) as error:
            app.auth.redeem_pairing(token, node, platform)
        assert error.value.code == code
        assert app.auth.pairing_pending() == 1
    assert app.auth.redeem_pairing(pairing["token"], "phone", "android")["access_token"]


def test_limit_and_expired_slots(app, monkeypatch):
    monkeypatch.setattr("pam.identity.auth.now", lambda: 1000)
    for _ in range(5):
        app.auth.create_pairing("mac1")
    with pytest.raises(AuthError) as error:
        app.auth.create_pairing("mac1")
    assert error.value.code == "too_many"
    monkeypatch.setattr("pam.identity.auth.now", lambda: 1000 + 86400)
    assert app.auth.pairing_pending() == 0
    assert app.auth.create_pairing("mac1")["token"]


def test_two_connections_cannot_redeem_twice(app):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from types import SimpleNamespace

    from pam.identity.auth import Auth
    from pam.store.db import DB

    app.auth.owner_id()
    pairing = app.auth.create_pairing("mac1")
    second_db = DB(app.db.path)
    second_auth = Auth(SimpleNamespace(db=second_db, cfg=app.cfg, keys=app.keys, access=app.access), second_db, app.cfg, app.bus)
    ready = Barrier(2)

    def redeem(auth, node):
        ready.wait(timeout=5)
        try:
            return auth.redeem_pairing(pairing["token"], node, "android")["access_token"]
        except AuthError as error:
            return error.code

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(redeem, app.auth, "phone1")
            second = pool.submit(redeem, second_auth, "phone2")
            results = [first.result(timeout=10), second.result(timeout=10)]
        assert results.count("unauthorized") == 1
        assert sum(result.startswith("pat_") for result in results) == 1
        assert len([d for d in app.auth.devices() if d["node_id"] in ("phone1", "phone2")]) == 1
    finally:
        second_db.close()


def test_removed_device_rejoins(app):
    app.auth.login("phone", "android")
    app.auth.remove_device("phone")
    pairing = app.auth.create_pairing("mac1")
    auth = app.auth.redeem_pairing(pairing["token"], "phone", "android")
    assert app.auth.check_access(auth["access_token"])["node_id"] == "phone"
    assert app.auth.device("phone")["removed_at"] is None


async def test_rpc_link_then_real_noise_join(client, app):
    # 加入链接是给别的设备用的：有非回环入口时链接里只有它、绝不带回环（P1-3）。这里给一个局域网监听地址。
    # 纯回环核那一支（名册只有那条回环）见 test_rpc_pairing_create_on_loopback_core_gives_a_link_the_device_can_redeem。
    app.cfg.public_url, app.cfg.public_url_kind = "", ""
    app.cfg.internet_url, app.cfg.cn_url = "", ""
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1", "192.168.5.9"], 18810
    token = app.auth.login("mac1", "macos")  # 域层签发（HTTP 本机免登录关掉也不影响这条路径）
    owner, _ = await connect(client, token["access_token"])
    response = await owner.req("devices.pairing.create")
    assert response["ok"] is True, response
    pairing = response["result"]
    payload = decode_link(pairing["link"])
    # 链接里的名册按 remote=True 生成：本机回环一律不进去（别的设备照 127.0.0.1 连只会连到它自己那台机器）
    reachable = [r for r in app.auth.roster(remote=True)]
    assert payload == {"v": 1, "t": pairing["token"], "k": app.keys.pub_b64, "h": app.keys.host_id,
                       "r": [{"url": r["url"], "kind": r["kind"]} for r in reachable]}
    assert [r["kind"] for r in payload["r"]] == ["lan"] and payload["r"][0]["url"] == "http://192.168.5.9:18810"
    assert not any("127.0.0.1" in r["url"] for r in payload["r"])
    assert pairing["roster"] == reachable and pairing["core_pub"] == payload["k"]
    assert pairing["web_link"] == ""  # 没有 https 公网入口：不拿一条打不开的链接骗人
    assert pairing["reachability"] == {"lan": ["http://192.168.5.9:18810"], "public": [],
                                       "relay": {"url": "", "connected": False, "state": "disabled", "error": ""}}
    assert pairing["host_id"] == payload["h"] and pairing["expires_in"] == 86400
    hello = {"type": "hello", "stream_modes": ["v2"], "pairing_token": payload["t"], "node_id": "phone",
             "platform": "android", "display_name": "Pixel", "device_family": "phone", "last_seq": 0}
    joined = await noise_hello(client, hello, payload["k"], {"CF-Connecting-IP": "203.0.113.9"})
    assert joined["type"] == "hello_ok", joined
    auth = joined["auth"]
    assert auth["access_token"].startswith("pat_") and auth["refresh_token"].startswith("prt_")
    assert auth["core_pub"] == payload["k"] and auth["host_id"] == payload["h"]
    assert app.auth.check_access(auth["access_token"])["node_id"] == "phone"
    assert app.auth.pairing_pending() == 0
    replay = await noise_hello(client, {**hello, "node_id": "phone2"}, payload["k"])
    assert replay["error"]["code"] == "unauthorized"
    assert not app.auth.device("phone2")
    reconnected = await noise_hello(client, {"type": "hello", "stream_modes": ["v2"], "access_token": auth["access_token"]}, payload["k"])
    assert reconnected["type"] == "hello_ok" and "auth" not in reconnected
    refreshed = await client.post("/v1/auth/refresh", json={"refresh_token": auth["refresh_token"], "node_id": "phone"})
    assert refreshed.status == 200
    devices = (await owner.req("devices.list"))["result"]["devices"]
    assert next(d for d in devices if d["node_id"] == "phone")["name"] == "Pixel"
    await owner.ws.close()


async def test_rpc_pairing_create_on_loopback_core_gives_a_link_the_device_can_redeem(client, app):
    """纯回环核（只听 127.0.0.1、没配公网、没连中继 = 「只在这台电脑上自己用」）也要能配对（FIX-BUILD-META / D2-05）：
    devices.pairing.create 成功，链接里的名册至少一条回环项（kind=local），端拿它走真 Noise 握手能兑换到令牌。
    回环只有在「名册里没有别的入口」时才交出去——别的设备照 127.0.0.1 连只会连到它自己那台机器（P1-3），
    有局域网 / 公网 / 中继时的写法由 test_rpc_link_then_real_noise_join 钉死。"""
    app.cfg.public_url, app.cfg.public_url_kind = "", ""
    app.cfg.internet_url, app.cfg.cn_url = "", ""
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1"], 18820
    app.lan_hosts = []
    app.cfg.relay_url = ""
    token = app.auth.login("mac1", "macos")
    owner, _ = await connect(client, token["access_token"])
    res = await owner.req("devices.pairing.create")
    assert res["ok"] is True, res
    pairing = res["result"]
    payload = decode_link(pairing["link"])
    assert payload["r"] == [{"url": "http://127.0.0.1:18820", "kind": "local"}], payload["r"]
    assert pairing["roster"] == app.auth.roster(remote=True) and pairing["roster"][0]["kind"] == "local"
    assert pairing["loopback_only"] is True  # 老端靠这个字段判「只有本机回环」
    assert pairing["web_link"] == ""  # 没有 https 公网入口：不给一条手机上打不开的链接
    assert pairing["reachability"] == {"lan": [], "public": [],
                                       "relay": {"url": "", "connected": False, "state": "disabled", "error": ""}}
    assert app.auth.pairing_pending() == 1
    hello = {"type": "hello", "stream_modes": ["v2"], "pairing_token": payload["t"], "node_id": "phone",
             "platform": "android", "display_name": "Pixel", "device_family": "phone", "last_seq": 0}
    joined = await noise_hello(client, hello, payload["k"])
    assert joined["type"] == "hello_ok", joined
    auth = joined["auth"]
    assert auth["access_token"].startswith("pat_") and auth["refresh_token"].startswith("prt_")
    assert app.auth.check_access(auth["access_token"])["node_id"] == "phone"
    assert app.auth.pairing_pending() == 0  # 兑换掉：名额不残留
    await owner.ws.close()


async def test_cli_pair_on_loopback_core_prints_a_link_not_the_no_entry_warning(app, capsys):
    """`pam pair` 在纯回环核上照旧出链接（FIX-BUILD-META）：不再打印「没有别的设备能连上的入口」那一段，
    链接里的名册是那条回环项。中继没连上这类真没路的情况仍打警告，见 test_self_relay。"""
    import argparse

    from pam import cli

    app.cfg.public_url, app.cfg.public_url_kind = "", ""
    app.cfg.internet_url, app.cfg.cn_url = "", ""
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1"], 18820
    app.lan_hosts = []
    app.cfg.relay_url = ""
    await cli.cmd_pair(app, argparse.Namespace(ttl=86400, link_only=False, no_qr=True))
    printed = capsys.readouterr().out
    assert "没有别的设备能连上的入口" not in printed
    link = next(line for line in printed.splitlines() if line.startswith("familiar://join#"))
    assert [r["kind"] for r in decode_link(link)["r"]] == ["local"]


def test_roster_merges_dynamic_lan_hosts_before_public(app):
    """lan_listener 探测到的私网地址（app.lan_hosts）并进名册：kind:"lan"、排在公网入口之前、去重保序，回环不进名册。"""
    app.cfg.public_url, app.cfg.public_url_kind = "https://familiar.example.com", "public"
    app.cfg.internet_url, app.cfg.cn_url = "", ""
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1"], 18820
    app.lan_hosts = ["192.168.1.23", "127.0.0.1", "192.168.1.23"]  # 回环混不进来、重复的只留一条
    kinds = [(r["kind"], r["url"]) for r in app.auth.roster()]
    assert kinds == [("lan", "http://192.168.1.23:18820"), ("public", "https://familiar.example.com")]
    assert app.auth.roster(remote=True) == app.auth.roster()  # 名册里没有回环可滤，顺序不变
    assert app.auth.pairing_roster()[0] == app.auth.roster()[0]


async def test_rpc_ttl_for_link_sent_to_own_computer(client, app):
    """手机首屏「发到电脑」：链接要等电脑装好，ttl_s 最长 1 天；不合法的不出令牌"""
    _lan_entry(app)  # 链接是给另一台机器的：名册里得有它连得上的入口
    token = app.auth.login("mac1", "macos")  # 域层签发（HTTP 本机免登录关掉也不影响这条路径）
    owner, _ = await connect(client, token["access_token"])
    r = (await owner.req("devices.pairing.create", {"ttl_s": 86400}))["result"]
    assert r["expires_in"] == 86400 and decode_link(r["link"])["t"] == r["token"]
    left = (max(v["expires_at"] for v in app.auth._pairings().values()) / 1000) - time.time()
    assert 86390 < left <= 86400
    for bad in (86401, 10, "1800", True):
        res = await owner.req("devices.pairing.create", {"ttl_s": bad})
        assert res["error"]["code"] == "bad_request", (bad, res)
    assert app.auth.pairing_pending() == 1
    await owner.ws.close()


async def test_invalid_last_seq_does_not_consume_pairing(client, app):
    pairing = app.auth.create_pairing("mac1")
    hello = {"type": "hello", "stream_modes": ["v2"], "pairing_token": pairing["token"], "node_id": "phone", "platform": "android", "last_seq": "bad"}
    invalid = await noise_hello(client, hello, app.keys.pub_b64)
    assert invalid["error"]["code"] == "bad_request"
    assert app.auth.pairing_pending() == 1
    assert not app.auth.device("phone")
    valid = await noise_hello(client, {**hello, "last_seq": 0}, app.keys.pub_b64)
    assert valid["type"] == "hello_ok"


@pytest.mark.parametrize("refresh", [False, True])
@pytest.mark.parametrize("claim_login", [False, True])
async def test_internal_cannot_pair_after_rename(client, app, refresh, claim_login):
    if claim_login:
        app.auth.set_claim("internal-claim-1234567890")
    token = (app.auth.redeem_claim("internal-claim-1234567890", "custom-internal", "web", internal=True) if claim_login
             else app.auth.login("custom-internal", "web", internal=True))
    if refresh:
        token = app.auth.refresh(token["refresh_token"], "custom-internal")
    connection, _ = await connect(client, token["access_token"], node_id="custom-internal")
    await connection.req("devices.rename", {"node_id": "custom-internal", "name": "Internal"})
    response = await connection.req("devices.pairing.create")
    assert response["error"]["code"] == "forbidden"
    assert app.auth.pairing_pending() == 0
    await connection.ws.close()


async def test_internal_identity_is_per_token_not_per_node(client, app):
    _lan_entry(app)  # 设备身份的连接要能生成加入链接：名册里得有别的设备连得上的入口
    internal = app.auth.login("shared-node", "web", internal=True)
    ordinary = app.auth.login("shared-node", "web")
    app.auth.refresh(internal["refresh_token"], "shared-node")
    ordinary = app.auth.refresh(ordinary["refresh_token"], "shared-node")
    connection, _ = await connect(client, ordinary["access_token"], node_id="shared-node")
    assert (await connection.req("devices.pairing.create"))["ok"] is True
    await connection.ws.close()
    connection, _ = await connect(client, internal["access_token"], node_id="shared-node")
    assert (await connection.req("devices.pairing.create"))["error"]["code"] == "forbidden"
    await connection.ws.close()


async def test_plain_paths_refused_without_consuming(client, app):
    pairing = app.auth.create_pairing("mac1")
    ws = await client.ws_connect("/v1/ws")
    await ws.send_json({"type": "hello", "stream_modes": ["v2"], "pairing_token": pairing["token"], "node_id": "phone", "platform": "android"})
    response = json.loads((await ws.receive()).data)
    assert response["error"]["code"] == "unauthorized"
    await ws.close()
    for headers in ({}, {"X-Pam-Noise": "1", "X-Pam-Via": "noise"}):
        response = await client.post("/v1/auth/login", json={"pairing_token": pairing["token"], "node_id": "phone",
                                                             "platform": "android"}, headers=headers)
        assert response.status == 401
    assert app.auth.pairing_pending() == 1 and not app.auth.device("phone")


async def test_wrong_core_pin_does_not_send_credential(client, app):
    pairing = app.auth.create_pairing("mac1")
    with pytest.raises(ValueError, match="PIN_MISMATCH"):
        await noise_hello(client, {"type": "hello", "stream_modes": ["v2"], "pairing_token": pairing["token"], "node_id": "phone",
                                   "platform": "android"}, base64.b64encode(bytes(32)).decode())
    assert app.auth.pairing_pending() == 1 and not app.auth.device("phone")


async def test_no_pairing_token_keeps_existing_login(client, app):
    """已登录的设备用令牌重连：hello 不带 pairing_token，回 hello_ok 且不再签发新令牌（6 位确认已删除，这条路只剩令牌自证）。"""
    token = app.auth.redeem_pairing(app.auth.create_pairing("mac1")["token"], "phone", "android", "Phone", "phone")
    connected = await noise_hello(client, {"type": "hello", "stream_modes": ["v2"], "access_token": token["access_token"]}, app.keys.pub_b64)
    assert connected["type"] == "hello_ok" and "auth" not in connected


@pytest.mark.parametrize("node", ["vnc-viewer", "custom-internal"])
async def test_rpc_requires_registered_device(client, app, node):
    token = app.auth.login(node, "web", internal=True)
    connection, _ = await connect(client, token["access_token"], node_id=node)
    response = await connection.req("devices.pairing.create")
    assert response["error"]["code"] == "forbidden"
    assert app.auth.pairing_pending() == 0
    await connection.ws.close()


def test_pairing_link_scheme_follows_variant(tmp_path, monkeypatch):
    """加入链接的 scheme 由 Core 所属变体决定（随包 BUILD_INFO.json 的 url_scheme，构建脚本从 ops/variants.json 写入）：
    正式版 / 没有字段 / 坏值 = familiar（一字不变），治理版 = familiar-gov，日常包不会被治理版的链接拉起。"""
    from pam.base import respath
    from pam.conf import config

    def scheme_with(text):
        (tmp_path / "BUILD_INFO.json").unlink(missing_ok=True)
        if text is not None:
            (tmp_path / "BUILD_INFO.json").write_text(text, encoding="utf-8")
        monkeypatch.setattr(respath, "core_dir", lambda: tmp_path)
        config.url_scheme.cache_clear()
        try:
            return config.url_scheme()
        finally:
            config.url_scheme.cache_clear()

    assert scheme_with(None) == "familiar"
    assert scheme_with('{"version": "0.3.9", "sha": "x"}') == "familiar"
    assert scheme_with('{"url_scheme": "familiar-gov"}') == "familiar-gov"
    assert scheme_with('{"url_scheme": "familiar"}') == "familiar"
    for bad in ('{"url_scheme": "FamiliarGov"}', '{"url_scheme": "x://"}', '{"url_scheme": ""}', '{"url_scheme": 5}', "{not json", '{"url_scheme": "a b"}'):
        assert scheme_with(bad) == "familiar", bad


async def test_pairing_link_uses_variant_scheme(client, app, monkeypatch):  # noqa: F811
    """devices.pairing.create 回包里的链接：治理版 familiar-gov://join#，其余 familiar://join#，负载格式相同、同样能解码"""
    from pam.identity import auth as auth_mod

    _lan_entry(app)  # 这里要验的是链接 scheme：给一个局域网入口，让名册走「有别的入口」那一支（回环照旧不出现）
    token = app.auth.login("mac1", "macos")  # 域层签发（HTTP 本机免登录关掉也不影响这条路径）
    owner, _ = await connect(client, token["access_token"])
    daily = (await owner.req("devices.pairing.create"))["result"]["link"]
    assert daily.startswith("familiar://join#")
    monkeypatch.setattr(auth_mod, "url_scheme", lambda: "familiar-gov")
    gov = (await owner.req("devices.pairing.create"))["result"]["link"]
    assert gov.startswith("familiar-gov://join#") and "familiar://" not in gov
    body = gov.split("#", 1)[1]
    assert json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))["k"] == app.keys.pub_b64


# ---------- 通用链接 web_link：有 https:// 入口时给一条 H5 能直接打开的链接 ----------
def _decode_web_link(web_link):
    assert web_link.startswith("https://") and "#join=" in web_link
    raw = web_link.split("#join=", 1)[1]
    return json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))


def test_pairing_web_link_is_the_https_entry_plus_the_same_payload(app):
    """<https_entry>#join=<b64u>：H5 擦掉 hash 后走 Noise 兑换 + /v1/auth/device 种 Cookie，载荷与 familiar:// 完全一致。"""
    app.cfg.public_url, app.cfg.public_url_kind = "https://familiar.yoliyoli.uk/h/abcdefghijklmnop", "public"
    app.cfg.internet_url, app.cfg.cn_url = "", ""
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1"], 18810
    token = app.auth.create_pairing("mac1")["token"]
    web = app.auth.pairing_web_link(token)
    assert web.startswith("https://familiar.yoliyoli.uk/h/abcdefghijklmnop#join=")
    assert _decode_web_link(web) == decode_link(app.auth.pairing_link_for_device(token))  # 同一份 v/t/r/k/h
    assert _decode_web_link(web)["t"] == token and _decode_web_link(web)["h"] == app.keys.host_id


def test_pairing_web_link_is_empty_without_an_https_entry(app):
    """纯局域网 / 只开中继 / 本机回环核：没有 https 入口，web_link 是空串（端上继续只出二维码，不拿打不开的链接骗人）。"""
    app.cfg.public_url, app.cfg.public_url_kind = "", ""
    app.cfg.internet_url, app.cfg.cn_url = "", ""
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1", "192.168.5.9"], 18810
    token = app.auth.create_pairing("mac1")["token"]
    assert app.auth.pairing_web_link(token) == "" and app.auth.pairing_link_for_device(token).startswith("familiar://join#")


async def test_rpc_pairing_create_returns_web_link(client, app):
    """devices.pairing.create 的 web_link 跟着名册里的 https 入口走；TTL 一律 1 天（86400）。"""
    tok = app.auth.login("mac1", "macos")
    owner, _ = await connect(client, tok["access_token"])
    app.cfg.public_url, app.cfg.public_url_kind = "https://familiar.example.com", "public"
    app.cfg.internet_url, app.cfg.cn_url = "", ""
    _lan_entry(app)  # 第二条（public_url 清空）也要有入口才出得了链接
    r = (await owner.req("devices.pairing.create"))["result"]
    assert r["expires_in"] == 86400 and r["web_link"].startswith("https://familiar.example.com#join=")
    assert _decode_web_link(r["web_link"])["t"] == r["token"]
    app.cfg.public_url = ""
    r2 = (await owner.req("devices.pairing.create"))["result"]
    assert r2["web_link"] == "" and r2["link"].startswith("familiar://join#")
    await owner.ws.close()


# ---------- 二维码载荷：名册每档只带一条（二维码太密手机扫不出） ----------
def _stub_auth(roster, host_id="abcdefghijklmnop"):
    import types
    return types.SimpleNamespace(roster=lambda platform="", remote=False: roster,
                                 app=types.SimpleNamespace(keys=types.SimpleNamespace(pub_b64="A" * 43, host_id=host_id)))


def _stub_pairing(roster, host_id="abcdefghijklmnop"):
    """pairing_web_link / pairing_roster 用的替身：给的是**未截断**的配对名册（join_entries 之前那份）。"""
    import types
    return types.SimpleNamespace(roster=lambda platform="", remote=False: roster, pairing_roster=lambda platform="": roster,
                                 app=types.SimpleNamespace(keys=types.SimpleNamespace(pub_b64="A" * 43, host_id=host_id)))


_FULL_ROSTER = [
    {"url": "http://192.168.199.118:18810", "kind": "lan"}, {"url": "http://100.87.0.1:18810", "kind": "tailscale"},
    {"url": "https://familiar.yoliyoli.uk", "kind": "public"}, {"url": "https://familiar.203-0-113-7.sslip.io:8443", "kind": "public"},
    {"url": "https://relay.yoliyoli.uk/h/abcdefghijklmnop", "kind": "relay"}, {"url": "https://relay-b.yoliyoli.uk/h/abcdefghijklmnop", "kind": "relay"},
]


def test_pairing_link_keeps_lan_and_two_internet_entries_in_order():
    """局域网档、tailnet 单独一档、「出门也能连」那一档（公网 https + 中继）各留前几条：
    整份名册 6 条编进二维码太大，但只留一条局域网会让双网卡机器（见下一条）只发出默认路由那张网卡的地址。"""
    from pam.identity.auth import Auth

    payload = decode_link(Auth.pairing_link(_stub_auth(_FULL_ROSTER), "ppt_" + "A" * 32))
    # 局域网 1 条 + tailnet 单独一档 1 条 + 出门那一档 2 条（两条 https；中继排在它们后面，这一档满了就不带，握手后的完整名册会补上）
    assert [r["url"] for r in payload["r"]] == ["http://192.168.199.118:18810", "http://100.87.0.1:18810",
                                                "https://familiar.yoliyoli.uk", "https://familiar.203-0-113-7.sslip.io:8443"]
    assert [r["kind"] for r in payload["r"]] == ["lan", "tailscale", "public", "public"]
    assert payload["k"] == "A" * 43 and payload["h"] == "abcdefghijklmnop" and payload["v"] == 1


def test_pairing_link_keeps_every_lan_nic_and_dedupes():
    """双网卡 Mac（en0 家里 Wi-Fi + en1 公司网 / 有线 + 无线）：两张网卡的局域网地址都要留在二维码里——
    手机连哪张网卡都能扫进来。旧行为每档只留一条，只剩默认路由那张网卡的地址，手机连在另一张网卡上扫码必失败。"""
    from pam.identity.auth import join_entries

    ros = [{"url": "http://192.168.1.23:18810", "kind": "lan"},
           {"url": "http://192.168.1.23:18810", "kind": "lan"},   # 重复：只留一条
           {"url": "http://10.0.0.7:18810", "kind": "lan"},
           {"url": "http://172.20.1.2:18810", "kind": "lan"},
           {"url": "http://192.168.9.9:18810", "kind": "lan"},     # 局域网档第 4 条：超上限（3 条），截掉
           {"url": "http://100.87.0.1:18810", "kind": "tailscale"},
           {"url": "https://familiar.example.com", "kind": "public"},
           {"url": "https://relay.example.com/h/abcdefghijklmnop", "kind": "relay"},
           {"url": "https://edge.example.com", "kind": "public"}]  # 出门档第 3 条：超上限（2 条），截掉
    assert join_entries(ros) == [
        {"url": "http://192.168.1.23:18810", "kind": "lan"},
        {"url": "http://10.0.0.7:18810", "kind": "lan"},
        {"url": "http://172.20.1.2:18810", "kind": "lan"},
        {"url": "http://100.87.0.1:18810", "kind": "tailscale"},   # tailnet 单独一档，不跟局域网抢位子
        {"url": "https://familiar.example.com", "kind": "public"},
        {"url": "https://relay.example.com/h/abcdefghijklmnop", "kind": "relay"}]


def test_pairing_link_keeps_tailnet_out_of_the_lan_slots():
    """只有 tailnet 地址时它自己照样进得来（单独一档），不会因为「局域网档已经被占」被丢掉。"""
    from pam.identity.auth import join_entries

    ros = [{"url": "http://192.168.1.23:18810", "kind": "lan"}, {"url": "http://100.87.0.1:18810", "kind": "tailscale"}]
    assert join_entries(ros) == ros


def test_pairing_link_with_only_one_internet_entry_is_unchanged():
    from pam.identity.auth import Auth, join_entries

    ros = [{"url": "http://127.0.0.1:18810", "kind": "local"}, {"url": "http://192.168.5.9:18810", "kind": "lan"}, {"url": "https://relay.x.uk/h/abcdefghijklmnop", "kind": "relay"}]
    assert join_entries(ros) == ros  # 本机回环、局域网、公网 / 中继各占一档，都只有一条时原样
    assert join_entries([]) == []


def test_pairing_link_qr_stays_scannable_size():
    """二维码体积：整份名册（局域网 + tailnet + 公网 + 备用公网 + 中继 + 备用中继）要版本 18（89 模块），
    手机摄像头在正常距离下一个模块不到 2 px、扫不出，所以链接只带每档上限之内的入口（局域网 3 + tailnet 1 + 出门 2）。
    本用例钉住两条：① 典型名册（1 局域网 + tailnet + 2 出门）不超过版本 15（77 模块，纠错 L 的字节模式上限 520）；
    ② 最坏情况（3 + 1 + 2 = 6 条）明显短于整份名册，且不超过版本 18。
    每档只留 1 条时是版本 12（367 字节）——那是拿双网卡机器「只能扫到一张网卡」换来的，不再采用。"""
    from pam.identity.auth import Auth

    def entries_of(link):
        raw = link.split("#", 1)[1]
        return json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))["r"]

    link = Auth.pairing_link(_stub_auth(_FULL_ROSTER), "ppt_" + "A" * 32)
    assert len(link) <= 520, len(link)  # 版本 15、纠错 L 的字节模式上限
    worst = [{"url": "http://192.168.199.118:18810", "kind": "lan"}, {"url": "http://10.146.235.203:18810", "kind": "lan"},
             {"url": "http://172.20.146.240:18810", "kind": "lan"}, {"url": "http://100.87.0.1:18810", "kind": "tailscale"},
             {"url": "https://familiar.203-0-113-7.sslip.io:8443", "kind": "public"},
             {"url": "https://relay-b.yoliyoli.uk/h/abcdefghijklmnop", "kind": "relay"},
             {"url": "https://relay-c.yoliyoli.uk/h/abcdefghijklmnop", "kind": "relay"}]  # 出门档第 3 条：不带
    full = Auth.pairing_link(_stub_auth(worst), "ppt_" + "A" * 32)
    assert [r["kind"] for r in entries_of(full)] == ["lan", "lan", "lan", "tailscale", "public", "relay"]  # 3 局域网 + tailnet + 2 出门
    assert len(full) <= 660, len(full)  # 版本 18、纠错 L 的字节模式上限 858，这里连一半都不到
    if segno is not None:
        assert segno.make(link, error="L", boost_error=False).version <= 15
        assert segno.make(full, error="L", boost_error=False).version <= 18


def test_create_pairing_rejects_ttl_outside_domain_range(app):
    """领域层守卫（P1-6）：CLI / RPC / 端上谁调都逃不掉；非法值不落库、不占名额、不出令牌。"""
    from pam.identity.auth import PAIRING_TTL_MAX_S, PAIRING_TTL_S

    assert PAIRING_TTL_S == PAIRING_TTL_MAX_S == 86400  # 1 天，与端上「24 小时」文案一致
    for bad in (PAIRING_TTL_MAX_S + 1, 59, 0, -1, "1800", 1800.0, True):
        with pytest.raises(AuthError) as e:
            app.auth.create_pairing("mac1", ttl_s=bad)
        assert e.value.code == "bad_request" and "60" in str(e.value)
    assert app.auth.pairing_pending() == 0
    assert app.auth.create_pairing("mac1", ttl_s=PAIRING_TTL_MAX_S)["expires_in"] == PAIRING_TTL_MAX_S


async def test_cli_pair_ttl_is_clamped_to_pairing_ttl_max(app, capsys):
    """pam pair --ttl 100000 被钳到 PAIRING_TTL_MAX_S（86400），--ttl 1 抬到 60；不再有本地 3600 字面量。"""
    import argparse

    from pam import cli
    from pam.identity.auth import PAIRING_TTL_MAX_S

    await cli.cmd_pair(app, argparse.Namespace(ttl=100000, link_only=True, no_qr=True))
    assert capsys.readouterr().out.strip().startswith("familiar://join#")
    left = max(v["expires_at"] for v in app.auth._pairings().values()) / 1000 - time.time()
    assert PAIRING_TTL_MAX_S - 10 < left <= PAIRING_TTL_MAX_S

    await cli.cmd_pair(app, argparse.Namespace(ttl=1, link_only=True, no_qr=True))
    left = max(v["expires_at"] for v in app.auth._pairings().values()) / 1000 - time.time()
    assert 55 < left <= 60  # 抬到 60 秒下限，不因 CLI 传 1 秒就发出立刻过期的码
    assert app.auth.pairing_pending() == 1  # cli 再出一个就顶掉上一个，不占名额


def test_pair_ttl_help_text_follows_pairing_ttl_max():
    """argparse 帮助文案与领域层同界（60–86400），旧文案的 60–3600 不许留下。"""
    import argparse

    from pam import cli
    from pam.identity.auth import PAIRING_TTL_MAX_S, PAIRING_TTL_S

    parser = cli.build_parser()
    subs = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    ttl = next(a for a in subs.choices["pair"]._actions if a.dest == "ttl")
    assert ttl.default == PAIRING_TTL_S
    assert f"{cli.PAIR_TTL_MIN_S}–{PAIRING_TTL_MAX_S}" in ttl.help and "3600" not in ttl.help


def test_ipv6_hosts_are_bracketed_in_roster(app):
    """P2-1：IPv6 监听地址按 RFC 3986 补方括号，urlsplit 往返一致（两处拼装都要）。"""
    from urllib.parse import urlsplit

    app.cfg.public_url, app.cfg.public_url_kind = "", ""
    app.cfg.internet_url, app.cfg.cn_url = "", ""
    app.cfg.gw_port = 18810
    app.cfg.gw_hosts = ["::1", "fd7a:115c:a1e0::1"]
    urls = [r["url"] for r in app.auth.roster()]
    assert urls == ["http://[fd7a:115c:a1e0::1]:18810"], urls  # 回环不进名册的 lan 档
    assert urlsplit(urls[0]).hostname == "fd7a:115c:a1e0::1" and urlsplit(urls[0]).port == 18810

    app.cfg.gw_hosts = ["::1"]  # 只有回环时走 gw_hosts[0] 兜底那条拼装
    urls = [r["url"] for r in app.auth.roster()]
    assert urls == ["http://[::1]:18810"], urls
    assert urlsplit(urls[0]).hostname == "::1" and urlsplit(urls[0]).port == 18810


def test_open_base_skips_loopback_and_lan_unless_asked(app):
    """P1-4 / P1-3：open_base 默认既不给回环、也不给局域网 / tailnet（这些地址只在同一张 Wi-Fi 里通，
    拼进分享链接、发给别人就是 http://192.168.x.x 这种打不开的地址）；只有「给本机手机直接打开」的调用点显式 allow_lan=True。"""
    app.cfg.public_url, app.cfg.public_url_kind = "http://127.0.0.1:18820", ""
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1"], 18820
    app.cfg.internet_url, app.cfg.cn_url = "", ""
    assert app.access.mode() == "public"
    assert app.access.open_base() == ""
    assert app.access.open_base(prefer_public=True) == ""
    assert app.access.open_base(allow_lan=True) == ""

    app.cfg.gw_hosts = ["127.0.0.1", "192.168.5.9"]
    assert app.access.open_base() == ""  # 默认：局域网也不给（分享链接里绝不能出现 192.168.x.x）
    assert app.access.open_base(allow_lan=True) == "http://192.168.5.9:18820"  # 给本机手机打开：局域网最快
    assert "127.0.0.1" not in app.access.open_base(prefer_public=True, allow_lan=True)

    app.cfg.internet_url = "https://familiar.example.com"  # 有公网入口：默认就用它
    assert app.access.open_base() == "https://familiar.example.com"
    assert app.access.open_base(prefer_public=True) == "https://familiar.example.com"


def test_pairing_link_for_device_never_ships_loopback_when_reachable_entry_exists(app):
    """P1-3 的 Core 侧：pairing_link_for_device 等价 pairing_link(remote=True)，有 LAN 入口时把 127.0.0.1 从名册里去掉。"""
    app.cfg.public_url, app.cfg.public_url_kind = "http://127.0.0.1:18820", ""
    app.cfg.internet_url, app.cfg.cn_url = "", ""
    app.cfg.gw_port = 18820
    app.cfg.gw_hosts = ["127.0.0.1", "192.168.5.9"]
    token = app.auth.create_pairing("mac1")["token"]
    link = app.auth.pairing_link_for_device(token)
    assert link == app.auth.pairing_link(token, remote=True)
    payload = decode_link(link)
    assert payload["t"] == token
    assert [(r["kind"], r["url"]) for r in payload["r"]] == [("lan", "http://192.168.5.9:18820")]
    assert not any("127.0.0.1" in r["url"] or r["kind"] == "local" for r in payload["r"])


# ---------- 自审 9 条：每档留几条 / 名册只读一次 / 回环中继 / remote 名册 / platform 透传 / 中继未握手 ----------
def test_pairing_web_link_takes_entry_from_untruncated_roster():
    """public 与中继同档、这一档只留 2 条：https 入口排在两条中继后面时会被截断掉，
    web_link 必须仍然从**未截断**的配对名册里挑那条 https 入口（否则明明有网页入口却给不出网页链接）。"""
    from pam.identity.auth import Auth

    ros = [{"url": "https://relay-a.example/h/abcdefghijklmnop", "kind": "relay"},
           {"url": "https://relay-b.example/h/abcdefghijklmnop", "kind": "relay"},
           {"url": "https://familiar.example.com", "kind": "public"}]
    web = Auth.pairing_web_link(_stub_pairing(ros), "ppt_" + "A" * 32)
    assert web.startswith("https://familiar.example.com#join="), web
    assert len(json.loads(base64.urlsafe_b64decode(web.split("#join=", 1)[1] + "=" * (-len(web.split("#join=", 1)[1]) % 4)))["r"]) == 2  # 载荷仍是截断后的两条（中继）


def test_pairing_roster_drops_a_loopback_relay_but_core_roster_keeps_it(app):
    """自建中继挂在 127.0.0.1 的反代上：Core 自己的名册照旧列着它（本机核自己走 Noise 用得上），
    但发给别的设备的配对名册里一条回环都不带——别的设备打开 https://127.0.0.1/… 只会连到它自己那台机器。"""
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1", "192.168.5.9"], 18820
    app.cfg.public_url, app.cfg.public_url_kind = "", ""
    app.cfg.internet_url, app.cfg.cn_url = "", ""
    app.cfg.relay_url = "http://127.0.0.1:8787"
    app.cfg.relay_token_file = str(app.cfg.data_dir / "relay.token")
    assert app.cfg.relay_active
    assert [r["kind"] for r in app.auth.roster()] == ["lan", "relay"]  # 前提：Core 自己的名册里它还在
    roster = app.auth.pairing_roster()
    assert [(r["kind"], r["url"]) for r in roster] == [("lan", "http://192.168.5.9:18820")]  # 给别的设备：回环中继不留
    assert not any("127.0.0.1" in r["url"] for r in roster) and "127.0.0.1" not in json.dumps(roster)

    app.cfg.relay_url = "https://relay.example.com"  # 换成真能给出地址的中继：照样进配对名册
    assert [r["kind"] for r in app.auth.pairing_roster()] == ["lan", "relay"]
    app.cfg.gw_hosts = ["127.0.0.1", "192.168.5.9"]
    assert [r["kind"] for r in app.auth.pairing_roster()] == ["lan", "relay"]

    app.cfg.gw_hosts = ["127.0.0.1"]  # 只剩回环（名册里那条 local 在有别的入口时不给别的设备）
    assert [r["kind"] for r in app.auth.pairing_roster()] == ["relay"]


def test_redeem_pairing_roster_is_remote(app):
    """兑换加入码签发的那对令牌带的名册按 remote=True 生成（与 redeem_claim 一致）：
    Core 自己的名册里那条回环（public_url 指向 127.0.0.1 时会出现）不会跟着 hello_ok.auth 发到刚加入的手机上。"""
    app.cfg.public_url, app.cfg.public_url_kind = "http://127.0.0.1:18822", ""
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1", "192.168.5.9"], 18810
    app.cfg.internet_url, app.cfg.cn_url = "", ""
    assert [r["kind"] for r in app.auth.roster()] == ["lan", "local"]  # 前提：Core 自己的名册里确实有那条回环
    token = app.auth.create_pairing("mac1")["token"]
    out = app.auth.redeem_pairing(token, "phone", "android")
    assert [(r["kind"], r["url"]) for r in out["roster"]] == [("lan", "http://192.168.5.9:18810")]
    assert not any("127.0.0.1" in r["url"] or "::1" in r["url"] for r in out["roster"])


def test_pairing_roster_passes_platform_through(app):
    """公网明文入口（http://公网IP:端口）只下发给 android（NOISE_ENTRY_PLATFORMS）：pairing_roster 必须把 platform 透传下去，
    否则默认名册里永远没有这条入口，安卓也拿不到它。"""
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1", "192.168.5.9"], 18810
    app.cfg.public_url, app.cfg.public_url_kind = "", ""
    app.cfg.internet_url, app.cfg.cn_url = "http://93.184.216.34:28810", ""
    assert "http://93.184.216.34:28810" not in [r["url"] for r in app.auth.pairing_roster()]
    assert "http://93.184.216.34:28810" in [r["url"] for r in app.auth.pairing_roster("android")]


async def test_rpc_pairing_create_offers_the_plaintext_entry(client, app):
    """devices.pairing.create 的名册 = 默认名册 ∪ android 名册：公网明文入口也在里面（扫码的手机多半是安卓）。"""
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1", "192.168.5.9"], 18810
    app.cfg.public_url, app.cfg.public_url_kind = "", ""
    app.cfg.internet_url, app.cfg.cn_url = "http://93.184.216.34:28810", ""
    token = app.auth.login("mac1", "macos")
    owner, _ = await connect(client, token["access_token"])
    try:
        r = (await owner.req("devices.pairing.create"))["result"]
        assert "http://93.184.216.34:28810" in [x["url"] for x in r["roster"]]
        assert "http://93.184.216.34:28810" in [x["url"] for x in decode_link(r["link"])["r"]]
    finally:
        await owner.ws.close()


async def test_rpc_pairing_create_strips_public_and_relay_in_lan_mode(client, app):
    """「只局域网」时公网入口 / 中继进来的连接一律 403 lan_only：配对名册里先剔掉它们再判空——
    否则会签出一张扫码后必被拒的废码，网页链接也会指向一个打不开的 https 入口。"""
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1", "192.168.5.9"], 18810
    app.cfg.internet_url, app.cfg.cn_url = "https://familiar.example.com", ""
    app.cfg.public_url, app.cfg.public_url_kind = "", ""
    app.access.set_mode("lan")
    token = app.auth.login("mac1", "macos")
    owner, _ = await connect(client, token["access_token"])
    try:
        r = (await owner.req("devices.pairing.create"))["result"]
        assert [x["kind"] for x in r["roster"]] == ["lan"]
        assert [x["kind"] for x in decode_link(r["link"])["r"]] == ["lan"]
        assert r["web_link"] == ""  # 公网入口被剔掉：不给一条打开就被 403 的网页链接
        assert r["reachability"]["public"] == []
    finally:
        await owner.ws.close()


async def test_rpc_pairing_create_waits_for_relay_then_says_relay_connecting(client, app, monkeypatch, tmp_path):
    """名册里只剩中继、中继还没握上：先等（轮询 relay.status，最多 RELAY_WAIT_S），握不上就回
    relay_connecting + retry_after_s=3，不签发废码、不占待用名额；握上之后同一台设备再要就正常出码。"""
    from pam.entry import nodes_rpc

    monkeypatch.setattr(nodes_rpc, "RELAY_WAIT_S", 0.2)
    (tmp_path / "relay.token").write_text("relay-token")
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1"], 18820
    app.cfg.public_url, app.cfg.public_url_kind = "", ""
    app.cfg.internet_url, app.cfg.cn_url = "", ""
    app.cfg.relay_url, app.cfg.relay_token_file = "https://relay.example.com", str(tmp_path / "relay.token")
    assert app.cfg.relay_active and [r["kind"] for r in app.auth.pairing_roster()] == ["relay"]

    class Relay:  # 只报状态，不真连：握没握上由用例控制
        connected, reads = False, 0

        def status(self):
            Relay.reads += 1
            return {"connected": self.connected, "error": ""}

    relay = Relay()
    monkeypatch.setattr(app, "self_relay", relay)
    token = app.auth.login("mac1", "macos")
    owner, _ = await connect(client, token["access_token"])
    try:
        res = await owner.req("devices.pairing.create")
        assert res["ok"] is False and res["error"]["code"] == "relay_connecting", res
        assert res["error"]["retry_after_s"] == 3
        assert relay.reads > 1  # 真的等了（轮询过），不是看一眼就回
        assert app.auth.pairing_pending() == 0  # 不白占 5 个名额

        relay.connected = True  # 中继握上了：同一台设备再要就正常签发
        r = (await owner.req("devices.pairing.create"))["result"]
        assert [x["kind"] for x in r["roster"]] == ["relay"]
        assert [x["kind"] for x in decode_link(r["link"])["r"]] == ["relay"]
        assert r["reachability"]["relay"]["state"] == "connected"
        assert r["web_link"] == ""  # 中继永远不当网页链接
    finally:
        await owner.ws.close()


def _relay_only_roster(app, monkeypatch, tmp_path, status):
    """把名册压成「只剩中继」并塞一个只报状态的假 self_relay：握没握上 / 出没出错由用例决定。"""
    from pam.entry import nodes_rpc

    monkeypatch.setattr(nodes_rpc, "RELAY_WAIT_S", 0.05)  # 等的时间压到最短，用例只验判定结果
    (tmp_path / "relay.token").write_text("relay-token")
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1"], 18820
    app.cfg.public_url, app.cfg.public_url_kind = "", ""
    app.cfg.internet_url, app.cfg.cn_url = "", ""
    app.cfg.relay_url, app.cfg.relay_token_file = "https://relay.example.com", str(tmp_path / "relay.token")

    class Relay:
        reads = 0

        def status(self):
            Relay.reads += 1
            return dict(status)

    relay = Relay()
    monkeypatch.setattr(app, "self_relay", relay)
    assert [r["kind"] for r in app.auth.pairing_roster()] == ["relay"]  # 前提：名册里只剩中继
    return relay


async def test_rpc_pairing_create_says_relay_connecting_while_relay_handshakes(client, app, monkeypatch, tmp_path):
    """名册里只剩中继、中继还在握手（reachability.relay.state == "connecting"）：回 relay_connecting + retry_after_s=3。
    这一支是「等一会自己就好」，端上按 retry_after_s 重试即可；不签发、不占名额。"""
    relay = _relay_only_roster(app, monkeypatch, tmp_path, {"connected": False, "error": ""})
    token = app.auth.login("mac1", "macos")
    owner, _ = await connect(client, token["access_token"])
    try:
        res = await owner.req("devices.pairing.create")
        assert res["ok"] is False and res["error"]["code"] == "relay_connecting", res
        assert res["error"]["retry_after_s"] == 3
        assert relay.reads >= 1  # 真的看过中继状态，不是凭空回码
        assert app.auth.pairing_pending() == 0  # 不签发、不占 5 个待用名额
    finally:
        await owner.ws.close()


async def test_rpc_pairing_create_says_relay_unavailable_when_relay_errored(client, app, monkeypatch, tmp_path):
    """名册里只剩中继、中继连过但出错（reachability.relay.state == "error"）：回 relay_unavailable，
    不再冒充满语义的 relay_connecting——那会把「重试也不会自己好」说成「正在连接，几秒后重试」。
    message 说明通道出错、可在设备页打开 / 修复「在外面也能连回电脑」；不签发、不占名额、不带 retry_after_s。"""
    _relay_only_roster(app, monkeypatch, tmp_path, {"connected": False, "error": "relay_unreachable"})
    token = app.auth.login("mac1", "macos")
    owner, _ = await connect(client, token["access_token"])
    try:
        res = await owner.req("devices.pairing.create")
        assert res["ok"] is False, res
        err = res["error"]
        assert err["code"] == "relay_unavailable", res
        assert err["code"] != "relay_connecting"  # 两条线路回的是不同的码
        assert "retry_after_s" not in err  # 不引导端上重试：链路出错不会自己好
        assert "在外面也能连回电脑" in err["message"] and "relay_unreachable" in err["message"]
        assert app.auth.pairing_pending() == 0
    finally:
        await owner.ws.close()


async def test_rpc_pairing_create_reads_the_roster_once(client, app, monkeypatch):
    """一次 RPC 只读一次名册：换 Wi-Fi 的那一瞬间名册会在两次读之间变，
    link / web_link / reachability 各读一份就会拼出「名册里有局域网、链接里没有」的废码。"""
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1", "192.168.5.9"], 18810
    app.cfg.internet_url, app.cfg.cn_url = "https://familiar.example.com", ""
    app.cfg.public_url, app.cfg.public_url_kind = "", ""
    calls, real = [], app.auth.pairing_roster

    def drifting(platform=""):
        out = real(platform)
        calls.append(platform)
        app.cfg.gw_hosts = ["127.0.0.1", "192.168.9.9"]  # 第一次读之后换 Wi-Fi
        return out

    monkeypatch.setattr(app.auth, "pairing_roster", drifting)
    token = app.auth.login("mac1", "macos")
    owner, _ = await connect(client, token["access_token"])
    try:
        r = (await owner.req("devices.pairing.create"))["result"]
        assert calls == ["android"]  # 只读一次（android 那份是默认那份的超集）
        assert [x["url"] for x in r["roster"]] == ["http://192.168.5.9:18810", "https://familiar.example.com"]
        assert [x["url"] for x in decode_link(r["link"])["r"]] == ["http://192.168.5.9:18810", "https://familiar.example.com"]
        assert r["reachability"]["lan"] == ["http://192.168.5.9:18810"]
        assert r["web_link"].startswith("https://familiar.example.com#join=")
    finally:
        await owner.ws.close()


# ---------- 加入载荷可选带算力链接码 s（CONTRACT-1plusn §3.1 / WP-1 1.1） ----------
def test_join_payload_share_code_is_optional_and_backward_compatible(app):
    """不传 share_code：载荷仍是 {v, t, r, k, h} 五个键（老端、老链接逐字节不变）；
    传了才多一个 s。解码方（任何一端）遇到不认识的键不许报错。"""
    from pam.identity.auth import join_payload

    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1", "192.168.5.9"], 18810
    plain, _ = join_payload(app.auth, "ppt_x")
    assert set(plain) == {"v", "t", "r", "k", "h"} and "s" not in plain
    with_code, _ = join_payload(app.auth, "ppt_x", share_code="FAMILIAR-7K2Q-M9XD-4TAB-RW3H")
    assert set(with_code) == {"v", "t", "r", "k", "h", "s"}
    assert with_code["s"] == "FAMILIAR-7K2Q-M9XD-4TAB-RW3H"
    assert {k: v for k, v in with_code.items() if k != "s"} == plain  # 除了多一个 s，其余逐字段相同
    # 空串 = 不写这个键（端上拿到的就是老载荷）
    assert "s" not in join_payload(app.auth, "ppt_x", share_code="")[0]


async def test_rpc_pairing_create_passes_share_code_into_the_link(client, app):
    """devices.pairing.create 收可选 share_code：编进 familiar:// 链接与 web 链接的载荷 s，
    配一次就同时拿到「连哪台 1」和「用哪份算力」；不传时链接里没有 s（向后兼容）。"""
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1", "192.168.5.9"], 18810
    app.cfg.internet_url, app.cfg.cn_url = "https://familiar.example.com", ""
    app.cfg.public_url, app.cfg.public_url_kind = "", ""
    token = app.auth.login("mac1", "macos")
    owner, _ = await connect(client, token["access_token"])
    try:
        plain = (await owner.req("devices.pairing.create"))["result"]
        assert "s" not in decode_link(plain["link"]), plain["link"]
        assert "#join=" in plain["web_link"] and "s" not in json.loads(base64.urlsafe_b64decode(
            plain["web_link"].split("#join=", 1)[1] + "=" * (-len(plain["web_link"].split("#join=", 1)[1]) % 4)))
        got = (await owner.req("devices.pairing.create", {"share_code": "  FAMILIAR-7K2Q-M9XD-4TAB-RW3H  "}))["result"]
        assert decode_link(got["link"])["s"] == "FAMILIAR-7K2Q-M9XD-4TAB-RW3H"  # 首尾空白剪掉
        raw = got["web_link"].split("#join=", 1)[1]
        assert json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))["s"] == "FAMILIAR-7K2Q-M9XD-4TAB-RW3H"
        assert decode_link(got["link"])["t"] == got["token"]
        # 端上真能照这条链接加入：s 只是搭车的附加信息，不改变兑换语义
        joined = await noise_hello(client, {"type": "hello", "stream_modes": ["v2"], "pairing_token": decode_link(got["link"])["t"],
                                            "node_id": "phone", "platform": "android", "last_name": "Pixel", "last_seq": 0}, got["core_pub"])
        assert joined["type"] == "hello_ok", joined
        # 空串 / 只有空白 = 不写 s；**给了键但不是字符串**（含 null / false / 0 / [] / {}）一律 bad_request——
        # 不能被 `x or ""` 吞成空串，否则坏请求照常签发、白占一个待用名额
        assert "s" not in decode_link((await owner.req("devices.pairing.create", {"share_code": "   "}))["result"]["link"])
        before = app.auth.pairing_pending()
        for bad in (123, 0, 0.0, False, True, None, ["x"], {"a": 1}, "F" * 201, "a\nb"):
            res = await owner.req("devices.pairing.create", {"share_code": bad})
            assert res["error"]["code"] == "bad_request", (bad, res)
            assert app.auth.pairing_pending() == before, f"坏值不该签发令牌、也不该占名额：{bad!r}"
    finally:
        await owner.ws.close()


async def test_cli_pair_takes_share_code_from_arg_not_env(app, capsys, monkeypatch):
    """`pam pair --share-code` 是唯一入口：cmd_pair 只认 argv 里的 share_code，**自己不读环境**。
    （环境变量在 cli.main() 里由 `_with_share_code` 落成参数——见下面两条，转交常驻 Core 时才不会丢。）"""
    import argparse

    from pam import cli

    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1"], 18820
    app.lan_hosts = []
    app.cfg.relay_url = ""
    monkeypatch.setenv("PAM_SHARE_CODE", "FAMILIAR-EEEE-FFFF-GGGG-HHHH")
    await cli.cmd_pair(app, argparse.Namespace(ttl=86400, link_only=True, no_qr=True))
    assert "s" not in decode_link(capsys.readouterr().out.strip()), "cmd_pair 不许自己读环境（那会让常驻 Core 的残留环境串味）"
    await cli.cmd_pair(app, argparse.Namespace(ttl=86400, link_only=True, no_qr=True, share_code="FAMILIAR-AAAA-BBBB-CCCC-DDDD"))
    assert decode_link(capsys.readouterr().out.strip())["s"] == "FAMILIAR-AAAA-BBBB-CCCC-DDDD"


async def test_env_share_code_reaches_the_link_through_the_resident_core(app, capsys, monkeypatch):
    """常驻 Core 在跑时，`PAM_SHARE_CODE=X pam pair` 也要带上 s=X（2026-12-15 codex 复审 P1）。

    那条路径是：CLI 入口在**转交之前**把环境变量落成显式 `--share-code`（cli._with_share_code），
    转交只传 argv（cli_local.run 的 body = {"argv": argv}），常驻 Core 再按 argv 解析、执行 cmd_pair。
    这里就把这条路走一遍：入口改写 → 按改写后的 argv 重新解析（= Core 侧 run_in_core 做的事）→ 出链接。"""
    from pam import cli

    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1"], 18820
    app.lan_hosts = []
    app.cfg.relay_url = ""
    monkeypatch.setenv("PAM_SHARE_CODE", "  FAMILIAR-EEEE-FFFF-GGGG-HHHH  ")
    parser = cli.build_parser()
    argv = ["pair", "--link-only"]
    entered, forwarded = cli._with_share_code(parser.parse_args(argv), argv)
    assert entered.share_code == "FAMILIAR-EEEE-FFFF-GGGG-HHHH", "入口没把环境变量落成参数"
    assert forwarded == ["pair", "--link-only", "--share-code", "FAMILIAR-EEEE-FFFF-GGGG-HHHH"], forwarded
    await cli.cmd_pair(app, parser.parse_args(forwarded))  # = 常驻 Core 按 argv 再解析一次
    assert decode_link(capsys.readouterr().out.strip())["s"] == "FAMILIAR-EEEE-FFFF-GGGG-HHHH"
    # 显式参数优先：给了 --share-code 就不看环境
    argv = ["pair", "--link-only", "--share-code", "FAMILIAR-1111-2222-3333-4444"]
    _, forwarded = cli._with_share_code(parser.parse_args(argv), argv)
    assert forwarded == argv
    # 别的子命令不插参数（否则 argparse 会报「不认识的参数」）；环境空着时也不插
    monkeypatch.setenv("PAM_SHARE_CODE", "FAMILIAR-X")
    argv = ["doctor"]
    _, forwarded = cli._with_share_code(parser.parse_args(argv), argv)
    assert forwarded == argv
    monkeypatch.delenv("PAM_SHARE_CODE")
    _, forwarded = cli._with_share_code(parser.parse_args(["pair"]), ["pair"])
    assert forwarded == ["pair"]


async def test_daemon_env_never_leaks_into_a_later_pair(app, capsys, monkeypatch):
    """反方向（串味）：安装脚本无 systemd 启动的常驻 Core 会继承安装时的环境。**不带码**的 `pam pair`
    产出的链接里不能再有上次安装的算力码——cmd_pair 不读环境，这条就守着它。"""
    import argparse

    from pam import cli

    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1"], 18820
    app.lan_hosts = []
    app.cfg.relay_url = ""
    monkeypatch.setenv("PAM_SHARE_CODE", "FAMILIAR-LEAK-LEAK-LEAK-LEAK")  # 常驻进程残留的环境
    await cli.cmd_pair(app, argparse.Namespace(ttl=86400, link_only=True, no_qr=True))  # 这次命令行没带码
    assert "s" not in decode_link(capsys.readouterr().out.strip())


# ---------- CLI 侧：超长算力码在签发之前就被拒，二维码画不下要降级（2026-12-15 codex 复审） ----------
async def test_cli_pair_rejects_a_too_long_share_code_before_signing(app, capsys):
    """2000 字的 s 会让 segno 抛 DataOverflowError，而那时令牌已经签好、上一条已被作废，用户连链接都拿不到。
    所以校验必须在 create_pairing **之前**：报错退出，待用名额一个都不占。"""
    import argparse

    from pam import cli
    from pam.identity.auth import SHARE_CODE_MAX

    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1"], 18820
    app.cfg.relay_url = ""
    before = app.auth.pairing_pending()
    for bad in ("F" * (SHARE_CODE_MAX + 1), "F" * 2000, "line\nbreak"):
        with pytest.raises(SystemExit) as e:
            await cli.cmd_pair(app, argparse.Namespace(ttl=86400, link_only=False, no_qr=True, share_code=bad))
        assert e.value.code and "share_code" in str(e.value.code), e.value.code
    assert app.auth.pairing_pending() == before, "校验在签发之前：一个待用名额都不许占"
    assert "familiar://join#" not in capsys.readouterr().out


async def test_cli_pair_degrades_to_a_link_when_the_qr_is_too_big(app, capsys, monkeypatch):
    """二维码编不下（segno 的 DataOverflowError）时：不炸、令牌照签、链接照旧打印 + 一句「手动复制」。"""
    import argparse

    from pam import cli

    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1"], 18820
    app.cfg.relay_url = ""

    segno = pytest.importorskip("segno")  # 装了这个才谈得上「二维码编不下」

    def boom(data: str) -> str:
        raise segno.DataOverflowError("Data too large. No (Micro) QR Code can handle the provided data")

    monkeypatch.setattr(cli, "qr_text", boom)  # 模拟真的编不下（段里那张码太大）
    await cli.cmd_pair(app, argparse.Namespace(ttl=86400, link_only=False, no_qr=False))
    printed = capsys.readouterr().out
    link = next(x for x in printed.splitlines() if x.startswith("familiar://join#"))
    assert decode_link(link)["t"].startswith("ppt_"), "链接照旧是有效的加入链接"
    assert "画不成二维码" in printed and "手动复制" in printed, printed
    assert app.auth.pairing_pending() == 1


def test_qr_text_returns_empty_instead_of_raising_on_oversize():
    """qr_text 自己也不许把「太大」抛给调用方：返回空串 = 没有二维码（调用方只打印链接）。"""
    from pam import cli

    assert cli.qr_text("familiar://join#" + "A" * 4000) == ""
    assert cli.qr_text("familiar://join#short")  # 正常内容照旧出码
