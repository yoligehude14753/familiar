"""复现 R8 的统计周期、信纸排版、比例和原话边界。
在 core 下运行 pytest tests/annual_report/test_r9_annual_report.py。
使用现有年度统计样本与 Chromium，不连接外部服务。
"""
import re

import pytest

import test_gateway
from pam.annual_report import angles, hardware_v3, persona_v3, privacy, render
from tests.annual_report.test_angles_letter import SAMPLE_HEAVY, board
from tests.annual_report.test_annual_truth import _report, _session
from tests.annual_report.test_fast_paint_v5 import _chromium

client = test_gateway.client


def _multidevice():
    data = board()
    data["activity"].update(days_active=10, streak_days=4, first_day="2026-12-07", last_day="2026-12-29",
                            streak_start="2026-12-26", streak_end="2026-12-29",
                            heatmap=[{"date": f"2026-12-{day}", "sessions": count}
                                     for day, count in zip((7, 8, 11, 18, 21, 23, 26, 27, 28, 29),
                                                           (2, 2, 2, 2, 2, 1, 2, 2, 3, 1), strict=True)])
    data["agents"] = [{"name": name, "sessions": n} for name, n in (("DSH", 15), ("Codex", 3), ("Familiar", 1))]
    data["sessions"] = {"total": 19}
    data["tokens"]["total"] = 8527274
    return data


def _p5_period_draft(period):
    if period.isascii():
        return "en", {"lead": "A desktop for 3 local streams.",
                      "body": f"{period} Your desktop can keep long chats in memory."}
    return "zh", {"lead": "本地可稳定并行 3 路。",
                  "body": f"{period}主力模型放在桌边，长对话也能接着聊。"}


@pytest.mark.parametrize("body", [
    "4 天内跑了 3 款 Agent、19 场对话。", "这 4 天里跑了 3 款 Agent。",
    "这四天，共完成 19 场对话。", "19 场对话都挤在这 4 天。", "4 天内用了 8527274 Token。",
    "连续 4 天跑完 19 场对话。", "最长连续活跃 10 天。", "In 4 days you ran 19 sessions.",
    "4 天里完成了 19 轮对话。", "你用 4 天聊了 19 场。", "4 天时间，你发起了 19 次聊天。",
])
def test_p5_rejects_pool_numbers_with_wrong_period(body):
    data = _multidevice()
    assert sum(day["sessions"] for day in data["activity"]["heatmap"][-4:]) == 8
    assert persona_v3.numbers_ok(body, persona_v3.number_pool(data))
    assert not persona_v3.llm_text_ok(body, census=data, max_width=80)
    prompts = []
    lang, draft = _p5_period_draft(body)
    doc = hardware_v3.build_hardware(data, lang=lang, call=lambda p: prompts.append(p) or draft)
    assert "全年累计活跃 10 天" in prompts[0] and "最长连续活跃 4 天" in prompts[0]
    assert doc["engine"] == "deterministic" and doc["body"] != draft["body"]


@pytest.mark.parametrize("body", [
    "这 10 天里跑了 3 款 Agent、19 场对话。", "23 天内完成了 19 场对话。",
    "最长连续 4 天，全年共 19 场对话。", "全年 19 场对话，最长连续活跃 4 天。",
    "连续 4 天里有 8 场对话。", "连续 4 天聊了 8 场。",
    "连续 4 天都在忙。", "Across 10 active days you ran 19 sessions.",
])
def test_p5_keeps_correct_periods(body):
    lang, draft = _p5_period_draft(body)
    doc = hardware_v3.build_hardware(_multidevice(), lang=lang, call=lambda _: draft)
    assert doc["engine"] == "llm" and doc["body"] == draft["body"]


@pytest.mark.parametrize("period", ["最长连续 4 天，全年共 3 场对话。", "全年 3 场对话，最长连续活跃 4 天。"])
def test_p5_checks_annual_count_separately_from_the_streak(period):
    lang, draft = _p5_period_draft(period)
    data = _multidevice()
    assert hardware_v3.build_hardware(data, lang=lang, call=lambda _: draft) == hardware_v3.build_hardware(data)


def test_p5_streak_cannot_borrow_annual_totals_even_when_all_active_days_are_consecutive():
    data = _multidevice()
    data["activity"].update(days_active=4, first_day="2026-12-26", heatmap=data["activity"]["heatmap"][-4:])
    data["sessions"]["total"] = 8
    for period in ("连续 4 天聊了 3 场。", "连续 4 天聊了 8 场。"):
        lang, draft = _p5_period_draft(period)
        assert hardware_v3.build_hardware(data, lang=lang, call=lambda _: draft) == hardware_v3.build_hardware(data)


def test_p5_calendar_span_is_not_an_active_day_count():
    for body in ("你在 23 个活跃日里跑了 19 场对话。", "23 active days, 19 sessions."):
        assert not persona_v3.llm_text_ok(body, census=_multidevice(), max_width=80)


R8_PREVIEW = ("2026 年里我们的对话集中在 12 月 7 日到 29 日，\n"
              "前后 10 天、19 个对话，\n放在一整年里不算多，但每次都很实在。")
WIDE_PREVIEW = "你还记得那次导出吗？\nMOV、WMV、MPEG、MKV，选哪个？\n你逐个检查了画质。\n最后挑中了最小的那个。"


def test_p6_wrap_budget_for_model_and_extracted_text():
    assert angles._preview_rows(R8_PREVIEW) == 5
    assert angles._preview_rows("甲" * 16 + "\n" + "1" * 32) == 2
    assert angles._preview_rows(WIDE_PREVIEW) == 5
    for raw in (R8_PREVIEW, ("你把两份记录摆在一起，逐项核对每处修改。" + "\n") * 3, "界" * 90 + "。"):
        letter = raw.replace("\n", "") + SAMPLE_HEAVY
        for excerpt in (angles._letter_preview(letter, preview=raw), angles.extract_letter_preview(letter)):
            assert 1 <= angles._preview_rows(excerpt) <= 4
            assert re.sub(r"\s+", "", letter).startswith(re.sub(r"\s+", "", excerpt))


@pytest.mark.parametrize("raw", [R8_PREVIEW, WIDE_PREVIEW])
def test_p6_last_word_and_actual_flap_clearance_on_both_viewports(raw):
    letter = raw.replace("\n", "") + SAMPLE_HEAVY
    excerpt = angles._letter_preview(letter, preview=raw)
    if raw == R8_PREVIEW:
        assert excerpt.endswith("在。")
    doc = render.render_html(_multidevice(), {}, angles={"letter": letter, "letter_preview": excerpt})
    with _chromium() as browser:
        for width, height in ((1440, 900), (393, 851)):
            page = browser.new_page(viewport={"width": width, "height": height}, has_touch=width < 400,
                                    reduced_motion="reduce")
            page.set_content(doc)
            page.keyboard.press("6")
            page.locator("#p6.active").wait_for()
            preview = page.locator("#p6-preview")
            assert preview.inner_text() == excerpt
            geometry = preview.evaluate("""async p => {
                await document.fonts.ready;
                const flap = document.querySelector('.flap i');
                const polygon = getComputedStyle(flap).clipPath;
                const top = parseFloat(polygon.match(/polygon\\([^ ]+ ([\\d.]+)%/)[1]);
                const box = flap.getBoundingClientRect();
                const range = document.createRange();
                range.selectNodeContents(p);
                return {rows: p.scrollHeight / parseFloat(getComputedStyle(p).lineHeight),
                        hidden: p.scrollHeight > p.clientHeight || p.scrollWidth > p.clientWidth,
                        gap: box.top + box.height * top / 100 - range.getBoundingClientRect().bottom};
            }""")
            assert not geometry["hidden"] and geometry["rows"] <= 4 and geometry["gap"] > 6, geometry
            page.locator("#letter-open").click()
            assert raw.replace("\n", "") in page.locator("#letter-body").inner_text()
            page.locator("#letter-close").click()
            page.close()


@pytest.mark.parametrize("claim", [
    "25.0% 的活跃时间落在周末。", "周末占了 25% 的时长。", "周末的活跃时间占比为 25%。",
    "四分之一的时间在周末。", "周末的对话时长占 25%。", "周末占用了四分之一的总时长。",
    "周末的活跃时间占到了 25%。", "周末占全部活跃天数的 25%。", "14% 的对话发生在周末。",
])
def test_weekend_percentage_is_a_session_share(claim):
    data = board()
    data["activity"]["weekend_share"] = 0.25
    assert angles._letter_rejection_reason(SAMPLE_HEAVY + claim, census=data) == "weekend_share"
    assert angles._letter_ok(SAMPLE_HEAVY + "25.0% 的对话开始于周末。", census=data)
    assert angles._letter_ok(SAMPLE_HEAVY + "周末你花了些时间核对记录。", census=data)


def test_weekend_sessions_from_census_to_letter_repair(tmp_path):
    sessions = [_session(f"12-{day:02d}T{hour:02d}:00") for day, n in ((26, 5), (28, 15)) for hour in range(n)]
    for session in sessions[:5]:
        session.ended_at = session.started_at + 10800
    data = _report(tmp_path, sessions)
    assert data["sessions"]["total"] == 20 and data["activity"]["weekend_share"] == 5 / 20
    prompts = []
    good = "25.0% 的对话发生在周末。" + SAMPLE_HEAVY

    def generate(prompt, **kwargs):
        prompts.append(prompt)
        return {"letter": ("25.0% 的活跃时间落在周末。" + SAMPLE_HEAVY if len(prompts) == 1 else good)}

    result = angles.build(data, call=generate)
    assert result["engine"] == "llm" and result["letter"] == good
    assert len(prompts) == 2 and "[rejection: weekend_share]" in prompts[1]
    assert all("周末对话占比" in p and "禁止写成活跃时间或时长占比" in p for p in prompts)
    data["language"] = "en"
    head = "You came back to review the notes and compare them with the earlier draft. "
    assert angles._letter_rejection_reason(head + "25% of your active time fell on weekends.", "en",
                                           census=data) == "weekend_share"
    assert angles._letter_ok(head + "25% of conversations started on weekends.", "en", census=data)


UUID = "12345678-1234-4abc-9876-abcdef123456"
GOOD_QUOTE = "Compare real-time signals with the end-to-end result."


@pytest.mark.parametrize("identifier", [
    "session-" + UUID, UUID.upper(), "task-1234567890123456789", "abcdef0123456789" * 4,
    "thread_abCDEFGH123456789abcdefgh", "job34NGH87d3fe23rdfcG34vc",
])
def test_machine_identifiers_are_never_quote_exempt(identifier):
    bad = f"再看一下{identifier}里的记录。"
    data = board(pool=[bad, GOOD_QUOTE], night=False)
    ctx = angles._context_signals(None)
    assert angles._letter_quotes(data, ctx) == [GOOD_QUOTE]
    assert bad not in angles._verified_prompt_quotes(data, ctx, themes={"prompts": [{"text": bad}]})
    for text in (bad, f"你当时说「{bad}」"):
        assert angles._letter_rejection_reason(text + SAMPLE_HEAVY, census=data, quote_pool=[bad]) == "privacy"
    assert not persona_v3.llm_text_ok(bad, census=data, max_width=120)
    assert not privacy.MACHINE_TOKEN.search(GOOD_QUOTE)
    assert not privacy.MACHINE_TOKEN.search("qwen3.8-flash-next-gyro-gyro-s")


@pytest.mark.parametrize("emphasis", ["", "_", "__"])
def test_id_filtered_before_aggregation_and_html_even_if_model_reintroduces_it(tmp_path, emphasis):
    identifier = "session-" + UUID
    assert len(identifier) == 44
    bad = "你来继续这个吧 " + emphasis + identifier + emphasis + "。尽快。"
    session = _session("12-26T03:42")
    session.user_texts = [bad, GOOD_QUOTE]
    session.user_times = (session.started_at, session.started_at + 1)
    data = _report(tmp_path, [session])
    assert data["sessions"]["total"] == 1 and data["prompt_pool"] == [GOOD_QUOTE]
    assert identifier not in str(data)
    prompts = []

    def generate(prompt, **kwargs):
        prompts.append(prompt)
        return {"letter": ("你说「" + bad + "」" if len(prompts) == 1 else "") + SAMPLE_HEAVY}

    result = angles.build(data, call=generate)
    assert len(prompts) == 2 and "[rejection: privacy]" in prompts[1]
    assert all(identifier not in p for p in prompts)
    assert result["letter"] == SAMPLE_HEAVY
    assert identifier not in render.render_html(data, {}, angles=result)


def test_audit_ignores_template_code_but_checks_visible_html_and_data(monkeypatch):
    monkeypatch.setattr(privacy, "home_user", lambda: "home")
    doc = render.render_html(board(), {}, angles={"letter": SAMPLE_HEAVY})
    assert 'k === "Home"' in doc
    assert privacy.audit({"html": doc})["leaks"] == []
    code = "<STYLE>.home{color:red}</STYLE><script>if(e.key==='Home')go()</script>"
    for extra in ("<p>Home</p>", "<p>h&#111;me</p>", '<script type="application/json">{"letter":"home"}</script>',
                  "<script id='data' type='application/json'>{\"letter\":\"/Users/home/work\"}</script>"):
        leaks = privacy.audit({"rendered_html": code + extra})["leaks"]
        assert any(x["track"] == "html" and x["kind"] == "user" for x in leaks)
    assert {x["kind"] for x in privacy.audit({"html": code + "<b>/Users/home/docs</b>"})["leaks"]} == {"user", "abs_path"}
    assert privacy.audit({"display": {"letter": "HOME"}, "html": code})["leaks"][0]["track"] == "display"


@pytest.mark.parametrize("language", ["zh", "en"])
def test_report_copy_uses_verified_counts_and_public_errors(language):
    from types import SimpleNamespace
    from pam.annual_report import rpc, runner
    from pam.tools.annual_report import annual_report_tool
    from tests.annual_report.test_angles_v33 import partial_billing_census

    data = partial_billing_census(language=language)
    story = angles.build(data, "magazine")
    text = " ".join(item["text"] for item in story["insights"])
    assert f"{data['sessions']['total']:,}" in text
    assert "账单仅含部分记录" not in text and "only includes some records" not in text and "$" not in text
    job = SimpleNamespace(year=2026, lang=language)
    for reason in ("privacy_blocked", "provider_error", "stage_rejected", "model_not_configured", "scan"):
        result = {"ok": False, "reason": reason, "note": "internal: traceback", "error": "private_code"}
        _, message = runner._completion_copy(job, result, None)
        assert message == rpc.failure_message(result, language)
        assert message and "internal" not in message and "private_code" not in message
    assert "private_code" not in runner._completion_copy(job, None, RuntimeError("private_code"))[1]
    assert rpc.failure_message({"reason": "privacy_blocked"}, language) == rpc._text("privacy_blocked_note", language)
    assert rpc.failure_message({"reason": "privacy_blocked", "gate_reason": "angles_offline"}, language) == rpc._text("llm_privacy_rejected_note", language)
    for name in ("scope_changed_note", "privacy_blocked_note", "llm_failed_note", "llm_privacy_rejected_note",
                 "source_conflict_note", "source_policy_rescan_note", "reangle_conflict"):
        note = rpc._text(name, language)
        assert not any(x in note.lower() for x in ("兜底模板", "隐私护栏", "隐私范围", "项目登记", "内部来源", "保守排除",
                                                   "fallback template", "privacy guard", "privacy scope", "internal sources"))
    assert runner._stage_label("scanning", language) == ("正在扫描年度记录" if language == "zh" else "Scanning annual records")
    tool = annual_report_tool()
    assert not any(p in tool.description + tool.actions["generate"].description
                   for p in ("不会自动补进", "全年最终实时值", "引用数字时保留扫描开始时间"))


def test_p3_recovers_metrics_from_heatmap_and_renders_empty_counts():
    data = board(night=False)
    data["activity"] = {"heatmap": [{"date": "2026-01-03", "tokens": 20, "sessions": 1},
                                    {"date": "2026-01-01", "tokens": 20, "sessions": 1},
                                    {"date": "2026-01-02", "tokens": 0, "sessions": 2},
                                    {"date": "2026-01-04", "tokens": 0, "sessions": 0}]}
    with _chromium() as browser:
        page = browser.new_page(reduced_motion="reduce")
        for activity, expected in ((data["activity"], ["3", "3 days", "Jan 1"]),
                                   ({}, ["No record", "No record", "No record"]),
                                   ({"days_active": 0, "streak_days": 0}, ["0", "0 days", "No record"])):
            doc = render.render_html({**data, "activity": activity}, {}, lang="en")
            page.set_content(doc)
            page.keyboard.press("3")
            page.locator("#p3.active").wait_for()
            assert [page.locator("#p3-" + key).inner_text() for key in ("clock", "streak", "busy")] == expected
            assert "—" not in page.locator("#p3").inner_text()
        page.close()


def test_english_hardware_and_helper_sessions_preserve_evidence():
    from pam.annual_report import narrative
    for n, unit in [(1, "night"), (6, "nights")]:
        body = hardware_v3._body_for_tier("local_infer", {"local_model_nights": n}, "en")
        assert f"on {n} {unit}." in body and "(s)" not in body
    assert "in 6 prompts." in hardware_v3._body_for_tier("local_infer", {"local_model_prompt_hits": 6}, "en")
    raw = "Subagent conversations made up 26.0% of the total."
    assert angles._clean_letter("You wrote “" + raw + "”") == "You wrote “" + raw + "”"
    fixed = angles._clean_letter(raw)
    assert fixed == "Background helper sessions made up 26.0% of the total."
    data = board()
    data["activity"]["subagent_ratio"] = 0.26
    assert not narrative.fact_claim_reason(fixed, data)
    assert narrative.fact_claim_reason(fixed.replace("26.0%", "27.0%"), data)


async def test_guest_navigation_and_english_letter(client, app, tmp_path):
    from playwright.async_api import async_playwright
    from tests.annual_report.test_v3_persona_hardware import _signals

    excerpt = ("2026 was a year of going back and forth on testing.\nNot the clean kind,\n"
               "where a check passes and you move on,")
    letter = excerpt + " but the kind that takes another look.\n\nSubagent conversations made up 26.0% of the total."
    data = board()
    data.update(language="en", persona_signals=_signals(local_model_sessions=9, local_model_nights=6,
                                                       night_local_hours=[1, 4, 3, 0, 0]))
    data["activity"]["subagent_ratio"] = 0.26
    doc = render.render_html(data, {}, lang="en", angles={"letter": letter, "letter_preview": excerpt})
    app.cfg.internet_url = "https://familiar.example.org"
    aid = app.artifacts.create_for_delivery("Year in review", doc, "html", session_id=None,
                                            delivery_owner="annual_report")["artifact_id"]
    assert app.artifacts.share(aid, link=True)["shared"]
    url = client.make_url("/v1/shared/" + app.db.kv_get("artifacts.share:" + aid))
    download = await client.get(str(url.relative()) + "?download=1")
    downloaded = await download.text()
    assert download.status == 200 and '<nav id="guest-pages"' not in downloaded
    assert "2026 was a year" in downloaded and "another look" not in downloaded
    assert "made up 26.0%" not in downloaded
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch()
        for width, height in ((1440, 900), (393, 851)):
            mobile = width < 600
            page = await browser.new_page(viewport={"width": width, "height": height}, has_touch=mobile,
                                          is_mobile=mobile, reduced_motion="reduce")
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            response = await page.goto(str(url))
            assert response.status == 200
            await page.locator("#p1.active").wait_for()
            prev, nxt = page.locator("#guest-prev"), page.locator("#guest-next")
            assert await prev.is_disabled() and await nxt.is_enabled()
            assert await page.locator("#guest-count").text_content() == "1 / 6"
            assert await nxt.is_visible() is not mobile
            if mobile:
                cdp = await page.context.new_cdp_session(page)
                for kind, points in (("touchStart", [{"x": 300, "y": 400}]),
                                     ("touchMove", [{"x": 100, "y": 400}]), ("touchEnd", [])):
                    await cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})
            else:
                await nxt.click()
            await page.locator("#p2.active").wait_for()
            assert await page.locator("#p2-title").inner_text() == "Your AI team"
            assert await page.locator("#guest-count").text_content() == "2 / 6"
            await page.keyboard.press("ArrowRight")
            assert await page.locator("#p3-eyebrow").inner_text() == "Latest chat after midnight"
            await page.keyboard.press("5")
            assert await page.locator("#p5-title .ey").inner_text() == "Your Best-Fit"
            assert await page.locator("#p5-panel-title").inner_text() == "Workhorse · Qwen3.8 Flash Next"
            assert await page.locator("#p5-body").inner_text() == (
                "You had 900 sessions across 2 projects over 140 active days. "
                "Your desktop can keep long chats in memory."
            )
            assert await page.locator("#deck .foot b").count() == 0
            await page.screenshot(path=tmp_path / f"guest-{width}-p5.png")
            if mobile:
                await page.keyboard.press("6")
            else:
                await nxt.click()
            assert await nxt.is_disabled() and await page.locator("#guest-count").text_content() == "6 / 6"
            await page.screenshot(path=tmp_path / f"guest-{width}-p6.png")
            preview = page.locator("#p6-preview")
            assert (await preview.inner_text()).startswith("2026 was a year")
            geometry = await preview.evaluate("""async p => {
                await document.fonts.ready;
                const flap = document.querySelector('.flap i');
                const edge = parseFloat(getComputedStyle(flap).clipPath.split(' ')[1]);
                const box = flap.getBoundingClientRect(), range = document.createRange();
                range.selectNodeContents(p);
                return [p.scrollHeight, p.clientHeight, p.scrollWidth, p.clientWidth,
                        box.top + box.height * edge / 100 - range.getBoundingClientRect().bottom];
            }""")
            assert geometry[0] == geometry[1] <= 96 and geometry[2] == geometry[3] and geometry[4] > 6, geometry
            assert await page.locator("#letter-open").is_hidden()
            assert not (await page.locator("#letter-body").inner_text()).strip()
            assert "another look" not in await page.content() and "made up 26.0%" not in await page.content()
            if not mobile:
                await prev.click()
                assert await page.locator("#guest-count").text_content() == "5 / 6"
            # 在本机原件上继续检查全文按钮、正文和关闭动作。
            await page.set_content(doc)
            await page.keyboard.press("6")
            await page.locator("#p6.active").wait_for()
            assert await page.locator("#letter-open").evaluate("button => button.scrollWidth <= button.clientWidth")
            await page.locator("#letter-open").click()
            body = await page.locator("#letter-body").inner_text()
            assert "move on," in body and "Background helper sessions made up 26.0%" in body
            assert "Subagent" not in body
            await page.screenshot(path=tmp_path / f"local-{width}-letter.png")
            await page.locator("#letter-close").click()
            assert not await page.locator("#letter").is_visible()
            assert not errors
            await page.close()
        await browser.close()
