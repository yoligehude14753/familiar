"""W4-T2: 年度账单五处矛盾（A–E）的根因回归。"""
from __future__ import annotations

from datetime import datetime, timezone

from pam.annual_report import billing, census, rpc, usage_parsers
from pam.annual_report.pricing import PriceBook
from pam.annual_report.types import Session, Usage, UsageEvidence

MODEL = "claude-sonnet-4-5"
ALL_DIMS = ("input", "cached_input", "cache_write", "output")
STARTED = datetime(2026, 3, 4, 10, tzinfo=timezone.utc).timestamp()


def _session(usage: Usage, *, session_id: str = "s", model: str = MODEL) -> Session:
    s = Session(source="claude", agent="claude", session_id=session_id,
                path=f"/tmp/{session_id}.jsonl", started_at=STARTED, ended_at=STARTED + 60,
                cwd="/Users/desk/Project", model=model, turns=1)
    s.push_slice(usage, model=model)
    return s


def _ev(*reported: str, **kwargs) -> UsageEvidence:
    return UsageEvidence(parser="fixture", reported=tuple(reported), **kwargs)


def _complete_session(**dims: int) -> Session:
    values = {"input": 68_861, "cached_input": 1_438_851, "cache_write": 688_844,
              "output": 17_047, **dims}
    return _session(Usage(**values, evidence=_ev(*ALL_DIMS)), session_id="complete")


def test_a_unsplit_input_keeps_known_subtotal_and_withholds_complete_formula():
    usage, _evd = usage_parsers.familiar_usage({"prompt_tokens": 100, "completion_tokens": 5})
    assert usage.unsplit_input() == 100
    session = _session(usage, session_id="unsplit")
    tokens, cost = billing.build_billing([session], PriceBook.load(with_override=False))
    assert tokens["unsplit_input"] == 100
    assert tokens["available"] is False and tokens["status"] == "partial"
    assert tokens["dimensions"]["total"]["value"] is None
    assert tokens["dimensions"]["total"]["known_sum"] == 105
    assert tokens["total"] == 105
    assert tokens["formula"] != billing.FORMULA
    assert tokens["formula"] == billing.INCOMPLETE_FORMULA

    view = billing.present(tokens, cost, lang="zh", year=2026)
    assert view["formula"] == billing.INCOMPLETE_FORMULA
    assert view["total"]["available"] is False
    assert view["total"]["value"] is None
    assert view["total"]["known_sum"] == 105
    assert view["total"]["display"] == "105"
    assert view["caption"] != billing.VIEW_LABELS["zh"]["caption_complete"]
    assert view["note"] == "" and view["cost"]["note"] == ""
    for phrase in ("部分分项未上报", "用量账单未完整上报", "金额不当作完整账单", "有未计价模型", "正文估算不计入", "未拆分输入已计入"):
        assert phrase not in view["note"] and phrase not in view["accessible"]


def test_b_ratio_specs_use_integer_counts_and_treat_zero_denominator_unavailable():
    # 输入侧为 0、输出 5：cache_hit_ratio 分母为 0 → 不可用且 display 为空（不是 0.00%）。
    zero_input = _complete_session(input=0, cached_input=0, cache_write=0, output=5)
    tokens, cost = billing.build_billing([zero_input], PriceBook.load(with_override=False))
    assert tokens["available"] is True and tokens["total"] == 5
    assert tokens["cache_hit_ratio"] is None
    view = billing.present(tokens, cost, lang="zh", year=2026)
    spec = view["ratio_specs"]["cache_hit_ratio"]
    assert spec["available"] is False and spec["display"] == ""
    assert view["ratio_display"]["cache_hit_ratio"] == ""
    assert view["ratio_specs"]["output_ratio"] == {
        "available": True, "numerator": 5, "denominator": 5,
        "display": "100.0%", "digits": 1, "ratio": 1.0,
    }

    # 零分子 + 有效分母 → 0.00%，仍可用；ratio_specs 六项全部给整数分子分母。
    zero_output = _complete_session(input=100, cached_input=0, cache_write=0, output=0)
    t2, c2 = billing.build_billing([zero_output], PriceBook.load(with_override=False))
    v2 = billing.present(t2, c2, lang="zh", year=2026)
    for key in ("input_ratio", "output_ratio", "cache_hit_ratio",
                "new_input_ratio", "read_ratio", "write_ratio"):
        spec2 = v2["ratio_specs"][key]
        assert spec2["available"] is True
        assert isinstance(spec2["numerator"], int) and isinstance(spec2["denominator"], int)
        assert spec2["denominator"] > 0
        display, digits = billing.pct_counts(spec2["numerator"], spec2["denominator"])
        assert spec2["display"] == display == v2["ratio_display"][key]
        assert spec2["digits"] == digits
    assert v2["ratio_display"]["output_ratio"] == "0.00%"
    assert v2["ratio_display"]["cache_hit_ratio"] == "0.00%"


def test_c_cost_completeness_predicate_shared_by_flags_and_present():
    tokens, _cost = billing.build_billing([_complete_session()], PriceBook.load(with_override=False))
    unpriced_bug = {"status": "unpriced", "priced": False, "available": True, "unpriced_tokens": 5,
                    "usd": 0.0, "currency": "USD"}
    flags = billing.bill_flags(tokens, unpriced_bug)
    view = billing.present(tokens, unpriced_bug, lang="zh", year=2026)
    assert flags["cost"] is False
    assert view["cost"]["available"] is False
    assert view["cost"]["amount"] is None
    assert view["cost"]["display"] != "$0.00"
    assert view["cost"]["display"] == "—"
    assert view["cost"]["status"] == "unpriced"

    explicit_zero = {"status": "priced", "priced": True, "available": True,
                     "usd": 0.0, "currency": "USD"}
    zflags = billing.bill_flags(tokens, explicit_zero)
    zview = billing.present(tokens, explicit_zero, lang="zh", year=2026)
    assert zflags["cost"] is True
    assert zview["cost"]["available"] is True and zview["cost"]["amount"] == 0.0
    assert zview["cost"]["display"] == "$0.00"

    # 有已知正金额（estimated / partial）时展示真实折算总额；纯 missing / unpriced 不给 $0.00。
    for status, shape in (
        ("missing", {}),
        ("unpriced", {"status": "unpriced", "available": False, "priced": False}),
        ("estimated", {"status": "estimated", "available": False, "priced": False, "usd": 1.2}),
        ("partial", {"status": "partial", "available": False, "priced": False, "usd": 1.2}),
    ):
        flags_s = billing.bill_flags(tokens, shape)
        view_s = billing.present(tokens, shape, lang="zh", year=2026)
        assert flags_s["cost"] is False, status
        assert view_s["cost"]["display"] != "$0.00", status
        assert view_s["cost"]["status"] == status, status
        if status in ("estimated", "partial"):
            assert view_s["cost"]["available"] is True, status
            assert view_s["cost"]["amount"] == 1.2, status
            assert view_s["cost"]["display"] == "$1.20", status
        else:
            assert view_s["cost"]["available"] is False, status
            assert view_s["cost"]["amount"] is None, status


def test_d_narrative_billing_never_overrides_census_and_legacy_unavailable_is_none():
    tokens, cost = billing.build_billing([_complete_session()], PriceBook.load(with_override=False))
    census_doc = {"year": 2026, "tokens": tokens, "cost": cost}
    forged = {"billing": {"total": {"value": 456, "available": True},
                          "cost": {"available": True, "amount": 456.0}}}
    summary = rpc._billing_summary(census_doc, forged, "zh")
    assert summary["total"]["value"] == tokens["total"] == 2_213_603
    assert summary["cost"]["amount"] == cost["usd"]
    assert forged["billing"] is not summary

    legacy_tokens = {"total": 777, "available": False}
    legacy_cost = {"usd": 888.0, "available": False}
    legacy_census = {"year": 2026, "tokens": legacy_tokens, "cost": legacy_cost}
    legacy_view = rpc._billing_summary(legacy_census, {"billing": {"total": {"value": 777, "available": True}}}, "zh")
    assert legacy_view["total"]["available"] is False
    assert legacy_view["cost"]["available"] is True
    assert legacy_view["cost"]["display"] == "$888.00" and legacy_view["cost"]["amount"] == 888.0
    assert rpc._tokens_total_from_billing(legacy_census, legacy_view) is None
    assert rpc._cost_usd_from_billing(legacy_census, legacy_view) is None


def test_e_coverage_incomplete_marks_cost_incomplete_but_keeps_known_subtotal():
    book = PriceBook.load(with_override=False)
    session = _complete_session()
    tokens, cost = billing.build_billing([session], book, coverage_complete=False)
    assert tokens["available"] is False and tokens["status"] == "partial"
    assert tokens["total"] == 2_213_603
    assert tokens["dimensions"]["total"]["value"] is None
    assert tokens["dimensions"]["total"]["known_sum"] == 2_213_603
    assert tokens["formula"] != billing.FORMULA
    assert cost["available"] is False and cost["priced"] is False
    assert cost["status"] == "partial"
    assert cost["usd"] > 0 and cost["by_model"]
    view = billing.present(tokens, cost, lang="zh", year=2026)
    assert view["cost"]["available"] is True and view["cost"]["amount"] == cost["usd"]
    assert view["cost"]["display"] == view["cost"]["known_subtotal_display"] != "—"
    assert view["cost"]["known_subtotal"] == cost["usd"]
    assert view["cost"]["known_subtotal_display"].startswith("$")

    summary = census._usage_summary([session], book, coverage_complete=False)
    assert summary["tokens_total"] == 2_213_603
    assert summary["cost_usd"] is None

    data = census._aggregate([session], year=2026, zone=timezone.utc, tz_name="UTC",
                             language="zh", generated_at="2026-12-20T00:00:00+00:00",
                             files=1, bytes_=0, elapsed_ms=0, empty_note="empty",
                             coverage_complete=False)
    assert data["tokens"]["available"] is False and data["tokens"]["status"] == "partial"
    assert data["tokens"]["total"] == 2_213_603
    assert data["tokens"]["dimensions"]["total"]["value"] is None
    assert data["tokens"]["dimensions"]["total"]["known_sum"] == 2_213_603
    assert data["cost"]["available"] is False and data["cost"]["status"] == "partial"
    view2 = rpc._billing_summary(data, None, "zh")
    assert view2["total"]["available"] is False and view2["total"]["known_sum"] == 2_213_603
    assert rpc._tokens_total_from_billing(data, view2) is None
    assert rpc._cost_usd_from_billing(data, view2) is None
