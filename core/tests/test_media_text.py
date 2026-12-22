# 录音和视频转成文字（ingest/media_text.py，docs/design/media-text.md）：设备传开头一段音频 + 说明 → 闲时用识别模型转 → 写成一条观察 → 主动发现按新材料看到它。
# 测：收的接口和关着时不收、只在闲时转（有人在等的事 / 有人在用语音输入就停在这条）、转完音频删掉、新出现的才触发主动、存量补读不触发、
# 读取关了排着的删掉不转、「不再记的话题」照样挡、识别模型不在时保留音频待恢复、只转了开头写明、截图（image）也算新材料。假识别引擎，不调真模型。
from __future__ import annotations

import json
import struct
import time

import aiohttp
import pytest

from conftest import mk
from pam.base import design
from pam.mem import memory_guard
from pam.ingest import media_text, recognition
from pam.entry.rpc import Rpc
from pam.voice.stream_asr import StreamASR
from test_gateway import client, login  # noqa: F401  （client 是夹具）
from pam.voice import asr_dist
from pam.voice.asr_dist import asr_dir
from test_voice_server import RATE, FakeEngine, stage_fake_model

REC = "android.recordings"
VID = "android.videos"


def pcm(seconds: float) -> bytes:
    n = int(RATE * seconds)
    return struct.pack(f"<{n}h", *([3000, -3000] * (n // 2) + [3000] * (n % 2)))


@pytest.fixture
def asr(app, monkeypatch):
    """Core 上有识别模型（假引擎：每 0.1 秒音频认出一个「喵」），没人在等的事。"""
    stage_fake_model(app.cfg.data_dir)
    app._stream_asr = mk(app, StreamASR, engine_factory=FakeEngine, installed=lambda: True)
    monkeypatch.setattr(memory_guard, "busy_ahead", lambda a: None)
    for s in (REC, VID):
        app.ingest.register_source(s, platform="android", origin_kind="device")
    return app._stream_asr


def queue(app, name="r1", kind="audio", seconds=0.5, fresh=True, source=REC, **kw) -> None:
    at = (time.time() - 3 * 86400 if not fresh else time.time() - 60) * 1000
    meta = {"kind": kind, "name": f"{name}.m4a", "observed_at": at, "duration_ms": int(seconds * 1000), "fresh": fresh, **kw}
    media_text.save(app, source, name, meta, pcm(seconds) if seconds else b"")


def over(domain: str, text: str) -> None:
    p = design.design_dir() / "policies" / f"{domain}.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    design._cache.pop(p, None)


def obs(app, source=REC) -> list[dict]:
    return app.db.all("SELECT kind, text, observed_at, created_at FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source=? ORDER BY created_at", (source,))


async def test_upload_queues_and_off_refuses(client, app, asr):  # noqa: F811
    tok = (await login(client, app))["access_token"]
    h = {"Authorization": f"Bearer {tok}"}

    def form(seconds=0.3):
        f = aiohttp.FormData()
        f.add_field("meta", json.dumps({"kind": "audio", "name": "会议.m4a", "observed_at": time.time() * 1000, "duration_ms": 300, "fresh": True}),
                    content_type="application/json")
        f.add_field("audio", pcm(seconds), filename="audio.pcm", content_type="application/octet-stream")
        return f

    r = await client.post(f"/v1/ingest/media?source={REC}&name=rec1", data=form(), headers=h)
    assert r.status == 200 and (await r.json())["queued"] is True
    assert media_text.status(app)["pending"] == 1 and not obs(app)  # 收下只排队，转写等闲时
    assert (await client.post(f"/v1/ingest/media?source={REC}&name=../x", data=form(), headers=h)).status == 400
    assert (await client.post(f"/v1/ingest/media?source=android.nope&name=rec2", data=form(), headers=h)).status == 404
    assert (await client.post(f"/v1/ingest/media?source={REC}&name=rec3", data=form(), headers={})).status == 401
    too_long = media_text.max_bytes() / (RATE * 2) + 2
    assert (await client.post(f"/v1/ingest/media?source={REC}&name=rec4", data=form(too_long), headers=h)).status == 413

    rpc = Rpc(app, background=lambda c: None)
    out = await rpc.call("sources.media_text.set", {"on": False})
    assert out["media_text"]["on"] is False and out["media_text"]["pending"] == 0  # 关了：排着的音频删掉
    assert not list(app.ingest.raw_dir(REC).glob("*.pcm"))
    assert (await client.post(f"/v1/ingest/media?source={REC}&name=rec5", data=form(), headers=h)).status == 409
    assert (await rpc.call("sources.list", {}))["media_text"]["on"] is False
    await rpc.call("sources.media_text.set", {"on": True})
    assert (await client.post(f"/v1/ingest/media?source={REC}&name=rec6", data=form(), headers=h)).status == 200


async def test_transcribes_when_idle_and_becomes_new_material(app, asr):
    queue(app, "r1", seconds=0.5)
    out = await recognition.run(app)
    assert out == {"done": 1, "left": 0}
    [o] = obs(app)
    assert o["kind"] == "audio" and "说的话：喵喵喵喵喵" in o["text"] and o["text"].startswith("录音「r1.m4a」")
    assert abs(o["observed_at"] - time.time()) < 30  # 新出现的：发生时间记成转完这一刻
    assert not list(app.ingest.raw_dir(REC).iterdir())  # 音频转完就删
    assert asr._engine is None  # 转完没人在用，模型卸掉

    app.proactive.collect()
    t = app.db.one("SELECT * FROM proactive_triggers WHERE kind='material' AND origin=?", (f"ingest:{REC}",))
    assert t and "喵喵" in t["detail"]  # 主动发现看到的是说了什么，不只是文件名


async def test_old_files_backfill_without_triggering(app, asr):
    queue(app, "old", fresh=False)
    await recognition.run(app)
    [o] = obs(app)
    assert time.time() - o["observed_at"] > 2 * 86400  # 存量记文件自己的时间
    app.proactive.collect()
    assert not app.db.one("SELECT 1 AS x FROM proactive_triggers WHERE origin=?", (f"ingest:{REC}",))


@pytest.mark.parametrize("why", ["foreground", "turn_running", "work_waiting"])
async def test_yields_to_anyone_waiting(app, asr, monkeypatch, why):
    queue(app, "r1")
    monkeypatch.setattr(memory_guard, "busy_ahead", lambda a: why)
    out = await recognition.run(app)
    assert out["done"] == 0 and out["stopped"] == why and media_text.status(app)["pending"] == 1 and not obs(app)
    monkeypatch.setattr(memory_guard, "busy_ahead", lambda a: "share_only")  # 只有朋友算力不挡：转写用的是 Core 自己的 CPU
    assert (await recognition.run(app))["done"] == 1


async def test_stops_mid_file_when_someone_starts_talking(app, asr, monkeypatch):
    queue(app, "long", seconds=5)
    calls = {"n": 0}

    def ahead(a):
        calls["n"] += 1
        return "foreground" if calls["n"] > 2 else None

    monkeypatch.setattr(memory_guard, "busy_ahead", ahead)
    out = await recognition.run(app)
    assert out["stopped"] == "foreground" and out["done"] == 0
    assert media_text.status(app)["pending"] == 1 and list(app.ingest.raw_dir(REC).glob("*.pcm"))  # 留着下次重来


async def test_live_dictation_wins(app, asr):
    queue(app, "r1")
    asr.sessions["d1"] = object()  # 有人正在用语音输入
    try:
        out = await recognition.run(app)
    finally:
        asr.sessions.clear()
    assert out["stopped"] == "dictation" and not obs(app)


async def test_source_turned_off_drops_queue(app, asr):
    queue(app, "r1")
    app.ingest.set_switches(REC, read_enabled=False)
    assert (await recognition.run(app))["done"] == 0
    assert media_text.status(app)["pending"] == 0 and not obs(app)
    with pytest.raises(PermissionError):
        queue(app, "r2")


async def test_forgotten_topic_is_transcribed_and_left_to_the_model(app, asr):
    app.forget.topic(["喵喵"])
    queue(app, "r1")
    assert (await recognition.run(app))["done"] == 1
    assert obs(app) and "喵喵" in app.forget.no_record()  # 转写入库不按话题拦，不再记交给写记忆的那几步


async def test_no_model_keeps_audio_until_model_returns(app, asr):
    for f in asr_dir(app.cfg.data_dir).glob("*.json"):
        f.unlink()
    queue(app, "r1")
    out = await recognition.run(app)
    assert out["done"] == 0 and out["left"] == 1 and out["stopped"]
    assert not obs(app) and list(app.ingest.raw_dir(REC).glob("*.pcm"))
    stage_fake_model(app.cfg.data_dir)
    assert (await recognition.run(app))["done"] == 1
    assert "说的话：喵" in obs(app)[0]["text"]
    assert not list(app.ingest.raw_dir(REC).iterdir())


async def test_no_model_with_pending_audio_kicks_model_download(app, asr):
    """有待转的录音而 Core 没模型：触发 Stager.kick（用到才下）；有模型 / 队列里没有录音时不触发。"""
    from types import SimpleNamespace

    calls: list[tuple[str, bool]] = []

    def kick(why, *, consent=False):
        calls.append((why, consent))

    app._asr_stager = SimpleNamespace(kick=kick)
    assert (await recognition.run(app))["done"] == 0 and calls == []  # 队列空：不触发
    queue(app, "r1")
    assert (await recognition.run(app))["done"] == 1 and calls == []  # 有模型：不触发
    for f in asr_dist.asr_dir(app.cfg.data_dir).glob("*.json"):
        f.unlink()
    queue(app, "r2", seconds=0.6)
    out = await recognition.run(app)
    assert out["done"] == 0 and out["stopped"] == "no_model" and len(calls) == 1
    assert calls[0][1] is True  # 用户在数据源里打开了录音转文字，识别侧必须带 consent=True 才会真正开始下载


async def test_engine_failure_keeps_audio_and_reason(app, asr, monkeypatch):
    """识别这一条时引擎抛错：不写观察、不删原音频，排队说明里记下原因和次数；引擎好了照常转完。"""
    queue(app, "r1")

    healthy_finish = FakeEngine.finish

    def broken_finish(self, st):
        raise RuntimeError("decoder crashed")

    monkeypatch.setattr(FakeEngine, "finish", broken_finish)
    out = await recognition.run(app)
    assert out["done"] == 0 and out["left"] == 1 and out["stopped"] == "failed"
    assert not obs(app) and list(app.ingest.raw_dir(REC).glob("*.pcm"))
    assert media_text.status(app)["failed"] == 1
    monkeypatch.setattr(FakeEngine, "finish", healthy_finish)
    assert (await recognition.run(app))["done"] == 1
    assert "说的话：喵" in obs(app)[0]["text"] and media_text.status(app)["failed"] == 0


def test_not_transcribed_note_maps_codes_to_text():
    """stream_asr 只给原因码；写进采集文字的话由 media_text 自己的对照表给。"""
    assert set(media_text.NOT_TRANSCRIBED) == {"off", "no_engine", "no_model", "engine_failed"}


async def test_video_with_frames_and_clipped_note(app, asr):
    queue(app, "v1", kind="video", seconds=1, source=VID, duration_ms=600_000, frames_text="第三季度\n目标 120 万")
    await recognition.run(app)
    [o] = obs(app, VID)
    assert o["kind"] == "video" and "只转了开头 1 秒" in o["text"] and "里面说的：" in o["text"] and "画面里的字：第三季度 目标 120 万" in o["text"]


async def test_switch_off_keeps_queue(app, asr):
    queue(app, "r1")
    over("features", "media_text = false\n")
    out = await recognition.run(app)
    assert out["stopped"] == "off" and media_text.status(app)["pending"] == 1 and not obs(app)
    with pytest.raises(PermissionError):
        queue(app, "r2")


def test_screenshots_and_media_text_count_as_material(app):
    from pam.initiative.proactive_triggers import MATERIAL_KINDS, MATERIAL_SKIP, material_class

    assert {k: material_class(k, MATERIAL_KINDS, MATERIAL_SKIP) for k in ("image", "audio", "video")} == {"image": "image", "audio": "audio", "video": "video"}


async def test_empty_media_never_becomes_a_trigger(app, asr):
    """没有实际内容的（没声音也没字的录屏、没听出说话的录音）在建触发那一步就拦下：不进主动判断、不调模型、不出卡（用户 11-13）。"""
    queue(app, "silent", kind="video", seconds=0, source=VID)  # 录屏：没有声音、画面上也没字，不用识别，收下就写观察
    [o] = obs(app, VID)
    assert not media_text.has_content(o["text"])
    app.ingest.put_observations(REC, [{"kind": "audio", "observed_at": time.time(), "dedup_key": "audio:hush",
                                       "text": "录音「hush.m4a」，时长 3 秒。\n" + media_text.NO_SPEECH}])
    app.proactive.collect()
    assert not app.db.all("SELECT 1 AS x FROM proactive_triggers WHERE origin IN (?,?)", (f"ingest:{REC}", f"ingest:{VID}"))
    queue(app, "talk", seconds=0.5)  # 有内容的照常触发，条数只算有内容的
    await recognition.run(app)
    app.proactive.collect()
    [t] = app.db.all("SELECT * FROM proactive_triggers WHERE kind='material' AND origin=?", (f"ingest:{REC}",))
    assert "喵喵" in t["detail"] and "hush" not in t["detail"] and json.loads(t["payload"])["count"] == 1
    assert media_text.has_content("视频「v.mp4」。\n画面里的字：第三季度") and not media_text.has_content("录音「a」。\n（没转成文字：没装识别模型）")
