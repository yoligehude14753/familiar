# 全链路网络矩阵（plan「Worker 6」S1–S8）：扫码加入这条路上的「名册怎么生成 / 哪条线真的通 / 令牌只兑一次 /
# 端上报错与相册入口 / 零模型闸门 / 安全红线」，全部进程内跑真对象：真 App（真 sqlite、真事件总线）、
# 真 aiohttp Gateway（TestServer 或 AppRunner + TCPSite）、真 Noise 握手（pam.identity.noise 的 Handshake/NoiseChannel）。
#
# 覆盖分工（哪些是真跑、哪些只能是静态断言，见每个用例的 docstring）：
#   S1 同 Wi-Fi 无外网：lan_auto 动态监听（真绑 + 真 HTTP）+ 名册只有 lan、无回环、无 web_link → 真兑换拿令牌
#   S2 跨网：名册 [死 LAN, 活 Relay] → 并发探 /v1/health 选 Relay → 经中继（WS 转发）只兑换一次 → 重放 unauthorized
#   S3 换 Wi-Fi：LanSites.sync 换地址 → network.updated → 重新 pairing.create 拿到新地址
#   S4 / S5 端上 UI 与中继引导页：Core 进程内跑不了 Kotlin/Swift/浏览器 → 静态断言源码关键分支；
#        中继 worker.js 用 node 子进程真跑（import 默认导出、打 fetch），断言 /h/<id> 回引导页而 WS / health 不变
#   S6 错误闭环：过期 / 已用 / node_taken / 只剩中继时 no_reachable_entry 的错误码真跑；纯回环核照出链接（FIX-BUILD-META）；端上渲染静态断言
#   S7 零模型：真 Core（真 LLMClient、无任何模型来源）→ models.list usable=false、chat.stream 一个正文 token 都不出
#   S8 安全红线：check_host 拒通配、Solo 核局域网登录 401、名册不出回环、中继不当 web_link、品牌门禁子进程 rc=0
#
# 不联网：aiohttp 只连 127.0.0.0/8 与一个「探不通」的私网地址；conftest 把环境代理指到 127.0.0.1:9，
# 真模型一律不参与（S7 恰好要「没有模型」）。
#
# 跑：cd core && .venv/bin/python -m pytest tests/test_e2e_qr_network_matrix.py -q -p no:cacheprovider
from __future__ import annotations

import asyncio
import json
import re
import shutil
import socket
import subprocess
import sys
import textwrap
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from conftest import gw_tasks
from pam.app import App
from pam.conf.config import load_config
from pam.entry import gateway as gw_mod
from pam.entry import lan_listener as L
from pam.entry.gateway import Gateway, LanSites, check_host
from pam.identity.auth import AuthError
from pam.model.llm import LLMClient
from test_device_pairing import decode_link, noise_hello  # 现成的 Noise 加入助手（真 Handshake + 真帧）
from test_e2e_onboarding_first_token import last_seq, rpc, wait_event  # 零模型那条路径的现成 RPC harness
from test_gateway import connect  # 真 WS 客户端：hello → hello_ok → req/res

REPO = Path(__file__).resolve().parents[2]  # core/tests -> core -> 仓库根
HID = "abcdefghijklmnop"  # 中继 host_id 的形状（keys.py：16 个 base32 小写字母）


def old_brand_needles() -> list[str]:
    """旧品牌的针：不在本文件写字面量，从「旧名唯一合法的两个住处」取。
    为什么不能写：ops/ci/check_brand.py 的别名/文本命中是「只减不增」的基线（S8 那条会把整仓扫一遍），
    在用例里再写一遍旧名 = 让品牌门禁自己变红（基线变多，门禁 rc=1）。
    取法：改名前的标识符表（白名单里）的 url_schemes 里最短那条就是裸旧名（其余是它的变体）+ 别名表（白名单里）的原文。"""
    ident = json.loads((REPO / "core/src/pam/data/pre_rename_identity.json").read_text(encoding="utf-8"))
    needles = [min(ident["url_schemes"], key=len)]
    alias = REPO / "ops/ci/brand_aliases.json"
    # 别名表随 ops/ 走，开源仓导出时不在：那份树里针只取身份表（唯一真源，也是导出仓里还在的那一份）。
    # 私有树里别名表在 → 针与以前完全一样。
    if alias.is_file():
        needles += [a["text"] for a in json.loads(alias.read_text(encoding="utf-8"))["aliases"]]
    return needles


DEAD_LAN = "192.168.5.9"  # 名册里那条「不在同一张 Wi-Fi」的局域网地址（探不通，用 0.5s 超时兜住）


# ---------------------------------------------------------------- 公共夹具与助手
@web.middleware
async def fake_remote(req, handler):
    """把对端地址改写成 X-Test-Remote（同 tests/test_lan_login.py 的思路）：局域网 / tailnet 来的请求在进程内可复现。"""
    r = req.headers.get("X-Test-Remote")
    return await handler(req.clone(remote=r) if r else req)


@pytest.fixture
async def client(app, tmp_path):
    """真的 aiohttp 服务端：TestServer 里跑真 Gateway（同一进程、真 sqlite、真路由、真 RPC）。"""
    webdir = tmp_path / "webdist"
    webdir.mkdir(exist_ok=True)
    (webdir / "index.html").write_text("<html>familiar web</html>", encoding="utf-8")
    gw = Gateway(app, webdir)
    wa = gw.make_app()
    wa.middlewares.insert(0, fake_remote)
    c = TestClient(TestServer(wa))
    await c.start_server()
    c.gw = gw
    yield c
    for t in list(gw_tasks()):
        t.cancel()
    await c.close()


def lan_ip() -> str:
    """这台机器真实的 RFC1918 出口地址（真跑 lan_listener.detect）；没网卡的机器退一只占位私网地址，断言不变。"""
    got = L.detect()
    return got[0] if got else "192.168.1.23"


def only_lan(app, ip: str | None = None, port: int = 18820) -> str:
    """把 Core 摆成「同 Wi-Fi、没外网、没中继」的独立本机核：只监听回环 + 一条动态私网地址。"""
    ip = ip or lan_ip()
    app.cfg.core_id = "mac-solo"
    app.cfg.lan_auto = True
    app.cfg.public_url, app.cfg.public_url_kind = "", ""
    app.cfg.internet_url, app.cfg.cn_url, app.cfg.relay_url = "", "", ""
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1"], port
    app.lan_hosts = [ip]
    return ip


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def owner_ws(client, app, node_id: str = "mac1", platform: str = "macos"):
    """一台已加入的电脑：域层签发令牌（HTTP 本机免登录关着也不影响），再连 WS 拿 RPC 通道。"""
    token = app.auth.login(node_id, platform, "我的 Mac")
    w, hello = await connect(client, token["access_token"], node_id=node_id)
    assert hello["type"] == "hello_ok", hello
    return w


async def probe_health(url: str, timeout: float = 0.5) -> bool:
    """端侧阶段 1 的那一下：GET <入口>/v1/health（不消费令牌）。探不通一律 False，不抛。"""
    try:
        async with asyncio.timeout(timeout):
            async with aiohttp.ClientSession(trust_env=False) as h:
                async with h.get(url.rstrip("/") + "/v1/health") as r:
                    return r.status == 200
    except Exception:  # noqa: BLE001 —— 连不上 / 超时 / DNS 都可能，对「选路」来说都是不可达
        return False


class _StubSite:
    """绑不上的地址（本机没有这张网卡）用桩顶上：只记启停，证明 LanSites 真的在关它。"""

    def __init__(self):
        self.stopped = False

    async def stop(self):
        self.stopped = True


class RelayStandIn:
    """照 relay/worker.js 的两条转发做本机假中继：GET /h/<id>/v1/health → Core /v1/health；WS /h/<id>/v1/noise → Core /v1/noise
    （密文帧原样双向转发）。真中继也只做这两件事，所以经它完成的 Noise 握手与直连 Core 的字节完全一样。"""

    def __init__(self, core: str, hid: str):
        self.core, self.hid, self.url, self.hits = core, hid, "", []
        self.runner: web.AppRunner | None = None
        self.http: aiohttp.ClientSession | None = None

    async def h_health(self, req):
        hid = req.match_info["hid"]
        self.hits.append(("health", hid))
        async with self.http.get(f"{self.core}/v1/health") as up:
            return web.Response(status=up.status, body=await up.read(), content_type="application/json")

    async def h_noise(self, req):
        hid = req.match_info["hid"]
        self.hits.append(("noise", hid))
        up = await self.http.ws_connect(f"{self.core}/v1/noise")
        down = web.WebSocketResponse()
        await down.prepare(req)

        async def pump(src, dst):
            try:
                async for msg in src:
                    if msg.type == aiohttp.WSMsgType.BINARY:
                        await dst.send_bytes(msg.data)
                    elif msg.type == aiohttp.WSMsgType.TEXT:
                        await dst.send_str(msg.data)
                    else:
                        break
            except Exception:  # noqa: BLE001 —— 一边先关掉时的正常收尾
                pass

        tasks = [asyncio.ensure_future(pump(down, up)), asyncio.ensure_future(pump(up, down))]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await up.close()
            await down.close()
        return down

    def ws_connect(self, path, headers=None):
        """给 noise_hello 用的入口：它按 <入口>/v1/noise 连，这里改写成 <中继>/h/<id>/v1/noise。"""
        return self.http.ws_connect(f"{self.url}/h/{self.hid}{path}", headers=headers or {})

    async def start(self, host: str = "127.0.0.1"):
        """host：绑哪张网卡。**不能是 127.0.0.1**——配对名册会把挂在回环上的中继剔掉（别的设备打开只会连到它自己那台机器，
        见 test_device_pairing.test_pairing_roster_drops_a_loopback_relay_but_core_roster_keeps_it），
        这里要测的是中继线路本身，所以假中继绑在本机真实私网地址上（仍然是本机流量，不联网）。"""
        wa = web.Application()
        wa.router.add_get("/h/{hid}/v1/health", self.h_health)
        wa.router.add_get("/h/{hid}/v1/noise", self.h_noise)
        self.runner = web.AppRunner(wa)
        await self.runner.setup()
        site = web.TCPSite(self.runner, host, 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        self.url = f"http://{host}:{port}"
        self.http = aiohttp.ClientSession(trust_env=False)
        return self

    async def stop(self):
        if self.http is not None:
            await self.http.close()
        if self.runner is not None:
            await self.runner.cleanup()


def read_text(rel: str) -> str:
    p = REPO / rel
    assert p.is_file(), f"找不到 {rel}（仓库根 {REPO}）"
    return p.read_text(encoding="utf-8")


# =====================================================================================
# S1 同 Wi-Fi + 无外网 / 关中继：动态监听只绑本机私网地址，名册只有 lan，一次兑换拿令牌
# =====================================================================================
async def test_S1_本机核双轨监听只绑回环和私网地址_绝不绑通配(app, tmp_path):
    """lan_auto 打开后：127.0.0.1 那条由配置绑，私网地址由 LanSites 动态开 TCPSite，两条都真的在服务
    （真绑真连：用这台机器真实的 Wi-Fi / 以太网私网地址，不是替身）。0.0.0.0 / :: 既不进候选，也过不了
    check_host（安全红线，见 S8）。这台机器一张私网网卡都没有时这一条 skip：真绑定无从验证，
    探测 / 名册 / 事件那几层由 S1 的名册用例与 S3 覆盖。"""
    dynamic = (L.detect() or [None])[0]
    if dynamic is None:
        pytest.skip("这台机器没有 RFC1918 私网地址：真绑那一路无从验证")
    app.cfg.core_id = "mac-solo"
    app.cfg.lan_auto = True
    app.cfg.gw_hosts = ["127.0.0.1"]
    app.lan_hosts = []
    port = free_port()
    seen: list[dict] = []
    app.bus.observe(lambda ev: seen.append(ev) if ev.get("event") == "network.updated" else None)

    webdir = tmp_path / "webdist"
    webdir.mkdir(exist_ok=True)
    gw = Gateway(app, webdir)
    runner = web.AppRunner(gw.make_app())
    await runner.setup()
    main = web.TCPSite(runner, "127.0.0.1", port)
    await main.start()
    lan = LanSites(app)
    try:
        assert await lan.sync(runner, port, fixed=("127.0.0.1",), detect=lambda: [dynamic]) == [dynamic]
        assert set(lan.sites) == {dynamic}  # 配置里写死的回环不重复开
        assert not ({"0.0.0.0", "::"} & set(lan.sites))  # 通配地址一律不进 sites
        assert app.lan_hosts == [dynamic]
        assert seen and seen[-1]["payload"]["lan"] == [dynamic]  # network.updated 带着当前这批地址
        async with aiohttp.ClientSession(trust_env=False) as h:
            for host in ("127.0.0.1", dynamic):  # 双轨：两条线都在真的出 HTTP
                r = await h.get(f"http://{host}:{port}/v1/health")
                assert r.status == 200, (host, await r.text())
                assert (await r.json())["ok"] is True
        # 地址消失（换 Wi-Fi / 拔网线）：site 关掉，名册与事件跟着清空
        assert await lan.sync(runner, port, fixed=("127.0.0.1",), detect=lambda: []) == []
        assert lan.sites == {} and app.lan_hosts == [] and seen[-1]["payload"]["lan"] == []
    finally:
        await lan.close()
        await runner.cleanup()


async def test_S1_同WiFi下名册只有局域网入口_无回环无web链接_兑换一次拿到令牌(client, app):
    """Solo 核起 lan_auto、只有一条私网地址、没公网没中继时，devices.pairing.create 必须给出：
    名册只有 lan（含真实私网 IP）、绝无 127.0.0.1、web_link 为空串、不出现 loopback_only；手机拿这条链接
    走真 Noise 握手兑换一次就拿到 access/refresh/device_secret，待用名额清零。"""
    ip = only_lan(app)
    assert L.is_lan_address(ip), ip
    owner = await owner_ws(client, app)
    try:
        res = await owner.req("devices.pairing.create")
        assert res["ok"] is True, res
        pairing = res["result"]
        payload = decode_link(pairing["link"])  # 二维码里真正编进去的那份载荷
        assert [r["kind"] for r in payload["r"]] == ["lan"], payload["r"]
        assert payload["r"][0]["url"] == f"http://{ip}:18820"
        assert not [r for r in payload["r"] if "127.0.0.1" in r["url"] or "localhost" in r["url"] or r["kind"] == "local"]
        assert pairing["web_link"] == ""  # 没有 https 公网入口：不给一条手机上打不开的链接
        assert "loopback_only" not in pairing  # 新版按 no_reachable_entry 先拦，这个旧字段不该再出现
        assert pairing["reachability"]["lan"] == [f"http://{ip}:18820"]
        assert pairing["reachability"]["relay"]["state"] == "disabled"
        hello = {"type": "hello", "stream_modes": ["v2"], "pairing_token": payload["t"], "node_id": "phone",
                 "platform": "android", "display_name": "Pixel", "device_family": "phone", "last_seq": 0}
        joined = await noise_hello(client, hello, payload["k"])  # 真 Handshake + 真 NoiseChannel
        assert joined["type"] == "hello_ok", joined
        auth = joined["auth"]
        assert auth["access_token"].startswith("pat_") and auth["refresh_token"].startswith("prt_")
        assert auth["device_secret"].startswith("pds_")
        assert app.auth.check_access(auth["access_token"])["node_id"] == "phone"
        assert app.auth.device("phone")["device_family"] == "phone"
        assert app.auth.pairing_pending() == 0  # 一次性：兑完即销
    finally:
        await owner.ws.close()


# =====================================================================================
# S2 异地跨网：名册 [死 LAN, 活 Relay] → 并发探路选 Relay → 只兑换一次，令牌不被消费两次
# =====================================================================================
async def test_S2_跨网时只走活的Relay线路_加入码只被消费一次(client, app, tmp_path):
    """名册里有两条：一条探不通的局域网、一条通的 Relay（本机假中继，照 worker.js 转发 health 与 noise WS）。
    复刻端侧两阶段：先并发探 /v1/health（不消费令牌），只把探通的那条当候选；再经中继线路做唯一一次 Noise 兑换。
    第二次拿同一个码换一台设备必须 unauthorized，且待用名额已清零——证明 pairing_token 没被消费两次。"""
    relay_host = (L.detect() or [None])[0]
    if relay_host is None:
        pytest.skip("这台机器没有 RFC1918 私网地址：假中继不能绑在 127.0.0.1（配对名册会剔掉回环中继），真绑无从验证")
    relay = await RelayStandIn(str(client.make_url("")).rstrip("/"), app.keys.host_id).start(relay_host)
    try:
        # Core 摆成「有中继、没 https 入口」：relay_active 才为真（有 https 入口时不连中继）
        app.cfg.core_id = "mac-solo"
        app.cfg.public_url, app.cfg.public_url_kind = "", ""
        app.cfg.internet_url, app.cfg.cn_url = "", ""
        app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1", DEAD_LAN], 18810
        app.lan_hosts = []
        token_file = tmp_path / "relay.token"
        token_file.write_text("relay-token")
        app.cfg.relay_url, app.cfg.relay_token_file = relay.url, token_file
        assert app.cfg.relay_active

        roster = app.auth.pairing_roster()
        assert [r["kind"] for r in roster] == ["lan", "relay"], roster  # 局域网排在中继前面（同 Wi-Fi 优先）
        assert roster[0]["url"] == f"http://{DEAD_LAN}:18810" and roster[1]["url"] == f"{relay.url}/h/{app.keys.host_id}"

        # 阶段 1：并发探路（死 LAN 与活中继同时探，慢的那条不会挡住快的那条）
        reach = dict(zip([r["url"] for r in roster], await asyncio.gather(*[probe_health(r["url"]) for r in roster])))
        assert reach[roster[0]["url"]] is False, "那条局域网地址应该探不通"
        assert reach[roster[1]["url"]] is True, "中继线路应该探得通"
        chosen = next(r for r in roster if reach[r["url"]])
        assert chosen["kind"] == "relay"

        owner = await owner_ws(client, app)
        try:
            pairing = (await owner.req("devices.pairing.create"))["result"]
        finally:
            await owner.ws.close()
        payload = decode_link(pairing["link"])
        assert [r["kind"] for r in payload["r"]] == ["lan", "relay"]  # 名册照旧完整：先连哪条由端上探路决定
        assert pairing["web_link"] == ""  # 中继绝不当网页链接（浏览器打开 /h/<id> 只有引导页）

        # 阶段 2：经胜出的 Relay 线路做唯一一次兑换（WS 帧由假中继原样转发）
        hello = {"type": "hello", "stream_modes": ["v2"], "pairing_token": payload["t"], "node_id": "phone",
                 "platform": "android", "display_name": "Pixel", "last_seq": 0}
        joined = await noise_hello(relay, hello, payload["k"])
        assert joined["type"] == "hello_ok", joined
        assert app.auth.check_access(joined["auth"]["access_token"])["node_id"] == "phone"
        assert app.auth.pairing_pending() == 0
        assert [h[0] for h in relay.hits] == ["health", "noise"], relay.hits  # 探路 1 次 + 兑换 1 次，没有第二次握手
        assert all(h[1] == app.keys.host_id for h in relay.hits)

        # 同一个码换另一台设备：必须 unauthorized（码已被消费），且没有多出设备
        replay = await noise_hello(client, {**hello, "node_id": "phone2"}, payload["k"])
        assert replay["error"]["code"] == "unauthorized", replay
        assert not app.auth.device("phone2")
        assert app.auth.pairing_pending() == 0
    finally:
        await relay.stop()


def test_S2_端侧探路是并发且中继不打device_cookie_静态断言():
    """端上（web/src/lib/join.ts）的两阶段：pickRoute 并发探 /v1/health 选路，阶段 2 只对胜出线路发一次 hello；
    中继线路上不打 /v1/auth/device（必 404）。Android/Web 的 UI 进程内跑不了，这里钉住实现形状。"""
    join = read_text("web/src/lib/join.ts")
    assert "await pickRoute(j.roster" in join  # 阶段 1：并发探路（不是 for..of await 串行）
    assert "for (const r of j.roster) await tryOne" not in join, "串行探路会让 4G 下死等不可达的 LAN"
    assert "terminalJoinCode(je)" in join and "je.tried = tried()" in join  # 诊断明细与终态码
    # 中继线路不在中继 URL 上 POST：落到名册里第一条非中继入口再种 cookie；名册只有中继就不种
    assert "const plantAt = relayRoute(r) ? (j.roster.find((x) => !relayRoute(x) && probed.get(x.url) === true)?.url ?? '') : r.url" in join
    assert "if (plantAt) await plantDeviceCookie(plantAt, auth.device_secret)" in join
    assert "markJoinUsed(j.token)" in join  # 一次成功即把本地那条链接标记为已用
    net = read_text("web/src/lib/net.ts")
    assert "export function pickRoute" in net and "export function decideRoute" in net
    assert "Promise.all" in net or "concurrently" in net or "new Map" in net  # 并发探测的实现痕迹


# =====================================================================================
# S3 换 Wi-Fi 瞬间：lan_listener 跟着换地址、广播 network.updated、重新生成拿到新 IP
# =====================================================================================
async def test_S3_换WiFi后监听与名册跟着换_并发network_updated_重新生成拿到新地址(client, app, monkeypatch):
    """LanSites.sync 换一拍的地址（换 Wi-Fi / 拔网线）：旧 site 被停掉、新 site 起来、app.lan_hosts 更新、
    network.updated 带着新列表发出；随后 devices.pairing.create 生成的新链接里就是新地址（端上「打开着添加手机
    弹窗、中继/网络刚就绪就自动刷码」靠的就是这条事件 + 重新生成）。"""
    port = 18820
    app.cfg.core_id = "mac-solo"
    app.cfg.lan_auto = True
    app.cfg.public_url, app.cfg.public_url_kind = "", ""
    app.cfg.internet_url, app.cfg.cn_url, app.cfg.relay_url = "", "", ""
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1"], port
    app.lan_hosts = []
    seen: list[dict] = []
    app.bus.observe(lambda ev: seen.append(ev) if ev.get("event") == "network.updated" else None)

    # 绑不上的地址（这台机器没有 192.168.1.x 那张网卡）用桩顶上：启停、名册、事件全真，只有 socket 是假的
    stubbed: dict[str, _StubSite] = {}
    real_start = gw_mod._start_site

    async def start_site(runner, host, p):
        site = await real_start(runner, host, p)
        if site is None:
            site = stubbed[host] = _StubSite()
        return site

    monkeypatch.setattr(gw_mod, "_start_site", start_site)
    runner = web.AppRunner(web.Application())
    await runner.setup()
    lan = LanSites(app)
    owner = await owner_ws(client, app)
    try:
        # 第一拍：旧 Wi-Fi
        assert await lan.sync(runner, port, fixed=("127.0.0.1",), detect=lambda: ["192.168.1.23"]) == ["192.168.1.23"]
        assert app.lan_hosts == ["192.168.1.23"] and seen[-1]["payload"]["lan"] == ["192.168.1.23"]
        first = (await owner.req("devices.pairing.create"))["result"]
        assert [r["url"] for r in decode_link(first["link"])["r"]] == [f"http://192.168.1.23:{port}"]

        # 第二拍：换成新 Wi-Fi 的地址
        assert await lan.sync(runner, port, fixed=("127.0.0.1",), detect=lambda: ["192.168.1.99"]) == ["192.168.1.99"]
        assert app.lan_hosts == ["192.168.1.99"]
        assert seen[-1]["payload"] == {"mode": app.access.mode(), "lan": ["192.168.1.99"]}  # 新地址广播出去了
        assert len(seen) == 2
        assert stubbed["192.168.1.23"].stopped is True  # 旧地址的监听被停掉，不残留
        assert "192.168.1.99" in stubbed and stubbed["192.168.1.99"].stopped is False

        # 重新生成：链接里就是新地址（旧链接照旧有效，只是地址已经不是这台机器的）
        second = (await owner.req("devices.pairing.create"))["result"]
        assert [r["url"] for r in decode_link(second["link"])["r"]] == [f"http://192.168.1.99:{port}"]
        assert second["reachability"]["lan"] == [f"http://192.168.1.99:{port}"]
        assert second["token"] != first["token"]
        # 地址全部消失（拔网线）：名册清空，链接里只剩那条回环（FIX-BUILD-META：这一刻这台机器确实只剩 127.0.0.1，
        # 本机上的端照它真能连；名册里还有别的入口时回环照旧绝不出现）
        assert await lan.sync(runner, port, fixed=("127.0.0.1",), detect=lambda: []) == []
        third = (await owner.req("devices.pairing.create"))["result"]
        assert [r["url"] for r in decode_link(third["link"])["r"]] == [f"http://127.0.0.1:{port}"]
        assert third["loopback_only"] is True and third["reachability"]["lan"] == []
    finally:
        await owner.ws.close()
        await lan.close()
        await runner.cleanup()


# =====================================================================================
# S4 相册入口：只在扫码页内，L1 首屏绝无；Android/Web 共用一套本地解图
# =====================================================================================
def test_S4_相册入口只在扫码页内_L1首屏绝无且两端共用一套本地解图():
    """Core 进程内跑不了 Kotlin / 浏览器，这里对源码做静态断言（分支、调用、文案键都在）：
      · Android 扫码页 ScanSheet 底部有 [相册]，走 PickVisualMedia(ImageOnly)（零存储权限），选图后用 QrFrame.decodeRgb
        复用相机那套二值化（Hybrid → GlobalHistogram 兜底）；
      · Web 扫码页底部是隐藏的 <input type="file" accept="image/*"> → decodeQrFromFile（限边 + 反色两次尝试）；
      · 一级首屏（FirstOpenScreen / FirstOpen）里没有任何相册入口 / 启动器（层级铁律：相册只在 L2 扫码页）。"""
    join_scan = read_text("android/app/src/main/java/dev/yoli/pam/ui/JoinScan.kt")
    assert "ActivityResultContracts.PickVisualMedia()" in join_scan
    assert "PickVisualMedia.ImageOnly" in join_scan  # 只挑图：Android 11+ 系统照片选择器，零存储权限
    assert "QrFrame.decodeRgb" in join_scan  # 相册选的图与相机帧同一套解码器
    assert "R.string.join_album" in join_scan and "onAlbum" in join_scan
    assert "albumBusy" in join_scan and "join_album_no_qr" in join_scan  # 认不出时留在扫码页轻提示，不强退
    qr_frame = read_text("android/app/src/main/java/dev/yoli/pam/ui/QrFrame.kt")
    assert "fun decodeRgb" in qr_frame and "GlobalHistogramBinarizer" in qr_frame
    strings = read_text("android/app/src/main/res/values/strings_first_open.xml")
    assert '<string name="join_album">相册</string>' in strings and '<string name="join_album_pick">从相册选二维码</string>' in strings
    # 端上另有 JVM 单测（相册解码 / 首屏错误态 / node_taken 轮换）；这里不跑 gradle，只钉住它们还在
    for jvm in ("ui/QrFrameTest.kt", "ui/FirstOpenScreenTest.kt"):
        assert (REPO / "android/app/src/test/java/dev/yoli/pam" / jvm).is_file(), jvm

    first_open_android = read_text("android/app/src/main/java/dev/yoli/pam/ui/FirstOpenScreen.kt")
    for forbidden in ("PickVisualMedia", "onAlbum", "join_album"):
        assert forbidden not in first_open_android, f"L1 首屏不该出现相册入口：{forbidden}"

    qr_live = read_text("web/src/components/QrLiveScan.tsx")
    assert 'type="file"' in qr_live and 'accept="image/*"' in qr_live
    assert "decodeQrFromFile(file)" in qr_live
    assert "fileRef.current?.click()" in qr_live  # 相册是扫码页里的一个按钮，不是一级入口
    qr_scan = read_text("web/src/lib/qrScan.ts")
    assert "export async function decodeQrFromFile" in qr_scan
    assert "fitEdge" in qr_scan and "invertRgba" in qr_scan  # 限边 ≤1600 + 反色重试（Safari/Firefox 没有 BarcodeDetector）
    assert "createQrDetector" in qr_scan and "BarcodeDetector" in qr_scan  # 原生优先、无原生时回落纯 JS

    first_open_web = read_text("web/src/components/FirstOpen.tsx")
    for forbidden in ('type="file"', "decodeQrFromFile", "accept=\"image/*\""):
        assert forbidden not in first_open_web, f"L1 首屏不该出现相册入口：{forbidden}"
    assert "QrLiveScan" in first_open_web  # 相册入口藏在被懒加载的扫码取景层里


# =====================================================================================
# S5 手机系统相机 / 微信扫到中继 /h/<id>：必须回引导页，且 WS 与 health 转发行为不变
# =====================================================================================
def test_S5_中继的h链接回引导页_而WS与health转发不变(tmp_path):
    """relay/worker.js 用 node 子进程真跑（import 默认导出，用假 ROOM 打 fetch）：/h/<id> 的普通 GET 回 200 text/html
    双语引导页（不碰中继逻辑、不回传加入码、零旧品牌）；/h/<id>/v1/health 与 /h/<id>/v1/noise 照旧路由到房间；
    WS 升级请求与非 /h/ 路径照旧 404 not found。node 不在时只跑源码断言（skip 那一层）。"""
    worker_src = read_text("relay/worker.js")
    assert "function joinLanding" in worker_src and "function joinLandingHtml" in worker_src
    assert "isWebSocket(req)" in worker_src and "req.method === 'GET'" in worker_src
    route_health = worker_src.index(r"/^\/h\/([a-z2-7]{16})\/v1\/health$/")
    route_noise = worker_src.index(r"/^\/h\/([a-z2-7]{16})\/v1\/noise$/")
    route_landing = worker_src.index(r"/^\/h\/([a-z2-7]{16})\/?$/")
    assert max(route_health, route_noise) < route_landing, "noise / health 必须先在前面分走，引导页只兜普通 GET"
    assert "Access-Control-Allow-Origin" in worker_src, "health 要带 CORS，Web 跨源探活才能读到状态码"
    assert "'Content-Type': 'text/html; charset=utf-8'" in worker_src
    assert "return new Response('not found', { status: 404 })" in worker_src

    node = shutil.which("node")
    if node is None:
        pytest.skip("这台机器没有 node：relay/worker.js 的真实行为只做源码断言")

    drv = tmp_path / "worker_drive.mjs"
    drv.write_text(textwrap.dedent(f"""
        import worker from {json.dumps(str(REPO / 'relay' / 'worker.js'))};
        const HID = {json.dumps(HID)};
        const OLD_BRAND = {json.dumps(old_brand_needles(), ensure_ascii=False)};  // 旧名从白名单表取，见 old_brand_needles()
        const ROOM = {{ idFromName: (n) => 'room-' + n,
                        get: (id) => ({{ fetch: async (req) => new Response('routed:' + id + ':' + new URL(req.url).pathname) }}) }};
        const env = {{ ROOM, JOIN_SCHEME: 'familiar', SITE_URL: 'https://familiar.example.com' }};
        const out = {{}};
        let r = await worker.fetch(new Request('https://relay.example.com/h/' + HID, {{ headers: {{ accept: 'text/html' }} }}), env);
        out.landing = [r.status, r.headers.get('content-type'), r.headers.get('cache-control')];
        const body = await r.text();
        out.landing_keys = ['data-scheme="familiar"', 'var SCHEME = "familiar"', '#join=', 'familiar.example.com/download',
                            '微信', '复制加入链接'].filter((k) => body.includes(k));
        out.landing_old_brand = OLD_BRAND.some((k) => body.toLowerCase().includes(k.toLowerCase()));
        r = await worker.fetch(new Request('https://relay.example.com/h/' + HID + '/v1/health'), env);
        out.health = [r.status, await r.text()];
        r = await worker.fetch(new Request('https://relay.example.com/h/' + HID + '/v1/noise'), env);
        out.noise = [r.status, await r.text()];
        r = await worker.fetch(new Request('https://relay.example.com/h/' + HID, {{ headers: {{ Upgrade: 'websocket' }} }}), env);
        out.ws = [r.status, (await r.text()).slice(0, 32)];
        r = await worker.fetch(new Request('https://relay.example.com/whatever'), env);
        out.unknown = [r.status, (await r.text()).slice(0, 32)];
        console.log(JSON.stringify(out));
    """), encoding="utf-8")
    done = subprocess.run([node, str(drv)], capture_output=True, text=True, timeout=60, cwd=str(REPO))
    assert done.returncode == 0, done.stderr[-2000:]
    got = json.loads(done.stdout.strip().splitlines()[-1])

    assert got["landing"][0] == 200 and got["landing"][1].startswith("text/html")
    assert got["landing"][2] == "no-store"
    # 引导页该有的东西：深链 scheme、地址栏 #join=、下载入口、微信内打开提示、复制按钮
    assert got["landing_keys"] == ['data-scheme="familiar"', 'var SCHEME = "familiar"', '#join=',
                                   'familiar.example.com/download', '微信', '复制加入链接'], got["landing_keys"]
    assert got["landing_old_brand"] is False
    # 中继转发行为完全没变：health / noise 照旧按房间 id 转发
    assert got["health"] == [200, f"routed:room-{HID}:/h/{HID}/v1/health"], got["health"]
    assert got["noise"] == [200, f"routed:room-{HID}:/h/{HID}/v1/noise"], got["noise"]
    # WS 升级与非 /h/ 路径：照旧 404（引导页只兜普通 GET）
    assert got["ws"] == [404, "not found"], got["ws"]
    assert got["unknown"] == [404, "not found"], got["unknown"]


# =====================================================================================
# S6 错误闭环：过期 / 已用 / node_taken / 全不通 的返回码固定，端上必须渲染出来
# =====================================================================================
async def test_S6_已用与node_taken的错误码固定_且码不被白烧(client, app, monkeypatch):
    """三条真实错误路径：
      · token 已被别的设备用掉 → unauthorized，且不建设备；
      · node_id 被在用身份占着 → node_taken，且加入码不删（换台设备还能用）；
      · 链接过期（ttl 60s + 时钟推进）→ unauthorized。"""
    ip = only_lan(app)
    app.auth.login("phone", "android", "旧手机")  # 这台 node_id 已被在用身份占着（有有效令牌）
    owner = await owner_ws(client, app)
    try:
        pairing = (await owner.req("devices.pairing.create"))["result"]
        payload = decode_link(pairing["link"])
        hello = {"type": "hello", "stream_modes": ["v2"], "pairing_token": payload["t"], "node_id": "phone",
                 "platform": "android", "last_seq": 0}
        taken = await noise_hello(client, hello, payload["k"])
        assert taken["error"]["code"] == "node_taken", taken  # 占用判定在同一事务里：码不删、设备不建
        assert app.auth.pairing_pending() == 1

        ok = await noise_hello(client, {**hello, "node_id": "phone-new"}, payload["k"])
        assert ok["type"] == "hello_ok", ok  # 换个 node_id 照样能用（端上「用新设备标识重试」就是这条路）
        assert app.auth.device("phone-new")
        assert app.auth.pairing_pending() == 0

        used = await noise_hello(client, {**hello, "node_id": "phone-third"}, payload["k"])
        assert used["error"]["code"] == "unauthorized", used  # 已用过：绝不再签一对令牌
        assert not app.auth.device("phone-third")

        # 过期：ttl 60s，时钟推进到窗口之外
        monkeypatch.setattr("pam.identity.auth.now", lambda: 1000.0)
        stale = app.auth.create_pairing("mac1", ttl_s=60)
        monkeypatch.setattr("pam.identity.auth.now", lambda: 1000.0 + 61)
        with pytest.raises(AuthError) as err:
            app.auth.redeem_pairing(stale["token"], "phone-late", "android")
        assert err.value.code == "unauthorized"
        assert not app.auth.device("phone-late")
        # 这一路折腾完，名册还是那条局域网入口（错的是加入码，不是网络配置）
        assert [r["kind"] for r in app.auth.pairing_roster()] == ["lan"] and app.lan_hosts == [ip]
    finally:
        await owner.ws.close()


async def test_S6_纯回环核给出回环那条_端照它兑换(client, app):
    """只剩回环（局域网没探到、也没中继）：devices.pairing.create 照签，链接里的名册就是那条回环（FIX-BUILD-META / D2-05）——
    「只在这台电脑上自己用」的核要有路可走：端和 Core 在同一台电脑上，照 127.0.0.1 真能连上。
    回环条目带 kind:"local"、回包带 loopback_only，端据此知道这条链接只在本机有意义。
    名册里还有别的入口时回环照旧绝不出现（S1 / test_rpc_link_then_real_noise_join 钉住）；
    只剩没连上的中继那类真没路的情况仍回 no_reachable_entry（test_self_relay 钉住）。"""
    app.cfg.core_id = "mac-solo"
    app.cfg.lan_auto = True
    app.cfg.public_url, app.cfg.public_url_kind = "", ""
    app.cfg.internet_url, app.cfg.cn_url, app.cfg.relay_url = "", "", ""
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1"], 18820
    app.lan_hosts = []
    owner = await owner_ws(client, app)
    try:
        res = await owner.req("devices.pairing.create")
        assert res["ok"] is True, res
        pairing = res["result"]
        assert decode_link(pairing["link"])["r"] == [{"url": "http://127.0.0.1:18820", "kind": "local"}]
        assert pairing["loopback_only"] is True
        assert pairing["web_link"] == ""  # 没有 https 公网入口：不给一条手机上打不开的链接
        assert app.auth.pairing_pending() == 1
        assert [(r["kind"], r["url"]) for r in app.auth.pairing_roster()] == [("local", "http://127.0.0.1:18820")]
        assert [(r["kind"], r["url"]) for r in app.auth.roster(remote=True)] == [("local", "http://127.0.0.1:18820")]
    finally:
        await owner.ws.close()


def test_S6_端上把错误原因渲染出来_node_taken给换标识_Android与Web都钉住():
    """Core 已经回对了码，端上还静默吞掉就白搭（P0-3 / P1-10）。静态断言：
      · Android FirstOpenScreen 渲染 joinError 红卡（JoinErrorCard(message = err, nodeTaken = …, diag = …)），
        node_taken 时出现「用新设备标识重试」，网络不通时逐条列 diag；
      · Web #join= 失败把 JoinError 的 tried 明细透传给 ReconnectGate（JoinDiagnostics 一行一条）。"""
    first = read_text("android/app/src/main/java/dev/yoli/pam/ui/FirstOpenScreen.kt")
    assert "joinError?.let { err ->" in first and "JoinErrorCard(" in first  # 真的渲染，不只是拿来隐藏进度条
    assert "message = err, nodeTaken = joinErrorCode == dev.yoli.pam.JOIN_NODE_TAKEN, diag = joinDiag" in first
    assert "if (diag.isNotEmpty())" in first and "for (t in diag)" in first  # 逐条线路原因
    assert "Pill(tr(R.string.fo_join_new_node), onNewNode" in first  # node_taken → 换新设备标识重试
    assert "retryJoinWithNewNode" in first
    assert "JoinProgress.Unreachable -> JoinErrorCard(" in first  # 全不通也有卡，不是静默转圈
    strings = read_text("android/app/src/main/res/values/strings_first_open.xml")
    assert '<string name="fo_join_new_node">' in strings and '<string name="fo_join_diag_title">' in strings

    gate = read_text("web/src/components/ReconnectGate.tsx")
    assert "export function JoinDiagnostics" in gate and "joinTried(error)" in gate
    assert "tried.map((r) => <li key={r.url}>" in gate  # 一行一条线路
    assert "triedReasonText(r.reason)" in gate
    # 线路标签得从 JoinTried 取（线路类型 + 主机），不是把 url 字符串原样摊到屏上：中继地址里带 /h/<host_id>、
    # share 链接里带 token，摊出来就是把别人的入口和凭证打给用户看（P1-10）。
    assert "function routeLabel(r: JoinTried)" in gate, "routeLabel 要收整个 JoinTried（kind + url），不是只收 url 字符串"
    assert "relayRoute(r)" in gate and "new URL(r.url).host" in gate, "线路类型按 kind/中继判定，主机从 JoinTried.url 取"
    label = re.search(r"<li key=\{r\.url\}>\{routeLabel\(([^)]*)\)\}", gate)
    assert label and label.group(1) == "r", (
        f"逐条诊断的标签要拿当条 JoinTried 去算（routeLabel(r)），现在写的是 {label.group(1) if label else '没找到这行'}")
    assert "return [name, host]" in gate, "标签只拼线路名与主机：路径 / 查询串 / 凭证不上屏"
    join = read_text("web/src/lib/join.ts")
    assert "export function joinTried" in join and "e instanceof JoinError ? e.tried : []" in join
    assert "err.tried = tried()" in join  # 失败必须带上 tried 再抛


# =====================================================================================
# S7 零模型：models.list 不可用 + chat.stream 一个正文 token 都不出
# =====================================================================================
@pytest.fixture
async def zero_model_app(tmp_path, monkeypatch):
    """新装的用户机器：没有 provider、没有任何模型来源（也没有本机引擎），Core 用真 LLMClient。
    这就是「手机连上一台还没装模型的电脑」时那台 Core 的真实样貌。"""
    monkeypatch.delenv("PAM_DEV_PROVIDERS", raising=False)  # conftest 给既有用例塞了开发机隧道；这里要真·零来源
    cfg = load_config(tmp_path / "pam-zero")
    cfg.probe_ttl_s, cfg.max_retries = 0, 0
    cfg.engine_autosetup = False  # 不去本机找引擎：这台机器就是「什么模型都没有」
    cfg.auto_login = True
    a = App(cfg, llm_factory=LLMClient)
    a.init()
    yield a
    await a.llm.aclose()
    await a.close()


async def test_S7_零模型时模型列表不可用且聊天一个正文token都不出(zero_model_app, stream_frames):
    """端上那道零模型硬闸门的判据就是 models.list.usable == false（Android ModelGate / Web needsModel）。
    Core 侧配合的证据：usable 为 false 时硬闯 chat.stream，这一轮直接失败（status=error + 一句人话），
    一个 channel == "text" 的增量帧都不出——不会给用户一个假装能用的空聊天。"""
    app = zero_model_app
    lst = await rpc(app).call("models.list", {})
    assert lst["usable"] is False and lst["in_use"] is None, {k: lst.get(k) for k in ("usable", "in_use")}

    seq0 = last_seq(app)
    await rpc(app).call("chat.stream", {"text": "在吗"})
    done = await wait_event(app, "delta.message_done", "main", after=seq0)
    turn = await wait_event(app, "delta.turn_done", "main", after=seq0)
    assert done["status"] == "error" and turn["status"] == "error", (done, turn)
    assert turn["error_kind"] == "no_source"  # 归到「配置没就绪」这一类（端上据此引导去装模型 / 贴算力链接）
    assert "设置 › 模型" in turn["error_message"]  # 一句人话，不是空白失败
    assert not [f for f in stream_frames if f.get("channel") == "text"]  # 关键断言：零正文 token


def test_S7_端上零模型闸门的判定函数_Android与Web():
    """Core 不给正文只是兜底；端上要在进聊前就拦住（P1-10）。静态断言两端的判定形状与文案键。"""
    chat = read_text("android/app/src/main/java/dev/yoli/pam/ui/ChatScreen.kt")
    assert "internal object ModelGate" in chat
    assert "isMain && !isGroup && connected && modulesOn && usable == false" in chat  # 五个条件缺一不拦
    assert '"models.list"' in chat and '"models.updated"' in chat  # usable 的来源 + 模型来源变了要重读
    assert "ReadyChecks.models(it).first" in chat  # models.list 回包 → usable
    assert "ModelGateCard()" in chat and "} else Composer(" in chat  # 卡片顶在发送栏的位置上，不是叠加一行提示
    # 端上另有 JVM 单测覆盖判定表（这里不跑 gradle，只钉住它在）：真处理器是那五条 block/not-block
    assert (REPO / "android/app/src/test/java/dev/yoli/pam/ui/ModelGateTest.kt").is_file()
    web_gate = read_text("web/src/lib/modelSetup.ts")
    assert "export function needsModel" in web_gate
    assert "typeof v.usable === 'boolean'" in web_gate and "return !v.usable" in web_gate  # 明确说 false 就拦
    assert "return !usableRows(v.sources ?? [])" in web_gate  # 老 Core 没有 usable 字段时按来源行兜底
    entry = read_text("web/src/components/NoModelEntry.tsx")
    assert "export function ModelGate()" in entry and "needsModel(v.data)" in entry  # 主聊天用的是同一个判定


# =====================================================================================
# S8 安全红线：禁通配监听 / Solo 核局域网登录 401 / 名册不出回环 / 品牌门禁
# =====================================================================================
def test_S8_网关拒绝通配监听_只接受具体地址():
    for bad in ("0.0.0.0", "::"):
        with pytest.raises(ValueError):
            check_host(bad)
    for ok in ("127.0.0.1", "192.168.1.5", "100.101.102.103"):
        check_host(ok)  # 不抛
    assert L.candidates([("en0", "0.0.0.0"), ("en0", "::"), ("en0", "127.0.0.1")], "0.0.0.0") == []


async def test_S8_独立本机核从局域网登录一律401(client, app):
    """core_id 在 SOLO_NODES 的独立本机核：auto_login 恒开、又同时监听私网地址，若还留着「还没主人时局域网
    首台设备免登录」，同一张 Wi-Fi 上任何人先发一次 POST /v1/auth/login 就能抢成主人。所以只有「回环直连 + core.json
    本机口令（X-Pam-Local）」才免登录。"""
    app.cfg.core_id = "mac-solo"
    assert app.auth.unowned()
    lan = "192.168.1.20"
    r = await client.post("/v1/auth/login", json={"node_id": "intruder", "platform": "android", "display_name": "抢注"},
                          headers={"X-Test-Remote": lan})
    assert r.status == 401 and (await r.json())["error"]["code"] == "unauthorized"
    assert app.auth.unowned() and app.auth.device("intruder") is None  # 没被抢注
    r = await client.post("/v1/auth/login", json={"node_id": "internal-claim", "platform": "web", "internal": True},
                          headers={"X-Test-Remote": lan})
    assert r.status == 401  # 自称内部也不行
    health = await (await client.get("/v1/health", headers={"X-Test-Remote": lan})).json()
    assert health["auto_login"] is False
    local = await client.post("/v1/auth/login", json={"node_id": "local-shell", "platform": "macos"},
                              headers={"X-Pam-Local": app.local_token})
    assert local.status == 200 and app.auth.device("local-shell")  # 本机壳 / 命令行照旧


async def test_S8_发给别的设备的名册不含回环_中继绝不当web链接(client, app):
    """名册三条线（局域网 + https 公网 + 中继）都在时：发给别的设备的链接只留非回环入口；
    web_link 只认 kind == "public" 的 https 入口，中继（浏览器打开只会是引导页）永远不当网页链接。"""
    app.cfg.core_id = "mac-solo"
    app.cfg.gw_hosts, app.cfg.gw_port = ["127.0.0.1"], 18820
    app.lan_hosts = ["192.168.1.23", "127.0.0.1", "192.168.1.23"]  # 回环混不进来、重复的只留一条
    app.cfg.public_url, app.cfg.public_url_kind = "https://familiar.example.com", "public"
    app.cfg.internet_url, app.cfg.cn_url = "", ""
    app.cfg.relay_url = "https://relay.example.com"
    app.cfg.relay_token_file = Path(app.cfg.data_dir) / "relay.token"
    assert app.cfg.relay_active

    full = app.auth.roster()
    assert [r["kind"] for r in full] == ["lan", "public", "relay"], full
    sent = app.auth.roster(remote=True)
    for r in sent:
        host = r["url"].split("/h/")[0].split("://", 1)[1].split(":")[0]
        assert host not in ("127.0.0.1", "localhost", "::1") and r["kind"] != "local", r
    assert [r["kind"] for r in app.auth.pairing_roster()] == ["lan", "public", "relay"]

    owner = await owner_ws(client, app)
    try:
        pairing = (await owner.req("devices.pairing.create"))["result"]
        web_link = pairing["web_link"]
        assert web_link.startswith("https://familiar.example.com#join="), web_link
        assert "relay.example.com" not in web_link  # 中继 URL 进二维码就变成必 404 的白屏
        payload = decode_link(pairing["link"])
        assert "127.0.0.1" not in pairing["link"] and "127.0.0.1" not in json.dumps(payload["r"])
        assert pairing["reachability"]["relay"]["url"] == f"https://relay.example.com/h/{app.keys.host_id}"
        assert pairing["reachability"]["relay"]["state"] in ("connecting", "connected", "error")
    finally:
        await owner.ws.close()


def test_S8_品牌门禁扫描全仓零旧名():
    """发布门禁：ops/ci/check_brand.py 子进程必须 rc=0（文本 + 路径名 + 二进制基线 + 别名，只减不增）。
    它扫的是 git ls-files，所以这里必须真的跑子进程——静态看源码证明不了仓库干净。"""
    gate = REPO / "ops" / "ci" / "check_brand.py"
    if not gate.is_file():
        pytest.skip("ops/ci 品牌门禁不在开源仓（私有覆盖层注入）")
    done = subprocess.run([sys.executable, str(gate)], capture_output=True,
                          text=True, timeout=120, cwd=str(REPO))
    assert done.returncode == 0, (done.stdout or "")[-4000:] + (done.stderr or "")[-2000:]
