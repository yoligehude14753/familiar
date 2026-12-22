"""凭据只分派一次、准入后消费、占用与签发同一事务（repair-identity F01 / F02 / F03）。

反例（只做半修复仍会发生的那几条）：
- hello 带空串 / null / 整数的 claim，或 claim 与 access_token 同时出现：不许落回普通免口令登录（F01）；
- 中继会话在「只局域网」下：先被 lan_only 拒，加入码 / claim 一个都不消费（E-08.1）；
- 两个独立库连接同时用不同有效加入码加入同一个 node_id：只有一个成功，另一个 node_taken 且码还在（F02）；
- 身份被加入链接先占用后，域层「批准」再判一次占用：不能覆写已有设备、不能签第二个主体（F02）；
- 签发中途数据库出错：claim、设备、令牌整体回滚，claim 不被烧掉（F02）；
- 已登录设备在 node.register / client.register_capabilities 里声明另一台设备：第一个写入之前就拒（F03）。
正常路径：合法 claim / 加入码 / 本机免登录 / 合法 replace / 自己的能力上报照旧。
"""
import json
import threading

import pytest

from pam.entry.gateway import Gateway
from pam.identity.auth import Auth, AuthError
from pam.store.db import DB
from test_device_pairing import noise_hello
from test_gateway import client, connect, login  # noqa: F401  client 是夹具


class FakeWS:
    """只够 gateway.session 用：错误帧直接记下来；hello_ok 走 Conn 的写协程（send_str）。"""

    def __init__(self):
        self.frames: list[dict] = []
        self.closed = False
        self.close_code = None

    async def send_json(self, o: dict) -> None:
        self.frames.append(o)

    async def send_str(self, text: str) -> None:
        self.frames.append(json.loads(text))

    async def close(self, code: int = 1000) -> None:
        self.closed = True
        self.close_code = code


def _no_frames():
    async def gen():
        return
        yield  # pragma: no cover  只为让它成为异步生成器

    return gen()


async def session(app, hello: dict, *, peer: str = "192.168.1.9", public: bool = True, via: str = "relay+noise", noise: bytes | None = b"\x01" * 32):
    """直接喂一条已收到 hello 的会话（中继 / 公网入口没有 HTTP 中间件，admit 只能在会话层查）。"""
    gw = Gateway(app)
    ws = FakeWS()
    await gw.session(ws, hello, _no_frames(), peer, public, via, noise_pub=noise)
    return ws


def _hello(**credential) -> dict:
    return {"type": "hello", "stream_modes": ["v2"], "node_id": "joining", "platform": "android", "last_seq": 0, **credential}


def _no_writes(app) -> None:
    assert app.auth.devices() == []
    assert app.db.all("SELECT * FROM auth_tokens") == []


# ---------- F01：凭据只分派一次 ----------
async def test_hello_credential_with_bad_shape_never_falls_back_to_ordinary_login(app):
    """空串 / null / 整数的 claim：旧代码里空 claim 会落进普通登录（本机免口令、未设主人时直接签令牌）。
    现在显式给出的凭据形状不对就是认证失败，没有第三条默认分支。"""
    app.cfg.auto_login = True  # 免口令登录开着、这台还没有主人：落回普通登录一定成功，所以「没有落回」是硬断言
    claim = "keep-me-1234567890abcdef"
    app.auth.set_claim(claim, ttl_s=600)
    for value in ("", None, 12345, {"nested": True}):
        ws = await session(app, _hello(claim=value))
        assert ws.frames and ws.frames[0]["type"] == "error" and ws.frames[0]["error"]["code"] == "unauthorized", (value, ws.frames)
        assert ws.close_code == 4401
        assert app.auth.claim_pending() is True  # 形状错误不消费 claim
    _no_writes(app)


async def test_claim_with_access_token_is_ambiguous_and_does_not_log_anyone_in(app):
    app.cfg.auto_login = True
    claim = "ambiguous-1234567890abcd"
    app.auth.set_claim(claim, ttl_s=600)
    ws = await session(app, _hello(claim=claim, access_token="pat_not-a-real-token"))
    assert ws.frames[0]["error"]["code"] == "unauthorized" and ws.close_code == 4401
    assert app.auth.claim_pending() is True
    _no_writes(app)


async def test_http_login_rejects_claim_by_field_presence(client, app):  # noqa: F811
    """/v1/auth/login 里只要出现 claim 字段就拒（空串 / null / 整数也不能被当成「没带」而变成普通登录）。"""
    app.cfg.auto_login = True
    for value in ("", None, 7, "whatever-1234567890abcd"):
        r = await client.post("/v1/auth/login", json={"node_id": "http-x", "platform": "web", "claim": value})
        assert r.status == 401 and (await r.json())["error"]["code"] == "unauthorized", value
    _no_writes(app)
    # 正常的本机免口令登录照旧
    r = await client.post("/v1/auth/login", json={"node_id": "local-first", "platform": "macos"})
    assert r.status == 200 and (await r.json())["access_token"].startswith("pat_")


async def test_legal_claim_and_pairing_over_noise_still_work(client, app):  # noqa: F811
    app.cfg.auto_login = False
    claim = "legal-claim-1234567890abcd"
    app.auth.set_claim(claim, ttl_s=600)
    ok = await noise_hello(client, _hello(claim=claim, node_id="new-mac", platform="macos"), app.keys.pub_b64)
    assert ok["type"] == "hello_ok" and ok["auth"]["access_token"].startswith("pat_")
    assert app.auth.device("new-mac") and app.auth.claim_pending() is False
    pairing = app.auth.create_pairing("new-mac")
    ok = await noise_hello(client, _hello(pairing_token=pairing["token"], node_id="new-phone"), app.keys.pub_b64)
    assert ok["type"] == "hello_ok" and app.auth.device("new-phone") and app.auth.pairing_pending() == 0


# ---------- E-08.1：准入先于凭据消费 ----------
async def test_relay_session_in_lan_only_mode_consumes_no_credential(app):
    """只局域网 + 中继虚拟连接：先准入（lan_only），加入码、claim、设备、令牌、加入事件都不许先发生。"""
    app.access.set_mode("lan")
    app.cfg.auto_login = False
    pairing = app.auth.create_pairing("mac1")
    claim = "relay-claim-1234567890abcd"
    app.auth.set_claim(claim, ttl_s=600)
    for hello in (_hello(pairing_token=pairing["token"]), _hello(claim=claim, platform="macos")):
        ws = await session(app, hello, public=True, via="relay+noise")
        assert ws.frames[0]["type"] == "error" and ws.frames[0]["error"]["code"] == "lan_only", ws.frames
        assert ws.close_code == 4403
    assert app.auth.pairing_pending() == 1  # 加入码还在
    assert app.auth.claim_pending() is True  # claim 还在
    _no_writes(app)
    assert not app.db.all("SELECT * FROM events WHERE payload LIKE '%device_joined%'")
    # 同一台 Familiar 在局域网里的连接照旧能用同一个码加入
    ok = await session(app, _hello(pairing_token=pairing["token"]), peer="192.168.1.9", public=False, via="lan+noise")
    assert ok.frames[0]["type"] == "hello_ok", ok.frames
    assert app.auth.pairing_pending() == 0 and app.auth.device("joining")


# ---------- F02：占用判定、消费、签发同一事务 ----------
async def test_two_db_connections_cannot_join_the_same_node_id(app, monkeypatch):
    """两个独立 DB 连接、两张不同的有效加入码、同一个 node_id 同时加入：只有一个成功；
    另一个 node_taken，且它那张码没有被冲突消费掉。"""
    monkeypatch.setattr(Auth, "joined", lambda *a, **k: None)  # 通知/事件不参与这次断言
    first = app.auth.create_pairing("mac1")["token"]
    second = app.auth.create_pairing("mac1")["token"]
    db_a, db_b = DB(app.cfg.db_path), DB(app.cfg.db_path)
    try:
        auth_a, auth_b = Auth(app, db_a, app.cfg, app.bus), Auth(app, db_b, app.cfg, app.bus)
        ok, failed = [], []
        barrier = threading.Barrier(2)

        def run(auth, token):
            barrier.wait()
            try:
                ok.append((token, auth.redeem_pairing(token, "phone-x", "android", "Pixel", "phone")))
            except AuthError as e:
                failed.append(e.code)

        workers = [threading.Thread(target=run, args=(auth_a, first)), threading.Thread(target=run, args=(auth_b, second))]
        for w in workers:
            w.start()
        for w in workers:
            w.join(30)
        assert len(ok) == 1 and failed == ["node_taken"], (ok, failed)
    finally:
        db_a.close()
        db_b.close()
    assert app.auth.pairing_pending() == 1  # 冲突的那张码没被烧掉
    assert [d["node_id"] for d in app.auth.devices()] == ["phone-x"]  # 只有一台设备、一个身份
    assert app.db.all("SELECT * FROM auth_tokens WHERE node_id='phone-x'").__len__() == 2  # 一对令牌，不是两对
    loser = second if ok[0][0] == first else first
    assert app.auth.redeem_pairing(loser, "phone-y", "android", "Other", "phone")["access_token"]


def test_approval_does_not_overwrite_a_device_that_signed_in_by_link(app):
    """身份先被加入链接占用了：域层的「批准」再判一次占用（node_taken），不覆写已有设备、不签第二个主体。
    （6 位确认的申请队列已删除，这条判定留在 Auth.login_approved 里给安装脚本 / 内部审批用。）"""
    app.cfg.auto_login = False
    pairing = app.auth.create_pairing("mac1")
    app.auth.redeem_pairing(pairing["token"], "n2", "android", "Pixel", "phone")
    with pytest.raises(AuthError) as e:
        app.auth.login_approved("n2", "macos", "自称的新设备")
    assert e.value.code == "node_taken"
    device = app.auth.device("n2")
    assert device["platform"] == "android" and device["display_name"] == "Pixel"  # 已有身份没被覆写
    assert len(app.db.all("SELECT * FROM auth_tokens WHERE node_id='n2'")) == 2  # 没签第二个主体


def test_replace_approval_revokes_and_issues(app):
    """显式替换（设备令牌丢了）：旧令牌全部失效，新令牌可用，凭据照发。"""
    app.cfg.auto_login = False
    app.auth.upsert_device("mac1", "macos", "Mac")
    old = app.auth._issue("mac1", "macos", "Mac")
    out = app.auth.login_approved("mac1", "macos", "", replace=True)
    assert out["device_secret"].startswith("pds_") and app.auth.check_access(out["access_token"])["node_id"] == "mac1"
    with pytest.raises(AuthError):
        app.auth.check_access(old["access_token"])


def test_claim_rolls_back_with_issuing_and_failure_count_survives(app, monkeypatch):
    """签发中途出错：消费 claim、设备、令牌一起回滚（claim 还能用）；猜错的计次先提交，不会被回滚吃掉。"""
    app.cfg.auto_login = False
    claim = "rollback-claim-1234567890ab"
    app.auth.set_claim(claim, ttl_s=600)

    def boom(*a, **k):
        raise RuntimeError("db 故障")

    monkeypatch.setattr(Auth, "upsert_device", boom)
    with pytest.raises(RuntimeError):
        app.auth.redeem_claim(claim, "newphone", "android")
    assert app.auth.claim_pending() is True and app.auth.device("newphone") is None
    monkeypatch.undo()

    with pytest.raises(AuthError):
        app.auth.redeem_claim("wrong-claim-1234567890abcd", "newphone", "android")
    assert app.db.kv_get("owner.claim_fails") == "1" and app.auth.claim_pending() is True
    out = app.auth.redeem_claim(claim, "newphone", "android")
    assert app.auth.check_access(out["access_token"])["node_id"] == "newphone" and app.auth.claim_pending() is False


# ---------- F03：报文不建立节点写权 ----------
async def test_cannot_register_or_report_for_another_device(client, app):  # noqa: F811
    app.modules.set("phone", True)
    tok = await login(client, app, "dev-a", "macos")
    ws, ok = await connect(client, tok["access_token"], node_id="dev-a")
    assert ok["type"] == "hello_ok"
    try:
        r = await ws.req("node.register", {"node_id": "dev-b", "platform": "macos", "commands": []})
        assert r["error"]["code"] == "forbidden"
        for caps in ({"device_commands": {"echo": {"description": "回声"}}}, {"data_sources": {"contacts": {}}},
                     {"rendering": {"supported_presentations": ["card"]}}):
            r = await ws.req("client.register_capabilities", {"client_id": "dev-b", "capabilities": caps})
            assert r["error"]["code"] == "forbidden", (caps, r)
        assert "dev-b" not in app.nodes._registered()
        assert app.db.kv_get("data_sources:dev-b") is None and app.db.kv_get("rendering:dev-b") is None
        assert not app.nodes.online("dev-b")
        r = await ws.req("device.data.publish", {"device_id": "dev-b", "source": "contacts", "items": []})
        assert r["error"]["code"] == "forbidden"
        r = await ws.req("node.state", {"node_id": "dev-b", "state": "locked"})
        assert r["error"]["code"] == "forbidden"
        # 自己的合法能力照旧：三种上报都写在自己的 ID 上
        r = await ws.req("node.register", {"node_id": "dev-a", "platform": "macos", "commands": [{"name": "echo", "timeout_ms": 1000}]})
        assert r["result"] == {}
        r = await ws.req("client.register_capabilities", {"client_id": "dev-a", "capabilities": {"data_sources": {"contacts": {}}}})
        assert r["result"] == {}
        assert app.db.kv_get("data_sources:dev-a")
        r = await ws.req("client.register_capabilities", {"capabilities": {"rendering": {"supported_presentations": ["card"]}}})
        assert r["result"] == {}
        assert app.db.kv_get("rendering:dev-a")
        r = await ws.req("node.state", {"state": "locked"})  # 缺省 node_id = 认证主体
        assert r["result"] == {}
        assert "echo" in app.nodes._registered()["dev-a"]["commands"]
    finally:
        await ws.ws.close()
