# 启动恢复表（M47：jobs/boot.py）：顺序、网络前 / 网络后 / 调度器起来之后三段的划分、逐步结果、失败不挡后面、同一阶段只跑一次、
# 浏览器登记先于进程对账、一份对账报告、「结果不明不重放」从工具超时贯穿到重启后的对账。全部假模型。
# 跑：uv run pytest tests/test_boot_order.py（只在 daheng 跑，见 ops/release/tools/remote_test.sh）
from __future__ import annotations
from task_run_helpers import run_task

from pam.jobs.registry import NO_DELEGATION, NO_PARENT, NO_SESSION, OWNER_FAMILIAR, SYSTEM_ORIGIN

import asyncio
import json

import pytest
from conftest import tool_call
from test_sentinel import wait_pending

from pam.phone import phone_use
from pam.jobs import run_ledger
from pam.store.db import now
from pam.jobs import boot as boot_mod
from pam.jobs import policy, report
from pam.jobs import registry as R
from pam.jobs.boot import Boot
from pam.base.tool_api import Tool

BEFORE = ["report.drop_old_key", "policy.old_keys", "sentinel.expire_stale", "phone_use.boot", "subagents.recover", "procs.recover", "browser.register", "runtime.reconcile", "forget.cards", "backfill.stored"]
AFTER_NET = ["comm.resume", "triggers.resume", "turn.resume_after_restart", "turn.handoff_ready", "workflows.after_restart", "annual_report.pending"]
AFTER_SCHED = ["jobs.reconcile", "jobs.reconcile_hourly", "read.beats"]


@pytest.fixture(autouse=True)
def _clean_policy():
    policy.reset()
    yield
    policy.reset()


def spy(app, monkeypatch) -> list[str]:
    """把各属主的恢复函数换成只记名字的桩（属主自己的函数不在这里测）。"""
    from pam.annual_report import runner

    calls: list[str] = []

    def stub(name, ret=None):
        return lambda *a, **k: calls.append(name) or ret

    monkeypatch.setattr(app.sentinel, "expire_stale", stub("sentinel.expire_stale", 0))
    monkeypatch.setattr(phone_use, "boot", stub("phone_use.boot"))
    monkeypatch.setattr(app.subagents, "recover", stub("subagents.recover"))
    monkeypatch.setattr(app.procs, "recover", stub("procs.recover", ["s1", "s2"]))
    monkeypatch.setattr(app.runtime_env, "boot", stub("runtime.reconcile"))
    monkeypatch.setattr(app.comm, "resume", stub("comm.resume", []))
    monkeypatch.setattr(app.proactive, "resume", stub("triggers.resume", False))
    monkeypatch.setattr(app.agent.recovery, "resume_after_restart", stub("turn.resume_after_restart", {}))
    monkeypatch.setattr(app.agent.recovery, "handoff_ready", lambda sid: calls.append(f"turn.handoff_ready:{sid}"))
    monkeypatch.setattr(app.workflows, "after_restart", stub("workflows.after_restart", {}))
    monkeypatch.setattr(runner, "schedule_pending_recovery", stub("annual_report.pending"))
    monkeypatch.setattr(app.job_manager, "reconcile", lambda why="boot": calls.append(f"jobs.reconcile:{why}"))
    return calls


# ---------- 顺序与阶段 ----------
def test_boot_table_order_is_the_fixed_sequence(app):
    t = app.job_manager.boot_table
    assert t.order("before_net") == BEFORE and t.order("after_net") == AFTER_NET and t.order("after_sched") == AFTER_SCHED
    assert t.order() == BEFORE + AFTER_NET + AFTER_SCHED


def test_lifecycle_orders_boot_around_gateway_and_scheduler():
    from pam.base import lifecycle

    o = [s.name for s in lifecycle.plan(lifecycle.collect())]
    assert o.index("boot.before_net") < o.index("gateway.runner") < o.index("gateway.sites") < o.index("gateway.ready") < o.index("scheduler") < o.index("boot.after_net")  # 网络前在起网络之前，网络后在端口都开好之后


def test_phase_run_calls_owners_in_table_order_and_hands_procs_back_to_handoff(app, monkeypatch):
    calls = spy(app, monkeypatch)
    jm = app.job_manager
    jm.boot(phase="before_net")
    jm.boot(phase="after_net")
    jm.boot(phase="after_sched")
    assert calls == ["sentinel.expire_stale", "phone_use.boot", "subagents.recover", "procs.recover", "runtime.reconcile",
                     "comm.resume", "triggers.resume", "turn.resume_after_restart", "turn.handoff_ready:s1", "turn.handoff_ready:s2",
                     "workflows.after_restart", "annual_report.pending", "jobs.reconcile:boot"]


def test_results_are_per_step_and_a_failing_step_does_not_stop_the_rest(app, monkeypatch):
    calls = spy(app, monkeypatch)

    def boom(*a, **k):
        raise RuntimeError("续不了")

    monkeypatch.setattr(app.subagents, "recover", boom)
    res = app.job_manager.boot(phase="before_net")
    assert [r["name"] for r in res] == BEFORE and all(r["phase"] == "before_net" for r in res)
    bad = {r["name"]: r for r in res if not r["ok"]}
    assert list(bad) == ["subagents.recover"] and "RuntimeError" in bad["subagents.recover"]["error"] and "续不了" in bad["subagents.recover"]["error"]
    assert all(isinstance(r["ms"], float) for r in res) and all(r["error"] == "" for r in res if r["ok"])
    assert calls[-2:] == ["procs.recover", "runtime.reconcile"]  # 后面的步骤照跑


def test_procs_recover_failure_gives_handoff_an_empty_list(app, monkeypatch):
    calls = spy(app, monkeypatch)
    monkeypatch.setattr(app.procs, "recover", lambda: (_ for _ in ()).throw(OSError("坏了")))
    jm = app.job_manager
    assert [r["ok"] for r in jm.boot(phase="before_net")][5] is False
    jm.boot(phase="after_net")
    assert not any(c.startswith("turn.handoff_ready") for c in calls)


def test_same_phase_runs_once_per_process(app, monkeypatch):
    calls = spy(app, monkeypatch)
    jm = app.job_manager
    first = jm.boot(phase="after_net")
    n = len(calls)
    again = jm.boot(phase="after_net")
    assert len(calls) == n and all(r["repeat"] for r in again) and [r["name"] for r in again] == [r["name"] for r in first]
    jm.boot(phase="after_net", force=True)
    assert len(calls) == 2 * n


# ---------- 浏览器登记先于进程对账、登记口 ----------
def test_browser_registration_precedes_process_reconcile(app):
    t = app.job_manager.boot_table
    names = t.order("before_net")
    assert names.index("procs.recover") < names.index("browser.register") < names.index("runtime.reconcile")


def test_register_with_after_and_before_and_replace(app, monkeypatch):
    calls = spy(app, monkeypatch)
    jm = app.job_manager
    t = jm.boot_table
    t.register("x.early", lambda c: calls.append("x.early"), "before_net", before=("runtime.reconcile",))
    t.register("x.late", lambda c: calls.append("x.late"), "before_net", after=("runtime.reconcile",))
    t.register("x.browser", lambda c: calls.append("x.browser"), "before_net", before=("runtime.reconcile",), after=("procs.recover",))
    names = t.order("before_net")
    assert names.index("x.early") < names.index("runtime.reconcile") < names.index("x.late")
    assert names.index("procs.recover") < names.index("x.browser") < names.index("runtime.reconcile")
    t.register("browser.register", lambda c: calls.append("browser.real"), "before_net")  # 同名 = 换掉函数，位置不动（X05 用）
    assert t.order("before_net").index("browser.register") == names.index("browser.register")
    jm.boot(phase="before_net")
    assert calls.index("browser.real") < calls.index("runtime.reconcile") < calls.index("x.late")
    with pytest.raises(ValueError):
        t.register("y", lambda c: None, "nowhere")


def test_cyclic_constraints_fall_back_to_registration_order(app):
    t = Boot(app.job_manager)
    t._steps.clear()
    t.register("a", lambda c: None, "before_net", after=("b",))
    t.register("b", lambda c: None, "before_net", after=("a",))
    assert t.order("before_net") == ["a", "b"]


# ---------- 每小时对账：登记循环，不再在 tick 里限频 ----------
async def test_hourly_reconcile_is_a_registered_loop_not_a_tick_gate(app, monkeypatch):
    jm = app.job_manager
    seen: list[str] = []
    monkeypatch.setattr(jm, "reconcile", lambda why="boot": seen.append(why))
    stop = asyncio.Event()
    jm.boot(phase="after_sched", stop=stop)
    assert "jobs_reconcile_hourly" in jm.bg.names("loop") and seen == ["boot"]
    monkeypatch.setattr(policy, "reconcile_mode", lambda: "report")
    monkeypatch.setattr(jm, "clock", lambda: 10 ** 9)
    jm.tick()
    assert seen == ["boot"]  # tick 不再对账
    stop.set()
    assert await jm.stop_all(2.0) == []


def test_no_stop_event_means_no_hourly_loop(app, monkeypatch):
    spy(app, monkeypatch)
    app.job_manager.boot(phase="after_sched")
    assert "jobs_reconcile_hourly" not in app.job_manager.bg.names("loop")


async def test_read_beats_are_registered_loops(app, monkeypatch):
    jm = app.job_manager
    monkeypatch.setattr(jm, "reconcile", lambda why="boot": None)
    stop = asyncio.Event()
    jm.boot(phase="after_sched", stop=stop)
    assert {"feed_beat", "models_beat"} <= set(jm.bg.names("loop"))
    stop.set()
    assert await jm.stop_all(2.0) == []


# ---------- 一份对账报告 ----------
def test_one_report_with_one_boot_id_for_both_parts(app, monkeypatch):
    jm = app.job_manager
    monkeypatch.setattr(policy, "reconcile_mode", lambda: "report")
    rt = app.runtime_env
    rt.reconcile()
    jm.reconcile("boot")
    rep = jm.report.last()
    assert rep["boot_id"] == app.boot_id and rep["runtime"]["boot_id"] == app.boot_id == rep["jobs"]["boot_id"] == jm.registry.boot_id
    assert jm.report.part("runtime") is rep["runtime"] and jm.report.part("jobs") is rep["jobs"]
    rows = json.loads(app.db.kv_get(report.REPORT_KV))
    assert len(rows) == 1 and rows[0]["boot_id"] == app.boot_id and rows[0]["jobs"]["boot_id"] == app.boot_id
    assert app.runtime_env.status()["last_reconcile"] is rep["runtime"]


def test_old_report_key_is_dropped_once_at_boot(app, monkeypatch):
    spy(app, monkeypatch)
    app.db.kv_set(report.OLD_REPORT_KV, "[1]")
    jm = app.job_manager
    jm.boot(phase="before_net")
    assert app.db.kv_get(report.OLD_REPORT_KV) is None
    app.db.kv_set(report.OLD_REPORT_KV, "[2]")
    jm.boot(phase="before_net")  # 同一阶段不重跑：不会再删
    assert app.db.kv_get(report.OLD_REPORT_KV) == "[2]"


def test_boot_twice_reports_the_leftovers_only_once(app, monkeypatch):
    jm = app.job_manager
    monkeypatch.setattr(policy, "reconcile_mode", lambda: "report")
    reg = jm.registry
    j = reg.begin("t_old", "a", label="old", via="heavy", counts=False, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    reg.jobs.pop(j.job_id, None)
    j.state, j.boot_id = R.RUNNING, "boot-old"
    reg.prev[j.job_id] = j
    first = jm.reconcile("boot")
    second = jm.reconcile("boot")
    assert first["prev"] == 1 and second["prev"] == 0
    jm.boot(phase="after_sched")
    jm.boot(phase="after_sched")
    assert len(json.loads(app.db.kv_get(report.REPORT_KV))) == 1


# ---------- 结果不明不重放：工具超时 → 重启 → 对账 → 不重放、交回用户 ----------
async def test_unknown_outcome_is_never_replayed_from_tool_timeout_through_restart_and_reconcile(app, fake_llm, monkeypatch):
    calls: list = []

    async def slow(*_):
        calls.append(1)
        await asyncio.sleep(30)
        return {"ok": True}

    app.tools.register(Tool("demo.post", "发出去", {"type": "object", "properties": {"to": {"type": "string"}}}, slow, timeout_s=0.1, approval="ask"))
    job = app.tasks.create("周报", "给 bob 发周报", "weekly@fri-17:00")
    jid = job["job_id"]
    # 工具层：超时 → 结果不确定（outward）；定时任务重试链：记 state=unknown
    fake_llm.push(tool_call("demo.post", to="bob"))
    fake_llm.responder = lambda m, r, tl: (_ for _ in ()).throw(RuntimeError("relay down"))
    first = asyncio.create_task(run_task(app, jid, 'scheduled', scheduled_for=now()))
    [card] = await wait_pending(app)
    app.sentinel.decide(card["approval_id"], "allow_once")
    run1 = await first
    assert run1["status"] == "failed" and len(calls) == 1
    assert run_ledger._chain(app.db, run1["run_id"])[0]["state"] == "unknown"

    # 任务层：这一类 replay = never；重启后对账（启动表的第三段）把上次没做完的记成「结果不明」，不放回队列
    policy.override("t_post", replay="never")
    monkeypatch.setattr(policy, "reconcile_mode", lambda: "enforce")
    reg = app.job_manager.registry
    j = reg.begin("t_post", "bob", label="发周报", via="heavy", counts=False, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    reg.jobs.pop(j.job_id, None)
    j.state, j.boot_id = R.RUNNING, "boot-old"
    reg.prev[j.job_id] = j
    res = app.job_manager.boot(phase="after_sched")
    assert all(r["ok"] for r in res)
    jobs_part = app.job_manager.report.part("jobs")
    item = next(i for i in jobs_part["items"] if i["job_id"] == "t_post:bob")
    assert item["now"] == "failed" and item["reason"] == "outcome_unknown" and reg.get("t_post", "bob") is None

    # 交回用户：重试时不重发、不再出审批卡，把「结果不确定」交回
    fake_llm.responder = None
    fake_llm.calls.clear()
    fake_llm.push(tool_call("demo.post", to="bob"), "上次发周报超时了，结果不确定，没有重发，请你确认。")
    run2 = await run_task(app, jid, 'retry', scheduled_for=now())
    assert run2["status"] == "succeeded" and len(calls) == 1 and app.sentinel.list("pending") == []
    out = next(json.loads(m["content"]) for m in reversed(fake_llm.calls[-1]["messages"]) if m.get("role") == "tool")
    assert out["status"] == "unknown" and out["outcome"] == "unknown" and "这次没有重发" in out["error"]


def test_module_exposes_the_three_phases():
    assert boot_mod.PHASES == ("before_net", "after_net", "after_sched")
