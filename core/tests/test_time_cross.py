# 时间的交叉用例（T-374 / G-C8-18、N-C8-07）：换了时区后「今天」的分界和安静时段、设备钟快、「每隔」跨夏令时、
# 付款同意 × 手机等待。时钟一律挪成固定时刻（location / tasks / loops / db 的 now，proactive / memory 的 datetime.now 一起挪），不读真实时间。
# 已有的不重复：所在地怎么定、每天几点的任务和 loop 重排、一次性提醒「北京时间 9 点」、学作息按每条消息的时区、「今天都允许」见 test_location_tz；
# 手机慢的通知、握手 now_ms 见 test_clock_skew；Core 重启 × 手机晚连上、Core 定手机各段等待见 test_phone_waits_restart；
# 定时任务 / loop 派出手机任务后这一轮就结束见 test_phone_center、test_goal_loop；手机命令的时区见 Android PhoneCommandTzTest。
from __future__ import annotations
from task_run_helpers import run_task

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from pam.ingest import device_data
from pam.mem import history_loop
from pam.base import location
from pam.phone import phone_pay, phone_use
from pam.initiative import proactive_settings as ps
from pam.base import schedule as sch
from pam.store.db import dumps
from pam.ingest.android import source_id
from pam.tasking.loops import parse_wake
from pam.entry.rpc import Rpc
from pam.initiative import proactive_ledger as ledger

SH, NY = ZoneInfo("Asia/Shanghai"), ZoneInfo("America/New_York")
# 上海 11-13 中午 12:30 = 纽约 11-12 晚上 23:30（冬令时）：两地不在同一天
T0 = datetime(2026, 11, 13, 12, 30, tzinfo=SH).timestamp()


def _fixed_datetime(box):
    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(box["t"], tz)

    return Fixed


@pytest.fixture
def clock(monkeypatch):
    box = {"t": T0}
    for mod in ("pam.base.location", "pam.tasking.tasks", "pam.tasking.loops", "pam.store.db", "pam.ingest", "pam.ingest.android", "pam.ingest.device_data", "pam.phone.phone_pay", "pam.initiative.quiet_hours"):
        monkeypatch.setattr(f"{mod}.now", lambda: box["t"], raising=False)
    for mod in ("pam.initiative.proactive_settings", "pam.initiative.quiet_hours", "pam.mem.memory"):
        monkeypatch.setattr(f"{mod}.datetime", _fixed_datetime(box))
    return box


def _in_new_york(app, monkeypatch):
    app.auth.upsert_device("phone1", "android", "手机", "phone")
    monkeypatch.setattr(location, "_online", lambda app: {"phone1"})
    location.report(app, "phone1", "America/New_York")


# ---------- 换时区后的「今天」和安静时段 ----------
def test_today_boundary_follows_location_after_moving(app, clock, monkeypatch):
    app.cfg.timezone = "Asia/Shanghai"  # Core 机器和长住地都在上海
    assert ps.today(app)[:10] == "2026-11-13"  # 还在上海：今天是 13 号
    _in_new_york(app, monkeypatch)
    ny_midnight = datetime(2026, 11, 12, tzinfo=NY).timestamp()
    assert ps.today(app)[:10] == "2026-11-12"  # 到了纽约：那边还是 12 号晚上
    assert ledger.day_start(app) == ny_midnight  # 主动消息每天的条数从纽约 0 点算
    assert app.loops._day_start() == ny_midnight  # loop 每日用量的「今天」
    assert app.memory.today() == "2026-11-12"  # 日记写哪一天
    assert history_loop._day(T0, app) == "2026-11-12"
    clock["t"] = datetime(2026, 11, 13, 0, 30, tzinfo=NY).timestamp()  # 纽约过了 0 点：才换到 13 号
    assert ps.today(app)[:10] == "2026-11-13" and app.loops._day_start() == datetime(2026, 11, 13, tzinfo=NY).timestamp()


def test_quiet_hours_follow_location_after_moving(app, clock, monkeypatch):
    app.cfg.timezone = "Asia/Shanghai"
    monkeypatch.setattr("pam.initiative.quiet_hours.quiet_window", lambda: (23 * 60, 8 * 60))  # 23:00–08:00
    assert not ps.in_quiet(ps.now_local(app))  # 上海中午：不在安静时段
    _in_new_york(app, monkeypatch)
    assert ps.now_local(app).hour == 23 and ps.in_quiet(ps.now_local(app))  # 纽约 23:30：在安静时段
    assert ps.quiet_end_after(ps.now_local(app)) == datetime(2026, 11, 13, 8, 0, tzinfo=NY)  # 攒着的到纽约早上 8 点发


# ---------- 设备钟快：旧通知不当新发生 ----------
class _Conn:
    node_ids = {"phone-1"}


def _notif(posted: float):
    iso = datetime.fromtimestamp(posted, SH).isoformat(timespec="seconds")
    return {"key": "0|com.tencent.mm|1", "package": "com.tencent.mm", "app_name": "微信", "title": "李四", "text": "到了吗", "conversation": "李四",
            "is_group": False, "messages": [{"sender": "李四", "text": "到了吗", "timestamp_local": iso}], "category": "msg", "ongoing": False,
            "posted_at": iso, "actions": [], "can_reply": True}


async def test_fast_phone_old_notification_is_not_new(app, clock):
    app.modules.set("phone", True)
    phone_now = T0 + 2 * 3600  # 手机钟快 2 小时
    old = phone_now - 2.5 * 3600  # 其实是 2.5 小时前的通知；按手机钟看只像半小时前
    await Rpc(app, background=lambda c: None).call("device.data.publish", {"device_id": "phone-1", "source": "notifications", "items": [_notif(old)],
                                                                          "device_now_ms": phone_now * 1000}, _Conn())
    (r,) = app.db.all("SELECT observed_at FROM observations WHERE source=?", (source_id("notifications"),))
    assert r["observed_at"] == pytest.approx(T0 - 2.5 * 3600)
    fresh_sql, args = app.proactive._fresh()
    assert app.db.one(f"SELECT COUNT(*) AS n FROM observations WHERE {fresh_sql}", args)["n"] == 0  # 不当「新发生」
    assert device_data.clock_skew(phone_now * 1000) == -7200


# ---------- 「每隔」跨夏令时 ----------
FALL = datetime(2026, 11, 1, 1, 15, tzinfo=NY)  # 纽约秋季回拨那天 01:15（夏令时，回拨后还会再过一次 01:15）
SPRING = datetime(2026, 3, 8, 1, 30, tzinfo=NY)  # 春季拨快那天 01:30（02:00–03:00 不存在）


def _gap_min(key, at, tz=NY):
    return (sch.next_run(key, at, tz).timestamp() - at.timestamp()) / 60


def test_daily_and_day_intervals_keep_the_wall_clock_across_dst():
    assert _gap_min("interval@1d", FALL) == 25 * 60 and sch.next_run("interval@1d", FALL, NY).hour == 1  # 「每隔 1 天」墙上同一钟点
    nxt = sch.next_run("daily@09:00", FALL, NY)
    assert (nxt.hour, nxt.minute) == (9, 0) and nxt.utcoffset() == timedelta(hours=-5)  # 每天 9 点：回拨后仍是当地 9 点
    nxt = sch.next_run("daily@02:30", SPRING, NY)
    assert nxt.timestamp() > SPRING.timestamp()  # 拨快那天 02:30 不存在：不卡住、不倒退


def test_hourly_does_not_skip_the_repeated_hour():
    first = sch.next_run("hourly@30", FALL, NY)
    second = sch.next_run("hourly@30", first, NY)
    assert (second.timestamp() - first.timestamp()) / 60 == 60  # 回拨那天重复的一小时照样整点后 30 分各跑一次


def test_sub_day_interval_is_real_duration_across_fall_back():
    assert _gap_min("interval@1h", FALL) == 60  # W-B5-39：小时以下按真实时长，回拨那天不变成 120 分钟
    assert _gap_min("interval@90m", FALL) == 90
    assert _gap_min("interval@1h", SPRING) == 60  # 拨快那天也是 60 分钟（墙上从 01:30 到 03:30）


def test_loop_one_day_keeps_the_wall_clock_like_tasks():
    _, at = parse_wake("1d", FALL.timestamp(), NY)
    assert at == sch.next_run("interval@1d", FALL, NY).timestamp()  # loop「1d」和定时任务「每隔 1 天」同一个算法
    assert (at - FALL.timestamp()) / 3600 == 25
    _, at = parse_wake("1天", SPRING.timestamp(), NY)
    assert at == sch.next_run("interval@1d", SPRING, NY).timestamp() and (at - SPRING.timestamp()) / 3600 == 23


def test_day_interval_landing_in_the_skipped_hour_moves_forward():
    at = datetime(2026, 3, 7, 2, 30, tzinfo=NY)  # 前一天 02:30；拨快那天 02:30 不存在
    nxt = sch.next_run("interval@1d", at, NY)
    assert (nxt.hour, nxt.minute) == (3, 30) and nxt.timestamp() - at.timestamp() == 24 * 3600


def test_loop_sub_day_is_real_duration():
    _, at = parse_wake("2h", FALL.timestamp(), NY)
    assert at - FALL.timestamp() == 2 * 3600  # loop「2h」就是真实 2 小时


# ---------- 付款同意 × 手机等待 ----------
SID = "s-pay"


def _said_pay_at(app, at):
    """at 之前给他看过 ¥16.5 那一单，at 那一刻他说「直接帮我付款」。"""
    with app.db.write() as db:
        db.execute("INSERT INTO pay_orders(order_id,session_id,run_id,app,amount_minor,facts,seen_at,last_at) VALUES(?,?,?,?,?,?,?,?)",
                   ("pord1", SID, "prun1", "com.sankuai.meituan", 1650, dumps({"total_minor": 1650}), at - 120, at - 120))
        db.execute("INSERT INTO messages(message_id,session_id,role,content,meta,created_at) VALUES(?,?,?,?,?,?)",
                   ("m1", SID, "assistant", "确认订单页合计 ¥16.5，要我直接付吗？", "{}", at - 60))
        db.execute("INSERT INTO messages(message_id,session_id,role,content,meta,created_at) VALUES(?,?,?,?,?,?)",
                   ("m2", SID, "user", "好，直接帮我付款", dumps({"origin": "chat"}), at))


def _card_at(app, at, approval_id="apv1", run_id="prun1"):
    """at 那一刻他在付款卡上批了 ¥16.5 那一单。"""
    with app.db.write() as db:
        db.execute("INSERT INTO pay_consents(consent_id,session_id,app,facts,source,source_id,created_at,expires_at,taps) VALUES(?,?,?,?,?,?,?,?,?)",
                   (f"pcs_{approval_id}", SID, "com.sankuai.meituan", dumps({"total_minor": 1650, "origin_run": run_id}), "card", approval_id, at, at, "[]"))






def test_saying_pay_in_chat_is_never_a_consent(app):
    """2026-11-12 用户定：付款一律在卡上确认。看过那一单后在聊天里说「直接帮我付款」，任何时刻、任何一件任务里都不算批准。"""
    _said_pay_at(app, T0)
    _phone_run(app, "prun1", T0 - 600)  # 说的时候正在做的那件
    _phone_run(app, "prun2", T0 + 20)  # 说了之后派出去的那件
    for at in (T0, T0 + 1, T0 + 60, T0 + 86400):
        assert phone_pay.consents(app, SID, _Run("prun1")) == [] and phone_pay.consents(app, SID, _Run("prun2")) == []


# ---------- R3-30：付款同意在同一件手机任务里一直有效 ----------
class _Run:
    def __init__(self, run_id):
        self.run_id = run_id


def _phone_run(app, run_id, started, ended=None):
    with app.db.write() as db:
        db.execute("INSERT INTO phone_runs(run_id,node_id,session_id,goal,status,started_at,updated_at,ended_at) VALUES(?,?,?,?,?,?,?,?)",
                   (run_id, "phone-1", SID, "美团买水", "running" if ended is None else "done", started, started, ended))






# ---------- 「每隔 N」从计划时刻起算（G-D09-27） ----------
def _slow_once(fake_llm, clock, minutes, text="价格没变化"):
    """这次运行花了 minutes 分钟：第一次调模型时把时钟往后挪。"""
    done = []

    def answer(m, r, tl):
        if not done:
            done.append(1)
            clock["t"] += minutes * 60
        return text

    fake_llm.responder = answer


async def test_interval_counts_from_the_planned_time_not_the_finish(app, fake_llm, clock):
    jid = app.tasks.create("盯价格", "看价格", "interval@1h")["job_id"]
    clock["t"] = T0 + 40  # 调度器晚 40 秒认领
    _slow_once(fake_llm, clock, 25)  # 跑了 25 分钟
    run = await run_task(app, jid, trigger='scheduled', scheduled_for=T0)
    assert run["status"] == "succeeded"
    assert app.tasks.get(jid)["next_run_at"] == T0 + 3600  # 不是跑完后再隔 1 小时（T0+1h25m40s）


async def test_overrun_past_several_slots_catches_up_once(app, fake_llm, clock):
    jid = app.tasks.create("盯价格", "看价格", "interval@1h")["job_id"]
    clock["t"] = T0
    _slow_once(fake_llm, clock, 3 * 60 + 20)  # 跑了 3 小时 20 分：越过了 3 个点
    await run_task(app, jid, trigger='scheduled', scheduled_for=T0)
    assert app.tasks.get(jid)["next_run_at"] == T0 + 3 * 3600  # 收尾时排到越过的最后一个点：马上补这一次
    assert [t["job_id"] for t in app.tasks.due()] == [jid]
    clock["t"] += 60
    _slow_once(fake_llm, clock, 1)
    await run_task(app, jid, trigger='scheduled', scheduled_for=app.tasks.get(jid)["next_run_at"])
    assert app.tasks.get(jid)["next_run_at"] == T0 + 4 * 3600  # 补完接着原来的节拍，不再补前面那几次
    assert app.tasks.due() == []
    scheduled_runs = app.db.all("SELECT scheduled_for FROM task_runs WHERE job_id=? ORDER BY started_at", (jid,))
    assert [r["scheduled_for"] for r in scheduled_runs] == [T0, T0 + 3 * 3600]  # 越过 3 个点只补跑了一次


def _during_run(fake_llm, clock, minutes, action):
    """这次运行花了 minutes 分钟，期间做一件事（改排程、暂停）：第一次调模型时挪时钟并执行 action。"""
    done = []

    def answer(m, r, tl):
        if not done:
            done.append(1)
            clock["t"] += minutes * 60
            action()
        return "价格没变化"

    fake_llm.responder = answer


async def test_claim_leaves_the_schedule_alone_until_the_run_finishes(app, fake_llm, clock):
    jid = app.tasks.create("盯价格", "看价格", "interval@1h")["job_id"]
    clock["t"] = T0 + 10
    seen_during_run = []
    _during_run(fake_llm, clock, 5, lambda: seen_during_run.append(app.tasks.get(jid)["next_run_at"]))
    await run_task(app, jid, trigger='scheduled', scheduled_for=T0)
    assert seen_during_run == [T0]  # 领取只领这一次，不提前排下一次
    assert app.db.one("SELECT scheduled_for FROM task_runs WHERE job_id=?", (jid,))["scheduled_for"] == T0
    assert app.tasks.get(jid)["next_run_at"] == T0 + 3600


async def test_schedule_edited_during_run_keeps_the_new_arrangement(app, fake_llm, clock):
    jid = app.tasks.create("盯价格", "看价格", "interval@1h")["job_id"]
    clock["t"] = T0
    edited = {}

    def edit_schedule():
        edited["next"] = app.tasks.update(jid, schedule_key="interval@6h")["next_run_at"]

    _during_run(fake_llm, clock, 3 * 60 + 20, edit_schedule)
    await run_task(app, jid, trigger='scheduled', scheduled_for=T0)
    task = app.tasks.get(jid)
    assert task["schedule_key"] == "interval@6h"
    assert task["next_run_at"] == edited["next"] == T0 + 200 * 60 + 6 * 3600  # 按新排程（改的那刻起 6 小时），不按旧排程补跑


async def test_paused_during_run_stays_paused(app, fake_llm, clock):
    jid = app.tasks.create("盯价格", "看价格", "interval@1h")["job_id"]
    clock["t"] = T0
    _during_run(fake_llm, clock, 10, lambda: app.tasks.set_enabled(jid, False))
    await run_task(app, jid, trigger='scheduled', scheduled_for=T0)
    task = app.tasks.get(jid)
    assert task["enabled"] == 0 and task["next_run_at"] == T0 + 3600
    assert app.tasks.due(T0 + 2 * 3600) == []


async def test_one_shot_becomes_done_after_its_run(app, fake_llm, clock):
    when = datetime.fromtimestamp(T0 + 3600, tz=app.tasks.tz).strftime("%Y-%m-%dT%H:%M")
    task = app.tasks.create("吃药", "提醒我吃药", f"runonce@{when}")
    clock["t"] = task["next_run_at"] + 30
    fake_llm.responder = lambda m, r, tl: "该吃药了"
    await run_task(app, task["job_id"], trigger='scheduled', scheduled_for=task["next_run_at"])
    finished = app.tasks.get(task["job_id"])
    assert finished["enabled"] == -1 and finished["next_run_at"] is None


async def test_manual_run_does_not_shift_the_periodic_schedule(app, fake_llm, clock):
    jid = app.tasks.create("盯价格", "看价格", "interval@1h")["job_id"]
    planned = app.tasks.get(jid)["next_run_at"]
    _slow_once(fake_llm, clock, 3 * 60)  # 手动跑了 3 小时，越过了排着的那次
    await run_task(app, jid, trigger='manual')
    assert app.tasks.get(jid)["next_run_at"] == planned  # 手动运行不动排程：排着的那次仍到点就跑
    with app.db.write() as c:
        unchanged = app.tasks._schedule_after_run(c, jid, planned, clock["t"], shifts_schedule=False)
        shifted = app.tasks._schedule_after_run(c, jid, planned, clock["t"], shifts_schedule=True)
    assert unchanged == planned
    assert shifted == planned + 2 * 3600  # 明说要动排程时才按同一套规则排到越过的最后一个点


async def test_retry_keeps_the_original_beat(app, fake_llm, clock):
    jid = app.tasks.create("盯价格", "看价格", "interval@1h")["job_id"]
    clock["t"] = T0
    fake_llm.responder = lambda m, r, tl: (_ for _ in ()).throw(RuntimeError("relay down"))
    await run_task(app, jid, trigger='scheduled', scheduled_for=T0)
    row = app.tasks.get(jid)
    child = app.db.one("SELECT * FROM task_runs WHERE job_id=? AND status='queued' AND continues_run_id IS NOT NULL", (jid,))
    assert child is not None
    clock["t"] = child["ready_at"]
    _slow_once(fake_llm, clock, 2)
    await run_task(app, jid, trigger='retry', scheduled_for=row['next_run_at'])
    assert app.tasks.get(jid)["next_run_at"] == T0 + 3600  # 重试成功后仍按 T0 那一拍往后排


async def test_daily_interval_from_planned_time_keeps_wall_clock(app, fake_llm, clock):
    app.cfg.timezone = "America/New_York"
    planned = FALL.timestamp()
    jid = app.tasks.create("日报", "写日报", "interval@1d")["job_id"]
    clock["t"] = planned + 60
    _slow_once(fake_llm, clock, 30)
    await run_task(app, jid, trigger='scheduled', scheduled_for=planned)
    assert app.tasks.get(jid)["next_run_at"] == sch.next_run("interval@1d", FALL, NY).timestamp()  # 次日当地同一钟点（那天 25 小时）


def test_revoked_card_consent_stays_revoked(app, clock):
    """付款记录不是长期授权：权限页不列；撤掉卡上那一单的记录后它不再出现，也不会重新冒出来；聊天里说的「付吧」从来不算。"""
    _said_pay_at(app, T0)
    _card_at(app, T0 + 30)
    clock["t"] = T0 + 60
    (c,) = phone_pay.consents(app, SID, _Run("prun1"))
    assert c["source"] == "card" and c["source_id"] == "apv1" and c["until"] is None
    assert phone_pay.consume(app, SID, ["apv1"]) == 1
    assert phone_pay.consents(app, SID, _Run("prun1")) == []
    assert phone_pay.consume(app, SID, ["apv1"]) == 0
