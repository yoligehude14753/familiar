# 缺口补扫 G3（turn / initiative）：正在判的材料触发不再被并进新材料、巡检每轮封顶后没轮到的会话下一轮还能补看、
# 「只会收紧」的暂停判定不再把提前结束暂停算成收紧。
# 跑：PYTHONPATH=<worktree>/core/src:<worktree>/diary/src uv run pytest tests/test_turn_initiative_misc.py
from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from test_im_patrol import T, clock, notif, put, triggers  # noqa: F401
from test_proactive_pipeline import _companion_defaults, _restore_design_state, policy  # noqa: F401
from test_proactive_triggers import BASE, obs, trigs

from pam.initiative import im_patrol as ip
from pam.initiative import proactive_settings as ps


@pytest.fixture
def manual_ticks(app):
    policy(app, BASE)
    app.proactive._executor = None


# ---------- 正在判的材料触发不并 ----------
def test_material_arriving_while_judging_gets_its_own_trigger(app, manual_ticks):
    tr = app.proactive
    obs(app, "g_a1", "mac.fs", "file.meta", "~/Documents/甲.md")
    assert tr.collect() == 1
    first = trigs(app)[0]
    tr.judging.add(first["trigger_id"])  # 这一条正在等模型
    obs(app, "g_a2", "mac.fs", "file.meta", "~/Documents/乙.md")
    assert tr.collect() == 1
    rows = trigs(app)
    assert len(rows) == 2 and "乙" not in first["detail"]
    assert next(t for t in rows if t["trigger_id"] == first["trigger_id"])["detail"] == first["detail"]  # 正在判的那条内容不动


def test_material_still_merges_when_nothing_is_judging(app, manual_ticks):
    tr = app.proactive
    obs(app, "g_b1", "mac.fs", "file.meta", "~/Documents/甲.md")
    assert tr.collect() == 1
    obs(app, "g_b2", "mac.fs", "file.meta", "~/Documents/乙.md")
    assert tr.collect() == 0 and len(trigs(app)) == 1 and "新增 2 条" in trigs(app)[0]["title"]


# ---------- 巡检封顶后没轮到的会话下一轮补看 ----------
def test_patrol_cap_leaves_the_rest_for_the_next_round(app, clock, monkeypatch):
    app.modules.set("phone", True)
    orig = ip.pol()
    monkeypatch.setattr(ip, "pol", lambda: type("P", (), {"get": staticmethod(lambda k, d=None: 2 if k == "patrol.max_per_round" else orig.get(k, d))})())
    assert app.im_patrol.patrol()["skipped"] == "first_round"
    clock["t"] = T + 1800
    for i, who in enumerate(("甲", "乙", "丙", "丁")):
        put(app, notif(f"{who}说：周六一起吃饭吗", who=who, at=T - 3 * 3600 + i), created=T + 600 + i)
    assert app.im_patrol.patrol()["queued"] == 2
    clock["t"] = T + 3600
    assert app.im_patrol.patrol()["queued"] == 2  # 上一轮没轮到的两个这一轮补上
    clock["t"] = T + 5400
    assert app.im_patrol.patrol()["queued"] == 0
    assert len(triggers(app)) == 4


def test_patrol_cap_does_not_stick_when_event_triggers_are_off(app, clock, monkeypatch):
    app.modules.set("phone", True)
    orig = ip.pol()
    monkeypatch.setattr(ip, "pol", lambda: type("P", (), {"get": staticmethod(lambda k, d=None: 1 if k == "patrol.max_per_round" else orig.get(k, d))})())
    app.im_patrol.patrol()
    clock["t"] = T + 1800
    for i, who in enumerate(("甲", "乙")):
        put(app, notif("周六一起吃饭吗", who=who, at=T - 3 * 3600 + i), created=T + 600 + i)
    monkeypatch.setattr(app.proactive, "kind_on", lambda k: False)
    app.im_patrol.patrol()
    assert float(app.db.kv_get(ip.CURSOR)) == T + 1800  # 触发那头关着：游标照旧推到本轮，不卡在没人接的会话上


# ---------- 暂停：只有延后才算收紧 ----------
@pytest.fixture
def snoozed_3d(app):
    until = (datetime.now(app.tasks.tz) + timedelta(days=3)).isoformat(timespec="minutes")
    ps.update(app, {"snooze_until": until})
    return until


def test_ending_or_shortening_a_pause_is_not_tightening(app, snoozed_3d, _restore_design_state):
    soon = (datetime.now(app.tasks.tz) + timedelta(hours=2)).isoformat(timespec="minutes")
    past = (datetime.now(app.tasks.tz) - timedelta(days=1)).isoformat(timespec="minutes")
    for v in ("", None, soon, past):
        assert ps.tightens_only(app, {"snooze_until": v}) is False, v


def test_starting_or_extending_a_pause_is_tightening(app, _restore_design_state):
    later = (datetime.now(app.tasks.tz) + timedelta(days=5)).isoformat(timespec="minutes")
    assert ps.tightens_only(app, {"snooze_until": later}) is True  # 现在没有暂停：新设一个
    ps.update(app, {"snooze_until": (datetime.now(app.tasks.tz) + timedelta(days=1)).isoformat(timespec="minutes")})
    assert ps.tightens_only(app, {"snooze_until": later}) is True  # 往后延
    assert ps.tightens_only(app, {"enabled": False, "snooze_until": later}) is True
