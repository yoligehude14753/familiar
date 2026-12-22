"""RC6 round-3 billing regressions (R2-15/R2-16 badges/R2-17).

All fixtures are synthetic JSONL/session objects. Prices come from the bundled snapshot
without a user override, so every expected amount is hand-checkable.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from pam.agent_ingest import sources
from pam.annual_report import badges, billing, census
from pam.annual_report.parsers import claude, jsonl_generic
from pam.annual_report.pricing import PriceBook
from pam.annual_report.types import Session, Usage, UsageEvidence

YEAR = 2026
EVIDENCE = UsageEvidence(parser="fixture", reported=("input", "cached_input", "cache_write", "output"))
STARTED = datetime(YEAR, 6, 3, 10, tzinfo=timezone.utc).timestamp()
SONNET = "claude-sonnet-4-5"


def _book() -> PriceBook:
    return PriceBook.load(with_override=False)


def _session(model: str, *, session_id: str = "r3-billing", usage_missing: int = 0) -> Session:
    return Session(
        source="claude",
        agent="claude",
        session_id=session_id,
        path=f"/tmp/{session_id}.jsonl",
        started_at=STARTED,
        ended_at=STARTED + 60,
        cwd="/Users/desk/rc6-r3-billing",
        model=model,
        turns=1,
        usage_missing=usage_missing,
    )


def _slices(model: str, *usages: Usage, session_id: str = "r3-billing", usage_missing: int = 0) -> Session:
    session = _session(model, session_id=session_id, usage_missing=usage_missing)
    for usage in usages:
        session.push_slice(usage, model=model)
    return session


def _aggregate(sessions: list[Session], *, language: str = "zh") -> dict:
    return census._aggregate(
        sessions,
        year=YEAR,
        zone=timezone.utc,
        tz_name="UTC",
        language=language,
        generated_at="2026-12-19T00:00:00+00:00",
        files=len(sessions),
        bytes_=0,
        elapsed_ms=0,
        empty_note="empty",
    )


def _jsonl(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")
    return path


def _assistant_row(source_id: str, *, mid: str | None = None, rid: str | None = None,
                   round_id: str | None = None, usage: dict | None = None, top_id: str | None = None) -> dict:
    stamp = "2026-06-03T10:00:10+00:00"
    usage_value = {"input_tokens": 110_000, "cache_read_input_tokens": 0,
                   "cache_creation_input_tokens": 0, "output_tokens": 0}
    if usage is not None:
        usage_value = usage
    if source_id == "pi":
        row: dict = {
            "type": "message",
            "timestamp": stamp,
            "message": {"role": "assistant", "model": SONNET, "content": [{"type": "text", "text": "done"}]},
        }
        if top_id is not None:
            row["id"] = top_id
    else:
        row = {
            "type": "assistant",
            "timestamp": stamp,
            "message": {"role": "assistant", "model": SONNET, "content": [{"type": "text", "text": "done"}]},
        }
    if mid is not None:
        row["message"]["id"] = mid
    if rid is not None:
        row["requestId"] = rid
    if round_id is not None:
        row["roundId"] = round_id
    if usage is not None:
        row["message"]["usage"] = usage_value
    return row


def _parse_generic(source_id: str, path: Path) -> Session:
    source = sources.BY_ID[source_id]
    handler = getattr(jsonl_generic, f"parse_{source_id}")
    got = handler(source, path, year=YEAR, tz=timezone.utc)
    assert len(got) == 1
    return got[0]


@pytest.mark.parametrize("source_id", ["qoder", "codebuddy", "pi"])
def test_r2_15_jsonl_one_reported_turn_plus_one_missing_turn_is_partial(tmp_path: Path, source_id: str) -> None:
    rows = [
        _assistant_row(source_id, mid="m1", usage={"input_tokens": 110_000, "cache_read_input_tokens": 0,
                                                    "cache_creation_input_tokens": 0, "output_tokens": 0}),
        _assistant_row(source_id, mid="m2"),
    ]
    session = _parse_generic(source_id, _jsonl(tmp_path / f"{source_id}.jsonl", rows))
    assert session.usage_missing == 1

    tokens, cost = billing.build_billing([session], _book())
    assert tokens["status"] == "partial" and tokens["available"] is False
    assert tokens["dimensions"]["total"]["value"] is None
    assert tokens["dimensions"]["total"]["known_sum"] == 110_000
    assert cost["available"] is False and cost["priced"] is False
    view = billing.present(tokens, cost, lang="zh", year=YEAR)
    assert view["cost"]["amount"] is None and view["cost"]["display"] == "—"
    assert "折合官方 API 价 $0.33" not in view["accessible"]


@pytest.mark.parametrize(
    ("source_id", "identity"),
    [
        ("qoder", {"mid": "same-turn"}),
        ("codebuddy", {"rid": "req-1"}),
        ("pi", {"top_id": "entry-1"}),
        ("pi", {"round_id": "round-1"}),
    ],
)
def test_r2_15_jsonl_retry_with_complete_usage_clears_same_turn_missing(
        tmp_path: Path, source_id: str, identity: dict[str, str]) -> None:
    missing = _assistant_row(source_id, **identity)
    complete = _assistant_row(source_id, **identity, usage={
        "input_tokens": 110_000, "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0, "output_tokens": 0,
    })
    session = _parse_generic(source_id, _jsonl(tmp_path / f"{source_id}-retry.jsonl", [missing, complete]))
    assert session.usage_missing == 0
    tokens, cost = billing.build_billing([session], _book())
    assert tokens["available"] is True and tokens["status"] == "reported"
    assert tokens["total"] == 110_000
    assert cost["available"] is True and cost["usd"] == pytest.approx(0.33)


def test_r2_15_jsonl_missing_counts_each_distinct_logical_turn_once(tmp_path: Path) -> None:
    rows = [
        _assistant_row("qoder", mid="m1", usage={"input_tokens": 110_000, "cache_read_input_tokens": 0,
                                                  "cache_creation_input_tokens": 0, "output_tokens": 0}),
        _assistant_row("qoder", mid="m2"),
        _assistant_row("qoder", mid="m2"),
        _assistant_row("qoder", mid="m3"),
    ]
    session = _parse_generic("qoder", _jsonl(tmp_path / "qoder-missing.jsonl", rows))
    assert session.usage_missing == 2


def test_r2_15_jsonl_explicit_zero_turn_is_preserved_when_session_has_usage(tmp_path: Path) -> None:
    explicit_zero = {"input_tokens": 0, "cache_read_input_tokens": 0,
                     "cache_creation_input_tokens": 0, "output_tokens": 0}
    rows = [
        _assistant_row("qoder", mid="m1", usage={"input_tokens": 110_000, "cache_read_input_tokens": 0,
                                                  "cache_creation_input_tokens": 0, "output_tokens": 0}),
        _assistant_row("qoder", mid="m2", usage=explicit_zero),
    ]
    session = _parse_generic("qoder", _jsonl(tmp_path / "qoder-zero.jsonl", rows))
    assert session.usage_missing == 0
    assert session.zero_usage_evidence
    tokens, cost = billing.build_billing([session], _book())
    assert tokens["available"] is True and tokens["reported"] is True
    assert tokens["total"] == 110_000
    assert cost["available"] is True and cost["usd"] == pytest.approx(0.33)


def _claude_rows(usages: list[dict | None]) -> list[dict]:
    rows = []
    for idx, usage in enumerate(usages):
        row = {
            "type": "assistant",
            "timestamp": f"2026-06-03T10:00:{idx + 10:02d}+00:00",
            "sessionId": "claude-r3",
            "cwd": "/Users/desk/rc6-r3-billing",
            "message": {
                "id": f"msg-{idx}",
                "role": "assistant",
                "model": SONNET,
                "content": [{"type": "text", "text": "done"}],
            },
        }
        if usage is not None:
            row["message"]["usage"] = usage
        rows.append(row)
    return rows


def test_r2_15_claude_missing_then_complete_same_message_is_not_missing(tmp_path: Path) -> None:
    rows = _claude_rows([None, {"input_tokens": 110_000, "cache_read_input_tokens": 0,
                                "cache_creation_input_tokens": 0, "output_tokens": 0}])
    rows[0]["message"]["id"] = rows[1]["message"]["id"] = "same-message"
    path = _jsonl(tmp_path / ".claude/projects/-Users-desk-p/claude-r3.jsonl", rows)
    got = claude.parse(SimpleNamespace(id="claude", agent="claude"), path, year=YEAR, tz=timezone.utc)
    assert len(got) == 1
    session = got[0]
    assert session.usage_missing == 0
    tokens, cost = billing.build_billing([session], _book())
    assert tokens["available"] is True and tokens["status"] == "reported"
    assert cost["available"] is True and cost["usd"] == pytest.approx(0.33)


def test_r2_15_claude_partial_dimensions_mark_session_unmetered_and_withhold_cost(tmp_path: Path) -> None:
    rows = _claude_rows([{"input_tokens": 110_000}])
    path = _jsonl(tmp_path / ".claude/projects/-Users-desk-p/claude-partial.jsonl", rows)
    got = claude.parse(SimpleNamespace(id="claude", agent="claude"), path, year=YEAR, tz=timezone.utc)
    assert len(got) == 1
    session = got[0]
    tokens, cost = billing.build_billing([session], _book())
    assert tokens["status"] == "partial" and tokens["available"] is False
    assert tokens["dimensions"]["total"]["value"] is None
    assert tokens["dimensions"]["total"]["known_sum"] == 110_000
    assert cost["available"] is False and cost["priced"] is False
    view = billing.present(tokens, cost, lang="zh", year=YEAR)
    assert view["total"]["available"] is False and view["total"]["value"] is None
    assert view["cost"]["amount"] is None and view["cost"]["display"] == "—"

    summary = census._usage_summary([session], _book())
    assert summary["unmetered_sessions"] == 1
    assert summary["cost_usd"] is None
    assert summary["tokens_total"] == 110_000
    assert summary["measured_tokens"] == 110_000


# ---------------------------------------------------------------- R2-17 priced usage + precision


@pytest.mark.parametrize(
    "known_session",
    [
        _session(SONNET, session_id="known-missing", usage_missing=1),
        _session(SONNET, session_id="known-zero-evidence"),
    ],
    ids=["missing-usage", "no-metering-evidence"],
)
def test_r2_17_known_model_without_actual_priced_usage_has_no_zero_subtotal(known_session: Session) -> None:
    unknown = _slices("mystery-model-9000", Usage(input=6_000, evidence=EVIDENCE), session_id="unknown")
    tokens, cost = billing.build_billing([known_session, unknown], _book())
    assert cost["by_model"] == []
    view = billing.present(tokens, cost, lang="zh", year=YEAR)
    cv = view["cost"]
    assert cv["has_priced_usage"] is False
    assert cv["amount"] is None and cv["known_subtotal"] is None
    assert cv["display"] == "—" and cv["known_subtotal_display"] == "—"
    assert cv["by_model"] == []
    assert "已计价小计" not in view["accessible"]
    assert "$0.00" not in view["accessible"]
    assert cv["unpriced_tokens"] == 6_000
    assert cost["unpriced_models"] == ["mystery-model-9000"]


def test_r2_17_known_model_zero_evidence_alone_has_empty_by_model_and_no_priced_flag() -> None:
    session = _session(SONNET)
    session.zero_usage_evidence = (EVIDENCE,)
    _tokens, cost = billing.build_billing([session], _book())
    assert cost["by_model"] == []
    view = billing.present(_tokens, cost, lang="zh", year=YEAR)
    assert view["cost"]["by_model"] == []
    assert view["cost"]["has_priced_usage"] is False
    assert view["cost"]["known_subtotal"] is None
    assert view["cost"]["known_subtotal_display"] == "—"
    assert "已计价小计" not in view["accessible"]


def test_r2_17_o3_large_amount_rounds_and_formats_identically_everywhere() -> None:
    session = _slices("o3", Usage(input=500_248_000, evidence=EVIDENCE))
    tokens, cost = billing.build_billing([session], _book())
    assert cost["available"] is True and cost["priced"] is True
    assert cost["usd"] == 1000.5 and isinstance(cost["usd"], float)
    assert cost["by_model"][0]["model"] == "o3"
    assert cost["by_model"][0]["usd"] == 1000.5
    assert cost["by_model"][0]["usd_display"] == "$1,001"
    assert sum(row["usd"] for row in cost["by_model"]) == cost["usd"]

    view = billing.present(tokens, cost, lang="zh", year=YEAR)
    assert view["cost"]["amount"] == 1000.5
    assert view["cost"]["display"] == "$1,001"
    assert view["cost"]["by_model"] == cost["by_model"]
    assert view["by_model"] == cost["by_model"]
    assert "折合官方 API 价 $1,001" in view["accessible"]
    assert "$1,000" not in view["accessible"]

    summary = census._usage_summary([session], _book())
    assert summary["cost_usd"] == 1000.5


def test_r2_17_o3_half_up_cent_reaches_agents_models_and_census_usage() -> None:
    session = _slices("o3", Usage(input=502_500, evidence=EVIDENCE))
    tokens, cost = billing.build_billing([session], _book())
    assert cost["usd"] == 1.01 and cost["by_model"][0]["usd"] == 1.01
    assert cost["by_model"][0]["usd_display"] == "$1.01"
    view = billing.present(tokens, cost, lang="zh", year=YEAR)
    assert view["cost"]["display"] == "$1.01" and view["cost"]["by_model"][0]["usd_display"] == "$1.01"

    data = _aggregate([session])
    assert data["cost"]["usd"] == 1.01
    assert data["agents"][0]["usd"] == 1.01
    assert data["models"][0]["usd"] == 1.01
    assert census._usage_summary([session], _book())["cost_usd"] == 1.01


# ---------------------------------------------------------------- R2-16 badges consume unified billing facts


@pytest.mark.parametrize("language", ["zh", "en"])
def test_r2_16_badges_never_claim_zero_raw_cost_for_unpriced_usage(language: str) -> None:
    session = _slices("mystery-model-9000", Usage(input=150_000_000, evidence=EVIDENCE))
    data = _aggregate([session], language=language)
    rows = badges.labels(data)
    spender = next(row for row in rows if row["id"] == "big_spender")
    assert "150.00M" in spender["desc"]
    assert "$0.00" not in spender["desc"]
    assert "无缓存原价" not in spender["desc"]
    assert "at uncached rates" not in spender["desc"]
    assert badges.evaluate(data)["cache_saver"]["hit"] is False


def test_r2_16_badges_do_not_present_partial_or_unpriced_cost_as_complete() -> None:
    known = _slices(SONNET, Usage(input=100_000, output=10_000, evidence=EVIDENCE), session_id="known")
    unknown = _slices("mystery-model-9000", Usage(input=150_000_000, evidence=EVIDENCE), session_id="unknown")
    data = _aggregate([known, unknown])
    rows = badges.labels(data)
    spender = next(row for row in rows if row["id"] == "big_spender")
    assert "150.11M" in spender["desc"]
    assert "无缓存原价" not in spender["desc"]
    assert "$0.45" not in spender["desc"]
    assert "$0.00" not in spender["desc"]

    partial = _slices(SONNET, Usage(input=110_000, evidence=EVIDENCE), usage_missing=1)
    data_partial = _aggregate([partial])
    assert badges.evaluate(data_partial)["big_spender"]["hit"] is False
    assert all("$0.00" not in row["desc"] for row in badges.labels(data_partial))


def test_r2_16_badges_cache_saver_uses_complete_billing_savings_only() -> None:
    cached = Usage(input=1_000_000, cached_input=300_000_000, evidence=EVIDENCE)
    known = _slices(SONNET, cached, session_id="known")
    unknown = _slices("mystery-model-9000", Usage(input=6_000, evidence=EVIDENCE), session_id="unknown")
    data = _aggregate([known, unknown])
    assert data["cost"]["available"] is False and data["cost"]["status"] == "unpriced"
    assert badges.evaluate(data)["cache_saver"]["hit"] is False
    assert all(row["id"] != "cache_saver" for row in badges.labels(data))


def test_r3_review_unmetered_user_only_session_invalidates_aggregate_total_and_cost():
    """同一组里一个完整会话 + 一个只有用户消息的独立会话：总额/成本不能仍报已上报的完整值。"""
    complete = _slices(SONNET, Usage(input=110_000, output=0, cached_input=0, cache_write=0, evidence=EVIDENCE),
                       session_id="complete")
    user_only = _session(SONNET, session_id="bare-user-only")
    tokens = billing.build_tokens([complete, user_only])
    assert tokens["available"] is False and tokens["status"] != "reported"
    assert tokens["missing_sessions"] == 1
    summary = census._usage_summary([complete, user_only], _book())
    assert summary["unmetered_sessions"] == 1 and summary["cost_usd"] is None
    agg = _aggregate([complete, user_only])
    assert agg["tokens"]["available"] is False
    assert agg["tokens"]["missing_sessions"] == 1


def test_r3_review_explicit_zero_usage_is_reported_zero_not_estimated_token(tmp_path):
    """Qoder 单回合 message.usage 四维显式为 0：保留已上报的 0 证据，不算 estimated 1 token。"""
    path = _jsonl(tmp_path / "zero.jsonl", [
        {"type": "user", "timestamp": "2026-06-09T10:00:00+08:00",
         "message": {"role": "user", "content": "只问一句"}},
        {"type": "assistant", "timestamp": "2026-06-09T10:00:20+08:00",
         "message": {"role": "assistant", "model": "qfmodel", "content": [{"type": "text", "text": "好的，已经完成。"}],
                     "usage": {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0,
                               "cache_creation_input_tokens": 0}}},
    ])
    session = jsonl_generic.parse_qoder(sources.BY_ID["qoder"], path, year=YEAR, tz=timezone.utc)[0]
    assert session.estimated is False and session.usage.total == 0
    assert session.slices == () and len(session.zero_usage_evidence) == 1
    tokens = billing.build_tokens([session])
    assert tokens["status"] == "reported" and tokens["available"] is True
    assert tokens["reported"] is True and tokens["records"] == 1 and tokens["total"] == 0
    assert tokens["estimated_sessions"] == 0 and tokens["missing_sessions"] == 0
    cost = billing.build_cost([session], _book(), tokens=tokens)
    assert cost["usd"] == 0.0 and cost["available"] is True and cost["by_model"] == []
    view = billing.present(tokens, cost, "zh", year=YEAR)
    assert view["cost"]["amount"] == 0.0 and view["cost"]["available"] is True
    assert view["cost"]["has_priced_usage"] is False and view["cost"]["by_model"] == []


def test_r3_review_claude_empty_usage_and_na_value_do_not_count_as_reported(tmp_path: Path) -> None:
    path = _jsonl(tmp_path / ".claude/projects/-Users-desk-p/claude-empty.jsonl", _claude_rows([
        {"input_tokens": 110_000, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "output_tokens": 0},
        {},
    ]))
    got = claude.parse(SimpleNamespace(id="claude", agent="claude"), path, year=YEAR, tz=timezone.utc)
    assert len(got) == 1
    session = got[0]
    assert session.usage_missing == 1
    tokens, _cost = billing.build_billing([session], _book())
    assert tokens["available"] is False and tokens["status"] != "reported"
    assert tokens["missing_sessions"] == 1

    path2 = _jsonl(tmp_path / ".claude/projects/-Users-desk-p/claude-na.jsonl", _claude_rows([
        {"input_tokens": 110_000, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "output_tokens": "N/A"},
    ]))
    session2 = claude.parse(SimpleNamespace(id="claude", agent="claude"), path2, year=YEAR, tz=timezone.utc)[0]
    assert session2.slices[0].usage.evidence.reported == ("input", "cached_input", "cache_write")
    tokens2, cost2 = billing.build_billing([session2], _book())
    assert tokens2["available"] is False and tokens2["status"] == "partial"
    assert cost2["available"] is False and cost2["priced"] is False


def test_r3_review_same_id_partial_tail_preserves_complete_snapshot_dimensions(tmp_path: Path) -> None:
    rows = _claude_rows([
        {"input_tokens": 110_000, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "output_tokens": 0},
        {"input_tokens": 110_000},
    ])
    rows[0]["message"]["id"] = rows[1]["message"]["id"] = "same-full-then-partial"
    path = _jsonl(tmp_path / ".claude/projects/-Users-desk-p/claude-merge.jsonl", rows)
    session = claude.parse(SimpleNamespace(id="claude", agent="claude"), path, year=YEAR, tz=timezone.utc)[0]
    assert session.estimated is False
    tokens, cost = billing.build_billing([session], _book())
    assert tokens["available"] is True and tokens["status"] == "reported"
    assert tokens["total"] == 110_000 and cost["usd"] == pytest.approx(0.33)


@pytest.mark.parametrize("source_id", ["qoder", "codebuddy", "pi"])
def test_r3_review_explicit_zero_usage_all_jsonl_sources_not_estimated(tmp_path: Path, source_id: str) -> None:
    zero = {"input_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "output_tokens": 0}
    extra = {"mid": "zero-1"} if source_id != "pi" else {"top_id": "zero-1"}
    session = _parse_generic(source_id, _jsonl(tmp_path / f"{source_id}-zero.jsonl", [_assistant_row(source_id, **extra, usage=zero)]))
    assert session.estimated is False and session.usage.total == 0
    assert session.slices == () and len(session.zero_usage_evidence) == 1
    tokens = billing.build_tokens([session])
    assert tokens["status"] == "reported" and tokens["available"] is True
    assert tokens["records"] == 1 and tokens["estimated_sessions"] == 0


# ================================================================ 第四轮复审前加固（R3-14～16）

def test_r4_usage_incremental_output_and_complementary_fragments_merge_per_dimension(tmp_path: Path) -> None:
    # 同一 message id：完整初始快照后仅补 output=10000，较小片段仍须更新 output。
    path = _jsonl(tmp_path / ".claude/projects/-Users-desk-p/claude-increment.jsonl", _claude_rows([
        {"input_tokens": 110_000, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "output_tokens": 0},
        {"output_tokens": 10_000},
    ]))
    rows = json.loads(path.read_text(encoding="utf-8").splitlines()[0]) if False else None
    data_rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
    data_rows[0]["message"]["id"] = data_rows[1]["message"]["id"] = "msg-increment"
    path.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in data_rows) + "\n", encoding="utf-8")
    session = claude.parse(SimpleNamespace(id="claude", agent="claude"), path, year=YEAR, tz=timezone.utc)[0]
    assert session.usage.total == 120_000
    tokens, cost = billing.build_billing([session], _book())
    assert tokens["available"] is True and tokens["total"] == 120_000
    assert cost["usd"] == pytest.approx(0.48)

    for order in ("input-first", "output-first"):
        parts = ([{"input_tokens": 110_000, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
                  {"output_tokens": 10_000}] if order == "input-first" else
                 [{"output_tokens": 10_000},
                  {"input_tokens": 110_000, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}])
        path2 = _jsonl(tmp_path / f".claude/projects/-Users-desk-p/claude-{order}.jsonl", _claude_rows(parts))
        data_rows = [json.loads(x) for x in path2.read_text(encoding="utf-8").splitlines()]
        data_rows[0]["message"]["id"] = data_rows[1]["message"]["id"] = f"msg-{order}"
        path2.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in data_rows) + "\n", encoding="utf-8")
        s2 = claude.parse(SimpleNamespace(id="claude", agent="claude"), path2, year=YEAR, tz=timezone.utc)[0]
        assert s2.usage.total == 120_000
        t2, c2 = billing.build_billing([s2], _book())
        assert t2["available"] is True and t2["status"] == "reported" and c2["usd"] == pytest.approx(0.48)


@pytest.mark.parametrize("source_id", ["qoder", "codebuddy", "pi"])
@pytest.mark.parametrize("bad_value", [-1, 0.7])
def test_r4_invalid_integer_usage_is_not_reported_zero(tmp_path: Path, source_id: str, bad_value) -> None:
    extra = {"mid": "bad-1"} if source_id != "pi" else {"top_id": "bad-1"}
    usage = {"input_tokens": 110_000, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "output_tokens": bad_value}
    session = _parse_generic(source_id, _jsonl(tmp_path / f"{source_id}-bad.jsonl", [_assistant_row(source_id, **extra, usage=usage)]))
    assert "output" not in session.slices[0].usage.evidence.reported
    tokens, cost = billing.build_billing([session], _book())
    assert tokens["available"] is False and tokens["status"] == "partial"
    assert cost["available"] is False and cost["priced"] is False


@pytest.mark.parametrize("source_id", ["qoder", "codebuddy", "pi"])
def test_r4_explicit_zero_usage_summary_is_known_zero_not_none(tmp_path: Path, source_id: str) -> None:
    zero = {"input_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "output_tokens": 0}
    extra = {"mid": "zero-known"} if source_id != "pi" else {"top_id": "zero-known"}
    session = _parse_generic(source_id, _jsonl(tmp_path / f"{source_id}-known-zero.jsonl", [_assistant_row(source_id, **extra, usage=zero)]))
    summary = census._usage_summary([session], _book())
    assert summary["tokens_total"] == 0 and summary["measured_tokens"] == 0
    assert summary["unmetered_sessions"] == 0 and summary["cost_usd"] == 0.0
    view = billing.present(billing.build_tokens([session]), billing.build_cost([session], _book()), "zh", year=YEAR)
    assert view["total"]["available"] is True and view["total"]["value"] == 0
    assert view["cost"]["available"] is True and view["cost"]["amount"] == 0.0


# ================================================================ 第五轮补漏（冲突保留/缓存分片/零分片/Unicode）

def _usage4(inp: int, cached: int, write: int, out: int) -> Usage:
    return Usage(input=inp, cached_input=cached, cache_write=write, output=out,
                 evidence=UsageEvidence(parser="fixture", reported=("input", "cached_input", "cache_write", "output")))


def test_r5_conflict_keeps_agreed_dimensions_and_stays_unresolved_after_later_fragment() -> None:
    from pam.annual_report.types import merge_usage_snapshots
    first = _usage4(110_000, 0, 20_000, 10_000)
    second = _usage4(110_000, 0, 10_000, 20_000)
    merged = merge_usage_snapshots(first, second)
    assert merged.input == 110_000 and merged.cached_input == 0
    assert set(merged.evidence.conflicts) == {"cache_write", "output"}
    assert "input" in merged.evidence.reported and "cache_write" not in merged.evidence.reported
    # 再补一个片段不能把已经冲突的维度重新变成已确认，也不能清掉共同 input。
    third = Usage(cache_write=10_000, output=20_000, evidence=UsageEvidence(parser="fixture", reported=("cache_write", "output")))
    final = merge_usage_snapshots(merged, third)
    assert final.input == 110_000 and "input" in final.evidence.reported
    assert set(final.evidence.conflicts) == {"cache_write", "output"}
    assert "cache_write" not in final.evidence.reported and "output" not in final.evidence.reported
    # 零与非零冲突同样不确定：不能拿旧值或零计价。
    z = merge_usage_snapshots(_usage4(110_000, 0, 0, 10_000), _usage4(110_000, 0, 10_000, 0))
    assert z.input == 110_000 and set(z.evidence.conflicts) == {"cache_write", "output"}


def test_r5_split_cache_fragment_matches_single_package_and_explicit_zero_fragment_not_dropped() -> None:
    from pam.annual_report.types import merge_usage_snapshots
    whole = jsonl_generic.usage_from({"input_tokens": 110_000, "cache_read_input_tokens": 50_000, "cache_creation_input_tokens": 0, "output_tokens": 10_000})
    first = jsonl_generic.usage_from({"input_tokens": 110_000, "output_tokens": 10_000})
    cache = jsonl_generic.usage_from({"cache_read_input_tokens": 50_000, "cache_creation_input_tokens": 0})
    split = merge_usage_snapshots(first, cache)
    assert (split.input, split.cached_input, split.cache_write, split.output) == (whole.input, whole.cached_input, whole.cache_write, whole.output) == (60_000, 50_000, 0, 10_000)
    zero_cache = jsonl_generic.usage_from({"cache_read_input_tokens": 0, "cache_creation_input_tokens": 0})
    assert zero_cache is not None
    first_zero = jsonl_generic.usage_from({"input_tokens": 110_000, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "output_tokens": 10_000})
    merged_zero = merge_usage_snapshots(first_zero, zero_cache)
    assert (merged_zero.input, merged_zero.cached_input, merged_zero.cache_write, merged_zero.output) == (110_000, 0, 0, 10_000)
    assert set(merged_zero.evidence.reported) == {"input", "cached_input", "cache_write", "output"}


def test_r5_unicode_superscript_is_not_integer_and_partial_known_zero_usage_summary(tmp_path: Path) -> None:
    assert jsonl_generic._as_int("²") is None
    assert jsonl_generic.usage_from({"output_tokens": "²"}) is None
    # 只报 input=0：账单 partial 已知小计 0；usage 汇总也应给出已知 0 的 tokens_total/measured_tokens，但费用不计价。
    zero_input = Usage(input=0, evidence=UsageEvidence(parser="fixture", reported=("input",)))
    session = _slices(SONNET, zero_input)
    tokens, cost = billing.build_billing([session], _book())
    assert tokens["status"] == "partial" and tokens["total"] == 0 and cost["available"] is False
    summary = census._usage_summary([session], _book())
    assert summary["tokens_total"] == 0 and summary["measured_tokens"] == 0 and summary["cost_usd"] is None


def test_r6_cache_inclusion_source_aware_and_huge_digit_string_localized() -> None:
    from pam.annual_report.types import merge_usage_snapshots
    # jsonl_generic（Qoder/CodeBuddy/Pi）整包与 A/B 任意顺序/重复片段一致。
    whole = jsonl_generic.usage_from({"input_tokens": 110_000, "cache_read_input_tokens": 50_000, "cache_creation_input_tokens": 0, "output_tokens": 10_000})
    A = jsonl_generic.usage_from({"input_tokens": 110_000, "output_tokens": 10_000})
    B = jsonl_generic.usage_from({"cache_read_input_tokens": 50_000, "cache_creation_input_tokens": 0})
    ab = merge_usage_snapshots(A, B); ba = merge_usage_snapshots(B, A); aba = merge_usage_snapshots(merge_usage_snapshots(A, B), A)
    for got in (ab, ba, aba):
        assert (got.input, got.cached_input, got.cache_write, got.output) == (whole.input, whole.cached_input, whole.cache_write, whole.output) == (60_000, 50_000, 0, 10_000)
        assert got.total == whole.total == 120_000
    # Claude 原生 input 不含缓存：A 的 110000 input + B 的 50000 cached_read 是两笔独立维度，不能扣减 input。
    cw = UsageEvidence(parser="claude", reported=("input", "cached_input", "cache_write", "output"), cache_in_input=False)
    ca = Usage(input=110_000, output=10_000, evidence=UsageEvidence(parser="claude", reported=("input", "output"), cache_in_input=False))
    cb = Usage(cached_input=50_000, cache_write=0, evidence=UsageEvidence(parser="claude", reported=("cached_input", "cache_write"), cache_in_input=False))
    cw_usage = Usage(input=110_000, cached_input=50_000, output=10_000, evidence=cw)
    for got in (merge_usage_snapshots(ca, cb), merge_usage_snapshots(cb, ca), merge_usage_snapshots(merge_usage_snapshots(ca, cb), ca)):
        assert (got.input, got.cached_input, got.cache_write, got.output) == (110_000, 50_000, 0, 10_000)
        assert got.total == cw_usage.total == 170_000
    # Python 整数字符串位数上限：超长数字只影响该维度，不能抛异常丢整场。
    huge = "9" * 4301
    assert jsonl_generic._as_int(huge) is None
    assert jsonl_generic.usage_from({"output_tokens": huge}) is None
    ok_usage = jsonl_generic.usage_from({"input_tokens": 110_000, "output_tokens": 10_000})
    bad_usage = jsonl_generic.usage_from({"output_tokens": huge})
    assert ok_usage is not None and bad_usage is None


def test_r7_huge_numbers_do_not_break_billing_or_drop_rows() -> None:
    # 31 位 9 超过安全 token 范围应判缺失，不能进入 Decimal.quantize 抛异常；309 位 JSON 整数不因 float 溢出丢整场。
    assert jsonl_generic._as_int("9" * 31) is None
    assert claude._valid_count(10 ** 308) is False and claude._valid_count(0) is True
    from pam.annual_report.parsers.common import _json_safe_int
    assert _json_safe_int("9" * 309) == "9" * 309 and jsonl_generic._as_int(_json_safe_int("9" * 309)) is None
    # 超大整数消息 ID 保留原文本，不同 ID 不能因为统一哨兵被合并为同一回合
    assert _json_safe_int("123456789012345678901") != _json_safe_int("123456789012345678902")


def test_r7a_explicit_zero_conflict_all_orders_same_known_subtotal_and_conflicts() -> None:
    from itertools import permutations
    from pam.annual_report.types import merge_usage_snapshots
    P = jsonl_generic.usage_from({"cache_creation_input_tokens": 0, "output_tokens": 10_000})
    Q = jsonl_generic.usage_from({"cache_creation_input_tokens": 10_000, "output_tokens": 0})
    T = jsonl_generic.usage_from({"input_tokens": 110_000, "cache_read_input_tokens": 0})
    for order in permutations((("P", P), ("Q", Q), ("T", T))):
        got = order[0][1]
        for _, usage in order[1:]:
            got = merge_usage_snapshots(got, usage)
        assert got.input == 110_000 and got.total == 110_000, "".join(k for k, _ in order)
        assert set(got.evidence.conflicts) == {"cache_write", "output"}, "".join(k for k, _ in order)
        assert "cache_write" not in got.evidence.reported and "output" not in got.evidence.reported
