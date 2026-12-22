"""公网明文入口（http://公网IP:端口，没有备案域名的国内入口）：只走 Noise，名册只下发给按这条规则处理的端（Android）。"""
import pytest
from aiohttp.test_utils import TestClient, TestServer

from pam.identity.auth import plain_public
from pam.entry.gateway import Gateway
from conftest import TEST_LOCAL_TOKEN


@pytest.fixture
async def client(app, tmp_path):
    web = tmp_path / "webdist"
    web.mkdir()
    (web / "index.html").write_text("<html>pam web</html>")
    c = TestClient(TestServer(Gateway(app, web).make_app()))
    await c.start_server()
    yield c
    await c.close()


CN = "http://1.2.3.4:28810"
HTTPS = ["https://familiar.example.com", "https://edge.example:8443"]


def test_plain_public_shape():
    assert plain_public(CN) and plain_public("http://220.154.12.42:28810/")
    for u in ("https://1.2.3.4:28810", "http://10.10.11.198:18810", "http://100.87.251.9:18810", "http://192.168.1.5", "http://127.0.0.1:18811",
              "http://familiar.example.com", "https://familiar.example.com", ""):
        assert not plain_public(u), u


async def test_plain_public_entry_only_in_android_roster(client, app):
    app.cfg.gw_hosts = ["127.0.0.1", "10.10.11.198"]
    app.cfg.internet_url = f"{HTTPS[0]},{CN},{HTTPS[1]}"
    assert app.access.public_urls() == HTTPS and app.access.noise_urls() == [CN]  # 分享链接、产物外链只用 https 入口
    a = await (await client.post("/v1/auth/login", json={"node_id": "phone", "platform": "android"},
                                 headers={"X-Pam-Local": TEST_LOCAL_TOKEN})).json()
    assert [e["url"] for e in a["roster"]] == ["http://10.10.11.198:18810", *HTTPS, CN]  # 排在 https 入口后面，同是 public 档
    assert [e["kind"] for e in a["roster"]][-3:] == ["public"] * 3
    r = await (await client.post("/v1/auth/refresh", json={"refresh_token": a["refresh_token"], "node_id": "phone"})).json()
    assert r["roster"][-1]["url"] == CN  # 续期照样带
    for plat, nid in (("macos", "mac"), ("web", "web1")):
        t = await (await client.post("/v1/auth/login", json={"node_id": nid, "platform": plat},
                                     headers={"X-Pam-Local": TEST_LOCAL_TOKEN})).json()
        assert [e["url"] for e in t["roster"]] == ["http://10.10.11.198:18810", *HTTPS], plat
    assert CN not in [e["url"] for e in app.auth.roster()]  # 扫码链接、主备状态等不带平台的名册不含
    app.access.set_mode("lan")
    a2 = await (await client.post("/v1/auth/login", json={"node_id": "phone2", "platform": "android"},
                                  headers={"X-Pam-Local": TEST_LOCAL_TOKEN})).json()
    assert [e["url"] for e in a2["roster"]] == ["http://10.10.11.198:18810", *HTTPS, CN]  # 只局域网：名册照样完整（D28），公网连进来由 Core 拒绝
