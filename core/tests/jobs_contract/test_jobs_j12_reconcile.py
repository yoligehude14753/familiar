# LLM 任务管理器 · 步 2 契约：J12 启动对账、J13 对账幂等、J14 只动自己的（docs/design/task-system.md）。
# 只报告：对账不替任何 owner 改任何表（owner 的 recover 照旧各管各的）。
from __future__ import annotations

from pam.jobs.registry import MIRRORED, NO_DELEGATION, NO_PARENT, NO_SESSION, OWNER_FAMILIAR, SYSTEM_ORIGIN

import json

import pytest
from jobs_contract_helpers import Clock, set_flags

from conftest import mk
from pam.model import concurrency
from pam.jobs import run_center
from pam.jobs import reconcile as rc
from pam.jobs import report
from pam.jobs import registry as R
from pam.jobs.manager import Jobs
from pam.jobs.registry import Registry


@pytest.fixture
def world(app, monkeypatch):
    set_flags(monkeypatch, reconcile="report")
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.compute_share.shared_cap = 2
    return app


def last_boot(app):
    """造「上次启动」：一份旧的登记表落了盘，然后换一个全新的 Jobs（新的 boot_id、重新读 kv）。"""
    old = Registry(app, Clock(), boot_id="boot_previous")
    old.begin("card_gen", "w-res", state=R.RUNNING, stage="make", claims=[("jobs", 1), ("bg_agent", 1)], owner=R.OWNER_FAMILIAR, origin=R.SYSTEM_ORIGIN, via=R.MIRRORED, parent=R.NO_PARENT, session_id=R.NO_SESSION, delegation_id=R.NO_DELEGATION)
    old.begin("workflow_run", "wf-q", state=R.RUNNING, claims=[("jobs", 1)], owner=R.OWNER_FAMILIAR, origin=R.SYSTEM_ORIGIN, via=R.MIRRORED, parent=R.NO_PARENT, session_id=R.NO_SESSION, delegation_id=R.NO_DELEGATION)
    old.begin("card_gen", "w-fail", state=R.RUNNING, stage="make", claims=[("jobs", 1), ("bg_agent", 1)], owner=R.OWNER_FAMILIAR, origin=R.SYSTEM_ORIGIN, via=R.MIRRORED, parent=R.NO_PARENT, session_id=R.NO_SESSION, delegation_id=R.NO_DELEGATION)
    old.begin("scheduled_run", "sched:cj", state=R.RUNNING, claims=[("jobs", 1), ("scheduled", 1)], owner=R.OWNER_FAMILIAR, origin=R.SYSTEM_ORIGIN, via=R.MIRRORED, parent=R.NO_PARENT, session_id=R.NO_SESSION, delegation_id=R.NO_DELEGATION)
    old.begin("loop_round", "gone", state=R.RUNNING, claims=[("jobs", 1)], owner=R.OWNER_FAMILIAR, origin=R.SYSTEM_ORIGIN, via=R.MIRRORED, parent=R.NO_PARENT, session_id=R.NO_SESSION, delegation_id=R.NO_DELEGATION)
    old.begin("card_gen", "trg:q1", state=R.QUEUED, stage="judge", owner=R.OWNER_FAMILIAR, origin=R.SYSTEM_ORIGIN, via=R.MIRRORED, parent=R.NO_PARENT, session_id=R.NO_SESSION, delegation_id=R.NO_DELEGATION)
    old.begin("workflow_run", "wf-q2", state=R.QUEUED, owner=R.OWNER_FAMILIAR, origin=R.SYSTEM_ORIGIN, via=R.MIRRORED, parent=R.NO_PARENT, session_id=R.NO_SESSION, delegation_id=R.NO_DELEGATION)
    assert old.save()
    app.job_manager = Jobs(app)
    return old


def owner_world(app, monkeypatch):
    """各 owner 的 recover 之后的现实：w-res 被接着做；wf-q / wf-q2 放回队列；w-fail 记了没做成；cj 的最近一次运行取消；gone / trg:q1 哪里都没有了。"""
    app.background.enter("proactive_work", "w-res", "接着做的")
    with app.db.write() as c:  # 工作流 recover 把它们放回队列：表里是 queued，owner 原生登记一件排着的
        for rid, name in (("wf-q", "工作流"), ("wf-q2", "工作流 2")):
            c.execute("INSERT INTO wf_runs(run_id, session_id, name, script_sha, script_path, status, created_at) VALUES(?,?,?,?,?,?,?)", (rid, "s1", name, "x", "x", "queued", 1_000_000.0))
    for rid in ("wf-q", "wf-q2"):
        app.workflows._book(rid)
    with app.db.write() as c:
        c.execute("INSERT INTO proactive_work(work_id, trigger_id, kind, status, trigger, brief, error, created_at, updated_at) VALUES('w-fail','tg_w-fail','material','failed','{}','{}','被重启打断',1,1)")
        c.execute("INSERT INTO task_runs(run_id, job_id, trigger, status, started_at, error) VALUES('r1','cj','scheduled','cancelled',5.0,'你停了它')")


def owner_snapshot(app):
    tables = ["proactive_work", "task_runs", "tasks", "subagents", "wf_runs", "proactive_triggers", "goals"]
    return {t: json.dumps([r for r in app.db.all(f"SELECT * FROM {t} ORDER BY 1")], default=str, sort_keys=True) for t in tables}


# ---------- J12 启动对账 ----------
def test_j12_boot_reconcile_sorts_last_boots_jobs_by_what_the_owners_say_now(world, monkeypatch):
    app = world
    last_boot(app)
    owner_world(app, monkeypatch)
    before = owner_snapshot(app)
    rep = app.job_manager.reconcile("boot")
    assert rep["prev"] == 7 and rep["mode"] == "report"
    assert {k: rep[k] for k in ("resumed", "requeued", "failed", "cancelled", "ended")} == {"resumed": 1, "requeued": 2, "failed": 1, "cancelled": 1, "ended": 2}
    by = {i["job_id"]: i for i in rep["items"]}
    assert by["card_gen:w-res"]["now"] == "resumed" and by["workflow_run:wf-q"]["now"] == "requeued" and by["workflow_run:wf-q2"]["now"] == "requeued"
    assert by["card_gen:w-fail"]["now"] == "failed" and "重启打断" in by["card_gen:w-fail"]["reason"]
    assert by["scheduled_run:sched:cj"]["now"] == "cancelled" and by["loop_round:gone"]["now"] == "ended" and by["card_gen:trg:q1"]["now"] == "ended"
    reg = app.job_manager.registry
    assert reg.prev == {}  # 登记表清干净：上次留下的都对过了
    assert owner_snapshot(app) == before  # 只报告：没有任何一张 owner 的表被改
    assert json.loads(app.db.kv_get(report.REPORT_KV))[-1]["jobs"]["boot_id"] == reg.boot_id  # 报告落了 kv（进程对账和任务对账同一份）


def test_j12_report_only_never_calls_an_owner_recover(world, monkeypatch):
    app = world
    last_boot(app)
    owner_world(app, monkeypatch)
    called = []
    for owner, name in ((app.subagents, "recover"), (app.workflows, "recover"), (app.proactive_work, "recover"), (app.loops, "recover"), (app.tasks, "recover")):
        monkeypatch.setattr(owner, name, lambda *a, _n=name, **k: called.append(_n) or 0)
    app.job_manager.reconcile("boot")
    assert called == []  # 管理器只统一「调用时机」与「报告」：各 owner 的 recover 由它们原来的入口叫（app.init / gateway / 调度器启动）


def test_j12_with_the_switch_off_nothing_happens(app, monkeypatch):
    set_flags(monkeypatch, observe=True)  # 观察开着、对账关着
    last_boot(app)
    assert app.job_manager.reconcile("boot") is None
    assert app.db.kv_get(report.REPORT_KV) is None


def test_j12_a_broken_report_never_raises(world, monkeypatch):
    app = world
    last_boot(app)
    monkeypatch.setattr(rc.owner, "of", lambda *a: (_ for _ in ()).throw(RuntimeError("坏了")))
    owner_world(app, monkeypatch)
    assert app.job_manager.reconcile("boot") is None  # 对账出错只记警告


def test_j12_boot_hook_runs_after_the_owners_recover_in_the_scheduler(world, monkeypatch):
    import asyncio

    from pam.tasking.tasks import Scheduler

    app = world
    order = []
    monkeypatch.setattr(app.tasks, "recover", lambda: order.append("tasks.recover") or 0)
    monkeypatch.setattr(app.loops, "recover", lambda: order.append("loops.recover") or 0)
    monkeypatch.setattr(app.job_manager, "reconcile", lambda why="boot": order.append(f"reconcile:{why}"))
    sch = mk(app, Scheduler)

    async def go():
        stop = asyncio.Event()
        stop.set()
        await sch.run_forever(stop)

    asyncio.run(go())
    assert order[-1] == "reconcile:boot" and order.index("loops.recover") < order.index("reconcile:boot")


# ---------- J13 对账幂等 ----------
def test_j13_second_reconcile_does_not_reprocess_or_rereport(world, monkeypatch):
    app = world
    last_boot(app)
    owner_world(app, monkeypatch)
    first = app.job_manager.reconcile("boot")
    n_reports = len(json.loads(app.db.kv_get(report.REPORT_KV)))
    second = app.job_manager.reconcile("hourly")
    assert first["prev"] == 7 and second["prev"] == 0
    assert all(second[k] == 0 for k in ("resumed", "requeued", "failed", "cancelled", "ended")) and second["items"] == []
    assert len(json.loads(app.db.kv_get(report.REPORT_KV))) == n_reports  # 没有新东西就不写第二份报告


def test_j13_carried_queued_jobs_are_adopted_so_they_are_not_counted_again(world, monkeypatch):
    app = world
    last_boot(app)
    owner_world(app, monkeypatch)
    app.job_manager.reconcile("boot")
    reg = app.job_manager.registry
    assert reg.get("workflow_run", "wf-q2").boot_id == reg.boot_id  # 登记表自己的记账：对过了
    assert app.job_manager.reconcile("hourly")["prev"] == 0


# ---------- J14 只动自己的 ----------
def test_j14_only_registered_jobs_with_another_boot_id_are_touched(world, monkeypatch):
    app = world
    old = Registry(app, Clock(), boot_id="boot_previous")
    old.begin("loop_round", "mine-old", state=R.RUNNING, claims=[("jobs", 1)], owner=R.OWNER_FAMILIAR, origin=R.SYSTEM_ORIGIN, via=R.MIRRORED, parent=R.NO_PARENT, session_id=R.NO_SESSION, delegation_id=R.NO_DELEGATION)
    old.save()
    app.job_manager = Jobs(app)
    reg = app.job_manager.registry
    reg.begin("loop_round", "mine-now", state=R.RUNNING, claims=[("jobs", 1)], owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)  # 这次启动登记的
    with app.db.write() as c:  # 从没登记过的：owner 表里有一条排着的工单
        c.execute("INSERT INTO proactive_work(work_id, trigger_id, kind, status, trigger, brief, created_at, updated_at) VALUES('never-registered','tg_never','material','queued','{}','{}',1,1)")
    before = owner_snapshot(app)
    rep = app.job_manager.reconcile("boot")
    ids = {i["job_id"] for i in rep["items"]}
    assert ids == {"loop_round:mine-old"}  # 这次启动登记的、没登记过的都不在对账范围
    assert reg.get("loop_round", "mine-now").state == R.RUNNING and reg.find("never-registered") is None
    assert owner_snapshot(app) == before


def test_j14_stale_means_registry_still_says_running_while_the_owner_already_has_an_ending(world):
    app = world  # 工单没有所属触发（trigger_id 空）：登记表里仍按工单自己的 key 登记，问的是工单自己的表
    with app.db.write() as c:
        c.execute("INSERT INTO proactive_work(work_id, trigger_id, kind, status, trigger, brief, error, created_at, updated_at) VALUES('w9','','material','failed','{}','{}','模型报错',1,1)")
    app.background.enter("proactive_work", "w9", "一张工单")
    rep = app.job_manager.reconcile("hourly")
    assert [s["job_id"] for s in rep["stale"]] == ["card_gen:w9"] and rep["stale"][0]["owner_says"] == R.FAILED
    assert app.job_manager.registry.get("card_gen", "w9") is None  # 原生登记漏了收尾时的兜底：owner 早已收尾，登记表照 owner 的表收工（不改 owner 的表）
