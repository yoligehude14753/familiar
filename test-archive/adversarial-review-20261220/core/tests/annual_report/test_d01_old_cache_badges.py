# D-01 followup：旧缓存 / 同语言换视角 / 模型复述旧标签的回归。
# 口径：20+1（Claude Code 20 次、Familiar 1 次）是两款实际 Agent；新口径给不出标签时，
# 旧 badges / state.labels / narrative.labels / labels_note 都不得回流，也不为重算标签重扫。
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from pam.annual_report import badges, narrative as nar, rpc
from tests.annual_report.test_badges_v33 import census as synthetic_census
from tests.annual_report.test_rc6_review_publish_share import install_offline_pipeline


def _stale_label(language: str) -> dict:
    return {
        "id": "steady_calm_focus",
        "label": "专一党" if language == "zh" else "Single-Agent Loyalist",
        "desc": ("本次读到的记录里有 1 款 Agent" if language == "zh"
                 else "1 AI agent in the records read"),
        "tier": "",
        "metric": 1.0,
    }


def _stale_note(language: str, *, with_regular: bool) -> str:
    if language == "zh":
        return "白昼匠人：规律作息、专一党" if with_regular else "专一党"
    return ("Daylight Craftsman: Regular Hours, Single-Agent Loyalist"
            if with_regular else "Single-Agent Loyalist")


def _expected_note_label(language: str) -> str:
    return "规律作息" if language == "zh" else "Regular Hours"


def _write_20_plus_1_low_board(census: dict, language: str, *, night_share: float) -> None:
    """把已落盘 census 改成 20+1 的轻量盘，保留 scan / projects 缓存校验元数据。"""
    census["language"] = language
    census["agents"] = [
        {"id": "claude", "name": "Claude Code", "sessions": 20, "human": 20,
         "tokens": 2_100_000, "usd": 1.0, "share": 0.95},
        {"id": "familiar", "name": "Familiar", "sessions": 1, "human": 1,
         "tokens": 100_000, "usd": 0.0, "share": 0.05},
    ]
    census["sessions"] = {"human": 21, "spawned": 0, "total": 21, "with_usage": 21, "estimated": 0}
    census["tokens"] = {
        "input": 600_000, "cached_input": 1_000_000, "cache_write": 200_000, "output": 483_510,
        "total": 2_283_510, "input_ratio": 0.60, "output_ratio": 0.40,
        "cache_hit_ratio": 0.50, "new_input_ratio": 0.10,
    }
    census["cost"] = {
        "usd": 3.28, "cache_savings_usd": 1.0, "raw_cost_usd": 5.0,
        "currency": "USD", "by_model": [],
    }
    activity = dict(census.get("activity") if isinstance(census.get("activity"), dict) else {})
    activity.update({
        "days_active": 21, "streak_days": 2,
        "night_share": night_share, "night_sessions": 1 if night_share < 0.05 else 2,
        "weekend_share": 0.20, "weekend_days": 5,
        "median_active_day_sessions": 1, "subagent_ratio": 0.0, "subagent_sessions": 0,
        "busiest_day": {"date": "2026-12-14", "sessions": 3, "tokens": 100_000, "project": "Atlas"},
        "latest_night": None,
    })
    census["activity"] = activity


def _seed_old_cache(app, monkeypatch, language: str, *, night_share: float) -> tuple[dict, str]:
    """先出一份可复用缓存，再把其中统计明细改成 20+1、派生标签改成旧口径。"""
    pipeline = install_offline_pipeline(monkeypatch)
    app.cfg.language = language
    initial = rpc.generate(app)
    assert initial["ok"] is True and pipeline["scans"] == 1

    saved = rpc.load_state(app)
    _write_20_plus_1_low_board(saved["census"], language, night_share=night_share)
    stale = _stale_label(language)
    saved["census"]["badges"] = [dict(stale)]
    saved["labels"] = [dict(stale)]
    saved["language"] = language
    old_narrative = saved["narrative"]
    old_narrative["labels"] = [dict(stale)]
    old_narrative["p4"]["labels_note"] = _stale_note(language, with_regular=night_share < 0.05)
    saved["narrative"] = old_narrative
    rpc.save_state(app, saved)
    return pipeline, initial["artifact_id"]


def _artifact_html(app, artifact_id: str) -> str:
    return app.ws.path(app.artifacts._live(artifact_id)["path"]).read_text(encoding="utf-8")


@pytest.mark.parametrize("language", ["zh", "en"])
def test_old_cache_generate_recomputes_badges_before_prompt_and_clears_old_label(
        app, monkeypatch, language: str):
    """旧缓存生成：不重扫；提示词只带新标签，模型照搬旧标签名不能回流。"""
    pipeline, artifact_id = _seed_old_cache(app, monkeypatch, language, night_share=0.02)
    stale = _stale_label(language)
    old_note = _stale_note(language, with_regular=True)
    allowed_note_label = _expected_note_label(language)
    prompts: list[str] = []

    def model_call(prompt: str, **_kw):
        prompts.append(prompt)
        if "p4.labels_note" in prompt and "唯一事实源" in prompt:
            return json.dumps({"lang": language, "p4": {"labels_note": old_note}}, ensure_ascii=False)
        return None

    monkeypatch.setattr(rpc, "_caller_for", lambda module, app=None: rpc._Caller(
        SimpleNamespace(call=model_call), module))

    out = rpc.generate(app)

    assert out["ok"] is True and pipeline["scans"] == 1, "复用旧缓存重算标签不得重扫"
    state = rpc.load_state(app)
    assert [row["id"] for row in out["labels"]] == ["steady_calm"]
    assert state["narrative"]["labels"] == out["labels"]
    assert state["narrative"]["p4"]["labels_note"] == ""
    assert "p4.labels_note" in state["narrative"]["dropped"]
    assert ("2026，你在 2 个 AI Agent 上一共烧了 2.28M Token" if language == "zh"
            else "2026: you burned 2.28M tokens across 2 AI agents") == state["narrative"]["p1"]["headline"]

    narrative_prompts = [p for p in prompts if "p4.labels_note" in p and "唯一事实源" in p]
    assert narrative_prompts, "模型应当真的收到叙事提示词"
    sent = "\n".join(prompts)
    for stale_text in (stale["label"], stale["desc"], old_note, "横跨 11 款 AI Agent"):
        assert stale_text not in sent, "旧标签描述不能流入模型输入"
    assert allowed_note_label in narrative_prompts[0], "切片里应带本轮重算后的新标签"

    assert state["census"]["badges"] == out["labels"]
    assert state["labels"] == out["labels"]
    assert state["narrative"]["labels"] == out["labels"]
    assert state["narrative"]["p4"]["labels_note"] == ""
    assert state["meta"]["census"]["reused"] is True
    assert state["meta"]["census"]["rescanned"] is False
    html = _artifact_html(app, out["artifact_id"])
    for stale_text in (stale["label"], stale["desc"], old_note):
        assert stale_text not in html


@pytest.mark.parametrize("language", ["zh", "en"])
def test_old_cache_same_language_reangle_recomputes_empty_badges_without_rescan(
        app, monkeypatch, language: str):
    """同语言换视角也要用现有明细重算标签；新 badges=[] 必须覆盖非空旧 state.labels。"""
    pipeline, artifact_id = _seed_old_cache(app, monkeypatch, language, night_share=0.06)
    stale = _stale_label(language)
    old_note = _stale_note(language, with_regular=False)
    assert rpc.load_state(app)["labels"], "反证：旧缓存里的 labels 非空"

    out = rpc.reangle(app, angle="roast")

    assert out["ok"] is True and out["artifact_id"] == artifact_id and out["angle"] == "roast"
    assert pipeline["scans"] == 1, "换视角绝不重扫"
    assert out["labels"] == []
    state = rpc.load_state(app)
    assert state["narrative"]["labels"] == []
    assert state["narrative"]["p4"]["labels_note"] == ""
    assert "2026" in state["narrative"]["p1"]["headline"]
    assert state["labels"] == [] and state["census"]["badges"] == []
    assert state["narrative"]["labels"] == []
    assert state["narrative"]["p4"]["labels_note"] == ""
    assert state["meta"]["census"]["reused"] is True
    assert state["meta"]["census"]["rescanned"] is False
    html = _artifact_html(app, artifact_id)
    for stale_text in (stale["label"], stale["desc"], old_note):
        assert stale_text not in html


@pytest.mark.parametrize("language", ["zh", "en"])
def test_narrative_rejects_stale_labels_and_note_and_keeps_grounded_single_agent(
        language: str):
    """叙事直调也守门：旧 census.badges 不入 prompt；旧 labels/note 清掉，单款真标签保留。"""
    stale = _stale_label(language)
    stale_note = _stale_note(language, with_regular=True)
    expected_label = _expected_note_label(language)

    board = synthetic_census(language=language, agent_sessions=(20, 1), night_share=0.02)
    board["badges"] = [dict(stale)]
    board["archetype"] = {"id": "DAYLIGHT_CRAFTSMAN", "name": "白昼匠人" if language == "zh" else "Daylight Craftsman"}
    fresh = badges.labels(board)
    assert [row["id"] for row in fresh] == ["steady_calm"]
    assert nar.offline(board, lang=language)["labels"] == nar._label_rows(board, language) == fresh
    assert nar.slices(board)["archetype"]["badges"][0]["label"] == expected_label
    prompt = nar.prompt(board, lang=language)
    assert stale["label"] not in prompt and stale["desc"] not in prompt
    assert expected_label in prompt

    built = nar.build(board, lang=language, call=lambda _p: json.dumps({
        "lang": language, "labels": [stale], "p4": {"labels_note": stale_note}}, ensure_ascii=False))
    assert built["labels"] == fresh
    assert built["p4"]["labels_note"] == ""
    assert "p4.labels_note" in built["dropped"]
    checked = nar.scrub({"lang": language, "labels": [stale],
                         "p4": {"labels_note": stale_note}}, board)
    assert checked["narrative"]["labels"] == fresh
    assert checked["narrative"]["p4"]["labels_note"] == ""
    assert "labels[0]" in checked["dropped"] and "p4.labels_note" in checked["dropped"]

    empty_board = synthetic_census(language=language, agent_sessions=(20, 1), night_share=0.06)
    empty_board["badges"] = [dict(stale)]
    empty_board["archetype"] = {"id": "DAYLIGHT_CRAFTSMAN", "name": "x"}
    assert nar.offline(empty_board, lang=language)["labels"] == []
    assert nar.slices(empty_board)["archetype"]["badges"] == []
    cleared = nar.scrub({"lang": language, "labels": [stale],
                         "p4": {"labels_note": stale["label"]}}, empty_board)
    assert cleared["narrative"]["labels"] == [] and cleared["narrative"]["p4"]["labels_note"] == ""

    single = synthetic_census(language=language, agent_sessions=(4,), night_share=0.02)
    single_labels = badges.labels(single)
    assert [row["id"] for row in single_labels] == ["steady_calm", "steady_calm_focus"]
    single_note = ("规律作息、专一党" if language == "zh"
                   else "Regular Hours, Single-Agent Loyalist")
    kept = nar.scrub({"lang": language, "labels": single_labels,
                      "p4": {"labels_note": single_note}}, single)
    assert kept["narrative"]["labels"] == single_labels
    assert kept["narrative"]["p4"]["labels_note"] == single_note
    assert "p4.labels_note" not in kept["dropped"]
