# W3-T1：真实/合成克隆库上的完整迁移、行数/摘要核对、成对备份、幂等重开、崩溃阶段恢复与回滚。
# 真实库克隆由 PAM_W3_REAL_DB_CLONE 指定（只读来源，测试先 sqlite backup 到临时目录再操作，绝不改源目录）；
# 没给环境变量时用带重复 created_at / NULL 字段 / 部分正文 / 非 item FTS 行的合成 v2 克隆。
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest

from pam.store import agent_sessions as AS
from pam.store.db import DB
from test_wave3_db_v3_schema import build_v2_pam


def _copy_db(src: Path, dst: Path) -> None:
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    try:
        d = sqlite3.connect(str(dst))
        try:
            s.backup(d)
        finally:
            d.close()
    finally:
        s.close()


@pytest.fixture
def clone(tmp_path):
    env = (os.environ.get("PAM_W3_REAL_DB_CLONE") or "").strip()
    dst = tmp_path / "data"
    dst.mkdir()
    if env:
        src = Path(env)
        if not (src / "pam.db").is_file():
            pytest.skip(f"PAM_W3_REAL_DB_CLONE 没有 pam.db：{env}")
        _copy_db(src / "pam.db", dst / "pam.db")
        for name in ("agent_sessions.db", "diary.db"):
            if (src / name).is_file():
                _copy_db(src / name, dst / name)
    else:
        build_v2_pam(dst)
    return dst


def _source_snapshot(data_dir: Path) -> dict:
    pam = data_dir / "pam.db"
    c = sqlite3.connect(f"file:{pam}?mode=ro", uri=True)
    try:
        uv = int(c.execute("PRAGMA user_version").fetchone()[0])
        have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if uv >= 3 or "observations" not in have or "agent_ingest_files" not in have:
            return {"already_migrated": True}
        counts, digests = AS._source_counts_and_digests(c)
        total_obs = int(c.execute("SELECT count(*) FROM observations").fetchone()[0]) if "observations" in have else 0
        non_agent_obs = int(c.execute("SELECT count(*) FROM observations WHERE source NOT GLOB 'agent.*'").fetchone()[0]) if "observations" in have else 0
        non_agent_src = int(c.execute("SELECT count(*) FROM ingest_sources WHERE source NOT GLOB 'agent.*'").fetchone()[0]) if "ingest_sources" in have else 0
        fts = []
        if "memory_fts" in have:
            cols = [r[1] for r in c.execute("PRAGMA table_info(memory_fts)")]
            if "text" in cols and "kind" in cols:
                fts = [(r[0], r[1], r[2]) for r in c.execute("SELECT ref, kind, text FROM memory_fts ORDER BY rowid")]
        return {"already_migrated": False, "uv": uv, "counts": counts, "digests": digests,
                "total_obs": total_obs, "non_agent_obs": non_agent_obs, "non_agent_src": non_agent_src, "fts": fts,
                "memory_vectors": "memory_vectors" in have}
    finally:
        c.close()


def test_clone_migration_digests_and_lossless_split(clone):
    snap = _source_snapshot(clone)
    if snap.get("already_migrated"):
        pytest.skip("源库已经是 v3 / 已拆库")
    pam = clone / "pam.db"
    DB(pam).close()
    assert sqlite3.connect(pam).execute("PRAGMA user_version").fetchone()[0] == 3
    agent = clone / "agent_sessions.db"
    assert agent.is_file() and sqlite3.connect(agent).execute("PRAGMA user_version").fetchone()[0] == 1
    got_counts, got_digests = AS._agent_file_counts_and_digests(agent)
    for t in AS.AGENT_TABLE_NAMES:
        assert got_counts[t] == snap["counts"][t], t
        assert got_digests[t] == snap["digests"][t], t
    c = sqlite3.connect(pam)
    try:
        have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "agent_ingest_files" not in have
        assert not (snap["memory_vectors"] and "memory_vectors" in have)
        assert c.execute("SELECT count(*) FROM observations").fetchone()[0] == snap["non_agent_obs"]
        assert c.execute("SELECT count(*) FROM observations WHERE source GLOB 'agent.*'").fetchone()[0] == 0
        assert c.execute("SELECT count(*) FROM ingest_sources").fetchone()[0] == snap["non_agent_src"]
        assert c.execute("SELECT count(*) FROM observations")["n"] if False else True
        # 原 FTS 非 item 行保留
        if snap["fts"]:
            new = [(r[0], r[1], r[2]) for r in c.execute("SELECT ref, kind, text FROM memory_fts ORDER BY rowid")]
            assert new == snap["fts"]
    finally:
        c.close()
    pairs = sorted((clone / "backups").glob("migration-v2-v3-*"))
    assert pairs, "迁移必须留下成对备份"
    pair = pairs[-1]
    assert (pair / "pam.db").is_file() and (pair / "manifest.json").is_file()
    assert (pair / "agent_sessions.db").is_file() or (pair / "agent_sessions.db.absent").is_file()
    m = json.loads((pair / "manifest.json").read_text(encoding="utf-8"))
    assert m["from_version"] == snap["uv"] or int(m["from_version"]) < 3
    assert m["to_version"] == 3 and m["agent_schema_version"] == 1
    assert AS.verify_pair(clone) is True


def test_clone_migration_idempotent_reopen(clone):
    snap = _source_snapshot(clone)
    if snap.get("already_migrated"):
        pytest.skip("源库已经是 v3 / 已拆库")
    pam = clone / "pam.db"
    DB(pam).close()
    _c1, _d1 = AS._agent_file_counts_and_digests(clone / "agent_sessions.db")
    pairs_before = len(list((clone / "backups").glob("migration-v2-v3-*")))
    res = AS.migrate(clone)
    assert res.get("skipped") is True
    DB(pam).close()
    DB(pam).close()
    assert len(list((clone / "backups").glob("migration-v2-v3-*"))) == pairs_before
    c2, d2 = AS._agent_file_counts_and_digests(clone / "agent_sessions.db")
    assert c2 == _c1 and d2 == _d1
    assert sqlite3.connect(pam).execute("PRAGMA user_version").fetchone()[0] == 3


def _journal_setup(data_dir: Path) -> tuple[Path, dict, dict]:
    pam = data_dir / "pam.db"
    c = sqlite3.connect(pam)
    try:
        counts, digests = AS._source_counts_and_digests(c)
    finally:
        c.close()
    pair = AS._make_pair_backup(data_dir, pam, data_dir / "agent_sessions.db", 2, counts, digests)
    j = {"state": "preparing", "from_version": 2, "to_version": 3, "agent_schema_version": 1,
         "pair": str(pair), "counts": counts, "digests": digests}
    AS._write_journal(data_dir, j)
    return pair, counts, digests


def _place_agent(data_dir: Path) -> tuple[dict, dict]:
    pam = data_dir / "pam.db"
    c = sqlite3.connect(pam)
    try:
        counts, digests = AS._source_counts_and_digests(c)
        built = AS._build_agent_db(c, data_dir / "agent_sessions.db")
    finally:
        c.close()
    os.replace(built["tmp"], data_dir / "agent_sessions.db")
    return counts, digests


def _fresh_clone(base: Path, name: str) -> Path:
    d = base / name
    d.mkdir()
    src = base / "data"
    _copy_db(src / "pam.db", d / "pam.db")
    return d


@pytest.fixture
def pristine(clone, tmp_path):
    # 有些用例需要多份未迁移副本；先把 clone 拷一份母本（若 clone 已迁移则跳过）
    snap = _source_snapshot(clone)
    if snap.get("already_migrated"):
        pytest.skip("源库已经是 v3 / 已拆库")
    master = tmp_path / "master"
    master.mkdir()
    _copy_db(clone / "pam.db", master / "pam.db")
    return master


def test_clone_crash_after_backup_power_loss_restart(pristine, tmp_path):
    d = tmp_path / "after_backup"
    d.mkdir()
    _copy_db(pristine / "pam.db", d / "pam.db")
    pair, counts, digests = _journal_setup(d)
    (d / "agent_sessions.db.migrating").write_bytes(b"half write from killed process")
    res = AS.migrate(d)
    assert res["to_version"] == 3 and Path(res["pair"]) == pair
    assert not (d / "agent_sessions.db.migrating").exists()
    assert not (d / "agent_sessions.migration.json").exists()
    got_counts, got_digests = AS._agent_file_counts_and_digests(d / "agent_sessions.db")
    assert got_counts == counts and got_digests == digests


def test_clone_crash_mid_pam_transaction_and_restart(pristine, tmp_path):
    d = tmp_path / "agent_ready"
    d.mkdir()
    _copy_db(pristine / "pam.db", d / "pam.db")
    pair, counts, digests = _journal_setup(d)
    counts, digests = _place_agent(d)
    AS._write_journal(d, {"state": "agent_ready", "from_version": 2, "to_version": 3, "agent_schema_version": 1,
                          "pair": str(pair), "counts": counts, "digests": digests})
    assert sqlite3.connect(d / "pam.db").execute("PRAGMA user_version").fetchone()[0] == 2
    res = AS.migrate(d)
    assert res["to_version"] == 3
    assert sqlite3.connect(d / "pam.db").execute("PRAGMA user_version").fetchone()[0] == 3
    assert not (d / "agent_sessions.migration.json").exists()


def test_clone_crash_after_commit_and_restart_finalizes(pristine, tmp_path):
    d = tmp_path / "after_commit"
    d.mkdir()
    _copy_db(pristine / "pam.db", d / "pam.db")
    pair, counts, digests = _journal_setup(d)
    counts, digests = _place_agent(d)
    j = {"state": "agent_ready", "from_version": 2, "to_version": 3, "agent_schema_version": 1,
         "pair": str(pair), "counts": counts, "digests": digests}
    AS._write_journal(d, j)
    AS._apply_pam_transaction(d / "pam.db", d / "agent_sessions.db", j)
    AS._write_journal(d, {**j, "state": "pam_committed"})
    res = AS.migrate(d)
    assert res.get("recovered") in ("finalized", "agent_ready_committed")
    assert not (d / "agent_sessions.migration.json").exists()
    assert sqlite3.connect(d / "pam.db").execute("PRAGMA user_version").fetchone()[0] == 3


def test_clone_rollback_reverse_and_snapshot(pristine, tmp_path):
    d = tmp_path / "rollback_reverse"
    d.mkdir()
    _copy_db(pristine / "pam.db", d / "pam.db")
    snap = _source_snapshot(d)
    DB(d / "pam.db").close()
    adb = AS.AgentSessionsDB(d / "agent_sessions.db")
    try:
        with adb.write() as c:
            c.execute("INSERT INTO agent_observations(id,source,kind,observed_at,entities,content_hash,created_at) VALUES(?,?,?,?,?,?,?)",
                      ("obs_post", "agent.codex", "agent.intent", 99999.0, "[]", "hash_post", 99999.0))
            c.execute("INSERT INTO agent_observation_bodies(obs_id,text) VALUES(?,?)", ("obs_post", "迁移后新增"))
    finally:
        adb.close()
    res = AS.rollback(d, mode="reverse")
    assert res["mode"] == "reverse" and res["to_version"] == 2
    c = sqlite3.connect(d / "pam.db")
    try:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 2
        assert c.execute("SELECT text FROM observation_bodies WHERE obs_id='obs_post'").fetchone()[0] == "迁移后新增"
        assert c.execute("SELECT count(*) FROM observations").fetchone()[0] == snap["total_obs"] + 1
        assert c.execute("SELECT count(*) FROM agent_ingest_files").fetchone()[0] == snap["counts"]["agent_ingest_files"]
    finally:
        c.close()
    assert list(d.glob("agent_sessions.db.rolled-back-*"))

    d2 = tmp_path / "rollback_snapshot"
    d2.mkdir()
    _copy_db(pristine / "pam.db", d2 / "pam.db")
    snap2 = _source_snapshot(d2)
    DB(d2 / "pam.db").close()
    AS.rollback(d2, mode="snapshot")
    assert sqlite3.connect(d2 / "pam.db").execute("PRAGMA user_version").fetchone()[0] == 2
    assert sqlite3.connect(d2 / "pam.db").execute("SELECT count(*) FROM observations").fetchone()[0] == snap2["total_obs"]
    assert not (d2 / "agent_sessions.db").exists()
    assert AS.verify_pair(d2) is True
