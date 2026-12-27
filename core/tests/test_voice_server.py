# 服务器识别（pam/voice/stream_asr.py，docs/design/voice-input.md「服务器识别」）：voice.dictation.start → 0x56 二进制帧 →
# voice.transcript partial / endpoint → finish 回最终文字；路数上限 busy；总开关热关（新的不收、进行中的下一块停、模型卸掉）；
# 不可用原因（模型不在 / 识别库没装上 / 加载失败）；音频不攒、日志不记文字。协议用假引擎测；真模型那条要 PAM_TEST_ASR_DIR，没有就跳过。
import asyncio
import json
import os
import struct
import wave
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from pam.entry.gateway import Gateway
from pam.voice import get_voice
from pam.voice.asr_dist import DEFAULT, asr_dir, dist_name
from pam.voice.stream_asr import StreamASR, get_stream_asr
from test_gateway import connect, login
from conftest import gw_tasks, mk

RATE = 16000
WAV = Path(__file__).parent / "data" / "voice" / "zh16k.wav"


class FakeEngine:
    """每收 0.1 秒音频多认出一个「喵」；音频里出现一块全 0 的就算说完（endpoint）。"""

    loads = 0

    def __init__(self, files, kind):
        FakeEngine.loads += 1
        self.kind = kind

    def new_stream(self):
        return {"n": 0, "quiet": False}

    def accept(self, st, rate, samples):
        st["n"] += len(samples)
        st["quiet"] = st["quiet"] or not any(samples)

    def text(self, st):
        return "喵" * (st["n"] * 10 // RATE)

    def endpoint(self, st):
        return st["quiet"]

    def finish(self, st):
        return self.text(st) + "。"


def stage_fake_model(data_dir: Path, tag: str = "") -> None:
    d = asr_dir(data_dir)
    d.mkdir(parents=True, exist_ok=True)
    files = []
    for f in DEFAULT.files:
        name = dist_name(DEFAULT, f)
        (d / name).write_bytes(b"x" * 8)
        files.append({"role": f.role, "name": name, "size": 8, "sha256": f.sha256})
    (d / f"{DEFAULT.id}.json").write_text(json.dumps({"id": DEFAULT.id, "version": DEFAULT.version + tag, "kind": "transducer", "files": files}))


def set_policy(app, text: str) -> None:
    p = app.cfg.data_dir / "design" / "policies" / "voice.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    st = os.stat(p)  # 同一秒内改两次：挪 mtime 保证热加载看得出变化
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))


def tone(ms: int, amp: int = 3000) -> bytes:
    n = RATE * ms // 1000
    return struct.pack(f"<{n}h", *([amp, -amp] * (n // 2) + [amp] * (n % 2)))


def pcm_frame(stream_no: int, pcm: bytes) -> bytes:
    return b"\x56" + struct.pack(">I", stream_no) + pcm


@pytest.fixture
async def client(app):
    app.modules.set("voice_input", True)
    app._stream_asr = mk(app, StreamASR, engine_factory=FakeEngine, installed=lambda: True)
    gw = Gateway(app, None)
    c = TestClient(TestServer(gw.make_app()))
    await c.start_server()
    yield c
    get_stream_asr(app).close_all()
    for t in list(gw_tasks()):
        t.cancel()
    await c.close()


async def ws_for(client, app):
    tok = (await login(client, app))["access_token"]
    w, ok = await connect(client, tok)
    return w, ok


async def test_streams_partials_endpoint_and_final(client, app):
    stage_fake_model(app.cfg.data_dir)
    w, ok = await ws_for(client, app)
    assert ok["voice"]["server"] == {"available": True, "reason": None, "sample_rate_hz": RATE, "max_streams": 2,
                                     "model": {"state": "ready", "have": sum(f.size for f in DEFAULT.files), "size": sum(f.size for f in DEFAULT.files)}}
    assert "asr_digests" not in ok["voice"]
    d = (await w.req("voice.dictation.start", {"sample_rate_hz": RATE}))["result"]
    assert set(d) == {"dictation_id", "stream_no", "sample_rate_hz"}  # 没有 partial / max_bytes
    for _ in range(3):  # 3 块 × 0.1 秒
        await w.ws.send_bytes(pcm_frame(d["stream_no"], tone(100)))
    p = await w.until(lambda f: f.get("type") == "voice.transcript" and f["id"] == d["dictation_id"] and f["text"] == "喵喵喵")
    assert p["status"] == "partial" and p["role"] == "user" and "endpoint" not in p
    await w.ws.send_bytes(pcm_frame(d["stream_no"], bytes(3200)))  # 一块静音：引擎判说完
    ep = await w.until(lambda f: f.get("type") == "voice.transcript" and f.get("endpoint") is True)
    assert ep["id"] == d["dictation_id"]
    r = (await w.req("voice.dictation.finish", {"dictation_id": d["dictation_id"]}))["result"]
    assert r == {"dictation_id": d["dictation_id"], "text": "喵喵喵喵。", "duration_ms": 400, "backend": "server"}
    assert get_stream_asr(app).sessions == {}


async def test_audio_not_kept_and_text_not_logged(client, app, caplog):
    stage_fake_model(app.cfg.data_dir)
    w, _ = await ws_for(client, app)
    caplog.set_level("DEBUG")
    d = (await w.req("voice.dictation.start", {"sample_rate_hz": RATE}))["result"]
    await w.ws.send_bytes(pcm_frame(d["stream_no"], tone(500)))
    await w.until(lambda f: f.get("type") == "voice.transcript" and f["text"] == "喵" * 5)
    dct = get_voice(app).dictations[d["dictation_id"]]
    assert dct.size == 16000 and not hasattr(dct, "buf")  # 流式时不攒整段音频
    sess = dct.stream
    await w.req("voice.dictation.finish", {"dictation_id": d["dictation_id"]})
    assert sess.st is None and sess.closed
    assert "喵" not in caplog.text and "服务器识别一路" in caplog.text  # 只记时长、耗时、字数


async def test_max_streams_busy_then_free(client, app):
    stage_fake_model(app.cfg.data_dir)
    set_policy(app, "[server]\nmax_streams = 1\n")
    w, ok = await ws_for(client, app)
    assert ok["voice"]["server"]["max_streams"] == 1
    a = (await w.req("voice.dictation.start", {"sample_rate_hz": RATE}))["result"]
    full = await w.req("voice.dictation.start", {"sample_rate_hz": RATE})
    assert full["ok"] is False and full["error"]["code"] == "busy"
    assert (await w.req("voice.dictation.cancel", {"dictation_id": a["dictation_id"]}))["ok"]
    b = await w.req("voice.dictation.start", {"sample_rate_hz": RATE})
    assert b["ok"] is True
    # 别的连接上的也算进同一个上限
    w2, _ = await ws_for(client, app)
    other = await w2.req("voice.dictation.start", {"sample_rate_hz": RATE})
    assert other["error"]["code"] == "busy"
    await w.ws.close()  # 断线释放这一路
    for _ in range(50):
        if not get_stream_asr(app).sessions:
            break
        await asyncio.sleep(0.02)
    assert (await w2.req("voice.dictation.start", {"sample_rate_hz": RATE}))["ok"] is True


def _dictation_rows(app) -> list[dict]:
    return [r for r in app.job_manager.bg.status()["tasks"] if r["name"].startswith("voice.dictation:")]


async def _until_no_dictation_task(app) -> None:
    for _ in range(100):
        if not _dictation_rows(app):
            return
        await asyncio.sleep(0.02)
    raise AssertionError(f"听写任务没出账：{_dictation_rows(app)}")


async def test_dictation_registered_in_task_manager_and_gone_after_end(client, app):
    """听写开始后任务管理器里有一条（归属这条连接）；finish、cancel、连接断开三种收尾任务都出账；账上不留 voice 的线程。"""
    stage_fake_model(app.cfg.data_dir)
    w, _ = await ws_for(client, app)
    assert _dictation_rows(app) == []
    d = (await w.req("voice.dictation.start", {"sample_rate_hz": RATE}))["result"]
    [row] = _dictation_rows(app)
    assert row["name"] == f"voice.dictation:{d['dictation_id']}" and row["owner"].startswith("conn:") and row["kind"] == "task"
    await w.req("voice.dictation.finish", {"dictation_id": d["dictation_id"]})
    await _until_no_dictation_task(app)
    d2 = (await w.req("voice.dictation.start", {"sample_rate_hz": RATE}))["result"]
    [row2] = _dictation_rows(app)
    assert row2["owner"] == row["owner"]  # 同一条连接
    await w.req("voice.dictation.cancel", {"dictation_id": d2["dictation_id"]})
    await _until_no_dictation_task(app)
    await w.req("voice.dictation.start", {"sample_rate_hz": RATE})
    assert len(_dictation_rows(app)) == 1
    await w.ws.close()  # 连接断开
    await _until_no_dictation_task(app)
    assert get_stream_asr(app).sessions == {} and app.job_manager.bg.names("thread") == []


async def test_load_and_decode_threads_are_registered_and_released(client, app):
    """加载模型、解码期间线程登记里能看到占用（只登记不排队：limit = 0），结束后释放。"""
    import threading

    stage_fake_model(app.cfg.data_dir)
    seen: dict[str, list[dict]] = {}
    gate = threading.Event()
    inner = get_stream_asr(app).factory

    def slow_factory(files, kind):
        seen["load"] = app.job_manager.bg.status()["threads"]  # 在这条线程里看登记（只读内存字典）
        return inner(files, kind)

    st = get_stream_asr(app)
    st.factory = slow_factory
    real_step = None
    from pam.voice import stream_asr as sa

    real_step = sa.Session._step

    def step(self, eng, pcm):
        seen["decode"] = app.job_manager.bg.status()["threads"]
        return real_step(self, eng, pcm)

    sa.Session._step = step
    try:
        w, _ = await ws_for(client, app)
        d = (await w.req("voice.dictation.start", {"sample_rate_hz": RATE}))["result"]
        await w.ws.send_bytes(pcm_frame(d["stream_no"], tone(100)))
        await w.until(lambda f: f.get("type") == "voice.transcript" and f["text"] == "喵")
        await w.req("voice.dictation.finish", {"dictation_id": d["dictation_id"]})
    finally:
        sa.Session._step = real_step
        gate.set()
    load_rows = [r for r in seen["load"] if r["thread_kind"] == "asr_load"]
    assert len(load_rows) == 1 and load_rows[0]["name"] == "voice.asr_load", seen["load"]
    decode_rows = [r for r in seen["decode"] if r["thread_kind"] == "asr_decode"]
    assert decode_rows and all(r["name"] == "voice.asr_decode" for r in decode_rows), seen["decode"]
    for _ in range(100):
        if app.job_manager.bg.names("thread") == []:
            break
        await asyncio.sleep(0.02)
    assert app.job_manager.bg.names("thread") == []  # 结束后释放


async def test_switch_off_stops_new_and_running(client, app):
    stage_fake_model(app.cfg.data_dir)
    w, _ = await ws_for(client, app)
    d = (await w.req("voice.dictation.start", {"sample_rate_hz": RATE}))["result"]
    await w.ws.send_bytes(pcm_frame(d["stream_no"], tone(100)))
    await w.until(lambda f: f.get("type") == "voice.transcript" and f["text"] == "喵")
    asr = get_stream_asr(app)
    assert asr._engine is not None
    set_policy(app, "[server]\nenabled = false\n")  # 热关，不重启
    await w.ws.send_bytes(pcm_frame(d["stream_no"], tone(100)))
    err = await w.until(lambda f: f.get("type") == "voice.error" and f["id"] == d["dictation_id"])
    assert err["error"] == {"code": "not_available"}
    fin = await w.req("voice.dictation.finish", {"dictation_id": d["dictation_id"]})
    assert fin["ok"] is False and fin["error"] == {"code": "not_available"}
    new = await w.req("voice.dictation.start", {"sample_rate_hz": RATE})
    assert new["error"]["code"] == "not_available"
    _, ok = await ws_for(client, app)
    assert ok["voice"]["server"]["available"] is False and ok["voice"]["server"]["reason"] == "off"
    assert asr._engine is None  # 关了就从内存卸掉
    set_policy(app, "[server]\nenabled = true\n")
    assert (await w.req("voice.dictation.start", {"sample_rate_hz": RATE}))["ok"] is True


async def test_finish_passes_idle_timeout(client, app):
    """一路 idle 超时后再 finish：回 idle_timeout（码直传），不再一律压成 not_available（FinishCode.lean:only_off_matches 反例）。"""
    stage_fake_model(app.cfg.data_dir)
    set_policy(app, "[server]\nidle_timeout_s = 1\n")  # 默认值是整数，写小数会被 policy 当类型不符退回 30
    w, _ = await ws_for(client, app)
    d = (await w.req("voice.dictation.start", {"sample_rate_hz": RATE}))["result"]
    err = await w.until(lambda f: f.get("type") == "voice.error" and f["id"] == d["dictation_id"])
    assert err["error"] == {"code": "idle_timeout"}
    fin = await w.req("voice.dictation.finish", {"dictation_id": d["dictation_id"]})
    assert fin["ok"] is False and fin["error"] == {"code": "idle_timeout"}


async def test_module_off_means_server_off(client, app):
    stage_fake_model(app.cfg.data_dir)
    app.modules.set("voice_input", False)
    _, ok = await ws_for(client, app)
    assert ok["voice"]["server"]["reason"] == "off"


async def test_unavailable_reasons(client, app):
    w, ok = await ws_for(client, app)
    assert ok["voice"]["server"]["reason"] == "no_model" and ok["voice"]["server"]["available"] is False
    assert ok["voice"]["server"]["model"]["state"] == "missing"
    r = await w.req("voice.dictation.start", {"sample_rate_hz": RATE})
    assert r["error"]["code"] == "not_available" and "message" not in r["error"]
    assert r["error"]["model"]["state"] == "missing"  # AUTOSTAGE=0：不下，状态照实给
    stage_fake_model(app.cfg.data_dir)
    app._stream_asr = mk(app, StreamASR, engine_factory=FakeEngine, installed=lambda: False)  # 识别库没装上（国内镜像也装不上时）
    _, ok = await ws_for(client, app)
    assert ok["voice"]["server"]["reason"] == "no_engine" and ok["voice"]["server"]["available"] is False
    r = await w.req("voice.dictation.start", {"sample_rate_hz": RATE})
    assert r["error"] == {"code": "not_available"}  # 不是没模型：不带 model


async def test_start_without_model_kicks_download_once_and_reports_progress(client, app, monkeypatch):
    """没模型时发 voice.dictation.start：触发一次下载、回 not_available 并带 model 状态；再发不重复起；下好后推 voice.model ready，握手可用。"""
    from pam.voice import asr_dist

    monkeypatch.setenv("PAM_ASR_AUTOSTAGE", "1")
    gate = asyncio.Event()
    calls = []

    async def fake_ensure(data_dir, spec=None, **_):
        calls.append(1)
        await gate.wait()
        d = asr_dir(app.cfg.data_dir)  # 稀疏文件：只要大小对（staged 不算 sha256）
        d.mkdir(parents=True, exist_ok=True)
        files = []
        for f in DEFAULT.files:
            name = dist_name(DEFAULT, f)
            with (d / name).open("wb") as fh:
                fh.truncate(f.size)
            files.append({"role": f.role, "name": name, "size": f.size, "sha256": f.sha256})
        (d / f"{DEFAULT.id}.json").write_text(json.dumps({"id": DEFAULT.id, "version": DEFAULT.version, "kind": DEFAULT.kind, "files": files}))
        return asr_dist.Outcome("done")

    monkeypatch.setattr(asr_dist, "ensure", fake_ensure)
    w, _ = await ws_for(client, app)
    r = await w.req("voice.dictation.start", {"sample_rate_hz": RATE})
    assert r["ok"] is False and r["error"]["code"] == "not_available" and "message" not in r["error"]
    assert r["error"]["model"]["state"] == "downloading"
    await w.until(lambda f: f.get("type") == "event" and f["event"] == "voice.model" and f["payload"]["state"] == "downloading")
    r2 = await w.req("voice.dictation.start", {"sample_rate_hz": RATE})
    assert r2["error"]["model"]["state"] == "downloading" and calls == [1]  # 在下，不重复起
    _, ok = await ws_for(client, app)
    assert ok["voice"]["server"]["model"]["state"] == "downloading" and ok["voice"]["server"]["reason"] == "no_model"
    gate.set()
    ev = await w.until(lambda f: f.get("type") == "event" and f["event"] == "voice.model" and f["payload"]["state"] == "ready")
    assert ev["payload"]["have"] == ev["payload"]["size"]
    _, ok = await ws_for(client, app)
    assert ok["voice"]["server"]["available"] is True and ok["voice"]["server"]["reason"] is None
    assert get_stream_asr(app).sessions == {} and not get_voice(app).dictations  # 下好后不替用户自动开始录音


async def test_error_codes_carry_no_message(client, app):
    stage_fake_model(app.cfg.data_dir)
    set_policy(app, "[server]\nmax_streams = 1\n")
    w, _ = await ws_for(client, app)
    d = (await w.req("voice.dictation.start", {"sample_rate_hz": RATE}))["result"]
    full = await w.req("voice.dictation.start", {"sample_rate_hz": RATE})
    assert full["error"] == {"code": "busy"}  # 路数满：只有码
    await w.ws.send_bytes(b"\x00garbage")  # 帧头不对
    bad = await w.until(lambda f: f.get("type") == "voice.error" and f["error"]["code"] == "bad_frame")
    assert bad["error"] == {"code": "bad_frame"}
    await w.ws.send_bytes(pcm_frame(d["stream_no"] + 99, tone(10)))  # 没有这个流
    await w.until(lambda f: f.get("type") == "voice.error" and f["error"]["code"] == "bad_frame")
    await w.ws.send_bytes(pcm_frame(d["stream_no"], tone(10) + b"x"))  # PCM 字节数是奇数
    await w.until(lambda f: f.get("type") == "voice.error" and f["error"]["code"] == "bad_frame")


async def test_engine_load_failure_reported_until_model_changes(client, app):
    stage_fake_model(app.cfg.data_dir)

    def broken(files, kind):
        raise RuntimeError("坏模型")

    app._stream_asr = mk(app, StreamASR, engine_factory=broken, installed=lambda: True)
    w, _ = await ws_for(client, app)
    d = (await w.req("voice.dictation.start", {"sample_rate_hz": RATE}))["result"]
    err = await w.until(lambda f: f.get("type") == "voice.error" and f["id"] == d["dictation_id"])
    assert err["error"] == {"code": "engine_failed"}
    _, ok = await ws_for(client, app)
    assert ok["voice"]["server"]["reason"] == "engine_failed"
    stage_fake_model(app.cfg.data_dir, tag="-new")  # 换了模型：再试
    app._stream_asr.factory = FakeEngine
    _, ok = await ws_for(client, app)
    assert ok["voice"]["server"]["available"] is True


async def test_idle_unload_after_last_stream(client, app):
    stage_fake_model(app.cfg.data_dir)
    set_policy(app, "[server]\nidle_unload_s = 0\n")
    w, _ = await ws_for(client, app)
    FakeEngine.loads = 0
    for _ in range(2):
        d = (await w.req("voice.dictation.start", {"sample_rate_hz": RATE}))["result"]
        await w.ws.send_bytes(pcm_frame(d["stream_no"], tone(100)))
        await w.req("voice.dictation.finish", {"dictation_id": d["dictation_id"]})
        for _ in range(3):
            await asyncio.sleep(0)  # call_later(0)：下一轮事件循环卸掉，不等真时间
        assert get_stream_asr(app)._engine is None
    assert FakeEngine.loads == 2


async def test_idle_stream_gives_back_its_slot(client, app):
    stage_fake_model(app.cfg.data_dir)
    set_policy(app, "[server]\nmax_streams = 1\nidle_timeout_s = 0\n")  # 0：队列空着就立刻算超时，不等真时间
    w, _ = await ws_for(client, app)
    d = (await w.req("voice.dictation.start", {"sample_rate_hz": RATE}))["result"]
    err = await w.until(lambda f: f.get("type") == "voice.error" and f["id"] == d["dictation_id"])
    assert err["error"] == {"code": "idle_timeout"}
    for _ in range(3):
        await asyncio.sleep(0)
    assert get_stream_asr(app).sessions == {}
    fin = await w.req("voice.dictation.finish", {"dictation_id": d["dictation_id"]})
    assert fin["ok"] is False
    set_policy(app, "[server]\nmax_streams = 1\n")
    assert (await w.req("voice.dictation.start", {"sample_rate_hz": RATE}))["ok"] is True


def _real_model_dir() -> Path | None:
    src = os.environ.get("PAM_TEST_ASR_DIR", "")
    p = Path(src).expanduser() if src else None
    if not p or not all((p / f.upstream).is_file() for f in DEFAULT.files):
        return None
    return p


@pytest.mark.skipif(_real_model_dir() is None, reason="真模型不在（设 PAM_TEST_ASR_DIR=<sherpa-onnx multi-zh-hans int8 目录> 才跑；协议由上面的假引擎覆盖）")
async def test_real_model_recognizes_recorded_audio(app):
    """dist/asr 放真模型（文件名按 Core 自己放的规则），送一段录好的「帮我查一下明天北京的天气」，按 100 ms 一块流式送。"""
    import shutil

    app.modules.set("voice_input", True)
    src, d = _real_model_dir(), asr_dir(app.cfg.data_dir)
    d.mkdir(parents=True)
    files = []
    for f in DEFAULT.files:
        name = dist_name(DEFAULT, f)
        try:
            os.link(src / f.upstream, d / name)
        except OSError:
            shutil.copyfile(src / f.upstream, d / name)
        files.append({"role": f.role, "name": name, "size": (d / name).stat().st_size, "sha256": f.sha256})
    (d / f"{DEFAULT.id}.json").write_text(json.dumps({"id": DEFAULT.id, "version": DEFAULT.version, "kind": "transducer", "files": files}))
    asr = mk(app, StreamASR)
    assert asr.status()["available"] is True
    frames = []

    async def send(f):
        frames.append(f)

    s = asr.open("dct_real", RATE, send)
    with wave.open(str(WAV)) as wv:
        pcm = wv.readframes(wv.getnframes())
    for i in range(0, len(pcm), 3200):
        s.push(pcm[i : i + 3200])
    text = await s.finish()
    assert "北京" in text and "天气" in text
    assert any(f["status"] == "partial" and f["text"] for f in frames)
    asr.unload()


# ---- 握手路径不在事件循环里首次导入原生识别库（Mac 网页冒烟 74 F4：事件循环最长卡 7 s） ----

def test_engine_installed_does_not_import_on_first_call(monkeypatch):
    """hello_ok.voice.server 每次握手都问「识别库装没装」：探过之前只用 find_spec（不执行模块），不能 import 原生库。"""
    import importlib.util
    import sys

    from pam.voice import stream_asr

    monkeypatch.setattr(stream_asr, "_engine_ok", None)
    monkeypatch.delitem(sys.modules, "sherpa_onnx", raising=False)
    boom = {"n": 0}
    real_import = __builtins__["__import__"] if isinstance(__builtins__, dict) else __builtins__.__import__

    def spy(name, *a, **k):
        if name == "sherpa_onnx":
            boom["n"] += 1
        return real_import(name, *a, **k)

    monkeypatch.setattr("builtins.__import__", spy)
    monkeypatch.setattr(importlib.util, "find_spec", lambda n: object() if n == "sherpa_onnx" else None)
    assert stream_asr.engine_installed() is True
    monkeypatch.setattr(importlib.util, "find_spec", lambda n: None)
    assert stream_asr.engine_installed() is False
    assert boom["n"] == 0, "握手路径上不能 import sherpa_onnx"


def test_probe_engine_records_result_and_is_used_after(monkeypatch):
    """启动时放线程里探一次（gateway.serve），之后 engine_installed 用探到的结果：库导不进来就是 False，不再看 find_spec。"""
    import sys

    from pam.voice import stream_asr

    monkeypatch.setattr(stream_asr, "_engine_ok", None)
    monkeypatch.setitem(sys.modules, "sherpa_onnx", None)  # None = import 会抛 ImportError，等同原生库加载失败
    assert stream_asr.probe_engine() is False
    assert stream_asr.engine_installed() is False
    monkeypatch.setitem(sys.modules, "sherpa_onnx", type(sys)("sherpa_onnx"))
    assert stream_asr.probe_engine() is True
    assert stream_asr.engine_installed() is True


async def test_serve_probes_engine_off_loop(app, monkeypatch):
    import threading
    from types import SimpleNamespace

    from pam.voice import stream_asr

    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    threads = []

    def probe():
        threads.append(threading.get_ident())
        entered.set()
        release.wait(5)  # 只作失败保护；正常路径由事件循环主动释放
        finished.set()
        return True

    monkeypatch.setattr(stream_asr, "probe_engine", probe)
    service = next(s for s in stream_asr.services() if s.name == "asr.probe")
    try:
        service.start(app, SimpleNamespace(jm=app.job_manager))
        assert await asyncio.to_thread(entered.wait, 5)
        await asyncio.sleep(0)  # 探测仍在等时事件循环可以继续处理下一拍
        assert len(threads) == 1 and threads[0] != threading.get_ident()
        assert not finished.is_set()
    finally:
        release.set()
        assert await asyncio.to_thread(finished.wait, 5)


async def test_hello_ok_voice_asr_models(client, app):
    # hello_ok.voice.asr_models 始终下发完整清单（不看 dist/asr/ 里有什么）；voice_input 关着是空表
    app.modules.set("voice_input", True)
    tok = (await login(client, app))["access_token"]
    _, ok = await connect(client, tok)
    assert [m["id"] for m in ok["voice"]["asr_models"]] == ["zh-multi-int8"]
    d = app.cfg.data_dir / "dist" / "asr"
    d.mkdir(parents=True)
    (d / "zh-multi-int8.json").write_text("{}")  # 目录里放什么不影响清单
    _, ok = await connect(client, tok)
    assert [m["id"] for m in ok["voice"]["asr_models"]] == ["zh-multi-int8"]
    app.modules.set("voice_input", False)  # 模块关着：下载接口 404 module_disabled，清单也是空
    _, ok = await connect(client, tok)
    assert ok["voice"]["asr_models"] == []


async def test_only_streaming_dictation_methods_registered(app):
    # V05：voice.* 只剩流式听写三个；通话、朗读、一次性听写、音色表都已删
    from pam.entry.rpc import Rpc

    r = Rpc(app, background=lambda c: None)
    assert sorted(m for m in r.route_names() if m.startswith("voice.")) == ["voice.dictation.cancel", "voice.dictation.finish", "voice.dictation.start", "voice.model.download"]


async def test_hello_ok_voice_has_no_dictation_key(client, app):
    tok = (await login(client, app))["access_token"]
    _, ok = await connect(client, tok)
    assert "dictation" not in ok["voice"] and "asr_models" in ok["voice"]


def test_voice_modules_removed(app):
    ids = set(app.modules.public())
    assert "voice_call" not in ids and "tts" not in ids and "voice_input" in ids


async def test_new_install_asks_before_model_download_until_user_consents(client, app, monkeypatch):
    """B36 D19（D-PRO-11）：新装（voice_model_ask）首次听写不自己下 76MB 模型：回 not_available 并带 model.ask=true；
    端上同意调 voice.model.download 才记下同意并开始下；同意过之后不再问。旧配置（voice_model_ask=false）用到就下（上面那条用例）。"""
    from pam.voice import asr_dist

    monkeypatch.setenv("PAM_ASR_AUTOSTAGE", "1")
    app.cfg.voice_model_ask = True
    calls = []

    async def fake_ensure(data_dir, spec=None, **_):
        calls.append(1)
        return asr_dist.Outcome("failed", "network")

    monkeypatch.setattr(asr_dist, "ensure", fake_ensure)
    w, _ = await ws_for(client, app)
    r = await w.req("voice.dictation.start", {"sample_rate_hz": RATE})
    assert r["error"]["code"] == "not_available" and r["error"]["model"]["state"] == "missing" and r["error"]["model"]["ask"] is True
    await asyncio.sleep(0.05)
    assert calls == []  # 没问过用户：不下
    d = await w.req("voice.model.download", {})
    assert d["ok"] and d["result"]["model"]["state"] in ("downloading", "missing")
    for _ in range(100):
        if calls:
            break
        await asyncio.sleep(0.02)
    assert calls == [1]  # 同意后才下
    assert app._asr_stager.needs_consent() is False
    assert "ask" not in app._asr_stager.model_state()
