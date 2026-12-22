# 主动消息软预算（用户决定 Q12，取代 11-11~11-13 的「无上限」；initiative/restraint.py）：
# 滚动 24 小时非紧急的条数按少 / 正常 / 多三档限；超出的合并存着不丢；紧急放行；安静时段内站内非紧急先存着；连着没理会降一档；
# 模型借聊天只能往少调；目标 loop 的进展和「等你定」同走这一个准入。假模型、不连网。
from __future__ import annotations

import json

import pytest

from test_proactive_exits import at, daytime, main_msgs, post, proactive_policy, row  # noqa: F401

from pam.initiative import proactive_settings as ps
from pam.initiative import restraint
from pam.store.db import now


def age_log(app, hours: float) -> None:
    """把已发出去的主动消息记录整体往前挪（模拟滚动窗口过去了）。"""
    with app.db.write() as c:
        c.execute("UPDATE proactive_log SET created_at=created_at-?", (hours * 3600,))


def test_defaults_are_three_tiers_with_normal_six(app):
    st = restraint.status(app)
    assert st["level"] == "normal" and st["limit"] == 6 and st["tiers"] == {"few": 3, "normal": 6, "many": 12} and st["window_hours"] == 24
    assert ps.settings(app)["budget"]["limit"] == 6


def test_over_budget_is_held_not_lost_and_released_merged(app):
    ps.update(app, {"budget": "few"})
    sent = [post(app, topic=f"第{i}件") for i in range(3)]
    assert all(row(app, x["item_id"])["message_id"] for x in sent) and restraint.used(app) == 3
    extra = [post(app, topic=f"多出来的{i}") for i in range(2)]
    for x in extra:  # 超额：存着，没进对话，没丢
        r = row(app, x["item_id"])
        assert r["held_reason"] == restraint.BUDGET_HELD and not r["message_id"] and r["status"] == "new"
    assert len(main_msgs(app)) == 3
    assert app.proactive_exits.flush() == 0  # 窗口还没过：仍然存着
    age_log(app, 25)  # 24 小时过去，预算腾出来
    assert app.proactive_exits.flush() == 2
    a, b = (row(app, x["item_id"]) for x in extra)
    assert a["message_id"] and a["message_id"] == b["message_id"] and not a["held_reason"]  # 合成一条发，两件都在
    assert len(main_msgs(app)) == 4
    assert restraint.used(app) == 1  # 合并的一张只占 1 条


def test_urgent_always_passes_and_does_not_use_budget(app):
    ps.update(app, {"budget": "few"})
    for i in range(3):
        post(app, topic=f"普通{i}")
    held = post(app, topic="普通被挡")
    assert row(app, held["item_id"])["held_reason"] == restraint.BUDGET_HELD
    hot = post(app, topic="快递被退回了", timely=True)
    assert row(app, hot["item_id"])["message_id"] and not row(app, hot["item_id"])["held_reason"]
    assert restraint.used(app) == 3  # 紧急的不占预算


def test_quiet_hours_hold_inapp_cards_until_it_ends(app, monkeypatch):
    at(app, monkeypatch, 23, 30)
    ps.update(app, {"quiet_hours": {"enabled": True, "start": "23:00", "end": "08:00"}})
    soft = post(app, topic="夜里看到的小事")
    r = row(app, soft["item_id"])
    assert r["held_reason"] == restraint.QUIET_HELD and not r["message_id"]  # 安静时段：站内也不弹
    hot = post(app, topic="夜里的急事", timely=True)
    assert row(app, hot["item_id"])["message_id"]  # 紧急放行
    assert app.proactive_exits.flush() == 0
    at(app, monkeypatch, 9)
    assert app.proactive_exits.flush() == 1 and row(app, soft["item_id"])["message_id"]  # 时段结束发出，没丢


def test_quiet_hold_can_be_turned_off(app, monkeypatch):
    at(app, monkeypatch, 23, 30)
    proactive_policy(app, "[budget]\nhold_in_quiet = false\n")
    assert row(app, post(app, topic="夜里照发")["item_id"])["message_id"]


def test_silence_steps_the_level_down_one_notch(app):
    assert restraint.effective_level(app) == "normal"
    with app.db.write() as c:  # 连着 4 条发出去超过 24 小时都没人理（窗口外，不占预算）
        for i in range(4):
            c.execute("INSERT INTO proactive_log(item_key,outcome,created_at) VALUES(?,?,?)", (f"msg:old{i}", "delivered", now() - (30 + i) * 3600))
    assert restraint.silence_streak(app) == 4
    assert restraint.effective_level(app) == "few" and restraint.status(app)["limit"] == 3 and restraint.status(app)["level"] == "normal"
    proactive_policy(app, "[budget]\nsilence_streak = 0\n")  # 0 = 不按沉默降档
    assert restraint.effective_level(app) == "normal"


def test_few_is_the_floor_when_silent(app):
    ps.update(app, {"budget": "few"})
    with app.db.write() as c:
        for i in range(6):
            c.execute("INSERT INTO proactive_log(item_key,outcome,created_at) VALUES(?,?,?)", (f"msg:old{i}", "delivered", now() - (30 + i) * 3600))
    assert restraint.effective_level(app) == "few"


def test_settings_roundtrip_and_validation(app):
    out = ps.update(app, {"budget": "many"})
    assert out["budget"]["level"] == "many" and out["budget"]["limit"] == 12
    assert ps.update(app, {"budget": {"level": "few"}})["budget"]["limit"] == 3
    with pytest.raises(ValueError):
        ps.update(app, {"budget": "unlimited"})
    assert "每天最多" not in ps.summary(app) and "不限条数" not in ps.summary(app) and "滚动 24 小时" in ps.summary(app)


def test_model_may_only_lower_the_level(app):
    ps.update(app, {"budget": "normal"})
    assert ps.tightens_only(app, {"budget": "few"}) and ps.tightens_only(app, {"budget": "normal"})
    assert not ps.tightens_only(app, {"budget": "many"})  # 调多：走 strict 校验，外来内容里的话不能借聊天放宽
    assert not ps.tightens_only(app, {"budget": "many", "enabled": False})


def test_test_injected_cards_do_not_use_budget(app):
    ps.update(app, {"budget": "few"})
    for i in range(5):
        post(app, topic=f"测试{i}", kind="event:message", payload={"test": True})
    assert restraint.used(app) == 0
    assert row(app, post(app, topic="真实的")["item_id"])["message_id"]


def test_pause_still_wins_and_flush_merges_nothing_early(app):
    ps.update(app, {"enabled": False})
    x = post(app, topic="关着时的事")
    assert row(app, x["item_id"])["held_reason"] == "主动消息已关闭"
    ps.update(app, {"enabled": True})
    assert row(app, x["item_id"])["message_id"]  # 放开就发（设置更新触发 flush）


def test_delivery_turn_is_held_when_over_budget(app, monkeypatch):
    """旧的投递回合出口也过准入：超预算先记 held 带重试时间，不跑模型回合。"""
    import asyncio

    ps.update(app, {"budget": "few"})
    for i in range(3):
        post(app, topic=f"普通{i}")
    ran = []
    monkeypatch.setattr(app.agent, "run_turn", lambda *a, **k: ran.append(1))  # 不该走到这里；setattr 会按真 run_turn 的签名校验调用
    m = {"handoff": "有件事", "priority": "regular", "kind": "heads_up", "urgent": False}
    out = asyncio.run(app.proactive_deliver.deliver("r1", m, [], [{"key": "k1", "source": "goal", "category": "goal", "title": "t"}]))
    assert out["outcome"] == "held" and out["reason"] == restraint.BUDGET_HELD and not ran
    assert json.loads(json.dumps(out))["outcome"] == "held"


def test_recent_gives_a_daily_baseline_without_writing_anything(app):
    """S-25：最近 7 天逐日的发出 / 紧急 / 存着 / 被忽略条数，随 proactive.settings 的 budget.recent 回显；只读。"""
    t = now()
    with app.db.write() as c:
        for i, pr in enumerate((None, None, "urgent")):
            c.execute("INSERT INTO proactive_log(item_key,outcome,priority,created_at) VALUES(?,?,?,?)", (f"msg:a{i}", "delivered", pr, t - 40 * 3600))
        c.execute("INSERT INTO proactive_log(item_key,outcome,created_at) VALUES('x','held',?)", (t - 40 * 3600,))
        c.execute("INSERT INTO proactive_log(item_key,outcome,created_at) VALUES('msg:b','delivered',?)", (t - 100,))  # 刚发的：还没到算忽略的时候
        c.execute("INSERT INTO proactive_log(item_key,outcome,created_at) VALUES('msg:old','delivered',?)", (t - 20 * 86400,))  # 窗口之外
    n = app.db.one("SELECT COUNT(*) AS n FROM proactive_log")["n"]
    rows = ps.settings(app)["budget"]["recent"]
    assert sum(x["delivered"] for x in rows) == 4 and sum(x["urgent"] for x in rows) == 1 and sum(x["held"] for x in rows) == 1
    assert sum(x["ignored"] for x in rows) == 3 and rows[0]["day"] >= rows[-1]["day"]
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_log")["n"] == n
