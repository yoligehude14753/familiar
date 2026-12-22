# 设置页的类别开关（policies/proactive.toml [categories]）落在投递收敛点 restraint 上：
# 关掉「目标进展」后，目标 loop 的进展 / 收尾、项目合并说、目标旁聊都不再发（0.6.1 之前只有 coldstart / studying 各自判过一次，
# 关掉目标进展照样出消息）；事件卡按「从哪些地方主动」的来源与触发种类管，不看类别；用户自己建的定时任务不受影响。
# 出口 → 类别的对应只有一处：proactive_settings.OUTLET_CATEGORY。
from __future__ import annotations

import json

import pytest

from pam.initiative import proactive_settings as ps
from pam.initiative import restraint
from pam.store.db import now
from pam.tasking.loops import HELD_KV


@pytest.fixture
def goal(app, monkeypatch):
    """一个开了 loop 的用户目标 + 关掉安静时段的墙钟（夜里跑会把消息全存着）。"""
    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    monkeypatch.setattr("pam.initiative.quiet_hours.in_quiet", lambda at: False)
    g = app.goals.create("盯快递到签收", "猫抓板那单")
    app.loops.start(g["goal_id"], done_when="物流显示已签收", every="interval@1h")
    return app.db.one("SELECT * FROM goals WHERE goal_id=?", (g["goal_id"],))


def sent(app) -> list[str]:
    return [r["content"] for r in app.db.all("SELECT content FROM messages WHERE meta LIKE '%goal_loop%' ORDER BY created_at, rowid")]


def held(app) -> list[dict]:
    return json.loads(app.db.kv_get(HELD_KV) or "[]")


def test_goal_progress_is_sent_when_category_is_on(app, goal):
    """默认开着：和以前一样发，返回 True。"""
    assert app.loops._deliver(goal, "进度：A 店已发货", now()) is True
    assert sent(app) == ["进度：A 店已发货"]


def test_goal_progress_is_dropped_when_category_is_off(app, goal):
    """设置里关掉「目标进展」：不发、也不存着（存着等设置变好 = 以后一次性倒出来，更打扰）。"""
    ps.update(app, {"categories": [{"key": "goal", "enabled": False}]})
    assert ps.category_on("goal") is False
    assert app.loops._deliver(goal, "进度：A 店已发货", now()) is False
    assert sent(app) == [] and held(app) == []


def test_goal_done_state_is_dropped_too(app, goal):
    """收尾 / 出事那几种状态以前无条件放行：类别关着时也不发（关掉就是不想收到）。"""
    ps.update(app, {"categories": [{"key": "goal", "enabled": False}]})
    assert app.loops._deliver(goal, "这单签收了", now(), state="done") is False
    assert sent(app) == []


def test_held_tells_are_flushed_out_when_category_is_off(app, goal, monkeypatch):
    """安静时段里先存着的进展：设置里关掉这一类之后再冲一次，不再发出去，也不留在队列里。"""
    quiet = {"on": True}
    monkeypatch.setattr("pam.initiative.quiet_hours.in_quiet", lambda at: quiet["on"])
    t = now()
    assert app.loops._deliver(goal, "进度一", t) is True and len(held(app)) == 1
    assert app.loops._deliver(goal, "进度二", t + 1) is True and len(held(app)) == 2
    quiet["on"] = False
    ps.update(app, {"categories": [{"key": "goal", "enabled": False}]})
    app.loops._flush_tells(t + 300)
    assert sent(app) == [] and held(app) == []


def test_category_gate_does_not_consume_budget(app):
    """被类别挡下的不发也不占预算：不写 reserved 行（占位会在 10 分钟后才过期，等于白白吃掉额度）。"""
    ps.update(app, {"categories": [{"key": "coldstart", "enabled": False}]})
    before = restraint.used(app)
    slot, blocked = restraint.reserve(app, "pm_x", run_id=None, urgent=False, priority=None, category=None, gate=ps.outlet_category("coldstart"))
    assert slot is None and blocked == (restraint.CATEGORY_HELD, None)
    assert restraint.used(app) == before


def test_hold_passes_through_when_category_is_on(app, monkeypatch):
    """类别开着、也不在安静时段、预算有空位：hold 不挡（类别这一维不能把正常消息掐掉）。"""
    monkeypatch.setattr("pam.initiative.quiet_hours.in_quiet", lambda at: False)
    assert restraint.hold(app, gate=ps.outlet_category("goal_loop")) is None


def test_outlet_map_only_names_real_categories(app):
    """出口 → 类别的映射只能指向 policy 里真有的键，且不能既「有类别」又「不按类别管」。"""
    assert set(ps.OUTLET_CATEGORY.values()) <= set(ps.categories())
    assert not (set(ps.OUTLET_CATEGORY) & ps.OUTLET_NO_CATEGORY)
    # 事件卡归 sources / triggers.kinds 管，用户自建的定时任务按设计不受主动设置约束：这两条出口不许悄悄接上类别
    assert ps.outlet_category("proactive_card") is None and ps.outlet_category("task") is None
    # 没登记的出口不按类别管（老调用方不用改）
    assert ps.outlet_category("") is None and ps.outlet_category("not_an_outlet") is None


async def test_hand_off_and_reserve_give_the_same_reason(app, monkeypatch):
    """类别这一维只有一份判定：工作单入口（studying）与投递前的占位给同一句原因，不各写一份。"""
    monkeypatch.setattr(ps, "category_on", lambda key: False)
    gate = ps.outlet_category("studying")
    assert restraint.category_gate(app, gate) == (restraint.CATEGORY_HELD, None)
    out = await app.proactive_work.hand_off({"summary": "简报", "kind": "material", "key": "k1"}, [], "写一份简报",
                                            gate=gate, decide=lambda _text: None)
    assert out["status"] == "skipped" and out["reason"] == restraint.CATEGORY_HELD
