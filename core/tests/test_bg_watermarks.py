# 后台扫描与重试（bg-run 第 2 块）：承诺扫描、安静时刻的水位只在成功后推进，目标记账同一窗口反复失败跳过并告警（T-067）；
# 持续推进连续出错先退避自动恢复，系统预设一直重试不发消息，用户的自动恢复后仍失败才标卡住、说一次（T-068）；
# 用户的定时任务和提醒不和 Familiar 自己的作业抢同一组调度名额（T-069）。全部假后端、假模型。
# 跑：cd core && uv run pytest tests/test_bg_watermarks.py -q
import asyncio
import json

import pytest

from conftest import finish, step_of, mk
from test_goal_loop import goal_row, idle, no_presets, spin, start  # noqa: F401  （idle / no_presets 是夹具）
from pam.jobs import pipeline
from pam.store.db import now
from pam.tasking.goals_bookkeeping import FAILS, SKIPPED, WM
from pam.mem.quiet_moment import KV_LAST, KV_RETRY
from pam.tasking.tasks import Scheduler


def model_fails(monkeypatch, steps: tuple[str, ...] | None = None):
    """让工作流的模型步骤交不出结果（StepError）；steps 给了就只让这几步失败，其余照常走假模型。"""
    real = pipeline.Workflow.model

    async def fake(self, step, **kw):
        if steps is None or step in steps:
            raise pipeline.StepError(f"{step}: 模型连不上")
        return await real(self, step, **kw)

    monkeypatch.setattr(pipeline.Workflow, "model", fake)
    return real


# ---------- T-067：安静时刻 ----------
async def test_quiet_moment_failure_keeps_watermark_and_retries_later(app, fake_llm, monkeypatch):
    import pam.mem.quiet_moment as qm

    monkeypatch.setattr(qm, "_in_quiet_hours", lambda local: False)
    ids = []
    for i in range(8):
        ids.append(app.session_store.add_message("main", "user", f"打印机又卡料了 {i}"))
        ids.append(app.session_store.add_message("main", "assistant", "试试先关 AMS 再换料"))
    with app.db.write() as c:
        c.executemany("UPDATE messages SET created_at=? WHERE message_id=?", [(now() - 3600, m) for m in ids])
    fake_llm.responder = lambda m, role, t: finish(outcome="no_change")
    real = model_fails(monkeypatch, ("quiet_lessons",))
    res = await app.quiet_moment.run()
    assert res["outcome"] == "failed"
    assert not app.db.kv_get(KV_LAST)  # 水位没动
    assert float(app.db.kv_get(KV_RETRY)) > now() + 600
    assert app.quiet_moment.due() == (False, "retry_later")
    app.db.kv_set(KV_RETRY, str(now() - 1))
    monkeypatch.setattr(pipeline.Workflow, "model", real)

    def r(m, role, t):
        if step_of(m) == "quiet_moment/quiet_lessons":
            return finish(lessons=[{"lesson": "换料前先关 AMS", "evidence": [f"msg:{ids[1]}"]}])
        return finish(outcome="no_change")

    fake_llm.responder = r
    res = await app.quiet_moment.run()
    assert res["outcome"] == "proposed" and res["lessons"] and "换料前先关 AMS" in res["lessons"][0]  # 教训只存成提议等用户确认，不直接写 AGENTS.md
    assert float(app.db.kv_get(KV_LAST)) > 0 and not app.db.kv_get(KV_RETRY)  # 成功后水位推进、重试标记清掉


# ---------- T-067：目标记账同一窗口反复失败 ----------
async def test_goals_bookkeeping_skips_window_after_repeated_failures(app, fake_llm, monkeypatch, caplog):
    app.goals.create("准备半马", "每周跑三次")
    app.session_store.add_message("main", "user", "半马报上名了，11 月 20 号比赛")
    model_fails(monkeypatch)
    for i in range(2):
        with pytest.raises(Exception):
            await app.goals_bookkeeping.run()
        assert not app.db.kv_get(WM) and json.loads(app.db.kv_get(FAILS))["n"] == i + 1  # 前两次：水位不动，下次重来
    with pytest.raises(Exception):
        await app.goals_bookkeeping.run()
    assert float(app.db.kv_get(WM)) > 0 and not app.db.kv_get(FAILS)  # 第三次：跳过这段，后面的对话接着记
    skipped = json.loads(app.db.kv_get(SKIPPED))
    assert skipped["n"] == 3 and "模型连不上" in skipped["error"]
    assert any("skipped it" in r.getMessage() and r.levelname == "ERROR" for r in caplog.records)


# ---------- T-068：持续推进连续出错 ----------
async def test_user_loop_auto_resumes_once_then_stuck_told_once(idle, fake_llm, monkeypatch):
    app = idle
    gid = start(app)

    async def boom(*a, **kw):
        raise RuntimeError("模型连不上")

    monkeypatch.setattr(app.agent, "run_turn", boom)
    t = now()
    await spin(app, at=t)
    await spin(app, at=now() + 100)
    await spin(app, at=now() + 400)
    g = goal_row(app, gid)
    assert g["loop"] == "active" and g["loop_wake_why"] == "retry" and 1700 < g["loop_next_at"] - now() < 1900  # 先歇一阵自动再试
    assert not any("没跑成" in m["content"] for m in app.session_store.history("main"))  # 歇着不打扰
    await spin(app, at=now() + 2000)
    await spin(app, at=now() + 2100)
    await spin(app, at=now() + 2400)
    g = goal_row(app, gid)
    assert g["loop"] == "failing" and len(app.loops.runs(gid)) == 6
    told = [m["content"] for m in app.session_store.history("main") if "没跑成" in m["content"]]
    assert len(told) == 1 and "卡住了" in told[0]


async def test_loop_auto_resume_count_resets_after_a_good_round(idle, fake_llm, monkeypatch):
    from conftest import tool_call

    app = idle
    gid = start(app, every="interval@2h")
    fails = {"on": True}
    real = app.agent.run_turn

    async def flaky(*a, **kw):
        if fails["on"]:
            raise RuntimeError("模型连不上")
        return await real(*a, **kw)

    monkeypatch.setattr(app.agent, "run_turn", flaky)
    for dt in (0, 100, 400):
        await spin(app, at=now() + dt)
    assert app.loops.state(gid).get("auto_resumes") == 1
    fails["on"] = False
    fake_llm.push(tool_call("goal.loop_save", progress="查了", next="再查"), "查了。")
    await spin(app, at=now() + 2000)
    assert "auto_resumes" not in app.loops.state(gid) and goal_row(app, gid)["loop_fails"] == 0


async def test_system_preset_keeps_backing_off_without_messages(idle, fake_llm):
    app = idle

    async def seg(app_, rnd):
        raise RuntimeError("额度用完了")

    app.loops.register_segment("portrait", "images", seg)
    app.loops.ensure_presets()
    gid = app.goals.list("active", source="system")[0]["goal_id"]
    waits = []
    at = now() + 61
    for _ in range(3):  # 三轮「连错 3 次 → 歇一阵」
        g = goal_row(app, gid)
        for _ in range(3):
            g = goal_row(app, gid)
            at = max(at, (g["loop_next_at"] or at)) + 1
            await spin(app, at=at)
        g = goal_row(app, gid)
        assert g["loop"] == "active" and g["loop_wake_why"] == "retry"
        waits.append(round((g["loop_next_at"] - now()) / 60) * 60)  # 记完那一刻按真实时间算
    assert waits == [1800, 3600, 7200]  # 退避加倍，一直重试，不标卡住
    assert not [m for m in app.session_store.history("main") if m["role"] == "assistant"]  # 系统预设从不往对话里发


async def test_recover_revives_system_preset_left_failing_by_old_version(idle):
    app = idle

    async def seg(app_, rnd):
        return ""

    app.loops.register_segment("portrait", "images", seg)
    app.loops.ensure_presets()
    gid = app.goals.list("active", source="system")[0]["goal_id"]
    user = start(app)
    with app.db.write() as c:
        c.execute("UPDATE goals SET loop='failing', loop_next_at=NULL, loop_reason='x' WHERE goal_id IN (?,?)", (gid, user))
    app.loops.recover()
    assert goal_row(app, gid)["loop"] == "active" and goal_row(app, gid)["loop_next_at"] is not None
    assert goal_row(app, user)["loop"] == "failing"  # 用户的卡住照旧等他


# ---------- T-069：用户的定时任务和提醒有自己的调度名额 ----------
async def test_user_reminder_not_held_behind_long_builtin_jobs(app):
    """内置作业排 scheduled_bg、用户的任务和提醒排 scheduled：两组是不同的执行资源，内置长作业占满自己那组也挡不住提醒。"""
    user = app.tasks.get(app.tasks.create("交房租提醒", "提醒我交房租", "daily@09:00")["job_id"])
    jobs = [t for t in app.tasks.list(include_heartbeat=True) if Scheduler.yields(t)][:3]
    assert len(jobs) == 3 and not Scheduler.yields(user)
    assert {app.tasks.slot_for(t, f"bg{i}").resource_id for i, t in enumerate(jobs)} == {"scheduled_bg"}
    assert app.tasks.slot_for(user, "u1").resource_id == "scheduled"
    quota = app.tasks.quota
    held = [await quota.acquire("scheduled_bg", f"bg{i}") for i in range(quota.usage("scheduled_bg").capacity)]  # 内置长作业占满
    try:
        assert not quota.has_room("scheduled_bg") and quota.has_room("scheduled")
        ticket = await asyncio.wait_for(quota.acquire("scheduled", "u1"), 1)  # 提醒不等长作业
        quota.release(ticket)
    finally:
        for t in held:
            quota.release(t)
