# 高增长表的保留期（store/tables.py 的 Keep + store/retention.py 的 prune_tables）：workflow_steps / workflow_runs / task_runs / proactive_log。
# 触发（老的清掉 / 清正文）和不误伤（新的、每组最新的、待复看的、账务审计表）都测。跑：uv run pytest tests/test_table_keep.py
from __future__ import annotations

import sqlite3

import pytest

from pam.conf import config_table
from pam.store import retention
from pam.store import tables as tb

T0 = 1_800_000_000.0
DAY = 86400.0


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    vals = {"events.pause_ms": 0}
    monkeypatch.setattr(retention, "pol", lambda k, d: vals.get(k, d))
    return vals


def step(db, run, out, age_days, err=None):
    with db.write() as c:
        c.execute("INSERT INTO workflow_steps(run_id,step,kind,status,output,error,started_at) VALUES(?,?,?,?,?,?,?)",
                  (run, "s", "model", "ok", out, err, T0 - age_days * DAY))


def trun(db, rid, job, age_days, result="r", err="e"):
    with db.write() as c:
        c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,started_at,result,error) VALUES(?,?,?,?,?,?,?)",
                  (rid, job, "scheduled", "succeeded", T0 - age_days * DAY, result, err))


def plog(db, key, age_days, revisit=None):
    with db.write() as c:
        c.execute("INSERT INTO proactive_log(item_key,outcome,reason,created_at,revisit_at) VALUES(?,?,?,?,?)", (key, "quiet", "why", T0 - age_days * DAY, revisit))


def count(db, sql, *a):
    return db.one(sql, a)["n"]


def test_old_step_output_is_blanked_then_the_row_is_deleted(app):
    step(app.db, "r1", "x" * 500, 40, err="boom")      # 30 天前的正文：清正文、行留着
    step(app.db, "r1", "fresh", 3)                      # 新的：不动
    step(app.db, "r2", "ancient", 200)                  # 老过 180 天：整行删
    out = retention.prune_tables(app.db.path, T0)["workflow_steps"]
    assert out == {"blanked": 1, "deleted": 1}
    rows = {r["run_id"] + str(i): r for i, r in enumerate(app.db.all("SELECT run_id, output, error FROM workflow_steps ORDER BY id"))}
    assert [(r["output"], r["error"]) for r in rows.values()] == [('{"removed": true}', None), ("fresh", None)]
    assert retention.prune_tables(app.db.path, T0) == {}                         # 幂等：清过的不再动


def test_latest_run_of_each_job_survives_and_recent_text_is_kept(app):
    trun(app.db, "a-old", "jobA", 400)
    trun(app.db, "a-older", "jobA", 500)
    trun(app.db, "b-only", "jobB", 700)                 # jobB 只有这一条：永远留（「上一次怎样」靠它），正文也留全
    trun(app.db, "a-new", "jobA", 2)
    retention.prune_tables(app.db.path, T0)
    ids = {r["run_id"]: r for r in app.db.all("SELECT run_id, result, error FROM task_runs")}
    assert set(ids) == {"b-only", "a-new"}
    assert ids["b-only"]["result"] == "r" and ids["a-new"]["result"] == "r"      # 每组最新的一行不被清正文


def test_task_run_result_blanked_after_text_days_but_row_kept(app):
    trun(app.db, "x1", "j", 60)
    trun(app.db, "x2", "j", 1)                          # x2 最新；x1 老 60 天：清正文不删
    assert retention.prune_tables(app.db.path, T0)["task_runs"] == {"blanked": 1}
    r = app.db.one("SELECT result, error FROM task_runs WHERE run_id='x1'")
    assert r == {"result": None, "error": None}


def test_proactive_log_keeps_pending_revisit_and_latest_per_item(app):
    plog(app.db, "k1", 200)
    plog(app.db, "k1", 150)                             # k1 的最新一条（即使很老）留
    plog(app.db, "k2", 120, revisit=T0 + DAY)           # 还在等复看：留
    plog(app.db, "k2", 119)                             # k2 最新
    plog(app.db, "k3", 100, revisit=T0 - DAY)           # 复看时间已过、不是最新：删
    plog(app.db, "k3", 5)
    out = retention.prune_tables(app.db.path, T0)["proactive_log"]
    assert out == {"deleted": 2}                        # k1 的老一条、k3 的老一条
    left = sorted((r["item_key"], r["created_at"]) for r in app.db.all("SELECT item_key, created_at FROM proactive_log"))
    assert left == sorted([("k1", T0 - 150 * DAY), ("k2", T0 - 120 * DAY), ("k2", T0 - 119 * DAY), ("k3", T0 - 5 * DAY)])


def test_billing_and_audit_tables_are_never_touched(app):
    with app.db.write() as c:
        c.execute("INSERT INTO usage(session_id,role,model,prompt_tokens,completion_tokens,ts) VALUES('s','a','m',1,1,?)", (T0 - 900 * DAY,))
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,status,created_at) VALUES('ap','t','{}','once','chat','approved',?)", (T0 - 900 * DAY,))
    retention.prune_tables(app.db.path, T0)
    assert count(app.db, "SELECT COUNT(*) AS n FROM usage") == 1 and count(app.db, "SELECT COUNT(*) AS n FROM approvals") == 1
    assert {n for n, t in tb.TABLES.items() if t.keep} == {"workflow_steps", "workflow_runs", "task_runs", "proactive_log", "memory_recall_log"}
    for n in ("usage", "approvals", "pay_orders", "pay_consents", "login_events", "share_usage"):
        assert tb.TABLES[n].keep is None, n


def test_user_can_change_or_turn_off_days_in_familiar_env(app):
    from pam.conf import familiar_env
    trun(app.db, "j1", "j", 400)
    trun(app.db, "j2", "j", 1)
    familiar_env.update(app.cfg.data_dir, {"PAM_KEEP_TASK_RUNS_DAYS": "0", "PAM_KEEP_TASK_RUNS_TEXT_DAYS": "0"})
    assert retention.prune_tables(app.db.path, T0) == {}                                         # 0 = 不清
    familiar_env.update(app.cfg.data_dir, {"PAM_KEEP_TASK_RUNS_DAYS": "abc", "PAM_KEEP_TASK_RUNS_TEXT_DAYS": "0"})
    assert retention.prune_tables(app.db.path, T0) == {"task_runs": {"deleted": 1}}              # 写错按默认
    trun(app.db, "j3", "j", 10)
    familiar_env.update(app.cfg.data_dir, {"PAM_KEEP_TASK_RUNS_DAYS": None, "PAM_KEEP_TASK_RUNS_TEXT_DAYS": "5"})
    assert retention.prune_tables(app.db.path, T0) == {"task_runs": {"blanked": 1}}


def test_prune_is_batched_and_stoppable(app, fast):
    fast["tables.batch"], fast["tables.max_batches"] = 10, 3
    for i in range(50):
        step(app.db, "r", "x", 300 + i)
    assert retention.prune_tables(app.db.path, T0)["workflow_steps"] == {"deleted": 30}          # 一轮最多 3 批 × 10 行，余下留给下一轮
    assert count(app.db, "SELECT COUNT(*) AS n FROM workflow_steps") == 20
    assert retention.prune_tables(app.db.path, T0, stop=lambda: True) == {}                      # 用户回合来了就停
    assert count(app.db, "SELECT COUNT(*) AS n FROM workflow_steps") == 20


def test_other_connection_can_write_between_batches(app, fast):
    """每批一个短事务：批间别的连接能写进来，不是一次锁库到删完。"""
    fast["tables.batch"] = 5
    for i in range(20):
        step(app.db, "r", "x", 300 + i)
    seen = []
    orig = retention._pause

    def pause():
        step(app.db, "w", "during", 1)
        seen.append(1)
    retention._pause = pause
    try:
        retention.prune_tables(app.db.path, T0)
    finally:
        retention._pause = orig
    assert len(seen) >= 4 and count(app.db, "SELECT COUNT(*) AS n FROM workflow_steps WHERE run_id='w'") == len(seen)


def test_tick_prunes_tables_when_idle(app, monkeypatch):
    step(app.db, "r", "old", 300)
    out = retention.tick(app, app.db, lambda: False, now=T0)
    assert out["tables"]["workflow_steps"] == {"deleted": 1}


def test_registry_defaults_match_config_table_and_blank_columns_are_safe():
    c = sqlite3.connect(":memory:")
    from pam.store import db as dbm
    c.executescript(dbm.SCHEMA)
    assert any(t.keep is not None for t in tb.TABLES.values())
    for name, t in tb.TABLES.items():
        k = t.keep
        if k is None:
            continue
        for var, days in ((k.delete_var, k.delete_days), (k.blank_var, k.blank_days)):
            if var:
                assert config_table.var(var) is not None, var
                assert int(config_table.default(var)) == days, f"{name}: 配置表默认值和登记表不一致 {var}"
        if k.blank_days:
            assert k.blank_days < k.delete_days
            assert t.text_cols and t.on_hit == "blank"
            info = {r[1]: r for r in c.execute(f'PRAGMA table_info("{name}")')}
            fill = dict(t.blank_vals)
            for col in t.text_cols:  # 清正文的值要么写明，要么这一列可以是空
                assert col in fill or not info[col][3], f"{name}.{col} 非空列要在 blank_vals 里写清成什么"
