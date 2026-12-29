# HTTP 处理器共用的小工具：错误回包、JSON 请求体、Content-Disposition、Range 与「不在盘上的文件」分段响应。
# 网关（gateway.py）和各域的 HTTP 入口（auth_http / ingest_http / release_http / files_http）都从这里取，彼此不互相 import。
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Awaitable, Callable

from aiohttp import web

from ..identity.auth import AuthError

log = logging.getLogger(__name__)

# 产物 HTML 由 agent 生成（内容可能来自网页）：同源直接打开时用 CSP sandbox 关进不透明源，脚本照跑但读不到本站 localStorage 里的令牌
_CSP_SANDBOX = {"Content-Security-Policy": "sandbox allow-scripts allow-popups allow-popups-to-escape-sandbox"}
# SVG / XML 同源顶层打开时里面的脚本也能跑：同样关进不透明源（artifacts-preview §4）
SANDBOX_HTML = {t: _CSP_SANDBOX for t in ("text/html", "image/svg+xml", "application/xml", "text/xml")}


def err(status: int, code: str, message: str) -> web.Response:
    """统一错误体 {"error": {code, message}}（所有 HTTP 入口共用这一份）。

    `status` 必须与 `entry/http_status.status_for(code)` 一致（tests/group/test_http_status_discipline.py 会静态扫
    `err(<status>, "<code>")` 的每一处；不一致就是「同一个码在不同端点返回不同 status」，那是契约 A 明令禁止的）。
    """
    body = {"error": {"code": code, "message": message}}
    return web.json_response(body, status=status)


async def json_body(req: web.Request) -> dict:
    try:
        body = await req.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise AuthError("bad_request", "body 必须是 JSON") from None
    if not isinstance(body, dict):
        raise AuthError("bad_request", "body 必须是 JSON 对象")
    return body


def auth_error(e: AuthError) -> web.Response:
    """鉴权层的错误 → HTTP。状态一律走 `entry/http_status.status_for`（全栈唯一码表）。"""
    from .http_status import status_for

    status = status_for(e.code)
    extra = dict(getattr(e, "extra", {}))
    if e.code == "too_many":  # 限流一律带等待秒数（端上只读 retry_after_s，不从 message 里抠「N 分钟」）；各抛出处没给的兜底 60 秒
        extra["retry_after_s"] = max(1, int(extra.get("retry_after_s") or 60))
    return web.json_response({"error": {"code": e.code, "message": str(e), **extra}}, status=status)


class Body:
    """请求体按块读（和 multipart part 一样的 read_chunk 接口）。"""

    def __init__(self, content):
        self.content = content

    async def read_chunk(self, n: int) -> bytes:
        return await self.content.read(n)


def disposition(name: str, inline: bool = False) -> str:
    """Content-Disposition：ASCII 兜底名 + RFC 5987 的 UTF-8 文件名（中文名在 Safari/Chrome/Android 下载里都对）。"""
    from urllib.parse import quote

    _, dot, ext = name.rpartition(".")
    fallback = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_.-")
    if not re.search(r"[A-Za-z0-9]", fallback.rsplit(".", 1)[0] if "." in fallback else fallback):
        fallback = f"file.{ext}" if dot and re.fullmatch(r"[A-Za-z0-9]{1,8}", ext) else "file"
    return f"{'inline' if inline else 'attachment'}; filename=\"{fallback}\"; filename*=UTF-8''{quote(name, safe='')}"


def byte_range(h: str | None, size: int) -> tuple[int, int] | None | bool:
    """Range 头 → (起, 止)（含止）；没带、多段或写错 → None（回 200 全量）；越界 → False（416）。"""
    m = re.fullmatch(r"\s*bytes=(\d*)-(\d*)\s*", h or "")
    if not m or not (m[1] or m[2]):
        return None
    if not m[1]:
        n = int(m[2])
        return (max(0, size - n), size - 1) if n and size else False
    a = int(m[1])
    b = min(int(m[2]), size - 1) if m[2] else size - 1
    if m[2] and int(m[2]) < a:
        return None
    return (a, b) if a < size else False


async def send_ranged(req: web.Request, headers: dict, size: int, open_at: Callable[[int], Any]) -> web.StreamResponse:
    """不在盘上的整份文件（旧版的 git blob、zip 成员）按 Range 分段给，视频能拖动。open_at(起点) 在线程里调，返回有 read / close 的流。"""
    r = byte_range(req.headers.get("Range"), size)
    if r is False:
        return web.Response(status=416, headers={"Content-Range": f"bytes */{size}", "Accept-Ranges": "bytes", "Cache-Control": headers.get("Cache-Control", "no-cache")})
    a, b = r or (0, size - 1)
    resp = web.StreamResponse(status=206 if r else 200, headers={**headers, "Accept-Ranges": "bytes", **({"Content-Range": f"bytes {a}-{b}/{size}"} if r else {})})
    resp.content_length = max(0, b - a + 1)

    async def send(part: Awaitable[Any]) -> bool:
        # 只包响应写入。源流（包括 git 子进程）的打开、读取、关闭出错仍交给服务端处理。
        try:
            await part
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            resp.force_close()
            log.debug("客户端已断开，停止发送文件")
            return False
        return True

    if not await send(resp.prepare(req)):
        return resp
    if req.method != "HEAD" and b >= a:
        src = await asyncio.to_thread(open_at, a)
        try:
            left = b - a + 1
            while left > 0 and (chunk := await asyncio.to_thread(src.read, min(1 << 16, left))):
                if not await send(resp.write(chunk)):
                    return resp
                left -= len(chunk)
        finally:
            await asyncio.to_thread(src.close)
    await send(resp.write_eof())
    return resp
