# 在测试里安排一次指定来源的运行，再经唯一领取入口执行。
# 用法：await run_task(app, job_id, trigger="scheduled")。
# 依赖：app 夹具；只操作该测试的临时库。
from pam.store.db import now


async def run_task(app, job_id, trigger="manual", scheduled_for=None):
    if trigger == "retry":
        row = app.db.one("SELECT * FROM task_runs WHERE job_id=? AND status='queued' AND continues_run_id IS NOT NULL ORDER BY started_at,rowid LIMIT 1", (job_id,))
        assert row is not None, "重试必须先有一条接续"
        with app.db.write() as c:
            c.execute("UPDATE task_runs SET ready_at=? WHERE run_id=?", (now(), row["run_id"]))
        rid = app.tasks.claim_run(job_id, "continuation", continuation_id=row["run_id"])
    else:
        due = app.tasks.get(job_id)["next_run_at"] if scheduled_for is None else scheduled_for
        if trigger != "manual" and scheduled_for is not None:
            with app.db.write() as c:
                c.execute("UPDATE tasks SET next_run_at=? WHERE job_id=?", (due, job_id))
        rid = app.tasks.claim_run(job_id, trigger, due_at=due if trigger != "manual" else None)
    return await app.tasks.run(rid) if rid else {}
