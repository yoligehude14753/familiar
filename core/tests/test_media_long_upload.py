# 长录音不再只转前 5 分钟（CORE-015 / 091 / 023）：聊天附件 / 上传的录音按 max_seconds 一段一段解、一段一段转到底，
# 转写超 upload_text_chars 才截并写明「后面还有 N 字没放进来」；没有 ffmpeg 时 .wav 用标准库兜底，其它格式把
# 「缺解码器 + 怎么装」写进这条录音的状态，而不是只留一个安静的 no_decoder。
# 假识别引擎、假解码器，不调真模型、不需要 ffmpeg；wav 兜底那几条写的是真 wav 文件。
from __future__ import annotations

import wave
from array import array
from pathlib import Path

import pytest

from pam.ingest import media_text, recognition
from test_gateway import client, login  # noqa: F401  （client 是夹具）
from test_media_recognition import kicked, upload_one
from test_media_text import asr, over  # noqa: F401  （asr 是夹具）
from test_voice_server import RATE

AUDIO = b"not-really-m4a-" * 64


def tone(seconds: float, level: int = 3000) -> bytes:
    """一段 16 kHz 单声道 PCM：假引擎每 0.1 秒认出一个「喵」，所以秒数就是这条音频的字数 / 10。"""
    n = int(RATE * seconds)
    return array("h", ([level, -level] * (n // 2)) + [level] * (n % 2)).tobytes()


def fake_chunks(monkeypatch, total_s: float, calls: list | None = None) -> None:
    """按 start_s 一段一段给出 16 kHz PCM 的假解码器（全长 total_s）：只造被请求的那一段，不真解文件。
    calls 记下每次被问的起点，用来验证「一段一段接着解」而不是反复解开头。"""
    async def decode(path, seconds, start_s=0.0):
        if calls is not None:
            calls.append(start_s)
        take = max(0.0, min(seconds, total_s - start_s))
        return (tone(take) if take > 0 else b""), total_s

    monkeypatch.setattr(media_text, "decode_pcm", decode)


def samples_of(pcm: bytes) -> array:
    out = array("h")
    out.frombytes(pcm)
    return out


def write_wav(path: Path, frames: list[tuple[int, ...]], rate: int, width: int = 2) -> Path:
    """把逐帧样本写成一个真 wav（标准库 wave 写、标准库 wave 读回来验），8 位按波形要求的无符号写。"""
    with wave.open(str(path), "wb") as w:
        w.setnchannels(len(frames[0]))
        w.setsampwidth(width)
        w.setframerate(rate)
        if width == 1:
            w.writeframes(bytes((v + 128) & 0xFF for frame in frames for v in frame))
        else:
            w.writeframes(array("h", [v for frame in frames for v in frame]).tobytes())
    return path


# ---------- 12 分钟的上传音频：转到底，不再砍在 5 分钟 / 4000 字 ----------
async def test_twelve_minute_upload_is_transcribed_to_the_end(client, app, asr, monkeypatch):  # noqa: F811
    """用户现场：一段 12 分钟的会议录音投进聊天，以前只转前 5 分钟（max_seconds）就在 4000 字处静默截断。
    现在按 max_seconds 分段转到底：covered_s > 600、正文 4000 字以上照旧全留着。"""
    over("ingest", "[media_text]\nmax_seconds = 120\n")
    calls: list[float] = []
    fake_chunks(monkeypatch, total_s=720, calls=calls)
    file_id = await upload_one(client, app, "年会.m4a", AUDIO)
    await kicked(app)
    result = recognition.result_for(app, recognition.UPLOAD, file_id)
    assert result["status"] == recognition.DONE and result["error"] is None
    assert result["covered_s"] == 720 and result["total_s"] == 720  # 以前这里是 120 / 720
    assert calls == [0.0, 120.0, 240.0, 360.0, 480.0, 600.0]  # 一段一段接着解，不反复解开头
    text = result["text"]
    # 每秒 10 个字：7200 字一句不少地拼在一起（六段各带一个句号），没有静默截断、没有重复段
    assert text.count("喵") == 7200 and text.count("。") == 6 and len(text) > 4000
    assert "没放进来" not in text


async def test_long_transcript_is_cut_only_at_the_upload_cap_and_says_how_much_is_left(client, app, asr, monkeypatch):  # noqa: F811
    """超过 upload_text_chars 才截，并在末尾写明还剩多少字：模型才不会把「只放进来这些」当成「就说了这些」。"""
    over("ingest", "[media_text]\nmax_seconds = 120\nupload_text_chars = 500\n")
    fake_chunks(monkeypatch, total_s=720)
    file_id = await upload_one(client, app, "全天会议.m4a", AUDIO)
    await kicked(app)
    result = recognition.result_for(app, recognition.UPLOAD, file_id)
    assert result["covered_s"] == 720  # 截的是正文，不是转写范围
    assert result["text"].startswith("喵" * 500)
    assert result["text"].endswith(f"（后面还有 {7206 - 500} 字没放进来）")


async def test_video_still_transcribes_only_the_first_segment(client, app, asr, monkeypatch):  # noqa: F811
    """视频保持只转开头一段：整段解码会把 CPU 占满，画面帧本来也只取开头。"""
    over("ingest", "[media_text]\nmax_seconds = 60\n")
    calls: list[float] = []
    fake_chunks(monkeypatch, total_s=720, calls=calls)
    file_id = await upload_one(client, app, "年会录像.mp4", AUDIO)
    await kicked(app)
    result = recognition.result_for(app, recognition.UPLOAD, file_id)
    assert calls == [0.0] and result["covered_s"] == 60 and result["total_s"] == 720


async def test_upload_cap_stops_a_runaway_file(client, app, asr, monkeypatch):  # noqa: F811
    """加总上限（upload_max_seconds）防 OOM：40 小时的录音也只转前 4 小时，剩下的记成没转。"""
    over("ingest", "[media_text]\nmax_seconds = 120\nupload_max_seconds = 240\n")
    calls: list[float] = []
    fake_chunks(monkeypatch, total_s=144_000, calls=calls)
    file_id = await upload_one(client, app, "永不停.m4a", AUDIO)
    await kicked(app)
    result = recognition.result_for(app, recognition.UPLOAD, file_id)
    assert calls == [0.0, 120.0] and result["covered_s"] == 240 and result["total_s"] == 144_000


# ---------- 没有 ffmpeg：.wav 纯 Python 兜底，别的格式说清怎么装 ----------
async def test_wav_is_decoded_without_ffmpeg(tmp_path, monkeypatch):
    """没装 ffmpeg 时 .wav 用标准库 wave 兜底：立体声 8 kHz 取平均、重采样到 16 kHz；按 start_s 只读那一段。"""
    monkeypatch.setattr(media_text, "ffmpeg_path", lambda: None)
    frames = [(((3000 if i < 8000 else 1000) if i % 2 == 0 else -(3000 if i < 8000 else 1000)),) * 2 for i in range(16_000)]
    path = write_wav(tmp_path / "录音.wav", frames, rate=8000)
    pcm, total = await media_text.decode_pcm(path, 1.0)
    assert total == 2.0 and len(pcm) == RATE * 2  # 1 秒 16 kHz 16 位单声道
    assert max(samples_of(pcm)) == 3000 and min(samples_of(pcm)) == -3000  # 两路一样 → 平均后幅度不变
    later, total = await media_text.decode_pcm(path, 1.0, start_s=1.0)  # 第二秒：只读那一段，不从头解
    assert total == 2.0 and max(samples_of(later)) == 1000


async def test_wav_8bit_mono_is_converted_to_16bit(tmp_path, monkeypatch):
    """非 16 位也要能解：8 位 wav 是无符号（128 是零点），手写换算成 16 位有符号（标准库优先，不引第三方）。"""
    monkeypatch.setattr(media_text, "ffmpeg_path", lambda: None)
    frames = [(117,)] * 16_000  # 16 kHz 单声道 1 秒；写进 wav 是 245
    path = write_wav(tmp_path / "旧录音.wav", frames, rate=RATE, width=1)
    pcm, total = await media_text.decode_pcm(path, 5.0)  # 时长上限比文件长：读到头就停
    assert total == 1.0 and len(pcm) == 16_000 * 2
    assert max(samples_of(pcm)) == (245 - 128) << 8 == 29952


async def test_missing_ffmpeg_keeps_the_recording_with_a_install_hint(client, app, asr, monkeypatch):  # noqa: F811
    """别的格式又没有 ffmpeg：不再只留一个安静的 no_decoder —— 状态里写清缺什么、怎么装，行还排在队列里。"""
    monkeypatch.setattr(media_text, "ffmpeg_path", lambda: None)
    with pytest.raises(FileNotFoundError) as boom:
        await media_text.decode_pcm(Path("/nonexistent/会议.m4a"), 300)
    assert "brew install ffmpeg" in str(boom.value) and "winget install Gyan.FFmpeg" in str(boom.value) \
        and "apt install ffmpeg" in str(boom.value)
    file_id = await upload_one(client, app, "会议.m4a", AUDIO)
    await kicked(app)
    result = recognition.result_for(app, recognition.UPLOAD, file_id)
    assert result["status"] == recognition.QUEUED and result["text"] == ""  # 没转成，但没丢：装好 ffmpeg 会自己接着转
    assert result["error"].startswith("no_decoder:") and "brew install ffmpeg" in result["error"]
    note = recognition.note(result, "zh")
    assert "ffmpeg" in note and "正在识别" not in note  # 给模型的话也不能说「正在识别」等一个不会来的结果


def test_clip_text_only_notes_what_it_dropped():
    """截断只在真超上限时发生，并且把剩下的字数写出来；没超就一个字都不动。"""
    assert media_text.clip_text("  短转写  ", 100) == "短转写"
    assert media_text.clip_text("喵" * 120, 100) == "喵" * 100 + "\n（后面还有 20 字没放进来）"
    assert media_text.clip_text("", 100) == ""
