"""W4-T2: agent_ingest.data_revision 单调水位注册与各写入口自增。"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from pam.agent_ingest import aggregate, remote as ingest_remote
from pam.agent_ingest.scanner import DATA_REVISION_KEY, Scanner, bump_data_revision
from pam.agent_ingest.sources import BY_ID
from pam.annual_report.parsers import familiar as familiar_parser
from pam.ingest import Accept
from pam.store import tables
from pam.store.agent_sessions import AGENT_SCHEMA
from pam.store.db import DB

YEAR = 2026
TS = datetime(YEAR, 3, 4, 10, tzinfo=timezone.utc).timestamp()
MODEL = "claude-sonnet-4-5"
DIMS = ["input", "cached_input", "cache_write", "output"]


def _rev(db) -> int:
    try:
        return int(db.kv_get(DATA_REVISION_KEY) or 0)
    except (TypeError, ValueError):
        return 0


def test_data_revision_key_registered_under_u11():
    reg = tables.all_kv().get("agent_ingest.data_revision")
    assert reg is not None
    assert reg.owner == "U11"
    assert reg.module == "agent_ingest"
    assert reg.data == "state"
    assert "annual_report.census" in reg.readers


def test_bump_data_revision_and_remote_watermark_include_revision(tmp_path):
    db = DB(tmp_path / "pam.db")
    try:
        assert _rev(db) == 0
        db.kv_set("agent_ingest.data_revision", "7")
        bump_data_revision(db)
        assert _rev(db) == 8
        wm1 = familiar_parser.remote_watermark(db.path)
        assert "rev=8" in wm1
        bump_data_revision(db)
        wm2 = familiar_parser.remote_watermark(db.path)
        assert "rev=9" in wm2 and wm2 != wm1
    finally:
        db.close()


def test_scanner_commit_diagnose_forget_bump_revision(tmp_path):
    db = DB(tmp_path / "pam.db")
    try:
        scan = Scanner(db, lambda rows, **kwargs: Accept("committed"))
        assert scan._revision_db is db
        src = BY_ID["claude"]
        path = "/tmp/session.jsonl"
        start = _rev(db)
        rc = scan.commit_chunk(src, path, scan.checkpoint(path), [],
                               {"size": 10, "mtime": 100.0, "offset": 10, "state": {"sid": "s"}, "closed": False})
        assert rc.committed
        after_commit = _rev(db)
        assert after_commit > start

        scan._diagnose(path, src, "bad_json", 10, 100.0)
        after_diag = _rev(db)
        assert after_diag > after_commit

        removed = scan.forget("claude")
        assert removed >= 1
        assert _rev(db) > after_diag
        wm = familiar_parser.remote_watermark(db.path)
        assert f"rev={_rev(db)}" in wm
    finally:
        db.close()


def test_aggregate_apply_bumps_revision_and_watermark(tmp_path):
    db = DB(tmp_path / "pam.db")
    try:
        session_key = "a" * 64
        payload = {
            "device_id": "device-a", "year": YEAR, "timezone": "UTC",
            "parser_version": "parser-1", "generation": "gen-1", "complete": True,
            "coverage": {"status": "complete", "sources": ["claude"]},
            "sessions": [{
                "session_key": session_key, "source": "claude",
                "started_at": TS, "ended_at": TS + 60, "human": True, "turns": 1,
                "model": MODEL,
                "slices": [{
                    "replay_key": "r1", "model": MODEL, "service_tier": "standard",
                    "long_context": False,
                    "usage": {"input": 10, "cached_input": 20, "cache_write": 0, "output": 30, "reasoning": 0},
                    "evidence": {"reported": DIMS, "derived": [], "conflicts": []},
                }],
            }],
        }
        before = _rev(db)
        result = aggregate.apply(db, payload, expected_device=None)
        assert result["complete"] is True
        assert _rev(db) > before
        assert aggregate.watermark(db, year=YEAR)
        wm = familiar_parser.remote_watermark(db.path)
        assert "agg" not in wm  # remote_watermark 只管 familiar 远端 + revision
        assert f"rev={_rev(db)}" in wm
    finally:
        db.close()


def test_remote_forget_cleared_deletion_bumps_revision(tmp_path):
    db = DB(tmp_path / "pam.db")
    try:
        db.ensure(AGENT_SCHEMA)
        # 建 agent_ingest_files 行（同一 pam.db 也够 remote 删除路径使用）
        with db.write() as c:
            c.execute(
                "INSERT INTO agent_ingest_files(path,source_id,agent,size,mtime,offset,state,closed,observations,error,seen_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                ("node:mac:/h/a.jsonl", "claude", "claude", 1, 1.0, 1, "{}", 1, 1, None, 1.0, 1.0))
        before = _rev(db)
        rem = object.__new__(ingest_remote.Remote)
        rem.db = db
        rem.agent_db = db
        rem.app = SimpleNamespace(ingest=SimpleNamespace(get_source=lambda source: {"cursor": None}))
        rem.forget_cleared()
        assert db.one("SELECT 1 AS x FROM agent_ingest_files WHERE path=?",
                      ("node:mac:/h/a.jsonl",)) is None
        assert _rev(db) > before
    finally:
        db.close()


def test_ingest_accept_purge_and_reset_bump_revision(app):
    db = app.db
    before = _rev(db)
    app.ingest.register_source("app.note", platform="core", origin_kind="file")
    app.ingest.put_observations("app.note", [{"kind": "note", "text": "W4 revision probe"}])
    after_put = _rev(db)
    assert after_put > before

    rows = db.all("SELECT id FROM observations WHERE source='app.note' ORDER BY rowid DESC LIMIT 1")
    assert rows
    with db.write() as c:
        c.execute("UPDATE observations SET ttl_until=?, summarized_at=? WHERE id=?", (1.0, 1.0, rows[0]["id"]))
    app.ingest.purge_expired(at=10.0)
    after_purge = _rev(db)
    assert after_purge > after_put

    app.ingest.reset_imports()
    assert _rev(db) > after_purge
