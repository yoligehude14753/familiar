# tools/cron 单元测试：SCHEDULE_HELP 内容、when 时间格式化、_job 查询、
# register_cron_tools 注册覆盖与动作集合。
# 跑：uv run pytest tests/test_cron_core.py
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from pam.tools.cron import SCHEDULE_HELP, _job, when
from pam.tools.cron import register as register_cron_tools


# ---------- SCHEDULE_HELP ----------

@pytest.mark.parametrize("kind", ["runonce", "interval", "daily", "weekly", "monthly"])
def test_schedule_help_mentions_kind(kind):
    assert f"{kind}@" in SCHEDULE_HELP


# ---------- when ----------

def test_when_none_returns_none(app):
    assert when(app, None) is None


def test_when_zero_returns_none(app):
    assert when(app, 0) is None


def test_when_formats_timestamp(app):
    # 取一个固定时间戳，按 app.tasks.tz 时区格式化
    ts = 1730000000.0  # 2024-10-26 22:26:40 UTC
    s = when(app, ts)
    # 交给模型的是能直接念给他的说法：他时区下的日期和几点，不带时区名、UTC 偏移（bugs-0.3.9.3 MC25）
    hm = datetime.fromtimestamp(ts, tz=app.tasks.tz).strftime("%H:%M")
    assert s and s.endswith(hm) and "/" not in s and "+" not in s and "T" not in s
    assert when(app, None) is None


# ---------- _job ----------

def test_job_returns_none_for_missing(app):
    assert _job(app, {"job_id": "nonexistent"}) is None


def test_job_returns_none_for_empty(app):
    assert _job(app, {}) is None


def test_job_returns_none_for_none(app):
    assert _job(app, {"job_id": None}) is None


# ---------- register_cron_tools ----------

def test_register_cron_tools_registers_cron(app):
    register_cron_tools(app.tools)
    t = app.tools.get("cron")
    assert t is not None


def test_register_cron_tools_has_add_action(app):
    register_cron_tools(app.tools)
    t = app.tools.get("cron")
    assert t is not None and "add" in t.actions


def test_register_cron_tools_has_list_action(app):
    register_cron_tools(app.tools)
    t = app.tools.get("cron")
    assert t is not None and "list" in t.actions


def test_register_cron_tools_has_all_actions(app):
    register_cron_tools(app.tools)
    t = app.tools.get("cron")
    assert t is not None
    for a in ("add", "list", "view", "update", "remove", "run", "runs", "status", "add_artifact_action"):
        assert a in t.actions, f"动作 {a!r} 缺失"


def test_register_cron_tools_idempotent(app):
    register_cron_tools(app.tools)
    register_cron_tools(app.tools)  # 重复注册不应崩溃
    assert app.tools.get("cron") is not None


# ---------- 调度器状态（status 动作） ----------

async def test_status_action_returns_dict(app):
    register_cron_tools(app.tools)
    t = app.tools.get("cron", {"action": "status"})
    assert t is not None
    # 直接调 handler（status 不需要参数）
    from pam.tools.cron import _status
    r = await _status(app, None, {})
    assert isinstance(r, dict)
    # status 应至少含调度器是否在运行的标志
    assert "running" in r or "scheduler" in r or len(r) > 0



async def test_schedule_key_near_misses_normalized(app):
    from pam.base import schedule as sch
    from pam.tools.cron import cron_add as _cron_add, cron_update as _cron_update

    assert sch.normalize("once:2099-11-20T20:00:00+08:00") == "runonce@2099-11-20T20:00:00+08:00"
    assert sch.normalize("once@2099-11-20T20:00") == "runonce@2099-11-20T20:00"
    assert sch.normalize("Daily:09:00") == "daily@09:00"
    assert sch.normalize("weekly@mon-09:00") == "weekly@mon-09:00"
    assert sch.normalize("tomorrow 9am") == "tomorrow 9am"

    class Ctx:
        session_id = app.session_store.main_session_id()
        goal_id = None
        audience = "chat"

    t = await _cron_add(app, Ctx, {"title": "出发前确认", "prompt": "提醒他确认车票", "schedule_key": "once:2099-11-20T20:00:00+08:00"})
    assert t["schedule_key"] == "runonce@2099-11-20T20:00:00+08:00" and t["next_run_at"]
    u = await _cron_update(app, Ctx, {"job_id": t["job_id"], "schedule_key": "every@2h"})
    assert u["schedule_key"] == "interval@2h"
    with pytest.raises(sch.ScheduleError):
        await _cron_add(app, Ctx, {"title": "x", "prompt": "y", "schedule_key": "sometime@later"})
