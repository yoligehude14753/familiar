# 本机免登录只认「带对 <数据目录>/core.json 口令（X-Pam-Local）的回环直连」或「同源的本机控制台页面」：
# 局域网 / tailnet 来的新设备一律要凭证（加入链接 / 设备凭据）；公网入口、Noise 隧道 / 中继、本机反代转到回环的不算本机；
# 已登录设备刷新照旧；/v1/health 的 auto_login 和灵感站点免令牌按同一条规则。
# 口令已物理删除：局域网来的设备不再有「输口令」这条路。
# 对端地址用测试中间件改写（X-Test-Remote），不碰真实 ~/.pam，不依赖钟点。
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from pam.entry.gateway import Gateway
from test_gateway import connect
from conftest import gw_tasks

LAN, TAILNET = "192.168.1.20", "100.101.102.103"
RELAYED = ({"X-Pam-Via": "noise"}, {"CF-Connecting-IP": "203.0.113.9"}, {"X-Forwarded-For": "203.0.113.9"},
           {"Forwarded": "for=203.0.113.9"}, {"X-Real-IP": "203.0.113.9"})


@web.middleware
async def fake_remote(req, handler):
    r = req.headers.get("X-Test-Remote")
    return await handler(req.clone(remote=r) if r else req)


@pytest.fixture
async def client(app, tmp_path):
    (tmp_path / "webdist").mkdir()
    (tmp_path / "webdist" / "index.html").write_text("<html>pam web</html>")
    gw = Gateway(app, tmp_path / "webdist")
    wa = gw.make_app()
    wa.middlewares.insert(0, fake_remote)
    # 默认带本机口令：本机回环的请求就是“本机客户端”（远端用 X-Test-Remote 改写，不带口令）
    c = TestClient(TestServer(wa), headers={"X-Pam-Local": app.local_token})
    await c.start_server()
    c.gw = gw
    yield c
    for t in list(gw_tasks()):
        t.cancel()
    await c.close()


def body(node="n1", platform="android", **kw):
    return {"node_id": node, "platform": platform, "display_name": "新设备", **kw}


async def post_login(client, remote=None, headers=None, **kw):
    """remote=None 表示“Core 本机回环”：带上本机口令（真实客户端读 <数据目录>/core.json 的那一枚）。
    远端（LAN / tailnet / 公网）一律不带——那才是要被拒的那条路。"""
    h = {**({} if remote else {"X-Pam-Local": client.gw.app.local_token}),
         **({"X-Test-Remote": remote} if remote else {}), **(headers or {})}
    if _loopback(remote):
        h["X-Pam-Local"] = client.gw.app.local_token  # 本机回环的“本机客户端”都带着这一枚（真实部署在 core.json 里）
    return await client.post("/v1/auth/login", json=body(**kw), headers=h)


def _loopback(remote: str | None) -> bool:
    return remote is None or remote in ("127.0.0.1", "::1", "::ffff:127.0.0.1")


async def health_auto(client, remote=None, headers=None):
    h = {**({"X-Test-Remote": remote} if remote else {}), **(headers or {})}
    if _loopback(remote):
        h["X-Pam-Local"] = client.gw.app.local_token
    return (await (await client.get("/v1/health", headers=h)).json())["auto_login"]


def own(app):
    """有主人：登记一台设备（device 表非空 = 不是「还没主人」）。"""
    app.auth.upsert_device("owner-phone", "android", "我的手机", "phone")


async def test_loopback_on_core_machine_needs_no_credential(client, app):
    """本机回环 + 带对本机口令（core.json 那一枚）= 本机客户端，免登录进门（blue-patches/0001 起口令是必需的那一半）。"""
    own(app)
    for remote in (None, "127.0.0.1", "::1", "::ffff:127.0.0.1"):
        r = await post_login(client, remote, node="cli-" + str(remote))
        assert r.status == 200, remote
        assert await health_auto(client, remote) is True
    r = await post_login(client, node="pam-setup", platform="web", internal=True)  # pam setup / 发版冒烟：本机 internal
    assert r.status == 200


@pytest.mark.parametrize("remote", [LAN, TAILNET])
async def test_lan_and_tailnet_new_device_needs_credential(client, app, remote):
    own(app)
    assert await health_auto(client, remote) is False
    r = await post_login(client, remote)
    assert r.status == 401 and (await r.json())["error"]["code"] == "unauthorized"
    r = await post_login(client, remote, node="n2", platform="web", internal=True)  # 自称内部登录也不免
    assert r.status == 401 and (await r.json())["error"]["code"] == "unauthorized"
    assert app.auth.device("n1") is None and app.auth.device("n2") is None
    # 局域网来的设备只有两条合法通道：加入链接（域层兑换）或自己已经有的设备凭据
    token = app.auth.create_pairing("owner-phone")["token"]
    assert app.auth.redeem_pairing(token, "n1", "android", "新设备")["access_token"]
    assert app.auth.device("n1") is not None


@pytest.mark.parametrize("headers", RELAYED)
async def test_forwarded_to_loopback_is_not_local(client, app, headers):
    """对端是回环，但带隧道 / Cloudflare / 反代头：不算 Core 本机。"""
    own(app)
    assert await health_auto(client, headers=headers) is False
    r = await post_login(client, headers=headers)
    assert r.status == 401
    r = await post_login(client, headers=headers, node="drv-chat", platform="web")
    assert r.status == 401


async def test_public_port_is_not_local(client, app):
    """公网入口（cloudflared / edge 反向隧道 / 家宽 Caddy）都转到 127.0.0.1:internet_port：落在这个口上的不算本机。"""
    own(app)
    app.cfg.internet_url, app.cfg.internet_port = "https://core.example.net", client.server.port
    assert await health_auto(client) is False
    assert (await post_login(client)).status == 401


def test_noise_tunnel_marks_every_request():
    """Noise 隧道（局域网 Noise、公网、中继都走它）转给网关的 HTTP / WS 都带 X-Pam-Via，且 /v1/auth/ 不走隧道。"""
    from pam.mesh import tunnel
    from pam.identity.trust import RELAYED_HEADERS
    src = open(tunnel.__file__, encoding="utf-8").read()
    assert src.count('("X-Pam-Via", "noise")') >= 2 and "X-Pam-Via" in RELAYED_HEADERS
    assert "/v1/auth/" in tunnel.DENY


async def test_first_device_on_unowned_core_needs_a_local_proof(client, app):
    """还没有主人时也不再接受局域网直连抢注（P0-2）：同一张 Wi-Fi 上的人先发一次 login 就能当主人，这是实测过的。
    首台设备只有两条路：本机（带 core.json 里的口令）或一次性加入链接（Noise）。"""
    assert app.cfg.auto_login is True and app.auth.unowned()
    r = await post_login(client, LAN, node="first-lan")
    assert r.status == 401 and app.auth.device("first-lan") is None
    assert await health_auto(client, LAN) is False
    # 本机（带口令）照旧是首台设备进门的那条路
    local = await post_login(client, None, node="first-local")
    assert local.status == 200 and app.auth.device("first-local")
    assert app.auth.unowned() is False


async def test_removed_devices_still_count_as_owned(client, app):
    app.auth.upsert_device("old", "android", "旧手机", "phone")
    app.auth.remove_device("old")
    assert not app.auth.unowned()
    assert (await post_login(client, LAN, node="new")).status == 401


async def test_logged_in_device_refresh_unaffected(client, app):
    own(app)
    tok = app.auth.login("ph", "android", local=False)  # 局域网来的设备已经拿到令牌（加入链接兑换而来）
    r = await client.post("/v1/auth/refresh", json={"refresh_token": tok["refresh_token"], "node_id": "ph"}, headers={"X-Test-Remote": LAN})
    assert r.status == 200
    new = await r.json()
    _, ok = await connect(client, new["access_token"], node_id="ph")
    assert ok["type"] == "hello_ok"


async def test_logged_in_device_can_use_device_secret_from_lan(client, app):
    """局域网里的同一台设备丢了令牌：拿设备凭据换，不需要口令、也不需要别的设备批准。"""
    own(app)
    tok = app.auth.login("ph", "android")
    r = await client.post("/v1/auth/device", json={"secret": tok["device_secret"], "node_id": "ph", "platform": "android"},
                          headers={"X-Test-Remote": LAN})
    assert r.status == 200 and (await r.json())["node_id"] == "ph"
    r = await client.post("/v1/auth/device", json={"secret": "pds_nope", "node_id": "ph", "platform": "android"},
                          headers={"X-Test-Remote": LAN})
    assert r.status == 401


@pytest.mark.cfg(auto_login=False)
async def test_auto_login_off_loopback_needs_credential_too(client, app):
    own(app)
    assert await health_auto(client) is False
    assert (await post_login(client)).status == 401
    assert app.auth.device("n1") is None


async def test_inspiration_site_needs_token_from_lan(client, app):
    own(app)
    site = app.cfg.data_dir / "inspiration-site"
    site.mkdir(parents=True, exist_ok=True)
    (site / "index.html").write_text("<!doctype html><title>insp</title>")
    for remote in (LAN, TAILNET):
        assert (await client.get("/inspiration/", headers={"X-Test-Remote": remote})).status == 401
    assert (await client.get("/inspiration/", headers={"X-Pam-Via": "noise"})).status == 401
    assert (await client.get("/inspiration/", headers={"X-Pam-Local": app.local_token})).status == 200  # Core 本机（带本机口令）照旧
    tok = app.auth.login("ph", "android", local=False)["access_token"]
    r = await client.get("/inspiration/", headers={"X-Test-Remote": LAN, "Authorization": "Bearer " + tok})
    assert r.status == 200


async def test_app_downloads_stay_public(client, app):
    """安装包本来就公开（包里没有令牌和密钥）：局域网、公网都不要令牌。"""
    own(app)
    dist = app.cfg.data_dir / "dist"
    dist.mkdir(parents=True, exist_ok=True)
    (dist / "app-cn-debug.apk").write_bytes(b"PK apk")
    for h in ({"X-Test-Remote": LAN}, {"CF-Connecting-IP": "203.0.113.9"}):
        assert (await client.get("/v1/app/android.apk", headers=h)).status == 200


async def test_solo_core_only_loopback_gets_auto_login(client, app):
    """独立本机核（core_id = mac-solo / win-solo）：auto_login 恒开、又同时监听局域网私网地址（[gateway] lan_auto），
    「还没有主人」的那几十秒绝不能让同一张 Wi-Fi 上的设备先 POST /v1/auth/login 抢成主人：
    只有「回环 + 本机口令」（壳 / 命令行读 core.json）免登录，局域网 / tailnet 来的一律 401，
    必须走一次性加入链接 + Noise（或自己的设备凭据）。"""
    app.cfg.core_id = "mac-solo"
    assert app.auth.unowned()
    assert await health_auto(client, LAN) is False
    r = await post_login(client, LAN)
    assert r.status == 401 and (await r.json())["error"]["code"] == "unauthorized"
    assert app.auth.unowned() and app.auth.device("n1") is None  # 没被抢注：还是「还没有主人」
    assert (await post_login(client, TAILNET, node="n2")).status == 401
    assert (await post_login(client, LAN, node="n3", platform="web", internal=True)).status == 401  # 自称内部也不行
    assert app.auth.device("n1") is None and app.auth.device("n3") is None
    # 本机回环照旧免登录（Mac / Windows 壳、pam 命令行走这条）
    local = await post_login(client, None, node="local-shell")
    assert local.status == 200 and app.auth.device("local-shell")
    # 之后局域网来的新设备也还是要凭证
    assert (await post_login(client, LAN, node="n4")).status == 401
