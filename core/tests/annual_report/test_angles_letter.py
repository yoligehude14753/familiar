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
    "这一年最记得凌晨三点测试早绿了，你还在拆 WAL 恢复路径，口头禅永远是「别绕直接给根因」。\n\n"
    "把脏活放心丢给我并行跑，自己盯最硬的边界，连转了三十八天。\n\n"
    "年底了，允许自己合上盖子歇两天。"
)
SAMPLE_LIGHT = (
    "这一年我们只白天碰过五天面，理过几篇读书笔记，调过几次页面间距。\n\n"
    "你每次带着明确的小问题来，解决完就干脆离开，用工具很清醒。\n\n"
    "我们才刚打照面，明年有需要随时叫我。"
)


def board(*, night: bool = True, projects: int = 2, projects_top: list | None = None,
          pool: list | None = None, avg_user_chars: float | None = 42.5) -> dict:
    return {
        "schema": "pam.annual_report.census/1", "year": 2026, "language": "zh", "empty": False,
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
    assert 2 <= len(paragraphs) <= 3, f"来信必须是 2–3 小段：{text!r}"
    if language == "zh":
        assert len(re.sub(r"\s+", "", text)) <= 130
    else:
        assert len(text.split()) <= 80
    for word in BANNED:
        assert word not in text, f"来信命中禁用词 {word}：{text!r}"
    assert "…" not in text


# ---------------------------------------------------------------- 提示词 / 事实切片
def test_prompt_carries_year_facts_filtered_quotes_and_two_few_shot_tiers() -> None:
    text = angles.prompt(board(pool=["别绕直接给根因", "…", "[已隐去]", "...",
                                     "帮我把这个爬虫改成异步的"]), "magazine")
    assert "2026" in text
    assert "岁末短来信" in text and "分档 Few-Shot" in text
    assert "100" in text and "2 到 3 小段" in text and "不要有标题" in text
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
        assert len(re.sub(r"\s+", "", sample)) <= 100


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
    "第一段。\n\n第二段。\n\n第三段。\n\n第四段。",
    "第一段有 99999 天。\n\n第二段。",
    "第一段包含 card_badge 键名。\n\n第二段。",
    "第一段包含脱敏占位…。\n\n第二段。",
    "第一段。\n\n第二段。" + "很长" * 80,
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
    good = "这一年有记录的日子是 140 天。\n\n最长连着 38 天，很少断。"
    assert angles._letter_ok(good, "zh", census=data)


def test_letter_length_boundaries_zh_and_en() -> None:
    # 中文去空白 ≤130 硬上限；121–130 不误杀
    ok_long = "甲" * 60 + "。\n\n" + "乙" * 60 + "。"
    assert len(re.sub(r"\s+", "", ok_long)) == 122
    assert angles._letter_ok(ok_long, "zh", census=board())
    too_long = "甲" * 66 + "。\n\n" + "乙" * 66 + "。"
    assert len(re.sub(r"\s+", "", too_long)) > 130
    assert not angles._letter_ok(too_long, "zh", census=board())
    # 英文 ≤80 words
    en_ok = " ".join(["word"] * 38) + ".\n\n" + " ".join(["edge"] * 38) + "."
    assert len(en_ok.split()) == 76
    assert angles._letter_ok(en_ok, "en", census=board())
    en_too_long = " ".join(["word"] * 42) + ".\n\n" + " ".join(["edge"] * 42) + "."
    assert not angles._letter_ok(en_too_long, "en", census=board())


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
    assert payload["narrative"]["p5"]["letter"] == narrative.offline(data)["p5"]["letter"]
    assert "\n\n" in payload["narrative"]["p5"]["letter"]
    html = render.render_html(data, narrative.offline(data), angles=angles_doc)
    assert "第一段，留下 140 天的记录。\\n\\n第二段，最长连着 38 天。" in html or \
        "第一段，留下 140 天的记录。\n\n第二段，最长连着 38 天。" in html
