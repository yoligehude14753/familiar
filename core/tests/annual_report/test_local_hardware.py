"""年报本机统计与生成、换视角接线。使用临时 SQLite 库，不访问真实设备或模型。"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

import pam.annual_report as report
from pam.annual_report import hardware_v3, local_hardware, rpc
from pam.conf import config, deploy_config
from pam.model import compute_kind, llm, model_sources
from pam.runtime import capabilities
from pam.store.db import DB
from pam.tasking.bg_paid import AppUsage

from .test_v3_rpc_export import _fake_app, _install

_START = datetime.fromisoformat("2026-01-01T00:00:00+08:00").timestamp()
_NEXT = datetime.fromisoformat("2027-01-01T00:00:00+08:00").timestamp()
_LOOPBACK = deploy_config.DAHENG_QWEN_URL
_PLATFORM = f"""
[[providers]]
name = "example"
base_url = "{_LOOPBACK}"
token_file = ""
proxy = "direct"
models = ["sample"]
upstream = {{ sample = "upstream" }}
"""
_USAGE = "CREATE TABLE usage(ts REAL, dur_ms INTEGER, kind TEXT, source TEXT, source_id TEXT, model TEXT, status TEXT)"
_INSERT = "INSERT INTO usage(ts,dur_ms,kind,source,source_id,model,status) VALUES(?,?,?,?,?,?,?)"


@pytest.fixture(autouse=True)
def machine(monkeypatch):
    specs = {"chip": "Apple M4 Max", "ram_total_gb": 64, "unified_memory": True}
    monkeypatch.setattr(capabilities, "host_hardware", lambda root: specs)
    monkeypatch.setattr(compute_kind, "_managed_local_marker", lambda url: False)
    return specs


def _row(ts=_START + 3600, ms=3_600_000, kind="chat.reply", *, source="platform", sid=None, model="sample", status=None):
    return ts, ms, kind, source, sid, model, status


def _seed(root, rows, *, providers=_PLATFORM, items=()):
    if providers:
        (root / "config.toml").write_text(providers, encoding="utf-8")
    with closing(sqlite3.connect(root / "pam.db")) as db:
        db.execute("CREATE TABLE kv(key TEXT PRIMARY KEY, value TEXT)")
        db.execute(_USAGE)
        db.execute("INSERT INTO kv VALUES('models.sources',?)", (json.dumps({"items": items}),))
        db.executemany(_INSERT, rows)
        db.commit()


def _collect(root):
    return local_hardware.collect_from_data_dir(str(root), year=2026, timezone_name="Asia/Shanghai")


def test_read_only_platform_uses_upstream_merges_intervals_and_exports_only_specs(tmp_path, monkeypatch, machine):
    root = tmp_path / "local #1%readonly"
    root.mkdir()
    gpu = {"name": "NVIDIA GeForce RTX 5090 D", "vram_total_gb": 32, "serial": "private-serial"}
    machine.update(gpus=[gpu, gpu], hostname="private-host", core_id="private-id",
                   path=str(root), ip="198.51.100.10", unified_memory=False)
    _seed(root, [
        _row(kind="goal.round"), _row(_START + 5400, kind="goal.plan", model="upstream"),
        _row(_START + 7200, 1_800_000, "goal.round"), _row(_START + 87300, 900_000, "ingest.image"),
        _row(model="elsewhere"), _row(ms=None), _row(ms=0), _row(ms=-1), _row(ts=None),
        *[_row(source=source) for source in ("paid", "share_in", "share_out", "own", None)],
    ])
    before = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.iterdir()}
    connect = sqlite3.connect
    opened = []

    def read_only(database, **kwargs):
        opened.append(database)
        parts = urlsplit(database)
        assert parts.scheme == "file" and unquote(parts.path) == (root / "pam.db").as_posix()
        assert kwargs["uri"] is True and parse_qs(parts.query)["mode"] == ["ro"]
        return connect(database, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", read_only)
    monkeypatch.setattr(config, "load_config", lambda *a, **kw: pytest.fail("must not initialize config"))
    summary = _collect(root)
    assert opened
    assert {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.iterdir()} == before
    assert summary == {
        "verified": True, "device_model": "2× RTX 5090 D", "device_form": "long_box",
        "stats_range": "2026-01-01 ~ 2026-01-02", "active_days": 2, "task_count": 4,
        "dedup_gpu_hours": 2.25, "merged_intervals": 2, "top_task_kind": "goal",
        "top_task_label": "推进目标", "top_task_label_en": "goal progress", "top_task_count": 3,
        "detected_machine": {"device_model": "2× RTX 5090 D", "device_form": "long_box",
                             "gpu_count": 2, "vram_total_gb": 64, "ram_total_gb": 64, "unified_memory": False},
    }


def test_year_clips_overlaps_in_report_timezone_and_excludes_touching_intervals(tmp_path):
    _seed(tmp_path, [_row(ts) for ts in (_START, _START + 900, _NEXT + 1800, _NEXT + 3600)])
    result = _collect(tmp_path)
    assert result["stats_range"] == "2026-01-01 ~ 2026-12-31"
    assert result["task_count"] == result["active_days"] == 2
    assert result["dedup_gpu_hours"] == 0.75
    assert local_hardware.collect_from_data_dir(tmp_path, timezone_name="UTC")["task_count"] == 4


def test_days_cover_the_whole_interval_except_exclusive_midnight(tmp_path):
    _seed(tmp_path, [_row(_START + 3 * 86400, 3 * 86400_000)])
    result = _collect(tmp_path)
    assert result["stats_range"] == "2026-01-01 ~ 2026-01-03"
    assert result["active_days"] == 3 and result["dedup_gpu_hours"] == 72


def test_failed_wait_and_prior_report_calls_are_not_inference_workload(tmp_path):
    _seed(tmp_path, [_row(status="ok"), _row(_START + 7200, status="failed"),
                     _row(_START + 10800, kind="annual_report.angles")])
    result = _collect(tmp_path)
    assert result["task_count"] == result["dedup_gpu_hours"] == 1


def test_account_captures_completion_before_scheduling_write(monkeypatch):
    now = _NEXT - 1
    recorded = {}

    async def delayed_write(write, *args, **kwargs):
        nonlocal now
        now += 10
        return write(*args, **kwargs)

    def record(*args, **meta):
        recorded.update(meta)
        return 7

    monkeypatch.setattr(llm, "time", SimpleNamespace(time=lambda: now))
    monkeypatch.setattr(llm, "write_off_loop", delayed_write)
    client = llm.LLMClient.__new__(llm.LLMClient)
    client.usage = SimpleNamespace(record=record)
    provider = config.Provider("test", _LOOPBACK)
    assert asyncio.run(client._account_off_loop(provider, "sample", None, False, dur_ms=500)) == 7
    assert now > _NEXT and recorded["at"] == _NEXT - 1 and recorded["dur_ms"] == 500


def test_reads_live_wal_and_does_not_recreate_sidecars_on_a_closed_database(tmp_path):
    _seed(tmp_path, [_row()])
    path = tmp_path / "pam.db"
    with closing(sqlite3.connect(path)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        writer.execute(_INSERT, _row(_START + 7200))
        writer.commit()
        assert _collect(tmp_path)["task_count"] == 2
    before = {f.name: f.stat().st_mtime_ns for f in tmp_path.iterdir()}
    assert _collect(tmp_path)["dedup_gpu_hours"] == 2
    assert {f.name: f.stat().st_mtime_ns for f in tmp_path.iterdir()} == before


def test_platform_without_kv_keeps_configured_models_and_uses_the_borrowed_connection(tmp_path):
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(_USAGE)
        db.executemany(_INSERT, [_row(), _row(model="different")])
        provider = config.Provider("test", _LOOPBACK, models=["sample"])
        result = local_hardware.collect_from_data_dir(tmp_path, db=db, cfg=SimpleNamespace(providers=[provider]))
        assert result["task_count"] == 1
        assert db.in_transaction and db.execute("SELECT COUNT(*) FROM usage").fetchone() == (2,)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("override", [
    {"base_url": "http://198.51.100.10/v1"}, {"base_url": "http://203.0.113.20/v1"},
    {"base_url": "https://api.example.org/v1"}, {"proxy": "egress"}, {"sign": True},
    {"token_file": "example.key"}, {"key": "example"}, {"base_url": "http://127.0.0.1:9010/v1"},
])
def test_platform_rejects_remote_proxied_signed_and_unverified_endpoints(tmp_path, override):
    _seed(tmp_path, [_row()], providers="")
    provider = SimpleNamespace(**({"base_url": _LOOPBACK, "models": ["*"]} | override))
    cfg = SimpleNamespace(providers=[provider])
    assert local_hardware.collect_from_data_dir(tmp_path, cfg=cfg) is None


@pytest.mark.parametrize("sid", [None, "", "platform"])
def test_daheng_strata_is_local_only_without_an_ambiguous_tunnel(tmp_path, sid):
    model = "qwen3.8-flash-next-gyro-gyro-s"
    _seed(tmp_path, [_row(model=model, sid=sid)], providers="")
    providers, _ = deploy_config.host_providers("daheng", tunnel_ok=False)
    assert providers == [{"name": "daheng-qwen-local", "base_url": "http://127.0.0.1:18099/v1",
                          "models": [model], "token_file": ""}]
    assert local_hardware.collect_from_data_dir(tmp_path, cfg={"providers": providers})["task_count"] == 1
    providers, _ = deploy_config.host_providers("daheng", tunnel_ok=True)
    assert local_hardware.collect_from_data_dir(tmp_path, cfg={"providers": providers}) is None


@pytest.mark.parametrize("node", ["daheng", "heyi"])
@pytest.mark.parametrize("route", ["local", "tunnel"])
def test_same_model_platform_usage_keeps_the_actual_route(app, monkeypatch, node, route):
    providers, _ = deploy_config.host_providers(node, tunnel_ok=True)
    local, tunnel = (config.Provider(**p) for p in providers)
    monkeypatch.setattr(app.cfg, "providers", [local, tunnel])
    client = llm.LLMClient.__new__(llm.LLMClient)
    client.usage = AppUsage(app)
    provider = local if route == "local" else tunnel
    row = client._account(provider, deploy_config.QWEN, None, False, usage={"prompt_tokens": 100},
                          dur_ms=3_600_000, at=_START + 3600)
    assert app.db.one("SELECT source,source_id FROM usage WHERE id=?", (row,)) == {
        "source": "platform", "source_id": f"platform:{provider.name}"}
    for routes in ([local, tunnel], [local]):
        app.cfg.providers[:] = routes
        result = local_hardware.collect_local_hardware(app, year=2026, timezone_name="Asia/Shanghai")
        if route == "local":
            assert result["task_count"] == result["dedup_gpu_hours"] == 1
        else:
            assert result is None


def test_removing_tunnel_does_not_reassign_its_hour_to_local_platform(app, monkeypatch):
    model = "qwen3.8-flash-next-gyro-gyro-s"
    tunnel = config.Provider("heyi-qwen-tunnel", "http://127.0.0.1:18792/v1", models=[model])
    local = config.Provider("daheng-qwen-local", _LOOPBACK, models=[model])
    monkeypatch.setattr(app.cfg, "providers", [local, tunnel])
    client = llm.LLMClient.__new__(llm.LLMClient)
    client.usage = AppUsage(app)
    usage = {"prompt_tokens": 100, "completion_tokens": 10}
    row = client._account(tunnel, model, None, False, usage=usage, dur_ms=3_600_000, at=_START + 3600)
    saved = app.db.one("SELECT source,source_id,dur_ms,usage_details_json FROM usage WHERE id=?", (row,))
    assert saved == {"source": "platform", "source_id": "platform:heyi-qwen-tunnel", "dur_ms": 3_600_000,
                     "usage_details_json": None}
    assert local_hardware.collect_local_hardware(app) is None
    app.cfg.providers.remove(tunnel)
    assert local_hardware.collect_local_hardware(app) is None
    row = client._account(local, model, None, False, usage=usage, dur_ms=3_600_000, at=_START + 7200)
    assert app.db.one("SELECT source,source_id FROM usage WHERE id=?", (row,)) == {
        "source": "platform", "source_id": "platform:daheng-qwen-local"}
    summary = local_hardware.collect_local_hardware(app)
    assert summary["task_count"] == summary["dedup_gpu_hours"] == 1
    assert app.ledger.day_usage(_START + 7200)["platform|fg"]["calls"] == 2


def test_platform_rows_require_a_verified_source_and_its_own_model(tmp_path):
    _seed(tmp_path, [_row(sid=sid) for sid in (None, "", "platform", "platform:example",
                                                "platform:remote", "platform:gone", "example", "platform:other")])
    cfg = {"providers": [{"name": "example", "base_url": _LOOPBACK, "models": ["sample"]},
                         {"name": "other", "base_url": _LOOPBACK, "models": ["different"]}]}
    assert local_hardware.collect_from_data_dir(tmp_path, cfg=cfg)["task_count"] == 4


@pytest.mark.parametrize("cached", [None, 3])
def test_local_provider_cannot_reclaim_the_same_name_from_a_replaced_tunnel(app, monkeypatch, cached):
    client = llm.LLMClient.__new__(llm.LLMClient)
    client.usage = AppUsage(app)
    old = config.Provider("office", "http://127.0.0.1:18792/v1", models=["sample"])
    monkeypatch.setattr(app.cfg, "providers", [old])
    usage = {"prompt_tokens": 10, "completion_tokens": 2}
    if cached is not None:
        usage["prompt_tokens_details"] = {"cached_tokens": cached}
    row = client._account(old, "sample", None, False, dur_ms=3_600_000, at=_START + 3600, usage=usage)
    saved = app.db.one("SELECT source_id,cached_input_tokens,usage_details_json FROM usage WHERE id=?", (row,))
    assert saved["source_id"] == "platform:office" and saved["cached_input_tokens"] == cached
    details = json.loads(saved["usage_details_json"])
    assert details["platform_local"] is False
    assert details.get("reported", []) == ([] if cached is None else ["cached_input"])
    app.cfg.providers[:] = [config.Provider("office", _LOOPBACK, models=["sample"])]
    assert local_hardware.collect_local_hardware(app) is None
    assert local_hardware.collect_from_data_dir(app.cfg.data_dir, cfg=app.cfg) is None


@pytest.mark.parametrize("name,port", [
    ("example", 9009), ("heyi-qwen-tunnel", 18792), ("daheng-qwen-backup", 18098),
    ("upstream-qwen-tunnel", 18792), ("local-ollama", 9009), ("local-qwen", 18792),
    ("qwen-local", 18098), ("local-PeeR", 18099), ("local-Forwarder", 18099),
    ("local-RELAY", 18099), ("backup-local", 18099), ("local-proxy", 18099), ("remote-local", 18099),
    ("qwen_remote", 18099),
])
def test_platform_forwarders_exclude_same_model_even_with_engine_facts(tmp_path, name, port):
    _seed(tmp_path, [_row()], providers="")
    forwarder = config.Provider(name, f"http://127.0.0.1:{port}/v1", models=["sample"])
    local = config.Provider("daheng-qwen-local", _LOOPBACK, models=["sample"])
    assert local_hardware.collect_from_data_dir(tmp_path, cfg=SimpleNamespace(providers=[forwarder])) is None
    forwarder.engine_kind = "strata"
    assert local_hardware.collect_from_data_dir(tmp_path, cfg=SimpleNamespace(providers=[local, forwarder])) is None


@pytest.mark.parametrize("name,engine", [("local-ollama", None), ("qwen-local", None), ("example", "ollama")])
def test_platform_nonstandard_loopback_needs_positive_evidence(tmp_path, name, engine):
    _seed(tmp_path, [_row()], providers="")
    provider = config.Provider(name, "http://127.0.0.1:11434/v1", models=["sample"])
    provider.engine_kind = engine
    assert local_hardware.collect_from_data_dir(tmp_path, cfg=SimpleNamespace(providers=[provider]))["task_count"] == 1


@pytest.mark.parametrize("sign", [None, True])
def test_unverified_platform_wildcard_blocks_same_model(tmp_path, sign):
    _seed(tmp_path, [_row()], providers="")
    local = config.Provider("daheng-qwen-local", _LOOPBACK, models=["sample"])
    forwarder = config.Provider("example", "http://127.0.0.1:9009/v1", models=["*"], sign=sign)
    assert local_hardware.collect_from_data_dir(tmp_path, cfg=SimpleNamespace(providers=[local, forwarder])) is None


@pytest.mark.parametrize("local_models,remote_models", [
    (["*"], ["sample"]), (["sample"], ["sample"]), (["sample"], ["*"]),
])
def test_ambiguous_platform_rows_never_count_as_local(tmp_path, local_models, remote_models):
    _seed(tmp_path, [_row()], providers="")
    cfg = SimpleNamespace(providers=[
        config.Provider("local", _LOOPBACK, models=local_models),
        config.Provider("remote", "https://remote.example.test", models=remote_models),
    ])
    assert local_hardware.collect_from_data_dir(tmp_path, cfg=cfg) is None


@pytest.mark.parametrize("models", [[], ["other"]])
def test_unused_upstream_mapping_cannot_verify_a_platform_model(tmp_path, models):
    _seed(tmp_path, [_row()], providers="")
    provider = config.Provider("local", _LOOPBACK, models=models, upstream={"unused": "sample"})
    assert local_hardware.collect_from_data_dir(tmp_path, cfg=SimpleNamespace(providers=[provider])) is None


def test_platform_keeps_only_unique_explicit_models_even_with_a_local_wildcard(tmp_path):
    _seed(tmp_path, [_row(model=name) for name in ("exclusive", "sample", "other")], providers="")
    cfg = SimpleNamespace(providers=[
        config.Provider("remote", _LOOPBACK, proxy="egress", models=["remote"], upstream={"remote": "sample"}),
        config.Provider("local", _LOOPBACK, models=["*", "exclusive", "sample"], upstream={"src:custom": "other"}),
    ])
    assert local_hardware.collect_from_data_dir(tmp_path, cfg=cfg)["task_count"] == 1


@pytest.mark.parametrize("token_file,expected", [(None, 2), ("managed.key", 1)])
def test_managed_marker_never_overrides_credentials_or_remote_url(tmp_path, monkeypatch, token_file, expected):
    monkeypatch.setattr(compute_kind, "_managed_local_marker", lambda url: True)
    items = [{"id": "managed", "base_url": _LOOPBACK}, {"id": "remote", "base_url": "http://203.0.113.20"}]
    _seed(tmp_path, [_row(model="anything"), _row(source="own", sid="managed"),
                     _row(source="own", sid="remote")], items=items, providers="")
    provider = config.Provider("test", "http://127.0.0.1:8080/v1",
                               token_file=tmp_path / token_file if token_file else None, models=["*"])
    result = local_hardware.collect_from_data_dir(tmp_path, cfg=SimpleNamespace(providers=[provider]))
    assert result["task_count"] == expected


@pytest.mark.parametrize("port", [18792, 18098, 9009])
def test_saved_forwarders_cannot_borrow_the_upstream_engine(tmp_path, port):
    item = {"id": "desk", "base_url": f"http://127.0.0.1:{port}/v1",
            "engine": "strata", "engine_confirmed": True}
    _seed(tmp_path, [_row(source="own", sid=item["id"])], providers="", items=[item])
    assert _collect(tmp_path) is None


@pytest.mark.parametrize("name", ["OllamaTunnel", "SSHForward", "远程转发"])
def test_platform_forwarder_name_overrides_confirmed_ollama(tmp_path, name):
    provider = {"name": name, "base_url": "http://127.0.0.1:11435/v1", "models": ["sample"],
                "engine": "ollama", "engine_confirmed": True}
    _seed(tmp_path, [_row(), _row(sid=f"platform:{name}")], providers="")
    assert local_hardware.collect_from_data_dir(tmp_path, cfg={"providers": [provider]}) is None


@pytest.mark.parametrize("name", ["tunnel", "backup", "peer", "relay", "proxy", "forward", "remote",
                                  "OllamaTunnel", "SSHForward", "远程转发"])
@pytest.mark.parametrize("field", ["name", "id", "source_id"])
def test_saved_forwarder_name_overrides_confirmed_ollama(tmp_path, name, field):
    item = {"base_url": "http://127.0.0.1:11435/v1", "engine": "ollama", "engine_confirmed": True,
            "id": "desk", field: name}
    if field == "source_id":
        item.pop("id")
    _seed(tmp_path, [_row(source="own", sid=item.get("id") or item["source_id"])], providers="", items=[item])
    assert _collect(tmp_path) is None


def test_keyed_custom_sources_cannot_borrow_a_managed_loopback_port(tmp_path, monkeypatch):
    url = "http://127.0.0.1:8080/v1"
    monkeypatch.setattr(compute_kind, "_managed_local_marker", lambda u: urlsplit(u).port == 8080)
    _seed(tmp_path, [_row(source="own", sid=sid) for sid in ("saved", "live")], providers="",
          items=[{"id": "saved", "base_url": url, "key": "sealed", "engine": "ollama"}])
    provider = config.Provider("user:custom#live", url, user=True, token_file=tmp_path / "example.key")
    assert local_hardware.collect_from_data_dir(tmp_path, cfg=SimpleNamespace(providers=[provider])) is None


@pytest.mark.parametrize("timestamps,expected", [
    ({"rev": 2, "attribution_changed_at": (_START + 7200) * 1000, "updated_at": (_START + 10800) * 1000}, 2),
    ({"rev": 2, "tested_at": (_START + 7200) * 1000}, 2),
    ({"rev": 2, "attribution_changed_at": 0}, 4),
    ({"rev": 2, "updated_at": (_START + 7200) * 1000}, 0),
    ({"rev": 2, "tested_at": 0}, 0), ({"rev": 2}, 0), ({"rev": 1, "updated_at": (_START + 7200) * 1000}, 4),
])
def test_own_edit_cutoff_applies_to_ids_and_aliases_even_with_runtime_provider(tmp_path, timestamps, expected):
    item = {"id": "desktop", "base_url": _LOOPBACK, "engine": "ollama",
            "tested_at": (_START + 14400) * 1000, **timestamps}
    _seed(tmp_path, [_row(_START + 3600, source="own", sid="desktop"),
                     _row(_START + 7200, source="own", model="src:desktop"),
                     _row(_START + 10800, source="own", sid="desktop"),
                     _row(_START + 14400, source="own", model="src:desktop")], providers="", items=[item])
    provider = config.Provider("user:local#desktop", _LOOPBACK, user=True, models=["src:desktop"])
    provider.engine_kind = "ollama"
    result = local_hardware.collect_from_data_dir(tmp_path, cfg=SimpleNamespace(providers=[provider]))
    if expected:
        assert result["task_count"] == result["dedup_gpu_hours"] == expected
    else:
        assert result is None


@pytest.mark.parametrize("rev,cutoff", [(1, 0), (2, 5000)])
def test_legacy_metadata_edit_preserves_prior_attribution(rev, cutoff):
    old = {"rev": rev, "tested_at": 5000, "base_url": _LOOPBACK, "engine": "ollama"}
    edited = old | {"rev": rev + 1, "name": "Office", "tested_at": 9000}
    model_sources._record_attribution_change(old, edited)
    assert edited["attribution_changed_at"] == cutoff


def test_removing_a_forwarder_marker_cannot_reassign_earlier_remote_calls(tmp_path, monkeypatch):
    old = {"name": "tunnel", "id": "desk", "engine": "ollama", "engine_confirmed": True,
           "base_url": "http://127.0.0.1:11435/v1", "rev": 1, "attribution_changed_at": 0}
    edited = old | {"name": "Office", "rev": 2}
    monkeypatch.setattr(model_sources, "time", SimpleNamespace(time=lambda: _START + 7200))
    model_sources._record_attribution_change(old, edited)
    _seed(tmp_path, [_row(source="own", sid="desk")], providers="", items=[edited])
    assert edited["attribution_changed_at"] == (_START + 7200) * 1000
    assert _collect(tmp_path) is None


async def test_retest_and_case_only_endpoint_edit_preserve_new_source_history(app, monkeypatch):
    ms = app.model_sources
    now = _START

    async def facts(*args):
        return {"kind": "ollama", "confirmed": True}

    async def probe(*args, **kwargs):
        return {"ok": True, "checks": [], "model_options": {}, "structured": "tool"}

    monkeypatch.setattr(model_sources, "time", SimpleNamespace(time=lambda: now, monotonic=time.monotonic))
    monkeypatch.setattr(ms, "_facts", facts)
    monkeypatch.setattr(ms, "test", probe)
    monkeypatch.setattr(ms, "view", lambda refresh=True: {})
    sid = (await ms.set({"base_url": "http://localhost:11435/v1", "model": "sample"}))["id"]
    assert ms._load()["items"][0]["attribution_changed_at"] == 0
    with app.db.write() as conn:
        conn.execute(_INSERT, _row(source="own", sid=sid))
    now += 7200
    await ms.retest(sid)
    assert local_hardware.collect_local_hardware(app)["task_count"] == 1
    now += 3600
    await ms.set({"id": sid, "base_url": "http://LOCALHOST:11435/v1"})
    item = ms._load()["items"][0]
    assert item["rev"] == 2 and item["attribution_changed_at"] == 0
    assert local_hardware.collect_local_hardware(app)["dedup_gpu_hours"] == 1


@pytest.mark.parametrize("remote", ["https://api.example.org/v1", "http://192.168.1.42:11435/v1"])
async def test_cloud_to_local_edit_excludes_cloud_runs_and_retesting_preserves_local_runs(app, monkeypatch, remote):
    ms = app.model_sources
    now = _START
    engine = "ollama"

    async def facts(url, key, model):
        return {"kind": engine, "confirmed": True} if url == _LOOPBACK and engine else {}

    async def probe(*args, **kwargs):
        return {"ok": True, "checks": [], "model_options": {}, "structured": "tool"}

    monkeypatch.setattr(model_sources, "time", SimpleNamespace(time=lambda: now, monotonic=time.monotonic))
    monkeypatch.setattr(ms, "_facts", facts)
    monkeypatch.setattr(ms, "test", probe)
    monkeypatch.setattr(ms, "view", lambda refresh=True: {})
    sid = (await ms.set({"base_url": remote, "model": "sample"}))["id"]
    now += 7200
    await ms.set({"id": sid, "base_url": _LOOPBACK})
    changed_at = int(now * 1000)
    assert ms._load()["items"][0]["attribution_changed_at"] == changed_at
    with app.db.write() as conn:
        conn.executemany(_INSERT, [_row(now + offset, source="own", sid=sid)
                                   for offset in (-3600, 0, 900, 3600)])
    summary = local_hardware.collect_local_hardware(app)
    assert summary["task_count"] == summary["dedup_gpu_hours"] == 1
    now += 7200
    await ms.retest(sid)
    item = ms._load()["items"][0]
    assert item["tested_at"] == int(now * 1000) > item["attribution_changed_at"] == changed_at
    assert local_hardware.collect_local_hardware(app)["task_count"] == 1
    now += 3600
    await ms.set({"id": sid, "name": "Desk"})
    assert ms._load()["items"][0]["attribution_changed_at"] == changed_at
    assert local_hardware.collect_local_hardware(app)["task_count"] == 1
    engine = None
    await ms.set({"id": sid, "name": "Studio"})
    assert ms._load()["items"][0]["attribution_changed_at"] == changed_at
    assert local_hardware.collect_local_hardware(app) is None
    engine = "ollama"
    await ms.set({"id": sid, "name": "Desk"})
    assert ms._load()["items"][0]["attribution_changed_at"] == changed_at
    assert local_hardware.collect_local_hardware(app)["task_count"] == 1
    engine = "strata"
    await ms.set({"id": sid, "name": "Studio"})
    assert ms._load()["items"][0]["attribution_changed_at"] == int(now * 1000)
    assert local_hardware.collect_local_hardware(app) is None


def test_own_matches_verified_ids_or_exact_source_aliases_only(tmp_path):
    base = {"base_url": "http://[::1]/v1", "preset": "custom"}
    confirmed = {**base, "engine": "ollama", "engine_confirmed": True}
    items = [
        {**confirmed, "id": "desktop"}, {**base, "id": "proxy", "key": "sealed"},
        {**base, "id": "unknown"}, {**confirmed, "id": "signed", "sign": True},
        {**confirmed, "id": "shared", "type": "share"}, {**confirmed, "id": "keyed", "key": "sealed"},
        {**confirmed, "id": "token", "token_file": "example.key"},
        {**confirmed, "id": "lan", "base_url": "http://203.0.113.20/v1"},
    ]
    _seed(tmp_path, [
        *[_row(source="own", sid=item["id"]) for item in items],
        _row(source="own", model="src:desktop"), _row(source="own", model="desktop"),
        _row(source="own", model="src:desktop-extra"), _row(source="platform", model="src:desktop"),
        *[_row(source=source, sid="desktop", model="src:desktop") for source in ("paid", "share_in", "share_out", None)],
    ], providers="", items=items)
    result = _collect(tmp_path)
    assert result["task_count"] == result["top_task_count"] == 2
    assert result["stats_range"] == "2026-01-01"
    assert result["dedup_gpu_hours"] == 1


def test_app_reads_existing_database_and_user_provider_without_creating_config(tmp_path):
    provider = config.Provider("user:local#desktop", _LOOPBACK, user=True, models=["src:desktop"])
    provider.engine_kind, provider.engine_confirmed = "llama.cpp", True
    with closing(DB(tmp_path / "pam.db")) as db:
        with db.write() as conn:
            conn.executemany(_INSERT, [_row(source="own", sid="desktop"), _row(model="src:desktop")])
        app = SimpleNamespace(cfg=config.Config(data_dir=tmp_path, providers=[provider]), db=db)
        result = local_hardware.collect_local_hardware(app, year=2026, timezone_name="Asia/Shanghai", lang="en")
        assert result["task_count"] == 1 and result["top_task_label_en"] == "local chat"
        assert db.one("SELECT count(*) AS n FROM usage")["n"] == 2
        assert not (tmp_path / "config.toml").exists()


@pytest.mark.parametrize(("specs", "model", "form"), [
    ({"gpus": [{"name": "NVIDIA GeForce RTX 4090"}]}, "RTX 4090", "compact"),
    ({"gpus": [{"name": "NVIDIA GeForce RTX 5090 D"}, {"name": "NVIDIA RTX 4090"}]},
     "RTX 5090 D + RTX 4090", "long_box"),
    ({"gpus": [{"name": "AMD Radeon Pro", "vram_total_gb": 48}]}, "Pro", "long_box"),
    ({"gpus": [{"name": "Intel(R) Arc", "vram_total_gb": 47.9}]}, "Arc", "compact"),
    ({"chip": "Apple  M4 Max", "ram_total_gb": 96}, "Apple M4 Max", "long_box"),
    ({"chip": "Example(R)   Chip(TM)", "ram_total_gb": 95.9}, "Example Chip", "compact"),
])
def test_hardware_names_and_form_boundaries(tmp_path, machine, specs, model, form):
    machine.update(specs)
    _seed(tmp_path, [_row()])
    result = _collect(tmp_path)
    assert result["device_model"] == result["detected_machine"]["device_model"] == model
    assert result["device_form"] == result["detected_machine"]["device_form"] == form


@pytest.mark.parametrize(("kinds", "expected", "zh", "en"), [
    (["ingest.image", "phone.vision.ocr"], "vision", "本地识图", "local vision"),
    (["ingest.summarize", "ingest.notes"], "summary", "整理摘要", "daily summaries"),
    (["memory.reflect"], "memory", "记忆整理", "memory organization"),
    (["chat.reply"], "chat", "本地对话", "local chat"),
    (["feed.a", "relationships.a", "studying.a", "alignment.a", "ideas.a", "diary.a", "skills.a"],
     "digest", "日常整理", "daily digests"),
    ([None, "other.unknown"], "local_runs", "本地推理", "Local Runs"),
])
def test_groups_tasks_before_ranking(tmp_path, kinds, expected, zh, en):
    extra = ["goal.round"] if len(kinds) > 1 else []
    _seed(tmp_path, [_row(kind=kind) for kind in kinds + extra])
    result = _collect(tmp_path)
    assert (result["top_task_kind"], result["top_task_count"]) == (expected, len(kinds))
    assert (result["top_task_label"], result["top_task_label_en"]) == (zh, en)


@pytest.mark.parametrize("unknown,goals", [(100, 1), (1, 4)])
def test_most_common_claim_requires_a_winning_named_bucket(tmp_path, unknown, goals):
    _seed(tmp_path, [_row(kind=None)] * unknown + [_row(kind="goal.round")] * goals)
    result = _collect(tmp_path)
    assert result["top_task_count"] == max(unknown, goals)
    zh = hardware_v3.build_hardware({}, local_hardware=result)
    en = hardware_v3.build_hardware({}, local_hardware=result, lang="en")
    assert zh["title"] == "你的现役 Agent Computer" and en["title"] == "Your Active Agent Computer"
    assert zh["panel_title"] == "本地工作站 · " + result["device_model"]
    assert en["panel_title"] == "Local · " + result["device_model"]
    assert zh["facts"][2] == ["本地推理", f"{unknown + goals} 次"]
    assert en["facts"][2] == ["Local Runs", str(unknown + goals)]
    assert zh["footer_note"] == en["footer_note"] == ""
    if unknown > goals:
        assert result["top_task_kind"] == "local_runs"
        assert "最常" not in zh["body"] and "推进目标" not in zh["body"]
        assert "most" not in en["body"].lower() and "goal progress" not in en["body"]
    else:
        assert "大半任务是推进目标。" in zh["body"] and "Most runs were for goal progress." in en["body"]


def test_missing_data_fake_app_and_zero_duration_never_claim_local(tmp_path, machine, monkeypatch):
    assert _collect(tmp_path) is None
    assert not list(tmp_path.iterdir())
    app = _fake_app(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(capabilities, "host_hardware", lambda root: pytest.fail("no records to attribute"))
        assert local_hardware.collect_local_hardware(app) is None
        app.cfg.providers = [config.Provider("test", _LOOPBACK)]
        assert local_hardware.collect_local_hardware(app) is None
    _seed(tmp_path, [_row(ms=0)])
    assert _collect(tmp_path) is None
    with closing(sqlite3.connect(tmp_path / "pam.db")) as conn:
        conn.execute(_INSERT, _row())
        conn.commit()
    machine.clear()
    machine["ram_total_gb"] = 128
    assert _collect(tmp_path) is None


@pytest.mark.parametrize("ms", [1, 17_000])
def test_short_positive_runs_survive_rounding(tmp_path, ms):
    _seed(tmp_path, [_row(ms=ms)])
    summary = _collect(tmp_path)
    assert summary["task_count"] == summary["merged_intervals"] == 1
    assert summary["dedup_gpu_hours"] == 0.01
    for lang, duration in (("zh", "< 0.1 小时"), ("en", "< 0.1 h")):
        card = hardware_v3.build_hardware({}, local_hardware=summary, lang=lang)
        assert card["mode"] == "local" and card["facts"][1][1] == duration


@pytest.mark.parametrize("kinds", [("goal.round", "chat.reply"), ("chat.reply", "goal.round")])
def test_tied_buckets_have_no_single_top_task(tmp_path, kinds):
    _seed(tmp_path, [_row(kind=kind) for kind in kinds])
    summary = _collect(tmp_path)
    assert (summary["top_task_kind"], summary["top_task_count"]) == ("local_runs", 0)
    zh = hardware_v3.build_hardware({}, local_hardware=summary)
    en = hardware_v3.build_hardware({}, local_hardware=summary, lang="en")
    assert zh["facts"][2][1] == "2 次" and en["facts"][2][1] == "2"
    assert "最常" not in zh["body"] and "大半" not in zh["body"] and "most" not in en["body"].lower()


@pytest.mark.parametrize("error", ["TOMLDecodeError", "JSONDecodeError", "DatabaseError"])
def test_corruption_warns_without_logging_contents(tmp_path, caplog, error):
    _seed(tmp_path, [_row()])
    if error == "TOMLDecodeError":
        (tmp_path / "config.toml").write_text("[private-marker", encoding="utf-8")
    elif error == "JSONDecodeError":
        with closing(sqlite3.connect(tmp_path / "pam.db")) as db:
            db.execute("UPDATE kv SET value='private-marker'")
            db.commit()
    else:
        (tmp_path / "pam.db").write_bytes(b"private-marker" * 100)
    assert _collect(tmp_path) is None
    assert error in caplog.text and "private-marker" not in caplog.text


def test_absent_database_or_usage_table_is_quiet(tmp_path, caplog):
    (tmp_path / "config.toml").write_text(_PLATFORM, encoding="utf-8")
    assert _collect(tmp_path) is None
    with closing(sqlite3.connect(tmp_path / "pam.db")) as db:
        db.execute("CREATE TABLE unrelated(id INTEGER)")
    assert _collect(tmp_path) is None
    assert not caplog.records


def _summary(n):
    return {"verified": True, "device_model": "Example GPU", "task_count": n,
            "active_days": 1, "dedup_gpu_hours": 2, "stats_range": "2026-04-05"}


@pytest.mark.parametrize("has_history", [True, False])
def test_generate_freezes_local_evidence_before_llm_and_reangle_reuses_it(tmp_path, monkeypatch, has_history):
    app = _fake_app(tmp_path)
    seen = _install(monkeypatch)
    monkeypatch.setattr(report, "hardware_v3", hardware_v3)
    calls = []

    def collect(actual_app, *, year, timezone_name, lang):
        calls.append((actual_app, year, timezone_name, lang, len(seen["llm"])))
        if not has_history and not seen["llm"]:
            return None
        return _summary(1 + len(seen["llm"])) | {"hostname": "private-host", "detected_machine": {
            "device_model": "Example GPU", "gpu_count": 1, "serial": "private-serial"}}

    monkeypatch.setattr(local_hardware, "collect_local_hardware", collect)
    assert rpc.generate(app)["ok"] is True
    initial = rpc.load_state(app)
    snapshot = initial["hardware_local"]
    assert seen["llm"] and calls == [(app, 2026, "Asia/Shanghai", "zh", 0)]
    if has_history:
        assert snapshot["task_count"] == 1
        assert snapshot["detected_machine"] == {"device_model": "Example GPU", "gpu_count": 1}
        assert "private-" not in json.dumps(snapshot)
    else:
        assert snapshot is None
    assert rpc.reangle(app, angle="hype")["ok"] is True
    updated = rpc.load_state(app)
    assert len(calls) == 1 and updated["hardware_local"] == snapshot
    hardware = updated["angles"]["hardware_v3"]
    assert hardware["mode"] == ("local" if has_history else "ideal")
    assert hardware["evidence"] == initial["angles"]["hardware_v3"]["evidence"]


@pytest.mark.parametrize("has_history", [True, False])
def test_generate_language_switch_reuses_even_an_empty_hardware_snapshot(tmp_path, monkeypatch, has_history):
    app = _fake_app(tmp_path)
    _install(monkeypatch)
    monkeypatch.setattr(report, "hardware_v3", hardware_v3)
    calls = []

    def collect(actual_app, *, year, timezone_name, lang):
        calls.append(lang)
        if len(calls) == 1:
            return _summary(11) if has_history else None
        return _summary(23)

    monkeypatch.setattr(local_hardware, "collect_local_hardware", collect)
    assert rpc.generate(app, language="zh")["ok"]
    initial = rpc.load_state(app)
    for lang in ("en", "zh"):
        assert rpc.generate(app, language=lang)["ok"]
        state = rpc.load_state(app)
        assert state["language"] == lang and state["meta"]["census"]["reused"] is True
        assert state["meta"]["census"]["reason"] == "language"
        assert state["hardware_local"] == initial["hardware_local"]
        card = state["angles"]["hardware_v3"]
        assert card["mode"] == ("local" if has_history else "ideal")
        if has_history:
            assert card["facts"][2] == (["Local Runs", "11"] if lang == "en" else ["本地推理", "11 次"])
            assert card["evidence"]["active_days"] == 1 and card["evidence"]["dedup_gpu_hours"] == 2
        else:
            assert state["hardware_local"] is None
            assert card["evidence"]["tier_key"] == initial["angles"]["hardware_v3"]["evidence"]["tier_key"]
    assert calls == ["zh"]

    # 缺字段的旧缓存只补采一次，强制重扫再刷新。
    del state["hardware_local"]
    rpc.save_state(app, state)
    assert rpc.generate(app, language="en")["ok"]
    assert rpc.load_state(app)["hardware_local"]["task_count"] == 23
    assert rpc.generate(app, language="zh", force=True)["ok"]
    assert calls == ["zh", "en", "zh"]


@pytest.mark.parametrize("field", ["hostname", "device_name"])
@pytest.mark.parametrize("nested", [True, False])
def test_rpc_rejects_hostname_as_device_model_before_stripping_machine_identity(field, nested):
    identity = {field: "testdesk.local"}
    local = _summary(3) | {"device_model": "testdesk"} | ({"detected_machine": identity} if nested else identity)
    assert rpc._local_hardware_snapshot(object(), {"hardware_local": local}, "zh") is None
    card = hardware_v3.build_hardware({}, local_hardware=local)
    assert card["mode"] == "ideal" and "testdesk" not in json.dumps(card, ensure_ascii=False)


def test_host_hardware_rejects_hostname_before_projecting_specs(tmp_path, machine):
    machine.update(chip="testdesk", hostname="testdesk.local")
    _seed(tmp_path, [_row()])
    assert _collect(tmp_path) is None


@pytest.mark.parametrize("name", ["testdesk", "42desk"])
@pytest.mark.parametrize("nested", [{"gpu_count": 1}, {"gpu_count": 1, "hostname": "other.local"}])
def test_partial_machine_specs_do_not_hide_outer_hostname(name, nested):
    if "hostname" in nested:
        nested = nested | {"device_model": name}
    local = _summary(3) | {"device_model": name, "detected_machine": nested}
    outer = {"hostname": f"{name}.local"}
    data = {"hardware_local": local, "detected_machine": outer}
    assert rpc._local_hardware_snapshot(object(), data, "zh") is None
    for card in (hardware_v3.build_hardware(data),
                 hardware_v3.build_hardware({}, local_hardware=local, detected_machine=outer)):
        assert card["mode"] == "ideal" and name not in json.dumps(card).casefold()
    assert not hardware_v3._mentions_machine("GPU 127", {"host": "127.0.0.1"})


def test_top_level_hostname_is_checked_against_nested_spec_name():
    local = _summary(3) | {"hostname": "testdesk.local", "detected_machine": {"gpu_count": 1, "device_model": "testdesk"}}
    result = rpc._local_hardware_snapshot(object(), {"hardware_local": local}, "zh")
    assert result["detected_machine"] == {"gpu_count": 1}
    assert result["device_model"] == "Example GPU" and "testdesk" not in json.dumps(result)


def test_rpc_keeps_device_form_before_removing_raw_gpu_details():
    local = _summary(3) | {"detected_machine": {"gpus": [{}, {}]}}
    snapshot = rpc._local_hardware_snapshot(object(), {"hardware_local": local}, "zh")
    assert "gpus" not in json.dumps(snapshot)
    assert hardware_v3.build_hardware({}, local_hardware=snapshot)["device_form"] == "long_box"


def test_rpc_respects_existing_local_evidence(monkeypatch):
    monkeypatch.setattr(local_hardware, "collect_local_hardware", lambda *a, **kw: pytest.fail("already supplied"))
    snapshot = rpc._local_hardware_snapshot(object(), {"hardware_local": _summary(3)}, "en")
    angles = rpc._attach_persona_hardware({}, {}, local_hw=snapshot, semantic={},
                                          themes={}, call=None, lang="en", ctx=None)
    assert angles["hardware_v3"]["mode"] == "local"
    assert angles["hardware_v3"]["evidence"]["task_count"] == 3


def test_rpc_passes_optional_evidence_only_to_builders_accepting_it(monkeypatch):
    def build(census, semantic, themes, *, call, lang):
        return {"mode": "ideal", "language": lang}

    monkeypatch.setattr(hardware_v3, "build_hardware", build)
    angles = rpc._attach_persona_hardware({}, {}, local_hw=_summary(1), semantic={}, themes={}, call=None, lang="en", ctx=None)
    assert angles["hardware_v3"] == {"mode": "ideal", "language": "en"}


@pytest.mark.parametrize("error", [OSError, RuntimeError, sqlite3.OperationalError])
def test_rpc_collection_failure_still_builds_ideal_card(monkeypatch, error):
    def unavailable(*args, **kwargs):
        raise error("unavailable")

    monkeypatch.setattr(local_hardware, "collect_local_hardware", unavailable)
    snapshot = rpc._local_hardware_snapshot(object(), {}, "zh")
    assert snapshot is None
    angles = rpc._attach_persona_hardware({}, {}, local_hw=snapshot, semantic={}, themes={}, call=None, lang="zh", ctx=None)
    assert angles["hardware_v3"]["mode"] == "ideal"
    assert angles["hardware_v3"]["evidence"]["has_local_history"] is False
