# Wave 3 T4：单一 Forget 引擎覆盖 pam.db + agent_sessions.db + 迁移快照；ForgetReport.error 必须否定 verified_clean。
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import pytest

from pam.mem import forget as forget_mod
from pam.mem import forget_run
from pam.mem.privacy_scope import PrivacyScopeUnavailable
from pam.store.db import now

TERM = "林夕城"
SNAP_FILE = "pre-upgrade-v2-20250101-000000.db"


class FakeAgentDB:
    """最小 agent_sessions.db 包装（与 T1 AgentSessionsDB 同接口：all/one/write/path/drop_upgrade_copies）。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.conn = sqlite3.connect(str(self.path), isolation_level=None, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.drop_calls = 0
        self.conn.executescript("""
            CREATE TABLE IF NOT EXISTS agent_ingest_files (
              path TEXT PRIMARY KEY, source_id TEXT NOT NULL, agent TEXT NOT NULL,
              size INTEGER NOT NULL DEFAULT 0, mtime REAL NOT NULL DEFAULT 0,
              offset INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT '{}',
              closed INTEGER NOT NULL DEFAULT 0, observations INTEGER NOT NULL DEFAULT 0,
              error TEXT, seen_at REAL NOT NULL, updated_at REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS agent_observations (
              id TEXT PRIMARY KEY, source TEXT NOT NULL, kind TEXT NOT NULL, observed_at REAL NOT NULL,
              entities TEXT NOT NULL DEFAULT '[]', raw_ref TEXT, device_id TEXT,
              content_hash TEXT NOT NULL UNIQUE, created_at REAL NOT NULL, ttl_until REAL,
              summarized_at REAL, event_class TEXT, event TEXT);
            CREATE TABLE IF NOT EXISTS agent_observation_bodies (obs_id TEXT PRIMARY KEY, text TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS agent_ingest_sources (
              source TEXT PRIMARY KEY, platform TEXT NOT NULL, origin TEXT NOT NULL,
              state TEXT NOT NULL DEFAULT 'idle', permission TEXT NOT NULL DEFAULT 'not_required',
              read_enabled INTEGER NOT NULL DEFAULT 1, sync_enabled INTEGER NOT NULL DEFAULT 1,
              cursor TEXT, last_synced_at REAL, items_count INTEGER NOT NULL DEFAULT 0, error TEXT,
              created_at REAL NOT NULL, updated_at REAL NOT NULL, deleted_at REAL);
        """)

    def _rows(self, sql, args=()):
        cur = self.conn.execute(sql, args)
        return [dict(r) for r in cur.fetchall()]

    def all(self, sql, args=()):
        return self._rows(sql, args)

    def one(self, sql, args=()):
        rows = self._rows(sql, args)
        return rows[0] if rows else None

    @contextmanager
    def write(self):
        if self.conn.in_transaction:
            yield self.conn
            return
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield self.conn
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        else:
            self.conn.execute("COMMIT")

    def drop_upgrade_copies(self) -> int:
        self.drop_calls += 1
        return 0

    def scrub(self, vacuum: bool = False) -> bool:
        return True

    def close(self):
        self.conn.close()


def _seed_main_obs(app, obs_id: str, text: str):
    t = now()
    with app.db.write() as c:
        c.execute("INSERT INTO observations(id, source, kind, observed_at, entities, raw_ref, content_hash, created_at)"
                  " VALUES(?,?,?,?,?,?,?,?)", (obs_id, "android.sms", "sms", t, "[]", "", f"h-{obs_id}", t))
        c.execute("INSERT INTO observation_bodies(obs_id, text) VALUES(?,?)", (obs_id, text))


def _seed_agent_obs(agent_db: FakeAgentDB, obs_id: str, text: str, entities: str = "[]"):
    t = now()
    with agent_db.write() as c:
        c.execute("INSERT INTO agent_observations(id, source, kind, observed_at, entities, raw_ref, content_hash, created_at)"
                  " VALUES(?,?,?,?,?,?,?,?)", (obs_id, "agent.claude", "agent.transcript", t, entities, "", f"h-{obs_id}", t))
        c.execute("INSERT INTO agent_observation_bodies(obs_id, text) VALUES(?,?)", (obs_id, text))


def _seed_agent_file(agent_db: FakeAgentDB, path: str, state: dict):
    with agent_db.write() as c:
        c.execute("INSERT INTO agent_ingest_files(path, source_id, agent, state, closed, observations, seen_at, updated_at)"
                  " VALUES(?,?,?,?,1,1,1,1)", (path, "claude", "claude", json.dumps(state, ensure_ascii=False)))


def _with_agent_db(app):
    agent = FakeAgentDB(app.cfg.data_dir / "agent_sessions.db")
    app.agent_db = agent
    return agent


# ---------------------------------------------------------------- Conn 多库路由
def test_conn_routes_agent_tables_to_agent_db(app):
    agent = _with_agent_db(app)
    try:
        _seed_main_obs(app, "o_main", f"主库里的{TERM}")
        _seed_agent_obs(agent, "o_agent", f"外库里的{TERM}")
        _seed_agent_file(agent, "node:/p/a.jsonl", {"title": f"关于{TERM}", "files": [], "turns": 2})
        d = forget_run.Conn(app)
        assert d.all("SELECT id FROM agent_observations") == [{"id": "o_agent"}]
        assert d.all("SELECT id FROM observations") == [{"id": "o_main"}]
        assert d.has("agent_observations") and d.has("agent_ingest_files")
        assert "state" in d.cols("agent_ingest_files")
        with d.write() as c:
            c.execute("UPDATE agent_ingest_files SET state=? WHERE path=?", ("{}", "node:/p/a.jsonl"))
        assert agent.one("SELECT state FROM agent_ingest_files WHERE path='node:/p/a.jsonl'") == {"state": "{}"}
        with d.write("agent_ingest_files") as c:
            c.execute("DELETE FROM agent_ingest_files WHERE path='node:/p/a.jsonl'")
        assert agent.one("SELECT COUNT(*) AS n FROM agent_ingest_files")["n"] == 0
        assert app.db.one("SELECT COUNT(*) AS n FROM observations WHERE id='o_main'")["n"] == 1
    finally:
        agent.close()


def test_obs_hits_searches_both_databases(app):
    agent = _with_agent_db(app)
    try:
        _seed_main_obs(app, "o_main", f"主库提到{TERM}")
        _seed_agent_obs(agent, "o_agent", f"外库提到{TERM}的正文")
        got = {r["id"]: r for r in forget_mod.obs_hits(app.db, "id, text, raw_ref, entities", [TERM], app=app)}
        assert set(got) == {"o_main", "o_agent"}
        assert got["o_agent"]["text"].startswith("外库提到") and "text" in got["o_main"]
    finally:
        agent.close()


# ---------------------------------------------------------------- 多库遗忘 + 快照清理
def test_forget_run_and_verify_cover_agent_db_and_migration_snapshots(app):
    agent = _with_agent_db(app)
    try:
        _seed_main_obs(app, "o_main", f"主库提到{TERM}")
        _seed_agent_obs(agent, "o_agent", f"外库提到{TERM}的正文")
        _seed_agent_obs(agent, "o_entity", "正文干净", entities=json.dumps([{"type": "note", "value": TERM}], ensure_ascii=False))
        _seed_agent_file(agent, "node:/p/b.jsonl", {"title": f"关于{TERM}", "files": [], "turns": 2})
        backups = app.cfg.data_dir / "backups"
        backups.mkdir(parents=True, exist_ok=True)
        pre = backups / SNAP_FILE
        pre.write_bytes(b"old db")
        mig = backups / "migration-v2-v3-20250101-000000"
        mig.mkdir()
        (mig / "pam.db").write_bytes(b"old db")
        scope = forget_run.make_scope(app, [TERM])
        reports = forget_run.run(app, scope)
        assert not forget_run.failed(reports), forget_run.failed(reports)
        assert agent.drop_calls >= 1  # agent 库也收到 drop_upgrade_copies
        assert not pre.exists() and not mig.exists()  # 升级前 / 迁移前快照里的原文也一起清掉
        assert not app.db.one("SELECT 1 AS x FROM observations WHERE id='o_main'")
        assert not app.db.one("SELECT 1 AS x FROM observation_bodies WHERE obs_id='o_main'")
        assert not agent.one("SELECT 1 AS x FROM agent_observations WHERE id IN ('o_agent','o_entity')")
        assert not agent.one("SELECT 1 AS x FROM agent_observation_bodies WHERE obs_id IN ('o_agent','o_entity')")
        state = agent.one("SELECT state FROM agent_ingest_files WHERE path='node:/p/b.jsonl'")["state"]
        assert TERM not in state
        assert forget_run.verify_scope(app, scope) == []
    finally:
        agent.close()


def test_migration_snapshot_left_behind_forces_residue(app, monkeypatch):
    agent = _with_agent_db(app)
    try:
        _seed_main_obs(app, "o_main", f"主库提到{TERM}")
        backups = app.cfg.data_dir / "backups"
        backups.mkdir(parents=True, exist_ok=True)
        mig = backups / "migration-v2-v3-20250101-000000"
        mig.mkdir()
        (mig / "pam.db").write_bytes(b"old")
        # 注入清理失败：被替换的清理器（非真实方法）不做删除，也不触发兜底删除
        monkeypatch.setattr(app.db, "drop_upgrade_copies", lambda: 0)
        monkeypatch.setattr(agent, "drop_upgrade_copies", lambda: 0)
        out = app.forget.execute([TERM])
        assert out["verified_clean"] is False
        assert any("migration-v2-v3" in r for r in out["residue"])
        scope = forget_run.make_scope(app, [TERM])
        assert any("migration-v2-v3" in r for r in forget_run.verify_scope(app, scope))
    finally:
        agent.close()


# ---------------------------------------------------------------- ForgetReport.error 否定 verified_clean
def test_hook_error_negates_verified_clean(app, monkeypatch):
    from pam.feeds import feed

    app.ws.write("MEMORY.md", f"# MEMORY\n\n- 关于{TERM}的一行\n- 喜欢咖啡\n")
    _seed_main_obs(app, "o_main", f"提到{TERM}")

    def boom(*a, **k):
        raise RuntimeError("hook failed")

    monkeypatch.setattr(feed, "forget", boom)
    out = app.forget.execute([TERM])
    assert out["deleted"] > 0
    assert out["verified_clean"] is False
    assert out["errors"] and any("RuntimeError" in e for e in out["errors"])
    assert any(r.startswith("error:") for r in out["residue"])


def test_privacy_scope_unavailable_in_hook_negates_verified_clean(app, monkeypatch):
    from pam.feeds import feed

    app.ws.write("MEMORY.md", f"# MEMORY\n\n- 关于{TERM}的一行\n")

    def boom(*a, **k):
        raise PrivacyScopeUnavailable("policy broken")

    monkeypatch.setattr(feed, "forget", boom)
    out = app.forget.execute([TERM])
    assert out["verified_clean"] is False
    assert any("PrivacyScopeUnavailable" in e for e in out["errors"])
    assert any(r.startswith("error:") for r in out["residue"])


def test_agent_db_write_failure_is_reported_and_blocks_clean(app, monkeypatch):
    agent = _with_agent_db(app)
    try:
        _seed_main_obs(app, "o_main", f"主库提到{TERM}")
        _seed_agent_obs(agent, "o_agent", f"外库提到{TERM}的正文")

        def broken():
            raise RuntimeError("agent db read-only")

        monkeypatch.setattr(agent, "write", broken)
        scope = forget_run.make_scope(app, [TERM])
        reports = forget_run.run(app, scope)
        failed = forget_run.failed(reports)
        assert any("RuntimeError" in e for e in failed), failed
        residue = forget_run.verify_scope(app, scope)
        assert "agent_observations" in residue or "agent_observation_bodies" in residue
        # 通过 Forget.execute 走时，报告错误也必须否定 verified_clean
        out = app.forget.execute([TERM])
        assert out["verified_clean"] is False
        assert out["errors"] or any(r.startswith("agent_") for r in out["residue"])
    finally:
        agent.close()


def test_table_write_failure_negates_verified_clean(app, monkeypatch):
    """表写入抛错（通用执行器）：报告 error + 残留，verified_clean 必须是 False。"""
    app.ws.write("MEMORY.md", f"# MEMORY\n\n- 关于{TERM}的一行\n")
    with app.db.write() as c:
        c.execute("INSERT INTO workflow_steps(run_id, step, kind, status, output, started_at)"
                  " VALUES('wf_x','s','llm','succeeded',?,1)", (f"写到{TERM}的步骤输出",))
    monkeypatch.setattr(forget_run, "_exec_content", _boom_content)
    out = app.forget.execute([TERM])
    assert out["verified_clean"] is False
    assert any("RuntimeError" in e for e in out["errors"])
    assert "workflow_steps" in out["residue"]


def _boom_content(d, scope, name, t, rep):
    if name == "workflow_steps":
        raise RuntimeError("write failed")
    # 其它表照常由真实执行器清
    return forget_run._real_exec_content(d, scope, name, t, rep)


forget_run._real_exec_content = forget_run._exec_content


# ---------------------------------------------------------------- W3-T4 review regressions
def test_verify_scope_fails_closed_when_compensation_queue_unreadable(app, monkeypatch):
    def boom(*a, **k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(forget_run, "compensations", boom)
    scope = forget_run.make_scope(app, [TERM])
    residue = forget_run.verify_scope(app, scope, audit_id="aud_unreadable")
    assert "compensation" in residue
    assert any("compensation:unreadable" in r for r in residue)
    clean, residues = app.forget._verify({}, [TERM], "aud_unreadable", [])
    assert clean is False and "compensation" in residues


def test_verify_scope_unreadable_workspace_files_are_residue(app, monkeypatch):
    (app.ws.root / "MEMORY.md").write_bytes(b"\xff\xfe\xff")
    scope = forget_run.make_scope(app, [TERM])
    residue = forget_run.verify_scope(app, scope)
    assert any(r.startswith("MEMORY.md") and "unreadable" in r for r in residue)

    # INDEX.md 读失败同样不能静默跳过
    orig_read = app.ws.read

    def broken_read(rel):
        if rel == "memory/people/INDEX.md":
            raise PermissionError("denied")
        return orig_read(rel)

    monkeypatch.setattr(app.ws, "read", broken_read)
    residue = forget_run.verify_scope(app, forget_run.make_scope(app, [TERM]))
    assert "memory/people/INDEX.md:unreadable" in residue


def test_drop_upgrade_copies_runs_for_file_only_deletion(app):
    backups = app.cfg.data_dir / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    pre = backups / SNAP_FILE
    pre.write_bytes(b"old db")
    mig = backups / "migration-v2-v3-20250101-000002"
    mig.mkdir()
    (mig / "pam.db").write_bytes(b"old db")
    app.ws.write("MEMORY.md", f"# MEMORY\n\n- 关于{TERM}的一行\n- 喜欢咖啡\n")
    out = app.forget.execute([TERM])
    assert out["deleted"] > 0 and out["verified_clean"] is True, out
    assert not pre.exists() and not mig.exists()


def test_drop_upgrade_copies_runs_for_scope_result_claim_deletion(app):
    backups = app.cfg.data_dir / "backups"
    backups.mkdir(parents=True, exist_ok=True)
    pre = backups / SNAP_FILE
    pre.write_bytes(b"old db")
    mig = backups / "migration-v2-v3-20250101-000003"
    mig.mkdir()
    (mig / "pam.db").write_bytes(b"old db")
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at)"
                  " VALUES('clm_review','fact',?,'x','','kept','r',1)", (f"用户提到{TERM}",))
    scope = forget_run.make_scope(app, [TERM])
    reports = forget_run.run(app, scope)
    assert not forget_run.failed(reports)
    assert not pre.exists() and not mig.exists()


def test_verify_scope_memory_fts_covers_terms_texts_and_projection_columns(app):
    with app.db.write() as c:
        c.execute("INSERT INTO memory_fts(ref, kind, text, topic, bigrams) VALUES('item:t','item','干净',?,'')",
                  (f"关于{TERM}的主题",))
    assert "memory_fts" in forget_run.verify_scope(app, forget_run.make_scope(app, [TERM]))

    with app.db.write() as c:
        c.execute("DELETE FROM memory_fts")
        c.execute("INSERT INTO memory_fts(ref, kind, text, topic, bigrams) VALUES('item:tx','item','干净',?,'')",
                  (f"他说过{TERM}的事情",))
    assert "memory_fts" in forget_run.verify_scope(app, forget_run.make_scope(app, (), texts=(f"他说过{TERM}的事情",)))

    with app.db.write() as c:
        c.execute("DELETE FROM memory_fts")
        c.execute("INSERT INTO memory_fts(ref, kind, text, topic, bigrams) VALUES('item:b','item','干净','干净',?)", (TERM,))
    assert "memory_fts" in forget_run.verify_scope(app, forget_run.make_scope(app, [TERM]))


def test_replay_scrubs_tombstone_hits_in_topic_and_bigrams(app):
    with app.db.write() as c:
        forget_run.tombstone(c, [TERM], [])
        c.execute("INSERT INTO memory_fts(ref, kind, text, topic, bigrams) VALUES('item:t','item','干净',?,'')",
                  (f"关于{TERM}",))
        c.execute("INSERT INTO memory_fts(ref, kind, text, topic, bigrams) VALUES('item:b','item','干净','干净',?)", (TERM,))
    assert forget_run.replay(app) >= 2
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_fts WHERE ref IN ('item:t','item:b')")["n"] == 0


def test_verify_scope_and_snapshot_check_observations_raw_ref(app):
    t = now()
    with app.db.write() as c:
        c.execute("INSERT INTO observations(id, source, kind, observed_at, entities, raw_ref, content_hash, created_at)"
                  " VALUES(?,?,?,?,?,?,?,?)", ("o_raw", "agent.claude", "agent.transcript", t, "[]",
                                              f"node:/x/{TERM}.jsonl", "h-raw", t))
        c.execute("INSERT INTO observation_bodies(obs_id, text) VALUES(?,?)", ("o_raw", "干净正文"))
    scope = forget_run.make_scope(app, [TERM])
    assert "observations" in forget_run.verify_scope(app, scope)
    bad: list[str] = []
    forget_run._snap_residue(forget_run.Conn(app), scope, {"observations": ["o_raw"]}, bad, forget_run._table_registry(app))
    assert "observations" in bad


def test_sqlite_error_in_hook_is_recorded_and_negates_clean(app, monkeypatch):
    from pam.feeds import feed

    app.ws.write("MEMORY.md", f"# MEMORY\n\n- 关于{TERM}的一行\n")

    def boom(*a, **k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(feed, "forget", boom)
    out = app.forget.execute([TERM])
    assert out["verified_clean"] is False
    assert any("OperationalError" in e for e in out["errors"])


def test_sqlite_error_in_table_executor_is_recorded(app, monkeypatch):
    with app.db.write() as c:
        c.execute("INSERT INTO workflow_steps(run_id, step, kind, status, output, started_at)"
                  " VALUES('wf_sql','s','llm','succeeded',?,1)", (f"写到{TERM}的步骤输出",))

    def boom_content(d, scope, name, t, rep):
        if name == "workflow_steps":
            raise sqlite3.OperationalError("disk full")
        return forget_run._real_exec_content(d, scope, name, t, rep)

    monkeypatch.setattr(forget_run, "_exec_content", boom_content)
    out = app.forget.execute([TERM])
    assert out["verified_clean"] is False
    assert any("OperationalError" in e for e in out["errors"])


def test_agent_sweep_sqlite_error_is_appended_not_raised(app, monkeypatch):
    agent = _with_agent_db(app)
    try:
        _seed_main_obs(app, "o_main", f"主库提到{TERM}")
        _seed_agent_obs(agent, "o_agent", f"外库提到{TERM}的正文")

        def broken_write():
            raise sqlite3.OperationalError("agent db read-only")

        monkeypatch.setattr(agent, "write", broken_write)
        monkeypatch.setattr(forget_run, "_hook", lambda path: (lambda *a, **k: {}))
        reports = forget_run.run(app, forget_run.make_scope(app, [TERM]))
        failed = forget_run.failed(reports)
        assert any("OperationalError" in e for e in failed), failed
        assert any(r.name == "agent_observations" and r.error for r in reports)
    finally:
        agent.close()


def test_tombstone_replay_claims_hook_error_marks_failed(app, monkeypatch):
    from pam.mem import memory_source

    with app.db.write() as c:
        forget_run.tombstone(c, [], ["clm_replay_fail"])

    def boom(*a, **k):
        raise RuntimeError("claims hook failed")

    monkeypatch.setattr(memory_source, "forget", boom)
    out = app.forget.tombstone_replay()
    assert out["replayed"] is False and "claims" in out["failed"]


def test_tombstone_replay_terms_error_marks_failed(app, monkeypatch):
    from pam.feeds import feed

    app.ws.write("MEMORY.md", f"# MEMORY\n\n- 关于{TERM}的一行\n")
    app.forget.execute([TERM])
    app.ws.write("MEMORY.md", f"# MEMORY\n\n- 关于{TERM}的一行\n")

    def boom(*a, **k):
        raise RuntimeError("terms hook failed")

    monkeypatch.setattr(feed, "forget", boom)
    out = app.forget.tombstone_replay()
    assert out["replayed"] is False and "terms" in out["failed"]
