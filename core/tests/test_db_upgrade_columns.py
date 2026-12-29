# 旧库缺 task_runs 续跑三列和 browser_windows 两列时，打开库就补上；再开一次不出错、不重复加。
# 用法：cd core && uv run pytest tests/test_db_upgrade_columns.py
from __future__ import annotations

import sqlite3

from pam.store.db import DB

DROPPED = {"task_runs": ("continues_run_id", "root_run_id", "ready_at"), "browser_windows": ("started_by", "unattended")}


def _columns(path, table: str) -> set[str]:
    with sqlite3.connect(path) as conn:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def test_old_database_gets_missing_columns_on_open(tmp_path):
    path = tmp_path / "pam.db"
    DB(path).close()
    with sqlite3.connect(path) as conn:
        conn.execute("DROP INDEX ix_runs_queued_ready")  # 没有 ready_at 的库也没有依赖它的队列索引
        for table, columns in DROPPED.items():
            for column in columns:
                conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    assert not set(DROPPED["task_runs"]) & _columns(path, "task_runs")

    DB(path).close()
    for table, columns in DROPPED.items():
        assert set(columns) <= _columns(path, table), table

    reopened = DB(path)
    assert {r["name"] for r in reopened.all("PRAGMA index_list(task_runs)")} >= {"ix_runs_queued_ready", "ix_runs_job_status"}
    reopened.conn.execute("INSERT INTO browser_windows(task_id, session_id, title, status, created_at, updated_at) VALUES('t1', 's1', '窗口', 'open', 0, 0)")
    assert reopened.one("SELECT unattended FROM browser_windows WHERE task_id='t1'")["unattended"] == 0
    reopened.close()
