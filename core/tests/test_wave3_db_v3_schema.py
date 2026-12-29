# W3-T1：pam.db v2 -> v3 schema、session_seq / sessions 序号列 / compactions 边界列、
# memory_fts 五列重建且保留原有非 item 行、成对备份（manifest sha256 + quick_check + counts）、
# 失败 fail-closed 与回滚、user_version=0/1/2 升级。
from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from pam.store import agent_sessions as AS
from pam.store.db import DB, PreUpgradeBackupError, SCHEMA_VERSION


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _tables(path: Path) -> set[str]:
    c = sqlite3.connect(path)
    try:
        return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        c.close()


def _cols(path: Path, table: str) -> set[str]:
    c = sqlite3.connect(path)
    try:
        return {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
    finally:
        c.close()


def _version(path: Path) -> int:
    c = sqlite3.connect(path)
    try:
        return int(c.execute("PRAGMA user_version").fetchone()[0])
    finally:
        c.close()


def build_v2_pam(data_dir: Path, *, with_agent: bool = True, with_hybrid: bool = True) -> Path:
    """在当前 schema 上降级构造一份 v2 pam.db（含 agent_ingest_files、旧 3 列 memory_fts、memory_vectors 与边界数据）。"""
    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    path = data_dir / "pam.db"
    DB(path).close()
    # 这个夹具模拟拆库前的 v2：没有 agent_sessions.db（新建 pam.db 会顺手建好空外库，这里删掉）
    for p in (data_dir / "agent_sessions.db", data_dir / "agent_sessions.db-wal", data_dir / "agent_sessions.db-shm"):
        p.unlink(missing_ok=True)
    c = sqlite3.connect(path)
    try:
        c.executescript("""
        DROP INDEX IF EXISTS ix_messages_session_seq;
        DROP INDEX IF EXISTS ix_messages_active_seq;
        ALTER TABLE messages DROP COLUMN session_seq;
        ALTER TABLE sessions DROP COLUMN next_message_seq;
        ALTER TABLE sessions DROP COLUMN settled_turn_seq;
        ALTER TABLE compactions DROP COLUMN first_seq;
        ALTER TABLE compactions DROP COLUMN last_seq;
        DROP TABLE IF EXISTS memory_fts;
        CREATE VIRTUAL TABLE memory_fts USING fts5(ref, kind, text, tokenize='trigram');
        DROP TABLE IF EXISTS memory_vectors;
        CREATE TABLE memory_vectors(ref TEXT PRIMARY KEY, model TEXT, dim INTEGER, hash TEXT, vec BLOB, updated_at REAL);
        DROP TABLE IF EXISTS agent_ingest_files;
        CREATE TABLE agent_ingest_files (
          path TEXT PRIMARY KEY, source_id TEXT NOT NULL, agent TEXT NOT NULL, size INTEGER NOT NULL DEFAULT 0, mtime REAL NOT NULL DEFAULT 0,
          offset INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT '{}', closed INTEGER NOT NULL DEFAULT 0, observations INTEGER NOT NULL DEFAULT 0,
          error TEXT, seen_at REAL NOT NULL, updated_at REAL NOT NULL);
        CREATE INDEX ix_agent_ingest_files_src ON agent_ingest_files(source_id, mtime);
        """)
        if not with_hybrid:
            c.executescript("DROP TABLE IF EXISTS hybrid_inputs; DROP TABLE IF EXISTS turns;")
        # sessions
        c.executemany("INSERT INTO sessions(session_id,kind,title,created_at,updated_at) VALUES(?,?,?,?,?)",
                      [("s1", "chat", "会话一", 1.0, 1.0), ("s2", "chat", "会话二", 2.0, 2.0), ("s3", "chat", "空会话", 3.0, 3.0)])
        # messages: s1 三条同 created_at（靠 rowid 定序）；s2 一条；s3 无
        c.executemany("INSERT INTO messages(message_id,session_id,role,content,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                      [("m1", "s1", "user", "甲", 100.0, 100.0),
                       ("m2", "s1", "assistant", "乙", 100.0, 100.0),
                       ("m3", "s1", "user", "丙", 100.0, 100.0),
                       ("m4", "s2", "user", "丁", 50.0, 50.0)])
        # compactions: c1 可解析，c2 的 last 悬空
        c.executemany("INSERT INTO compactions(compaction_id,session_id,first_message_id,last_message_id,replaced,summary_message_id,summary_text,flushed,model,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      [("c1", "s1", "m1", "m3", 3, "m2", "摘要", 0, "m", 10.0),
                       ("c2", "s1", "m1", "missing", 2, "m2", "摘要二", 0, "m", 11.0)])
        # observations：2 条非 agent + 3 条 agent（其中一条没有正文，一条 raw_ref NULL）
        c.executemany("INSERT INTO observations(id,source,kind,observed_at,entities,raw_ref,device_id,content_hash,created_at,ttl_until,summarized_at,event_class,event) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      [("o_n1", "mac.fs", "file.meta", 1000.0, "[]", "raw:mac.fs/a", "mac-me", "h_n1", 2000.0, None, None, None, None),
                       ("o_n2", "android.sms", "sms", 1001.0, '[{"type":"person","value":"李明"}]', "raw:android.sms/b", "phone1", "h_n2", 2001.0, 3000.0, 2500.0, "message", '{"cls":"sms"}'),
                       ("o_a1", "agent.claude_code", "agent.transcript", 1100.0, '[{"type":"privacy_session","sid":"sid1"}]', "file:///x#0", "", "h_a1", 2100.0, 2600.0, 2550.0, "agent", '{"n":1}'),
                       ("o_a2", "agent.dsh", "agent.intent", 1200.0, "[]", None, "node1", "h_a2", 2200.0, None, None, None, None),
                       ("o_a3", "agent.claude_code", "agent.project", 1300.0, "[]", "file:///x#1", "", "h_a3", 2300.0, None, None, None, None)])
        c.executemany("INSERT INTO observation_bodies(obs_id,text) VALUES(?,?)",
                      [("o_n1", "非 agent 正文 1"), ("o_n2", "非 agent 正文 2"),
                       ("o_a1", "agent 正文 1"), ("o_a2", "agent 正文 2")])
        c.executemany("INSERT INTO ingest_sources(source,platform,origin,state,permission,read_enabled,sync_enabled,cursor,last_synced_at,items_count,error,created_at,updated_at,deleted_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      [("mac.fs", "macos", "file:mac.fs", "idle", "granted", 1, 1, '{"offset":5}', 2000.0, 2, None, 1.0, 2.0, None),
                       ("agent.claude_code", "core", "agent_runtime:agent.claude_code", "idle", "not_required", 1, 1, '{"offset":10}', 2001.0, 2, None, 1.0, 2.0, None),
                       ("agent.dsh", "core", "agent_runtime:agent.dsh", "error", "not_required", 0, 1, '{"offset":20}', 2002.0, 1, "err", 1.0, 2.0, 123.0)])
        if with_agent:
            c.executemany("INSERT INTO agent_ingest_files(path,source_id,agent,size,mtime,offset,state,closed,observations,error,seen_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                          [("node:node1:/home/a.jsonl", "claude", "claude_code", 999, 123.5, 888,
                            json.dumps({"sid": "sid1", "cwd": "/work/a", "turns": 3, "files": ["/work/a/x.py"], "last_ts": 1200.0}), 1, 3, None, 11.0, 12.0),
                           ("/tmp/b.jsonl", "dsh", "dsh", 12, 33.0, 10, json.dumps({"sid": "s2", "cwd": "/b"}), 0, 1, "warn", 13.0, 14.0)])
        # memory_items 边界：一行 source_ref/observed_at/kind 为 NULL + 重复 created_at
        c.executemany("INSERT INTO memory_items(item_id,text,source,created_at,consolidated,source_ref,observed_at,kind,consolidation_state) VALUES(?,?,?,?,?,?,?,?,?)",
                      [("mem_alignment", "对齐条目", "system", 1.0, 1, None, None, None, "extracted"),
                       ("mem_dup1", "重复时间 1", "agent_runtime:agent.codex", 500.0, 1, "obs:o_a1", 1100.0, "agent.intent", "extracted"),
                       ("mem_dup2", "重复时间 2", "agent_runtime:agent.codex", 500.0, 1, "obs:o_a2", 1200.0, "agent.intent", "extracted")])
        # 旧 memory_fts 含 claim/diary/person/group 等非 item 行
        c.executemany("INSERT INTO memory_fts(ref,kind,text) VALUES(?,?,?)",
                      [("clm_1", "claim", "他喜欢咖啡"), ("clm_2", "claim", "周五开会"),
                       ("diary_1", "diary", "今天散步"), ("person_1", "person", "李明"),
                       ("group_1", "group", "球友群"), ("mem_old", "item", "已整理条目")])
        c.execute("INSERT INTO memory_vectors(ref,model,dim,hash,vec,updated_at) VALUES('clm_1','m',4,'h',x'00',1)")
        c.execute("INSERT INTO kv(key,value) VALUES('core.epoch','ep_old')")
        c.commit()
        c.execute("PRAGMA user_version=2")
    finally:
        c.close()
    return path


def test_schema_version_is_3_and_v3_columns_and_indexes(tmp_path):
    path = tmp_path / "pam.db"
    db = DB(path)
    try:
        assert SCHEMA_VERSION == 3
        assert db.one("PRAGMA user_version")["user_version"] == 3
        assert "session_seq" in _cols(path, "messages")
        assert {"next_message_seq", "settled_turn_seq"} <= _cols(path, "sessions")
        assert {"first_seq", "last_seq"} <= _cols(path, "compactions")
        fts = [(r[1], r[2]) for r in sqlite3.connect(path).execute("PRAGMA table_info(memory_fts)")]
        assert fts == [("ref", ""), ("kind", ""), ("text", ""), ("topic", ""), ("bigrams", "")]
        idx = {r[0] for r in sqlite3.connect(path).execute("SELECT name FROM sqlite_master WHERE type='index'")}
        assert {"ix_messages_session_seq", "ix_messages_active_seq"} <= idx
        sql = sqlite3.connect(path).execute("SELECT sql FROM sqlite_master WHERE name='memory_fts'").fetchone()[0]
        assert "trigram" in sql and "topic" in sql and "bigrams" in sql
    finally:
        db.close()


def test_migration_v2_to_v3_lossless_split_and_fts_preserve(tmp_path):
    pam = build_v2_pam(tmp_path)
    before_counts, before_digests = (lambda c: AS._source_counts_and_digests(c))(sqlite3.connect(pam))
    old_fts = sqlite3.connect(pam).execute("SELECT ref,kind,text FROM memory_fts ORDER BY rowid").fetchall()
    agent = tmp_path / "agent_sessions.db"
    assert not agent.exists()
    db = DB(pam)
    try:
        assert db.one("PRAGMA user_version")["user_version"] == 3
        assert agent.is_file() and _version(agent) == 1
        adb = AS.AgentSessionsDB(agent)
        try:
            assert adb.one("PRAGMA user_version")["user_version"] == 1
            assert set(AS.AGENT_TABLE_NAMES) <= {r["name"] for r in adb.all("SELECT name FROM sqlite_master WHERE type='table'")}
            got_counts, got_digests = AS._agent_file_counts_and_digests(agent)
            for t in AS.AGENT_TABLE_NAMES:
                assert got_counts[t] == before_counts[t]
                assert got_digests[t] == before_digests[t]
            assert {r["id"] for r in adb.all("SELECT id FROM agent_observations")} == {"o_a1", "o_a2", "o_a3"}
            assert {r["obs_id"] for r in adb.all("SELECT obs_id FROM agent_observation_bodies")} == {"o_a1", "o_a2"}
            assert {r["source"] for r in adb.all("SELECT source FROM agent_ingest_sources")} == {"agent.claude_code", "agent.dsh"}
            assert adb.one("SELECT state, offset, error FROM agent_ingest_files WHERE path='node:node1:/home/a.jsonl'")["offset"] == 888
            assert adb.one("SELECT state FROM agent_ingest_files WHERE path='/tmp/b.jsonl'")["state"] == json.dumps({"sid": "s2", "cwd": "/b"})
        finally:
            adb.close()
        # pam.db 只剩非 agent 行、agent_ingest_files 已删、memory_vectors 已删
        assert "agent_ingest_files" not in _tables(pam)
        assert "memory_vectors" not in _tables(pam)
        assert {r["id"] for r in db.all("SELECT id FROM observations")} == {"o_n1", "o_n2"}
        assert {r["obs_id"] for r in db.all("SELECT obs_id FROM observation_bodies")} == {"o_n1", "o_n2"}
        assert {r["source"] for r in db.all("SELECT source FROM ingest_sources")} == {"mac.fs"}
        # 旧 memory_fts 行（含非 item）全部保留，新列存在
        new_fts = db.all("SELECT ref,kind,text,topic,bigrams FROM memory_fts ORDER BY rowid")
        assert [(r["ref"], r["kind"], r["text"]) for r in new_fts] == [r[0:3] for r in old_fts]
        assert all(r["topic"] == "" and r["bigrams"] == "" for r in new_fts)
        # memory_items 边界行保留
        assert db.one("SELECT source_ref, observed_at, kind FROM memory_items WHERE item_id='mem_alignment'") == {"source_ref": None, "observed_at": None, "kind": None}
    finally:
        db.close()


def test_migration_backfills_session_seq_ties_and_compaction_bounds(tmp_path):
    pam = build_v2_pam(tmp_path)
    db = DB(pam)
    try:
        rows = {r["message_id"]: r["session_seq"] for r in db.all("SELECT message_id, session_seq FROM messages")}
        assert rows == {"m1": 1, "m2": 2, "m3": 3, "m4": 1}
        ses = {r["session_id"]: (r["next_message_seq"], r["settled_turn_seq"]) for r in db.all("SELECT session_id, next_message_seq, settled_turn_seq FROM sessions")}
        assert ses == {"s1": (4, 3), "s2": (2, 1), "s3": (1, 0)}
        cmps = {r["compaction_id"]: (r["first_seq"], r["last_seq"]) for r in db.all("SELECT compaction_id, first_seq, last_seq FROM compactions")}
        assert cmps["c1"] == (1, 3)
        assert cmps["c2"][0] == 1 and cmps["c2"][1] is None  # 悬空引用保持 NULL，不失败
    finally:
        db.close()


def test_migration_bulk_session_seq_matches_window_with_update_trigger(tmp_path):
    pam = build_v2_pam(tmp_path)
    c = sqlite3.connect(pam)
    c.row_factory = sqlite3.Row
    try:
        c.executemany("INSERT INTO sessions(session_id,kind,created_at,updated_at) VALUES(?,'chat',0,0)",
                      [(f"bulk{i}",) for i in range(64)])
        # 交错会话、乱序和同时间、已压缩消息、无父会话的消息、稀疏 rowid。
        c.executemany("INSERT INTO messages(rowid,message_id,session_id,role,created_at,compacted) "
                      "VALUES(?,?,?,'user',?,?)",
                      ((10 + i * 3, f"b{i}", f"bulk{i % 65}", (i * 7) % 19, i % 2) for i in range(12000)))
        expected = dict(c.execute("SELECT rowid, ROW_NUMBER() OVER "
                                  "(PARTITION BY session_id ORDER BY created_at, rowid) FROM messages"))
        # 还原旧库 AFTER UPDATE 触发器对执行计划的影响，同时统计重复写入。
        c.execute("CREATE TEMP TABLE writes(rid INTEGER)")
        c.execute("CREATE TEMP TRIGGER capture AFTER UPDATE ON messages BEGIN INSERT INTO writes VALUES(NEW.rowid); END")
        c.commit()
        c.execute("BEGIN IMMEDIATE")
        steps = 0

        def count_steps():
            nonlocal steps
            steps += 1
            return steps > 2000  # 超过 2000 万条虚拟机指令即中断，避免退回逐行扫描全库排名

        c.set_progress_handler(count_steps, 10000)
        AS._apply_v3_schema(c)
        c.set_progress_handler(None, 0)
        assert dict(c.execute("SELECT rowid, session_seq FROM messages")) == expected
        assert c.execute("SELECT count(*) FROM writes").fetchone()[0] == len(expected)
        AS._apply_v3_schema(c)
        assert c.execute("SELECT count(*) FROM writes").fetchone()[0] == len(expected)
        assert c.in_transaction
        c.rollback()
        assert _version(pam) == 2 and "session_seq" not in _cols(pam, "messages")
    finally:
        c.close()


def test_migration_paired_backup_manifest_verified(tmp_path):
    pam = build_v2_pam(tmp_path)
    DB(pam).close()
    backups = tmp_path / "backups"
    pairs = sorted(backups.glob("migration-v2-v3-*"))
    assert len(pairs) == 1
    pair = pairs[0]
    assert (pair / "pam.db").is_file()
    assert (pair / "agent_sessions.db.absent").is_file()
    assert (tmp_path / "agent_sessions.db").is_file()  # 迁移后的现役外库
    m = json.loads((pair / "manifest.json").read_text(encoding="utf-8"))
    assert m["from_version"] == 2 and m["to_version"] == 3 and m["agent_schema_version"] == 1
    assert isinstance(m["created_at"], int) and m["counts"]["agent_observations"] == 3
    assert m["counts"]["agent_observation_bodies"] == 2 and m["counts"]["agent_ingest_files"] == 2
    assert m["counts"]["agent_ingest_sources"] == 2 and m["counts"]["observations"] == 3
    for name in ("pam.db", "agent_sessions.db.absent"):
        info = m["files"][name]
        assert info["size"] == (pair / name).stat().st_size
        assert info["sha256"] == _sha(pair / name)
        assert info["quick_check"] in ("ok", "absent")
    assert AS.verify_pair(tmp_path) is True
    # 备份里的 pam.db 还是 v2，数据完整
    assert _version(pair / "pam.db") == 2
    assert _version(tmp_path / "pam.db") == 3
    # 再开一次幂等，不新增备份目录
    assert AS.migrate(tmp_path)["skipped"] is True
    assert len(list(backups.glob("migration-v2-v3-*"))) == 1


def test_migration_fails_closed_when_backup_space_or_write_fails(tmp_path, monkeypatch):
    import pam.store.agent_sessions as asm

    pam = build_v2_pam(tmp_path)
    from collections import namedtuple
    du = namedtuple("du", "total used free")
    monkeypatch.setattr(asm.shutil, "disk_usage", lambda _: du(1, 1, 0))
    with pytest.raises(PreUpgradeBackupError, match="磁盘只剩"):
        DB(pam)
    assert _version(pam) == 2 and "agent_ingest_files" in _tables(pam)
    assert not (tmp_path / "agent_sessions.db").exists()
    assert not (tmp_path / "agent_sessions.migration.json").exists()
    assert not list((tmp_path / "backups").glob("migration-v2-v3-*"))
    monkeypatch.undo()

    real_backup = asm._sqlite_backup

    def boom(src, dst):
        if Path(dst).name.startswith("pam.db"):
            raise OSError(28, "No space left on device")
        return real_backup(src, dst)

    monkeypatch.setattr(asm, "_sqlite_backup", boom)
    with pytest.raises(PreUpgradeBackupError):
        DB(pam)
    assert _version(pam) == 2 and not (tmp_path / "agent_sessions.db").exists()
    assert not list((tmp_path / "backups").glob("migration-v2-v3-*"))


def test_migration_atomically_rolls_back_on_mid_migration_failure(tmp_path, monkeypatch):
    import pam.store.agent_sessions as asm

    pam = build_v2_pam(tmp_path)
    before = sqlite3.connect(pam).execute("SELECT count(*) FROM observations").fetchone()[0]
    real = asm._apply_v3_schema

    def boom(c):
        real(c)
        raise RuntimeError("injected mid-migration failure")

    monkeypatch.setattr(asm, "_apply_v3_schema", boom)
    with pytest.raises(RuntimeError, match="injected"):
        DB(pam)
    # 原库原样恢复（v2），外库不留下半截，journal 清理
    assert _version(pam) == 2
    assert "agent_ingest_files" in _tables(pam)
    assert sqlite3.connect(pam).execute("SELECT count(*) FROM observations").fetchone()[0] == before
    assert not (tmp_path / "agent_sessions.db").exists()
    assert not (tmp_path / "agent_sessions.db.migrating").exists()
    assert not (tmp_path / "agent_sessions.migration.json").exists()
    monkeypatch.undo()
    DB(pam).close()  # 修好后照常升级
    assert _version(pam) == 3 and (tmp_path / "agent_sessions.db").is_file()


@pytest.mark.parametrize("legacy_version", [0, 1])
def test_legacy_v0_v1_upgrade_cleanly(tmp_path, legacy_version):
    pam = build_v2_pam(tmp_path)
    c = sqlite3.connect(pam)
    try:
        if legacy_version == 1:
            # 模拟 v1 热表带 text、没有冷表
            c.execute("ALTER TABLE observations ADD COLUMN text TEXT")
            c.execute("UPDATE observations SET text='旧热表正文-'||id")
            c.execute("DROP TABLE observation_bodies")
        c.commit()
        c.execute(f"PRAGMA user_version={legacy_version}")
    finally:
        c.close()
    db = DB(pam)
    try:
        assert db.one("PRAGMA user_version")["user_version"] == 3
        # 旧库兼容 pre-upgrade-v<found>-*.db + 成对备份都在
        assert list((tmp_path / "backups").glob(f"pre-upgrade-v{legacy_version}-*.db"))
        assert list((tmp_path / "backups").glob("migration-v2-v3-*"))
        adb = AS.AgentSessionsDB(tmp_path / "agent_sessions.db")
        try:
            assert adb.one("SELECT count(*) AS n FROM agent_observations")["n"] == 3
            if legacy_version == 1:
                assert adb.one("SELECT text FROM agent_observation_bodies WHERE obs_id='o_a1'")["text"] == "旧热表正文-o_a1"
        finally:
            adb.close()
        # 非 agent 正文也搬进冷表
        assert db.one("SELECT text FROM observation_bodies WHERE obs_id='o_n1'")["text"] == (("旧热表正文-o_n1") if legacy_version == 1 else "非 agent 正文 1")
    finally:
        db.close()


def test_world_like_v0_missing_agent_table_upgrades_cleanly(tmp_path):
    """world_base 那种 v0 快照：user_version=0、没有 agent_ingest_files / hybrid_inputs / turns。"""
    pam = build_v2_pam(tmp_path, with_hybrid=False)
    c = sqlite3.connect(pam)
    try:
        c.execute("DROP TABLE agent_ingest_files")
        c.execute("PRAGMA user_version=0")
    finally:
        c.close()
    db = DB(pam)
    try:
        assert db.one("PRAGMA user_version")["user_version"] == 3
        assert "turns" in _tables(pam)
        adb = AS.AgentSessionsDB(tmp_path / "agent_sessions.db")
        try:
            assert adb.one("SELECT count(*) AS n FROM agent_observations")["n"] == 3
        finally:
            adb.close()
        assert {r["id"] for r in db.all("SELECT id FROM observations")} == {"o_n1", "o_n2"}
    finally:
        db.close()


def test_drop_upgrade_copies_removes_pre_and_pair_trees(tmp_path):
    pam = build_v2_pam(tmp_path)
    DB(pam).close()
    assert list((tmp_path / "backups").glob("migration-v2-v3-*"))
    db = DB(pam)
    try:
        n = db.drop_upgrade_copies()
        assert n >= 1
        assert not list((tmp_path / "backups").glob("migration-v2-v3-*"))
        assert not list((tmp_path / "backups").glob("pre-upgrade-*"))
    finally:
        db.close()


def test_v3_reopen_missing_agent_fails_closed_and_restores_pair(tmp_path):
    """v3 重开时缺 agent_sessions.db：无在途迁移日志时必须 fail closed 且保留较新的 v3 主库（绝不自动拿旧快照覆盖新增聊天）；
    仅在存在未完成迁移日志时自动回滚成对快照并从 v2 无损重迁。"""
    pam = build_v2_pam(tmp_path)
    DB(pam).close()
    agent = tmp_path / "agent_sessions.db"
    assert agent.is_file() and _version(pam) == 3
    for p in (agent, Path(str(agent) + "-wal"), Path(str(agent) + "-shm")):
        p.unlink(missing_ok=True)
    # 无在途迁移日志：fail closed，保留健康 v3 主库，不自动用旧快照销毁当前代（P0-02）
    with pytest.raises(AS.AgentMigrationError):
        DB(pam)
    assert _version(pam) == 3 and not agent.exists()
    # 模拟迁移尚未完成时留下的迁移日志：此时允许自动恢复成对迁移前快照并从 v2 无损重迁
    snap = next((tmp_path / "backups").glob("migration-v2-v3-*"))
    (tmp_path / "agent_sessions.migration.json").write_text(
        json.dumps({"phase": "switching", "snapshot": snap.name}), encoding="utf-8"
    )
    with pytest.raises(AS.AgentMigrationError):
        DB(pam)
    assert _version(pam) == 2 and not agent.exists()
    assert not (tmp_path / "agent_sessions.migration.json").exists()
    # 再打开照常做 v2 -> v3，数据完整回来
    db = DB(pam)
    try:
        assert db.one("PRAGMA user_version")["user_version"] == 3
        assert agent.is_file()
        adb = AS.AgentSessionsDB(agent)
        try:
            assert adb.one("SELECT count(*) AS n FROM agent_observations")["n"] == 3
        finally:
            adb.close()
    finally:
        db.close()


def test_v3_missing_agent_without_pair_refuses_empty_db(tmp_path):
    """已 v3 且没有可恢复的成对快照时，DB 重开与 open_agent_db 都必须 fail closed，绝不新建空 agent_sessions.db。"""
    from pam.store import db_salvage

    pam = build_v2_pam(tmp_path)
    DB(pam).close()
    agent = tmp_path / "agent_sessions.db"
    for p in list((tmp_path / "backups").glob("migration-v2-v3-*")) + [agent, Path(str(agent) + "-wal"), Path(str(agent) + "-shm")]:
        if p.is_dir():
            import shutil
            shutil.rmtree(p)
        else:
            p.unlink(missing_ok=True)
    with pytest.raises(AS.AgentMigrationError):
        DB(pam)
    assert _version(pam) == 3 and not agent.exists()
    with pytest.raises(AS.AgentMigrationError):
        db_salvage.open_agent_db(agent)
    assert not agent.exists()


def test_verify_pair_rejects_manifest_counts_mismatch(tmp_path):
    pam = build_v2_pam(tmp_path)
    DB(pam).close()
    [pair] = sorted((tmp_path / "backups").glob("migration-v2-v3-*"))
    m = json.loads((pair / "manifest.json").read_text(encoding="utf-8"))
    m["counts"]["agent_observations"] = int(m["counts"]["agent_observations"]) + 1
    (pair / "manifest.json").write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    assert AS.verify_pair(tmp_path) is False
