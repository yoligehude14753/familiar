# rc/20261215 专属：主动「动手做」（_act）这一路认哪些材料来源。
# 病灶：判断步一直看得见录音的正文，但 act_origins 只放 ingest:android.photos —— 音频材料（用户上传 / macOS 语音备忘 / 安卓录音）
# 判完走到「动手做」这一步就退回研究 + 文档，主动判断链对音频等于瞎的。这里钉住四个来源都走 _act，别的来源一个都不多认。
# 两处都要改：代码常量 ACT_ORIGINS 只是没配策略时的兜底，生效值在 policies/proactive_work.toml 的 act_origins。
# 裸形态：uploads 表收集器记的是 origin="upload"（proactive_triggers._collect_uploads:354），不是 ingest:upload——
# 只认 ingest:* 时用 act_origins 一过滤，上传的文件 / 录音永远进不了动手做，等于这次放开对 uploads 形态没生效。
# 跑：cd core && .venv/bin/python -m pytest tests/test_proactive_act_origins.py -q
from __future__ import annotations

import pytest

from pam.base import design
from pam.initiative import proactive_work as pw

BARE_UPLOAD = ("upload",)  # uploads 表收集器实际记的形态
AUDIO_ORIGINS = (*BARE_UPLOAD, "ingest:upload", "ingest:macos.voice_notes", "ingest:android.recordings")
WANT = ("ingest:android.photos", *AUDIO_ORIGINS)
# 不是材料：产物和自述不是「他给的材料」，放进来会改变主动产出的触发面
NOT_MATERIAL = ("artifact", "claims")


def test_code_default_covers_photos_and_audio():
    assert set(WANT) <= set(pw.ACT_ORIGINS)


def test_policy_value_covers_photos_and_audio():
    """生效值来自 policies/proactive_work.toml：只改代码常量、不改表，等于没改（这条就是防那个）。"""
    got = [str(x) for x in design.policy("proactive_work").get("act_origins", pw.ACT_ORIGINS)]
    assert set(WANT) <= set(got)


@pytest.mark.parametrize("origin", WANT)
def test_acts_true_for_material_origins(app, origin):
    assert app.proactive_work.acts({"trigger": {"origin": origin}}) is True


@pytest.mark.parametrize("origin", ("ingest:android.sms", "ingest:android.calendar", *NOT_MATERIAL, ""))
def test_acts_false_for_other_origins(app, origin):
    assert app.proactive_work.acts({"trigger": {"origin": origin}}) is False


def test_bare_upload_from_uploads_collector_is_recognized(app):
    """收集器记 origin="upload"（不是 ingest:upload）：这条必须为真，否则上传的文件 / 录音到动手做这步被过滤掉。"""
    assert "upload" in pw.ACT_ORIGINS
    assert "upload" in [str(x) for x in design.policy("proactive_work").get("act_origins", pw.ACT_ORIGINS)]
    assert app.proactive_work.acts({"trigger": {"origin": "upload"}}) is True


@pytest.mark.parametrize("origin", NOT_MATERIAL)
def test_non_material_origins_stay_out_of_both_places(origin):
    """artifact / claims 不是材料：常量和策略表里都不许有（有一处就够了，两处一起防）。"""
    assert origin not in pw.ACT_ORIGINS
    assert origin not in [str(x) for x in design.policy("proactive_work").get("act_origins", pw.ACT_ORIGINS)]
