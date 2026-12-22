# 文件的原始信息（创建 / 拍摄 / 截图时间、文件名、大小、尺寸、时长、来源、格式）从各端上传入库起就带着，一直传到给模型看的那一步（ingest/file_origin.py）。
# 起因：2024-12-02 的截图 2026-11-14 才回填入库，模型只看到入库日，把里面的「明天下午」当成今天的明天。
# 测：file 对象折进 [meta]（旧端不带照常）、给模型的「文件创建时间：…（距今 N 天）」一行、读图 / 摘要 / 记忆抽取 / 主动判断 / 承诺扫描的提示词里都看得到，
#     以及整条链：两年前的截图今天入库 → 抽取按 2024-12-03 写事件、不记提醒、不触发主动。假模型：它按提示词里写明的文件时间解释「明天」，提示词缺了这一行就会按今天算、测试失败。
# 跑：PYTHONPATH=core/src:diary/src python -m pytest tests/test_file_origin.py -q -p no:cacheprovider
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone

import pytest
from conftest import finish, step_of
from test_ingest_images import JPEG, SHOT, by_step, idle, images, read_all, see  # noqa: F401  （idle、see 是夹具）
from test_proactive_triggers import obs

from pam.ingest import file_origin as fo
from pam.ingest import rollup
from pam.ingest.android import render
from pam.ingest.media_text import file_of
from pam.guard.safety import user_tz

DAY = 86400
CST = timezone(timedelta(hours=8))
T_OLD = datetime(2024, 12, 2, 12, 18, 18, tzinfo=CST).timestamp()  # 线上那张微信截图的文件时间
OLD_NAME = "Screenshot_2024-12-02-12-18-18-123_com.tencent.mm.jpg"


def days_ago(t: float) -> int:
    return int((time.time() - t) // DAY)


def file_obj(created: float = T_OLD, **kw) -> dict:
    return {"created_at": int(created), "taken_at": int(created), "added_at": int(created) + 5, "modified_at": int(created) + 5, "size_bytes": 356_000,
            "mime": "image/jpeg", "path": "Pictures/Screenshots/", **kw}


def shot(core, name: str, text: str, file: dict | None, at: float = T_OLD, app_pkg: str = "com.tencent.mm", with_image: bool = True) -> str:
    """登记截图源、放图、写一条图片观察（file = 端上带的文件原始信息，None = 旧端不带），返回观察 id。"""
    ing = core.ingest
    if not ing.get_source(SHOT):
        ing.register_source(SHOT, platform="android", origin_kind="image")
    ref = images.save(ing, SHOT, name, JPEG) if with_image else None
    meta = f"\n[meta] album=Screenshots; app={app_pkg}; name={OLD_NAME}; size=1080x2400; type=screenshot"
    item = {"kind": "image", "text": text + meta, "observed_at": at, "dedup_key": f"image:{name}", **({"raw_ref": ref} if ref else {}), **({"file": file} if file else {})}
    ing.put_observations(SHOT, [item])
    return core.db.one("SELECT id FROM observations WHERE source=? ORDER BY created_at DESC, rowid DESC LIMIT 1", (SHOT,))["id"]


# ---------- 传、存：file 折进 [meta]，旧端不带照常 ----------
def test_file_object_is_folded_into_meta_line_and_old_client_is_untouched(app):
    shot(app, "1", "王姐：周六见", file_obj())
    shot(app, "2", "李哥：下周二开会", None, at=T_OLD + 60)  # 旧端：没有 file
    new, old = [r["text"] for r in app.db.all("SELECT text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id ORDER BY observed_at")]
    m = rollup.meta(new)
    assert m["created"] == str(int(T_OLD)) and m["taken"] == str(int(T_OLD)) and m["added"] == str(int(T_OLD) + 5) and m["modified"] == str(int(T_OLD) + 5)
    assert m["bytes"] == "356000" and m["mime"] == "image/jpeg" and m["path"] == "Pictures/Screenshots/"
    # 端上原来写在 [meta] 里的键原样还在
    assert m["album"] == "Screenshots" and m["app"] == "com.tencent.mm" and m["size"] == "1080x2400" and m["type"] == "screenshot"
    assert rollup.body(new) == "王姐：周六见"
    # 旧端：正文一个字没动，[meta] 里没有文件时间的键
    mo = rollup.meta(old)
    assert not {"created", "taken", "added", "modified", "bytes", "mime", "path"} & set(mo) and old.endswith("type=screenshot")


def test_clean_accepts_seconds_or_millis_and_drops_junk():
    assert fo.clean({"created_at": 1733113098, "added_at": 1733113098000, "size_bytes": 10, "duration_ms": 61500, "mime": "video/mp4", "path": "Movies/;x\n"}) == {
        "created": "1733113098", "added": "1733113098", "bytes": "10", "duration": "61", "mime": "video/mp4", "path": "Movies/ x"}
    # 不是对象、负数、布尔、字符串时间、没有认得的键：都当没有，不抛、不让整批失败
    assert fo.clean(None) == fo.clean("x") == fo.clean([]) == fo.clean({}) == {}
    assert fo.clean({"created_at": -1, "taken_at": True, "modified_at": "yesterday", "size_bytes": 0, "unknown": 1}) == {}
    assert fo.merge("正文", {"created_at": "x"}) == "正文"  # 没有可用的值：原样


def test_merge_keeps_what_the_device_already_wrote_and_survives_sensitive_wipe(app):
    t = "正文\n[meta] created=111; name=a.jpg; type=screenshot"
    out = fo.merge(t, {"created_at": 999, "taken_at": 222, "size_bytes": 5})
    m = rollup.meta(out)
    assert m["created"] == "111" and m["taken"] == "222" and m["bytes"] == "5" and out.startswith("正文\n[meta] created=111")
    # 敏感图入库抹文字、保留 [meta]：文件时间还在
    oid = shot(app, "3", "验证码 123456，请勿告诉他人", file_obj(), with_image=False)
    text = app.db.one("SELECT text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE id=?", (oid,))["text"]
    assert text.startswith("（敏感内容，没有读取）") and rollup.meta(text)["created"] == str(int(T_OLD)) and "123456" not in text


# ---------- 给模型看的一行 ----------
def test_describe_line_has_time_age_source_name_size(app):
    tz = user_tz(app)
    o = {"kind": "image", "observed_at": T_OLD + 9, "text": "x" + f"\n[meta] album=Screenshots; app=com.tencent.mm; name={OLD_NAME}; size=1080x2400; type=screenshot; "
                                                          f"created={int(T_OLD)}; modified={int(T_OLD) + 7200}; bytes=356000; mime=image/png"}
    line = fo.describe(o, tz)
    n = days_ago(T_OLD)
    assert line.startswith(f"文件创建时间：2024-12-02 12:18（距今 {n} 天）；来源：截图（文件夹 Screenshots，截自 com.tencent.mm）；文件名：{OLD_NAME}；尺寸/时长：1080x2400；大小：348 KB；格式：image/png；修改时间：2024-12-02 14:18")
    assert "这是 2024-12-02 的旧材料，只当背景" in line and "不是现在要办的事" in line
    # 新的不标旧材料；录音 / 视频带时长
    recent = {"kind": "video", "observed_at": time.time(), "text": f"v\n[meta] name=VID_1.mp4; duration=75; created={int(time.time()) - 3 * 3600}"}
    line = fo.describe(recent, tz)
    assert "距今 3 小时" in line and "来源：视频" in line and "尺寸/时长：1 分 15 秒" in line and "旧材料" not in line
    assert fo.describe({"kind": "image", "text": "x", "observed_at": None}, tz) == ""  # 一点时间都没有：不编
    assert fo.describe(o, tz, en=True).startswith(f"File created: 2024-12-02 12:18 ({n} days ago); source: screenshot (folder Screenshots, from app com.tencent.mm)")


def test_old_recording_header_does_not_set_event_time():
    recording = {"kind": "audio", "text": f"录音「采访.m4a」，录于 2024-12-02 12:18。\n说的话：明天再谈\n[meta] created={int(T_OLD)}"}
    line = fo.describe(recording, CST, now_ts=T_OLD + 20 * DAY)
    assert "设备文件时间：2024-12-02 12:18" in line and "旧材料" in line
    assert "不能确定事件时间" in line and "按 2024-12-02 算" not in line
    assert "Device file time" in fo.describe(recording, CST, en=True, now_ts=T_OLD + 20 * DAY)
    observed = fo.describe({"kind": "audio", "observed_at": T_OLD}, CST, now_ts=T_OLD)
    assert "观察时间：" in observed and "不能确定事件时间" in observed


def test_old_client_falls_back_to_observed_at_and_says_so(app):
    tz = user_tz(app)
    o = {"kind": "image", "observed_at": T_OLD, "text": f"x\n[meta] name={OLD_NAME}; size=1080x2400; type=screenshot"}  # 旧端：[meta] 里没有文件时间
    line = fo.describe(o, tz)
    assert line.startswith(f"文件创建时间：2024-12-02 12:18（距今 {days_ago(T_OLD)} 天；端上没报文件时间，按观察到的时间算）；来源：截图")
    x = fo.of(o)
    assert x["created"] == T_OLD and x["basis"] == "observed" and x["modified"] is None and x["bytes"] is None
    assert fo.stale(o) and not fo.stale({**o, "observed_at": time.time()})


def test_exif_time_is_used_when_the_system_has_no_taken_time():
    o = {"kind": "image", "observed_at": T_OLD + 99 * DAY, "text": f"x\n[meta] exif={int(T_OLD)}; type=photo"}
    assert fo.of(o)["created"] == T_OLD and fo.of(o)["basis"] == "taken"


# ---------- 各端的上报条目 ----------
def test_android_photo_row_carries_file_info(app):
    ob = render("photos", {"photo_id": "9", "media": "video", "name": "VID_20241202_121818.mp4", "mime": "video/mp4", "size": 5_000_000,
                           "taken_at": "2024-12-02T12:18:18+08:00", "added_at": "2026-11-14T21:56:00+08:00", "modified_at": "2024-12-02T12:19:00+08:00",
                           "album": "Camera", "path": "DCIM/Camera/", "duration_ms": 22000, "width": 1920, "height": 1080})
    m = rollup.meta(ob["text"])
    assert ob["text"].startswith("相册新增视频：VID_20241202_121818.mp4")
    assert m["created"] == str(int(T_OLD)) and m["taken"] == str(int(T_OLD)) and m["modified"] == str(int(T_OLD) + 42) and m["duration"] == "22"
    assert m["bytes"] == "5000000" and m["mime"] == "video/mp4" and m["path"] == "DCIM/Camera/"
    assert m["added"] == str(int(datetime(2026, 11, 14, 21, 56, tzinfo=CST).timestamp()))  # 进相册时间 = 观察发生时间，拍摄时间是文件时间
    assert ob["observed_at"] == datetime(2026, 11, 14, 21, 56, tzinfo=CST).timestamp()
    # 旧端（没有 modified_at / path）：照常出条，文件时间回退到拍摄时间
    old = render("photos", {"photo_id": "10", "media": "image", "name": "IMG_1.jpg", "taken_at": "2024-12-02T12:18:18+08:00", "width": 10, "height": 10})
    assert old["text"].startswith("相册新增照片：IMG_1.jpg") and "modified" not in rollup.meta(old["text"]) and rollup.meta(old["text"])["created"] == str(int(T_OLD))
    # 什么都没有的老条目：不加 [meta]
    bare = render("photos", {"photo_id": "11", "media": "image", "name": "IMG_2.jpg"})
    assert "[meta]" not in bare["text"]


def test_media_text_job_keeps_file_info_even_when_observed_at_is_the_transcribe_moment():
    job = {"kind": "audio", "name": "REC_1.m4a", "observed_at": int(T_OLD * 1000), "duration_ms": 61500, "fresh": True, "added_at": int(T_OLD * 1000) + 5000,
           "modified_at": int(T_OLD * 1000) + 61000, "mime": "audio/mp4", "size": 480_000}
    f = file_of(job)
    m = rollup.meta(fo.merge("录音「REC_1.m4a」，录于 2024-12-02 12:18，时长 1 分 1 秒。\n说的话：明天开会", f))
    assert m["created"] == str(int(T_OLD)) and m["added"] == str(int(T_OLD) + 5) and m["modified"] == str(int(T_OLD) + 61) and m["duration"] == "61"
    assert m["bytes"] == "480000" and m["mime"] == "audio/mp4"
    # 旧端的任务说明没有后四个键：只有文件时间和时长
    assert file_of({"kind": "audio", "name": "r", "observed_at": int(T_OLD * 1000), "duration_ms": 1000}) == {
        "created_at": int(T_OLD * 1000), "added_at": None, "modified_at": None, "size_bytes": None, "mime": None, "duration_ms": 1000}


# ---------- 读图、摘要、记忆抽取的提示词 ----------
async def test_image_prompt_has_the_file_line_and_rule(app, fake_llm, see, idle, monkeypatch):  # noqa: F811
    shot(app, "5", "示例同事\n示例课题汇报_20241127.pptx\n基于这版修改 明天下午发我", file_obj())
    seen = {}
    rendered = []
    describe = fo.describe

    def capture(observation, tz, **kw):
        line = describe(observation, tz, **kw)
        rendered.append((fo.of(observation), line))
        return line

    monkeypatch.setattr(fo, "describe", capture)

    def reply(messages, role, tools):
        assert step_of(messages) == "ingest_summarize/image"
        seen["system"] = messages[0]["content"]
        return finish(type="chat", sensitive="none", rows=[])

    fake_llm.responder = by_step(reply)
    await read_all(app)
    p = seen["system"]
    matching = [(info, line) for info, line in rendered if info["name"] == OLD_NAME and line and line in p]
    assert matching, "文件来源没有注入读图请求"
    info, _ = matching[0]
    assert {key: info[key] for key in ("created", "basis", "name", "bytes", "mime", "size", "app", "type")} == {
        "created": T_OLD, "basis": "created", "name": OLD_NAME, "bytes": 356000,
        "mime": "image/jpeg", "size": "1080x2400", "app": "com.tencent.mm", "type": "screenshot",
    }
    assert fo.guide().strip() and fo.guide() in p


async def test_old_client_image_still_reads_and_prompt_falls_back(app, fake_llm, see, idle):  # noqa: F811
    shot(app, "6", "王姐：周六见", None)  # 旧端：没有 file
    seen = {}

    def reply(messages, role, tools):
        seen["system"] = messages[0]["content"]
        return finish(type="chat", sensitive="none", rows=[{"text": "用户和王姐约了周六见面", "about_user": True}])

    fake_llm.responder = by_step(reply, lambda messages: finish(text="王姐：周六见", caption="微信聊天截图", sensitive="none"))
    assert (await read_all(app))["items"] == 1
    assert f"文件创建时间：2024-12-02 12:18（距今 {days_ago(T_OLD)} 天；端上没报文件时间，按观察到的时间算）" in seen["system"]


async def test_summarize_prompt_for_video_and_photo_rows_has_the_file_line(app, fake_llm):
    app.ingest.register_source("android.videos", platform="android", origin_kind="device")
    app.ingest.put_observations("android.videos", [{"kind": "video", "text": "视频「VID_1.mp4」，拍于 2024-12-02 12:18，时长 22 秒。\n里面说的：我明天下午三点去机场\n[meta] duration=22; name=VID_1.mp4",
                                                    "observed_at": T_OLD, "dedup_key": "video:1", "file": file_obj(mime="video/mp4")}])
    seen = []

    def reply(messages, role, tools):
        seen.append(messages[0]["content"] + json.dumps(messages[1:], ensure_ascii=False))
        return finish(rows=[])

    fake_llm.responder = reply
    app.ingest_summarizer.kicked = True
    await app.ingest.observations_to_items()
    p = "\n".join(seen)
    assert f"设备文件时间：2024-12-02 12:18（距今 {days_ago(T_OLD)} 天）；来源：视频" in p and "尺寸/时长：22 秒" in p and "我明天下午三点去机场" in p
    assert "不能确定事件时间" in p and "按 2024-12-02 算" not in p


# ---------- 主动判断、承诺扫描 ----------
def test_proactive_trigger_detail_carries_the_file_line_only_when_it_is_notable(app):
    tz = user_tz(app)
    now = time.time()
    fresh = now - 1800
    # 端上报了文件时间的新截图：触发详情里带这一行（提示词读得到）；旧端没报的新材料不加（时间本来就是新的）
    obs(app, "o_new", "android.photos", "photo", f"相册新增照片：IMG_9.jpg\n[meta] created={int(fresh)}; name=IMG_9.jpg; size=4000x3000; type=photo", observed_at=fresh)
    obs(app, "o_oldclient", "android.photos", "photo", "相册新增照片：IMG_8.jpg", observed_at=fresh)
    tr = app.proactive
    row = lambda i: app.db.one("SELECT id, source, kind, text, observed_at FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE id=?", (i,))  # noqa: E731
    assert "文件创建时间：" in tr._origin_tail(row("o_new")) and "来源：照片" in tr._origin_tail(row("o_new")) and "文件名：IMG_9.jpg" in tr._origin_tail(row("o_new"))
    assert tr._origin_tail(row("o_oldclient")) == ""
    # 旧材料（文件时间早过 7 天）一定带，并写明只当背景
    obs(app, "o_old", "android.photos", "photo", f"相册新增照片：IMG_1.jpg\n[meta] created={int(T_OLD)}; name=IMG_1.jpg; type=photo", observed_at=now - 1800)
    tail = tr._origin_tail(row("o_old"))
    assert f"（距今 {days_ago(T_OLD)} 天）" in tail and "旧材料，只当背景" in tail
    # 识图回来补进的触发：详情里也带
    o = row("o_new")
    assert tr.material_from_read({**o, "source": "android.screenshots"}, [{"text": "一张海边的照片"}]) == 1
    detail = app.db.one("SELECT detail FROM proactive_triggers WHERE origin='ingest:android.screenshots'")["detail"]
    assert "图片：一张海边的照片" in detail and "文件创建时间：" in detail and tz is not None


def test_old_days_policy_is_in_the_ingest_policy_file(app):
    o = {"kind": "image", "observed_at": T_OLD, "text": f"x\n[meta] created={int(T_OLD)}; type=screenshot"}
    assert fo.old_days() == 7 and "旧材料" in fo.describe(o, user_tz(app)) and fo.stale(o)
    assert not fo.stale({**o, "text": f"x\n[meta] created={int(time.time()) - 6 * DAY}"})
