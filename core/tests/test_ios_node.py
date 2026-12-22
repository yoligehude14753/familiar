# iPhone 节点的 Core 侧（docs/design/ios-node.md）：platform=ios 能登录登记成手机、能力上报登记 ios.* 源、device.data 落成 ios.<源>、
# 相册是图片内容源 ios.photos、首屏和数据源页认得、日历 / 通讯录写入能路由到报了命令的 iPhone；APNs 推送（pam.apns）用假 APNs 验。
# 跑：uv run pytest tests/test_ios_node.py
import asyncio
import base64
import json

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from pam.tools.computer import clipboard as clipboard_tool
from pam.mesh import nodes
from pam.identity.auth import PLATFORMS, default_family
from pam.conf.config import load_config
from pam.ingest import images
from pam.entry.rpc import Rpc

IPHONE = "ios-a1b2c3"
TOKEN = "ab" * 32


class Conn:
    def __init__(self, node_ids=(IPHONE,), platform="ios"):
        self.node_ids = set(node_ids)
        self.platform = platform
        self.who = {"node_id": next(iter(node_ids)), "platform": platform}


def phone_pick(app, device_id, command=None):
    """手机工具 / 对外发送的选法：Android，加上报了 command 的 iPhone。"""
    return nodes.pick(app, platforms=nodes.PHONES if command else ("android",), need_cmds={"ios": (command,)} if command else None, device_id=device_id)


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


@pytest.fixture
def on(app):
    app.modules.set("phone", True)
    return app


CAPS = {"calendar": {"is_permission_granted": True}, "reminders": {"is_permission_granted": True}, "contacts": {"is_permission_granted": False},
        "location": {"is_permission_granted": True}, "photos": {"is_permission_granted": True},
        "sms": {"is_permission_granted": True}}  # iPhone 不该报短信；报了也不登记


async def iphone(app, commands=None):
    dc = {c: {"description": c} for c in (commands or [])}
    await rpc(app).call("client.register_capabilities", {"client_id": IPHONE, "platform": "ios", "display_name": "我的 iPhone",
                                                         "capabilities": {"data_sources": CAPS, "device_commands": dc}}, None)


# ---------- 平台 ----------

async def test_ios_is_a_phone_platform(on):
    assert "ios" in PLATFORMS and default_family("ios") == "phone"
    await iphone(on)
    d = on.db.one("SELECT platform, device_family FROM devices WHERE node_id=?", (IPHONE,))
    assert d["platform"] == "ios" and d["device_family"] == "phone"


async def test_data_sources_only_report_keeps_node_commands(on):
    """iPhone 的命令走 node.register，能力上报只带 data_sources：不能把已登记的命令清空。"""
    c = Conn()
    await rpc(on).call("node.register", {"node_id": IPHONE, "display_name": "我的 iPhone", "platform": "ios",
                                         "commands": [{"name": "calendar.search", "description": "查日程"}]}, None)
    await rpc(on).call("client.register_capabilities", {"client_id": IPHONE, "platform": "ios", "capabilities": {"data_sources": CAPS}}, c)
    assert on.ingest.get_source("ios.calendar") is not None
    n = on.db.one("SELECT commands FROM nodes WHERE node_id=?", (IPHONE,))
    assert "calendar.search" in json.loads(n["commands"])


# ---------- 数据源 ----------

async def test_capabilities_register_ios_sources(on):
    await iphone(on)
    got = {s["source"]: s for s in on.ingest.sources() if s["source"].startswith("ios.")}
    assert set(got) == {"ios.calendar", "ios.reminders", "ios.contacts", "ios.location", "ios.photos"}
    assert all(s["platform"] == "ios" for s in got.values())
    assert got["ios.contacts"]["permission"] == "denied" and got["ios.calendar"]["permission"] == "granted"
    assert got["ios.photos"]["origin"].startswith("image")
    assert on.ingest.get_source("android.sms") is None and on.ingest.get_source("ios.sms") is None
    assert images.is_source("ios.photos") and not images.is_source("ios.calendar")


async def test_device_data_from_iphone_lands_as_ios_sources(on):
    await iphone(on)
    c = Conn()

    async def pub(source, items):
        return await rpc(on).call("device.data.publish", {"device_id": IPHONE, "source": source, "items": items}, c)

    await pub("calendar", [{"event_id": "E1", "title": "产品评审", "start": "2026-11-12T14:00:00+08:00", "end": "2026-11-12T15:00:00+08:00",
                            "all_day": False, "location": "会议室 A", "calendar": "工作", "change": "upsert"}])
    await pub("reminders", [{"reminder_id": "R1", "title": "交房租", "due": "2026-11-15T09:00:00+08:00", "completed": False, "list": "生活",
                             "last_updated": "2026-11-12T08:00:00+08:00"},
                            {"reminder_id": "R2", "title": "买牛奶", "completed": True, "completed_at": "2026-11-12T09:00:00+08:00",
                             "last_updated": "2026-11-12T09:00:00+08:00"}])
    await pub("location", [{"latitude": 31.23, "longitude": 121.47, "accuracy_m": 65, "timestamp_local": "2026-11-12T10:00:00+08:00"}])
    await pub("sms", [{"message_id": "x", "body": "hi", "direction": "in", "timestamp_local": "2026-11-12T10:00:00+08:00"}])

    def rows(sid):
        return on.db.all("SELECT kind, text, raw_ref FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source=? ORDER BY observed_at", (sid,))

    cal = rows("ios.calendar")
    assert len(cal) == 1 and cal[0]["kind"] == "event" and cal[0]["text"].startswith("日程：产品评审") and cal[0]["raw_ref"] == "row:ios.calendar:E1"
    rem = rows("ios.reminders")
    texts = {r["text"] for r in rem}
    assert "提醒事项：交房租；到期：2026-11-15T09:00:00+08:00；清单：生活" in texts
    assert any(t.startswith("提醒事项：买牛奶") and "已完成" in t for t in texts)
    assert rows("ios.location")[0]["text"].startswith("位置：31.23, 121.47")
    assert rows("ios.sms") == [] and rows("android.sms") == []  # iPhone 不收短信源
    assert rows("android.calendar") == []


async def test_first_screen_reads_ios_sources(on):
    await iphone(on)
    assert on.first_screen.label("ios.photos") == "iPhone 照片" and on.first_screen.label("ios.reminders") == "iPhone 提醒事项"
    await rpc(on).call("device.data.publish", {"device_id": IPHONE, "source": "reminders", "items": [
        {"reminder_id": "R1", "title": "交房租", "completed": False, "last_updated": "2026-11-12T08:00:00+08:00"},
        {"reminder_id": "R2", "title": "买牛奶", "completed": True, "last_updated": "2026-11-12T09:00:00+08:00"}]}, Conn())
    got = {s["source"]: (s["label"], s["observations"]) for s in on.first_screen.sources()}
    assert got["ios.reminders"] == ("iPhone 提醒事项", 2)


async def test_sources_forget_ios_source(on):
    await iphone(on)
    await rpc(on).call("device.data.publish", {"device_id": IPHONE, "source": "location", "items": [
        {"latitude": 1.0, "longitude": 2.0, "timestamp_local": "2026-11-12T10:00:00+08:00"}]}, Conn())
    assert on.db.one("SELECT COUNT(*) AS n FROM observations WHERE source='ios.location'")["n"] == 1
    await rpc(on).call("sources.forget", {"source": "ios.location"})
    assert on.db.one("SELECT COUNT(*) AS n FROM observations WHERE source='ios.location'")["n"] == 0
    listed = await rpc(on).call("sources.list", {})
    assert {s["platform"] for s in listed["sources"] if s["source"].startswith("ios.")} == {"ios"}


# ---------- 写入路由 ----------

async def test_outward_routes_to_iphone_only_for_declared_commands(on):
    await iphone(on, ["calendar.events.create", "reminder.set", "contacts.search"])
    on.nodes.attach(IPHONE, lambda m: None)
    assert phone_pick(on, None, "calendar.events.create").node_id == IPHONE
    assert phone_pick(on, None, "reminder.set").node_id == IPHONE
    nid, err = phone_pick(on, None, "message.send")  # iPhone 发不了短信：不会被选去发
    assert nid is None and "没有可用的手机" in err


async def test_phone_tools_route_to_iphone_for_declared_commands(on):
    """位置 / 围栏 / 提醒这些手机工具（mobile_tools）和剪贴板也认报了命令的 iPhone，Core 不按平台分岔。"""
    await iphone(on, ["location.get", "geofence.set", "reminder.snooze", "clipboard.get"])
    on.nodes.attach(IPHONE, lambda m: None)
    node, err = phone_pick(on, None, "geofence.set")
    assert err is None and node["node_id"] == IPHONE
    node, err = phone_pick(on, IPHONE, "reminder.snooze")
    assert err is None and node["node_id"] == IPHONE
    node, err = phone_pick(on, IPHONE, "accessibility.tap")  # 没报的命令：不当手机用
    assert err and "没有上报命令 accessibility.tap" in err
    assert phone_pick(on, None).node is None  # 不给命令只认 Android
    assert nodes.pick(on, platforms=clipboard_tool.PLATFORMS, ordered=True).node_id == IPHONE


async def test_iphone_geofence_and_health_events_land(on):
    await iphone(on)
    c = Conn()
    await rpc(on).call("device.data.publish", {"device_id": IPHONE, "source": "geofences", "items": [
        {"id": "gf_1", "label": "公司", "event": "enter", "timestamp_local": "2026-11-12T09:00:00+08:00", "latitude": 31.23, "longitude": 121.47}]}, c)
    await rpc(on).call("device.data.publish", {"device_id": IPHONE, "source": "health", "items": [
        {"metric": "steps", "value": 4200, "unit": "count", "period_start": "2026-11-12T00:00:00+08:00", "period_end": "2026-11-12T10:00:00+08:00"}]}, c)
    fence = on.db.all("SELECT kind, text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source='ios.geofences'")
    assert len(fence) == 1 and fence[0]["kind"] == "geofence" and fence[0]["text"].startswith("地点提醒：")
    health = on.db.all("SELECT kind, text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source='ios.health'")
    assert len(health) == 1 and health[0]["kind"] == "health" and health[0]["text"].startswith("健康：")


# ---------- APNs ----------

def p8(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    f = tmp_path / "AuthKey_TEST.p8"
    f.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return key, f


class FakeApns:
    def __init__(self, replies=None):
        self.calls: list[tuple[str, dict, dict]] = []
        self.replies = list(replies or [])

    async def __call__(self, url, headers, body):
        self.calls.append((url, headers, json.loads(body)))
        return self.replies.pop(0) if self.replies else (200, {})


@pytest.fixture
def apns(on, tmp_path):
    key, f = p8(tmp_path)
    on.cfg.apns = {"key_file": str(f), "key_id": "ABC123DEFG", "team_id": "TEAM123456", "topic": "dev.yoli.pam.ios"}
    fake = FakeApns()
    on.apns._transport = fake
    on.apns.key = key
    on.apns.fake = fake
    return on


async def settle(app):
    for _ in range(5):
        await asyncio.sleep(0)
    if app.apns._tasks:
        await asyncio.gather(*list(app.apns._tasks))


def verify_jwt(token: str, key) -> dict:
    def d(s):
        return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))

    h, c, s = token.split(".")
    raw = d(s)
    sig = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    key.public_key().verify(sig, f"{h}.{c}".encode(), ec.ECDSA(hashes.SHA256()))
    return {"header": json.loads(d(h)), "claims": json.loads(d(c))}


async def test_apns_register_rpc_and_device_removal(apns):
    await iphone(apns)
    r = await rpc(apns).call("push.apns.register", {"token": TOKEN, "env": "sandbox"}, Conn())
    assert r["configured"] is True and r["devices"] == 1
    with pytest.raises(Exception):
        await rpc(apns).call("push.apns.register", {"token": "not-hex", "env": "sandbox"}, Conn())
    with pytest.raises(Exception):  # 不能替别的设备登记
        await rpc(apns).call("push.apns.register", {"node_id": "someone-else", "token": TOKEN, "env": "sandbox"}, Conn())
    await rpc(apns).call("devices.remove", {"node_id": IPHONE})
    assert apns.apns.devices() == []


async def test_apns_approval_push_has_actions_and_signed_token(apns):
    apns.apns.register(IPHONE, TOKEN, "sandbox")
    apns.bus.emit("approval.requested", {"approval_id": "apr_1", "status": "pending", "session_id": "ses_9", "source": {"kind": "chat"},
                                         "card": {"kind": "send", "channel": "email", "recipient": "a@example.com", "body": "周五见"},
                                         "push": {"cls": "blocked", "alert": True}})
    await settle(apns)
    [(url, headers, body)] = apns.apns.fake.calls
    assert url == f"https://api.sandbox.push.apple.com/3/device/{TOKEN}"
    assert headers["apns-topic"] == "dev.yoli.pam.ios" and headers["apns-push-type"] == "alert" and headers["apns-collapse-id"] == "apr:apr_1"
    jwt = verify_jwt(headers["authorization"].removeprefix("bearer "), apns.apns.key)
    assert jwt["header"] == {"alg": "ES256", "kid": "ABC123DEFG"} and jwt["claims"]["iss"] == "TEAM123456"
    aps = body["aps"]
    assert "category" not in aps and aps["sound"] == "default" and "badge" not in aps  # 通知不带按钮（规矩《审批卡》）
    assert "a@example.com" in aps["alert"]["body"]
    assert body["familiar"] == {"kind": "approval", "approval_id": "apr_1", "session_id": "ses_9", "payment": False}


async def test_apns_live_activity_starts_for_plain_approvals(apns):
    """登记了实时活动 token 的 iPhone：待批的审批另推一条开始实时活动；付款、危险命令不推；实时活动 token 失效只丢它。"""
    live = "cd" * 32
    r = await rpc(apns).call("push.apns.register", {"token": TOKEN, "env": "sandbox", "live_token": live}, Conn())
    assert r["devices"] == 1
    apns.bus.emit("approval.requested", {"approval_id": "apr_l", "status": "pending", "card": {"kind": "send", "recipient": "a@example.com", "body": "周五见"},
                                         "push": {"cls": "blocked", "alert": True}})
    await settle(apns)
    calls = apns.apns.fake.calls
    assert len(calls) == 2
    (url, h, body), = [c for c in calls if c[1]["apns-push-type"] == "liveactivity"]
    assert url.endswith(f"/3/device/{live}") and h["apns-topic"] == "dev.yoli.pam.ios.push-type.liveactivity"
    aps = body["aps"]
    assert aps["event"] == "start" and aps["attributes-type"] == "ApprovalAttributes" and aps["attributes"] == {"approvalId": "apr_l"}
    assert aps["content-state"]["status"] == "pending" and "a@example.com" in aps["content-state"]["body"] and aps["stale-date"] > aps["timestamp"]
    apns.apns.fake.calls.clear()
    apns.bus.emit("approval.requested", {"approval_id": "apr_p", "status": "pending", "payment": True, "card": {"kind": "payment"},
                                         "push": {"cls": "blocked", "alert": True}})
    apns.bus.emit("approval.requested", {"approval_id": "apr_d", "status": "pending", "card": {"kind": "danger", "command": "rm -rf x"},
                                         "push": {"cls": "blocked", "alert": True}})
    await settle(apns)
    assert all(c[1]["apns-push-type"] == "alert" for c in apns.apns.fake.calls) and len(apns.apns.fake.calls) == 2
    apns.apns.fake.calls.clear()
    apns.apns.fake.replies = [(410, {"reason": "Unregistered"})]
    out = await apns.apns.deliver(apns.apns.build_live("approval.requested", {"approval_id": "apr_x", "card": {}, "push": {"alert": True}}))
    assert out["dropped"] == 1 and apns.apns.devices(live=True) == [] and len(apns.apns.devices()) == 1


async def test_apns_payment_notification_has_no_buttons(apns):
    apns.apns.register(IPHONE, TOKEN, "production")
    apns.bus.emit("approval.requested", {"approval_id": "apr_2", "status": "pending", "payment": True,
                                         "card": {"kind": "payment", "merchant": "某店", "rows": [{"key": "amount", "value": "¥25.80"}]},
                                         "push": {"cls": "blocked", "alert": True}})
    await settle(apns)
    [(url, _h, body)] = apns.apns.fake.calls
    assert url.startswith("https://api.push.apple.com/")
    assert "category" not in body["aps"] and "¥25.80" in body["aps"]["alert"]["body"] and body["familiar"]["payment"] is True


async def test_apns_danger_reminds_without_buttons(apns):
    """危险命令（T-041）：通知只提醒，不带允许 / 拒绝按钮，正文是设备和命令第一行"""
    apns.apns.register(IPHONE, TOKEN, "sandbox")
    apns.bus.emit("approval.requested", {"approval_id": "apr_3", "status": "pending",
                                         "card": {"kind": "danger", "command": "rm -rf ~/Downloads/old\necho done", "device_display": "书房的电脑"},
                                         "push": {"cls": "blocked", "alert": True}})
    await settle(apns)
    [(_u, _h, body)] = apns.apns.fake.calls
    assert "category" not in body["aps"]
    assert body["aps"]["alert"]["body"].startswith("书房的电脑：rm -rf ~/Downloads/old") and "echo done" not in body["aps"]["alert"]["body"]


async def test_apns_follows_push_stamp_and_merges(apns):
    apns.apns.register(IPHONE, TOKEN, "production")
    apns.bus.emit("bot_message", {"session_id": "main", "message_id": "m1", "notify_body": "不推的", "source": "proactive", "push": None})
    apns.bus.emit("bot_message", {"session_id": "main", "message_id": "m2", "notify_body": "第一条", "source": "proactive",
                                  "push": {"cls": "urgent", "alert": True}})
    apns.bus.emit("bot_message", {"session_id": "main", "message_id": "m3", "notify_body": "第二条，间隔内", "source": "proactive",
                                  "push": {"cls": "urgent", "alert": False}})
    await settle(apns)
    calls = apns.apns.fake.calls
    assert [c[2]["familiar"]["message_id"] for c in calls] == ["m2", "m3"]  # push=None 的不发
    assert all(c[1]["apns-collapse-id"] == "s:main" for c in calls)  # 同一会话合成一条
    quiet = calls[1][2]["aps"]
    assert "sound" not in quiet and quiet["interruption-level"] == "passive" and calls[1][1]["apns-priority"] == "5"
    # 带标签的（Familiar 自己发起的那几类）：标题就是标签那一行，不是任务名 / 助理名
    apns.bus.emit("bot_message", {"session_id": "main", "message_id": "m4", "notify_body": "冲突修完了", "notify_title": "别的名字", "source": "proactive",
                                  "label": {"kind": "goal", "cat": "目标", "text": "目标 · 修完冲突 · 等你定"}, "push": {"cls": "urgent", "alert": True}})
    await settle(apns)
    assert apns.apns.fake.calls[-1][2]["aps"]["alert"] == {"title": "目标 · 修完冲突 · 等你定", "body": "冲突修完了"}


async def test_apns_stamp_decides_with_android_rules(apns):
    """不手写 push：经 push.stamp 判（和 Android 同一个判定）——待批的审批推，自动放行的不推。"""
    apns.apns.register(IPHONE, TOKEN, "production")
    apns.bus.emit("approval.requested", {"approval_id": "apr_3", "status": "pending", "card": {"kind": "generic", "title": "删除文件"}})
    apns.bus.emit("approval.requested", {"approval_id": "apr_4", "status": "approved", "auto": True, "card": {"kind": "generic"}})
    await settle(apns)
    assert [c[2]["familiar"]["approval_id"] for c in apns.apns.fake.calls] == ["apr_3"]


async def test_apns_dismiss_after_decided(apns):
    apns.apns.register(IPHONE, TOKEN, "production")
    apns.bus.emit("approval.requested", {"approval_id": "apr_5", "status": "pending", "card": {"kind": "generic", "title": "x"},
                                         "push": {"cls": "blocked", "alert": True}})
    await settle(apns)
    apns.bus.emit("approval.decided", {"approval_id": "apr_5", "status": "approved"})
    apns.bus.emit("approval.decided", {"approval_id": "apr_never_pushed", "status": "approved"})
    await settle(apns)
    assert len(apns.apns.fake.calls) == 2
    _u, h, body = apns.apns.fake.calls[1]
    assert h["apns-push-type"] == "background" and body == {"aps": {"content-available": 1}, "familiar": {"dismiss": ["apr:apr_5"]}}


async def test_apns_drops_dead_tokens_and_reports_bad_key(apns):
    apns.apns.register(IPHONE, TOKEN, "production")
    apns.apns.register("ios-2", "cd" * 32, "production")
    apns.apns.fake.replies = [(410, {"reason": "Unregistered"}), (403, {"reason": "InvalidProviderToken"})]
    msg = apns.apns.build("bot_message", {"session_id": "main", "message_id": "m", "notify_body": "x", "push": {"cls": "asked", "alert": True}})
    out = await apns.apns.deliver(msg)
    assert out == {"sent": 0, "failed": 1, "dropped": 1}
    assert [d["node_id"] for d in apns.apns.devices()] == ["ios-2"]
    st = await rpc(apns).call("push.apns.status", {})
    assert "Apple Push Notifications service" in st["error"]
    apns.apns.fake.replies = [(403, {"reason": "BadEnvironmentKeyInToken"}), (200, {})]
    apns.apns.register("ios-3", "ef" * 32, "production")
    out = await apns.apns.deliver(msg)
    assert out == {"sent": 1, "failed": 1, "dropped": 0} and len(apns.apns.devices()) == 2  # 环境不对不删 token
    assert "production 环境" in apns.apns.error and "Sandbox & Production" in apns.apns.error


async def test_apns_not_configured_sends_nothing(on):
    on.apns.register(IPHONE, TOKEN, "production")
    fake = FakeApns()
    on.apns._transport = fake
    msg = on.apns.build("bot_message", {"session_id": "main", "message_id": "m", "notify_body": "x", "push": {"cls": "asked", "alert": True}})
    assert (await on.apns.deliver(msg))["sent"] == 0 and fake.calls == []
    assert on.apns.status()["configured"] is False


def test_config_reads_apns_section(tmp_path):
    d = tmp_path / "pam"
    load_config(d)
    cfg_file = d / "config.toml"
    cfg_file.write_text(cfg_file.read_text() + '\n[apns]\nkey_file = "~/.pam/AuthKey_X.p8"\nkey_id = "X"\nteam_id = "T"\n')
    cfg = load_config(d)
    assert cfg.apns == {"key_file": "~/.pam/AuthKey_X.p8", "key_id": "X", "team_id": "T"}
    assert not [w for w in cfg.config_warnings if "apns" in w]  # 认识的段：不报「不是 Familiar 认识的配置段」
