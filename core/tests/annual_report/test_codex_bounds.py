"""Codex receipt evidence through scan cache, census, pricing and presentation."""

import pytest

from pam.annual_report import billing, census, scan_cache
from pam.annual_report.pricing import PriceBook

from .test_token_qa import collect, rollout, snapshot


@pytest.fixture(scope="module")
def book():
    return PriceBook.load(with_override=False)


def check(root, book, events, measured, *, clean=False, writes=True):
    if writes:
        for event in events:
            for counts in event["payload"]["info"].values():
                if counts:
                    counts["cache_write_input_tokens"] = 0
    files = [rollout(root, "one", *events)]
    for expected in ("miss", "hit"):
        stats = {}
        rows = census._collect(files, year=2026, tz_name="UTC", workers=1, progress=None,
                               cache=str(root / "bounds.sqlite"), cache_stats=stats)
        assert stats[expected] == 1
        tokens, cost = billing.build_billing(rows, book)
        view = billing.present(tokens, cost)
        assert tokens["measured_tokens"] == tokens["total"] == measured
        assert tokens["dimensions"]["total"]["known_sum"] == measured
        assert tokens["available"] is view["total"]["available"] is clean
        assert cost["available"] is clean
        # incomplete_rollout 只要模型有可计算价就按已知输入算钱，不再整项归零。
        assert cost["priced_tokens"] == measured
        assert cost["unpriced_tokens"] == 0
        assert view["cost"]["has_priced_usage"] is (measured > 0)
        assert view["cost"]["available"] is (clean or measured > 0)
        if clean:
            assert cost["priced_subtotal"] == view["cost"]["amount"] == 0.01
        elif measured > 0:
            assert view["cost"]["amount"] == cost["usd"] == view["cost"]["known_subtotal"]
            assert view["cost"]["display"] == view["cost"]["known_subtotal_display"] != "—"
        else:
            assert view["cost"]["amount"] is None
            assert cost["priced_subtotal"] == view["cost"]["known_subtotal"]
        assert view["cost"]["known_subtotal"] == cost["priced_subtotal"]
        assert tokens["status"] == ("derived" if clean else "partial" if measured else "missing")
        assert cost["status"] == ("priced" if clean else "partial" if measured else "partial")


@pytest.mark.parametrize("middle", [None, -1, "bad", {}, 90000, "nested", "delta", "last", "fresh"])
def test_interrupted_chain(tmp_path, book, middle):
    events = [snapshot(100000, 1000), snapshot(101000, 1000)]
    if middle is not None:
        event = snapshot(100500, 1000)
        info = event["payload"]["info"]
        if middle == {}:
            info["total_token_usage"] = {}
        elif middle in ("nested", "delta", "fresh"):
            info["total_token_usage"]["cached_input_tokens"] = {"nested": 100501, "delta": 999, "fresh": 400}[middle]
        elif middle == "last":
            info["last_token_usage"]["cached_input_tokens"] = -99
        else:
            event = snapshot(middle, 1000)
        events.insert(1, event)
    check(tmp_path, book, events, 2000 if middle is None else 1000, clean=middle is None)


@pytest.mark.parametrize("value", [-99, None, False, "0", 1.5, 2**63])
@pytest.mark.parametrize("last_only", [True, False])
def test_invalid_last(tmp_path, book, value, last_only):
    event = snapshot(100000, 1000)
    info = event["payload"]["info"]
    info["last_token_usage"]["cached_input_tokens"] = value
    if last_only:
        del info["total_token_usage"]
    check(tmp_path, book, [event], 0)


def test_valid_baseline_bad_last(tmp_path, book):
    event = snapshot(100000, 1000)
    event["payload"]["info"]["last_token_usage"]["cached_input_tokens"] = -99
    check(tmp_path, book, [event, snapshot(101000, 1000)], 1000)


def test_no_partial_price(tmp_path, book):
    check(tmp_path, book, [snapshot(100000, 1000), snapshot(-1, 1000), snapshot(101000, 1000)], 1000, writes=False)


@pytest.mark.parametrize("value", [-1, "bad", False, None, {}, 1.5, 2**63])
def test_bad_pre_year(tmp_path, book, value):
    event = snapshot(value, 1000, "2025-12-31T23:00:00Z")
    if value == {}:
        event["payload"]["info"]["total_token_usage"] = {}
    check(tmp_path, book, [event, snapshot(101000, 1000)], 1000)


def test_two_axis_reset_no_recovery(tmp_path, book):
    first = snapshot(100000, 1000)
    first["payload"]["info"]["total_token_usage"].update(output_tokens=100, total_tokens=100100)
    check(tmp_path, book, [first, snapshot(1000, 1000), snapshot(101000, 1000)], 1000)


def test_pre_fix_cache_versions():
    assert scan_cache.CACHE_SCHEMA > 12
    projects = {"identity_schema": census.PROJECT_IDENTITY_SCHEMA}
    assert not census.census_is_current({"censused_with": 15, "projects": projects})
    assert census.census_is_current({"censused_with": census.CENSUS_VERSION, "projects": projects})


@pytest.mark.parametrize("timed", [False, True])
@pytest.mark.parametrize("pairs, measured, clean", [
    ([(100000, 1000), (100000, 99000), (101000, 1000)], 0, False),
    ([(100000, 99000), (100000, 1000), (101000, 1000)], 0, False),
    ([(100000, 1000), (101000, 99000)], 1000, False),
    ([(100000, 1000), (101000, 1000), (101000, 99000)], 1000, False),
    ([(100000, 1000), (101000, 99000), (101000, 1000)], 1000, False),
    ([(100000, 1000), (101000, 500), (101000, 750), (200000, 1000)], 1000, False),
    ([(100000, 1000), (100000, 1000), (101000, 1000), (101000, 1000)], 2000, True),
])
def test_repeated_position(tmp_path, book, timed, pairs, measured, clean):
    events = [snapshot(total, last) for total, last in pairs]
    if timed:
        for index, event in enumerate(events):
            event["timestamp"] = f"2026-06-15T10:01:0{index}Z"
    check(tmp_path, book, events, measured, clean=clean)


@pytest.mark.parametrize("lasts", [[99000], [500, 750]])
def test_repeat_after_total_only(tmp_path, book, lasts):
    middle = snapshot(101000, 1000)
    del middle["payload"]["info"]["last_token_usage"]
    events = [snapshot(100000, 1000), middle, *(snapshot(101000, last) for last in lasts)]
    check(tmp_path, book, events, 1000)


def test_reset_conflict_blocks_recovery(tmp_path, book):
    pre = snapshot(100000, 1000, "2025-12-31T23:00:00Z")
    pre["payload"]["info"]["total_token_usage"].update(output_tokens=100, total_tokens=100100)
    check(tmp_path, book, [pre, snapshot(1000, 1000), snapshot(1000, 500), snapshot(101000, 1000)], 0)


def test_changed_cache_split_across_missing_last(tmp_path, book):
    events = [snapshot(100000, 1000) for _ in range(3)]
    for event in events:
        event["payload"]["info"]["total_token_usage"]["cached_input_tokens"] = 1000
    del events[1]["payload"]["info"]["last_token_usage"]
    events[2]["payload"]["info"]["last_token_usage"]["cached_input_tokens"] = 100
    check(tmp_path, book, events, 0)


@pytest.mark.parametrize("field", ["cached_input_tokens", "total_tokens", "cache_read_input_tokens",
                                   "output_tokens", "reasoning_output_tokens"])
def test_invalid_or_absent_evidence(tmp_path, book, field):
    event = snapshot(100000, 1000)
    counts = event["payload"]["info"]["last_token_usage"]
    if field == "cached_input_tokens":
        del counts[field]
    else:
        counts[field] = 1
    check(tmp_path, book, [event], 0)


def test_last_only_gap(tmp_path, book):
    event = snapshot(100500, 500)
    del event["payload"]["info"]["total_token_usage"]
    check(tmp_path, book, [snapshot(100000, 1000), event, snapshot(101000, 1000)], 1000)


def test_first_total_completed_by_later_snapshot(tmp_path, book):
    baseline = snapshot(100000, 1000)
    del baseline["payload"]["info"]["last_token_usage"]
    completed = snapshot(100000, 1000)
    check(tmp_path, book, [baseline, completed, completed, snapshot(101000, 1000)], 2000, clean=True)


def test_first_total_completion_still_withdrawn_on_conflict(tmp_path, book):
    baseline = snapshot(100000, 1000)
    del baseline["payload"]["info"]["last_token_usage"]
    check(tmp_path, book, [baseline, snapshot(100000, 1000), snapshot(100000, 2000)], 0)


def test_prior_year_baseline_cannot_be_completed_in_new_year(tmp_path, book):
    baseline = snapshot(100000, 1000, "2025-12-31T23:00:00Z")
    del baseline["payload"]["info"]["last_token_usage"]
    check(tmp_path, book, [baseline, snapshot(100000, 1000), snapshot(102000, 2000)], 2000, clean=True)


def test_nested_cache_receipt_and_flat_fork_share_one_prefix(tmp_path):
    nested = snapshot(1000, 1000)
    flat = snapshot(1000, 1000)
    for counts in nested["payload"]["info"].values():
        del counts["cached_input_tokens"]
        counts["input_tokens_details"] = {"cached_tokens": 700}
    for counts in flat["payload"]["info"].values():
        counts["cached_input_tokens"] = 700
    parent = rollout(tmp_path, "parent", nested, model_provider="openai")
    child = rollout(tmp_path, "child", flat, forked_from_id="parent")
    for files in ([parent], [parent, child], [child, parent]):
        row, = collect(tmp_path, files)
        assert not row.estimated and not row.usage_missing
        assert (row.measured_usage().input, row.measured_usage().cached_input) == (300, 700)
        assert "cache_write" not in row.slices[0].usage.evidence.reported


@pytest.mark.parametrize("hit", [1, False, "0", -1, None])
def test_conflicting_or_invalid_nested_cache_receipt(tmp_path, book, hit):
    event = snapshot(100000, 1000)
    event["payload"]["info"]["last_token_usage"]["input_tokens_details"] = {"cached_tokens": hit}
    check(tmp_path, book, [event], 0)


def _record(total, last, *, timestamp='2026-06-15T10:00:00Z'):
    info = snapshot(total, last)['payload']['info']
    return {'type': 'token_usage_record', 'timestamp': timestamp,
            'payload': {'model': 'gpt-5.6', 'usage': info['last_token_usage'],
                        'thread_token_usage': info['total_token_usage']}}


@pytest.mark.parametrize('context', [0, 13625])
def test_context_size_refresh_cannot_cancel_receipts_or_end_the_chain(tmp_path, context):
    refresh = snapshot(1000, 0)
    info = refresh['payload']['info']
    info['model_context_window'] = 828400
    info['last_token_usage'].update(cache_write_input_tokens=0, reasoning_output_tokens=0, total_tokens=context)
    file = rollout(tmp_path, 'compact', snapshot(1000, 1000), refresh, refresh, snapshot(1400, 400))
    row, = collect(tmp_path, [file])
    assert [s.usage.total for s in row.slices] == [1000, 400]
    assert row.usage_missing == 0


def test_context_metadata_does_not_hide_conflicting_nonzero_receipts(tmp_path):
    inconsistent = snapshot(1000, 200)
    inconsistent['payload']['info']['model_context_window'] = 828400
    file = rollout(tmp_path, 'conflict', snapshot(1000, 1000), inconsistent, snapshot(1400, 400))
    row, = collect(tmp_path, [file])
    assert row.measured_usage().total == 0
    assert row.usage_missing == 1


@pytest.mark.parametrize('provider', ['openai', 'codex_local_access'])
def test_codex_direct_record_mirror_and_unflushed_last_event(tmp_path, provider):
    first, tail = _record(1000, 1000), _record(2000, 1000)
    file = rollout(tmp_path, 'mixed', first, snapshot(1000, 1000), tail, tail, model_provider=provider)
    for _ in range(2):
        row, = collect(tmp_path, [file])
        assert [s.usage.total for s in row.slices] == [1000, 1000]
        assert row.usage_missing == 0


def test_codex_direct_receipt_fork_and_inherited_baseline(tmp_path):
    inherited = _record(1013, 13)
    parent = rollout(tmp_path, 'parent', inherited, snapshot(1013, 13))
    child = rollout(tmp_path, 'child', inherited, _record(1030, 17), forked_from_id='parent')
    for files in [[parent, child], [child, parent], [child]]:
        assert sum(row.measured_usage().total for row in collect(tmp_path, files)) == 30


def test_codex_direct_receipt_mirror_across_year_not_booked_twice(tmp_path):
    direct = _record(1000, 1000, timestamp='2025-12-31T23:59:59Z')
    file = rollout(tmp_path, 'boundary', direct, snapshot(1000, 1000), snapshot(1400, 400))
    rows = [row for year in (2025, 2026) for row in census._collect(
        [file], year=year, tz_name='UTC', workers=1, progress=None, cache=None)]
    assert [row.measured_usage().total for row in rows] == [1000, 400]


def test_direct_record_after_unchanged_ui_snapshot_and_different_baseline(tmp_path):
    file = rollout(tmp_path, 'late', snapshot(1000, 1000), _record(1300, 300), snapshot(1000, 1000),
                   _record(81310, 10))
    row, = collect(tmp_path, [file])
    assert [s.usage.total for s in row.slices] == [1000, 300]
    assert row.usage_missing == 1


def test_codex_stale_last_requires_exact_direct_and_cumulative_agreement(tmp_path):
    first = snapshot(1000, 1000)
    lagging = snapshot(1300, 1000)
    for amount, expected in [(300, 1500), (290, 1000)]:
        file = rollout(tmp_path, f'stale-{amount}', first, _record(1300, amount), lagging, snapshot(1500, 200))
        row, = collect(tmp_path, [file])
        assert row.measured_usage().total == expected
        assert bool(row.usage_missing) is (amount != 300)
