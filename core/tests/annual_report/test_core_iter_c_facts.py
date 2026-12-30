"""Package C regressions: shared display facts, canonical output ratio, safe fallback & template."""
from __future__ import annotations

import contextlib
import copy
import json
import os
import re

import pytest

from pam.annual_report import billing, census, llm, narrative as nar, render


def _dim(value: int | None, *, available: bool = True, reported: bool = True,
         status: str = "reported", known: int | None = None,
         derived: bool = False, records: int = 18) -> dict:
    return {
        "value": value,
        "known_sum": int(value if known is None and value is not None else (known or 0)),
        "reported": reported,
        "available": available,
        "derived": derived,
        "status": status,
        "records": records,
        "reported_records": records if reported else 0,
        "derived_records": records if derived else 0,
    }


def _complete_census(lang: str = "zh", *, output: int = 12_000,
                     total: int = 1_420_000) -> dict:
    cached, cache_write = 4_000, 4_000
    fresh = total - output - cached - cache_write
    dims = {
        "input": _dim(fresh),
        "cached_input": _dim(cached),
        "cache_write": _dim(cache_write),
        "output": _dim(output),
        "total": _dim(total, reported=False, status="derived", known=total,
                      derived=True, records=18),
    }
    tokens = {
        "input": fresh, "cached_input": cached, "cache_write": cache_write,
        "output": output, "total": total,
        "input_ratio": round((total - output) / total, 4),
        "output_ratio": round(output / total, 4),
        "cache_hit_ratio": round(cached / max(1, total - output), 4),
        "new_input_ratio": round(fresh / total, 4),
        "read_ratio": round((cached + cache_write) / total, 4),
        "write_ratio": round(output / total, 4),
        "available": True, "reported": False, "status": "derived", "dimensions": dims,
    }
    cost = {
        "available": True, "priced": True, "status": "priced",
        "currency": "USD", "usd": 1.14, "cache_savings_usd": 0.0, "raw_cost_usd": 1.14,
        "has_priced_usage": True, "unpriced_tokens": 0, "unpriced_models": [],
        "by_model": [{
            "model": "claude-sonnet-4-5", "name": "Claude Sonnet 4.5",
            "usd": 1.14, "usd_display": "$1.14", "tokens": total,
            "sessions": 18, "share": 1.0, "brand_id": "anthropic",
        }],
        "price_source": {"currency": "USD", "as_of": "2026-12-16"},
    }
    return {
        "schema": "pam.annual_report.census/1", "year": 2026, "language": lang,
        "empty": False, "timezone": "Asia/Shanghai",
        "generated_at": "2026-12-16T12:00:00+08:00",
        "tokens": tokens, "cost": cost,
        "sessions": {"human": 18, "spawned": 0, "total": 18, "with_usage": 18, "estimated": 0},
        "agents": [{
            "id": "claude", "name": "Claude Code", "sessions": 18, "human": 18,
            "tokens": total, "share": 1.0, "brand_id": "claude_code",
        }],
        "models": [{
            "id": "claude-sonnet-4-5", "name": "Claude Sonnet 4.5", "sessions": 18,
            "tokens": total, "share": 1.0, "brand_id": "anthropic",
        }],
        "projects": {"count": 1, "top": [{"name": "Project One", "sessions": 18}]},
        "channels": [],
        "activity": {
            "days_active": 6, "streak_days": 6,
            "first_day": "2026-12-01", "last_day": "2026-12-06",
            "longest_session_minutes": 45, "night_share": 0.0,
            "busiest_day": {"date": "2026-12-06", "tokens": 289_653,
                            "sessions": 3, "turns": 6},
            "latest_night": None, "hourly": [0] * 24,
        },
        "keywords": {"top": [], "phrases": []},
        "archetype": {}, "badges": [], "quotes": [], "prompt_pool": [],
    }


def _partial_census(lang: str = "zh", status: str = "partial") -> dict:
    data = _complete_census(lang)
    tokens = data["tokens"]
    dims = copy.deepcopy(tokens["dimensions"])
    known_write = dims["cache_write"]["known_sum"]
    dims["cache_write"] = _dim(None, available=False, reported=False, status="missing",
                               known=known_write)
    dims["total"] = _dim(None, available=False, reported=False, status=status,
                         known=tokens["total"] - known_write, derived=False)
    for key in ("input_ratio", "output_ratio", "cache_hit_ratio",
                "new_input_ratio", "read_ratio", "write_ratio"):
        tokens[key] = None
    tokens.update({"available": False, "reported": False, "status": status,
                   "dimensions": dims})
    data["cost"].update({"available": False, "priced": False, "status": status})
    return data


def test_u02_output_ratio_uses_integer_counts_once_half_up_and_shared_display() -> None:
    census = _complete_census()
    view = billing.present(census["tokens"], census["cost"], lang="zh", year=2026)
    assert view["ratios"]["output_ratio"] == 0.0085  # v4.2 compatibility field retained
    assert view["ratio_display"]["output_ratio"] == "0.8%"
    spec = view["ratio_specs"]["output_ratio"]
    assert (spec["numerator"], spec["denominator"], spec["digits"]) == (12_000, 1_420_000, 1)
    assert "输出占比 0.8%" in view["accessible"] and "0.9%" not in view["accessible"]

    for lang, sentence in (("zh", "真正写出来的只有 0.8%"),
                           ("en", "Only 0.8% actually got written out")):
        story = nar.build(copy.deepcopy(census), lang=lang)
        assert "0.8%" in story["p1"]["output_line"] and "0.9%" not in story["p1"]["output_line"]
        cut = nar.slices(census)
        assert cut["contrast"]["output_ratio_pct"] == "0.8%"
        assert "0.8%" in nar.prompt(census, lang=lang)
        assert nar.fact_claim_reason(sentence, census) == ""
        assert nar._billing_output_ratio(story["billing"])["display"] == "0.8%"
        checked = nar.validate(story, census)
        assert checked["dropped"] == [] and checked["narrative"] == story

    for bad in ("真正写出来的只有 0.9%", "真正写出来的只有 0.85%", "真正写出来的只有 0.80%"):
        assert nar.fact_claim_reason(bad, census)
    assert nar.fact_claim_reason("真正写出来的只有 0.8％", census) == ""
    for bad in ("真正写出来的只有 0.9％", "真正写出来的只有 0.85％"):
        assert nar.fact_claim_reason(bad, census)
    assert nar._output_ratio_claims_ok("真正写出来的只有 0.8％", spec)
    assert not nar._output_ratio_claims_ok("真正写出来的只有 0.9％", spec)

    fullwidth_ok = nar.build(census, call=lambda *_a, **_k: json.dumps(
        {"p1": {"output_line": "真正写出来的只有 0.8％"}}, ensure_ascii=False))
    assert fullwidth_ok["p1"]["output_line"] == "真正写出来的只有 0.8％"
    assert "p1.output_line" not in fullwidth_ok["dropped"]
    fullwidth_bad = nar.build(census, call=lambda *_a, **_k: json.dumps(
        {"p1": {"output_line": "真正写出来的只有 0.9％"}}, ensure_ascii=False))
    assert "p1.output_line" in fullwidth_bad["dropped"]
    assert "0.8%" in fullwidth_bad["p1"]["output_line"]
    assert "0.9％" not in "\n".join(nar.public_texts(fullwidth_bad).values())

    clean = nar.build(census)
    dirty = copy.deepcopy(clean)
    dirty["p1"]["output_line"] = "真正写出来的只有 0.9%"
    once = nar.scrub(dirty, census, anchor_numbers=True)
    assert once["dropped"] == ["p1.output_line"]
    assert once["narrative"]["p1"]["output_line"] == clean["p1"]["output_line"]
    assert nar.scrub(once["narrative"], census, anchor_numbers=True)["dropped"] == []
    assert nar.validate(once["narrative"], census)["dropped"] == []
    wrong_share = copy.deepcopy(census)
    wrong_share["models"][0]["share"] = 0.5
    built = nar.build(wrong_share, call=lambda *_a, **_k: json.dumps(
        {"p1": {"output_line": "真正写出来的只有 50.0%"}}, ensure_ascii=False))
    assert "p1.output_line" in built["dropped"] and "0.8%" in built["p1"]["output_line"]
    assert "50.0%" not in "\n".join(nar.public_texts(built).values())


def test_zero_output_missing_denominator_and_missing_price_are_distinct() -> None:
    zero = _complete_census(output=0)
    view = billing.present(zero["tokens"], zero["cost"], lang="zh", year=2026)
    assert view["ratio_display"]["output_ratio"] == "0.00%"
    assert "输出占比 0.00%" in view["accessible"]
    story = nar.build(zero)
    assert "0.00%" in story["p1"]["output_line"]
    assert nar.slices(zero)["contrast"]["output_ratio_pct"] == "0.00%"
    assert nar.fact_claim_reason("真正写出来的只有 0.00%", zero) == ""
    assert nar.fact_claim_reason("真正写出来的只有 0.1%", zero)

    for status in ("partial", "estimated"):
        partial = _partial_census(status=status)
        pview = billing.present(partial["tokens"], partial["cost"], lang="zh", year=2026)
        assert pview["available"] is False and pview["ratios"] is None
        assert pview["ratio_display"]["output_ratio"] == ""
        assert nar._billing_output_ratio(pview) is None
        pstory = nar.build(partial)
        assert "%" not in pstory["p1"]["output_line"]
        assert "" == pstory["p1"]["output_line"]
        assert nar.slices(partial)["contrast"]["output_ratio_pct"] == ""
        assert nar.fact_claim_reason("真正写出来的只有 0.8%", partial)

    unpriced = _complete_census()
    unpriced["cost"].update({"available": False, "priced": False, "status": "unpriced",
                             "has_priced_usage": False, "unpriced_tokens": 6_000})
    uview = billing.present(unpriced["tokens"], unpriced["cost"], lang="zh", year=2026)
    assert uview["available"] is True and uview["ratio_display"]["output_ratio"] == "0.8%"
    assert uview["cost"]["available"] is False and uview["cost"]["amount"] is None
    ustory = nar.build(unpriced)
    assert "1.42M" in ustory["p1"]["headline"] and ustory["p1"]["bill_note"] == ""
    uslices = nar.slices(unpriced)
    assert uslices["totals"]["tokens_total"] == 1_420_000
    assert uslices["contrast"]["cost_usd"] == ""
    assert uslices["contrast"]["output_ratio_pct"] == "0.8%"


def test_structured_dimensions_must_be_complete_and_sum_to_total_for_integer_ratios() -> None:
    base = _complete_census()
    # Only output dimension present while total claims available=true: no 0.8%, no fallback ratio.
    only_output = copy.deepcopy(base)
    dims = only_output["tokens"]["dimensions"]
    only_output["tokens"]["dimensions"] = {
        "output": dims["output"],
        "total": {**dims["total"], "available": True, "value": 1_420_000},
    }
    only_output["tokens"].update({"available": True, "status": "reported",
                                  "output_ratio": 0.0085, "input_ratio": 0.9915})
    view = billing.present(only_output["tokens"], only_output["cost"], lang="zh", year=2026)
    assert view["available"] is False
    assert view["total"]["available"] is False
    assert view["ratio_display"]["output_ratio"] == ""
    assert billing.ratio_specs(only_output["tokens"])["output_ratio"]["available"] is False
    story = nar.build(only_output)
    assert "%" not in story["p1"]["output_line"]
    assert "%" not in story["p1"]["input_line"]
    cut = nar.slices(only_output)
    assert cut["contrast"]["output_ratio_pct"] == ""
    assert "tokens_total" not in cut["totals"]
    assert "busiest_day_tokens" not in cut["rhythm"]
    assert nar.fact_claim_reason("真正写出来的只有 0.8%", only_output)

    # All four dimensions available but their sum disagrees with total: also unavailable.
    mismatch = copy.deepcopy(base)
    mismatch["tokens"]["dimensions"]["total"].update({"available": True, "value": 1_500_000})
    mismatch["tokens"].update({"total": 1_500_000, "available": True, "status": "derived"})
    mview = billing.present(mismatch["tokens"], mismatch["cost"], lang="zh", year=2026)
    assert mview["ratio_display"]["output_ratio"] == ""
    assert billing.ratio_specs(mismatch["tokens"])["output_ratio"]["available"] is False
    mcut = nar.slices(mismatch)
    assert mcut["contrast"]["output_ratio_pct"] == ""
    assert "tokens_total" not in mcut["totals"]
    assert "busiest_day_tokens" not in mcut["rhythm"]

    # Legacy shape with no dimensions and coherent four integers still uses the integer path.
    legacy = copy.deepcopy(base)
    legacy["tokens"].pop("dimensions")
    lview = billing.present(legacy["tokens"], legacy["cost"], lang="zh", year=2026)
    assert lview["ratio_display"]["output_ratio"] == "0.8%"


@pytest.mark.parametrize("stale_status", ["reported", "priced"])
def test_missing_dimension_downgrades_stale_complete_cost_but_keeps_labeled_subtotal(
        stale_status: str) -> None:
    base = _complete_census()
    malformed = copy.deepcopy(base)
    malformed["tokens"]["dimensions"].pop("cache_write")
    malformed["cost"].update({
        "available": True, "priced": True, "status": stale_status,
        "usd": 1.14, "cache_savings_usd": 3.27, "raw_cost_usd": 4.41,
        "has_priced_usage": True,
    })
    view = billing.present(malformed["tokens"], malformed["cost"], lang="zh", year=2026)
    assert view["available"] is False and view["status"] == "partial"
    assert view["total"]["available"] is False and view["total"]["status"] == "partial"
    assert view["total"]["label"] == "已知小计"
    assert view["total"]["display"] == "1,416,000"
    assert view["total"]["status_text"] == "部分未上报"
    cv = view["cost"]
    assert cv["available"] is True and cv["priced"] is False and cv["status"] == "partial"
    assert cv["amount"] == 1.14 and cv["display"] == "$1.14"
    assert cv["cache_savings"] == {
        "value": 3.27, "display": "$3.27", "label": cv["cache_savings"]["label"],
        "available": True,
    }
    assert cv["raw_cost"] == {
        "value": 4.41, "display": "$4.41", "label": cv["raw_cost"]["label"],
        "available": True,
    }
    assert cv["known_subtotal"] == 1.14 and cv["known_subtotal_display"] == "$1.14"
    assert cv["note"] == "" and view["note"] == ""
    accessible = view["accessible"]
    assert "已计价小计 $1.14" in accessible
    for forbidden in ("$4.41", "$3.27", "按四项汇总", "折合官方 API 价 $1.14"):
        assert forbidden not in accessible
    for phrase in ("部分分项未上报", "金额不当作完整账单", "用量账单未完整上报", "有未计价模型", "正文估算不计入"):
        assert phrase not in accessible

    story = nar.build(malformed, lang="zh")
    assert story["p1"]["bill_note"] == ""
    assert "$1.14" in "\n".join(nar.public_texts(story).values())
    cut = nar.slices(malformed)
    assert cut["contrast"]["cost_usd"] == "$1.14"
    assert cut["contrast"]["cache_savings_usd"] == "$3.27"
    assert cut["contrast"]["raw_cost_usd"] == "$4.41"
    assert "tokens_total" not in cut["totals"]
    assert "busiest_day_tokens" not in cut["rhythm"]
    assert all(not re.search(r"\d", entry) for entry in cut["contrast"]["billing_rows"])
    prompt = nar.prompt(malformed, lang="zh")
    assert "$1.14" in prompt
    assert nar.fact_claim_reason("折合官方 API 价 $1.14", malformed)


def test_complete_bill_and_token_complete_cost_missing_do_not_regress() -> None:
    complete = _complete_census()
    complete["cost"].update({
        "status": "priced", "available": True, "priced": True,
        "usd": 1.14, "cache_savings_usd": 3.27, "raw_cost_usd": 4.41,
        "has_priced_usage": True,
    })
    view = billing.present(complete["tokens"], complete["cost"], lang="zh", year=2026)
    assert view["available"] is True and view["total"]["available"] is True
    assert view["total"]["label"] == "总计" and view["total"]["status"] == "derived"
    assert view["cost"]["available"] is True and view["cost"]["amount"] == 1.14
    assert view["cost"]["cache_savings"]["value"] == 3.27
    assert view["cost"]["raw_cost"]["value"] == 4.41
    for text in ("$1.14", "$3.27", "$4.41"):
        assert text in view["accessible"]
    cut = nar.slices(complete)
    assert cut["totals"]["tokens_total"] == 1_420_000
    assert cut["contrast"]["cost_usd"] == "$1.14"
    assert cut["contrast"]["raw_cost_usd"] == "$4.41"
    assert cut["contrast"]["output_ratio_pct"] == "0.8%"

    missing_price = copy.deepcopy(complete)
    missing_price["cost"].update({
        "available": False, "priced": False, "status": "unpriced",
        "has_priced_usage": False, "unpriced_tokens": 6_000,
    })
    mview = billing.present(missing_price["tokens"], missing_price["cost"],
                            lang="zh", year=2026)
    assert mview["available"] is True and mview["total"]["available"] is True
    assert mview["total"]["value"] == 1_420_000
    assert mview["ratio_display"]["output_ratio"] == "0.8%"
    assert mview["cost"]["available"] is False and mview["cost"]["amount"] is None
    state = nar.build(missing_price, lang="zh")
    assert "1.42M" in state["p1"]["headline"] and state["p1"]["bill_note"] == ""
    assert "0.8%" in state["p1"]["output_line"]
    mcut = nar.slices(missing_price)
    assert mcut["totals"]["tokens_total"] == 1_420_000
    assert mcut["contrast"]["cost_usd"] == ""
    assert mcut["contrast"]["output_ratio_pct"] == "0.8%"
    assert "busiest_day_tokens" in mcut["rhythm"]


@pytest.mark.parametrize("lang", ["zh", "en"])
@pytest.mark.parametrize("status", ["partial", "estimated"])
def test_incomplete_bill_fallback_model_and_p5_share_safe_facts(lang: str, status: str) -> None:
    census = _partial_census(lang, status)
    story = nar.build(census, lang=lang)
    assert story["billing"]["available"] is False
    assert story["billing"]["status"] == status
    cut = nar.slices(census)
    assert "busiest_day_tokens" not in cut["rhythm"]
    prompt = nar.prompt(census, lang=lang)
    assert "289.65K" not in prompt and "289653" not in prompt
    safe_note = story["p3"]["busiest_note"]
    assert "token" not in safe_note.lower() and "289.65K" not in safe_note
    date_label = "12 月 6 日" if lang == "zh" else "2026-12-06"
    assert date_label in safe_note and "3" in safe_note and "6" in safe_note
    assert nar.fact_claim_reason(safe_note, census) == ""
    assert nar.scrub(story, census, anchor_numbers=True)["dropped"] == []
    assert nar.validate(story, census)["dropped"] == []

    bad = ("最狠的一天是 12 月 6 日，一天烧了 289.65K Token，连着 6 天没断" if lang == "zh"
           else "The heaviest day was 2026-12-06: 289.65K tokens, 6 days into an unbroken run")
    assert nar.fact_claim_reason(bad, census)
    built = nar.build(census, lang=lang, call=lambda *_a, **_k: json.dumps(
        {"p3": {"busiest_note": bad}}, ensure_ascii=False))
    assert built["p3"]["busiest_note"] == safe_note
    assert "p3.busiest_note" in built["dropped"]
    assert "289.65K" not in "\n".join(nar.public_texts(built).values())
    assert nar.scrub(built, census, anchor_numbers=True)["dropped"] == []
    assert nar.validate(built, census)["dropped"] == []
    assert nar._stage_read(built)["fallback_reason"] == "fact_rejected"

    dirty = copy.deepcopy(story)
    dirty["p5"]["card_badge"] = "全年 289.65K Token"
    checked = nar.scrub(dirty, census, anchor_numbers=True)
    assert "p5.card_badge" in checked["dropped"]
    assert "Token" not in checked["narrative"]["p5"]["card_badge"]
    assert nar.scrub(checked["narrative"], census, anchor_numbers=True)["dropped"] == []


def test_incomplete_bill_slices_hide_exact_rows_and_channel_shares_keep_activity_ratios() -> None:
    census = _partial_census("zh")
    census["channels"] = [{"id": "official_api", "share": 0.75},
                          {"id": "relay", "share": 0.25}]
    census["activity"].update({"night_share": 0.25, "weekend_share": 0.40,
                               "subagent_ratio": 0.30})
    cut = nar.slices(census)
    rows = cut["contrast"]["billing_rows"]
    assert any("未上报" in row or "部分未上报" in row for row in rows)
    assert all(not re.search(r"\d", row) for row in rows), rows
    assert all(row["share_pct"] == "" for row in cut["share"]["by_channel"])
    assert all(row["share_pct"] == "" for row in cut["share"]["by_agent"])
    assert all(row["share_pct"] == "" for row in cut["models"])
    # Non-billing activity ratios stay available for the model as formatted percentages only.
    assert cut["rhythm"]["night_pct"] == "25.0%"
    assert "night_share" not in cut["rhythm"]
    facts = nar._facts(census, "zh")
    assert facts["night_pct"] == "25.0%"
    prompt = nar.prompt(census, lang="zh")
    blob = json.dumps(cut, ensure_ascii=False)
    view = billing.present(census["tokens"], census["cost"], lang="zh", year=2026)
    exact_rows = [row["display"] for row in view["rows"] if row["display"] not in ("", "—")]
    assert exact_rows
    for value in exact_rows:
        assert value not in blob, value
        assert value not in prompt, value
    assert "75.0%" not in blob and "75.0%" not in prompt
    assert '"share_pct": ""' in blob
    assert '"night_pct":"25.0%"' in prompt
    assert '"night_share":0.25' not in prompt
    assert "25.0%" in json.dumps(facts, ensure_ascii=False)

    complete = _complete_census("zh")
    complete["channels"] = [{"id": "official_api", "share": 0.75},
                            {"id": "relay", "share": 0.25}]
    ccut = nar.slices(complete)
    assert [row["share_pct"] for row in ccut["share"]["by_channel"]] == ["75.0%", "25.0%"]


def test_p3_busiest_fallback_drops_unbacked_clauses_and_keeps_complete_token() -> None:
    partial = _partial_census()
    full_note = nar.build(partial)["p3"]["busiest_note"]
    assert full_note == "12 月 6 日有记录。当天有 3 个对话。全年最长连着 6 天没断。"

    no_sessions = copy.deepcopy(partial)
    no_sessions["activity"]["busiest_day"]["sessions"] = 0
    note = nar.build(no_sessions)["p3"]["busiest_note"]
    assert note == "12 月 6 日有记录。全年最长连着 6 天没断。"
    assert "当天有" not in note

    no_streak = copy.deepcopy(partial)
    no_streak["activity"]["streak_days"] = 0
    note = nar.build(no_streak)["p3"]["busiest_note"]
    assert note == "12 月 6 日有记录。当天有 3 个对话。"
    assert "最长连着" not in note

    only_date = copy.deepcopy(no_sessions)
    only_date["activity"]["streak_days"] = 0
    assert nar.build(only_date)["p3"]["busiest_note"] == "12 月 6 日有记录。"

    no_date = copy.deepcopy(partial)
    no_date["activity"]["busiest_day"] = None
    assert nar.build(no_date)["p3"]["busiest_note"] == "全年最长连着 6 天没断。"

    complete = nar.build(_complete_census())["p3"]["busiest_note"]
    assert "289.65K Token" in complete and "6 天没断" in complete


def test_invalid_json_repair_once_and_stage_diagnostics_compat() -> None:
    census = _partial_census()
    prompts: list[str] = []

    def prose(_prompt: str) -> str:
        prompts.append(_prompt)
        return "We need output JSON only. Let me think about the badge first."

    prose_text = "We need output JSON only. Let me think about the badge first."
    built = nar.build(census, lang="zh", call=prose)
    assert len(prompts) == 3, "invalid JSON gets up to two focused structure repairs"
    assert "必需形状" in prompts[1] and "评审" not in prompts[1]
    assert "必需形状" in prompts[2] and "评审" not in prompts[2]
    assert built["engine"] == "offline"
    diag = nar._stage_read(built)
    assert diag["stage"] == "narrative" and diag["attempted"] is True
    assert diag["parse_result"] == "invalid_json"
    assert diag["fallback_reason"] == "invalid_json"
    assert diag["body_length"] == len(prose_text)
    assert diag["accepted_slots"] == 0
    assert nar.scrub(built, census, anchor_numbers=True)["dropped"] == []
    assert nar.validate(built, census)["dropped"] == []


def test_narrative_uses_d_stage_parser_and_attaches_stage_document(monkeypatch) -> None:
    calls: dict = {}

    class FakeStageDoc(dict):
        def __init__(self, doc, diagnostic):
            super().__init__(doc)
            self.stage_diagnostic = diagnostic

    def fake_detail(raw, stage):
        calls.setdefault("parse", []).append((raw, stage))
        return {"data": json.loads(raw), "parse_result": "ok", "fallback_reason": None}

    def fake_make(stage, **kwargs):
        return {"stage": stage, **kwargs}

    def fake_attach(doc, diagnostic):
        return FakeStageDoc(doc, diagnostic)

    def fake_invoke(call, prompt, *, retry=False):
        calls.setdefault("invokes", []).append((prompt, retry))
        return call(prompt)

    monkeypatch.setattr(llm, "stage_parse_detail", fake_detail, raising=False)
    monkeypatch.setattr(llm, "make_stage_diagnostic", fake_make, raising=False)
    monkeypatch.setattr(llm, "attach_stage_diagnostic", fake_attach, raising=False)
    monkeypatch.setattr(llm, "stage_diagnostic", lambda doc: getattr(doc, "stage_diagnostic", None),
                        raising=False)
    monkeypatch.setattr(llm, "invoke_stage_call", fake_invoke, raising=False)
    monkeypatch.setattr(llm, "call_finish_reason", lambda _call: "stop", raising=False)
    monkeypatch.setattr(llm, "call_error_kind", lambda _call: None, raising=False)

    census = _complete_census()
    payload = {
        "p1": {"headline": "2026，你在一个 AI Agent 上烧了 1.42M Token"},
        "p3": {"busiest_note": "最狠的一天是 12 月 6 日，一天烧了 289.65K Token，连着 6 天没断"},
    }
    raw = json.dumps(payload, ensure_ascii=False)
    angle = {"skin": "magazine", "card_badge": "稳定记录的一年",
             "subtitle": "你的 2026 AI 年度侧写", "insights": [], "golden_quote": ""}
    built = nar.build(census, call=lambda _p: raw, angles_payload=angle)
    assert isinstance(built, FakeStageDoc)
    assert set(built) == {"lang", "engine", "billing", "p1", "p2", "p3", "p4", "p5", "labels", "dropped"}
    assert "_stage_diagnostic" not in built
    # P5 视角会另起 angles 阶段，同一份测试 call 可能再走一次 angles 解析；
    # 叙事阶段本身的首次解析/调用必须存在且没有重试。
    assert (raw, "narrative") in calls["parse"]
    assert calls["parse"][0] == (raw, "narrative")
    assert calls["invokes"][0][1] is False
    diag = llm.stage_diagnostic(built)
    assert diag["attempted"] is True and diag["finish_reason"] == "stop"
    assert diag["body_length"] == len(raw) and diag["parse_result"] == "ok"
    assert diag["accepted_slots"] == 2 and diag["fallback_reason"] is None

    # parsed but every provided slot rejected → fact_rejected, no extra generation of other stages
    calls.clear()
    bad = json.dumps({"p3": {"busiest_note": "最狠的一天是 12 月 6 日，一天烧了 289.65K Token"}},
                     ensure_ascii=False)
    partial = _partial_census()
    rejected = nar.build(partial, call=lambda _p: bad, angles_payload=angle)
    rdiag = llm.stage_diagnostic(rejected)
    assert rdiag["parse_result"] == "ok" and rdiag["accepted_slots"] == 0
    assert rdiag["fallback_reason"] == "fact_rejected"
    assert calls["invokes"][0][1] is False


def test_narrative_stage_service_error_and_skipped_reasons(monkeypatch) -> None:
    calls: list[str] = []

    def boom(_prompt, **_kw):
        calls.append("boom")
        raise RuntimeError("upstream down")

    built = nar.build(_complete_census(), call=boom)
    diag = nar._stage_read(built)
    assert len(calls) == 1
    assert diag["attempted"] is True and diag["fallback_reason"] == "service_error"
    assert diag["parse_result"] == "not_attempted" and diag["body_length"] == 0

    skipped_calls: list[str] = []
    empty = _complete_census()
    empty["empty"] = True
    skipped = nar.build(empty, call=lambda p: skipped_calls.append(p) or "{}")
    assert skipped_calls == []
    sdiag = nar._stage_read(skipped)
    assert sdiag["attempted"] is False and sdiag["fallback_reason"] == "no_material"
    off = nar.build(_complete_census(), call=None)
    assert nar._stage_read(off)["attempted"] is False
    assert nar._stage_read(off)["fallback_reason"] == "not_configured"


def test_load_json_prefers_d_parse_stage_json(monkeypatch) -> None:
    called: list[tuple] = []

    def fake_parser(raw, stage):
        called.append((raw, stage))
        return {"p1": {"headline": "ok"}}

    monkeypatch.setattr(llm, "parse_stage_json", fake_parser, raising=False)
    assert nar._load_json("raw") == {"p1": {"headline": "ok"}}
    assert called == [("raw", "narrative")]


def test_boot_payload_keeps_seven_keys_scrub_and_ratio_display() -> None:
    census = _complete_census()
    story = nar.build(census)
    dirty = copy.deepcopy(census)
    dirty["prompt_pool"] = ["secret raw prompt"]
    dirty["cost"]["price_source"] = {"currency": "USD", "as_of": "2026-12-16", "secret": "x"}
    payload = render.boot_payload(dirty, story, lang="zh")
    assert set(payload) == {"census", "narrative", "semantics", "themes", "angles", "lang", "theme"}
    assert "prompt_pool" not in payload["census"]
    assert payload["census"]["cost"]["price_source"] == {"currency": "USD", "as_of": "2026-12-16"}
    assert payload["narrative"]["billing"]["ratio_display"]["output_ratio"] == "0.8%"
    assert payload["narrative"]["billing"]["accessible"] == story["billing"]["accessible"]

    template = render.TEMPLATE_PATH.read_text(encoding="utf-8")
    assert "var busy = a.busiest_day || {};" in template
    assert "busy.tokens" not in template
    assert "var late = SEM.latest_night || {};" in template
    assert "raw.text" in template and "late.quote" not in template and "raw.quote" not in template
    assert "var ratios = exact ? (view.ratios || null) : null;" in template
    assert "var ratioDisp = exact ? (view.ratio_display || null) : null;" in template
    assert "function exactUsage()" in template


@contextlib.contextmanager
def _chromium():
    mod = pytest.importorskip("playwright.sync_api", reason="playwright not installed")
    driver = mod.sync_playwright()
    pw = None
    try:
        pw = driver.start()
        chrome = os.environ.get("RC6_CHROMIUM")
        browser = pw.chromium.launch(executable_path=chrome) if chrome else pw.chromium.launch()
    except Exception as exc:  # noqa: BLE001
        if pw is not None:
            with contextlib.suppress(Exception):
                pw.stop()
        with contextlib.suppress(Exception):
            driver.__exit__(None, None, None)
        pytest.skip(f"chromium unavailable: {exc}")
    try:
        yield browser
    finally:
        browser.close()
        pw.stop()
        driver.__exit__(None, None, None)


@pytest.mark.parametrize(("lang", "date", "marks"), [("zh", "11 月 26 日", "「」"), ("en", "Nov 26", "“”")])
def test_p3_shows_the_timed_message_above_the_skyline(lang, date, marks):
    data = _complete_census(lang)
    night = data["activity"]["latest_night"] = {
        "date": "2026-11-26", "local_time": "05:00", "agent": "DSH", "project": "零散记录/未归到具名项目",
    }
    with _chromium() as browser:
        page = browser.new_page(viewport={"width": 405, "height": 720}, offline=True, reduced_motion="reduce")

        def show(message, quote="", name="凌晨的事", *, hidden=False):
            night["text"] = message
            semantic = {"latest_night": {"quote": quote, "name": name}}
            doc = render.render_html(data, {}, semantic=semantic, lang=lang)
            if hidden:
                doc = doc.replace("</head>", "<style>.slide:not(.active){display:none}</style></head>")
            page.set_content(doc)
            assert page.locator("#p1.active").is_visible()
            if hidden:
                assert page.locator("#p3-quote").evaluate("q => q.clientWidth") == 0
            # 窄屏点击右侧翻页，避开页面防止滑动后重复翻页的初始 350 ms。
            page.wait_for_function("performance.now() >= 350")
            for i in (1, 2):
                page.locator(f"#p{i}.active").click(position={"x": 360, "y": 350})
            card = page.locator("#p3.active .card")
            assert card.locator("#p3-clock").inner_text() == "05:00"
            assert card.locator("#p3-lead").inner_text() == f"{date} · DSH"
            assert not re.search("凌晨的事|零散记录|未归到具名项目|Late-night work", card.inner_text())
            assert card.evaluate("""card => {
              const rect = s => card.querySelector(s).getBoundingClientRect();
              const q = card.querySelector('#p3-quote'), top = rect('.top');
              return card.clientWidth === 405 && card.getBoundingClientRect().height === 720 &&
                ['.moon', '.city', '.mili'].every(s => top.bottom < rect(s).top) &&
                q.scrollWidth <= q.clientWidth && q.scrollHeight <= q.clientHeight &&
                q.clientHeight <= 2 * parseFloat(getComputedStyle(q).lineHeight);
            }""")
            return card.locator("#p3-quote").text_content()

        for msg in ("继续", "现在把1做完吧", "OK", "Can you check the layout again?", "把首页的 Claude Code 字号再调大一点"):
            assert show(msg, "同一天的另一句") == marks[0] + msg + marks[1]
        for wrapped in ("「继续」", "『继续』", "“继续”", '"继续"', '"「继续」"'):
            assert show(wrapped) == marks[0] + "继续" + marks[1]
        assert show("“Continue”") == marks[0] + "Continue" + marks[1]
        assert show("“保存”和“取消”") == marks[0] + "“保存”和“取消”" + marks[1]
        for tail in ("继续", " 继续", "👩‍💻继续"):
            clipped = census._night_excerpt(marks[0] + "检查" * 59 + tail + marks[1])
            assert show(clipped).startswith(marks[0] + "检查")
        assert show("", "下午一点核对发版清单") == ""
        assert show("", name="下午一点核对发版清单") == ""
        assert show("[SCHEDULE REMINDER 42] 继续", "继续") == ""
        for generic in ("凌晨的事", "Late-night work", night["project"], "未归到具名项目 的事", "Unknown work"):
            assert show("", name=generic) == ""
        for msg in ("继续检查排版" * 20, ("Please check the long message on a small screen. " * 3)[:120], "W" * 120):
            shown = show(msg, hidden=True)
            assert shown.startswith(marks[0] + msg[:8]) and shown.endswith("…" + marks[1])
            assert msg.startswith(shown[1:-2])
        shown = show("👩‍💻" * 40, hidden=True)
        assert re.fullmatch(marks[0] + r"(?:👩‍💻)+…" + marks[1], shown)
        page.evaluate("() => { Intl.Segmenter = null; }")
        shown = show("请" * 41 + "👨‍👨‍👧" * 8, hidden=True)
        assert re.fullmatch(marks[0] + r"请{41}(?:👨‍👨‍👧)*…" + marks[1], shown)
        page.set_viewport_size({"width": 405, "height": 721})
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        card = page.locator("#p3.active .card")
        assert card.bounding_box()["height"] == 720
        assert card.locator("#p3-quote").evaluate("""(q, expected) => q.textContent === expected &&
          q.scrollWidth <= q.clientWidth && q.scrollHeight <= q.clientHeight""", shown)


@pytest.mark.parametrize(
    ("lang", "marks", "short_msg", "long_msg"),
    [
        (
            "zh",
            "「」",
            "现在把1做完吧",
            "Familiar 把年报第三页凌晨五点这条超长的排查记录完整留在天际线上方不要塌缩成省略号" * 2,
        ),
        (
            "en",
            "“”",
            "Check the layout again",
            ("Familiar keeps the late-night prompt visible above the skyline on Android narrow screens without collapsing. " * 2).strip(),
        ),
    ],
)
def test_p3_night_quote_survives_android_noto_zoom_tall_fonts_and_no_pageerror(
    lang: str, marks: str, short_msg: str, long_msg: str,
) -> None:
    data = _complete_census(lang)
    night = data["activity"]["latest_night"] = {
        "date": "2026-11-26", "local_time": "05:00", "agent": "DSH",
        "project": "零散记录/未归到具名项目",
    }
    profiles = (
        ("android_noto_cjk", "116%", "28.8%", False),
        ("extreme_175em", "135%", "40%", False),
        ("extreme_overflow_fallback", "110%", "220%", True),
    )
    with _chromium() as browser:
        page = browser.new_page(viewport={"width": 263, "height": 468}, offline=True, reduced_motion="reduce")
        errors: list[str] = []
        page.on("pageerror", lambda err: errors.append(str(err)))

        for name, ascent, descent, expect_css_fallback in profiles:
            style = (
                "<style>"
                "@font-face{"
                'font-family:"SimAndroidFont";'
                'src:local("PingFang SC"),local("Hiragino Sans GB"),local("Noto Sans CJK SC"),'
                'local("Microsoft YaHei"),local("Arial"),local("DejaVu Sans"),local("Liberation Sans"),local("Helvetica");'
                f"ascent-override:{ascent};descent-override:{descent};line-gap-override:0%;"
                "}"
                "html{zoom:2.75}"
                "html body #deck{width:100%;height:100%;transform:none}"
                "#deck .slide:not(.active){display:none}"
                '#p3-quote{font-family:"SimAndroidFont",sans-serif}'
                "</style>"
            )
            for is_long, msg in ((False, short_msg), (True, long_msg)):
                night["text"] = msg
                errors.clear()
                doc = render.render_html(data, {}, lang=lang).replace("</head>", style + "</head>")
                page.set_content(doc)
                assert errors == [], (name, errors)
                assert page.locator("#p1.active").is_visible()
                assert page.locator("#p3-quote").evaluate("q => q.clientWidth") == 0
                page.evaluate("() => window.postMessage({pam: 'annual-report-screen', screen: 3}, '*')")
                page.locator("#p3.active").wait_for()
                page.evaluate("() => document.fonts ? document.fonts.ready : Promise.resolve()")
                assert errors == [], (name, errors)

                card = page.locator("#p3.active .card")
                shown = card.locator("#p3-quote").text_content() or ""
                assert shown not in ("", "「…」", "“…”"), (name, shown)
                assert len(shown) > 3, (name, shown)
                if expect_css_fallback:
                    assert shown == marks[0] + msg + marks[1], (name, shown)
                elif is_long:
                    assert shown.startswith(marks[0] + msg[:8]) and shown.endswith("…" + marks[1]), (name, shown)
                    assert msg.startswith(shown[1:-2]), (name, shown)
                else:
                    assert shown == marks[0] + msg + marks[1], (name, shown)

                geom = card.evaluate("""card => {
                  const rect = s => card.querySelector(s).getBoundingClientRect();
                  const q = card.querySelector('#p3-quote');
                  const top = rect('.top'), brand = rect('.brand');
                  const cs = getComputedStyle(q);
                  const lh = parseFloat(cs.lineHeight);
                  const qRect = q.getBoundingClientRect();
                  return {
                    lh,
                    ch: q.clientHeight,
                    twoLineOk: q.clientHeight <= 2 * lh + 1,
                    belowBrand: brand.bottom < top.top,
                    aboveSkyline: ['.moon', '.city', '.mili'].every(s => top.bottom < rect(s).top),
                    visible: cs.visibility !== 'hidden' && parseFloat(cs.opacity) > 0 && qRect.width > 0 && qRect.height > 0,
                  };
                }""")
                assert geom["twoLineOk"] and geom["belowBrand"] and geom["aboveSkyline"] and geom["visible"], (name, is_long, geom)
                box = card.locator("#p3-quote").bounding_box()
                assert box is not None and box["width"] > 0 and box["height"] > 0, (name, is_long, box)


def test_partial_bill_rendered_p3_and_p2_do_not_show_raw_tokens_or_shares() -> None:
    census = _partial_census("zh")
    story = nar.build(census, lang="zh")
    html = render.render_html(
        census, story, semantic={"busiest_day": {"name": "发布夜", "date": "2026-12-06"}},
        themes={"themes": [], "prompts": []}, angles=story["p5"], lang="zh",
    )
    found = re.search(r'<script id="pam-wrapped-data" type="application/json">(.*?)</script>', html, re.S)
    assert found is not None
    payload = json.loads(found.group(1))
    assert set(payload) == {"census", "narrative", "semantics", "themes", "angles", "lang", "theme"}
    assert payload["narrative"]["billing"]["ratio_display"]["output_ratio"] == ""

    with _chromium() as browser:
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.set_content(html)
        page.wait_for_function("() => document.querySelectorAll('#p3-grid i').length > 0")
        got = page.evaluate("""() => ({
            p3text: (document.getElementById('p3') || {}).innerText || '',
            p2text: (document.getElementById('p2') || {}).innerText || '',
            p5text: (document.getElementById('p5') || {}).innerText || ''
        })""")
    assert "12 月 6 日" in got["p3text"]
    assert " Token" not in got["p3text"] and "289.65K" not in got["p3text"]
    assert "全年占比" not in got["p2text"]
    assert "1.42M" not in got["p2text"] and "100.0%" not in got["p2text"]
    assert "289.65K" not in got["p5text"]


def test_u02_rendered_chart_and_accessible_use_single_canonical_ratio() -> None:
    census = _complete_census()
    story = nar.build(census, lang="zh")
    html = render.render_html(census, story, lang="zh")
    with _chromium() as browser:
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.set_content(html)
        page.wait_for_function("() => document.querySelector('#p1-amount').textContent.length > 0")
        got = page.evaluate("""() => ({
            art: (document.getElementById('p1') || {}).innerText || ''
        })""")
        desc = story["billing"]["accessible"]
    assert "0.8%" in got["art"] and "0.9%" not in got["art"]
    assert "输出占比 0.8%" in desc and "输出占比 0.9%" not in desc
