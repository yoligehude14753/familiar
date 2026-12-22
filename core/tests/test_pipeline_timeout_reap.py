# 后台管线统一的超时回收：模型请求挂住不返回时，每步 / 整次运行都有上限，不会永远 running；启动时上一轮遗留的 running 收成 interrupted。
import asyncio

import pytest
from conftest import mk
from pam.jobs import pipeline
from pam.jobs.pipeline import StepError, Workflow, obj, S


def _policy(app, text: str):
    p = app.cfg.data_dir / "design" / "policies" / "goals.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def _row(app, wf):
    return app.db.one("SELECT status, reason_code, finished_at FROM workflow_runs WHERE run_id=?", (wf.run_id,))


async def test_hung_model_step_times_out_and_run_can_be_closed(app, monkeypatch):
    _policy(app, "[pipeline]\nstep_timeout_s = 0.3\n")

    async def hang(self, step, **kw):
        await asyncio.sleep(3600)

    monkeypatch.setattr(Workflow, "_model", hang)
    wf = Workflow(app, "memory_review", "manual")
    with pytest.raises(StepError, match="超时"):
        await wf.model("judge", role="memory_judge", task="x", schema=obj({"a": S}))
    step = app.db.one("SELECT status, reason_code FROM workflow_steps WHERE run_id=? AND step='judge'", (wf.run_id,))
    assert step["status"] == "failed" and step["reason_code"] == "timeout"
    wf.end("failed", "t", status="failed")


async def test_reap_overdue_fails_run_and_cancels_owner(app):
    _policy(app, "[pipeline]\nrun_timeout_s = 60\n")
    wf = Workflow(app, "memory_review", "manual")
    fresh = Workflow(app, "relationships", "manual")
    wf.clock.t0 -= 3600
    owner = asyncio.ensure_future(asyncio.sleep(3600))
    wf._owner = owner
    assert pipeline.reap_overdue(app) == 1
    await asyncio.gather(owner, return_exceptions=True)
    await asyncio.sleep(0)
    assert owner.cancelled()
    r = _row(app, wf)
    assert r["status"] == "failed" and r["reason_code"] == "timeout" and r["finished_at"]
    assert _row(app, fresh)["status"] == "running"  # 没超时的不动
    assert pipeline.reap_overdue(app) == 0  # 幂等
    fresh.end("ok")


async def test_scheduler_tick_reaps_overdue_pipeline(app):
    _policy(app, "[pipeline]\nrun_timeout_s = 60\n")
    wf = Workflow(app, "memory_review", "manual")
    wf.clock.t0 -= 3600
    wf._owner = None
    from pam.tasking.tasks import Scheduler

    await mk(app, Scheduler).tick()
    assert _row(app, wf)["status"] == "failed"


def test_startup_recover_marks_leftover_running_interrupted(app):
    wf = Workflow(app, "memory_review", "manual")
    pipeline.ACTIVE.pop(wf.run_id)  # 上一轮进程留下的：内存里已经没有
    app.tasks.recover()
    r = _row(app, wf)
    assert r["status"] == "failed" and r["reason_code"] == "interrupted"
