# 提醒统一成「提醒」类定时任务（T-054、T-062）：建任务时标 reminder，纯提醒到点原样发、不过模型，推送按字段；
# 聊天里答应过的到点提醒建成提醒任务（定时任务列表看得到、关掉主动消息照发、错过补发写明晚了）；提醒没办成照实说；关停 / 重启打断的一次性任务补跑。
# 不依赖真实钟点：时间都按 now() 前后挪，迟到由传入的 scheduled_for 决定。
from __future__ import annotations
from task_run_helpers import run_task

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import time
import pytest
from datetime import datetime, timedelta

from conftest import finish, modules_on
from test_proactive_pipeline import _companion_defaults, _restore_design_state  # noqa: F401

import pytest

from pam.tools.cron import cron_add as _cron_add
from pam.store.events import BOT_MESSAGE, DELTA_TURN_DONE
from pam.base.tool_api import ToolContext
from pam.initiative import proactive_settings as ps

_mods = modules_on("companion")


@pytest.fixture(autouse=True)
def _not_quiet(monkeypatch):
    """推送判定读本机真实钟点：23:00–08:00 跑时 asked 类被安静时段拦下、push 为 None。默认固定成不在安静时段。"""
    from pam.initiative import push

    monkeypatch.setattr(ps, "in_quiet", lambda at: False)
    monkeypatch.setattr(push, "_quiet", lambda app: False)


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="minutes")


def bot_payload(app, mid: str) -> dict:
    return [e["payload"] for e in app.bus.since(0, 100000) if e["event"] == BOT_MESSAGE and e["payload"].get("message_id") == mid][-1]


async def test_cron_add_plain_reminder_sends_text_without_model(app, fake_llm):
    ctx = ToolContext(session_id=app.session_store.main_session_id(), audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    when = (datetime.now(app.tasks.tz) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
    out = await _cron_add(app, ctx, {"title": "交房租", "prompt": "该给房东转房租了", "schedule_key": f"runonce@{when}", "reminder": "plain"})
    assert out["reminder"] == "plain"
    run = await run_task(app, out['job_id'], trigger='scheduled', scheduled_for=time.time())
    assert run["status"] == "succeeded" and fake_llm.calls == []
    assert app.session_store.history("main")[-1]["content"] == "该给房东转房租了"
    p = bot_payload(app, run["message_id"])
    assert p["notify_kind"] == "reminder" and p["push"]["cls"] == "asked"


async def test_plain_reminder_late_says_so(app, fake_llm):
    when = (datetime.now(app.tasks.tz) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
    t = app.tasks.create("吃药", "该吃药了", f"runonce@{when}", remind="plain")
    run = await run_task(app, t['job_id'], trigger='scheduled', scheduled_for=time.time() - 2 * 3600)
    text = app.session_store.history("main")[-1]["content"]
    assert run["status"] == "succeeded" and text.startswith("该吃药了") and "本该" in text and "晚了" in text
    assert bot_payload(app, run["message_id"])["notify_body"] == "该吃药了"  # 通知正文只写提醒的事


async def test_late_model_run_is_told_it_is_late(app, fake_llm):
    t = app.tasks.create("看天气", "看看明天下不下雨", "interval@1h", remind="check")
    fake_llm.push("明天有雨，记得带伞。")
    await run_task(app, t['job_id'], trigger='scheduled', scheduled_for=time.time() - 3 * 3600)
    first = next(m["content"] for m in fake_llm.calls[0]["messages"] if m["role"] == "user" and "[定时任务运行]" in (m.get("content") or ""))
    assert "晚了约" in first and "写明晚了" in first


async def test_push_follows_field_not_wording(app, fake_llm):
    """标题里有「提醒」但没标 reminder：结果只在站内；没写「提醒」但标了 check：照推。"""
    a = app.tasks.create("提醒汇总", "汇总本周报价", "interval@1h")
    b = app.tasks.create("明早天气", "看看明早下不下雨，下雨就告诉他带伞", "interval@1h", remind="check")
    fake_llm.push("本周报价如下……", "明早有雨，带伞。")
    ra = await run_task(app, a['job_id'], trigger='scheduled')
    rb = await run_task(app, b['job_id'], trigger='scheduled')
    assert bot_payload(app, ra["message_id"])["push"] is None
    assert bot_payload(app, rb["message_id"])["push"]["cls"] == "asked"


def _turn_done(app) -> None:
    app.bus.emit(DELTA_TURN_DONE, {"session_id": app.session_store.main_session_id(), "status": "done", "origin": "chat"})


async def test_check_reminder_failure_is_told(app, fake_llm, monkeypatch):
    t = app.tasks.create("看天气", "看看明早下不下雨", "interval@1h", remind="check")

    async def boom(*a, **k):
        raise RuntimeError("模型连不上")
    monkeypatch.setattr(app.tasks, "_execute", boom)
    await run_task(app, t['job_id'], trigger='scheduled', scheduled_for=time.time())
    for _ in range(2):
        await run_task(app, t['job_id'], trigger='retry')
    last = app.session_store.history("main")[-1]
    assert "到点该提醒你：看天气" in last["content"] and "没办成" in last["content"]
    assert bot_payload(app, last["message_id"])["push"]["cls"] == "asked"


async def test_plain_task_without_remind_failure_stays_silent(app, fake_llm, monkeypatch):
    t = app.tasks.create("汇总", "汇总报价", "interval@1h")
    n = len(app.session_store.history("main"))

    async def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(app.tasks, "_execute", boom)
    await run_task(app, t['job_id'], trigger='scheduled', scheduled_for=time.time())
    for _ in range(2):
        await run_task(app, t['job_id'], trigger='retry')
    assert len(app.session_store.history("main")) == n


def test_one_shot_cancelled_at_shutdown_is_kept_and_recovered(app):
    when = (datetime.now(app.tasks.tz) + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
    t = app.tasks.create("吃药", "该吃药了", f"runonce@{when}", remind="plain")
    sched = time.time() - 30
    with app.db.write() as c:
        c.execute("UPDATE tasks SET next_run_at=? WHERE job_id=?", (sched, t["job_id"]))
    rid = app.tasks.claim_run(t["job_id"], "scheduled", due_at=sched)
    assert app.tasks.get(t["job_id"])["next_run_at"] == sched  # 领取不动排程
    with app.db.write() as c:
        c.execute("UPDATE task_runs SET status='running' WHERE run_id=?", (rid,))
    app.tasks.stopping = True
    app.tasks._finish(app.tasks.get(t["job_id"]), rid, "scheduled", "cancelled", "", "cancelled", None)
    child = app.db.one("SELECT * FROM task_runs WHERE continues_run_id=?", (rid,))
    assert child["status"] == "queued" and child["scheduled_for"] == sched and child["attempt"] == 2
    assert app.tasks.get(t["job_id"])["next_run_at"] is None and app.tasks.get(t["job_id"])["enabled"] == 1  # 一次性的这一拍已领走、还没跑完：不记成跑完
    app.tasks.stopping = False
    with app.db.write() as c:
        c.execute("UPDATE task_runs SET status='running' WHERE run_id=?", (child["run_id"],))
    app.tasks.recover()
    retry = app.db.one("SELECT * FROM task_runs WHERE continues_run_id=?", (child["run_id"],))
    assert retry["status"] == "queued" and retry["attempt"] == 3 and retry["root_run_id"] == rid
    assert app.tasks.get(t["job_id"])["next_run_at"] is None and app.tasks.get(t["job_id"])["enabled"] == 1
