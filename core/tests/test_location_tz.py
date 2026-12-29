# 所在地时区（R3-29 / DEC-150，pam.location）：跟着最近在用的设备、手机在线以手机为准；每天几点的任务按所在地、变了重排；
# 一次性提醒钉在建的那一刻、换了地方正文写一句「北京时间 9 点」；「今天都允许」按批准时的所在地；学作息按每条消息自己的时区。
# 时钟一律挪成固定时刻（location.now、tasks.now 一起挪），不依赖现在几点。
from __future__ import annotations
from task_run_helpers import run_task

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from pam.base import location
from pam import prompts
from pam.initiative import proactive_settings as ps
from pam.base import schedule as sch

SH, TK = ZoneInfo("Asia/Shanghai"), ZoneInfo("Asia/Tokyo")
T0 = datetime(2026, 11, 12, 11, 0, tzinfo=SH).timestamp()  # 上海上午 11 点 / 东京中午 12 点


@pytest.fixture
def clock(monkeypatch):
    box = {"t": T0}
    for mod in ("pam.base.location", "pam.tasking.tasks", "pam.tasking.loops"):
        monkeypatch.setattr(f"{mod}.now", lambda: box["t"])
    return box


def _devices(app):
    app.auth.upsert_device("phone1", "android", "手机", "phone")
    app.auth.upsert_device("mac1", "macos", "Mac", "computer")


def test_pick_phone_online_wins_else_most_recent():
    devs = {"phone1": {"tz": "Asia/Tokyo", "phone": True, "seen_at": 100},
            "mac1": {"tz": "Asia/Shanghai", "phone": False, "used_at": 500, "seen_at": 500}}
    assert location.pick(devs, {"phone1", "mac1"}) == "Asia/Tokyo"  # 手机在线：以手机为准，哪怕刚在 Mac 上说过话
    assert location.pick(devs, {"mac1"}) == "Asia/Shanghai"  # 手机不在线：最近在用的是 Mac
    devs["phone1"]["seen_at"] = 600  # 手机刚断开（最后见到在 Mac 之后）：它仍是最近在用的
    assert location.pick(devs, set()) == "Asia/Tokyo"
    devs["mac1"]["seen_at"] = 900  # Mac 只是连着、没人在上面说话：不算在用
    assert location.pick(devs, set()) == "Asia/Tokyo"
    assert location.pick({}, set()) is None


def test_report_sets_user_tz_and_phone_online_rule(app, clock, monkeypatch):
    _devices(app)
    app.cfg.timezone = "America/New_York"
    app.ws.write("USER.md", "# USER\n时区：Europe/Berlin\n")
    assert str(app.tasks.tz) == "Europe/Berlin"  # 没有设备报过：照旧按 USER.md
    online = {"phone1", "mac1"}
    monkeypatch.setattr(location, "_online", lambda app: online)
    location.report(app, "mac1", "Asia/Shanghai", used=True)
    location.report(app, "phone1", "Asia/Tokyo")
    assert str(app.tasks.tz) == "Asia/Tokyo" and str(ps.tz(app)) == "Asia/Tokyo" and str(app.memory.tz) == "Asia/Tokyo"
    clock["t"] += 60
    location.report(app, "mac1", "Asia/Shanghai", used=True)  # 手机在线时在 Mac 上说话：仍按手机
    assert location.current(app) == "Asia/Tokyo"
    online.discard("phone1")
    clock["t"] += 60
    location.presence(app, "phone1")  # 手机下线：它最后见到的时刻比 Mac 上那句话晚，仍按手机
    assert location.current(app) == "Asia/Tokyo"
    clock["t"] += 60
    location.report(app, "mac1", "Asia/Shanghai", used=True)  # 之后在 Mac 上说话：所在地换成 Mac 的
    assert location.current(app) == "Asia/Shanghai"
    assert location.report(app, "mac1", "Bad/Zone", used=True) == "Asia/Shanghai"  # 不合法的时区当没带
    hist = json.loads(app.db.kv_get(location.HISTORY_KV))
    assert [h[1] for h in hist] == ["Asia/Shanghai", "Asia/Tokyo", "Asia/Shanghai"]


def test_daily_task_retimed_runonce_kept(app, clock, monkeypatch):
    _devices(app)
    monkeypatch.setattr(location, "_online", lambda app: {"phone1"})
    location.report(app, "phone1", "Asia/Shanghai")
    daily = app.tasks.create("每天提醒我喝水", "提醒我喝水", "daily@08:00")
    once = app.tasks.create("提醒我开会", "提醒我开会", "runonce@2026-11-13T09:00")
    retry = app.tasks.create("每天看看快递", "看快递", "daily@20:00")
    with app.db.write() as c:  # 等重试的那次：不是按钟点算出来的，换时区不动
        c.execute("UPDATE tasks SET next_run_at=? WHERE job_id=?", (T0 + 120, retry["job_id"]))
        # 内置作业是建库时按真实时钟排的，按挪过的时钟重排，否则过了 11-13 凌晨用例就不成立
        c.execute("UPDATE tasks SET next_run_at=? WHERE job_id='heartbeat-trash-purge'", (app.tasks.compute_next("daily@03:00", T0, tz=SH),))
    assert daily["next_run_at"] == datetime(2026, 11, 13, 8, 0, tzinfo=SH).timestamp()
    assert once["schedule_key"] == "runonce@2026-11-13T09:00:00+08:00" and once["timezone"] == "Asia/Shanghai"  # 建的时候钉在那一刻
    clock["t"] += 3600
    location.report(app, "phone1", "Asia/Tokyo")  # 到了东京
    assert app.tasks.get(daily["job_id"])["next_run_at"] == datetime(2026, 11, 13, 8, 0, tzinfo=TK).timestamp()  # 当地 8 点
    assert app.tasks.get(once["job_id"])["next_run_at"] == datetime(2026, 11, 13, 9, 0, tzinfo=SH).timestamp()  # 北京 9 点 = 东京 10 点
    assert app.tasks.get(retry["job_id"])["next_run_at"] == T0 + 120
    hb = app.db.one("SELECT next_run_at FROM tasks WHERE job_id='heartbeat-trash-purge'")  # 内置夜间作业 daily@03:00 也按当地
    assert hb["next_run_at"] == datetime(2026, 11, 13, 3, 0, tzinfo=TK).timestamp()
    # 重启后认领时被置空的一次性任务按钉住的时刻重算，不按新时区挪
    with app.db.write() as c:
        c.execute("UPDATE tasks SET next_run_at=NULL WHERE job_id=?", (once["job_id"],))
    app.tasks.recover()
    assert app.tasks.get(once["job_id"])["next_run_at"] == datetime(2026, 11, 13, 9, 0, tzinfo=SH).timestamp()


def test_loop_every_daily_retimed(app, clock, monkeypatch):
    _devices(app)
    monkeypatch.setattr(location, "_online", lambda app: {"phone1"})
    location.report(app, "phone1", "Asia/Shanghai")
    g = app.goals.create("每天看看机票价格")
    app.loops.start(g["goal_id"], done_when="买到了", every="daily@09:00", first="daily@09:00")
    assert app.db.one("SELECT loop_next_at FROM goals WHERE goal_id=?", (g["goal_id"],))["loop_next_at"] == datetime(2026, 11, 13, 9, 0, tzinfo=SH).timestamp()
    location.report(app, "phone1", "Asia/Tokyo")
    assert app.db.one("SELECT loop_next_at FROM goals WHERE goal_id=?", (g["goal_id"],))["loop_next_at"] == datetime(2026, 11, 13, 9, 0, tzinfo=TK).timestamp()


def test_reminder_note_after_moving(app, clock, monkeypatch):
    _devices(app)
    monkeypatch.setattr(location, "_online", lambda app: {"phone1"})
    location.report(app, "phone1", "Asia/Shanghai")
    task = app.tasks.create("提醒我开会", "提醒我开会", "runonce@2026-11-14T09:00")
    fired = datetime(2026, 11, 14, 9, 0, tzinfo=SH)
    assert location.reminder_note(app, task, fired) == ""  # 没换地方不加
    location.report(app, "phone1", "Asia/Tokyo")
    assert location.reminder_note(app, task, fired) == "（按北京时间 9 点定的）"
    half = app.tasks.create("提醒我打电话", "提醒我打电话", "runonce@2026-11-14T21:30")  # 在东京建的
    location.report(app, "phone1", "Asia/Shanghai")
    assert location.reminder_note(app, half, datetime(2026, 11, 14, 21, 30, tzinfo=TK)) == "（按东京时间 21:30 定的）"


async def test_once_reminder_body_says_home_time(app, clock, fake_llm, monkeypatch):
    _devices(app)
    monkeypatch.setattr(location, "_online", lambda app: {"phone1"})
    location.report(app, "phone1", "Asia/Shanghai")
    task = app.tasks.create("提醒我开会", "到点提醒他开会", "runonce@2026-11-14T09:00", remind="check")
    plain = app.tasks.create("提醒我喝水", "该喝水了", "runonce@2026-11-14T10:00", remind="plain")
    location.report(app, "phone1", "Asia/Tokyo")
    fake_llm.push("该去开会了")
    r = await run_task(app, task['job_id'], trigger='scheduled')
    m = app.db.one("SELECT content, meta FROM messages WHERE message_id=?", (r["message_id"],))
    assert m["content"] == "该去开会了\n\n（按北京时间 9 点定的）"
    r = await run_task(app, plain['job_id'], trigger='scheduled')  # 纯提醒原话直发，也写明是哪里的几点
    m = app.db.one("SELECT content FROM messages WHERE message_id=?", (r["message_id"],))
    assert m["content"] == "该喝水了\n\n（按北京时间 10 点定的）"


def test_english_reminder_keeps_original_local_time(app, clock, monkeypatch):
    _devices(app)
    app.cfg.language = "en"
    monkeypatch.setattr(location, "_online", lambda app: {"phone1"})
    location.report(app, "phone1", "Asia/Shanghai")
    task = app.tasks.create("Call", "Call", "runonce@2026-11-14T09:30", remind="plain")
    assert app.tasks._zone_note(task, "Call") == "Call"
    location.report(app, "phone1", "Asia/Tokyo")
    assert app.tasks._zone_note(task, "Call") == "Call\n\n(Originally set for 09:30 Shanghai time)"




def test_learn_quiet_uses_each_message_zone(app, clock, monkeypatch):
    """作息按每条消息发的时候设备的钟点学：人在东京发的消息不按北京的钟点重排（G-C8-03）。"""
    monkeypatch.setattr("pam.initiative.quiet_hours.now", lambda: clock["t"])
    _devices(app)
    monkeypatch.setattr(location, "_online", lambda app: {"phone1"})
    location.report(app, "phone1", "Asia/Tokyo")
    base = datetime.fromtimestamp(T0, TK).replace(minute=10, second=0, microsecond=0)
    for d in range(1, 10):  # 东京当地每天 9 点到次日 1 点发消息，1–9 点没有
        for h in list(range(9, 24)) + [0]:
            at = (base - timedelta(days=d)).replace(hour=h).timestamp()
            app.session_store.add_message("main", "user", "x", meta={"client_tz": "Asia/Tokyo"}, created_at=at)
    location.report(app, "phone1", "Asia/Shanghai")  # 回到北京后学：仍是 01:00–09:00，不整段偏一小时
    app.db.kv_set("proactive.quiet_learned", None)
    assert ps.learn_quiet(app) == (60, 9 * 60)


def test_pin_and_prompt():
    assert sch.pin("runonce@2026-11-13T09:00", SH) == "runonce@2026-11-13T09:00:00+08:00"
    assert sch.pin("runonce@2026-11-13T09:00+09:00", SH) == "runonce@2026-11-13T09:00+09:00"
    assert sch.pin("daily@08:00", SH) == "daily@08:00"
    dt = prompts.load("blocks/shared/date_time")
    assert "仍按他的时区建" not in dt and "最近在用的设备" in dt and "带时区偏移" in dt
