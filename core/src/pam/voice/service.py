# 语音服务：流式听写。传输无关于识别引擎：音频经 0x56 二进制帧进来，识别在 Core 的 stream_asr 上边收边解码，结果以 voice.transcript 帧推回。
# 用法：svc = get_voice(app)；d = svc.open_dictation(conn, 16000)；svc.feed_stream(conn, d.stream_no, pcm)；await svc.finish_dictation(d.id, conn)
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any

from ..store.db import new_id
from .stream_asr import RATE, get_stream_asr

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.voice")
PRUNE_GRACE_S = 120.0  # 识别那一路收尾后，登记再留这么久


class Dictation:
    """一路流式听写：音频交给服务器流式识别（stream_asr.Session），边收边推 voice.transcript partial，不攒整段、只记字节数。"""

    def __init__(self, svc: "VoiceService", owner: Any, sample_rate_hz: int, language: str | None):
        self.id = new_id("dct")
        self.stream_no = svc.next_stream()
        self.owner, self.sample_rate_hz, self.language = owner, sample_rate_hz, language
        self.size = 0
        self.stream: Any = None
        self.closed_at: float | None = None  # 第一次发现识别那一路已收尾的时刻（prune 用）

    def feed(self, pcm: bytes) -> None:
        self.size += len(pcm)
        self.stream.push(pcm)


class VoiceService:
    def __init__(self, app: "App"):
        self.app = app
        self.dictations: dict[str, Dictation] = {}
        self._stream = 0

    # ---------- 工具 ----------
    def next_stream(self) -> int:
        self._stream = self._stream % 0xFFFFFFFF + 1
        return self._stream

    def rate(self, v: Any) -> int:
        r = int(v or RATE)
        if not 8000 <= r <= 48000:
            raise ValueError("sample_rate_hz 取 8000–48000")
        return r

    def server_status(self) -> dict:
        """hello_ok.voice.server：服务器流式识别可不可用（stream_asr.StreamASR.status）。"""
        return get_stream_asr(self.app).status()

    # ---------- 听写 ----------
    def open_dictation(self, owner: Any, sample_rate_hz: int, language: str | None = None) -> Dictation:
        """服务器流式识别：不可用抛 VoiceUnavailable(原因)，路数满了抛 stream_asr.Busy。"""
        self.prune()
        d = Dictation(self, owner, sample_rate_hz, language)
        d.stream = get_stream_asr(self.app).open(d.id, sample_rate_hz, owner.send, owner=f"conn:{id(owner):x}")
        self.dictations[d.id] = d
        return d

    def prune(self) -> None:
        """识别那一路自己收尾了（端上断了没 finish / cancel，空闲超时释放了路数）：这里的登记一并清掉，不然连着不断的连接每漏一次就多留一条。"""
        t = time.monotonic()
        for k, d in list(self.dictations.items()):
            if not getattr(d.stream, "closed", False):
                continue
            if d.closed_at is None:
                d.closed_at = t  # 留一小会儿：端上晚一点才 finish 的，还能收到「空闲超时」而不是「没有这个听写」
            if t - d.closed_at > PRUNE_GRACE_S:
                self.dictations.pop(k, None)

    async def cancel_dictation(self, dictation_id: str, owner: Any) -> None:
        d = self.dictation(dictation_id, owner)
        del self.dictations[d.id]
        await d.stream.cancel()

    def dictation(self, dictation_id: str, owner: Any) -> Dictation:
        d = self.dictations.get(dictation_id)
        if not d or d.owner is not owner:
            raise KeyError(f"没有听写 {dictation_id}")
        return d

    async def finish_dictation(self, dictation_id: str, owner: Any) -> dict:
        d = self.dictation(dictation_id, owner)
        del self.dictations[d.id]
        text = await d.stream.finish()
        return {"dictation_id": d.id, "text": text, "duration_ms": d.size * 1000 // (2 * d.sample_rate_hz), "backend": "server"}

    # ---------- 二进制上行与清理 ----------
    def feed_stream(self, owner: Any, stream_no: int, pcm: bytes) -> bool:
        for d in self.dictations.values():
            if d.stream_no == stream_no and d.owner is owner:
                d.feed(pcm)
                return True
        return False

    async def close_owner(self, owner: Any) -> None:
        popped = [self.dictations.pop(k) for k in [k for k, d in self.dictations.items() if d.owner is owner]]
        for d in popped:
            d.stream.close()
        for d in popped:
            await d.stream.cancel()


def get_voice(app: "App") -> VoiceService:
    svc = getattr(app, "_voice", None)
    if svc is None:
        svc = app._voice = VoiceService(app)
    return svc
