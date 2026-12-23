# 本机口令（X-Pam-Local）与「什么才算本机」的判定（P0-1 / P0-2 的根因修复，blue-patches/0001）：
#   ① 口令名只有一处真源（cli_local.HEADER）：cli_local.h_local_cli 与 trust.origin_of 逐字比对同一个头；
#   ② 只有「回环直连 + 口令对 + 不经隧道 / 反代 / 公网入口」才算本机客户端；
#   ③ 免登录（auto_login_ok）只认这条本机路和「同源的本机控制台页面」，「对端是回环」本身不再是理由；
#   ④ 壳内包页 app:// 只认自己发出去的 host 白名单，file:// 只认页面就在这台机器上。
from __future__ import annotations

import pytest

import trust_table_cases as T
from pam import cli_local
from pam.identity import trust

LOOPBACK = "127.0.0.1"
LAN = "192.168.1.9"


def req(remote: str, headers: dict, port: int = 18810, path: str = "/v1/auth/login"):
    return T.make_req(remote, headers, port, path)


def origin(app, remote: str, headers: dict, path: str = "/v1/auth/login") -> trust.Origin:
    return trust.origin_of(req(remote, headers, path=path), app)


def test_header_name_is_the_same_as_the_local_cli_endpoint():
    """口令头只有一处真源：cli_local 那一条是命令行自己发请求时用的名字，trust 这边是收请求时读的名字。"""
    assert trust.LOCAL_CLI_HEADER == cli_local.HEADER


def test_local_token_only_counts_on_plain_loopback(app):
    h = T.hdrs({trust.LOCAL_CLI_HEADER: app.local_token}, "127.0.0.1:18810")
    o = origin(app, LOOPBACK, h)
    assert o.local_cli_ok is True and trust.auto_login_ok(app, o) is True
    # 口令不对：和没带一样
    assert origin(app, LOOPBACK, {**h, trust.LOCAL_CLI_HEADER: "wrong"}).local_cli_ok is False
    # 口令对，但经隧道 / 反代 / 公网入口转进来：不算本机（回环上的别的进程都能带这个头，只有「直连」才是那台机器上的同一个用户）
    for relayed in ({"X-Forwarded-For": "1.2.3.4"}, {"X-Pam-Via": "noise"}, {"Forwarded": "for=1.2.3.4"}, {"X-Real-IP": "1.2.3.4"}):
        assert origin(app, LOOPBACK, {**h, **relayed}).local_cli_ok is False, relayed
    assert origin(app, LOOPBACK, {**h, "CF-Connecting-IP": "1.2.3.4"}).local_cli_ok is False
    # 局域网对端带对了口令也不算（口令只对「这台机器上的回环直连」有意义）
    assert origin(app, LAN, h).local_cli_ok is False


def test_loopback_without_the_token_is_not_enough(app):
    """实测过的 P0-1：回环上的任意进程（另一个脚本、浏览器里被投毒的页面）以前直接拿到令牌、无限铸 device_secret。"""
    o = origin(app, LOOPBACK, T.hdrs({}, "127.0.0.1:18810"))
    assert o.this_machine() is True and o.local_cli_ok is False
    assert trust.auto_login_ok(app, o) is False


def test_same_origin_console_page_still_logs_in_without_token(app):
    """本机 Web 控制台（Origin 与 Host 同源，且 Host 是回环）照旧免登录：本机自己发出去的页面也是本机。"""
    o = origin(app, LOOPBACK, T.hdrs({"Origin": "http://127.0.0.1:18810"}, "127.0.0.1:18810"))
    assert trust.same_origin_page(o) is True and trust.auto_login_ok(app, o) is True
    # 本机另一个端口上的页面是另一个源：不算
    o2 = origin(app, LOOPBACK, T.hdrs({"Origin": "http://127.0.0.1:5173"}, "127.0.0.1:18810"))
    assert trust.same_origin_page(o2) is False and trust.auto_login_ok(app, o2) is False


def test_shell_app_pages_only_from_the_whitelisted_hosts(app):
    """app:// 的 scheme 本身不是身份（别的 App 也能注册同名 scheme）：只认我们自己发出去的 host。"""
    for host in ("familiar", "com.familiar.app", "dev.yoli.pam"):
        o = origin(app, LOOPBACK, T.hdrs({"Origin": f"app://{host}"}, "127.0.0.1:18810"))
        assert trust.origin_ok(app, o, "/v1/auth/login") is True, host
        assert trust.auto_login_ok(app, o) is True, host  # 壳内包页 + 回环直连 = 本机客户端
    evil = origin(app, LOOPBACK, T.hdrs({"Origin": "app://evil"}, "127.0.0.1:18810"))
    assert trust.origin_ok(app, evil, "/v1/auth/login") is False
    assert trust.auto_login_ok(app, evil) is False
    # 桌面壳的包内页加入远端 Core：经公网入口 / 隧道中继进来时 origin_ok 照常放行 app://familiar，
    # 但公网入口不给本机免登录；公网网页 Origin 仍拒
    for hdrs in ({"Origin": "app://familiar", "CF-Connecting-IP": "203.0.113.9"}, {"Origin": "app://familiar", "X-Pam-Via": "noise"}):
        o = origin(app, LOOPBACK, T.hdrs(hdrs, "familiar.yoliyoli.uk"))
        assert trust.origin_ok(app, o, "/v1/noise") is True, hdrs
        assert trust.auto_login_ok(app, o) is False, hdrs
    bad = origin(app, LOOPBACK, T.hdrs({"Origin": "https://evil.example", "CF-Connecting-IP": "203.0.113.9"}, "familiar.yoliyoli.uk"))
    assert trust.origin_ok(app, bad, "/v1/noise") is False


def test_file_pages_are_local_only_in_the_machines_neighbourhood(app):
    """file:// 页面：只有页面就在这台机器上（对端回环 / 私网）才算；公网、隧道转进来的不算。"""
    local = origin(app, LOOPBACK, T.hdrs({"Origin": "file://x"}, "127.0.0.1:18810"))
    assert trust.origin_ok(app, local, "/v1/auth/login") is True and trust.auto_login_ok(app, local) is True
    lan = origin(app, LAN, T.hdrs({"Origin": "file://x"}, "192.168.1.9:18810"))
    assert trust.origin_ok(app, lan, "/v1/auth/login") is True
    far = origin(app, LOOPBACK, T.hdrs({"Origin": "file://x", "X-Forwarded-For": "1.2.3.4"}, "127.0.0.1:18810"))
    assert trust.origin_ok(app, far, "/v1/auth/login") is False


def test_single_label_host_names_are_not_private_names(app):
    """单段名（nas）谁都能往 Host 里写：只在配置里登记过时才算我们的入口（以前一律放行 = 任意名字当私网名认了）。"""
    assert trust.host_ok(app, "nas") is False
    assert trust.host_ok(app, "mac.local") is True and trust.host_ok(app, "localhost:5173") is True
    app.cfg.public_url = "https://nas.example.org"
    assert trust.host_ok(app, "nas.example.org") is True
    assert trust.origin_ok(app, origin(app, LOOPBACK, T.hdrs({"Origin": "https://evil.example"}, "127.0.0.1:18810")), "/v1/ws") is False


@pytest.mark.parametrize("page", [None, "null"])
def test_native_clients_and_opaque_pages_keep_their_old_verdict(app, page):
    """不带 Origin 的原生客户端照旧；Origin: null（沙箱 iframe / data: 页）在认证路径上仍然拒。"""
    o = origin(app, LOOPBACK, T.hdrs({} if page is None else {"Origin": page}, "127.0.0.1:18810"))
    assert trust.origin_ok(app, o, "/v1/ws") is (page is None)


async def test_url_ticket_replaces_the_token_in_the_query_string(app, tmp_path):
    """B8：不能带 Authorization 头的资源读取使用短期票据，登录令牌不进查询串。
    同一张票在 60 秒内可用于 8 次分段或重复读取，受路径限制，用完不影响登录本身。"""
    from aiohttp.test_utils import TestClient, TestServer

    from conftest import gw_tasks
    from pam.entry.gateway import Gateway
    from pam.identity.auth import _h

    (tmp_path / "webdist").mkdir()
    (tmp_path / "webdist" / "index.html").write_text("<html>pam web</html>")
    gw = Gateway(app, tmp_path / "webdist")
    c = TestClient(TestServer(gw.make_app()))
    await c.start_server()
    try:
        tok = app.auth.login("ph", "android", local=False)
        who = app.auth.check_access(tok["access_token"])
        minted = trust.issue_url_ticket(app, who, _h(tok["access_token"]), "/v1/health")
        assert set(minted) == {"ticket", "expires_in"}
        assert minted["expires_in"] == 60
        # 用公网入口头把「本机回环」这一档排除掉：否则 health 光凭 this_machine 就给运行细节，验不出票有没有生效
        pub = {"CF-Connecting-IP": "203.0.113.9"}
        for use in range(1, 9):
            details = await (await c.get(f"/v1/health?ticket={minted['ticket']}", headers=pub)).json()
            assert "scheduler" in details, f"第 {use} 次应能读取本人运行详情"
        again = await (await c.get(f"/v1/health?ticket={minted['ticket']}", headers=pub)).json()
        assert "scheduler" not in again  # 第 9 次只能读取匿名健康状态
        other = trust.issue_url_ticket(app, who, _h(tok["access_token"]), "/v1/files/abc")
        r = await c.get(f"/v1/health?ticket={other['ticket']}", headers=pub)
        assert r.status == 200 and "scheduler" not in await r.json()  # 票绑路径：换一条路径不认
        assert app.auth.check_access(tok["access_token"])["node_id"] == "ph"  # 票用完不影响令牌本身
    finally:
        for task in list(gw_tasks()):
            task.cancel()
        await c.close()
