# Noise_XX_25519_AESGCM_SHA256（照 Muse 的 `/v1/noise`，prologue 为空）与 Noise 上的帧通道（proto/CONTRACT.md「Noise 通道」）。
# 握手：msg1 e → msg2 e,ee,s,es + 服务端信息 JSON → msg3 s,se + 客户端 hello JSON；之后每条 WS 二进制消息 = 一块 AES-GCM 密文。
# 明文块第 1 字节：bit0 = 末块，bit1 = 二进制帧（语音 PCM），bit2 = HTTP 流帧（tunnel.py，自带 stream_id，不拆不拼）；一帧超过 CHUNK 拆成多块，重组上限 16 MiB。
# 用法：hs = Handshake(initiator=False, s=静态私钥)；ch = await server_accept(transport, s, info) → (NoiseChannel, hello)
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import struct
from typing import Awaitable, Callable, Protocol

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

PROTOCOL = b"Noise_XX_25519_AESGCM_SHA256"
DH_LEN, HASH_LEN, TAG = 32, 32, 16
MAX_MSG = 65535
CHUNK = MAX_MSG - TAG - 1 - 18  # 留出标志字节与余量
MAX_FRAME = 16 * 1024 * 1024
RELAY_ANDROID_TEXT_CHUNK = 8 * 1024  # 中继 Android 聊天 JSON 文本发送粒度（弱网慢历史时块内也能产生入站进度）
FLAG_FINAL, FLAG_BINARY, FLAG_STREAM = 1, 2, 4  # STREAM：HTTP 流帧（tunnel.py），一块就是一帧，不拼


class NoiseError(Exception):
    pass


def pub_bytes(priv: bytes) -> bytes:
    return X25519PrivateKey.from_private_bytes(priv).public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


def _dh(priv: bytes, pub: bytes) -> bytes:
    return X25519PrivateKey.from_private_bytes(priv).exchange(X25519PublicKey.from_public_bytes(pub))


def _hkdf(ck: bytes, ikm: bytes, n: int) -> list[bytes]:
    tk = hmac.new(ck, ikm, hashlib.sha256).digest()
    out, prev = [], b""
    for i in range(1, n + 1):
        prev = hmac.new(tk, prev + bytes([i]), hashlib.sha256).digest()
        out.append(prev)
    return out


class Cipher:
    def __init__(self, k: bytes | None = None):
        self.k, self.n = k, 0

    def _nonce(self) -> bytes:
        return b"\x00" * 4 + struct.pack(">Q", self.n)  # AESGCM：大端（ChaChaPoly 才是小端）

    def encrypt(self, ad: bytes, pt: bytes) -> bytes:
        if self.k is None:
            return pt
        ct = AESGCM(self.k).encrypt(self._nonce(), pt, ad)
        self.n += 1
        return ct

    def decrypt(self, ad: bytes, ct: bytes) -> bytes:
        if self.k is None:
            return ct
        try:
            pt = AESGCM(self.k).decrypt(self._nonce(), ct, ad)
        except Exception as e:  # InvalidTag
            raise NoiseError("decrypt failed") from e
        self.n += 1
        return pt


class Handshake:
    """XX：-> e；<- e, ee, s, es；-> s, se。e_priv 只给测试向量用。"""

    def __init__(self, initiator: bool, s: bytes, prologue: bytes = b"", e_priv: bytes | None = None):
        self.initiator, self.s, self.e_fixed = initiator, s, e_priv
        self.e: bytes | None = None
        self.rs: bytes | None = None
        self.re: bytes | None = None
        self.h = PROTOCOL + b"\x00" * (HASH_LEN - len(PROTOCOL)) if len(PROTOCOL) <= HASH_LEN else hashlib.sha256(PROTOCOL).digest()
        self.ck = self.h
        self.c = Cipher()
        self.step = 0
        self._mix_hash(prologue)

    def _mix_hash(self, d: bytes) -> None:
        self.h = hashlib.sha256(self.h + d).digest()

    def _mix_key(self, ikm: bytes) -> None:
        self.ck, k = _hkdf(self.ck, ikm, 2)
        self.c = Cipher(k)

    def _enc(self, pt: bytes) -> bytes:
        ct = self.c.encrypt(self.h, pt)
        self._mix_hash(ct)
        return ct

    def _dec(self, ct: bytes) -> bytes:
        pt = self.c.decrypt(self.h, ct)
        self._mix_hash(ct)
        return pt

    def _new_e(self) -> None:
        self.e = self.e_fixed or X25519PrivateKey.generate().private_bytes_raw()
        pe = pub_bytes(self.e)
        self._mix_hash(pe)
        return pe

    def write(self, payload: bytes = b"") -> bytes:
        me = self.initiator == (self.step % 2 == 0)
        if not me:
            raise NoiseError("not my turn")
        out = b""
        if self.step == 0:  # -> e
            out += self._new_e()
        elif self.step == 1:  # <- e, ee, s, es
            out += self._new_e()
            self._mix_key(_dh(self.e, self.re))
            out += self._enc(pub_bytes(self.s))
            self._mix_key(_dh(self.s, self.re))
        elif self.step == 2:  # -> s, se
            out += self._enc(pub_bytes(self.s))
            self._mix_key(_dh(self.s, self.re))
        else:
            raise NoiseError("handshake done")
        out += self._enc(payload)
        self.step += 1
        if len(out) > MAX_MSG:
            raise NoiseError("message too large")
        return out

    def read(self, msg: bytes) -> bytes:
        me = self.initiator == (self.step % 2 == 0)
        if me:
            raise NoiseError("not my turn")
        if len(msg) > MAX_MSG:
            raise NoiseError("message too large")
        try:
            if self.step == 0:  # -> e
                self.re, msg = msg[:DH_LEN], msg[DH_LEN:]
                self._mix_hash(self.re)
            elif self.step == 1:  # <- e, ee, s, es
                self.re, msg = msg[:DH_LEN], msg[DH_LEN:]
                self._mix_hash(self.re)
                self._mix_key(_dh(self.e, self.re))
                self.rs, msg = self._dec(msg[:DH_LEN + TAG]), msg[DH_LEN + TAG:]
                self._mix_key(_dh(self.e, self.rs))
            elif self.step == 2:  # -> s, se
                self.rs, msg = self._dec(msg[:DH_LEN + TAG]), msg[DH_LEN + TAG:]
                self._mix_key(_dh(self.e, self.rs))
            else:
                raise NoiseError("handshake done")
            if len(self.re or b"") != DH_LEN:
                raise NoiseError("short message")
            pt = self._dec(msg)
        except ValueError as e:  # 公钥长度不对等
            raise NoiseError(str(e)) from e
        self.step += 1
        return pt

    def split(self) -> tuple[Cipher, Cipher]:
        """返回 (发送, 接收)。"""
        if self.step != 3:
            raise NoiseError("handshake not finished")
        k1, k2 = _hkdf(self.ck, b"", 2)
        c1, c2 = Cipher(k1), Cipher(k2)
        return (c1, c2) if self.initiator else (c2, c1)


class Transport(Protocol):
    """一条承载 Noise 二进制消息的链路：直连 WS 或经中继的虚拟连接。recv 返回 None = 已断开；closed = 已关（同 aiohttp WS）。"""

    @property
    def closed(self) -> bool: ...

    async def recv(self) -> bytes | None: ...
    async def send(self, b: bytes) -> None: ...
    async def close(self, code: int = 1000) -> None: ...


class NoiseChannel:
    """握手完成后的帧通道：send_text / send_bytes / send_stream / recv → ("text", str) | ("binary", bytes) | ("stream", bytes) | None。"""

    def __init__(self, t: Transport, tx: Cipher, rx: Cipher, remote_static: bytes):
        self.t, self.tx, self.rx, self.remote_static = t, tx, rx, remote_static
        self._buf = bytearray()
        self.text_chunk_size = CHUNK  # JSON 文本帧发送块大小；binary / stream 始终按协议 CHUNK
        self._lock = asyncio.Lock()  # 加密（nonce 递增）和发出必须同序：JSON 帧和多条 HTTP 流会并发发

    @property
    def closed(self) -> bool:
        return bool(getattr(self.t, "closed", False))

    async def _write_blocks(self, blocks: list[bytes]) -> None:
        """加密并发出一帧的所有块：发送的唯一入口。
        encrypt 会把 nonce +1，之后的 send 可能要排队（中继共享一把锁）；排队时调用方被取消（客户端 RESET、idle_timeout、流结束），
        密文没写出、nonce 已烧，对端之后每块都解密失败。所以整段放进独立 task 并 shield：调用方被取消时这一帧照样发完，再把取消抛给调用方。"""

        async def write() -> None:
            async with self._lock:  # 一帧的各块连着发，中间不插别的
                for block in blocks:
                    await self.t.send(self.tx.encrypt(b"", block))

        task = asyncio.ensure_future(write())
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            task.add_done_callback(lambda t: t.cancelled() or t.exception())  # 后台发完时的异常已无人等，取走免得报 never retrieved
            raise

    async def _send(self, data: bytes, binary: bool) -> None:
        if len(data) > MAX_FRAME:
            raise NoiseError("frame too large")
        step = CHUNK if binary else self.text_chunk_size
        blocks = []
        for i in range(0, max(len(data), 1), step):
            flag = (FLAG_FINAL if i + step >= len(data) else 0) | (FLAG_BINARY if binary else 0)
            blocks.append(bytes([flag]) + data[i:i + step])
        await self._write_blocks(blocks)

    async def send_text(self, s: str) -> None:
        await self._send(s.encode("utf-8"), False)

    async def send_bytes(self, b: bytes) -> None:
        await self._send(b, True)

    async def send_stream(self, frame: bytes) -> None:
        """一条 HTTP 流帧（≤ CHUNK 字节），单独成块，和 JSON 帧可以交错。"""
        if len(frame) > CHUNK:
            raise NoiseError("stream frame too large")
        await self._write_blocks([bytes([FLAG_FINAL | FLAG_STREAM]) + frame])

    async def recv(self) -> tuple[str, str | bytes] | None:
        while True:
            ct = await self.t.recv()
            if ct is None:
                return None
            pt = self.rx.decrypt(b"", ct)
            if not pt:
                raise NoiseError("empty block")
            flag, body = pt[0], pt[1:]
            if flag & FLAG_STREAM:  # HTTP 流帧不进 JSON 帧的拼接缓冲
                return ("stream", body)
            self._buf += body
            if len(self._buf) > MAX_FRAME:
                raise NoiseError("frame too large")
            if flag & FLAG_FINAL:
                data, self._buf = bytes(self._buf), bytearray()
                return ("binary", data) if flag & FLAG_BINARY else ("text", data.decode("utf-8"))

    async def close(self, code: int = 1000) -> None:
        await self.t.close(code)


async def server_accept(t: Transport, s: bytes, info: dict, timeout_recv: Callable[[Awaitable], Awaitable]) -> tuple[NoiseChannel, dict]:
    """响应方握手：读 msg1 → 写 msg2（带 info）→ 读 msg3（客户端 hello JSON）。timeout_recv 给每次 recv 套超时。"""
    hs = Handshake(initiator=False, s=s)
    m1 = await timeout_recv(t.recv())
    if m1 is None:
        raise NoiseError("closed")
    hs.read(m1)
    await t.send(hs.write(json.dumps(info).encode()))
    m3 = await timeout_recv(t.recv())
    if m3 is None:
        raise NoiseError("closed")
    try:
        hello = json.loads(hs.read(m3) or b"{}")
    except json.JSONDecodeError as e:
        raise NoiseError("bad hello") from e
    tx, rx = hs.split()
    return NoiseChannel(t, tx, rx, hs.rs or b""), hello if isinstance(hello, dict) else {}
