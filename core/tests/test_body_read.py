# 回归：正文分块到达时不能只拿到第一块（线上 MCP 清单同步 JSONDecodeError：content.read(n) 只返回缓冲区里已有的）。
import asyncio
import json

from aiohttp import web

from pam.tools.mcp import mcp_catalog

DOC = json.dumps({"version": 1, "entries": [{"id": f"s{i}", "name": {"zh": "网页抓取" * 5}} for i in range(20)]}).encode()  # 含 \uXXXX 转义


async def _serve(handler):
    app = web.Application()
    app.router.add_get("/c", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return runner, site._server.sockets[0].getsockname()[1]


async def _chunked(req):
    r = web.StreamResponse()
    await r.prepare(req)
    for i in range(0, len(DOC), 700):
        await r.write(DOC[i:i + 700])
        await asyncio.sleep(0.05)  # 隧道 / CDN 分块到达
    await r.write_eof()
    return r


async def test_get_reads_whole_body_when_it_arrives_in_chunks(monkeypatch):
    for k in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(k, raising=False)  # _get 用 trust_env：环境里的代理（如 daheng 的出口）不能把本机回环请求截走
    runner, port = await _serve(_chunked)
    try:
        raw = await mcp_catalog._get(f"http://127.0.0.1:{port}/c")
    finally:
        await runner.cleanup()
    assert raw == DOC and len(DOC) > 1400
    json.loads(raw)


async def test_read_capped_stops_after_cap():
    from pam.base.bodyread import read_capped

    class S:
        def __init__(self): self.left = b"x" * 1000
        async def read(self, n):
            c, self.left = self.left[:min(n, 300)], self.left[min(n, 300):]
            return c
    assert len(await read_capped(S(), 500)) == 501
    assert len(await read_capped(S(), 5000)) == 1000
