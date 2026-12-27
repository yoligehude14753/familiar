# 网关接入：voice.* 方法、/v1/ws 二进制上行帧、连接关闭清理。协议见 proto/CONTRACT.md「语音」。
# 注册点：rpc.DOMAINS 调 routes(app)；Gateway.h_ws 收到二进制帧调 on_binary(conn, data)，连接断开调 on_close(conn)。
# 下行是 JSON 帧 voice.transcript / voice.error（由 stream_asr 直接发）。
from __future__ import annotations

import struct
from typing import TYPE_CHECKING

from ..base.rpc_base import Route
from .service import get_voice
from .stream_asr import Busy, VoiceUnavailable

if TYPE_CHECKING:
    from ..entry.gateway_conn import Conn

BIN_KIND_PCM = 0x56  # 'V'：二进制上行帧 = 0x56 | stream_no(4B 大端 uint32) | s16le PCM
BIN_HEADER = 5


def on_binary(conn: "Conn", data: bytes) -> str | None:
    """处理一帧二进制上行；返回错误码（None = 成功）：帧不对、PCM 字节数不是偶数、没有这个 stream_no 都是 bad_frame。同步执行，保证分块顺序。"""
    if len(data) < BIN_HEADER or data[0] != BIN_KIND_PCM:
        return "bad_frame"
    (stream_no,) = struct.unpack(">I", data[1:BIN_HEADER])
    pcm = data[BIN_HEADER:]
    if len(pcm) % 2:
        return "bad_frame"
    try:
        ok = get_voice(conn.gw.app).feed_stream(conn, stream_no, pcm)
    except ValueError:
        return "bad_frame"
    return None if ok else "bad_frame"


async def on_close(conn: "Conn") -> None:
    svc = getattr(conn.gw.app, "_voice", None)
    if svc:
        await svc.close_owner(conn)


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError, need

    svc = lambda: get_voice(app)  # noqa: E731

    def guard(fn):
        async def wrapped(p: dict, conn):
            try:
                return await fn(p, conn)
            except VoiceUnavailable as e:
                # 码直传：finish 在 idle 超时 / 识别出错后回 idle_timeout / engine_failed，不再一律压成 not_available
                raise RpcError(e.code, **({"model": e.model} if getattr(e, "model", None) else {})) from e

        return wrapped

    def need_conn(conn) -> None:
        if conn is None:
            raise RpcError("bad_request")

    async def dictation_start(p: dict, conn) -> dict:
        """服务器流式识别（hello_ok.voice.server）：边收边推 voice.transcript partial；路数满了 busy，不可用 not_available（没模型时带 model 状态）。"""
        need_conn(conn)
        try:
            d = svc().open_dictation(conn, svc().rate(p.get("sample_rate_hz")), p.get("language"))
        except Busy as e:
            raise RpcError("busy") from e
        return {"dictation_id": d.id, "stream_no": d.stream_no, "sample_rate_hz": d.sample_rate_hz}

    async def dictation_finish(p: dict, conn) -> dict:
        need(p, "dictation_id")
        return await svc().finish_dictation(p["dictation_id"], conn)

    async def dictation_cancel(p: dict, conn) -> dict:
        need(p, "dictation_id")
        await svc().cancel_dictation(p["dictation_id"], conn)
        return {}

    async def model_download(p: dict, conn) -> dict:
        """用户在端上同意下载服务器识别模型（新装首次听写前问过）：记下同意并开始下；返回当前模型状态。"""
        need_conn(conn)
        stager = getattr(app, "_asr_stager", None)
        if stager is None:
            raise RpcError("not_available")
        return {"model": stager.consent()}

    return [
        Route("voice.model.download", model_download, owner="U24-voice-esp32", kind="write"),
        Route("voice.dictation.start", guard(dictation_start), owner="U24-voice-esp32", kind="write"),
        Route("voice.dictation.finish", guard(dictation_finish), owner="U24-voice-esp32", kind="write"),
        Route("voice.dictation.cancel", guard(dictation_cancel), owner="U24-voice-esp32", kind="write")]
