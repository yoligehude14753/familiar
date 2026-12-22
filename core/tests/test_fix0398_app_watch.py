# 副屏只读巡视 App（android.app_watch，主动性设计 §2 第 2 类）：订单 / 未读会话渲染成带 event 的观察，状态变了才入库、才发 event.in；
# 每轮一条 round 记进水位（上次巡视时间、预期间隔、各 App 结果），没有 shell 通道时源标 unavailable 并写明原因。
# 跑：uv run pytest tests/test_fix0398_app_watch.py
import pytest

from pam.ingest.android import app_watch_item, render, source_id
from pam.entry.rpc import Rpc

SID = source_id("app_watch")


class Conn:
    node_ids = {"phone-1"}


@pytest.fixture
def on(app):
    app.modules.set("phone", True)
    return app


async def publish(app, items):
    return await Rpc(app, background=lambda c: None).call(
        "device.data.publish", {"device_id": "phone-1", "source": "app_watch", "items": items}, Conn())


def order(status, ts=1794258752074, **kw):
    return {"kind": "order", "ts_ms": ts, "package": "com.xunmeng.pinduoduo", "app": "拼多多", "order_id": "251111-0012",
            "title": "抽纸 10 包", "status": status, **kw}


def events(app):
    got = []
    app.inbox.on(got.append)
    return got


def test_render_order_chat_and_round():
    o = render("app_watch", order("派送中", prev_status="运输中", detail="快递员 138****0000"))
    assert o["kind"] == "app_watch" and o["dedup_key_fixed"] is True
    assert o["text"] == "订单 拼多多 · 抽纸 10 包（订单号 251111-0012）：派送中，快递员 138****0000（之前：运输中）"
    assert o["event"]["cls"] == "order" and o["event"]["conversation"] == "抽纸 10 包"
    c = render("app_watch", {"kind": "chat", "ts_ms": 1794258752074, "package": "com.ss.android.lark", "app": "飞书",
                             "conversation": "产品群", "unread": 3, "preview": "王五: 明早评审改到十点", "time": "10:42"})
    assert c["text"] == "未读 飞书 · 产品群：王五: 明早评审改到十点（3 条未读，10:42）"
    assert c["event"].items() >= {"cls": "message", "actor": "王五", "body": "明早评审改到十点", "group": True}.items()
    assert render("app_watch", {"kind": "round", "ts_ms": 1, "apps": {}}) is None
    assert app_watch_item({"kind": "order", "package": "x", "title": "", "status": "已发货"}) is None


async def test_status_change_is_a_new_event_same_status_is_not(on):
    got = events(on)
    await publish(on, [order("已发货")])
    await publish(on, [order("已发货", ts=1794258752074 + 45 * 60_000)])  # 45 分钟后再看还是已发货
    assert len(on.db.all("SELECT id FROM observations WHERE source=?", (SID,))) == 1
    await publish(on, [order("派送中", prev_status="已发货")])
    rows = on.db.all("SELECT * FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source=? ORDER BY created_at", (SID,))
    assert [r["event_class"] for r in rows] == ["order", "order"]
    assert [e["body"] for e in got] == ["已发货", "派送中"]
    assert got[-1]["package"] == "com.xunmeng.pinduoduo" and got[-1]["conversation"] == "抽纸 10 包"


async def test_new_unread_line_triggers_message_event(on):
    got = events(on)
    chat = {"kind": "chat", "ts_ms": 1794258752074, "package": "com.tencent.mm", "app": "微信", "conversation": "LL", "unread": 1, "preview": "家里水快喝完了"}
    await publish(on, [chat])
    await publish(on, [{**chat, "unread": 2}])  # 同一句，只是计数变了
    await publish(on, [{**chat, "unread": 3, "preview": "要不要买水"}])
    assert [(e["cls"], e["actor"], e["body"]) for e in got] == [("message", "LL", "家里水快喝完了"), ("message", "LL", "要不要买水")]


async def test_round_records_health_and_unavailable_reason(on):
    await publish(on, [{"kind": "round", "ts_ms": 1794258752074, "next_in_s": 2700, "tracking": 1,
                        "apps": {"com.tencent.mm": "ok", "com.taobao.taobao": "in_use"}}])
    s = on.ingest.get_source(SID)
    w = s["cursor"]["watch"]
    assert w["next_in_s"] == 2700 and w["expected_interval_s"] == 5400 and w["apps"]["com.taobao.taobao"] == "in_use"
    assert s["state"] == "idle" and s["last_synced_at"] and s["items_count"] == 0
    await publish(on, [{"kind": "round", "ts_ms": 1794258800000, "next_in_s": 21600, "apps": {}, "unavailable": "手机助手没在运行（没有 shell 通道）"}])
    s = on.ingest.get_source(SID)
    assert s["state"] == "unavailable" and s["cursor"]["watch"]["reason"].startswith("手机助手没在运行")
    await publish(on, [order("已发货"), {"kind": "round", "ts_ms": 1794258900000, "next_in_s": 2700, "apps": {"com.xunmeng.pinduoduo": "ok"}}])
    s = on.ingest.get_source(SID)
    assert s["state"] == "idle" and "reason" not in s["cursor"]["watch"] and s["items_count"] == 1


async def test_source_health_watches_the_round_heartbeat(on):
    import time

    from pam.ingest.source_health import DEFAULTS, SourceHealth

    h = on._mk(SourceHealth)
    await publish(on, [{"kind": "round", "ts_ms": 1794258752074, "next_in_s": 43200, "apps": {"com.tencent.mm": "ok"}}])
    v = h.view(SID)
    assert v["expected_s"] == DEFAULTS[SID] == 24 * 3600 and v["state"] == "ok" and v["label"] == "订单与未读会话"  # 还没入库过条目，有心跳也算在监控
    assert h.view(SID, t=time.time() + 25 * 3600)["state"] == "stale"
    await publish(on, [{"kind": "round", "ts_ms": 1794258800000, "next_in_s": 21600, "apps": {}, "unavailable": "没有 shell 通道：手机助手还没配对"}])
    v = h.view(SID, t=time.time() + 25 * 3600)
    assert v["state"] == "unavailable" and v["reason"] == "没有 shell 通道：手机助手还没配对"
