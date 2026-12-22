# 共享算力中继的 Python 参考客户端（proto/CONTRACT.md「共享算力 v1」）：设备签名、口令生成与哈希、分享方长连接、接收方 HTTP。
# 给 Core 的 share 模块照搬或直接 import，也给 relay/share/e2e.py 当「两个 Core」用。只依赖 cryptography + aiohttp（core 的环境里都有）。
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import time
from pathlib import Path
from typing import AsyncIterator, Awaitable, Callable

import aiohttp
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
# 口令契约见 proto/codes.json。这里是**独立**参考实现（故意不 import Core，用来对拍），
# 但常量必须与契约一致，并由 core/tests/test_codes_vectors.py 用同一份向量逐条验证。
PREFIX = "FAMILIAR"
BODY_LEN = 16

# 改名前的历史口令前缀：唯一真源是 Core 随包的身份表（改名前那一版发出去的口令前缀）。
# 本文件不写这份字面量——身份表是历史标识符唯一允许出现的地方（品牌门禁按这张表放行），
# 这里只在导入时读一次，读不到就当空表（旧口令认不出来，但归一化不会因为少一个仓库文件就崩）。
_IDENTITY = Path(__file__).resolve().parents[2] / "core/src/pam/data/pre_rename_identity.json"
IDENTITY_FIELD = "share_code_prefixes"  # 身份表的 JSON 字段名：对外契约，与改了名的标识符无关
_PREFIX_SHAPE_RE = re.compile(r"[A-Z0-9]{1,15}")


def historic_prefixes() -> tuple[str, ...]:
    """身份表里的历史口令前缀（大写、无分隔符、长度降序）；表缺失 / 读坏 / 形状不对 = 空表。"""
    try:
        doc = json.loads(_IDENTITY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    raw = doc.get(IDENTITY_FIELD) if isinstance(doc, dict) else None
    if not isinstance(raw, list):
        return ()
    out: list[str] = []
    for v in raw:
        if isinstance(v, str) and _PREFIX_SHAPE_RE.fullmatch(v) and v not in out:
            out.append(v)
    return tuple(sorted(out, key=len, reverse=True))


HISTORIC_PREFIXES = historic_prefixes()


def all_prefixes() -> tuple[str, ...]:
    """剥前缀用的全集：当前前缀 + 历史前缀，长度降序、去重保序（长前缀先试；同长时当前前缀在前，排序是稳定的）。"""
    out: list[str] = []
    for p in (PREFIX, *HISTORIC_PREFIXES):
        if p and p not in out:
            out.append(p)
    return tuple(sorted(out, key=len, reverse=True))


ALL_PREFIXES = all_prefixes()

# 归一化时删掉的字符：空白 + 全部连字符变体（同 ops/ci/gen_codes.py 的 SEP_CLASS、Core codes._strip_space_dash）。
_SEP_RE = re.compile(r"[\s\-\u2010-\u2013\u2212\uFF0D]")


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


class Device:
    """Ed25519 设备密钥：<data_dir>/keys/share.key（32 字节种子，0600）。path=None 时只在内存里。"""

    def __init__(self, path: Path | None = None):
        if path and path.is_file():
            seed = path.read_bytes()
        else:
            seed = os.urandom(32)
            if path:
                path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "wb") as w:
                    w.write(seed)
        self.key = Ed25519PrivateKey.from_private_bytes(seed)
        self.pub = self.key.public_key().public_bytes_raw()
        self.device_id = base64.b32encode(hashlib.sha256(self.pub).digest()[:10]).decode().lower()

    def headers(self, method: str, path: str, body: bytes = b"", ts: int | None = None, nonce: str | None = None) -> dict:
        ts = int(time.time()) if ts is None else ts
        nonce = nonce or secrets.token_hex(16)
        msg = f"familiar-share-v1\n{method}\n{path}\n{ts}\n{nonce}\n{hashlib.sha256(body).hexdigest()}"
        return {
            "X-Familiar-Device": self.device_id, "X-Familiar-Pub": b64u(self.pub), "X-Familiar-Ts": str(ts),
            "X-Familiar-Nonce": nonce, "X-Familiar-Sig": b64u(self.key.sign(msg.encode())),
        }


def gen_code() -> str:
    """FAMILIAR-XXXX-XXXX-XXXX-XXXX，80 bit。"""
    s = "".join(CROCKFORD[secrets.randbelow(32)] for _ in range(16))
    return "FAMILIAR-" + "-".join(s[i:i + 4] for i in range(0, 16, 4))


def norm_code(code: str | None) -> str | None:
    # 不是字符串（proto/codes_vectors.json 里的 null、别的端 JSON 出来的 null）就是「不是口令」：
    # 以前这里直接 code.upper() 会 AttributeError，Core 侧对同一条向量回 None，两边对拍时参考客户端先崩。
    if not isinstance(code, str):
        return None
    # 空白 + 全部连字符变体（ASCII -、U+2010…U+2013、U+2212、U+FF0D 全角 －）：屏幕 / 转发文本里的连字符常常不是 ASCII，
    # 字符类与 ops/ci/gen_codes.py 的 SEP_CLASS、Core 的 codes._strip_space_dash 逐字一致。
    # U+2014（em dash）与 U+FF0F（全角斜杠）不折：它们不是连字符，折了就是把非法口令猜成合法。
    s = _SEP_RE.sub("", code.upper())
    # 先剥前缀再映射字母：前缀里有 I/L，反过来会把 FAMILIAR 折成 FAM111AR（契约 normalize 的顺序）。
    # 当前前缀与历史前缀都剥，按长度降序只剥一次：叠着写两层前缀的伪输入剥完还剩一层，长度对不上本体长度，判非法。
    for p in ALL_PREFIXES:
        if s.startswith(p):
            s = s[len(p):]
            break
    s = s.replace("O", "0").replace("I", "1").replace("L", "1")
    return s if len(s) == BODY_LEN and all(c in CROCKFORD for c in s) else None


def code_hash(code: str) -> str:
    """同 share-core codes.code_hash：sha256(规范化口令)。"""
    n = norm_code(code)
    if not n:
        raise ValueError("口令格式不对")
    return hashlib.sha256(n.encode()).hexdigest()


def new_share_id() -> str:
    return "share_" + secrets.token_hex(6)


async def upstream_stream(base_url: str, body: dict, api_key: str = "") -> AsyncIterator[dict]:
    """调 OpenAI 兼容上游（流式），逐个产出 chunk 对象；带 usage 的那块单独产出 {"usage": ...}。"""
    h = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    async with aiohttp.ClientSession() as s:
        async with s.post(base_url.rstrip("/") + "/chat/completions", json={**body, "stream": True, "stream_options": {"include_usage": True}}, headers=h) as r:
            if r.status != 200:
                raise RuntimeError(f"上游 {r.status}")
            buf = b""
            async for part in r.content.iter_any():
                buf += part
                *lines, buf = buf.split(b"\n")
                for ln in lines:
                    ln = ln.strip()
                    if not ln.startswith(b"data:") or ln == b"data: [DONE]":
                        continue
                    c = json.loads(ln[5:])
                    if c.get("usage"):
                        yield {"usage": c["usage"]}
                    if c.get("choices"):
                        yield c


class Owner:
    """分享方 Core 的最小替身，帧照 share-core compute_share/link.py：连 /share/host/<id>?pub=&ts=&sig=，
    发 sync / share.put / share.revoke / member.kick，处理 redeem（发 member_id）和 req（调上游、回 chunk / end / err）。"""

    def __init__(self, relay: str, device: Device, upstream: str, api_key: str = "", max_shared_concurrency: int | None = None):
        self.relay, self.device, self.upstream, self.api_key = relay.rstrip("/"), device, upstream, api_key
        self.max_shared_concurrency = max_shared_concurrency
        self.settle = 0.05  # 发完帧等中继收下的时间；线上中继往返慢，测试里调大
        self.shares: dict[str, dict] = {}    # share_id → {share_id, code_hash, pw（恒为 None）, mode, scope, allow, limits, kicked:[member_id], revoked}
        self.members: dict[tuple[str, str], str] = {}  # (share_id, device_id) → member_id
        self.tasks: dict[str, asyncio.Task] = {}
        self.frames: list[dict] = []          # 中继发来的帧（ping 除外）
        self.ws = None
        self._s: aiohttp.ClientSession | None = None
        self._reader: asyncio.Task | None = None
        self._pinger: asyncio.Task | None = None

    def _query(self) -> str:
        ts = str(int(time.time()))
        sig = self.device.key.sign(f"familiar-share-host\n{self.device.device_id}\n{ts}".encode())
        return f"pub={b64u(self.device.pub)}&ts={ts}&sig={b64u(sig)}"

    def frame(self, s: dict) -> dict:
        return {k: s[k] for k in ("share_id", "code_hash", "pw", "mode", "scope", "allow", "limits", "kicked")}

    async def connect(self):
        self._s = self._s or aiohttp.ClientSession()
        while int(time.time()) <= getattr(self, "_last_ts", 0):  # 连接签名按秒、确定性：同一秒重连签名相同，中继按重放拒（Core 断线后至少退避 1s）
            await asyncio.sleep(0.05)
        self._last_ts = int(time.time())
        url = self.relay.replace("http", "ws", 1) + f"/share/host/{self.device.device_id}?{self._query()}"
        self.ws = await self._s.ws_connect(url, autoping=False)
        await self._send({"t": "sync", "host": {"max_shared_concurrency": self.max_shared_concurrency}, "shares": [self.frame(s) for s in self.shares.values() if not s["revoked"]]})
        self._reader = asyncio.create_task(self._read(self.ws))
        self._pinger = asyncio.create_task(self._keepalive(self.ws))

    async def _keepalive(self, ws):
        """同 Core compute_share/link.py：每 5 秒发 ping（中继运行时自动回 pong，不唤醒 DO）。"""
        while not ws.closed:
            await asyncio.sleep(5)
            await self._send({"t": "ping"})

    def stop_pinging(self):
        if self._pinger:
            self._pinger.cancel()

    async def close(self):
        self.stop_pinging()
        if self.ws:
            await self.ws.close()
        if self._reader:
            await asyncio.gather(self._reader, return_exceptions=True)
        for t in list(self.tasks.values()):
            t.cancel()
        if self._s:
            await self._s.close(); self._s = None

    async def _send(self, o: dict):
        if self.ws and not self.ws.closed:
            await self.ws.send_str(json.dumps(o, ensure_ascii=False))

    async def ping(self) -> str:
        await self.ws.send_str(json.dumps({"t": "ping"}))
        return "sent"

    async def _read(self, ws):
        async for m in ws:
            if m.type != aiohttp.WSMsgType.TEXT:
                continue
            f = json.loads(m.data)
            if f.get("t") == "ping":
                await self._send({"t": "pong"})  # 回应中继的应用层心跳
                self.frames.append(f); continue
            if f.get("t") == "pong":
                self.frames.append(f); continue
            self.frames.append(f)
            if f["t"] == "redeem":
                await self._send(self._redeem(f))
            elif f["t"] == "req":
                self.tasks[f["id"]] = asyncio.create_task(self._serve(f))
            elif f["t"] == "cancel" and f["id"] in self.tasks:
                self.tasks.pop(f["id"]).cancel()

    def _redeem(self, f: dict) -> dict:
        s = self.shares.get(f["share_id"])
        if not s or s["revoked"]:
            return {"t": "redeem.err", "id": f["id"], "status": 401, "error": "口令无效或分享已撤销"}
        key = (s["share_id"], f["device_id"])
        mid = self.members.setdefault(key, "mem_" + secrets.token_hex(6))
        if mid in s["kicked"]:
            return {"t": "redeem.err", "id": f["id"], "status": 403, "error": "你已被分享方移出这个分享"}
        return {"t": "redeem.ok", "id": f["id"], "member_id": mid}

    async def _serve(self, f: dict):
        rid = f["id"]
        try:
            usage = None
            async for c in upstream_stream(self.upstream, f["body"], self.api_key):
                if "usage" in c and "choices" not in c:
                    usage = c["usage"]; continue
                await self._send({"t": "chunk", "id": rid, "data": c})
            await self._send({"t": "end", "id": rid, "usage": usage or {}})
        except asyncio.CancelledError:
            pass
        except Exception as e:  # noqa: BLE001
            await self._send({"t": "err", "id": rid, "status": 502, "error": f"分享方的模型暂时不可用：{e}"[:200]})
        finally:
            self.tasks.pop(rid, None)

    # 分享方操作（Core 里是 compute_share.create / revoke / kick）
    async def create(self, code: str, limits: dict | None = None, share_id: str | None = None,
                     mode: str = "quota", scope: str = "public", allow: list[str] | None = None) -> str:
        sid = share_id or new_share_id()
        lim = {k: None for k in ("daily_tokens", "total_tokens", "expires_at", "max_members", "concurrency")}
        lim.update(limits or {})
        if mode == "seat" and lim["max_members"]:
            lim["concurrency"] = lim["max_members"]  # 同 share-core：席位的分享并发 = 席位数
        self.shares[sid] = {"share_id": sid, "code_hash": code_hash(code), "pw": None,  # 不设单独密码，字段留着兼容
                            "mode": mode, "scope": scope, "allow": list(allow or []), "limits": lim,
                            "kicked": [], "revoked": False}
        await self._send({"t": "share.put", "share": self.frame(self.shares[sid])})
        await asyncio.sleep(self.settle)
        return sid

    async def update(self, sid: str, **kw):
        """同 share.update：改 limits / allow，同 share_id 重发 share.put。"""
        self.shares[sid].update(kw)
        await self._send({"t": "share.put", "share": self.frame(self.shares[sid])}); await asyncio.sleep(self.settle)

    async def resync(self, usage: dict[str, dict] | None = None):
        """usage：{share_id: {day?, today, total, members?}}，sync 里带上分享方这边的额度用量（中继按它校正自己的计数）；不传 = 老分享方，不带。"""
        shares = [{**self.frame(s), **({"usage": self._usage(sid, usage[sid])} if usage and sid in usage else {})}
                  for sid, s in self.shares.items() if not s["revoked"]]
        await self._send({"t": "sync", "host": {"max_shared_concurrency": self.max_shared_concurrency}, "shares": shares}); await asyncio.sleep(self.settle)

    @staticmethod
    def _usage(sid: str, u: dict) -> dict:
        day = u.get("day") or time.strftime("%Y-%m-%d", time.gmtime(time.time() + 8 * 3600))  # 北京时间自然日，同 Core store.day()
        return {"share_id": sid, "day": day, "today": u["today"], "total": u["total"], "members": u.get("members") or {}}

    async def send_usage(self, usage: dict[str, dict]):
        """周期性 usage 帧（Core compute_share/link.py _push_usage）：分享方这边的账，中继不一致就按它校正并回 usage.diff。"""
        await self._send({"t": "usage", "shares": [self._usage(sid, u) for sid, u in usage.items()]}); await asyncio.sleep(self.settle)

    async def revoke(self, sid: str):
        self.shares[sid]["revoked"] = True
        for rid, t in list(self.tasks.items()):
            t.cancel()  # 简化：替身只跑一个分享的请求时够用
        await self._send({"t": "share.revoke", "share_id": sid}); await asyncio.sleep(self.settle)

    async def kick(self, sid: str, device_id: str):
        mid = self.members[(sid, device_id)]
        self.shares[sid]["kicked"].append(mid)
        await self._send({"t": "member.kick", "share_id": sid, "member_id": mid}); await asyncio.sleep(self.settle)


class Receiver:
    """接收方 Core：兑换后持有会话 token，只在本机。"""

    def __init__(self, relay: str, device: Device, session: aiohttp.ClientSession):
        self.relay, self.device, self.s = relay.rstrip("/"), device, session
        self.token = ""

    async def _req(self, method: str, path: str, obj=None, token=True, extra_headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode() if obj is not None else b""
        h = self.device.headers(method, path, body)
        if obj is not None:
            h["Content-Type"] = "application/json"
        if token and self.token:
            h["Authorization"] = "Bearer " + self.token
        h.update(extra_headers or {})
        return await self.s.request(method, self.relay + path, data=body if obj is not None else None, headers=h)

    async def redeem(self, code: str, ip: str | None = None) -> tuple[int, dict]:
        """ip：模拟来源 IP（线上 relay 前面是 Cloudflare，按 CF-Connecting-IP 分来源；本机 wrangler dev 认这个头）。"""
        r = await self._req("POST", "/share/redeem", {"code": code}, token=False, extra_headers={"CF-Connecting-IP": ip} if ip else None)
        j = await r.json()
        if r.status == 200:
            self.token = j["token"]
        return r.status, j

    async def chat(self, messages, stream=True, **kw) -> aiohttp.ClientResponse:
        return await self._req("POST", "/share/v1/chat/completions", {"model": kw.pop("model", "any"), "messages": messages, "stream": stream, **kw})

    async def quota(self):
        r = await self._req("GET", "/share/v1/quota"); return r.status, await r.json()

    async def models(self):
        r = await self._req("GET", "/share/v1/models"); return r.status, await r.json()

    async def leave(self):
        r = await self._req("POST", "/share/leave", {}); return r.status, await r.json()
