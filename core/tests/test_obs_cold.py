# 观察正文冷热分离：v1 -> v2 升级无损搬到冷表（不删观察 / 计数 / raw 原件），失败换回升级前库（docs/design/observation-cold-storage.md）。
import sqlite3

import pytest

from pam.store.db import DB, SCHEMA_VERSION

OLD_OBSERVATIONS = """CREATE TABLE observations (
  id TEXT PRIMARY KEY, source TEXT NOT NULL, kind TEXT NOT NULL, observed_at REAL NOT NULL, text TEXT NOT NULL,
  entities TEXT NOT NULL DEFAULT '[]', raw_ref TEXT, device_id TEXT, content_hash TEXT NOT NULL UNIQUE,
  created_at REAL NOT NULL, ttl_until REAL, summarized_at REAL, event_class TEXT, event TEXT)"""


def make_v1_library(tmp_path):
    """按现行 SCHEMA 建库，再把观察表换回版本 1 的结构并填上各类数据，user_version 记回 1。"""
    path = tmp_path / "pam.db"
    DB(path).close()
    c = sqlite3.connect(path)
    c.executescript(
        "DROP TABLE observation_bodies; DROP TABLE observations;" + OLD_OBSERVATIONS + ";"
        "CREATE TABLE people_seen (name TEXT NOT NULL, kind TEXT NOT NULL, place TEXT NOT NULL DEFAULT '', n INTEGER NOT NULL DEFAULT 0, last_at REAL,"
        " PRIMARY KEY(name, kind, place));"
        "CREATE TABLE media_refs (owner TEXT NOT NULL, ref_id TEXT NOT NULL, sha256 TEXT, PRIMARY KEY(owner, ref_id));"
        "INSERT INTO observations(id, source, kind, observed_at, text, raw_ref, content_hash, created_at)"
        " VALUES('o1','mac.fs','file.meta',1,'旧正文','raw:mac.fs/a.txt','h1',1);"
        "INSERT INTO sessions(session_id, kind, created_at, updated_at) VALUES('s1','chat',1,1);"
        "INSERT INTO messages(message_id, session_id, role, content, created_at) VALUES('m1','s1','user','你好',1);"
        "INSERT INTO memory_items(item_id, text, source, created_at, consolidated, source_ref) VALUES('i1','条目','ingest:mac.fs',1,0,'obs:o1');"
        "INSERT INTO ingest_sources(source, platform, origin, items_count, created_at, updated_at) VALUES('mac.fs','macos','file:mac.fs',7,1,1);"
        "INSERT INTO people_seen(name, kind, n) VALUES('张三','sms',3);"
        "INSERT INTO kv(key, value) VALUES('people_graph.obs_rowid','99');"
        "INSERT INTO media_refs(owner, ref_id) VALUES('device','d1'), ('upload','u1');"
        "PRAGMA user_version=1;")
    c.commit()
    c.close()
    for rel in ("raw/mac.fs/a.txt", "raw/chat.uploads/f1.media.json"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x")
    return path


def count(db: DB, table: str) -> int:
    return db.one(f"SELECT COUNT(*) AS n FROM {table}")["n"]


def test_upgrade_moves_observations_to_cold_losslessly_in_one_open(tmp_path):
    path = make_v1_library(tmp_path)
    db = DB(path)
    try:
        assert db.one("PRAGMA user_version")["user_version"] == SCHEMA_VERSION == 3
        assert count(db, "observations") == 1
        assert "text" not in db.table_columns("observations")
        assert count(db, "observation_bodies") == 1
        assert db.one("SELECT text FROM observation_bodies WHERE obs_id='o1'")["text"] == "旧正文"
        assert (count(db, "sessions"), count(db, "messages"), count(db, "memory_items")) == (1, 1, 1)
        assert db.one("SELECT source_ref FROM memory_items")["source_ref"] == "obs:o1"  # 记忆不动
        assert db.one("SELECT items_count FROM ingest_sources")["items_count"] == 7
        assert count(db, "people_seen") == 1 and db.kv_get("people_graph.obs_rowid") == "99"
        assert sorted(r["owner"] for r in db.all("SELECT owner FROM media_refs")) == ["device", "upload"]
    finally:
        db.close()
    assert (tmp_path / "raw" / "mac.fs" / "a.txt").exists()
    assert (tmp_path / "raw" / "chat.uploads" / "f1.media.json").exists()
    [pre] = list((tmp_path / "backups").glob("pre-upgrade-v1-*.db"))
    with sqlite3.connect(pre) as backup:
        assert backup.execute("PRAGMA user_version").fetchone()[0] == 1
        assert backup.execute("SELECT text FROM observations WHERE id='o1'").fetchone()[0] == "旧正文"


def test_upgrade_failure_in_observations_migration_restores_library(tmp_path, monkeypatch):
    from pam.store import agent_sessions

    path = make_v1_library(tmp_path)

    def boom(c):
        c.execute("CREATE TABLE IF NOT EXISTS observation_bodies (obs_id TEXT PRIMARY KEY, text TEXT NOT NULL)")
        c.execute("INSERT INTO observation_bodies(obs_id, text) VALUES('o1','半截迁移')")  # 补了一半
        raise RuntimeError("升级中途出错")

    monkeypatch.setattr(agent_sessions, "_apply_v3_schema", boom)
    with pytest.raises(RuntimeError, match="升级中途出错"):
        DB(path)
    c = sqlite3.connect(path)
    try:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 1
        assert c.execute("SELECT text FROM observations").fetchall() == [("旧正文",)]
        assert not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='observation_bodies'").fetchone()
        assert c.execute("SELECT items_count FROM ingest_sources WHERE source='mac.fs'").fetchone()[0] == 7
        assert c.execute("SELECT source_ref FROM memory_items WHERE item_id='i1'").fetchone()[0] == "obs:o1"
    finally:
        c.close()
    assert (tmp_path / "raw" / "mac.fs" / "a.txt").exists()
    assert (tmp_path / "raw" / "chat.uploads" / "f1.media.json").exists()
    assert list((tmp_path / "backups").glob("pre-upgrade-v1-*.db"))


def test_second_open_does_not_run_upgrade_again(tmp_path):
    path = make_v1_library(tmp_path)
    DB(path).close()
    db = DB(path)
    with db.write() as c:
        c.execute("INSERT INTO observations(id, source, kind, observed_at, content_hash, created_at) VALUES('o2','mac.fs','k',1,'h2',1)")
        c.execute("INSERT INTO observation_bodies(obs_id, text) VALUES('o2','新正文')")
    db.close()
    (tmp_path / "raw" / "mac.fs").mkdir(parents=True, exist_ok=True)
    (tmp_path / "raw" / "mac.fs" / "b.txt").write_text("新原件")
    db = DB(path)
    try:
        assert count(db, "observations") == 2 and count(db, "observation_bodies") == 2
        assert db.one("SELECT text FROM observation_bodies WHERE obs_id='o1'")["text"] == "旧正文"
        assert db.one("SELECT text FROM observation_bodies WHERE obs_id='o2'")["text"] == "新正文"
    finally:
        db.close()
    assert (tmp_path / "raw" / "mac.fs" / "a.txt").exists()
    assert (tmp_path / "raw" / "mac.fs" / "b.txt").exists()


def test_body_lives_in_cold_table_and_follows_delete(app):
    with app.db.write() as c:
        c.execute("INSERT INTO observations(id, source, kind, observed_at, content_hash, created_at) VALUES('o1','s','k',1,'h1',1)")
        c.execute("INSERT INTO observation_bodies(obs_id, text) VALUES('o1','正文')")
    from pam.ingest import forget
    from pam.mem.forget_run import ForgetScope

    forget(app, ForgetScope(keys={"observations": ("o1",)}))
    assert count(app.db, "observations") == 0 and count(app.db, "observation_bodies") == 0
