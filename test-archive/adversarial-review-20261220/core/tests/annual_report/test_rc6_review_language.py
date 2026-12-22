# RC6 第二轮 W25/W26 回归：事实绑定、项目数量分支、原话字面保真、字段级语言校验。
#
# 全部夹具为内存合成数据：不读真实 $HOME、不联网、不调真实模型。
# 先证明基线失败，再覆盖：
#   1) 数字 / 单位 / 指标 / evidence 必须指向同一格真实 census 事实；
#   2) 正项目数与零项目分支、榜单长度短于总数；
#   3) 用户原话、技术标识与算式在 HTML / SVG 里逐字保留；
#   4) 英文字段拒绝整句中文，同时保留正常品牌、项目名、技术词与原话。
from __future__ import annotations

import copy
import json
import re
import shutil
import subprocess

import pytest

from pam.annual_report import angles, localization, narrative, render, themes

QUOTE = "把 __init__ 里的 2*3*4 改成 !!flag 和 a ?? b"


def _census(language: str = "zh", *, project_count: int = 7, top_size: int = 3) -> dict:
    top = [
        {"name": "薪酬复核", "sessions": 160, "tokens": 1_000_000_000,
         "quotes": [QUOTE]},
        {"name": "Familiar 开源发版", "sessions": 120, "tokens": 800_000_000,
         "quotes": ["改一下间距再睡"]},
        {"name": "星河 Studio", "sessions": 80, "tokens": 400_000_000,
         "quotes": ["把这个报错修掉"]},
    ][:top_size]
    return {
        "schema": "pam.annual_report.census/1",
        "year": 2026,
        "timezone": "Asia/Shanghai",
        "language": language,
        "generated_at": "2026-12-16T12:00:00+08:00",
        "empty": False,
        "tokens": {
            "total": 2_450_000_000,
            "input": 200_000_000,
            "cached_input": 1_500_000_000,
            "cache_write": 500_000_000,
            "output": 196_000_000,
            "input_ratio": 0.72,
            "output_ratio": 0.08,
            "cache_hit_ratio": 0.65,
        },
        "cost": {
            "usd": 76092.0,
            "raw_cost_usd": 120000.0,
            "cache_savings_usd": 15000.0,
            "currency": "USD",
            "by_model": [{"name": "Claude Opus 4.5", "usd": 76092.0}],
        },
        "sessions": {"total": 420, "human": 190, "spawned": 230, "with_usage": 420},
        "agents": [
            {"id": "claude-code", "name": "Claude Code", "sessions": 300,
             "tokens": 1_500_000_000, "brand_id": "claude_code"},
            {"id": "codex", "name": "Codex", "sessions": 80,
             "tokens": 600_000_000, "brand_id": "codex"},
            {"id": "gemini-cli", "name": "Gemini CLI", "sessions": 40,
             "tokens": 350_000_000, "brand_id": "gemini_cli"},
        ],
        "models": [
            {"id": "claude-opus-4-5", "name": "Claude Opus 4.5", "sessions": 260,
             "tokens": 2_000_000_000, "share": 0.65, "brand_id": "anthropic"},
            {"id": "gpt-5", "name": "GPT-5", "sessions": 100,
             "tokens": 300_000_000, "share": 0.20, "brand_id": "openai"},
            {"id": "gemini-3-pro", "name": "Gemini 3 Pro", "sessions": 60,
             "tokens": 150_000_000, "share": 0.10, "brand_id": "google"},
        ],
        "projects": {
            "identity_schema": 1,
            "count": project_count,
            "top": top,
        },
        "keywords": {"top": [{"word": "发版", "count": 2}], "phrases": []},
        "prompt_pool": [QUOTE],
        "activity": {
            "days_active": 210,
            "streak_days": 32,
            "night_share": 0.17,
            "weekend_share": 0.22,
            "latest_night": {
                "date": "2026-12-16", "local_time": "04:25", "project": "薪酬复核",
                "quote": QUOTE, "text": QUOTE,
            },
            "busiest_day": {
                "date": "2026-12-14", "sessions": 38, "tokens": 120_000_000,
                "project": "Familiar 开源发版",
            },
            "first_day": "2026-01-03",
            "last_day": "2026-12-16",
            "heatmap": [{"date": "2026-01-03", "tokens": 123},
                        {"date": "2026-12-16", "tokens": 456000}],
        },
        "scan": {"sessions": 420},
        "badges": [],
    }


def _semantic(census: dict) -> dict:
    return {
        "projects": [{"name": row["name"], "sessions": row["sessions"]}
                     for row in census["projects"]["top"]],
        "latest_night": {"quote": QUOTE},
        "busiest_day": {"quote": QUOTE},
    }


def _angle_payload(census: dict, text: str, evidence: list[str],
                   *, language: str = "zh") -> dict:
    payload = {
        "insights": [{"text": text, "evidence": evidence}],
    }
    if language == "en":
        payload["card_badge"] = "On call at 04:25"
    return payload


def _accepted_insight(census: dict, text: str, evidence: list[str],
                      *, language: str = "zh") -> str:
    doc = angles.build(
        census, "magazine", semantic=_semantic(census),
        call=lambda *_a, **_k: _angle_payload(census, text, evidence, language=language),
    )
    return doc["insights"][0]["text"]


# ---------------------------------------------------------------- W25：数字 / 单位 / 指标 / evidence
@pytest.mark.parametrize(("text", "evidence"), [
    ("全年只有 210 个对话。", ["sessions.total"]),
    ("全年用掉 420 Token。", ["tokens.total"]),
    ("全年用掉 2.45B Token。", ["sessions.total"]),
    ("全年有 420 天有记录。", ["activity.days_active"]),
    ("全年有 210 天有记录。", ["sessions.total"]),
    ("最长连肝 210 天。", ["activity.streak_days"]),
    ("全年活跃 32 天。", ["activity.days_active"]),
    ("全年折合 $420。", ["cost.usd"]),
    ("全年花费 420。", ["cost.usd"]),
    ("420 active days on record.", ["activity.days_active"]),
    ("全年 420 个活跃日。", ["activity.days_active"]),
    ("Token 总数 420。", ["tokens.total"]),
    ("Sessions: 210.", ["sessions.total"]),
    ("今年做了 3 个项目。", ["projects.count"]),
])
def test_w25_bad_metric_bindings_are_replaced(text: str, evidence: list[str]) -> None:
    census = _census("zh")
    offline = angles.build(census, "magazine", semantic=_semantic(census))
    accepted = _accepted_insight(census, text, evidence)
    assert text not in json.dumps(angles.build(
        census, "magazine", semantic=_semantic(census),
        call=lambda *_a, **_k: _angle_payload(census, text, evidence),
    ), ensure_ascii=False)
    assert accepted == offline["insights"][0]["text"]


@pytest.mark.parametrize(("text", "evidence", "language"), [
    ("全年 420 个对话，2.45B Token。", ["sessions.total", "tokens.total"], "zh"),
    ("全年 210 天有记录，最长连肝 32 天。",
     ["activity.days_active", "activity.streak_days"], "zh"),
    ("全年折合 $76,092，缓存命中 65.0%。",
     ["cost.usd", "tokens.cache_hit_ratio"], "zh"),
    ("You had 420 sessions and 2.45B tokens this year.",
     ["sessions.total", "tokens.total"], "en"),
    ("You were active on 210 days with a 32-day streak.",
     ["activity.days_active", "activity.streak_days"], "en"),
    ("210 active days on record.", ["activity.days_active"], "en"),
    ("Token 总数 2.45B。", ["tokens.total"], "zh"),
    ("Sessions: 420.", ["sessions.total"], "zh"),
])
def test_w25_correct_metric_bindings_are_kept(text: str, evidence: list[str],
                                              language: str) -> None:
    census = _census(language)
    assert _accepted_insight(census, text, evidence, language=language) == text


def test_w25_card_badge_uses_same_fact_binding() -> None:
    census = _census("zh")
    offline = angles.build(census, "magazine", semantic=_semantic(census))
    bad = angles.build(
        census, "magazine", semantic=_semantic(census),
        call=lambda *_a, **_k: {
            "card_badge": "420 Token 常驻",
            "insights": [{"text": "全年 420 个对话。", "evidence": ["sessions.total"]}],
        },
    )
    assert bad["card_badge"] == offline["card_badge"]
    good = angles.build(
        census, "magazine", semantic=_semantic(census),
        call=lambda *_a, **_k: {
            "card_badge": "2.45B常驻",
            "insights": [{"text": "全年 420 个对话。", "evidence": ["sessions.total"]}],
        },
    )
    assert good["card_badge"] == "2.45B常驻"


def test_w25_narrative_p1_p4_rejects_swaps_and_keeps_correct_copy() -> None:
    census = _census("zh")
    semantic = _semantic(census)
    fallback = narrative.offline(census, lang="zh", semantic=semantic)
    payload = {
        "p1": {
            "headline": "全年烧了 2.45B Token",
            "input_line": "72.0% 都在读上下文，其中 65.0% 命中缓存",
            "output_line": "真正写出来的只有 8.0%",
            "bill_note": "折合官方 API 价 $120,000",
        },
        "p2": {
            "headline": "今年最常用的是 Claude Code 与 Codex",
            "agent_note": "Claude Code 跑了 300 个对话，Codex 跑了 80 个",
            "model_note": "Claude Opus 4.5 占 65%，GPT-5 占 20%",
        },
        "p3": {
            "headline": "全年 210 天有记录",
            "busiest_note": "最狠的一天是 12 月 14 日，一天烧了 120M Token，连续 32 天没断",
            "late_note": "最晚的一条记录是 04:25，凌晨占了 17.0%",
        },
        "p4": {
            "headline": "今年完成了 7 个项目。",
            "labels_note": "",
        },
    }
    accepted = narrative.build(
        census, call=lambda *_a, **_k: json.dumps(payload, ensure_ascii=False),
        lang="zh", semantic=semantic,
    )
    assert accepted["p1"]["headline"] == payload["p1"]["headline"]
    assert accepted["p1"]["input_line"] == payload["p1"]["input_line"]
    assert accepted["p1"]["output_line"] == payload["p1"]["output_line"]
    assert accepted["p1"]["bill_note"] == fallback["p1"]["bill_note"]
    assert accepted["p2"]["agent_note"] == payload["p2"]["agent_note"]
    assert accepted["p2"]["model_note"] == payload["p2"]["model_note"]
    assert accepted["p3"]["headline"] == payload["p3"]["headline"]
    assert accepted["p3"]["busiest_note"] == payload["p3"]["busiest_note"]
    assert accepted["p3"]["late_note"] == payload["p3"]["late_note"]
    assert accepted["p4"]["headline"] == payload["p4"]["headline"]
    assert "p1.bill_note" in accepted["dropped"]

    bad_payload = copy.deepcopy(payload)
    bad_payload["p1"].update({"headline": "全年用掉 420 Token",
                              "input_line": "65.0% 的对话都写了出来"})
    bad_payload["p2"].update({"agent_note": "Claude Code 跑了 210 个对话，Codex 跑了 80 个"})
    bad_payload["p3"].update({"headline": "全年有 420 天有记录",
                              "late_note": "最晚的一条记录是 05:00，凌晨占了 17.0%"})
    bad_payload["p4"].update({"headline": "今年完成了 3 个项目"})
    rejected = narrative.build(
        census, call=lambda *_a, **_k: json.dumps(bad_payload, ensure_ascii=False),
        lang="zh", semantic=semantic,
    )
    for slot, field in (("p1", "headline"), ("p1", "input_line"),
                        ("p2", "agent_note"), ("p3", "headline"),
                        ("p3", "late_note"), ("p4", "headline")):
        assert f"{slot}.{field}" in rejected["dropped"]
        assert rejected[slot][field] == fallback[slot][field]


# ---------------------------------------------------------------- W25：正项目数 / 零项目 / 榜单短于总数
@pytest.mark.parametrize(("text", "language", "want"), [
    ("今年完成了 7 个项目。", "zh", ""),
    ("今年完成了 3 个项目。", "zh", "不一致"),
    ("今年完成了 八个项目。", "zh", "不一致"),
    ("You worked on 7 projects this year.", "en", ""),
    ("You worked on 3 projects this year.", "en", "不一致"),
    ("You worked on eight projects this year.", "en", "不一致"),
])
def test_w25_project_claim_positive_count_uses_total_not_leaderboard(
        text: str, language: str, want: str) -> None:
    reason = angles._project_claim_reason(text, language, count=7)
    if want:
        assert want in reason
    else:
        assert reason == ""


def test_w25_project_claim_zero_rejects_any_project_assertion() -> None:
    assert angles._project_claim_reason("今年完成了 0 个项目。", "zh", count=0)
    assert angles._project_claim_reason("今年完成了一个项目。", "zh", count=0)
    assert angles._project_claim_reason("You worked on 0 projects this year.", "en", count=0)
    assert angles._project_claim_reason("You worked on one project this year.", "en", count=0)


def test_w25_project_count_positive_and_zero_in_angles_and_narrative() -> None:
    census = _census("zh", project_count=7, top_size=3)
    semantic = _semantic(census)
    for text in ("今年完成了 7 个项目。", "You worked on 7 projects this year."):
        want = text
        payload = {"insights": [{"text": text, "evidence": ["projects.count"]}]}
        doc = angles.build(
            census if text.startswith("You") is False else _census("en", project_count=7, top_size=3),
            "magazine", semantic=semantic, call=lambda *_a, **_k: payload,
        )
        assert doc["insights"][0]["text"] == want
        built = narrative.build(
            census if text.startswith("You") is False else _census("en", project_count=7, top_size=3),
            call=lambda *_a, **_k: json.dumps({"p4": {"headline": text}}, ensure_ascii=False),
            lang="zh" if not text.startswith("You") else "en", semantic=semantic,
        )
        assert built["p4"]["headline"] == want

    zero = _census("zh", project_count=0, top_size=0)
    fallback = narrative.offline(zero, lang="zh", semantic=_semantic(zero))
    built_zero = narrative.build(
        zero,
        call=lambda *_a, **_k: json.dumps({"p4": {"headline": "今年完成了 0 个项目。"}},
                                          ensure_ascii=False),
        lang="zh", semantic=_semantic(zero),
    )
    assert "p4.headline" in built_zero["dropped"]
    assert built_zero["p4"]["headline"] == fallback["p4"]["headline"]


# ---------------------------------------------------------------- W26：原话字面保真 / 来源区分
def _template_function(name: str) -> str:
    source = render.TEMPLATE_PATH.read_text(encoding="utf-8")
    start = source.index(f"  function {name}(v) {{")
    end = source.index("\n  }\n", start) + len("\n  }\n")
    return source[start:end]


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 node 执行模板中的真实 JS 函数")
def test_w26_plain_quote_preserves_literal_and_plain_copy_only_strips_real_markup() -> None:
    script = "\n".join([
        _template_function("plainQuote"),
        _template_function("plainCopy"),
        "const literal = " + json.dumps(QUOTE, ensure_ascii=False) + ";",
        "const marked = " + json.dumps("**重点**里的 __init__ 和 2*3*4", ensure_ascii=False) + ";",
        "console.log(JSON.stringify({quote: plainQuote(literal), "
        "markedQuote: plainQuote(marked), copy: plainCopy(marked)}));",
    ])
    done = subprocess.run(
        [shutil.which("node"), "-e", script], capture_output=True, text=True,
        timeout=30, check=False,
    )
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout)
    assert got["quote"] == QUOTE
    assert got["markedQuote"] == "**重点**里的 __init__ 和 2*3*4"
    assert got["copy"] == "重点里的 __init__ 和 2*3*4"


def test_w26_quote_survives_upstream_angles_and_narrative_scrub() -> None:
    for language in ("zh", "en"):
        census = _census(language)
        bundle = angles.build(census, "magazine", semantic=_semantic(census))
        assert bundle["golden_quote"] == QUOTE
        assert bundle["golden_quote_source"] == "user"
        story = narrative.build(census, angle=bundle, lang=language, semantic=_semantic(census))
        assert story["p5"]["golden_quote"] == QUOTE
        assert story["p5"]["golden_quote_source"] == "user"


def _rich_html(language: str = "zh") -> str:
    census = _census(language)
    semantic = _semantic(census)
    themes_doc = themes.build(census)
    story = narrative.build(census, lang=language, semantic=semantic, themes=themes_doc)
    bundle = angles.build(census, "magazine", semantic=semantic)
    doc = render.render_html(
        census, story, semantic=semantic, themes=themes_doc, angles=bundle, lang=language,
    )
    return doc


def test_w26_rendered_payload_keeps_quote_literally() -> None:
    html = _rich_html()
    assert QUOTE in html
    assert "__init__" in html and "2*3*4" in html


def test_w26_chromium_visible_screens_and_poster_svg_keep_quote_literally() -> None:
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:  # noqa: BLE001  # pragma: no cover - 本机缺少浏览器时交给带缓存的环境
            pytest.skip(f"Chromium unavailable: {exc}")
        page = browser.new_page()
        page.set_content(_rich_html(), wait_until="load")
        page.wait_for_function("document.querySelectorAll('#p1 svg text').length > 0")
        page.keyboard.press("Home")
        boxes: dict[int, dict[str, str]] = {}
        for index in range(1, 6):
            page.wait_for_function(
                "n => document.body.dataset.card === String(n)", arg=index,
            )
            boxes[index] = {
                "text": page.locator(f"#p{index}").text_content() or "",
                "svg": page.locator(f"#p{index} svg").text_content() or "",
            }
            if index < 5:
                page.keyboard.press("ArrowRight")
        poster = page.locator("#p5 svg").evaluate(
            "svg => new XMLSerializer().serializeToString(svg)",
        )
        golden_parts = page.locator("#golden-quote text").all_text_contents()
        browser.close()

    compact = "".join(QUOTE.split())
    for index in (3, 4):
        for value in boxes[index].values():
            assert "__init__" in value
            assert "2*3*4" in value
            assert compact in "".join(value.split())
    deduped = []
    for part in golden_parts:
        if not deduped or deduped[-1] != part:
            deduped.append(part)
    assert "".join("".join(deduped).split()) == compact
    golden_group = re.search(r'<g id="golden-quote"[^>]*>(.*?)</g>', poster, flags=re.S)
    assert golden_group is not None
    poster_deduped = []
    for part in re.findall(r"<text\b[^>]*>(.*?)</text>", golden_group.group(1), flags=re.S):
        if not poster_deduped or poster_deduped[-1] != part:
            poster_deduped.append(part)
    assert compact == "".join("".join(poster_deduped).split())


# ---------------------------------------------------------------- W26：英中字段语言校验
@pytest.mark.parametrize("text", [
    "今年大部分工作都在 Claude Code 里面完成。",
    "我们用 Codex 和 Cursor 写了很多代码。",
    "Claude Code 帮我把整个项目重构完了。",
])
def test_w26_english_rejects_chinese_prose_even_with_brand_names(text: str) -> None:
    assert not localization.field_language_ok(text, "en")


@pytest.mark.parametrize("text", [
    "Most of this year's work happened in Claude Code.",
    "I used Claude Code, Codex and Gemini CLI for 420 sessions.",
    "I worked on 星河 Studio with Claude Code this year.",
    "The project 薪酬复核 shipped with Agent and Token support.",
])
def test_w26_english_accepts_brand_project_and_technical_names(text: str) -> None:
    assert localization.field_language_ok(text, "en", allowed_terms=("星河 Studio", "薪酬复核"))


@pytest.mark.parametrize("text", [
    "今年在 Claude Code 里完成了 420 个对话，用了不少 Token 和 Prompt。",
    "Claude Opus 4.5 占 65%",
    "我用 Agent 和 Prompt 整理了 Token 账单。",
])
def test_w26_chinese_accepts_natural_prose_with_technical_terms(text: str) -> None:
    assert localization.field_language_ok(text, "zh")


@pytest.mark.parametrize("text", [
    "Most work happened in Claude Code.",
    "I used Claude Code and Codex all year.",
    "The whole year was built in 星河 Studio.",
])
def test_w26_chinese_rejects_english_prose_even_with_project_or_brand(text: str) -> None:
    assert not localization.field_language_ok(text, "zh")


@pytest.mark.parametrize(("text", "language"), [
    ("Claude Code", "zh"),
    ("Claude Opus 4.5", "zh"),
    ("Claude Code", "en"),
    ("Agent / Token / Prompt / Session", "zh"),
    ("Agent / Token / Prompt / Session", "en"),
])
def test_w26_pure_brand_and_technical_references_are_not_misfired(
        text: str, language: str) -> None:
    assert localization.field_language_ok(text, language)


def test_w26_english_report_rejects_chinese_model_copy_and_keeps_valid_english() -> None:
    census = _census("en")
    semantic = _semantic(census)
    offline = angles.build(census, "magazine", semantic=semantic)
    bad_text = "今年大部分工作都在 Claude Code 里面完成。"
    bad = angles.build(
        census, "magazine", semantic=semantic,
        call=lambda *_a, **_k: {"insights": [
            {"text": bad_text, "evidence": ["sessions.total"]},
        ]},
    )
    assert bad["insights"][0]["text"] == offline["insights"][0]["text"]
    assert bad_text not in json.dumps(bad, ensure_ascii=False)

    good_text = "Most work happened in Claude Code and 薪酬复核 across 420 sessions."
    good = angles.build(
        census, "magazine", semantic=semantic,
        call=lambda *_a, **_k: {"insights": [
            {"text": good_text, "evidence": ["sessions.total"]},
        ]},
    )
    assert good["insights"][0]["text"] == good_text

    story = narrative.build(
        census, lang="en", semantic=semantic,
        call=lambda *_a, **_k: json.dumps({
            "p1": {"headline": bad_text},
            "p3": {"late_note": "The latest record was at 04:25 in 薪酬复核."},
        }, ensure_ascii=False),
    )
    fallback = narrative.offline(census, lang="en", semantic=semantic)
    assert story["p1"]["headline"] == fallback["p1"]["headline"]
    assert "p1.headline" in story["dropped"]
    assert story["p3"]["late_note"] == "The latest record was at 04:25 in 薪酬复核."
    assert story["p5"]["golden_quote"] == QUOTE


def test_w26_user_quote_is_not_translated_or_language_checked_in_english_report() -> None:
    census = _census("en")
    bundle = angles.build(census, "magazine", semantic=_semantic(census))
    assert bundle["golden_quote"] == QUOTE
    story = narrative.build(census, angle=bundle, lang="en", semantic=_semantic(census))
    assert story["p5"]["golden_quote"] == QUOTE
    assert story["p5"]["golden_quote_source"] == "user"


# ---------------------------------------------------------------- W24 接口同步：已知小计 / 无有价用量 / 有价小计 0.00
def _billing_story(cost_patch: dict | None = None, total_patch: dict | None = None) -> dict:
    census = _census("zh")
    story = narrative.build(census, lang="zh", semantic=_semantic(census))
    view = copy.deepcopy(story["billing"])
    if total_patch:
        view["total"].update(total_patch)
        for row in view["rows"]:
            if row.get("id") == "total":
                row.update(total_patch)
    if cost_patch:
        view["cost"].update(cost_patch)
    story["billing"] = view
    return story


def test_billing_template_consumes_known_subtotal_and_priced_usage_flags() -> None:
    sync_api = pytest.importorskip("playwright.sync_api")
    census = _census("zh")

    partial_total = _billing_story(total_patch={
        "available": False, "value": None, "known_sum": 110000,
        "label": "已知小计", "display": "110,000", "status": "partial",
        "status_text": "未完整上报",
    })
    no_priced = _billing_story(cost_patch={
        "available": False, "priced": False, "status": "unpriced",
        "has_priced_usage": False, "amount": None, "display": "—",
        "known_subtotal": None, "known_subtotal_display": "—",
        "cache_savings": {"value": 0.0, "display": "$0.00", "label": "Prompt 缓存替你省下"},
        "raw_cost": {"value": 0.0, "display": "$0.00", "label": "无缓存原价约"},
        "note": "有未计价模型：已保留其 Token，不给默认价格。",
    })
    no_priced["billing"]["note"] = no_priced["billing"]["cost"]["note"]
    no_priced["billing"]["accessible"] = (
        "2026 年度账单：有未计价模型：已保留其 Token，不给默认价格。"
    )
    zero_subtotal = _billing_story(cost_patch={
        "available": False, "priced": False, "status": "unpriced",
        "has_priced_usage": True, "amount": None, "display": "—",
        "known_subtotal": 0.0, "known_subtotal_display": "$0.00",
        "cache_savings": {"value": 0.0, "display": "$0.00", "label": "Prompt 缓存替你省下"},
        "raw_cost": {"value": 0.0, "display": "$0.00", "label": "无缓存原价约"},
        "note": "有未计价模型：仅显示已计价小计。",
    })
    zero_subtotal["billing"]["note"] = zero_subtotal["billing"]["cost"]["note"]
    zero_subtotal["billing"]["accessible"] = (
        "2026 年度账单：已计价小计 $0.00；有未计价模型：仅显示已计价小计。"
    )

    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:  # noqa: BLE001  # pragma: no cover
            pytest.skip(f"Chromium unavailable: {exc}")
        page = browser.new_page()

        def snap(story: dict) -> dict[str, str]:
            html = render.render_html(
                census, story, semantic=_semantic(census), lang="zh",
            )
            page.set_content(html, wait_until="load")
            page.wait_for_function("document.querySelectorAll('#bill-receipt text').length > 4")
            return {
                "art": " ".join((page.locator("#art1").text_content() or "").split()),
                "receipt": "\n".join(page.locator("#bill-receipt text").all_text_contents()),
                "desc": page.locator("#bill-a11y-desc").text_content() or "",
            }

        partial = snap(partial_total)
        assert "110,000" in partial["art"]
        assert "已知小计" in partial["receipt"] and "110,000" in partial["receipt"]

        unpriced = snap(no_priced)
        assert "未计价" in unpriced["receipt"]
        assert "已计价小计" not in unpriced["receipt"]
        assert "$0.00" not in unpriced["receipt"]
        assert unpriced["desc"] == no_priced["billing"]["accessible"]
        assert "已计价小计" not in unpriced["desc"]

        priced_zero = snap(zero_subtotal)
        assert "已计价小计" in priced_zero["receipt"]
        assert "$0.00" in priced_zero["receipt"]
        assert priced_zero["desc"] == zero_subtotal["billing"]["accessible"]
        browser.close()


def test_billing_new_fields_do_not_leak_subtotal_as_complete_narrative_cost(monkeypatch) -> None:
    from pam.annual_report import billing

    census = _census("zh")
    original_present = billing.present

    def partial_without_priced_usage(tokens, cost, lang="zh", year=None):
        view = copy.deepcopy(original_present(tokens, cost, lang=lang, year=year))
        view["cost"].update({
            "available": False, "priced": False, "status": "unpriced",
            "has_priced_usage": False, "amount": None, "display": "—",
            "known_subtotal": None, "known_subtotal_display": "—",
            "note": "有未计价模型：不给默认价格。",
        })
        return view

    monkeypatch.setattr(billing, "present", partial_without_priced_usage)
    facts = narrative._facts(census, "zh")
    assert facts["usd"] == ""
    angle_facts = angles._facts(
        census, {}, {"traits": (), "goals": (), "projects": (), "claims": ()}, None,
    )
    assert angle_facts["usd"] == ""

    story = narrative.offline(census, lang="zh")
    story["p1"]["bill_note"] = "折合官方 API 价 $0.00"
    checked = narrative.scrub(story, census, anchor_numbers=True)
    assert "p1.bill_note" in checked["dropped"]
