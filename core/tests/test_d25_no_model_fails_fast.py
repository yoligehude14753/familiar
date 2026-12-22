# D25 · 缺识别模型时不许静默排队（ingest/recognition.py）。
# 台账原文：`_one` 拿不到模型只返回 no_model 并 skip、不写 error；真机 39 段排了一小时，`attempts=0 / error=null`、日志一个字都没有。
# 修法口径：无可用模型 = 这一拍明确失败 + 落一条日志 + 表面可见（库里的原因、给模型的那句话、数据源页的 blocked），
# 但不吃 attempts（它不是这一条的失败，模型就绪后同一条自己会接着转）。
# 正反例：缺模型 → 快速失败/留痕/只说一次；模型就绪 → 照旧转完、原因清掉、返回结构不变。
from __future__ import annotations

import json
import logging

from pam.ingest import media_text, recognition
from pam.turn.turn_prompt import PromptBuilder
from pam.voice.asr_dist import asr_dir
from test_gateway import client, login  # noqa: F401  （client 是夹具）
from test_media_text import asr, queue  # noqa: F401  （asr 是夹具：有识别模型的 Core）
from test_uploads import upload
from test_voice_server import stage_fake_model

AUDIO = b"not-really-m4a-" * 64


def no_model(app) -> None:
    """把识别模型从 dist/asr 删掉：offline_reason() 变成 no_model。"""
    for f in asr_dir(app.cfg.data_dir).glob("*.json"):
        f.unlink()


def rows(app) -> list[dict]:
    return app.db.all("SELECT status, attempts, error FROM media_results ORDER BY created_at")


async def upload_one(client, app, name: str, data: bytes) -> str:  # noqa: F811
    token = (await login(client, app))["access_token"]
    response = await upload(client, token, (name, data, "application/octet-stream"))
    return (await response.json())["files"][0]["file_id"]


def prompt_text(app, file_id: str) -> str:
    """这一轮拼给模型的那段话（附件说明行就在这里）。"""
    rows_ = [{"role": "user", "content": "看看这个", "meta": json.dumps({"attachments": app.uploads.resolve([file_id])}, ensure_ascii=False)}]
    [message] = PromptBuilder.to_openai(rows_, uploads=app.uploads, lang="zh")
    return message["content"] if isinstance(message["content"], str) else message["content"][0]["text"]


async def test_no_model_fails_fast_with_reason_log_and_marker(app, asr, caplog):  # noqa: F811
    """缺模型：一条都不转、原因进库、说一句日志、数据源页看得见——而且不吃 attempts。"""
    no_model(app)
    queue(app, "r1", seconds=0.5)
    queue(app, "r2", seconds=0.6)
    queue(app, "r3", seconds=0.7)
    caplog.set_level(logging.INFO, logger="pam.ingest.recognition")
    out = await recognition.run(app)
    assert out["done"] == 0 and out["left"] == 3 and out["stopped"] == "no_model" and out["blocked"] == "no_model"
    # 可诊断：库里留着原因，不是 error=null + attempts=0 那种「什么都不知道」
    assert [(r["status"], r["attempts"], r["error"]) for r in rows(app)] == [(recognition.QUEUED, 0, "no_model")] * 3
    # 表面可见：数据源页 / 模型查得到「为什么一直没转」
    assert media_text.status(app)["blocked"] == "no_model" and media_text.status(app)["pending"] == 3
    [said] = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert "还没有识别模型" in said and "3 条" in said and "自动接着转" in said  # 日志里有字，且说清几条、下一步
    # 同一条录音还在、还没转：条件好了自己会接着转
    assert not app.db.all("SELECT 1 AS x FROM observations")


async def test_same_missing_model_is_logged_once_not_every_tick(app, asr, caplog):  # noqa: F811
    """闲时作业每 5 分钟一拍：原因已经在库里的那一拍不再刷日志（日志一条就够，不该刷屏）。"""
    no_model(app)
    queue(app, "r1")
    caplog.set_level(logging.INFO, logger="pam.ingest.recognition")
    assert (await recognition.run(app))["blocked"] == "no_model"
    first = len([r for r in caplog.records if r.levelno >= logging.WARNING])
    assert first == 1
    out = await recognition.run(app)
    assert out["blocked"] == "no_model" and out["left"] == 1  # 每一拍照旧回 blocked：调用方拿得到原因
    assert len([r for r in caplog.records if r.levelno >= logging.WARNING]) == first


async def test_model_ready_resumes_and_clears_the_reason(app, asr):  # noqa: F811
    """反例：模型就绪后同一条照旧转完，原因清掉、attempts 仍是 0、返回结构回到原来的 {done, left}。"""
    no_model(app)
    queue(app, "r1")
    assert (await recognition.run(app))["blocked"] == "no_model"
    stage_fake_model(app.cfg.data_dir)
    assert await recognition.run(app) == {"done": 1, "left": 0}
    [row] = rows(app)
    assert row == {"status": recognition.DONE, "attempts": 0, "error": None}
    assert media_text.status(app)["blocked"] == ""


def test_note_says_what_is_missing_instead_of_recognizing():
    """给模型的那一行：排着 + 缺模型 → 说缺什么；只是排着 → 照旧说正在识别（不冒充）。"""
    missing = {"status": recognition.QUEUED, "kind": "audio", "error": "no_model"}
    zh, en = recognition.note(missing, "zh"), recognition.note(missing, "en")
    assert "没有识别录音的模型" in zh and "正在识别" not in zh
    assert "no speech-recognition model" in en and "Still recognizing" not in en
    assert recognition.note({**missing, "error": "no_engine"}, "zh") != recognition.note({**missing, "error": None}, "zh")
    plain = {"status": recognition.QUEUED, "kind": "audio", "error": None}
    assert "正在识别" in recognition.note(plain, "zh")


async def test_prompt_tells_the_model_the_model_is_missing(client, app, asr, monkeypatch):  # noqa: F811
    """端到端可见：聊天里传的录音在缺模型时，拼给模型的那句话写「缺模型」，不是「正在识别」。"""
    no_model(app)
    monkeypatch.setattr(recognition, "kick", lambda app: None)  # 执行者这一拍由用例自己跑，不跟踢的抢锁
    file_id = await upload_one(client, app, "会议.m4a", AUDIO)
    out = await recognition.run(app)
    assert out["blocked"] == "no_model" and out["left"] == 1
    text = prompt_text(app, file_id)
    assert "[附件] 会议.m4a" in text and "没有识别录音的模型" in text and "正在识别这个附件" not in text


async def test_images_do_not_care_about_the_speech_model(app, asr):  # noqa: F811
    """队列里只有图时不为识别模型做前置检查：录音模型缺着，看图识别照旧（这次修的不许顺手卡住图片）。"""
    no_model(app)
    assert recognition._audio_waiting(app, False) is False and recognition._audio_waiting(app, True) is False
    queue(app, "r1")  # 有录音了才检查
    assert recognition._audio_waiting(app, False) is True and recognition._audio_waiting(app, True) is False
