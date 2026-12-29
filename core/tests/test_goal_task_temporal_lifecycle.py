# 时间敏感目标与跟进任务的生命周期根治测试：
# 1) 过期的出行/票务/住宿/待支付/已作废目标自动归档为 retired，并经 end_attached 一并收尾子目标与绑定定时任务；
# 2) 常青工程/代码项目与长期个人目标（含多月前建的 crossdive、带地名修复任务、带日期代码任务、接手项目）绝不误归档；
# 3) 强时效跟进任务建时自动补齐有界 until_at；历史无截止的过期临时跟进任务自动 finished_reason='expired'；用户周期提醒与工程巡检绝不误停；
# 4) goals_bookkeeping._pulse 按 LRU 轮转覆盖全部进行中目标，不再只切前 30 条饿死其余目标。
from __future__ import annotations

from datetime import datetime
import json
from zoneinfo import ZoneInfo

import pytest
from conftest import finish, mk, step_of

from pam.base import design
from pam.store.db import now
from pam.tasking.goals_bookkeeping import PULSED, PULSE_SEEN
from pam.tasking.tasks import DONE, Scheduler
from pam.tasking.temporal import (
    evaluate_ephemeral_goal,
    evaluate_ephemeral_task_expiry,
    extract_dates,
    infer_ephemeral_task_until,
)

TZ = ZoneInfo("Asia/Shanghai")


def _ts(y: int, m: int, d: int, hh: int = 10, mm: int = 0) -> float:
    return datetime(y, m, d, hh, mm, tzinfo=TZ).timestamp()


def _set_created(app, table: str, id_col: str, row_id: str, ts: float) -> None:
    with app.db.write() as c:
        c.execute(f"UPDATE {table} SET created_at=?, updated_at=? WHERE {id_col}=?", (ts, ts, row_id))


def _pull(app, goal_id: str) -> None:
    with app.db.write() as c:
        c.execute("UPDATE goals SET loop_cfg=? WHERE goal_id=?", ('{"origin": "agent_history"}', goal_id))


def _override_goals(app, text: str) -> None:
    p = app.cfg.data_dir / "design" / "policies" / "goals.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


# ---------- 1. 过期出行 / 票务 / 住宿 / 已作废目标自动归档 + 级联收尾 ----------
def test_overdue_trip_and_voided_goals_auto_retire_and_cascade(app):
    t_nov18 = _ts(2026, 11, 18)
    t_nov20 = _ts(2026, 11, 20)
    t_nov23 = _ts(2026, 11, 23)
    t_nov24 = _ts(2026, 11, 24)
    t_dec28 = _ts(2026, 12, 28, 21, 0)

    # 三亚行（父目标 + 子目标 + 绑定任务）
    sanya = app.goals.create("11 月 28–29 日三亚行", "11-28 北京→三亚，11-29 三亚→北京")
    sanya_go = app.goals.create("去程机票：11-27 周五晚上 北京 → 三亚", "", parent_id=sanya["goal_id"])
    sanya_hotel = app.goals.create("三亚住宿：11-27 入住、11-29 退房两晚", "", parent_id=sanya["goal_id"])
    for g in (sanya, sanya_go, sanya_hotel):
        _set_created(app, "goals", "goal_id", g["goal_id"], t_nov20)
    attached_task = app.tasks.create(
        "跟进三亚机票出票", "看美团机票订单状态", "daily@10:00",
        goal_id=sanya["goal_id"], created_by="assistant", done_when="已出票",
    )

    # 大连行（明确过期）
    dalian = app.goals.create("12 月 5–6 日大连行", "", momentum="出发日12-05已过：订单未成立")
    _set_created(app, "goals", "goal_id", dalian["goal_id"], t_nov24)

    # 吕梁行（明确作废，即使在出发日之前也应归档）
    lvliang = app.goals.create(
        "12 月 5–6 日吕梁行",
        "吕梁这件已作废：L 11:22 改成去太原，你要办的那件已改成查太原往返机票和酒店。",
        momentum="这条已作废：L改去太原。",
    )
    lvliang_child = app.goals.create("去程机票：12-05 周六 北京 → 吕梁", "", parent_id=lvliang["goal_id"])
    _set_created(app, "goals", "goal_id", lvliang["goal_id"], t_nov23)
    _set_created(app, "goals", "goal_id", lvliang_child["goal_id"], t_nov23)

    # 跨月未过期行程（11-30 ~ 12-02 在 12-03 仍在 3 天宽限期内，不应提前归档）
    taiyuan = app.goals.create("11 月 30 日 – 12 月 2 日太原行", "北京→太原往返")
    _set_created(app, "goals", "goal_id", taiyuan["goal_id"], t_nov18)

    # 跨年未来行程（12-28 建的 1 月 10–12 日东京行，不得误归档）
    tokyo = app.goals.create("1 月 10–12 日东京行", "1 月 10 日去东京，1 月 12 日回")
    _set_created(app, "goals", "goal_id", tokyo["goal_id"], t_dec28)

    # 在 11-24（吕梁行出发前）先扫一次：只有明确作废的吕梁行及其子目标归档
    early = app.goals.sweep_expired(at=_ts(2026, 11, 24, 12, 0))
    assert [x["goal_id"] for x in early] == [lvliang["goal_id"]]
    assert early[0]["reason"] == "voided"
    assert app.goals.get(lvliang["goal_id"])["status"] == "retired"
    assert app.goals.get(lvliang_child["goal_id"])["status"] == "retired"
    assert app.goals.get(sanya["goal_id"])["status"] == "active"
    assert app.goals.get(dalian["goal_id"])["status"] == "active"
    assert app.goals.get(taiyuan["goal_id"])["status"] == "active"

    # 在 12-03 扫一次：三亚行（11-29 结束 + 4 天 > 3）归档并级联收尾子目标与绑定任务；太原行（12-02 结束仅 1 天）仍保持 active
    mid = app.goals.sweep_expired(at=_ts(2026, 12, 3, 12, 0))
    assert [x["goal_id"] for x in mid] == [sanya["goal_id"]]
    assert app.goals.get(sanya["goal_id"])["status"] == "retired"
    assert "已自动归档" in app.goals.get(sanya["goal_id"])["momentum"]
    assert app.goals.get(sanya_go["goal_id"])["status"] == "retired"
    assert app.goals.get(sanya_hotel["goal_id"])["status"] == "retired"
    t_row = app.tasks.get(attached_task["job_id"])
    assert t_row["enabled"] == DONE and t_row["finished_reason"] == "goal_done" and t_row["next_run_at"] is None
    assert app.goals.get(taiyuan["goal_id"])["status"] == "active"
    # 自动归档不播庆祝事件
    evs = [json.loads(r["payload"]) for r in app.db.all("SELECT payload FROM events WHERE type='goal.updated'")]
    assert not any(e.get("completed") for e in evs if e.get("goal_id") == sanya["goal_id"])

    # 在 12-28 扫一次：大连行、太原行归档；跨年未来东京行保持 active
    late = app.goals.sweep_expired(at=t_dec28)
    assert {x["goal_id"] for x in late} == {dalian["goal_id"], taiyuan["goal_id"]}
    assert app.goals.get(dalian["goal_id"])["status"] == "retired"
    assert app.goals.get(taiyuan["goal_id"])["status"] == "retired"
    assert app.goals.get(tokyo["goal_id"])["status"] == "active"


# ---------- 2. 常青工程/代码项目与个人长期目标严格保留（零误伤） ----------
def test_evergreen_coding_and_personal_projects_strictly_preserved(app):
    old_ts = _ts(2026, 9, 15)  # 3 个多月前
    now_ts = _ts(2026, 12, 28, 21, 0)

    projects = [
        app.goals.create("crossdive", "跨设备无障碍操控与虚拟屏框架"),
        app.goals.create("修复天津主动消息延迟问题", "排查推送链路里天津行程卡片延迟发送的根因"),
        app.goals.create("11 月 25 日前修复 crossdive Android 虚拟屏渲染 bug", "验证真机与虚拟屏输入回读"),
        app.goals.create("获取美团火车票截图并完善下单页知识", "需要补充 APP.md 页面特征，11-19 记录"),
        app.goals.create("完成三亚机票购买流程演示视频的剪辑方案", "11-22 剪辑 30 秒演示视频"),
        app.goals.create("准备半马", "每周跑三次", momentum="11 月 20 日比赛，已报名"),
        app.goals.create("学西班牙语", "每天背 30 个词"),
        app.goals.create("存钱买房", "每月存 5000"),
    ]
    handoff = app.goals.create("11 月 21 日复盘记录", "从外部 AI 工具接手的会话")
    _pull(app, handoff["goal_id"])
    projects.append(handoff)

    for g in projects:
        _set_created(app, "goals", "goal_id", g["goal_id"], old_ts)

    swept = app.goals.sweep_expired(at=now_ts)
    assert swept == []
    for g in projects:
        assert app.goals.get(g["goal_id"])["status"] == "active", g["title"]


# ---------- 3. 时间敏感跟进任务：建时强制有界 + 过期自动结束，不误伤用户提醒与工程监控 ----------
def test_ephemeral_task_creation_bounds_and_sweep_expiry(app):
    # 3a. 建时强制补齐有界 until_at（待支付单 / 实时打车 / 酒店预订）
    pay = app.tasks.track(
        "跟进携程G2551待支付单",
        "在携程App「我的订单」里看北京南→天津南 G2551 待支付单状态",
        "daily@10:00",
        done_when="订单显示已取消或已过期",
        object_key="携程g2551待支付单",
    )
    t_pay = app.tasks.get(pay["job_id"])
    assert t_pay["until_at"] is not None
    assert 0 < t_pay["until_at"] - t_pay["created_at"] <= 3 * 86400 + 60

    ride = app.tasks.track(
        "跟进滴滴司机到达状态",
        "去滴滴出行 App 看司机实时位置和预计到达时间",
        "daily@09:00",
        done_when="司机已到达上车点，或订单显示已上车/已完成",
        object_key="滴滴出行当前订单",
    )
    t_ride = app.tasks.get(ride["job_id"])
    assert t_ride["until_at"] is not None
    assert 0 < t_ride["until_at"] - t_ride["created_at"] <= 24 * 3600 + 60

    hotel = app.tasks.track(
        "跟进三亚酒店入住确认",
        "看美团酒店订单是否已确认入住",
        "interval@4h",
        done_when="订单显示已确认",
        object_key="三亚酒店订单",
    )
    t_hotel = app.tasks.get(hotel["job_id"])
    assert t_hotel["until_at"] is not None
    assert 0 < t_hotel["until_at"] - t_hotel["created_at"] <= 14 * 86400 + 60

    # 已过期很久的事件直接拒绝新建僵尸任务
    with pytest.raises(ValueError, match="截止时间已经过了"):
        app.tasks.track(
            "跟进携程G2551待支付单",
            "看 2020-01-01 北京南→天津南 G2551 待支付单状态",
            "daily@10:00",
            done_when="订单显示已取消或已过期",
            object_key="携程g255120200101待支付单",
        )

    # 3b. 历史库里无 until_at 的过期临时任务：expire() 自动标为 enabled=-1, finished_reason='expired'
    legacy_pay = app.tasks.create(
        "跟进携程G2551待支付单",
        "在携程App「我的订单」里看北京南→天津南 G2551 二等座 ¥61 这张待支付单的状态",
        "daily@10:00",
        done_when="订单显示已取消或已过期",
        object_key="携程g25512026112661待支付单",
        created_by="assistant",
    )
    legacy_ride = app.tasks.create(
        "跟进滴滴司机到达状态",
        "去滴滴出行 App 只读看一眼当前订单的司机实时位置和预计到达时间",
        "daily@09:00",
        done_when="司机已到达上车点，或订单显示已上车/已完成",
        object_key="滴滴出行当前订单旧",
        created_by="assistant",
    )
    legacy_parcel = app.tasks.create(
        "跟进猫抓板快递",
        "去拼多多订单看猫抓板物流",
        "interval@4h",
        done_when="物流显示已签收",
        object_key="猫抓板快递旧",
        created_by="assistant",
    )
    # 合法用户周期提醒（绝对不能停）
    user_habit = app.tasks.create(
        "每天提醒喝水",
        "提醒用户喝一杯水",
        "daily@10:00",
        created_by="user",
    )
    user_flight_watch = app.tasks.create(
        "每周查北京到三亚特价机票",
        "帮我每周看一次机票价格趋势",
        "weekly@mon-09:00",
        created_by="user",
    )
    # 合法工程监控任务（created_by='assistant'，绝对不能误停）
    eng_watch = app.tasks.create(
        "跟进通话录音文件名核实",
        "去手机上打开录音机 App 核对通话录音文件名列表",
        "daily@20:00",
        done_when="读到通话录音的文件名列表",
        object_key="通话录音文件名与存放目录",
        created_by="assistant",
    )
    eng_pipeline = app.tasks.create(
        "跟进 Familiar 画像链路落地状态",
        "检查画像链路就绪状态与 pytest 结果",
        "daily@20:00",
        done_when="验证通过",
        object_key="puseportrait",
        created_by="assistant",
    )

    nov21 = _ts(2026, 11, 21, 8, 54)
    for row in (legacy_pay, legacy_ride, legacy_parcel, user_habit, user_flight_watch, eng_watch, eng_pipeline):
        _set_created(app, "tasks", "job_id", row["job_id"], nov21)

    dec28 = _ts(2026, 12, 28, 21, 0)
    seen_events = []
    app.bus.observe(lambda ev: seen_events.append(ev["payload"]) if ev.get("event") == "tasks.updated" else None)

    n_expired = app.tasks.expire(at=dec28)
    assert n_expired >= 3

    for jid in (legacy_pay["job_id"], legacy_ride["job_id"], legacy_parcel["job_id"]):
        row = app.tasks.get(jid)
        assert row["enabled"] == DONE and row["finished_reason"] == "expired" and row["next_run_at"] is None
        assert any(e.get("job_id") == jid and e.get("finished_reason") == "expired" for e in seen_events)

    for jid in (user_habit["job_id"], user_flight_watch["job_id"], eng_watch["job_id"], eng_pipeline["job_id"]):
        row = app.tasks.get(jid)
        assert row["enabled"] == 1 and row["finished_reason"] is None, row["title"]


# ---------- 4. _pulse LRU 轮转覆盖所有进行中目标，消除前 30 条饿死 ----------
async def test_pulse_rotates_across_all_active_goals_without_starvation(app, fake_llm):
    _override_goals(app, "[bookkeeping]\npulse_limit = 2\n")
    pulled = [app.goals.create(f"crossdive 子任务 {i}", "长期工程项目")["goal_id"] for i in range(5)]
    for gid in pulled:
        _pull(app, gid)
    mine = app.goals.create("crossdive 核心重构", "长期架构目标")["goal_id"]

    pulsed_batches: list[list[str]] = []

    def resp(m, role, t):
        if step_of(m) == "goals_bookkeeping/pulse":
            body = m[0]["content"]
            import re
            pulsed_batches.append(re.findall(r'goal_id="(goal_[^"]+)"', body))
        return finish(outcome="no_change", reason="ok")

    fake_llm.responder = resp

    # 连续跑 5 轮 pulse：每次最多 2 个，必须把全部 5 个接手目标都轮转覆盖到，且 mine 也持续得到刷新
    for _ in range(5):
        app.db.kv_set(PULSED, "")
        await app.goals_bookkeeping.run(force=True)

    assert len(pulsed_batches) == 5
    visited = {gid for batch in pulsed_batches for gid in batch}
    assert set(pulled) <= visited, f"有目标被饿死：{set(pulled) - visited}"
    assert mine in visited
    assert app.db.kv_get(PULSE_SEEN) is not None


async def test_bookkeeping_run_sweeps_expired_without_llm_when_nothing_else_due(app, fake_llm):
    old_trip = app.goals.create("11 月 21–22 日天津往返", "北京↔天津高铁")
    _set_created(app, "goals", "goal_id", old_trip["goal_id"], _ts(2026, 11, 18))
    # 今天已经 pulse 过且没有新消息：仍应在零模型调用下完成确定性过期归档
    app.db.kv_set(PULSED, datetime.now(app.tasks.tz).strftime("%Y-%m-%d"))
    res = await app.goals_bookkeeping.run()
    assert res["outcome"] == "updated"
    assert res["applied"] == {"retired": [old_trip["goal_id"]]}
    assert app.goals.get(old_trip["goal_id"])["status"] == "retired"
    assert not fake_llm.calls


def test_date_parser_rejects_versions_and_parses_ranges():
    anchor = datetime(2026, 11, 20, tzinfo=TZ).date()
    assert extract_dates("发布 Familiar v0.4.0.1 和 CARD-01/02/03 修复", anchor) == []
    assert extract_dates("11 月 21–22 日天津往返", anchor) == [
        datetime(2026, 11, 21, tzinfo=TZ).date(),
        datetime(2026, 11, 22, tzinfo=TZ).date(),
    ]
    assert extract_dates("11 月 30 日 – 12 月 2 日太原行", anchor) == [
        datetime(2026, 11, 30, tzinfo=TZ).date(),
        datetime(2026, 12, 2, tzinfo=TZ).date(),
    ]
    assert extract_dates("携程g25512026112661待支付单", anchor, allow_compact=True) == [
        datetime(2026, 11, 26, tzinfo=TZ).date(),
    ]
    dec20 = datetime(2026, 12, 20, tzinfo=TZ).date()
    assert extract_dates("12 月 30 日 – 1 月 2 日三亚行", dec20) == [
        datetime(2026, 12, 30, tzinfo=TZ).date(),
        datetime(2027, 1, 2, tzinfo=TZ).date(),
    ]


def test_scheduler_boot_sweeps_overdue_goals_and_tasks(app):
    import asyncio

    trip = app.goals.create("11 月 28–29 日三亚行", "往返三亚")
    _set_created(app, "goals", "goal_id", trip["goal_id"], _ts(2026, 11, 20))
    task = app.tasks.create(
        "跟进携程G2551待支付单",
        "看北京南→天津南 G2551 待支付单状态",
        "daily@10:00",
        done_when="订单显示已取消或已过期",
        object_key="携程g25512026112661待支付单",
        created_by="assistant",
    )
    _set_created(app, "tasks", "job_id", task["job_id"], _ts(2026, 11, 21))

    sched = mk(app, Scheduler)
    sched.boot(asyncio.Event())

    assert app.goals.get(trip["goal_id"])["status"] == "retired"
    assert app.tasks.get(task["job_id"])["enabled"] == DONE
    assert app.tasks.get(task["job_id"])["finished_reason"] == "expired"
