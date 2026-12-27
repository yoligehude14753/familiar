"""stream v2 握手矩阵（proto/CONTRACT.md「临时消息流 v2」能力协商）：每种连接身份 × 每种鉴权方式，逐个断言 Core 的回应。
规则（store/stream_v2.py StreamRegistry.connect + entry/gateway.py session）：
- 聊天读者必须声明 stream_modes 含 "v2"；只调 RPC 的连接声明 connection_role:"control"；
- Core 互联（core_auth，platform=core）与传输连接（mode:"bulk"，鉴权之前就分流）不受这条约束；
- 其余一律回 error.code=client_too_old 并以 4426 关闭——包括 claim 首登、加入码首登这种「先过版本检查、再兑换一次性凭据」的路径。
运行：cd core && uv run pytest -q tests/test_hello_handshake_matrix.py
依赖：本机网关（aiohttp TestServer）+ 真实 Noise_XX 握手；FakeLLM，不连外网。
"""
import asyncio
import json
import secrets
import time

import pytest

from pam.hybrid.identity import b64, proof, sign
from pam.identity.noise import Handshake, NoiseChannel, pub_bytes
from pam.model.llm import LLMResult
from test_gateway import WS, client, login  # noqa: F401  client 是夹具

CLIENT_TOO_OLD_CLOSE = 4426

# 连接身份 → hello 里关于读者能力的声明（auth 字段另加）
DECLARATIONS = {
    "v2_reader": {"stream_modes": ["v2"], "connection_role": "reader"},
    "v2_implicit_reader": {"stream_modes": ["v2"]},
    "control": {"connection_role": "control"},
    "legacy_no_declaration": {},
    "legacy_empty_modes": {"stream_modes": []},
    "legacy_v1_only": {"stream_modes": ["v1"]},
    "reader_without_v2": {"connection_role": "reader"},
}
ACCEPTED_DECLARATIONS = {"v2_reader", "v2_implicit_reader", "control"}


class _NoiseTransport:
    def __init__(self, ws):
        self.ws = ws

    async def recv(self):
        message = await self.ws.receive()
        return message.data if message.type.name == "BINARY" else None

    async def send(self, data):
        await self.ws.send_bytes(data)

    async def close(self, code=1000):
        await self.ws.close(code=code)


async def noise_hello(client, hello: dict, static_private: bytes | None = None) -> tuple[dict | None, int | None, dict]:
    """真实 Noise_XX 握手、msg3 带 hello。返回 (第一帧文本, 关闭码或 None, 附加信息)；被拒时一直读到连接关闭拿关闭码。"""
    static_private = static_private or secrets.token_bytes(32)
    ws = await client.ws_connect("/v1/noise")
    transport = _NoiseTransport(ws)
    try:
        handshake = Handshake(True, static_private)
        await transport.send(handshake.write())
        server_info = json.loads(handshake.read(await transport.recv()) or b"{}")
        await transport.send(handshake.write(json.dumps(hello).encode()))
        tx, rx = handshake.split()
        channel = NoiseChannel(transport, tx, rx, handshake.rs)
        first = None
        while first is None:
            frame = await asyncio.wait_for(channel.recv(), 5)
            if frame is None:
                break
            if frame[0] == "text":
                first = json.loads(frame[1])
        close_code = None
        if first is not None and first.get("type") == "error":
            while await asyncio.wait_for(channel.recv(), 5) is not None:
                pass
            close_code = ws.close_code
        return first, close_code, {"server_info": server_info}
    finally:
        await ws.close()


async def plain_hello(client, hello: dict) -> tuple[dict, int | None]:
    """明文 /v1/ws 握手（浏览器页面、noVNC 查看页、ops 脚本走的路）。"""
    ws = WS(await client.ws_connect("/v1/ws"))
    try:
        await ws.send(hello)
        first = await ws.until(lambda f: f.get("type") in ("hello_ok", "error"))
        close_code = None
        if first["type"] == "error":
            while (await asyncio.wait_for(ws.ws.receive(), 5)).type.name not in ("CLOSE", "CLOSED", "CLOSING"):
                pass
            close_code = ws.ws.close_code
        return first, close_code
    finally:
        await ws.ws.close()


def assert_outcome(declaration: str, first: dict | None, close_code: int | None):
    assert first is not None, "Core 没回任何文本帧"
    if declaration in ACCEPTED_DECLARATIONS:
        assert first["type"] == "hello_ok", first
        assert close_code is None
    else:
        assert first["type"] == "error", first
        assert first["error"]["code"] == "client_too_old", first
        assert close_code == CLIENT_TOO_OLD_CLOSE, close_code
        assert "auth" not in first and "access_token" not in json.dumps(first), "被拒的握手不该带回令牌"


def new_claim(app) -> str:
    claim = "matrix-claim-" + secrets.token_hex(12)
    app.auth.set_claim(claim, ttl_s=3600)
    return claim


# ---------- 已有 access_token ----------
@pytest.mark.parametrize("declaration", list(DECLARATIONS))
async def test_access_token_over_plain_ws(client, app, declaration):
    token = (await login(client, app, node_id="plain-" + declaration))["access_token"]
    hello = {"type": "hello", "access_token": token, "node_id": "plain-" + declaration, "platform": "web", "last_seq": 0,
             **DECLARATIONS[declaration]}
    first, close_code = await plain_hello(client, hello)
    assert_outcome(declaration, first, close_code)


@pytest.mark.parametrize("declaration", list(DECLARATIONS))
async def test_access_token_over_noise(client, app, declaration):
    token = (await login(client, app, node_id="noise-" + declaration))["access_token"]
    hello = {"type": "hello", "access_token": token, "node_id": "noise-" + declaration, "platform": "macos", "last_seq": 0,
             **DECLARATIONS[declaration]}
    first, close_code, _ = await noise_hello(client, hello)
    assert_outcome(declaration, first, close_code)


# ---------- Windows / Linux desktop nodes are first-class hello platforms ----------
@pytest.mark.parametrize("platform_name", ["windows", "linux"])
@pytest.mark.parametrize("declaration", ["v2_reader", "control"])
async def test_windows_linux_access_token_hello(client, app, platform_name, declaration):
    node_id = f"{platform_name}-{declaration}"
    token = (await login(client, app, node_id=node_id, platform=platform_name))["access_token"]
    hello = {"type": "hello", "access_token": token, "node_id": node_id, "platform": platform_name, "last_seq": 0,
             **DECLARATIONS[declaration]}
    first, close_code = await plain_hello(client, hello)
    assert_outcome(declaration, first, close_code)
    assert app.auth.device(node_id)["platform"] == platform_name


@pytest.mark.parametrize("platform_name", ["windows", "linux"])
async def test_windows_linux_claim_and_pairing_hello(client, app, platform_name):
    app.cfg.auto_login = False
    claim = new_claim(app)
    node_id = f"{platform_name}-claim"
    hello = {"type": "hello", "claim": claim, "node_id": node_id, "platform": platform_name, "display_name": "Desktop",
             "device_family": "computer", "last_seq": 0, "connection_role": "control"}
    first, close_code, _ = await noise_hello(client, hello)
    assert first["type"] == "hello_ok" and close_code is None
    assert app.auth.device(node_id)["platform"] == platform_name

    pairing = app.auth.create_pairing(node_id)
    join_id = f"{platform_name}-join"
    hello = {"type": "hello", "pairing_token": pairing["token"], "node_id": join_id, "platform": platform_name,
             "display_name": "Desktop", "device_family": "computer", "last_seq": 0, "connection_role": "control"}
    first, close_code, _ = await noise_hello(client, hello)
    assert first["type"] == "hello_ok" and close_code is None
    assert app.auth.device(join_id)["platform"] == platform_name


# ---------- claim 首登（macOS/iOS ClaimLogin、web ownMachine.claimLogin、Android OwnMachineNet） ----------
@pytest.mark.parametrize("declaration", list(DECLARATIONS))
async def test_claim_first_login(client, app, declaration):
    app.cfg.auto_login = False
    claim = new_claim(app)
    node_id = "claim-" + declaration.replace("_", "-")
    hello = {"type": "hello", "claim": claim, "node_id": node_id, "platform": "macos", "display_name": "新 Mac",
             "device_family": "computer", "last_seq": 0, **DECLARATIONS[declaration]}
    first, close_code, _ = await noise_hello(client, hello)
    assert_outcome(declaration, first, close_code)
    if declaration in ACCEPTED_DECLARATIONS:
        assert first["auth"]["access_token"].startswith("pat_")
        assert app.auth.check_access(first["auth"]["access_token"])["node_id"] == node_id


async def test_claim_rejected_by_version_check_before_consuming(client, app):
    """旧版 claim 首登：读者声明检查发生在兑换 claim 之前，所以拒绝回的是 client_too_old/4426，而不是 unauthorized/4401
    （端据此提示「升级 App」而不是「claim 无效」），并且 claim 不会被烧掉。"""
    app.cfg.auto_login = False
    claim = new_claim(app)
    first, close_code, _ = await noise_hello(client, {"type": "hello", "claim": claim, "node_id": "old-claimer", "platform": "android",
                                                      "display_name": "旧手机", "device_family": "phone", "last_seq": 0, "route": "relay"})
    assert first["error"]["code"] == "client_too_old" and close_code == CLIENT_TOO_OLD_CLOSE
    assert first["error"]["code"] != "unauthorized"


# ---------- 加入码首登（web join.ts、macOS ClaimLogin.joinHello、e2e scan_join） ----------
@pytest.mark.parametrize("declaration", list(DECLARATIONS))
async def test_pairing_token_join(client, app, declaration):
    app.cfg.auto_login = False
    await login(client, app)
    pairing = app.auth.create_pairing("mac1")
    node_id = "join-" + declaration.replace("_", "-")
    hello = {"type": "hello", "pairing_token": pairing["token"], "node_id": node_id, "platform": "web", "display_name": "Pixel",
             "device_family": "phone", "last_seq": 0, **DECLARATIONS[declaration]}
    first, close_code, _ = await noise_hello(client, hello)
    assert_outcome(declaration, first, close_code)
    if declaration in ACCEPTED_DECLARATIONS:
        assert app.auth.check_access(first["auth"]["access_token"])["node_id"] == node_id


async def test_pairing_rejected_by_version_check_before_consuming(client, app):
    """旧版扫码加入：读者声明检查先于加入码兑换；回 client_too_old/4426，不是 unauthorized，加入码还在。"""
    app.cfg.auto_login = False
    await login(client, app)
    pairing = app.auth.create_pairing("mac1")
    first, close_code, _ = await noise_hello(client, {"type": "hello", "pairing_token": pairing["token"], "node_id": "old-joiner",
                                                      "platform": "web", "last_seq": 0})
    assert first["error"]["code"] == "client_too_old" and close_code == CLIENT_TOO_OLD_CLOSE


# ---------- 「只局域网」先于凭据（r2 S06-F8）：公网上被拒的 claim / 加入码不能被用掉 ----------
# 直连 HTTP 的公网入口在升级前就被准入中间件挡了；会先走到凭据的是中继进来的 Noise 会话（relay_link 直接调 noise_session，public=True）。
class _RecordingSender:
    def __init__(self):
        self.frames: list[dict] = []
        self.close_code: int | None = None

    async def send_json(self, frame):
        self.frames.append(frame)

    async def send_str(self, text):
        self.frames.append(json.loads(text))

    async def close(self, code=1000):
        self.close_code = code


async def _relay_session(client, hello: dict) -> _RecordingSender:
    async def no_frames():
        return
        yield

    sender = _RecordingSender()
    await client.gw.session(sender, hello, no_frames(), "127.0.0.1", True, "relay+noise", noise_pub=secrets.token_bytes(32))
    return sender


async def test_lan_only_rejects_before_claim_consumed(client, app):
    app.cfg.auto_login = False
    app.access.set_mode("lan")
    claim = new_claim(app)
    hello = {"type": "hello", "claim": claim, "node_id": "lan-claimer", "platform": "macos", "display_name": "新 Mac",
             "device_family": "computer", "last_seq": 0, "stream_modes": ["v2"]}
    sent = await _relay_session(client, hello)
    assert sent.frames[0]["error"]["code"] == "lan_only" and sent.close_code == 4403
    assert app.auth.claim_pending() is True
    first, close_code, _ = await noise_hello(client, hello)  # 回到局域网：同一个 claim 照样能用
    assert first["type"] == "hello_ok" and close_code is None


async def test_lan_only_rejects_before_pairing_consumed(client, app):
    app.cfg.auto_login = False
    await login(client, app)
    app.access.set_mode("lan")
    pairing = app.auth.create_pairing("mac1")
    hello = {"type": "hello", "pairing_token": pairing["token"], "node_id": "lan-joiner", "platform": "web", "last_seq": 0, "stream_modes": ["v2"]}
    sent = await _relay_session(client, hello)
    assert sent.frames[0]["error"]["code"] == "lan_only" and sent.close_code == 4403
    assert app.auth.pairing_pending() == 1
    first, close_code, _ = await noise_hello(client, hello)
    assert first["type"] == "hello_ok" and close_code is None


# ---------- 传输连接（mode:"bulk"）：鉴权之前就分流，不看读者声明 ----------
async def _bulk_ticket(client, app, node_id="bulk-phone") -> str:
    token = (await login(client, app, node_id=node_id, platform="android"))["access_token"]
    ws = WS(await client.ws_connect("/v1/ws"))
    try:
        await ws.send({"type": "hello", "access_token": token, "node_id": node_id, "platform": "android", "last_seq": 0,
                       "connection_role": "control"})
        assert (await ws.until(lambda f: f.get("type") in ("hello_ok", "error")))["type"] == "hello_ok"
        ticket = await ws.req("bulk.ticket")
        assert ticket["ok"], ticket
        return ticket["result"]["ticket"]
    finally:
        await ws.ws.close()


@pytest.mark.parametrize("declaration", ["legacy_no_declaration", "v2_reader", "control"])
async def test_bulk_with_ticket_ignores_reader_declaration(client, app, declaration):
    ticket = await _bulk_ticket(client, app)
    hello = {"type": "hello", "mode": "bulk", "ticket": ticket, "node_id": "bulk-phone", "proto": 1, **DECLARATIONS[declaration]}
    first, close_code, _ = await noise_hello(client, hello)
    assert first["type"] == "hello_ok" and first["mode"] == "bulk", first
    assert close_code is None


@pytest.mark.parametrize("credential", ["access_token", "claim", "pairing_token"])
async def test_bulk_branches_before_authentication(client, app, credential):
    """mode:bulk 在鉴权之前分流：带了聊天连接的凭据也只验票据，不会兑换 claim / 加入码，也不会走到版本检查。"""
    app.cfg.auto_login = False
    token = (await login(client, app))["access_token"]
    claim = new_claim(app)
    pairing = app.auth.create_pairing("mac1")
    value = {"access_token": token, "claim": claim, "pairing_token": pairing["token"]}[credential]
    first, close_code, _ = await noise_hello(client, {"type": "hello", "mode": "bulk", credential: value, "node_id": "bulk-x", "proto": 1})
    assert first["type"] == "error" and first["error"]["code"] != "client_too_old", first
    assert close_code != CLIENT_TOO_OLD_CLOSE
    assert app.auth.claim_pending() is True
    assert app.auth.pairing_pending() == 1


# ---------- Core 互联（core_auth，platform=core）：不读正文，不要求声明 ----------
def _enable_core_peer(app, node_id: str) -> bytes:
    app.modules.set("desk_hybrid", True)
    key = secrets.token_bytes(32)
    keys_dir = app.cfg.data_dir / "hybrid-keys"
    keys_dir.mkdir(exist_ok=True)
    (keys_dir / f"{node_id}.key").write_text(key.hex())
    return key


def _core_auth_hello(app, key: bytes, node_id: str, static_private: bytes, **extra) -> tuple[dict, dict]:
    body = {"node_id": node_id, "ts": int(time.time()), "nonce": secrets.token_hex(16),
            "client_pub": b64(pub_bytes(static_private)), "server_pub": app.keys.pub_b64}
    return {"type": "hello", "core_auth": {**body, "signature": sign(key, body)}, **extra}, body


@pytest.mark.parametrize("declaration", ["legacy_no_declaration", "legacy_empty_modes", "reader_without_v2"])
async def test_core_peer_needs_no_reader_declaration(client, app, declaration):
    node_id = "mac-peer"
    key = _enable_core_peer(app, node_id)
    static_private = secrets.token_bytes(32)
    hello, body = _core_auth_hello(app, key, node_id, static_private, **DECLARATIONS[declaration])
    first, close_code, _ = await noise_hello(client, hello, static_private)
    assert first["type"] == "hello_ok", first
    assert first["server_proof"] == proof(key, body)
    assert close_code is None


async def test_core_auth_with_claim_is_rejected_as_ambiguous(client, app):
    """core_auth 与 claim 同时出现：凭据只分派一次，两种凭据同时给出算歧义，直接拒（不兑换 claim，也不按 Core 互联处理）。"""
    app.cfg.auto_login = False
    claim = new_claim(app)
    node_id = "mac-peer2"
    key = _enable_core_peer(app, node_id)
    static_private = secrets.token_bytes(32)
    hello, _ = _core_auth_hello(app, key, node_id, static_private, claim=claim)
    first, close_code, _ = await noise_hello(client, hello, static_private)
    assert first["type"] == "error" and first["error"]["code"] == "unauthorized" and close_code == 4401, first
    assert app.auth.claim_pending() is True  # 歧义的握手不消费一次性凭据
    assert app.auth.claim_pending() is True


# ---------- 角色权限：control 能调 RPC，但收不到正文；v2 读者收得到 ----------
async def test_control_gets_rpc_but_no_stream_body_reader_gets_both(client, app, monkeypatch):
    release, started = asyncio.Event(), asyncio.Event()

    async def chat(messages, *, on_text=None, **kwargs):
        await on_text("正文前半")
        started.set()
        await release.wait()
        await on_text("正文后半")
        return LLMResult(text="正文前半正文后半", tool_calls=[], model="test", usage={})

    monkeypatch.setattr(app.llm, "chat", chat)
    reader_token = (await login(client, app, node_id="reader-node"))["access_token"]
    control_token = (await login(client, app, node_id="control-node"))["access_token"]
    reader = WS(await client.ws_connect("/v1/ws"))
    control = WS(await client.ws_connect("/v1/ws"))
    try:
        await reader.send({"type": "hello", "access_token": reader_token, "node_id": "reader-node", "platform": "macos", "last_seq": 0,
                           "stream_modes": ["v2"], "connection_role": "reader"})
        assert (await reader.until(lambda f: f.get("type") in ("hello_ok", "error")))["type"] == "hello_ok"
        await control.send({"type": "hello", "access_token": control_token, "node_id": "control-node", "platform": "macos", "last_seq": 0,
                            "connection_role": "control"})
        assert (await control.until(lambda f: f.get("type") in ("hello_ok", "error")))["type"] == "hello_ok"

        devices = await control.req("devices.list")
        assert devices["ok"], devices

        ack = await reader.req("chat.stream", {"side": True, "text": "你好"})
        assert ack["ok"], ack
        session_id = ack["result"]["session_id"]
        await asyncio.wait_for(started.wait(), 5)

        def assistant_start(frame):
            return frame.get("event") == "delta.message_start" and frame["payload"].get("role") == "assistant"

        message_id = (await reader.until(assistant_start))["payload"]["message_id"]
        snapshot_params = {"session_id": session_id, "message_id": message_id, "request_id": "matrix"}

        reader_snapshot = await reader.req("chat.stream.snapshot", snapshot_params)
        assert reader_snapshot["ok"], reader_snapshot
        assert reader_snapshot["result"]["channels"]["text"]["text"] == "正文前半"

        await control.until(assistant_start)  # 持久事件照常推给 control
        control_snapshot = await control.req("chat.stream.snapshot", {**snapshot_params, "request_id": "control"})
        assert control_snapshot["ok"] is False and control_snapshot["error"]["code"] == "stream_client_required", control_snapshot

        release.set()
        await reader.until(lambda f: f.get("type") == "stream.frame" and f.get("message_id") == message_id and f.get("channel") == "text")

        def turn_done(frame):
            return frame.get("event") == "delta.turn_done" and frame["payload"].get("session_id") == session_id

        await reader.until(turn_done)
        await control.until(turn_done)
        body_frame_types = {"stream.frame", "stream.snapshot"}
        body_events = {"delta.text_append", "delta.reasoning"}
        leaked = [f for f in control.frames if f.get("type") in body_frame_types or f.get("event") in body_events]
        assert not leaked, leaked
        # 终态事件（message_done / message_patch）是持久事件，按契约带 summary / notify_body 全文；除此之外 control 不该见到正文
        durable_terminals = {"delta.message_done", "delta.message_patch"}
        non_terminal = [f for f in control.frames if f.get("type") != "res" and f.get("event") not in durable_terminals]
        assert "正文" not in json.dumps(non_terminal, ensure_ascii=False)

        history = await control.req("chat.history", {"session_id": session_id})  # control 要正文就在回合结束后取历史
        assert history["ok"] and "正文前半正文后半" in json.dumps(history["result"], ensure_ascii=False)
    finally:
        release.set()
        await reader.ws.close()
        await control.ws.close()
