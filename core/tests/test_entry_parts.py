# X38：握手回包（hello_ok）和 /v1/health 的字段由各域登记一段、网关合并。这里钉三件事：
#   ① hello_ok 的键集合（web / android / macos 各一份；core 平台另一份）和重构前一字不差，值里随时间变的只比类型；
#   ② 两个域交同名字段 → 登记时就报 PartClash（Core 起不来）；连接本身的键各域不许再交；
#   ③ 网关装配运输、健康和领域路由，静态页兜底排在最后。
# health 三种调用方（未认证 / 已认证 / 本机）的键集合另见 test_health_public.py。
# 跑：REMOTE_HOST=daheng REMOTE_PYTEST_FILES="tests/test_entry_parts.py" bash ops/release/tools/remote_test.sh core
import json

import pytest

from pam.entry import entry_parts
from pam.entry.entry_parts import HELLO, Parts, PartClash, Who
from pam.entry.gateway import Gateway, MIN_CLIENT_PROTO, PROTO
from test_gateway import WS, client, login  # noqa: F401  （client 是夹具）

# 重构前 session() 里手写字典的键全集（reset / reset_reason / restarting / auth 是条件键，另测）
HELLO_KEYS = {"type", "core_id", "role", "epoch", "seq", "proto", "min_proto", "started_at", "host_id", "soul", "status", "modules", "roster",
              "voice", "disk", "deps", "credential_masking", "naming_asked", "now_ms", "client_config",
              "active_streams"}  # stream v2：始终带本 Core 正在写的消息（proto/CONTRACT.md「临时消息流 v2」）
VOICE_KEYS = {"asr_models", "server", "client"}


async def hello_of(client, app, platform: str, node_id: str, **extra):
    tok = (await login(client, app, node_id=node_id, platform=platform))["access_token"]
    w = WS(await client.ws_connect("/v1/ws"))
    await w.send({"type": "hello", "stream_modes": ["v2"], "access_token": tok, "node_id": node_id, "platform": platform, "last_seq": 0, **extra})
    ok = await w.until(lambda f: f.get("type") in ("hello_ok", "error"))
    await w.ws.close()
    return ok


@pytest.mark.parametrize("platform", ["web", "android", "macos"])
async def test_hello_ok_keys_per_platform(client, app, platform):
    ok = await hello_of(client, app, platform, f"{platform}-1")
    assert ok["type"] == "hello_ok" and set(ok) == HELLO_KEYS
    assert set(ok["voice"]) == VOICE_KEYS
    assert ok["proto"] == PROTO and ok["min_proto"] == MIN_CLIENT_PROTO
    assert isinstance(ok["epoch"], str) and isinstance(ok["seq"], int) and isinstance(ok["started_at"], int) and isinstance(ok["now_ms"], int)
    assert isinstance(ok["soul"], dict) and isinstance(ok["status"], list) and isinstance(ok["modules"], (list, dict))
    assert isinstance(ok["roster"], list) and isinstance(ok["disk"], dict) and isinstance(ok["deps"], dict)
    assert isinstance(ok["credential_masking"], bool) and isinstance(ok["naming_asked"], bool) and isinstance(ok["client_config"], dict)
    assert ok["active_streams"] == [] and "stream_modes" not in ok
    assert ok["host_id"] == app.keys.host_id and ok["core_id"] == app.cfg.core_id and ok["role"] == app.cfg.core_role


async def test_hello_ok_conditional_keys(client, app):
    ok = await hello_of(client, app, "macos", "mac-2", last_seq=10**9)  # 比 Core 还大的 seq：全量重拉
    assert ok["reset"] is True and ok["reset_reason"] == "seq" and set(ok) == HELLO_KEYS | {"reset", "reset_reason"}


async def test_core_peer_hello_ok_has_identity_fields_only(app, monkeypatch):
    """core 平台（Familiar 互联的对端）：只回身份握手那几个字段；不再多回 term:0（对端 link.py 用 response.get("term", 0)）。"""
    from pam.identity import trust

    gw = Gateway(app, None)
    sent = []

    class FakeWs:
        closed = False

        async def send_str(self, s):
            sent.append(json.loads(s))

        async def send_json(self, o):
            sent.append(o)

        async def close(self, code=1000):
            self.closed = True

    monkeypatch.setattr(trust, "authenticate", lambda app_, hello, origin, noise_pub, credential=None: (
        {"platform": "core", "node_id": "peer-core"}, {"access_token": "tok", "expires_in": 86400, "server_proof": "proof"}, {}))

    async def frames():
        return
        yield  # 空的异步生成器：会话循环立刻结束

    await gw.session(FakeWs(), {"type": "hello"}, frames(), "127.0.0.1", False, "lan")
    ok = sent[0]
    assert ok["type"] == "hello_ok" and "term" not in ok
    assert set(ok) == {"type", "core_id", "role", "epoch", "seq", "access_token", "expires_in", "server_proof"}


def test_same_key_from_two_domains_fails_at_registration():
    parts = Parts("hello_ok", frozenset({"type"}))
    parts.register("voice", lambda app, who: {}, keys=("voice",))
    with pytest.raises(PartClash, match="同时登记"):
        parts.register("tts", lambda app, who: {}, keys=("voice", "tts"))
    with pytest.raises(PartClash, match="连接本身"):
        parts.register("conn", lambda app, who: {}, keys=("type",))
    with pytest.raises(PartClash, match="登记了两次"):
        parts.register("voice", lambda app, who: {}, keys=("other",))


def test_merge_rejects_clashing_or_unregistered_keys():
    who = Who(origin=None)
    parts = Parts("health", frozenset({"ok"}))
    parts.register("a", lambda app, w: {"x": 1}, keys=("x",))
    parts.register("dyn", lambda app, w: {"x": 2}, keys=None)  # 动态键：登记时查不了，合并时报
    with pytest.raises(PartClash, match="同时给出"):
        parts.merge(None, who, {"ok": True})
    parts2 = Parts("health", frozenset({"ok"}))
    parts2.register("a", lambda app, w: {"x": 1, "sneaky": 2}, keys=("x",))
    with pytest.raises(PartClash, match="没登记"):
        parts2.merge(None, who, {"ok": True})
    parts3 = Parts("health", frozenset({"ok"}))
    parts3.register("a", lambda app, w: {"ok": False}, keys=None)  # 覆盖网关自己的键
    with pytest.raises(PartClash, match="同时给出"):
        parts3.merge(None, who, {"ok": True})


def test_real_registries_have_no_clash_and_cover_every_hello_key():
    declared = {k for _, _, keys in HELLO._parts for k in (keys or ())}
    assert declared | entry_parts.HELLO_OWN >= HELLO_KEYS
    assert not (declared & entry_parts.HELLO_OWN)
    assert HELLO.names() == list(dict.fromkeys(HELLO.names()))
    assert entry_parts.HEALTH_PUBLIC_KEYS >= {"ok", "core_id", "role", "host_id", "proto", "min_proto"}


async def test_gateway_registers_transport_health_and_domain_routes(app):
    gw = Gateway(app, None)
    routes = list(gw.make_app().router.routes())
    handlers = {(r.method, r.resource.canonical): r.handler for r in routes}
    assert handlers[("GET", "/v1/ws")] == gw.h_ws
    assert handlers[("GET", "/v1/noise")] == gw.h_noise
    assert handlers[("GET", "/v1/health")] == gw.h_health
    assert handlers[("GET", "/{tail}")] == gw.h_static
    assert {("POST", "/v1/uploads"), ("GET", "/v1/artifacts/{id}/raw"), ("GET", "/v1/exports/{id}")} <= set(handlers)
    assert len(handlers) == len(routes)  # 不重复登记同一个 method/path
    assert routes[-1].handler == gw.h_static  # 领域路由先于 SPA 兜底
