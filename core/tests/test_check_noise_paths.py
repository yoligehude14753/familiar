"""ops/check_noise_paths.noise_open（smoke_entries.py 复用）：握手应答不是非空二进制时报真实原因，不抛 len(None) 的 TypeError。"""
import asyncio
import os
import sys

import aiohttp
import pytest
from aiohttp import web

_OPS = os.path.join(os.path.dirname(__file__), "..", "..", "ops")

# ops/check_noise_paths.py 不进开源仓；它是本文件唯一被测对象，缺席时整模块跳过（私有树里照原样跑）。
if not os.path.isfile(os.path.join(_OPS, "check_noise_paths.py")):
    pytest.skip("ops 私有噪声探测脚本不在开源仓（私有覆盖层注入）", allow_module_level=True)

sys.path.insert(0, _OPS)
from check_noise_paths import noise_open  # noqa: E402


async def _serve(behave):
    async def h(req):
        if behave == "tcp":  # 升级成功后直接断 TCP
            ws = web.WebSocketResponse()
            await ws.prepare(req)
            await ws.receive()
            req.transport.close()
            return ws
        ws = web.WebSocketResponse()
        await ws.prepare(req)
        await ws.receive()  # msg1
        if behave == "close":
            await ws.close(code=1012, message=b"host offline")
        elif behave == "empty":
            await ws.send_bytes(b"")
            await asyncio.sleep(1)
        elif behave == "text":
            await ws.send_str("host offline")
            await asyncio.sleep(1)
        return ws

    app = web.Application()
    app.router.add_get("/v1/noise", h)
    r = web.AppRunner(app)
    await r.setup()
    site = web.TCPSite(r, "127.0.0.1", 0)
    await site.start()
    return r, site._server.sockets[0].getsockname()[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("behave,want", [("close", "close_code=1012"), ("empty", "空帧"), ("text", "host offline"), ("tcp", "握手没收到 Noise 应答")])
async def test_msg2_reports_real_reason(behave, want):
    r, port = await _serve(behave)
    try:
        async with aiohttp.ClientSession() as s:
            with pytest.raises(ConnectionError, match=want):
                await asyncio.wait_for(noise_open(s, f"http://127.0.0.1:{port}", "t", b"x" * 32, "smoke-test"), 10)
    finally:
        await r.cleanup()
