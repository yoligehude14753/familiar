# 0.3.9.6 手机数据两条（MVP T4 连跑记的工具卡点）：
#   回填进来的相册素材（新装 / 重装 / 换 Core 后手机第一次报的近 7 天照片、视频）算一次新素材，照样出触发；别的源的回填照旧不触发。
#   相册素材还没判到时（前台忙让路、排在后面）留着；留着的这段时间主聊天系统提示里看得到，他问起能接上。判断不设次数上限，判完就不挂着。
# 假模型。跑：cd core && PYTHONPATH=src:../diary/src .venv/bin/python -m pytest tests/test_fix0396_phone_data.py
from __future__ import annotations

import json
import time

import pytest
from test_proactive_pipeline import _companion_defaults, _restore_design_state, policy  # noqa: F401
from test_proactive_triggers import BASE, claim, obs, trigs, upload, worth_responder


@pytest.fixture(autouse=True)
def _manual_ticks(app):
    policy(app, BASE)
    app.proactive._executor = None


def videos(app, n: int, age_s: float, prefix: str = "v") -> None:
    """n 段视频：age_s 秒前进的相册，现在才入库（回填）。"""
    t = time.time()
    for i in range(n):
        obs(app, f"o_{prefix}{i}", "android.photos", "photo", f"相册新增视频：VID_20261110_1{i:02d}.mp4，时长 0 分 22 秒", observed_at=t - age_s, created_at=t,
            raw_ref=f"row:android.photos:{prefix}{i}")


def test_backfilled_album_within_7_days_is_material_other_backfill_is_not(app):
    tr = app.proactive
    t = time.time()
    videos(app, 15, 86400)  # 昨天拍的，今天手机第一次连上这个 Core 才报上来
    obs(app, "o_oldfile", "mac.fs", "file.meta", "~/Documents/去年的.md", observed_at=t - 86400, created_at=t)  # 别的源的回填照旧不算
    assert tr.collect() == 1
    (one,) = trigs(app)
    assert one["origin"] == "ingest:android.photos" and "新增 15 条" in one["title"]
    # 超过 7 天的老照片不算；窗口跟 media_fresh_minutes 走
    videos(app, 3, 8 * 86400, prefix="old")
    assert tr.collect() == 0
    policy(app, BASE + "media_fresh_minutes = 60\n")
    videos(app, 3, 7200, prefix="two_hours")
    assert tr.collect() == 0


async def test_album_material_waiting_is_visible_then_judged_without_caps(app, fake_llm):
    claim(app, "clm_sea", "他周末常去海边拍视频")
    tr = app.proactive
    upload(app, "file_a", "海边攻略.pdf")
    upload(app, "file_b", "海边攻略 2.pdf")
    videos(app, 15, 86400)
    assert tr.collect() == 3
    # 还没判到的这段时间主聊天看得到，他问起能接上
    line = tr.pending_media()
    pending = app.db.one("SELECT title, refs, payload, status FROM proactive_triggers WHERE origin='ingest:android.photos'")
    assert pending["status"] == "queued"
    assert set(json.loads(pending["refs"])) == {f"obs:o_v{i}" for i in range(15)}
    assert json.loads(pending["payload"])["album"]["videos"] == 15
    assert pending["title"] in line and "photos.search" in line
    assert line in app.agent.prompt.build_system("main", "", None)
    # 又来 3 段：并进同一个待判的触发，不另起
    videos(app, 3, 60, prefix="more")
    assert tr.collect() == 0
    merged = app.db.one("SELECT title, refs, payload FROM proactive_triggers WHERE origin='ingest:android.photos'")
    assert set(json.loads(merged["refs"])) == set(json.loads(pending["refs"])) | {f"obs:o_more{i}" for i in range(3)}
    assert json.loads(merged["payload"])["album"]["videos"] == len(json.loads(merged["refs"]))
    assert merged["title"] in tr.pending_media()
    # 一次 tick 全部判完（不设每小时 / 每天次数），提示里不再挂着
    fake_llm.responder = worth_responder(lambda task, ids, out: {**out, "topic": "相册" if "相册" in task else ("攻略 2" if "攻略 2" in task else "攻略")})
    r = await tr.tick()
    assert len(r["results"]) == 3 and len(fake_llm.calls) == 3 and r["pending"] == 0
    assert all("上限" not in (x.get("reason") or "") for x in r["results"])
    assert tr.pending_media() == "" and line not in app.agent.prompt.build_system("main", "", None)
