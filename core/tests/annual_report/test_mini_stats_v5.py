# P5 迷你数字底条（mini_stats）数量契约单测 —— 「卡上为什么少了两项」的回归网。
#
# 现场：真卡 p5 底部只画了 3 格（对话 / 活跃天数 / 模型），而同一份 state.json 的
# `narrative.p5.mini_stats` 是 5 条。数据侧没丢东西，是渲染端自己按 census 重算 + 去重掉了两格
# （`templates/wrapped.html` 的 `selected = facts.filter(...).slice(0, 4)`，那条在模板手里）。
# 本文件钉住**数据侧**该给的东西，模板改成读 `mini_stats` 之后两边才对得上：
#   ① 5 项全有值 → 5 条，标签与顺序 = Token / 对话 / 折合 API 价 / 活跃天数 / 最晚凌晨；
#   ② 缺「最晚凌晨」→ 仍然 4 条（`MINI_STAT_FLOOR`），不许掉到 3；
#   ③ 主字段缺两项 → 用「有值替补」补到 4 条（项目 / Agent / 模型 / 最长连肝 / 夜间占比 / 缓存命中）；
#   ④ 空盘 → `[]`（零值隐藏，连替补都不给）；
#   ⑤ 表驱动：每一个上屏的 label→value 都必须等于 census 里那个字段算出来的值，
#      不许出现 0 / - / 未知 / — 这种占位（「为了让数字变多去编数」在这一条上会被当场抓住）。
# 口径：只用一份手写 census（形状照 CONTRACT-v3.3 §1），不读真实 $HOME、不联网、不调真实模型。
from __future__ import annotations

import pytest

from pam.annual_report import narrative as nar
from pam.annual_report.types import human_tokens, human_usd, pct

# ---------------------------------------------------------------- 夹具
# 5 个主字段 + 6 个替补字段全部有值的一盘，单个字段用 `_drop` 抹掉来造「缺项盘」。
PRIMARY_LABELS = ["Token", "对话", "折合 API 价", "活跃天数", "最晚凌晨"]
PLACEHOLDERS = {"", "0", "-", "—", "未知", "null", "None", "n/a", "N/A"}


def census(**mutations) -> dict:
    """一份非空 census；`mutations` 用 `a__b=value` 的形式点着改字段。"""
    board = {
        "schema": "pam.annual_report.census/1", "year": 2026, "timezone": "Asia/Shanghai",
        "language": "zh", "generated_at": "2026-12-16T12:00:00+08:00", "empty": False,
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
        "activity": {"days_active": 120, "streak_days": 21, "first_day": "2026-01-03",
                     "last_day": "2026-12-14", "longest_session_minutes": 30,
                     "busiest_day": {"date": "2026-12-14", "tokens": 900_000, "sessions": 9},
                     "latest_night": {"local_time": "04:25", "project": "站点改版"},
                     "night_share": 0.1, "hourly": [0] * 24},
        "privacy": {"redactions": 0, "masked_projects": 0}, "notes": [],
    }
    for path, value in mutations.items():
        node, keys = board, path.split("__")
        for key in keys[:-1]:
            node = node[key]
        node[keys[-1]] = value
    return board


def census_empty() -> dict:
    """空盘：全 0、没有起止日期，但项目/Agent/模型这些数组**照样留着**——用来证明
    「空盘不靠字段恰好为空来兜底」，`empty=True` 本身就必须让底条一条都不给。"""
    return census(empty=True, activity__days_active=0, activity__streak_days=0,
                  activity__latest_night=None, activity__night_share=0.0,
                  activity__busiest_day=None, activity__first_day=None, activity__last_day=None,
                  tokens__total=0, tokens__cache_hit_ratio=0.0, cost__usd=0.0, sessions__total=0)


def rows(board: dict, lang: str = "zh") -> list[tuple[str, str]]:
    """走真入口：`_facts` 格式化 → `_mini_stats` 选格。"""
    return [(row["label"], row["value"]) for row in nar._mini_stats(board, lang, nar._facts(board, lang))]


# 每个 label 的期望值一律从 census 现算——这是「不许编数」的落地方式：
# 想加一格，就必须在这里写出它来自 census 的哪个字段，否则这条断言过不去。
EXPECTED = {
    "Token": lambda c: human_tokens(c["tokens"]["total"]),
    "对话": lambda c: f"{c['sessions']['total']:,}",
    "折合 API 价": lambda c: human_usd(c["cost"]["usd"]),
    "活跃天数": lambda c: f"{c['activity']['days_active']} 天",
    "最晚凌晨": lambda c: c["activity"]["latest_night"]["local_time"],
    "项目": lambda c: str(c["projects"]["count"]),
    "Agent": lambda c: str(len(c["agents"])),
    "模型": lambda c: str(len(c["models"])),
    "最长连肝": lambda c: f"{c['activity']['streak_days']} 天",
    "夜间占比": lambda c: pct(c["activity"]["night_share"]),
    "缓存命中": lambda c: pct(c["tokens"]["cache_hit_ratio"]),
}

# 造「某一格缺项」的盘面：键 = 要抹掉的字段（None 表示该字段消失），值 = census 改动
DROP = {
    "latest_night": {"activity__latest_night": None},
    "usd": {"cost__usd": 0.0},
    "days_active": {"activity__days_active": 0},
    "sessions": {"sessions__total": 0},
    "projects": {"projects__count": 0},
    "agents": {"agents": []},
    "models": {"models": []},
    "streak": {"activity__streak_days": 0},
    "night_share": {"activity__night_share": 0.0},
    "cache_hit": {"tokens__cache_hit_ratio": 0.0},
}


def plate(*dropped: str) -> dict:
    """按顺序抹掉若干字段，得到一盘「缺几项」的 census。"""
    merged = {}
    for name in dropped:
        merged.update(DROP[name])
    return census(**merged)


# ---------------------------------------------------------------- ① 满盘：5 条，标签与顺序固定
def test_full_plate_keeps_all_five_primary_rows():
    board = census()
    out = nar.offline(board)
    stats = out["p5"]["mini_stats"]
    assert [row["label"] for row in stats] == PRIMARY_LABELS
    assert len(stats) == nar.MINI_STAT_CAP == 5
    for row in stats:
        assert row["value"] == EXPECTED[row["label"]](board)


# ---------------------------------------------------------------- ② 缺「最晚凌晨」：仍 ≥4
def test_missing_latest_night_still_has_floor_rows():
    board = plate("latest_night")
    stats = rows(board)
    assert len(stats) >= nar.MINI_STAT_FLOOR == 4
    assert [label for label, _ in stats] == PRIMARY_LABELS[:-1]
    assert all(value.strip() and value not in PLACEHOLDERS for _, value in stats)


# ---------------------------------------------------------------- ③ 主字段缺两项：有值替补补到下限
def test_two_missing_primary_rows_are_backfilled_to_floor():
    board = plate("latest_night", "usd")
    stats = rows(board)
    assert len(stats) == nar.MINI_STAT_FLOOR
    assert [label for label, _ in stats] == ["Token", "对话", "活跃天数", "项目"]
    assert stats[-1] == ("项目", str(board["projects"]["count"]))


def test_backfill_never_invents_rows_when_plate_is_thin():
    """只有两个主字段有值、替补也全空 → 只给 2 条。下限是「有值项 ≥4 时至少 4」，不是拿空格凑满。"""
    board = plate("usd", "latest_night", "days_active", "projects", "agents", "models",
                  "streak", "night_share", "cache_hit")
    assert rows(board) == [("Token", human_tokens(board["tokens"]["total"])),
                           ("对话", f"{board['sessions']['total']:,}")]


# ---------------------------------------------------------------- ④ 空盘：一条都不给
def test_empty_plate_has_no_strip_rows():
    board = census_empty()
    assert nar._mini_stats(board, "zh", nar._facts(board, "zh")) == []
    assert nar.offline(board)["p5"]["mini_stats"] == []


# ---------------------------------------------------------------- ⑤ 表驱动：每个 label 都指得到 census 字段
@pytest.mark.parametrize("dropped,expected_last", [
    (("latest_night",), None),                                    # 满 4 条主字段，不补
    (("latest_night", "usd"), "项目"),
    (("latest_night", "usd", "projects"), "Agent"),
    (("latest_night", "usd", "projects", "agents"), "模型"),
    (("latest_night", "usd", "projects", "agents", "models"), "最长连肝"),
    (("latest_night", "usd", "projects", "agents", "models", "streak"), "夜间占比"),
    (("latest_night", "usd", "projects", "agents", "models", "streak", "night_share"), "缓存命中"),
])
def test_every_row_value_comes_from_a_census_field(dropped, expected_last):
    board = plate(*dropped)
    stats = rows(board)
    if expected_last is not None:
        assert stats[-1][0] == expected_last
    assert len(stats) >= min(nar.MINI_STAT_FLOOR, len(EXPECTED))
    for label, value in stats:
        assert label in EXPECTED, f"冒出未登记的 label：{label}"
        assert value == EXPECTED[label](board), f"{label} 的值不是 census 算出来的：{value}"
        assert value.strip() and value not in PLACEHOLDERS


def test_number_cap_holds_on_every_plate():
    """所有缺项组合都不许超过 `MINI_STAT_CAP`，也不许出现空值行。"""
    keys = list(DROP)
    for start in range(len(keys)):
        for step in (1, 2, 3):
            stats = rows(plate(*keys[start:start + step]))
            assert len(stats) <= nar.MINI_STAT_CAP
            assert all(value.strip() for _, value in stats)


# ---------------------------------------------------------------- 英文盘：标签换英文，值口径不变
def test_english_labels_swap_but_values_stay_the_same():
    board = census()
    assert [label for label, _ in rows(board, "en")] == [
        "Token", "Sessions", "API-rate cost", "Active days", "Latest"]
    # 值只差单位后缀（`120 days` ↔ `120 天`），数字口径一模一样
    assert [value.replace(" days", "") for _, value in rows(board, "en")] == \
        [value.replace(" 天", "") for _, value in rows(board, "zh")]
    assert all("天" not in value for _, value in rows(board, "en"))
    # 替补路径同样换英文标签
    assert rows(plate("latest_night", "usd"), "en")[-1] == ("Projects", str(board["projects"]["count"]))
