# 一次运行只有一个收尾出口（schedule-F3、S11-F2 Core 侧）：
# Workflow 收尾只走 _settle，进度条 finish 后不再发 running；fail_running 按运行实例收，不按 workflow 名；
# runs.stop 停上次进程留下的运行时，run_finished 也带 status。
from __future__ import annotations

import asyncio

from pam.jobs.pipeline import ACTIVE, Workflow, fail_running
from pam.store.events import JOB_PROGRESS


def _events(app, name: str) -> list[dict]:
    return [e["payload"] for e in app.bus.since(0, 100000) if e["event"] == name]


async def test_fail_running_scoped_to_owner_task(app):
    started = asyncio.Event()
    release = asyncio.Event()
    holder: dict[str, Workflow] = {}

    async def other_run():
        holder["other"] = Workflow(app, "memory", "scheduled")
        started.set()
        await release.wait()

    other = asyncio.ensure_future(other_run())
    await started.wait()

    async def failing_run():
        holder["mine"] = Workflow(app, "memory", "scheduled")
        fail_running("boom", app)

    await asyncio.ensure_future(failing_run())
    mine, theirs = holder["mine"], holder["other"]
    assert mine.run_id not in ACTIVE
    assert app.db.one("SELECT status FROM workflow_runs WHERE run_id=?", (mine.run_id,))["status"] == "failed"
    assert theirs.run_id in ACTIVE  # 同名、另一个任务里还在跑的不碰
    assert app.db.one("SELECT status FROM workflow_runs WHERE run_id=?", (theirs.run_id,))["status"] == "running"
    release.set()
    await other
    theirs.end("ok")


async def test_fail_running_collects_finished_child(app):
    """定时任务的 worker 跑在子任务里：子任务抛错结束后，外层收尾仍能收到它留下的 Workflow。"""
    holder: dict[str, Workflow] = {}

    async def worker():
        holder["wf"] = Workflow(app, "memory", "scheduled")
        raise RuntimeError("model down")

    child = asyncio.ensure_future(worker())
    try:
        await child
    except RuntimeError:
        fail_running("RuntimeError: model down", app)
    assert holder["wf"].run_id not in ACTIVE
    assert app.db.one("SELECT status FROM workflow_runs WHERE run_id=?", (holder["wf"].run_id,))["status"] == "failed"


async def test_no_progress_after_terminal(app):
    wf = Workflow(app, "feed", "manual")
    wf.code("plan", {"x": 1})
    wf.fail("没写完")
    wf.code("late_step", {"y": 2})
    wf.end("ok")  # 晚到的 end 不改回成功
    mine = [p for p in _events(app, JOB_PROGRESS) if p["job_id"] == wf.run_id]
    statuses = [p["status"] for p in mine]
    assert statuses[-1] == "failed"
    assert "running" not in statuses[statuses.index("failed"):]
    assert app.db.one("SELECT status FROM workflow_runs WHERE run_id=?", (wf.run_id,))["status"] == "failed"
    finished = [p for p in _events(app, "workflow.updated") if p.get("run_id") == wf.run_id and p.get("change") == "finished"]
    assert len(finished) == 1


async def test_end_settles_once(app):
    wf = Workflow(app, "ideas", "manual")
    out = wf.end("ok", "生成 1 张")
    assert out.get("late") is None
    assert app.db.one("SELECT status FROM workflow_runs WHERE run_id=?", (wf.run_id,))["status"] == "succeeded"
    assert wf.end("ok").get("late") is True
    wf.fail("迟到的失败")
    assert app.db.one("SELECT status FROM workflow_runs WHERE run_id=?", (wf.run_id,))["status"] == "succeeded"


async def test_stop_foreign_run_emits_status(app):
    task = app.tasks.create("盯汇率", "看汇率", "interval@1h")
    with app.db.write() as c:
        c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,started_at) VALUES('run_stale',?,'scheduled','running',2)", (task["job_id"],))
    assert app.tasks.stop_run("run_stale") is True
    finished = [p for p in _events(app, "tasks.updated") if p.get("run_id") == "run_stale" and p.get("change") == "run_finished"]
    assert finished and finished[-1]["status"] == "cancelled" and finished[-1]["reason_code"] == "stopped"
    assert app.db.one("SELECT status FROM task_runs WHERE run_id='run_stale'")["status"] == "cancelled"
