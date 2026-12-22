# LLM 任务管理器 · 影子对照的口径缺口（0.3.9.78 daheng 上线第一分钟出现 pools mismatch：subagent 登记表 0、owner 1）。
# 根因：owner 的 subagent 池 ＝ subagents 表里 status='running' 的所有行（pools.used_subagent、subagents._cap 同口径）；
#   浏览器任务也记在 subagents 表里（browser/manager._handoff_row），运行中心把它列成 browser 类，镜像只给 subagent 类加 subagent 的占用。
# 边界（task-system）：浏览器任务里「模型在想的那部分」归这里、占一个子 agent 名额；窗口 / Chromium 归运行环境，不进池。
# J30（M44 删除：池影子对照 pools.compare 已不存在，它的用例随之删除）
# J31  同一来源里同一个 job 出现两行（名额相加，不取并集）、同一任务占两个定时位（按位数算，不按运行记录数乘）
from __future__ import annotations


import pytest
from jobs_contract_helpers import set_flags, resync

from pam.jobs import run_center
from pam.jobs import registry as R

NOW = 1_000_000.0


@pytest.mark.parametrize("status", ["starting", "running", "awaiting_user_input", "needs_user", "user_controlled"])
def sched_task(app, jid, kind="agent", by="user"):
    with app.db.write() as c:
        c.execute("INSERT INTO tasks(job_id, kind, title, prompt, schedule_key, enabled, created_by, created_at, updated_at) VALUES(?,?,?,?,?,1,?,1,1)",
                  (jid, kind, f"任务{jid}", "p", "daily@09:00", by))


def sched_run(app, jid, rid):
    with app.db.write() as c:
        c.execute("INSERT INTO task_runs(run_id, job_id, trigger, status, started_at) VALUES(?,?,?,?,?)", (rid, jid, "scheduled", "running", 10.0))


async def test_j31_one_task_holding_two_slots_is_two_and_two_running_records_do_not_double_it(app, monkeypatch):
    from pam.jobs import native

    sched_task(app, "j0")
    sched_run(app, "j0", "r1")
    sched_run(app, "j0", "r2")                                  # 旧的一条运行记录没收口
    set_flags(monkeypatch, observe=True)
    native.put(app, "scheduled_run", "sched:j0", state=R.RUNNING, label="任务j0", owner="user")  # 一个任务一件在办，不按运行记录数乘
    a, b = run_center.Slot(app, "scheduled", "r1"), run_center.Slot(app, "scheduled", "r1:phone:1")  # 跑着的一次 + 手机接着做的一轮：各自一张票
    await a.acquire()
    await b.acquire()
    jm = app.job_manager
    assert jm.resources.usage("scheduled").occupied == 2 and len(jm.registry.live_jobs()) == 1
    b.release()
    assert jm.resources.usage("scheduled").holders == ("r1",)
