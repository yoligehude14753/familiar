"""Billing contract regressions (W11).

These tests pin the canonical four-dimension bill built by ``billing.py`` and consumed
by census -> narrative -> HTML receipt/chart/accessible text -> chat summary.
"""
from __future__ import annotations

import contextlib
import copy
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

from pam.annual_report import billing, census, narrative, render, rpc, scan_cache
from pam.annual_report.pricing import PriceBook, round_money
from pam.annual_report.types import Session, Usage, UsageEvidence

YEAR = 2026
TZ = "UTC"


def _stamp(hour: int, minute: int = 0) -> str:
    return datetime(YEAR, 3, 4, hour, minute, tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _claude_row(*, session: str, cwd: str, usage: dict, model: str, hour: int = 10) -> dict:
    return {
        "type": "assistant",
        "timestamp": _stamp(hour),
        "sessionId": session,
        "cwd": cwd,
        "entrypoint": "cli",
        "isSidechain": False,
        "message": {
            "id": f"{session}-m{hour}",
            "role": "assistant",
            "model": model,
            "content": [{"type": "text", "text": "好"}],
            "usage": usage,
        },
    }


def _write_jsonl(home: Path, session: str, rows: list[dict]) -> None:
    path = home / ".claude" / "projects" / "-Users-desk-Project" / f"{session}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")


def _isolate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, home: Path) -> None:
    monkeypatch.setenv("PAM_AGENT_HOME", str(home))
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "pam-home"))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-16T12:00:00+00:00")


def _scan(home: Path, *, language: str = "zh") -> dict:
    return census.scan(home=home, year=YEAR, tz=TZ, workers=1, cache=False, language=language)


def _g2_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Synthetic reconstruction of G2's real Claude Code aggregates (two models, four dims)."""
    home = tmp_path / "g2"
    _isolate(monkeypatch, tmp_path, home)

    def spread(values: tuple[int, int, int, int], rounds: int = 10) -> list[dict]:
        out = []
        for i in range(rounds):
            parts = [value // rounds + (1 if i < value % rounds else 0) for value in values]
            out.append({"input_tokens": parts[0], "cache_read_input_tokens": parts[1],
                        "cache_creation_input_tokens": parts[2], "output_tokens": parts[3],
                        "service_tier": "standard"})
        return out

    sonnet_rows, haiku_rows = [], []
    for i, usage in enumerate(spread((62918, 1324036, 629373, 15588))):
        sonnet_rows.append(_claude_row(session="g2-sonnet", cwd="/Users/desk/Project",
                                       usage=usage, model="claude-sonnet-4-5", hour=i))
    for i, usage in enumerate(spread((5943, 114815, 59471, 1459))):
        haiku_rows.append(_claude_row(session="g2-haiku", cwd="/Users/desk/Project",
                                      usage=usage, model="claude-haiku-4-5", hour=i))
    _write_jsonl(home, "g2-sonnet", sonnet_rows)
    _write_jsonl(home, "g2-haiku", haiku_rows)
    return home


@contextlib.contextmanager
def _chromium():
    mod = pytest.importorskip("playwright.sync_api", reason="playwright not installed")
    driver = mod.sync_playwright()
    pw = None
    try:
        pw = driver.start()
        chrome = os.environ.get("RC6_CHROMIUM")
        browser = pw.chromium.launch(executable_path=chrome) if chrome else pw.chromium.launch()
    except Exception as exc:  # noqa: BLE001 - test fixture gracefully reports unavailable browser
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


# ---------------------------------------------------------------- core fact contract


def test_repro_g2_four_dims_are_conserved_in_census_narrative_and_html(tmp_path, monkeypatch) -> None:
    data = _scan(_g2_home(tmp_path, monkeypatch))
    tokens = data["tokens"]
    dims = tokens["dimensions"]
    values = {name: dims[name]["value"] for name in ("input", "cached_input", "cache_write", "output")}
    assert values == {"input": 68861, "cached_input": 1438851, "cache_write": 688844, "output": 17047}
    assert sum(values.values()) == dims["total"]["value"] == tokens["total"] == 2213603
    assert tokens["available"] is True and tokens["reported"] is True
    assert dims["cache_write"]["reported"] is True and dims["cache_write"]["available"] is True
    assert dims["total"]["derived"] is True and tokens["status"] == "reported"

    cost = data["cost"]
    assert cost["available"] is True and cost["priced"] is True
    assert cost["usd"] == 6.34 and cost["cache_savings_usd"] == 7.25 and cost["raw_cost_usd"] == 13.60
    assert cost["price_source"]["as_of"] and cost["price_source"]["currency"] == "USD"
    assert set(cost["price_source"]) == {"currency", "as_of"} and cost["unpriced_tokens"] == 0
    # Row costs reconcile back to the rounded total (half-up cents).
    assert cost["by_model"][0]["model"] == "claude-sonnet-4-5"
    assert cost["by_model"][0]["usd"] == 6.24 and cost["by_model"][1]["usd"] == 0.10
    assert round(cost["by_model"][0]["usd"] + cost["by_model"][1]["usd"], 2) == cost["usd"]

    story = narrative.build(data, lang="zh")
    view = story["billing"]
    rows = {row["id"]: row for row in view["rows"]}
    assert rows["cache_write"]["value"] == 688844 and rows["cache_write"]["display"] == "688,844"
    assert rows["cache_write"]["reported"] is True and rows["cache_write"]["available"] is True
    assert rows["total"]["value"] == 2213603 and rows["total"]["available"] is True
    assert view["ratios"]["cache_hit_ratio"] == 0.655
    assert "$6.34" in story["p1"]["bill_note"]
    assert "688.84K" in view["accessible"] and "2.21M" in view["accessible"]

    html = render.render_html(data, story, lang="zh")
    assert "NARR.billing" in html
    assert "NARR.billing" in render.TEMPLATE_PATH.read_text(encoding="utf-8")
    assert "688844" not in Path(billing.__file__).read_text(encoding="utf-8")
    assert "688844" not in render.TEMPLATE_PATH.read_text(encoding="utf-8")


def test_repro_missing_cache_write_is_not_reported_zero(tmp_path, monkeypatch) -> None:
    home = tmp_path / "missing"
    _isolate(monkeypatch, tmp_path, home)
    raw = {"input_tokens": 5, "cache_read_input_tokens": 0, "output_tokens": 3}
    _write_jsonl(home, "no-write", [_claude_row(session="no-write", cwd="/Users/desk/Project",
                                                 usage=raw, model="claude-sonnet-4-5")])
    data = _scan(home)
    tokens = data["tokens"]
    cell = tokens["dimensions"]["cache_write"]
    assert cell["value"] is None
    assert cell["reported"] is False and cell["available"] is False
    assert tokens["reported"] is False and tokens["available"] is False
    assert tokens["status"] == "partial"
    assert tokens["input_ratio"] is None and tokens["output_ratio"] is None
    assert data["cost"]["available"] is False and data["cost"]["priced"] is False
    story = narrative.build(data, lang="zh")
    view = story["billing"]
    rows = {row["id"]: row for row in view["rows"]}
    assert rows["cache_write"]["value"] is None and rows["cache_write"]["display"] == "—"
    assert rows["cache_write"]["status"] == "missing"
    assert rows["cache_write"]["status_text"] == "未上报"
    assert view["ratios"] is None
    cost_view = view["cost"]
    assert cost_view["available"] is True and cost_view["amount"] is not None
    assert cost_view["display"] != "—" and cost_view["display"] == cost_view["known_subtotal_display"]
    assert rows["total"]["value"] is None
    assert rows["total"]["label"] == "已知小计"
    assert rows["total"]["known_sum"] == 8
    assert story["p1"]["headline"] == "" and story["p1"]["bill_note"] == ""


def test_cache_write_reported_zero_differs_from_missing(tmp_path, monkeypatch) -> None:
    home = tmp_path / "zero-write"
    _isolate(monkeypatch, tmp_path, home)
    raw = {"input_tokens": 5, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
           "output_tokens": 3}
    _write_jsonl(home, "zero-write", [_claude_row(session="zero-write", cwd="/Users/desk/Project",
                                                   usage=raw, model="claude-sonnet-4-5")])
    data = _scan(home)
    cell = data["tokens"]["dimensions"]["cache_write"]
    assert cell["value"] == 0 and cell["reported"] is True and cell["available"] is True
    assert cell["status"] == "reported"
    assert data["tokens"]["available"] is True and data["tokens"]["reported"] is True
    assert data["tokens"]["total"] == 8
    story = narrative.build(data, lang="zh")
    row = {r["id"]: r for r in story["billing"]["rows"]}["cache_write"]
    assert row["value"] == 0 and row["display"] == "0" and row["status"] == "reported"
    assert story["billing"]["total"]["available"] is True
    assert story["billing"]["ratios"] is not None


def test_missing_usage_is_unknown_not_zero(tmp_path, monkeypatch) -> None:
    home = tmp_path / "missing-usage"
    _isolate(monkeypatch, tmp_path, home)
    row = _claude_row(session="no-usage", cwd="/Users/desk/Project",
                      usage={"input_tokens": 0}, model="claude-sonnet-4-5")
    row["message"].pop("usage")  # assistant responded, but source omitted usage altogether
    _write_jsonl(home, "no-usage", [row])
    data = _scan(home)
    tokens = data["tokens"]
    assert tokens["status"] == "missing" and tokens["available"] is False and tokens["reported"] is False
    for dim in ("input", "cached_input", "cache_write", "output", "total"):
        assert tokens["dimensions"][dim]["value"] is None
    assert tokens["records"] == 1 and tokens["missing_sessions"] == 1
    assert data["cost"]["available"] is False and data["cost"]["priced"] is False
    story = narrative.build(data, lang="zh")
    assert {r["id"]: r for r in story["billing"]["rows"]}["total"]["display"] == "—"
    assert "未上报" in story["billing"]["accessible"]
    assert story["p1"]["headline"] == ""


def test_mixed_agents_and_models_share_one_bill(tmp_path, monkeypatch) -> None:
    # Isolated deterministic price book with no user override.
    home = tmp_path / "pam"
    _isolate(monkeypatch, tmp_path, home)
    booked = PriceBook.load(with_override=False)
    monkeypatch.setattr(PriceBook, "load", classmethod(lambda cls, *a, **k: booked))
    ev = UsageEvidence(parser="fixture", reported=("input", "cached_input", "cache_write", "output"))
    s_claude = Session(source="claude", agent="claude", session_id="c1", path="/tmp/c1.jsonl",
                       started_at=datetime(YEAR, 3, 4, 9, tzinfo=timezone.utc).timestamp(),
                       ended_at=datetime(YEAR, 3, 4, 9, 5, tzinfo=timezone.utc).timestamp(),
                       cwd="/Users/desk/alpha", model="claude-sonnet-4-5", turns=1)
    s_claude.push_slice(Usage(input=100_000, cached_input=50_000, cache_write=10_000, output=20_000,
                              evidence=ev), model="claude-sonnet-4-5")
    s_codex = Session(source="codex", agent="codex", session_id="x1", path="/tmp/x1.jsonl",
                      started_at=datetime(YEAR, 3, 5, 9, tzinfo=timezone.utc).timestamp(),
                      ended_at=datetime(YEAR, 3, 5, 9, 5, tzinfo=timezone.utc).timestamp(),
                      cwd="/Users/desk/beta", model="gpt-5.4", turns=1)
    s_codex.push_slice(Usage(input=100_000, cached_input=100_000, cache_write=0, output=20_000,
                             evidence=ev), model="gpt-5.4")
    data = census._aggregate([s_claude, s_codex], year=YEAR, zone=timezone.utc, tz_name="UTC",
                             language="zh", generated_at="2026-12-19T00:00:00+00:00", files=2,
                             bytes_=0, elapsed_ms=0, empty_note="empty")
    tokens = data["tokens"]
    assert tokens["input"] == 200_000 and tokens["cached_input"] == 150_000
    assert tokens["cache_write"] == 10_000 and tokens["output"] == 40_000
    assert tokens["total"] == 400_000 and tokens["available"] is True and tokens["reported"] is True
    # Agent and model rankings both read the same session/slice facts.
    assert {row["id"]: row["tokens"] for row in data["agents"]} == {"claude": 180_000, "codex": 220_000}
    assert {row["id"]: row["tokens"] for row in data["models"]} == {"claude-sonnet-4-5": 180_000,
                                                                     "gpt-5.4": 220_000}
    assert sum(row["tokens"] for row in data["agents"]) == tokens["total"]
    assert sum(row["tokens"] for row in data["models"]) == tokens["total"]
    # Manual costs: 0.6525 (Sonnet) + 0.575 (GPT) = 1.2275 -> 1.23; savings 0.135 + 0.225 = 0.36.
    cost = data["cost"]
    assert cost["usd"] == 1.23 and cost["cache_savings_usd"] == 0.36 and cost["raw_cost_usd"] == 1.59
    assert cost["available"] is True and cost["priced"] is True
    assert [row["model"] for row in cost["by_model"]] == ["claude-sonnet-4-5", "gpt-5.4"]
    assert [row["usd"] for row in cost["by_model"]] == [0.65, 0.58]
    assert sum(row["usd"] for row in cost["by_model"]) == cost["usd"]


def test_known_and_unknown_model_prices_stay_honest(tmp_path, monkeypatch) -> None:
    home = tmp_path / "mixed-price"
    _isolate(monkeypatch, tmp_path, home)
    known = {"input_tokens": 100_000, "cache_read_input_tokens": 0,
             "cache_creation_input_tokens": 0, "output_tokens": 10_000}
    unknown = {"input_tokens": 5_000, "cache_read_input_tokens": 0,
               "cache_creation_input_tokens": 0, "output_tokens": 1_000}
    _write_jsonl(home, "known", [_claude_row(session="known", cwd="/Users/desk/Project",
                                              usage=known, model="claude-sonnet-4-5")])
    _write_jsonl(home, "unknown", [_claude_row(session="unknown", cwd="/Users/desk/Project",
                                                usage=unknown, model="mystery-model-9000")])
    data = _scan(home)
    assert data["tokens"]["total"] == 116_000 and data["tokens"]["available"] is True
    cost = data["cost"]
    assert cost["usd"] == 0.45
    assert [row["model"] for row in cost["by_model"]] == ["claude-sonnet-4-5"]
    assert cost["available"] is False and cost["priced"] is False and cost["status"] == "unpriced"
    assert cost["unpriced_tokens"] == 6_000 and cost["unpriced_models"] == ["mystery-model-9000"]
    assert set(cost["price_source"]) == {"currency", "as_of"}
    story = narrative.build(data, lang="zh")
    cv = story["billing"]["cost"]
    assert cv["available"] is True and cv["amount"] == 0.45 and cv["display"] == "$0.45"
    assert cv["known_subtotal"] == 0.45 and cv["known_subtotal_display"] == "$0.45"
    assert cv["note"] == ""
    assert story["p1"]["bill_note"] == ""
    # No default price leaked into by_model / price view; defensive note copy is gone.
    assert all(row["model"] != "mystery-model-9000" for row in cost["by_model"])
    assert cv["unpriced_models"] == ["mystery-model-9000"]
    assert cv["unpriced_tokens"] == 6_000
    assert "未计价模型" not in story["billing"]["accessible"]
    for phrase in ("部分分项未上报", "用量账单未完整上报", "金额不当作完整账单", "有未计价模型", "正文估算不计入"):
        assert phrase not in story["billing"]["accessible"] and phrase not in story["billing"]["note"]


def test_empty_scan_is_zeroed_but_not_fake_usage(tmp_path, monkeypatch) -> None:
    home = tmp_path / "empty"
    home.mkdir()
    _isolate(monkeypatch, tmp_path, home)
    data = _scan(home)
    assert data["empty"] is True
    tokens = data["tokens"]
    assert tokens["status"] == "empty" and tokens["available"] is True and tokens["reported"] is False
    assert tokens["total"] == 0 and tokens["dimensions"]["total"]["value"] == 0
    for dim in ("input", "cached_input", "cache_write", "output"):
        assert tokens[dim] == 0 and tokens["dimensions"][dim]["value"] == 0
        assert tokens["dimensions"][dim]["status"] == "empty"
    cost = data["cost"]
    assert cost["status"] == "empty" and cost["available"] is True and cost["usd"] == 0.0
    assert cost["by_model"] == [] and cost["unpriced_models"] == []
    story = narrative.build(data, lang="zh")
    assert story["billing"]["status"] == "empty" and story["billing"]["cost"]["available"] is True
    assert story["p1"]["bill_note"] == ""
    assert "暂无已上报" in story["billing"]["accessible"]
    html = render.render_html(data, story, lang="zh")
    assert 'id="empty-guide"' in html


def test_old_cache_without_field_evidence_is_legacy_unknown(tmp_path, monkeypatch) -> None:
    home = tmp_path / "legacy"
    _isolate(monkeypatch, tmp_path, home)
    base = Session(source="claude", agent="claude", session_id="old", path="/old.jsonl",
                   started_at=datetime(YEAR, 3, 4, 10, tzinfo=timezone.utc).timestamp(),
                   ended_at=datetime(YEAR, 3, 4, 10, 1, tzinfo=timezone.utc).timestamp(),
                   cwd="/Users/desk/Project", model="claude-sonnet-4-5", turns=1)
    ev = UsageEvidence(parser="claude", reported=("input", "cached_input", "cache_write", "output"))
    base.push_slice(Usage(input=5, cached_input=0, cache_write=0, output=3, evidence=ev),
                    model="claude-sonnet-4-5")
    old = base.as_dict()
    for item in old["slices"]:
        item.pop("usage_evidence", None)  # pre-W11 scan_cache payload shape
    old.pop("usage_missing", None)
    old.pop("zero_usage_evidence", None)
    restored = Session.from_dict(old)
    assert restored.slices[0].usage.evidence is not None
    assert restored.slices[0].usage.evidence.unverified is True
    data = census._aggregate([restored], year=YEAR, zone=timezone.utc, tz_name="UTC", language="zh",
                             generated_at="2026-12-19T00:00:00+00:00", files=1, bytes_=0,
                             elapsed_ms=0, empty_note="empty")
    tokens = data["tokens"]
    assert tokens["status"] == "unverified" and tokens["available"] is False and tokens["reported"] is False
    assert tokens["dimensions"]["cache_write"]["value"] is None
    assert tokens["dimensions"]["cache_write"]["status"] == "unverified"
    assert data["cost"]["status"] == "unverified" and data["cost"]["available"] is False
    story = narrative.build(data, lang="zh")
    row = {r["id"]: r for r in story["billing"]["rows"]}["cache_write"]
    assert row["value"] is None and row["display"] == "—" and row["status"] == "unverified"
    assert story["billing"]["ratios"] is None
    assert story["billing"]["note"] == "" and story["billing"]["cost"]["note"] == ""
    assert scan_cache.CACHE_SCHEMA >= 5  # v6：权限复核结构升级，旧解析缓存整表重建
    assert census.CENSUS_VERSION >= 6
    assert census.census_is_current({**data, "censused_with": census.CENSUS_VERSION - 1}) is False
    assert census.census_is_current(data) is True


def test_cross_year_only_bills_target_year(tmp_path, monkeypatch) -> None:
    home = tmp_path / "cross-year"
    _isolate(monkeypatch, tmp_path, home)
    old = _claude_row(session="cross", cwd="/Users/desk/Project",
                      usage={"input_tokens": 100, "cache_read_input_tokens": 0,
                             "cache_creation_input_tokens": 999_999, "output_tokens": 10},
                      model="claude-sonnet-4-5")
    old["timestamp"] = "2025-12-31T23:59:00.000Z"
    old["message"]["id"] = "cross-old"
    new = _claude_row(session="cross", cwd="/Users/desk/Project",
                      usage={"input_tokens": 10, "cache_read_input_tokens": 0,
                             "cache_creation_input_tokens": 5, "output_tokens": 2},
                      model="claude-sonnet-4-5", hour=10)
    _write_jsonl(home, "cross", [old, new])
    data = _scan(home)
    tokens = data["tokens"]
    assert {d: tokens["dimensions"][d]["value"] for d in ("input", "cached_input", "cache_write", "output")} == {
        "input": 10, "cached_input": 0, "cache_write": 5, "output": 2}
    assert tokens["total"] == 17 and tokens["available"] is True and tokens["reported"] is True
    assert tokens["dimensions"]["cached_input"]["value"] == 0
    assert tokens["dimensions"]["cached_input"]["reported"] is True
    assert data["sessions"]["total"] == 1


def test_money_rounding_is_half_up_and_raw_cost_rounds_once() -> None:
    assert round_money(2.675) == 2.68
    assert round_money(1.005) == 1.01
    session = Session(source="claude", agent="claude", session_id="round", path="/tmp/round.jsonl",
                      started_at=datetime(YEAR, 3, 4, 10, tzinfo=timezone.utc).timestamp(),
                      ended_at=datetime(YEAR, 3, 4, 10, 1, tzinfo=timezone.utc).timestamp(),
                      cwd="/Users/desk/Project", model="deepseek-chat", turns=1)
    ev = UsageEvidence(parser="fixture", reported=("input", "cached_input", "cache_write", "output"))
    # Exact: USD 0.00286 (rounds to 0.00), savings 0.00400 (rounds to 0.00),
    # raw cost 0.00686 -> must round once to 0.01, not from the rounded components (0.00).
    session.push_slice(Usage(input=5_000, cached_input=20_000, cache_write=0, output=100, evidence=ev),
                       model="deepseek-chat")
    _tokens, cost = billing.build_billing([session], PriceBook.load(with_override=False))
    assert cost["usd"] == 0.0 and cost["cache_savings_usd"] == 0.0
    assert cost["raw_cost_usd"] == 0.01
    assert cost["raw_cost_usd"] == round_money(0.00286 + 0.004)


def test_scan_cache_roundtrip_preserves_billing_evidence() -> None:
    session = Session(source="claude", agent="claude", session_id="ev", path="/tmp/ev.jsonl",
                      started_at=datetime(YEAR, 3, 4, 10, tzinfo=timezone.utc).timestamp(),
                      ended_at=datetime(YEAR, 3, 4, 10, 1, tzinfo=timezone.utc).timestamp(),
                      cwd="/Users/desk/Project", model="claude-sonnet-4-5", turns=1)
    ev = UsageEvidence(parser="claude", reported=("input", "cached_input", "cache_write", "output"))
    session.push_slice(Usage(input=5, cached_input=0, cache_write=0, output=3, evidence=ev),
                       model="claude-sonnet-4-5")
    restored = scan_cache._loads(scan_cache._dump([session]))
    assert restored is not None and len(restored) == 1
    got = restored[0]
    assert got == session
    assert got.slices[0].usage.evidence == ev
    tokens, _cost = billing.build_billing([got], PriceBook.load(with_override=False))
    assert tokens["available"] is True and tokens["reported"] is True
    assert tokens["dimensions"]["cache_write"]["value"] == 0
    assert tokens["dimensions"]["cache_write"]["reported"] is True


def test_incomplete_bill_scrub_drops_model_invented_token_and_cost_claims(tmp_path, monkeypatch) -> None:
    home = tmp_path / "scrub"
    _isolate(monkeypatch, tmp_path, home)
    raw = {"input_tokens": 5, "cache_read_input_tokens": 0, "output_tokens": 3}
    _write_jsonl(home, "partial", [_claude_row(session="partial", cwd="/Users/desk/Project",
                                                usage=raw, model="claude-sonnet-4-5")])
    data = _scan(home)
    base = narrative.build(data, lang="zh")
    dirty = copy.deepcopy(base)
    dirty["p1"]["headline"] = "全年 8 Token"
    dirty["p1"]["bill_note"] = "折合官方 API 价 $0.00"
    dirty["p5"]["insights"] = [{"text": "全年 8 Token", "evidence": ["tokens.total"]}]
    checked = narrative.scrub(dirty, data, anchor_numbers=True)
    assert "p1.headline" in checked["dropped"]
    assert "p1.bill_note" in checked["dropped"]
    assert all("Token" not in row["text"] for row in checked["narrative"]["p5"]["insights"])
    assert checked["narrative"]["p1"]["headline"] == ""
    assert checked["narrative"]["p1"]["bill_note"] == ""


# ---------------------------------------------------------------- real rendering + chat consistency


@pytest.mark.parametrize("lang,expected_labels", [
    ("zh", {"input": "新输入", "cached_input": "缓存读取", "cache_write": "缓存写入",
            "output": "输出", "total": "总计"}),
    ("en", {"input": "Fresh input", "cached_input": "Cache read", "cache_write": "Cache write",
            "output": "Output", "total": "Total"}),
])
def test_real_html_receipt_chart_accessible_and_chat_share_facts(tmp_path, monkeypatch, lang, expected_labels) -> None:
    data = _scan(_g2_home(tmp_path, monkeypatch), language=lang)
    story = narrative.build(data, lang=lang)
    view = story["billing"]
    rows = {row["id"]: row for row in view["rows"]}
    for dim, label in expected_labels.items():
        assert rows[dim]["label"] == label
    assert view["ratios"]["cache_hit_ratio"] == 0.655
    assert view["price_snapshot"] and "2026-12-16" in view["price_snapshot"]
    assert "$6.34" in story["p1"]["bill_note"]

    html = render.render_html(data, story, lang=lang)
    # Injected payload keeps the frozen seven-key top-level contract and carries the same view.
    found = re.search(r'<script id="pam-wrapped-data" type="application/json">(.*?)</script>', html, re.S)
    assert found is not None
    payload = json.loads(found.group(1))
    assert set(payload) == {"census", "narrative", "semantics", "themes", "angles", "lang", "theme"}
    assert payload["narrative"]["billing"] == view

    with _chromium() as browser:
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.set_content(html)
        page.wait_for_function("() => document.querySelector('#p1-amount').textContent.length > 0")
        got = page.evaluate("""() => ({
            receipt: (document.getElementById('bill-receipt') || {}).innerText || '',
            chart: [(document.getElementById('p1-amount') || {}).textContent || '',
                    (document.getElementById('p1-lead') || {}).textContent || '',
                    (document.getElementById('p1-meter') || {}).innerText || ''].join(' '),
            aria: document.getElementById('p1').getAttribute('aria-label') || ''
        })""")

    receipt = got["receipt"]
    art = got["chart"]
    desc = payload["narrative"]["billing"]["accessible"]
    aria = got["aria"]
    assert desc and aria
    # P1 票据改为「用量前三名」+「全部模型合计」，不再印缓存读取 / 缓存写入等缓存明细行；
    # 完整分项与缓存占比仍在 `narrative.billing` 真相源和 P1 顶部图表中保留。
    total_row = next(row for row in view["rows"] if row["id"] == "total")
    assert total_row["compact"] in art and total_row["compact"] in desc
    assert ("用量前三名" if lang == "zh" else "Top 3 by usage") in receipt
    assert ("其余" if lang == "zh" else "Other usage") not in receipt
    for forbidden_cache in ("缓存读取", "缓存写入", "Cache read", "Cache write"):
        assert forbidden_cache not in receipt
    assert "$6.34" in receipt and "$6.34" in desc
    assert view["price_snapshot"] not in receipt
    # Chart uses the same ratios as the billing facts (no independent arithmetic in JS).
    assert "2.21M" in art
    assert "65.5%" in art and f"{view['ratios']['cache_hit_ratio'] * 100:.1f}%" == "65.5%"
    assert "99.2%" in art and f"{view['ratios']['input_ratio'] * 100:.1f}%" == "99.2%"
    assert "0.8%" in art and f"{view['ratios']['output_ratio'] * 100:.1f}%" == "0.8%"
    lane = "输入" if lang == "zh" else "input"
    written = "输出" if lang == "zh" else "output"
    assert lane in art and written in art

    # Chat / card summary returns the exact same deterministic billing view.
    chat = rpc._payload(art={}, census=data, narrative=story, angles={}, themes={}, labels=[],
                        audit={"checked": 0, "leaks": []}, llm="offline",
                        timings={"semantics_ms": 0, "themes_ms": 0, "angles_ms": 0},
                        title="t", generated_at="", lang=lang)
    assert chat["billing"] == view
    assert chat["billing"]["accessible"] == view["accessible"]


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_receipt_reconciles_visible_usage_and_prices_beyond_the_rankings(lang: str) -> None:
    # K1 票面：榜单和计价明细分别截断，前三行按整美元显示，直接舍入原始差额会多出 $1。
    session = Session("claude", "claude", "receipt", "", 1, 2)
    session.push_slice(Usage(input=171_972_374_958, evidence=UsageEvidence(parser="fixture", reported=("input",))))
    tokens = billing.build_tokens([session])
    models = [
        {"id": "A", "tokens": 106_120_458_315, "usd": 1817.79},
        {"id": "B", "tokens": 27_388_332_895, "usd": 57628.57},
        {"id": "C", "tokens": 14_184_868_096, "usd": 43365.88},
        {"id": "D", "tokens": 9_368_745_284, "usd": 6294.79},
    ]
    cost = {"status": "partial", "usd": 127835.05, "priced_subtotal": 127835.05,
            "has_priced_usage": True, "by_model": models[1:]}
    view = billing.present(tokens, cost, lang, YEAR)
    data = {"year": YEAR, "sessions": {"total": 1}, "tokens": tokens, "cost": cost, "models": models}
    with _chromium() as browser:
        page = browser.new_page(viewport={"width": 393, "height": 851})
        page.set_content(render.render_html(data, {"billing": view}, lang=lang))
        rows = page.locator("#bill-rows .row:not(.hd)").evaluate_all(
            "rows => rows.map(row => Array.from(row.children, cell => cell.textContent))")
        assert rows == [
            ["A", "106.12B", "$1,818"], ["B", "27.39B", "$57,629"], ["C", "14.18B", "$43,366"],
            ["其余用量" if lang == "zh" else "Other usage", "24.28B", "$25,022"],
        ]
        assert page.locator("#bill-sum span").all_text_contents() == [
            view["total"]["label"] + " 171.97B", view["cost"]["subtotal_label"] + " $127,835"]
        assert page.locator("#bill-receipt").evaluate("el => el.scrollHeight <= el.clientHeight")


def test_receipt_separates_same_name_prices_and_counts_only_a_complete_tail() -> None:
    models = [
        {"id": "gpt-5.2-high", "name": "GPT-5.2", "tokens": 4_000_000, "usd": 7},
        {"id": "gpt-5.2-low", "name": "GPT-5.2", "tokens": 3_000_000, "usd": 5.25},
        {"id": "gpt-5", "name": "GPT-5", "tokens": 2_000_000, "usd": 2.50},
    ]
    with _chromium() as browser:
        page = browser.new_page()
        for tail, amount, unpriced, expected in [
            ([{"id": "D", "tokens": 1_000_000, "usd": 5}], 19.75, 0, ["1 other model", "1M", "$5.00"]),
            ([{"id": "D", "tokens": 1_000_000, "priced": False, "usd": None}], 14.75, 1_000_000,
             ["1 other model", "1M", "Unpriced"]),
            ([], 14.75, 1_000_000, ["Other usage", "1M", "Unpriced"]),
            ([], 14.75, 0, ["Other usage", "1M", "$0.00"]),
            ([{"id": "D", "tokens": 600_000, "usd": 5}, {"id": "E", "tokens": 400_000, "usd": 0.25}],
             20, 0, ["2 other models", "1M", "$5.25"]),
        ]:
            view = {"total": {"available": True, "value": 10_000_000},
                    "cost": {"available": True, "amount": amount, "has_priced_usage": True,
                             "unpriced_tokens": unpriced,
                             "priced_subtotal": amount, "by_model": models}}
            data = {"year": YEAR, "sessions": {"total": 1}, "models": models + tail}
            page.set_content(render.render_html(data, {"billing": view}, lang="en"))
            rows = page.locator("#bill-rows .row:not(.hd)")
            assert rows.nth(1).locator("span").all_text_contents() == ["GPT-5.2", "3M", "$5.25"]
            assert rows.last.locator("span").all_text_contents() == expected


def test_small_remainder_keeps_cents_when_top_three_are_large() -> None:
    models = [{"id": name, "tokens": tokens, "usd": usd} for name, tokens, usd in [
        ("A", 4_004_000_000, 1200.40), ("B", 3_004_000_000, 1122.40),
        ("C", 2_004_000_000, 1111.40), ("D", 1_004_000_000, 0.25),
    ]]
    view = {"total": {"available": True, "value": 10_016_000_000},
            "cost": {"available": True, "amount": 3434.45, "has_priced_usage": True}}
    data = {"year": YEAR, "sessions": {"total": 1}, "models": models}
    with _chromium() as browser:
        page = browser.new_page()
        page.set_content(render.render_html(data, {"billing": view}, lang="zh"))
        rows = page.locator("#bill-rows .row:not(.hd)")
        assert rows.locator("span:last-child").all_text_contents() == ["$1,200.40", "$1,122.40", "$1,111.40", "$0.25"]
        assert rows.locator("span:nth-child(2)").all_text_contents() == ["4.004B", "3.004B", "2.004B", "1.004B"]
        assert page.locator("#bill-sum b").all_text_contents() == ["10.016B", "$3,434.45"]


def test_sub_cent_priced_tail_model_shows_less_than_one_cent() -> None:
    models = [
        {"id": "A", "name": "A", "tokens": 4_000_000, "usd": 2.0, "priced": True},
        {"id": "B", "name": "B", "tokens": 3_000_000, "usd": 2.0, "priced": True},
        {"id": "C", "name": "C", "tokens": 2_000_000, "usd": 2.0, "priced": True},
        {"id": "D", "name": "D", "tokens": 1, "usd": 0.0001, "priced": True},
    ]
    by_model = [{"model": m["id"], "name": m["name"], "usd": m["usd"], "priced": True} for m in models]
    view = {"total": {"available": True, "value": 9_000_001},
            "cost": {"available": True, "amount": 6.0, "has_priced_usage": True,
                     "unpriced_tokens": 0, "priced_subtotal": 6.0, "by_model": by_model}}
    data = {"year": YEAR, "sessions": {"total": 1}, "models": models}
    with _chromium() as browser:
        page = browser.new_page(viewport={"width": 393, "height": 851})
        page.set_content(render.render_html(data, {"billing": view}, lang="en"))
        rows = page.locator("#bill-rows .row:not(.hd)").evaluate_all(
            "rows => rows.map(row => Array.from(row.children, cell => cell.textContent))")
        assert rows == [
            ["A", "4M", "$2.00"], ["B", "3M", "$2.00"], ["C", "2M", "$2.00"],
            ["1 other model", "1", "<$0.01"],
        ]


@pytest.mark.parametrize("usage,total,top_price,tail_price", [
    ([1_000] * 4, 0.00, "<$0.01", "<$0.01"),
    ([1_006_000] * 3 + [11_000], 3.03, "$1.01", "$0.01"),
    ([1_000_000] * 3 + [3_000, 2_000], 3.01, "$1.00", "$0.01"),
    ([1_006_000] * 3 + [1_375] * 8, 3.03, "$1.01", "$0.01"),
])
def test_receipt_rounds_measured_tail_once(monkeypatch, usage, total, top_price, tail_price):
    # 单价为每百万输入 Token 一美元，逐片计费后才由 billing 合计、舍入。
    names = [f"receipt-{i}" for i in range(len(usage))]
    book = PriceBook({"models": {name: {"input": 1} for name in names}})
    monkeypatch.setattr(PriceBook, "load", classmethod(lambda cls, *a, **kw: book))
    started = datetime(YEAR, 3, 4, 10, tzinfo=timezone.utc).timestamp()
    session = Session("claude", "claude", "receipt", "", started, started + 60, turns=len(usage))
    evidence = UsageEvidence(parser="claude", reported=billing.BILL_DIMS)
    for name, count in zip(names, usage):
        session.push_slice(Usage(input=count, evidence=evidence), model=name)
    data = census._aggregate([session], year=YEAR, zone=timezone.utc, tz_name=TZ, language="zh",
                             generated_at="2026-12-19T00:00:00+00:00", files=1, bytes_=0,
                             elapsed_ms=0, empty_note="empty")
    view = billing.present(data["tokens"], data["cost"], "zh", YEAR)
    assert view["cost"]["has_priced_usage"] is True
    assert view["cost"]["priced_subtotal"] == total
    if total == 0:
        assert view["cost"]["display"] == view["cost"]["known_subtotal_display"] == "<$0.01"
        assert "已计价小计 <$0.01" in view["accessible"]
        assert all(row["below_cent"] is True and row["usd_display"] == "<$0.01" for row in view["by_model"])
    assert view["cost"]["usage_tail"] == {"top": names[:3], "usd": 0.0 if tail_price == "<$0.01" else 0.01,
                                          "below_cent": tail_price == "<$0.01"}
    with _chromium() as browser:
        page = browser.new_page(viewport={"width": 393, "height": 851})
        page.set_content(render.render_html(data, {"billing": view}, lang="zh"))
        prices = page.locator("#bill-rows .row:not(.hd) span:last-child").all_text_contents()
        assert prices == [top_price] * 3 + [tail_price]
        if len(usage) > census.MODEL_TOP:
            assert page.locator("#bill-rows .row").last.locator("span").first.text_content() == "其余用量"
        assert page.locator("#bill-sum b").last.text_content() == (f"${total:.2f}" if total else "<$0.01")
        assert "未计价" not in page.locator("#bill-receipt").inner_text()


@pytest.mark.parametrize("count,expected", [(11_000, "$0.01"), (1_000, "<$0.01")])
def test_unknown_usage_does_not_displace_visible_top_three(monkeypatch, count, expected):
    names = ["model-a", "model-b", "model-c", "model-d"]
    book = PriceBook({"models": {name: {"input": 1} for name in names}})
    monkeypatch.setattr(PriceBook, "load", classmethod(lambda cls, *a, **kw: book))
    started = datetime(YEAR, 3, 4, 10, tzinfo=timezone.utc).timestamp()
    session = Session("claude", "claude", "unknown", "", started, started + 60)
    evidence = UsageEvidence(parser="claude", reported=billing.BILL_DIMS)
    for name, total in zip(["", *names], [2_000_000, 1_006_000, 1_006_000, 1_006_000, count]):
        session.push_slice(Usage(input=total, evidence=evidence), model=name)
    data = census._aggregate([session], year=YEAR, zone=timezone.utc, tz_name=TZ, language="zh",
                             generated_at="2026-12-19T00:00:00+00:00", files=1, bytes_=0,
                             elapsed_ms=0, empty_note="empty")
    assert [m["id"] for m in data["models"]] == names
    assert data["cost"]["unpriced_tokens"] == 2_000_000
    assert data["cost"]["usage_tail"] == {"top": names[:3], "usd": 0.01 if count == 11_000 else 0,
                                          "below_cent": count == 1_000}
    view = billing.present(data["tokens"], data["cost"], "zh", YEAR)
    with _chromium() as browser:
        page = browser.new_page()
        page.set_content(render.render_html(data, {"billing": view}, lang="zh"))
        rows = page.locator("#bill-rows .row:not(.hd)")
        assert rows.locator("span:last-child").all_text_contents() == ["$1.01"] * 3 + [expected]
        assert rows.last.locator("span").first.text_content() == "其余用量"


def test_unsplit_input_and_legacy_unpriced_rows_never_imply_subcent_spend(monkeypatch):
    book = PriceBook({"models": {"model-a": {"input": 1}}})
    monkeypatch.setattr(PriceBook, "load", classmethod(lambda cls, *a, **kw: book))
    session = Session("familiar", "familiar", "unsplit", "", 1, 2, model="model-a")
    session.push_slice(Usage(input=100, evidence=UsageEvidence(parser="familiar", raw_input=100)))
    data = census._aggregate([session], year=YEAR, zone=timezone.utc, tz_name=TZ, language="zh",
                             generated_at="2026-12-19T00:00:00+00:00", files=1, bytes_=0,
                             elapsed_ms=0, empty_note="empty")
    assert data["models"][0]["priced"] is True and data["models"][0]["usd"] == 0
    assert data["cost"]["priced_tokens"] == 0 and data["cost"]["by_model"] == []
    legacy = {"status": "unpriced", "usd": 0, "unpriced_tokens": 100,
              "by_model": [{"model": "model-a", "priced": False, "tokens": 100, "usd": 0}]}
    with _chromium() as browser:
        page = browser.new_page()
        for cost in (data["cost"], legacy):
            view = billing.present(data["tokens"], cost, "zh", YEAR)
            assert view["cost"]["has_priced_usage"] is False and view["cost"]["known_subtotal"] is None
            assert "$0.00" not in view["accessible"] and "<$0.01" not in view["accessible"]
            page.set_content(render.render_html({**data, "cost": cost}, {"billing": view}, lang="zh"))
            assert page.locator("#bill-rows .row:not(.hd) span:last-child").all_text_contents() == ["未计价"]
            assert "$" not in page.locator("#bill-sum").inner_text()


def test_legacy_unpriced_row_overrides_missing_cost_status():
    tokens = {"total": 100}
    cost = {"usd": 0, "by_model": [{"model": "a", "priced": False, "tokens": 100, "usd": 0}]}
    assert not billing.bill_flags(tokens, cost)["cost"]
    view = billing.present(tokens, cost, "en", YEAR)["cost"]
    assert not view["priced"] and not view["has_priced_usage"] and not view["available"]
    assert view["status"] == "unpriced" and view["amount"] is None and view["display"] != "$0.00"
    assert view["by_model"][0]["usd_display"] == "Unpriced"


def test_malformed_usage_tail_keeps_all_six_pages_and_legacy_row_prices():
    models = [{"id": name, "tokens": n, "usd": 1} for name, n in zip("ABCD", (4, 3, 2, 1))]
    data = {"year": YEAR, "sessions": {"total": 1}, "models": models}
    view = {"total": {"available": True, "value": 10},
            "cost": {"available": True, "amount": 4, "has_priced_usage": True, "by_model": models}}
    top = ["A", "B", "C"]
    with _chromium() as browser:
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(error))
        for tail in ({}, {"top": None}, {"top": "ABC"}, {"top": top}, {"top": top, "usd": "9", "below_cent": False},
                     {"top": top, "usd": 9, "below_cent": "false"}, {"top": top, "usd": -1, "below_cent": False}):
            view["cost"]["usage_tail"] = tail
            page.set_content(render.render_html(data, {"billing": view}, lang="en"))
            assert not errors
            assert page.locator("#bill-rows .row").last.locator("span").last.text_content() == "$1.00"
            for element in ("p1-amount", "p2-title", "p3-eyebrow", "p4-title", "p5-title", "p6-title"):
                assert page.locator("#" + element).text_content().strip(), (tail, element)


def test_receipt_tail_follows_census_session_tiebreak(monkeypatch):
    rates = {"model-a": 1, "model-b": 1, "model-c": 1, "model-d": 2}
    book = PriceBook({"models": {name: {"input": rate} for name, rate in rates.items()}})
    monkeypatch.setattr(PriceBook, "load", classmethod(lambda cls, *a, **kw: book))
    started = datetime(YEAR, 3, 4, 10, tzinfo=timezone.utc).timestamp()
    evidence = UsageEvidence(parser="claude", reported=billing.BILL_DIMS)
    measured = Session("claude", "claude", "measured", "", started, started + 60)
    for name, count in zip(rates, [3_000_000, 2_000_000, 1_000_000, 1_000_000]):
        measured.push_slice(Usage(input=count, evidence=evidence), model=name)
    zero = Session("claude", "claude", "zero", "", started, started + 60, model="model-d")
    zero.push_slice(Usage(evidence=evidence), model="model-d")
    data = census._aggregate([measured, zero], year=YEAR, zone=timezone.utc, tz_name=TZ, language="zh",
                             generated_at="2026-12-19T00:00:00+00:00", files=2, bytes_=0,
                             elapsed_ms=0, empty_note="empty")
    assert [row["id"] for row in data["models"]] == ["model-a", "model-b", "model-d", "model-c"]
    assert data["cost"]["usage_tail"] == {"top": ["model-a", "model-b", "model-d"], "usd": 1.0, "below_cent": False}


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_partial_cost_with_complete_usage_never_claims_all_models(lang):
    data = {"year": YEAR, "sessions": {"total": 1}, "tokens": {"total": 100},
            "models": [{"id": "A", "tokens": 60, "usd": 1.25},
                       {"id": "B", "tokens": 25, "usd": None}, {"id": "C", "tokens": 15}]}
    view = {"total": {"available": True, "value": 100}}
    with _chromium() as browser:
        page = browser.new_page()
        for flags in ({"priced": False, "status": "partial"}, {"priced": False}, {"status": "partial"}):
            view["cost"] = {"available": True, "amount": 1.25, "has_priced_usage": True, **flags}
            page.set_content(render.render_html(data, {"billing": view}, lang=lang))
            assert page.locator("#bill-receipt").get_attribute("data-billing-state") == "partial"
            sums = page.locator("#bill-sum").inner_text()
            assert ("全部模型合计" if lang == "zh" else "All models") not in sums
            assert ("已计价小计" if lang == "zh" else "Estimated cost") in sums and "$1.25" in sums
            cells = page.locator("#bill-rows .row:not(.hd) span:last-child").all_text_contents()
            assert cells == ["$1.25"] + ["未计价" if lang == "zh" else "Unpriced"] * 2


def test_receipt_never_promotes_raw_totals_to_complete_amounts() -> None:
    data = {"year": 2026, "sessions": {"total": 3}, "tokens": {"total": 777}, "cost": {"usd": 888}}
    with _chromium() as browser:
        for story in ({}, {"billing": {"total": {"available": False, "value": 777},
                                      "cost": {"available": False, "amount": 888}}}):
            page = browser.new_page()
            page.set_content(render.render_html(data, story, lang="zh"))
            page.wait_for_selector("#p1-amount", state="attached")
            text = " ".join(page.locator(".slide").all_inner_texts())
            assert "777" not in text and "$888" not in text and "$0" not in text
            page.close()


def test_partial_bill_is_explicitly_marked_in_real_render(tmp_path, monkeypatch) -> None:
    home = tmp_path / "partial-render"
    _isolate(monkeypatch, tmp_path, home)
    raw = {"input_tokens": 5, "cache_read_input_tokens": 0, "output_tokens": 3}
    _write_jsonl(home, "partial", [_claude_row(session="partial", cwd="/Users/desk/Project",
                                                usage=raw, model="claude-sonnet-4-5")])
    data = _scan(home)
    story = narrative.build(data, lang="zh")
    html = render.render_html(data, story, lang="zh")
    with _chromium() as browser:
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.set_content(html)
        page.wait_for_function("() => document.querySelector('#p1-amount').textContent.length > 0")
        got = page.evaluate("""() => ({
            receipt: (document.getElementById('bill-receipt') || {}).innerText || ''
        })""")
    receipt = got["receipt"]
    assert "缓存写入" not in receipt and "$0.00" not in receipt and "全部模型合计" not in receipt
    assert "<$0.01" in receipt
    assert "—" not in receipt
    assert "部分分项未上报" not in receipt
    for visible in (receipt, story["billing"]["accessible"]):
        assert story["billing"]["total"]["label"] in visible and "8" in visible
    for phrase in ("部分分项未上报", "用量账单未完整上报", "金额不当作完整账单", "有未计价模型", "正文估算不计入"):
        assert phrase not in receipt and phrase not in story["billing"]["accessible"]
        assert phrase not in story["billing"]["note"]


@pytest.mark.parametrize("lang", ["zh", "en"])
@pytest.mark.parametrize("case", ["mixed_partial", "all_unpriced", "complete"])
def test_billing_accessible_notes_are_deduplicated_by_sentence(lang: str, case: str) -> None:
    started = datetime(YEAR, 3, 4, 10, tzinfo=timezone.utc).timestamp()
    evidence = UsageEvidence(parser="fixture", reported=("input", "cached_input", "cache_write", "output"))
    partial_evidence = UsageEvidence(parser="fixture", reported=("input", "cached_input", "output"))

    def session(session_id: str, model: str, usage: Usage | None = None) -> Session:
        item = Session(
            source="claude", agent="claude", session_id=session_id, path=f"/tmp/{session_id}.jsonl",
            started_at=started, ended_at=started + 60, cwd="/Users/desk/Project", model=model, turns=1,
        )
        if usage is not None:
            item.push_slice(usage, model=model)
        return item

    known = session("known", "claude-sonnet-4-5",
                    Usage(input=100_000, cached_input=0, cache_write=0, output=10_000, evidence=evidence))
    partial = session("partial", "claude-sonnet-4-5",
                      Usage(input=5, cached_input=0, output=3, evidence=partial_evidence))
    unpriced = session("unpriced", "mystery-model-9000",
                       Usage(input=5_000, cached_input=0, cache_write=0, output=1_000, evidence=evidence))
    sessions = [known, partial, unpriced] if case == "mixed_partial" else (
        [unpriced] if case == "all_unpriced" else [known])
    data = census._aggregate(
        sessions, year=YEAR, zone=timezone.utc, tz_name="UTC", language=lang,
        generated_at="2026-12-19T00:00:00+00:00", files=len(sessions), bytes_=0,
        elapsed_ms=0, empty_note="empty",
    )
    story = narrative.build(data, lang=lang)
    view = story["billing"]
    html = render.render_html(data, story, lang=lang)
    with _chromium() as browser:
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.set_content(html)
        page.wait_for_function("() => document.querySelector('#p1-amount').textContent.length > 0")
        got = page.evaluate("""() => ({
            receipt: (document.getElementById('bill-receipt') || {}).innerText || '',
            state: document.getElementById('bill-receipt').dataset.billingState,
            aria: document.getElementById('p1').getAttribute('aria-label') || ''
        })""")

    found = re.search(r'<script id="pam-wrapped-data" type="application/json">(.*?)</script>', html, re.S)
    assert found is not None
    payload = json.loads(found.group(1))
    assert payload["narrative"]["billing"]["accessible"] == view["accessible"]
    normalized_desc = " ".join(got["receipt"].split())
    normalized_access = " ".join(view["accessible"].split())
    desc = normalized_access
    assert normalized_desc and got["aria"]
    for bad in ("。）。", ".)."):
        assert bad not in desc
    assert view["price_snapshot"] and view["price_snapshot"] in desc
    assert not re.search(r"[。.][。.]", desc)

    banned_notes = (
        "部分分项未上报；只显示已知小计，精确总计与比例暂不计算。",
        "用量账单未完整上报，金额不当作完整账单。",
        "有未计价模型：已保留其 Token，不给默认价格，金额仅为有价小计。",
        "正文估算不计入 Token 消耗量或已计价小计。",
        "Some components were not reported; only the known subtotal is shown and exact totals/ratios are withheld.",
        "Usage is incomplete, so the amount is not a complete bill.",
        "Some models are unpriced: their tokens are kept, no default price is applied, and the amount covers priced usage only.",
        "Text estimates are excluded from measured usage and priced subtotals.",
    )
    for note in banned_notes:
        assert note not in desc
        assert note not in got["receipt"]
    assert view["note"] == "" and view["cost"]["note"] == ""
    assert view["receipt"]["note"] == ""
    assert "$0.00" not in got["receipt"]
    if case != "complete":
        assert got["state"] == "unpriced"
        assert ("全部模型合计" if lang == "zh" else "All models") not in got["receipt"]
        assert ("未计价" if lang == "zh" else "Unpriced") in got["receipt"]
    else:
        assert got["state"] == "complete"
        assert ("全部模型合计" if lang == "zh" else "All models") in got["receipt"]
    if case == "mixed_partial":
        assert "$0.45" in desc and "$0.45" in got["receipt"]
        assert ("已计价小计" if lang == "zh" else "Estimated cost") in desc
    elif case == "all_unpriced":
        assert "$" not in desc
        assert "—" not in got["receipt"]
        assert ("已计价小计" if lang == "zh" else "Estimated cost") not in desc
    else:
        assert "$0.45" in desc and "$0.45" in got["receipt"]
        assert view["cost"]["available"] is True and view["cost"]["priced"] is True


# ---------------------------------------------------------------- D04 partial billing narrative copy


def _partial_known_bill_scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str) -> dict:
    """Real scan fixture: output is reported, cache write is missing, exact total/ratios unavailable."""
    home = tmp_path / f"d04-partial-{lang}"
    _isolate(monkeypatch, tmp_path, home)
    raw = {"input_tokens": 120_000, "cache_read_input_tokens": 240_000, "output_tokens": 45_000}
    _write_jsonl(home, "d04-partial", [_claude_row(session="d04-partial", cwd="/Users/desk/Project",
                                                    usage=raw, model="claude-sonnet-4-5")])
    return _scan(home, language=lang)


def _d04_wrong_output_line(lang: str) -> str:
    if lang == "zh":
        return "输出侧数据也未上报，无法计算真正写出的比例"
    return "Output data was not reported, so the written-output ratio cannot be calculated"


def _d04_wrong_ledger_line(lang: str, sessions_total: int) -> str:
    count = f"{sessions_total:,}"
    if lang == "zh":
        return f"账面上没有留下数字，全年 {count} 个对话。"
    return f"No figure remains on the ledger; {count} sessions in all."


def _d04_neutral_partial_line(lang: str, sessions_total: int) -> str:
    count = f"{sessions_total:,}"
    if lang == "zh":
        return f"全年共 {count} 个对话。"
    return f"You had {count} {'session' if sessions_total == 1 else 'sessions'} this year."


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_partial_bill_slices_omit_exact_total_and_output_line_matches_reported_state(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str) -> None:
    data = _partial_known_bill_scan(tmp_path, monkeypatch, lang)
    story = narrative.build(data, lang=lang)
    view = story["billing"]
    rows = {row["id"]: row for row in view["rows"]}
    assert view["total"]["available"] is False and view["ratios"] is None
    assert rows["output"]["reported"] is True and rows["output"]["value"] is not None

    cut = narrative.slices(data)
    # Exact total is unknown: omit it rather than handing the model a fabricated zero.
    assert "tokens_total" not in cut["totals"] and "tokens_human" not in cut["totals"]
    assert cut["contrast"]["output_ratio_pct"] == ""
    # Incomplete bill: only status / missing explanations reach the model, never exact subtotals.
    assert cut["contrast"]["billing_status"] == view["status"]
    assert f"{rows['cache_write']['label']}: {rows['cache_write']['status_text']}" in cut["contrast"]["billing_rows"]
    assert f"{rows['total']['label']}: {rows['total']['status_text']}" in cut["contrast"]["billing_rows"]
    assert all(not re.search(r"\d", entry) for entry in cut["contrast"]["billing_rows"])
    for key in ("input", "cached_input", "cache_write", "output", "total"):
        if rows[key]["display"] not in ("", "—"):
            assert rows[key]["display"] not in json.dumps(cut["contrast"], ensure_ascii=False)
    assert cut["contrast"]["billing_note"] == view["note"] == ""

    line = story["p1"]["output_line"]
    assert "%" not in line
    assert line == ""
    prompt = narrative.prompt(data, lang=lang)
    assert "真正写出来的比例（`output_ratio_pct`）" not in prompt
    assert ("不要补 0" if lang == "zh" else "substitute 0") in prompt
    assert view["note"] == ""


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_partial_bill_build_and_scrub_replace_false_unreported_and_empty_ledger_claims(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str) -> None:
    data = _partial_known_bill_scan(tmp_path, monkeypatch, lang)
    sessions_total = data["sessions"]["total"]
    clean = narrative.build(data, lang=lang)
    wrong_output = _d04_wrong_output_line(lang)
    wrong_ledger = _d04_wrong_ledger_line(lang, sessions_total)
    neutral = _d04_neutral_partial_line(lang, sessions_total)

    payload = {
        "p1": {"output_line": wrong_output},
        "insights": [{"text": wrong_ledger, "evidence": ["sessions.total"]}],
    }
    built = narrative.build(
        data, lang=lang,
        call=lambda *_args, **_kwargs: json.dumps(payload, ensure_ascii=False),
    )
    assert built["p1"]["output_line"] == clean["p1"]["output_line"]
    assert "p1.output_line" in built["dropped"]
    built_text = "\n".join(narrative.public_texts(built).values())
    assert wrong_output not in built_text and wrong_ledger not in built_text
    assert neutral in built_text
    assert any("sessions.total" in row["evidence"] for row in built["p5"]["insights"])

    dirty = copy.deepcopy(clean)
    dirty["p1"]["output_line"] = wrong_output
    dirty["p5"]["insights"] = [{"text": wrong_ledger, "evidence": ["sessions.total"]}]
    checked = narrative.scrub(dirty, data, anchor_numbers=True)
    out = checked["narrative"]
    assert out["p1"]["output_line"] == clean["p1"]["output_line"]
    assert "p1.output_line" in checked["dropped"]
    assert "p5.insights[0]" in checked["dropped"]
    checked_text = "\n".join(narrative.public_texts(out).values())
    assert wrong_output not in checked_text and wrong_ledger not in checked_text
    assert neutral in checked_text
    assert any("sessions.total" in row["evidence"] for row in out["p5"]["insights"])


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_output_line_reports_missing_only_when_output_is_actually_unreported(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str) -> None:
    home = tmp_path / f"d04-missing-{lang}"
    _isolate(monkeypatch, tmp_path, home)
    row = _claude_row(session="d04-missing", cwd="/Users/desk/Project",
                      usage={"input_tokens": 0}, model="claude-sonnet-4-5")
    row["message"].pop("usage")
    _write_jsonl(home, "d04-missing", [row])
    data = _scan(home, language=lang)
    story = narrative.build(data, lang=lang)
    output_row = {r["id"]: r for r in story["billing"]["rows"]}["output"]
    assert output_row["reported"] is False and output_row["status"] == "missing"
    line = story["p1"]["output_line"]
    assert "%" not in line
    assert line == ""


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_complete_bill_output_line_keeps_calculated_ratio(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str) -> None:
    data = _scan(_g2_home(tmp_path, monkeypatch), language=lang)
    story = narrative.build(data, lang=lang)
    view = story["billing"]
    assert view["total"]["available"] is True and view["ratios"]
    expected_share = narrative.pct(view["ratios"]["output_ratio"])
    assert view["ratios"]["output_ratio"] > 0
    line = story["p1"]["output_line"]
    assert expected_share in line
    assert "账单不完整" not in line and "incomplete" not in line.lower()
    cut = narrative.slices(data)
    assert cut["totals"]["tokens_total"] == view["total"]["value"]
    assert cut["contrast"]["output_ratio_pct"] == expected_share


# ---------------------------------------------------------------- D04 follow-up: p1.output_line cannot borrow model share


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_partial_output_line_is_overwritten_even_when_wrong_ratio_equals_model_share(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str) -> None:
    data = _partial_known_bill_scan(tmp_path, monkeypatch, lang)
    clean = narrative.build(data, lang=lang)
    wrong_share = narrative.pct(data["models"][0]["share"])
    assert clean["billing"]["ratios"] is None
    wrong_lines = ([f"输出占比为{wrong_share}。"] if lang == "zh" else
                   [f"Output accounted for {wrong_share}.",
                    "No output figures were provided."])
    for wrong in wrong_lines:
        payload = {"p1": {"output_line": wrong}}
        built = narrative.build(
            data, lang=lang,
            call=lambda *_args, _payload=payload, **_kwargs: json.dumps(_payload, ensure_ascii=False),
        )
        assert built["p1"]["output_line"] == clean["p1"]["output_line"]
        assert "p1.output_line" in built["dropped"]
        assert wrong not in "\n".join(narrative.public_texts(built).values())

        dirty = copy.deepcopy(clean)
        dirty["p1"]["output_line"] = wrong
        checked = narrative.scrub(dirty, data, anchor_numbers=True)
        assert checked["narrative"]["p1"]["output_line"] == clean["p1"]["output_line"]
        assert "p1.output_line" in checked["dropped"]
        assert wrong not in "\n".join(narrative.public_texts(checked["narrative"]).values())


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_complete_bill_output_line_only_accepts_billing_output_ratio_not_model_share(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str) -> None:
    data = _scan(_g2_home(tmp_path, monkeypatch), language=lang)
    clean = narrative.build(data, lang=lang)
    expected_share = narrative.pct(clean["billing"]["ratios"]["output_ratio"])
    wrong_share = narrative.pct(data["models"][0]["share"])
    assert wrong_share != expected_share
    wrong = (f"输出占比为{wrong_share}。" if lang == "zh" else f"Output accounted for {wrong_share}.")
    right = (f"输出占比为{expected_share}。" if lang == "zh" else f"Output accounted for {expected_share}.")

    payload = {"p1": {"output_line": wrong}}
    built = narrative.build(
        data, lang=lang,
        call=lambda *_args, **_kwargs: json.dumps(payload, ensure_ascii=False),
    )
    assert built["p1"]["output_line"] == clean["p1"]["output_line"]
    assert expected_share in built["p1"]["output_line"] and wrong not in built["p1"]["output_line"]
    assert "p1.output_line" in built["dropped"]

    dirty = copy.deepcopy(clean)
    dirty["p1"]["output_line"] = wrong
    checked = narrative.scrub(dirty, data, anchor_numbers=True)
    assert checked["narrative"]["p1"]["output_line"] == clean["p1"]["output_line"]
    assert "p1.output_line" in checked["dropped"]

    good = copy.deepcopy(clean)
    good["p1"]["output_line"] = right
    kept = narrative.scrub(good, data, anchor_numbers=True)
    assert kept["narrative"]["p1"]["output_line"] == right
    assert "p1.output_line" not in kept["dropped"]
