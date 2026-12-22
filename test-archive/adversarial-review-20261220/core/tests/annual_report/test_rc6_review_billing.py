"""W24 R2 regressions: known subtotals, unpriced cost semantics, and money precision.

The fixtures use synthetic sessions only. Prices are the built-in snapshot, never a
user override, so every expected amount can be checked by hand.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from pam.annual_report import billing, census, narrative, rpc
from pam.annual_report.pricing import (
    UNKNOWN_MODEL_ID,
    UNKNOWN_PRICE,
    Price,
    PriceBook,
    cost,
    normalize_model,
)
from pam.annual_report.types import Session, Usage, UsageEvidence

YEAR = 2026
EVIDENCE = UsageEvidence(parser="fixture", reported=("input", "cached_input", "cache_write", "output"))
STARTED = datetime(YEAR, 3, 4, 10, tzinfo=timezone.utc).timestamp()


def _book() -> PriceBook:
    return PriceBook.load(with_override=False)


def _session(model: str, *, session_id: str = "rc6-billing", usage_missing: int = 0) -> Session:
    return Session(
        source="claude",
        agent="claude",
        session_id=session_id,
        path=f"/tmp/{session_id}.jsonl",
        started_at=STARTED,
        ended_at=STARTED + 60,
        cwd="/Users/desk/rc6-billing",
        model=model,
        turns=1,
        usage_missing=usage_missing,
    )


def _slices(model: str, *usages: Usage, session_id: str = "rc6-billing", usage_missing: int = 0) -> Session:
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


def _chat_view(data: dict, story: dict, *, language: str = "zh") -> dict:
    payload = rpc._payload(
        art={},
        census=data,
        narrative=story,
        angles={},
        themes={},
        labels=[],
        audit={"checked": 0, "leaks": []},
        llm="offline",
        timings={"semantics_ms": 0, "themes_ms": 0, "angles_ms": 0},
        title="t",
        generated_at="",
        lang=language,
    )
    return payload["billing"]


def _known_scene(*, same_session: bool) -> list[Session]:
    reported = _slices("claude-sonnet-4-5", Usage(input=110_000, evidence=EVIDENCE), session_id="reported")
    if same_session:
        # One reported reply and one assistant reply whose usage was missing in the same session.
        reported.usage_missing = 1
        return [reported]
    missing = _session("claude-sonnet-4-5", session_id="missing", usage_missing=1)
    return [reported, missing]


# ---------------------------------------------------------------- W24.1 known subtotal


@pytest.mark.parametrize("same_session", [True, False], ids=["same-session", "aggregate"])
def test_known_token_subtotal_survives_reported_and_missing_evidence(same_session: bool) -> None:
    sessions = _known_scene(same_session=same_session)
    data = _aggregate(sessions)
    tokens, cost = data["tokens"], data["cost"]
    assert tokens["status"] == "partial" and tokens["available"] is False
    assert tokens["total"] == 110_000  # retained numeric subtotal for clients
    assert tokens["dimensions"]["total"]["value"] is None  # never a complete total
    assert tokens["dimensions"]["total"]["known_sum"] == 110_000

    view = billing.present(tokens, cost, lang="zh", year=YEAR)
    total = view["total"]
    assert total["available"] is False and total["value"] is None
    assert total["label"] == "已知小计" and total["status"] == "partial"
    assert total["known_sum"] == 110_000 and total["display"] == "110,000"
    assert view["ratios"] is None
    assert "已知小计 110,000 Token" in view["accessible"]
    assert "总计 —" not in view["accessible"]

    story = narrative.build(data, lang="zh")
    assert story["billing"] == view
    assert _chat_view(data, story) == view

    english = billing.present(tokens, cost, lang="en", year=YEAR)
    assert english["total"]["label"] == "Known subtotal"
    assert english["total"]["display"] == "110,000"
    assert "Known subtotal 110,000 Token" in english["accessible"]


def test_reported_zero_plus_missing_record_is_known_zero_not_unknown() -> None:
    session = _session("claude-sonnet-4-5", usage_missing=1)
    session.zero_usage_evidence = (EVIDENCE,)
    tokens, cost = billing.build_billing([session], _book())
    assert tokens["status"] == "partial" and tokens["available"] is False
    assert tokens["dimensions"]["total"]["known_sum"] == 0
    view = billing.present(tokens, cost, lang="zh", year=YEAR)
    assert view["total"]["available"] is False and view["total"]["value"] is None
    assert view["total"]["label"] == "已知小计"
    assert view["total"]["display"] == "0"
    assert "已知小计 0 Token" in view["accessible"]


# ---------------------------------------------------------------- W24.2 unpriced-only cost


@pytest.mark.parametrize("language", ["zh", "en"])
def test_unknown_only_has_no_priced_subtotal_or_zero_dollar_claim(language: str) -> None:
    session = _slices("mystery-model-9000", Usage(input=6_000, evidence=EVIDENCE))
    data = _aggregate([session], language=language)
    tokens, cost = data["tokens"], data["cost"]
    assert tokens["total"] == 6_000 and tokens["available"] is True
    assert cost["available"] is False and cost["priced"] is False and cost["status"] == "unpriced"
    assert cost["usd"] == 0.0 and cost["by_model"] == []
    assert cost["unpriced_tokens"] == 6_000 and cost["unpriced_models"] == ["mystery-model-9000"]

    view = billing.present(tokens, cost, lang=language, year=YEAR)
    cv = view["cost"]
    assert cv["available"] is False and cv["priced"] is False
    assert cv["amount"] is None and cv["display"] == "—"
    assert cv["known_subtotal"] is None and cv["known_subtotal_display"] == "—"
    assert cv.get("has_priced_usage") is False
    note = "未计价" if language == "zh" else "unpriced"
    subtotal_claim = "已计价小计" if language == "zh" else "Priced subtotal"
    assert note in cv["note"] and note in view["accessible"]
    assert subtotal_claim not in view["accessible"]
    assert "$0.00" not in view["accessible"]
    assert cv["unpriced_tokens"] == 6_000
    assert cv["unpriced_models"] == ["mystery-model-9000"]

    story = narrative.build(data, lang=language)
    assert story["billing"] == view
    assert _chat_view(data, story, language=language) == view
    assert story["p1"]["bill_note"] == ""


def test_partial_priced_subtotal_is_distinct_from_all_unpriced() -> None:
    known = _slices("claude-sonnet-4-5", Usage(input=100_000, output=10_000, evidence=EVIDENCE),
                    session_id="known")
    unknown = _slices("mystery-model-9000", Usage(input=6_000, evidence=EVIDENCE), session_id="unknown")
    tokens, cost = billing.build_billing([known, unknown], _book())
    view = billing.present(tokens, cost, lang="zh", year=YEAR)
    cv = view["cost"]
    assert cost["available"] is False and cost["status"] == "unpriced"
    assert cv["amount"] is None and cv["display"] == "—"
    assert cv["known_subtotal"] == 0.45 and cv["known_subtotal_display"] == "$0.45"
    assert cv.get("has_priced_usage") is True
    assert "已计价小计 $0.45" in view["accessible"]
    assert "未计价" in view["accessible"]
    assert "$0.00" not in view["accessible"]


# ---------------------------------------------------------------- W24.3 one final rounding step


def test_deepseek_input_precision_is_preserved_until_final_half_up_rounding() -> None:
    book = _book()
    model = "deepseek-chat"
    usage = Usage(input=18_518, evidence=EVIDENCE)
    expected_exact = 0.00499986  # 18,518 × $0.27 / 1M

    model_bill = book.bill(model, usage)
    assert model_bill.priced is True and isinstance(model_bill.cost, float)
    assert model_bill.cost == pytest.approx(expected_exact, abs=1e-12)

    session = _slices(model, usage)
    priced = book.price_session(session)
    assert isinstance(priced.usd, float)
    assert priced.usd == pytest.approx(expected_exact, abs=1e-12)
    assert len(priced.by_slice) == 1
    assert priced.by_slice[0].usd == pytest.approx(expected_exact, abs=1e-12)
    assert priced.by_slice[0].cache_savings_usd == 0.0
    assert priced.cache_savings_usd == 0.0

    tokens, cost = billing.build_billing([session], book)
    assert cost["available"] is True and cost["status"] == "priced"
    assert cost["rounding"] == "half_up_2dp"
    assert cost["usd"] == 0.0 and isinstance(cost["usd"], float)
    assert cost["cache_savings_usd"] == 0.0
    assert cost["raw_cost_usd"] == 0.0
    assert len(cost["by_model"]) == 1
    assert cost["by_model"][0]["model"] == model
    assert cost["by_model"][0]["usd"] == 0.0 and cost["by_model"][0]["usd_display"] == "$0.00"
    assert sum(row["usd"] for row in cost["by_model"]) == cost["usd"]

    view = billing.present(tokens, cost, lang="zh", year=YEAR)
    assert view["cost"]["available"] is True
    assert view["cost"]["amount"] == 0.0 and view["cost"]["display"] == "$0.00"
    assert "折合官方 API 价 $0.00" in view["accessible"]
    assert "$0.01" not in view["accessible"]


def test_deepseek_cache_savings_and_raw_cost_round_only_at_the_end() -> None:
    book = _book()
    usage = Usage(cached_input=18_518, evidence=EVIDENCE)
    exact_cost = 0.00129626  # 18,518 × $0.07 / 1M
    exact_savings = 0.00370360  # 18,518 × ($0.27 - $0.07) / 1M
    exact_raw = 0.00499986

    priced = book.price_session(_slices("deepseek-chat", usage))
    assert priced.usd == pytest.approx(exact_cost, abs=1e-12)
    assert priced.cache_savings_usd == pytest.approx(exact_savings, abs=1e-12)
    assert priced.by_slice[0].usd == pytest.approx(exact_cost, abs=1e-12)
    assert priced.by_slice[0].cache_savings_usd == pytest.approx(exact_savings, abs=1e-12)

    _tokens, cost = billing.build_billing([_slices("deepseek-chat", usage)], book)
    assert cost["usd"] == 0.0
    assert cost["cache_savings_usd"] == 0.0
    assert cost["raw_cost_usd"] == 0.0
    assert cost["raw_cost_usd"] == billing.round_money(exact_raw)
    assert cost["by_model"][0]["usd"] == cost["usd"]


def test_multi_slice_exact_sum_and_half_up_tie_at_final_output() -> None:
    book = PriceBook({
        "schema": "pam.annual_report.price_book/1",
        "currency": "USD",
        "models": {"tie-model": {"name": "Tie", "input": 1.005, "cached_input": 0.0,
                                 "cache_write": 0.0, "output": 0.0}},
    }, path=None)
    session = _session("tie-model")
    session.push_slice(Usage(input=500_000), model="tie-model")
    session.push_slice(Usage(input=500_000), model="tie-model")
    priced = book.price_session(session)
    assert priced.usd == pytest.approx(1.005, abs=1e-12)
    assert sum(row.usd for row in priced.by_slice) == pytest.approx(1.005, abs=1e-12)
    _tokens, cost = billing.build_billing([session], book)
    assert cost["usd"] == 1.01 and isinstance(cost["usd"], float)
    assert cost["by_model"][0]["usd"] == 1.01 and cost["by_model"][0]["usd_display"] == "$1.01"


def test_existing_manual_bill_amounts_remain_single_final_rounding() -> None:
    ev = EVIDENCE
    claude = _slices("claude-sonnet-4-5", Usage(input=100_000, cached_input=50_000, cache_write=10_000,
                                                output=20_000, evidence=ev), session_id="c1")
    gpt = _slices("gpt-5.4", Usage(input=100_000, cached_input=100_000, cache_write=0, output=20_000,
                                   evidence=ev), session_id="g1")
    tokens, cost = billing.build_billing([claude, gpt], _book())
    assert tokens["available"] is True
    # 0.6525 + 0.575 = 1.2275 -> 1.23; savings 0.135 + 0.225 = 0.36; raw 1.59.
    assert cost["usd"] == 1.23 and cost["cache_savings_usd"] == 0.36 and cost["raw_cost_usd"] == 1.59
    assert [row["usd"] for row in cost["by_model"]] == [0.65, 0.58]
    assert sum(row["usd"] for row in cost["by_model"]) == cost["usd"]


# ---------------------------------------------------------------- W24.4 route prefixes


@pytest.mark.parametrize(
    "raw, canonical, expected_price, expected_usd",
    [
        ("openai-compatible/o3", "o3", Price(input=2.0, cached_input=0.5, cache_write=2.5, output=8.0), 2.8),
        ("compatible/o1", "o1", Price(input=15.0, cached_input=7.5, cache_write=18.75, output=60.0), 21.0),
        ("compatible.gpt-5", "gpt-5", Price(input=1.25, cached_input=0.125, cache_write=1.5625, output=10.0), 2.25),
    ],
    ids=["openai-compatible-o3", "compatible-o1", "compatible-dot-gpt-5"],
)
def test_compatible_route_prefixes_resolve_to_existing_prices(
    raw: str, canonical: str, expected_price: Price, expected_usd: float,
) -> None:
    book = _book()
    assert normalize_model(raw) == canonical
    assert book.resolve(raw) == (canonical, expected_price)
    assert book.has(raw) is True and book.is_priced(raw) is True and book.is_proxied(raw) is False

    usage = Usage(input=1_000_000, output=100_000, evidence=EVIDENCE)
    model_bill = book.bill(raw, usage)
    assert model_bill.model == canonical and model_bill.priced is True
    assert model_bill.cost == pytest.approx(expected_usd, abs=1e-12)
    assert model_bill.cost == pytest.approx(cost(usage, expected_price), abs=1e-12)

    session = _slices(raw, usage)
    priced = book.price_session(session)
    assert priced.usd == pytest.approx(expected_usd, abs=1e-12)
    assert priced.unknown_models == () and priced.by_slice[0].model == canonical
    _tokens, bill = billing.build_billing([session], book)
    assert bill["available"] is True and bill["status"] == "priced"
    assert bill["usd"] == expected_usd
    assert bill["by_model"][0]["model"] == canonical and bill["by_model"][0]["usd"] == expected_usd
    assert bill["unpriced_tokens"] == 0 and bill["unpriced_models"] == []


@pytest.mark.parametrize(
    "raw",
    ["openai-compatible/mystery-model-9000", "compatible/mystery-model-9000",
     "compatible.gpt-unknown-9000"],
)
def test_compatible_route_prefixes_do_not_price_unknown_models(raw: str) -> None:
    book = _book()
    canonical, price = book.resolve(raw)
    assert canonical == UNKNOWN_MODEL_ID and price == UNKNOWN_PRICE
    assert book.is_priced(raw) is False and book.has(raw) is False

    usage = Usage(input=6_000, evidence=EVIDENCE)
    model_bill = book.bill(raw, usage)
    assert model_bill.priced is False and model_bill.cost is None and model_bill.tokens == 6_000
    session = _slices(raw, usage)
    priced = book.price_session(session)
    assert priced.usd == 0.0 and priced.unknown_models == (normalize_model(raw),)
    _tokens, bill = billing.build_billing([session], book)
    assert bill["available"] is False and bill["priced"] is False and bill["status"] == "unpriced"
    assert bill["usd"] == 0.0 and bill["by_model"] == [] and bill["unpriced_tokens"] == 6_000
