# 给模型的工具结果和给人看的时间按所在地、带偏移（T-371 / G-C8-04、G-C8-19、G-C8-21）：
# 读别的消息、读通知、/activity、产物版本与列表、导出包名、同名共享来源的加入日期都跟着所在地走，不按 Core 机器时区；
# USER.md 写成固定偏移时提醒模型改成城市。所在地用 location.report 定成东京（和上海差一小时），时钟挪成固定时刻。
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from pam.datalife import data_controls
from pam.base import location
from pam import prompts
from pam.guard import safety
from pam.model import model_sources as ms
from pam.tools import context as muse_tools

SH, TK = ZoneInfo("Asia/Shanghai"), ZoneInfo("Asia/Tokyo")
T0 = datetime(2026, 11, 12, 11, 0, tzinfo=SH).timestamp()  # 上海 11:00 = 东京 12:00


@pytest.fixture
def tokyo(app, monkeypatch):
    for mod in ("pam.base.location", "pam.tasking.tasks", "pam.tasking.loops"):
        monkeypatch.setattr(f"{mod}.now", lambda: T0)
    # 检索窗口（tools/context 的 since_hours 往回推的基准）走 base.clock.window_now，pam.tools.context 里已经没有 now 这个名字了。
    # 窗口要用产品自己的注入口（clock.py 的三条规矩）：PAM_TEST_MODE=1 + PAM_TEST_NOW 冻在同一个 T0，下面写进去的行才落得进 24 小时窗口。
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", datetime.fromtimestamp(T0, SH).isoformat())
    monkeypatch.setenv("TZ", "Asia/Shanghai")  # Core 机器在上海：结果不能跟着它
    app.auth.upsert_device("phone1", "android", "手机", "phone")
    monkeypatch.setattr(location, "_online", lambda app: {"phone1"})
    location.report(app, "phone1", "Asia/Tokyo")
    assert str(app.tasks.tz) == "Asia/Tokyo"
    return app


def test_iso_local_follows_location_with_offset(tokyo):
    assert safety.iso_local(tokyo, T0) == "2026-11-12T12:00+09:00"
    assert safety.iso_local(tokyo, T0, "%H:%M") == "12:00"
    assert safety.iso_local(tokyo, None) is None and safety.iso_local(tokyo, 0) is None


async def test_context_fetch_and_notifications_at_in_location(tokyo):
    tokyo.ingest_android.register("notifications", "granted")  # 手机报过这个源才读得到（读取开关看登记的来源）
    with tokyo.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('m1','main','user','明早开会',?)", (T0 - 3600,))
        c.execute("INSERT INTO observations(id,source,kind,content_hash,observed_at,created_at) VALUES('o1','android.notifications','notification','h1',?,?)",
                  (T0 - 600, T0 - 600))
        c.execute("INSERT INTO observation_bodies(obs_id, text) VALUES('o1','快递到了')")
    got = await muse_tools.context_fetch(tokyo, None, {"since_hours": 24})
    assert got["messages"][0]["at"] == "2026-11-12T11:00+09:00"
    notes = await muse_tools.context_notifications(tokyo, None, {"since_hours": 24})
    assert notes["messages"][0]["at"] == "2026-11-12T11:50+09:00"


async def test_activity_slash_in_location(tokyo):
    with tokyo.db.write() as c:
        c.execute("INSERT INTO events(type,payload,ts) VALUES('tasks.updated','{}',?)", (T0,))
    r = await tokyo.agent.slash("main", "/activity")
    assert r["text"].startswith("12:00 ")  # 东京 12 点，不是 Core 机器的 11 点


def test_export_name_and_share_dates_in_location(tokyo):
    assert data_controls.download_name(tokyo, int(T0 * 1000)) == "Familiar-20261112-1200.zip"
    late = datetime(2026, 11, 12, 23, 30, tzinfo=SH).timestamp()  # 上海 23:30 = 东京次日 00:30
    rows = [{"kind": "share", "id": "a", "name": "小王"}, {"kind": "share", "id": "b", "name": "小王"}]
    ms._tell_apart(tokyo, rows, {"a": {"redeemed_at": T0 * 1000}, "b": {"redeemed_at": late * 1000}})
    assert [r["name"] for r in rows] == ["小王 · 11-12", "小王 · 11-13"]


def test_fixed_offset_user_md_gets_note(app):
    assert safety.fixed_offset_note(ZoneInfo("America/New_York")) == ""
    assert safety.fixed_offset_note(ZoneInfo("UTC")) == "" and safety.fixed_offset_note(timezone.utc) == ""
    app.ws.write("USER.md", "# USER\n时区：UTC-5\n")
    tz = app.tasks.tz
    assert tz.utcoffset(None) == timedelta(hours=-5)
    note = safety.fixed_offset_note(tz)
    assert "UTC-05:00" in note and "夏令时" in note and "城市" in note
    block = prompts.fill(prompts.load("blocks/shared/date_time"), {"tz": str(tz), "tz_label": "时区：", "tz_fixed_note": note})
    assert note in block
    assert "{{" not in prompts.fill(prompts.load("blocks/shared/date_time"), {})


def test_task_timezone_column_is_creation_location(tokyo):
    t = tokyo.tasks.create("提醒我开会", "提醒我开会", "runonce@2026-11-13T09:00")
    row = tokyo.db.one("SELECT timezone FROM tasks WHERE job_id=?", (t["job_id"],))
    assert row["timezone"] == "Asia/Tokyo"  # 不再是没人读的 [schedule] timezone；location.reminder_note 读它
    assert json.loads(json.dumps(location.reminder_note(tokyo, row, datetime(2026, 11, 13, 9, tzinfo=TK)))) == ""
