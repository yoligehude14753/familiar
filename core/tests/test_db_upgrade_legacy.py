# 旧库升级（G-A5-3）：12-10 的世界快照缺 session_log_control —— hybrid 的会话记录表被删掉了，挂在九张业务表上的
# session_capture_* 触发器却还留着。SQLite 在**准备**一条 DML 时就要解析触发器正文，于是 `UPDATE subagents …`
# （store/db.py 的状态词收敛）直接报 no such table: main.session_log_control，异常路径把 pre-upgrade 副本盖回库上，
# 连已经补好的 memory_claims.provenance 一起回滚。这里守住修好之后的口径：
#   ① 这种旧库能升上来、provenance 在、僵尸触发器删掉；
#   ② 有 session_log_control 的新库照旧升级，正常触发器一个不删；
#   ③ 被跳过的步骤记 upgrade_skipped:<step> 日志、不抛异常（必须成功的步骤出错照旧抛）；
#   ④ 升级不动数据（抽查 sessions / messages / memory_claims 的行数）。
# 用法：cd core && .venv/bin/python -m pytest tests/test_db_upgrade_legacy.py -q
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from pam.hybrid.sessions import SessionLog
from pam.store.db import SCHEMA_VERSION, DB

SESSION_TABLES = ("session_log", "session_log_ack", "session_local_owner", "session_log_control")
COUNTED = ("sessions", "messages", "memory_claims")


def _columns(path: Path, table: str) -> set[str]:
    with sqlite3.connect(path) as conn:
        return {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}


def _rows(path: Path, table: str) -> int:
    with sqlite3.connect(path) as conn:
        return conn.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]


def _triggers(path: Path) -> set[str]:
    with sqlite3.connect(path) as conn:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}


def _fresh_with_rows(path: Path) -> None:
    """新代码建的库 + 三张表各造几行（升级前后拿去对行数）。"""
    db = DB(path)
    with db.write() as c:
        c.execute("INSERT INTO sessions(session_id,kind,created_at,updated_at) VALUES('s1','chat',1.0,1.0)")
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('m1','s1','user','旧消息甲',1.0)")
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,status,created_at) VALUES('c1','fact','旧记忆条目甲','kept',1.0)")
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,status,created_at) VALUES('c2','fact','旧记忆条目乙','queued',2.0)")
    db.close()


def _legacy(path: Path, *, drop_session_tables: bool) -> None:
    """造一份 12-10 快照的结构：memory_claims 没有 provenance、user_version=0，会话记录触发器按需留着。
    drop_session_tables=True 就是快照的实际状态：四张 session_log* 表被删了，28 个 session_capture_* 触发器还在。"""
    _fresh_with_rows(path)
    db = DB(path)
    SessionLog(SimpleNamespace(db=db))  # 属主模块建 session_log* 四张表 + 全量重建 session_capture_* 触发器
    db.close()
    with sqlite3.connect(path) as conn:
        conn.execute("ALTER TABLE memory_claims DROP COLUMN provenance")
        if drop_session_tables:
            for table in SESSION_TABLES:
                conn.execute(f'DROP TABLE "{table}"')  # 表没了、触发器还留着
        conn.execute("PRAGMA user_version=0")
        conn.commit()


# ---------- ① 旧库（无 session_log_control）升级成功且 provenance 列存在 ----------
def test_legacy_db_without_session_log_control_upgrades_with_provenance(tmp_path, caplog):
    path = tmp_path / "pam.db"
    _legacy(path, drop_session_tables=True)
    assert "provenance" not in _columns(path, "memory_claims")
    assert "session_capture_u_subagents" in _triggers(path)  # 快照里就是这个状态：触发器还在，表没了

    with caplog.at_level(logging.WARNING, logger="pam.db"):
        db = DB(path)  # 修好之前这里抛 sqlite3.OperationalError: no such table: main.session_log_control
    try:
        assert "provenance" in _columns(path, "memory_claims")
        assert db.one("PRAGMA user_version")["user_version"] == SCHEMA_VERSION
        assert not any(t.startswith("session_capture_") for t in _triggers(path))  # 僵尸触发器清掉
        assert any(step.startswith("trigger:session_capture_") for step in db._upgrade_skipped)
        assert "upgrade_skipped:" in caplog.text
    finally:
        db.close()
    assert "provenance" in _columns(path, "memory_claims")  # 落盘之后还是升级后的样子（没被 pre-upgrade 副本盖回去）
    DB(path).close()  # 再开一次幂等


# ---------- ② 有该表的新库正常升级 ----------
def test_db_with_session_log_control_upgrades_and_keeps_healthy_triggers(tmp_path):
    path = tmp_path / "pam.db"
    _legacy(path, drop_session_tables=False)
    before = _triggers(path)
    assert "session_capture_u_subagents" in before

    db = DB(path)
    try:
        assert "provenance" in _columns(path, "memory_claims")
        assert db.one("PRAGMA user_version")["user_version"] == SCHEMA_VERSION
        assert db._upgrade_skipped == []  # 什么都没跳过
        assert _triggers(path) == before  # 正常触发器一个没删
    finally:
        db.close()


# ---------- ③ 某步被跳过时日志有记录、不抛异常 ----------
def test_skipped_step_is_logged_and_does_not_raise(tmp_path, caplog):
    path = tmp_path / "pam.db"
    _legacy(path, drop_session_tables=True)

    with caplog.at_level(logging.WARNING, logger="pam.db"):
        db = DB(path)
    try:
        assert "upgrade_skipped:trigger:session_capture_u_subagents" in caplog.text
        assert db._upgrade_skipped

        # 可跳过的步骤：目标表不存在 → 返回 False、记一行日志、不抛
        assert db._run_optional("probe.missing_table", "no_such_table_here", "UPDATE no_such_table_here SET x=1") is False
        assert "upgrade_skipped:probe.missing_table" in caplog.text

        # 必须成功的步骤不走这个口径：不是缺表的错照样抛（这里列不存在）
        with pytest.raises(sqlite3.OperationalError):
            db._run_optional("probe.bad_sql", "sessions", "UPDATE sessions SET no_such_column=1")
    finally:
        db.close()


# ---------- ④ 升级后数据没丢 ----------
def test_upgrade_keeps_rows(tmp_path):
    path = tmp_path / "pam.db"
    _legacy(path, drop_session_tables=True)
    before = {table: _rows(path, table) for table in COUNTED}
    assert before == {"sessions": 1, "messages": 1, "memory_claims": 2}

    DB(path).close()

    assert {table: _rows(path, table) for table in COUNTED} == before
