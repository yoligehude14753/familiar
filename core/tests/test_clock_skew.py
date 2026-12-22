# 端上时钟不准时按 Core 的钟判新旧（T-372 / G-C8-07、G-C8-08）：
# 握手下发 now_ms；手机上报带 device_now_ms，Core 算出钟差把通知的发生时间挪到 Core 钟上，手机慢 2 小时的新通知仍算「新发生」；
# 同一条换个钟差重报不多出一条。时钟全挪成固定时刻（pam.db.now 和 pam.ingest.now 一起挪），不读真实时间。
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from pam.ingest import device_data
from pam.ingest.android import source_id
from pam.entry.rpc import Rpc
from test_gateway import client, connect  # noqa: F401  client 是 test_gateway 的夹具

SH = ZoneInfo("Asia/Shanghai")
T0 = datetime(2026, 11, 12, 11, 0, tzinfo=SH).timestamp()


class Conn:
    node_ids = {"phone-1"}


@pytest.fixture
def clock(app, monkeypatch):
    for mod in ("pam.store.db", "pam.ingest", "pam.ingest.android", "pam.ingest.device_data"):
        monkeypatch.setattr(f"{mod}.now", lambda: T0, raising=False)
    app.modules.set("phone", True)
    return app


def _notif(posted: float, text="明天几点到？"):
    iso = datetime.fromtimestamp(posted, SH).isoformat(timespec="seconds")
    return {"key": "0|com.tencent.mm|1", "package": "com.tencent.mm", "app_name": "微信", "title": "李四", "text": text, "conversation": "李四",
            "is_group": False, "messages": [{"sender": "李四", "text": text, "timestamp_local": iso}], "category": "msg", "ongoing": False,
            "posted_at": iso, "actions": [], "can_reply": True}


async def _publish(app, items, **kw):
    return await Rpc(app, background=lambda c: None).call("device.data.publish", {"device_id": "phone-1", "source": "notifications", "items": items, **kw}, Conn())


def _rows(app):
    return app.db.all("SELECT observed_at, created_at FROM observations WHERE source=? ORDER BY created_at", (source_id("notifications"),))


def test_clock_skew_threshold(clock):
    assert device_data.clock_skew((T0 - 7200) * 1000) == 7200  # 手机慢 2 小时
    assert device_data.clock_skew((T0 + 900) * 1000) == -900  # 手机快 15 分钟
    assert device_data.clock_skew((T0 - 20) * 1000) is None  # 网络来回的抖动不算
    assert device_data.clock_skew(None) is None and device_data.clock_skew(True) is None and device_data.clock_skew("x") is None


async def test_slow_phone_new_notification_still_fresh(clock):
    phone_now = T0 - 7200  # 手机钟慢 2 小时：它说刚收到的通知是「2 小时前」
    await _publish(clock, [_notif(phone_now - 60)], device_now_ms=phone_now * 1000)
    (r,) = _rows(clock)
    assert r["observed_at"] == pytest.approx(T0 - 60)
    assert r["created_at"] - r["observed_at"] <= 60 * 60  # proactive_triggers._fresh：算新发生
    fresh_sql, args = clock.proactive._fresh()
    assert clock.db.one(f"SELECT COUNT(*) AS n FROM observations WHERE {fresh_sql}", args)["n"] == 1
    # 同一条再报一次（钟差量出来略有不同）：按上报的原值去重，不多一条
    await _publish(clock, [_notif(phone_now - 60)], device_now_ms=(phone_now - 3) * 1000)
    assert len(_rows(clock)) == 1


async def test_old_phone_without_device_now_unchanged(clock):
    await _publish(clock, [_notif(T0 - 7200 - 60)])
    (r,) = _rows(clock)
    assert r["observed_at"] == pytest.approx(T0 - 7260)  # 旧手机不带 device_now_ms：照原样


async def test_hello_ok_carries_core_now(client, app, monkeypatch):  # noqa: F811
    monkeypatch.setattr("pam.entry.gateway.now", lambda: T0)
    tok = await (await client.post("/v1/auth/login", json={"node_id": "web1", "platform": "web"})).json()
    _, ok = await connect(client, tok["access_token"], node_id="web1")
    assert ok["type"] == "hello_ok" and ok["now_ms"] == int(T0 * 1000)
