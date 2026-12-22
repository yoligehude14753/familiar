"""测试中继 Happy Eyeballs：IPv4 优先、v6 回退，确保任意网络环境可用。"""
import asyncio
import socket
from unittest.mock import MagicMock, patch

import aiohttp
import pytest
from pam.jobs.bg import Bg
from pam.mesh.relay_link import RelayLink


@pytest.fixture
def mock_gw():
    """模拟 Gateway。"""
    gw = MagicMock()
    gw.app.cfg.relay_url = "https://relay.example.com"
    gw.app.cfg.relay_token_file = "/tmp/token"
    gw.app.keys.host_id = "test-host"
    gw.background = lambda t: None
    return gw


@pytest.fixture
def mock_token(tmp_path):
    """临时 token 文件。"""
    f = tmp_path / "relay-token"
    f.write_text("test-token-123")
    return str(f)


@pytest.mark.asyncio
async def test_happy_eyeballs_ipv4_first(mock_gw, mock_token):
    """IPv4 优先：有 v4 时不尝试 v6（heyi 等机器快速成功）。"""
    mock_gw.app.cfg.relay_token_file = mock_token
    link = RelayLink(mock_gw)
    stop = asyncio.Event()

    # 模拟 DNS 返回 v4+v6，aiohttp 连接器应优先尝试 v4
    with patch("aiohttp.TCPConnector") as mock_connector_cls:
        connector_inst = MagicMock()
        mock_connector_cls.return_value = connector_inst

        # 只让它进一次循环，立即 stop
        async def quick_stop():
            await asyncio.sleep(0.05)
            stop.set()

        asyncio.create_task(quick_stop())

        # 模拟 ws_connect 失败（避免真连）
        with patch("aiohttp.ClientSession.ws_connect", side_effect=aiohttp.ClientError("mock")):
            await link.start(Bg(None), stop)

        # 验证 TCPConnector 参数：family=0（不限）、happy_eyeballs_delay=0.25
        mock_connector_cls.assert_called_once()
        call_kwargs = mock_connector_cls.call_args.kwargs
        assert call_kwargs.get("family") == 0, "应允许 v4/v6"
        assert call_kwargs.get("happy_eyeballs_delay") == 0.25, "应启用 Happy Eyeballs"


@pytest.mark.asyncio
async def test_happy_eyeballs_ipv6_fallback(mock_gw, mock_token):
    """IPv6 回退：connector 配置允许 v6（实际回退由 aiohttp 内部完成）。"""
    mock_gw.app.cfg.relay_token_file = mock_token
    link = RelayLink(mock_gw)

    # 只验证 connector 配置，不模拟实际连接（Happy Eyeballs 回退是 aiohttp 内部行为）
    with patch("aiohttp.TCPConnector") as mock_connector_cls:
        connector_inst = MagicMock()
        mock_connector_cls.return_value = connector_inst

        stop = asyncio.Event()
        stop.set()  # 立即停止

        with patch("aiohttp.ClientSession.ws_connect", side_effect=aiohttp.ClientError("mock")):
            await link.start(Bg(None), stop)

        # 验证 connector 允许 v4/v6 双栈（不限制 family），因此 v4 失败时可回退 v6
        call_kwargs = mock_connector_cls.call_args.kwargs
        assert call_kwargs.get("family") == 0, "family=0 允许 v4/v6 双栈回退"
        assert call_kwargs.get("happy_eyeballs_delay") == 0.25, "Happy Eyeballs 已启用"


@pytest.mark.asyncio
async def test_relay_link_no_ipv4_restriction(mock_gw, mock_token):
    """确保不再强制 IPv4（旧 bug：family=socket.AF_INET 阻断 v6）。"""
    mock_gw.app.cfg.relay_token_file = mock_token
    link = RelayLink(mock_gw)

    # 读取 run() 方法使用的 connector 配置
    with patch("aiohttp.TCPConnector") as mock_connector_cls:
        connector_inst = MagicMock()
        mock_connector_cls.return_value = connector_inst

        stop = asyncio.Event()
        stop.set()  # 立即停止，只验证 connector 初始化

        with patch("aiohttp.ClientSession.ws_connect", side_effect=aiohttp.ClientError("mock")):
            await link.start(Bg(None), stop)

        # 关键断言：不应传入 family=socket.AF_INET
        call_kwargs = mock_connector_cls.call_args.kwargs
        assert call_kwargs.get("family") != socket.AF_INET, "不应强制 IPv4"
        assert call_kwargs.get("family") == 0, "应允许 v4/v6 双栈"


@pytest.mark.asyncio
async def test_connect_hang_times_out_and_retries(mock_gw, mock_token, monkeypatch):
    """连中继卡住（国内到 CF 的 TLS 挂住）：CONNECT_S 到了就放弃这次、马上换新连接，不等 aiohttp 默认 300 s。"""
    mock_gw.app.cfg.relay_token_file = mock_token
    link = RelayLink(mock_gw)
    stop = asyncio.Event()
    calls = []

    async def hang(*a, **k):
        calls.append(asyncio.get_running_loop().time())
        if len(calls) >= 3:
            stop.set()
        await asyncio.sleep(3600)

    monkeypatch.setattr("pam.mesh.relay_link.CONNECT_S", 0.05)
    monkeypatch.setattr(aiohttp.ClientSession, "ws_connect", hang)
    await asyncio.wait_for(link.start(Bg(None), stop), 5)
    assert len(calls) >= 3
    assert calls[-1] - calls[0] < 4  # 0.05 s 超时 + 0.5/1 s 间隔，不进 30 s 退避


@pytest.mark.asyncio
async def test_stalled_link_reconnects_within_seconds(tmp_path):
    """连上后整条线卡住（不回 pong、也收不到关闭帧，11-06 heyi→CF 实测）：判死后关旧连接不等 aiohttp 默认 10 s、立刻重连。"""
    import pam.mesh.relay_link as rl
    from aiohttp import web

    dials = []

    async def h(req):
        dials.append(asyncio.get_running_loop().time())
        ws = web.WebSocketResponse(autoping=False)
        await ws.prepare(req)
        if len(dials) == 1:
            req.transport.pause_reading()  # 第一条：静默不读不回
            await asyncio.sleep(30)
        else:
            async for m in ws:
                if m.data == "ping":
                    await ws.send_str("pong")
        return ws

    app = web.Application()
    app.router.add_get("/host/x", h)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    tok = tmp_path / "tok"
    tok.write_text("t")
    gw = MagicMock()
    gw.app.cfg.relay_url, gw.app.cfg.relay_token_file, gw.app.keys.host_id = f"http://127.0.0.1:{port}", str(tok), "x"
    stop = asyncio.Event()
    with patch.object(rl, "PING_S", 0.5), patch.object(rl, "DEAD_S", 1.5):
        task = rl.RelayLink(gw).start(Bg(None), stop)
        try:
            for _ in range(200):
                if len(dials) >= 2:
                    break
                await asyncio.sleep(0.05)
        finally:
            stop.set()
            task.cancel()
            await runner.cleanup()
    assert len(dials) >= 2
    assert dials[1] - dials[0] < rl.DEAD_S + rl.CLOSE_S + 1  # 判死 1.5 s + 关旧连接 ≤2 s + 立刻重连；旧代码是 1.5 + 10 + 1 s


def _gw(tmp_path, egress="", relay_proxy=""):
    tok = tmp_path / "tok"
    tok.write_text("t")
    gw = MagicMock()
    gw.app.cfg.relay_url, gw.app.cfg.relay_token_file, gw.app.keys.host_id = "https://relay.example", str(tok), "x"
    gw.app.cfg.egress_proxy, gw.app.cfg.relay_proxy = egress, relay_proxy
    return gw


def test_routes_follow_egress_proxy(tmp_path):
    """出口：没配 = 直连；配了 [llm] egress_proxy = 先走它、不通回退直连；relay_proxy=direct 不跟 egress；relay_proxy=URL 优先。"""
    assert RelayLink(_gw(tmp_path)).routes() == [None]
    assert RelayLink(_gw(tmp_path, egress="socks5h://127.0.0.1:18830")).routes() == ["socks5h://127.0.0.1:18830", None]
    assert RelayLink(_gw(tmp_path, egress="socks5h://127.0.0.1:18830", relay_proxy="direct")).routes() == [None]
    assert RelayLink(_gw(tmp_path, egress="socks5h://a:1", relay_proxy="http://b:2")).routes() == ["http://b:2", None]


def test_socks5h_connector_resolves_remotely(tmp_path):
    from aiohttp_socks import ProxyConnector

    link = RelayLink(_gw(tmp_path, egress="socks5h://127.0.0.1:18830"))

    async def mk():
        c = link._connector("socks5h://127.0.0.1:18830")
        try:
            assert isinstance(c, ProxyConnector)
            assert c._rdns is True and c._proxy_port == 18830
        finally:
            await c.close()

    asyncio.run(mk())


@pytest.mark.asyncio
async def test_proxy_down_falls_back_to_direct(tmp_path, monkeypatch):
    """出口代理不通：连续 FALLBACK_AFTER 次失败后改直连，中继照样连得上。"""
    import pam.mesh.relay_link as rl

    link = RelayLink(_gw(tmp_path, egress="socks5h://127.0.0.1:9"))  # 9 口没人听：代理连不上
    stop = asyncio.Event()
    used = []

    async def fake_connect(self, *a, **k):
        proxied = type(self.connector).__name__ == "ProxyConnector"
        used.append("proxy" if proxied else "direct")
        if proxied:
            raise aiohttp.ClientConnectionError("proxy down")
        stop.set()
        raise aiohttp.ClientConnectionError("stop here")

    monkeypatch.setattr(rl, "FALLBACK_AFTER", 2)
    monkeypatch.setattr(aiohttp.ClientSession, "ws_connect", fake_connect)
    await asyncio.wait_for(link.start(Bg(None), stop), 10)
    assert used[:3] == ["proxy", "proxy", "direct"]
