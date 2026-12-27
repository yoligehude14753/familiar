"""服务器识别：Core 用 dist/asr/ 里给手机的同一套 sherpa-onnx 流式模型，在 CPU 上边收音频边识别（docs/design/voice-input.md「服务器识别」）。

端上走已有的分块听写：voice.dictation.start → 0x56 二进制帧（或 append）上行 PCM → Core 边解码边推
voice.transcript{id:<dictation_id>, role:"user", status:"partial", text, endpoint?} → voice.dictation.finish 回最终文字。
- 参数在 policies/voice.toml [server]，热改：enabled=false 即总开关关掉（新的不收，进行中的在下一块音频处停下并发 voice.error，模型从内存卸掉）；
  max_streams 同时识别的路数，满了回 busy，端上回本地。
- 音频只在内存里、解码完就丢，不落盘；日志不记识别出的文字（同 T-199 口径，只记字数和耗时）。
- 依赖 sherpa-onnx（pyproject）；装不上或模型不在时 status() 说明原因，hello_ok.voice.server.available=false，Core 照常起。
- 模型一次加载、所有路共用；最后一路结束 idle_unload_s 秒后卸掉。解码串行（一把锁），onnxruntime 线程数 num_threads，只用 CPU。
"""
from __future__ import annotations

import array
import asyncio
import importlib.util
import json
import logging
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Protocol

from ..base import design
from .asr_dist import DEFAULT, asr_dir, downloaded

if TYPE_CHECKING:
    from ..app import App
    from ..conf.config import Config

log = logging.getLogger("pam.voice.stream")


class VoiceUnavailable(Exception):
    """服务器识别这一路用不了；code 是回给端的错误码（契约「语音 · 错误码」），rpc 层原样转出。"""

    def __init__(self, code: str = "not_available"):
        super().__init__(code)
        self.code = code


RATE = 16000  # 模型的采样率；端上发别的采样率时引擎内部重采样
TAIL_S = 0.8  # 收尾补的静音，不然最后一个字常被吞（同 Android SherpaDictationEngine）


def conf(key: str, default: Any) -> Any:
    return design.policy("voice").get(f"server.{key}", default)


def client_policy() -> dict:
    """hello_ok.voice.client：端上自动切换用的阈值（policies/voice.toml [client]），端上读不到就用自带默认值。"""
    c = design.policy("voice").get("client", {}) or {}
    keys = ("min_avail_mem_mb", "slow_rtf", "slow_window_s", "retry_local_after_s", "model_auto_download")
    return {k: c[k] for k in keys if k in c}


class NotAvailable(VoiceUnavailable):
    """服务器识别现在用不了：只带原因码（off / no_engine / no_model / engine_failed）；model 是当前模型状态（端上据此显示进度）。"""

    def __init__(self, reason: str, model: dict | None = None):
        # 对端的码固定是 not_available（端上靠它 + model 显示下载进度）；细分原因留在 reason 里给日志和 hello_ok
        super().__init__("not_available")
        self.reason, self.model = reason, model


class Busy(Exception):
    """路数满了。"""


class Engine(Protocol):
    """一个加载好的识别器；stream 由它建，所有方法在工作线程里调（解码已串行）。"""

    def new_stream(self) -> Any: ...

    def accept(self, st: Any, sample_rate_hz: int, samples: list[float]) -> None: ...

    def text(self, st: Any) -> str: ...

    def endpoint(self, st: Any) -> bool: ...

    def finish(self, st: Any) -> str: ...


def floats(pcm: bytes) -> list[float]:
    a = array.array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    if sys.byteorder == "big":
        a.byteswap()
    return [v / 32768.0 for v in a]


class SherpaEngine:
    def __init__(self, files: dict[str, Path], kind: str, num_threads: int, silence_s: float, no_speech_s: float):
        import sherpa_onnx  # 缺依赖时由 StreamASR.status 先挡住

        common = dict(num_threads=max(1, int(num_threads)), sample_rate=RATE, feature_dim=80, enable_endpoint_detection=True,
                      rule1_min_trailing_silence=float(no_speech_s), rule2_min_trailing_silence=float(silence_s),
                      rule3_min_utterance_length=300.0, decoding_method="greedy_search", provider="cpu")
        if kind == "ctc":
            self.r = sherpa_onnx.OnlineRecognizer.from_zipformer2_ctc(tokens=str(files["tokens"]), model=str(files["model"]), **common)
        else:
            self.r = sherpa_onnx.OnlineRecognizer.from_transducer(tokens=str(files["tokens"]), encoder=str(files["encoder"]),
                                                                  decoder=str(files["decoder"]), joiner=str(files["joiner"]), **common)

    def new_stream(self) -> Any:
        return self.r.create_stream()

    def _decode(self, st: Any) -> None:
        while self.r.is_ready(st):
            self.r.decode_stream(st)

    def accept(self, st: Any, sample_rate_hz: int, samples: list[float]) -> None:
        st.accept_waveform(sample_rate_hz, samples)
        self._decode(st)

    def text(self, st: Any) -> str:
        return str(self.r.get_result(st)).strip()

    def endpoint(self, st: Any) -> bool:
        return bool(self.r.is_endpoint(st))

    def finish(self, st: Any) -> str:
        st.accept_waveform(RATE, [0.0] * int(RATE * TAIL_S))
        st.input_finished()
        self._decode(st)
        return self.text(st)


def model_files(data_dir: Path, model_id: str = DEFAULT.id) -> tuple[dict[str, Path], str, str] | None:
    """dist/asr/<id>.json 列的文件都在且大小对：返回（角色 → 路径，kind，版本）；否则 None。"""
    d = asr_dir(data_dir)
    try:
        m = json.loads((d / f"{model_id}.json").read_text(encoding="utf-8"))
        kind = m.get("kind") or "transducer"
        need = {"transducer": {"encoder", "decoder", "joiner", "tokens"}, "ctc": {"model", "tokens"}}[kind]
        files = {f["role"]: (d / f["name"], int(f["size"])) for f in m["files"] if f.get("role") in need}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if set(files) != need:
        return None
    for p, size in files.values():
        if p.parent != d or not p.is_file() or p.stat().st_size != size:
            return None
    return {k: p for k, (p, _) in files.items()}, kind, str(m.get("version") or "")


_engine_ok: bool | None = None


def probe_engine() -> bool:
    """真正导入识别库（原生库首次加载在刚解开的 .app 里可能要好几秒）。Core 启动时放到线程里调一次（gateway.serve），结果记在 _engine_ok。"""
    global _engine_ok
    try:
        import sherpa_onnx  # noqa: F401
        _engine_ok = True
    except Exception:  # noqa: BLE001  ImportError 或原生库加载失败都算没有
        _engine_ok = False
    return _engine_ok


def engine_installed() -> bool:
    """识别库装没装上（hello_ok.voice.server 每次握手都问）。在事件循环线程里不首次导入原生库：
    探过了用记下的结果；还没探完时只看库在不在（find_spec 不执行模块），第一次网页 / 手机连上来的握手不会被卡几秒。"""
    if _engine_ok is not None:
        return _engine_ok
    if "sherpa_onnx" in sys.modules:
        return True
    try:
        return importlib.util.find_spec("sherpa_onnx") is not None
    except (ImportError, ValueError):
        return False


class Session:
    """一路服务器识别：PCM 入队 → 工作协程逐块送进引擎 → 文字变了推 partial。"""

    def __init__(self, svc: "StreamASR", dictation_id: str, sample_rate_hz: int, send: Callable[[dict], Any], owner: str = ""):
        self.svc, self.id, self.rate, self.send = svc, dictation_id, sample_rate_hz, send
        self.q: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.st: Any = None
        self.last = ""
        self.endpoint_sent = False
        self.audio_bytes = 0
        self.busy_s = 0.0  # 解码耗时（线程里的墙钟）
        self.error: str | None = None
        self.closed = False
        self.finishing = False
        # 工作协程登记进任务管理器（归属这条连接）：收尾靠往队列放结束标记，退出时由管理器统一取消；这里只留句柄等它结束，不手写取消
        self.job = svc.app.job_manager.spawn(self._run(), name=f"voice.dictation:{dictation_id}", owner=owner or None)

    def push(self, pcm: bytes) -> None:
        if not self.closed and self.error is None:
            self.q.put_nowait(pcm)

    async def _frame(self, frame: dict) -> None:
        try:
            await self.send(frame)
        except (ConnectionError, RuntimeError):
            pass

    async def _run(self) -> str | None:
        try:
            eng = await self.svc.engine()
            self.st = await self.svc.call(eng.new_stream)
            while True:
                try:
                    pcm = await asyncio.wait_for(self.q.get(), float(conf("idle_timeout_s", 30)))
                except TimeoutError:
                    raise _Idle() from None
                if pcm is None or (self.closed and not self.finishing):
                    if self.finishing and not self.error:
                        return (await self.svc.call(eng.finish, self.st)) or self.last
                    return None
                if not self.svc.enabled():
                    raise _Off()
                self.audio_bytes += len(pcm)
                text, ep = await self.svc.call(self._step, eng, pcm)
                if text != self.last:
                    self.last = text
                    await self._frame({"type": "voice.transcript", "id": self.id, "role": "user", "status": "partial", "text": text})
                if ep and not self.endpoint_sent:
                    self.endpoint_sent = True
                    await self._frame({"type": "voice.transcript", "id": self.id, "role": "user", "status": "partial", "text": text, "endpoint": True})
        except _Off:
            self.error = "off"
            await self._frame({"type": "voice.error", "id": self.id, "error": {"code": "not_available"}})
        except _Idle:
            # 端上断了没收尾（漏了 finish / cancel）：不让这一路一直占着路数
            self.error = "idle"
            await self._frame({"type": "voice.error", "id": self.id, "error": {"code": "idle_timeout"}})
            asyncio.get_running_loop().call_soon(self.close)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            if self.closed:  # 会话已收尾（stream 已丢），后面的出错不再推给端
                return
            self.error = "engine"
            log.warning("服务器识别出错（%s），这一路停下", type(e).__name__)
            await self._frame({"type": "voice.error", "id": self.id, "error": {"code": "engine_failed"}})
        finally:
            self.closed = True
            self.st = None
            self.svc.release(self)

    def _step(self, eng: Engine, pcm: bytes) -> tuple[str, bool]:
        t = time.perf_counter()
        eng.accept(self.st, self.rate, floats(pcm))
        out = eng.text(self.st), eng.endpoint(self.st)
        self.busy_s += time.perf_counter() - t
        return out

    async def finish(self) -> str:
        if not self.closed:
            self.finishing = True
            self.closed = True
            self.q.put_nowait(None)
        text = await asyncio.shield(self.job)
        if self.error or text is None:
            raise VoiceUnavailable({"off": "not_available", "idle": "idle_timeout"}.get(self.error or "", "engine_failed"))
        secs = self.audio_bytes / (2 * self.rate)
        log.info("服务器识别一路：音频 %.1f 秒，解码 %.2f 秒，%d 字", secs, self.busy_s, len(text))
        return text

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.q.put_nowait(None)  # 只关输入；工作协程和解码完成后归还名额

    async def cancel(self) -> None:
        """关输入并等工作协程归还名额，避免紧接下一次 start 误报 busy。"""
        self.close()
        try:
            await asyncio.shield(self.job)
        except asyncio.CancelledError:
            pass


class _Off(Exception):
    pass


class _Idle(Exception):
    pass


class StreamASR:
    """每个 App 一个。engine_factory 给测试换假引擎：(files, kind) -> Engine。"""

    def __init__(self, app: "App", cfg: "Config", engine_factory: Callable[[dict[str, Path], str], Engine] | None = None,
                 installed: Callable[[], bool] = engine_installed):
        self.app, self.cfg = app, cfg
        self.factory = engine_factory or (lambda files, kind: SherpaEngine(
            files, kind, conf("num_threads", 1), conf("endpoint_silence_s", 1.2), conf("endpoint_no_speech_s", 6.0)))
        self.installed = installed
        self.sessions: dict[str, Session] = {}
        self._engine: Engine | None = None
        self._engine_key: str | None = None
        self._broken_key: str | None = None
        self._load = asyncio.Lock()
        self._decode = threading.Lock()
        self._unload: asyncio.TimerHandle | None = None

    # ---------- 状态 ----------
    def enabled(self) -> bool:
        from ..conf import switches

        return conf("enabled", True) is not False and switches.on("voice_server") and self.app.modules.enabled("voice_input")

    def _model(self) -> tuple[dict[str, Path], str, str] | None:
        return model_files(self.cfg.data_dir)

    def model_state(self) -> dict:
        """{state: missing|downloading|ready, have, size, error?}：dist/asr 里有可加载的模型就是 ready，否则看 Stager 在不在下。"""
        size = sum(f.size for f in DEFAULT.files)
        if self._model() is not None:
            return {"state": "ready", "have": size, "size": size}
        stager = getattr(self.app, "_asr_stager", None)
        if stager is not None:
            return stager.model_state()
        return {"state": "missing", "have": downloaded(self.cfg.data_dir), "size": size}

    def status(self) -> dict:
        """hello_ok.voice.server：{available, reason, sample_rate_hz, max_streams, model}。
        reason：off（总开关或 voice_input 关着）/ no_engine（识别库没装上）/ no_model（dist/asr 还没有模型）/ engine_failed（加载失败过）/ None（可用）。
        model：{state: missing|downloading|ready, have, size, error?}；下失败后 state 回到 missing 并带 error。"""
        reason = None
        if not self.enabled():
            reason = "off"
            self.unload()
        elif not self.installed():
            reason = "no_engine"
        else:
            m = self._model()
            if m is None:
                reason = "no_model"
            elif self._broken_key and self._broken_key == self._key(m):
                reason = "engine_failed"
        return {"available": reason is None, "reason": reason, "sample_rate_hz": RATE,
                "max_streams": int(conf("max_streams", 2)), "model": self.model_state()}

    def offline_reason(self) -> str:
        """转录音文件（ingest/media_text）能不能用这套模型：能用回空串，否则回原因码（off / no_engine / no_model / engine_failed）。
        不看语音输入模块开没开（那是听写的事），只看服务器识别本身的开关、识别库和模型。"""
        from ..conf import switches

        if conf("enabled", True) is False or not switches.on("voice_server"):
            return "off"
        if not self.installed():
            return "no_engine"
        m = self._model()
        if m is None:
            return "no_model"
        if self._broken_key and self._broken_key == self._key(m):
            return "engine_failed"
        return ""

    def kick_model(self, why: str, *, consent: bool = False) -> None:
        """要用 Core 的识别而模型还没有：让 Stager 开始下（在下 / 刚失败 / 已放好它自己会跳过；新装还没问过用户时不下，见 Stager.needs_consent）。"""
        stager = getattr(self.app, "_asr_stager", None)
        if stager is not None:
            stager.kick(why, consent=consent)

    @staticmethod
    def _key(m: tuple[dict[str, Path], str, str]) -> str:
        files, kind, version = m
        return f"{kind}|{version}|" + "|".join(f"{k}={p.name}" for k, p in sorted(files.items()))

    # ---------- 开 / 收 ----------
    def open(self, dictation_id: str, sample_rate_hz: int, send: Callable[[dict], Any], owner: str = "") -> Session:
        if self.enabled() and self.installed() and self._model() is None:
            self.kick_model("听写")  # 用到才下：这一次先回 not_available 并带下载状态，下好后端上再点一次
        st = self.status()
        if not st["available"]:
            raise NotAvailable(st["reason"] or "not_available", st["model"] if st["reason"] == "no_model" else None)
        if dictation_id in self.sessions or len(self.sessions) >= st["max_streams"]:
            raise Busy()
        if self._unload:
            self._unload.cancel()
            self._unload = None
        s = Session(self, dictation_id, sample_rate_hz, send, owner)
        self.sessions[dictation_id] = s
        return s

    def release(self, s: Session) -> None:
        if self.sessions.get(s.id) is not s:
            return
        self.sessions.pop(s.id)
        if not self.sessions and self._engine is not None:
            delay = float(conf("idle_unload_s", 300))
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            if self._unload:
                self._unload.cancel()
            self._unload = loop.call_later(max(0.0, delay), self.unload)

    def unload(self) -> None:
        if self.sessions:
            return
        if self._unload:
            self._unload.cancel()
            self._unload = None
        if self._engine is not None:
            self._engine = None
            self._engine_key = None
            log.info("服务器识别模型已从内存卸掉")

    # ---------- 引擎 ----------
    async def engine(self) -> Engine:
        async with self._load:
            m = self._model()
            if m is None:
                raise RuntimeError("model_missing")
            key = self._key(m)
            if self._engine is not None and self._engine_key == key:
                return self._engine
            t = time.perf_counter()
            try:
                work = asyncio.ensure_future(self.app.job_manager.thread(self.factory, m[0], m[1], kind="asr_load", name="voice.asr_load"))
                try:
                    eng = await asyncio.shield(work)
                except asyncio.CancelledError:
                    await asyncio.shield(work)
                    raise
            except Exception:
                self._broken_key = key  # 模型文件换了才再试
                raise
            self._engine, self._engine_key, self._broken_key = eng, key, None
            log.info("服务器识别模型已加载（%s，%.1f 秒）", m[2] or m[1], time.perf_counter() - t)
            return eng

    async def call(self, fn: Callable, *args: Any) -> Any:
        def run() -> Any:
            with self._decode:
                return fn(*args)

        work = asyncio.ensure_future(self.app.job_manager.thread(run, kind="asr_decode", name="voice.asr_decode"))
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            await asyncio.shield(work)  # 解码线程真正结束前，不释放 Session 或清掉 st
            raise

    def close_all(self) -> None:
        for s in list(self.sessions.values()):
            s.close()


def get_stream_asr(app: "App") -> StreamASR:
    s = getattr(app, "_stream_asr", None)
    if s is None:
        s = app._stream_asr = StreamASR(app, app.cfg)
    return s


def services() -> list:
    from ..base.lifecycle import Service

    def probe(app, ctx) -> None:
        ctx.jm.spawn(ctx.jm.thread(probe_engine, kind="asr_probe", name="once:asr_probe"), name="once:asr_probe")

    return [Service("asr.probe", "U24-voice-esp32", "background", probe, needs_gateway=True, required=False)]
