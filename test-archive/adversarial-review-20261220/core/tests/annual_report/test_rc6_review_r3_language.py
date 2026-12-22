"""RC6 第三轮 W25/W26：单位/同义词、工具主体、逐条 evidence、最忙日与专名来源回归。"""
from __future__ import annotations

import pytest

from pam.annual_report import localization
from pam.annual_report.narrative import fact_claim_reason, language_allow_terms
from tests.annual_report.test_rc6_review_language import _census, _semantic


def test_r2_18_units_and_conversation_synonyms_are_bound_to_the_right_totals() -> None:
    c = _census("en")
    assert fact_claim_reason("全年用掉 420 万 Token。", c)  # 万换算后是 4.2M，不是 2.45B
    assert fact_claim_reason("全年用掉 2.45B Token。", c) == ""
    assert fact_claim_reason("You had 210 conversations.", c)  # 对话是同义指标，不能借活跃天数
    assert fact_claim_reason("You had 420 conversations.", c) == ""


def test_r2_18_named_agent_uses_its_own_sessions_not_the_whole_year() -> None:
    c = _census("en")
    assert fact_claim_reason("今年 Claude Code 跑了 420 个对话。", c)
    assert fact_claim_reason("今年 Claude Code 跑了 300 个对话。", c) == ""


def test_r2_18_every_claim_needs_its_own_evidence_and_project_top_is_not_total() -> None:
    c = _census("en")
    sentence = "全年 420 个对话，2.45B Token。"
    assert fact_claim_reason(sentence, c, evidence=["sessions.total"])
    assert fact_claim_reason(sentence, c, evidence=["tokens.total"])
    assert fact_claim_reason(sentence, c, evidence=["sessions.total", "tokens.total"]) == ""
    assert fact_claim_reason("全年有 7 个项目。", c, evidence=["projects.top.count"])
    assert fact_claim_reason("全年有 7 个项目。", c, evidence=["projects.count"]) == ""


def test_r2_18_busiest_day_cannot_borrow_the_last_day() -> None:
    c = _census("en")
    assert fact_claim_reason("最忙的一天是 12 月 16 日。", c, evidence=["activity.last_day"])
    assert fact_claim_reason("最忙的一天是 12 月 14 日。", c, evidence=["activity.busiest_day.date"]) == ""


@pytest.mark.parametrize("text", ["非常努力。", "我做了很多工作。", "You did great 非常努力。"])
def test_r2_20_unknown_chinese_is_not_guessed_as_a_proper_noun(text: str) -> None:
    assert localization.field_language_ok(text, "en") is False


def test_r2_20_allowed_terms_are_only_real_names_or_quotes() -> None:
    c = _census("en")
    terms = language_allow_terms(c)
    assert "薪酬复核" in terms and "星河 Studio" in terms and "Claude Code" in terms
    assert localization.field_language_ok("Most work happened in 薪酬复核 across 420 sessions.", "en", allowed_terms=terms)
    assert localization.field_language_ok("I worked on 星河 Studio with Claude Code this year.", "en", allowed_terms=terms)
    assert not localization.field_language_ok("Most work happened in 非常努力 across 420 sessions.", "en", allowed_terms=terms)
