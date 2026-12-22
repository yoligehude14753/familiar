# 原型（12 型 / 副标签 / 雷达）与成就邮票（6 枚）的单元测试 —— 契约 §5 `archetype` / `badges`、§7 公式表。
# 全文件只用合成 census（不读真实 $HOME、不联网、不依赖时间与随机），每个断言都可复现。
from __future__ import annotations

import json
import math

import pytest

from pam.annual_report import archetypes as arc

# 50 组画像的字段顺序（下表每一行都按这个顺序解包）。
PROFILE_FIELDS = ("agents", "night", "total", "spawn", "cache", "streak", "focus", "write", "burst", "debug", "chars", "projects")


def census(*, agents=1, night=0.0, total=1_000_000, spawn=0.0, cache=0.50, streak=10, focus=0.90,
           write=0.004, burst=0.005, debug=0.10, chars=60, projects=8, days_active=200) -> dict:
    """合成一份最小 census：只填特征要用到的键，形状与契约 §5 一致。

    参数都是「人话口径」，落到 census 字段时按契约换算：
      - agents        → agents 列表长度（每款都有会话）
      - night         → activity.night_share
      - total         → tokens.total（四维按 10% / 55% / 1% / 34% 拆开，只为凑形状）
      - spawn         → sessions.spawned / sessions.total
      - cache         → tokens.cache_hit_ratio
      - streak        → activity.streak_days
      - focus         → models[0].share
      - write         → tokens.write_ratio
      - burst         → activity.busiest_day.tokens / tokens.total
      - debug         → keywords.top 里报错类词的次数占比
      - chars         → 典型提问长度；提问越长的人会话颗粒度越粗（同 token 量下会话数更少），
                        因此由它反推 sessions.total = max(20, 11000/chars)，人均单会话 token 随之升高
      - projects      → projects.count
      - days_active   → activity.days_active（burst 的窗口归一基准；默认 200 = 全年都在干活）
    """
    total_sessions = max(20, int(round(11000.0 / max(1.0, float(chars)))))
    spawned = int(round(total_sessions * spawn))
    if spawn > 0 and spawned == 0:
        spawned = 1
    busiest = int(round(total * burst))
    debug_n = int(round(debug * 200))
    other_n = 200 - debug_n
    top = []
    if debug_n:
        top.append({"word": "报错", "count": debug_n})
    if other_n:
        top.append({"word": "重构", "count": other_n})
    return {
        "schema": "pam.annual_report.census/1",
        "year": 2026,
        "timezone": "Asia/Shanghai",
        "language": "zh",
        "empty": False,
        "tokens": {
            "input": int(total * 0.10),
            "cached_input": int(total * 0.55),
            "cache_write": int(total * 0.01),
            "output": int(total * 0.34),
            "total": int(total),
            "cache_hit_ratio": cache,
            "write_ratio": write,
        },
        "sessions": {"human": total_sessions - spawned, "spawned": spawned, "total": total_sessions},
        "agents": [{"id": f"a{index}", "name": f"Agent {index}", "sessions": 5, "human": 3, "tokens": 1000, "usd": 0.1, "share": 1.0 / max(1, agents)}
                   for index in range(agents)],
        "models": [{"id": "m0", "name": "M0", "sessions": 10, "tokens": 1000, "usd": 0.1, "share": focus},
                   {"id": "m1", "name": "M1", "sessions": 2, "tokens": 100, "usd": 0.01, "share": max(0.0, 1 - focus)}],
        "projects": {"count": projects, "top": []},
        "activity": {
            "days_active": days_active,
            "streak_days": streak,
            "night_share": night,
            "busiest_day": {"date": "2026-12-10", "tokens": busiest, "turns": 45, "project": "familiar", "agents": ["codex"]},
            "longest_session_minutes": 60,
            "heatmap": [],
            "hourly": [0] * 24,
        },
        "keywords": {"top": top, "phrases": [{"phrase": "帮我看看", "count": 3},
                                            {"phrase": "这个怎么改", "count": 3},
                                            {"phrase": "跑一下测试", "count": 3}]},
        "cost": {"usd": 1.0, "cache_savings_usd": 0.5, "currency": "USD", "by_model": []},
        "channels": [{"id": "official_subscription", "share": 1.0, "usd": 0.0}],
        "scan": {"agents": [], "files": 1, "sessions": 1, "bytes": 1, "elapsed_ms": 1,
                 "estimated_sessions": 0, "estimated_share": 0.0},
    }


# --- 12 型的典型画像：每个原型给一张「一眼就该认出来」的盘面 ---
TYPICAL = {
    "NIGHT_ALCHEMIST": dict(agents=2, night=0.40, total=60_000_000, cache=0.70, streak=12, focus=0.55,
                            write=0.005, burst=0.014, debug=0.30, chars=60, projects=7),
    "DAYLIGHT_CRAFTSMAN": dict(agents=2, night=0.02, total=12_000_000, cache=0.70, streak=60, focus=0.95,
                               write=0.004, burst=0.006, debug=0.08, chars=80, projects=7),
    "SOLO_COMPANION": dict(agents=1, night=0.18, total=800_000, cache=0.55, streak=3, focus=0.40,
                           write=0.006, burst=0.008, debug=0.08, chars=50, projects=3),
    "FLEET_COMMANDER": dict(agents=4, night=0.26, total=1_200_000_000, spawn=0.90, cache=0.88, streak=60,
                            focus=0.40, write=0.002, burst=0.008, debug=0.14, chars=170, projects=35),
    "TOKEN_FURNACE": dict(agents=1, night=0.10, total=3_000_000_000, cache=0.55, streak=20, focus=0.90,
                          write=0.003, burst=0.030, debug=0.10, chars=60, projects=5),
    "CACHE_ARCHIVIST": dict(agents=1, night=0.05, total=7_000_000, cache=0.95, streak=30, focus=0.93,
                            write=0.0015, burst=0.006, debug=0.10, chars=90, projects=6),
    "POLYGLOT_TINKERER": dict(agents=6, night=0.09, total=160_000_000, cache=0.78, streak=55, focus=0.28,
                              write=0.003, burst=0.005, debug=0.12, chars=125, projects=58),
    "SPRINT_GHOST": dict(agents=1, night=0.10, total=400_000, cache=0.45, streak=1, focus=1.00,
                         write=0.004, burst=0.150, debug=0.08, chars=35, projects=1),
    "MARATHON_MONK": dict(agents=1, night=0.04, total=250_000, cache=0.68, streak=200, focus=0.97,
                          write=0.006, burst=0.004, debug=0.08, chars=45, projects=2),
    "BUG_WHISPERER": dict(agents=2, night=0.16, total=26_000_000, cache=0.74, streak=28, focus=0.78,
                          write=0.003, burst=0.009, debug=0.50, chars=200, projects=9),
    "SHIPPER": dict(agents=1, night=0.02, total=5_000_000, cache=0.60, streak=20, focus=0.95,
                    write=0.020, burst=0.006, debug=0.08, chars=60, projects=4),
    "MIDNIGHT_DIPLOMAT": dict(agents=1, night=0.33, total=6_000_000, cache=0.64, streak=15, focus=0.97,
                              write=0.004, burst=0.008, debug=0.18, chars=240, projects=3),
}

# --- 50 组合成画像（分布自检的硬要求：最大单类 ≤ 35%、覆盖 ≥ 7 种原型） ---
# 列顺序 = PROFILE_FIELDS；分组注释说明这批画像想覆盖的开发者形态。
PROFILES: tuple[tuple, ...] = (
    # 白天轻/中度、单人
    (1, 0.03, 300_000, 0.0, 0.60, 8, 0.95, 0.006, 0.006, 0.10, 40, 3),
    (1, 0.05, 3_000_000, 0.0, 0.72, 25, 0.90, 0.005, 0.008, 0.20, 70, 6),
    (1, 0.02, 900_000, 0.0, 0.55, 4, 0.98, 0.010, 0.009, 0.08, 45, 2),
    (1, 0.06, 12_000_000, 0.0, 0.70, 33, 0.92, 0.004, 0.006, 0.16, 85, 7),
    (1, 0.07, 2_200_000, 0.0, 0.66, 18, 0.96, 0.007, 0.007, 0.12, 60, 4),
    # 双工具
    (2, 0.06, 8_000_000, 0.0, 0.75, 40, 0.80, 0.004, 0.007, 0.15, 80, 9),
    (2, 0.15, 22_000_000, 0.0, 0.80, 30, 0.70, 0.003, 0.011, 0.30, 120, 14),
    (2, 0.04, 1_500_000, 0.0, 0.58, 12, 0.94, 0.008, 0.010, 0.09, 55, 4),
    (2, 0.09, 31_000_000, 0.0, 0.78, 52, 0.72, 0.0035, 0.005, 0.20, 95, 16),
    # 重度多工具
    (3, 0.08, 45_000_000, 0.0, 0.85, 70, 0.60, 0.003, 0.006, 0.18, 110, 20),
    (3, 0.12, 120_000_000, 0.0, 0.90, 45, 0.55, 0.002, 0.009, 0.22, 140, 28),
    (3, 0.18, 280_000_000, 0.0, 0.86, 58, 0.50, 0.0025, 0.007, 0.19, 130, 24),
    (4, 0.10, 350_000_000, 0.0, 0.88, 88, 0.45, 0.0025, 0.005, 0.16, 150, 40),
    (4, 0.22, 900_000_000, 0.0, 0.92, 120, 0.40, 0.002, 0.004, 0.20, 160, 44),
    (5, 0.28, 1_200_000_000, 0.72, 0.90, 60, 0.40, 0.002, 0.008, 0.18, 170, 35),
    (6, 0.34, 2_450_000_000, 0.95, 0.88, 101, 0.35, 0.004, 0.012, 0.25, 180, 48),
    # 深夜党
    (2, 0.40, 15_000_000, 0.0, 0.70, 12, 0.85, 0.005, 0.014, 0.35, 90, 7),
    (1, 0.45, 4_000_000, 0.0, 0.62, 6, 0.98, 0.006, 0.016, 0.42, 130, 4),
    (2, 0.38, 60_000_000, 0.0, 0.78, 20, 0.75, 0.003, 0.010, 0.33, 150, 11),
    (1, 0.30, 800_000, 0.0, 0.58, 3, 0.99, 0.008, 0.020, 0.28, 100, 2),
    (3, 0.42, 180_000_000, 0.0, 0.84, 26, 0.65, 0.002, 0.011, 0.30, 165, 18),
    (1, 0.36, 9_000_000, 0.0, 0.68, 9, 0.93, 0.005, 0.013, 0.26, 120, 5),
    # 冲刺型
    (2, 0.20, 1_000_000, 0.0, 0.50, 2, 0.90, 0.010, 0.090, 0.12, 50, 3),
    (1, 0.05, 400_000, 0.0, 0.45, 1, 1.00, 0.012, 0.120, 0.10, 35, 1),
    (3, 0.18, 5_000_000, 0.0, 0.60, 4, 0.80, 0.006, 0.070, 0.20, 60, 5),
    (1, 0.12, 2_000_000, 0.0, 0.66, 3, 0.95, 0.005, 0.050, 0.15, 70, 3),
    (2, 0.25, 14_000_000, 0.0, 0.72, 8, 0.85, 0.004, 0.045, 0.24, 80, 6),
    # 长跑型
    (1, 0.04, 250_000, 0.0, 0.68, 150, 0.97, 0.006, 0.004, 0.10, 45, 2),
    (2, 0.03, 6_000_000, 0.0, 0.74, 200, 0.90, 0.004, 0.003, 0.14, 65, 5),
    (1, 0.08, 1_800_000, 0.0, 0.70, 260, 0.96, 0.005, 0.003, 0.18, 75, 3),
    (3, 0.06, 38_000_000, 0.0, 0.82, 180, 0.70, 0.003, 0.004, 0.16, 100, 12),
    (2, 0.02, 9_000_000, 0.0, 0.76, 140, 0.88, 0.0045, 0.004, 0.11, 70, 8),
    # 缓存守财奴型
    (1, 0.05, 7_000_000, 0.0, 0.95, 30, 0.93, 0.0015, 0.006, 0.12, 90, 6),
    (2, 0.07, 55_000_000, 0.0, 0.94, 48, 0.85, 0.0016, 0.005, 0.15, 110, 10),
    (1, 0.11, 18_000_000, 0.0, 0.93, 22, 0.91, 0.0018, 0.007, 0.17, 95, 7),
    # 报错翻译官型
    (2, 0.16, 26_000_000, 0.0, 0.74, 28, 0.78, 0.003, 0.009, 0.50, 200, 9),
    (1, 0.20, 11_000_000, 0.0, 0.69, 16, 0.87, 0.004, 0.011, 0.46, 230, 5),
    (3, 0.14, 95_000_000, 0.0, 0.80, 35, 0.62, 0.0025, 0.008, 0.42, 210, 15),
    # 多语杂食型
    (6, 0.09, 160_000_000, 0.0, 0.78, 55, 0.28, 0.003, 0.005, 0.14, 125, 58),
    (5, 0.13, 75_000_000, 0.0, 0.76, 42, 0.30, 0.0035, 0.006, 0.16, 115, 52),
    (6, 0.24, 420_000_000, 0.0, 0.83, 64, 0.25, 0.002, 0.004, 0.18, 145, 60),
    # 交付型
    (1, 0.02, 5_000_000, 0.0, 0.60, 20, 0.95, 0.020, 0.006, 0.10, 60, 4),
    (2, 0.03, 28_000_000, 0.0, 0.70, 36, 0.88, 0.018, 0.007, 0.12, 80, 8),
    (1, 0.05, 3_500_000, 0.0, 0.65, 26, 0.92, 0.015, 0.005, 0.09, 70, 5),
    # 午夜外交官型
    (1, 0.33, 6_000_000, 0.0, 0.64, 15, 0.97, 0.004, 0.008, 0.20, 240, 3),
    (1, 0.44, 13_000_000, 0.0, 0.60, 24, 0.99, 0.003, 0.007, 0.22, 260, 4),
    (2, 0.31, 34_000_000, 0.0, 0.72, 31, 0.86, 0.004, 0.006, 0.18, 220, 6),
    # 单机独行者（换模型、不派分身、量不大）
    (1, 0.16, 700_000, 0.0, 0.55, 3, 0.40, 0.006, 0.008, 0.12, 50, 3),
    (1, 0.19, 2_500_000, 0.0, 0.60, 5, 0.35, 0.005, 0.007, 0.10, 60, 4),
    # 算力熔炉（不派分身但一个人烧穿额度）
    (1, 0.10, 3_000_000_000, 0.0, 0.55, 20, 0.90, 0.003, 0.030, 0.10, 60, 5),
)


def _profile_census(row: tuple) -> dict:
    """把一行画像元组展开成 census。"""
    return census(**dict(zip(PROFILE_FIELDS, row)))


# ---------------------------------------------------------------- features --

def test_features_has_exactly_twelve_keys_in_contract_order():
    """特征向量就是契约 §7 列的那 12 个键，一个不多一个不少。"""
    feat = arc.features(census())
    assert tuple(feat) == arc.FEATURE_KEYS
    assert len(feat) == 12


def test_features_all_normalised_to_unit_interval():
    """50 组画像 × 12 个特征全部落在 0..1，且都是有限 float（census 禁止 NaN / Inf）。"""
    for row in PROFILES:
        feat = arc.features(_profile_census(row))
        for key, value in feat.items():
            assert isinstance(value, float), (key, value)
            assert math.isfinite(value), (key, value)
            assert 0.0 <= value <= 1.0, (key, value)


def test_features_empty_census_is_all_zero():
    """空 census（U01 的空 home）给全 0 向量，绝不抛异常。"""
    for blank in ({}, {"empty": True}, {"year": 2026, "tokens": None, "activity": None, "keywords": None}):
        feat = arc.features(blank)
        assert set(feat) == set(arc.FEATURE_KEYS)
        assert all(value == 0.0 for value in feat.values()), feat


def test_features_survives_nan_and_garbage():
    """脏值（NaN / 字符串 / None）一律压成 0，不把 NaN 漏进打分。"""
    dirty = {"tokens": {"total": float("nan"), "cache_hit_ratio": "oops", "write_ratio": None},
             "activity": {"night_share": float("inf"), "streak_days": "300"}}
    feat = arc.features(dirty)
    assert feat["volume"] == 0.0
    assert feat["cache"] == 0.0
    assert feat["night"] == 0.0
    assert feat["streak"] == 1.0  # 字符串 "300" 能解析，按 100 天满档截断


def test_volume_uses_log_scale_and_saturates_at_reference():
    """体积是对数刻度：1e6 ≪ 1e8，且满档参照值处正好 1.0。"""
    small = arc.features(census(total=1_000_000))["volume"]
    big = arc.features(census(total=100_000_000))["volume"]
    full = arc.features(census(total=int(arc.VOLUME_FULL_TOKENS)))["volume"]
    huge = arc.features(census(total=10_000_000_000))["volume"]
    assert 0.0 < small < big < full
    assert full == pytest.approx(1.0)
    assert huge == 1.0
    # 对数刻度：中间量级落在区间中部（1e6 满档 3e9 时约 0.63），不是被压成 0
    assert 0.55 < small < 0.70


def test_feature_reference_points():
    """逐个检查归一化基准：breadth 6 款 / streak 100 天 / projects 50 个 / cache 50%→95% / autonomy 65% / focus 85% / write 1.2%。"""
    assert arc.features(census(agents=6))["breadth"] == pytest.approx(1.0)
    assert arc.features(census(agents=3))["breadth"] == pytest.approx(0.5)
    assert arc.features(census(streak=100))["streak"] == pytest.approx(1.0)
    assert arc.features(census(projects=50))["projects"] == pytest.approx(1.0)
    assert arc.features(census(projects=25))["projects"] == pytest.approx(0.5)
    assert arc.features(census(cache=0.50))["cache"] == pytest.approx(0.0)
    assert arc.features(census(cache=0.95))["cache"] == pytest.approx(1.0)
    assert arc.features(census(cache=0.725))["cache"] == pytest.approx(0.5)
    assert arc.features(census(spawn=0.65))["autonomy"] == pytest.approx(1.0)
    assert arc.features(census(focus=0.85))["focus"] == pytest.approx(1.0)
    assert arc.features(census(write=0.012))["write"] == pytest.approx(1.0)
    assert arc.features(census(night=0.35))["night"] == pytest.approx(1.0)
    assert arc.features(census(night=0.70))["night"] == 1.0  # 超档截断


def test_streak_uses_knee_curve_so_a_single_week_counts_as_habit():
    """连肝不是线性 /100：3 天就有 0.32（常态已成立），7 天 0.54，30 天 0.87，100 天打满，且单调递增。

    线性口径会把「一周干 6 天」的人算成 0.06，白昼用户被系统性低估、冲刺型白捡 (1-streak)。
    """
    one = arc.features(census(streak=1))["streak"]
    three = arc.features(census(streak=3))["streak"]
    week = arc.features(census(streak=7))["streak"]
    month = arc.features(census(streak=30))["streak"]
    hundred = arc.features(census(streak=100))["streak"]
    two_hundred = arc.features(census(streak=200))["streak"]
    assert 0.0 < one < three < week < month < hundred
    assert hundred == pytest.approx(1.0)
    assert two_hundred == 1.0
    assert 0.30 <= three <= 0.34
    assert 0.52 <= week <= 0.55
    assert 0.85 <= month <= 0.89


def test_burst_reference_scales_with_active_window():
    """burst 的满档基准随活跃天数缩放：200 个活跃日时仍是 0.03（旧口径不变），
    只干了 6 天的人不会被「单日占全年 45%」直接判成冲刺型。"""
    full_window = census(total=10_000_000, burst=0.03, days_active=200)
    assert arc.features(full_window)["burst"] == pytest.approx(1.0)
    short_window = census(total=10_000_000, burst=0.45, days_active=6)
    # 6 天窗口：满档基准被抬到 1.0（峰值日=日均 6 倍），再乘周期充分度 6/14
    assert arc.features(short_window)["burst"] == pytest.approx(0.45 * 6 / 14)
    two_weeks = census(total=10_000_000, burst=0.45, days_active=14)
    assert arc.features(two_weeks)["burst"] == pytest.approx(min(1.0, 0.45 / (6 / 14)))
    # 老 census 没有 days_active 时按全年算，不打折也不缩放
    legacy = census(total=10_000_000, burst=0.03)
    legacy["activity"].pop("days_active")
    assert arc.features(legacy)["burst"] == pytest.approx(1.0)


def test_u02_daylight_single_tool_short_streak_lands_on_solo_or_daylight():
    """U02 金标（契约 §11.2）：18 会话 / 1.42M token / 全在 09:30–18:30 / 连 6 天 / 单工具 Claude /
    6 天里有 1 天特别重 → 必须落在 SOLO_COMPANION 或 DAYLIGHT_CRAFTSMAN，不许被判成冲刺幽灵。"""
    for cache in (0.45, 0.60, 0.80, 0.88):
        profile = census(agents=1, night=0.0, total=1_420_000, spawn=0.0, cache=cache, streak=6,
                         focus=1.0, write=0.006, burst=0.45, debug=0.05, chars=80, projects=1,
                         days_active=6)
        result = arc.classify(profile)
        assert result["id"] in {"SOLO_COMPANION", "DAYLIGHT_CRAFTSMAN"}, (cache, result["scores"][:3])


def test_sprint_ghost_still_wins_for_a_real_full_year_sprinter():
    """反过来也要守住：全年分散但集中爆发的真·冲刺型（活跃天数够、单日占比高、streak 短）仍判 SPRINT_GHOST。"""
    profile = census(agents=1, night=0.10, total=400_000, cache=0.45, streak=1, focus=1.0,
                     write=0.004, burst=0.150, debug=0.08, chars=35, projects=1, days_active=200)
    assert arc.classify(profile)["id"] == "SPRINT_GHOST"


def test_debug_feature_counts_error_words_only():
    """debug = 报错类词占比：全是报错词 → 打满；一个都没有 → 0。"""
    noisy = census(debug=1.0)
    clean = census(debug=0.0)
    assert arc.features(noisy)["debug"] == pytest.approx(1.0)
    assert arc.features(clean)["debug"] == 0.0
    mixed = census(debug=0.35)
    assert arc.features(mixed)["debug"] == pytest.approx(1.0)


def test_longform_prefers_real_average_question_length_when_census_provides_it():
    """census 若补上 avg_user_chars，longform 直接用真实值 / 120 字，不再走代理。"""
    exact = census(total=1_000_000)
    exact["activity"]["avg_user_chars"] = 120.0
    assert arc.features(exact)["longform"] == pytest.approx(1.0)
    half = census(total=1_000_000)
    half["activity"]["avg_user_chars"] = 60.0
    assert arc.features(half)["longform"] == pytest.approx(0.5)


def test_longform_proxy_grows_with_payload_per_session():
    """没有真实提问长度时：会话更少、每次喂得更多 → longform 更高（纯确定性代理）。"""
    chatty = census(total=10_000_000, chars=40)   # 会话多、单次喂得少
    heavy = census(total=10_000_000, chars=260)   # 会话少、单次喂得多
    winner = census(total=200_000_000, chars=300)  # 人均单会话 200 万 token 以上 → 代理打满
    low = arc.features(chatty)["longform"]
    mid = arc.features(heavy)["longform"]
    high = arc.features(winner)["longform"]
    assert 0.0 < low < mid < high
    # token 那一路已经打满（0.75），口头禅那一路按 4.67 字 / 6 字封顶（0.25 × 0.778）
    assert high == pytest.approx(0.75 + 0.25 * (14 / 3) / 6)


# ---------------------------------------------------------------- classify --

@pytest.mark.parametrize("expected", tuple(TYPICAL))
def test_typical_profile_hits_its_archetype(expected):
    """12 型各有一张典型画像，必须命中自己（分布自检的前提：每一型都真的可达）。"""
    result = arc.classify(census(**TYPICAL[expected]))
    assert result["id"] == expected, result["scores"][:3]
    assert result["name"] == arc.ARCHETYPE_NAMES[expected]


def test_classify_shape_matches_contract():
    """classify 输出形状照契约 §5 的 archetype 块：id/name/confidence/scores/subtag/radar。"""
    result = arc.classify(census())
    assert set(result) == {"id", "name", "confidence", "scores", "subtag", "radar"}
    assert result["id"] in arc.ARCHETYPE_NAMES
    assert isinstance(result["name"], str) and result["name"]
    assert len(result["scores"]) == 12
    assert [row["id"] for row in result["scores"]] and all(set(row) == {"id", "score"} for row in result["scores"])
    assert [axis["axis"] for axis in result["radar"]] == ["深度", "广度", "节律", "自主"]
    assert all(set(axis) == {"axis", "value"} for axis in result["radar"])
    assert result["subtag"].startswith("+ ")


def test_scores_are_sorted_descending():
    """scores 按分数降序，第一名就是 id 那一型。"""
    result = arc.classify(census(**TYPICAL["MARATHON_MONK"]))
    scores = [row["score"] for row in result["scores"]]
    assert scores == sorted(scores, reverse=True)
    assert result["scores"][0]["id"] == result["id"]


def test_confidence_is_top_over_sum_with_three_decimals():
    """confidence = top / sum(scores)（0..1，保留 3 位）；用未取整的分数复核一遍。"""
    for name, profile in TYPICAL.items():
        result = arc.classify(census(**profile))
        feat = arc.features(census(**profile))
        raw = [max(0.0, min(1.0, arc.ARCHETYPE_FORMULAS[arch_id](feat))) for arch_id in arc.ARCHETYPE_ORDER]
        expected = round(max(raw) / sum(raw), 3)
        assert result["confidence"] == pytest.approx(expected), name
        assert 0.0 < result["confidence"] <= 1.0
        assert len(str(result["confidence"]).split(".")[-1]) <= 3


def test_empty_census_has_no_division_by_zero():
    """全 0 特征也不会把 confidence 算成 NaN（sum 为 0 时显式给 0.0）。"""
    result = arc.classify({})
    assert result["confidence"] >= 0.0
    assert math.isfinite(result["confidence"])


def test_tie_goes_to_the_earlier_row_of_the_contract_table():
    """平局按契约 §7 的表序取第一个：Sprinter 排在 Monk 前，就由 Sprinter 拿走。"""
    assert arc._best([{"id": "MARATHON_MONK", "score": 0.5}, {"id": "SPRINT_GHOST", "score": 0.5}]) == "SPRINT_GHOST"
    assert arc._best([{"id": "SOLO_COMPANION", "score": 0.9}, {"id": "NIGHT_ALCHEMIST", "score": 0.9}]) == "NIGHT_ALCHEMIST"
    assert arc._best([{"id": "MIDNIGHT_DIPLOMAT", "score": 1.0}, {"id": "NIGHT_ALCHEMIST", "score": 1.0}]) == "NIGHT_ALCHEMIST"
    assert arc._best([{"id": "SHIPPER", "score": 0.3}]) == "SHIPPER"


def test_tie_break_end_to_end_on_zero_feature_vector():
    """端到端平局：全 0 特征下 CACHE_ARCHIVIST / MARATHON_MONK / SHIPPER 都是 0.3，
    输出顺序必须是表序（5 → 8 → 10），而不是随便哪个先出现。"""
    result = arc.classify({})
    scores = {row["id"]: row["score"] for row in result["scores"]}
    order = [row["id"] for row in result["scores"]]
    tied = [arch_id for arch_id in order if scores[arch_id] == 0.3]
    assert tied == ["CACHE_ARCHIVIST", "MARATHON_MONK", "SHIPPER"]


def test_tie_break_is_independent_of_input_dict_order():
    """同样的分数、把 scores 列表顺序打乱，赢家不变（说明裁决只认表序）。"""
    shuffled = [{"id": "SHIPPER", "score": 0.6}, {"id": "BUG_WHISPERER", "score": 0.6},
                {"id": "NIGHT_ALCHEMIST", "score": 0.6}, {"id": "TOKEN_FURNACE", "score": 0.6}]
    assert arc._best(shuffled) == "NIGHT_ALCHEMIST"


def test_subtag_comes_from_that_archetype_pool():
    """subtag 只能来自该型自己的副标签池，且主判据标签在典型画像里优先。"""
    for name, profile in TYPICAL.items():
        result = arc.classify(census(**profile))
        pool = [label for label, _ in arc._SUBTAG_POOLS[result["id"]]]
        assert result["subtag"] in pool, (name, result["subtag"])
    night = arc.classify(census(**TYPICAL["NIGHT_ALCHEMIST"]))
    assert night["subtag"] == "+ 凌晨四点调间距"
    monk = arc.classify(census(**TYPICAL["MARATHON_MONK"]))
    assert monk["subtag"] == "+ 一百天没断过"


def test_subtag_switches_to_secondary_feature_when_it_dominates():
    """次级特征明显更突出时，副标签换成那条（说明不是写死第一条）。"""
    feat = arc.features(census(**TYPICAL["CACHE_ARCHIVIST"]))
    feat["longform"] = 1.0
    feat["cache"] = 0.1
    assert arc.sub_tag("CACHE_ARCHIVIST", feat) == "+ 上下文养得又长又稳"


def test_radar_axes_map_to_fixed_features():
    """雷达四轴固定：深度=volume、广度=breadth、节律=streak、自主=autonomy。"""
    profile = TYPICAL["POLYGLOT_TINKERER"]
    result = arc.classify(census(**profile))
    feat = arc.features(census(**profile))
    axes = {axis["axis"]: axis["value"] for axis in result["radar"]}
    assert axes["深度"] == pytest.approx(round(feat["volume"], 3))
    assert axes["广度"] == pytest.approx(round(feat["breadth"], 3))
    assert axes["节律"] == pytest.approx(round(feat["streak"], 3))
    assert axes["自主"] == pytest.approx(round(feat["autonomy"], 3))


def test_classify_is_deterministic_for_same_input():
    """同输入必须 100% 同输出：连跑两次结构相同，且 JSON 字面量一致。"""
    profile = census(**TYPICAL["BUG_WHISPERER"])
    first = arc.classify(profile)
    second = arc.classify(profile)
    assert first == second
    assert json.dumps(first, ensure_ascii=False, sort_keys=True) == json.dumps(second, ensure_ascii=False, sort_keys=True)


def test_classify_ignores_dict_insertion_order():
    """census 的键顺序不影响结果（渲染侧可能重组过 dict）。"""
    profile = census(**TYPICAL["FLEET_COMMANDER"])
    reordered = {key: profile[key] for key in reversed(list(profile))}
    assert arc.classify(profile) == arc.classify(reordered)


def test_classify_distribution_on_fifty_profiles():
    """分布自检：50 组画像上最大单类 ≤ 35%、覆盖 ≥ 7 种原型（L1 的 TraceLab 约束同款）。"""
    assert len(PROFILES) == 50
    counts: dict[str, int] = {}
    for row in PROFILES:
        arch_id = arc.classify(_profile_census(row))["id"]
        counts[arch_id] = counts.get(arch_id, 0) + 1
    total = sum(counts.values())
    worst_share = max(counts.values()) / total
    assert worst_share <= 0.35, (worst_share, counts)
    assert len(counts) >= 7, counts
    # 每一型在 50 组里至少出现一次：说明 12 条公式都有可达的盘面，不会有人永远拿不到
    assert set(counts) == set(arc.ARCHETYPE_ORDER), set(arc.ARCHETYPE_ORDER) - set(counts)


# ------------------------------------------------------------------ badges --

def _badge_census(*, cache=0.0, spawned=0, total_sessions=100, night=0.0, agents=1,
                  streak=0, tokens=1_000_000) -> dict:
    """邮票测试用的最小盘面：6 个阈值各自的输入都能单独拨。"""
    return {
        "tokens": {"total": int(tokens), "cache_hit_ratio": cache, "input": 1, "cached_input": 1,
                   "cache_write": 1, "output": 1, "write_ratio": 0.004},
        "sessions": {"human": total_sessions - spawned, "spawned": spawned, "total": total_sessions},
        "agents": [{"id": f"a{index}", "sessions": 5} for index in range(agents)],
        "models": [{"id": "m0", "share": 0.9}],
        "projects": {"count": 5},
        "activity": {"night_share": night, "streak_days": streak, "busiest_day": {"tokens": 10}},
        "keywords": {"top": [{"word": "重构", "count": 10}], "phrases": []},
    }


def test_cache_burner_threshold_boundary():
    """CACHE_BURNER：缓存命中 0.80 解锁，0.799 不给。"""
    assert [b["id"] for b in arc.badges(_badge_census(cache=0.80))] == ["CACHE_BURNER"]
    assert arc.badges(_badge_census(cache=0.799)) == []
    desc = arc.badges(_badge_census(cache=0.884))[0]["desc"]
    assert desc == "缓存命中 88%"


def test_subagent_army_threshold_boundary():
    """SUBAGENT_ARMY：spawned/total = 0.50 解锁，49/100 不给。"""
    ok = arc.badges(_badge_census(spawned=50, total_sessions=100))
    assert [b["id"] for b in ok] == ["SUBAGENT_ARMY"]
    assert arc.badges(_badge_census(spawned=49, total_sessions=100)) == []
    assert ok[0]["desc"] == "分身跑了 50 条对话"  # v4.2 §3.2：中文术语统一「对话」


def test_night_shift_threshold_boundary():
    """NIGHT_SHIFT：夜间占比 0.20 解锁，0.199 不给。"""
    ok = arc.badges(_badge_census(night=0.20))
    assert [b["id"] for b in ok] == ["NIGHT_SHIFT"]
    assert arc.badges(_badge_census(night=0.199)) == []
    assert arc.badges(_badge_census(night=0.34))[0]["desc"] == "34% 的活儿在凌晨干"


def test_polyglot_threshold_boundary():
    """POLYGLOT：4 款 Agent 解锁，3 款不给。"""
    ok = arc.badges(_badge_census(agents=4))
    assert [b["id"] for b in ok] == ["POLYGLOT"]
    assert arc.badges(_badge_census(agents=3)) == []
    assert ok[0]["desc"] == "同时驾驭 4 款 Agent"


def test_centurion_threshold_boundary():
    """CENTURION：连肝 100 天解锁，99 天不给。"""
    ok = arc.badges(_badge_census(streak=100))
    assert [b["id"] for b in ok] == ["CENTURION"]
    assert arc.badges(_badge_census(streak=99)) == []
    assert ok[0]["desc"] == "连续 100 天没断"


def test_token_titan_threshold_boundary():
    """TOKEN_TITAN：10 亿 token 解锁，比它少 1 个 token 不给。"""
    ok = arc.badges(_badge_census(tokens=1_000_000_000))
    assert [b["id"] for b in ok] == ["TOKEN_TITAN"]
    assert arc.badges(_badge_census(tokens=999_999_999)) == []
    assert ok[0]["desc"] == "一年 1.00B token"


def test_badges_only_returns_unlocked_and_at_most_four_sorted_by_rarity():
    """6 枚全解锁时只回 4 枚，按稀缺度降序（rarity 越大越靠前）。"""
    everything = _badge_census(cache=0.95, spawned=90, total_sessions=100, night=0.4, agents=6,
                               streak=120, tokens=2_450_000_000)
    got = arc.badges(everything)
    assert len(got) == 4
    assert all(badge["unlocked"] is True for badge in got)
    assert all(set(badge) == {"id", "label", "desc", "unlocked", "rarity"} for badge in got)
    rarities = [badge["rarity"] for badge in got]
    assert rarities == sorted(rarities, reverse=True)
    assert [badge["id"] for badge in got] == ["CENTURION", "TOKEN_TITAN", "SUBAGENT_ARMY", "CACHE_BURNER"]
    assert [badge["label"] for badge in got] == ["CENTURION", "TOKEN TITAN", "SUBAGENT ARMY", "CACHE BURNER"]
    # POLYGLOT 让位：它只是「装了几款工具」，含金量低于缓存命中率（见 BADGE_RARITY 注释）
    assert "POLYGLOT" not in [badge["id"] for badge in got]


def _u04_census() -> dict:
    """U04 盘面（契约 §11.2）：6 源 / 1,438 会话（68 人开 / 1,370 分身）/ 2.45B token /
    output 0.4% / 缓存 88% / 48 项目 / 连肝 101 天 / 夜间 34%。"""
    return {
        "tokens": {"total": 2_450_000_000, "cache_hit_ratio": 0.88, "write_ratio": 0.004,
                   "input": 100, "cached_input": 100, "cache_write": 100, "output": 100},
        "sessions": {"human": 68, "spawned": 1370, "total": 1438},
        "agents": [{"id": f"a{index}", "sessions": 10} for index in range(6)],
        "models": [{"id": "m0", "share": 0.4}],
        "projects": {"count": 48},
        "activity": {"night_share": 0.34, "streak_days": 101, "days_active": 300,
                     "busiest_day": {"tokens": 30_000_000, "turns": 45}},
        "keywords": {"top": [{"word": "重构", "count": 10}], "phrases": []},
    }


def test_u04_contract_badges_are_all_visible():
    """契约 §11.2 的 U04 金标：CACHE_BURNER / SUBAGENT_ARMY / CENTURION 三枚必须解锁**且**出现在返回列表里
    （返回按展示权重截到 4 枚，所以权重排序必须保证这三枚不会被 TOKEN_TITAN / POLYGLOT 挤掉）。"""
    got = arc.badges(_u04_census())
    ids = [badge["id"] for badge in got]
    assert len(ids) == 4
    for required in ("CACHE_BURNER", "SUBAGENT_ARMY", "CENTURION"):
        assert required in ids, ids
    assert ids == ["CENTURION", "TOKEN_TITAN", "SUBAGENT_ARMY", "CACHE_BURNER"]
    assert "NIGHT_SHIFT" not in ids and "POLYGLOT" not in ids


def test_badge_rarity_weights_keep_cache_above_polyglot_and_titan_out_of_the_easy_slot():
    """展示权重定档：CENTURION > TOKEN_TITAN > SUBAGENT_ARMY > CACHE_BURNER > POLYGLOT > NIGHT_SHIFT。

    - CACHE_BURNER 必须在 POLYGLOT 之上（数值硬指标 > 装了几款工具，也是 U04 金标的前提）；
    - TOKEN_TITAN（门槛 tokens ≥ 1e9）属于稀有档，不能被判成最容易解锁的那枚。
    """
    order = sorted(arc.BADGE_RARITY, key=lambda badge_id: -arc.BADGE_RARITY[badge_id])
    assert order == ["CENTURION", "TOKEN_TITAN", "SUBAGENT_ARMY", "CACHE_BURNER", "POLYGLOT", "NIGHT_SHIFT"]
    assert arc.BADGE_RARITY["CACHE_BURNER"] > arc.BADGE_RARITY["POLYGLOT"]
    assert arc.BADGE_RARITY["TOKEN_TITAN"] > arc.BADGE_RARITY["SUBAGENT_ARMY"]
    assert arc.BADGE_RARITY["TOKEN_TITAN"] != min(arc.BADGE_RARITY.values())


def test_badges_desc_uses_real_census_numbers():
    """desc 里的数字必须来自真实 census 数值（U04 的盘面对应契约里的展示文案）。"""
    descs = {badge["id"]: badge["desc"] for badge in arc.badges(_u04_census())}
    assert descs["CENTURION"] == "连续 101 天没断"
    assert descs["TOKEN_TITAN"] == "一年 2.45B token"
    assert descs["SUBAGENT_ARMY"] == "分身跑了 1,370 条对话"  # 同上
    assert descs["CACHE_BURNER"] == "缓存命中 88%"
    # POLYGLOT 被挤出展示位，但判定本身仍然是解开的（换个没有缓存命中的盘面就能看到它）
    polyglot_only = _u04_census()
    polyglot_only["tokens"]["cache_hit_ratio"] = 0.10
    polyglot_only["tokens"]["cache_write"] = 1
    polyglot_ids = [badge["id"] for badge in arc.badges(polyglot_only)]
    assert "POLYGLOT" in polyglot_ids, polyglot_ids


def test_badges_on_empty_census_is_empty_list():
    """空盘面（U01）一枚都不解锁，且不抛异常。"""
    assert arc.badges({}) == []


def test_badges_thresholds_are_the_contract_numbers():
    """阈值常量必须就是契约 §7 表里的数（防止后人手滑改松）。"""
    assert arc.CACHE_BURNER_MIN == 0.80
    assert arc.SUBAGENT_ARMY_MIN == 0.50
    assert arc.NIGHT_SHIFT_MIN == 0.20
    assert arc.POLYGLOT_MIN_AGENTS == 4
    assert arc.CENTURION_MIN_DAYS == 100
    assert arc.TOKEN_TITAN_MIN_TOKENS == 1e9
    assert arc.MAX_BADGES == 4
