"""国内入口（[gateway] cn_url）：名册里带 region = "cn"、排在局域网 / tailnet 后面、https 公网入口前面；
配置由组配置渲染（deploy_config --cn-url / --internet-url），老版本 Core 只读 internet_url 也能起入口。"""
import pytest
from aiohttp.test_utils import TestClient, TestServer

from pam.conf import config as pamconfig, deploy_config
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


CN = "http://59.110.42.197:28810"
HTTPS = ["https://familiar.example.com", "https://edge.example:8443"]
LAN = "http://10.10.11.198:18810"


async def test_cn_entry_ranks_before_https_and_carries_region(client, app):
    app.cfg.gw_hosts = ["127.0.0.1", "10.10.11.198"]
    app.cfg.internet_url = ",".join(HTTPS + [CN])
    app.cfg.cn_url = CN
    a = await (await client.post("/v1/auth/login", json={"node_id": "phone", "platform": "android"},
                                 headers={"X-Pam-Local": TEST_LOCAL_TOKEN})).json()
    assert [e["url"] for e in a["roster"]] == [LAN, CN, *HTTPS]  # 局域网 → 国内入口 → https 入口
    assert [e["kind"] for e in a["roster"]] == ["lan", "public", "public", "public"]
    assert [e.get("region") for e in a["roster"]] == [None, "cn", None, None]  # 只有国内入口带 region；其余条目的形状不变
    assert [e["priority"] for e in a["roster"]] == [0, 1, 2, 3]
    r = await (await client.post("/v1/auth/refresh", json={"refresh_token": a["refresh_token"], "node_id": "phone"})).json()
    assert r["roster"][1]["url"] == CN and r["roster"][1]["region"] == "cn"  # 续期照样带


async def test_plain_cn_entry_still_android_only(client, app):
    app.cfg.gw_hosts = ["127.0.0.1", "10.10.11.198"]
    app.cfg.internet_url = ",".join(HTTPS + [CN])
    app.cfg.cn_url = CN
    for plat, nid in (("macos", "mac"), ("web", "web1")):
        t = await (await client.post("/v1/auth/login", json={"node_id": nid, "platform": plat},
                                     headers={"X-Pam-Local": TEST_LOCAL_TOKEN})).json()
        assert [e["url"] for e in t["roster"]] == [LAN, *HTTPS], plat  # 令牌不明文发：没有 Noise 闸的端不拿公网明文入口
    assert CN not in [e["url"] for e in app.auth.roster()]
    assert app.access.public_urls() == HTTPS  # 分享链接、产物外链不用国内入口


async def test_https_cn_entry_goes_to_every_platform(client, app):
    cn = "https://cn.example.com:8443"  # 以后备了案 / 有证书：https 的国内入口所有端都能用
    app.cfg.gw_hosts = ["127.0.0.1", "10.10.11.198"]
    app.cfg.internet_url = ",".join([*HTTPS, cn])
    app.cfg.cn_url = cn
    t = await (await client.post("/v1/auth/login", json={"node_id": "mac", "platform": "macos"},
                                 headers={"X-Pam-Local": TEST_LOCAL_TOKEN})).json()
    assert [e["url"] for e in t["roster"]] == [LAN, cn, *HTTPS]
    assert t["roster"][1]["region"] == "cn" and "region" not in t["roster"][2]


async def test_no_cn_url_keeps_old_order(client, app):
    app.cfg.gw_hosts = ["127.0.0.1", "10.10.11.198"]
    app.cfg.internet_url = ",".join([HTTPS[0], CN, HTTPS[1]])
    app.cfg.cn_url = ""
    a = await (await client.post("/v1/auth/login", json={"node_id": "phone", "platform": "android"},
                                 headers={"X-Pam-Local": TEST_LOCAL_TOKEN})).json()
    assert [e["url"] for e in a["roster"]] == [LAN, *HTTPS, CN]  # 没标 cn_url 的公网明文入口照旧排 https 后面
    assert all("region" not in e for e in a["roster"])


def _cfg(tmp_path, name: str, gateway: str):
    d = tmp_path / name
    d.mkdir()
    (d / "config.toml").write_text(f"[gateway]\n{gateway}\n")
    return pamconfig.load_config(d)


def test_config_merges_cn_url_into_internet_url(tmp_path):
    c = _cfg(tmp_path, "a", f'internet_url = "{HTTPS[0]}/, {HTTPS[1]}"\ncn_url = "{CN}/"\ninternet_port = 18811')
    assert c.cn_urls == [CN] and c.internet_url == ",".join([*HTTPS, CN])  # Core 在 internet_port 上接它，relay_active 等照 internet_url 判
    assert not c.relay_active
    only = _cfg(tmp_path, "b", f'cn_url = "{CN}"')
    assert only.internet_url == CN and only.cn_urls == [CN]
    assert _cfg(tmp_path, "c", "internet_port = 18811").cn_urls == []


def test_deploy_config_renders_gateway_from_group_values():
    base = '[gateway]\npublic_url = "http://192.168.199.118:18810"\npublic_url_kind = "lan"\ninternet_url = "https://old.example"\ninternet_port = 18811\n'
    out = deploy_config.set_gateway_urls(base, internet_url=" ".join(HTTPS), cn_url=CN + "/")
    import tomllib

    gw = tomllib.loads(out)["gateway"]
    assert gw["internet_url"] == ",".join([*HTTPS, CN]) and gw["cn_url"] == CN  # cn 并进 internet_url：老版本 Core 也能起入口
    assert gw["public_url"] == "http://192.168.199.118:18810" and gw["internet_port"] == 18811  # 没传的键不动
    assert deploy_config.set_gateway_urls(out, internet_url=" ".join(HTTPS), cn_url=CN) == out  # 幂等
    assert tomllib.loads(deploy_config.set_gateway_urls(out, cn_url=""))["gateway"]["cn_url"] == ""  # 空 = 清掉国内入口，https 的不动
    fixed = deploy_config.set_gateway_urls(base, public_url="http://10.10.11.198:18810", public_url_kind="lan")
    assert tomllib.loads(fixed)["gateway"]["public_url"] == "http://10.10.11.198:18810"


@pytest.mark.parametrize("bad", ["ftp://x", "http://u:p@1.2.3.4:28810", "http://1.2.3.4:28810 http://a b", "familiar.example.com"])
def test_deploy_config_rejects_bad_urls(bad):
    if bad == "http://1.2.3.4:28810 http://a b":  # 空格分隔的两个地址，第二个「b」不是 URL
        bad = "http://1.2.3.4:28810 b"
    with pytest.raises(ValueError):
        deploy_config.set_gateway_urls("[gateway]\n", cn_url=bad)
    with pytest.raises(ValueError):
        deploy_config.set_gateway_urls("[gateway]\n", public_url="http://a:1 http://b:2")  # public_url 只能一个
    with pytest.raises(ValueError):
        deploy_config.set_gateway_urls("[gateway]\n", public_url_kind="nonsense")


def test_deploy_config_cli_only_touches_gateway_when_asked(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[gateway]\ninternet_url = "{HTTPS[0]}"\ninternet_port = 18811\n')
    assert deploy_config.main(["daheng", "--config", str(cfg)]) == 0
    import tomllib

    assert tomllib.loads(cfg.read_text())["gateway"]["internet_url"] == HTTPS[0] and "cn_url" not in tomllib.loads(cfg.read_text())["gateway"]
    assert deploy_config.main(["daheng", "--config", str(cfg), "--internet-url", ",".join(HTTPS), "--cn-url", CN]) == 0
    gw = tomllib.loads(cfg.read_text())["gateway"]
    assert gw["internet_url"] == ",".join([*HTTPS, CN]) and gw["cn_url"] == CN
