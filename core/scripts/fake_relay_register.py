# 本机假中继（只给 install_core.sh 联调用）：POST /join 发接入码，POST /register?code=J-xxx 发 relay_token，POST /unclaim 解除认领，GET /host/<host_id>?token= 接 Core 长连接并回 pong。
# 用法：uv run python scripts/fake_relay_register.py [--port 18899] [--code J-test1234]；install_core.sh 设 PAM_RELAY_URL=http://127.0.0.1:18899 PAM_RELAY_JOIN_TOKEN=test-join-key（装的时候写进 familiar.env）
# 依赖：aiohttp（core 的依赖里已有）。只听 127.0.0.1；token = HMAC-SHA256(进程内随机密钥, host_id)，同 relay/worker.js 的约定。
# /register 接受可选 pubkey 字段，有就校验 host_id == base32(sha256(pub)[:10]).lower()，和 keys.py 一致。
# 拒绝的方式和真中继一样：接入码不存在 404、已用过 409「code already used」、host_id 已登记过且没带对原令牌（prev_token）409「host_id already claimed」；
# 带对原令牌的同一台机器可以换码重新登记。/join 每次发一个新接入码（--code 是预置的第一个）。
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import re
import secrets

from aiohttp import WSMsgType, web

HOST_ID_RE = re.compile(r"^[a-z2-7]{16}$")


def _pubkey_to_host_id(pubkey_b64url: str) -> str:
    """base32(sha256(pub)[:10]).lower() — 和 keys.py 里 host_id 计算一致。"""
    raw = base64.urlsafe_b64decode(pubkey_b64url + "=" * (-len(pubkey_b64url) % 4))
    return base64.b32encode(hashlib.sha256(raw).digest()[:10]).decode().lower()


JOIN_TOKEN = "test-join-key"  # 假中继的 /join 口令（联调用，不是真实口令）；被测的一方用 PAM_RELAY_JOIN_TOKEN 带上它


def make_app(code: str, join_token: str = JOIN_TOKEN) -> web.Application:
    secret, used, codes, claimed = secrets.token_bytes(32), set(), {code}, set()

    def token_for(hid: str) -> str:
        return hmac.new(secret, hid.encode(), hashlib.sha256).hexdigest()

    async def register(req: web.Request) -> web.Response:
        c = req.query.get("code", "")
        try:
            body = await req.json()
        except Exception:  # noqa: BLE001
            return web.json_response({"error": "bad_json"}, status=400)
        hid = body.get("host_id", "")
        pubkey = body.get("pubkey", "")
        if c not in codes:
            return web.Response(status=404, text="code not found")
        if c in used:
            return web.Response(status=409, text="code already used")
        if not HOST_ID_RE.match(hid):
            return web.json_response({"error": "bad_host_id"}, status=400)
        prev = str(body.get("prev_token") or "")
        if hid in claimed and not hmac.compare_digest(prev, token_for(hid)):
            return web.Response(status=409, text="host_id already claimed")
        if pubkey:  # 校验 host_id == base32(sha256(pub)[:10])
            try:
                expected = _pubkey_to_host_id(pubkey)
            except Exception:  # noqa: BLE001
                return web.json_response({"error": "bad_pubkey"}, status=400)
            if expected != hid:
                return web.json_response({"error": "host_id_pubkey_mismatch", "expected": expected}, status=400)
        used.add(c)  # 配对码一次性
        claimed.add(hid)
        print(f"register host_id={hid} pubkey={'ok' if pubkey else 'not_sent'}", flush=True)
        return web.json_response({"relay_token": token_for(hid), "host_id": hid})

    async def host(req: web.Request) -> web.StreamResponse:
        hid = req.match_info["hid"]
        if not hmac.compare_digest(req.query.get("token", ""), token_for(hid)):
            return web.Response(status=401, text="bad token")
        ws = web.WebSocketResponse()
        await ws.prepare(req)
        print(f"host connected {hid}", flush=True)
        async for m in ws:
            if m.type == WSMsgType.TEXT and m.data == "ping":
                await ws.send_str("pong")
                print(f"ping {hid}", flush=True)
        print(f"host disconnected {hid}", flush=True)
        return ws

    async def join(req: web.Request) -> web.Response:  # 服务器上不带参数跑安装脚本时，脚本自己来要接入码
        if req.headers.get("X-Platform-Token") != join_token:
            return web.json_response({"error": "forbidden"}, status=403)
        print("join", flush=True)
        c = code if code not in used else "J-" + secrets.token_hex(4)
        codes.add(c)
        return web.json_response({"code": c, "expires_in": 1800})

    async def unclaim(req: web.Request) -> web.Response:  # 卸载时解除认领（同 relay/worker.js /unclaim）：令牌对才忘掉这个 host_id
        try:
            body = await req.json()
        except Exception:  # noqa: BLE001
            return web.Response(status=400, text="invalid json")
        hid = str(body.get("host_id") or "")
        if not HOST_ID_RE.match(hid) or not hmac.compare_digest(str(body.get("token") or ""), token_for(hid)):
            return web.Response(status=403, text="forbidden")
        claimed.discard(hid)
        print(f"unclaim {hid}", flush=True)
        return web.json_response({"ok": True})

    app = web.Application()
    app.router.add_post("/unclaim", unclaim)
    app.router.add_post("/join", join)
    app.router.add_post("/register", register)
    app.router.add_get("/host/{hid}", host)
    return app


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18899)
    ap.add_argument("--code", default="J-test1234")
    ap.add_argument("--join-token", default=JOIN_TOKEN, help="/join 的登记口令；被测一方用 PAM_RELAY_JOIN_TOKEN=<同一个值> 带上")
    a = ap.parse_args()
    web.run_app(make_app(a.code, a.join_token), host="127.0.0.1", port=a.port, print=lambda *_: print(f"fake relay :{a.port} code={a.code}", flush=True))
