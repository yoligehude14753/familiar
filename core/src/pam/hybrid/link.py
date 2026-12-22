# 本地核的云端连接：主动外连 Noise，复用加密 HTTP 流和 RPC 帧。
# 用法：CloudLink(runtime).request(method,params)；断线只重连，不重发业务请求。
# 依赖：aiohttp、现有 Noise 实现，hybrid.node-key 只从文件读取。
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import secrets
import struct
import time
from urllib.parse import urlsplit, urlunsplit

import aiohttp

from ..identity.noise import Handshake, NoiseChannel, CHUNK
from .identity import b64, sign, proof
from .remote import RemoteError


class _Transport:
    def __init__(self, ws):
        self.ws = ws

    @property
    def closed(self):
        return self.ws.closed

    async def recv(self):
        msg = await self.ws.receive()
        return msg.data if msg.type == aiohttp.WSMsgType.BINARY else None

    async def send(self, data):
        await self.ws.send_bytes(data)

    async def close(self, code=1000):
        await self.ws.close(code=code)


class CloudLink:
    def __init__(self, runtime):
        self.runtime, self.app = runtime, runtime.app
        self.channel = None
        self.http_session = None
        self.reader = None
        self.pending = {}
        self.streams = {}
        self.serial = 0
        self.connect_lock = asyncio.Lock()
        self.url = ""
        self.token = ""
        self.term = 0
        self._events = set()

    @property
    def connected(self):
        return self.channel is not None and self.reader is not None and not self.reader.done()

    async def connect(self):
        async with self.connect_lock:
            if self.connected:
                return
            if self.http_session is None or self.http_session.closed:
                self.http_session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
            opts = self.runtime.options
            try:
                key = bytes.fromhex(opts.node_key_file.read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                raise RemoteError("unavailable", "本机尚未配对云端的 Familiar") from None
            for target in opts.cloud_urls:
                ws = None
                try:
                    u = urlsplit(target)
                    if u.scheme not in ("http", "https", "ws", "wss") or not u.hostname:
                        continue
                    endpoint = urlunsplit(("wss" if u.scheme in ("https", "wss") else "ws", u.netloc, u.path.rstrip("/") + "/v1/noise", "", ""))
                    ws = await self.http_session.ws_connect(endpoint, heartbeat=20, max_msg_size=1024 * 1024)
                    transport = _Transport(ws)
                    hs = Handshake(True, self.app.keys.noise_priv)
                    await transport.send(hs.write())
                    second = await asyncio.wait_for(transport.recv(), 10)
                    if second is None:
                        raise ConnectionError("握手被关闭")
                    info = json.loads(hs.read(second))
                    pinned = opts.pinned_keys.get(str(info.get("core_id", "")))
                    if pinned and pinned != b64(hs.rs):
                        raise RemoteError("unauthorized", "云端的 Familiar 公钥已变化")
                    body = {"node_id": opts.node_id, "ts": int(time.time()), "nonce": secrets.token_hex(16),
                            "client_pub": self.app.keys.pub_b64, "server_pub": b64(hs.rs)}
                    hello = {"type": "hello", "core_auth": {**body, "signature": sign(key, body)}}
                    await transport.send(hs.write(json.dumps(hello).encode()))
                    tx, rx = hs.split()
                    channel = NoiseChannel(transport, tx, rx, hs.rs)
                    first = await asyncio.wait_for(channel.recv(), 10)
                    response = json.loads(first[1]) if first and first[0] == "text" else {}
                    if response.get("type") != "hello_ok" or not hmac.compare_digest(str(response.get("server_proof", "")), proof(key, body)):
                        raise RemoteError("unauthorized", "云端的 Familiar 身份验证失败")
                    self.channel, self.url, self.token = channel, target, response["access_token"]
                    self.term = int(response.get("term", 0))
                    self.reader = asyncio.create_task(self._read(channel))
                    return
                except RemoteError:
                    if ws:
                        await ws.close()
                    raise
                except (aiohttp.ClientError, ConnectionError, asyncio.TimeoutError, ValueError):
                    if ws:
                        await ws.close()
            raise RemoteError("unavailable", "云端暂时连不上，这一步要等云端恢复")

    async def request(self, method, params=None, timeout=15):
        await self.connect()
        self.serial += 1
        rid = f"hybrid_{self.serial}"
        future = asyncio.get_running_loop().create_future()
        self.pending[rid] = future
        try:
            await self.channel.send_text(json.dumps({"type": "req", "id": rid, "method": method, "params": params or {}}, ensure_ascii=False))
            res = await asyncio.wait_for(future, timeout)
            if not res.get("ok"):
                err = res.get("error") or {}
                raise RemoteError(err.get("code", "unavailable"), err.get("message", "云端请求失败"))
            return res.get("result") or {}
        except (ConnectionError, asyncio.TimeoutError, aiohttp.ClientError) as e:
            raise RemoteError("unavailable", "云端连接中断，已发出的调用只会查询原结果") from e
        finally:
            self.pending.pop(rid, None)

    async def _read(self, channel):
        try:
            while frame := await channel.recv():
                kind, data = frame
                if kind == "stream":
                    await self._stream(data)
                elif kind == "text":
                    obj = json.loads(data)
                    if obj.get("type") == "res":
                        future = self.pending.get(obj.get("id"))
                        if future and not future.done():
                            future.set_result(obj)
                    elif obj.get("type", "").startswith(("tool.", "session.")):
                        task = asyncio.create_task(self.runtime.receive(obj))
                        self._events.add(task)
                        task.add_done_callback(self._events.discard)
        except (ConnectionError, aiohttp.ClientError, ValueError, asyncio.CancelledError):
            pass
        finally:
            if self.channel is channel:
                self.channel = None
            for f in list(self.pending.values()):
                if not f.done():
                    f.set_exception(ConnectionError("云端连接中断"))
            for stream in list(self.streams.values()):
                stream["error"] = "连接中断"
                stream["done"].set()
            await channel.close()

    async def http(self, method, path, body=b"", headers=None, sink=None):
        await self.connect()
        self.serial += 1
        sid = self.serial * 2 + 1
        state = {"done": asyncio.Event(), "status": 0, "headers": [], "data": bytearray(), "sink": sink, "size": 0}
        self.streams[sid] = state
        try:
            head = {"method": method, "path": path, "headers": [["Authorization", "Bearer " + self.token], *(headers or [])], "body": bool(body), "flow": True}
            await self.channel.send_stream(struct.pack(">IB", sid, 1) + json.dumps(head).encode())
            for offset in range(0, len(body), CHUNK - 5):
                await self.channel.send_stream(struct.pack(">IB", sid, 2) + body[offset:offset + CHUNK - 5])
            if body:
                await self.channel.send_stream(struct.pack(">IB", sid, 3))
            await asyncio.wait_for(state["done"].wait(), 180)
            if state.get("error"):
                raise RemoteError("unavailable", state["error"])
            return state["status"], state["headers"], bytes(state["data"])
        finally:
            self.streams.pop(sid, None)

    async def _stream(self, data):
        if len(data) < 5:
            return
        sid, kind = struct.unpack(">IB", data[:5])
        state = self.streams.get(sid)
        if not state:
            return
        body = data[5:]
        if kind == 4:
            head = json.loads(body)
            state.update(status=head["status"], headers=head.get("headers", []))
        elif kind == 5:
            state["size"] += len(body)
            if state["size"] > 100 * 1024 * 1024:
                state["error"] = "单个文件超过 100 MiB"
                state["done"].set()
                await self.channel.send_stream(struct.pack(">IB", sid, 7))
                return
            if state["sink"]:
                state["sink"].write(body)
            else:
                state["data"].extend(body)
            await self.channel.send_stream(struct.pack(">IBI", sid, 8, len(body)))
        elif kind in (6, 7):
            if kind == 7:
                state["error"] = "云端文件流被关闭"
            state["done"].set()

    async def close(self):
        if self.reader:
            self.reader.cancel()
            await asyncio.gather(self.reader, return_exceptions=True)
        if self.channel:
            await self.channel.close()
            self.channel = None
        if self.http_session:
            await self.http_session.close()
        for task in list(self._events):
            task.cancel()
        await asyncio.gather(*self._events, return_exceptions=True)
