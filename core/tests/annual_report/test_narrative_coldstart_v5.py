# P3 首句「几乎没停过」的准入判据（总 Review P1-3 收口）单测：
#   ① 冷启动盘面（全年 20 天、跨两个月）必须降级成「全年有 N 天在干活」，产物里 0「几乎没停过」；
#   ② 够格的两种情形（活跃 ≥120 天 / 连肝 ≥14 天）都允许夸张句，边界 119·120、13·14 逐条钉住；
#   ③ 两处取值点（`offline` 的 p3.headline 与 `_fallback_text` 的候选表）走同一条判据，不许一处改一处漏；
#   ④ 空盘 / 极稀疏盘面保持既有空态行为（空盘仍是「还没留下时间记录」，不许写「全年有 0 天在干活」）；
#   ⑤ 模型自己写回「几乎没停过」时，scrub 按同一条判据整句换兜底并记 dropped。
# 口径：只用一份手写 census（形状照 CONTRACT-v3.3 §1），不读真实 $HOME、不联网、不调真实模型。
from __future__ import annotations

import json

from pam.annual_report import narrative as nar

COLD_START_DAYS = 20          # 实测冷启动盘：全年 20 天、只跨 2 月与 3 月
STOPPED_ZH = "几乎没停过"
STOPPED_EN = "barely stopped"


def census_board(days_active: int, streak_days: int, *,
                 first_day: str | None = "2026-02-03", last_day: str | None = "2026-03-24",
                 empty: bool = False) -> dict:
    """一份非空 census：只调 activity.days_active / streak_days 两个数，其余给最小可渲染量。"""
    return {
        "schema": "pam.annual_report.census/1", "year": 2026, "timezone": "Asia/Shanghai",
        "language": "zh", "generated_at": "2026-12-16T12:00:00+08:00", "empty": empty,
        "scan": {"agents": ["codex"], "files": 40, "sessions": 40, "bytes": 900_000,
                 "elapsed_ms": 120, "estimated_sessions": 0, "estimated_share": 0.0},
        "tokens": {"input": 1_800_000, "cached_input": 100_000, "cache_write": 50_000,
                   "output": 50_000, "total": 2_000_000, "input_ratio": 0.9,
                   "output_ratio": 0.1, "cache_hit_ratio": 0.5, "new_input_ratio": 0.9},
        "cost": {"usd": 12.5, "cache_savings_usd": 0.0, "currency": "USD", "by_model": []},
        "sessions": {"human": 30, "spawned": 10, "total": 40, "with_usage": 40, "estimated": 0},
        "agents": [{"id": "codex", "name": "Codex", "sessions": 40, "human": 30,
                    "tokens": 2_000_000, "usd": 12.5, "share": 1.0}],
        "models": [{"id": "gpt-5-codex", "name": "GPT-5 Codex", "sessions": 40,
                    "tokens": 2_000_000, "usd": 12.5, "share": 1.0}],
        "projects": {"count": 2, "top": [{"name": "站点改版", "sessions": 20, "tokens": 1_000_000}]},
        "channels": [{"id": "official_api", "share": 1.0, "usd": 12.5}],
        "badges": [], "archetype": {}, "keywords": {"top": [], "phrases": []},
        "activity": {"days_active": days_active, "streak_days": streak_days,
                     "first_day": first_day, "last_day": last_day, "longest_session_minutes": 30,
                     "busiest_day": None, "latest_night": None, "night_share": 0.1,
                     "hourly": [0] * 24},
        "privacy": {"redactions": 0, "masked_projects": 0}, "notes": [],
    }


def census_empty() -> dict:
    """空盘：activity 全 0、没有起止日期（既有空态文案这条路不许被本次改动带上夸张句）。"""
    return census_board(0, 0, first_day=None, last_day=None, empty=True)


def joined_text(narrative: dict) -> str:
    """产物里所有会出现在页面上的文案（evidence 这类内部路径不算）。"""
    return "\n".join(nar.public_texts(narrative).values())


def _llm_stub(payload: dict):
    """假模型：无论提示词是什么都回同一份 JSON（不联网、不解析提示词）。"""
    def call(_prompt: str) -> str:
        return json.dumps(payload, ensure_ascii=False)

    return call


# ---------------------------------------------------------------- A. 冷启动盘面：降级
def test_coldstart_two_month_board_downgrades_to_active_days():
    """P1-3 的正例：20 天、跨两个月，过去会打中「2 月到 3 月几乎没停过」，现在只许写天数。"""
    out = nar.build(census_board(COLD_START_DAYS, 5))
    assert out["engine"] == "offline"
    assert out["p3"]["headline"] == "全年有 20 天在干活"
    assert STOPPED_ZH not in joined_text(out)
    assert nar.self_check(out) == []


def test_coldstart_is_downgraded_in_english_too():
    out = nar.build(census_board(COLD_START_DAYS, 5), lang="en")
    assert out["p3"]["headline"] == "You were active on 20 days this year"
    assert STOPPED_EN not in joined_text(out)


def test_sparse_three_day_board_is_not_exaggerated():
    """极稀疏盘面（0–3 天）也是降级句，别把 3 天说成「几乎没停过」。"""
    out = nar.build(census_board(3, 3))
    assert out["p3"]["headline"] == "全年有 3 天在干活"
    assert STOPPED_ZH not in joined_text(out)


# ---------------------------------------------------------------- B. 够格的两种情形
def test_year_long_activity_earns_the_claim():
    """活跃 200 天：够格，「几乎没停过」照说。"""
    out = nar.build(census_board(200, 3))
    assert out["p3"]["headline"] == "2 月到 3 月几乎没停过"
    assert STOPPED_ZH in out["p3"]["headline"]


def test_long_streak_earns_the_claim():
    """连肝 20 天也算够格：全年只干 30 天但没断过，夸张句可以上。"""
    out = nar.build(census_board(30, 20))
    assert out["p3"]["headline"] == "2 月到 3 月几乎没停过"


# ---------------------------------------------------------------- C. 边界：119/120、13/14
def test_active_days_boundary_119_versus_120():
    below = nar.build(census_board(119, 5))
    assert below["p3"]["headline"] == "全年有 119 天在干活"
    assert STOPPED_ZH not in joined_text(below)

    at = nar.build(census_board(120, 5))
    assert at["p3"]["headline"] == "2 月到 3 月几乎没停过"


def test_streak_boundary_13_versus_14():
    below = nar.build(census_board(20, 13))
    assert below["p3"]["headline"] == "全年有 20 天在干活"
    assert STOPPED_ZH not in joined_text(below)

    at = nar.build(census_board(20, 14))
    assert at["p3"]["headline"] == "2 月到 3 月几乎没停过"


# ---------------------------------------------------------------- D. 判据只有一条，两处取值点共用
def test_judgement_is_one_predicate_and_two_value_points_agree():
    assert nar.P3_HEADLINE_MIN_ACTIVE_DAYS == 120
    assert nar.P3_HEADLINE_MIN_STREAK_DAYS == 14
    # 判据本体：任一条达标即够格（缺失 / 非数字当 0 → 不够格）
    assert nar.p3_headline_earned(120, 0) is True
    assert nar.p3_headline_earned(0, 14) is True
    assert nar.p3_headline_earned(119, 13) is False
    assert nar.p3_headline_earned(None, None) is False
    assert nar.p3_headline_earned("", "") is False

    for days, streak in ((20, 5), (119, 13), (120, 0), (0, 14), (200, 3), (30, 20), (3, 3)):
        census = census_board(days, streak)
        facts = nar._facts(census, "zh")
        # 估值点 1：offline / build
        built = nar.build(census)["p3"]["headline"]
        # 估值点 2：兜底候选表（scrub 换句时走的就是它）
        fallback = nar._fallback_text("p3", "headline", facts, "zh", census=census)
        assert built == fallback == nar.p3_headline(census, facts, "zh"), (days, streak)
        assert (STOPPED_ZH in built) is nar.p3_headline_earned(days, streak), (days, streak)


def test_candidate_table_never_falls_back_to_the_exaggerated_line():
    """不够格时 `p3.headline` 连备选都不许进：缺 {days} 也不许顺着第二备选把它捡回来。"""
    assert nar.p3_headline_candidates(census_board(20, 5), nar._facts(census_board(20, 5), "zh")) == \
        ("p3.headline_days",)
    assert nar.p3_headline_candidates(census_board(200, 3), nar._facts(census_board(200, 3), "zh")) == \
        ("p3.headline", "p3.headline_days")
    # 没有 census 传入的旧调用点一律走降级句（宁可少说，不夸张）
    facts_cold = nar._facts(census_board(200, 3), "zh")
    assert nar._fallback_text("p3", "headline", facts_cold, "zh") == "全年有 200 天在干活"


# ---------------------------------------------------------------- E. 空盘 / 零值：既有行为不变
def test_empty_board_keeps_the_existing_empty_copy():
    out = nar.build(census_empty())
    assert out["p3"]["headline"] == "还没留下时间记录"
    texts = joined_text(out)
    assert STOPPED_ZH not in texts
    assert "全年有 0 天在干活" not in texts, "空盘不许写「全年有 0 天在干活」"
    assert nar.self_check(out) == []


def test_zero_day_board_does_not_print_zero_or_an_exaggeration():
    """非空但一天没干活（脏 census）：既不写「0 天」，也不许退回「几乎没停过」，就整句不写。"""
    out = nar.build(census_board(0, 0))
    assert out["p3"]["headline"] == ""
    assert STOPPED_ZH not in joined_text(out)
    assert "0 天" not in joined_text(out)


# ---------------------------------------------------------------- F. 模型写回来也要过同一条判据
def test_scrub_replaces_model_exaggeration_on_coldstart_board():
    census = census_board(COLD_START_DAYS, 5)
    payload = {"p3": {"headline": "2 月到 3 月几乎没停过"}}
    out = nar.build(census, call=_llm_stub(payload))
    assert out["engine"] == "llm"
    assert out["p3"]["headline"] == nar.offline(census)["p3"]["headline"] == "全年有 20 天在干活"
    assert "p3.headline" in out["dropped"]
    assert STOPPED_ZH not in joined_text(out)


def test_scrub_keeps_model_exaggeration_when_the_board_earned_it():
    census = census_board(320, 22)
    payload = {"p3": {"headline": "2 月到 3 月几乎没停过"}}
    out = nar.build(census, call=_llm_stub(payload))
    assert out["p3"]["headline"] == "2 月到 3 月几乎没停过"
    assert "p3.headline" not in out["dropped"]


# ---------------------------------------------------------------- G. 本次改动没动五屏结构与引擎字段
def test_five_screen_shape_engine_and_evidence_are_untouched():
    for census in (census_board(COLD_START_DAYS, 5), census_board(200, 3), census_empty()):
        out = nar.build(census)
        assert set(out) == {"lang", "engine", "billing", "p1", "p2", "p3", "p4", "p5", "labels", "dropped"}
        assert out["engine"] == "offline" and out["dropped"] == []
        assert set(out["p3"]) == {"headline", "busiest_note", "late_note"}
        keys = nar.evidence_index(census)
        for insight in out["p5"]["insights"]:
            assert set(insight["evidence"]) <= keys
