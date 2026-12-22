# LLM 任务管理器 · 第二阶段前置：定时池的计数口径、「选项补充」的位子。
# · 定时运行的执行位是执行资源 scheduled / scheduled_bg 的票（jobs/resources.py，run_center.Slot 拿 / 还）：排队的、让出位去等审批的仍在办，但不占执行资源；
#   占用只在配额里记一份，准入与页面读同一条记录。
# · 「选项补充」（用户 11-16：选项统一成「模型一并输出或单独的选项 agent」，优先级最高、走用户当面档）：实现在另一个分支，这里只验位子——
#   登记表有这一种 kind、闸门对它永不排队（哪怕总数满、哪怕 delegated_bypass 被关）、仍计在在办总数里。
from __future__ import annotations

import pytest
from jobs_contract_helpers import Clock, set_flags

from pam.model import concurrency, model_gate
from pam.jobs import run_center
from pam.jobs import registry as R


def _task(app, jid, kind="agent", created_by="user", run=True):
    with app.db.write() as c:
        c.execute("INSERT INTO tasks(job_id, kind, title, prompt, schedule_key, enabled, created_by, created_at, updated_at) VALUES(?,?,?,?,?,1,?,1,1)",
                  (jid, kind, f"任务{jid}", "p", "daily@09:00", created_by))
        if run:
            c.execute("INSERT INTO task_runs(run_id, job_id, trigger, status, started_at) VALUES(?,?,?,?,?)", (f"r-{jid}", jid, "manual", "running", 10.0))


# ---------- 定时运行的执行位：执行资源占用只记在配额里 ----------
async def test_slot_occupancy_follows_acquire_release_and_yield(app):
    quota = app.job_manager.resources
    occupied = lambda: quota.usage("scheduled").occupied  # noqa: E731
    slot = run_center.Slot(app, "scheduled", "run-A")
    assert occupied() == 0
    await slot.acquire()
    assert occupied() == 1 and quota.usage("scheduled").holders == ("run-A",)
    async with slot.yielded():  # 让出位去等审批：仍在办，但不占执行资源
        assert occupied() == 0 and not slot.held
    assert occupied() == 1  # 等完拿回
    slot.release()
    slot.release()  # 多放一次什么都不变
    assert occupied() == 0


def test_a_manual_run_queued_is_in_flight_but_holds_no_resource(app, monkeypatch):
    set_flags(monkeypatch, observe=True)
    _task(app, "u2", run=False)
    rid = app.tasks.claim_run('u2', "manual")  # 手动跑：运行记录插进去时登记一件在办的，还没拿执行位
    assert rid
    jm = app.job_manager
    j = jm.registry.get("scheduled_run", "sched:u2")
    assert j is not None and j.state == R.QUEUED and jm.resources.usage("scheduled").occupied == 0


@pytest.mark.parametrize("created_by, resource_id", [("user", "scheduled"), ("assistant", "scheduled_bg")])
async def test_scheduler_runs_with_a_held_ticket_for_this_run(app, monkeypatch, created_by, resource_id):
    from pam.tasking import tasks

    _task(app, "slot-job", created_by=created_by, run=False)
    tasks.Scheduler(app, app.db, app.cfg, concurrency=1)
    quota = app.job_manager.resources
    seen = []
    run_id = app.tasks.claim_run("slot-job", "manual")

    async def perform(row):
        slot = run_center.SLOT.get()
        assert slot is not None and slot.held
        assert slot.resource_id == resource_id and slot.run_id == run_id == row["run_id"]
        assert quota.usage(resource_id).holders == (run_id,)
        seen.append(slot)
        return row

    monkeypatch.setattr(app.tasks, "_perform", perform)
    await app.tasks.run(run_id)
    assert len(seen) == 1 and not seen[0].held
    assert quota.usage(resource_id).occupied == 0 and quota.usage(resource_id).capacity == 1 and run_center.SLOT.get() is None


# ---------- 「选项补充」的位子 ----------
@pytest.fixture
def full_gate(app, monkeypatch):
    set_flags(monkeypatch, observe=True, gate_on_registry=True)
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.compute_share.shared_cap = 2
    g = app.job_manager.gate
    g.clock, g._boot = Clock(), Clock()()
    g.tickets.clear()
    g._swept = float("inf")
    for i in range(8):
        assert g.request("loop", f"t{i}", "占位", rank="routine") is True
    assert g.request("loop", "wait1", "排着的", rank="routine") is False  # 总数已满
    return g


def test_option_completion_is_a_registered_kind_in_the_user_facing_tier():
    assert "option_completion" in R.KINDS and R.KINDS["option_completion"].llm and "option_completion" not in R.NOT_JOBS


def test_option_completion_is_never_queued_even_when_the_gate_is_full(full_gate):
    g = full_gate
    assert g.request("option_completion", "opt:1", "补选项", rank=g.rank_of("option_completion")) is True
    assert g.tickets["opt:1"].state == "held" and g.in_flight() == 9  # 计在在办总数里，不排队
    assert g.request("option_completion", "opt:1", "补选项") is True       # 同一件重复问不多占
    assert g.in_flight() == 9
    g.release("opt:1")
    assert g.in_flight() == 8


def test_option_completion_ignores_the_delegated_bypass_switch(full_gate, monkeypatch):
    from pam.jobs import admission

    real = admission.pol
    monkeypatch.setattr(admission, "pol", lambda k, d: False if k == "delegated_bypass" else real(k, d))
    g = full_gate
    assert g.request("phone", "ph1", "手机任务", rank="delegated") is False  # 交办的在开关关着时照排队
    assert g.request("option_completion", "opt:2", "补选项") is True               # 选项补充不看这个开关


def test_option_completion_job_is_registered_with_the_user_tier(full_gate):
    g = full_gate
    g.request("option_completion", "opt:3", "补选项")
    jm = g.app.job_manager
    j = jm.registry.get("option_completion", "opt:3")
    assert j is not None and j.owner == "user" and model_gate.TIERS[j.tier] == "user" and j.state == R.RUNNING


def test_option_completion_does_not_jump_ahead_of_the_queue_for_others(full_gate):
    g = full_gate
    g.request("option_completion", "opt:4", "补选项")
    assert [t.key for t in g.waiting()] == ["wait1"]  # 它不进队，也不改别人的先后
