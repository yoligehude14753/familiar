# W3-T1：agent_sessions.db 拆库（user_version=1）、journal 崩溃重入、成对回滚、双库 ingest、
# 确定性 item 重试、导出包含外库、坏外库抢救与 drop_upgrade_copies。
from __future__ import annotations

import json
import os
import sqlite3
import zipfile
from pathlib import Path

import pytest

from pam.store import agent_sessions as AS
from pam.store import tables as TB
from pam.store.db import DB
from test_wave3_db_v3_schema import build_v2_pam


def _now_ms() -> int:
    import time
    return int(time.time() * 1000)


def test_agent_db_schema_and_registration(tmp_path):
    p = tmp_path / "agent_sessions.db"
    db = AS.AgentSessionsDB(p)
    try:
        assert db.one("PRAGMA user_version")["user_version"] == 1
        tables = {r["name"] for r in db.all("SELECT name FROM sqlite_master WHERE type='table'")}
        assert set(AS.AGENT_TABLE_NAMES) <= tables
        idx = {r["name"] for r in db.all("SELECT name FROM sqlite_master WHERE type='index'")}
        assert {"ix_agent_observations_source", "ix_agent_session_gate", "ix_agent_ingest_files_progress"} <= idx
        assert AS.AGENT_SCHEMA_VERSION == 1
    finally:
        db.close()
    for name in AS.AGENT_TABLE_NAMES:
        t = TB.all_tables()[name]
        assert t.owner == "U11" and t.created_in == "store.agent_sessions"
    assert "store.agent_sessions" in TB.GENERIC
    file_text = (Path(__file__).resolve().parents[1] / "UNITS.toml").read_text(encoding="utf-8")
    assert '"store.agent_sessions"' in file_text


def _prepare_journal(tmp_path: Path, pam: Path) -> tuple[Path, dict, dict]:
    c = sqlite3.connect(pam)
    try:
        counts, digests = AS._source_counts_and_digests(c)
    finally:
        c.close()
    pair = AS._make_pair_backup(tmp_path, pam, tmp_path / "agent_sessions.db", 2, counts, digests)
    journal = {"state": "preparing", "from_version": 2, "to_version": 3, "agent_schema_version": 1,
               "pair": str(pair), "counts": counts, "digests": digests, "started_at": _now_ms()}
    AS._write_journal(tmp_path, journal)
    return pair, counts, digests


def _build_and_place_agent(tmp_path: Path, pam: Path) -> tuple[dict, dict]:
    c = sqlite3.connect(pam)
    try:
        counts, digests = AS._source_counts_and_digests(c)
        built = AS._build_agent_db(c, tmp_path / "agent_sessions.db")
    finally:
        c.close()
    os.replace(built["tmp"], tmp_path / "agent_sessions.db")
    return counts, digests


def test_journal_recovery_crash_after_backup_and_after_agent_ready(tmp_path):
    pam = build_v2_pam(tmp_path)
    pair, counts, digests = _prepare_journal(tmp_path, pam)
    (tmp_path / "agent_sessions.db.migrating").write_bytes(b"half-built")
    res = AS.migrate(tmp_path)
    assert res["to_version"] == 3 and Path(res["pair"]) == pair
    assert not (tmp_path / "agent_sessions.db.migrating").exists()
    assert not (tmp_path / "agent_sessions.migration.json").exists()
    assert json.loads((pair / "manifest.json").read_text())["counts"]["agent_observations"] == 3
    db = DB(pam)
    try:
        assert db.one("PRAGMA user_version")["user_version"] == 3
    finally:
        db.close()

    # agent_ready + pam 仍 v2：重用已构建外库，幂等应用 pam 事务
    d2 = tmp_path / "agent_ready"
    pam2 = build_v2_pam(d2)
    pair2, c2, dg2 = _prepare_journal(d2, pam2)
    counts2, digests2 = _build_and_place_agent(d2, pam2)
    assert counts2 == c2 and digests2 == dg2
    AS._write_journal(d2, {"state": "agent_ready", "from_version": 2, "to_version": 3, "agent_schema_version": 1,
                           "pair": str(pair2), "counts": counts2, "digests": digests2})
    res2 = AS.migrate(d2)
    assert res2["from_version"] == 2 and res2["to_version"] == 3
    assert not (d2 / "agent_sessions.migration.json").exists()
    assert sqlite3.connect(pam2).execute("PRAGMA user_version").fetchone()[0] == 3


def test_journal_recovery_after_commit_before_journal_and_pam_committed(tmp_path):
    # 1) agent_ready + pam 已提交（崩溃在写 pam_committed 之前）→ 校验后收尾，不重复回填
    d = tmp_path / "committed"
    pam = build_v2_pam(d)
    pair, counts, digests = _prepare_journal(d, pam)
    counts, digests = _build_and_place_agent(d, pam)
    j = {"state": "agent_ready", "from_version": 2, "to_version": 3, "agent_schema_version": 1,
         "pair": str(pair), "counts": counts, "digests": digests}
    AS._write_journal(d, j)
    AS._apply_pam_transaction(pam, d / "agent_sessions.db", j)
    seq_before = sqlite3.connect(pam).execute("SELECT message_id,session_seq FROM messages ORDER BY message_id").fetchall()
    res = AS.migrate(d)
    assert res["recovered"] == "agent_ready_committed"
    assert sqlite3.connect(pam).execute("SELECT message_id,session_seq FROM messages ORDER BY message_id").fetchall() == seq_before
    assert not (d / "agent_sessions.migration.json").exists()

    # 2) pam_committed 正常收尾
    d2 = tmp_path / "pam_committed"
    pam2 = build_v2_pam(d2)
    pair2, counts2, digests2 = _prepare_journal(d2, pam2)
    counts2, digests2 = _build_and_place_agent(d2, pam2)
    j2 = {"state": "agent_ready", "from_version": 2, "to_version": 3, "agent_schema_version": 1,
          "pair": str(pair2), "counts": counts2, "digests": digests2}
    AS._write_journal(d2, j2)
    AS._apply_pam_transaction(pam2, d2 / "agent_sessions.db", j2)
    AS._write_journal(d2, {**j2, "state": "pam_committed"})
    res2 = AS.migrate(d2)
    assert res2["recovered"] == "finalized"
    assert not (d2 / "agent_sessions.migration.json").exists()


def test_journal_verification_failure_restores_pair_and_never_creates_empty_agent(tmp_path):
    pam = build_v2_pam(tmp_path)
    pair, counts, digests = _prepare_journal(tmp_path, pam)
    counts, digests = _build_and_place_agent(tmp_path, pam)
    j = {"state": "agent_ready", "from_version": 2, "to_version": 3, "agent_schema_version": 1,
         "pair": str(pair), "counts": counts, "digests": digests}
    AS._write_journal(tmp_path, j)
    AS._apply_pam_transaction(pam, tmp_path / "agent_sessions.db", j)
    AS._write_journal(tmp_path, {**j, "state": "pam_committed"})
    (tmp_path / "agent_sessions.db").unlink()
    with pytest.raises(AS.AgentMigrationError):
        AS.migrate(tmp_path)
    # 恢复到成对迁移前快照：pam v2，外库仍缺席（绝不造空库）
    assert sqlite3.connect(pam).execute("PRAGMA user_version").fetchone()[0] == 2
    assert "agent_ingest_files" in {r[0] for r in sqlite3.connect(pam).execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert not (tmp_path / "agent_sessions.db").exists()
    assert not (tmp_path / "agent_sessions.migration.json").exists()


def test_rollback_reverse_merges_new_agent_rows_and_snapshot_restores(tmp_path):
    pam = build_v2_pam(tmp_path)
    DB(pam).close()
    # 迁移后在 agent 库新增一条观察、正文、来源与水位
    adb = AS.AgentSessionsDB(tmp_path / "agent_sessions.db")
    try:
        with adb.write() as c:
            c.execute("INSERT INTO agent_observations(id,source,kind,observed_at,entities,content_hash,created_at) VALUES(?,?,?,?,?,?,?)",
                      ("o_new", "agent.codex", "agent.intent", 5000.0, "[]", "h_new", 6000.0))
            c.execute("INSERT INTO agent_observation_bodies(obs_id,text) VALUES(?,?)", ("o_new", "新会话正文"))
            c.execute("INSERT INTO agent_ingest_files(path,source_id,agent,size,mtime,offset,state,closed,observations,seen_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      ("/tmp/new.jsonl", "codex", "codex", 1, 2.0, 3, '{"sid":"new"}', 1, 1, 7.0, 8.0))
    finally:
        adb.close()
    res = AS.rollback(tmp_path, mode="reverse")
    assert res["mode"] == "reverse" and res["to_version"] == 2
    c = sqlite3.connect(pam)
    try:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 2
        obs = {r[0] for r in c.execute("SELECT id FROM observations")}
        assert obs == {"o_n1", "o_n2", "o_a1", "o_a2", "o_a3", "o_new"}
        assert c.execute("SELECT text FROM observation_bodies WHERE obs_id='o_new'").fetchone()[0] == "新会话正文"
        files = {r[0] for r in c.execute("SELECT path FROM agent_ingest_files")}
        assert "/tmp/new.jsonl" in files and "node:node1:/home/a.jsonl" in files
        assert not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_vectors'").fetchone()
        assert c.execute("SELECT count(*) FROM memory_fts WHERE ref='clm_1'").fetchone()[0] == 1
    finally:
        c.close()
    assert list(tmp_path.glob("agent_sessions.db.rolled-back-*"))
    assert not (tmp_path / "agent_sessions.migration.json").exists()

    # snapshot 模式：从成对迁移前快照恢复原始 v2，外库缺席
    d2 = tmp_path / "snap"
    pam2 = build_v2_pam(d2)
    DB(pam2).close()
    AS.rollback(d2, mode="snapshot")
    assert sqlite3.connect(pam2).execute("PRAGMA user_version").fetchone()[0] == 2
    assert {r[0] for r in sqlite3.connect(pam2).execute("SELECT id FROM observations")} == {"o_n1", "o_n2", "o_a1", "o_a2", "o_a3"}
    assert not (d2 / "agent_sessions.db").exists()
    assert AS.verify_pair(d2) is True


def test_agent_db_drop_upgrade_copies_and_corrupt_salvage(tmp_path):
    d = tmp_path / "drop"
    pam = build_v2_pam(d)
    (d / "backups").mkdir(exist_ok=True)
    (d / "backups" / "pre-upgrade-v1-20200101-000000.db").write_bytes(b"x")
    DB(pam).close()
    adb = AS.AgentSessionsDB(d / "agent_sessions.db")
    try:
        n = adb.drop_upgrade_copies()
        assert n >= 2
        assert not list((d / "backups").glob("migration-v2-v3-*"))
        assert not list((d / "backups").glob("pre-upgrade-*"))
    finally:
        adb.close()

    corrupt = tmp_path / "bad" / "agent_sessions.db"
    corrupt.parent.mkdir()
    corrupt.write_bytes(b"\x00" * 64)
    from pam.store import db_salvage
    adb2, rep = db_salvage.open_agent_db(corrupt)
    try:
        assert rep is not None and rep["database"] == "agent_sessions" and rep["file"].startswith("agent_sessions.db.corrupt-")
        assert adb2.one("PRAGMA user_version")["user_version"] == 1
    finally:
        adb2.close()
    assert list(corrupt.parent.glob("agent_sessions.db.corrupt-*"))


def test_ingest_dual_db_writes_reads_pending_and_forget_source(app):
    from pam.store.db import now
    app.modules.set("ingest", True)
    app.modules.set("agent_ingest", True)
    app.ingest.register_source("agent.codex", platform="core", origin_kind="agent_runtime")
    app.ingest.register_source("android.sms", platform="android", origin_kind="device")
    assert app.ingest.put_observations("agent.codex", [{"kind": "agent.intent", "text": "agent 观察", "entities": []}]) == 1
    assert app.ingest.put_observations("android.sms", [{"kind": "sms", "text": "本机短信观察", "entities": []}]) == 1
    assert app.agent_db.one("SELECT count(*) AS n FROM agent_observations WHERE source='agent.codex'")["n"] == 1
    assert app.agent_db.one("SELECT text FROM agent_observation_bodies b JOIN agent_observations o ON o.id=b.obs_id WHERE o.source='agent.codex'")["text"] == "agent 观察"
    assert app.agent_db.one("SELECT count(*) AS n FROM agent_ingest_sources WHERE source='agent.codex'")["n"] == 1
    assert not app.db.one("SELECT 1 AS x FROM observations WHERE source='agent.codex'")
    assert app.db.one("SELECT count(*) AS n FROM observations WHERE source='android.sms'")["n"] == 1
    assert not app.db.one("SELECT 1 AS x FROM ingest_sources WHERE source='agent.codex'")
    assert {s["source"] for s in app.ingest.sources()} >= {"agent.codex", "android.sms"}
    assert app.ingest.pending() == 2 and app.ingest.pending("agent.codex") == 1 and app.ingest.pending("android.sms") == 1

    # 确定性 item id + 崩溃重试：先写 memory_items，再标 summarized；重跑不重复条目
    aobs = app.agent_db.one("SELECT o.*, b.text FROM agent_observations o JOIN agent_observation_bodies b ON b.obs_id=o.id WHERE o.source='agent.codex'")
    spec = [{"text": "整理后的 agent 摘要", "refs": [aobs["id"]]}]
    n1, processed1 = app.ingest._write_items("agent_runtime:agent.codex", [aobs], spec, lambda t: False, source="agent.codex")
    assert (n1, processed1) == (1, 1)
    item = app.db.one("SELECT item_id FROM memory_items")
    assert item and item["item_id"].startswith("mem_")
    assert app.agent_db.one("SELECT summarized_at FROM agent_observations WHERE id=?", (aobs["id"],))["summarized_at"] is not None
    # 模拟崩溃在 memory_items 提交后、agent_observations 标记前：清掉 summarized_at 再重跑
    with app.agent_db.write() as c:
        c.execute("UPDATE agent_observations SET summarized_at=NULL WHERE id=?", (aobs["id"],))
    n2, processed2 = app.ingest._write_items("agent_runtime:agent.codex", [aobs], spec, lambda t: False, source="agent.codex")
    assert (n2, processed2) == (0, 1)
    assert app.db.one("SELECT count(*) AS n FROM memory_items")["n"] == 1
    assert app.db.one("SELECT item_id FROM memory_items")["item_id"] == item["item_id"]
    assert app.agent_db.one("SELECT summarized_at FROM agent_observations WHERE id=?", (aobs["id"],))["summarized_at"] is not None


@pytest.mark.asyncio
async def test_ingest_forget_source_and_purge_and_reset_imports_dual_db(app):
    from pam.store.db import now
    app.modules.set("ingest", True)
    app.modules.set("agent_ingest", True)
    app.ingest.register_source("agent.codex", platform="core", origin_kind="agent_runtime")
    app.ingest.put_observations("agent.codex", [{"kind": "agent.intent", "text": "要忘掉的 agent 观察", "entities": []}])
    # 整源遗忘同时清 agent 观察、正文、agent_ingest_files 状态
    with app.agent_db.write() as c:
        c.execute("INSERT INTO agent_ingest_files(path,source_id,agent,size,mtime,offset,state,closed,observations,seen_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  ("/tmp/x.jsonl", "codex", "codex", 1, 2.0, 3, '{"title":"要忘掉的标题","files":["a"]}', 1, 1, 7.0, 8.0))
    out = await app.ingest.forget_source("agent.codex")
    assert out["observations"] == 1
    assert app.agent_db.one("SELECT count(*) AS n FROM agent_observations WHERE source='agent.codex'")["n"] == 0
    assert app.agent_db.one("SELECT count(*) AS n FROM agent_observation_bodies")["n"] == 0
    st = json.loads(app.agent_db.one("SELECT state FROM agent_ingest_files WHERE agent='codex'")["state"])
    assert st["title"] == "" and st["files"] == [] and st["turns"] == 0
    src = app.agent_db.one("SELECT deleted_at FROM agent_ingest_sources WHERE source='agent.codex'")
    assert src["deleted_at"]

    # TTL 同时清两库
    t = now()
    app.ingest.register_source("agent.dsh", platform="core", origin_kind="agent_runtime")
    app.ingest.register_source("android.sms", platform="android", origin_kind="device")
    app.ingest.put_observations("agent.dsh", [{"kind": "agent.intent", "text": "到期 agent", "entities": []}])
    app.ingest.put_observations("android.sms", [{"kind": "sms", "text": "到期本机", "entities": []}])
    with app.agent_db.write() as c:
        c.execute("UPDATE agent_observations SET summarized_at=?, ttl_until=? WHERE source='agent.dsh'", (t - 100, t - 10))
    with app.db.write() as c:
        c.execute("UPDATE observations SET summarized_at=?, ttl_until=? WHERE source='android.sms'", (t - 100, t - 10))
    purged = app.ingest.purge_expired(at=t)
    assert purged["observations"] == 2
    assert app.agent_db.one("SELECT count(*) AS n FROM agent_observations WHERE source='agent.dsh'")["n"] == 0
    assert app.db.one("SELECT count(*) AS n FROM observations WHERE source='android.sms'")["n"] == 0

    # reset_imports 两库：来源计数清零，agent_ingest_files observations 清零
    app.ingest.reset_imports()
    assert app.agent_db.one("SELECT items_count FROM agent_ingest_sources WHERE source='agent.codex'")["items_count"] == 0
    assert app.agent_db.one("SELECT observations FROM agent_ingest_files WHERE agent='codex'")["observations"] == 0


def test_export_and_validate_include_agent_sessions_and_accept_legacy_package(app, tmp_path):
    from pam.datalife import data_controls as dc
    app.modules.set("ingest", True)
    app.modules.set("agent_ingest", True)
    app.ingest.register_source("agent.codex", platform="core", origin_kind="agent_runtime")
    app.ingest.put_observations("agent.codex", [{"kind": "agent.intent", "text": "导出外库内容", "entities": []}])
    out = tmp_path / "export.zip"
    m = dc.build_archive(app, out)
    assert m["contents"]["agent_sessions"] == "agent_sessions.db" and m["agent_schema"] == 1
    with zipfile.ZipFile(out) as z:
        assert "agent_sessions.db" in z.namelist()
    assert dc.validate(out)["schema"] == 3

    # v3 包缺 agent_sessions.db：校验和恢复都必须拒绝，不能拿空表把本机 agent 数据清掉
    broken = tmp_path / "broken_v3.zip"
    with zipfile.ZipFile(out) as zin, zipfile.ZipFile(broken, "w") as zout:
        for info in zin.infolist():
            if info.filename != "agent_sessions.db":
                zout.writestr(info, zin.read(info))
    with pytest.raises(dc.Unsupported, match="agent_sessions.db"):
        dc.validate(broken)
    before = app.agent_db.one("SELECT COUNT(*) AS n FROM agent_observations")["n"]
    with pytest.raises(dc.Unsupported, match="agent_sessions.db"):
        dc.apply_archive(app, broken, finish=False)
    assert app.agent_db.one("SELECT COUNT(*) AS n FROM agent_observations")["n"] == before == 1

    # 真正拆库前的旧包（schema=2、manifest 不声明外库、pam.db 仍是 v2）：validate 照常接受
    legacy = tmp_path / "legacy.zip"
    with zipfile.ZipFile(out) as zin:
        items = {info.filename: zin.read(info) for info in zin.infolist() if info.filename != "agent_sessions.db"}
    tmpdb = tmp_path / "legacy-pam.db"
    tmpdb.write_bytes(items["pam.db"])
    c = sqlite3.connect(tmpdb)
    try:
        c.execute("PRAGMA user_version=2")
        c.commit()
    finally:
        c.close()
    items["pam.db"] = tmpdb.read_bytes()
    mm = json.loads(items["manifest.json"])
    mm["schema"] = 2
    mm.pop("agent_schema", None)
    contents = mm.get("contents") if isinstance(mm.get("contents"), dict) else {}
    contents.pop("agent_sessions", None)
    mm["contents"] = contents
    items["manifest.json"] = json.dumps(mm, ensure_ascii=False).encode()
    with zipfile.ZipFile(legacy, "w") as zout:
        for name, data in items.items():
            zout.writestr(name, data)
    m2 = dc.validate(legacy)
    assert m2["format"] == "familiar-export"

    bad = tmp_path / "future_agent.zip"
    with zipfile.ZipFile(out) as zin, zipfile.ZipFile(bad, "w") as zout:
        for info in zin.infolist():
            if info.filename == "manifest.json":
                mm = json.loads(zin.read(info))
                mm["agent_schema"] = 2
                zout.writestr(info, json.dumps(mm))
            else:
                zout.writestr(info, zin.read(info))
    with pytest.raises(dc.Unsupported, match="agent_sessions.db"):
        dc.validate(bad)


def test_agent_sessions_write_rollback_clears_after_commit(tmp_path):
    adb = AS.AgentSessionsDB(tmp_path / "agent_sessions.db")
    fired: list[str] = []
    try:
        with pytest.raises(RuntimeError, match="boom"):
            with adb.write() as c:
                adb.after_commit(lambda: fired.append("rolled-back"))
                c.execute("INSERT INTO agent_ingest_sources(source, platform, origin, created_at, updated_at) VALUES('agent.x','core','agent_runtime:agent.x',1,1)")
                raise RuntimeError("boom")
        assert fired == [] and adb._after_commit == []
        assert adb.one("SELECT COUNT(*) AS n FROM agent_ingest_sources")["n"] == 0
        with adb.write() as c:
            adb.after_commit(lambda: fired.append("ok"))
            c.execute("INSERT INTO agent_ingest_sources(source, platform, origin, created_at, updated_at) VALUES('agent.x','core','agent_runtime:agent.x',1,1)")
        assert fired == ["ok"] and adb._after_commit == []
    finally:
        adb.close()


def test_inbox_emit_rows_and_replay_route_agent_observations(app):
    app.modules.set("ingest", True)
    app.modules.set("agent_ingest", True)
    app.ingest.register_source("agent.codex", platform="core", origin_kind="agent_runtime")
    assert app.ingest.put_observations("agent.codex", [{"kind": "agent.intent", "text": "inbox 要发出去的 agent 观察", "entities": []}]) == 1
    oid = app.agent_db.one("SELECT id FROM agent_observations WHERE source='agent.codex'")["id"]
    got: list[dict] = []
    app.inbox.on(got.append)
    assert app.inbox.emit_rows([oid]) == 1
    assert len(got) == 1 and got[0]["obs_id"] == oid and got[0]["source"] == "agent.codex" and got[0]["text"] == "inbox 要发出去的 agent 观察"
    replayed = app.inbox.replay(oid)
    assert replayed["obs_id"] == oid and replayed["replay"] is True
    assert len(got) == 2 and got[1]["replay"] is True


def test_file_origin_for_refs_reads_agent_observations(app):
    from datetime import timezone

    from pam.ingest import file_origin

    oid = "obs_agent_file_1"
    with app.agent_db.write() as c:
        c.execute("INSERT INTO agent_observations(id,source,kind,observed_at,entities,raw_ref,device_id,content_hash,created_at) "
                  "VALUES(?,?,?,?,?,?,?,?,?)",
                  (oid, "agent.codex", "image", 1.0, "[]", "raw:agent.codex/x.png", None, "h-agent-file", 1.0))
        c.execute("INSERT INTO agent_observation_bodies(obs_id,text) VALUES(?,?)",
                  (oid, "[meta] created=1700000000; path=/tmp/x.png"))
    line = file_origin.for_refs(app.db, f"obs:{oid}", timezone.utc)
    assert "文件创建时间" in line and "/tmp/x.png" in line


def test_apply_archive_agent_failure_leaves_both_dbs_unchanged(app, tmp_path, monkeypatch):
    from pam.datalife import data_controls as dc

    app.modules.set("ingest", True)
    app.modules.set("agent_ingest", True)
    app.ingest.register_source("agent.codex", platform="core", origin_kind="agent_runtime")
    app.ingest.put_observations("agent.codex", [{"kind": "agent.intent", "text": "归档里的 agent 观察", "entities": []}])
    out = tmp_path / "export.zip"
    dc.build_archive(app, out)
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('after_export','main','user','导出之后',2)")
    before_msg = app.db.one("SELECT count(*) AS n FROM messages")["n"]
    before_agent = app.agent_db.one("SELECT count(*) AS n FROM agent_observations")["n"]

    def boom(*a, **k):
        raise RuntimeError("injected agent archive failure")

    monkeypatch.setattr(dc, "_apply_agent_archive", boom)
    with pytest.raises(RuntimeError, match="injected"):
        dc.apply_archive(app, out, finish=False)
    assert app.db.one("SELECT count(*) AS n FROM messages")["n"] == before_msg
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id='after_export'")
    assert app.agent_db.one("SELECT count(*) AS n FROM agent_observations")["n"] == before_agent


def test_wipe_pam_failure_never_commits_agent_reset_imports(app, monkeypatch):
    from pam.datalife import data_controls as dc

    app.modules.set("ingest", True)
    app.modules.set("agent_ingest", True)
    app.ingest.register_source("agent.codex", platform="core", origin_kind="agent_runtime")
    app.ingest.put_observations("agent.codex", [{"kind": "agent.intent", "text": "看门狗 agent 观察", "entities": []}])
    with app.agent_db.write() as c:
        c.execute("INSERT INTO agent_ingest_files(path,source_id,agent,size,mtime,offset,state,closed,observations,seen_at,updated_at) "
                  "VALUES('/tmp/watch.jsonl','codex','codex',1,1,1,'{}',1,7,1,1)")
    app.agent_db.one("SELECT 1 AS x FROM agent_ingest_files")

    def boom(*a, **k):
        raise RuntimeError("pam tx failed after reset_imports")

    monkeypatch.setattr(dc, "_scrub_host_text", boom)
    with pytest.raises(RuntimeError, match="pam tx failed"):
        dc.wipe(app, finish=False, keep_sources=True)
    assert app.agent_db.one("SELECT observations FROM agent_ingest_files WHERE path='/tmp/watch.jsonl'")["observations"] == 7
    assert app.agent_db.one("SELECT count(*) AS n FROM agent_observations WHERE source='agent.codex'")["n"] == 1
