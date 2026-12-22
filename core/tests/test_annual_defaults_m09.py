"""M09：年报 Y01/Y02/Y03 敏感默认值显式化回归（不改变业务结果与隐私/账单校验）。"""
from __future__ import annotations

import inspect

import pytest

from pam.annual_report import census, narrative, rpc


def _minimal_census() -> dict:
    return {
        "schema": "pam.annual_report.census/1",
        "year": 2026, "language": "zh", "empty": False,
        "tokens": {"total": 2450000000, "input_ratio": 0.9973, "output_ratio": 0.0027},
        "cost": {"usd": 1234.5, "currency": "USD"},
        "sessions": {"human": 190, "spawned": 230, "total": 420},
        "projects": {"count": 0, "excluded": 0, "passersby": 0, "unnamed": 0, "top": []},
    }


def _default(func, name):
    return inspect.signature(func).parameters[name].default


def test_annual_sensitive_defaults_are_required():
    assert _default(census._PromptText.__new__, "event_ids") is inspect.Parameter.empty
    assert _default(census._push_prompt, "event_id") is inspect.Parameter.empty
    assert _default(narrative._select_slot_text, "ctx") is inspect.Parameter.empty
    assert _default(narrative._scrub_p5_field, "ctx") is inspect.Parameter.empty
    assert _default(rpc._themes_of, "ctx") is inspect.Parameter.empty
    assert _default(rpc._narrative_of, "ctx") is inspect.Parameter.empty

    with pytest.raises(TypeError):
        census._PromptText("把项目口径重新算一遍")
    with pytest.raises(TypeError):
        census._push_prompt([], {}, "把项目口径重新算一遍")
    with pytest.raises(TypeError):
        narrative._select_slot_text("p1", "headline", {}, {}, "zh")
    with pytest.raises(TypeError):
        narrative._scrub_p5_field({}, "card_badge", {}, [], "p5.card_badge")
    with pytest.raises(TypeError):
        rpc._themes_of({}, None, {})
    with pytest.raises(TypeError):
        rpc._narrative_of({}, angle=None, call=None, semantic={}, themes={}, lang="zh")


def test_prompt_text_event_ids_explicit_and_dedup_preserved():
    pool: list[str] = []
    seen: dict[str, census._PromptText] = {}
    text = "把项目口径重新算一遍"
    census._push_prompt(pool, seen, text, event_id="e1")
    census._push_prompt(pool, seen, text, event_id="e2")
    assert len(pool) == 1
    assert pool[0].event_ids == {"e1", "e2"}
    # 显式空事件键不增加事件归属；同一文本仍按去重口径只占一行
    census._push_prompt(pool, seen, text, event_id="")
    assert pool[0].event_ids == {"e1", "e2"}
    census._push_prompt(pool, seen, "这一年跑了很多项目", event_id="")
    assert len(pool) == 2
    assert pool[1].event_ids == set()


def test_select_slot_text_with_none_ctx_builds_context_and_validates(monkeypatch):
    data = _minimal_census()
    facts = narrative._facts(data, "zh")
    real_ctx = narrative._slot_context(data, "zh")
    assert narrative._select_slot_text("p1", "headline", facts, data, "zh", ctx=None) == \
        narrative._select_slot_text("p1", "headline", facts, data, "zh", real_ctx)

    monkeypatch.setattr(narrative, "_candidate_texts", lambda *a, **k: ["AI 分身"])
    assert narrative._select_slot_text("p1", "headline", facts, data, "zh", ctx=None) == ""
    monkeypatch.setattr(narrative, "_candidate_texts", lambda *a, **k: ["共消耗 999999 个 Token"])
    assert narrative._select_slot_text("p1", "headline", facts, data, "zh", ctx=None) == ""


def test_scrub_p5_field_with_none_ctx_builds_bill_context(monkeypatch):
    data = _minimal_census()
    calls: list[tuple[dict, str]] = []
    real_slot_context = narrative._slot_context

    def fake_slot_context(census_doc: dict, lang: str) -> dict:
        calls.append((census_doc, lang))
        ctx = real_slot_context(census_doc, lang)
        ctx["tokens_ok"] = False
        return ctx

    monkeypatch.setattr(narrative, "_slot_context", fake_slot_context)
    dropped: list[str] = []
    refused: list[tuple[str, str]] = []
    out = narrative._scrub_p5_field(
        {"card_badge": "共消耗 12 Token"}, "card_badge", {"card_badge": ""},
        dropped, "p5.card_badge", "zh", ctx=None, census=data,
        refuse=lambda slot, why: refused.append((slot, why)),
    )
    assert calls == [(data, "zh")]
    assert out == ""
    assert refused == [("p5.card_badge", "账单不完整却声明精确 Token 或金额")]


def test_rpc_derived_helpers_accept_explicit_none_ctx():
    data = _minimal_census()
    themes, _ = rpc._themes_of(data, None, {}, ctx=None)
    assert isinstance(themes, dict) and "themes" in themes
    out = rpc._narrative_of(data, angle=None, call=None, semantic={}, themes=themes,
                            lang="zh", ctx=None)
    assert isinstance(out, dict) and "p1" in out
