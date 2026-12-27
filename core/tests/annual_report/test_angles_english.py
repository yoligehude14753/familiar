# P5 视角层的英文行为：census.language == "en" 时，四套皮肤都要产出英文称号 / 副标题 / 三条见解 /
# 事实句，同时保留同一份 facts、同一组 evidence、以及他自己逐字原话（原话可以是中文，绝不翻译）。
#
# 全部是纯函数测试：不建 App、不读 $HOME / PAM_HOME / PAM_AGENT_HOME、不联网、不调真实模型。
# 中文口径由既有的 test_angles_v33 / test_angles_fields / test_angles_narrative_v5 / test_copy_polish_v5 守住。
from __future__ import annotations

import json
import re

import pytest

from pam.annual_report import angles
from pam.annual_report.familiar_context import FamiliarContext

YEAR = 2026
CJK = re.compile(r"[\u4e00-\u9fff]")
NUMBER = re.compile(r"\$?\d+(?:,\d{3})*(?:\.\d+)?(?:[ ]*(?:%|[KMB]))?")

# 一个真实量级的合成盘面：数字全部来自参数，不指向任何人的真实数据。
# 他自己说过的话单独放进 prompt_pool；金句必须逐字来自那里。
HIS_QUOTE = "我把活丢给后台，然后去睡觉，第二天再看结果"
LONG_QUOTE_EN = "I moved the whole batch to the background and went to sleep before the results came in."


def census(language: str = "en", *, pool: tuple[str, ...] = (), empty: bool = False) -> dict:
    """形状照契约的合成 census：`language` 是唯一开关，数字与名词四年不变。"""
    if empty:
        return {
            "schema": "pam.annual_report.census/1", "year": YEAR, "timezone": "Asia/Shanghai",
            "language": language, "empty": True,
            "tokens": {"total": 0, "cache_hit_ratio": 0.0},
            "cost": {"usd": 0.0, "raw_cost_usd": 0.0},
            "sessions": {"total": 0, "spawned": 0},
            "agents": [], "models": [], "projects": {"count": 0, "top": []},
            "activity": {"days_active": 0, "streak_days": 0, "night_share": 0.0,
                         "weekend_share": 0.0, "latest_night": None, "busiest_day": None},
            "scan": {"sessions": 0},
        }
    tokens = 2_450_000_000
    data = {
        "schema": "pam.annual_report.census/1", "year": YEAR, "timezone": "Asia/Shanghai",
        "language": language, "empty": False,
        "tokens": {"total": tokens, "cache_hit_ratio": 0.918},
        "cost": {"usd": 76_092.4, "raw_cost_usd": 120_000.0},
        "sessions": {"spawned": 6_954, "total": 11_015},
        "agents": [{"id": "claude-code", "name": "Claude Code", "sessions": 900, "human": 300}],
        "models": [{"id": "claude-opus-4-5", "name": "Claude Opus 4.5",
                    "tokens": int(tokens * 0.6), "share": 0.6}],
        "projects": {"count": 12, "top": [{"name": "familiar", "sessions": 300, "tokens": 900}]},
        "activity": {
            "days_active": 280, "streak_days": 41, "night_share": 0.12,
            "weekend_share": 0.24, "latest_night": {"local_time": "04:25"},
            "busiest_day": {"sessions": 1_394}, "subagent_ratio": 0.63,
        },
        "scan": {"sessions": 11_015},
        "badges": [],
    }
    if pool:
        data["prompt_pool"] = list(pool)
    return data


def sparse_census(language: str = "en") -> dict:
    """极稀疏盘面：只有 token 与 Session，三条轴里两条要走英文备用句。"""
    return {
        "schema": "pam.annual_report.census/1", "year": YEAR, "language": language,
        "tokens": {"total": 2_450_000_000}, "cost": {},
        "sessions": {"total": 11_015, "spawned": 0},
        "agents": [], "models": [], "projects": {"count": 0, "top": []},
        "activity": {}, "scan": {"sessions": 11_015},
    }


def has_cjk(text: object) -> bool:
    return bool(CJK.search(str(text or "")))


def numbers_in(text: object) -> list[str]:
    return [angles._norm_num(token) for token in NUMBER.findall(str(text or ""))]


def assert_numbers_from_census(text: str, board: dict) -> None:
    """句中的每个数字都必须能回到这份 census（与线上判据同一个池）。"""
    allowed, _ = angles._pool(board)
    for token in numbers_in(text):
        assert token in allowed, f"编出来的数字 {token!r}：{text!r}"


def public_texts(bundle: dict) -> list[tuple[str, str]]:
    rows = [("card_badge", bundle["card_badge"]), ("verdict_title", bundle["verdict_title"]),
            ("subtitle", bundle["subtitle"]), ("angle_title", bundle["angle_title"]),
            ("golden_quote", bundle["golden_quote"])]
    rows += [(f"insights[{index}]", item["text"]) for index, item in enumerate(bundle["insights"])]
    return [(slot, text) for slot, text in rows if text]


# ---------------------------------------------------------------- ① 四套皮肤的英文离线产物
@pytest.mark.parametrize("skin", list(angles.SKINS))
def test_english_offline_skin_is_english_and_keeps_contract(skin: str) -> None:
    """逐皮肤：称号 / 副标题 / 三条见解 / 事实句全英文，结构、副本与证据仍按 §3.1。"""
    board = census("en")
    bundle = angles.build(board, skin)

    assert bundle["skin"] == skin and bundle["angle"] == skin
    assert bundle["engine"] == "offline"
    assert set(bundle) == {"skin", "card_badge", "subtitle", "golden_quote", "verdict_title",
                           "golden_quote_source", "insights", "angle", "angle_title", "engine", "letter",
                           "letter_preview", "letter_salutation", "letter_signoff",
                           "letter_date_label", "letter_export_default_hidden"}
    assert bundle["letter_salutation"] == "Dear you,"
    assert bundle["letter_signoff"] == "Mili\nDecember 2026"
    assert bundle["letter_date_label"] == "Dec. 2026"
    assert bundle["letter_export_default_hidden"] is True
    assert 2 <= len(bundle["letter_preview"].split("\n")) <= 4
    assert len(bundle["letter_preview"].split()) <= 28
    assert angles._letter_ok(bundle["letter"], "en", census=board)

    badge = bundle["card_badge"]
    assert not has_cjk(badge), badge
    assert angles.BADGE_MIN_EN <= len(badge) <= angles.BADGE_MAX_EN, badge
    assert badge[-1] not in ".!?"                  # 称号不是判词
    assert bundle["verdict_title"] == badge        # 逐字副本
    assert badge.lower() not in {word.lower() for word in angles.GENERIC_BADGES_EN}

    subtitle = bundle["subtitle"]
    assert subtitle == f"Your {YEAR} in AI"         # 与 narrative 的英文兜底同句
    assert bundle["angle_title"] == subtitle

    allowed = angles.evidence_index(board)
    texts: set[str] = set()
    assert len(bundle["insights"]) == angles.INSIGHT_COUNT
    for item in bundle["insights"]:
        assert not has_cjk(item["text"]), item["text"]
        assert item["text"].strip() and item["text"] not in texts
        assert len(item["text"]) <= angles.INSIGHT_CAP_EN
        assert item["evidence"] and set(item["evidence"]) <= allowed
        assert numbers_in(item["text"]), f"{skin} 的英文句没有 census 数字：{item['text']}"
        assert_numbers_from_census(item["text"], board)
        texts.add(item["text"])

    quote, source = bundle["golden_quote"], bundle["golden_quote_source"]
    assert source == "fact"                         # 没给原话池 → 事实句兜底
    assert quote and not has_cjk(quote), quote
    assert_numbers_from_census(quote, board)


@pytest.mark.parametrize("skin", list(angles.SKINS))
def test_english_skin_uses_the_same_facts_as_chinese(skin: str) -> None:
    """语言只换写法：facts 切片逐项相同，英文产物仍带着同一批数字与依据。"""
    en_board, zh_board = census("en"), census("zh")
    en_facts = angles._facts(en_board, {}, None)
    zh_facts = angles._facts(zh_board, {}, None)
    assert en_facts == zh_facts

    en = angles.build(en_board, skin)
    zh = angles.build(zh_board, skin)
    assert len(en["insights"]) == len(zh["insights"]) == angles.INSIGHT_COUNT
    for item in en["insights"]:
        assert numbers_in(item["text"])
        assert_numbers_from_census(item["text"], en_board)
    # 中文分支没有被英文分支替换掉：称号与句子仍是中文。
    assert has_cjk(zh["card_badge"]) and any(has_cjk(item["text"]) for item in zh["insights"])


@pytest.mark.parametrize("skin", list(angles.SKINS))
def test_f07_english_full_bill_model_share_states_year_tokens_denominator(skin: str) -> None:
    board = census("en")
    bundle = angles.build(board, skin)
    tools = next(item for item in bundle["insights"] if "models.count" in item["evidence"])
    assert "Top model Claude Opus 4.5 took 60% of the year's tokens" in tools["text"]
    assert "of the load" not in tools["text"]
    if skin in ("roast", "magazine"):
        assert tools["text"].startswith("Model & tools: ")
    else:
        assert "the tools:" not in tools["text"].lower()


def test_narrative_explicit_lang_wins_for_p5() -> None:
    """全组约定：narrative 的显式 lang 优先于 census.language，P5 跟着目标语言走。"""
    from pam.annual_report import narrative

    english = narrative.build(census("zh"), lang="en")["p5"]
    assert english["subtitle"] == f"Your {YEAR} in AI"
    assert not has_cjk(english["card_badge"])
    assert not any(has_cjk(item["text"]) for item in english["insights"])

    chinese = narrative.build(census("en"), lang="zh")["p5"]
    assert has_cjk(chinese["subtitle"])


def test_four_english_skins_are_distinct_and_share_one_subtitle() -> None:
    """四套皮肤不是同一份固定英文文案：称号与三句随皮肤/数据变，副标题共用契约那一句。"""
    board = census("en")
    bundles = {skin: angles.build(board, skin) for skin in angles.SKINS}
    badges = {bundle["card_badge"] for bundle in bundles.values()}
    bodies = {json.dumps(bundle["insights"], ensure_ascii=False, sort_keys=True)
              for bundle in bundles.values()}
    assert len(badges) == len(angles.SKINS), badges
    assert len(bodies) == len(angles.SKINS), bodies
    assert len({bundle["subtitle"] for bundle in bundles.values()}) == 1
    # 称号落在本皮肤的数字上（本盘面四套都能取到数字），不是套在谁身上都行的空话。
    for badge in badges:
        assert any(char.isdigit() for char in badge), badge


# ---------------------------------------------------------------- ② 真人原引文与事实句
@pytest.mark.parametrize("skin", list(angles.SKINS))
def test_english_mode_keeps_his_original_quote_verbatim(skin: str) -> None:
    """真人原引文逐字保留：英文实例也不翻译、不删、不换成固定文案。"""
    board = census("en", pool=(HIS_QUOTE,))
    bundle = angles.build(board, skin)
    assert bundle["golden_quote"] == HIS_QUOTE
    assert bundle["golden_quote_source"] == "user"


def test_english_quote_is_not_cut_to_the_chinese_cap() -> None:
    """英文原话按英文上限保留（>40 字符），不会为了套中文 40 字上限被截断。"""
    assert len(LONG_QUOTE_EN) > angles.QUOTE_MAX
    bundle = angles.build(census("en", pool=(LONG_QUOTE_EN,)), "magazine")
    assert bundle["golden_quote"] == LONG_QUOTE_EN
    assert bundle["golden_quote_source"] == "user"


@pytest.mark.parametrize("skin", list(angles.SKINS))
def test_english_copy_uses_original_names_instead_of_generated_descriptions(skin: str) -> None:
    """英文模板保留真实专名和原话，不能把旧语言的生成说明当成专名。"""
    board = census("en", pool=(HIS_QUOTE,))
    board["models"][0]["name"] = "千问 Coder 4.5"
    board["projects"]["top"][0]["name"] = "星河 Studio"
    semantic = {"projects": [{"name": "星河 Studio 文档与排障相关"}]}
    english = angles.build(board, skin, semantic=semantic)
    tools = next(item for item in english["insights"] if "models.count" in item["evidence"])
    assert "千问 Coder 4.5" in tools["text"] and "星河 Studio" in tools["text"]
    assert "文档与排障相关" not in tools["text"]
    assert english["golden_quote"] == HIS_QUOTE
    for item in english["insights"]:
        assert numbers_in(item["text"]), item["text"]
        assert_numbers_from_census(item["text"], board)

    assert angles._facts(census("zh"), semantic, None)["project"] == semantic["projects"][0]["name"]


def test_english_agent_and_familiar_project_keep_their_original_names() -> None:
    board = census("en")
    board["models"] = []
    board["agents"][0]["name"] = "星云助手"
    context = FamiliarContext(projects=({"name": "绣球 Garden"},))
    bundle = angles.build(board, "magazine", context=context)
    tools = next(item for item in bundle["insights"] if "agents.count" in item["evidence"])
    assert "星云助手" in tools["text"] and "绣球 Garden" in tools["text"]
    assert "familiar" not in tools["text"]


def test_english_copy_excludes_unnamed_rollups_but_keeps_equally_named_projects() -> None:
    board = census("en")
    row = board["projects"]["top"][0]
    row.update(name="这一年的随手记录", unnamed=True)
    board["projects"]["count"] = 0
    semantic = {"projects": [{"name": "这一年的随手记录 相关折腾"}]}
    assert not angles._facts(board, semantic, None)["project"]
    del row["unnamed"]
    board["projects"]["count"] = 1
    assert angles._facts(board, semantic, None)["project"] == row["name"]


def test_english_copy_and_prompt_cannot_reintroduce_forgotten_names() -> None:
    board = census("en", pool=("明天记得继续处理野蔷薇的数据", HIS_QUOTE))
    board["projects"]["top"][0]["name"] = "野蔷薇 Lab"
    context = FamiliarContext(projects=({"name": "野蔷薇 Lab"},), forgotten=("野蔷薇",))
    bundle = angles.build(board, "magazine", context=context)
    assert all("野蔷薇" not in text for _slot, text in public_texts(bundle))
    assert "野蔷薇" not in angles.prompt(board, "magazine", context=context)
    assert bundle["golden_quote"] == HIS_QUOTE


@pytest.mark.parametrize("skin", list(angles.SKINS))
def test_english_sparse_census_uses_english_spare_sentences(skin: str) -> None:
    """数据不够时走英文备用句：仍然三句、都有 census 数字 / evidence，不是中文兜底串进来的。"""
    board = sparse_census()
    bundle = angles.build(board, skin)
    allowed = angles.evidence_index(board)
    assert len(bundle["insights"]) == angles.INSIGHT_COUNT
    for item in bundle["insights"]:
        assert not has_cjk(item["text"]), item["text"]
        assert len(item["text"]) <= angles.INSIGHT_CAP_EN
        assert item["evidence"] and set(item["evidence"]) <= allowed
        assert numbers_in(item["text"]), item["text"]
        assert_numbers_from_census(item["text"], board)
    assert not has_cjk(bundle["card_badge"]) and not has_cjk(bundle["subtitle"])


@pytest.mark.parametrize("skin", list(angles.SKINS))
def test_english_empty_census_per_skin_is_honest_and_english(skin: str) -> None:
    """空盘：四套皮肤也都给英文诚实短句，不编数字，金句留空。"""
    board = census("en", empty=True)
    bundle = angles.build(board, skin)
    assert not has_cjk(bundle["card_badge"]), bundle
    assert angles.BADGE_MIN_EN <= len(bundle["card_badge"]) <= angles.BADGE_MAX_EN
    assert bundle["subtitle"] == f"Your {YEAR} in AI"
    assert bundle["golden_quote"] == "" and bundle["golden_quote_source"] == ""
    assert len(bundle["insights"]) == angles.INSIGHT_COUNT
    allowed = angles.evidence_index(board)
    for item in bundle["insights"]:
        assert not has_cjk(item["text"])
        assert item["evidence"] and set(item["evidence"]) <= allowed
        assert not numbers_in(item["text"]), item["text"]   # §0：空盘一个 0 都不写


# ---------------------------------------------------------------- ③ 在线提示与逐句过闸
@pytest.mark.parametrize("skin", list(angles.SKINS))
def test_english_prompt_explicitly_requires_english(skin: str) -> None:
    """在线那条路：提示词显式要求英文，四段皮肤规范仍只给本次这一段。"""
    text = angles.prompt(census("en"), skin)
    assert "Language requirement: English" in text
    assert "English only" in text
    assert "Reminder: write the `letter` in English" in text
    assert "600 words" in text and "letter_preview" in text
    assert "{{" not in text
    assert skin in text
    for other in angles.SKINS:
        if other != skin:
            assert f"<!-- skin:{other} -->" not in text


def test_chinese_prompt_does_not_get_the_english_addendum() -> None:
    """中文实例的提示词保持原样（英文要求只在 census.language == "en" 时注入）。"""
    text = angles.prompt(census("zh"), "roast")
    assert "Language requirement: English" not in text


@pytest.mark.parametrize("skin", list(angles.SKINS))
def test_english_online_payload_is_stitched_without_changing_the_request(skin: str) -> None:
    """在线回包：英文称号 / 见解 / 原话都能过闸；请求仍是「一个 prompt + system」，没有新参数。"""
    board = census("en", pool=(HIS_QUOTE,))
    payload = {
        "card_badge": "On call at 04:25",
        "insights": [
            {"text": "280 active days on record.", "evidence": ["activity.days_active"]},
            {"text": "Top model Claude Opus 4.5 took 60% of the year's tokens.",
             "evidence": ["models.count"]},
            {"text": "$76,092 came through the ledger.", "evidence": ["cost.usd"]},
        ],
        "golden_quote": HIS_QUOTE,
    }
    calls: list[tuple[str, dict]] = []

    def call(prompt: str, **kwargs: object) -> dict:
        calls.append((prompt, dict(kwargs)))
        return payload

    bundle = angles.build(board, skin, call=call)

    assert len(calls) == 1, "一次构建只该问一次模型"
    prompt, kwargs = calls[0]
    assert "Language requirement: English" in prompt
    assert set(kwargs) <= {"system"} and kwargs.get("system"), kwargs
    assert bundle["engine"] == "llm"
    assert bundle["card_badge"] == "On call at 04:25"
    assert bundle["golden_quote"] == HIS_QUOTE and bundle["golden_quote_source"] == "user"
    assert [item["text"] for item in bundle["insights"]] == [row["text"] for row in payload["insights"]]


def test_english_online_insight_keeps_evidence_and_is_not_replaced_by_offline() -> None:
    """英文模型句只要证据 / 数字合格就逐字上卡，不被离线文案顶掉。"""
    board = census("en")
    payload = {"insights": [{"text": "280 active days on record, all in familiar.",
                             "evidence": ["activity.days_active"]}]}
    bundle = angles.build(board, "magazine", call=lambda _prompt, **_kwargs: payload)
    assert bundle["engine"] == "llm"
    assert bundle["insights"][0]["text"] == "280 active days on record, all in familiar."
    assert bundle["insights"][0]["evidence"] == ["activity.days_active"]
