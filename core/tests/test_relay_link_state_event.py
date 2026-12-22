"""设备页中继状态字「已打开，正在连接…」连上后不变：relay.enable 返回时 WebSocket 还没连上，之后没有任何通知，端上读到的 connected 永远是 false。
现在 RelayLink 在真连上、连上过又断开时都发 network.updated，端上据此重读 relay.get（connected 变 true / 变回 false）。不连外网：本机起一个假的中继 WebSocket。"""
import asyncio
from unittest.mock import MagicMock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from pam.mesh.relay_link import RelayLink


@pytest.mark.asyncio
async def test_network_updated_is_emitted_when_the_relay_connects_and_when_it_drops(tmp_path):
    holder: dict = {}

    async def host(req):
        ws = web.WebSocketResponse()
        await ws.prepare(req)
        holder["ws"] = ws
        async for _ in ws:
            pass
        return ws

    app = web.Application()
    app.router.add_get("/host/{hid}", host)
    srv = TestServer(app)
    await srv.start_server()
    tok = tmp_path / "t"
    tok.write_text("x")
    events: list[tuple[str, dict]] = []
    gw = MagicMock()
    gw.app.cfg.relay_url = str(srv.make_url("")).rstrip("/")
    gw.app.cfg.relay_token_file = str(tok)
    gw.app.keys.host_id = "h"
    gw.app.access.mode.return_value = "both"
    gw.app.bus.emit = lambda name, payload=None: events.append((name, payload))
    link = RelayLink(gw)
    stop = asyncio.Event()
    session = aiohttp.ClientSession()
    from pam.jobs.bg import Bg

    run = link.start(Bg(None), stop, [None], {None: session})
    try:
        for _ in range(100):
            if events:
                break
            await asyncio.sleep(0.05)
        assert events == [("network.updated", {"mode": "both"})], "连上就通知（此刻 link.ws 已经是连上的）"
        assert link.ws is not None and not link.ws.closed
        await holder["ws"].close()  # 对端断开
        for _ in range(100):
            if len(events) >= 2:
                break
            await asyncio.sleep(0.05)
        assert [e[0] for e in events[:2]] == ["network.updated", "network.updated"], "连上过又断开也通知，状态字才会变回「正在连接」"
    finally:
        stop.set()
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)
        await session.close()
        await srv.close()


def test_emit_failure_never_breaks_forwarding():
    gw = MagicMock()
    gw.app.cfg.relay_url = "https://relay.example.com"
    gw.app.cfg.relay_token_file = "/nonexistent"
    link = RelayLink.__new__(RelayLink)
    link.gw = gw
    gw.app.bus.emit.side_effect = RuntimeError("bus gone")
    link._state_changed()  # 不抛
