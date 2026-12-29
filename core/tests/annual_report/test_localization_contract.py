# W12 根因 D 回归契约：字段级 / 语言级本地化，单一报告语言行为，结构化事实不被模型覆盖。
#
# 单文件可独立运行：
#   cd core && PYTHONPATH="$PWD/src" .venv/bin/python -m pytest tests/annual_report/test_localization_contract.py -q
#
# 全部数据为合成夹具：不读真实 $HOME、不联网、不调用真实模型。
from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from pam.annual_report import angles, localization, narrative, render, rpc, semantics, themes
from pam.base.route_params import PARAMS
from pam.tools.annual_report import annual_report_tool


def _census(language: str = "zh") -> dict:
    return {
        "schema": "pam.annual_report.census/1",
        "year": 2026,
        "timezone": "Asia/Shanghai",
        "language": language,
        "generated_at": "2026-12-16T12:00:00+08:00",
        "empty": False,
        "tokens": {"total": 2_450_000_000, "input_ratio": 0.72, "output_ratio": 0.08,
                   "cache_hit_ratio": 0.65},
        "cost": {"usd": 76092.0, "raw_cost_usd": 120000.0, "currency": "USD",
                 "by_model": [{"name": "Claude Opus 4.5", "usd": 76092.0}]},
        "sessions": {"total": 420, "human": 190, "spawned": 230},
        "agents": [
            {"id": "claude-code", "name": "Claude Code", "sessions": 300, "tokens": 1_500_000_000,
             "brand_id": "claude_code"},
            {"id": "codex", "name": "Codex", "sessions": 80, "tokens": 600_000_000,
             "brand_id": "codex"},
            {"id": "gemini-cli", "name": "Gemini CLI", "sessions": 40, "tokens": 350_000_000,
             "brand_id": "gemini_cli"},
        ],
        "models": [
            {"id": "claude-opus-4-5", "name": "Claude Opus 4.5", "sessions": 260,
             "tokens": 2_000_000_000, "share": 0.65, "brand_id": "anthropic"},
            {"id": "gpt-5", "name": "GPT-5", "sessions": 100, "tokens": 300_000_000,
             "share": 0.2, "brand_id": "openai"},
            {"id": "gemini-3-pro", "name": "Gemini 3 Pro", "sessions": 60,
             "tokens": 150_000_000, "share": 0.1, "brand_id": "google"},
        ],
        "projects": {"count": 7, "top": [
            {"name": "薪酬复核", "sessions": 160, "tokens": 1_000_000_000,
             "quotes": ["先读 CLAUDE.md 再动代码"]},
            {"name": "Familiar 开源发版", "sessions": 120, "tokens": 800_000_000,
             "quotes": ["改一下间距再睡"]},
            {"name": "星河 Studio", "sessions": 80, "tokens": 400_000_000,
             "quotes": ["把这个报错修掉"]},
        ]},
        "keywords": {"top": [{"word": "发版"}, {"word": "写文档"}]},
        "prompt_pool": ["先读 CLAUDE.md 再动代码", "改一下间距再睡", "这个先放着"],
        "activity": {
            "days_active": 210, "streak_days": 32, "night_share": 0.17, "weekend_share": 0.22,
            "latest_night": {"date": "2026-12-16", "local_time": "04:25", "project": "薪酬复核",
                             "quote": "先读 CLAUDE.md 再动代码"},
            "busiest_day": {"date": "2026-12-14", "sessions": 38, "tokens": 120_000_000,
                            "project": "Familiar 开源发版"},
            "first_day": "2026-01-03", "last_day": "2026-12-16",
            "heatmap": [{"date": "2026-01-03", "tokens": 123},
                        {"date": "2026-12-16", "tokens": 456000}],
        },
        "scan": {"sessions": 420},
        "badges": [],
    }


def _semantic(census: dict) -> dict:
    return {"projects": [{"name": row["name"], "sessions": row["sessions"]}
                         for row in census["projects"]["top"]]}


def _rich_html(language: str) -> str:
    from pam.annual_report import hardware_v3, persona_v3

    census = _census(language)
    semantic = _semantic(census)
    themes_doc = themes.build(census)
    narrative_doc = narrative.offline(census, lang=language, semantic=semantic)
    angles_doc = angles.build(census, "magazine", semantic=semantic, themes=themes_doc, narrative=narrative_doc)
    angles_doc["persona_v3"] = persona_v3.build_persona(census, semantic, themes_doc, lang=language)
    angles_doc["hardware_v3"] = hardware_v3.build_hardware(census, semantic, themes_doc, lang=language)
    return render.render_html(census, narrative_doc, semantic=semantic, themes=themes_doc,
                              angles=angles_doc, lang=language)


def _visible_snapshot(html: str) -> dict:
    """真 Chromium 解析 DOM：只取实际渲染出的 6 屏节点文本、信件弹窗与按钮。"""
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:  # noqa: BLE001  # pragma: no cover - 运行环境没有浏览器时跳过真渲染
            pytest.skip(f"Chromium unavailable: {exc}")
        page = browser.new_page()
        page.set_content(html, wait_until="load")
        page.wait_for_function("document.body.dataset.card === '1'")
        page.keyboard.press("Home")
        screens: dict[str, str] = {}
        for index in range(1, 7):
            page.wait_for_function(
                "n => document.body.dataset.card === String(n)",
                arg=index,
            )
            raw = page.locator(f"#p{index}").text_content() or ""
            screens[f"p{index}"] = " ".join(raw.split())
            if index < 6:
                page.keyboard.press("ArrowRight")
        result = {
            "screens": screens,
            "letter_body": " ".join((page.locator("#letter-body").text_content() or "").split()),
            "buttons": [" ".join(item.split()) for item in page.locator("button:visible").all_inner_texts()],
            "selectors": page.locator("select, [data-lang], [data-language]").count(),
        }
        browser.close()
        return result


# ---------------------------------------------------------------- ① 词表：固定指标、标题、按钮、单位
def test_localization_catalog_fixes_titles_labels_buttons_units_in_one_place():
    assert localization.normalize_language("zh-CN") == "zh"
    assert localization.normalize_language("en_US") == "en"
    assert localization.normalize_language("fr") == "zh"
    assert localization.report_title(2026, "zh") == "2026 年终总结"
    assert localization.report_title(2026, "en") == "2026 Year in Review"

    zh_terms = localization.terms("zh")
    assert zh_terms["sessions"] == "对话"
    assert zh_terms["tools"] == "使用的工具"
    assert zh_terms["tokens"] == "Token"
    en_terms = localization.terms("en")
    assert (en_terms["sessions"], en_terms["tools"], en_terms["tokens"]) == ("Sessions", "Agents", "Tokens")

    zh = localization.template_copy("zh")
    assert zh["p1receipt"] == "年度账单 / Token 小票"
    assert zh["p2head"] == "今年最常用的工具与模型"
    assert zh["p2tools"] == "使用的工具" and zh["fAgent"] == "最常用的工具"
    assert zh["p2ses"] == zh["unitSession"] == "对话"
    assert zh["unitSessionSuffix"] == " 个对话"
    assert zh["p3days"] == "天"
    assert zh["p5title"] == "年度硬件"
    assert zh["idealHardware"] == "最适合你的 Agent Computer"
    assert zh["suggestedBuild"] == "桌面算力"
    assert zh["p5reangle"] == "换个视角"
    assert zh["ev"]["sessions.total"] == "全年对话"
    assert zh["ev"]["agents"] == "使用的工具"
    assert zh["pageTitles"] == ["年度账单", "年度搭档", "时间节律", "年度人格", "年度硬件", "岁末来信"]
    assert zh["p1title"] == "年度账单" and zh["p6title"] == "岁末来信"

    en = localization.template_copy("en")
    assert en["p1receipt"] == "Annual bill / token receipt"
    assert en["p2agent"] == "Top agents" and en["p2model"] == "Top models"
    assert en["p2ses"] == "sessions" and en["p2tok"] == "tokens"
    assert en["unitSessionSuffix"] == " session"
    assert en["p5title"] == "Annual Hardware"
    assert en["idealHardware"] == "Your Best-Fit Agent Computer"
    assert en["suggestedBuild"] == "Desktop Compute"
    assert en["p5reangle"] == "another angle"
    assert en["pageTitles"] == ["Annual Bill", "Annual Crew", "Rhythm of the Year",
                                "Annual Persona", "Annual Hardware", "Year-End Letter"]
    assert en["p1title"] == "Annual Bill" and en["p6title"] == "Year-End Letter"

    # 每次返回独立副本；单一语言词表不混入另一语言的对应文案。
    zh["p5reangle"] = "mutated"
    assert localization.template_copy("zh")["p5reangle"] == "换个视角"
    assert "Save 9:16 poster" not in json.dumps(localization.template_copy("zh"), ensure_ascii=False)
    assert "保存竖屏海报" not in json.dumps(localization.template_copy("en"), ensure_ascii=False)

    source = render.TEMPLATE_PATH.read_text(encoding="utf-8")
    assert "function tr(zh, en)" not in source
    assert "var T = {" not in source
    assert "window.PAM_WRAPPED_COPY = __PAM_WRAPPED_COPY__" in source
    assert "T.columnTools" in source and "T.columnModels" in source


# ---------------------------------------------------------------- ② 实际渲染后的可见 DOM / 按钮
def test_rendered_visible_copy_is_natural_chinese_and_regular_english():
    zh = _visible_snapshot(_rich_html("zh"))
    assert zh["selectors"] == 0, "不添加语言选择器 / 双语入口"
    p1, p2, p3, p4, p5, p6 = (zh["screens"][f"p{i}"] for i in range(1, 7))
    assert "年度账单" in p1 and "Token" in p1
    assert "缓存命中" in p1 and "用量前三名" in p1 and "全部模型合计" in p1
    assert "使用的工具" in p2 and "模型" in p2 and "Claude Code" in p2
    assert "Agent 排行" not in p2 and "Token" in p2
    assert "时间节律" in p3 and "210 天" in p3
    assert "年度人格" in p4 and "年度硬件" in p5 and "Agent Computer" in p5 and "岁末来信" in p6
    assert "给你的一封信" in p6 and "读完整封信" in p6
    assert "保存竖屏海报" not in " ".join(zh["buttons"])
    assert "Save 9:16 poster" not in " ".join(zh["buttons"])
    assert "Read the full letter" not in p6
    assert "Claude Opus 4.5" in p1 and "Claude Opus 4.5" in p2

    en = _visible_snapshot(_rich_html("en"))
    assert en["selectors"] == 0
    e1, e2, e3, e4, e5, e6 = (en["screens"][f"p{i}"] for i in range(1, 7))
    assert "Annual Bill" in e1 and "CACHE HIT" in e1 and "Top 3 by usage" in e1 and "All models" in e1
    assert "Agents" in e2 and "Models" in e2 and "Claude Code" in e2 and "tokens" in e2.lower()
    assert "Rhythm of the Year" in e3 and "210 days" in e3
    assert "Annual Persona" in e4 and "Annual Hardware" in e5 and "Agent Computer" in e5 and "Year-End Letter" in e6
    assert "A letter for you" in e6 and "Read the full letter" in e6
    assert "Save 9:16 poster" not in " ".join(en["buttons"])
    assert "保存竖屏海报" not in " ".join(en["buttons"])
    assert "读完整封信" not in e6
    assert "Claude Opus 4.5" in e1 and "Claude Opus 4.5" in e2


# ---------------------------------------------------------------- ③ 原文 / 专名 / 技术术语
def test_original_quotes_projects_brands_and_identifiers_are_verbatim():
    quote = "我记得那晚读完 CLAUDE.md 才跑完 20 个 Session"
    zh = _census("zh")
    zh["prompt_pool"] = [quote]
    zh["projects"]["top"][0]["name"] = "Session 整理与归档"
    zh["projects"]["top"][0]["quotes"] = [quote]
    semantic = _semantic(zh)

    bundle = angles.build(zh, "magazine", semantic=semantic)
    assert bundle["golden_quote"] == quote and bundle["golden_quote_source"] == "user"
    rows = themes.build(zh)["themes"]
    assert rows[0]["title"] == "Session 整理与归档"
    assert rows[0]["summary"].startswith("160 个对话")

    # 不把 Session 做成全局禁词：中文表达框架 + 准确技术词可采信，语义名同理。
    normalized, reason = angles._insight("20 个 Session 落在半夜，先读 CLAUDE.md 再动代码", "zh")
    assert normalized.startswith("20 个 Session") and reason == ""
    assert themes._title_ok("Session 整理与归档", "zh")
    assert themes._summary_ok("12 个 Session，主要在发版上", "zh")
    assert semantics._name_ok("Session 整理与归档", "zh")
    assert narrative.banned_hits(quote) == []

    en = _census("en")
    en_doc = narrative.offline(en, lang="en", semantic=_semantic(en))
    joined_en = "\n".join(narrative.public_texts(en_doc).values())
    assert "sessions" in joined_en.lower() and "Token" in joined_en
    payload = {
        "card_badge": "On call at 04:25",
        "insights": [
            {"text": "Sessions stayed on this machine across 3 agents using Claude Code.",
             "evidence": ["sessions.total", "agents.count"]},
        ],
    }
    accepted = angles.build(en, "magazine", semantic=_semantic(en), call=lambda *_a, **_k: payload)
    assert accepted["engine"] == "llm"
    assert accepted["insights"][0]["text"] == payload["insights"][0]["text"]
    assert accepted["card_badge"] == payload["card_badge"]
    # 英文字段语言校验仍拦纯中文句，但不误杀报价里的中文原文（golden_quote 不经过字段语言改写）。
    _norm, wrong_lang = angles._insight("全年 210 天有记录", "en")
    assert wrong_lang.startswith("字段语言不符：en")


# ---------------------------------------------------------------- ④ 模型不得改账单、项目数等结构化事实
def test_model_copy_cannot_override_deterministic_numbers_or_project_facts():
    census = _census("zh")
    fallback = narrative.offline(census, lang="zh", semantic=_semantic(census))

    def fake_narrative(_prompt: str, **_kwargs: object) -> str:
        return json.dumps({
            "lang": "en",  # 模型不能切报告语言
            "p1": {"headline": "今年烧了 987654B Token，账单 $987654",
                   "bill_note": "折合官方 API 价约 $120,000"},  # 这个数在 census 里是 raw_cost，不是实付账单
            "p2": {"agent_note": "跑了 987654 个对话"},
            "p4": {"headline": "今年在折腾 210 个项目"},  # 210 是活跃天数，不是项目数
        }, ensure_ascii=False)

    built = narrative.build(census, call=fake_narrative, lang="zh", semantic=_semantic(census))
    public = "\n".join(narrative.public_texts(built).values())
    assert "987654" not in public
    assert built["p1"]["headline"] == fallback["p1"]["headline"]
    assert built["p1"]["bill_note"] == fallback["p1"]["bill_note"]
    assert built["p2"]["agent_note"] == fallback["p2"]["agent_note"]
    assert built["p4"]["headline"] == "今年在折腾 7 个项目"
    assert built["lang"] == "zh"

    offline_angles = angles.build(census, "magazine", semantic=_semantic(census))
    bad_angles = {
        "card_badge": "账单 $120,000 常驻",
        "insights": [
            {"text": "今年折腾了 210 个项目", "evidence": ["projects.count"]},
            {"text": "账单 $120,000，缓存命中 65.0%", "evidence": ["cost.usd", "tokens.cache_hit_ratio"]},
            {"text": "全年 210 天有记录", "evidence": ["activity.days_active"]},
        ],
        "golden_quote": "改一下间距再睡",
    }
    merged = angles.build(census, "magazine", semantic=_semantic(census),
                          call=lambda *_a, **_k: bad_angles)
    assert "987654" not in json.dumps(merged, ensure_ascii=False)
    assert merged["card_badge"] == offline_angles["card_badge"]
    assert merged["insights"][0]["text"] == offline_angles["insights"][0]["text"]
    assert merged["insights"][1]["text"] == offline_angles["insights"][1]["text"]
    assert merged["insights"][2]["text"] == "全年 210 天有记录"

    # 主题占比只按 census 目录 Session 数重算，模型自报 0.99 不生效。
    payload = {"themes": [
        {"title": "薪酬复核与日常", "summary": "围绕薪酬核对做了一年的整理与复核", "projects": [0], "share": 0.99},
        {"title": "开源发版与文档", "summary": "把开源发版的文档和流程补齐", "projects": [1], "share": 0.99},
    ]}
    themed = themes.build(census, call=lambda *_a, **_k: json.dumps(payload, ensure_ascii=False))
    assert themed["engine"] == "llm"
    assert [row["share"] for row in themed["themes"]] == [round(160 / 420, 4), round(120 / 420, 4)]

    # 即使有人把脏叙事直接递给渲染层，账单与项目计数仍从 census 的可见字段上屏。
    dirty_narrative = narrative.offline(census, lang="zh", semantic=_semantic(census))
    dirty_narrative["p1"]["headline"] = "今年烧了 987654B Token"
    dirty_narrative["p1"]["bill_note"] = "折合官方 API 价约 $987654"
    dirty_narrative["p4"]["headline"] = "今年在折腾 987654 个项目"
    semantic = _semantic(census)
    html = render.render_html(census, dirty_narrative, semantic=semantic,
                              themes=themes.build(census), angles=offline_angles, lang="zh")
    visible = _visible_snapshot(html)["screens"]
    assert "2.45B" in visible["p1"] and "$76,092" in visible["p1"]
    assert "987654" not in visible["p1"] + visible["p4"]
    assert "210 天" in visible["p4"] and "420" in visible["p4"]


# ---------------------------------------------------------------- ⑤ prompt：字段级、按语言，不设全局禁词
def test_prompts_inject_field_and_language_rules_not_global_bans():
    zh_census, en_census = _census("zh"), _census("en")
    zh_prompts = {
        "semantics": semantics.prompt(semantics._material(zh_census)),
        "narrative": narrative.prompt(zh_census, "zh", angle="magazine"),
        "themes": themes.prompt(zh_census),
        "angles": angles.prompt(zh_census, "magazine"),
    }
    en_prompts = {
        "semantics": semantics.prompt(semantics._material(en_census)),
        "narrative": narrative.prompt(en_census, "en", angle="magazine"),
        "themes": themes.prompt(en_census),
        "angles": angles.prompt(en_census, "magazine"),
    }
    for stage, text in zh_prompts.items():
        assert "本地化契约（字段级）" in text, stage
        assert "不设“Session”等全局禁词" in text, stage
        assert "使用的工具" in text and "对话" in text, stage
        assert "真实项目名" in text and "原话" in text, stage
        assert "不写英文 `Session`" not in text, stage
        assert "{{" not in text and "localization_rules" not in text, stage
    for stage, text in en_prompts.items():
        assert "Language requirement: English" in text, stage
        assert "English only" in text, stage
        assert "never translate" in text, stage
        assert "{{" not in text and "localization_rules" not in text, stage
    en_all = "\n".join(en_prompts.values())
    for noun in ("Sessions", "Agents", "Tokens"):
        assert noun in en_all
    assert "不写英文" not in "\n".join(zh_prompts.values())

    assert set(localization.field_rules("themes", "zh")) == {"themes[].title", "themes[].summary"}
    assert "card_badge" not in localization.field_rules("angles", "en")
    assert "golden_quote" not in localization.field_rules("angles", "en")
    zh_angle_rules = localization.field_rules("angles", "zh")
    assert "letter" in zh_angle_rules and "letter_preview" in zh_angle_rules
    assert "1800" in zh_angle_rules["letter"] and "2–3" not in zh_angle_rules["letter"]
    en_angle_prompt = localization.prompt_rules("angles", "en")
    assert "600 words" in en_angle_prompt and "55 words" not in en_angle_prompt
    assert "1 to 14 paragraphs" in en_angle_prompt and "2-3 short paragraphs" not in en_angle_prompt
    assert localization.field_language_ok("Claude Opus 4.5 占 65%", "zh")
    assert not localization.field_language_ok("280 active days on record", "zh")
    assert localization.field_language_ok("Claude Opus 4.5 carried 65% of the load", "en")
    assert not localization.field_language_ok("全年 210 天有记录", "en")


# ---------------------------------------------------------------- ⑥ App 默认语言 / 明确指定 / 同一份报告
def test_report_language_defaults_to_app_updates_same_report_on_explicit_request(tmp_path, monkeypatch):
    app = SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path / "data", language="zh"), db=None)
    scans: list[object] = []
    published: list[tuple[str, str, str]] = []
    real_module = rpc._module
    fake_census = SimpleNamespace(
        scan=lambda **kw: (scans.append(kw.get("language")) or copy.deepcopy(_census("zh"))),
        CENSUS_VERSION="test",
        census_is_current=lambda _c: True,
    )
    monkeypatch.setattr(rpc, "_module", lambda name: fake_census if name == "census" else real_module(name))
    monkeypatch.setattr(rpc, "_familiar_ctx", lambda _app: None)
    monkeypatch.setattr(rpc, "_caller_for", lambda *_a, **_k: None)
    monkeypatch.setattr(rpc, "_audit", lambda *_a, **_k: {"checked": 0, "leaks": 0, "audited": True})
    now = datetime(2026, 12, 16, 12, tzinfo=timezone(timedelta(hours=8)))
    monkeypatch.setattr(rpc, "clock", SimpleNamespace(now_local=lambda: now))

    def publish(_app, html: str, *, title: str, state: dict, lang: str = "zh", guard=None, year=None) -> dict:
        previous = state.get("artifact") if isinstance(state, dict) else None
        aid = (previous or {}).get("artifact_id") or "art_single"
        published.append((aid, title, lang))
        assert "pam-wrapped-copy" in html and "__PAM_WRAPPED_COPY__" not in html
        return {"artifact_id": aid, "presentation_id": "wgt_single", "embed_token": "emb_single",
                "preview": None}

    monkeypatch.setattr(rpc, "_publish", publish)

    first = rpc.generate(app)
    assert first["ok"] and first["language"] == "zh" and first["title"] == "2026 年终总结"
    assert first["artifact_id"] == "art_single"
    assert first["census_digest"]["projects_count"] == 7
    assert scans == ["zh"]

    # 用户明确要求另一语言：更新同一份 artifact / 同一年状态，不重扫、不重数、不改 App 配置。
    second = rpc.generate(app, language="en")
    assert second["ok"] and second["language"] == "en" and second["title"] == "2026 Year in Review"
    assert second["artifact_id"] == first["artifact_id"] == "art_single"
    assert second["census_digest"] == first["census_digest"]
    assert scans == ["zh"], "切目标语言复用同一份 census，不重新扫盘"
    assert app.cfg.language == "zh"
    assert [row[0] for row in published] == ["art_single", "art_single"]
    assert rpc.latest(app)["language"] == "en" and rpc.latest(app)["title"] == "2026 Year in Review"

    # 不传 language 时仍默认跟随 App；App 没变，所以回到中文，并继续更新同一份。
    third = rpc.generate(app)
    assert third["language"] == "zh" and third["artifact_id"] == "art_single"
    assert scans == ["zh"] and len(published) == 3

    # 客户端 RPC 没有语言选择器参数；只有工具动作在用户明确指定时接受 zh / en。
    assert PARAMS["annual_report.generate"] == ("force",)
    action = annual_report_tool().actions["generate"]
    assert action.params["language"]["enum"] == ["zh", "en"]
    assert "仅当用户明确指定" in action.params["language"]["description"]
    assert "默认省略" in action.params["language"]["description"]


def test_english_repeated_instructions_survive_only_on_p4():
    quote = 'Please review the changes carefully'
    data = {'language': 'en', 'prompt_pool': [quote] * 5 + ['Keep the changes small and focused'] * 3}
    prompts = themes.extract_prompts(data)
    assert prompts == [{'text': quote, 'count': 5}, {'text': 'Keep the changes small and focused', 'count': 3}]
    assert render.boot_payload(data, {}, themes={'prompts': prompts}, lang='en')['themes']['prompts'] == prompts
    assert localization.is_raw_request(quote)
    for other in ['Please review the system prompt', 'Please check /Users/alice/private',
                  'The requested changes look good', 'Please review the other file']:
        data['prompt_pool'] = [quote, other]
        assert themes.extract_prompts(data) == []
    data['prompt_pool'] = [quote] * 5
    data[themes.privacy.PROMPT_EVENT_INDEX_KEY] = {quote: ['one', 'one']}
    assert themes.extract_prompts(data) == []


def test_english_letter_keeps_ordinary_words_but_blocks_billing_disclaimers():
    data = _census('en')
    letter = ('You kept looking for the missing piece until the answer made sense.\n\n'
              'A partial example helped you estimate how much work was still incomplete.')
    assert narrative.banned_hits(letter, 'en') == []
    assert narrative.banned_hits('The bill is incomplete.', 'en') == ['incomplete']
    assert narrative.banned_hits('Partial', 'en', billing=True) == ['Partial']
    doc = angles.build(data, call=lambda *_a, **_kw: {'letter': letter})
    assert narrative.build(data, lang='en', angles_payload=doc)['p5']['letter'] == letter


def test_english_letter_examples_and_offline_counts():
    prompt = angles.prompt(_census('en'), 'magazine')
    samples = [json.loads(line)['letter'] for line in prompt.splitlines() if line.startswith('{"letter":')]
    assert [len(s.split('\n\n')) for s in samples] == [2, 3]
    assert all(angles._letter_ok(s, 'en') for s in samples)
    assert '样例' not in prompt and 'card_badge' not in prompt and 'golden_quote' not in prompt
    for days in ('', '1'):
        facts = {'sessions_total': '1', 'days': days}
        for letter in (angles._offline_letter({}, facts, 'en'), narrative._p5_letter_text({}, 'en', facts)):
            assert '1 session' in letter and '1 sessions' not in letter
    assert '1 project.' in narrative._p5_letter_text({}, 'en', {'projects': '1'})
    assert '3 projects.' in narrative._p5_letter_text({}, 'en', {'projects': '3'})


def test_angles_prompt_uses_assistant_name_fixed_2026_and_direct_pages_context():
    themes = {'themes': [{'title': 'Yearly main thread', 'summary': 'Shipping the report'}],
              'prompts': [{'text': 'Read CLAUDE.md first', 'count': 7}]}
    narrative = {'p1': {'headline': 'P1 headline'}, 'p4': {'labels_note': 'P4 note'}}
    zh = angles.prompt(_census('zh'), 'magazine', themes=themes, narrative=narrative,
                       assistant_name='小满')
    assert '你就是这一年一直陪在用户身边的 小满。2026 年快要结束了' in zh
    assert 'Yearly main thread' in zh and 'Shipping the report' in zh and 'P1 headline' in zh
    assert '{{year}}' not in zh and '{{' not in zh
    en = angles.prompt(_census('en'), 'magazine', themes=themes, narrative=narrative,
                       assistant_name='Mochi')
    assert 'You are Mochi' in en and '2026 is almost over' in en
    assert 'Yearly main thread' in en and 'P1 headline' in en
    assert '{{year}}' not in en and '{{' not in en
