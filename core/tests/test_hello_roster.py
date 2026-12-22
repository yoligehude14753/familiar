# hello_ok.roster（conn-route）：每次连上都带 Core 当前的名册，按令牌的平台给（公网明文入口只给 Android），
# Core 改了入口（public_url / internet_url）后端上重连一次就拿到，不用等刷新令牌。
from test_gateway import client, connect, login  # noqa: F401  夹具


async def test_hello_ok_carries_current_roster_per_platform(client, app):
    app.cfg.public_url, app.cfg.public_url_kind = "", ""
    app.cfg.internet_url = "https://familiar.example.org,http://146.56.1.9:28810"
    tok = (await login(client, app))["access_token"]
    w, ok = await connect(client, tok)
    urls = [r["url"] for r in ok["roster"]]
    assert ok["type"] == "hello_ok" and "https://familiar.example.org" in urls
    assert "http://146.56.1.9:28810" not in urls  # macOS 端不拿公网明文入口
    assert ok["roster"] == app.auth.roster("macos")
    await w.ws.close()

    android = (await login(client, app, node_id="phone1", platform="android"))["access_token"]
    w, ok = await connect(client, android, node_id="phone1")
    assert "http://146.56.1.9:28810" in [r["url"] for r in ok["roster"]]
    await w.ws.close()

    # 主会话 11-11 14:44 那种改法：public_url 换成办公 Wi-Fi 中转（kind=lan，排第一）；端重连一次就拿到，令牌不变
    app.cfg.public_url, app.cfg.public_url_kind = "http://10.10.100.177:18820", "lan"
    w, ok = await connect(client, android, node_id="phone1")
    assert ok["roster"][0] == {"core_id": app.cfg.core_id, "url": "http://10.10.100.177:18820", "priority": 0, "kind": "lan"}
    await w.ws.close()
    app.cfg.internet_url = ""
