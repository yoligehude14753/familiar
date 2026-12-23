# 录音和视频转成文字（docs/design/media-text.md）里只属于声音的那几件事；排队、优先级、结果存哪都在 recognition.py（媒体识别的唯一入口）。
#   · 设备采集（save）：设备闲时把一段文件解成 16 kHz 单声道 PCM（只取开头 max_seconds 秒）连同说明 POST /v1/ingest/media；
#     这里落到原始仓 raw/<源>/<名字>.pcm，按内容 sha256 交给 recognition 排闲时识别。识别完由 recognition.deliver 用 compose 写成一条观察（kind audio / video），
#     「不再记的话题」、密码脱敏、读取开关照旧在 put_observations 把关；音频随即删掉。没有声音的（录屏只有画面上的字）不用识别，收下就写观察。
#   · 新的才算新发生：设备说这是新出现的文件（fresh），观察的发生时间记成转完的这一刻；存量补读的记文件自己的时间，不触发主动。
#   · 聊天附件的录音 / 视频由 recognition 调 decode_pcm 解码（有 ffmpeg 用 ffmpeg，没 ffmpeg 时 .wav 用标准库 wave 兜底），
#     再一段一段（每段 max_seconds 秒）用 transcribe 转到底——两小时的会不再只转开头 5 分钟。
# 关：设置 › 数据源「录音和视频转成文字」（kv media_text.on，默认开）关了不收、排着的删掉；总开关 features.media_text 关了不收、不转。
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import shutil
import sys
import time
import wave
from array import array
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from ..base import design, disk
from ..conf import switches
from ..guard import subproc
from ..jobs import bg as jobs_bg
from . import recognition

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.ingest.media_text")
KV_ON = "media_text.on"
FEATURE = "media_text"
KINDS = ("audio", "video")
RATE = 16000
NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
EMPTY_SHA = hashlib.sha256(b"").hexdigest()  # 没有声音的那一段（bytes=0）的 sha256
META_MAX = 64 * 1024
FRAMES_MAX = 2000
NO_SPEECH = "没听出说话的内容。"  # 转出来是空的（has_content 认它）
DECODE_TIMEOUT_S = 180
# 缺解码器时给用户看的一句话：录音在状态里只留一个「no_decoder」没法让人知道该装什么，把命令写进去
NO_DECODER = ("缺解码器 ffmpeg：装好后这条会自己接着转（macOS：brew install ffmpeg；"
              "Windows：winget install Gyan.FFmpeg；Linux：apt install ffmpeg）")
AUDIO_EXT = {".m4a", ".mp3", ".wav", ".aac", ".flac", ".ogg", ".oga", ".opus", ".amr", ".wma", ".aiff", ".aif", ".caf", ".3gpp"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".3gp", ".flv", ".wmv", ".mpeg", ".mpg"}


def pol(key: str, default: Any) -> Any:
    return design.policy("ingest").get(f"media_text.{key}", default)


def on(app: "App") -> bool:
    v = app.db.kv_get(KV_ON)
    if v:  # 用户选过的原样算
        return v != "0"
    return bool(getattr(app.cfg, "media_text_default", True))  # 没选过：新装关（config.toml [sources] media_text_default），旧配置开


def set_on(app: "App", value: bool) -> None:
    app.db.kv_set(KV_ON, "1" if value else "0")
    if not value:
        recognition.drop_queued(app, KINDS)


def max_bytes() -> int:
    return int(float(pol("max_seconds", 300)) * RATE * 2)


def origin_parts() -> bool:
    """原件 + 分段（默认开）：收 meta.origin / meta.part、写 media_origins + media_parts、status 多一列 origins。
    显式配成 false 时行为与没有这两个字段时完全一样（同一输入，落盘名、meta、观察正文逐字节相同），供旧端 / 回滚用。"""
    return bool(pol("origin_parts", True))


def capture_settings(app: "App") -> dict:
    """设备采集只需要开关和切片参数，不统计排队任务或原件。"""
    return {"on": on(app), "max_seconds": int(pol("max_seconds", 300)), "frames": int(pol("frames", 3)), "backfill": bool(pol("backfill", True))}


def status(app: "App") -> dict:
    """sources.list 的 media_text：on = 用户开关；设备按 max_seconds 截、按 frames 取画面、backfill 决定补不补存量；
    pending = 排着没识别的录音视频条数；failed = 其中识别失败过、还会再试的条数；
    blocked = 识别整体跑不了的原因码（no_model / no_engine / engine_failed / off，没有回空串）：排着不等于正在转（D25）。"""
    out = {**capture_settings(app), **recognition.counts(app, KINDS)}
    if origin_parts():  # 原件：一份录音 / 视频分了几段、到了几段、还缺哪几段（旧端 / 关着时没有这个键，读的人忽略即可）
        out["origins"] = recognition.origins(app.db)
    return out


# ---------- 设备采集 ----------
def save(app: "App", source: str, name: str, meta: dict, pcm: bytes, device_id: str | None = None) -> None:
    """收一段设备音频交给识别。源没登记抛 KeyError；读取 / 开关关着抛 PermissionError；名字、kind 不对抛 ValueError("name" / "kind")；音频超长抛 ValueError("too_large")。"""
    ing = app.ingest
    if not NAME_RE.match(name or ""):
        raise ValueError("name")
    if meta.get("kind") not in KINDS:
        raise ValueError("kind")
    src = ing._need(source)
    if not ing.on() or not src["read_enabled"] or not ing.device_on(source, device_id) or not on(app) or not switches.on(FEATURE):
        raise PermissionError(source)
    if len(pcm) > max_bytes() + RATE * 2:
        raise ValueError("too_large")
    if why := disk.low(app, "bulk_ingest"):
        raise disk.NoSpace("upload", why)
    job = {k: meta.get(k) for k in ("kind", "name", "observed_at", "duration_ms", "fresh", "frames_text", "added_at", "modified_at", "mime", "size")}  # 后四个是文件原始信息（旧端不带）
    if origin_parts():  # 新端多带的两块：原件（id / 内容版本 / 全长）和这是第几段。关着时一个字节都不加，meta 与旧端逐字节相同
        for k in ("origin", "part"):
            if meta.get(k) is not None:
                job[k] = meta.get(k)
    job.update(id=name, source=source)
    if not pcm:
        item = {"kind": job["kind"], "text": compose(app, job, None),
                "observed_at": time.time() if job.get("fresh") else (float(job["observed_at"]) / 1000 if job.get("observed_at") else None),
                "dedup_key": dedup_key_of(job, name), "file": file_of(job)}
        ing.put_observations(source, [item], device_id=device_id)
        # 这段没有声音（不用识别）：直接记成转完，bytes=0，覆盖按它声明的区间算
        recognition.record_part(app, source=source, device_id=device_id, meta=job, sha256=EMPTY_SHA, nbytes=0, status=recognition.DONE)
        return
    stem = _part_stem(name, job)
    target = ing.raw_dir(source) / f"{stem}.pcm"
    tmp = target.with_name(f".{stem}.part")
    tmp.write_bytes(pcm)
    tmp.replace(target)
    ref = f"raw:{source}/{stem}.pcm"
    sha = hashlib.sha256(pcm).hexdigest()
    recognition.record_part(app, source=source, device_id=device_id, meta=job, sha256=sha, nbytes=len(pcm))
    recognition.submit(app, owner=recognition.DEVICE, ref_id=ref, sha256=sha, kind=job["kind"], path=ref,
                       urgent=False, device_id=device_id, meta=job)


def dedup_key_of(job: dict, name: str | None = None) -> str:
    """观察去重键（进 content_hash）：带 meta.origin + meta.part 的按「原件 id + 段号」，同一段重投撞同一个键写 0 行，
    不同段各留一条（不拼段号的话三段会合成一条，后面两段的转写白做）；旧端照旧 kind:名字。"""
    part, origin = job.get("part"), job.get("origin")
    no = int(float(part.get("no") or 0)) if isinstance(part, dict) else 0
    if no > 0 and isinstance(origin, dict) and origin.get("id"):
        return f"{job.get('kind')}:{origin['id']}#{no}"
    return f"{job.get('kind')}:{name if name is not None else (job.get('id') or job.get('name'))}"


def _part_stem(name: str, job: dict) -> str:
    """原始仓里的落盘名：带 meta.part 的写成 <名字>.p0003.pcm，同名不同段不再互相覆盖（旧端照旧 <名字>.pcm）。
    不带 part 时逐字节与旧行为相同；带了就得分开，否则后一段会把前一段的文件换掉，
    media_refs 又是按 ref_id=(owner, raw:<源>/<名字>.pcm) 做主键——两段争一个格，先到的那段被整行换掉。"""
    part = job.get("part")
    no = int(float(part.get("no") or 0)) if isinstance(part, dict) else 0
    return f"{name}.p{no:04d}" if no > 0 else name


def file_of(job: dict) -> dict:
    """设备的文件属性。Android 的 observed_at 取 DATE_TAKEN 或 DATE_ADDED，无法据此确定内容里的事件时间。"""
    return {"created_at": job.get("observed_at"), "added_at": job.get("added_at"), "modified_at": job.get("modified_at"),
            "size_bytes": job.get("size"), "mime": job.get("mime"), "duration_ms": job.get("duration_ms")}


# ---------- 让路 ----------
def dictating(app: "App") -> str | None:
    """有人在用语音输入：识别模型同一把锁，谁都让。"""
    from ..voice.stream_asr import get_stream_asr

    return "dictation" if get_stream_asr(app).sessions else None


def busy(app: "App") -> str | None:
    """闲时的识别现在能不能做：有人在用语音输入、或有人在等的事（第 1–5 档，memory_guard.busy_ahead）就不做。
    只有朋友算力那条（share_only）不挡：转写用的是 Core 自己的 CPU，不用模型服务。"""
    from ..mem.memory_guard import busy_ahead

    if why := dictating(app):
        return why
    why = busy_ahead(app)
    return None if why == "share_only" else why


def _when(app: "App", at: float | None) -> str:
    if not at:
        return ""
    from ..guard.safety import user_tz

    return datetime.fromtimestamp(at, user_tz(app)).strftime("%Y-%m-%d %H:%M")


def _dur(ms: Any) -> str:
    try:
        s = int(float(ms) / 1000)
    except (TypeError, ValueError):
        return ""
    return f"{s // 60} 分 {s % 60} 秒" if s >= 60 else f"{s} 秒" if s > 0 else ""


def compose(app: "App", job: dict, said: str | None, why_not: str = "") -> str:
    """观察正文：一行说明（什么、名字、时间、时长、原件第几段、只转了开头多少）+ 说的话 + 画面上的字。
    主动发现只看正文开头一小段，所以说的话紧跟在说明后面。"""
    video = job.get("kind") == "video"
    at = job.get("observed_at")
    bits = [f"{'视频' if video else '录音'}「{str(job.get('name') or '')[:80]}」"]
    if w := _when(app, float(at) / 1000 if at else None):
        bits.append(f"设备文件时间 {w}")
    if d := _dur(job.get("duration_ms")):
        bits.append(f"时长 {d}")
    part_no = int(job.get("part_no") or 0)
    if part_no:  # 原件的一段：原文时长是整份原件的，这一段只是其中一片
        bits.append(f"第 {part_no}/{int(job.get('part_total') or 0)} 段")
    span = float(job.get("part_span_s") or 0) if part_no else float(job.get("duration_ms") or 0) / 1000
    if said is not None and job.get("audio_s") and span > float(job["audio_s"]) + 1:
        bits.append(f"{'这一段' if part_no else ''}只转了开头 {_dur(float(job['audio_s']) * 1000)}")
    out = ["，".join(bits) + "。"]
    if said:
        out.append(("里面说的：" if video else "说的话：") + said.strip()[: int(pol("text_chars", 4000))])
    elif said is not None:
        out.append(NO_SPEECH)
    elif why_not:
        out.append(f"（没转成文字：{NOT_TRANSCRIBED.get(why_not, NOT_TRANSCRIBED['engine_failed'])}）")
    if video and (f := str(job.get("frames_text") or "").strip()):
        out.append("画面里的字：" + re.sub(r"\s+", " ", f)[:FRAMES_MAX])
    return "\n".join(out)


def clip_text(said: str, limit: int) -> str:
    """转写最多留 limit 字；超了就在末尾写明还剩多少字。静默砍掉的那条长录音，模型只会当成「就说了这些」，
    用户永远不知道后面还有——把剩下的字数写进正文，模型才会主动说「后面还有 N 字没放进来」。"""
    text = (said or "").strip()
    if limit <= 0 or len(text) <= limit:
        return text
    return f"{text[:limit]}\n（后面还有 {len(text) - limit} 字没放进来）"


# 识别不可用的原因码 → 写进采集文字里给模型看的话（不是界面文案；stream_asr 只给码）
NOT_TRANSCRIBED = {"off": "服务器识别已关闭", "no_engine": "服务器还没装上识别组件", "no_model": "服务器还没有识别模型",
                   "engine_failed": "服务器识别模型加载失败"}
CONTENT_HEADS = ("说的话：", "里面说的：", "画面里的字：")


def has_content(text: str) -> bool:
    """compose 写出的这条观察有没有实际内容：说的话、画面上的字至少有一样不是空的。
    只有说明行（名字、时间、时长）、「没听出说话的内容」、「没转成文字」的（比如没声音的录屏）算没有：主动发现在判断前就拦下，不出卡。"""
    for line in str(text or "").splitlines()[1:]:
        for h in CONTENT_HEADS:
            if line.startswith(h) and line[len(h):].strip():
                return True
    return False


async def transcribe(app: "App", asr: Any, pcm: bytes, stop: Callable[[], Any]) -> str:
    """把一段 16 kHz PCM 一小段一小段喂给识别模型；每段前调一次 stop()：它返回原因或抛 recognition.Stop 时这一条停下（留在队列里）。"""
    from ..voice.stream_asr import floats

    chunk = int(float(pol("chunk_s", 1.0)) * RATE) * 2
    eng = await asr.engine()
    st = await asr.call(eng.new_stream)
    started = time.perf_counter()
    for i in range(0, len(pcm), chunk):
        if why := stop():
            raise recognition.Stop(why)
        await asr.call(eng.accept, st, RATE, floats(pcm[i:i + chunk]))
    said = await asr.call(eng.finish, st)
    log.info("录音 / 视频转写一条：音频 %.0f 秒，用时 %.1f 秒，%d 字", len(pcm) / (RATE * 2), time.perf_counter() - started, len(said))
    return said


def media_kind(name: str, mime: str) -> str | None:
    """文件是不是录音 / 视频：先看 mime 大类，系统表不认的后缀再按扩展名。"""
    mime = (mime or "").lower()
    if mime.startswith("audio/"):
        return "audio"
    if mime.startswith("video/"):
        return "video"
    ext = Path(name or "").suffix.lower()
    return "audio" if ext in AUDIO_EXT else "video" if ext in VIDEO_EXT else None


class DecodeError(Exception):
    pass


def ffmpeg_path() -> str | None:
    return shutil.which("ffmpeg")


_DURATION = re.compile(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)")


async def decode_pcm(path: Path, seconds: float, start_s: float = 0.0) -> tuple[bytes, float | None]:
    """把录音 / 视频的声音解成 16 kHz 单声道 16 位小端 PCM：从 start_s 秒起只取 seconds 秒，
    同时报出全长（秒，读不到为 None）。不传 start_s 就是从 0 开始，等于只取开头一段。
    分段读是为了让一条很长的录音一段一段转到底（recognition 每段调一次），而不是只转开头 max_seconds 秒：
    传了 start_s 时 ffmpeg 的 -ss 放在 -i 前面按索引跳，不从头解到那里。
    有 ffmpeg 就交给 ffmpeg（什么格式都能解）；没有 ffmpeg 时 .wav 用标准库 wave 兜底，
    别的格式抛 FileNotFoundError（说明里写清该装什么，这条录音在状态里才看得出「缺解码器 + 怎么装」）。
    没有声音轨的视频返回空音频；解不开抛 DecodeError。"""
    exe = ffmpeg_path()
    if not exe:
        if Path(path).suffix.lower() == ".wav":
            # 解 wav 是 CPU 活，别占住事件循环：走登记线程（kind=media_prep，和 recognition/images 读设备音频同一类执行资源），
            # 不占默认线程池（asyncio.to_thread 的处数是只减不增的棘轮）。
            return await jobs_bg.current().thread(_decode_wav, Path(path), seconds, start_s,
                                                 kind="media_prep", name="media.decode_wav")
        raise FileNotFoundError(NO_DECODER)
    argv = [exe, "-nostdin", "-hide_banner", "-nostats", "-v", "info", "-threads", "2"]
    if start_s > 0:
        argv += ["-ss", f"{start_s:g}"]
    argv += ["-i", str(path), "-t", f"{seconds:g}",
             "-vn", "-sn", "-dn", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "pipe:1"]
    try:
        returncode, out, err, _ = await subproc.run(argv, DECODE_TIMEOUT_S, stderr=subproc.PIPE, output_cap=max_bytes())
    except asyncio.TimeoutError:
        raise DecodeError(f"ffmpeg 超过 {DECODE_TIMEOUT_S} 秒") from None
    message = err.decode("utf-8", "replace")
    found = _DURATION.search(message)
    total = int(found.group(1)) * 3600 + int(found.group(2)) * 60 + float(found.group(3)) if found else None
    if returncode != 0:
        if "does not contain any stream" in message or "Output file is empty" in message:
            return b"", total
        raise DecodeError(message.strip()[-300:] or f"ffmpeg 退出码 {returncode}")
    return out, total


def _decode_wav(path: Path, seconds: float, start_s: float = 0.0) -> tuple[bytes, float | None]:
    """没有 ffmpeg 时的 .wav 兜底（只用标准库 wave，不引第三方）：只读 [start_s, start_s + seconds) 那一段，
    多声道取平均、重采样到 16 kHz、统一成 16 位小端。两小时的 wav 不整份进内存——设备 / 附件传上来的 wav 常常很大。
    解不开抛 DecodeError；时长读不到给 None。"""
    try:
        with wave.open(str(path), "rb") as w:
            channels, width, rate, frames = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
            if channels < 1 or width < 1 or rate < 1:
                raise DecodeError("wav 头里缺声道 / 位宽 / 采样率")
            total = round(frames / rate, 3) if frames else None
            first = min(int(max(0.0, start_s) * rate), frames)
            w.setpos(first)
            data = w.readframes(max(0, int(max(0.0, seconds) * rate)))
    except (wave.Error, EOFError) as e:
        raise DecodeError(f"wav 解不开：{e}") from None
    except OSError as e:  # 文件没了 / 不是普通文件：当成解不开，不说成「缺 ffmpeg」
        raise DecodeError(f"wav 读不了：{e}") from None
    mono = _mono16(_pcm16(data, width), channels)
    if rate != RATE and mono:
        mono = _resample16(mono, rate)
    return mono.tobytes(), total


def _pcm16(data: bytes, width: int) -> array:
    """任意位宽的帧 → 16 位有符号（array('h')）：8 位是 0–255 的无符号（128 是零点），16/24/32 位是有符号小端。
    只用标准库（audioop 3.13 起没了），这里手写换算。位宽不认识抛 DecodeError。"""
    if width == 2:
        out = array("h")
        out.frombytes(data[: len(data) // 2 * 2])
        if sys.byteorder == "big":
            out.byteswap()
        return out
    if width == 1:
        return array("h", [((b - 128) << 8) for b in data])
    if width == 3:
        out = array("h")
        for i in range(0, len(data) - 2, 3):
            v = data[i] | (data[i + 1] << 8) | (data[i + 2] << 16)
            out.append((v - (1 << 24) if v & 0x800000 else v) >> 8)
        return out
    if width == 4:
        wide = array("i")
        wide.frombytes(data[: len(data) // 4 * 4])
        if sys.byteorder != "little":
            wide.byteswap()
        return array("h", [v >> 16 for v in wide])
    raise DecodeError(f"wav 位宽 {width * 8} 位不认识")


def _mono16(samples: array, channels: int) -> array:
    """多声道取平均混成单声道：识别模型只要一路声音，混音比只取第一路不容易漏掉说话的人。"""
    if channels <= 1:
        return samples
    count = len(samples) // channels
    if channels == 2:
        left, right = samples[0::2][:count], samples[1::2][:count]
        return array("h", [(a + b) // 2 for a, b in zip(left, right)])
    return array("h", [sum(samples[i * channels:(i + 1) * channels]) // channels for i in range(count)])


def _resample16(mono: array, rate: int) -> array:
    """线性插值重采样到 16 kHz：手机录音常见 8 / 22.05 / 44.1 / 48 kHz，识别模型只要 16 kHz。
    只读一段（最多 max_seconds 秒）时这点计算量可以接受，换来的是没有 ffmpeg 也能把 wav 转出来。"""
    count = int(len(mono) * RATE / rate)
    if count <= 0:
        return array("h")
    step, last = rate / RATE, len(mono) - 1
    out = array("h", bytes(2 * count))
    for i in range(count):
        pos = i * step
        j = int(pos)
        a = mono[j] if j <= last else mono[last]
        b = mono[j + 1] if j < last else a
        out[i] = int(a + (b - a) * (pos - j))
    return out
