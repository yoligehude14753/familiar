# 网关 Host / Origin 校验（DNS 重绑定、跨站 WebSocket）：别家网页解析到回环 / 局域网后拿不到登录令牌，正常客户端照常。
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from pam.entry.gateway import Gateway
from conftest import gw_tasks

@pytest.fixture
async def client(app, tmp_path):
    web = tmp_path / "webdist"
    web.mkdir()
    (web / "index.html").write_text("<html>pam web</html>")
    gw = Gateway(app, web)
    c = TestClient(TestServer(gw.make_app()), headers={"X-Pam-Local": app.local_token})
    await c.start_server()
    c.gw = gw
    yield c
    for t in list(gw_tasks()):
        t.cancel()
    await c.close()


def body(node="n1"):
    return {"node_id": node, "platform": "macos"}


async def test_rebinding_host_cannot_login(client, app):
    app.cfg.auto_login = True
    for host in ("evil.example:18810", "attacker.com", "127.0.0.1.nip.io"):
        r = await client.post("/v1/auth/login", json=body(), headers={"Host": host})
        assert r.status == 403 and (await r.json())["error"]["code"] == "bad_host", host
        assert "access_token" not in await r.text()
        r = await client.get("/", headers={"Host": host})
        assert r.status == 403
    # 本机、局域网 IP、mDNS、tailnet、单段名、配置里的入口：照常
    app.cfg.public_url = "https://core.example.org"
    for i, host in enumerate(("127.0.0.1:18810", "localhost:5173", "[::1]:18810", "192.168.1.9:18810", "100.70.1.2", "mac.local",
                              "box.tail1234.ts.net", "core.example.org")):
        # 免登录只认「带本机口令的回环来客」或「同源控制台页」：这里模拟本机客户端，带 X-Pam-Local
        r = await client.post("/v1/auth/login", json=body(f"n{i}"), headers={"Host": host, "X-Pam-Local": app.local_token})
        assert r.status == 200 and (await r.json())["access_token"], host
    # 单段名（nas）不再算私网名：它没在配置里登记过，Host 检查拒掉（P0-1 的收紧，见 blue-patches/0001）
    r = await client.post("/v1/auth/login", json=body("n-nas"), headers={"Host": "nas", "X-Pam-Local": app.local_token})
    assert r.status == 403 and (await r.json())["error"]["code"] == "bad_host"


async def test_cross_site_origin_rejected(client, app):
    for origin in ("https://evil.example", "http://8.8.8.8", "chrome-extension://abc"):
        r = await client.post("/v1/auth/login", json=body(), headers={"Origin": origin})
        assert r.status == 403 and (await r.json())["error"]["code"] == "bad_origin", origin
    r = await client.post("/v1/auth/login", json=body(), headers={"Origin": "null"})  # 沙箱 iframe / data: 页
    assert r.status == 403
    # 跨站 WebSocket 不受 CORS 管：握手就拒
    with pytest.raises(Exception):
        await client.ws_connect("/v1/ws", headers={"Origin": "https://evil.example"})
    # 同源网页、Vite 开发页、局域网另一个入口、Windows 壳的包内页、原生客户端（不带 Origin）：照常
    host = f"127.0.0.1:{client.port}"
    for i, origin in enumerate((f"http://{host}", "http://localhost:5173", "http://192.168.1.9:18810", "app://familiar", None)):
        # 带本机口令（本机客户端）：这些来源都只被 _admit 的 Origin 检查过、没有 403，免登录由口令那一条给
        r = await client.post("/v1/auth/login", json=body(f"o{i}"),
                              headers={"X-Pam-Local": app.local_token, **({"Origin": origin} if origin else {})})
        assert r.status == 200, origin
    ws = await client.ws_connect("/v1/ws", headers={"Origin": f"http://{host}"})
    tok = (await (await client.post("/v1/auth/login", json=body("w"), headers={"X-Pam-Local": app.local_token})).json())["access_token"]
    await ws.send_str(json.dumps({"type": "hello", "stream_modes": ["v2"], "access_token": tok, "node_id": "w", "platform": "macos", "last_seq": 0}))
    assert json.loads((await ws.receive()).data)["type"] == "hello_ok"
    await ws.close()


async def test_null_origin_still_ok_for_sandboxed_pages(client, app):
    """托管网页是不透明源，存盘 / 取自己的资源带 Origin: null，不能被这道闸拦掉（只拦发令牌、开会话的路）。"""
    r = await client.get("/v1/sites/nope/index.html", headers={"Origin": "null"})
    assert r.status != 403


async def test_public_entry_skips_host_check(client, app):
    """公网入口（Cloudflare 带 CF-Connecting-IP）上来的 Host 本来就是公网域名，不当重绑定拒；
    但公网入口不免登录（口令已删除）：拿不到令牌，错在 host / origin 之外的上一层。"""
    r = await client.post("/v1/auth/login", json=body(), headers={"Host": "familiar.example.net", "CF-Connecting-IP": "198.51.100.2"})
    assert r.status == 401 and (await r.json())["error"]["code"] == "unauthorized"
