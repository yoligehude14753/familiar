"""中继长连接的「无 ACK 就断」内核选项（Linux / Windows / macOS）和断开原因（relay_link.tune_socket / RelayLink.close_reason）。"""
import asyncio
import logging
import socket
from unittest.mock import MagicMock

import pytest

import pam.mesh.relay_link as rl
from pam.jobs.bg import Bg


def _ws(sock=None, *, path="response"):
    """假 ClientWebSocketResponse：按 aiohttp 不同版本的属性路径挂一个 transport。"""
    ws = MagicMock(spec=[])  # 空 spec：没显式挂的属性一律 AttributeError，模拟别的版本没有这个字段
    transport = MagicMock()
    transport.get_extra_info = lambda name, default=None: sock if name == "socket" else default
    if path == "response":
        ws._response = MagicMock()
        ws._response.connection.transport = transport
    elif path == "conn":
        ws._conn = MagicMock()
        ws._conn.transport = transport
    elif path == "writer":
        ws._writer = MagicMock()
        ws._writer.transport = transport
    return ws


def test_linux_sets_tcp_user_timeout():
    sock = MagicMock()
    assert rl.tune_socket(_ws(sock), platform="linux") == ["TCP_USER_TIMEOUT 10000 ms"]
    sock.setsockopt.assert_called_once_with(socket.IPPROTO_TCP, 18, 10_000)


@pytest.mark.parametrize("path", ["conn", "writer"])
def test_falls_back_to_other_aiohttp_attribute_paths(path):
    sock = MagicMock()
    assert rl.tune_socket(_ws(sock, path=path), platform="linux")
    sock.setsockopt.assert_called_once_with(socket.IPPROTO_TCP, rl.TCP_USER_TIMEOUT, rl.TCP_USER_TIMEOUT_MS)


def test_windows_sets_tcp_maxrt():
    """Windows：TCP_MAXRT（5，秒）。不能设 Linux 的 18——Windows 上 18 不是 TCP_USER_TIMEOUT。"""
    sock = MagicMock()
    assert rl.tune_socket(_ws(sock), platform="win32") == ["TCP_MAXRT 10 s"]
    sock.setsockopt.assert_called_once_with(socket.IPPROTO_TCP, 5, 10)


def test_macos_sets_rxt_conndroptime():
    sock = MagicMock()
    assert rl.tune_socket(_ws(sock), platform="darwin") == ["TCP_RXT_CONNDROPTIME 10 s"]
    sock.setsockopt.assert_called_once_with(socket.IPPROTO_TCP, 0x80, 10)


def test_unknown_platform_skips():
    sock = MagicMock()
    assert rl.tune_socket(_ws(sock), platform="freebsd13") == []
    sock.setsockopt.assert_not_called()


@pytest.mark.parametrize("platform", ["linux", "win32", "darwin"])
def test_error_on_each_platform_is_logged_not_raised(platform, caplog):
    sock = MagicMock()
    sock.setsockopt.side_effect = OSError(10042, "bad option")
    with caplog.at_level(logging.INFO, logger="pam.relay"):
        assert rl.tune_socket(_ws(sock), platform=platform) == []
    assert "失败" in caplog.text


def test_setsockopt_error_is_logged_not_raised(caplog):
    sock = MagicMock()
    sock.setsockopt.side_effect = OSError(92, "Protocol not available")
    with caplog.at_level(logging.INFO, logger="pam.relay"):
        assert rl.tune_socket(_ws(sock), platform="linux") == []
    assert "TCP_USER_TIMEOUT 失败" in caplog.text


def test_no_socket_available_is_logged_not_raised(caplog):
    with caplog.at_level(logging.INFO, logger="pam.relay"):
        assert rl.tune_socket(_ws(None), platform="linux") == []  # transport 在、socket 拿不到（代理 / 测试 transport）
        assert rl.tune_socket(MagicMock(spec=[]), platform="linux") == []  # 一个属性路径都没有
    assert caplog.text.count("TCP_USER_TIMEOUT 未设") == 2


def test_tune_socket_called_after_connect(monkeypatch, tmp_path):
    """连上后 tune_socket 被调一次，而且就是拿这条 ws 调的。"""
    from aiohttp import web

    async def main():
        async def h(req):
            ws = web.WebSocketResponse(autoping=False)
            await ws.prepare(req)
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
        seen = []
        monkeypatch.setattr(rl, "tune_socket", lambda ws, platform=None: seen.append(ws) or ["x"])
        link = rl.RelayLink(gw)
        stop = asyncio.Event()
        task = link.start(Bg(None), stop)
        try:
            for _ in range(100):
                if seen:
                    break
                await asyncio.sleep(0.05)
        finally:
            stop.set()
            if link.ws is not None:
                await link.ws.close()
            await asyncio.wait_for(task, 5)
            await runner.cleanup()
        assert len(seen) == 1
        assert rl.ws_socket(seen[0]) is not None  # 真 aiohttp 连接上能拿到底层 socket

    asyncio.run(main())


def _link(tmp_path):
    tok = tmp_path / "tok"
    tok.write_text("t")
    gw = MagicMock()
    gw.app.cfg.relay_url, gw.app.cfg.relay_token_file, gw.app.keys.host_id = "https://relay.example", str(tok), "x"
    return rl.RelayLink(gw)


def test_close_reason(tmp_path):
    link = _link(tmp_path)
    ws = MagicMock()
    ws.exception.return_value = None
    assert link.close_reason(ws) == "peer_closed"  # 对端关的、close_code 可能是 None 也可能是 1000
    ws.exception.return_value = ConnectionResetError()
    assert link.close_reason(ws) == "error"
    link._closing = "dead_timeout"
    assert link.close_reason(ws) == "dead_timeout"  # 我们判死主动关的，优先于 exception


def test_dead_timeout_logged_as_reason(tmp_path, caplog):
    """整条线卡住 → _keepalive 判死 → 断开日志 reason=dead_timeout（之前只有 close_code=None exc=None，看不出是谁断的）。"""
    from aiohttp import web

    async def main():
        done = asyncio.Event()

        async def h(req):
            ws = web.WebSocketResponse(autoping=False)
            await ws.prepare(req)
            req.transport.pause_reading()  # 静默：不读不回
            await done.wait()
            return ws

        app = web.Application()
        app.router.add_get("/host/x", h)
        runner = web.AppRunner(app, shutdown_timeout=0.1)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        link = _link(tmp_path)
        link.url = f"ws://127.0.0.1:{port}/host/x"
        stop = asyncio.Event()
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(rl, "PING_S", 0.3)
            mp.setattr(rl, "DEAD_S", 0.8)
            task = link.start(Bg(None), stop)
            try:
                for _ in range(200):
                    if "reason=dead_timeout" in caplog.text:
                        break
                    await asyncio.sleep(0.05)
            finally:
                stop.set()
                done.set()
                task.cancel()
                await runner.cleanup()
        assert "中继断开 reason=dead_timeout" in caplog.text

    with caplog.at_level(logging.INFO, logger="pam.relay"):
        asyncio.run(main())


@pytest.mark.parametrize("received_pong", [True, False])
async def test_keepalive_does_not_judge_dead_right_after_loop_stall(tmp_path, monkeypatch, received_pong):
    """卡顿后的宽限拍先处理 pong；没有 pong 时下一拍仍判死。"""
    from types import SimpleNamespace

    class FakeWS:
        closed = False
        close_calls = 0
        sent = []

        async def send_str(self, text):
            self.sent.append(text)
            self.closed = True  # 已完成恢复后的正常一拍，结束循环

        async def close(self):
            self.close_calls += 1
            self.closed = True

    link, ws = _link(tmp_path), FakeWS()
    clock, sleeps = [100.0], []
    link.last_rx = clock[0]

    async def sleep(delay):
        sleeps.append(delay)
        if len(sleeps) == 1:
            clock[0] += delay + rl.STALL_GRACE_S + rl.DEAD_S
        else:
            clock[0] += delay
            if len(sleeps) == 2:
                assert ws.close_calls == 0 and link._closing == ""
                if received_pong:
                    link.last_rx = clock[0]

    monkeypatch.setattr(rl, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(rl, "asyncio", SimpleNamespace(sleep=sleep, wait_for=asyncio.wait_for, TimeoutError=asyncio.TimeoutError))
    await link._keepalive(ws)
    assert sleeps == [rl.TICK_S, 0.2, rl.TICK_S]
    assert ws.close_calls == (0 if received_pong else 1)
    assert ws.sent == (["ping"] if received_pong else [])
    assert link._closing == ("" if received_pong else "dead_timeout")
