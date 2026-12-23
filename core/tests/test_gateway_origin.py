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


@pytest.mark.parametrize("extra", [
    {"CF-Connecting-IP": "203.0.113.9", "Host": "familiar.yoliyoli.uk"},  # 公网入口（Cloudflare / 公网域名）
    {"X-Pam-Via": "noise"},  # 经 Noise 隧道 / 中继转进来
])
async def test_bundled_shell_origin_allowed_on_public_and_relayed_noise(client, app, extra):
    """包内桌面壳（macOS WKWebView / Electron）的 Origin 是 app://familiar：它加入远端 Core 时请求经公网入口或隧道进来，
    /v1/noise（以及 /v1/health、/v1/auth/* 共用的同一条 origin_ok）必须精确放行这个来源；公网任意网页仍 403 bad_origin。"""
    shell = {"Origin": "app://familiar", **extra}
    ws = await client.ws_connect("/v1/noise", headers=shell)
    assert not ws.closed
    await ws.close()
    r = await client.get("/v1/health", headers=shell)
    assert r.status == 200 and r.headers.get("Access-Control-Allow-Origin") == "app://familiar"
    r = await client.post("/v1/auth/login", json=body("shell-public"), headers=shell)
    assert r.status == 401 and (await r.json())["error"]["code"] == "unauthorized"  # Origin 过了，但公网入口不免登录
    # 拒绝路径没被放宽：公网网页的 Origin 在 /v1/noise、/v1/health、/v1/auth/login 仍一律 bad_origin
    for method, path in (("get", "/v1/noise"), ("get", "/v1/health"), ("post", "/v1/auth/login")):
        kw = {"json": body()} if method == "post" else {}
        r = await getattr(client, method)(path, headers={**extra, "Origin": "https://evil.example"}, **kw)
        assert r.status == 403 and (await r.json())["error"]["code"] == "bad_origin", path
    # 别的 app:// host 不算我们发出去的壳，哪怕经公网入口也不行
    r = await client.get("/v1/health", headers={**extra, "Origin": "app://evil"})
    assert r.status == 403 and (await r.json())["error"]["code"] == "bad_origin"


async def test_public_entry_skips_host_check(client, app):
    """公网入口（Cloudflare 带 CF-Connecting-IP）上来的 Host 本来就是公网域名，不当重绑定拒；
    但公网入口不免登录（口令已删除）：拿不到令牌，错在 host / origin 之外的上一层。"""
    r = await client.post("/v1/auth/login", json=body(), headers={"Host": "familiar.example.net", "CF-Connecting-IP": "198.51.100.2"})
    assert r.status == 401 and (await r.json())["error"]["code"] == "unauthorized"

async def test_configured_cn_edge_origin_allowed_on_other_core_entry(client, app):
    """E2E-LL 实测回归：daheng 把国内 edge 入口写进 cn_url / internet_url（http://59.110.42.197:28810），
    页面开在这个 edge origin 上，重连 / 换入口时经名册里的局域网、tailnet、Cloudflare 入口访问同一台 Core。
    Origin 必须按 Core 自己配置 / 下发的入口 origin 精确放行（即使 Host 已经被反代改成 127.0.0.1:18810）。
    公网任意网页、公网任意 IP / 端口、别的 scheme 仍必须 403 bad_origin。"""
    edge = "http://59.110.42.197:28810"
    app.cfg.public_url = "http://192.168.199.118:18810"
    app.cfg.cn_url = edge
    app.cfg.internet_url = f"https://familiar.yoliyoli.uk,{edge}"
    app.cfg.internet_port = 18811
    # edge 入口自己的 Host、以及 edge/FRP 改写后的回环 Host + X-Forwarded-Host，都要放行；/v1/noise 能完成 WS 升级
    for headers in (
        {"Host": "59.110.42.197:28810"},
        {"Host": "127.0.0.1:18810", "X-Forwarded-Host": "59.110.42.197:28810"},
        {"Host": "familiar.yoliyoli.uk", "CF-Connecting-IP": "203.0.113.9"},
    ):
        ws = await client.ws_connect("/v1/noise", headers={"Origin": edge, **headers})
        assert not ws.closed, headers
        await ws.close()
        r = await client.get("/v1/health", headers={"Origin": edge, **headers})
        assert r.status == 200 and r.headers.get("Access-Control-Allow-Origin") == edge, headers
    # 安全红线：任意第三方网页 / 任意公网 IP / 同 IP 其它端口 / 同 host 其它 scheme 都不能借 edge 的配置混进来
    for origin in ("https://evil.example", "http://8.8.8.8", "http://59.110.42.197:9999", "https://59.110.42.197:28810"):
        for method, path in (("get", "/v1/noise"), ("get", "/v1/health"), ("post", "/v1/auth/login")):
            kw = {"json": body()} if method == "post" else {}
            r = await getattr(client, method)(path, headers={"Origin": origin, "Host": "familiar.yoliyoli.uk",
                                                            "CF-Connecting-IP": "203.0.113.9"}, **kw)
            assert r.status == 403 and (await r.json())["error"]["code"] == "bad_origin", (origin, path)
    # 伪造 X-Forwarded-Host: evil.example 也不能让 evil Origin 过闸
    r = await client.get("/v1/health", headers={"Origin": "https://evil.example", "Host": "127.0.0.1:18810",
                                                "X-Forwarded-Host": "evil.example"})
    assert r.status == 403 and (await r.json())["error"]["code"] == "bad_origin"


async def test_cn_url_only_and_trusted_origins_are_matched_by_full_origin(client, app):
    """cn_url 单独配置（未合并进 internet_url）和可选 trusted_origins 同样只按完整 origin 精确匹配。"""
    app.cfg.internet_url = ""
    app.cfg.cn_url = "http://59.110.42.197:28810"
    r = await client.get("/v1/health", headers={"Origin": "http://59.110.42.197:28810", "Host": "127.0.0.1:18810"})
    assert r.status == 200 and r.headers.get("Access-Control-Allow-Origin") == "http://59.110.42.197:28810"
    r = await client.get("/v1/health", headers={"Origin": "http://59.110.42.197:28811", "Host": "127.0.0.1:18810"})
    assert r.status == 403 and (await r.json())["error"]["code"] == "bad_origin"
    app.cfg.trusted_origins = "https://edge.example:8443"
    r = await client.get("/v1/health", headers={"Origin": "https://edge.example:8443", "Host": "127.0.0.1:18810"})
    assert r.status == 200 and r.headers.get("Access-Control-Allow-Origin") == "https://edge.example:8443"
    r = await client.get("/v1/health", headers={"Origin": "https://edge.example:9999", "Host": "127.0.0.1:18810"})
    assert r.status == 403 and (await r.json())["error"]["code"] == "bad_origin"

