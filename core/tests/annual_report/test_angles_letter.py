# P5 岁末短来信（方案 B）回归：letter 生成 / 分段保留 / 无熬夜护栏 / has_prompt_text /
# 无具名项目护栏 / llm 阶段解析 / narrative 与 render 透传。
#
# 口径：夹具全部手写（不读真实 $HOME、不联网、不调真实模型）；对照自己列一份禁用词。
from __future__ import annotations

import json
import re

import pytest

from pam.annual_report import angles, llm, narrative, render, rpc

BANNED = (
    "AI 分身", "数字分身", "热敏小票", "跨平台武器库", "武器库", "邮票", "指挥句式",
    "含估算来源", "含代理价", "置信度", "硅谷 VC", "VC 尽调", "深夜咨询师", "确诊病历体", "Bonjour",
    "某个凌晨的一次求助", "Project A", "损友锐评", "离谱夸夸榜", "《人物》侧写", "年度确诊单", "会话",
)
NIGHT_WORDS = ("熬夜", "凌晨", "深夜", "通宵", "半夜")
SAMPLE_HEAVY = (
    "你常把一个问题拆到最细，确认每一步都站得住，才肯往下走。\n\n"
    "嘴上说着随便，手上却把每个细节改到顺眼，累了也很少吭声；遇到拿不准的地方，你会把两版并排放在一起，看到底哪一处对不上。\n\n"
    "这一年快过去了，偶尔也允许自己慢一点。"
)
SAMPLE_LIGHT = (
    "这一年我们只碰过几次面，理过几篇笔记，调过几处间距。\n\n"
    "你每次带着明确的小问题来，解决完就干脆离开，很清醒。\n\n"
    "我们才刚认识，明年有需要随时叫我。"
)


def board(*, night: bool = True, projects: int = 2, projects_top: list | None = None,
          pool: list | None = None, avg_user_chars: float | None = 42.5) -> dict:
    return {
        "schema": "pam.annual_report.census/1", "year": 2026, "language": "zh", "empty": False,
        "generated_at": "2026-12-26T12:00:00+08:00",
        "tokens": {"total": 3_000_000_000, "cache_hit_ratio": 0.8},
        "cost": {"usd": 1234.0},
        "sessions": {"total": 900, "human": 600, "spawned": 300},
        "agents": [{"id": "claude-code", "name": "Claude Code", "sessions": 500, "human": 120}],
        "models": [{"id": "claude-opus-4-5", "name": "Claude Opus 4.5", "sessions": 400, "share": 0.6}],
        "projects": {"count": projects,
                     "top": projects_top if projects_top is not None else [
                         {"name": "Familiar", "sessions": 300}]},
        "activity": {
            "days_active": 140, "streak_days": 38,
            "night_share": 0.14 if night else 0.0,
            "night_sessions": 126 if night else 0,
            "weekend_share": 0.11, "subagent_ratio": 0.33,
            "first_day": "2026-01-02", "last_day": "2026-12-10",
            "avg_user_chars": avg_user_chars if avg_user_chars is not None else 0.0,
            "busiest_day": {"date": "2026-03-02", "sessions": 120, "tokens": 1_000_000},
            "latest_night": ({"date": "2026-12-08", "local_time": "03:15",
                              "text": "别绕直接给根因"} if night else None),
        },
        "prompt_pool": list(pool if pool is not None else ["别绕直接给根因", "帮我把这个爬虫改成异步的"]),
        "keywords": {"top": [{"word": "发版", "count": 12}]},
    }


def assert_letter_shape(text: str, *, language: str = "zh") -> None:
    assert isinstance(text, str) and text.strip() == text
    paragraphs = [p for p in text.split("\n\n") if p.strip()]
    assert 1 <= len(paragraphs) <= 14, f"来信必须是 1–14 小段：{text!r}"
    if language == "zh":
        assert 30 <= len(re.sub(r"\s+", "", text)) <= 1800
    else:
        assert 15 <= len(text.split()) <= 600
    for word in BANNED:
        assert word not in text, f"来信命中禁用词 {word}：{text!r}"
    assert "…" not in text


# ---------------------------------------------------------------- 提示词 / 事实切片
def test_prompt_carries_year_facts_filtered_quotes_and_two_few_shot_tiers() -> None:
    text = angles.prompt(board(pool=["别绕直接给根因", "…", "[已隐去]", "...",
                                     "帮我把这个爬虫改成异步的"]), "magazine")
    assert "2026" in text
    assert "岁末来信" in text and "分档 Few-Shot" in text
    assert "2026年快要结束了，请给我写一封信吧" in text
    assert "1800" in text and "1 到 14 个小段" in text and "不要有标题" in text
    assert "letter_preview" in text and "72" in text
    assert "不是 100 字短笺" not in text
    assert '"has_prompt_text":true' in text.replace(" ", "")
    assert '"first_day":"2026-01-02"' in text.replace(" ", "")
    assert '"last_day":"2026-12-10"' in text.replace(" ", "")
    assert '"named_projects_count":2' in text.replace(" ", "")
    assert '"projects":["Familiar"]' in text.replace(" ", "")
    assert "别绕直接给根因" in text and "帮我把这个爬虫改成异步的" in text
    # 脱敏占位不进 quote_pool
    assert "…" not in angles._quote_hints(board(pool=["…", "[已隐去]"]), {}, None)
    for sample in (SAMPLE_HEAVY, SAMPLE_LIGHT):
        assert sample.replace("\n", "\\n") in text
        assert_letter_shape(sample)
    samples = [json.loads(line)["letter"] for line in text.splitlines()
               if line.startswith('{"letter":')
               and angles._letter_ok(json.loads(line)["letter"], "zh")]
    assert len(samples) == 2
    for sample in samples:
        assert angles._letter_ok(sample, "zh")


def test_prompt_never_feeds_fake_avg_user_chars_or_keywords_without_prompt_text() -> None:
    data = board(night=False, pool=["…", "[已隐去]", "..."], avg_user_chars=1.0)
    data["keywords"] = {"top": [{"word": "无依据关键词", "count": 99}]}
    facts = angles._facts(data, {}, None)
    assert facts["has_prompt_text"] is False
    assert facts["avg_user_chars"] == ""
    assert facts["keywords"] == []
    sliced = angles._slice(data, "magazine", facts)
    assert sliced["facts"]["has_prompt_text"] is False
    assert "avg_user_chars" not in sliced["facts"]
    assert "keywords" not in sliced["facts"]
    prompt = angles.prompt(data, "magazine")
    compact = prompt.replace(" ", "")
    assert '"has_prompt_text":false' in compact
    assert "avg_user_chars" not in prompt
    assert "无依据关键词" not in prompt


def test_prompt_keeps_real_avg_user_chars_and_quotes_when_prompt_text_exists() -> None:
    data = board(pool=["我终于敢跑第一版了"], avg_user_chars=88.5)
    facts = angles._facts(data, {}, None)
    assert facts["has_prompt_text"] is True
    assert facts["avg_user_chars"] == "88.5"
    sliced = angles._slice(data, "magazine", facts)
    assert sliced["facts"]["avg_user_chars"] == "88.5"
    assert sliced["facts"]["keywords"] == ["发版"]
    prompt = angles.prompt(data, "magazine")
    assert "我终于敢跑第一版了" in prompt
    assert '"avg_user_chars":"88.5"' in prompt.replace(" ", "")


# ---------------------------------------------------------------- LLM letter 路径
def test_letter_date_range_in_prompts_body_and_preview() -> None:
    data = board()
    data["activity"].update(first_day="2026-01-27", last_day="2026-12-29", days_active=206)
    missing = "2026 年 1 月 27 日到 12 29 日"
    complete = "2026 年 1 月 27 日到 12 月 29 日"
    for prompt in (angles.prompt(data, "magazine"),
                   angles._repair_prompt(data, "magazine", {}, None, angles._context_signals(None))):
        assert complete in prompt
    assert angles._clean_letter(missing) == complete
    assert angles._clean_letter(complete) == complete
    assert angles._clean_letter("从 1 2日到 12　29 日") == "从 1 月 2 日到 12 月 29 日"
    untouched = "2026 29 日、13 29 日、12 32 日、v3.12 29 日、12 29 日志"
    assert angles._clean_letter(untouched) == untouched
    preview = missing + "，206 天里有近万个问题，\n你反复把同一件事拆开、验证、推翻，再重新开始。"
    letter = preview.replace("\n", "") + "\n\n" + SAMPLE_HEAVY
    bundle = angles.build(data, "magazine", call=lambda *_a, **_k: {"letter": letter, "letter_preview": preview})
    assert bundle["engine"] == "llm"
    assert bundle["letter"] == letter.replace(missing, complete)
    assert bundle["letter_preview"] == preview.replace(missing, complete)
    assert angles.extract_letter_preview(letter).startswith(complete)


def test_llm_letter_is_accepted_cleans_paragraphs_and_clears_golden_quote() -> None:
    raw = ('  "第一段，有真实数字 140 天。\r\n\r\n\r\n第二段，最长连着 38 天。\n\n\n\n第三段。"  ')
    bundle = angles.build(board(), "magazine", call=lambda _p, **_k: {"letter": raw})
    assert bundle["engine"] == "llm"
    assert bundle["letter"] == "第一段，有真实数字 140 天。\n\n第二段，最长连着 38 天。\n\n第三段。"
    assert bundle["card_badge"] == bundle["verdict_title"] == ""
    assert bundle["golden_quote"] == "" and bundle["golden_quote_source"] == ""
    diag = llm.stage_diagnostic(bundle)
    assert diag["parse_result"] == "ok"
    assert diag["accepted_slots"] == 1 and diag["fallback_reason"] is None


@pytest.mark.parametrize("letter", [
    "只有一整段，没有分段，也没有空行。",
    "第一段。\n\n第二段。",
    "这一年有 99999 天都留下了记录，最长连着 38 天，还有很多对话。\n\n第二段。",
    "这一年很长，第一段包含 card_badge 键名。\n\n第二段，最长连着 38 天。",
    "这一年很长，第一段包含脱敏占位…。\n\n第二段，最长连着 38 天。",
    "\n\n".join(["这是一段足够长的来信正文，记录着真实发生过的日子。"] * 15),
    "第一段。\n\n第二段。" + "很长" * 1000,
])
def test_llm_invalid_letter_falls_back_to_offline(letter: str) -> None:
    offline = angles.build(board(), "magazine")
    bundle = angles.build(board(), "magazine", call=lambda _p, **_k: {"letter": letter})
    assert bundle["engine"] == "offline"
    assert bundle["letter"] == offline["letter"]
    assert_letter_shape(bundle["letter"])


# ---------------------------------------------------------------- 熬夜 / 项目 / 长度护栏
def test_no_night_record_rejects_night_words_in_zh_and_en() -> None:
    data = board(night=False)
    for bad in (
        "这一年凌晨三点你还在改 WAL。\n\n最长连着 38 天，140 天有记录。",
        "这一年你常熬夜改代码。\n\n140 天有记录，最长连着 38 天。",
        "Late night debugging at 3am.\n\n140 active days with a 38-day streak.",
        "A midnight fix.\n\n140 active days with a 38-day streak.",
    ):
        language = "en" if bad.isascii() else "zh"
        assert not angles._letter_ok(bad, language, census=data), bad
        bundle = angles.build(data, "magazine", call=lambda _p, _b=bad, **_k: {"letter": _b})
        assert bundle["engine"] == "offline"
        assert not any(word in bundle["letter"] for word in NIGHT_WORDS)


def test_night_words_allowed_when_census_has_night_record() -> None:
    letter = "这一年最记得凌晨三点测试早绿了，你还在拆 WAL 恢复路径。\n\n把脏活丢给我跑，连转了三十八天。"
    assert angles._letter_ok(letter, "zh", census=board(night=True))
    bundle = angles.build(board(night=True), "magazine", call=lambda _p, **_k: {"letter": letter})
    assert bundle["engine"] == "llm" and bundle["letter"] == letter


def test_no_named_projects_rejects_invented_project_claims() -> None:
    data = board(projects=0, projects_top=[{"unnamed": True, "name": "零散记录"}])
    facts = angles._facts(data, {}, None)
    assert facts["named_projects_count"] == 0 and facts["projects"] == []
    for bad in ("这一年做了 5 个项目。\n\n最长连着 38 天。", "Finished 3 projects this year.\n\n140 active days."):
        language = "en" if bad.isascii() else "zh"
        assert not angles._letter_ok(bad, language, census=data), bad
    good = "这一年有记录的日子是 140 天。\n\n最长连着 38 天，很少断，节奏一直很稳。"
    assert angles._letter_ok(good, "zh", census=data)


def test_letter_length_boundaries_zh_and_en() -> None:
    # 中文去空白 30–1800；长信合法、超过 1800 被拒、不足 30 被拒
    ok_long = "甲" * 500 + "。\n\n" + "乙" * 500 + "。"
    assert 30 <= len(re.sub(r"\s+", "", ok_long)) <= 1800
    assert angles._letter_ok(ok_long, "zh", census=board())
    too_long = "甲" * 1000 + "。\n\n" + "乙" * 1000 + "。"
    assert len(re.sub(r"\s+", "", too_long)) > 1800
    assert not angles._letter_ok(too_long, "zh", census=board())
    assert not angles._letter_ok("太短了。\n\n真的。", "zh", census=board())
    # 英文 15–600 words
    en_ok = " ".join(["word"] * 150) + ".\n\n" + " ".join(["edge"] * 150) + "."
    assert len(en_ok.split()) == 300
    assert angles._letter_ok(en_ok, "en", census=board())
    en_too_long = " ".join(["word"] * 350) + ".\n\n" + " ".join(["edge"] * 260) + "."
    assert len(en_too_long.split()) > 600
    assert not angles._letter_ok(en_too_long, "en", census=board())
    assert not angles._letter_ok("Too short.\n\nStill short.", "en", census=board())


def test_long_letter_one_to_fourteen_paragraphs_and_meta_fields() -> None:
    long_letter = "\n\n".join([
        "这一年你把很多个晚上留给了手里的项目，遇到对不上的地方，总要先核对一遍才肯往下走。",
        "有些事你嘴上说得轻，手上却做得很细；改到顺眼之前，很少真的放下。",
        "更多的话不必写满，愿这些真实留下的记录，在年末替你作个见证。",
    ] * 4)
    assert 1 <= len(long_letter.split("\n\n")) <= 14
    assert angles._letter_ok(long_letter, "zh", census=board())
    data = board()
    bundle = angles.build(data, "magazine", call=lambda _p, **_k: {"letter": long_letter})
    assert bundle["engine"] == "llm" and bundle["letter"] == long_letter
    assert bundle["letter_salutation"] == "见字好，"
    assert bundle["letter_signoff"] == "mili\n2026年12月"
    assert bundle["letter_date_label"] == "2026 年 12 月 26 日"
    assert "letter_export_default_hidden" not in bundle
    preview = bundle["letter_preview"]
    lines = preview.split("\n")
    assert 2 <= len(lines) <= 4
    assert len(re.sub(r"\s+", "", preview)) <= 72
    assert re.sub(r"\s+", "", long_letter).startswith(re.sub(r"\s+", "", preview))


def test_model_preview_is_used_when_compliant_else_auto_extracted() -> None:
    data = board()
    letter = "你总把问题拆到最细，确认每一步都站得住，才肯往下走。\n\n这一年 140 天有记录，最长连着 38 天。"
    good_preview = "你总把问题拆到最细，\n确认每一步都站得住，才肯往下走。"
    bundle = angles.build(data, "magazine",
                          call=lambda _p, **_k: {"letter": letter, "letter_preview": good_preview})
    assert bundle["engine"] == "llm" and bundle["letter_preview"] == good_preview
    bad_preview = "这不是正文开头，\n也不合规。"
    bundle2 = angles.build(data, "magazine",
                           call=lambda _p, **_k: {"letter": letter, "letter_preview": bad_preview})
    assert bundle2["engine"] == "llm" and bundle2["letter_preview"] != bad_preview
    assert 2 <= len(bundle2["letter_preview"].split("\n")) <= 4
    assert re.sub(r"\s+", "", letter).startswith(re.sub(r"\s+", "", bundle2["letter_preview"]))


# ---------------------------------------------------------------- 离线 letter
@pytest.mark.parametrize("skin", angles.SKINS)
def test_offline_letter_is_deterministic_two_paragraph_and_grounded(skin: str) -> None:
    data = board()
    bundle = angles.build(data, skin)
    assert bundle["engine"] == "offline"
    assert_letter_shape(bundle["letter"])
    assert "140" in bundle["letter"] and "38" in bundle["letter"]
    assert bundle["letter"] == angles.build(data, skin)["letter"]
    assert angles._letter_ok(bundle["letter"], "zh", census=data)
    # 空盘 / 极稀疏盘面：不编数字、不写熬夜、仍然 2 小段
    empty = {"year": 2026, "empty": True, "tokens": {"total": 0}, "cost": {}, "sessions": {},
             "activity": {}, "projects": {}, "agents": [], "models": []}
    empty_letter = angles.build(empty, skin)["letter"]
    assert_letter_shape(empty_letter)
    assert not re.search(r"\d", empty_letter)
    assert not any(word in empty_letter for word in NIGHT_WORDS)
    assert angles._letter_ok(empty_letter, "zh", census=empty)
    assert 2 <= len(bundle["letter_preview"].split("\n")) <= 4


# ---------------------------------------------------------------- 旧回包兼容 / 阶段解析
def test_old_payload_without_letter_still_compatible() -> None:
    data = board()
    old = {"insights": [{"text": "全年 140 天有记录。", "evidence": ["activity.days_active"]}]}
    bundle = angles.build(data, "magazine", call=lambda _p, **_k: old)
    assert bundle["engine"] == "llm"
    assert bundle["insights"][0]["text"] == "全年 140 天有记录。"
    assert bundle["letter"] == angles.build(data, "magazine")["letter"]


def test_llm_stage_parser_accepts_letter_and_old_shape() -> None:
    parsed = llm.stage_parse_detail('{"letter": "第一段。\\n\\n第二段。"}', "angles")
    assert parsed["parse_result"] == "ok"
    assert parsed["data"]["letter"] == "第一段。\n\n第二段。"
    legacy = llm.stage_parse_detail({"card_badge": "算力远征 3B", "insights": [
        {"text": "全年 140 天有记录。", "evidence": ["activity.days_active"]}]}, "angles")
    assert legacy["parse_result"] == "ok"
    empty = llm.stage_parse_detail({"letter": "   "}, "angles")
    assert empty["parse_result"] == "schema_mismatch"


# ---------------------------------------------------------------- narrative / render 透传
def test_narrative_build_and_scrub_preserve_letter_paragraphs() -> None:
    data = board()
    letter = "第一段，留下 140 天的记录。\n\n第二段，最长连着 38 天。"
    built = {"skin": "magazine", "card_badge": "140 天的记录簿", "subtitle": "你的 2026 AI 年度侧写",
             "insights": [], "golden_quote": "", "letter": letter}
    p5 = narrative._build_p5(data, built)
    assert p5["letter"] == letter and "\n\n" in p5["letter"]
    checked = narrative.scrub(
        {"lang": "zh", "p1": {}, "p2": {}, "p3": {}, "p4": {}, "p5": p5}, data)["narrative"]
    assert checked["p5"]["letter"] == letter
    # 隐私 / 禁用词命中：该字段被拒并回落安全兜底，不让坏内容上屏
    dirty = json.loads(json.dumps(p5))
    dirty["letter"] = "第一段泄漏 /Users/someone/secret.txt。\n\n第二段是年度确诊单。"
    scrubbed = narrative.scrub(
        {"lang": "zh", "p1": {}, "p2": {}, "p3": {}, "p4": {}, "p5": dirty}, data)
    out = scrubbed["narrative"]["p5"]["letter"]
    assert "p5.letter" in scrubbed["dropped"]
    assert "/Users/" not in out and "年度确诊单" not in out
    assert "\n\n" in out


def test_rpc_letter_clears_legacy_fields_after_offline_fallback() -> None:
    data = board()
    angle, _ = rpc._angles_of(data, angle="magazine", call=None, semantic={})
    angle.update(card_badge="奔着月 日天津往返的一年", verdict_title="奔着月 日天津往返的一年",
                 golden_quote="最晚的一条记录停在 04:24。", golden_quote_source="fact")
    story = rpc._narrative_of(data, angle=angle, call=None, semantic={}, themes={}, lang="zh", ctx=None)
    for page in (story["p5"], angle):
        assert page["letter"].strip()
        for key in ("card_badge", "verdict_title", "golden_quote", "golden_quote_source"):
            assert page[key] == ""


def test_render_angles_block_and_boot_payload_preserve_letter_paragraphs() -> None:
    data = board()
    letter = "第一段，留下 140 天的记录。\n\n第二段，最长连着 38 天。"
    angles_doc = {"letter": letter, "skin": "magazine"}
    payload = render.boot_payload(data, narrative.offline(data), angles=angles_doc)
    assert payload["angles"]["letter"] == letter
    assert "letter" not in payload["narrative"]["p5"]
    legacy = narrative.offline(data)
    fallback = render.boot_payload(data, legacy)
    assert fallback["narrative"]["p5"]["letter"] == legacy["p5"]["letter"]
    assert "\n\n" in fallback["narrative"]["p5"]["letter"]
    html = render.render_html(data, narrative.offline(data), angles=angles_doc)
    assert "第一段，留下 140 天的记录。\\n\\n第二段，最长连着 38 天。" in html or \
        "第一段，留下 140 天的记录。\n\n第二段，最长连着 38 天。" in html


# ---------------------------------------------------------------- 小助手称呼 / 固定 2026 / P1–P4 直传
def test_prompt_uses_assistant_name_fixed_2026_and_pages_context() -> None:
    data = board()
    themes = {
        "themes": [{"title": "把年度报告做上线", "summary": "反复打磨 P5 来信", "share": 0.6}],
        "prompts": [{"text": "先读 CLAUDE.md 再动代码", "count": 42},
                    {"text": "好了，继续", "count": 9}, {"text": "测试", "count": 3}],
    }
    narrative = {
        "p1": {"headline": "全年 140 天有记录", "bill_note": "折合 $1,234"},
        "p2": {"headline": "主力模型 Claude", "model_note": "占全年 Token 的 60%"},
        "p3": {"headline": "最长连着 38 天", "late_note": "最晚停在 03:15"},
        "p4": {"headline": "今年在忙这些", "labels_note": "标签说明"},
    }
    text = angles.prompt(data, "magazine", themes=themes, narrative=narrative,
                         assistant_name="小满")
    assert "你就是这一年一直陪在用户身边的 小满。2026 年快要结束了" in text
    assert "{{" not in text and "{{year}}" not in text
    assert "陪在用户身边的 Familiar" not in text
    for marker in ('"p1_overview"', '"p2_tools_models"', '"p3_rhythm"', '"p4_focus"'):
        assert marker in text, marker
    assert "把年度报告做上线" in text and "反复打磨 P5 来信" in text
    assert "先读 CLAUDE.md 再动代码" in text
    assert "好了，继续" not in text and "测试" not in text.split("## 底线与禁忌")[1]
    assert "全年 140 天有记录" in text and "最长连着 38 天" in text


def test_prompt_defaults_assistant_name_to_mili() -> None:
    text = angles.prompt(board(), "magazine")
    assert "你就是这一年一直陪在用户身边的 mili。2026 年快要结束了" in text
    assert "{{year}}" not in text
    # 英文段同步用 {{assistant_name}} 与 2026
    en = dict(board(), language="en", prompt_pool=["别绕直接给根因"])
    en_text = angles.prompt(en, "magazine", assistant_name="栗子")
    assert "You are 栗子" in en_text and "2026 is almost over" in en_text
    assert "{{year}}" not in en_text and "{{assistant_name}}" not in en_text


def test_repair_prompt_uses_fixed_2026_and_pages_context() -> None:
    from types import SimpleNamespace

    context = SimpleNamespace(
        kind="familiar_context", empty=False, scrub=lambda text: text, is_empty=lambda: False,
        goals=("12 月 3 日天津往返",), claims=(), projects=(), portrait={},
    )
    text = angles._repair_prompt(
        board(), "magazine", {}, context, angles._context_signals(context),
        themes={"themes": [{"title": "年度主线", "summary": "一整年的长摘要"}], "prompts": []},
        narrative={"p1": {"headline": "P1 的标题"}}, assistant_name="栗子",
    )
    assert "年份：2026" in text and "2026" in text and "{{year}}" not in text
    assert "栗子" in text
    assert "年度主线" in text and "P1 的标题" in text
    assert "一整年的长摘要" not in text
    assert '"p1_overview"' not in text and "p2_tools_models" not in text
    assert '{"letter":"...","letter_preview":"..."}' in text
    assert "月 日天津往返" not in text and '"goal"' not in text.replace(" ", "")


def test_prompt_drops_digit_mangled_goal_from_context() -> None:
    from types import SimpleNamespace

    context = SimpleNamespace(
        kind="familiar_context", empty=False, scrub=lambda text: text, is_empty=lambda: False,
        goals=("12 月 3 日天津往返",), claims=(), projects=(), portrait={},
    )
    text = angles.prompt(board(), "magazine", context=context)
    assert "月 日天津往返" not in text
    assert '"goal":' not in text.replace(" ", "")


def test_build_threads_themes_narrative_and_assistant_name_into_prompt() -> None:
    data = board()
    captured: list[str] = []
    letter = "第一段，留下了 140 天的记录。\n\n第二段，最长连着 38 天，节奏一直很稳。"
    bundle = angles.build(
        data, "magazine",
        call=lambda prompt, **_k: captured.append(prompt) or {"letter": letter},
        themes={"themes": [{"title": "主题甲", "summary": "摘要甲"}], "prompts": []},
        narrative={"p1": {"headline": "头部文案"}},
        assistant_name="栗子",
    )
    assert bundle["engine"] == "llm" and bundle["letter"] == letter
    assert captured and "栗子" in captured[0]
    assert "主题甲" in captured[0] and "头部文案" in captured[0]
    assert "身边的 mili" not in captured[0]


def test_letter_repair_guidance_names_exact_banned_word() -> None:
    data = board()
    bad_letter = "这一年我们一起开了 140 场会话，节奏一直很稳。\n\n明年我们继续把每一件小事做扎实。"  # annual-words: ignore 测试夹具
    reason, detail = angles._letter_rejection_detail(bad_letter, "zh", census=data)
    assert reason == "banned"
    assert "会话" in detail  # annual-words: ignore 测试断言
    prompt_text = angles._letter_repair_prompt(
        data, "magazine", {}, None, angles._context_signals(None),
        rejection=reason, detail=detail,
    )
    assert "会话" in prompt_text and "对话" in prompt_text  # annual-words: ignore 测试断言
    assert "[rejection: banned]" in prompt_text
    # Second round repairs cleanly when guided with the exact banned word
    seen: list[str] = []
    good_letter = "这一年我们一起开了 140 场对话，节奏一直很稳。\n\n明年我们继续把每一件小事做扎实。"
    def fake_call(p: str, **_k):
        seen.append(p)
        return {"letter": bad_letter if len(seen) == 1 else good_letter}
    bundle = angles.build(data, "magazine", call=fake_call)
    assert bundle["engine"] == "llm"
    assert bundle["letter"] == good_letter
    assert len(seen) == 2 and "[rejection: banned]" in seen[1] and "会话" in seen[1]  # annual-words: ignore 测试断言


def test_letter_and_repair_use_same_tool_total_as_p2() -> None:
    data = board()
    data["agents"] = [{"name": "DSH", "id": "dsh", "sessions": 7470, "human": 7349}]
    data["sessions"] = {"total": 19409, "human": 14355, "spawned": 5054}
    assert narrative._facts(data, "zh")["agent1_sessions"] == "7,470"
    assert angles._agent_rows(data, 5) == [{"name": "DSH", "sessions": 7470}]
    for text in (angles.prompt(data, "magazine"),
                 angles._repair_prompt(data, "magazine", {}, None, angles._context_signals(None))):
        assert '"agent_sessions":"7,470"' in text.replace(" ", "")
        assert "7,349" not in text and "bill_partial_known" not in text
    for phrase in ("DSH 7,349 次", "7,349 次交给了 DSH", "DSH 跑了 7,469 个对话",
                   "在 DSH 上开了 7,349 个对话", "19,409 个对话里，DSH 上占了 7,349 个"):
        letter = f"这一年你常把手边的工作拆成小步，{phrase}，再把每一步的结果放在一起看。"
        assert angles._letter_rejection_detail(letter, census=data) == ("tool_count", "DSH = 7,470")
        assert angles._letter_ok(re.sub(r"7,\d+", "7,470", letter), census=data)
    assert angles._letter_ok("我记得你让 DSH 跑了 2 次编译，又有 2 次在 DSH 上重跑过测试，才放心关掉窗口。", census=data)
    mixed = "你一来就把 19,409 个对话压在 DSH 和 Claude Opus 4.5 上，400 个对话，几乎成了默认设置。"
    assert angles._letter_rejection_detail(mixed, census=data) == ("tool_count", "DSH = 7,470")
    for bad in ("十次里有七次是在 DSH 里碰上你的（7,470 个对话）", "常在 DSH 里碰上你（7,349 个对话）"):
        assert angles._letter_rejection_detail(f"这一年我数下来，{bad}，剩下的散在别的地方。", census=data) == (
            "tool_count", "DSH = 7,470")


def test_letter_filters_broken_sources_before_both_prompts() -> None:
    from types import SimpleNamespace

    broken = "阅读 ）/10件单衣物案件 ，做成连续帧数据集"
    project = "familiar-064-shell）：修复首启"
    good = "把「旅行（冬季）」这一组照片排好"
    data = board(pool=[broken, good], projects_top=[{"name": project, "project_id": "x"}])
    data["activity"]["latest_night"]["text"] = broken
    ctx = SimpleNamespace(goals=("整理【旅行笔记",), projects=(), claims=(), portrait={})
    signals = angles._context_signals(ctx)
    facts = angles._facts(data, {}, signals, ctx)
    assert not facts["goal"] and not facts["project"] and not facts["projects"]
    themes = {"themes": [{"title": project, "summary": broken}], "prompts": [{"text": broken}]}
    pages = {"p1": {"headline": "账单仅部分上报，全年用量不完整"}, "p4": {"headline": project}}
    for text in (angles.prompt(data, "magazine", context=ctx, themes=themes, narrative=pages),
                 angles._repair_prompt(data, "magazine", {}, ctx, signals, themes=themes, narrative=pages)):
        assert good in text
        assert not any(fragment in text for fragment in (broken, project, "旅行笔记", "账单仅部分上报"))


@pytest.mark.parametrize(("bad", "reason", "hint"), [
    ("账单只上报了一部分。", "bill_caveat", "上报范围"),
    ("部分未上报。", "bill_caveat", "上报范围"),
    ("有部分记录未上报。", "bill_caveat", "上报范围"),
    ("账单仅含部分记录。", "bill_caveat", "上报范围"),
    ("一共有 15 个 agent 参与。", "banned", "搭档"),
    ("你找了好几个Agents。", "banned", "搭档"),
    ("你让我「阅读 ）/10件单衣物案件」。", "fragment", "括号"),
    ("12 月 18 日有 799 个对话，夜间有 3,243 次，最晚 00:48。\n\n"
     "夜里有 3243 次对话，停在 00:48，12月18日接了 799 次。", "repeated_stats", "相邻两段"),
])
def test_letter_repairs_specific_quality_failure(bad: str, reason: str, hint: str) -> None:
    good = "我记得你把两张照片并排摆在一起，一次次比对细节，最后才挑出自己更喜欢的那一张。"
    seen = []

    def call(prompt: str, **_kwargs):
        seen.append(prompt)
        return {"letter": good + bad if len(seen) == 1 else good}

    result = angles.build(board(), "magazine", call=call)
    assert result["letter"] == good and result["engine"] == "llm"
    assert len(seen) == 2 and f"[rejection: {reason}]" in seen[1] and hint in seen[1]


def test_letter_allows_single_time_callback_and_english_agents() -> None:
    assert angles._letter_ok("你在 12 月 10 日又改了第 2 版。\n\n我也记得 12月10日，你为了那 2 张图翻了不少资料。")
    assert angles._letter_ok("你在 12 月 18 日把最后一张照片也排好了。\n\n"
                             "再看 12月18日 留下的那一页，我还是喜欢你最初选的颜色。")
    assert angles._letter_ok("You let the agents compare the two drafts and then quietly picked the one you liked.", "en")
    assert angles._letter_ok("「我再核对一遍」是你留下的一句话，我记得你每次都会翻回去找最初那张图。")
