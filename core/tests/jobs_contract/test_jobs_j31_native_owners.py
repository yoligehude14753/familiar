# M44-d：各 owner 在自己状态变化的地方原生登记进任务登记表（jobs/native.py），运行中心只读登记表。
# 这里验：工作流、后台命令、子任务三个 owner 的「登记 → 状态跟着变 → 到头收工」，以及运行中心读到的就是登记表里的行。
from __future__ import annotations

import time

from jobs_contract_helpers import set_flags

from pam.jobs import run_center
from pam.jobs import registry as R


def _wf(app, rid, status):
    with app.db.write() as c:
        c.execute("INSERT OR REPLACE INTO wf_runs(run_id, session_id, name, script_sha, script_path, status, created_at) VALUES(?,?,?,?,?,?,?)",
                  (rid, "s1", "整理周报", "x", "x", status, time.time()))


def test_workflow_registers_follows_status_and_settles(app, monkeypatch):
    set_flags(monkeypatch, observe=True)
    reg = app.job_manager.registry
    _wf(app, "wf1", "queued")
    app.workflows._changed("wf1", "status")
    j = reg.get("workflow_run", "wf1")
    assert j is not None and j.state == R.QUEUED and j.label == "整理周报" and j.session_id == "s1"
    _wf(app, "wf1", "running")
    app.workflows._changed("wf1", "status")
    assert reg.get("workflow_run", "wf1").state == R.RUNNING and ("jobs", 1) in reg.get("workflow_run", "wf1").claims
    row = next(r for r in run_center.delegated_rows(app) if r["key"] == "wf1")  # 运行中心行就是登记表里这一件
    assert row["kind"] == "workflow" and row["title"] == "整理周报" and row["state"] == "running"
    _wf(app, "wf1", "succeeded")
    app.workflows._changed("wf1", "status")
    assert reg.get("workflow_run", "wf1") is None and not [r for r in run_center.delegated_rows(app) if r["key"] == "wf1"]


def test_workflow_recover_settles_runs_it_cancels(app, monkeypatch):
    set_flags(monkeypatch, observe=True)
    _wf(app, "wf2", "running")
    app.workflows._changed("wf2", "status")
    assert app.job_manager.registry.get("workflow_run", "wf2") is not None
    app.workflows.recover()  # 重启：在跑的记 cancelled
    assert app.job_manager.registry.get("workflow_run", "wf2") is None


def test_background_command_registers_on_save_and_settles_when_done(app, monkeypatch):
    set_flags(monkeypatch, observe=True)
    item = {"proc_id": "proc_t1", "session_id": "s1", "command": "sleep 100", "cwd": ".", "pid": 1, "started_at": time.time(), "finished_at": None, "status": "running",
            "result": None, "delivered": False, "exit_code": None, "tier": None, "stdin_open": False}
    app.procs.items["proc_t1"] = item
    app.procs._save(item)
    j = app.job_manager.registry.get("command", "proc_t1")
    assert j is not None and j.state == R.RUNNING and j.session_id == "s1"
    item.update(status="succeeded", finished_at=time.time(), exit_code=0, result={"exit_code": 0}, delivered=True)
    app.procs._save(item)
    assert app.job_manager.registry.get("command", "proc_t1") is None


def test_subagent_registers_with_its_slot_and_settles(app, monkeypatch):
    set_flags(monkeypatch, observe=True)
    with app.db.write() as c:
        c.execute("INSERT INTO subagents(agent_id, parent_session_id, session_id, depth, title, task, status, created_at) VALUES('a1','s1','sub1',1,'查资料','查','running',?)",
                  (time.time(),))
    app.subagents._book("a1")
    j = app.job_manager.registry.get("subagent", "a1")
    assert j is not None and j.state == R.RUNNING and ("subagent", 1) in j.claims
    with app.db.write() as c:
        c.execute("UPDATE subagents SET status='succeeded' WHERE agent_id='a1'")
    app.subagents._book("a1")
    assert app.job_manager.registry.get("subagent", "a1") is None


def test_restart_leaves_the_owners_rows_to_reconcile_not_to_a_second_copy(app, monkeypatch):
    """重启后登记表里留着的「上次在办」进 prev；owner 那边已经没有的，对账照 owner 的表收工，不会再冒出第二份。"""
    set_flags(monkeypatch, observe=True, reconcile="enforce")
    _wf(app, "wf3", "running")
    app.workflows._changed("wf3", "status")
    assert app.job_manager.registry.save()
    from pam.jobs.manager import Jobs

    _wf(app, "wf3", "cancelled")  # 重启期间 owner 把它收了
    monkeypatch.setattr(app, "boot_id", "boot_next", raising=False)  # 同一个进程里造「重启」：新的启动号
    app.job_manager = Jobs(app)
    assert app.job_manager.registry.get("workflow_run", "wf3") is None and "workflow_run:wf3" in app.job_manager.registry.prev
    rep = app.job_manager.reconcile("boot")
    assert rep and any(i["job_id"] == "workflow_run:wf3" for i in rep["items"]) and app.job_manager.registry.get("workflow_run", "wf3") is None
