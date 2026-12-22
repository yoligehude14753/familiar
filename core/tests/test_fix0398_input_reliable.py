# 0.3.9.13 推过来的输入不丢、来源被监控（FAMILIAR 主动性设计 §2）：
#   手机断线期间攒在持久队列里的上报，连上后按序补传，回应丢了重发也不重复（device.data.publish 的 queue / seqs）；
#   来源超过预期间隔先自愈，修不好在主聊天说一次，恢复后不再提；端上说一切正常的（夜里真没通知）不出声；sources.health 看得到各来源状态。
# 跑：cd core && PYTHONPATH=src:../diary/src .venv/bin/python -m pytest tests/test_fix0398_input_reliable.py
from __future__ import annotations

import json
import time

import pytest

from conftest import mk
from pam.ingest import source_health
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.ingest.source_health import HEAL_WAIT_S, SourceHealth
from pam.initiative import proactive_settings, restraint
from test_proactive_exits import at


class Conn:
    def __init__(self, node_ids=("phone-1",)):
        self.node_ids = set(node_ids)


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


@pytest.fixture
def on(app):
    app.modules.set("phone", True)
    app.device_events = []  # device.data 只在进程内传（不写 events 表）：用进程内观察者数发了几次
    app.bus.observe(lambda ev: ev["event"] == "device.data" and app.device_events.append(ev))
    return app


def notif(i: int) -> dict:
    return {"key": f"0|com.tencent.mm|{i}", "package": "com.tencent.mm", "app_name": "微信", "title": "李四", "text": f"第 {i} 条消息",
            "category": "msg", "ongoing": False, "posted_at": f"2026-11-11T04:{30 + i:02d}:00+08:00"}


async def publish(app, items, seqs, queue="q1"):
    return await rpc(app).call("device.data.publish", {"device_id": "phone-1", "source": "notifications", "items": items, "seqs": seqs, "queue": queue}, Conn())


def notif_obs(app):
    return [r["text"] for r in app.db.all("SELECT text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source='android.notifications' ORDER BY observed_at")]


def events(app):
    return app.device_events


async def test_offline_backlog_arrives_once_in_order_even_when_ack_was_lost(on):
    app = on
    backlog = [notif(i) for i in range(1, 6)]  # 断线期间手机攒下 5 条，序号 1..5
    r = await publish(app, backlog[:3], [1, 2, 3])
    assert r == {"accepted": 3, "duplicates": 0, "acked_seq": 3}
    # 回应丢了，手机原样重发同一批，又带上后面两条
    r = await publish(app, backlog, [1, 2, 3, 4, 5])
    assert r == {"accepted": 2, "duplicates": 3, "acked_seq": 5}
    r = await publish(app, backlog[3:], [4, 5])  # 再丢一次回应
    assert r == {"accepted": 0, "duplicates": 2, "acked_seq": 5}
    got = notif_obs(app)
    assert len(got) == 5 and all(f"第 {i} 条消息" in got[i - 1] for i in range(1, 6))
    assert sum(len(e["payload"]["items"]) for e in events(app)) == 5  # 事件也只发了一遍，hooks 不会重复触发
    # 重装 / 清数据：队列换新，序号从头算，照收
    r = await publish(app, [notif(9)], [1], queue="q2")
    assert r["accepted"] == 1 and r["acked_seq"] == 1


async def test_queue_params_are_validated(on):
    app = on
    for bad in ({"seqs": [1, 2]}, {"seqs": [0]}, {"seqs": ["1"]}, {"seqs": None}, {"queue": "", "seqs": [1]}, {"mode": "backfill", "seqs": [1]}):
        p = {"device_id": "phone-1", "source": "notifications", "items": [notif(1)], "queue": "q1", **bad}
        with pytest.raises(RpcError) as e:
            await rpc(app).call("device.data.publish", p, Conn())
        assert e.value.code == "bad_request"
    # 旧手机不带 queue：照旧
    r = await rpc(app).call("device.data.publish", {"device_id": "phone-1", "source": "notifications", "items": [notif(1)]}, Conn())
    assert r == {"accepted": 1}


# ---------- 来源健康 ----------

@pytest.fixture(autouse=True)
def daytime_source_health(app, monkeypatch):
    at(app, monkeypatch, 12)


def seed(app, source="android.notifications", platform="android", age_s=5 * 3600, items=10):
    app.ingest.register_source(source, platform=platform, origin_kind="message" if "notif" in source else "device", permission="granted")
    with app.db.write() as c:
        c.execute("UPDATE ingest_sources SET last_synced_at=?, items_count=? WHERE source=?", (time.time() - age_s if age_s is not None else None, items, source))


def fresh(app, source="android.notifications"):
    with app.db.write() as c:
        c.execute("UPDATE ingest_sources SET last_synced_at=? WHERE source=?", (time.time(), source))


def system_msgs(app):
    sid = app.session_store.main_session_id()
    return [(r["content"], json.loads(r["meta"])) for r in app.db.all("SELECT content, meta FROM messages WHERE session_id=? AND role='assistant' ORDER BY created_at", (sid,))
            if json.loads(r["meta"]).get("source") == "system"]


class Phone:
    """假手机：online 控制在不在线，reply 是 datasource.heal 的回应。"""

    def __init__(self, app, monkeypatch, reply=None, online=True, has_cmd=True):
        self.calls, self.reply, self.online, self.has_cmd = [], reply, online, has_cmd

        def nodes(plat, command=None):
            if plat != "android" or not self.online or (command and not self.has_cmd):
                return []
            return [{"node_id": "phone-1", "platform": "android", "online": True}]

        async def invoke(node_id, command, params, survive_s=0):
            self.calls.append((command, params))
            return {"ok": True, "result": {"sources": self.reply}}

        monkeypatch.setattr(source_health.get(app), "_nodes", nodes)
        monkeypatch.setattr(app.nodes, "invoke", invoke)


async def test_stale_source_heals_then_tells_once_and_stays_quiet_after_recovery(app, monkeypatch):
    seed(app, age_s=5 * 3600)  # 通知 5 小时没来（默认预期 4 小时）
    phone = Phone(app, monkeypatch, reply={"notifications": {"ok": False, "reason": "permission", "fix": "notification_access", "pending": 0}})
    h = source_health.get(app)
    t = time.time()
    assert (await h.check(t)) == {"healed": ["android.notifications"], "noticed": []}
    assert phone.calls == [("datasource.heal", {"sources": ["notifications"]})]
    assert system_msgs(app) == []  # 先自愈，不马上说
    (st,) = [s for s in h.status(t) if s["source"] == "android.notifications"]
    assert st["state"] == "healing"
    # 等过 HEAL_WAIT_S 还是没数据、手机说缺权限：说一次，带「去修复」
    assert (await h.check(t + HEAL_WAIT_S))["noticed"] == ["android.notifications"]
    (text, meta), = system_msgs(app)
    assert "通知" in text and "设置 › 通知使用权" in text
    assert meta["source_fix"] == {"platform": "android", "fixes": [{"source": "android.notifications", "fix": "notification_access"}]}
    (st,) = [s for s in h.status(t + HEAL_WAIT_S) if s["source"] == "android.notifications"]
    assert st["state"] == "broken" and st["reason"] == "permission" and st["noticed"]
    # 之后每轮都不再说
    for k in range(2, 6):
        await h.check(t + k * HEAL_WAIT_S)
    assert len(system_msgs(app)) == 1
    # 恢复：静默清掉；再断是新的一次，重新自愈
    fresh(app)
    await h.check()
    (st,) = [s for s in h.status() if s["source"] == "android.notifications"]
    assert st["state"] == "ok" and not st["noticed"]
    assert len(system_msgs(app)) == 1


async def test_notice_is_logged_as_system_category_and_counts_as_one(app, monkeypatch):
    """V03-A1：来源失联的通知是系统通知（meta.source=system、出口在 OUTLET_NO_CATEGORY），
    proactive_log 这一行要照实写 category='system'（以前是默认的 G，设置页基线与主动消息混成一片分不开）；
    priority 必须留在计数档：这条通知是先过 check 里 hold(urgent=False) 才发的，超预算 / 安静时段照样先存着，
    发出去就算一条用量——写成 urgent 会被 restraint._COUNTED 排除，预算里从此看不见它。"""
    seed(app, age_s=5 * 3600)
    Phone(app, monkeypatch, reply={"notifications": {"ok": False, "reason": "permission", "fix": "notification_access", "pending": 0}})
    h = source_health.get(app)
    t = time.time()
    await h.check(t)
    assert (await h.check(t + HEAL_WAIT_S))["noticed"] == ["android.notifications"]
    row = app.db.one("SELECT outcome, priority, category FROM proactive_log WHERE item_key LIKE 'msg:source_health:%' ORDER BY id DESC LIMIT 1")
    assert (row["outcome"], row["priority"], row["category"]) == ("delivered", "regular", "system")
    assert restraint.used(app) == 1  # 计入滚动预算（与「超预算先存着」是同一条口径）
    assert [r["urgent"] for r in restraint.recent(app)][0] == 0  # 但不算「其中紧急的」：它没有插队


async def test_device_says_all_good_means_really_quiet_no_message(app, monkeypatch):
    seed(app, age_s=5 * 3600)
    Phone(app, monkeypatch, reply={"notifications": {"ok": True, "pending": 0}})
    h = source_health.get(app)
    t = time.time()
    await h.check(t)
    await h.check(t + HEAL_WAIT_S)
    assert system_msgs(app) == []
    (st,) = [s for s in h.status(t + HEAL_WAIT_S) if s["source"] == "android.notifications"]
    assert st["state"] == "quiet"


async def test_source_health_defers_over_budget_and_retries_after_restart(app, monkeypatch):
    seed(app, "android.notifications", age_s=6 * 3600)
    seed(app, "android.sms", age_s=3 * 86400)
    Phone(app, monkeypatch, online=False)
    health = source_health.get(app)
    proactive_settings.update(app, {"budget": "few"})
    for index in range(restraint.limit(app)):
        slot, _ = restraint.reserve(app, f"earlier:{index}", run_id=None, urgent=True, priority=None, category=None)
        restraint.settle(app, slot, "delivered", None, priority=None)

    checked_at = time.time()
    await health.check(checked_at)
    assert (await health.check(checked_at + HEAL_WAIT_S))["noticed"] == []
    assert not health.view("android.notifications")["noticed"]
    assert system_msgs(app) == []

    with app.db.write() as connection:
        connection.execute("UPDATE proactive_log SET created_at=created_at-?", (25 * 3600,))
    restarted_health = mk(app, SourceHealth)
    monkeypatch.setattr(restarted_health, "_nodes", health._nodes)
    assert set((await restarted_health.check(checked_at + 2 * HEAL_WAIT_S))["noticed"]) == {
        "android.notifications", "android.sms",
    }
    assert len(system_msgs(app)) == 1
    assert restraint.used(app) == 1
    assert (await restarted_health.check(checked_at + 3 * HEAL_WAIT_S))["noticed"] == []


async def test_source_health_quiet_hours_only_release_unresolved_failures(app, monkeypatch):
    at(app, monkeypatch, 23, 30)
    proactive_settings.update(app, {"quiet_hours": {"enabled": True, "start": "23:00", "end": "08:00"}})
    seed(app, "android.notifications", age_s=6 * 3600)
    seed(app, "android.sms", age_s=3 * 86400)
    Phone(app, monkeypatch, online=False)
    health = source_health.get(app)
    checked_at = time.time()

    assert len((await health.check(checked_at))["healed"]) == 2
    assert (await health.check(checked_at + HEAL_WAIT_S))["noticed"] == []
    assert system_msgs(app) == []
    assert restraint.used(app) == 0

    fresh(app, "android.sms")
    at(app, monkeypatch, 9, day=1)
    assert (await health.check(checked_at + 2 * HEAL_WAIT_S))["noticed"] == ["android.notifications"]
    (text, _meta), = system_msgs(app)
    assert "通知" in text and "短信" not in text
    assert restraint.used(app) == 1


async def test_phone_offline_is_told_once_for_all_its_sources(app, monkeypatch):
    seed(app, "android.notifications", age_s=6 * 3600)
    seed(app, "android.sms", age_s=3 * 86400)
    seed(app, "android.photos", age_s=3600)  # 没超时的不提
    Phone(app, monkeypatch, online=False)
    h = source_health.get(app)
    t = time.time()
    await h.check(t)
    assert system_msgs(app) == []
    assert set((await h.check(t + HEAL_WAIT_S))["noticed"]) == {"android.notifications", "android.sms"}
    (text, meta), = system_msgs(app)
    assert "没连上" in text and "通知" in text and "短信" in text and "相册" not in text and "补传" in text
    assert "source_fix" not in meta
    await h.check(t + 2 * HEAL_WAIT_S)
    assert len(system_msgs(app)) == 1


async def test_old_phone_without_heal_command_and_unknown_or_off_sources(app, monkeypatch):
    seed(app, age_s=5 * 3600)
    seed(app, "android.contacts", age_s=30 * 86400)  # 没有默认间隔：不监控
    seed(app, "android.call_log", age_s=None, items=0)  # 从没收到过：不算断
    Phone(app, monkeypatch, has_cmd=False)
    h = source_health.get(app)
    t = time.time()
    await h.check(t)
    await h.check(t + HEAL_WAIT_S)
    (text, _m), = system_msgs(app)
    assert "版本旧" in text and "更新手机上的 Familiar" in text
    by = {s["source"]: s for s in h.status(t + HEAL_WAIT_S)}
    assert by["android.contacts"]["state"] == "unmonitored" and by["android.call_log"]["state"] == "waiting"
    app.ingest.set_switches("android.notifications", read_enabled=False)
    assert h.view("android.notifications")["state"] == "off"


async def test_mac_source_requests_sync_and_reports_missing_permission(app, monkeypatch):
    seed(app, "mac.fs", platform="macos", age_s=2 * 86400)
    seed(app, "mac.safari_history", platform="macos", age_s=2 * 86400)
    h = source_health.get(app)
    monkeypatch.setattr(h, "_nodes", lambda plat, command=None: [{"node_id": "mac-1", "platform": "macos"}] if plat == "macos" else [])

    async def invoke(node_id, command, params, survive_s=0):
        assert command == "ingest.status"
        return {"ok": True, "result": {"sources": [{"source": "files", "core_source": "mac.fs", "enabled": True, "available": True},
                                                   {"source": "safari", "core_source": "mac.safari_history", "enabled": True, "available": False}]}}

    monkeypatch.setattr(app.nodes, "invoke", invoke)
    asked = []
    app.bus.observe(lambda ev: asked.append(ev["payload"]) if ev.get("event") == "ingest.sync_requested" else None)
    t = time.time()
    await h.check(t)
    assert asked == [{"source": "mac.fs", "platform": "macos"}]  # 文件源 Mac 端没毛病：让它补同步
    await h.check(t + HEAL_WAIT_S)
    (text, meta), = system_msgs(app)
    assert "浏览记录" in text and "隐私与安全性" in text and "文件" not in text
    assert meta["source_fix"]["fixes"] == [{"source": "mac.safari_history", "fix": "mac_permissions"}]


async def test_health_rpc_lists_and_configures(app):
    seed(app, age_s=60)
    r = await rpc(app).call("sources.health", {})
    (st,) = [s for s in r["sources"] if s["source"] == "android.notifications"]
    assert st["state"] == "ok" and st["expected_s"] == 4 * 3600 and st["label"] == "通知" and st["last_at"]
    r = await rpc(app).call("sources.health.set", {"source": "android.notifications", "expected_s": 30})
    assert r["source"]["expected_s"] == 30 and r["source"]["state"] == "stale"
    r = await rpc(app).call("sources.health.set", {"source": "android.notifications", "expected_s": None})
    assert r["source"]["expected_s"] == 4 * 3600
    with pytest.raises(RpcError):
        await rpc(app).call("sources.health.set", {"source": "android.notifications", "expected_s": -1})
    assert isinstance(mk(app, SourceHealth).status(), list)


async def test_chat_history_carries_source_fix(app):
    ag = app.agent
    ag.app.session_store.post_agent_message(ag.app.session_store.main_session_id(), "通知断了", meta={"source": "system", "route": "in_app",
                                                                  "source_fix": {"platform": "android", "fixes": [{"source": "android.notifications", "fix": "notification_access"}]}})
    r = await rpc(app).call("chat.history", {"session_id": ag.app.session_store.main_session_id()})
    (m,) = [x for x in r["messages"] if x["text"] == "通知断了"]
    assert m["source_fix"]["fixes"][0]["fix"] == "notification_access"


async def test_listener_unbound_says_toggle_even_from_old_client(app, monkeypatch):
    seed(app, age_s=5 * 3600)
    Phone(app, monkeypatch, reply={"notifications": {"ok": False, "reason": "listener", "fix": "notification_access", "pending": 0}})
    h = source_health.get(app)
    t = time.time()
    await h.check(t)
    await h.check(t + HEAL_WAIT_S)
    (text, meta), = system_msgs(app)
    assert "关掉再打开" in text
    assert meta["source_fix"]["fixes"] == [{"source": "android.notifications", "fix": "notification_toggle"}]


async def test_notifications_overdue_while_peer_sources_ingest_is_visible(app, monkeypatch, caplog):
    """通知断档（2026-11-19）：同一台手机的电量 / 相册在入库，通知 5 小时没来——health 要直接给出 peers_active，并留一条警告日志。"""
    seed(app, age_s=5 * 3600)
    seed(app, source="android.photos", age_s=60)
    Phone(app, monkeypatch, reply={"notifications": {"ok": False, "reason": "consent", "fix": "device_notifications", "pending": 0}})
    h = source_health.get(app)
    t = time.time()
    with caplog.at_level("WARNING", logger="pam.source_health"):
        await h.check(t)
        await h.check(t + 10)
    assert len([r for r in caplog.records if "android.notifications" in r.getMessage() and "android.photos" in r.getMessage()]) == 1  # 限频：只警告一次
    (st,) = [s for s in h.status(t) if s["source"] == "android.notifications"]
    assert st["peers_active"] == ["android.photos"] and st["overdue_s"] >= 5 * 3600
    assert st["reason"] == "consent" and st["fix"] == "device_notifications"
    # 同意被关的说明和修复入口有人话
    await h.check(t + HEAL_WAIT_S)
    (text, meta), = system_msgs(app)
    assert "设备通知" in text and "服务" in text
    assert meta["source_fix"]["fixes"] == [{"source": "android.notifications", "fix": "device_notifications"}]


async def test_no_peers_signal_when_whole_device_is_quiet(app):
    seed(app, age_s=5 * 3600)
    seed(app, source="android.photos", age_s=6 * 3600)
    (st,) = [s for s in source_health.get(app).status() if s["source"] == "android.notifications"]
    assert "peers_active" not in st
