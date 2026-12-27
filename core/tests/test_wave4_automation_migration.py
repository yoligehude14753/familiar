"""W4-T3：自动化老数据一次性无损迁移（Goal / Loop / Task / Run / Approval / Session 关联）。"""
from __future__ import annotations

import json

import pytest

from pam.store.db import dumps, now
from pam.tasking.tasks import AUTOMATION_MIGRATION_KEY


def _seed_legacy(app):
    g = app.goals.create("迁移保留目标", source="assistant_tracking")
    gid = g["goal_id"]
    task = app.tasks.create("迁移保留任务", "盯着价格", "interval@1h", goal_id=gid, object_key="价格 跟踪",
                            remind="check", done_when="降到 800", created_by="user")
    jid = task["job_id"]
    with app.db.write() as c:
        c.execute(
            "UPDATE goals SET loop='active', loop_cfg=?, loop_state=?, loop_next_at=?, loop_reason='timeout', preset=?, thread_session_id=? WHERE goal_id=?",
            (dumps({"origin": "agent_history", "preset": "portrait"}), dumps({"cursor": "c1", "step": 3}),
             1700000000.0, "portrait", g["thread_session_id"], gid),
        )
        c.execute("UPDATE tasks SET source=?, created_by='user', until_at=?, pending_trigger=NULL WHERE job_id=?",
                  (dumps({"by": "legacy", "audience": "chat"}), 1700000500.0, jid))
        c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,attempt,started_at) VALUES(?,?,?,?,?,?)",
                  ("run_parent", jid, "scheduled", "failed", 1, 1000.0))
        c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,attempt,started_at) VALUES(?,?,?,?,?,?)",
                  ("run_retry", jid, "retry", "queued", 2, 1010.0))
        c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,attempt,started_at) VALUES(?,?,?,?,?,?)",
                  ("run_manual", jid, "manual", "succeeded", 1, 1020.0))
        c.execute("INSERT INTO goal_loop_runs(run_id,goal_id,trigger,status,started_at,note,session_id) VALUES(?,?,?,?,?,?,?)",
                  ("glr_keep", gid, "schedule", "succeeded", 1005.0, "保留的上一圈", app.session_store.main_session_id()))
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,status,created_at,later) VALUES(?,?,?,?,?,?,?,?)",
                  ("appr_keep", "message.use", "{}", "{}", "schedule", "approved", now(),
                   dumps({"run_id": "run_parent", "continuation_id": "cont_keep", "sid": "s-keep"})))
    orphan = app.tasks.create("孤立重试任务", "做", "interval@1h")
    with app.db.write() as c:
        c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,attempt,started_at) VALUES(?,?,?,?,?,?)",
                  ("run_orphan_retry", orphan["job_id"], "retry", "failed", 2, 2000.0))
    return {"gid": gid, "jid": jid, "orphan_jid": orphan["job_id"]}


def _snapshot(app, ids):
    return {
        "goal": app.db.one("SELECT * FROM goals WHERE goal_id=?", (ids["gid"],)),
        "task": app.db.one("SELECT * FROM tasks WHERE job_id=?", (ids["jid"],)),
        "orphan_task": app.db.one("SELECT * FROM tasks WHERE job_id=?", (ids["orphan_jid"],)),
        "goal_loop_runs": app.db.all("SELECT * FROM goal_loop_runs ORDER BY run_id"),
        "approval": app.db.one("SELECT * FROM approvals WHERE approval_id='appr_keep'"),
    }


def test_automation_migration_preserves_fields_backfills_runs_and_skips_missing_parent(app):
    # 空库初始化时已写过一次标记：结构必须符合 {at, counts, skipped}
    first = json.loads(app.db.kv_get(AUTOMATION_MIGRATION_KEY))
    assert {"at", "counts", "skipped"} <= set(first)
    app.db.kv_del(AUTOMATION_MIGRATION_KEY)

    ids = _seed_legacy(app)
    before = _snapshot(app, ids)
    assert before["goal"]["source"] == "assistant_tracking"
    assert json.loads(before["goal"]["loop_cfg"])["origin"] == "agent_history"
    assert json.loads(before["goal"]["loop_state"])["cursor"] == "c1"
    assert before["task"]["object_key"] == "价格跟踪"
    assert before["task"]["remind"] == "check"
    assert json.loads(before["approval"]["later"])["continuation_id"] == "cont_keep"

    assert app.tasks._migrate_automation_v1() is True
    after = _snapshot(app, ids)
    for key in ("goal", "task", "orphan_task", "goal_loop_runs", "approval"):
        assert after[key] == before[key], f"{key} 不应被改写成别的内容"

    runs = {r["run_id"]: r for r in app.db.all("SELECT * FROM task_runs")}
    assert runs["run_parent"]["root_run_id"] == "run_parent"
    assert runs["run_parent"]["continues_run_id"] is None
    assert runs["run_retry"]["root_run_id"] == "run_parent"
    assert runs["run_retry"]["continues_run_id"] == "run_parent"
    assert runs["run_manual"]["root_run_id"] == "run_manual"
    # 找不到父运行的旧重试：不猜、不改，只记录 skipped
    assert runs["run_orphan_retry"]["root_run_id"] is None
    assert runs["run_orphan_retry"]["continues_run_id"] is None

    marker = json.loads(app.db.kv_get(AUTOMATION_MIGRATION_KEY))
    assert marker["counts"]["root_run_id_filled"] >= 2
    assert marker["counts"]["continues_run_id_filled"] >= 1
    assert any(x.get("run_id") == "run_orphan_retry" and x.get("reason") == "parent_missing" for x in marker["skipped"])

    # 幂等：标记存在时第二次调用完全不动
    with app.db.write() as c:
        c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,attempt,started_at) VALUES(?,?,?,?,?,?)",
                  ("run_after_marker", ids["jid"], "manual", "queued", 1, 3000.0))
    assert app.tasks._migrate_automation_v1() is True
    assert app.db.one("SELECT root_run_id FROM task_runs WHERE run_id='run_after_marker'")["root_run_id"] is None
    assert json.loads(app.db.kv_get(AUTOMATION_MIGRATION_KEY)) == marker


def test_automation_migration_rolls_back_and_retries_after_failure(app, monkeypatch):
    app.db.kv_del(AUTOMATION_MIGRATION_KEY)
    task = app.tasks.create("失败重试任务", "做", "interval@1h")
    with app.db.write() as c:
        c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,attempt,started_at) VALUES(?,?,?,?,?,?)",
                  ("run_fail", task["job_id"], "scheduled", "succeeded", 1, 4000.0))
    real = app.db.kv_set_tx

    def boom(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(app.db, "kv_set_tx", boom)
    assert app.tasks._migrate_automation_v1() is False
    assert app.db.kv_get(AUTOMATION_MIGRATION_KEY) is None
    assert app.db.one("SELECT root_run_id FROM task_runs WHERE run_id='run_fail'")["root_run_id"] is None

    monkeypatch.setattr(app.db, "kv_set_tx", real)
    assert app.tasks._migrate_automation_v1() is True
    assert app.db.kv_get(AUTOMATION_MIGRATION_KEY) is not None
    assert app.db.one("SELECT root_run_id FROM task_runs WHERE run_id='run_fail'")["root_run_id"] == "run_fail"


def test_automation_migration_skips_missing_tables_safely(app):
    app.db.kv_del(AUTOMATION_MIGRATION_KEY)
    with app.db.write() as c:
        c.execute("ALTER TABLE goal_loop_runs RENAME TO goal_loop_runs_missing")
    try:
        assert app.tasks._migrate_automation_v1() is True
        marker = json.loads(app.db.kv_get(AUTOMATION_MIGRATION_KEY))
        assert any(x.get("table") == "goal_loop_runs" and x.get("reason") == "missing_table" for x in marker["skipped"])
    finally:
        with app.db.write() as c:
            c.execute("ALTER TABLE goal_loop_runs_missing RENAME TO goal_loop_runs")


def test_automation_migration_skips_corrupt_later_run_id_without_aborting(app):
    app.db.kv_del(AUTOMATION_MIGRATION_KEY)
    task = app.tasks.create("损坏接续任务", "做", "interval@1h")
    with app.db.write() as c:
        c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,attempt,started_at) VALUES(?,?,?,?,?,?)",
                  ("run_good", task["job_id"], "scheduled", "failed", 1, 1000.0))
        for aid, later in (
            ("appr_bad_list", dumps({"run_id": ["r1"]})),
            ("appr_bad_obj", dumps({"run_id": {"id": "r1"}})),
            ("appr_bad_bool", dumps({"run_id": True})),
        ):
            c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,status,created_at,later) VALUES(?,?,?,?,?,?,?,?)",
                      (aid, "message.use", "{}", "{}", "schedule", "pending", now(), later))
    # 单条坏的 later.run_id 只记 skipped，不能把整笔迁移回滚或让标记永远写不上
    assert app.tasks._migrate_automation_v1() is True
    marker = json.loads(app.db.kv_get(AUTOMATION_MIGRATION_KEY))
    assert app.db.one("SELECT root_run_id FROM task_runs WHERE run_id='run_good'")["root_run_id"] == "run_good"
    bad = {x["approval_id"] for x in marker["skipped"] if x.get("reason") == "invalid_later_shape"}
    assert {"appr_bad_list", "appr_bad_obj", "appr_bad_bool"} <= bad


def test_automation_migration_whitespace_blanks_filled_and_counted(app):
    app.db.kv_del(AUTOMATION_MIGRATION_KEY)
    task = app.tasks.create("空白链字段任务", "做", "interval@1h")
    with app.db.write() as c:
        c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,attempt,started_at,root_run_id) VALUES(?,?,?,?,?,?,?)",
                  ("run_ws_parent", task["job_id"], "scheduled", "failed", 1, 1000.0, "   "))
        c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,attempt,started_at,root_run_id,continues_run_id) VALUES(?,?,?,?,?,?,?,?)",
                  ("run_ws_retry", task["job_id"], "retry", "queued", 2, 1010.0, "   ", "   "))
    assert app.tasks._migrate_automation_v1() is True
    runs = {r["run_id"]: r for r in app.db.all("SELECT * FROM task_runs")}
    assert runs["run_ws_parent"]["root_run_id"] == "run_ws_parent"
    assert runs["run_ws_retry"]["root_run_id"] == "run_ws_parent"
    assert runs["run_ws_retry"]["continues_run_id"] == "run_ws_parent"
    marker = json.loads(app.db.kv_get(AUTOMATION_MIGRATION_KEY))
    assert marker["counts"]["root_run_id_filled"] >= 2
    assert marker["counts"]["continues_run_id_filled"] >= 1


async def test_cron_add_compensates_unexpected_failure_after_goal_creation(app, monkeypatch):
    from pam.tools.cron import cron_add

    before_goals = len(app.goals.list())
    before_tasks = len(app.tasks.list())

    class Ctx:
        session_id = app.session_store.main_session_id()
        goal_id = None
        audience = "chat"
        origin = "test"
        job_id = None

    def boom(*args, **kwargs):
        raise RuntimeError("set_state failed")

    monkeypatch.setattr(app.tasks, "set_state", boom)
    with pytest.raises(RuntimeError, match="set_state failed"):
        await cron_add(app, Ctx, {"title": "失败目标", "prompt": "做", "schedule_key": "interval@1h", "goal": {"title": "失败目标"}})
    assert len(app.goals.list()) == before_goals
    assert len(app.tasks.list()) == before_tasks


async def test_cron_add_rolls_back_task_when_create_raises_after_insert(app, monkeypatch):
    from pam.tools.cron import cron_add

    before_goals = len(app.goals.list())
    before_tasks = len(app.tasks.list())

    class Ctx:
        session_id = app.session_store.main_session_id()
        goal_id = None
        audience = "chat"
        origin = "test"
        job_id = None

    real_emit = app.tasks.bus.emit

    def boom_emit(event, payload=None, *args, **kwargs):
        if isinstance(payload, dict) and payload.get("change") == "created":
            raise RuntimeError("emit failed after insert")
        return real_emit(event, payload, *args, **kwargs)

    monkeypatch.setattr(app.tasks.bus, "emit", boom_emit)
    with pytest.raises(RuntimeError, match="emit failed after insert"):
        await cron_add(app, Ctx, {"title": "半截任务", "prompt": "做", "schedule_key": "interval@1h", "goal": {"title": "半截任务"}})
    assert len(app.goals.list()) == before_goals
    assert len(app.tasks.list()) == before_tasks


async def test_cron_add_compensates_base_exception_after_goal_creation(app, monkeypatch):
    from pam.tools.cron import cron_add

    before_goals = len(app.goals.list())
    before_tasks = len(app.tasks.list())

    class Ctx:
        session_id = app.session_store.main_session_id()
        goal_id = None
        audience = "chat"
        origin = "test"
        job_id = None

    class Boom(BaseException):
        pass

    def boom(*args, **kwargs):
        raise Boom("cancelled")

    monkeypatch.setattr(app.tasks, "set_state", boom)
    with pytest.raises(Boom):
        await cron_add(app, Ctx, {"title": "基类失败", "prompt": "做", "schedule_key": "interval@1h", "goal": {"title": "基类失败"}})
    assert len(app.goals.list()) == before_goals
    assert len(app.tasks.list()) == before_tasks
