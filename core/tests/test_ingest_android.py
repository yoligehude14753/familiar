# 安卓 device.data → observations（ingest/android.py，C0-2）：12 个源都落库、渲染文本与实体、去重、回填批进度、验证码抹掉、
# 能力上报登记源与授权、模块关着不落库。跑：uv run pytest tests/test_ingest_android.py
import pytest

from pam.ingest.device_data import SOURCES
from pam.ingest.android import KINDS, backfill_state, parse_time, render, scrub, source_id
from pam.entry.rpc import Rpc


class Conn:
    def __init__(self, node_ids=("phone-1",)):
        self.node_ids = set(node_ids)


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


@pytest.fixture
def on(app):
    app.modules.set("phone", True)  # device.data 归 phone 模块
    return app


def obs(app, src):
    return app.db.all("SELECT * FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source=? ORDER BY observed_at", (source_id(src),))


async def publish(app, source, items, **kw):
    return await rpc(app).call("device.data.publish", {"device_id": "phone-1", "source": source, "items": items, **kw}, Conn())


# 每个源一条手机真实形状的上报（同 Android 各 Watcher / 读命令单条）
FRAMES = {
    "contacts": {"contact_id": "12", "name": "张三", "phones": [{"number": "+86 138 0013 8000", "type": "mobile"}],
                 "emails": [{"address": "zs@example.com", "type": "work"}], "organization": "字节", "job_title": "PM", "note": "",
                 "starred": True, "last_updated": "2026-11-01T09:00:00+08:00", "change": "upsert"},
    "calendar": {"event_id": "7", "title": "产品评审", "start": "2026-11-12T14:00:00+08:00", "end": "2026-11-12T15:00:00+08:00",
                 "all_day": False, "location": "望京 SOHO", "calendar": "工作", "calendar_id": "1", "description": "带 PRD",
                 "recurring": False, "timezone": "Asia/Shanghai", "has_reminders": False, "reminders": [], "change": "upsert"},
    "sms": {"message_id": "sms:301", "thread_id": "5", "address": "10690000", "contact_name": None, "direction": "in",
            "body": "【某行】您的验证码是 482913，5 分钟内有效", "timestamp_local": "2026-11-09T20:01:00+08:00",
            "has_attachments": False, "attachment_ids": []},
    "call_log": {"call_id": "call:88", "number": "13800138000", "name": "张三", "type": "missed", "duration_s": 0,
                 "timestamp_local": "2026-11-09T18:00:00+08:00"},
    "notifications": {"key": "0|com.tencent.mm|1", "package": "com.tencent.mm", "app_name": "微信", "title": "李四", "text": "明天几点到？",
                      "conversation": "李四", "is_group": False, "messages": [{"sender": "李四", "text": "明天几点到？", "timestamp_local": "2026-11-09T21:00:00+08:00"}],
                      "category": "msg", "ongoing": False, "posted_at": "2026-11-09T21:00:00+08:00", "actions": [], "can_reply": True},
    "location": {"latitude": 39.99, "longitude": 116.48, "accuracy_m": 35.2, "timestamp_local": "2026-11-09T21:05:00+08:00", "stale": False},
    "battery": {"level": 14, "charging": False, "reason": "low"},
    "alarms": {"next_alarm_local": "2026-11-10T07:30:00+08:00", "next_alarm_app": "com.android.deskclock"},
    "reminders": {"reminder_id": "r1", "title": "取快递", "time": "2026-11-10T18:00:00+08:00", "event": "created", "timestamp_local": "2026-11-09T22:00:00+08:00"},
    "geofences": {"geofence_id": "g1", "label": "公司", "transition": "enter", "timestamp_local": "2026-11-09T09:00:00+08:00"},
    "health": {"metric": "steps", "value": 8200, "start": "2026-11-09T00:00:00+08:00", "end": "2026-11-09T23:59:59+08:00"},
    "screen": {"ts_ms": 1794258752074, "package": "com.tencent.mm", "app": "微信", "activity": "com.tencent.mm.ui.LauncherUI", "title": "文件传输助手",
               "summary": "[screen] 微信 · com.tencent.mm · 文件传输助手\n4 text \"验证码 482913\"\n9 edit \"支付密码\" = \"[redacted]\"",
               "nodes": 10, "redacted": 1, "digest": "sha1:ab"},
    "photos": {"photo_id": "1201", "media": "video", "name": "VID_20261110_191300.mp4", "mime": "video/mp4", "width": 1920, "height": 1080,
               "size": 52428800, "taken_at": "2026-11-10T19:13:00+08:00", "duration_ms": 75000, "album": "Camera", "source": "camera",
               "location": {"latitude": 18.224, "longitude": 109.512}, "change": "added"},
    "app_watch": {"kind": "order", "ts_ms": 1794258752074, "package": "com.taobao.taobao", "app": "淘宝", "order_id": "3912345678901234",
                  "title": "农夫山泉 饮用天然水 19L*1桶", "status": "派送中", "prev_status": "运输中"},
}


def test_every_source_has_a_kind_and_renders():
    assert set(FRAMES) == set(SOURCES) == set(KINDS)
    for src, item in FRAMES.items():
        o = render(src, item)
        assert o and o["kind"] == KINDS[src][0] and o["text"].strip(), src


async def test_fake_frames_become_observation_rows(on):
    for src, item in FRAMES.items():
        assert await publish(on, src, [item]) == {"accepted": 1}
    for src in SOURCES:
        rows = obs(on, src)
        assert len(rows) == 1, src
        assert rows[0]["device_id"] == "phone-1"
        s = on.ingest.get_source(source_id(src))
        assert s["platform"] == "android" and s["items_count"] == 1
        assert s["origin"] == f"{KINDS[src][1]}:android.{src}"
    c = obs(on, "contacts")[0]
    assert "张三" in c["text"] and "+86 138 0013 8000" in c["text"] and "字节" in c["text"]
    assert c["observed_at"] == parse_time("2026-11-01T09:00:00+08:00")
    assert '"person"' in c["entities"] and c["raw_ref"] == "row:android.contacts:12"
    e = obs(on, "calendar")[0]
    assert "产品评审" in e["text"] and "望京 SOHO" in e["text"]
    sms = obs(on, "sms")[0]
    assert "482913" not in sms["text"] and "[验证码]" in sms["text"] and sms["raw_ref"] == "msg:android:sms:301"
    assert "未接来电" in obs(on, "call_log")[0]["text"]
    n = obs(on, "notifications")[0]
    assert "微信" in n["text"] and "明天几点到" in n["text"]
    assert on.ingest.get_source("android.notifications")["origin"] == "message:android.notifications"


async def test_resend_is_deduplicated(on):
    item = FRAMES["sms"]
    await publish(on, "sms", [item])
    await publish(on, "sms", [item], mode="backfill")  # 回填又报一遍同一条
    assert len(obs(on, "sms")) == 1
    changed = {**FRAMES["contacts"], "last_updated": "2026-11-05T09:00:00+08:00", "note": "新备注"}
    await publish(on, "contacts", [FRAMES["contacts"], FRAMES["contacts"], changed])
    assert len(obs(on, "contacts")) == 2  # 同一版本只记一次，改过的记新一条


async def test_backfill_batches_and_done(on):
    batch = [{**FRAMES["call_log"], "call_id": f"call:{i}", "timestamp_local": f"2026-10-{10 + i:02d}T10:00:00+08:00"} for i in range(5)]
    seen = []
    on.bus.observe(lambda ev: seen.append(ev) if ev["event"] == "device.data" else None)
    await publish(on, "call_log", batch[:3], mode="backfill")
    assert backfill_state(on, "call_log")["phone-1"]["state"] == "running"
    await publish(on, "call_log", batch[3:], mode="backfill", done=True)
    assert backfill_state(on, "call_log")["phone-1"]["state"] == "done"
    await publish(on, "call_log", [], mode="backfill", done=True)  # 空的收尾批也行
    assert len(obs(on, "call_log")) == 5
    assert on.ingest.get_source("android.call_log")["items_count"] == 5
    assert all(ev["seq"] is None for ev in seen)  # 回填批不写 events 表、不触发用户 hook
    await publish(on, "call_log", [{**FRAMES["call_log"], "call_id": "call:99"}])
    assert backfill_state(on, "call_log")["phone-1"]["state"] == "done"  # 增量不改回填进度
    assert len(obs(on, "call_log")) == 6


async def test_deletes_are_recorded(on):
    await publish(on, "contacts", [{"contact_id": "12", "change": "delete", "deleted_at": "2026-11-09T10:00:00+08:00"}])
    await publish(on, "calendar", [{"event_id": "7", "change": "delete"}])
    assert "删除" in obs(on, "contacts")[0]["text"] and "删除" in obs(on, "calendar")[0]["text"]


async def test_capabilities_register_sources_with_permission(on):
    caps = {s: {"description": "", "emits_proactively": True, "supports_backfill": s in ("contacts", "calendar", "sms", "call_log"),
                "is_permission_granted": s != "sms"} for s in SOURCES}
    await rpc(on).call("client.register_capabilities", {"client_id": "phone-1", "platform": "android", "capabilities": {"data_sources": caps}})
    assert {s["source"] for s in on.ingest.sources()} >= {f"android.{s}" for s in SOURCES}
    assert on.ingest.get_source("android.sms")["permission"] == "denied"
    assert on.ingest.get_source("android.contacts")["permission"] == "granted"
    caps["sms"]["is_permission_granted"] = True  # 用户后来给了短信权限
    await rpc(on).call("client.register_capabilities", {"client_id": "phone-1", "capabilities": {"data_sources": caps}})
    assert on.ingest.get_source("android.sms")["permission"] == "granted"


async def test_read_disabled_or_module_off_says_off_not_ok(on):
    """T-113：读取关 / 数据来源模块关时不回成功，回 source_off；增量队列的序号不前移、回填进度不记、事件不发"""
    from pam.base.rpc_base import RpcError

    seen = []
    on.bus.observe(lambda ev: seen.append(ev) if ev["event"] == "device.data" else None)
    await publish(on, "sms", [FRAMES["sms"]])
    on.ingest.set_switches("android.sms", read_enabled=False)
    for kw in ({}, {"queue": "q1", "seqs": [1]}, {"mode": "backfill", "done": True}):
        with pytest.raises(RpcError) as e:
            await publish(on, "sms", [{**FRAMES["sms"], "message_id": "sms:302"}], **kw)
        assert e.value.code == "source_off"
    assert len(obs(on, "sms")) == 1 and len(seen) == 1
    assert on.db.kv_get("device_data.seq:phone-1:sms") is None
    assert "phone-1" not in backfill_state(on, "sms")
    on.ingest.set_switches("android.sms", read_enabled=True)  # 重开：这条再报就收（关着期间的手机端已丢，不补）
    assert (await publish(on, "sms", [{**FRAMES["sms"], "message_id": "sms:303"}], queue="q1", seqs=[2]))["acked_seq"] == 2
    on.modules.set("ingest", False)
    with pytest.raises(RpcError) as e:
        await publish(on, "battery", [FRAMES["battery"]])
    assert e.value.code == "source_off" and obs(on, "battery") == []


async def test_one_phone_switched_off_only_that_phone(on):
    """T-358：数据源页按设备关掉一台手机的这个来源，只那台回 source_off，别的手机照收"""
    from pam.base.rpc_base import RpcError

    await publish(on, "sms", [FRAMES["sms"]])
    on.ingest.set_device_switch("android.sms", "phone-1", False)
    with pytest.raises(RpcError) as e:
        await publish(on, "sms", [{**FRAMES["sms"], "message_id": "sms:304"}])
    assert e.value.code == "source_off"
    devs = on.ingest.devices("android.sms")
    assert [(d["device_id"], d["read_enabled"], d["observations"]) for d in devs] == [("phone-1", False, 1)]
    on.ingest.set_device_switch("android.sms", "phone-1", True)
    await publish(on, "sms", [{**FRAMES["sms"], "message_id": "sms:305"}])


async def test_source_off_is_logged_rate_limited_with_cause(on, caplog):
    """11-19：手机被回 source_off 停采 4 小时，Core 没留任何日志。三种触发各记一条（设备、来源、原因），同一路 5 分钟内不重复"""
    import logging

    from pam.base.rpc_base import RpcError
    from pam.ingest import device_data

    device_data._off_logged.clear()
    await publish(on, "sms", [FRAMES["sms"]])

    async def off():
        with pytest.raises(RpcError):
            await publish(on, "sms", [{**FRAMES["sms"], "message_id": "sms:900"}])

    caplog.set_level(logging.WARNING, logger="pam.device_data")
    on.ingest.set_switches("android.sms", read_enabled=False)
    await off()
    await off()  # 限频：同一路只一条
    on.ingest.set_switches("android.sms", read_enabled=True)
    on.ingest.set_device_switch("android.sms", "phone-1", False)
    await off()
    on.ingest.set_device_switch("android.sms", "phone-1", True)
    on.modules.set("ingest", False)
    await off()
    msgs = [r.getMessage() for r in caplog.records if r.name == "pam.device_data"]
    assert len(msgs) == 3, msgs
    for why in ("source_read_off", "device_read_off", "module_off"):
        assert any(f"原因={why}" in m and "node=phone-1" in m and "source=sms" in m for m in msgs), (why, msgs)


async def test_new_phone_history_is_not_stored_twice(on):
    """T-358：换了手机，旧手机读过的短信、通话、联系人、相册在新手机上行号都不一样，按内容认出是同一条，不再入库、不再摘要；
    升级前按行号存的那一条，手机再报也认得"""
    srcs = ("sms", "call_log", "contacts", "photos")
    for s in srcs:
        await publish(on, s, [FRAMES[s]], mode="backfill")
    before = {s: len(obs(on, s)) for s in srcs}
    renumbered = {"sms": {"message_id": "sms:9001"}, "call_log": {"call_id": "call:9001"}, "contacts": {"contact_id": "9001", "last_updated": "2026-11-12T08:00:00+08:00"},
                  "photos": {"photo_id": "9001"}}
    for s in srcs:
        await rpc(on).call("device.data.publish", {"device_id": "phone-2", "source": s, "items": [{**FRAMES[s], **renumbered[s]}], "mode": "backfill"},
                           Conn(("phone-2",)))
    assert {s: len(obs(on, s)) for s in srcs} == before


async def test_store_failure_is_not_acked(on, monkeypatch):
    """T-113：落库出错回 store_failed，序号不前移（手机下次重发），来源标 error；修好后重发照收"""
    from pam.base.rpc_base import RpcError

    real = on.ingest.put_observations

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(on.ingest, "put_observations", boom)
    with pytest.raises(RpcError) as e:
        await publish(on, "sms", [FRAMES["sms"]], queue="q1", seqs=[1])
    assert e.value.code == "store_failed"
    assert on.db.kv_get("device_data.seq:phone-1:sms") is None
    assert on.ingest.get_source("android.sms")["state"] == "error"
    monkeypatch.setattr(on.ingest, "put_observations", real)
    assert (await publish(on, "sms", [FRAMES["sms"]], queue="q1", seqs=[1]))["acked_seq"] == 1
    assert len(obs(on, "sms")) == 1


def test_scrub_and_parse_time():
    assert scrub("验证码：123456，请勿泄露") == "验证码：[验证码]，请勿泄露"
    assert scrub("837261 是你的验证码") == "[验证码] 是你的验证码"
    assert scrub("明天下午 3 点 1 号楼见") == "明天下午 3 点 1 号楼见"
    assert parse_time("2026-11-05") == parse_time("2026-11-05T00:00:00+00:00")
    assert parse_time(1762700000000) == 1762700000.0
    assert parse_time("not a time") is None


def test_screen_summary_keeps_redaction_and_dedupes_by_digest():
    o = render("screen", FRAMES["screen"])
    assert o["kind"] == "screen" and o["text"].startswith("[screen] 微信")
    assert "[redacted]" in o["text"] and "482913" not in o["text"]
    assert o["entities"] == [{"type": "app", "value": "微信"}] and o["dedup_key"] == "screen:com.tencent.mm:sha1:ab"


def test_photo_video_renders_with_duration_and_place():
    o = render("photos", FRAMES["photos"])
    assert o["text"].startswith("相册新增视频：VID_20261110_191300.mp4")
    assert "时长 1 分 15 秒" in o["text"] and "地点 18.224, 109.512" in o["text"]
    assert o["dedup_key"] == "photo:VID_20261110_191300.mp4:2026-11-10T19:13:00+08:00:1920x1080"
    assert {"type": "place", "value": "18.224,109.512"} in o["entities"]
    img = render("photos", {"photo_id": "9", "media": "image", "name": "IMG_1.jpg", "taken_at": "2026-11-10T10:00:00+08:00"})
    assert img["text"].startswith("相册新增照片：IMG_1.jpg") and "时长" not in img["text"]


async def test_backfill_partial_is_not_done(on):
    """A14：MIUI 没给「通知类短信」时手机读到底了也不算回填完，记 partial 和原因；之后权限补上重报，done 才算完"""
    item = FRAMES["sms"]
    await publish(on, "sms", [item], mode="backfill", done=True, partial="notification_sms_hidden")
    st = backfill_state(on, "sms")["phone-1"]
    assert st["state"] == "partial" and st["reason"] == "notification_sms_hidden"
    await publish(on, "sms", [], mode="backfill", done=True)
    assert backfill_state(on, "sms")["phone-1"]["state"] == "done"
