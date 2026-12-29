"""英文年报的事实切片、语言修订与 P6 日期回归。
在 core 下运行 python -m pytest tests/annual_report/test_r11a_en_reliability.py。
复用年报样本和本机 Chromium，模型返回值用现场失败片段驱动。
"""
import copy
import json
import logging
from html import escape

import pytest

from pam.annual_report import angles, llm, localization, narrative, render
from tests.annual_report.test_angles_english import census
from tests.annual_report.test_narrative_v33 import _d02_g2_census

WORDS = ("回复", "文件", "任务", "部署", "设备", "先读", "工作目录", "用户")
MESSAGES = (
    "不行，你的翻译还是不完全，理论上你要尽可能的翻译掉所有有实意的文本。",
    "你完整任务的质量太低了，做的也太简单了",
    "先确保全量翻译，然后再改排版",
)
LIST = "Typical keywords in your prompts included 回复，文件，任务，部署，设备，先读，工作目录，and 用户."
SPLICE = 'You wrote "不行，你的翻译还是不完全...你完整任务的质量太低了，做的也太简单了".'
OPENING = "Across 280 active days, you kept coming back to the wording until each line made sense."
FIXED = OPENING + ' You wrote "先确保全量翻译，然后再改排版".'


def _board():
    data = census(pool=MESSAGES)
    data["quotes"] = list(MESSAGES)
    data["keywords"] = {"top": [{"word": w, "count": 7} for w in WORDS]}
    data["activity"]["busiest_day"]["date"] = "2026-12-28"
    return data


def _narrative_prompts(data):
    return (narrative.prompt(data, "en"), narrative._narrative_repair_prompt(data, "en"),
            narrative._narrative_semantic_repair_prompt(data, "en", [{"slot": "p1.headline"}]))


def test_english_initial_and_repair_facts_do_not_offer_raw_keyword_lists():
    data = _board()
    data["projects"]["top"][0]["name"] = "绣球花园"
    original = copy.deepcopy(data)
    ctx = angles._context_signals(None)
    themes = {"prompts": [{"phrase": "旧统计短语"}, {"text": "先看看版式，再调整字号"}]}
    first = angles.prompt(data, "magazine", themes=themes)
    assert "旧统计短语" not in first and "先看看版式，再调整字号" in first
    repair = angles._repair_prompt(data, "magazine", {}, None, ctx)
    assert first.count("2026-12-28, 1,394 sessions") == 2  # P3 和事实块
    assert "2026-12-28, 1,394 sessions" in repair
    for text in (first, repair):
        assert "个对话" not in text and '"keywords"' not in text
    for text in (first, repair, *_narrative_prompts({**data, "language": "zh"})):
        assert "工作目录" not in text and "部署" not in text
        assert "绣球花园" in text and MESSAGES[2] in text
        assert "Never list Chinese keywords" in text and "paired double quotes" in text
        assert "Never splice passages with ... or …" in text
    assert "keywords" not in narrative.slices(data)
    assert data == original
    zh = {**data, "language": "zh"}
    assert "工作目录" in angles.prompt(zh, "magazine") and "工作目录" in narrative.prompt(zh, "zh")


def test_keep_english_keywords_but_exclude_mixed_and_extended_han():
    data = _board()
    data["keywords"]["top"] = [{"word": w, "count": 4} for w in ("发布API", "𠮷", "testing")]
    cut = angles._slice(data, "magazine", angles._facts(data, {}, None))
    assert cut["facts"]["keywords"] == ["testing"] and "keywords" in cut["available"]
    assert narrative.slices(data)["keywords"] == [{"word": "testing", "count": 4}]


def test_english_prompt_uses_localized_product_labels_for_unnamed_rows():
    data = _d02_g2_census()
    data["activity"]["latest_night"] = {"project_unnamed": True, "project": narrative.UNNAMED_PROJECT_LABEL}
    for text in _narrative_prompts(data):
        assert "Everyday, unclassified" in text
        assert "Claude Code 里的日常" not in text
        assert f'"unnamed_label":"{narrative.UNNAMED_PROJECT_LABEL}"' not in text
    assert "2026-04-16, 1 session\"" in angles.prompt({**data, "language": "en"}, "magazine")


def test_repair_preserves_exact_punctuation_in_prior_quotes_and_chinese_project_names():
    quote = "先确保全量翻译,然后再改排版"
    project = "花园,小路"
    data = census(pool=(quote,))
    data["projects"]["top"].append({"name": project, "sessions": 1})
    headline = f'You said "{quote}" during our review.'
    pages = narrative.build(data, lang="en", angle={"skin": "magazine"},
                            call=lambda *_a, **_kw: {"p1": {"headline": headline}})
    assert pages["p1"]["headline"] == headline
    first = angles.prompt(data, "magazine", narrative=pages)
    repair = angles._repair_prompt(data, "magazine", {}, None, angles._context_signals(None), narrative=pages)
    for prompt in (first, repair):
        assert project in prompt and quote in prompt
        assert "花园，小路" not in prompt and "先确保全量翻译，然后再改排版" not in prompt
    compact = json.loads(repair.split("Compact context:\n")[1].splitlines()[0])
    letter = compact["p1_headline"] + f" We kept working on {project} until everything fit the page."
    result = angles.build(data, call=lambda *_a, **_kw: {"letter": letter})
    assert result["engine"] == "llm" and result["letter"] == letter
    assert render.boot_payload(data, pages, angles=result, lang="en")["angles"]["letter"] == letter
    assert angles._letter_rejection_reason(letter.replace(project, "花园，小路"), "en", census=data) == "language"


@pytest.mark.parametrize("bad,hits", [
    (LIST, WORDS[:5]),
    (SPLICE, ("你的翻译还是不完全", "你完整任务的质量太低了", "internal ellipsis", "...")),
    (SPLICE.replace("...", "…"), ("你的翻译还是不完全", "你完整任务的质量太低了", "internal ellipsis", "…")),
])
def test_letter_repairs_the_exact_language_issue_in_one_round(bad, hits, caplog):
    data = _board()
    failed = OPENING + " " + bad
    reason, detail = angles._letter_rejection_detail(failed, "en", census=data)
    assert reason == "language" and all(hit in detail for hit in hits)
    if bad == LIST:
        assert detail.split(", ") == list(WORDS[:5])
    fixed = OPENING + " Your questions often touched on files and deployments." if bad == LIST else FIXED
    prompts = []

    def reply(prompt, **kwargs):
        prompts.append(prompt)
        if len(prompts) == 1:
            return {"letter": failed}
        feedback = prompt.split("[rejection: language]")[-1]
        assert detail in feedback and "natural English" in feedback
        assert "paired double quotes" in feedback and "contiguous excerpt" in feedback
        assert "Never join excerpts with ... or …" in feedback
        return {"letter": fixed}

    with caplog.at_level(logging.INFO, logger="pam.annual_report.angles"):
        result = angles.build(data, "magazine", call=reply)
    assert len(prompts) == 2 and result["engine"] == "llm" and result["letter"] == fixed
    assert llm.stage_diagnostic(result)["accepted_slots"] == 1
    assert "reason=language" in caplog.text and hits[0] not in caplog.text
    assert detail not in json.dumps(result, ensure_ascii=False)


def test_diagnostic_only_names_unverified_words_and_stays_bounded():
    text = 'At 绣球花园 you said "先确保全量翻译…" and added 新写，重复，重复，' + "长" * 200
    detail = localization.field_language_issue(text, "en", allowed_terms=("绣球花园",), quote_pool=MESSAGES)
    assert detail == "新写, 重复, " + "长" * 20


@pytest.mark.parametrize("bad", ["凭空写的正文", '"模型编出来的引文"', '"文件"', SPLICE, LIST])
def test_repeated_bad_prose_or_fake_quotes_never_pass(bad, caplog):
    data = _board()
    failed = OPENING + " " + bad
    calls = []

    def reply(prompt, **kwargs):
        calls.append(prompt)
        return {"letter": failed}

    result = angles.build(data, "magazine", call=reply)
    assert len(calls) == 3 and all("[rejection: language]" in p for p in calls[1:])
    assert result["engine"] == "offline" and result["letter"] != failed
    assert llm.stage_diagnostic(result)["accepted_slots"] == 0
    detail = angles._letter_rejection_detail(failed, "en", census=data)[1]
    assert detail and detail not in caplog.text and detail not in json.dumps(result, ensure_ascii=False)


def test_narrative_feedback_targets_only_the_rejected_field():
    data = _board()
    calls = []

    def reply(prompt, **kwargs):
        calls.append(prompt)
        if len(calls) == 1:
            return {"p1": {"headline": LIST}, "p2": {"headline": "You returned to Claude Code."}}
        assert "p1.headline: Rewrite in natural English" in prompt
        assert "回复, 文件, 任务, 部署, 设备" in prompt and "p2.headline" not in prompt
        return {"p1": {"headline": OPENING}}

    result = narrative.build(data, lang="en", angle={"skin": "magazine"}, call=reply)
    assert len(calls) == 2 and result["p1"]["headline"] == OPENING
    assert result["p2"]["headline"] == "You returned to Claude Code."
    assert llm.stage_diagnostic(result)["accepted_slots"] == 2
    assert "Rejected fragments" not in json.dumps(result, ensure_ascii=False)


@pytest.mark.parametrize("language, date_label, close_label", [
    ("zh", "2026 年 12 月 29 日", "关闭来信"),
    ("en", "DEC 29, 2026", "Close letter"),
])
def test_letter_modal_keeps_the_full_date_on_one_line_in_narrow_iframe(language, date_label, close_label):
    from playwright.sync_api import sync_playwright

    data = census(language)
    data["generated_at"] = "2026-12-29T10:00:00+08:00"
    html = render.render_html(data, narrative.offline(data), angles=angles.build(data), lang=language)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        for inner_width, paper_width, text_width, font_size in (
            (1440, 600, 552, 16), (610, 586, 554, 16), (393, 369, 337, 16),
            (337, 313, 285.37, 14), (320, 296, 269.76, 14), (288, 264, 240, 14), (272, 248, 224, 14),
        ):
            width = 1440 if inner_width > 393 else 393
            page = browser.new_page(viewport={"width": width, "height": 851})
            page.set_content(f'<body style="margin:0"><iframe style="border:0" width="{inner_width}" '
                             f'height="660" srcdoc="{escape(html)}"></iframe>')
            frame = page.frames[1]
            frame.locator("#p1.active").press("End")
            frame.locator("#letter-open").click()
            assert frame.locator("#letter-close").get_attribute("aria-label") == close_label
            assert frame.locator("#letter").get_attribute("aria-label") == frame.locator("#p6-title").inner_text()
            metrics = frame.locator("#letter-body").evaluate("""body => {
                const text = body.querySelector('p');
                const style = getComputedStyle(text);
                return [body.parentElement.getBoundingClientRect().width,
                        text.getBoundingClientRect().width + body.offsetWidth - body.clientWidth,
                        parseFloat(style.fontSize), parseFloat(style.lineHeight)];
            }""")
            assert metrics == pytest.approx([paper_width, text_width, font_size, font_size * 1.8], abs=0.05)
            date = frame.locator("#letter[open] #letter-body b time")
            assert date.inner_text() == date_label
            assert date.evaluate("""t => {
                const body = t.closest("article");
                const range = document.createRange();
                range.selectNodeContents(t);
                return getComputedStyle(t).whiteSpace === "nowrap" && range.getClientRects().length === 1
                    && body.scrollWidth === body.clientWidth;
            }""")
            page.close()
        browser.close()


@pytest.mark.parametrize("claim", [
    "After midnight you checked the next draft. 20.1% of conversations started on weekends.",
    "16.7% of conversations started after midnight. 20% started on weekends.",
    "20.1% of conversations started on weekends. 16.7% started after midnight.",
    "16.7% of conversations started after midnight and 20.1% started on weekends.",
    "20.1% of conversations started on weekends while 16.7% started after midnight.",
    "20.1% of conversations started on weekends. Your streak was 83 days.",
])
def test_english_weekend_share_is_bound_to_its_own_claim(claim):
    data = _board()
    data["activity"].update(weekend_share=0.2008, night_share=0.1668, streak_days=83)
    letter = OPENING + " " + claim
    calls = []

    def generate(prompt, **kwargs):
        calls.append(prompt)
        return {"letter": letter}

    doc = angles.build(data, "magazine", call=generate)
    assert len(calls) == 1 and "20.1%" in calls[0]
    assert doc["letter"] == letter and doc["engine"] == "llm"
    assert llm.stage_diagnostic(doc)["accepted_slots"] == 1


@pytest.mark.parametrize(("claim", "reason"), [
    ("After midnight you checked the next draft. 16.7% of conversations started on weekends.", "weekend_share"),
    ("20.1% of conversations started on weekends. Your streak was 280 days.", "numbers"),
    ("20.1% of conversations started on weekends and 20.1% started after midnight.", "numbers"),
    ("20.1% of your active time fell on weekends.", "weekend_share"),
])
def test_english_weekend_share_rejects_wrong_metric_or_denominator(claim, reason):
    data = _board()
    data["activity"].update(weekend_share=0.2008, night_share=0.1668, streak_days=83)
    assert angles._letter_rejection_reason(OPENING + " " + claim, "en", census=data) == reason


def test_final_warning_reports_last_letter_rejection(caplog):
    data = _board()
    wrong = OPENING + " 12% of conversations started on weekends."
    replies = iter((wrong, wrong, "Too short."))
    doc = angles.build(data, "magazine", call=lambda *a, **kw: {"letter": next(replies)})
    assert llm.stage_diagnostic(doc)["fallback_reason"] == "fact_rejected"
    assert "事实 / 依据未通过: length" in caplog.text
    assert "事实 / 依据未通过: weekend_share" not in caplog.text
