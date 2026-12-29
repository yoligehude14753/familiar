# v0.6.4.2 W1 存储 / 遗忘专项回归：
# 删除与遗忘不再触发整库 VACUUM / 全表 FTS 重建；删消息走同一写事务；verify_scope 跳过 keep；
# comm_deliveries to_session 与 forget.topic tool_calls 清干净；普通文本不能靠 no_record 前缀绕过过滤；
# 双库 revision 自增在 agent 写事务之外；aggregate 旧 generation 不复活、跨来源 staged 不互踩、设备清除带 aggregate 与无正文观察；
# 重置保留来源时清状态内容；agent_sessions 快照原子交换 / 7 天保留 / 拒绝 0 字节缺表；旧库抢救分流；游标校准；
# 远端 usage 解析、Codex pending 配对、损坏归档检查、local_worker 截断标记。
from __future__ import annotations

import json
import logging
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import mk
from pam.agent_ingest import AgentIngest, aggregate, local_worker, parse
from pam.agent_ingest.scanner import Scanner
from pam.agent_ingest.sources import BY_ID
from pam.chat import sessions as chat_sessions
from pam.datalife import data_controls as dc
from pam.datalife import device_purge
from pam.ingest import Accept
from pam.mem import forget_run
from pam.mem.privacy_scope import PrivacyScope
from pam.store import agent_sessions as AS
from pam.store import db_salvage
from pam.store.agent_sessions import AgentSessionsDB
from pam.store.db import DB


TERM = "星桥旧昵称v0642"


def _rev(db) -> int:
    try:
        return int(db.kv_get("agent_ingest.data_revision") or 0)
    except (TypeError, ValueError):
        return 0


# ---------------------------------------------------------------- 1) 常规删除不 VACUUM / 不重建 FTS
def test_normal_forget_and_message_delete_do_not_vacuum_or_rebuild_fts(app, monkeypatch):
    sid = app.session_store.new_session("side", title="存储回归", context={"origin_kind": "test"})
    mid = app.session_store.add_message(sid, "user", f"这条里有 {TERM}")
    rebuilds, scrubs = [], []
    monkeypatch.setattr(app.db, "_fts_rebuild_locked", lambda name: rebuilds.append(name))
    real_scrub = app.db.scrub

    def spy_scrub(*a, **k):
        scrubs.append(k.get("vacuum", a[0] if a else False))
        return real_scrub(*a, **k)

    monkeypatch.setattr(app.db, "scrub", spy_scrub)
    if app.agent_db is not None:
        real_agent_scrub = app.agent_db.scrub

        def spy_agent_scrub(*a, **k):
            scrubs.append(("agent", k.get("vacuum", a[0] if a else False)))
            return real_agent_scrub(*a, **k)

        monkeypatch.setattr(app.agent_db, "scrub", spy_agent_scrub)
    out = app.forget.execute([TERM])
    assert out["verified_clean"] is True, out.get("residue")
    assert not rebuilds
    assert scrubs and all(v is not True for v in scrubs)

    # 删单条消息：事务连接 cx 传进 forget_run，不再在事件循环里另起整库清盘
    calls = []
    real_run = forget_run.run

    def spy_run(app_, scope, cx=None):
        calls.append(cx)
        return real_run(app_, scope, cx=cx)

    monkeypatch.setattr(forget_run, "run", spy_run)
    mid2 = app.session_store.add_message(sid, "user", "单独删掉的一条")
    assert chat_sessions.delete_message(app, mid2)["ok"] is True
    assert calls and calls[-1] is not None
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (mid2,)) is None


# ---------------------------------------------------------------- 2) verify_scope / comm_deliveries / forget.topic
def test_verify_scope_skips_keep_and_cleans_comm_and_forget_topic(app):
    app.session_store.add_message("main", "user", f"这里提到 {TERM}")
    with app.db.write() as c:
        c.execute("INSERT INTO goals(goal_id,title,created_at,updated_at) VALUES('goal_keep','关于" + TERM + "的目标',1,1)")
    out = app.forget.execute([TERM])
    assert out["verified_clean"] is True, out.get("residue")
    assert app.db.one("SELECT title FROM goals WHERE goal_id='goal_keep'")["title"] == f"关于{TERM}的目标"

    a = app.session_store.new_session("side", title="甲", context={"origin_kind": "test"})
    b = app.session_store.new_session("side", title="乙", context={"origin_kind": "test"})
    with app.db.write() as c:
        c.execute("INSERT INTO comm_deliveries(delivery_id,from_session,to_session,status,created_at,text) VALUES('dlv_t',?,?,'delivered',1,'x')", (a, b))
    forget_run.run(app, forget_run.ForgetScope(sessions=(b,)))
    assert app.db.one("SELECT 1 AS x FROM comm_deliveries WHERE delivery_id='dlv_t'") is None

    calls = [{"id": "tc_topic", "type": "function",
              "function": {"name": "forget__topic", "arguments": json.dumps({"queries": [TERM]}, ensure_ascii=False)}}]
    app.session_store.add_message("main", "assistant", "已处理", tool_calls=calls)
    app.forget.execute([TERM])
    rows = app.db.all("SELECT tool_calls FROM messages WHERE tool_calls IS NOT NULL")
    assert rows and all(TERM not in (r["tool_calls"] or "") for r in rows)


# ---------------------------------------------------------------- 3) no_record 前缀不能被普通对话利用
def test_privacy_scope_no_record_prefix_not_exempt_for_generic_text():
    scope = PrivacyScope((), (TERM,), ())
    text = f"他说过不要记的话题：{TERM}。"
    assert scope.scrub(text) == ""
    assert scope.sanitize_text(text) == ""
    assert TERM not in json.dumps(scope.scrub_value({"t": text}), ensure_ascii=False)
    # 受信任写回提示可以显式要求保留这一句（但仍照删屏蔽路径）
    assert scope.scrub(text, protect_no_record=True) == text
    blocked = PrivacyScope(("/blocked",), (), ())
    with_path = "他说过不要记的话题：/blocked/secret.txt。"
    assert "/blocked" not in blocked.scrub(with_path, protect_no_record=True)


# ---------------------------------------------------------------- 4) 双库锁序：revision 自增在 agent 写事务之外
def test_scanner_revision_bump_runs_outside_agent_write_tx(tmp_path, monkeypatch):
    pam = DB(tmp_path / "pam.db")
    adb = AgentSessionsDB(tmp_path / "agent_sessions.db")
    try:
        seen = []
        real_incr = pam.kv_incr

        def spy_incr(key, by=1):
            seen.append(bool(adb.conn.in_transaction))
            return real_incr(key, by)

        monkeypatch.setattr(pam, "kv_incr", spy_incr)
        scan = Scanner(adb, lambda rows, **kw: Accept("committed"), revision_db=pam)
        src = BY_ID["claude"]
        path = "/tmp/session.jsonl"
        assert scan.commit_chunk(src, path, scan.checkpoint(path), [],
                                 {"size": 10, "mtime": 100.0, "offset": 10, "state": {"sid": "s"}, "closed": False}).committed
        scan._diagnose(path, src, "bad_json", 10, 100.0)
        assert scan.forget("claude") >= 1
        assert seen and not any(seen)
    finally:
        adb.close()
        pam.close()


# ---------------------------------------------------------------- 5) aggregate 旧 generation / staged / device_id
YEAR = 2026


def _slice(key="r" * 64):
    return {"replay_key": key, "model": "m", "service_tier": "standard", "long_context": False,
            "usage": {"input": 10, "cached_input": 0, "cache_write": 0, "output": 5, "reasoning": 0},
            "evidence": {"reported": ["input", "output"], "derived": [], "conflicts": []}}


def _session(key, source="claude"):
    return {"session_key": key, "source": source, "started_at": 100.0, "ended_at": 200.0, "human": True,
            "turns": 1, "model": "m", "slices": [_slice(("r" + key)[:64])], "estimated": False, "usage_missing": 0}


def _payload(dev, gen, complete, sessions, sources=("claude",)):
    return {"device_id": dev, "year": YEAR, "timezone": "UTC", "parser_version": "p1", "generation": gen,
            "complete": complete,
            "coverage": {"status": "complete" if complete else "partial", "sources": list(sources), "files": 1,
                         "sessions": max(1, len(sessions)), "skipped": 0, "errors": 0},
            "sessions": sessions}


def test_aggregate_old_generation_replay_and_cross_source_staged(tmp_path):
    db = DB(tmp_path / "pam.db")
    try:
        dev = "dev-agg"
        s1, s2 = _session("a" * 64), _session("b" * 64)
        aggregate.apply(db, _payload(dev, "gen-1", False, [s1]), expected_device=None)
        aggregate.apply(db, _payload(dev, "gen-2", True, [s2]), expected_device=None)
        with pytest.raises(aggregate.ValidationError):
            aggregate.apply(db, _payload(dev, "gen-1", True, [s1]), expected_device=None)
        rows = aggregate.active_sessions(db, year=YEAR, source="claude", device_id=dev)
        assert [r["session_key"] for r in rows] == ["b" * 64]
        assert rows[0]["device_id"] == dev
        gen_names = {d.get("generation") for _, d in aggregate._scan_generations(db, dev, YEAR)}
        assert gen_names == {"gen-2"}

        # 已完成且已被取代的 generation 同内容重放幂等，不覆盖新 active
        dev2 = "dev-agg-2"
        a_sess, b_sess = _session("c" * 64), _session("d" * 64)
        p_a = _payload(dev2, "gen-a", True, [a_sess])
        aggregate.apply(db, p_a, expected_device=None)
        aggregate.apply(db, _payload(dev2, "gen-b", True, [b_sess]), expected_device=None)
        replay = aggregate.apply(db, p_a, expected_device=None)
        assert replay["idempotent"] is True
        assert [r["session_key"] for r in aggregate.active_sessions(db, year=YEAR, source="claude", device_id=dev2)] == ["d" * 64]

        # 不同来源：一个来源完成不踩另一个来源的 staged
        dev3 = "dev-agg-3"
        c_sess = _session("e" * 64, "claude")
        x_sess = _session("f" * 64, "codex")
        aggregate.apply(db, _payload(dev3, "gen-claude-partial", False, [c_sess], sources=["claude"]), expected_device=None)
        aggregate.apply(db, _payload(dev3, "gen-codex-complete", True, [x_sess], sources=["codex"]), expected_device=None)
        scope_claude = next(doc for _, doc in aggregate._scan_scopes(db, dev3, YEAR) if doc.get("source") == "claude")
        assert "gen-claude-partial" in (scope_claude.get("staged") or {})
    finally:
        db.close()


def test_device_purge_aggregate_and_bodyless_observation(app):
    dev, other = "dev-purge-agg", "dev-purge-other"
    with app.db.write() as c:
        c.execute("INSERT INTO observations(id,source,kind,observed_at,device_id,content_hash,created_at) VALUES('obs_nobody','mac.fs','k',1,?,'h_nobody',1)", (dev,))
    aggregate.apply(app.db, _payload(dev, "gen-p", True, [_session("1" * 64)]), expected_device=None)
    aggregate.apply(app.db, _payload(other, "gen-o", True, [_session("2" * 64)]), expected_device=None)
    pl = device_purge.plan(app, dev)
    assert "obs_nobody" in pl["observations"]
    preview = device_purge.preview(pl)["delete"]
    assert preview["observations"]["count"] >= 1 and preview["agent_aggregate"]["count"] > 0
    out = device_purge.execute(app, pl, goals=False)
    assert out["deleted"]["observations"] >= 1
    assert app.db.one("SELECT 1 AS x FROM observations WHERE id='obs_nobody'") is None
    assert aggregate.device_keys(app.db, dev) == []
    assert aggregate.device_keys(app.db, other)


# ---------------------------------------------------------------- 6) 重置保留来源 / 探针 / reinit / 快照与抢救 / 游标
def test_wipe_keep_sources_scrubs_state_and_clears_memory_salvage(app):
    app.agent_salvaged = {"copied": 1, "file": "agent_sessions.db.corrupt-x"}
    state = {"title": "标题", "files": ["/a"], "turns": 2, "tools": {"edit": 1}, "pending": [{"x": 1}],
             "privacy_files": ["/p"], "cwd": "/work", "branch": "main", "sid": "keep-sid", "last_ts": 12.0}
    with app.agent_db.write() as c:
        c.execute("INSERT INTO agent_ingest_files(path,source_id,agent,size,mtime,offset,state,closed,observations,seen_at,updated_at)"
                  " VALUES('/tmp/keep.jsonl','claude','claude',1,1,123,?,1,7,1,1)", (json.dumps(state, ensure_ascii=False),))
    dc.wipe(app, finish=False, keep_sources=True)
    row = app.agent_db.one("SELECT offset, state, observations FROM agent_ingest_files WHERE path='/tmp/keep.jsonl'")
    assert row["offset"] == 123 and row["observations"] == 0
    kept = json.loads(row["state"])
    assert all(not kept.get(k) for k in ("title", "files", "turns", "tools", "pending", "privacy_files", "cwd", "branch"))
    assert app.agent_salvaged is None


def test_user_data_probe_excludes_toolchain_and_zero_progress_and_reinit_runs_migration(app, monkeypatch):
    with app.agent_db.write() as c:
        c.execute("INSERT INTO agent_observations(id,source,kind,observed_at,entities,content_hash,created_at)"
                  " VALUES('o_tc','agent.claude_code','agent.toolchain',1,'[]','h_tc',1)")
        c.execute("INSERT INTO agent_ingest_files(path,source_id,agent,size,mtime,offset,state,closed,observations,seen_at,updated_at)"
                  " VALUES('/tmp/zero.jsonl','claude','claude',1,1,0,'{}',0,0,1,1)")
    assert dc.user_data_probe(app)() is None
    with app.agent_db.write() as c:
        c.execute("INSERT INTO agent_observations(id,source,kind,observed_at,entities,content_hash,created_at)"
                  " VALUES('o_real','agent.claude_code','agent.intent',1,'[]','h_real',1)")
    assert dc.user_data_probe(app)() == "其他 AI 工具会话"

    called = []
    monkeypatch.setattr(app.tasks, "_migrate_automation_v1", lambda: called.append(True) or True)
    dc._reinit(app)
    assert called


def test_agent_sessions_restore_rollback_prune_invalid_and_rollback_entry(tmp_path, monkeypatch):
    d = tmp_path / "pam"
    from test_wave3_db_v3_schema import build_v2_pam
    pam = build_v2_pam(d)
    DB(pam).close()

    # 7 天保留期内不按「只留 2 份」提前删
    backups = d / "backups"
    now = int(time.time())
    for name, age_days in (("migration-v2-v3-r1", 1), ("migration-v2-v3-r2", 2), ("migration-v2-v3-r3", 3),
                           ("migration-v2-v3-old", 9)):
        p = backups / name
        p.mkdir(parents=True, exist_ok=True)
        (p / "manifest.json").write_text(json.dumps({"created_at": now - age_days * 86400}), encoding="utf-8")
    AS._prune_pairs(d)
    assert all((backups / f"migration-v2-v3-r{i}").exists() for i in (1, 2, 3))
    assert not (backups / "migration-v2-v3-old").exists()

    # 快照恢复：先暂存后交换；第二步失败要回滚第一步
    pair = backups / "migration-v2-v3-0"
    (pair).mkdir(parents=True, exist_ok=True)
    p_src = sqlite3.connect(pair / "pam.db")
    p_src.execute("CREATE TABLE marker(v TEXT)")
    p_src.execute("INSERT INTO marker VALUES('new-pam')")
    p_src.commit()
    p_src.close()
    a_src = sqlite3.connect(pair / "agent_sessions.db")
    a_src.execute("CREATE TABLE marker(v TEXT)")
    a_src.execute("INSERT INTO marker VALUES('new-agent')")
    a_src.commit()
    a_src.close()
    restore_dir = tmp_path / "restore"
    restore_dir.mkdir()
    old_pam = sqlite3.connect(restore_dir / "pam.db")
    old_pam.execute("CREATE TABLE marker(v TEXT)")
    old_pam.execute("INSERT INTO marker VALUES('old-pam')")
    old_pam.commit()
    old_pam.close()
    old_agent = sqlite3.connect(restore_dir / "agent_sessions.db")
    old_agent.execute("CREATE TABLE marker(v TEXT)")
    old_agent.execute("INSERT INTO marker VALUES('old-agent')")
    old_agent.commit()
    old_agent.close()
    real_replace = os.replace

    def fail_second_swap(src, dst):
        if str(src).endswith(".restore-new") and Path(dst).name == "agent_sessions.db":
            raise OSError("injected swap failure")
        return real_replace(src, dst)

    monkeypatch.setattr(AS.os, "replace", fail_second_swap)
    with pytest.raises(OSError):
        AS._restore_pair_to_dir(pair, restore_dir)
    monkeypatch.setattr(AS.os, "replace", real_replace)
    for name, want in (("pam.db", "old-pam"), ("agent_sessions.db", "old-agent")):
        with sqlite3.connect(restore_dir / name) as c:
            assert c.execute("SELECT v FROM marker").fetchone()[0] == want

    # 0 字节 / 缺表外库不能当有效空库
    bad_dir = tmp_path / "bad-agent"
    pam2 = build_v2_pam(bad_dir)
    DB(pam2).close()
    for p in list((bad_dir / "backups").glob("migration-v2-v3-*")):
        import shutil
        shutil.rmtree(p)
    agent = bad_dir / "agent_sessions.db"
    agent.write_bytes(b"")
    with pytest.raises(AS.AgentMigrationError):
        DB(pam2)
    with sqlite3.connect(agent) as c:
        c.execute("CREATE TABLE only_one(x TEXT)")
        c.execute("PRAGMA user_version=1")
        c.commit()
    with pytest.raises(AS.AgentMigrationError):
        DB(pam2)

    # 新库两步创建失败清空第一步留下的壳，避免下次启动永久 fail closed
    fresh_dir = tmp_path / "fresh-fail"
    fresh_dir.mkdir()
    real_cls = AS.AgentSessionsDB

    def boom_cls(*a, **k):
        raise OSError("cannot create agent db")

    monkeypatch.setattr(AS, "AgentSessionsDB", boom_cls)
    with pytest.raises(OSError):
        DB(fresh_dir / "pam.db")
    monkeypatch.setattr(AS, "AgentSessionsDB", real_cls)
    assert not (fresh_dir / "pam.db").exists()
    DB(fresh_dir / "pam.db").close()

    # 公共 reverse 入口
    rdir = tmp_path / "rb"
    pam3 = build_v2_pam(rdir)
    DB(pam3).close()
    assert callable(AS.rollback_reverse) and callable(AgentSessionsDB.rollback)
    assert AS.rollback_reverse(rdir)["mode"] == "reverse"


def test_agent_sessions_repeated_restore_failure_never_deletes_latest_agent_backup(tmp_path, monkeypatch, caplog):
    """连续换入正式外库失败两次：.restore-old 里最新外库副本必须完好，且回滚失败不得被静默吞掉。"""
    pair = tmp_path / "pair"
    pair.mkdir()
    for name, marker in (("pam.db", "new-pam"), ("agent_sessions.db", "new-agent")):
        with sqlite3.connect(pair / name) as c:
            c.execute("CREATE TABLE marker(v TEXT)")
            c.execute("INSERT INTO marker VALUES(?)", (marker,))
    restore_dir = tmp_path / "restore"
    restore_dir.mkdir()
    for name, marker in (("pam.db", "old-pam"), ("agent_sessions.db", "old-agent")):
        with sqlite3.connect(restore_dir / name) as c:
            c.execute("CREATE TABLE marker(v TEXT)")
            c.execute("INSERT INTO marker VALUES(?)", (marker,))

    formal_agent = restore_dir / AS.AGENT_DB_NAME
    real_replace = os.replace
    hits: list[tuple[str, str]] = []

    def fail_formal_agent(src, dst):
        if Path(dst) == formal_agent:
            hits.append((Path(src).name, Path(dst).name))
            raise OSError("injected rename to formal agent db failure")
        return real_replace(src, dst)

    monkeypatch.setattr(AS.os, "replace", fail_formal_agent)
    old_agent = restore_dir / (AS.AGENT_DB_NAME + ".restore-old")
    with caplog.at_level(logging.ERROR, logger="pam.agent_sessions"):
        with pytest.raises(OSError) as first:
            AS._restore_pair_to_dir(pair, restore_dir)
        assert old_agent.is_file()
        with sqlite3.connect(old_agent) as c:
            assert c.execute("SELECT v FROM marker").fetchone()[0] == "old-agent"
        assert not formal_agent.exists()
        assert any("rollback failed" in n or "回滚失败" in n for n in getattr(first.value, "__notes__", []))
        assert any("rollback failed" in r.getMessage() or "回滚失败" in r.getMessage() for r in caplog.records)

        # 第二次仍失败：绝不能把 .restore-old 里尚未放回的最新外库副本删掉。
        with pytest.raises(OSError):
            AS._restore_pair_to_dir(pair, restore_dir)
        assert old_agent.is_file()
        with sqlite3.connect(old_agent) as c:
            assert c.execute("SELECT v FROM marker").fetchone()[0] == "old-agent"

    assert hits == [
        (AS.AGENT_DB_NAME + ".restore-new", AS.AGENT_DB_NAME),
        (AS.AGENT_DB_NAME + ".restore-old", AS.AGENT_DB_NAME),
        (AS.AGENT_DB_NAME + ".restore-new", AS.AGENT_DB_NAME),
    ]


def _marker_value(path: Path, *, main_only: bool = False) -> str:
    uri = path.as_uri() + "?mode=ro" + ("&immutable=1" if main_only else "")
    with closing(sqlite3.connect(uri, uri=True)) as c:
        return c.execute("SELECT v FROM marker").fetchone()[0]


def _make_wal_group(live: Path, latest: str) -> None:
    # 在静止的写连接关闭前复制整组，避免最后一个连接关闭时 checkpoint 掩盖 WAL 丢失。
    seed = live.parent / f"seed-{latest}.db"
    with closing(sqlite3.connect(seed, isolation_level=None)) as c:
        assert c.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        assert c.execute("PRAGMA wal_autocheckpoint=0").fetchone() == (0,)
        c.execute("CREATE TABLE marker(v TEXT)")
        c.execute("INSERT INTO marker VALUES('checkpoint')")
        assert c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone() == (0, 0, 0)
        c.execute("UPDATE marker SET v=?", (latest,))
        for suffix in ("", "-wal", "-shm"):
            Path(str(live) + suffix).write_bytes(Path(str(seed) + suffix).read_bytes())
    _assert_wal_group(live, latest)


def _assert_wal_group(base: Path, latest: str) -> None:
    assert Path(str(base) + "-wal").stat().st_size > 32
    assert Path(str(base) + "-shm").stat().st_size > 0
    assert _marker_value(base, main_only=True) == "checkpoint"
    assert _marker_value(base) == latest


def _wal_restore_inputs(tmp_path: Path) -> tuple[Path, Path, Path]:
    pair = tmp_path / "pair"
    pair.mkdir()
    for name, marker in (("pam.db", "new-pam"), (AS.AGENT_DB_NAME, "new-agent")):
        with closing(sqlite3.connect(pair / name, isolation_level=None)) as c:
            c.execute("CREATE TABLE marker(v TEXT)")
            c.execute("INSERT INTO marker VALUES(?)", (marker,))
    live = tmp_path / AS.AGENT_DB_NAME
    _make_wal_group(live, "latest-1")
    return pair, live, tmp_path / (AS.AGENT_DB_NAME + ".restore-old")


@pytest.mark.parametrize("fresh_live", [False, True])
def test_restore_wal_survives_two_failures_and_success(tmp_path, monkeypatch, fresh_live):
    pair, live, old = _wal_restore_inputs(tmp_path)
    numbered = Path(str(old) + ".1")
    real_replace = os.replace
    attempts = []

    def fail_live_main(src, dst):
        if Path(dst) == live:
            attempts.append(Path(src))
            raise OSError("cannot install live main")
        return real_replace(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(AS.os, "replace", fail_live_main)
        for attempt in (1, 2):
            if attempt == 2 and fresh_live:
                _make_wal_group(live, "latest-2")
            with pytest.raises(OSError, match="cannot install live main") as failure:
                AS._restore_pair_to_dir(pair, tmp_path)
            assert all(not Path(str(live) + s).exists() for s in ("", "-wal", "-shm"))
            _assert_wal_group(old, "latest-1")
            if attempt == 1 or fresh_live:
                assert any("rollback failed" in note for note in failure.value.__notes__)
            if attempt == 2 and fresh_live:
                _assert_wal_group(numbered, "latest-2")
            else:
                assert not numbered.exists()
    stage = Path(str(live) + ".restore-new")
    assert attempts == [stage, old, stage] + ([numbered] if fresh_live else [])

    AS._restore_pair_to_dir(pair, tmp_path)
    assert _marker_value(live) == "new-agent"
    assert _marker_value(tmp_path / "pam.db") == "new-pam"
    _assert_wal_group(old, "latest-1")
    if fresh_live:
        _assert_wal_group(numbered, "latest-2")
    else:
        assert not numbered.exists()


@pytest.mark.parametrize(("park_failure", "undo_failure"), [
    (None, "-wal"), (None, "-shm"), ("-wal", ""), ("-shm", "-wal"),
])
def test_restore_partial_group_undo_preserves_wal(tmp_path, monkeypatch, park_failure, undo_failure):
    pair, live, old = _wal_restore_inputs(tmp_path)
    real_replace = os.replace
    hits = []

    def fail_group_move(src, dst):
        assert AgentSessionsDB._init_lock._is_owned()
        if ((park_failure is None and Path(src) == Path(str(live) + ".restore-new"))
                or (park_failure is not None and Path(dst) == Path(str(old) + park_failure))):
            hits.append("swap")
            raise OSError("initial rename failed")
        if Path(src) == Path(str(old) + undo_failure) and Path(dst) == Path(str(live) + undo_failure):
            hits.append("undo")
            raise OSError("partial undo failed")
        return real_replace(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(AS.os, "replace", fail_group_move)
        with pytest.raises(OSError, match="initial rename failed") as failure:
            AS._restore_pair_to_dir(pair, tmp_path)
        assert hits == ["swap", "undo"]
        assert any("partial undo failed" in note for note in failure.value.__notes__)
    assert all(not Path(str(live) + s).exists() for s in ("", "-wal", "-shm"))
    _assert_wal_group(old, "latest-1")
    AS._restore_pair_to_dir(pair, tmp_path)
    _assert_wal_group(old, "latest-1")
    assert _marker_value(live) == "new-agent"


def test_restore_guard_failure_leaves_whole_live_group(tmp_path, monkeypatch):
    pair, live, old = _wal_restore_inputs(tmp_path)
    real_link = os.link

    def refuse_wal_link(src, dst, **kwargs):
        if Path(src) == Path(str(live) + "-wal"):
            raise OSError("cannot protect WAL")
        return real_link(src, dst, **kwargs)

    monkeypatch.setattr(AS.os, "link", refuse_wal_link)
    with pytest.raises(OSError, match="cannot protect WAL"):
        AS._restore_pair_to_dir(pair, tmp_path)
    _assert_wal_group(live, "latest-1")
    assert not list(tmp_path.glob(old.name + "*"))


def test_restore_guard_survives_failed_wal_rollback_and_regroup(tmp_path, monkeypatch):
    pair, live, old = _wal_restore_inputs(tmp_path)
    guard = Path(str(old) + ".hold")
    real_replace, real_link = os.replace, os.link

    def fail_swap_and_wal(src, dst):
        if Path(src) == Path(str(live) + ".restore-new"):
            raise OSError("swap failed")
        if Path(src) == Path(str(old) + "-wal"):
            raise OSError("cannot restore WAL")
        return real_replace(src, dst)

    def fail_regroup(src, dst, **kwargs):
        if Path(dst) == old:
            raise OSError("cannot relink main")
        return real_link(src, dst, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(AS.os, "replace", fail_swap_and_wal)
        patch.setattr(AS.os, "link", fail_regroup)
        with pytest.raises(OSError, match="swap failed") as failure:
            AS._restore_pair_to_dir(pair, tmp_path)
        assert any("cannot restore WAL" in note for note in failure.value.__notes__)
        assert any("cannot relink main" in note and str(guard) in note for note in failure.value.__notes__)
    assert all(not Path(str(live) + s).exists() for s in ("", "-wal", "-shm"))
    _assert_wal_group(guard, "latest-1")
    AS._restore_pair_to_dir(pair, tmp_path)
    assert _marker_value(live) == "new-agent"
    _assert_wal_group(guard, "latest-1")


def test_restore_keeps_unowned_wal_and_locks_stage_through_cleanup(tmp_path, monkeypatch):
    pair, live, old = _wal_restore_inputs(tmp_path)
    # 历史失败留下的孤立旁路无法证明属于任何现有主文件，必须独立保留。
    saved_main = live.read_bytes()
    live.unlink()
    wal = Path(str(live) + "-wal").read_bytes()
    real_restore = AS._sqlite_restore_file
    real_unlink = Path.unlink
    stages, cleanups = [], []

    def observe_stage(src, dst):
        assert AgentSessionsDB._init_lock._is_owned()
        stages.append(dst)
        return real_restore(src, dst)

    def observe_cleanup(path, *args, **kwargs):
        if path.name.endswith(".restore-new"):
            assert AgentSessionsDB._init_lock._is_owned()
            cleanups.append(path)
        return real_unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(AS, "_sqlite_restore_file", observe_stage)
        patch.setattr(Path, "unlink", observe_cleanup)
        AS._restore_pair_to_dir(pair, tmp_path)
    assert stages == [tmp_path / "pam.db.restore-new", Path(str(live) + ".restore-new")]
    assert cleanups == stages + stages
    assert _marker_value(live) == "new-agent"
    assert not old.exists() and Path(str(old) + "-wal").read_bytes() == wal
    old.write_bytes(saved_main)
    _assert_wal_group(old, "latest-1")


@pytest.mark.parametrize("cut", ["both_parked", "one_installed", "committed"])
def test_restore_process_death_then_real_open(tmp_path, cut):
    pair = tmp_path / "pair"
    for directory, value in ((tmp_path, "live"), (pair, "snapshot")):
        with closing(DB(directory / "pam.db")) as db:
            db.kv_set("generation", value)
        with closing(AgentSessionsDB(directory / AS.AGENT_DB_NAME)) as adb:
            with adb.write() as c:
                c.execute("CREATE TABLE marker(v TEXT)")
                c.execute("INSERT INTO marker VALUES(?)", (value,))

    # 真实换库过程中直接终止子进程，不运行 except / finally。
    worker = """
import os, sys
from pathlib import Path
from pam.store import agent_sessions as storage
root, cut = Path(sys.argv[1]), sys.argv[2]
replace, unlink = os.replace, Path.unlink
def move(src, dst):
    if Path(src).name == 'pam.db.restore-new' and cut == 'both_parked':
        os._exit(71)
    replace(src, dst)
    if Path(src).name == 'pam.db.restore-new' and cut == 'one_installed':
        os._exit(71)
def remove(path, missing_ok=False):
    unlink(path, missing_ok=missing_ok)
    if path.name == 'pam.db.restore-old' and cut == 'committed':
        os._exit(71)
os.replace, Path.unlink = move, remove
storage._restore_pair_to_dir(root / 'pair', root)
"""
    done = subprocess.run([sys.executable, "-c", worker, str(tmp_path), cut], check=False)
    assert done.returncode == 71
    intent = tmp_path / AS.RESTORE_INTENT
    record = json.loads(intent.read_text(encoding="utf-8"))
    assert record["committed"] == (cut == "committed")
    if cut == "both_parked":
        for name in ("pam.db", AS.AGENT_DB_NAME):
            assert not (tmp_path / name).exists()
            assert (tmp_path / (name + ".restore-old")).is_file()
    expected = "snapshot" if cut == "committed" else "live"
    db, report = db_salvage.open_db(tmp_path / "pam.db")
    with closing(db):
        assert report is None and db.kv_get("generation") == expected
        adb, report = db_salvage.open_agent_db(tmp_path / AS.AGENT_DB_NAME)
        with closing(adb):
            assert report is None and adb.one("SELECT v FROM marker")["v"] == expected
    assert not intent.exists() and not list(tmp_path.glob("*.restore-old*"))


@pytest.mark.parametrize("broken", ["missing", "empty", "symlink", "corrupt", "locked", "permission"])
def test_external_failure_never_replaces_newer_primary(tmp_path, monkeypatch, broken):
    from test_wave3_db_v3_schema import build_v2_pam

    pam = build_v2_pam(tmp_path)
    with closing(DB(pam)) as db:
        db.kv_set("after-migration", "new")
    agent = tmp_path / AS.AGENT_DB_NAME
    assert AS.verify_pair(tmp_path) and not (tmp_path / AS.JOURNAL_NAME).exists()
    expected = AS.AgentMigrationError
    if broken in ("missing", "empty", "symlink", "corrupt"):
        _make_wal_group(agent, "only-in-wal")
        wal = Path(str(agent) + "-wal")
        original_wal = wal.read_bytes()
        agent.unlink()
        if broken == "empty":
            agent.touch()
        elif broken == "symlink":
            agent.symlink_to(tmp_path / "gone")
        elif broken == "corrupt":
            agent.write_bytes(b"not sqlite")
    else:
        expected = sqlite3.OperationalError if broken == "locked" else PermissionError
        real_check = AS._quick_check

        def fail(path):
            if path == agent:
                raise expected("database is locked" if broken == "locked" else "permission denied")
            return real_check(path)

        monkeypatch.setattr(AS, "_quick_check", fail)
    with pytest.raises(expected):
        db_salvage.open_db(pam)
    with closing(sqlite3.connect(pam.as_uri() + "?mode=ro", uri=True)) as c:
        assert c.execute("PRAGMA user_version").fetchone() == (3,)
        assert c.execute("SELECT value FROM kv WHERE key='after-migration'").fetchone() == ("new",)
    if broken in ("missing", "empty", "symlink"):
        assert wal.read_bytes() == original_wal
        assert agent.is_symlink() == (broken == "symlink")
    assert not list(tmp_path.glob("pam.db.corrupt-*"))


def test_restore_rejects_live_connections_and_missing_source(tmp_path, monkeypatch):
    from test_wave3_db_v3_schema import build_v2_pam

    pam = build_v2_pam(tmp_path)
    with closing(DB(pam)) as db:
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            AS.rollback(tmp_path, mode="snapshot")
        db.kv_set("after", "kept")
    with closing(AgentSessionsDB(tmp_path / AS.AGENT_DB_NAME)) as adb, adb.write():
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            AS.rollback(tmp_path, mode="snapshot")
    with closing(sqlite3.connect(pam, isolation_level=None)) as raw:
        raw.execute("BEGIN IMMEDIATE")
        raw.execute("INSERT INTO kv(key,value) VALUES('direct-write','saved')")
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            AS.rollback(tmp_path, mode="snapshot")
        raw.execute("COMMIT")
    pair = AS._latest_pair_dir(tmp_path)
    backup = AS._sqlite_backup

    def disappear(src, dst):
        src.unlink()
        backup(src, dst)

    monkeypatch.setattr(AS, "_sqlite_backup", disappear)
    with pytest.raises(sqlite3.OperationalError, match="unable to open"):
        AS.rollback(tmp_path, mode="snapshot")
    assert not (pair / "pam.db").exists()
    with closing(DB(pam)) as db:
        assert db.kv_get("after") == "kept"
        assert db.kv_get("direct-write") == "saved"


def test_restore_rejects_corrupt_staging_and_ambiguous_absence(tmp_path, monkeypatch):
    from pam.store.db import PreUpgradeBackupError

    pair, live, _ = _wal_restore_inputs(tmp_path)
    source = pair / AS.AGENT_DB_NAME
    source.unlink()
    with pytest.raises(PreUpgradeBackupError):
        AS._restore_pair_to_dir(pair, tmp_path)
    assert not source.exists()
    (pair / (AS.AGENT_DB_NAME + ".absent")).touch()
    backup = AS._sqlite_backup

    def damage(src, dst):
        backup(src, dst)
        dst.write_bytes(b"not a database")

    monkeypatch.setattr(AS, "_sqlite_backup", damage)
    with pytest.raises(sqlite3.DatabaseError, match="not a database"):
        AS._restore_pair_to_dir(pair, tmp_path)
    assert not (tmp_path / "pam.db").exists()
    _assert_wal_group(live, "latest-1")


def test_restore_rejects_consistent_stage_with_missing_chat(tmp_path, monkeypatch):
    from pam.store.db import PreUpgradeBackupError
    from test_wave3_db_v3_schema import build_v2_pam

    pam = build_v2_pam(tmp_path)
    DB(pam).close()
    backup = AS._sqlite_backup

    def omit_messages(src, dst):
        backup(src, dst)
        with closing(sqlite3.connect(dst, isolation_level=None)) as c:
            assert c.execute("DELETE FROM messages").rowcount == 4
            assert c.execute("PRAGMA quick_check").fetchone() == ("ok",)

    monkeypatch.setattr(AS, "_sqlite_backup", omit_messages)
    with pytest.raises(PreUpgradeBackupError, match="快照内容不符"):
        AS.rollback(tmp_path, mode="snapshot")
    with closing(DB(pam)) as db:
        assert db.one("SELECT count(*) AS n FROM messages")["n"] == 4
        assert db.one("PRAGMA user_version")["user_version"] == 3


def test_busy_checkpoint_keeps_new_pages_in_wal(tmp_path):
    src, live = tmp_path / "snapshot", tmp_path / "live"
    for path, value in ((src, "new"), (live, "old")):
        with closing(sqlite3.connect(path, isolation_level=None)) as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("CREATE TABLE marker(v TEXT)")
            c.execute("INSERT INTO marker VALUES(?)", (value,))
    with closing(sqlite3.connect(live)) as reader:
        reader.execute("BEGIN")
        assert reader.execute("SELECT v FROM marker").fetchone() == ("old",)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            AS._sqlite_restore_file(src, live)
        assert Path(str(live) + "-wal").stat().st_size > 32
        assert reader.execute("SELECT v FROM marker").fetchone() == ("old",)
        assert _marker_value(live) == "new"
    assert _marker_value(live) == "new"


def test_failed_wal_restore_and_live_unlink_keep_intent_and_hold(tmp_path, monkeypatch):
    pair, live, old = _wal_restore_inputs(tmp_path)
    replace, unlink = os.replace, Path.unlink

    def refuse(src, dst):
        if Path(src).name == "agent_sessions.db.restore-new":
            raise OSError("install failed")
        if Path(src) == Path(str(old) + "-wal"):
            raise PermissionError("WAL rollback failed")
        return replace(src, dst)

    def keep_live(path, missing_ok=False):
        if path == live:
            raise PermissionError("cannot detach live")
        return unlink(path, missing_ok=missing_ok)

    with monkeypatch.context() as m:
        m.setattr(os, "replace", refuse)
        m.setattr(Path, "unlink", keep_live)
        with pytest.raises(OSError, match="install failed") as caught:
            AS._restore_pair_to_dir(pair, tmp_path)
        assert any("cannot detach live" in note for note in caught.value.__notes__)
        with pytest.raises(AS.AgentMigrationError, match="保留恢复记录"):
            DB(tmp_path / "pam.db")
        assert (tmp_path / AS.RESTORE_INTENT).exists()
        _assert_wal_group(Path(str(old) + ".hold"), "latest-1")
        assert not (tmp_path / "pam.db").exists()
    with closing(AgentSessionsDB(live)) as db:
        assert db.one("SELECT v FROM marker")["v"] == "latest-1"
    assert not (tmp_path / AS.RESTORE_INTENT).exists()
    assert not list(tmp_path.glob("*.restore-old*"))


def test_rollback_cleanup_error_never_skips_second_group(tmp_path, monkeypatch):
    pair, live, _ = _wal_restore_inputs(tmp_path)
    pam = tmp_path / "pam.db"
    _make_wal_group(pam, "latest-pam")
    replace, unlink = os.replace, Path.unlink

    def fail_swap(src, dst):
        if Path(src).name == "agent_sessions.db.restore-new":
            raise OSError("original swap")
        return replace(src, dst)

    def refuse_cleanup(path, missing_ok=False):
        if path.name == "pam.db.restore-old.hold":
            _assert_wal_group(live, "latest-1")
            raise PermissionError("cleanup denied")
        return unlink(path, missing_ok=missing_ok)

    with monkeypatch.context() as m:
        m.setattr(os, "replace", fail_swap)
        m.setattr(Path, "unlink", refuse_cleanup)
        with pytest.raises(OSError, match="original swap") as err:
            AS._restore_pair_to_dir(pair, tmp_path)
    assert any("cleanup denied" in note for note in err.value.__notes__)
    _assert_wal_group(pam, "latest-pam")
    _assert_wal_group(live, "latest-1")
    assert (tmp_path / AS.RESTORE_INTENT).exists()


def test_swap_sync_failure_keeps_both_originals(tmp_path, monkeypatch):
    pair, agent, _ = _wal_restore_inputs(tmp_path)
    pam = tmp_path / "pam.db"
    _make_wal_group(pam, "latest-pam")
    sync = AS._fsync_dir

    def fail_after_install(directory):
        if (tmp_path / "pam.db.restore-old").exists() and agent.exists() and pam.exists():
            raise OSError("directory sync failed")
        sync(directory)

    monkeypatch.setattr(AS, "_fsync_dir", fail_after_install)
    with pytest.raises(OSError, match="directory sync failed"):
        AS._restore_pair_to_dir(pair, tmp_path)
    _assert_wal_group(pam, "latest-pam")
    _assert_wal_group(agent, "latest-1")


def test_corrupt_group_move_preserves_wal_and_journal(tmp_path, monkeypatch):
    live = tmp_path / "pam.db"
    _make_wal_group(live, "committed")
    journal = tmp_path / "pam.db-journal"
    journal.write_bytes(b"journal")
    originals = {s: Path(str(live) + s).read_bytes() for s in ("", "-wal", "-shm", "-journal")}
    stamp = "20261229-010203"
    monkeypatch.setattr(db_salvage.time, "strftime", lambda fmt: stamp)
    collision = tmp_path / f"pam.db.corrupt-{stamp}-journal"
    collision.write_bytes(b"previous")
    replace = os.replace
    moves = []

    def fail(src, dst):
        if ".corrupt-" in Path(dst).name and ".hold" not in Path(dst).name:
            moves.append(Path(src).name)
        if Path(src).name == "pam.db-shm":
            raise PermissionError("cannot park shm")
        return replace(src, dst)

    with monkeypatch.context() as m:
        m.setattr(os, "replace", fail)
        with pytest.raises(PermissionError, match="cannot park shm"):
            db_salvage._move_aside(live)
    assert moves == ["pam.db", "pam.db-wal", "pam.db-shm"]
    assert all(Path(str(live) + s).read_bytes() == data for s, data in originals.items())
    bad = db_salvage._move_aside(live)
    assert bad.name != f"pam.db.corrupt-{stamp}" and collision.read_bytes() == b"previous"
    assert all(Path(str(bad) + s).read_bytes() == data for s, data in originals.items())
    # 合成的非空 journal 会让 SQLite 尝试热日志回放。核实四件原样搬走后再只读检查 WAL。
    Path(str(bad) + "-journal").unlink()
    _assert_wal_group(bad, "committed")


def test_people_graph_cursors_recalibrated_on_split_migration(tmp_path):
    from test_wave3_db_v3_schema import build_v2_pam
    d = tmp_path / "pg"
    pam = build_v2_pam(d)
    with sqlite3.connect(pam) as c:
        c.execute("INSERT OR REPLACE INTO kv(key,value) VALUES('people_graph.obs_rowid','4')")
        c.commit()
    db = DB(pam)
    try:
        assert db.kv_get("people_graph.obs_rowid") == "2"
        assert db.kv_get("people_graph.agent_obs_rowid") == "2"
    finally:
        db.close()


def test_salvage_routes_agent_rows_to_external_db(tmp_path):
    # 构造一份旧单库（v2 形状）并破坏文件头之外还能读出整表：把坏文件头改成非数据库字节会整库读不出，
    # 所以只破坏尾部页面，让 SQLite 仍能读出前面的行。
    d = tmp_path / "salv"
    d.mkdir()
    pam = d / "pam.db"
    DB(pam).close()  # 建好新库结构（含外库），下面另造坏旧库
    bad = d / "pam.db.corrupt-test"
    c = sqlite3.connect(bad)
    c.executescript("""
      CREATE TABLE observations(id TEXT PRIMARY KEY, source TEXT NOT NULL, kind TEXT NOT NULL, observed_at REAL NOT NULL,
        entities TEXT NOT NULL DEFAULT '[]', raw_ref TEXT, device_id TEXT, content_hash TEXT NOT NULL UNIQUE, created_at REAL NOT NULL);
      CREATE TABLE observation_bodies(obs_id TEXT PRIMARY KEY, text TEXT NOT NULL);
      CREATE TABLE ingest_sources(source TEXT PRIMARY KEY, platform TEXT NOT NULL, origin TEXT NOT NULL, items_count INTEGER NOT NULL DEFAULT 0,
        created_at REAL NOT NULL, updated_at REAL NOT NULL);
      CREATE TABLE agent_ingest_files(path TEXT PRIMARY KEY, source_id TEXT NOT NULL, agent TEXT NOT NULL, size INTEGER NOT NULL DEFAULT 0,
        mtime REAL NOT NULL DEFAULT 0, offset INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT '{}', closed INTEGER NOT NULL DEFAULT 0,
        observations INTEGER NOT NULL DEFAULT 0, error TEXT, seen_at REAL NOT NULL, updated_at REAL NOT NULL);
    """)
    c.execute("INSERT INTO observations(id,source,kind,observed_at,content_hash,created_at) VALUES('o_main','mac.fs','k',1,'h1',1)")
    c.execute("INSERT INTO observations(id,source,kind,observed_at,content_hash,created_at) VALUES('o_agent','agent.claude_code','agent.intent',2,'h2',2)")
    c.execute("INSERT INTO observation_bodies VALUES('o_main','主库正文'),('o_agent','外库正文')")
    c.execute("INSERT INTO ingest_sources VALUES('mac.fs','macos','file',1,1,1),('agent.claude_code','core','agent_runtime',2,1,1)")
    c.execute("INSERT INTO agent_ingest_files(path,source_id,agent,seen_at,updated_at) VALUES('/tmp/a.jsonl','claude','claude',1,1)")
    c.commit()
    c.close()
    db, res = db_salvage.open_db(pam)
    try:
        # 直接调 salvage 走同一分流逻辑（open_db 的坏库来源不同，这里显式构造外库目标）
        adb = AgentSessionsDB(d / "agent_sessions.db")
        try:
            res = db_salvage.salvage(bad, db, agent_db=adb)
            assert res["copied"] >= 5 and not res["unreadable"]
            assert {r["id"] for r in db.all("SELECT id FROM observations")} == {"o_main"}
            assert {r["obs_id"] for r in db.all("SELECT obs_id FROM observation_bodies")} == {"o_main"}
            assert {r["source"] for r in db.all("SELECT source FROM ingest_sources")} == {"mac.fs"}
            assert {r["id"] for r in adb.all("SELECT id FROM agent_observations")} == {"o_agent"}
            assert {r["obs_id"] for r in adb.all("SELECT obs_id FROM agent_observation_bodies")} == {"o_agent"}
            assert {r["source"] for r in adb.all("SELECT source FROM agent_ingest_sources")} == {"agent.claude_code"}
            assert adb.one("SELECT COUNT(*) AS n FROM agent_ingest_files")["n"] == 1
        finally:
            adb.close()
    finally:
        db.close()


@pytest.mark.parametrize("fault", ["prequery", "schema", "scan", "probe", "conflict", "body_scan"])
def test_salvage_routes_only_committed_observations(monkeypatch, fault):
    """三内存库，先建正文表。读坏页或写入冲突时，未救出的记录不能留下孤立正文。"""
    seen = []

    class Source(sqlite3.Connection):
        def execute(self, sql, *args):
            seen.append(sql)
            if (sql == "SELECT id FROM observations WHERE source GLOB 'agent.*'"
                    or (fault == "schema" and sql == 'PRAGMA table_info("observations")')
                    or (fault in ("scan", "probe") and 'FROM "observations" ORDER BY rowid' in sql)
                    or (fault == "scan" and 'FROM "observations" WHERE rowid=?' in sql)
                    or (fault == "body_scan" and 'FROM "observation_bodies"' in sql)):
                raise sqlite3.DatabaseError("injected unreadable page")
            return super().execute(sql, *args)

    src = sqlite3.connect(":memory:", factory=Source)
    src.executescript("""
        CREATE TABLE observation_bodies(obs_id TEXT PRIMARY KEY, text TEXT);
        CREATE TABLE observations(id TEXT PRIMARY KEY, source TEXT, kind TEXT, observed_at REAL,
                                  content_hash TEXT, created_at REAL);
        INSERT INTO observations VALUES('agent-row','agent.cli','k',1,'duplicate',1);
        INSERT INTO observation_bodies VALUES('agent-row','body');
    """)
    db, adb = DB(Path(":memory:")), AgentSessionsDB(Path(":memory:"))
    try:
        if fault == "conflict":
            with adb.write() as conn:
                conn.execute("INSERT INTO agent_observations(id,source,kind,observed_at,content_hash,created_at)"
                             " VALUES('other','agent.cli','k',1,'duplicate',1)")
        with monkeypatch.context() as patch:
            patch.setattr(db_salvage.sqlite3, "connect", lambda *a, **kw: src)
            result = db_salvage.salvage(Path("damaged"), db, agent_db=adb)
        assert not any("source GLOB" in sql for sql in seen)
        assert db.one("SELECT COUNT(*) AS n FROM observations")["n"] == 0
        assert db.one("SELECT COUNT(*) AS n FROM observation_bodies")["n"] == 0
        joined = adb.all("SELECT id, text FROM agent_observations JOIN agent_observation_bodies ON id=obs_id")
        assert adb.one("SELECT COUNT(*) AS n FROM agent_observation_bodies")["n"] == len(joined)
        if fault in ("prequery", "probe"):
            assert [(r["id"], r["text"]) for r in joined] == [("agent-row", "body")]
            assert result["copied"] == 2 and result["lost"] == 0
        else:
            assert not joined
            assert result["copied"] == 0
            if fault == "body_scan":
                assert result["lost"] == 1 and result["tables"] == {"observations": 1}
        if fault == "prequery":
            assert result["unreadable"] == []
        else:
            if fault == "conflict":
                assert result["tables"] == {"observations": 1, "observation_bodies": 1}
            else:
                assert ("observation_bodies" if fault == "body_scan" else "observations") in result["unreadable"]
            report = dict(result, ok=result["copied"] > 0)
            assert "没有发现丢失" not in db_salvage.note_text(report, False)
            assert "No data loss" not in db_salvage.note_text(report, False, lang="en")
    finally:
        db.close()
        adb.close()


def test_salvage_rejects_unjoinable_null_ids_and_counts_inline_body_conflicts(tmp_path):
    bad = tmp_path / "damaged"
    src = sqlite3.connect(bad)
    src.executescript("""
        CREATE TABLE observations(id TEXT PRIMARY KEY, source TEXT, kind TEXT, observed_at REAL,
                                  content_hash TEXT, created_at REAL, text TEXT);
        CREATE TABLE observation_bodies(obs_id TEXT PRIMARY KEY, text TEXT);
        INSERT INTO observations VALUES(NULL,'mac.fs','k',1,'h1',1,'invalid'),
                                       (NULL,'agent.cli','k',1,'h2',1,'invalid'),
                                       ('v1','agent.cli','k',1,'h3',1,'new'),
                                       ('ok','mac.fs','k',1,'h4',1,'kept');
        INSERT INTO observation_bodies VALUES(NULL,'one'),(NULL,'two');
    """)
    src.close()
    db, adb = DB(Path(":memory:")), AgentSessionsDB(Path(":memory:"))
    try:
        with adb.write() as conn:
            conn.execute("INSERT INTO agent_observation_bodies VALUES('v1','stale')")
        result = db_salvage.salvage(bad, db, agent_db=adb)
        assert result["tables"] == {"observations": 3, "observation_bodies": 2}
        assert result["lost"] == 5 and result["copied"] == 1
        assert db.one("SELECT text FROM observations JOIN observation_bodies ON id=obs_id")["text"] == "kept"
        for target, prefix in ((db, ""), (adb, "agent_")):
            assert not target.all(f"SELECT 1 FROM {prefix}observation_bodies WHERE obs_id IS NULL")
            assert not target.all(f"SELECT 1 FROM {prefix}observations WHERE id IS NULL")
        assert not adb.all("SELECT 1 FROM agent_observations JOIN agent_observation_bodies ON id=obs_id")
        report = dict(result, ok=result["copied"] > 0)
        assert "没有发现丢失" not in db_salvage.note_text(report, False)
        assert "No data loss was detected" not in db_salvage.note_text(report, False, lang="en")
    finally:
        db.close()
        adb.close()


def test_salvage_three_memory_db_honesty_for_conflict_missing_body_and_empty_id(monkeypatch):
    """红队三内存库严格回归：错配正文 / 缺正文 / 空串 ID 的 copied、lost、unreadable、JOIN、note_text 全部诚实。"""

    def run(script, prepare=None):
        src = sqlite3.connect(":memory:")
        src.executescript(script)
        db, adb = DB(Path(":memory:")), AgentSessionsDB(Path(":memory:"))
        if prepare is not None:
            prepare(db, adb)
        try:
            with monkeypatch.context() as patch:
                patch.setattr(db_salvage.sqlite3, "connect", lambda *a, **kw: src)
                result = db_salvage.salvage(Path("damaged"), db, agent_db=adb)
            return result, db, adb
        finally:
            src.close()

    def honest_note(result):
        report = dict(result, ok=result["copied"] > 0)
        zh = db_salvage.note_text(report, False)
        en = db_salvage.note_text(report, False, lang="en")
        assert "没有发现丢失" not in zh
        assert "No data loss was detected" not in en
        return zh, en

    # A：目标外库已有同 ID 的 stale 正文，源库是含 new 的旧式内联记录 → 必须删掉冲突新父行，绝不留错配。
    def _seed_stale_body(db, adb):
        with adb.write() as c:
            c.execute("INSERT INTO agent_observation_bodies VALUES('v1','stale')")

    result, db, adb = run("""
        CREATE TABLE observations(id TEXT PRIMARY KEY, source TEXT, kind TEXT, observed_at REAL,
                                  content_hash TEXT, created_at REAL, text TEXT);
        INSERT INTO observations VALUES('v1','agent.cli','k',1,'h3',1,'new'),
                                       ('ok','mac.fs','k',1,'h4',1,'kept');
    """, prepare=_seed_stale_body)
    try:
        assert result["copied"] == 1 and result["lost"] == 1
        assert result["unreadable"] == [] and result["tables"] == {"observations": 1}
        assert db.all("SELECT id, text FROM observations JOIN observation_bodies ON id=obs_id") == [
            {"id": "ok", "text": "kept"}]
        assert adb.all("SELECT id, text FROM agent_observations JOIN agent_observation_bodies ON id=obs_id") == []
        assert adb.one("SELECT COUNT(*) AS n FROM agent_observations WHERE id='v1'")["n"] == 0
        zh, en = honest_note(result)
        assert "有 1 条读不出来丢了" in zh and "Lost records: 1" in en
    finally:
        db.close()
        adb.close()

    # B：分表源库只有父记录、正文表为空 → 反向核对删除孤儿父行并计 lost，绝不报 lost=0。
    result, db, adb = run("""
        CREATE TABLE observations(id TEXT PRIMARY KEY, source TEXT, kind TEXT, observed_at REAL,
                                  content_hash TEXT, created_at REAL);
        CREATE TABLE observation_bodies(obs_id TEXT PRIMARY KEY, text TEXT);
        INSERT INTO observations VALUES('v1','agent.cli','k',1,'h3',1);
    """)
    try:
        assert result["copied"] == 0 and result["lost"] == 1
        assert result["unreadable"] == [] and result["tables"] == {"observations": 1}
        assert adb.one("SELECT COUNT(*) AS n FROM agent_observations")["n"] == 0
        assert adb.all("SELECT id, text FROM agent_observations JOIN agent_observation_bodies ON id=obs_id") == []
        zh, en = honest_note(result)
        assert "没能抢救出内容" in zh and "有 1 条读不出来丢了" in zh
        assert "could not recover" in en and "Lost records: 1" in en
    finally:
        db.close()
        adb.close()

    # C：旧式内联记录 ID 为空字符串 "" → 与 NULL 同样丢弃并计 lost，绝不写进父表。
    result, db, adb = run("""
        CREATE TABLE observations(id TEXT PRIMARY KEY, source TEXT, kind TEXT, observed_at REAL,
                                  content_hash TEXT, created_at REAL, text TEXT);
        INSERT INTO observations VALUES('','agent.cli','k',1,'h3',1,'new');
    """)
    try:
        assert result["copied"] == 0 and result["lost"] == 1
        assert result["unreadable"] == [] and result["tables"] == {"observations": 1}
        assert adb.one("SELECT COUNT(*) AS n FROM agent_observations")["n"] == 0
        assert adb.one("SELECT COUNT(*) AS n FROM agent_observation_bodies")["n"] == 0
        assert adb.all("SELECT id, text FROM agent_observations JOIN agent_observation_bodies ON id=obs_id") == []
        zh, en = honest_note(result)
        assert "有 1 条读不出来丢了" in zh and "Lost records: 1" in en
    finally:
        db.close()
        adb.close()


def _observation_source(c, rows, *, prefix="", inline=False, body_table=True):
    parent, body = prefix + "observations", prefix + "observation_bodies"
    c.execute(f"CREATE TABLE {parent}(id TEXT PRIMARY KEY, source TEXT, kind TEXT, observed_at REAL,"
              f" content_hash TEXT, created_at REAL{', text TEXT' if inline else ''})")
    if not inline and body_table:
        c.execute(f"CREATE TABLE {body}(obs_id TEXT PRIMARY KEY, text TEXT)")
    for oid, source, digest, text in rows:
        if inline:
            c.execute(f"INSERT INTO {parent} VALUES(?,?,'k',1,?,1,?)", (oid, source, digest, text))
        else:
            c.execute(f"INSERT INTO {parent} VALUES(?,?,'k',1,?,1)", (oid, source, digest))
            if body_table and text is not None:
                c.execute(f"INSERT INTO {body} VALUES(?,?)", (oid, text))


@pytest.mark.parametrize(("text", "lost", "reason"), [(None, 1, "missing_body"), ("new", 2, "body_conflict")])
def test_salvage_split_cannot_adopt_stale_body(tmp_path, text, lost, reason):
    bad = tmp_path / "damaged"
    with closing(sqlite3.connect(bad, isolation_level=None)) as c:
        _observation_source(c, [("v1", "agent.cli", "h3", text)])
    with closing(DB(tmp_path / "pam.db")) as db:
        with closing(AgentSessionsDB(tmp_path / AS.AGENT_DB_NAME)) as adb:
            with adb.write() as c:
                c.execute("INSERT INTO agent_observation_bodies VALUES('v1','stale')")
        # 与 open_db 一致，由 salvage 自行打开、复用已有的外库。
        result = db_salvage.salvage(bad, db)
        assert db.all("SELECT id FROM observations") == []
        assert db.all("SELECT obs_id FROM observation_bodies") == []
    with closing(AgentSessionsDB(tmp_path / AS.AGENT_DB_NAME)) as adb:
        assert adb.all("SELECT id FROM agent_observations") == []
        assert adb.all("SELECT id,text FROM agent_observations JOIN agent_observation_bodies ON id=obs_id") == []
        assert adb.all("SELECT obs_id,text FROM agent_observation_bodies") == [{"obs_id": "v1", "text": "stale"}]
    assert (result["copied"], result["lost"], result["unreadable"]) == (0, lost, [])
    assert result["tables"] == ({"observations": 1} if text is None else {"observations": 1, "observation_bodies": 1})
    assert result["errors"] == {f"observations.{reason}": 1}
    report = dict(result, ok=result["copied"] > 0, file=bad.name)
    zh = db_salvage.note_text(report, False)
    en = db_salvage.note_text(report, False, lang="en")
    assert f"有 {lost} 条读不出来丢了" in zh and "没有发现丢失" not in zh
    assert f"Lost records: {lost}." in en and "No data loss" not in en


def test_salvage_requires_missing_split_table_for_both_destinations(tmp_path):
    bad = tmp_path / "damaged"
    with closing(sqlite3.connect(bad, isolation_level=None)) as c:
        _observation_source(c, [("a", "agent.cli", "h1", None), ("b", "mac.fs", "h2", None)], body_table=False)
    with closing(DB(Path(":memory:"))) as db, closing(AgentSessionsDB(Path(":memory:"))) as adb:
        result = db_salvage.salvage(bad, db, agent_db=adb)
        assert (result["copied"], result["lost"]) == (0, 2)
        assert result["tables"] == {"observations": 2}
        assert result["unreadable"] == ["observation_bodies"]
        assert result["errors"] == {"observations.missing_body": 2}
        for target, prefix in ((db, ""), (adb, "agent_")):
            assert target.all(f"SELECT id FROM {prefix}observations") == []
            assert target.all(f"SELECT obs_id FROM {prefix}observation_bodies") == []


def test_open_agent_db_rejects_body_only_salvage(tmp_path):
    path = tmp_path / AS.AGENT_DB_NAME
    with closing(sqlite3.connect(path, isolation_level=None)) as c:
        c.execute("CREATE TABLE agent_observation_bodies(obs_id TEXT PRIMARY KEY, text TEXT)")
        c.execute("INSERT INTO agent_observation_bodies VALUES('orphan','no parent')")
    adb, result = db_salvage.open_agent_db(path)
    with closing(adb):
        assert result["ok"] is False
        assert (result["copied"], result["lost"]) == (0, 1)
        assert result["tables"] == {"agent_observation_bodies": 1}
        assert adb.all("SELECT id FROM agent_observations") == []
        assert adb.all("SELECT obs_id FROM agent_observation_bodies") == []


def test_primary_salvage_quarantines_body_only_external_before_writable_open(tmp_path):
    pam, agent = tmp_path / "pam.db", tmp_path / AS.AGENT_DB_NAME
    pam.write_bytes(b"damaged header")
    with closing(sqlite3.connect(agent, isolation_level=None)) as c:
        c.execute("CREATE TABLE agent_observation_bodies(obs_id TEXT PRIMARY KEY, text TEXT)")
        c.execute("INSERT INTO agent_observation_bodies VALUES('orphan', 'recoverable')")
    db, report = db_salvage.open_db(pam)
    with closing(db):
        external = report["agent_sessions"]
        assert external["lost"] == 1 and external["copied"] == 0
        assert json.loads(db.kv_get(db_salvage.SALVAGE_KV))["agent_sessions"] == external
        with closing(sqlite3.connect(tmp_path / external["file"])) as old:
            assert old.execute("PRAGMA user_version").fetchone() == (0,)
            assert old.execute("SELECT text FROM agent_observation_bodies").fetchone() == ("recoverable",)
        with closing(AgentSessionsDB(agent)) as adb:
            assert not adb.all("SELECT * FROM agent_observation_bodies")


def test_salvage_mixed_bodies_and_ambiguous_parent_ids(tmp_path):
    bad = tmp_path / "mixed"
    with closing(sqlite3.connect(bad)) as c:
        c.executescript("""
            CREATE TABLE observations(id TEXT,source TEXT,kind TEXT,observed_at REAL,content_hash TEXT,created_at REAL,text TEXT);
            CREATE TABLE observation_bodies(obs_id TEXT PRIMARY KEY,text TEXT);
            INSERT INTO observations VALUES('x','mac.fs','k',1,'1',1,NULL),('y','agent.cli','k',1,'2',1,'old'),
              ('z','mac.fs','k',1,'3',1,'inline'),('dupe','mac.fs','k',1,'4',1,NULL),('dupe','agent.cli','k',1,'5',1,NULL);
            INSERT INTO observation_bodies VALUES('x','split'),('y','new'),('dupe','ambiguous');
        """)
    with closing(DB(Path(":memory:"))) as db, closing(AgentSessionsDB(Path(":memory:"))) as adb:
        result = db_salvage.salvage(bad, db, agent_db=adb)
        assert result["copied"] == 5 and result["lost"] == 3
        assert result["errors"] == {"observations.ambiguous_id": 1, "observations.inline_body_conflict": 1}
        assert db.all("SELECT text FROM observation_bodies ORDER BY obs_id") == [{"text": "split"}, {"text": "inline"}]
        assert adb.all("SELECT text FROM agent_observation_bodies") == [{"text": "new"}]


def test_salvage_same_id_keeps_normal_and_agent_bodies_separate(tmp_path):
    bad = tmp_path / "damaged"
    with closing(sqlite3.connect(bad, isolation_level=None)) as c:
        _observation_source(c, [("same", "mac.fs", "h1", "normal")])
        _observation_source(c, [("same", "agent.cli", "h2", "agent")], prefix="agent_")
    with closing(DB(Path(":memory:"))) as db, closing(AgentSessionsDB(Path(":memory:"))) as adb:
        result = db_salvage.salvage(bad, db, agent_db=adb)
        assert (result["copied"], result["lost"], result["tables"], result["unreadable"]) == (4, 0, {}, [])
        assert db.all("SELECT id,text FROM observations JOIN observation_bodies ON id=obs_id") == [
            {"id": "same", "text": "normal"}]
        assert adb.all("SELECT id,text FROM agent_observations JOIN agent_observation_bodies ON id=obs_id") == [
            {"id": "same", "text": "agent"}]


def test_salvage_single_target_inline_collision_preserves_original_pair(tmp_path):
    bad = tmp_path / "damaged"
    with closing(sqlite3.connect(bad, isolation_level=None)) as c:
        _observation_source(c, [("same", "agent.cli", "new-hash", "new")], prefix="agent_", inline=True)
    with closing(AgentSessionsDB(Path(":memory:"))) as adb:
        with adb.write() as c:
            c.execute("INSERT INTO agent_observations(id,source,kind,observed_at,content_hash,created_at)"
                      " VALUES('same','agent.old','k',1,'old-hash',1)")
            c.execute("INSERT INTO agent_observation_bodies VALUES('same','original')")
            c.execute("""CREATE TEMP TRIGGER reject_any_body BEFORE INSERT ON agent_observation_bodies
                         BEGIN SELECT RAISE(ABORT,'should never attempt body'); END""")
        result = db_salvage.salvage(bad, adb)
        assert (result["copied"], result["lost"], result["tables"]) == (0, 1, {"agent_observations": 1})
        assert adb.all("SELECT id,source,content_hash,text FROM agent_observations JOIN agent_observation_bodies ON id=obs_id") == [
            {"id": "same", "source": "agent.old", "content_hash": "old-hash", "text": "original"}]


@pytest.mark.parametrize("inline", [True, False])
def test_salvage_body_exception_rolls_back_batch_preserves_progress(tmp_path, monkeypatch, inline, caplog):
    path = tmp_path / AS.AGENT_DB_NAME
    with closing(sqlite3.connect(path, isolation_level=None)) as c:
        _observation_source(c, [(oid, "agent.cli", oid, "text-" + oid) for oid in ("a", "b", "c", "fail")],
                            prefix="agent_", inline=inline)
    monkeypatch.setattr(db_salvage, "SALVAGE_BATCH", 2)
    init = AgentSessionsDB.__init__

    def install_trigger(self, target):
        init(self, target)
        with self.write() as c:
            c.execute("""CREATE TEMP TRIGGER fail_body BEFORE INSERT ON agent_observation_bodies
                         WHEN NEW.obs_id='fail' BEGIN SELECT RAISE(ABORT,'real body write failure'); END""")

    monkeypatch.setattr(AgentSessionsDB, "__init__", install_trigger)
    with caplog.at_level(logging.ERROR, logger="pam.db_salvage"):
        adb, result = db_salvage.open_agent_db(path)
    with closing(adb):
        assert result["ok"] is True and result["error"] == "IntegrityError"
        assert "real body write failure" in caplog.text
        assert result["unreadable"] == ["*"]
        assert (result["copied"], result["lost"]) == ((2, 2) if inline else (4, 4))
        assert result["tables"] == ({"agent_observations": 2} if inline else
                                    {"agent_observations": 2, "agent_observation_bodies": 2})
        assert adb.all("SELECT id FROM agent_observations ORDER BY id") == [{"id": "a"}, {"id": "b"}]
        assert adb.all("SELECT obs_id,text FROM agent_observation_bodies ORDER BY obs_id") == [
            {"obs_id": "a", "text": "text-a"}, {"obs_id": "b", "text": "text-b"}]
        assert "没有发现丢失" not in db_salvage.note_text(result, False)
        assert "No data loss" not in db_salvage.note_text(result, False, lang="en")


# ---------------------------------------------------------------- 7) 远端 usage / Codex pending / local_worker 截断
def test_remote_usage_sources_and_codex_pending_and_local_worker_truncation(tmp_path, monkeypatch):
    # Gemini / Cursor / Copilot 明确 usage 字段都写进 usage_rounds
    st: dict = {}
    parse.parse_json_doc("gemini", {
        "sessionId": "g1", "startTime": "2026-01-27T08:33:15Z", "model": "gemini-2.5-flash",
        "messages": [{"id": "m1", "type": "gemini", "timestamp": "2026-01-27T08:33:18Z", "content": "x",
                      "tokens": {"input": 1000, "output": 20, "cached": 200, "thoughts": 5}}]}, st)
    assert st["usage_rounds"] and st["usage_rounds"][0][3][:5] == [800, 200, 0, 25, 5]

    st = {}
    parse.parse_line("cursor", {"role": "assistant", "timestamp": "2026-09-02T10:00:20Z",
                                "message": {"id": "m1", "content": "x", "model": "claude-sonnet-4-5",
                                            "usage": {"input_tokens": 1800, "output_tokens": 260}}}, st)
    assert st["usage_rounds"] and st["usage_rounds"][0][3][0] == 1800

    st = {}
    parse.parse_line("copilot", {"type": "session.start", "timestamp": "2026-09-02T10:00:00Z",
                                 "data": {"sessionId": "c1", "cwd": "/x"}}, st)
    parse.parse_line("copilot", {"type": "assistant.message", "timestamp": "2026-09-02T10:00:20Z",
                                 "data": {"content": "x", "model": "claude-sonnet-4-5",
                                          "usage": {"input_tokens": 1800, "output_tokens": 260}}}, st)
    assert st["usage_rounds"] and st["usage_rounds"][0][2] == "claude-sonnet-4-5"

    # Codex pending 配对：先到的 token_usage_record 由后面的同 total token_count 配对，不双算
    def counts(en_in, en_cached, en_out):
        return {"input_tokens": en_in, "cached_input_tokens": en_cached, "cache_write_input_tokens": 0,
                "output_tokens": en_out, "reasoning_output_tokens": 0, "total_tokens": en_in + en_out}

    ts = "2026-11-01T08:00:00Z"
    st = {}
    rows = [
        {"timestamp": ts, "type": "event_msg", "payload": {"type": "token_count", "info": {
            "total_token_usage": counts(1000, 200, 100), "last_token_usage": counts(1000, 200, 100)}}},
        {"timestamp": "2026-11-01T08:00:05Z", "type": "token_usage_record", "payload": {
            "model": "gpt-5.6", "usage": counts(2000, 400, 150), "thread_token_usage": counts(3000, 600, 250)}},
        {"timestamp": "2026-11-01T08:00:09Z", "type": "event_msg", "payload": {"type": "token_count", "info": {
            "total_token_usage": counts(3000, 600, 250), "last_token_usage": counts(2000, 400, 150)}}},
    ]
    for row in rows:
        parse.parse_line("codex", row, st)
    assert len(st["usage_rounds"]) == 2
    assert sum(r[3][0] for r in st["usage_rounds"]) == 2400 and sum(r[3][3] for r in st["usage_rounds"]) == 250

    # 未配对的 direct 在收尾（flush）时补出
    st = {}
    parse.parse_line("codex", rows[1], st)
    assert not st.get("usage_rounds")
    parse.flush(st)
    assert len(st["usage_rounds"]) == 1

    # local_worker：>MAX_SLICES 记为 usage_missing，估算标记保留
    class _Ev:
        reported = ("input", "output"); derived = (); conflicts = (); estimated = False; raw_input = None

    class _Usage:
        input = 10; cached_input = 0; cache_write = 0; output = 5; reasoning = 0; evidence = _Ev()

    class _Sl:
        model = "m"; service_tier = "standard"; long_context = False; replay_key = ""; usage = _Usage()

    sess = SimpleNamespace(source="claude", session_id="s1", started_at=1.0, ended_at=2.0, human=True, turns=1,
                           model="m", slices=[_Sl() for _ in range(local_worker.MAX_SLICES + 1)],
                           estimated=True, usage_missing=0, path=Path("/tmp/s1.jsonl"), cwd="/x")
    from pam.annual_report import parsers as ar_parsers

    monkeypatch.setattr(ar_parsers, "iter_files", lambda *a, **k: [(BY_ID["claude"], Path("/tmp/s1.jsonl"))])
    monkeypatch.setattr(ar_parsers, "parse_file_with_status", lambda *a, **k: ([sess], False))
    out = local_worker.scan_local(tmp_path, year=YEAR, timezone="UTC", identity_secret="0123456789abcdef" * 2,
                                  sources=["claude"])
    doc = out["sessions"][0]
    assert len(doc["slices"]) == local_worker.MAX_SLICES
    assert doc["usage_missing"] == 1 and doc["estimated"] is True


class _NodeConn:
    def __init__(self, nid):
        self.node_ids = {nid}
        self.who = {"node_id": nid}


async def test_remote_whole_json_backfill_resets_offset_and_state(app, tmp_path):
    import base64
    import zlib

    from pam.entry.rpc import Rpc

    home = tmp_path / "agent-home"
    path = home / ".gemini/tmp/h/chats/session-bf.json"
    path.parent.mkdir(parents=True)
    doc = {"sessionId": "gem-bf", "startTime": "2026-05-01T10:00:00Z", "model": "gemini-2.5-flash",
           "messages": [{"id": "u1", "type": "user", "timestamp": "2026-05-01T10:00:00Z", "content": "hi"},
                        {"id": "m1", "type": "gemini", "timestamp": "2026-05-01T10:00:05Z", "content": "ok",
                         "model": "gemini-2.5-flash",
                         "tokens": {"input": 1000, "output": 20, "cached": 200, "thoughts": 5}}]}
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    st = path.stat()
    dev = "mac-bf"
    ai = mk(app, AgentIngest, h=tmp_path / "core-home", plat="mac")
    ai._save({**ai.settings(), "local": False})
    app.agent_ingest = ai
    rpc = Rpc(app, background=lambda c: None)
    await rpc.call("agents.ingest.plan", {"device_id": dev, "platform": "macos", "home": str(home)}, _NodeConn(dev))
    info = {"source": "gemini", "path": str(path), "size": st.st_size, "mtime": st.st_mtime}
    want = (await rpc.call("agents.ingest.diff", {"device_id": dev, "files": [info]}, _NodeConn(dev)))["want"]
    assert want and want[0]["whole"] is True

    def zipped():
        c = zlib.compressobj(6, zlib.DEFLATED, -15)
        return base64.b64encode(c.compress(path.read_bytes()) + c.flush()).decode()

    await rpc.call("agents.ingest.push", {"device_id": dev, "files": [{**info, "z": zipped()}]}, _NodeConn(dev))
    row = app.agent_db.one("SELECT state, offset FROM agent_ingest_files WHERE path=?", (f"node:{dev}:{path}",))
    old_state = json.loads(row["state"])
    assert old_state.get("usage_rounds")
    # 模拟旧水位：有 offset/eof、没有 usage_rounds 且 usage_ver 落在旧版本
    old_state.pop("usage_rounds", None)
    old_state["usage_ver"] = 0
    old_state["eof"] = True
    with app.agent_db.write() as c:
        c.execute("UPDATE agent_ingest_files SET state=? WHERE path=?", (json.dumps(old_state, ensure_ascii=False), f"node:{dev}:{path}"))
    want2 = (await rpc.call("agents.ingest.diff", {"device_id": dev, "files": [info]}, _NodeConn(dev)))["want"]
    assert want2 and want2[0]["whole"] is True
    await rpc.call("agents.ingest.push", {"device_id": dev, "files": [{**info, "z": zipped()}]}, _NodeConn(dev))
    new_state = json.loads(app.agent_db.one("SELECT state FROM agent_ingest_files WHERE path=?", (f"node:{dev}:{path}",))["state"])
    assert new_state.get("usage_rounds") and new_state.get("usage_ver") == parse.USAGE_VER
    assert new_state["usage_rounds"][0][3][:5] == [800, 200, 0, 25, 5]
