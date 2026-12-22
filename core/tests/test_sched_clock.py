# 调度按「模型看到的现在」判时间（6J 的时钟错位回归）：
#   ENV 现象：6J 两条线都报「这台机器的时钟现在是 12 月 12 日」「一次性任务的时间已过期」——案例时钟被冻在
#   2026-12-09T09:00（`test.set_clock` → PAM_TEST_NOW），而 `Tasks.compute_next` / `due()` 拿的是
#   `store.db.now()`（机器真实钟 12-12），于是「明天 9:45」（12-10）被判成已经过去。
#   规矩：**调度决策**（下次触发 / 到点 / 一次性过期 / 错过点）走 `clock.scheduler_now()`；
#   **入库与审计**（created_at / updated_at / started_at / ready_at）仍走 `store.db.now()`。
# 运行：cd core && .venv/bin/python -m pytest tests/test_sched_clock.py -q
from __future__ import annotations

import time
from datetime import datetime

import pytest

FROZEN = "2026-12-09T09:00:00+08:00"


def _epoch(iso: str) -> float:
    return datetime.fromisoformat(iso).timestamp()


def _freeze(monkeypatch, iso: str = FROZEN) -> None:
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", iso)


def _thaw(monkeypatch) -> None:
    monkeypatch.delenv("PAM_TEST_MODE", raising=False)
    monkeypatch.delenv("PAM_TEST_NOW", raising=False)


# ---------- ① 冻结钟下，「明天 9:45」建得起来 ----------
def test_runonce_tomorrow_is_not_expired_under_frozen_clock(app, monkeypatch):
    _freeze(monkeypatch)
    task = app.tasks.create("评审提醒", "到点提醒我", "runonce@2026-12-10T09:45:00+08:00")
    assert task["next_run_at"] == pytest.approx(_epoch("2026-12-10T09:45:00+08:00"))
    # 还没到点：这一拍不认领
    assert task["job_id"] not in {t["job_id"] for t in app.tasks.due()}


# ---------- ② 真实钟下，同一个时间点仍然是「已过期」（生产语义不动）----------
def test_runonce_is_still_expired_under_real_clock(app, monkeypatch):
    _thaw(monkeypatch)
    with pytest.raises(ValueError, match="一次性任务的时间已过期"):
        app.tasks.create("评审提醒", "到点提醒我", "runonce@2026-12-10T09:45:00+08:00")


# ---------- ③ 入库时间戳仍用真实钟（冻结不许污染审计口径）----------
def test_created_at_stays_real_time(app, monkeypatch):
    _freeze(monkeypatch)
    before = time.time()
    task = app.tasks.create("评审提醒", "到点提醒我", "runonce@2026-12-10T09:45:00+08:00")
    assert before - 5 <= task["created_at"] <= time.time() + 5
    assert task["created_at"] != pytest.approx(_epoch(FROZEN), abs=1)


# ---------- ④ 按钟点的排程，基准是冻结的今天 ----------
def test_wall_clock_next_run_follows_frozen_today(app, monkeypatch):
    _freeze(monkeypatch)
    nxt = app.tasks.compute_next("daily@09:45")
    assert nxt == pytest.approx(_epoch(FROZEN) + 45 * 60)


# ---------- ⑤ 到点判断同一把尺：冻结现在之前的不认领，之后的才认领 ----------
def test_due_uses_same_clock_as_compute_next(app, monkeypatch):
    _freeze(monkeypatch)
    early = app.tasks.create("早的", "x", "interval@1h", due_at=_epoch(FROZEN) - 60)
    late = app.tasks.create("晚的", "x", "interval@1h", due_at=_epoch(FROZEN) + 3600)
    ids = {t["job_id"] for t in app.tasks.due()}
    assert early["job_id"] in ids
    assert late["job_id"] not in ids


# ---------- ⑥ 错过点（missed_slot）也按冻结钟数 ----------
def test_missed_slot_follows_frozen_clock(app, monkeypatch):
    _freeze(monkeypatch)
    first = _epoch("2026-12-09T07:00:00+08:00")  # 冻结现在之前两小时
    slot = app.tasks.missed_slot("daily@08:00", first)
    assert slot is not None
    assert slot <= _epoch(FROZEN)
