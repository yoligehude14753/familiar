# 运行收尾算「下次几点」按任务此刻的 schedule_key，不按领取时的旧排程（_schedule_after_run）。
# 复核旧分支 claude/fix-0410-time-semantics（task_runs 快照 schedule_key）时补的回归测试：
# 0.5.0 的 task_runs 已不存 schedule_key，这里钉住「运行中改了排程，以新排程为准」。跑：uv run pytest tests/test_schedule_after_run.py
from pam.store.db import now

HOUR_S = 3600


def start_scheduled_run(app, job_id: str, run_id: str) -> float:
    """按调度器领取的样子落一条 running 运行：scheduled_for = 领取时排着的那一拍。"""
    planned_at = app.tasks.get(job_id)["next_run_at"]
    with app.db.write() as c:
        c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,attempt,scheduled_for,started_at,root_run_id) VALUES(?,?,?,?,?,?,?,?)",
                  (run_id, job_id, "scheduled", "running", 1, planned_at, now(), run_id))
    return planned_at


def finish_run(app, job_id: str, run_id: str) -> dict:
    app.tasks._finish(app.tasks.get(job_id), run_id, "scheduled", "succeeded", "", None, None)
    return app.tasks.get(job_id)


def test_next_run_follows_the_interval_after_an_untouched_run(app):
    task = app.tasks.create("查快递", "看物流", "interval@1h")
    planned_at = start_scheduled_run(app, task["job_id"], "run_plain")

    finished = finish_run(app, task["job_id"], "run_plain")

    assert abs(finished["next_run_at"] - (planned_at + HOUR_S)) < 1


def test_schedule_changed_during_run_keeps_the_new_schedule(app):
    task = app.tasks.create("查快递", "看物流", "interval@1h")
    start_scheduled_run(app, task["job_id"], "run_changed")
    app.tasks.update(task["job_id"], schedule_key="interval@6h")
    rescheduled_next = app.tasks.get(task["job_id"])["next_run_at"]

    finished = finish_run(app, task["job_id"], "run_changed")

    assert finished["schedule_key"] == "interval@6h"
    assert finished["next_run_at"] == rescheduled_next
    assert finished["next_run_at"] - now() > 5 * HOUR_S  # 按旧的每 1 小时算会落在一小时内


def test_schedule_changed_to_one_off_during_run_is_not_marked_done(app):
    task = app.tasks.create("查快递", "看物流", "interval@1h")
    start_scheduled_run(app, task["job_id"], "run_to_once")
    app.tasks.update(task["job_id"], schedule_key="runonce@2099-11-20T20:00:00+08:00")
    rescheduled_next = app.tasks.get(task["job_id"])["next_run_at"]

    finished = finish_run(app, task["job_id"], "run_to_once")

    assert finished["enabled"] == 1  # 新排程那一次还没跑，不能因这次收尾记成跑完
    assert finished["next_run_at"] == rescheduled_next
