# B 类拍板批次 5（用户 11-20「没有明显问题的，按推荐的走」）第 1、2 件：
# ① 手机「等你接手」的卡有期限，超过 PAM_PROACTIVE_WAIT_CARD_S 收成「没等到你，已放下」（走 run_ended 同一个写口，card_state.reconcile 触发）
# ② 暂停 / 关闭期间存着的事件卡，恢复后超过 PAM_PROACTIVE_STASH_MAX_AGE_S 不再补发（flush）；答应过的提醒是定时任务，不走主动卡。
# 跑：uv run pytest tests/test_phone_card_expiry_stash.py
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from pam.chat import msg_label
from pam.conf import familiar_env
from pam.initiative import card_state
from pam.initiative import proactive_settings as ps
from pam.runtime import vars as v

H = 3600.0


@pytest.fixture(autouse=True)
def _clean():
    v.reset()
    card_state._LAST["at"] = 0.0
    yield
    v.reset()


@pytest.fixture(autouse=True)
def _not_quiet(monkeypatch):
    """flush 读本机真实钟点：23:00–08:00 跑时被安静时段拦下。默认固定成不在安静时段。"""
    from pam.initiative import quiet_hours

    monkeypatch.setattr(ps, "in_quiet", lambda at: False)
    monkeypatch.setattr(quiet_hours, "in_quiet", lambda at: False)


def _acted_card(app, monkeypatch, refs: dict, acted_ago=10 * H, topic="订票") -> str:
    monkeypatch.setattr(app.proactive_exits, "_gate", lambda timely: None)
    it = app.proactive_exits.post(exit="one_step", seen=f"微信说{topic}", did="查到就推到付款前", button=("查到就推到付款前", "confirm"), topic=topic, kind="material")
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET status='acted', acted_at=?, run_state='running', run_refs=? WHERE item_id=?", (time.time() - acted_ago, json.dumps(refs), it["item_id"]))
    return it["item_id"]


def _row(app, iid):
    return app.db.one("SELECT run_state, run_note, run_refs FROM proactive_exits WHERE item_id=?", (iid,))


# ---------- ① 等你接手的期限 ----------
def test_run_ended_waiting_stamps_the_time(app, monkeypatch):
    iid = _acted_card(app, monkeypatch, {})
    app.proactive_exits.attach_run(iid, "prun_w", "phone")
    app.proactive_exits.run_ended(iid, "prun_w", "waiting", "等你在手机上接手")
    ref = json.loads(_row(app, iid)["run_refs"])["prun_w"]
    assert ref["state"] == "waiting" and time.time() - ref["at"] < 5


@pytest.mark.parametrize("kind", ["phone", "browser"])
def test_waiting_past_deadline_is_set_down(app, monkeypatch, kind):
    iid = _acted_card(app, monkeypatch, {"p1": {"kind": kind, "state": "waiting", "note": "等你接手", "at": time.time() - 7 * H}})
    assert card_state.reconcile(app, force=True) == 1
    r = _row(app, iid)
    assert (r["run_state"], r["run_note"]) == ("failed", "没等到你，已放下")  # 去掉修复：一直是 running / 要你处理
    assert msg_label._card(app, [iid])["status"] == "没办成"


def test_waiting_within_deadline_or_other_work_running_is_untouched(app, monkeypatch):
    a = _acted_card(app, monkeypatch, {"p1": {"kind": "phone", "state": "waiting", "at": time.time() - 5 * H}}, topic="甲")
    b = _acted_card(app, monkeypatch, {"p1": {"kind": "phone", "state": "waiting", "at": time.time() - 9 * H}, "p2": {"kind": "browser", "state": "running"}}, topic="乙")
    c = _acted_card(app, monkeypatch, {"_turn": {"state": "waiting", "note": "等你回话"}}, topic="丙")  # 等你回话不是等你接手，不在这个期限里
    card_state.reconcile(app, force=True)
    assert _row(app, a)["run_state"] == "running" and _row(app, c)["run_state"] == "running"
    assert json.loads(_row(app, b)["run_refs"])["p1"]["state"] == "waiting" and _row(app, b)["run_state"] == "running"


def test_waiting_deadline_follows_config(app, monkeypatch):
    familiar_env.update(Path(app.cfg.data_dir), {"PAM_PROACTIVE_WAIT_CARD_S": "2h"})
    v.reset()
    iid = _acted_card(app, monkeypatch, {"p1": {"kind": "phone", "state": "waiting", "at": time.time() - 3 * H}})
    card_state.reconcile(app, force=True)
    assert _row(app, iid)["run_state"] == "failed"


# ---------- ② 存着的事件卡过期不补发 ----------
def _held(app, monkeypatch, topic, age_h, *, timely=True, work_id="w1"):
    """暂停期间来的一张卡（存着），created_at 拨到 age_h 小时前。"""
    monkeypatch.setattr(ps, "snoozed_until", lambda a: datetime.now(ps.tz(a)) + timedelta(hours=1))
    it = app.proactive_exits.post(exit="one_step", seen=f"看到{topic}", did=f"处理了{topic}", button=("好", "confirm"), topic=topic, kind="material", timely=timely, work_id=work_id)
    with app.db.write() as c:
        c.execute("UPDATE proactive_exits SET created_at=? WHERE item_id=?", (time.time() - age_h * H, it["item_id"]))
    assert _r(app, it["item_id"])["held_reason"] == "暂停中"
    return it["item_id"]


def _r(app, iid):
    return app.db.one("SELECT * FROM proactive_exits WHERE item_id=?", (iid,))


def test_stale_timely_event_card_is_not_flushed_after_resume(app, monkeypatch):
    old, fresh = _held(app, monkeypatch, "旧提醒", 13), _held(app, monkeypatch, "新提醒", 2, work_id="w2")
    monkeypatch.setattr(ps, "snoozed_until", lambda a: None)
    assert app.proactive_exits.flush() == 1
    assert _r(app, fresh)["presentation_id"] and not _r(app, old)["presentation_id"]  # 去掉修复：两张都发
    assert _r(app, old)["status"] == "new"  # 只是不补发，仍留在「主动发现」
    assert any(x["item_id"] == old for x in app.proactive_exits.list(discovery=True))
    assert app.proactive_exits.flush() == 0  # 过期的不会每轮都再被捞起来占名额


def test_old_non_event_or_non_timely_cards_still_flush(app, monkeypatch):
    plain = _held(app, monkeypatch, "普通旧卡", 30, timely=False, work_id="w3")  # 不是 timely
    notice = _held(app, monkeypatch, "模型出问题", 30, work_id=None)  # 不是触发来的事件卡（模型状态 notice 之类）
    monkeypatch.setattr(ps, "snoozed_until", lambda a: None)
    assert app.proactive_exits.flush() == 2
    assert _r(app, plain)["presentation_id"] and _r(app, notice)["presentation_id"]


def test_stash_age_follows_config(app, monkeypatch):
    familiar_env.update(Path(app.cfg.data_dir), {"PAM_PROACTIVE_STASH_MAX_AGE_S": "48h"})
    v.reset()
    iid = _held(app, monkeypatch, "旧提醒", 13)
    monkeypatch.setattr(ps, "snoozed_until", lambda a: None)
    assert app.proactive_exits.flush() == 1 and _r(app, iid)["presentation_id"]
