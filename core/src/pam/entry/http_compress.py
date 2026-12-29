# 网关的 HTTP 压缩层（P5：手机端「打开很慢」的最大一块）。职责只有一件：给**已经算好正文**的
# `web.Response` 按 `Accept-Encoding` 压一遍，其余一概不碰。
#
# 为什么放在中间件：产物 / 静态页的处理器都是「读字节 → web.Response(body=...)」，正文在中间件里就是完整字节，
# 不需要碰任何业务 handler（本层对路由零知识，新增路由自动受益）。
#
# 边界（宁可漏压，不可压坏）：
#   - 只压 `web.Response` 本体：`web.StreamResponse` / `FileResponse` / `WebSocketResponse` / SSE 一律跳过
#     （它们没有「完整正文」可压，缓冲会把流变成一次性下发，WebSocket 更会被写坏）；
#     `FileResponse` 这一条不改：小文本文件（产物 /file）由**处理器**读成 bytes 换成 `web.Response` 再进来，
#     判定条件集中在 `text_file_compressible`（Range / 类型白名单 / 大小上限 / 客户端协商），见 files_http._text_cast；
#   - 只压白名单 Content-Type：`text/*`（`text/event-stream` 除外）、JS / JSON / manifest / XML / SVG / wasm；
#   - 已是 `Content-Encoding` 的跳过（别二次编码）；带 `Accept-Ranges` / 请求带 `Range` / 206 跳过
#     （分段响应压了，偏移就对不上；Range 客户端（WKWebView 播视频）会拿到废字节）；
#   - 正文 < 1024 字节跳过：压完常常更大，还白送一层 CPU 和 Vary 缓存分裂；
#   - HEAD 跳过（不压正文就没有可信的 Content-Length 可写，宁可让 HEAD 保持原样）。
#
# 压完必须做的三件事：写 `Content-Encoding`、把 `Accept-Encoding` 并进 `Vary`（按编码分缓存，别让 CDN /
# 浏览器把 gzip 版本发给不收 gzip 的端）、删掉旧的 `Content-Length`（交回 aiohttp 按新正文重算）。
#
# 压缩失败一律吞掉走原响应：压缩是优化，绝不能成为接口挂掉的原因。
from __future__ import annotations

import asyncio
import gzip
import logging
import zlib

from aiohttp import hdrs, web

log = logging.getLogger("pam.entry.http_compress")

MIN_SIZE = 1024  # 小于这个字节数不压（压完更大，还多一层 Vary 分裂）
GZIP_LEVEL = 9  # 与实测口径一致：gzip -9
BROTLI_QUALITY = 11  # 与实测口径一致：brotli -q11（150 KB HTML 41.0 KB）
INLINE_MAX = 64 * 1024  # 超过这个字节数把压缩挪到线程里做：q11 / -9 在大正文上要几十毫秒，别堵事件循环
FILE_MAX = 2 * 1024 * 1024  # 盘上文件改走「完整正文」路子的上限（2 MiB）：手机首屏产物都在几十~几百 KB，
#                            2 MiB 留足余量；再大就退回 FileResponse，正文不进内存（最坏 正文 + 压后 两份同时活着）

# 白名单之外的二元类型（图片 / 字体 / zip / 音视频）一律不压：已经压过，再压只多 CPU。
COMPRESSIBLE_TYPES = frozenset({
    "application/javascript",
    "application/x-javascript",  # 老 bundle / 老 nginx 的写法
    "application/json",
    "application/manifest+json",
    "application/xml",
    "application/xhtml+xml",
    "application/wasm",
    "image/svg+xml",
})
# 都在 text/* 里，但压不得：SSE 要逐条立即到达（缓冲会把打字机效果攒成一坨），mpegurl 是播放列表。
SKIP_TYPES = frozenset({"text/event-stream", "application/vnd.apple.mpegurl"})

try:  # 核里有 brotli 就用；没有就只做 gzip（不新增依赖）
    import brotli as _brotli
except ImportError:  # 没装：只做 gzip
    _brotli = None

BROTLI = _brotli is not None


def compressible_type(ctype: str) -> bool:
    """这个 Content-Type 值不值得压（`; charset=utf-8` 这类参数不参与判断）。"""
    base = (ctype or "").split(";")[0].strip().lower()
    if not base or base in SKIP_TYPES:
        return False
    return base.startswith("text/") or base in COMPRESSIBLE_TYPES


def no_transform(headers) -> bool:
    """响应头是否明确写了 Cache-Control: no-transform（RFC 9111：源不许改正文）。"""
    return "no-transform" in (headers.get(hdrs.CACHE_CONTROL, "") or "").lower()


def accepted_encodings(value: str) -> dict[str, float]:
    """解析 Accept-Encoding → {编码: q}（`gzip;q=0` 是「明确不要」，必须当不可用）。"""
    out: dict[str, float] = {}
    for part in (value or "").split(","):
        part = part.strip()
        if not part:
            continue
        name, _, params = part.partition(";")
        name = name.strip().lower()
        q = 1.0
        for p in params.split(";"):
            k, _, v = p.strip().partition("=")
            if k.strip().lower() == "q":
                try:
                    q = float(v)
                except ValueError:
                    q = 0.0
        if name and q > 0:
            out[name] = q
    return out


def negotiated(req: web.Request) -> str | None:
    """按 Accept-Encoding 选编码：有 br 用 brotli，否则 gzip；都没有 / 都不收就 None（原样发）。
    没带 Accept-Encoding 头按「不收压缩」处理（RFC 9110 允许，最安全）。"""
    value = req.headers.get(hdrs.ACCEPT_ENCODING)
    if not value:
        return None
    q = accepted_encodings(value)
    star = q.get("*", 0.0)
    if BROTLI and q.get("br", star) > 0:
        return "br"
    if q.get("gzip", star) > 0:
        return "gzip"
    return None


def text_file_compressible(req: web.Request, ctype: str, size: int) -> bool:
    """盘上的文件（处理器手里有真实路径）值不值得改成「完整正文」交给本层压。

    本层按设计不碰 `FileResponse`：它没有「已算好的正文」（流式读盘，Range / If-Range / 206 由它自己算）。
    产物 `/file` 的小文本走这条特例，由**处理器**把文件读成 bytes 换成 `web.Response`——正文完整了，压缩才归本层，
    一处策略两处复用（类型白名单、Accept-Encoding 协商、gzip/brotli、Vary 都只在本文件里有一份）。

    不满足就没有特例，仍旧 `FileResponse` 原路径：
      · 请求带 `Range`：206 / `Content-Range` 只有 `FileResponse` 给得对（视频拖动、续传都靠这条）；
      · 类型不在白名单（图片 / 字体 / zip / 音视频）：已经压过，再压只多 CPU；
      · 小于 `MIN_SIZE` 或大于 `FILE_MAX`：压了不省或者把大正文搬进内存；
      · 客户端没要压缩（没带 `Accept-Encoding` / 全是 `q=0`）：换成 `Response` 只会白丢 Range 能力。
    """
    if not MIN_SIZE <= size <= FILE_MAX:
        return False
    if req.headers.get(hdrs.RANGE) is not None:
        return False
    if not compressible_type(ctype):
        return False
    return negotiated(req) is not None


def encode(data: bytes, coding: str) -> bytes:
    """真正的压缩器（单独一个函数，方便测试 monkeypatch 成「炸一次」）。
    `mtime=0`：gzip 头里的时间戳固定，同一份正文每次压出来字节相同（可缓存、可对比）。"""
    if coding == "br":
        return _brotli.compress(data, quality=BROTLI_QUALITY)
    return gzip.compress(data, compresslevel=GZIP_LEVEL, mtime=0)


async def _encode(data: bytes, coding: str) -> bytes:
    if len(data) <= INLINE_MAX:
        return encode(data, coding)
    return await asyncio.get_running_loop().run_in_executor(None, encode, data, coding)


def add_vary(resp: web.StreamResponse, token: str) -> None:
    """把 token 并进 Vary（不顶掉别的维度：CORS 那边还要写 Origin，顺序无关、重复不写）。"""
    vary = resp.headers.get(hdrs.VARY, "")
    have = {v.strip().lower() for v in vary.split(",") if v.strip()}
    if token.lower() in have:
        return
    resp.headers[hdrs.VARY] = f"{vary}, {token}" if vary else token


def skip_reason(req: web.Request, resp: web.StreamResponse) -> str | None:
    """为什么跳过（返回 None = 可以压）。顺序按「最便宜、最确定」排，先挡掉不该碰的响应。"""
    if not isinstance(resp, web.Response) or isinstance(resp, web.WebSocketResponse):
        return "stream"  # StreamResponse / FileResponse / WebSocketResponse：没有完整正文，或缓冲会写坏
    if req.method == "HEAD" or req.method == "OPTIONS":
        return "head"
    if resp.status in (204, 206, 304) or not 200 <= resp.status < 300:
        return "status"
    h = resp.headers
    if h.get(hdrs.CONTENT_ENCODING):
        return "encoded"  # 已经压过（或别的中间件压过）：别二次编码
    if h.get(hdrs.ACCEPT_RANGES) or req.headers.get(hdrs.RANGE) or h.get(hdrs.CONTENT_RANGE):
        return "range"  # 分段下载：压了偏移就废了
    if h.get(hdrs.UPGRADE) or req.headers.get(hdrs.SEC_WEBSOCKET_KEY):
        return "upgrade"  # WebSocket 升级握手
    if no_transform(h):
        return "no-transform"  # RFC 9111：源明确写了不许改正文
    body = resp.body
    if not isinstance(body, (bytes, bytearray)):
        return "payload"  # Payload（流式 / 文件）压不了
    if len(body) < MIN_SIZE:
        return "small"
    if not compressible_type(h.get(hdrs.CONTENT_TYPE, "")):
        return "type"
    return None


@web.middleware
async def http_compress(req: web.Request, handler):
    """压缩中间件：正文已算好的响应按 Accept-Encoding 压一遍；任何一步出错都退回原响应。"""
    resp = await handler(req)
    try:
        if skip_reason(req, resp) is not None:
            return resp
        coding = negotiated(req)
        if coding is None:
            return resp
        data = bytes(resp.body)
        packed = await _encode(data, coding)
        if len(packed) >= len(data):  # 压完没变小（已压过的正文 / 极小的高熵 JSON）：原样发
            return resp
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, zlib.error):  # 压缩是优化，炸了就照原样发，绝不把接口打挂
        log.debug("http_compress 跳过：%s %s", req.method, req.path, exc_info=True)
        return resp
    try:
        resp.body = packed  # 换正文；Response.content_length 由 body 推出
        resp.headers.pop(hdrs.CONTENT_LENGTH, None)  # 旧长度必须删（Handler 可能显式给过），交回框架重算
        resp.headers[hdrs.CONTENT_ENCODING] = coding
        add_vary(resp, hdrs.ACCEPT_ENCODING)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 这一步失败就没法保证正文与头一致：退回原正文
        log.debug("http_compress 落头失败：%s %s", req.method, req.path, exc_info=True)
        resp.body = data
        resp.headers.pop(hdrs.CONTENT_ENCODING, None)
    return resp
