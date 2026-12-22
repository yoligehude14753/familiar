# P5 HTTP 压缩层（pam.entry.http_compress）的验收：手机端「打开很慢」最大的一块是未压缩正文过最后一公里，
# 这一层在应用装配处给「正文已算好」的响应按 Accept-Encoding 压一遍。这里全部用 aiohttp 的 TestClient（进程内，
# 不起真端口），并且 auto_decompress=False —— 断言必须落在**线上真实字节**上，不能让客户端替我们把 gzip 解开
# 再夸自己压得对。
#
# 覆盖六类：gzip 往返 / brotli（装了才走）/ 不带 Accept-Encoding 原样交接 / 小响应与二元不压 /
# SSE 与 WebSocket 升级不缓冲不压 / Range 不压 / 压缩器炸了仍返回原文；另加两条装配验收（中间件真的挂上了、
# 静态缓存头按 hash 分档）。
import gzip
import json
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from pam.entry import http_compress
from pam.entry.http_compress import http_compress as compress_mw
from pam.entry.http_compress import accepted_encodings, compressible_type

_LINE = "年度报告第 {i} 屏：手机端打开很慢，最后三秒全花在一条没压缩的 150 KB 正文上。\n"
BIG = "".join(_LINE.format(i=i) for i in range(1800)).encode()  # ≈200 KB 的真文本（中文 3 字节/字）
PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 40  # ≥ 1 KB 的二元正文：类型不在白名单，压不了也不该压


def wire_app(handler) -> web.Application:
    """最小装配：只挂压缩中间件（应用装配处的顺序见 gateway_edge.make_app）＋ 一条兜底路由。"""
    wa = web.Application(middlewares=[compress_mw])
    wa.router.add_route("*", "/{tail:.*}", handler)
    return wa


@asynccontextmanager
async def wire(handler):
    client = TestClient(TestServer(wire_app(handler)), auto_decompress=False)
    await client.start_server()
    try:
        yield client
    finally:
        await client.close()


async def echo_big(req: web.Request) -> web.Response:
    """与 h_artifact_raw 同形状：正文是已读出的字节，Content-Type 带 charset。"""
    return web.Response(body=BIG, headers={"Content-Type": "text/html; charset=utf-8"})


# ---------- 1. gzip：字节完全相等、头对、Vary 对 ----------
async def test_gzip_text_body_roundtrip():
    """200 KB 文本带 Accept-Encoding: gzip：线上是 gzip 字节，解压后与原文字节完全相等。"""
    async with wire(echo_big) as c:
        r = await c.get("/big", headers={"Accept-Encoding": "gzip"})
        assert r.status == 200
        assert r.headers["Content-Encoding"] == "gzip"
        assert "accept-encoding" in r.headers["Vary"].lower()
        raw = await r.read()
    assert len(raw) < len(BIG) / 2  # 实测 150 KB → 49.6 KB（33%）
    assert gzip.decompress(raw) == BIG  # 一个字节都不许差
    # 长度头不能和真实正文打架：有 Content-Length 就必须等于线上字节数
    assert int(r.headers["Content-Length"]) == len(raw)


async def test_gzip_charset_type_survives():
    """压完 Content-Type（含 charset）保持原样：浏览器解压后照旧按 utf-8 解码。"""
    async with wire(echo_big) as c:
        r = await c.get("/big", headers={"Accept-Encoding": "gzip"})
        assert r.headers["Content-Type"] == "text/html; charset=utf-8"
        await r.read()


# ---------- 2. brotli（核里有 brotli 才走；没有就只做 gzip） ----------
@pytest.mark.skipif(not http_compress.BROTLI, reason="核里没装 brotli，按约定只做 gzip")
async def test_brotli_preferred_when_available():
    """同时收 br 和 gzip 时走 brotli（q11：150 KB → 41.0 KB，比 gzip 再省 6 个点）。"""
    import brotli

    async with wire(echo_big) as c:
        r = await c.get("/big", headers={"Accept-Encoding": "br, gzip"})
        assert r.headers["Content-Encoding"] == "br"
        raw = await r.read()
    assert brotli.decompress(raw) == BIG


@pytest.mark.skipif(http_compress.BROTLI, reason="装了 brotli 时不该出现这条退化路径")
async def test_br_only_without_brotli_stays_identity():
    """只声明 br 而核里没有 brotli：原样发 —— 绝不能塞 gzip 给一个没声明收 gzip 的端。"""
    async with wire(echo_big) as c:
        r = await c.get("/big", headers={"Accept-Encoding": "br"})
        assert "Content-Encoding" not in r.headers
        assert await r.read() == BIG


# ---------- 3. 两种都不带 / q=0：原样 ----------
async def test_no_accept_encoding_passthrough():
    """不带 Accept-Encoding：正文原样，不加任何压缩头（aiohttp 客户端默认会自己带一条，这里显式关掉）。"""
    async with wire(echo_big) as c:
        r = await c.get("/big", skip_auto_headers=["Accept-Encoding"])
        assert "Content-Encoding" not in r.headers
        assert int(r.headers["Content-Length"]) == len(BIG)
        assert await r.read() == BIG


async def test_gzip_q0_means_refuse():
    """`gzip;q=0` 是明确不要：不能因为看到 "gzip" 字样就压。"""
    async with wire(echo_big) as c:
        r = await c.get("/big", headers={"Accept-Encoding": "gzip;q=0, identity"})
        assert "Content-Encoding" not in r.headers
        assert await r.read() == BIG


# ---------- 4. 小响应 / 二元响应：不压 ----------
async def test_small_and_binary_not_compressed():
    """< 1 KB 的 JSON 与 image/png 都不压：压完不省字节，白加一层 Vary 缓存分裂。"""
    async def handler(req: web.Request) -> web.Response:
        if req.path == "/tiny":
            return web.json_response({"ok": True})
        return web.Response(body=PNG, content_type="image/png")

    async with wire(handler) as c:
        tiny = await c.get("/tiny", headers={"Accept-Encoding": "gzip"})
        assert "Content-Encoding" not in tiny.headers
        assert tiny.headers["Content-Type"].startswith("application/json")

        png = await c.get("/png", headers={"Accept-Encoding": "gzip"})
        assert "Content-Encoding" not in png.headers
        assert await png.read() == PNG


# ---------- 5. SSE / WebSocket：不缓冲、不压 ----------
async def test_sse_stream_not_buffered():
    """text/event-stream 用 StreamResponse：不压，而且第一块必须立刻到手（压缩层不许把流攒成一坨）。"""
    async def handler(req: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(req)
        await resp.write(b"data: 1\n\n")
        await gate.wait()
        await resp.write(b"data: 2\n\n")
        return resp

    import asyncio

    gate = asyncio.Event()
    async with wire(handler) as c:
        r = await c.get("/sse", headers={"Accept-Encoding": "gzip"})
        assert "Content-Encoding" not in r.headers
        first = await asyncio.wait_for(r.content.readexactly(len(b"data: 1\n\n")), timeout=2)
        assert first == b"data: 1\n\n"  # handler 还卡在 gate 上，这一块就已经到了 = 没被缓冲
        gate.set()
        assert await asyncio.wait_for(r.content.read(), timeout=2) == b"data: 2\n\n"


async def test_websocket_upgrade_not_compressed():
    """WebSocket 升级：握手响应不带 Content-Encoding，帧照常收发（压缩层对它完全透明）。"""
    async def handler(req: web.Request) -> web.StreamResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(req)
        async for msg in ws:
            if msg.type == web.WSMsgType.TEXT:
                await ws.send_str(msg.data)
        return ws

    async with wire(handler) as c:
        ws = await c.ws_connect("/ws", headers={"Accept-Encoding": "gzip"})
        assert ws._response.status == 101
        assert "Content-Encoding" not in ws._response.headers
        await ws.send_str("ping")
        got = await ws.receive_str(timeout=2)
        assert got == "ping"
        await ws.close()


# ---------- 6. Range：不压 ----------
async def test_range_response_not_compressed():
    """Range 请求走 206：不压，Content-Range 与切片字节都对得上（WKWebView 播视频靠这条）。"""

    async def handler(req: web.Request) -> web.Response:
        rng = req.headers.get("Range")
        if rng:
            start, end = (int(x) for x in rng.split("=")[1].split("-"))
            return web.Response(status=206, body=BIG[start:end + 1], content_type="text/html",
                                headers={"Content-Range": f"bytes {start}-{end}/{len(BIG)}", "Accept-Ranges": "bytes"})
        return web.Response(body=BIG, content_type="text/html", headers={"Accept-Ranges": "bytes"})

    async with wire(handler) as c:
        r = await c.get("/big", headers={"Accept-Encoding": "gzip", "Range": "bytes=0-99"})
        assert r.status == 206
        assert r.headers["Content-Range"] == f"bytes 0-99/{len(BIG)}"
        assert "Content-Encoding" not in r.headers
        assert await r.read() == BIG[:100]

        full = await c.get("/big", headers={"Accept-Encoding": "gzip"})
        assert full.headers["Accept-Ranges"] == "bytes"
        assert "Content-Encoding" not in full.headers  # 声明了 Accept-Ranges 的整份响应同样不压
        assert await full.read() == BIG


# ---------- 7. 压缩器炸了：接口照常 200、原文完整 ----------
async def test_compress_failure_keeps_original(monkeypatch):
    """压缩器抛异常：吞掉，照原样 200 发原文（压缩是优化，不能成为接口挂掉的原因）。"""
    def boom(data, coding):
        raise RuntimeError("compressor exploded")

    monkeypatch.setattr(http_compress, "encode", boom)
    async with wire(echo_big) as c:
        r = await c.get("/big", headers={"Accept-Encoding": "gzip"})
        assert r.status == 200
        assert "Content-Encoding" not in r.headers
        assert await r.read() == BIG


# ---------- 8. 单元：解析与白名单 ----------
def test_type_allowlist():
    """白名单口径：text/* 全收、事件流除名、二元类型一律不进。"""
    assert compressible_type("text/html; charset=utf-8")
    assert compressible_type("application/javascript")
    assert compressible_type("application/json")
    assert compressible_type("application/manifest+json")
    assert compressible_type("image/svg+xml")
    assert compressible_type("application/wasm")
    assert not compressible_type("text/event-stream")  # SSE 除外
    assert not compressible_type("image/png")
    assert not compressible_type("application/octet-stream")
    assert not compressible_type("")


def test_accept_encoding_parsing():
    assert accepted_encodings("gzip, deflate, br")["br"] == 1.0
    assert "gzip" not in accepted_encodings("gzip;q=0")
    assert accepted_encodings("") == {}


# ---------- 9. 装配：中间件真的挂在 make_app 上 ----------
async def test_wired_into_gateway(app):
    """装配验收：make_app 的中间件链里有这一层，且真实接口（/v1/health）过它之后仍能解出 JSON。"""
    import asyncio

    from aiohttp.test_utils import TestClient, TestServer

    from conftest import gw_tasks
    from pam.entry.gateway import Gateway

    gw = Gateway(app)
    wa = gw.make_app()
    assert compress_mw in wa.middlewares
    client = TestClient(TestServer(wa), auto_decompress=False)
    await client.start_server()
    try:
        r = await client.get("/v1/health", headers={"Accept-Encoding": "gzip"})
        assert r.status == 200
        raw = await r.read()
        body = gzip.decompress(raw) if r.headers.get("Content-Encoding") == "gzip" else raw
        assert json.loads(body)["ok"] is True
        if r.headers.get("Content-Encoding") == "gzip":
            assert "accept-encoding" in r.headers["Vary"].lower()
    finally:
        await client.close()
        for t in list(gw_tasks()):
            t.cancel()
        await asyncio.gather(*gw_tasks(), return_exceptions=True)


# ---------- 10. 静态缓存头：hash 产物长缓存、index 与无 hash 文件不缓存 ----------
async def test_static_cache_headers(app, tmp_path: Path):
    """web/dist 的缓存分档：assets/<name>-<hash>.js → 一年 immutable；index.html / 无 hash 文件 → 不缓存。"""
    import asyncio

    from aiohttp.test_utils import TestClient, TestServer

    from conftest import gw_tasks
    from pam.entry.gateway import Gateway

    web_dir = tmp_path / "webdist"
    (web_dir / "assets").mkdir(parents=True)
    (web_dir / "index.html").write_text("<html>pam web</html>")
    (web_dir / "assets" / "app-C3Xy2Ab1.js").write_text("console.log(1)")
    (web_dir / "favicon.ico").write_bytes(PNG)

    gw = Gateway(app, web_dir)
    client = TestClient(TestServer(gw.make_app()), auto_decompress=False)
    await client.start_server()
    try:
        idx = await client.get("/index.html")
        assert idx.headers["Cache-Control"] == "no-cache"
        await idx.read()

        pa = await client.get("/some/spa/route")  # SPA 兜底拿到的也是 index.html：同样 no-cache
        assert pa.headers["Cache-Control"] == "no-cache"
        await pa.read()

        chunk = await client.get("/assets/app-C3Xy2Ab1.js")
        assert chunk.headers["Cache-Control"] == "public, max-age=31536000, immutable"
        assert await chunk.read() == b"console.log(1)"

        icon = await client.get("/favicon.ico")  # 名字里没 hash：不加长缓存
        assert "Cache-Control" not in icon.headers
        await icon.read()
    finally:
        await client.close()
        for t in list(gw_tasks()):
            t.cancel()
        await asyncio.gather(*gw_tasks(), return_exceptions=True)
