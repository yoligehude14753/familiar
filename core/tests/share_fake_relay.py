# 本机假 relay（只给测试和 scripts/share_e2e.py 用）：照 proto/CONTRACT.md「共享算力 v1」实现分享方链路 + 兑换方两个接口，
# 校验分享方 Ed25519 签名、口令哈希；限额只看撤销 / 踢人（真 relay 的计量由 share-relay 会话做）。不连网。
# 用法：r = FakeRelay(); url = await r.start(); ... await r.stop()
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
import time

from aiohttp import web
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from pam.compute_share import codes


def _unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class FakeRelay:
    def __init__(self):
        self.hosts: dict[str, web.WebSocketResponse] = {}
        self.shares: dict[str, dict] = {}  # share_id -> share（含 host）
        self.tokens: dict[str, tuple[str, str]] = {}  # token -> (share_id, member_id)
        self.waits: dict[str, asyncio.Queue] = {}
        self.frames: list[dict] = []  # 分享方发来的帧（除 ping）
        self.runner: web.AppRunner | None = None

    async def start(self) -> str:
        app = web.Application()
        app.router.add_get("/share/host/{hid}", self.host)
        app.router.add_post("/share/redeem", self.redeem)
        app.router.add_post("/share/v1/chat/completions", self.chat)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        return f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"

    async def stop(self) -> None:
        for ws in list(self.hosts.values()):
            await ws.close()
        await self.runner.cleanup()

    async def host(self, req: web.Request):
        hid, q = req.match_info["hid"], req.query
        pub = _unb64u(q["pub"])
        if base64.b32encode(hashlib.sha256(pub).digest()[:10]).decode().lower() != hid or abs(time.time() - int(q["ts"])) > 300:
            return web.Response(status=403)
        Ed25519PublicKey.from_public_bytes(pub).verify(_unb64u(q["sig"]), f"familiar-share-host\n{hid}\n{q['ts']}".encode())
        ws = web.WebSocketResponse()
        await ws.prepare(req)
        self.hosts[hid] = ws
        async for m in ws:
            f = json.loads(m.data)
            if f["t"] == "ping":
                await ws.send_str('{"t":"ping"}')
                continue
            self.frames.append(f)
            if f["t"] == "sync":
                for s in [s for s in self.shares.values() if s["host"] == hid]:
                    self.shares.pop(s["share_id"])
                for s in f["shares"]:
                    self.shares[s["share_id"]] = {**s, "host": hid}
            elif f["t"] == "share.put":
                self.shares[f["share"]["share_id"]] = {**f["share"], "host": hid}
            elif f["t"] == "share.revoke":
                self.shares.pop(f["share_id"], None)
            elif f["t"] == "member.kick" and f["share_id"] in self.shares:
                self.shares[f["share_id"]]["kicked"].append(f["member_id"])
            elif f["t"] in ("redeem.ok", "redeem.err", "chunk", "end", "err") and f["id"] in self.waits:
                await self.waits[f["id"]].put(f)
        self.hosts.pop(hid, None)
        return ws

    async def push(self, frame: dict) -> None:
        """中继主动发给分享方的帧（member.leave / redeem.cancel …）：发给所有连着的分享方。"""
        for ws in list(self.hosts.values()):
            await ws.send_str(json.dumps(frame, ensure_ascii=False))

    def _err(self, status: int, msg: str):
        return web.json_response({"error": {"message": msg, "code": status}}, status=status)

    async def redeem(self, req: web.Request):
        b = await req.json()
        try:
            h = codes.code_hash(b.get("code", ""))
        except ValueError as e:
            return self._err(400, str(e))
        s = next((s for s in self.shares.values() if s["code_hash"] == h), None)
        if not s:
            return self._err(401, "口令无效或分享已撤销")
        ws = self.hosts.get(s["host"])
        if ws is None:
            return self._err(503, "分享方不在线")
        rid = secrets.token_hex(8)
        self.waits[rid] = asyncio.Queue()
        await ws.send_str(json.dumps({"t": "redeem", "id": rid, "share_id": s["share_id"], "device_id": b["device_id"]}))
        try:
            r = await asyncio.wait_for(self.waits[rid].get(), 10)
        finally:
            self.waits.pop(rid, None)
        if r["t"] == "redeem.err":
            return self._err(r["status"], r["error"])
        tok = secrets.token_urlsafe(24)
        self.tokens[tok] = (s["share_id"], r["member_id"])
        return web.json_response({"token": tok, "share_id": s["share_id"]})

    async def chat(self, req: web.Request):
        tok = req.headers.get("Authorization", "").removeprefix("Bearer ")
        if tok not in self.tokens:
            return self._err(401, "会话无效")
        sid, mid = self.tokens[tok]
        s = self.shares.get(sid)
        if s is None or mid in s["kicked"]:
            return self._err(401, "分享已撤销或你已被移出")
        ws = self.hosts.get(s["host"])
        if ws is None:
            return self._err(503, "分享方不在线")
        rid = secrets.token_hex(8)
        q = self.waits[rid] = asyncio.Queue()
        await ws.send_str(json.dumps({"t": "req", "id": rid, "share_id": sid, "member_id": mid, "body": await req.json()}))
        resp = None
        try:
            while True:
                f = await asyncio.wait_for(q.get(), 30)
                if f["t"] == "err" and resp is None:
                    return self._err(f["status"], f["error"])
                if resp is None:
                    resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
                    await resp.prepare(req)
                if f["t"] == "chunk":
                    await resp.write(f"data: {json.dumps(f['data'], ensure_ascii=False)}\n\n".encode())
                elif f["t"] == "end":
                    await resp.write(f"data: {json.dumps({'choices': [], 'usage': f['usage']})}\n\ndata: [DONE]\n\n".encode())
                    break
                else:
                    await resp.write(f"data: {json.dumps({'error': f})}\n\n".encode())
                    break
        finally:
            self.waits.pop(rid, None)
        await resp.write_eof()
        return resp
