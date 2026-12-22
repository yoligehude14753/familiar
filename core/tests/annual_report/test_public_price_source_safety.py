"""公开报告 / 内嵌 JSON / RPC 的价目来源元数据白名单回归。"""
from __future__ import annotations

import copy
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from pam.annual_report import billing, render, rpc
from pam.annual_report.pricing import PriceBook
from pam.annual_report.types import Session, Usage, UsageEvidence

SAFE_PRICE_SOURCE_KEYS = {"currency", "as_of"}
SAFE_PRICE_SOURCE = {"currency": "USD", "as_of": "2026-12-16"}
SENSITIVE_SENTINELS = (
    "cockpit",
    "cc-switch",
    "codex_local_access_routing_pricing.rs",
    ".rs",
    "model_pricing",
    "163 行",
)
DATA_BLOCK_RE = re.compile(
    r'<script\b[^>]*\bid="' + re.escape(render.DATA_ID) + r'"[^>]*>(?P<body>.*?)</script>',
    re.S,
)


def _assert_no_sensitive(text: str) -> None:
    for sentinel in SENSITIVE_SENTINELS:
        assert sentinel not in text, f"公开产物泄露内部价目来源哨兵：{sentinel}"


def _dirty_price_source(book: PriceBook) -> dict:
    """模拟旧缓存里的完整内部来源元数据；只有 currency / as_of 允许公开。"""
    return {
        "schema": book.schema,
        "currency": book.currency,
        "as_of": book.as_of,
        "source": book.source,
        "override": False,
        "has_default": False,
        "path": "/Users/private/.cc-switch/cc-switch.db",
        "table": "model_pricing",
        "rows": 163,
        "note": "cockpit codex_local_access_routing_pricing.rs · 163 行",
    }


def _session_bill() -> tuple[dict, dict]:
    started = datetime(2026, 3, 4, 10, tzinfo=timezone.utc).timestamp()
    session = Session(
        source="claude",
        agent="claude",
        session_id="public-price-source",
        path="/tmp/public-price-source.jsonl",
        started_at=started,
        ended_at=started + 60,
        cwd="/Users/desk/Project",
        model="claude-sonnet-4-5",
        turns=1,
    )
    evidence = UsageEvidence(
        parser="fixture",
        reported=("input", "cached_input", "cache_write", "output"),
    )
    session.push_slice(
        Usage(
            input=100_000,
            cached_input=50_000,
            cache_write=10_000,
            output=20_000,
            evidence=evidence,
        ),
        model="claude-sonnet-4-5",
    )
    return billing.build_billing([session], PriceBook.load(with_override=False))


def _dirty_census_and_narrative(tokens: dict, cost: dict, view: dict) -> tuple[dict, dict]:
    book = PriceBook.load(with_override=False)
    dirty_source = _dirty_price_source(book)
    dirty_cost = copy.deepcopy(cost)
    dirty_cost["price_source"] = copy.deepcopy(dirty_source)
    dirty_cost["by_model"][0]["price_source"] = copy.deepcopy(dirty_source)
    census = {
        "schema": "pam.annual_report.census/3",
        "year": 2026,
        "timezone": "Asia/Shanghai",
        "language": "zh",
        "empty": False,
        "tokens": copy.deepcopy(tokens),
        "cost": dirty_cost,
        "sessions": {"human": 1, "spawned": 0, "total": 1},
        "agents": [],
        "models": [],
        "projects": {"count": 1, "top": []},
        "activity": {},
    }
    dirty_view = copy.deepcopy(view)
    dirty_view["price_source"] = copy.deepcopy(dirty_source)
    dirty_view["cost"]["price_source"] = copy.deepcopy(dirty_source)
    dirty_view["cost"]["by_model"][0]["price_source"] = copy.deepcopy(dirty_source)
    dirty_view["legacy_meta"] = {"price_source": copy.deepcopy(dirty_source)}
    narrative = {"engine": "offline", "headline": "年度账单", "billing": dirty_view}
    return census, narrative


def test_price_book_snapshot_whitelists_metadata_and_keeps_internal_source() -> None:
    book = PriceBook.load(with_override=False)
    assert "cockpit" in book.source and "cc-switch" in book.source
    assert book.schema == "pam.annual_report.price_book/1"
    assert book.override_path is None
    assert book.default is None

    snapshot = book.snapshot()
    assert snapshot == SAFE_PRICE_SOURCE
    assert set(snapshot) == SAFE_PRICE_SOURCE_KEYS
    assert snapshot["as_of"] == book.as_of
    for internal_key in ("schema", "override", "has_default", "source"):
        assert internal_key not in snapshot
    _assert_no_sensitive(json.dumps(snapshot, ensure_ascii=False))

    default = {"input": 1.0, "cached_input": 0.1, "cache_write": 1.25, "output": 2.0}
    overridden = PriceBook(
        {
            "schema": book.schema,
            "currency": "USD",
            "as_of": "2026-12-16",
            "source": book.source,
            "default": default,
            "db_path": "/Users/private/.cc-switch/cc-switch.db",
            "models": {},
        },
        override_path=Path("/tmp/annual_price_book.json"),
    )
    assert overridden.override_path == Path("/tmp/annual_price_book.json")
    assert overridden.default is not None
    assert overridden.schema == book.schema
    assert overridden.source == book.source
    assert overridden.snapshot() == SAFE_PRICE_SOURCE
    assert set(overridden.snapshot()) == SAFE_PRICE_SOURCE_KEYS
    assert "db_path" not in overridden.snapshot()
    _assert_no_sensitive(json.dumps(overridden.snapshot(), ensure_ascii=False))


def test_public_price_source_projects_only_currency_and_as_of() -> None:
    dirty = _dirty_price_source(PriceBook.load(with_override=False))
    projected = billing.public_price_source(dirty)
    assert projected == SAFE_PRICE_SOURCE
    assert set(projected) <= SAFE_PRICE_SOURCE_KEYS
    assert billing.public_price_source(None) == {}
    assert billing.public_price_source("not-a-mapping") == {}
    assert billing.public_price_source(
        {"currency": {"nested": "secret"}, "as_of": ["2026-12-16"]}
    ) == {}


def test_billing_present_scrubs_dirty_price_source_and_preserves_amounts() -> None:
    tokens, cost = _session_bill()
    clean = billing.present(tokens, cost, lang="zh", year=2026)
    assert cost["price_source"] == SAFE_PRICE_SOURCE
    assert set(cost["price_source"]) == SAFE_PRICE_SOURCE_KEYS
    assert clean["cost"]["price_source"] == SAFE_PRICE_SOURCE
    dirty_cost = copy.deepcopy(cost)
    dirty_source = _dirty_price_source(PriceBook.load(with_override=False))
    dirty_cost["price_source"] = copy.deepcopy(dirty_source)
    dirty_cost["by_model"][0]["price_source"] = copy.deepcopy(dirty_source)

    dirty = billing.present(tokens, dirty_cost, lang="zh", year=2026)
    assert dirty["cost"]["price_source"] == SAFE_PRICE_SOURCE
    assert dirty["cost"]["by_model"][0]["price_source"] == SAFE_PRICE_SOURCE
    assert dirty["cost"]["amount"] == clean["cost"]["amount"]
    assert dirty["cost"]["cache_savings"]["value"] == clean["cost"]["cache_savings"]["value"]
    assert dirty["cost"]["raw_cost"]["value"] == clean["cost"]["raw_cost"]["value"]
    assert dirty["ratios"] == clean["ratios"]
    assert dirty["price_snapshot"] == clean["price_snapshot"]
    assert dirty["cost"]["price_snapshot"] == clean["cost"]["price_snapshot"]
    assert "2026-12-16" in dirty["price_snapshot"]
    _assert_no_sensitive(json.dumps(dirty, ensure_ascii=False))
    assert dirty_cost["price_source"] == dirty_source


def test_real_render_html_scrubs_all_price_source_mappings_and_keeps_amounts() -> None:
    tokens, cost = _session_bill()
    view = billing.present(tokens, cost, lang="zh", year=2026)
    census, narrative = _dirty_census_and_narrative(tokens, cost, view)

    html = render.render_html(census, narrative, lang="zh")
    found = DATA_BLOCK_RE.search(html)
    assert found is not None
    block = found.group("body")
    payload = json.loads(block)

    _assert_no_sensitive(block)
    assert payload["census"]["cost"]["price_source"] == SAFE_PRICE_SOURCE
    assert payload["census"]["cost"]["by_model"][0]["price_source"] == SAFE_PRICE_SOURCE
    assert payload["narrative"]["billing"]["price_source"] == SAFE_PRICE_SOURCE
    assert payload["narrative"]["billing"]["cost"]["price_source"] == SAFE_PRICE_SOURCE
    assert (
        payload["narrative"]["billing"]["cost"]["by_model"][0]["price_source"]
        == SAFE_PRICE_SOURCE
    )
    assert (
        payload["narrative"]["billing"]["legacy_meta"]["price_source"]
        == SAFE_PRICE_SOURCE
    )
    assert payload["census"]["cost"]["usd"] == cost["usd"]
    assert payload["census"]["cost"]["cache_savings_usd"] == cost["cache_savings_usd"]
    assert payload["census"]["cost"]["raw_cost_usd"] == cost["raw_cost_usd"]
    assert payload["census"]["tokens"] == tokens
    assert payload["narrative"]["billing"]["cost"]["amount"] == view["cost"]["amount"]
    assert payload["narrative"]["billing"]["cost"]["cache_savings"] == view["cost"]["cache_savings"]
    assert payload["narrative"]["billing"]["cost"]["raw_cost"] == view["cost"]["raw_cost"]
    assert payload["narrative"]["billing"]["ratios"] == view["ratios"]
    assert payload["narrative"]["billing"]["price_snapshot"] == view["price_snapshot"]
    assert payload["narrative"]["billing"]["cost"]["price_snapshot"] == view["cost"]["price_snapshot"]
    assert payload["narrative"]["billing"]["cost"]["price_source"]["as_of"] == "2026-12-16"


def test_rpc_billing_summary_and_payload_scrub_dirty_persisted_view() -> None:
    tokens, cost = _session_bill()
    view = billing.present(tokens, cost, lang="zh", year=2026)
    census, narrative = _dirty_census_and_narrative(tokens, cost, view)
    dirty_view = narrative["billing"]

    summary = rpc._billing_summary(census, narrative, "zh")
    assert summary is not dirty_view
    assert summary["price_source"] == SAFE_PRICE_SOURCE
    assert summary["cost"]["price_source"] == SAFE_PRICE_SOURCE
    assert summary["cost"]["by_model"][0]["price_source"] == SAFE_PRICE_SOURCE
    assert summary["legacy_meta"]["price_source"] == SAFE_PRICE_SOURCE
    assert summary["cost"]["amount"] == view["cost"]["amount"]
    assert summary["cost"]["cache_savings"] == view["cost"]["cache_savings"]
    assert summary["cost"]["raw_cost"] == view["cost"]["raw_cost"]
    assert summary["ratios"] == view["ratios"]
    assert summary["price_snapshot"] == view["price_snapshot"]
    assert summary["cost"]["price_snapshot"] == view["cost"]["price_snapshot"]
    _assert_no_sensitive(json.dumps(summary, ensure_ascii=False))

    payload = rpc._payload(
        art={},
        census=census,
        narrative=narrative,
        angles={},
        themes={},
        labels=[],
        audit={"checked": 0, "leaks": []},
        llm="offline",
        timings={"semantics_ms": 0, "themes_ms": 0, "angles_ms": 0},
        title="年度账单",
        generated_at="",
        lang="zh",
    )
    assert payload["billing"] == summary
    assert payload["tokens_total"] == view["total"]["value"]
    assert payload["cost_usd"] == view["cost"]["amount"]
    assert payload["billing"]["cost"]["price_source"] == SAFE_PRICE_SOURCE
    assert payload["billing"]["price_snapshot"] == view["price_snapshot"]
    _assert_no_sensitive(json.dumps(payload, ensure_ascii=False))

    # 清洗的是公开出口的副本，不回写 / 不修改旧落盘视图本身。
    assert dirty_view["cost"]["price_source"]["source"] == PriceBook.load(with_override=False).source


def test_rpc_latest_scrubs_dirty_persisted_billing_without_rewriting_state(tmp_path: Path) -> None:
    tokens, cost = _session_bill()
    view = billing.present(tokens, cost, lang="zh", year=2026)
    census, narrative = _dirty_census_and_narrative(tokens, cost, view)
    app = SimpleNamespace(
        cfg=SimpleNamespace(data_dir=tmp_path / "data", language="zh"),
        db=None,
        artifacts=None,
    )
    rpc.save_state(
        app,
        {
            "year": 2026,
            "language": "zh",
            "census": census,
            "narrative": narrative,
            "artifact": {"artifact_id": "art_1", "title": "2026 年终总结"},
            "meta": {"llm": "offline", "audit": {"checked": 0, "leaks": 0}},
        },
    )
    state_file = rpc.state_path(app)
    before = state_file.read_bytes()

    latest = rpc.latest(app)
    assert latest["ok"] is True
    assert state_file.read_bytes() == before
    assert latest["billing"]["price_source"] == SAFE_PRICE_SOURCE
    assert latest["billing"]["cost"]["price_source"] == SAFE_PRICE_SOURCE
    assert latest["billing"]["cost"]["by_model"][0]["price_source"] == SAFE_PRICE_SOURCE
    assert latest["billing"]["cost"]["amount"] == view["cost"]["amount"]
    assert latest["billing"]["ratios"] == view["ratios"]
    assert latest["billing"]["price_snapshot"] == view["price_snapshot"]
    assert latest["billing"]["cost"]["price_snapshot"] == view["cost"]["price_snapshot"]
    _assert_no_sensitive(json.dumps(latest, ensure_ascii=False))
