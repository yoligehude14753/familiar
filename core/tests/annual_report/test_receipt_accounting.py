import json

import pytest

from pam.agent_ingest.sources import BY_ID
from pam.annual_report import billing, census
from pam.annual_report.parsers import iter_files, parse_file
from pam.annual_report.pricing import PriceBook, normalize_model
from pam.annual_report.types import Session, Usage, UsageEvidence, usage_of


STAMP = 1781517600000
MODEL = "claude-opus-5-5-high"


def write(path, *rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    return path


def collect(root, files, blocked=()):
    rows = census._collect(files, year=2026, tz_name="UTC", workers=1, progress=None,
                           cache=str(root / "cache.sqlite"), blocked=blocked)
    return [row for row in rows if not row.privacy_blocked]


def receipt(source, mid, stamp=STAMP, amount=10, model=MODEL):
    if source == "dsh":
        return {"type": "assistant/message", "time": stamp, "data": {
            "message": {"id": mid, "model": model, "role": "assistant"},
            "usage": {"inputTokens": amount, "outputTokens": 2, "totalTokens": amount + 2}}}
    return {"type": "assistant", "timestamp": stamp, "message": {
        "id": mid, "model": model, "role": "assistant", "usage": {"input_tokens": amount, "output_tokens": 2}}}


@pytest.mark.parametrize("source", ["claude", "dsh"])
def test_replayed_prefix_and_distinct_calls(tmp_path, source):
    shared = receipt(source, "shared")
    logs = [[shared], [shared], [shared, receipt(source, "fork")],
            [receipt(source, "shared", stamp=STAMP + 1000)], [receipt(source, "shared", amount=11)],
            [receipt(source, "shared", model="other")]]
    files = [(BY_ID[source], write(tmp_path / str(index) / "session.v5.jsonl", *rows))
             for index, rows in enumerate(logs)]
    for ordered in (files, files[::-1]):
        rows = collect(tmp_path, ordered)
        assert len(rows) == (4 if source == "claude" else 5)
        assert sum(row.usage.total for row in rows) == (49 if source == "claude" else 61)
        assert all(row.usage == usage_of(row.slices) for row in rows)
    assert collect(tmp_path, files[2:3])[0].usage.total == 24


def test_mixed_cwd_scoped_before_caching(tmp_path):
    log = write(tmp_path / "mixed.jsonl", dict(receipt("claude", "one"), cwd="/open"),
                dict(receipt("claude", "two"), cwd="/denied"), receipt("claude", "unassigned"),
                {"type": "user", "timestamp": STAMP, "message": {"content": "ambiguous fixture"}})
    files = [(BY_ID["claude"], log)]
    for blocked, expected in [((), 36), (("/denied",), 12), ((), 36)]:
        rows = collect(tmp_path, files, blocked)
        assert sum(row.usage.total for row in rows) == expected
        assert not any(row.user_texts for row in rows)


def test_blocked_copy_cannot_own_visible_receipt(tmp_path):
    files = [(BY_ID["claude"], write(tmp_path / f"{name}.jsonl", dict(receipt("claude", "same"), cwd=cwd)))
             for name, cwd in [("a", "/denied"), ("b", "/allowed")]]
    for _ in range(2):
        visible, = collect(tmp_path, files, ("/denied",))
        assert visible.cwd == "/allowed" and visible.usage.total == 12


def test_annual_only_nested_children_and_workbuddy_stale_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("PAM_AGENT_HOME", str(tmp_path))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    child = "projects/demo/subagents/workflow"
    write(tmp_path / ".claude" / child / "agent-a.jsonl", receipt("claude", "one"))
    raw = dict(prompt_tokens=265965, prompt_cache_hit_tokens=256640, prompt_cache_miss_tokens=9325,
               completion_tokens=2297, total_tokens=268262)
    provider = dict(model=MODEL, rawUsage=raw, usage=dict(inputTokens=46345, outputTokens=412))
    base = dict(sessionId="parent", timestamp=STAMP, type="message", cwd="/open")
    for event in ("first", "second"):
        write(tmp_path / ".workbuddy" / child / f"agent-{event}.jsonl",
              dict(base, role="user", content="not human"),
              dict(base, role="assistant", id=event, providerData=provider))
    files = list(iter_files(tmp_path, since=0, until=float("inf"), only_source_ids=None))
    assert len(files) == 3
    assert not any(src.accepts(str(path)) for src, path in files)
    rows = collect(tmp_path, files)
    assert len(rows) == 3
    assert all(not row.human and not row.turns and not row.user_texts for row in rows)
    assert sum(row.usage.total for row in rows) == 12 + 2 * 268262
    assert sum(row.usage.cached_input for row in rows) == 2 * 256640
    assert not collect(tmp_path, files, ("/open",))


@pytest.mark.parametrize("source,usage", [
    ("pi", dict(input=38609, cacheRead=35893, output=2)),
    ("qoder", dict(input_tokens=38609, cache_read_input_tokens=35893, output_tokens=2)),
])
def test_exclusive_even_when_cache_smaller(tmp_path, source, usage):
    row = receipt("claude", "one")
    row["message"]["usage"] = usage
    session, = parse_file(BY_ID[source], write(tmp_path / "source.jsonl", row), year=2026)
    assert session.usage == Usage(input=38609, cached_input=35893, output=2)


def test_credits_are_not_metered_zero(tmp_path):
    row = receipt("claude", "credit")
    row["message"].update(content="fixture", usage=dict(input_tokens=0, output_tokens=0,
                          cache_read_input_tokens=0, cache_creation_input_tokens=0, credits=0.3))
    session, = parse_file(BY_ID["qoder"], write(tmp_path / "q.jsonl", row), year=2026)
    assert session.usage_missing == 1 and not session.zero_usage_evidence
    assert billing.build_tokens([session])["status"] == "missing"


def test_pricing_coverage_and_estimates():
    book = PriceBook.load(with_override=False)
    measured = Session("claude", "claude", "one", "", 1, 2)
    measured.push_slice(Usage(input=30000, cached_input=953000, cache_write=10000, output=2000), model=MODEL)
    measured.push_slice(Usage(output=4000), model="gpt-6.3")
    measured.push_slice(Usage(output=1000), model="gpt-5.4")
    estimate = Session("codex", "codex", "two", "", 1, 2, model=MODEL, estimated=True, usage=Usage(input=1000000))
    tokens, cost = billing.build_billing([measured, estimate], book)
    view = billing.present(tokens, cost, "en")
    assert normalize_model("claude-opus-5-5-medium") == normalize_model(MODEL) == "claude-opus-5.5"
    assert tokens["total"] == view["measured_tokens"] == 1000000
    assert view["estimated_tokens"] == 1000000 and view["cached_input_share"] == 0.953
    assert cost["usd"] == billing.build_cost([measured], book)["usd"] > 0
    # proxy 条目与 2026 新模型都有 4 维参考价：全部 token 直接算钱，不再归零。
    assert cost["priced_tokens"] == 1_000_000 and cost["proxy_tokens"] == 0
    assert cost["unpriced_tokens"] == 0 and cost["priced_subtotal"] == 0.79
    assert cost["by_model"][0]["price_basis"] == "family-proxy"
    assert cost["by_model"][1]["model"] == "gpt-6.3" and cost["by_model"][1]["usd"] > 0
    assert view["cost"]["priced_share"] == 1.0
    assert view["cost"]["known_subtotal"] == 0.79 and "official" not in view["cost"]["label"]
    assert view["cost"]["note"] == ""


def test_provided_rates_and_2026_model_prices_resolve_to_dollars():
    book = PriceBook.load(with_override=False)
    supplied = PriceBook({"models": {"fixture": book.models["gpt-5.6"]}})
    assert supplied.price_basis("fixture") == "provided"
    row = Session("codex", "codex", "unknown", "", 1, 2, usage=Usage(input=5000), model="gpt-6.3")
    tokens, cost = billing.build_billing([row], book)
    assert cost["price_basis"] == "reference" and cost["priced_subtotal"] is not None
    assert cost["priced_subtotal"] > 0 and cost["by_model"][0]["name"] == "GPT-6.3"
    assert billing.present(tokens, cost)["cost"]["known_subtotal"] > 0


def test_partial_prices_and_mixed_evidence_conserve_measured_tokens():
    book = PriceBook({"models": {"fixture": {"input": 2, "output": 0}}})
    row = Session("familiar", "familiar", "one", "", 1, 2, model="fixture")
    row.push_slice(Usage(input=1000000, cached_input=50, output=20))
    row.push_slice(Usage(input=300, evidence=UsageEvidence(parser="familiar", raw_input=300)))
    row.push_slice(Usage(input=500, evidence=UsageEvidence(parser="familiar", estimated=True)))
    row.push_slice(Usage(input=700, evidence=UsageEvidence(parser="legacy", unverified=True)))
    tokens, cost = billing.build_billing([row], book)
    assert tokens["total"] == tokens["dimensions"]["total"]["known_sum"] == row.measured_usage().total == 1000370
    # 缺 cached_input 原始字段时按生效价（input 价）计入缓存读，不再把缓存读 token 整块算成未计价。
    assert cost["priced_subtotal"] == 2 and cost["priced_tokens"] == 1000050
    assert cost["unpriced_tokens"] == 320
    assert billing.present(tokens, cost)["total"]["known_sum"] == tokens["total"]


@pytest.mark.parametrize("cached,last,hit", [(90, 50, 0), (90, 5, 40), (110, 5, 0)])
def test_codex_invalid_first_receipt_preserves_only_safe_baseline(tmp_path, cached, last, hit):
    def event(index, total, cache, amount, read):
        info = dict(total_token_usage=dict(input_tokens=total, cached_input_tokens=cache),
                    last_token_usage=dict(input_tokens=amount, cached_input_tokens=read))
        return dict(type="event_msg", timestamp=STAMP + index,
                    payload=dict(type="token_count", model="gpt-5.4", info=info))

    path = write(tmp_path / "rollout-bound.jsonl", event(0, 100, cached, last, hit),
                 event(1, 130, 100, 30 if cached > 100 else 1, 10 if cached > 100 else 0))
    session, = collect(tmp_path, [(BY_ID["codex"], path)])
    measured = session.measured_usage()
    assert (measured.input, measured.cached_input) == (20, 10)


def test_codex_fork_prefix_not_unrelated_rollout(tmp_path):
    def rollout(name, parent, totals):
        rows = [dict(type="session_meta", timestamp=STAMP, payload=dict(id=name, forked_from_id=parent))]
        previous = 0
        for index, count in enumerate(totals):
            info = dict(total_token_usage=dict(input_tokens=count, cached_input_tokens=count // 2),
                        last_token_usage=dict(input_tokens=count - previous, cached_input_tokens=(count - previous) // 2))
            rows.append(dict(type="event_msg", timestamp=STAMP + index,
                             payload=dict(type="token_count", model="gpt-5.4", info=info)))
            previous = count
        return BY_ID["codex"], write(tmp_path / f"rollout-{name}.jsonl", *rows)

    files = [rollout("parent", None, [100, 200, 300]), rollout("child", "parent", [100, 200, 400]),
             rollout("independent", None, [100, 200, 300])]
    for order in (files, files[::-1]):
        sessions = collect(tmp_path, order)
        assert sum(row.usage.total for row in sessions) == 800
        assert sum(row.usage.cached_input for row in sessions) == 400
    assert collect(tmp_path, files[1:2])[0].usage.total == 400


def test_claude_global_snapshots_and_conflicts(tmp_path):
    files = []
    for index, (amount, output) in enumerate([(10, 1), (10, 5), (9, 6)]):
        row = receipt("claude", "msg_stable", STAMP + index * 1000, amount)
        row["message"]["usage"].update(output_tokens=output, cache_read_input_tokens=7)
        files.append((BY_ID["claude"], write(tmp_path / f"{index}.jsonl", row)))
    assert collect(tmp_path, files[:2])[0].usage.total == 22
    for order in (files, files[::-1]):
        session, = collect(tmp_path, order)
        assert session.usage.total == 7
        assert set(session.slices[0].usage.evidence.conflicts) == {"input", "output"}
