# 历史回读（ingest/history.py，docs/design/backfill-history.md）：手机 mode=history 批落库并按设备记进度、回应带节奏、用户在前台时让路；
# Mac 水位里的 h_* 进度；sources.list 给拼好的「已读到哪一天、还剩多少」；遗忘删掉的观察再报上来不入库（forget_block 写入检查）。
# 跑：uv run pytest tests/test_ingest_history.py
from __future__ import annotations

import pytest

from pam.ingest import history
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


class Conn:
    def __init__(self, node_ids=("phone-1", "phone-2", "mac-1")):
        self.node_ids = set(node_ids)


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


@pytest.fixture
def on(app):
    app.modules.set("phone", True)
    return app


def sms(i: int, day: str) -> dict:
    return {"message_id": f"sms:{i}", "thread_id": "5", "address": "10690000", "direction": "in", "body": f"第 {i} 条",
            "timestamp_local": f"{day}T10:00:00+08:00", "has_attachments": False, "attachment_ids": []}


async def listed(app, source: str) -> dict:
    return next(s for s in (await rpc(app).call("sources.list", {}, Conn()))["sources"] if s["source"] == source)


async def test_phone_history_batches_progress_and_text(on):
    r, conn = rpc(on), Conn()
    seen = []
    on.bus.observe(lambda ev: seen.append(ev) if ev["event"] == "device.data" else None)
    out = await r.call("device.data.publish", {"device_id": "phone-1", "source": "sms", "items": [sms(1, "2024-03-06"), sms(2, "2024-03-05")],
                                                "mode": "history", "history": {"oldest_at": 1709604000000, "left": 1234, "done": False}}, conn)
    assert out["accepted"] == 2 and out["history"]["batch"] == 100 and out["history"]["wait_ms"] == 5000 and out["history"]["yield"] is False
    assert all(ev["seq"] is None for ev in seen)  # 同回填批：不写 events 表、不触发用户 hook
    assert len(on.db.all("SELECT 1 FROM observations WHERE source='android.sms'")) == 2
    s = await listed(on, "android.sms")
    assert s["history"]["state"] == "reading" and s["history"]["left"] == 1234
    assert s["history_text"] == "正在往更早读：已读到 2024年3月5日，还剩约 1,234 条"
    # 第二台手机还在读、第一台读完：合起来仍在读，最早那天取两台里更早的
    await r.call("device.data.publish", {"device_id": "phone-2", "source": "sms", "items": [], "mode": "history",
                                         "history": {"oldest_at": 1609459200000, "left": 10, "done": False}}, conn)
    await r.call("device.data.publish", {"device_id": "phone-1", "source": "sms", "items": [], "mode": "history",
                                         "history": {"oldest_at": 1708520702691, "left": 0, "done": True}}, conn)
    s = await listed(on, "android.sms")
    assert s["history"] == {"state": "reading", "oldest_at": 1609459200.0, "left": 10, "unit": "item"}
    await r.call("device.data.publish", {"device_id": "phone-2", "source": "sms", "items": [], "mode": "history",
                                         "history": {"oldest_at": 1609459200000, "left": 0, "done": True}}, conn)
    assert (await listed(on, "android.sms"))["history_text"] == "更早的也读完了，最早到 2021年1月1日"
    # 增量批不动历史进度
    await r.call("device.data.publish", {"device_id": "phone-1", "source": "sms", "items": [sms(9, "2026-11-11")]}, conn)
    assert (await listed(on, "android.sms"))["history"]["state"] == "done"


async def test_history_batch_needs_progress(on):
    with pytest.raises(RpcError) as e:
        await rpc(on).call("device.data.publish", {"device_id": "phone-1", "source": "sms", "items": [], "mode": "history"}, Conn())
    assert e.value.code == "bad_request"


async def test_advice_yields_to_user(on, monkeypatch):
    monkeypatch.setattr(on.background, "foreground", lambda *a, **k: True)
    assert history.advice(on) == {"batch": 100, "wait_ms": 60000, "yield": True, "paused": False}
    monkeypatch.setattr(on.background, "foreground", lambda *a, **k: False)
    monkeypatch.setattr(on.background, "paused", lambda: True)
    a = history.advice(on)  # 后台总暂停（D14）：历史回读停下，每 paused_s 再问一次
    assert a["yield"] is True and a["paused"] is True and a["wait_ms"] == 600_000


async def test_mac_cursor_progress(app):
    r, conn = rpc(app), Conn()
    sid = "mac.mail"
    await r.call("sources.register", {"source": sid, "platform": "macos", "origin_kind": "mail"}, conn)
    cur = {"backfill_done": "1", "h_state": "reading", "h_oldest": "1709604000", "h_left": "52"}
    out = await r.call("sources.publish", {"source": sid, "items": [], "cursor": cur, "device_id": "mac-1"}, conn)
    assert out["cursor"] == cur and out["history"]["batch"] == 100
    assert (await listed(app, sid))["history_text"] == "正在往更早读：已读到 2024年3月5日，还剩约 52 条"
    await r.call("sources.publish", {"source": sid, "items": [], "cursor": {**cur, "h_state": "done", "h_left": "0"}}, conn)
    assert (await listed(app, sid))["history_text"] == "更早的也读完了，最早到 2024年3月5日"
    await r.call("sources.register", {"source": "mac.bookmarks", "platform": "macos", "origin_kind": "browser"}, conn)
    assert (await listed(app, "mac.bookmarks"))["history_text"] is None  # 不读历史的源（整份快照）没有这句


def test_image_progress_text(app):
    p = history.progress("android.screenshots", {"done": "135", "total": "2347", "oldest": "1791791816000", "state": "reading"})
    assert p["left"] == 2212 and p["unit"] == "image"
    assert history.text(app, p).startswith("从新往旧读，已读到 2026年")


async def test_forget_topic_deletes_existing_observations_only(app):
    app.ingest.register_source("android.sms", platform="android", origin_kind="message")
    item = {"kind": "sms", "text": "【某某招聘】诚邀你参加面试", "dedup_key": "sms:1"}
    assert app.ingest.put_observations("android.sms", [item, {"kind": "sms", "text": "【快递】到驿站了", "dedup_key": "sms:2"}]) == 2
    app.forget.topic(["面试"])
    texts = [r["text"] for r in app.db.all("SELECT text FROM observations o JOIN observation_bodies b ON b.obs_id=o.id")]
    assert not any("面试" in text for text in texts) and any("驿站" in text for text in texts)
    # 入库不按话题拦：不再记由写记忆的那几步模型按 {{no_record}} 自己遵守
    assert app.ingest.put_observations("android.sms", [{"kind": "sms", "text": "【快递】又到驿站了", "dedup_key": "sms:4"}]) == 1
