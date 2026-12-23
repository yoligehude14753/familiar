# 叙事层语言接线（N-narrative）：显式 lang 优先、badges / angles 拿到同一目标语言的 census 副本、
# P4/P5 与 mini_stats 用目标语言、标签与 P5 只转发兄弟模块的译文（不在这里二次翻译）、
# 用户原话与项目名原样保留。
#
# 全组约定：RPC 在 generate / reangle 把 `census["language"]` 设成本次目标语言；badges / angles
# 都按这个键出文案。narrative 的显式 `lang` 优先于 census 里可能过期的值（reangle 复用落盘 census）。
# 这里用 `census_v33()` 的手写盘面，不读真实 $HOME、不联网、不调真实模型。
from __future__ import annotations

import copy
import json
import re

import pytest

from pam.annual_report import angles, badges, narrative as nar
from tests.annual_report.test_narrative_v33 import census_v33

CJK = re.compile(r"[\u4e00-\u9fff]")
PROJECT = "Familiar 开源发版与文档筹备"
QUOTE = "我终于敢把这一版发出去了"


def _has_cjk(text: object) -> bool:
    return bool(CJK.search(str(text or "")))


# ---------------------------------------------------------------- 显式 lang 优先
def test_explicit_english_overrides_stale_census_without_mutating_it():
    """census 还是 zh（落盘复用 / 夹具的常见形状）时，显式 lang=en 仍要出英文 P4/P5。

    badges 与 angles 只认 census["language"]，所以叙事层必须把带目标语言的副本交给它们；
    同时调用者那份 census（含项目名与原话）一个字都不许被改写。
    """
    census = census_v33()
    census["language"] = "zh"
    before = copy.deepcopy(census)

    out = nar.offline(census, lang="en")

    assert census == before, "叙事层不许把 language 写回调用者 census"
    assert out["lang"] == "en"
    assert out["p4"]["headline"] == "You were building 48 projects this year"

    labels = out["labels"]
    assert labels
    for row in labels:
        assert not _has_cjk(row["label"]), row
        assert not _has_cjk(row["desc"]), row

    p5 = out["p5"]
    assert not _has_cjk(p5["card_badge"]), p5["card_badge"]
    assert not _has_cjk(p5["subtitle"]), p5
    assert p5["angle_title"] == p5["subtitle"]
    # 具名项目和用户原话保留原文，检查其余系统文案的语言。
    assert any(PROJECT in row["text"] for row in p5["insights"])
    for row in p5["insights"]:
        assert not _has_cjk(row["text"].replace(PROJECT, "")), row
    assert PROJECT in out["p3"]["late_note"], out["p3"]["late_note"]
    assert p5["golden_quote"] == QUOTE
    assert p5["golden_quote_source"] == "user"

    assert [row["label"] for row in p5["mini_stats"]] == [
        "Token", "Sessions", "API-rate cost", "Active days", "Latest",
    ]


def test_explicit_chinese_overrides_english_census_too():
    """反向也要成立：census 是 en、显式 lang=zh 时，badges / angles 收到的是 zh。"""
    census = census_v33()
    census["language"] = "en"
    before = copy.deepcopy(census)

    out = nar.offline(census, lang="zh")

    assert census == before
    assert out["lang"] == "zh"
    assert out["p4"]["headline"] == "今年在折腾 48 个项目"
    assert out["labels"] and any(_has_cjk(row["label"]) for row in out["labels"])
    assert out["p5"]["subtitle"] == "你的 2026 AI 年度侧写"


def test_badges_and_angles_get_the_same_target_language_copy(monkeypatch):
    """badges / angles 都拿到 language=en 的副本，输出被逐字采用，调用者 census 不变。"""
    census = census_v33()
    census.pop("language", None)
    seen: list[tuple[str, str, dict]] = []

    def fake_labels(c: dict) -> list[dict]:
        seen.append(("badges", str(c.get("language")), c))
        return [{"id": "grinder", "label": "Familiar Badge", "desc": "English description",
                 "tier": "high", "metric": 22.0}]

    def fake_match(c: dict) -> str:
        seen.append(("match", str(c.get("language")), c))
        return "roast"

    def fake_build(c: dict, skin: str = "", call=None, semantic=None, context=None) -> dict:
        seen.append(("angles", str(c.get("language")), c))
        return {"skin": skin or "roast", "card_badge": "Familiar Badge Title",
                "subtitle": "Familiar Subtitle",
                "insights": [{"text": "Familiar insight", "evidence": ["tokens.total"]}],
                "golden_quote": QUOTE, "golden_quote_source": "user"}

    monkeypatch.setattr(badges, "labels", fake_labels)
    monkeypatch.setattr(angles, "match", fake_match)
    monkeypatch.setattr(angles, "build", fake_build)

    out = nar.build(census, lang="en")

    assert "language" not in census, "缺 language 的调用者 census 不许被补键"
    assert {kind for kind, _, _ in seen} == {"badges", "match", "angles"}
    assert {lang for _, lang, _ in seen} == {"en"}, seen
    assert all(obj is not census for _, _, obj in seen), "传给兄弟模块的必须是副本"

    assert out["labels"] == [{"id": "grinder", "label": "Familiar Badge",
                              "desc": "English description", "tier": "high", "metric": 22.0}]
    assert out["p5"]["subtitle"] == "Familiar Subtitle"
    assert out["p5"]["angle_title"] == "Familiar Subtitle"
    assert out["p5"]["insights"][0]["text"] == "Familiar insight"


def test_labels_and_p5_are_forwarded_verbatim_not_retranslated(monkeypatch):
    """兄弟模块产出的就是最终译文：含项目名 / 用户原话的 CJK 片段也原样转发。"""
    census = census_v33()
    census["language"] = "zh"

    monkeypatch.setattr(badges, "labels", lambda _c: [
        {"id": "familiar", "label": "Familiar 原样标签", "desc": "Familiar 项目保持原样",
         "tier": "high", "metric": 1.0},
    ])
    monkeypatch.setattr(angles, "build", lambda _c, _skin="", **_kw: {
        "skin": "magazine", "card_badge": "Familiar 原样称号", "subtitle": "Familiar 原样副标题",
        "insights": [{"text": "Familiar 项目保持原样", "evidence": ["tokens.total"]}],
        "golden_quote": QUOTE, "golden_quote_source": "user",
    })
    monkeypatch.setattr(angles, "match", lambda _c: "magazine")

    out = nar.offline(census, lang="en", angle="magazine")

    assert out["labels"][0]["label"] == "Familiar 原样标签"
    assert out["labels"][0]["desc"] == "Familiar 项目保持原样"
    assert out["p5"]["card_badge"] == "Familiar 原样称号"
    assert out["p5"]["subtitle"] == "Familiar 原样副标题"
    assert out["p5"]["insights"][0]["text"] == "Familiar 项目保持原样"
    assert out["p5"]["golden_quote"] == QUOTE


def test_prebuilt_angles_document_is_used_verbatim_in_english():
    """RPC 已经用目标语言构建好的 angles dict：narrative 直接采用，不重建、不重译。"""
    census = census_v33()
    census["language"] = "zh"
    built = {"skin": "roast", "card_badge": "Prebuilt Badge", "subtitle": "Your 2026 in AI",
             "insights": [{"text": "Prebuilt insight", "evidence": ["tokens.total"]}],
             "golden_quote": QUOTE, "golden_quote_source": "user"}

    out = nar.build(census, lang="en", angle=built)

    assert out["p5"]["card_badge"] == "Prebuilt Badge"
    assert out["p5"]["subtitle"] == "Your 2026 in AI"
    assert out["p5"]["insights"][0]["text"] == "Prebuilt insight"
    assert out["p5"]["golden_quote"] == QUOTE
    assert census["language"] == "zh", "调用者 census 不许被改成 en"
    assert out["labels"] and not any(_has_cjk(row["label"]) for row in out["labels"])


# ---------------------------------------------------------------- 语言校验 / mini_stats
@pytest.mark.parametrize(("raw", "want"), [
    ("en", "en"), ("EN", "en"), (" en ", "en"), ("en-US", "en"), ("en_US", "en"),
    ("zh", "zh"), ("zh-CN", "zh"), ("fr", "zh"), ("", "zh"), (None, "zh"),
])
def test_language_normalization(raw, want):
    assert nar._norm_lang(raw) == want


def test_locale_tag_keeps_the_narrative_and_modules_in_english():
    """`en-US` 不能因为只认精确 "en" 就被打回中文（render 的 _lang 认前缀，叙事层要对齐）。"""
    census = census_v33()
    census["language"] = "zh"

    out = nar.offline(census, lang="en-US")

    assert out["lang"] == "en"
    assert out["p4"]["headline"].startswith("You were building")
    assert not _has_cjk(out["p5"]["subtitle"])


def test_invalid_language_falls_back_to_chinese_everywhere():
    census = census_v33()
    census["language"] = "zh"

    out = nar.offline(census, lang="fr")

    assert out["lang"] == "zh"
    assert out["p4"]["headline"] == "今年在折腾 48 个项目"
    assert out["labels"] and any(_has_cjk(row["label"]) for row in out["labels"])


def test_english_mini_stats_replace_primary_labels_with_fillers():
    """主字段不足 4 格时，英文替补标签（Projects / Agent / Models）也得是目标语言。"""
    census = {
        "year": 2026, "language": "zh", "empty": False,
        "tokens": {"total": 1_000_000, "input_ratio": 0.9, "output_ratio": 0.1,
                   "cache_hit_ratio": 0.5},
        "cost": {"usd": 12.0},
        "sessions": {"total": 10},
        "projects": {"count": 3, "top": []},
        "agents": [{"id": "codex", "name": "Codex", "sessions": 10, "share": 1.0}],
        "models": [{"id": "gpt", "name": "GPT", "sessions": 10, "share": 1.0}],
        "activity": {"days_active": 0, "streak_days": 0, "night_share": 0.0,
                     "latest_night": None, "busiest_day": None, "hourly": [0] * 24},
        "badges": [], "keywords": {"top": []}, "archetype": {},
    }
    before = copy.deepcopy(census)

    out = nar.offline(census, lang="en")

    assert census == before
    assert [row["label"] for row in out["p5"]["mini_stats"]] == [
        "Token", "Sessions", "API-rate cost", "Projects",
    ]


def test_p5_minimal_fallback_is_english_when_angles_is_missing(monkeypatch):
    """angles 缺位时的最小兜底也必须跟显式 lang 走，不能回落到中文模板。"""
    monkeypatch.setattr(nar, "_angles_module", lambda: None)

    out = nar.offline(census_v33(), lang="en")

    p5 = out["p5"]
    assert p5["card_badge"] == "The 2026 record"
    assert p5["subtitle"] == "Your 2026 in AI"
    assert p5["golden_quote"] == ""
    assert p5["insights"]
    for row in p5["insights"]:
        assert not _has_cjk(row["text"]), row
    assert p5["mini_stats"]


def test_model_cannot_switch_the_narrative_language():
    """模型回包里的 lang 不采纳：输出语言只由调用方显式 lang 决定。"""
    census = census_v33()
    payload = {"lang": "zh", "p1": {"headline": "model supplied language"}}

    out = nar.build(census, lang="en",
                    call=lambda _prompt: json.dumps(payload, ensure_ascii=False))

    assert out["lang"] == "en"
