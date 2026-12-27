"""W4-T2: 远端水位快照绑定、_remember 不再回采、cache=False 与读失败 fail closed。"""
from __future__ import annotations

import copy
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from pam.annual_report import census as census_mod
from pam.annual_report import rpc
from pam.annual_report.familiar_context import FamiliarContext
from pam.annual_report.parsers import familiar as familiar_parser


def _census(watermark: str = "rem:n=1,u=100.000,r=1,rev=0") -> dict:
    return {
        "schema": "pam.annual_report.census/1",
        "censused_with": census_mod.CENSUS_VERSION,
        "year": 2026, "timezone": "Asia/Shanghai", "language": "zh",
        "generated_at": "2026-12-20T10:00:00+08:00", "empty": False,
        "tokens": {"total": 100}, "cost": {"usd": 0.1},
        "sessions": {"total": 1, "human": 1, "spawned": 0},
        "projects": {"count": 0, "top": [], "identity_schema": census_mod.PROJECT_IDENTITY_SCHEMA},
        "activity": {"busiest_day": None, "latest_night": None},
        "scan": {"agents": [], "source_policy": {"complete": True, "disabled": []},
                 "remote_watermark": watermark, "remote_read_failed": False},
    }


def _simple_app(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path / "data", language="zh"))


def test_remember_binds_census_scan_watermark_without_resampling(tmp_path, monkeypatch):
    app = _simple_app(tmp_path)
    calls = []

    def forbid(*args, **kwargs):
        calls.append(1)
        raise AssertionError("_remember 绝不能回采当前远端水位")

    monkeypatch.setattr(rpc, "_remote_data_watermark", forbid)
    data = _census("rem:n=1,u=100.000,r=1,rev=0")
    rpc._remember(app, {}, census=data, narrative={}, semantic={}, themes={}, angles={},
                  labels=[], art={"artifact_id": "art_1"}, lang="zh", year=2026,
                  generated_at="2026-12-20T10:00:00+08:00", meta={})
    state = rpc.load_state(app)
    assert calls == []
    assert state["remote_watermark"] == "rem:n=1,u=100.000,r=1,rev=0"
    assert state["census"]["scan"]["remote_watermark"] == "rem:n=1,u=100.000,r=1,rev=0"


def test_remember_falls_back_to_state_watermark_when_census_has_none(tmp_path, monkeypatch):
    app = _simple_app(tmp_path)
    monkeypatch.setattr(rpc, "_remote_data_watermark",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不得回采")))
    data = _census("bound-ignored")
    data["scan"].pop("remote_watermark")
    rpc._remember(app, {"remote_watermark": "orig-watermark"}, census=data, narrative={},
                  semantic={}, themes={}, angles={}, labels=[], art={"artifact_id": "art_1"},
                  lang="zh", year=2026, generated_at="", meta={})
    assert rpc.load_state(app)["remote_watermark"] == "orig-watermark"


def test_remember_uses_explicit_original_watermark_for_reangle(tmp_path, monkeypatch):
    app = _simple_app(tmp_path)
    monkeypatch.setattr(rpc, "_remote_data_watermark",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不得回采")))
    data = _census("new-bound")
    rpc._remember(app, {"remote_watermark": "orig-watermark"}, census=data, narrative={},
                  semantic={}, themes={}, angles={}, labels=[], art={"artifact_id": "art_1"},
                  lang="zh", year=2026, generated_at="", meta={}, remote_watermark="orig-watermark")
    assert rpc.load_state(app)["remote_watermark"] == "orig-watermark"


def _fake_scan_module(scan_impl):
    return SimpleNamespace(
        scan=scan_impl,
        CENSUS_VERSION=census_mod.CENSUS_VERSION,
        census_is_current=census_mod.census_is_current,
    )


def _state_app(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        cfg=SimpleNamespace(data_dir=tmp_path / "data", language="zh"),
        db=SimpleNamespace(path=tmp_path / "pam.db"),
    )


def test_census_of_reuses_bound_watermark_then_rescans_on_new_remote(tmp_path, monkeypatch):
    app = _state_app(tmp_path)
    wm = {"value": "rem:n=1,u=100.000,r=1,rev=0"}
    calls = []
    fresh = _census("rem:n=2,u=200.000,r=2,rev=1")
    fresh["scan"]["remote_read_failed"] = False

    def fake_scan(**kwargs):
        calls.append(dict(kwargs))
        return copy.deepcopy(fresh)

    monkeypatch.setattr(rpc, "_remote_data_watermark", lambda app_, year: wm["value"])
    monkeypatch.setattr(rpc, "_module", lambda name: _fake_scan_module(fake_scan) if name == "census" else None)
    state = {
        "year": 2026,
        "remote_watermark": "rem:n=1,u=100.000,r=1,rev=0",
        "census": _census("rem:n=1,u=100.000,r=1,rev=0"),
    }
    got, meta = rpc._census_of(app, state, force=False, year=2026, lang="zh", ctx=None)
    assert meta["reused"] is True and calls == []
    assert got["scan"]["remote_watermark"] == "rem:n=1,u=100.000,r=1,rev=0"

    wm["value"] = "rem:n=2,u=200.000,r=2,rev=1"
    got2, meta2 = rpc._census_of(app, state, force=False, year=2026, lang="zh", ctx=None)
    assert meta2["rescanned"] is True and meta2["reason"] == "remote_sync"
    assert len(calls) == 1
    assert got2["scan"]["remote_watermark"] == "rem:n=2,u=200.000,r=2,rev=1"


def test_force_scan_uses_bypass_cache_and_keeps_cache_behavior(tmp_path, monkeypatch):
    app = _state_app(tmp_path)
    calls = []

    def fake_scan(**kwargs):
        calls.append(dict(kwargs))
        return _census("rem:n=1,u=100.000,r=1,rev=0")

    monkeypatch.setattr(rpc, "_remote_data_watermark", lambda app_, year: "rem:n=1,u=100.000,r=1,rev=0")
    monkeypatch.setattr(rpc, "_wake_remote_sync", lambda app_: None)
    monkeypatch.setattr(rpc, "_module", lambda name: _fake_scan_module(fake_scan) if name == "census" else None)
    state = {"year": 2026, "remote_watermark": "rem:n=1,u=100.000,r=1,rev=0",
             "census": _census()}
    got, meta = rpc._census_of(app, state, force=True, year=2026, lang="zh", ctx=None)
    assert meta["rescanned"] is True and got["censused_with"] == census_mod.CENSUS_VERSION
    assert calls and calls[0].get("bypass_cache") is True
    assert calls[0].get("cache") is not False


def test_remote_watermark_read_failure_is_explicit_and_never_empty(tmp_path, monkeypatch):
    bad = tmp_path / "pam.db"
    bad.write_bytes(b"not a sqlite database at all")
    assert familiar_parser.remote_watermark(bad) == familiar_parser.REMOTE_READ_ERROR
    snapshot = familiar_parser.read_remote_snapshot(
        bad, year=2026, tz=None, disabled=frozenset(), device_off=frozenset(), local=set())
    assert snapshot.read_failed is True
    assert snapshot.watermark == familiar_parser.REMOTE_READ_ERROR
    assert snapshot.sessions == []

    empty = tmp_path / "empty.db"
    assert familiar_parser.remote_watermark(empty) == ""
    empty_snap = familiar_parser.read_remote_snapshot(
        empty, year=2026, tz=None, disabled=frozenset(), device_off=frozenset(), local=set())
    assert empty_snap.read_failed is False and empty_snap.watermark == ""

    # rpc._remote_data_watermark 读失败返回显式错误标记，不把未知当空数据。
    class _BoomDB:
        path = tmp_path / "pam.db"

        def kv_scan(self, prefix):
            raise sqlite3.DatabaseError("boom")

    fake_app = SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path, language="zh"), db=_BoomDB())
    assert rpc._remote_data_watermark(fake_app, 2026) == familiar_parser.REMOTE_READ_ERROR


def test_census_of_fails_closed_when_remote_read_failed(tmp_path, monkeypatch):
    app = _state_app(tmp_path)
    fresh = _census(familiar_parser.REMOTE_READ_ERROR)
    fresh["scan"]["remote_read_failed"] = True

    def fake_scan(**kwargs):
        return copy.deepcopy(fresh)

    monkeypatch.setattr(rpc, "_remote_data_watermark", lambda app_, year: familiar_parser.REMOTE_READ_ERROR)
    monkeypatch.setattr(rpc, "_wake_remote_sync", lambda app_: None)
    monkeypatch.setattr(rpc, "_module", lambda name: _fake_scan_module(fake_scan) if name == "census" else None)
    state = {"year": 2026, "remote_watermark": "rem:n=1,u=100.000,r=1,rev=0", "census": _census()}
    with pytest.raises(rpc.CensusBlocked):
        rpc._census_of(app, state, force=False, year=2026, lang="zh", ctx=None)


def test_scan_records_remote_read_failure_flag_and_watermark(tmp_path, monkeypatch):
    empty = tmp_path / "empty-home"
    empty.mkdir()
    monkeypatch.setenv("PAM_AGENT_HOME", str(empty))
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    data = census_mod.scan(home=empty, year=2026, tz="UTC", workers=1, cache=False)
    assert data["scan"]["remote_read_failed"] is False
    assert data["scan"]["remote_watermark"] == ""

    bad_home = tmp_path / "bad-home"
    (bad_home / ".pam").mkdir(parents=True)
    (bad_home / ".pam" / "pam.db").write_bytes(b"not a sqlite database at all")
    monkeypatch.setenv("PAM_AGENT_HOME", str(bad_home))
    data2 = census_mod.scan(home=bad_home, year=2026, tz="UTC", workers=1, cache=False)
    assert data2["scan"]["remote_read_failed"] is True
    assert familiar_parser.REMOTE_READ_ERROR in data2["scan"]["remote_watermark"]


def test_reangle_reuses_original_state_watermark_never_resamples(tmp_path, monkeypatch):
    from .test_rpc_v33 import fake_app, install

    app = fake_app(tmp_path)
    install(monkeypatch, llm_on=False)
    assert rpc.generate(app)["ok"] is True
    state = rpc.load_state(app)
    state["remote_watermark"] = "rem:n=4,u=100.000,r=1,rev=3"
    rpc.save_state(app, state)
    seen: list[str | None] = []
    original = rpc._remember

    def spy(app_, state_, **kwargs):
        seen.append(kwargs.get("remote_watermark"))
        return original(app_, state_, **kwargs)

    monkeypatch.setattr(rpc, "_remember", spy)
    monkeypatch.setattr(rpc, "_remote_data_watermark",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("reangle 不得回采水位")))
    out = rpc.reangle(app, angle="roast")
    assert out["ok"] is True
    assert seen and seen[-1] == "rem:n=4,u=100.000,r=1,rev=3"
    assert rpc.load_state(app)["remote_watermark"] == "rem:n=4,u=100.000,r=1,rev=3"


def test_scan_uses_provided_remote_snapshot_without_rereading(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("PAM_AGENT_HOME", str(home))
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    snapshot = familiar_parser.RemoteSnapshot([], "n=2,u=50.000,r=0,rev=5", False, "")
    monkeypatch.setattr(familiar_parser, "read_remote_snapshot",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("已有快照不得重读")))
    data = census_mod.scan(home=home, year=2026, tz="UTC", workers=1, cache=False,
                           remote_snapshot=snapshot)
    assert data["scan"]["remote_watermark"] == "rem:n=2,u=50.000,r=0,rev=5"
    assert data["scan"]["remote_read_failed"] is False


def test_ingest_all_off_ignores_corrupt_remote_db_and_watermark(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".pam").mkdir(parents=True)
    bad = home / ".pam" / "pam.db"
    bad.write_bytes(b"not a sqlite database at all")
    monkeypatch.setenv("PAM_AGENT_HOME", str(home))
    monkeypatch.setenv("PAM_HOME", str(home / ".pam"))
    data = census_mod.scan(home=home, year=2026, tz="UTC", workers=1, cache=False,
                           ctx=FamiliarContext(ingest_all_off=True))
    assert data["scan"]["remote_read_failed"] is False
    assert data["scan"]["remote_watermark"] == ""
    assert data["tokens"]["available"] is True

    fake_app = SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path / "data", language="zh"),
                               db=SimpleNamespace(path=bad))
    assert rpc._remote_data_watermark(fake_app, 2026, all_off=True) == ""
    auto_app = SimpleNamespace(
        cfg=SimpleNamespace(data_dir=tmp_path / "data", language="zh"),
        db=SimpleNamespace(path=bad, kv_get=lambda key: None),
        ingest=SimpleNamespace(on=lambda: False, sources=lambda: []),
    )
    assert rpc._remote_data_watermark(auto_app, 2026) == ""
    usage = census_mod._scan_usage_body(
        FamiliarContext(ingest_all_off=True), home, timezone.utc, "UTC",
        datetime(2026, 6, 1, 12, tzinfo=timezone.utc))
    assert usage["ok"] is True and usage["tokens_total"] is None


def test_census_of_all_off_does_not_compare_or_fail_on_remote_watermark(tmp_path, monkeypatch):
    app = _state_app(tmp_path)
    fresh = _census("")
    fresh["scan"]["remote_read_failed"] = False

    def fake_scan(**kwargs):
        return copy.deepcopy(fresh)

    def forbid(*args, **kwargs):
        raise AssertionError("ingest_all_off 时不得回采远端水位")

    monkeypatch.setattr(rpc, "_remote_data_watermark", forbid)
    monkeypatch.setattr(rpc, "_wake_remote_sync", lambda app_: None)
    monkeypatch.setattr(rpc, "_module", lambda name: _fake_scan_module(fake_scan) if name == "census" else None)
    state = {"year": 2026, "remote_watermark": "rem:n=1,u=100.000,r=1,rev=0",
             "census": _census("rem:n=1,u=100.000,r=1,rev=0")}
    got, meta = rpc._census_of(app, state, force=True, year=2026, lang="zh",
                               ctx=FamiliarContext(ingest_all_off=True))
    assert meta["rescanned"] is True
    assert got["scan"]["remote_watermark"] == "" and got["scan"]["remote_read_failed"] is False


def test_remote_watermark_missing_pam_db_aligns_with_empty_snapshot(tmp_path):
    agent = tmp_path / "agent_sessions.db"
    conn = sqlite3.connect(agent)
    try:
        conn.executescript(
            "CREATE TABLE agent_ingest_files(path TEXT PRIMARY KEY, updated_at REAL, state TEXT);"
            "INSERT INTO agent_ingest_files(path, updated_at, state) VALUES('node:d:/a', 10.0, '{}');"
        )
        conn.commit()
    finally:
        conn.close()
    missing = tmp_path / "pam.db"
    assert familiar_parser.remote_watermark(missing, agent_db=agent) == ""
    snapshot = familiar_parser.read_remote_snapshot(
        missing, year=2026, tz=None, disabled=frozenset(), device_off=frozenset(),
        local=set(), agent_db=agent)
    assert snapshot.watermark == "" and snapshot.read_failed is False and snapshot.sessions == []


def test_usage_aggregate_snapshot_wraps_all_reads_in_one_snapshot(tmp_path):
    events: list[tuple[str, bool]] = []
    in_snapshot = {"value": False}

    class _FakeDB:
        def snapshot(self):
            class _Ctx:
                def __enter__(self_inner):
                    in_snapshot["value"] = True
                    events.append(("begin", True))
                    return self_inner

                def __exit__(self_inner, *exc):
                    events.append(("end", in_snapshot["value"]))
                    in_snapshot["value"] = False
                    return False

            return _Ctx()

        def kv_scan(self, prefix: str):
            events.append(("kv", in_snapshot["value"]))
            return []

    records, complete, watermark, failed = census_mod._usage_aggregate_snapshot_full(_FakeDB(), 2026)
    assert records == [] and complete is True and watermark == "" and failed is False
    assert events[0][0] == "begin" and events[-1][0] == "end"
    assert any(kind == "kv" for kind, _inside in events)
    assert all(inside for kind, inside in events if kind == "kv")

    conn = sqlite3.connect(tmp_path / "ro.db")
    try:
        conn.execute("CREATE TABLE kv(key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO kv VALUES('k', 'v')")
        conn.commit()
        ro = census_mod._UsageAggregateReadOnly(conn)
        with ro.snapshot():
            assert conn.in_transaction is True
            assert ro.kv_scan("k") == [("k", "v")]
        assert conn.in_transaction is False
    finally:
        conn.close()
