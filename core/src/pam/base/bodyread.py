# 把一个 aiohttp 流（响应体 / 请求体）读到结尾，最多 cap 字节；多一个字节即停（调用方用 len(data) > cap 判超限）。
# 为什么不用 content.read(n)：StreamReader.read(n) 只返回「此刻缓冲区里有的」（最多 n 字节），经隧道 / Cloudflare 分块到达时只拿到第一块，
#   正文被截断（线上 MCP 清单同步 JSONDecodeError 的根因：1.6 KB 处截在 \uXXXX 中间）。
# 用法：data = await read_capped(r.content, DOC_MAX)
from __future__ import annotations

CHUNK = 64 * 1024


async def read_capped(content, cap: int) -> bytes:
    """循环读到 EOF 或累计超过 cap（返回 cap+1 字节以内）；content 要有 read(n)（aiohttp StreamReader）。"""
    out = bytearray()
    while len(out) <= cap:
        chunk = await content.read(min(CHUNK, cap + 1 - len(out)))
        if not chunk:
            break
        out += chunk
    return bytes(out)
