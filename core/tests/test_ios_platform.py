"""iPhone 端登记为 platform=ios：uv run pytest tests/test_ios_platform.py"""
from pam.identity.auth import PLATFORMS, default_family
from test_gateway import WS, client  # noqa: F401


def test_ios_is_owner_phone_platform(app):
    assert "ios" in PLATFORMS and default_family("ios") == "phone" and default_family("macos") == "computer"
    tok = app.auth.login("ios-1", "ios", "我的 iPhone")
    assert app.auth.check_access(tok["access_token"])["node_id"] == "ios-1"
    assert app.auth.device("ios-1")["device_family"] == "phone"


def test_ios_join_link_lands_as_phone(app):
    """iPhone 只有一条加入路（6 位确认的申请队列已删除）：加入链接兑换出来的设备照旧算 phone。"""
    pairing = app.auth.create_pairing("mac1")
    auth = app.auth.redeem_pairing(pairing["token"], "ios-3", "ios", "iPhone", "phone")
    assert app.auth.check_access(auth["access_token"])["node_id"] == "ios-3"


def test_ios_node_register_adds_phone_device(app):
    app.nodes.register("ios-4", "iPhone", "ios", [])
    assert app.auth.device("ios-4")["device_family"] == "phone"


async def test_ios_device_lists_and_changes_modules(client, app):
    r = await client.post("/v1/auth/login", json={"node_id": "ios-5", "platform": "ios",
                                                  "display_name": "我的 iPhone", "device_family": "phone"})
    assert r.status == 200
    tok = await r.json()
    w = WS(await client.ws_connect("/v1/ws"))
    await w.send({"type": "hello", "stream_modes": ["v2"], "access_token": tok["access_token"], "node_id": "ios-5", "platform": "ios", "last_seq": 0})
    ok = await w.until(lambda f: f.get("type") in ("hello_ok", "error"))
    assert ok["type"] == "hello_ok"
    await w.send({"type": "req", "id": "d", "method": "devices.list", "params": {}})
    res = await w.until(lambda f: f.get("type") == "res" and f.get("id") == "d")
    me = [d for d in res["result"]["devices"] if d["node_id"] == "ios-5"]
    assert me and me[0]["platform"] == "ios" and me[0]["device_family"] == "phone"
    await w.send({"type": "req", "id": "m", "method": "modules.reset", "params": {}})
    res = await w.until(lambda f: f.get("type") == "res" and f.get("id") == "m")
    assert res["ok"] is True
