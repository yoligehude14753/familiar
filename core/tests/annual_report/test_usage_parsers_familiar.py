"""Familiar 逐轮 usage → 年报四维与字段证据；覆盖真实 DS 行、全命中、明确零、旧行与坏口径。"""
from __future__ import annotations

import json

import pytest

from pam.annual_report import billing, usage_parsers
from pam.annual_report.types import Session


def _details(*, cache_in_input=True, reported=("cached_input",), conflicts=(), source_fields=("prompt_tokens_details.cached_tokens",)):
    return json.dumps({
        "schema": "pam.usage-details/1",
        "cache_in_input": cache_in_input,
        "reported": list(reported),
        "derived": [],
        "conflicts": list(conflicts),
        "source_fields": list(source_fields),
    })


def test_real_ds_first_row_partial_cache_read_is_reported_and_new_input_derived():
    row = {"prompt_tokens": 22551, "completion_tokens": 139, "estimated": 0,
           "cached_input_tokens": 1, "cache_write_tokens": None, "usage_details_json": _details()}
    usage, ev = usage_parsers.familiar_usage(row)
    assert usage.as_dict() == {"input": 22550, "cached_input": 1, "cache_write": 0, "output": 139,
                               "reasoning": 0, "total": 22690}
    assert ev.parser == "familiar" and ev.reported == ("cached_input", "output") and ev.derived == ("input",)
    assert ev.raw_input == 22551 and ev.cache_in_input is True and ev.raw_input_uncached is False
    assert ev.estimated is False and ev.conflicts == ()


def test_full_hit_has_zero_new_input_and_keeps_reasoning_inside_output():
    row = {"prompt_tokens": 1991, "completion_tokens": 1059, "estimated": 0,
           "cached_input_tokens": 1991, "cache_write_tokens": None, "usage_details_json": _details()}
    usage, ev = usage_parsers.familiar_usage(row)
    assert usage.as_dict() == {"input": 0, "cached_input": 1991, "cache_write": 0, "output": 1059,
                               "reasoning": 0, "total": 3050}
    assert ev.reported == ("cached_input", "output") and ev.derived == ("input",)
    assert ev.raw_input == 1991 and ev.cache_in_input is True


def test_explicit_zero_cache_read_is_reported_not_missing():
    row = {"prompt_tokens": 100, "completion_tokens": 10, "estimated": 0,
           "cached_input_tokens": 0, "cache_write_tokens": None, "usage_details_json": _details()}
    usage, ev = usage_parsers.familiar_usage(row)
    assert (usage.input, usage.cached_input, usage.output, usage.total) == (100, 0, 10, 110)
    assert ev.reported == ("input", "cached_input", "output") and ev.derived == ()
    assert ev.raw_input == 100 and ev.cache_in_input is True


@pytest.mark.parametrize("row", [
    {"prompt_tokens": 22551, "completion_tokens": 139},  # 旧库没有新列
    {"prompt_tokens": 22551, "completion_tokens": 139, "cached_input_tokens": None, "cache_write_tokens": None,
     "usage_details_json": None},  # 已迁移，但旧行三列为 NULL
])
def test_old_row_preserves_raw_input_number_but_does_not_claim_new_input_or_cache(row):
    usage, ev = usage_parsers.familiar_usage(row)
    assert (usage.input, usage.cached_input, usage.cache_write, usage.output, usage.total) == (22551, 0, 0, 139, 22690)
    assert ev.parser == "familiar" and ev.reported == ("output",) and ev.derived == ()
    assert ev.raw_input == 22551 and ev.cache_in_input is False and ev.conflicts == ()


@pytest.mark.parametrize("details", [
    _details(cache_in_input=None, reported=(), conflicts=("cached_input",)),
    None,  # 有裸列但无明细：口径不明
    "{bad json",
])
def test_unknown_or_conflicting_cache_evidence_does_not_endorse_split(details):
    row = {"prompt_tokens": 100, "completion_tokens": 10, "estimated": 0,
           "cached_input_tokens": 3, "cache_write_tokens": None, "usage_details_json": details}
    usage, ev = usage_parsers.familiar_usage(row)
    assert (usage.input, usage.cached_input, usage.output) == (100, 0, 10)
    assert ev.reported == ("output",) and ev.derived == ()
    assert ev.raw_input == 100 and ev.conflicts == ("input", "cached_input")


def test_migrated_null_row_is_missing_not_conflict():
    row = {"prompt_tokens": 100, "completion_tokens": 10, "estimated": 0,
           "cached_input_tokens": None, "cache_write_tokens": None, "usage_details_json": None}
    usage, ev = usage_parsers.familiar_usage(row)
    assert usage.input == 100 and ev.reported == ("output",) and ev.raw_input == 100 and ev.conflicts == ()


def test_estimated_is_inherited():
    row = {"prompt_tokens": 50, "completion_tokens": 7, "estimated": 1,
           "cached_input_tokens": None, "cache_write_tokens": None, "usage_details_json": None}
    _, ev = usage_parsers.familiar_usage(row)
    assert ev.estimated is True and ev.reported == ("output",)


def test_explicit_cache_write_needs_declared_evidence_and_negative_is_not_reported():
    row = {"prompt_tokens": 100, "completion_tokens": 10, "estimated": 0,
           "cached_input_tokens": 0, "cache_write_tokens": 20,
           "usage_details_json": _details(reported=("cached_input", "cache_write"))}
    usage, ev = usage_parsers.familiar_usage(row)
    assert usage.cache_write == 20 and ev.reported == ("input", "cached_input", "cache_write", "output")
    bad = {**row, "cache_write_tokens": -1}
    usage, ev = usage_parsers.familiar_usage(bad)
    assert usage.cache_write == 0 and "cache_write" not in ev.reported and "cache_write" in ev.conflicts


def test_non_usage_row_returns_none():
    assert usage_parsers.familiar_usage(None) is None
    assert usage_parsers.familiar_usage({"session_id": "main"}) is None


def test_three_real_ds_rows_plus_claude_totals_are_as_documented():
    ds_rows = [
        {"prompt_tokens": 22551, "completion_tokens": 139, "cached_input_tokens": 1, "usage_details_json": _details()},
        {"prompt_tokens": 23536, "completion_tokens": 98, "cached_input_tokens": 1, "usage_details_json": _details()},
        {"prompt_tokens": 24157, "completion_tokens": 111, "cached_input_tokens": 1, "usage_details_json": _details()},
    ]
    got = [usage_parsers.familiar_usage(r)[0] for r in ds_rows]
    assert (sum(u.input for u in got), sum(u.cached_input for u in got), sum(u.output for u in got)) == (70241, 3, 348)
    # Claude 既有四项之和（见 G2 快照）；它不经 familiar_usage，独立使用其余额。
    claude = {"input": 68861, "cached_input": 1438851, "cache_write": 688844, "output": 17047}
    assert sum(claude.values()) == 2_213_603
    assert claude["input"] + sum(u.input for u in got) == 139_102
    assert claude["cached_input"] + sum(u.cached_input for u in got) == 1_438_854
    assert claude["cache_write"] == 688_844 and claude["output"] + sum(u.output for u in got) == 17_395
    assert claude["input"] + claude["cached_input"] + claude["cache_write"] + claude["output"] + sum(u.total for u in got) == 2_284_195


def test_billing_consumes_split_as_derived_input_but_never_unlocks_missing_write():
    row = {"prompt_tokens": 22551, "completion_tokens": 139, "estimated": 0,
           "cached_input_tokens": 1, "cache_write_tokens": None, "usage_details_json": _details()}
    usage, _ = usage_parsers.familiar_usage(row)
    session = Session("familiar", "familiar", "main", "pam.db#main", 0, 0)
    session.push_slice(usage, model="m")
    block = billing.build_tokens([session])
    assert block["available"] is False and block["status"] == "partial" and block["dimensions"]["total"]["value"] is None
    assert (block["dimensions"]["input"]["status"], block["dimensions"]["input"]["value"]) == ("derived", 22550)
    assert (block["dimensions"]["cached_input"]["status"], block["dimensions"]["cached_input"]["value"]) == ("reported", 1)
    assert (block["dimensions"]["cache_write"]["status"], block["dimensions"]["cache_write"]["missing_records"]) == ("missing", 1)
    assert block["dimensions"]["output"]["status"] == "reported" and block["dimensions"]["output"]["value"] == 139
    assert block["total"] == 22690  # 兼容字段保留已知小计；精确值只看 dimensions.total.value=None


def test_billing_does_not_endorse_old_row_input_or_cache_as_reported():
    usage, _ = usage_parsers.familiar_usage({"prompt_tokens": 22551, "completion_tokens": 139})
    session = Session("familiar", "familiar", "main", "pam.db#main", 0, 0)
    session.push_slice(usage, model="m")
    block = billing.build_tokens([session])
    assert block["available"] is False and block["status"] == "partial"
    assert block["dimensions"]["input"]["reported_records"] == 0 and block["dimensions"]["input"]["missing_records"] == 1
    assert block["dimensions"]["cached_input"]["missing_records"] == 1
    assert block["dimensions"]["output"]["reported_records"] == 1 and block["output"] == 139
