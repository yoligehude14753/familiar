"""年报用量消费端：远端单源 session records 与 active aggregate KV 的合并回归。

独立合成数据，不访问真实会话 / 数据库 / 网络。验证：
  - 不同设备重复的同源会话记录只计一次；
  - active aggregate KV 里的活动 generation 能读回，未完成 / 被替换的旧 generation 不可见；
  - coverage 不完整时不宣告完整、unknown 不归零；
  - 逐条 usage evidence 的 conflicts 在重构 Session 与 billing 汇总后仍保留。
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from pam.agent_ingest import aggregate
from pam.annual_report import billing, census
from pam.annual_report.familiar_context import FamiliarContext
from pam.annual_report.pricing import PriceBook
from pam.annual_report.types import Session, Usage, UsageEvidence
from pam.store.db import DB

YEAR = 2026
TZ = timezone.utc
TZ_NAME = "UTC"
TS = datetime(YEAR, 3, 4, 10, 0, tzinfo=TZ).timestamp()
MODEL = "claude-sonnet-4-5"
ALL_DIMS = ("input", "cached_input", "cache_write", "output")
FULL_USAGE = {"input": 1_000, "cached_input": 2_000, "cache_write": 300, "output": 400, "reasoning": 0}
FULL_TOTAL = 3_700


def _session_key(label: str) -> str:
    """合成 opaque session_key：固定 64 位小写 hex，只由测试标签派生。"""
    return hashlib.sha256(f"synthetic-session-key:{label}".encode("utf-8")).hexdigest()


def _device_meta() -> dict:
    return {
        "source": "claude",
        "agent": "claude",
        "model": MODEL,
        "started_at": TS,
        "ended_at": TS + 60,
        "cwd": "/synthetic/project",
        "human": True,
        "turns": 1,
    }


def _record(
    device: str,
    session_key: str,
    *,
    source: str = "claude",
    agent: str = "claude",
    usage: dict | None = FULL_USAGE,
    evidence: UsageEvidence | dict | None = UsageEvidence(parser="synthetic-ingest", reported=ALL_DIMS),
    slices: list[dict] | None = None,
    zero_usage_evidence: list[UsageEvidence | dict] | None = None,
    estimated: bool = False,
    usage_missing: int = 0,
    model: str = MODEL,
) -> dict:
    """一条「本地设备聚合统计」里的远端单源 session record（真实 opaque schema，合成数据）。"""
    rec = {
        "device_id": device,
        "source": source,
        "agent": agent,
        "session_key": session_key,
        "started_at": TS,
        "ended_at": TS + 60,
        "cwd": "/synthetic/project",
        "model": model,
        "human": True,
        "turns": 1,
        "estimated": estimated,
        "usage_missing": usage_missing,
    }
    if usage is not None:
        rec["usage"] = dict(usage)
    if evidence is not None:
        rec["usage_evidence"] = evidence.as_dict() if isinstance(evidence, UsageEvidence) else dict(evidence)
    if slices is not None:
        rec["slices"] = slices
    if zero_usage_evidence is not None:
        rec["zero_usage_evidence"] = [
            item.as_dict() if isinstance(item, UsageEvidence) else dict(item) for item in zero_usage_evidence
        ]
    return rec


def _scan_usage_body(home: Path, monkeypatch: pytest.MonkeyPatch, **kwargs) -> dict:
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PAM_AGENT_HOME", str(home))
    monkeypatch.setenv("PAM_HOME", str(home / ".pam"))
    return census._scan_usage_body(
        FamiliarContext(), home, TZ, TZ_NAME, datetime(YEAR, 6, 1, 12, 0, tzinfo=TZ), **kwargs
    )


def _aggregate_db(home: Path) -> DB:
    path = home / ".pam" / "pam.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    return DB(path)


def _agg_slice(
    replay_key: str,
    *,
    usage: dict | None = None,
    reported: tuple[str, ...] = ALL_DIMS,
    derived: tuple[str, ...] = (),
    conflicts: tuple[str, ...] = (),
    model: str = MODEL,
    service_tier: str = "standard",
    long_context: bool = False,
) -> dict:
    return {
        "replay_key": replay_key,
        "model": model,
        "service_tier": service_tier,
        "long_context": long_context,
        "usage": dict(usage if usage is not None else FULL_USAGE),
        "evidence": {
            "reported": list(reported),
            "derived": list(derived),
            "conflicts": list(conflicts),
        },
    }


def _agg_session(
    session_key: str,
    *,
    source: str = "claude",
    slices: list[dict] | None = None,
    estimated: bool = False,
    usage_missing: int = 0,
    model: str = MODEL,
) -> dict:
    return {
        "session_key": session_key,
        "source": source,
        "started_at": TS,
        "ended_at": TS + 60,
        "human": True,
        "turns": 1,
        "model": model,
        "slices": list(slices) if slices is not None else [_agg_slice(session_key)],
        "estimated": estimated,
        "usage_missing": usage_missing,
    }


def _agg_coverage(*sources: str, status: str = "complete") -> dict:
    return {
        "status": status,
        "sources": list(sources),
        "files": 1,
        "sessions": 1,
        "skipped": 0,
        "errors": 0,
    }


def _agg_payload(
    device_id: str = "device-a",
    *,
    generation: str,
    complete: bool = True,
    status: str | None = None,
    sessions: list[dict] | None = None,
    sources: tuple[str, ...] = ("claude",),
) -> dict:
    return {
        "device_id": device_id,
        "year": YEAR,
        "timezone": TZ_NAME,
        "parser_version": "parser-test-1",
        "generation": generation,
        "complete": complete,
        "coverage": _agg_coverage(*sources, status=status or ("complete" if complete else "partial")),
        "sessions": list(sessions or []),
    }


def _mutate_active_coverage(db: DB, *, device_id: str, source: str, **updates) -> None:
    for key, raw in db.kv_scan(aggregate.SCOPE_PREFIX):
        doc = json.loads(raw)
        if doc.get("device_id") != device_id or doc.get("source") != source:
            continue
        active = dict(doc.get("active") or {})
        coverage = dict(active.get("coverage") or {})
        coverage.update(updates)
        active["coverage"] = coverage
        doc["active"] = active
        db.kv_set(key, json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
        return
    raise AssertionError("aggregate active scope not found")


def test_ingest_records_dedup_cross_device_before_billing() -> None:
    same_key = _session_key("same-session")
    a = _record("device-a", same_key)
    b = _record("device-b", same_key)
    sessions = census._usage_sessions_from_records([a, b])

    assert len(sessions) == 1
    only = sessions[0]
    assert (only.source, only.agent) == ("claude", "claude")
    assert only.session_id and same_key in only.session_id
    assert only.usage.as_dict()["total"] == FULL_TOTAL

    tokens = billing.build_tokens(sessions)
    assert tokens["records"] == 1
    assert tokens["total"] == FULL_TOTAL
    assert tokens["available"] is True and tokens["reported"] is True
    assert tokens["status"] == "reported"

    # 不同 opaque session_key 同设备同源也不能误合。
    other = _record("device-a", _session_key("other-session"))
    distinct = census._usage_sessions_from_records([a, b, other])
    assert len(distinct) == 2
    assert billing.build_tokens(distinct)["total"] == FULL_TOTAL * 2

    # 同 session_key 但不同逻辑 Agent / source 不能误去重。
    codex = _record(
        "device-b",
        same_key,
        source="codex",
        agent="codex",
        usage={"input": 10, "cached_input": 20, "cache_write": 0, "output": 30},
    )
    both = census._usage_sessions_from_records([a, b, codex])
    assert len(both) == 2
    assert billing.build_tokens(both)["total"] == FULL_TOTAL + 60

    # 本机 parser records 已覆盖同一个逻辑会话时，远端聚合记录不再重复入账。
    host = Session(
        source="claude",
        agent="claude",
        session_id=same_key,
        path="/host/same-session.jsonl",
        started_at=TS,
        ended_at=TS + 60,
        usage=Usage(1_000, 2_000, 300, 400,
                    evidence=UsageEvidence(parser="host-parser", reported=ALL_DIMS)),
    )
    assert census._usage_sessions_from_records([b], host_sessions=[host]) == []


def test_scan_usage_body_merges_ingest_records_into_agent_totals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    claude_key = _session_key("claude-1")
    codex_key = _session_key("codex-1")
    records = [
        _record("device-a", claude_key),
        _record("device-b", claude_key),  # 跨设备重复：必须只算一次
        _record(
            "device-a",
            codex_key,
            source="codex",
            agent="codex",
            usage={"input": 10, "cached_input": 20, "cache_write": 0, "output": 30},
        ),
    ]
    data = _scan_usage_body(home, monkeypatch, ingest_records=records)

    assert data["ok"] is True and data["empty"] is False
    assert data["sessions"] == 2
    assert data["tokens_total"] == FULL_TOTAL + 60
    assert data["measured_tokens"] == FULL_TOTAL + 60
    assert data["cost_usd"] is not None
    by_id = {row["id"]: row for row in data["agents"]}
    assert set(by_id) == {"claude", "codex"}
    assert by_id["claude"]["sessions"] == 1
    assert by_id["claude"]["tokens_total"] == FULL_TOTAL
    assert by_id["claude"]["cost_usd"] is not None
    assert by_id["codex"]["sessions"] == 1
    assert by_id["codex"]["tokens_total"] == 60
    assert data["coverage"]["included"] == ["claude", "codex"]
    dumped = json.dumps(data, ensure_ascii=False)
    assert claude_key not in dumped and codex_key not in dumped


def test_incomplete_coverage_fails_closed_and_does_not_zero_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    book = PriceBook.load(with_override=False)
    known_key = _session_key("known-1")
    known = census._usage_sessions_from_records([_record("device-a", known_key)])

    complete = census._usage_summary(known, book)
    assert complete["tokens_total"] == FULL_TOTAL
    assert complete["cost_usd"] is not None

    incomplete = census._usage_summary(known, book, coverage_complete=False)
    assert incomplete["tokens_total"] == FULL_TOTAL  # 已知小计保留，不把未知当完整总额
    assert incomplete["cost_usd"] is None  # 不宣告 complete/priced

    billing_sessions = census._usage_billing_sessions(known, coverage_complete=False)
    tokens, cost = billing.build_billing(billing_sessions, book)
    assert tokens["available"] is False and tokens["reported"] is False
    assert tokens["status"] == "partial"
    assert all(tokens["dimensions"][dim]["value"] is None for dim in ALL_DIMS)
    assert cost["available"] is False and cost["priced"] is False

    # 只有 unknown / 未覆盖记录时不能把 unknown 归零成完整 0。
    empty_incomplete = census._usage_summary([], book, coverage_complete=False)
    assert empty_incomplete["tokens_total"] is None
    assert empty_incomplete["measured_tokens"] is None
    assert empty_incomplete["unpriced_tokens"] is None
    assert empty_incomplete["long_context_sessions"] is None
    assert empty_incomplete["cost_usd"] is None

    missing_evidence_record = _record(
        "device-a",
        _session_key("unknown-1"),
        usage={"input": 0, "cached_input": 0, "cache_write": 0, "output": 0},
        evidence=None,
    )
    unknown_sessions = census._usage_sessions_from_records([missing_evidence_record])
    tokens_unknown = billing.build_tokens(unknown_sessions)
    assert tokens_unknown["available"] is False
    assert tokens_unknown["status"] == "missing"
    assert all(tokens_unknown["dimensions"][dim]["value"] is None for dim in ALL_DIMS)
    unknown_summary = census._usage_summary(unknown_sessions, book)
    assert unknown_summary["tokens_total"] is None
    assert unknown_summary["measured_tokens"] is None
    assert unknown_summary["cost_usd"] is None
    assert unknown_summary["unmetered_sessions"] == 1

    data = _scan_usage_body(home=tmp_path / "home", monkeypatch=monkeypatch,
                            ingest_records=[_record("device-a", known_key)], coverage_complete=False)
    assert data["cost_usd"] is None
    assert {row["id"]: row["cost_usd"] for row in data["agents"]} == {"claude": None}


def test_usage_evidence_conflicts_are_preserved_on_flat_records() -> None:
    conflict_ev = UsageEvidence(
        parser="synthetic-ingest",
        reported=("output",),
        conflicts=("input", "cached_input"),
    )
    record = _record(
        "device-a",
        _session_key("conflict-1"),
        usage={"input": 0, "cached_input": 0, "cache_write": 0, "output": 250, "reasoning": 0},
        evidence=conflict_ev,
    )
    sessions = census._usage_sessions_from_records([record])
    assert len(sessions) == 1
    session = sessions[0]
    assert session.usage.evidence is not None
    assert session.usage.evidence.conflicts == ("input", "cached_input")
    assert session.usage.evidence.reported == ("output",)

    tokens, cost = billing.build_billing(sessions, PriceBook.load(with_override=False))
    assert tokens["available"] is False and tokens["reported"] is False
    assert tokens["status"] == "partial"
    assert tokens["dimensions"]["input"]["status"] == "missing"
    assert tokens["dimensions"]["cached_input"]["status"] == "missing"
    assert tokens["dimensions"]["input"]["value"] is None
    assert tokens["dimensions"]["cached_input"]["value"] is None
    assert tokens["dimensions"]["output"]["status"] == "reported"
    assert tokens["dimensions"]["output"]["value"] == 250
    assert cost["available"] is False and cost["priced"] is False

    summary = census._usage_summary(sessions, PriceBook.load(with_override=False))
    assert summary["tokens_total"] == 250
    assert summary["cost_usd"] is None

    # 全冲突零值也不能被收成“已上报的完整 0”。
    zero_conflict = _record(
        "device-a",
        _session_key("conflict-zero"),
        usage={"input": 0, "cached_input": 0, "cache_write": 0, "output": 0},
        evidence=UsageEvidence(parser="synthetic-ingest", conflicts=ALL_DIMS),
    )
    zero_sessions = census._usage_sessions_from_records([zero_conflict])
    zero_tokens = billing.build_tokens(zero_sessions)
    assert zero_tokens["available"] is False
    assert zero_tokens["status"] == "missing"
    assert zero_tokens["dimensions"]["total"]["value"] is None
    zero_summary = census._usage_summary(zero_sessions, PriceBook.load(with_override=False))
    assert zero_summary["tokens_total"] is None
    assert zero_summary["cost_usd"] is None


def test_usage_evidence_conflicts_are_preserved_on_slice_records() -> None:
    conflict_ev = UsageEvidence(
        parser="synthetic-ingest",
        reported=("cache_write", "output"),
        derived=("cached_input",),
        conflicts=("input",),
    )
    slice_row = {
        "model": MODEL,
        "service_tier": "",
        "long_context": False,
        "usage": {"input": 0, "cached_input": 40, "cache_write": 5, "output": 7, "reasoning": 0},
        "usage_evidence": conflict_ev.as_dict(),
    }
    record = _record(
        "device-a",
        _session_key("slice-conflict"),
        usage={"input": 0, "cached_input": 40, "cache_write": 5, "output": 7, "reasoning": 0},
        evidence=None,
        slices=[slice_row],
    )
    sessions = census._usage_sessions_from_records([record])
    assert len(sessions) == 1
    session = sessions[0]
    assert len(session.slices) == 1
    evidence = session.slices[0].usage.evidence
    assert evidence is not None
    assert evidence.conflicts == ("input",)
    assert evidence.derived == ("cached_input",)

    tokens, cost = billing.build_billing(sessions, PriceBook.load(with_override=False))
    assert tokens["available"] is False and tokens["reported"] is False
    assert tokens["status"] == "partial"
    assert tokens["dimensions"]["input"]["status"] == "missing"
    assert tokens["dimensions"]["input"]["value"] is None
    assert tokens["dimensions"]["cached_input"]["value"] == 40
    assert tokens["dimensions"]["cache_write"]["value"] == 5
    assert tokens["dimensions"]["output"]["value"] == 7
    assert cost["available"] is False and cost["priced"] is False


def test_cross_device_duplicate_conflicting_usage_is_not_summed_or_complete() -> None:
    dup_key = _session_key("dup-conflict")
    a = _record(
        "device-a",
        dup_key,
        usage={"input": 100, "cached_input": 0, "cache_write": 0, "output": 10},
    )
    b = _record(
        "device-b",
        dup_key,
        usage={"input": 100, "cached_input": 0, "cache_write": 0, "output": 12},
    )
    sessions = census._usage_sessions_from_records([a, b])
    assert len(sessions) == 1
    tokens, cost = billing.build_billing(sessions, PriceBook.load(with_override=False))
    assert tokens["available"] is False and tokens["reported"] is False
    assert tokens["status"] == "partial"
    assert tokens["dimensions"]["output"]["status"] == "partial"
    assert tokens["dimensions"]["output"]["value"] is None
    assert tokens["dimensions"]["input"]["value"] == 100
    assert tokens["dimensions"]["output"]["reported_records"] == 1
    assert tokens["dimensions"]["output"]["missing_records"] == 1
    assert cost["available"] is False and cost["priced"] is False


def test_scan_usage_body_reads_active_aggregate_kv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    db = _aggregate_db(home)
    try:
        applied = aggregate.apply(
            db, _agg_payload("device-a", generation="gen-1", sessions=[_agg_session("a" * 64)])
        , expected_device=None)
        assert applied["complete"] is True and applied["active"] == 1
        active = aggregate.active_sessions(db, year=YEAR, source="claude", device_id=None)
        assert [row["session_key"] for row in active] == ["a" * 64]
        summary = aggregate.active_summary(db, year=YEAR, source="claude")
        assert summary["sessions"] == 1 and summary["tokens"]["total"] == FULL_TOTAL
        data = _scan_usage_body(home, monkeypatch)
    finally:
        db.close()

    assert data["ok"] is True and data["empty"] is False
    assert data["sessions"] == 1
    assert data["tokens_total"] == FULL_TOTAL
    assert data["measured_tokens"] == FULL_TOTAL
    assert isinstance(data["cost_usd"], float) and data["cost_usd"] > 0
    by_id = {row["id"]: row for row in data["agents"]}
    assert set(by_id) == {"claude"}
    assert by_id["claude"]["sessions"] == 1
    assert by_id["claude"]["tokens_total"] == FULL_TOTAL
    assert by_id["claude"]["cost_usd"] is not None


def test_scan_usage_body_dedups_cross_device_active_aggregate_sessions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    db = _aggregate_db(home)
    try:
        session = _agg_session("d" * 64)
        aggregate.apply(
            db, _agg_payload("device-a", generation="gen-a", sessions=[session])
        , expected_device=None)
        aggregate.apply(
            db, _agg_payload("device-b", generation="gen-b", sessions=[session])
        , expected_device=None)
        assert len(aggregate.active_sessions(db, year=YEAR, source="claude", device_id=None, dedup=False)) == 2
        assert len(aggregate.active_sessions(db, year=YEAR, source="claude", device_id=None, dedup=True)) == 1
        data = _scan_usage_body(home, monkeypatch)
    finally:
        db.close()

    assert data["sessions"] == 1
    assert data["tokens_total"] == FULL_TOTAL
    assert data["cost_usd"] is not None
    by_id = {row["id"]: row for row in data["agents"]}
    assert by_id["claude"]["sessions"] == 1
    assert by_id["claude"]["tokens_total"] == FULL_TOTAL


@pytest.mark.parametrize("disabled", ["mac-a", "mac-b"])
@pytest.mark.parametrize("disabled_input", [400, 900])
def test_disabled_device_cannot_displace_enabled_copy_before_dedup(tmp_path, monkeypatch, disabled, disabled_input):
    home = tmp_path / "home"
    monkeypatch.setenv("PAM_AGENT_HOME", str(home))
    monkeypatch.setenv("PAM_HOME", str(home / ".pam"))
    key = _session_key("shared-500")
    usage = {"input": 400, "output": 100, "cached_input": 0, "cache_write": 0, "reasoning": 0}
    db = _aggregate_db(home)
    try:
        for device in ("mac-a", "mac-b"):
            # 禁用副本即便报告了更多用量，也不能胜出或给有效副本制造冲突。
            amounts = usage | {"input": disabled_input} if device == disabled else usage
            session = _agg_session(key, slices=[_agg_slice(key, usage=amounts)])
            aggregate.apply(db, _agg_payload(device, generation=f"{device}-1", sessions=[session]),
                            expected_device=device)
        assert len(aggregate.active_sessions(db, year=YEAR, source="claude", device_id=None, dedup=False)) == 2
    finally:
        db.close()
    ctx = FamiliarContext(sources_disabled_devices=(("claude", disabled),))
    now = datetime(YEAR, 6, 1, tzinfo=TZ)
    report = census.scan(home=home, year=YEAR, now=now, tz=TZ_NAME, ctx=ctx, workers=1, cache=False)
    assert (report["sessions"]["total"], report["tokens"]["total"]) == (1, 500)
    totals = census._scan_usage_body(ctx, home, TZ, TZ_NAME, now)
    assert (totals["sessions"], totals["tokens_total"]) == (1, 500)


def test_scan_usage_body_opaque_key_scopes_by_source_and_key_not_device(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    db = _aggregate_db(home)
    key_a = _session_key("opaque-a")
    key_b = _session_key("opaque-b")
    try:
        claude_a = _agg_session(key_a)
        claude_b = _agg_session(key_b)
        codex_a = _agg_session(key_a, source="codex")
        aggregate.apply(
            db,
            _agg_payload(
                "device-a",
                generation="gen-a",
                sessions=[claude_a, codex_a],
                sources=("claude", "codex"),
            ),
         expected_device=None)
        aggregate.apply(
            db,
            _agg_payload(
                "device-b",
                generation="gen-b",
                sessions=[claude_a, claude_b],
            ),
         expected_device=None)
        assert len(aggregate.active_sessions(db, year=YEAR, source="claude", device_id=None, dedup=False)) == 3
        data = _scan_usage_body(home, monkeypatch)
    finally:
        db.close()

    assert data["sessions"] == 3
    assert data["tokens_total"] == FULL_TOTAL * 3
    by_id = {row["id"]: row for row in data["agents"]}
    assert set(by_id) == {"claude", "codex"}
    assert by_id["claude"]["sessions"] == 2
    assert by_id["claude"]["tokens_total"] == FULL_TOTAL * 2
    assert by_id["codex"]["sessions"] == 1
    assert by_id["codex"]["tokens_total"] == FULL_TOTAL
    dumped = json.dumps(data, ensure_ascii=False)
    assert key_a not in dumped and key_b not in dumped


def test_scan_usage_body_partial_generation_keeps_known_subtotal_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    db = _aggregate_db(home)
    try:
        aggregate.apply(
            db, _agg_payload("device-a", generation="gen-1", sessions=[_agg_session("a" * 64)])
        , expected_device=None)
        aggregate.apply(
            db,
            _agg_payload(
                "device-b",
                generation="gen-draft",
                complete=False,
                status="partial",
                sessions=[_agg_session("b" * 64)],
            ),
         expected_device=None)
        assert len(aggregate.active_sessions(db, year=YEAR, source="claude", device_id=None)) == 1
        data = _scan_usage_body(home, monkeypatch)
    finally:
        db.close()

    assert data["sessions"] == 1  # 未完成 generation 的 session 不可见
    assert data["tokens_total"] == FULL_TOTAL  # 已知小计保留
    assert data["cost_usd"] is None  # 不宣告完整
    by_id = {row["id"]: row for row in data["agents"]}
    assert by_id["claude"]["cost_usd"] is None


@pytest.mark.parametrize("status", ["partial", "failed", "unsupported"])
def test_scan_usage_body_active_scope_non_complete_coverage_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    home = tmp_path / "home"
    db = _aggregate_db(home)
    try:
        aggregate.apply(
            db, _agg_payload("device-a", generation="gen-1", sessions=[_agg_session("a" * 64)])
        , expected_device=None)
        _mutate_active_coverage(db, device_id="device-a", source="claude", status=status)
        data = _scan_usage_body(home, monkeypatch)
    finally:
        db.close()

    assert data["sessions"] == 1
    assert data["tokens_total"] == FULL_TOTAL
    assert data["cost_usd"] is None


def test_scan_usage_body_active_coverage_must_cover_required_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    db = _aggregate_db(home)
    try:
        aggregate.apply(
            db, _agg_payload("device-a", generation="gen-1", sessions=[_agg_session("a" * 64)])
        , expected_device=None)
        _mutate_active_coverage(db, device_id="device-a", source="claude", sources=["codex"])
        data = _scan_usage_body(home, monkeypatch)
    finally:
        db.close()

    assert data["sessions"] == 1
    assert data["tokens_total"] == FULL_TOTAL
    assert data["cost_usd"] is None


def test_scan_usage_body_unknown_aggregate_evidence_not_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    db = _aggregate_db(home)
    try:
        unknown_key = _session_key("unknown-agg")
        unknown = _agg_session(
            unknown_key,
            slices=[_agg_slice(unknown_key, reported=(), derived=(), conflicts=())],
        )
        applied = aggregate.apply(
            db, _agg_payload("device-a", generation="gen-1", sessions=[unknown])
        , expected_device=None)
        assert applied["complete"] is True
        data = _scan_usage_body(home, monkeypatch)
    finally:
        db.close()

    assert data["sessions"] == 1
    assert data["tokens_total"] is None
    assert data["measured_tokens"] is None
    assert data["unpriced_tokens"] is None
    assert data["long_context_sessions"] is None
    assert data["unmetered_sessions"] == 1
    assert data["cost_usd"] is None


def test_scan_usage_body_incomplete_generation_is_not_visible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    db = _aggregate_db(home)
    try:
        aggregate.apply(
            db,
            _agg_payload(
                "device-a",
                generation="gen-draft",
                complete=False,
                status="partial",
                sessions=[_agg_session("a" * 64)],
            ),
         expected_device=None)
        assert aggregate.active_sessions(db, year=YEAR, source="claude", device_id=None) == []
        data = _scan_usage_body(home, monkeypatch)
    finally:
        db.close()

    assert data["sessions"] == 0
    assert data["empty"] is True
    assert data["tokens_total"] is None
    assert data["cost_usd"] is None
    assert data["agents"] == []


def test_scan_usage_body_old_generation_replaced_is_not_visible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    db = _aggregate_db(home)
    try:
        aggregate.apply(
            db, _agg_payload("device-a", generation="gen-old", sessions=[_agg_session("a" * 64)])
        , expected_device=None)
        new_usage = {"input": 10, "cached_input": 20, "cache_write": 0, "output": 30, "reasoning": 0}
        aggregate.apply(
            db,
            _agg_payload(
                "device-a",
                generation="gen-new",
                sessions=[
                    _agg_session("b" * 64, slices=[_agg_slice("b" * 64, usage=new_usage)])
                ],
            ),
         expected_device=None)
        assert [row["session_key"] for row in aggregate.active_sessions(db, year=YEAR, source="claude", device_id=None)] == [
            "b" * 64
        ]
        data = _scan_usage_body(home, monkeypatch)
    finally:
        db.close()

    assert data["sessions"] == 1
    assert data["tokens_total"] == 60
    assert data["cost_usd"] is not None


def test_scan_usage_body_keeps_host_parser_sessions_distinct_from_remote_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    transcript = home / ".claude" / "projects" / "-Users-synthetic-project" / "host-session.jsonl"
    transcript.parent.mkdir(parents=True, exist_ok=True)
    base = {"sessionId": "host-session", "cwd": "/Users/synthetic/project"}
    rows = [
        {**base, "type": "user", "timestamp": TS, "message": {"role": "user", "content": "合成问题"}},
        {
            **base,
            "type": "assistant",
            "timestamp": TS + 1,
            "message": {
                "id": "msg_host_1",
                "role": "assistant",
                "model": MODEL,
                "content": [{"type": "text", "text": "合成回答"}],
                "usage": {"input_tokens": 100, "cache_read_input_tokens": 20, "cache_creation_input_tokens": 0,
                          "output_tokens": 10},
            },
        },
    ]
    transcript.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    os.utime(transcript, (TS, TS))
    db = _aggregate_db(home)
    try:
        aggregate.apply(
            db, _agg_payload("device-a", generation="gen-1", sessions=[_agg_session("a" * 64)])
        , expected_device=None)
        data = _scan_usage_body(home, monkeypatch)
    finally:
        db.close()

    assert data["sessions"] == 2
    assert data["tokens_total"] == 130 + FULL_TOTAL
    by_id = {row["id"]: row for row in data["agents"]}
    assert by_id["claude"]["sessions"] == 2
    assert by_id["claude"]["tokens_total"] == 130 + FULL_TOTAL
