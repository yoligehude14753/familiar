"""Regression tests for the five fundamental Annual Report root fixes.

Covers:
  1. Verbatim user quote spans are separated from model-written project claims.
  2. Structured stage diagnostics, focused repair retries, and honest RPC failure taxonomy.
  3. One persona copy contract drives both prompt and validation.
  4. P1 receipt consumes billing state/note with adaptive layout.
  5. P2 model identity is decoupled from pricing eligibility.
"""
from __future__ import annotations

import copy
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import pam.annual_report as annual_report_pkg
from pam.annual_report import (
    angles,
    billing,
    census,
    llm,
    localization,
    narrative,
    persona_v3,
    render,
    rpc,
    semantics,
    themes,
)
from pam.annual_report.types import Session, Usage, UsageEvidence

YEAR = 2026
TEMPLATE_PATH = Path(angles.__file__).with_name("templates") / "wrapped.html"


def _angles_census(*, projects: int = 0, pool: list[str] | None = None) -> dict:
    return {
        "schema": "pam.annual_report.census/1", "year": YEAR, "language": "zh", "empty": False,
        "tokens": {"total": 3_000_000_000, "cache_hit_ratio": 0.8},
        "cost": {"usd": 1234.0},
        "sessions": {"total": 900, "human": 600, "spawned": 300},
        "agents": [{"id": "claude-code", "name": "Claude Code", "sessions": 500, "human": 120}],
        "models": [{"id": "claude-opus-4-5", "name": "Claude Opus 4.5", "sessions": 400, "share": 0.6}],
        "projects": {"count": projects, "top": [] if projects == 0 else [
            {"name": "Familiar", "sessions": 300, "tokens": 900},
        ]},
        "activity": {
            "days_active": 140, "streak_days": 38, "night_share": 0.14, "night_sessions": 126,
            "weekend_share": 0.11, "subagent_ratio": 0.33,
            "first_day": "2026-01-02", "last_day": "2026-12-10",
            "avg_user_chars": 42.5,
            "busiest_day": {"date": "2026-03-02", "sessions": 120, "tokens": 1_000_000},
            "latest_night": {"date": "2026-12-08", "local_time": "03:15", "text": "别绕直接给根因"},
        },
        "prompt_pool": list(pool if pool is not None else ["别绕直接给根因", "帮我把这个爬虫改成异步的"]),
        "keywords": {"top": [{"word": "发版", "count": 12}]},
    }


def _local_model_census(model_id: str = "vllm-strata-local") -> dict:
    started = datetime(YEAR, 3, 4, 10, tzinfo=timezone.utc).timestamp()
    evidence = UsageEvidence(parser="fixture", reported=("input", "cached_input", "cache_write", "output"))

    def session(session_id: str, model: str, usage: Usage) -> Session:
        item = Session(source="claude", agent="claude", session_id=session_id,
                       path=f"/tmp/{session_id}.jsonl", started_at=started, ended_at=started + 60,
                       cwd="/Users/desk/Project", model=model, turns=1)
        item.push_slice(usage, model=model)
        return item

    sessions = [
        session("priced", "claude-sonnet-4-5",
                Usage(input=100_000, cached_input=0, cache_write=0, output=10_000, evidence=evidence)),
        session("local", model_id,
                Usage(input=50_000, cached_input=0, cache_write=0, output=5_000, evidence=evidence)),
    ]
    return census._aggregate(
        sessions, year=YEAR, zone=timezone.utc, tz_name="UTC", language="zh",
        generated_at="2026-12-19T00:00:00+00:00", files=len(sessions), bytes_=0,
        elapsed_ms=0, empty_note="empty",
    )


# ---------------------------------------------------------------- 1. quote vs model claims


def test_verbatim_quote_with_project_word_is_accepted_but_model_claims_are_rejected() -> None:
    quote = "你能理解这个项目并同步进度给我吗"
    data = _angles_census(projects=0, pool=[quote, "别绕直接给根因"])
    prompt = angles.prompt(data, "magazine")
    assert quote in prompt
    assert "quote_pool" in prompt
    assert "严禁出现「项目」二字" not in prompt
    assert "不要自行编造项目数量" in prompt

    good = f"你说过「{quote}」，后来一直在同步进度。\n\n这一年有记录的日子是 140 天，最长连着 38 天。"
    assert angles._letter_ok(good, "zh", census=data)
    built = angles.build(data, "magazine", call=lambda _p, **_k: {"letter": good})
    assert built["engine"] == "llm" and built["letter"] == good

    for bad in (
        f"你说过「{quote}」，后来做了 5 个项目。\n\n这一年有记录的日子是 140 天。",
        "这一年做了 5 个项目。\n\n最长连着 38 天，140 天有记录。",
        "这一年你一直在推进项目。\n\n最长连着 38 天，140 天有记录。",
        "Finished 3 projects this year.\n\n140 active days with a 38-day streak.",
    ):
        language = "en" if bad.isascii() else "zh"
        assert not angles._letter_ok(bad, language, census=data), bad
        blocked = angles.build(data, "magazine", call=lambda _p, _b=bad, **_k: {"letter": _b})
        assert blocked["engine"] == "offline"

    # Only a verified span inside quotation delimiters is masked; an empty pool keeps the gate strict.
    assert angles._project_claim_reason(f"你说过「{quote}」", "zh", quote_pool=[quote]) == ""
    assert angles._project_claim_reason(f"你说过{quote}", "zh", quote_pool=[quote])
    assert angles._project_claim_reason("这一年做了 5 个项目", "zh", quote_pool=[quote])
    assert angles._project_claim_reason(
        f"你说过{quote}，又做了 5 个项目", "zh", quote_pool=[quote])
    assert not angles._letter_ok(good, "zh", census=data, quote_pool=[])


def test_quote_delimiter_bound_masking_rejects_unquoted_spans_and_allows_quoted_quotes() -> None:
    data = _angles_census(projects=0, pool=["项目数量", "我只看项目结果"])

    # Unquoted quote_pool text is model prose, not a quotation, and must stay strict.
    assert angles._project_claim_reason("今年完成了项目数量3个", "zh", quote_pool=["项目数量"])
    assert not narrative.project_count_claim_ok(
        "今年完成了项目数量3个", data, quote_pool=["项目数量"])

    for prose in ("你反复强调「我只看项目结果」", "你总说“我只看项目结果”",
                  '你总说"我只看项目结果"', "你总说『我只看项目结果』",
                  "你总说‘我只看项目结果’", "你总说'我只看项目结果'"):
        assert angles._project_claim_reason(
            prose, "zh", quote_pool=["我只看项目结果"]) == "", prose
        assert narrative.project_count_claim_ok(
            prose, data, quote_pool=["我只看项目结果"]), prose

    assert angles._project_claim_reason(
        "你总说「我只看...结果」", "zh", quote_pool=["我只看项目结果"]) == ""
    assert angles._project_claim_reason(
        "你反复强调「我只看项目结果」，又做了 5 个项目", "zh",
        quote_pool=["我只看项目结果"])
    assert not angles._letter_ok(
        "今年完成了项目数量3个，这一年有记录的日子是 140 天，最长连着 38 天。",
        "zh", census=data)
    assert angles._letter_ok(
        "你反复强调「我只看项目结果」，这一年有记录的日子是 140 天，最长连着 38 天。",
        "zh", census=data)


# ---------------------------------------------------------------- 2. diagnostics, focused repair, taxonomy


def test_focused_repair_retries_twice_and_preserves_diagnostics() -> None:
    data = _angles_census(projects=0, pool=["别绕直接给根因"])
    themes = {"themes": [{"title": "年度主线", "summary": "很长的前四页摘要" * 12}], "prompts": []}
    narrative = {"p1": {"headline": "P1 的标题"}, "p2": {"headline": "第二屏标题"},
                 "p3": {"headline": "第三屏标题"}, "p4": {"headline": "第四屏标题"}}
    calls: list[tuple[str, dict]] = []

    class TruncatedCall:
        finish_reason = "stop"

        def __call__(self, prompt: str, **kwargs):
            calls.append((prompt, dict(kwargs)))
            return "{"

    bundle = angles.build(data, "magazine", call=TruncatedCall(), themes=themes, narrative=narrative)
    assert bundle["engine"] == "offline"
    assert len(calls) == 3
    assert calls[0][1].get("retries") is None
    assert calls[1][1].get("retries") == 0 and calls[2][1].get("retries") == 0
    first, repair = calls[0][0], calls[1][0]
    assert len(repair) < len(first)
    assert "很长的前四页摘要" not in repair
    assert "第二屏标题" not in repair and "第三屏标题" not in repair
    assert '"p2"' not in repair
    assert "P1 的标题" in repair and "3B" in repair
    assert '{"letter":"...","letter_preview":"..."}' in repair
    diag = llm.stage_diagnostic(bundle)
    assert diag["attempted"] is True
    assert diag["finish_reason"] == "stop"
    assert diag["parse_result"] == "truncated"
    assert diag["stage_failure_kind"] == "llm_output_invalid"
    assert diag["gate_reason"] is None


def test_structural_repair_can_recover_on_the_second_focused_retry() -> None:
    data = _angles_census(projects=0, pool=["别绕直接给根因"])
    letter = "这一年有记录的日子是 140 天，最长连着 38 天，节奏一直很稳。"
    replies = ["{", "{", json.dumps({"letter": letter}, ensure_ascii=False)]
    calls: list[str] = []

    def call(prompt: str, **kwargs):
        calls.append(prompt)
        return replies[len(calls) - 1]

    bundle = angles.build(data, "magazine", call=call)
    assert len(calls) == 3
    assert bundle["engine"] == "llm" and bundle["letter"] == letter
    diag = llm.stage_diagnostic(bundle)
    assert diag["parse_result"] == "ok"
    assert diag["stage_failure_kind"] is None and diag["fallback_reason"] is None


def test_sibling_semantics_stage_gets_two_focused_structural_repairs() -> None:
    material_census = {
        "schema": "pam.annual_report.census/1", "year": YEAR, "language": "zh", "empty": False,
        "projects": {"count": 1, "top": [{
            "cwd": "/tmp/annual-demo", "name": "annual-demo", "sessions": 5,
            "samples": ["帮我把发版脚本跑一遍"],
        }]},
        "activity": {"busiest_day": None, "latest_night": None},
    }
    material = semantics._material(material_census)
    replies = ["不是 JSON", "还是不是 JSON",
               json.dumps({"projects": [{"id": "p1", "name": "Annual Demo"}]}, ensure_ascii=False)]
    calls: list[str] = []

    def call(prompt: str, **kwargs):
        calls.append(prompt)
        return replies[len(calls) - 1]

    payload, diag = semantics._run_stage(call, material)
    assert len(calls) == 3
    assert payload is not None and diag["parse_result"] == "ok"
    assert diag["stage_failure_kind"] is None
    assert "必需结构" in calls[1] and "必需结构" in calls[2]


def _stage_diag(stage: str, *, reason: str, parse_result: str = "not_attempted",
                finish_reason: str | None = "stop") -> dict:
    return llm.make_stage_diagnostic(
        stage, attempted=True, finish_reason=finish_reason, body_length=1,
        parse_result=parse_result, accepted_slots=0, fallback_reason=reason)


def test_rpc_failure_taxonomy_and_honest_copy_are_fail_closed() -> None:
    truncated = {"angles": _stage_diag("angles", reason="truncated", parse_result="truncated")}
    out = rpc._llm_gate_blocked_payload(year=YEAR, lang="zh", timezone_name="Asia/Shanghai",
                                       gate_failure="angles_offline", stage_diags=truncated)
    assert out["ok"] is False and out["artifact_id"] is None and out["preview"] is None
    assert out["reason"] == "llm_output_invalid"
    assert out["note"] == rpc.LLM_OUTPUT_INVALID_NOTE
    assert "模型已连通" in out["note"] and "重试" in out["note"]
    assert out["gate_reason"] == "angles_offline"
    assert out["stage_failure_kind"] == "llm_output_invalid"
    assert (out["finish_reason"], out["parse_result"]) == ("stop", "truncated")
    assert out["meta"]["stages"]["angles"]["parse_result"] == "truncated"
    assert out["meta"]["gate_reason"] == "angles_offline"

    rejected = {"angles": _stage_diag("angles", reason="fact_rejected", parse_result="ok")}
    out = rpc._llm_gate_blocked_payload(year=YEAR, lang="zh", timezone_name="",
                                       gate_failure="angles_offline", stage_diags=rejected)
    assert out["reason"] == "stage_rejected"
    assert out["note"] == rpc.LLM_STAGE_REJECTED_NOTE
    assert out["stage_failure_kind"] == "stage_rejected"
    assert out["parse_result"] == "ok"

    provider = {"angles": _stage_diag("angles", reason="service_error")}
    out = rpc._llm_gate_blocked_payload(year=YEAR, lang="zh", timezone_name="",
                                       gate_failure="angles_offline", stage_diags=provider)
    assert out["reason"] == "provider_error"
    assert out["note"] == rpc.LLM_FAILED_NOTE
    assert out["stage_failure_kind"] == "provider_error"

    privacy = {"angles": _stage_diag("angles", reason="privacy_denied")}
    out = rpc._llm_gate_blocked_payload(year=YEAR, lang="en", timezone_name="",
                                       gate_failure="angles_offline", stage_diags=privacy)
    assert out["reason"] == "privacy_blocked"
    assert out["note"] == rpc.LLM_PRIVACY_REJECTED_NOTE_EN
    assert out["stage_failure_kind"] == "privacy_blocked"


def test_rpc_precheck_separates_model_not_configured_from_provider_errors(monkeypatch) -> None:
    app = SimpleNamespace(
        cfg=SimpleNamespace(data_dir=Path("/tmp/ar-precheck")),
        model_sources=SimpleNamespace(has_model=lambda: False),
    )
    monkeypatch.setattr(rpc, "_caller_for", lambda module, app=None: rpc._KindCaller(app, "annual_report.angles"))
    out = rpc._host_llm_precheck(app, year=YEAR, lang="zh", timezone_name="")
    assert out is not None and out["ok"] is False
    assert out["reason"] == "model_not_configured"
    assert out["note"] == rpc.LLM_NOT_CONFIGURED_NOTE
    assert out["gate_reason"] == "model_not_configured"
    assert out["stage_failure_kind"] == "model_not_configured"


def test_host_kind_caller_blocks_narrative_invalid_json_fail_closed(tmp_path, monkeypatch) -> None:
    data = _angles_census(projects=0, pool=["别绕直接给根因"])
    data["censused_with"] = census.CENSUS_VERSION
    data["scan"] = {"remote_watermark": "", "remote_read_failed": False}
    prompts: list[str] = []

    class HostCaller(rpc._KindCaller):
        def __init__(self) -> None:
            super().__init__(SimpleNamespace(), "annual_report.angles")

        def __call__(self, prompt: str, **kwargs):
            self.calls += 1
            self.last_error_kind = None
            self.finish_reason = "stop"
            self.completion_tokens = 8
            self.chars = len(prompt)
            prompts.append(prompt)
            self.hits += 1
            return "We need output JSON only. Let me think about the badge first."

    caller = HostCaller()
    monkeypatch.setattr(rpc, "_caller_for", lambda module, app=None: caller)
    monkeypatch.setattr(rpc, "clock", SimpleNamespace(
        now_local=lambda: datetime.fromisoformat("2026-12-19T00:00:00+00:00")))
    monkeypatch.setattr(annual_report_pkg, "census", SimpleNamespace(
        scan=lambda **kwargs: data,
        CENSUS_VERSION=census.CENSUS_VERSION,
        census_is_current=census.census_is_current), raising=False)
    monkeypatch.setattr(annual_report_pkg, "semantics", SimpleNamespace(
        build=lambda c, call=None, context=None: {
            "projects": [], "busiest_day": {}, "latest_night": {}}), raising=False)
    monkeypatch.setattr(annual_report_pkg, "themes", SimpleNamespace(
        build=lambda c, call=None, semantic=None: {
            "themes": [], "prompts": [], "engine": "llm"}), raising=False)
    monkeypatch.setattr(annual_report_pkg, "angles", SimpleNamespace(
        ANGLES=angles.ANGLES, match=lambda c: "magazine",
        build=lambda c, angle, **kwargs: {
            "angle": angle, "skin": angle, "card_badge": "稳定记录的一年",
            "verdict_title": "稳定记录的一年", "insights": [], "golden_quote": "",
            "engine": "llm"}), raising=False)
    monkeypatch.setattr(annual_report_pkg, "persona_v3", SimpleNamespace(), raising=False)
    monkeypatch.setattr(annual_report_pkg, "hardware_v3", SimpleNamespace(), raising=False)
    monkeypatch.setattr(annual_report_pkg, "badges",
                        SimpleNamespace(labels=lambda c: []), raising=False)
    monkeypatch.setattr(annual_report_pkg, "familiar_context", SimpleNamespace(
        collect=lambda app: SimpleNamespace(kind="familiar_context", empty=False)), raising=False)
    monkeypatch.setattr(rpc, "_call_publish",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("published fallback template")))

    app = SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path / "data", language="zh"))
    result = rpc.generate(app)

    assert len(prompts) == 3, "invalid JSON narrative gets two focused structure repairs"
    assert result["ok"] is False and result["artifact_id"] is None
    assert result["reason"] == "llm_output_invalid"
    assert result["gate_reason"] == "narrative_offline"
    assert result["stage_failure_kind"] == "llm_output_invalid"
    assert result["note"] == rpc.LLM_OUTPUT_INVALID_NOTE
    diag = result["meta"]["stages"]["narrative"]
    assert diag["attempted"] is True and diag["accepted_slots"] == 0
    assert diag["fallback_reason"] == "invalid_json"
    assert diag["parse_result"] == "invalid_json"
    assert not (tmp_path / "data" / "annual_report" / "state.json").exists()


# ---------------------------------------------------------------- 3. single persona copy contract


def test_persona_copy_contract_drives_prompt_and_validation() -> None:
    contract = persona_v3.PERSONA_COPY_CONTRACT
    assert contract["min_sentences"] == 1 and contract["max_sentences"] == 3
    assert contract["max_width"] == persona_v3.COPY_LLM_MAX_WIDTH
    assert contract["min_width"] > 0

    data = _angles_census(projects=6)
    data["agents"] = [{"id": f"a{i}", "name": f"Agent {i}", "sessions": 10, "tokens": 1000,
                       "usd": 0.1, "share": 0.25} for i in range(4)]
    data["models"] = [{"id": f"m{i}", "name": f"Model {i}", "sessions": 10, "tokens": 1000,
                       "usd": 0.1, "share": 0.33} for i in range(3)]
    data["persona_signals"] = {
        "peak_parallel_agents": 4, "max_daily_projects": 6, "max_daily_agents": 4,
        "multi_agent_project_days": 5, "same_project_tool_switches": 1,
        "local_model_sessions": 0, "local_model_nights": 0, "night_local_hours": [0, 0, 0, 0, 0],
        "detail_review_hits": 0, "detail_review_projects": 0, "workflow_automation_hits": 0,
        "workflow_projects": 0, "workflow_max_project_days": 0, "collection_items": 0,
        "collection_plugins": 0,
    }
    prompt = persona_v3._llm_prompt_persona(
        "MULTI_WINDOW", True,
        {"peak_parallel_agents": 4, "max_daily_projects": 6, "max_daily_agents": 4,
         "multi_agent_project_days": 5, "same_project_tool_switches": 1},
        [["并行 Agent 峰值", "4 款"], ["单日最多推进项目", "6 个"]],
        data, None, None, "zh",
    )
    assert f"{contract['min_sentences']}-{contract['max_sentences']} 句话" in prompt
    assert "2-3 句话" not in prompt
    assert f"不超过 {int(contract['max_width'])} 个全角字符" in prompt

    good = "四个窗口同时开工，你让六个项目一起往前走。"
    built = persona_v3.build_persona(data, call=lambda _p: good)
    assert built["id"] == "MULTI_WINDOW" and built["engine"] == "llm" and built["copy"] == good

    for bad in (
        "你同时开了 999 个窗口，跑了 888 个项目。",
        "只有一句话。",
        "**格式** 太花哨了。第二句还带 Markdown。",
        "第一句。第二句。第三句。第四句。",
        "超长" * 50,
        "",
    ):
        fallback = persona_v3.build_persona(data, call=lambda _p, _b=bad: _b)
        assert fallback["engine"] == "deterministic", bad


# ---------------------------------------------------------------- 4. P1 receipt billing state


def _partial_tokens() -> dict:
    def dim(value, *, reported, available, known_sum, status):
        return {"value": value, "reported": reported, "available": available,
                "known_sum": known_sum, "status": status, "records": 1}
    return {
        "dimensions": {
            "input": dim(None, reported=False, available=False, known_sum=0, status="missing"),
            "cached_input": dim(None, reported=False, available=False, known_sum=0, status="missing"),
            "cache_write": dim(None, reported=False, available=False, known_sum=0, status="missing"),
            "output": dim(5, reported=True, available=True, known_sum=5, status="reported"),
            "total": dim(None, reported=False, available=False, known_sum=105, status="partial"),
        },
        "unsplit_input": 100, "records": 1, "status": "partial",
    }


def test_p1_receipt_consumes_partial_and_unpriced_billing_note_with_adaptive_layout() -> None:
    partial = billing.present(
        _partial_tokens(),
        {"status": "partial", "available": False, "priced": False, "usd": 0.0,
         "unpriced_tokens": 0, "by_model": []},
        lang="zh", year=YEAR,
    )
    assert partial["status"] == "partial"
    assert partial["cost"]["status"] == "partial"
    assert partial["receipt"]["state"] == "partial"
    assert partial["note"] == partial["receipt"]["note"] == partial["cost"]["note"] == ""
    assert "部分分项未上报" not in partial["accessible"]
    assert partial["receipt"]["known_subtotal_display"] == "105"
    assert "$0.00" not in partial["accessible"]

    complete_tokens = {
        "dimensions": {
            "input": {"value": 100, "reported": True, "available": True, "known_sum": 100,
                      "status": "reported", "records": 1},
            "cached_input": {"value": 0, "reported": True, "available": True, "known_sum": 0,
                             "status": "reported", "records": 1},
            "cache_write": {"value": 0, "reported": True, "available": True, "known_sum": 0,
                            "status": "reported", "records": 1},
            "output": {"value": 20, "reported": True, "available": True, "known_sum": 20,
                       "status": "reported", "records": 1},
            "total": {"value": 120, "reported": True, "available": True, "known_sum": 120,
                      "status": "reported", "records": 1},
        },
        "records": 1, "status": "reported",
    }
    unpriced = billing.present(
        complete_tokens,
        {"status": "unpriced", "available": False, "priced": False, "usd": 0.0,
         "unpriced_tokens": 120, "unpriced_models": ["local-model"], "by_model": []},
        lang="zh", year=YEAR,
    )
    assert unpriced["receipt"]["state"] == "unpriced"
    assert unpriced["note"] == unpriced["cost"]["note"] == unpriced["receipt"]["note"] == ""
    assert unpriced["cost"]["unpriced_tokens"] == 120
    assert unpriced["cost"]["unpriced_models"] == ["local-model"]
    assert "未计价模型" not in unpriced["accessible"]
    assert unpriced["cost"]["amount"] is None and unpriced["cost"]["display"] == "—"
    assert unpriced["accessible"] and "$0.00" not in unpriced["accessible"]

    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    assert "height:326px" not in template
    assert "min-height:230px;max-height:350px;height:auto" in template
    assert "dataset.billingState" in template
    assert 'setText("bill-note", "")' in template
    assert "T.subtotalLabel" in template and "T.measuredUsage" in template
    assert localization.template_copy("zh")["subtotalLabel"] == "已计价小计"
    assert partial["total"]["label"] == "已知小计"


# ---------------------------------------------------------------- 5. model identity vs pricing


def test_observed_model_keeps_identity_with_and_without_a_reference_price() -> None:
    data = _local_model_census()
    local = next(row for row in data["models"] if row["id"] == "vllm-strata-local")
    assert local["priced"] is True and local["pricing_status"] == "priced" and local["usd"] == 0.01
    assert local["tokens"] == 55_000 and local["sessions"] == 1
    assert [(r["model"], r["usd"]) for r in data["cost"]["by_model"]] == [
        ("claude-sonnet-4-5", 0.45), ("vllm-strata-local", 0.01)]
    assert data["cost"]["usd"] == 0.46 and data["cost"]["unpriced_tokens"] == 0

    # vllm-strata-local 已有参考价。对没有价格的占位模型继续验证原有的未计价分支。
    data = _local_model_census("mystery-model-9000")
    models = {row["id"]: row for row in data["models"]}
    assert set(models) == {"claude-sonnet-4-5", "mystery-model-9000"}
    priced = models["claude-sonnet-4-5"]
    local = models["mystery-model-9000"]
    assert priced["priced"] is True and priced["pricing_status"] == "priced" and priced["usd"] > 0
    assert local["priced"] is False and local["pricing_status"] == "unpriced"
    assert local["usd"] is None
    assert local["tokens"] == 55_000 and local["sessions"] == 1
    assert local["brand_id"] and priced["brand_id"]

    # Cost rows remain priced-only; the unpriced local model never becomes a fake $0.00 charge.
    assert [row["model"] for row in data["cost"]["by_model"]] == ["claude-sonnet-4-5"]
    assert data["cost"]["usd"] == pytest.approx(0.45, abs=1e-9)
    assert data["cost"]["unpriced_tokens"] == 55_000
    assert data["cost"]["available"] is False and data["cost"]["priced"] is False

    template = TEMPLATE_PATH.read_text(encoding="utf-8")
    assert "model.priced === false" in template and "T.unpriced" in template
    assert [localization.template_copy(lang)["unpriced"] for lang in ("zh", "en")] == ["未计价", "Unpriced"]
    assert "pricing_status" in json.dumps(data, ensure_ascii=False)

    # Genuinely zero models render a subtle placeholder, not a naked empty column header.
    assert "T.noModels" in template
    assert [localization.template_copy(lang)["noModels"] for lang in ("zh", "en")] == ["暂无模型记录", "No model records"]
    assert "modelsEmpty" in template and "pair-empty" in template
    empty = {"schema": "pam.annual_report.census/1", "year": YEAR, "language": "zh",
             "empty": True, "tokens": {"total": 0}, "sessions": {"total": 0},
             "agents": [], "models": [], "projects": {"count": 0, "top": []}}
    payload = render.boot_payload(empty, {}, lang="zh")
    assert payload["census"]["models"] == []


# ---------------------------------------------------------------- browser-level smoke (optional)


def test_partial_receipt_and_reference_price_render_in_chromium() -> None:
    sync_api = pytest.importorskip("playwright.sync_api")
    try:
        pw = sync_api.sync_playwright().start()
        browser = pw.chromium.launch(headless=True)
    except Exception as exc:  # noqa: BLE001 - browser unavailable in this environment
        pytest.skip(f"Chromium unavailable: {exc}")

    try:
        partial = billing.present(
            _partial_tokens(),
            {"status": "partial", "available": False, "priced": False, "usd": 0.0,
             "unpriced_tokens": 0, "by_model": []},
            lang="zh", year=YEAR,
        )
        census_with_models = _local_model_census()
        census_with_models["empty"] = False
        narrative = {
            "p1": {"headline": "", "input_line": "", "output_line": "", "bill_note": ""},
            "p2": {"headline": "", "agent_note": "", "model_note": ""},
            "billing": partial,
        }
        html = render.render_html(census_with_models, narrative, lang="zh")
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.set_content(html)
        page.wait_for_function("() => document.querySelector('#p1-amount').textContent.length > 0")
        got = page.evaluate("""() => ({
            receipt: (document.getElementById('bill-receipt') || {}).innerText || '',
            state: (document.getElementById('bill-receipt') || {}).dataset.billingState || '',
            p2: document.getElementById('p2').innerText || ''
        })""")
        assert "部分分项未上报" not in got["receipt"]
        assert "Vllm Strata Local" in got["receipt"] and "$0.01" in got["receipt"]
        assert "已知小计" in got["receipt"] and "105" in got["receipt"]
        assert "$0.00" not in got["receipt"]
        assert got["state"] == "partial"
        assert "Vllm Strata Local" in got["p2"] and "未计价" not in got["p2"]
        assert page.locator("#bill-receipt").evaluate("r => r.scrollHeight <= r.clientHeight")
        mixed = _local_model_census("mystery-model-9000")
        view = billing.present(mixed["tokens"], mixed["cost"], lang="zh", year=YEAR)
        page.set_content(render.render_html(mixed, {"billing": view}, lang="zh"))
        receipt = page.locator("#bill-receipt")
        assert receipt.get_attribute("data-billing-state") == "unpriced"
        assert "已计价小计" in receipt.inner_text() and "$0.45" in receipt.inner_text()
        assert "$0.00" not in receipt.inner_text() and "全部模型合计" not in receipt.inner_text()
        row = page.locator("#bill-rows .row").filter(has_text="Mystery Model 9000")
        assert row.locator("span:last-child").inner_text() == "未计价"
        assert "未计价" in page.locator("#p2-pairs").inner_text()
        page.close()

        empty_census = {
            "schema": "pam.annual_report.census/1", "year": YEAR, "language": "zh",
            "empty": True, "tokens": {"total": 0}, "sessions": {"total": 0},
            "agents": [], "models": [], "projects": {"count": 0, "top": []},
        }
        html_empty = render.render_html(empty_census, {}, lang="zh")
        page = browser.new_page(viewport={"width": 1280, "height": 800})
        page.set_content(html_empty)
        assert page.locator("#empty-guide").is_visible() and page.locator("#deck").is_hidden()
        assert page.locator("#p2-col-models").inner_text() == ""
        no_models = {**census_with_models, "models": []}
        page.set_content(render.render_html(no_models, narrative, lang="zh"))
        page.keyboard.press("2")
        assert page.locator("#p2-col-models").inner_text() == "暂无模型记录"
        page.close()
    finally:
        browser.close()
        pw.stop()


def test_zero_named_project_disclaimer_and_quoted_excerpt() -> None:
    from pam.annual_report import angles, narrative

    long_pool = ["我只关心这个项目的最终交付结果，过程不用汇报了"]
    assert angles._project_claim_reason("你总说「我只关心这个项目的最终交付结果」", "zh", count=0, quote_pool=long_pool) == ""
    assert narrative.project_count_claim_ok(
        "你总说「我只关心这个项目的最终交付结果」",
        {"projects": {"count": 0}},
        quote_pool=long_pool,
    )
    assert angles._project_claim_reason("你今年没有留下可核实的具名项目，但你留下了许多具体动作。", "zh", count=0) == ""
    assert angles._project_claim_reason("You had no verifiable named projects this year.", "en", count=0) == ""
    assert angles._project_claim_reason("你今年推进了一个重要项目。", "zh", count=0) == "无具名项目却写项目"
    assert angles._project_claim_reason("今年完成了项目数量3个", "zh", count=0, quote_pool=["项目数量"]) != ""


def test_angles_stitch_accepts_themes_prompt_quote_with_project_word() -> None:
    from pam.annual_report import angles

    census = {
        "year": 2026,
        "language": "zh",
        "sessions": {"total": 20, "human": 20, "spawned": 0},
        "active_days": 5,
        "tokens": {"total": 10000, "input": 7000, "output": 3000},
        "projects": {"count": 0, "top": []},
        "agents": [{"id": "dsh", "name": "DSH", "sessions": 20, "tokens": 10000}],
        "models": [{"id": "m1", "name": "DeepSeek", "sessions": 20, "tokens": 10000}],
        "billing": {"status": "all_unpriced", "usd": 0.0},
    }
    themes = {"prompts": [{"text": "你能理解这个项目并同步进度给我吗", "count": 9}]}
    skin = angles.match(census)
    fallback = angles._offline(census, skin, {}, angles._context_signals(None), None)
    letter = (
        "这一年你来了 5 天，留下 20 个对话。你反复问「你能理解这个项目并同步进度给我吗」，"
        "说明你需要的是能跟住状态、能落地的配合，而不是泛泛而谈的回答。"
    )
    merged, used, structural = angles._stitch_detail(
        {"letter": letter, "letter_preview": "这一年你来了 5 天，留下 20 个对话。"},
        census,
        angles._context_signals(None),
        fallback,
        None,
        {},
        themes=themes,
    )
    assert structural is False
    assert used >= 1
    assert merged["engine"] == "llm"
    assert "你能理解这个项目并同步进度给我吗" in merged["letter"]


# ---------------------------------------------------------------- 6. own-DB decoupling (U4)


def _seed_familiar_db(path: Path, *, ts: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    try:
        con.executescript("""
        CREATE TABLE sessions(session_id TEXT PRIMARY KEY, kind TEXT NOT NULL DEFAULT 'main', title TEXT,
          parent_id TEXT, context TEXT NOT NULL DEFAULT '{}', summary TEXT NOT NULL DEFAULT '',
          created_at REAL NOT NULL, updated_at REAL NOT NULL, depth INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE messages(message_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL,
          content TEXT NOT NULL DEFAULT '', meta TEXT NOT NULL DEFAULT '{}', compacted INTEGER NOT NULL DEFAULT 0,
          created_at REAL NOT NULL, updated_at REAL NOT NULL DEFAULT 0);
        CREATE TABLE usage(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, model TEXT,
          prompt_tokens INTEGER, completion_tokens INTEGER, ts REAL, source TEXT, estimated INTEGER, tier INTEGER);
        """)
        for sid, title in (("main", "日常随笔"), ("side_life_01", "旁聊")):
            con.execute(
                "INSERT INTO sessions(session_id,kind,title,created_at,updated_at) VALUES(?,?,?,?,?)",
                (sid, "main" if sid == "main" else "side", title, ts, ts + 30),
            )
            con.execute(
                "INSERT INTO messages(message_id,session_id,role,content,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?)",
                (f"m_{sid}", sid, "user", "帮我把今天的待办按优先级排一下", ts + 1, ts + 1),
            )
            con.execute(
                "INSERT INTO usage(session_id,role,model,prompt_tokens,completion_tokens,ts) "
                "VALUES(?,?,?,?,?,?)",
                (sid, "chat", "qwen3.8-flash-next-gyro-gyro-s", 5000, 500, ts),
            )
        con.commit()
    finally:
        con.close()


def test_own_db_discovery_uses_pam_home_not_agent_home_and_keeps_pin_safe(tmp_path, monkeypatch) -> None:
    pam_home = tmp_path / "pam_home"
    agent_home = tmp_path / "agent_home"
    agent_home.mkdir()
    ts = datetime(2026, 3, 2, 10, tzinfo=timezone.utc).timestamp()
    _seed_familiar_db(pam_home / "pam.db", ts=ts)
    monkeypatch.setenv("PAM_HOME", str(pam_home))
    monkeypatch.setenv("PAM_AGENT_HOME", str(agent_home))
    monkeypatch.setenv("HOME", str(tmp_path / "user_home"))

    data = census.scan(year=YEAR, tz="UTC", workers=1, cache=False)
    assert data["sessions"]["total"] == 2, data["sessions"]
    assert data["sessions"]["human"] == 2
    assert any(str(agent.get("id") or "").lower() == "familiar" for agent in data["agents"]), data["agents"]

    # An explicit --home pin must not silently read PAM_HOME's database.
    pinned = census.scan(home=agent_home, year=YEAR, tz="UTC", workers=1, cache=False)
    assert pinned["sessions"]["total"] == 0 and pinned["empty"] is True

    # A missing Familiar database still yields a clean empty scan.
    empty_pam = tmp_path / "empty_pam"
    empty_pam.mkdir()
    monkeypatch.setenv("PAM_HOME", str(empty_pam))
    missing = census.scan(year=YEAR, tz="UTC", workers=1, cache=False)
    assert missing["sessions"]["total"] == 0 and missing["empty"] is True


# ---------------------------------------------------------------- 7. semantics quote / day / Latin name (U1)


def test_semantics_accepts_help_quote_day_quotes_and_authoritative_latin_names() -> None:
    quote = "帮我把 Atlas 的支付回调再核对一遍，重点看重试边界"
    day_quote = "帮我把今天的待办按优先级排一下"
    data = {
        "schema": "pam.annual_report.census/1", "year": YEAR, "language": "zh", "empty": False,
        "sessions": {"total": 10},
        "projects": {"count": 1, "top": [
            {"name": "Atlas", "sessions": 10, "quotes": [quote]},
        ]},
        "activity": {
            "busiest_day": {"date": "2026-03-02", "project": "Atlas", "quotes": [day_quote]},
            "latest_night": None,
        },
    }
    assert semantics._accept_quote(quote, [quote]) == quote
    material = semantics._material(data)
    assert day_quote in material["busiest_day"]["texts"]
    assert semantics._accept_name("Atlas", language="zh") == ""
    assert semantics._accept_name("Atlas", language="zh", authoritative=("Atlas",)) == "Atlas"

    payload = {
        "projects": [{"id": "p1", "name": "Atlas"}],
        "busiest_day": {"name": "Atlas", "quote": day_quote},
    }
    out = semantics.build(data, call=lambda _p: payload)
    assert out["projects"][0]["name"] == "Atlas"
    assert out["busiest_day"]["name"] == "Atlas"
    assert out["busiest_day"]["quote"] == day_quote
    assert out["engine"] == "llm"
    diag = llm.stage_diagnostic(out)
    assert diag["parse_result"] == "ok" and diag["fallback_reason"] is None, diag


# ---------------------------------------------------------------- 8. angles negation + bounded semantic repair (U2)


def _daytime_angles_census() -> dict:
    data = _angles_census(projects=0, pool=["别绕直接给根因"])
    data["activity"].update({"night_share": 0.0, "night_sessions": 0, "latest_night": None})
    return data


def test_angles_zero_project_disclaimer_and_negated_night_claims() -> None:
    data = _daytime_angles_census()
    assert angles._project_claim_reason("这一年没有具名的项目，留下了具体动作。", "zh", count=0) == ""
    assert angles._project_claim_reason("今年完成了项目数量3个", "zh", count=0) != ""
    assert angles._project_claim_reason("这一年做了 5 个项目。", "zh", count=0) != ""

    disclaimer = ("这一年没有具名的项目，留下的都是细碎而具体的动作和记录。\n\n"
                  "有记录的日子是 140 天，最长连着 38 天，节奏一直很稳。")
    assert angles._letter_ok(disclaimer, "zh", census=data)

    negated_zh = ("这一年你没有熬夜，也没有在凌晨起来忙活，白天把手里的事一件件做完。\n\n"
                  "有记录的日子是 140 天，最长连着 38 天，节奏一直很稳。")
    assert angles._letter_ok(negated_zh, "zh", census=data)
    positive_zh = ("这一年你常常凌晨三点还在改代码，白天也把手里的事一件件做完。\n\n"
                   "有记录的日子是 140 天，最长连着 38 天。")
    assert angles._letter_rejection_reason(positive_zh, "zh", census=data) == "night"

    negated_en = ("I never stayed up past midnight this year; the work stayed steady and clear.\n\n"
                  "There were 140 active days with a 38-day streak.")
    assert angles._letter_ok(negated_en, "en", census=data)
    positive_en = ("A midnight fix landed this year and the work stayed steady and clear.\n\n"
                   "There were 140 active days with a 38-day streak.")
    assert angles._letter_rejection_reason(positive_en, "en", census=data) == "night"


def test_angles_semantic_repair_recovers_and_stays_fail_closed_when_persistent() -> None:
    data = _daytime_angles_census()
    good = ("这一年没有具名的项目，留下的都是细碎而具体的动作和记录。\n\n"
            "有记录的日子是 140 天，最长连着 38 天，节奏一直很稳。")
    bad = "这一年做了 5 个项目，留下不少记录。\n\n有记录的日子是 140 天，最长连着 38 天。"

    calls: list[str] = []

    def recovering(prompt: str, **_kwargs) -> str:
        calls.append(prompt)
        return json.dumps({"letter": bad if len(calls) == 1 else good}, ensure_ascii=False)

    bundle = angles.build(data, "magazine", call=recovering)
    assert len(calls) == 2
    assert bundle["engine"] == "llm" and bundle["letter"] == good
    assert "正文不要在引号外出现「项目」二字" in calls[1]
    diag = llm.stage_diagnostic(bundle)
    assert diag["parse_result"] == "ok" and diag["accepted_slots"] == 1 and diag["fallback_reason"] is None

    persistent: list[str] = []

    def always_bad(prompt: str, **_kwargs) -> str:
        persistent.append(prompt)
        return json.dumps({"letter": bad}, ensure_ascii=False)

    failed = angles.build(data, "magazine", call=always_bad)
    assert len(persistent) == 3
    assert failed["engine"] == "offline"
    assert failed["letter"] == angles.build(data, "magazine")["letter"]
    failed_diag = llm.stage_diagnostic(failed)
    assert failed_diag["parse_result"] == "ok"
    assert failed_diag["accepted_slots"] == 0 and failed_diag["fallback_reason"] == "fact_rejected"


# ---------------------------------------------------------------- 11. nearest-context binding + aliases


def _context_binding_census() -> dict:
    return {
        "schema": "pam.annual_report.census/1", "year": YEAR, "language": "zh", "empty": False,
        "tokens": {
            "total": 1_140_000, "input": 1_104_400, "output": 35_600,
            "cached_input": 0, "cache_write": 0,
            "input_ratio": 0.969, "output_ratio": 0.031, "cache_hit_ratio": 0.0,
        },
        "cost": {"usd": 12.0, "available": True, "priced": True, "status": "priced"},
        "sessions": {"total": 200, "human": 124, "spawned": 76},
        "activity": {
            "days_active": 10, "streak_days": 3, "night_share": 0.22, "night_sessions": 44,
            "busiest_day": {"date": "2026-03-02", "sessions": 50, "tokens": 100_000},
            "latest_night": {"date": "2026-12-08", "local_time": "03:15"},
        },
    }


def test_nearest_context_metric_binding_and_busiest_night_aliases() -> None:
    data = _context_binding_census()
    sentence = "2026年共 200 次对话（124 人工对话、76 后台生成）。"
    assert narrative.fact_claim_reason(sentence, data) == ""
    assert narrative.fact_claim_reason("Total tokens: 1.14M (96.9% input)", data) == ""

    for field, wrong_value in (("total", 999), ("human", 999), ("spawned", 999)):
        bad = copy.deepcopy(data)
        bad["sessions"][field] = wrong_value
        assert narrative.fact_claim_reason(sentence, bad), field
    assert narrative.fact_claim_reason("Total tokens: 1.2M (96.9% input)", data)

    for alias_text in ("最忙日烧了 100K Token", "最狠日烧了 100K Token",
                       "最忙那天烧了 100K Token"):
        assert narrative.fact_claim_reason(alias_text, data) == "", alias_text
    assert narrative.fact_claim_reason("最忙日烧了 999K Token", data)
    for alias_text in ("最忙日有 50 个对话", "最狠日有 50 个对话",
                       "最忙那天有 50 个对话"):
        assert narrative.fact_claim_reason(alias_text, data) == "", alias_text
    assert narrative.fact_claim_reason("最忙日有 51 个对话", data)

    for night_text in ("44 个对话在半夜", "夜间 44 次", "night sessions: 44",
                       "44 night sessions"):
        assert narrative.fact_claim_reason(night_text, data) == "", night_text
    assert narrative.fact_claim_reason("夜间 45 次", data)
    assert narrative.fact_claim_reason("night sessions: 45", data)


# ---------------------------------------------------------------- 12. domain validators + safe optional slots


def test_output_ratio_validator_ignores_non_percentage_counts_and_bilingual_savings() -> None:
    spec_zh = {"available": True, "display": "5.7%", "digits": 1}
    assert narrative._output_ratio_claims_ok("输出占比5.7%（输出3.04K）", spec_zh)
    assert not narrative._output_ratio_claims_ok("输出占比5.8%（输出3.04K）", spec_zh)
    spec_en = {"available": True, "display": "3.1%", "digits": 1}
    assert narrative._output_ratio_claims_ok("Output tokens: 35.6K (3.1% output)", spec_en)
    assert not narrative._output_ratio_claims_ok("Output tokens: 35.6K (3.2% output)", spec_en)

    data = _context_binding_census()
    assert narrative._P1_SAVINGS_RE.search("Raw cost $99") is not None
    assert narrative._P1_SAVINGS_RE.search("Cache savings $99") is not None
    assert narrative.bill_claim_ok("Cache savings $9", data) is False
    assert narrative.bill_claim_ok("Raw cost $9", data) is False


def test_narrative_prompt_clarity_and_safe_optional_slot_recovery() -> None:
    data = _angles_census(projects=1)
    labels = narrative._label_rows(data, "zh")
    prompt = narrative.prompt(data, "zh")
    assert labels and all(row["label"] in prompt for row in labels)
    assert "原始关键词" in prompt and "占全年 Token" in prompt

    partial = _angles_census(projects=1)
    partial["tokens"] = {
        "dimensions": {
            "input": {"value": 100, "reported": True, "available": True, "known_sum": 100,
                      "status": "reported", "records": 1},
            "total": {"value": 100, "reported": True, "available": True, "known_sum": 100,
                      "status": "reported", "records": 1},
        },
        "records": 1, "status": "partial",
    }
    assert narrative._billing_output_ratio(narrative._billing_view(partial, "zh")) is None
    assert "输出占比不可用时必须留空" in narrative.prompt(partial, "zh")

    core = {"p3": {"headline": "从 1 月到 12 月，你留下了不少记录"}}
    payload = {**core, "p4": {"labels_note": "发版 缓存 折腾 关键词"}}
    built = narrative.build(data, call=lambda _p: json.dumps(payload, ensure_ascii=False))
    assert "p4.labels_note" in built["dropped"]
    assert built["p4"]["labels_note"] == ""
    assert "发版 缓存 折腾 关键词" not in "\n".join(narrative.public_texts(built).values())
    diag = llm.stage_diagnostic(built)
    assert diag["accepted_slots"] == 1 and diag["fallback_reason"] is None

    safe_line = {**core, "p1": {"output_line": "真正写出来的比例暂未记录"}}
    safe = narrative.build(partial, call=lambda _p: json.dumps(safe_line, ensure_ascii=False))
    assert "p1.output_line" in safe["dropped"]
    assert safe["p1"]["output_line"] == ""
    assert llm.stage_diagnostic(safe)["fallback_reason"] is None

    fake_line = {**core, "p1": {"output_line": "输出占比 99.9%，输出 8.88K 词元"}}
    fake = narrative.build(partial, call=lambda _p: json.dumps(fake_line, ensure_ascii=False))
    assert "p1.output_line" in fake["dropped"]
    assert llm.stage_diagnostic(fake)["fallback_reason"] == "fact_rejected"

    only_optional = {"p1": {"output_line": "真正写出来的比例暂未记录"}}
    zero = narrative.build(partial, call=lambda _p: json.dumps(only_optional, ensure_ascii=False))
    assert llm.stage_diagnostic(zero)["accepted_slots"] == 0
    assert llm.stage_diagnostic(zero)["fallback_reason"] == "fact_rejected"


# ---------------------------------------------------------------- 13. English title language check


def test_english_protected_term_title_is_accepted_while_cjk_stays_rejected() -> None:
    assert localization.field_language_ok("Agent & Model Distribution", "en")
    assert not localization.field_language_ok("Agent & Model 分布", "en")
    assert not localization.field_language_ok("全年 210 天有记录", "en")


# ---------------------------------------------------------------- 14. semantics ellipsis + material IDs


def test_semantics_unique_prefix_ellipsis_recovery_and_material_id_guard() -> None:
    sample = "帮我把今天的待办按优先级排一下，先看紧急的那几条，再决定要不要今天做完"
    prefix = sample[:18]
    assert semantics._accept_quote(prefix + "…", [sample]) == sample
    assert semantics._accept_quote(prefix + "...", [sample]) == sample
    assert semantics._accept_quote(prefix + "…", [sample, sample + "补充"]) == ""
    assert semantics._accept_quote(prefix[:8] + "…", [sample]) == ""
    assert semantics._accept_quote(prefix + "…", ["完全无关的另一句素材原话内容很长很长"]) == ""

    census = {
        "schema": "pam.annual_report.census/1", "year": YEAR, "language": "zh", "empty": False,
        "projects": {"count": 0, "top": []},
        "activity": {
            "busiest_day": {"date": "2026-12-14", "samples": [sample]},
            "latest_night": {"date": "2026-12-16", "local_time": "04:25", "samples": [sample]},
            "prompt_pool": [sample],
        },
        "prompt_pool": [sample],
    }
    assert "d1" in semantics.prompt(semantics._material(census))
    calls: list[str] = []

    def repair_once(prompt: str, **_kwargs) -> str:
        calls.append(prompt)
        if len(calls) == 1:
            return json.dumps({
                "busiest_day": {"name": "d1", "quote": sample},
                "latest_night": {"name": "n1", "quote": sample},
            }, ensure_ascii=False)
        return json.dumps({
            "busiest_day": {"name": "整理今天待办的优先级", "quote": sample},
            "latest_night": {"name": "核对今天待办的先后顺序", "quote": sample},
        }, ensure_ascii=False)

    recovered = semantics.build(census, call=repair_once)
    blob = json.dumps(recovered, ensure_ascii=False)
    assert '"d1"' not in blob and '"n1"' not in blob
    assert recovered["busiest_day"]["name"] == "整理今天待办的优先级"
    assert recovered["busiest_day"]["quote"] == sample
    assert llm.stage_diagnostic(recovered)["fallback_reason"] is None

    def always_ids(_prompt: str, **_kwargs) -> str:
        return json.dumps({
            "busiest_day": {"name": "d1", "quote": sample},
            "latest_night": {"name": "n1", "quote": sample},
        }, ensure_ascii=False)

    fallback = semantics.build(census, call=always_ids)
    fallback_blob = json.dumps(fallback, ensure_ascii=False)
    assert '"d1"' not in fallback_blob and '"n1"' not in fallback_blob
    assert fallback["busiest_day"]["name"] != "d1"
    assert fallback["latest_night"]["name"] != "n1"
    assert fallback["busiest_day"]["quote"] == sample
    assert llm.stage_diagnostic(fallback)["fallback_reason"] is None


# ---------------------------------------------------------------- 15. angles normalization + project/night gates


def test_angles_normalizes_session_word_and_accepts_quoted_project_keyword() -> None:
    data = _daytime_angles_census()
    data["keywords"] = {"top": [{"word": "项目", "count": 9}], "phrases": []}
    letter = ("这一年你聊了很多会话，也把手里的小事一件件做完。\n\n"
              "有记录的日子是 140 天，最长连着 38 天，节奏一直很稳。")
    preview = "这一年你聊了很多会话，\n也把手里的小事一件件做完。"
    prompts = []

    def reply(prompt, **kwargs):
        prompts.append(prompt)
        result = {"letter": letter, "letter_preview": preview}
        if len(prompts) == 2:
            result = {key: text.replace("会话", "对话") for key, text in result.items()}
        return json.dumps(result, ensure_ascii=False)

    assert angles._letter_rejection_detail(letter, "zh", census=data) == ("banned", "会话")
    bundle = angles.build(data, "magazine", call=reply)
    assert len(prompts) == 2 and "[rejection: banned]" in prompts[1] and "会话" in prompts[1]
    assert bundle["letter"] == letter.replace("会话", "对话")
    assert bundle["engine"] == "llm"
    assert "会话" not in bundle["letter"] and "对话" in bundle["letter"]
    assert "会话" not in bundle["letter_preview"] and "对话" in bundle["letter_preview"]

    spans = angles._verified_prompt_quotes(data, angles._context_signals(None))
    assert "项目" in spans
    assert angles._project_claim_reason(
        "你提到「项目」一词，但这一年没有具名的项目被记录。", "zh", count=0) == ""
    assert angles._project_claim_reason(
        "你反复说「项目」，也在一点点把事情做完。", "zh", count=0, quote_pool=spans) == ""
    assert angles._project_claim_reason(
        "今年做了 3 个项目。", "zh", count=0, quote_pool=spans) != ""
    assert angles._project_claim_reason(
        "你说「今年做了 3 个项目」。", "zh", count=0, quote_pool=["项目"]) != ""
    assert angles._project_claim_reason("Project X shipped.", "zh", count=0) != ""


def test_angles_night_negation_and_truncated_semantic_repair_budget() -> None:
    data = _daytime_angles_census()
    for text in (
        "这一年未见夜间记录，白天把手里的事一件件做完。\n\n"
        "有记录的日子是 140 天，最长连着 38 天，节奏一直很稳。",
        "全年无夜间记录，白天把手里的事一件件做完。\n\n"
        "有记录的日子是 140 天，最长连着 38 天，节奏一直很稳。",
        "夜间占比为0%，都在白天把手里的事一件件做完。\n\n"
        "有记录的日子是 140 天，最长连着 38 天，节奏一直很稳。",
    ):
        assert angles._letter_ok(text, "zh", census=data), text
    assert angles._letter_rejection_reason(
        "这一年你常常凌晨三点还在改代码。\n\n有记录的日子是 140 天，最长连着 38 天。",
        "zh", census=data) == "night"

    good = ("这一年有记录的日子是 140 天，最长连着 38 天，节奏一直很稳。\n\n"
            "你把手里的事一件件做完，留下了很多真实的记录。")
    bad = ("这一年做了 5 个项目，留下不少记录。\n\n"
           "有记录的日子是 140 天，最长连着 38 天。")
    calls: list[str] = []

    def call(prompt: str, **_kwargs) -> str:
        calls.append(prompt)
        if len(calls) == 1:
            return json.dumps({"letter": bad}, ensure_ascii=False)
        if len(calls) == 2:
            return '{"letter":"截断'
        return json.dumps({"letter": good}, ensure_ascii=False)

    bundle = angles.build(data, "magazine", call=call)
    assert len(calls) == 3
    assert bundle["engine"] == "llm" and bundle["letter"] == good
    diag = llm.stage_diagnostic(bundle)
    assert diag["parse_result"] == "ok" and diag["fallback_reason"] is None


# ---------------------------------------------------------------- 9. narrative normalization + billing status


def test_narrative_normalizes_session_wording_and_keeps_honest_partial_billing() -> None:
    data = _angles_census(projects=1)
    out = narrative.build(
        data,
        call=lambda _p: json.dumps({"p2": {"agent_note": "这一年来回聊了很多轮会话，节奏一直很稳。"}},
                                   ensure_ascii=False),
    )
    assert "p2.agent_note" not in out["dropped"]
    assert "对话" in out["p2"]["agent_note"] and "会话" not in out["p2"]["agent_note"]
    assert narrative.self_check(out) == []

    partial_view = billing.present(
        _partial_tokens(),
        {"status": "partial", "available": False, "priced": False, "usd": 0.0,
         "unpriced_tokens": 0, "by_model": []},
        lang="zh", year=YEAR,
    )
    assert narrative.banned_hits("部分分项未上报", view=partial_view) == []
    partial_data = _angles_census(projects=1)
    partial_data["tokens"] = _partial_tokens()
    partial_data["cost"] = {"status": "partial", "available": False, "priced": False, "usd": 0.0,
                            "unpriced_tokens": 0, "by_model": []}
    partial_out = narrative.build(
        partial_data,
        call=lambda _p: json.dumps({"p2": {"agent_note": "部分分项未上报，已知记录仍然清楚。"}},
                                   ensure_ascii=False),
    )
    assert "p2.agent_note" not in partial_out["dropped"]
    assert "部分分项未上报" in partial_out["p2"]["agent_note"]

    complete_tokens = {
        "dimensions": {
            "input": {"value": 100, "reported": True, "available": True, "known_sum": 100,
                      "status": "reported", "records": 1},
            "cached_input": {"value": 0, "reported": True, "available": True, "known_sum": 0,
                             "status": "reported", "records": 1},
            "cache_write": {"value": 0, "reported": True, "available": True, "known_sum": 0,
                            "status": "reported", "records": 1},
            "output": {"value": 20, "reported": True, "available": True, "known_sum": 20,
                       "status": "reported", "records": 1},
            "total": {"value": 120, "reported": True, "available": True, "known_sum": 120,
                      "status": "reported", "records": 1},
        },
        "records": 1, "status": "reported",
    }
    complete_view = billing.present(
        complete_tokens,
        {"status": "priced", "available": True, "priced": True, "usd": 0.45,
         "unpriced_tokens": 0, "by_model": []},
        lang="zh", year=YEAR,
    )
    assert "未计价" in narrative.banned_hits("有未计价模型", view=complete_view)
    assert "未上报" in narrative.banned_hits("部分分项未上报", view=complete_view)


def test_narrative_project_conflict_masks_quotes_and_allows_zero_project_disclaimer() -> None:
    from pam.annual_report.types import PROJECT_IDENTITY_SCHEMA

    data = {"projects": {"count": 0, "identity_schema": PROJECT_IDENTITY_SCHEMA, "top": []}}
    assert narrative._project_copy_conflict("这一年没有具名的项目。", data) is False
    assert narrative._project_copy_conflict("今年推进了一个重要项目。", data) is True
    quote = "我只关心这个项目的最终交付结果，过程不用汇报了"
    assert narrative._project_copy_conflict(f"你总说「{quote}」", data, quote_pool=[quote]) is False
    assert narrative._project_copy_conflict(f"你总说{quote}", data, quote_pool=[quote]) is True


# ---------------------------------------------------------------- 10. themes verbatim digits + repair


def _themes_digit_census() -> dict:
    return {
        "schema": "pam.annual_report.census.v3", "year": YEAR, "language": "zh", "empty": False,
        "sessions": {"total": 100}, "scan": {"sessions": 100},
        "projects": {"count": 2, "top": [
            {"name": "Atlas", "sessions": 60, "quotes": ["把 2026 年的 12 个模块拆完再发版"]},
            {"name": "Phoenix", "sessions": 40, "quotes": ["回调重试要覆盖 3 次边界"]},
        ]},
        "prompt_pool": ["把 2026 年的 12 个模块拆完再发版", "回调重试要覆盖 3 次边界"],
        "keywords": {"top": []},
    }


def test_themes_allow_verbatim_sample_digits_and_repair_rejections() -> None:
    data = _themes_digit_census()
    valid = {"themes": [
        {"title": "2026 年度 12 个模块收尾", "summary": "围绕 2026 年的 12 个模块完成发版", "projects": [0]},
        {"title": "回调重试边界核对", "summary": "把回调重试的 3 次边界逐一核对", "projects": [1]},
    ]}
    accepted = themes.build(data, call=lambda _p: json.dumps(valid, ensure_ascii=False))
    assert accepted["engine"] == "llm"
    assert [row["title"] for row in accepted["themes"]] == ["2026 年度 12 个模块收尾", "回调重试边界核对"]
    accepted_diag = llm.stage_diagnostic(accepted)
    assert accepted_diag["accepted_slots"] == 2 and accepted_diag["fallback_reason"] is None

    fabricated = {"themes": [
        {"title": "2026 年度 999 个模块收尾", "summary": "围绕 2026 年的 999 个模块完成发版", "projects": [0]},
        {"title": "回调重试边界核对", "summary": "把回调重试的 3 次边界逐一核对", "projects": [1]},
    ]}
    calls: list[str] = []

    def recovering(prompt: str, **_kwargs) -> str:
        calls.append(prompt)
        return json.dumps(fabricated if len(calls) == 1 else valid, ensure_ascii=False)

    repaired = themes.build(data, call=recovering)
    assert len(calls) == 2
    assert repaired["engine"] == "llm"
    assert [row["title"] for row in repaired["themes"]] == ["2026 年度 12 个模块收尾", "回调重试边界核对"]
    assert "至少 2 条" in calls[1] and "数字" in calls[1]
    repaired_diag = llm.stage_diagnostic(repaired)
    assert repaired_diag["parse_result"] == "ok"
    assert repaired_diag["accepted_slots"] == 2 and repaired_diag["fallback_reason"] is None

    persistent: list[str] = []

    def always_bad(prompt: str, **_kwargs) -> str:
        persistent.append(prompt)
        return json.dumps(fabricated, ensure_ascii=False)

    failed = themes.build(data, call=always_bad)
    assert len(persistent) == 3
    assert failed["engine"] == "offline"
    failed_diag = llm.stage_diagnostic(failed)
    assert failed_diag["parse_result"] == "ok"
    assert failed_diag["accepted_slots"] == 0 and failed_diag["fallback_reason"] == "fact_rejected"


# ---------------------------------------------------------------- 11. scoped session counts + narrative repair


def _scoped_session_census() -> dict:
    data = _angles_census(projects=1)
    data["sessions"] = {"total": 200, "human": 120, "spawned": 80}
    data["agents"] = [
        {"id": "claude-code", "name": "Claude Code", "sessions": 120, "human": 120},
        {"id": "codex", "name": "Codex", "sessions": 80, "human": 0},
    ]
    data["models"] = [
        {"id": "claude-opus-4-5", "name": "Claude Opus 4.5", "sessions": 151, "share": 0.6},
        {"id": "claude-sonnet-4-5", "name": "Claude Sonnet 4.5", "sessions": 49, "share": 0.4},
    ]
    return data


def test_model_and_agent_scoped_session_counts_bind_strictly() -> None:
    data = _scoped_session_census()
    good_model = "主力模型是 Claude Opus 4.5，用于 151 个对话"
    assert narrative.fact_claim_reason(good_model, data) == ""
    checked = narrative.scrub({"lang": "zh", "p2": {"model_note": good_model}}, data,
                              anchor_numbers=True)
    assert "p2.model_note" not in checked["dropped"]
    assert checked["narrative"]["p2"]["model_note"] == good_model

    bad_model = "主力模型是 Claude Opus 4.5，用于 152 个对话"
    assert narrative.fact_claim_reason(bad_model, data)
    bad_checked = narrative.scrub({"lang": "zh", "p2": {"model_note": bad_model}}, data,
                                  anchor_numbers=True)
    assert "p2.model_note" in bad_checked["dropped"]
    assert bad_checked["narrative"]["p2"]["model_note"] != bad_model
    assert bad_model not in "\n".join(narrative.public_texts(bad_checked["narrative"]).values())

    for wrong in ("主力模型是 Claude Opus 4.5，用于 49 个对话",
                  "主力模型是 Claude Opus 4.5，用于 200 个对话",
                  "用于 151 个对话"):
        assert narrative.fact_claim_reason(wrong, data), wrong

    good_agent = "主力 Agent 是 Claude Code，用于 120 个对话"
    assert narrative.fact_claim_reason(good_agent, data) == ""
    assert narrative.fact_claim_reason("主力 Agent 是 Claude Code，用于 121 个对话", data)


def test_narrative_semantic_repair_recovers_and_stays_fail_closed() -> None:
    data = _scoped_session_census()
    angle = angles.build(data, "magazine")
    valid_headline = narrative.offline(data, lang="zh", angle=angle)["p2"]["headline"]
    bad_note = "主力模型是 Claude Opus 4.5，用于 152 个对话"
    good_note = "主力模型是 Claude Opus 4.5，用于 151 个对话"

    calls: list[tuple[str, dict]] = []

    def recovering(prompt: str, **kwargs) -> str:
        calls.append((prompt, kwargs))
        if len(calls) == 1:
            return json.dumps({"p2": {"headline": valid_headline, "model_note": bad_note}},
                              ensure_ascii=False)
        return json.dumps({"p2": {"model_note": good_note}}, ensure_ascii=False)

    built = narrative.build(data, call=recovering, angle=angle, lang="zh")
    assert len(calls) == 2
    assert calls[0][1].get("retries") is None
    assert calls[1][1].get("retries") == 0
    repair_prompt = calls[1][0]
    assert "p2.model_note" in repair_prompt
    assert "事实不符" in repair_prompt and "152" in repair_prompt
    assert "Claude Opus 4.5" in repair_prompt and "151" in repair_prompt
    assert "p2.model_note" not in built["dropped"]
    assert built["p2"]["model_note"] == good_note
    assert built["p2"]["headline"] == valid_headline
    diag = llm.stage_diagnostic(built)
    assert diag["parse_result"] == "ok"
    assert diag["accepted_slots"] == 2 and diag["fallback_reason"] is None

    persistent: list[str] = []

    def always_bad(prompt: str, **kwargs) -> str:
        persistent.append(prompt)
        if len(persistent) == 1:
            return json.dumps({"p2": {"headline": valid_headline, "model_note": bad_note}},
                              ensure_ascii=False)
        return json.dumps({"p2": {"model_note": bad_note}}, ensure_ascii=False)

    failed = narrative.build(data, call=always_bad, angle=angle, lang="zh")
    assert len(persistent) == 3
    assert "p2.model_note" in persistent[1] and "p2.model_note" in persistent[2]
    failed_diag = llm.stage_diagnostic(failed)
    assert failed_diag["parse_result"] == "ok"
    assert failed_diag["accepted_slots"] == 1
    assert failed_diag["fallback_reason"] == "fact_rejected"
    assert "p2.model_note" in failed["dropped"]
    assert failed["p2"]["model_note"] != bad_note
    public = "\n".join(narrative.public_texts(failed).values())
    assert bad_note not in public and "152" not in public
    html = render.render_html(data, failed, lang="zh")
    assert bad_note not in html and "用于 152 个对话" not in html


def test_codex_parser_records_user_times_for_latest_night(tmp_path):
    import json as _json
    from datetime import datetime, timezone
    from pam.annual_report.parsers import codex as ar_codex

    rollout = tmp_path / "rollout-late-night.jsonl"
    ts = datetime(2026, 12, 8, 3, 42, 0, tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    rows = [
        {"timestamp": ts, "type": "session_meta", "payload": {"id": "late-codex-1", "timestamp": ts, "cwd": str(tmp_path), "originator": "codex_cli_rs"}},
        {"timestamp": ts, "type": "turn_context", "payload": {"turn_id": "t1", "cwd": str(tmp_path), "model": "gpt-5.2"}},
        {"timestamp": ts, "type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "凌晨三点四十还在查缓存一致性问题"}]}},
    ]
    rollout.write_text("\n".join(_json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    sessions = ar_codex.parse(None, rollout, year=2026, tz=timezone.utc)
    assert len(sessions) == 1
    assert len(sessions[0].user_texts) == 1
    assert len(sessions[0].user_times) == 1
    assert sessions[0].user_times[0] == datetime(2026, 12, 8, 3, 42, 0, tzinfo=timezone.utc).timestamp()


def test_json_only_system_avoids_literal_brace_first_char_trigger():
    """JSON_ONLY_SYSTEM 不含触发 Qwen3.8 非思考模式提前 EOS 的字面量「第一个字符必须是 {」。"""
    from pam.annual_report import llm

    assert "第一个字符必须是 {" not in llm.JSON_ONLY_SYSTEM
    assert "JSON" in llm.JSON_ONLY_SYSTEM


def test_narrative_busiest_day_tokens_across_comma_but_global_stays_total():
    """最忙日单句逗号后的 Token 绑定到 busiest_day.tokens；全局口径仍按 tokens.total 校验。"""
    from pam.annual_report import narrative

    census = {
        "year": 2026,
        "language": "zh",
        "sessions": {"total": 14, "human": 14, "spawned": 0},
        "tokens": {"total": 53040, "fresh_input": 50000, "output": 3040,
                   "complete": True, "available": True, "sources_complete": True},
        "activity": {"days_active": 4, "busiest_day": {"date": "2026-03-03", "sessions": 4, "turns": 4, "tokens": 15280}},
    }
    assert narrative.fact_claim_reason("最忙日 2026-03-03，4 轮对话，15280 tokens", census) == ""
    assert narrative.fact_claim_reason("2026-03-03 是最高活跃日，当天产生 4 轮对话，消耗 15280 tokens。", census) == ""
    assert narrative.fact_claim_reason("最忙日 2026-03-03，全年总计 15280 tokens", census) != ""


def test_narrative_global_session_count_not_misbound_to_earlier_agent_codex_p1():
    """Codex P1 #1：前分句提到单个 Agent，后分句写「整个产品记录了 120 次对话」绝不能绑到单 Agent 的 120。"""
    from pam.annual_report import narrative

    census = {
        "year": 2026,
        "language": "zh",
        "sessions": {"total": 200, "human": 200, "spawned": 0},
        "agents": [
            {"id": "claude", "name": "Claude Code", "sessions": 120, "human": 120},
            {"id": "codex", "name": "Codex", "sessions": 80, "human": 80},
        ],
    }
    bad = narrative.fact_claim_reason("Claude Code 很常用，整个产品记录了 120 次对话。", census)
    assert bad != "", "global total 120 != 200 must be rejected"
    ok = narrative.fact_claim_reason("Claude Code 很常用，整个产品记录了 200 次对话。", census)
    assert ok == ""


def test_themes_digits_require_context_binding_codex_p1():
    """Codex P1 #2：样本里的「重试 3 次」不能放行无关数字说法「完成 3 个模块」；带锚定上下文的 protocol version 3 合法。"""
    from pam.annual_report import themes

    census_zh = {
        "projects": {"count": 0, "top": []},
        "prompt_pool": ["回调超时后自动重试 3 次再告警"],
    }
    corpus_zh = themes._allowed_theme_digit_corpus(census_zh, [])
    assert not themes._theme_digits_supported("全年完成 3 个模块的重构", corpus_zh)
    assert themes._theme_digits_supported("超时自动重试 3 次的告警排查", corpus_zh)

    census_en = {
        "projects": {"count": 1, "top": [{"name": "RelayCore"}]},
        "prompt_pool": ["Write a migration note for RelayCore protocol version 3 and 500 concurrent clients"],
    }
    corpus_en = themes._allowed_theme_digit_corpus(census_en, [])
    assert themes._theme_digits_supported("RelayCore protocol version 3 migration", corpus_en)
    assert themes._theme_digits_supported("Latency profile under 500 concurrent clients", corpus_en)
    assert not themes._theme_digits_supported("Shipped 3 new services this quarter", corpus_en)


def test_angles_english_unrelated_negation_cannot_mask_night_claim_codex_p1():
    """Codex P1 #3：无关的英文否定（no regrets）绝不能掩盖后半句的正向夜间主张。"""
    from pam.annual_report import angles

    assert angles._letter_night_claim_present(
        "I have no regrets and the late-night sessions became a steady rhythm this year."
    ) is True
    assert angles._letter_night_claim_present("There were no late-night records this year.") is False
    assert angles._letter_night_claim_present("You worked during regular hours without any late-night sessions.") is False
    assert angles._letter_night_claim_present("Zero overnight sessions were logged.") is False


def test_privacy_card_regex_ignores_float_fractional_tails_keeps_real_cards():
    """_CARD 忽略 JSON 浮点小数尾数（如 0.3333333333333333），同时继续拦真实 16-19 位卡号。"""
    from pam.annual_report import privacy

    assert privacy._CARD.findall('{"share": 0.3333333333333333}') == []
    assert privacy._CARD.findall("卡号 6222021234567890") == ["6222021234567890"]


def test_codex_delta_five_edge_cases():
    """覆盖 Codex 增量复审指出的 5 处边界反例。"""
    from pam.annual_report import angles, narrative, themes

    # 1. 新名词主语「数据集有 120 次对话」绝不能继承前分句单 Agent；纯省略主语续写可继承
    c_sess = {
        "year": 2026,
        "language": "zh",
        "sessions": {"total": 200, "human": 200, "spawned": 0},
        "agents": [
            {"id": "claude", "name": "Claude Code", "sessions": 120, "human": 120},
            {"id": "codex", "name": "Codex", "sessions": 80, "human": 80},
        ],
    }
    assert narrative.fact_claim_reason("Claude Code 很常用，数据集有 120 次对话。", c_sess) != ""
    assert narrative.fact_claim_reason("Claude Code 很常用，120 次对话。", c_sess) == ""
    assert narrative.fact_claim_reason("Claude Code 很常用，跑了 120 次对话。", c_sess) == ""

    # 2. 英文 overall/total 词边界生效，不能被同句 busiest day 吞掉
    c_tok = {
        "year": 2026,
        "language": "en",
        "sessions": {"total": 20, "human": 20, "spawned": 0},
        "tokens": {"total": 50000, "fresh_input": 45000, "output": 5000,
                   "complete": True, "available": True, "sources_complete": True},
        "activity": {"days_active": 5, "busiest_day": {"date": "2026-04-28", "sessions": 2, "turns": 2, "tokens": 10000}},
    }
    assert narrative.fact_claim_reason("Busiest day: 10,000 tokens, overall 10,000 tokens.", c_tok) != ""
    assert narrative.fact_claim_reason("Busiest day: 10,000 tokens, overall 50,000 tokens.", c_tok) == ""

    # 3. themes v3 vs v4 复合词元必须拦截（不能因为 _DIGITS 漏扫而放行 v4）
    corp_v3 = themes._allowed_theme_digit_corpus({"projects": {"count": 0, "top": []}, "prompt_pool": ["使用 v3 接口联调"]}, [])
    assert themes._theme_digits_supported("使用 v3 接口联调", corp_v3)
    assert not themes._theme_digits_supported("使用 v4 接口联调", corp_v3)

    # 4. themes 数字边界：12 个模块绝不能放行 2 个模块
    corp_12 = themes._allowed_theme_digit_corpus({"projects": {"count": 0, "top": []}, "prompt_pool": ["本周完成 12 个模块排查"]}, [])
    assert themes._theme_digits_supported("完成 12 个模块排查", corp_12)
    assert not themes._theme_digits_supported("完成 2 个模块排查", corp_12)

    # 5. angles 英文习语 "wasted no time during the late-night sessions" 绝不能误判成无夜间主张
    assert angles._letter_night_claim_present(
        "You wasted no time during the late-night sessions you logged this year."
    ) is True
    assert angles._letter_night_claim_present("You never logged any late-night sessions.") is False
    assert angles._letter_night_claim_present("There were no logged late-night records.") is False


def test_persona_v3_and_hardware_v3_english_cards_have_zero_cjk_labels():
    """英文年报（lang=en）第 4/5 屏的标题、副标题与指标标签必须全英文，禁止混入中文。"""
    import re
    from pam.annual_report import hardware_v3, persona_v3

    census = {
        "year": 2026,
        "language": "en",
        "sessions": {"total": 48, "human": 48, "spawned": 0},
        "tokens": {"total": 1_140_000, "complete": True, "available": True, "sources_complete": True},
        "agents": [
            {"id": "codex", "name": "Codex", "sessions": 32, "human": 32},
            {"id": "cursor", "name": "Cursor", "sessions": 16, "human": 16},
        ],
        "models": [
            {"id": "gpt-5.2", "name": "GPT-5.2", "sessions": 32},
            {"id": "claude-opus-4.5", "name": "Claude Opus 4.5", "sessions": 16},
        ],
        "activity": {"days_active": 48, "streak_days": 1, "night_share": 0.0, "weekend_share": 0.2},
        "projects": {"count": 2, "top": [{"name": "RelayCore", "sessions": 30}, {"name": "ShellKit", "sessions": 18}]},
        "persona_signals": {"same_project_tool_switches": 30},
    }
    p_en = persona_v3.build_persona(census, lang="en")
    h_en = hardware_v3.build_hardware(census, lang="en")
    cjk = re.compile(r"[\u4e00-\u9fff]")
    for field in (p_en["name"], p_en["line"], p_en["copy"], *(x for row in p_en["facts"] for x in row)):
        assert not cjk.search(field), f"CJK leaked into EN persona_v3: {field!r}"
    for field in (h_en["title"], h_en["panel_title"], h_en["lead"], h_en["body"], *(x for row in h_en["facts"] for x in row)):
        assert not cjk.search(field), f"CJK leaked into EN hardware_v3: {field!r}"


def test_codex_final_three_edge_cases():
    """覆盖 Codex 终审指出的 3 处剩余边界：预设型英文夜间否定、左侧动词误放行数字、EN 本地硬件卡无标签与 lead 宽度。"""
    import re
    from pam.annual_report import angles, hardware_v3, persona_v3, themes

    assert angles._letter_night_claim_present(
        "Not a single late-night session you logged this year went to waste."
    ) is True
    assert angles._letter_night_claim_present("Not a single late-night session was logged this year.") is False
    assert angles._letter_night_claim_present("There were no late-night records this year.") is False

    corp = themes._allowed_theme_digit_corpus(
        {"projects": {"count": 0, "top": []}, "prompt_pool": ["完成 3 次重试后再上报"]}, []
    )
    assert not themes._theme_digits_supported("完成 3 个模块的重构", corp)
    assert themes._theme_digits_supported("完成 3 次重试的告警排查", corp)

    cjk = re.compile(r"[\u4e00-\u9fff]")
    local = {
        "device_model": "NVIDIA GeForce RTX PRO 6000 Blackwell Workstation",
        "stats_range": "2026-01 to 2026-12",
        "active_days": 18,
        "tasks": [{"start": 1000, "end": 4600}],
    }
    hw = hardware_v3.build_hardware({"year": 2026, "language": "en"}, local_hardware=local, lang="en")
    assert hw["mode"] == "local"
    assert persona_v3.fullwidth_len(hw["lead"]) <= hardware_v3.HARDWARE_LEAD_MAX_WIDTH
    for field in (hw["title"], hw["lead"], hw["panel_title"], hw["body"], *(x for row in hw["facts"] for x in row)):
        assert not cjk.search(field), f"CJK leaked into EN local hardware_v3: {field!r}"
