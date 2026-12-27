import re
from datetime import date, timedelta

import pytest

from pam.annual_report import angles, census, narrative, render, semantics, themes
from pam.annual_report.types import PROJECT_IDENTITY_SCHEMA


def sample(language):
    pool = ["你是不是不知道什么是univpn?", "请把崩溃的原因排查清楚", "打开日志排查这次报错",
            "继续，恢复停止的子对话，有问题随时和我对齐", "你的知识库截止日期是什么时候，不要联网搜索直接回答"]
    return {
        "year": 2026, "language": language, "sessions": {"total": 300}, "prompt_pool": pool,
        "projects": {"identity_schema": PROJECT_IDENTITY_SCHEMA, "count": 0, "top": [
            {"unnamed": True, "unnamed_label": census.UNNAMED_PROJECT_LABEL, "quotes": pool}]},
        "activity": {"days_active": 194, "streak_days": 51, "night_share": .162,
                     "latest_night": {"date": "2026-12-08", "local_time": "04:49",
                                      "project": census.UNNAMED_PROJECT_LABEL, "project_unnamed": True}},
    }


@pytest.mark.parametrize("language", ["zh", "en"])
def test_offline_copy_and_render_inputs(language):
    data = sample(language)
    report = narrative.offline(data, lang=language)
    assert census.UNNAMED_PROJECT_LABEL not in report["p3"]["late_note"]
    assert "16.2%" in report["p3"]["late_note"]
    assert report["p5"]["golden_quote_source"] == "fact"
    assert "51" in report["p5"]["insights"][0]["text"]
    topics = themes.build(data)
    assert len(topics["themes"]) == 1
    assert all(raw not in topics["themes"][0]["summary"] for raw in data["prompt_pool"])
    topics["prompts"] = [{"text": raw, "count": 3} for raw in data["prompt_pool"]]
    topics["prompts"].append({"text": "慢一点，我想弄明白每一步", "count": 2})
    boot = render.boot_payload(data, report, themes=topics, lang=language)
    assert boot["themes"]["prompts"] == topics["prompts"][-1:]


@pytest.mark.parametrize("request_text", ["你是不是不知道什么是代理", "请把日志发给我", "打开设置检查网络",
                                          "Can you restart the server?", "Please open the log file"])
def test_generated_requests_replaced_without_misattributing_fact(request_text):
    data = sample("zh")
    report = narrative.offline(data)
    report["p5"].update(golden_quote=request_text, golden_quote_source="user", card_badge=request_text,
                        verdict_title=request_text)
    report["p5"]["insights"][0]["text"] = "主诉：" + request_text
    report["p3"]["late_note"] = census.UNNAMED_PROJECT_LABEL
    clean = narrative.scrub(report, data)["narrative"]
    assert request_text not in str(clean["p5"])
    assert clean["p5"]["golden_quote_source"] == "fact"
    assert census.UNNAMED_PROJECT_LABEL not in clean["p3"]["late_note"]
    assert not semantics._accept_quote(request_text, [request_text])


def test_reflection_survives_a_higher_ranked_question():
    data = sample("zh")
    reflection = "我终于敢让别人读我的初稿了"
    data["prompt_pool"].append(reflection)
    result = angles.build(data)
    assert result["golden_quote"] == reflection
    assert result["golden_quote_source"] == "user"


TASKS = {"zh": "总结一下这篇文章的主要观点", "en": "Translate this message into English"}


def challenge(language, text):
    data = sample(language)
    data["prompt_pool"] = data["projects"]["top"][0]["quotes"] = [text] * 3
    return data


@pytest.mark.parametrize("text", [*TASKS.values(), "把这段话换成法语", "提炼文档里的三个结论",
                                  "我需要你重启服务", "我发现网络断了，请重启路由器", "先跑一遍再说话",
                                  "Distill the findings into bullet points", "Put this in French",
                                  "I want the logs archived", "I noticed a crash, please fix it",
                                  "Restore the last backup and verify it", "Project notes for Friday",
                                  "I noticed a crash. Restart the server", "我发现服务停了，重启一下"])
def test_tasks_and_ambiguous_fragments_fall_back_to_facts(text):
    language = "en" if text.isascii() else "zh"
    data = challenge(language, text)
    data["prompt_pool"].append("Reformat my notes")
    story = narrative.build(data, lang=language)
    fact = angles._fact_quote(data, language)[0]
    assert fact and story["p5"]["golden_quote"] == fact
    assert story["p5"]["golden_quote_source"] == "fact"
    assert not angles._pool_quote(text, [text], language)
    story["p5"].update(golden_quote=text, golden_quote_source="user")
    clean = narrative.scrub(story, data)["narrative"]["p5"]
    assert (clean["golden_quote"], clean["golden_quote_source"]) == (fact, "fact")


@pytest.mark.parametrize("text", ["我终于敢让别人读我的初稿了", "谢谢你一直陪着我",
                                  "I learned to let others read my first draft.",
                                  "I'm grateful for the time we spent together."])
def test_reflection_survives_selection_and_scrub(text):
    language = "en" if text.isascii() else "zh"
    data = challenge(language, text)
    story = narrative.build(data, lang=language)
    page = narrative.scrub(story, data)["narrative"]["p5"]
    assert (page["golden_quote"], page["golden_quote_source"]) == (text, "user")


def test_rendered_activity_headlines():
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch()
        except Exception as exc:  # noqa: BLE001  # pragma: no cover - 运行环境没有浏览器时跳过
            pytest.skip(f"Chromium unavailable: {exc}")
        for language, task in TASKS.items():
            for sparse in (False, True):
                data = challenge(language, task)
                if sparse:
                    data["activity"] = {"days_active": 1, "night_share": 1.0}
                    if language == "en":
                        data["activity"]["streak_days"] = 0
                days = data["activity"]["days_active"]
                data["activity"]["heatmap"] = [
                    {"date": (date(data["year"], 1, 1) + timedelta(days=index)).isoformat(), "tokens": 100}
                    for index in range(days)
                ]
                story = narrative.build(data, lang=language)
                html = render.render_html(data, story, lang=language, themes=themes.build(data))
                for embedded in (False, True):
                    page = browser.new_page(offline=True, viewport={"width": 390, "height": 844})
                    if embedded:
                        page.set_content('<iframe width="360" height="800"></iframe>')
                        page.locator('iframe').evaluate('(frame, html) => frame.srcdoc = html', html)
                        target = page.frame_locator('iframe')
                    else:
                        page.set_content(html)
                        target = page
                    target.locator('.slide.active').first.click()
                    for number in range(2, 7):
                        page.keyboard.press('ArrowRight')
                        slide = target.locator(f'.slide.active[data-screen="{number}"]')
                        slide.wait_for(timeout=3000)
                        if language == 'en':
                            assert not re.search(r'\b1 (active )?days\b',
                                                 slide.inner_text())
                        if number == 3:
                            heatmap = slide.locator('#p3-heatmap')
                            assert heatmap.locator('#p3-grid i').count() >= days
                            label = (f'共 {days} 天' if language == 'zh'
                                     else ('1 day in total' if sparse else '194 days in total'))
                            assert heatmap.locator('#p3-days').inner_text() == label
                            if sparse and language == 'en':
                                assert '1 day' in heatmap.inner_text()
                            if sparse and language == 'zh':
                                assert '共 1 天' in heatmap.inner_text()
                        if number == 4:
                            title = slide.locator('#p4-title').inner_text()
                            assert title
                            assert title not in ('What you were building this year',
                                                 '今年在折腾什么')
                            assert 'What you were building this year' not in slide.inner_text()
                            assert '今年在折腾什么' not in slide.inner_text()
                    # P6 为岁末来信：预览在 #p6，完整正文在弹窗 #letter-body（均为 HTML DOM）。
                    p6_text = target.locator('#p6').inner_text()
                    letter_text = target.locator('#letter-body').inner_text()
                    joined = ''.join((p6_text + letter_text).split())
                    assert ''.join(task.split()) not in joined
                    if sparse:
                        assert ('1activeday' if language == 'en' else '1天照面') in joined
                    else:
                        assert '194' in joined and '51' in joined
                    page.close()
        browser.close()
