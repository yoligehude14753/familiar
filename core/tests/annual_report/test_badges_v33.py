# P4 个人标签（v3.3 §4）单测：9 类特征的阈值边界、兜底事实标签、显著度排序与上限、空盘、文案数字回指。
# 纪律：只用合成 census（不读真实 $HOME、不联网、不依赖时间与随机），每个断言都可复现。
from __future__ import annotations

import json
import re
from datetime import date, timedelta

import pytest

from pam.annual_report import badges

CJK = re.compile(r"[\u4e00-\u9fff]")


def census(
    *,
    language: str = "zh",
    days_active: int = 40,
    streak_days: int = 5,
    night_share: float = 0.06,
    night_sessions: int = 40,
    latest_night: str = "23:40",
    tokens_total: int = 50_000_000,
    raw_cost_usd: float = 300.0,
    cache_hit_ratio: float = 0.50,
    cache_savings_usd: float = 100.0,
    agent_sessions: tuple[int, ...] = (600, 40, 2),
    subagent_ratio: float = 0.10,
    subagent_sessions: int = 100,
    weekend_share: float = 0.20,
    weekend_days: int = 30,
    median_day_sessions: int = 40,
    busiest_sessions: int = 100,
    busiest_date: str = "2026-12-14",
    input_ratio: float = 0.60,
    sessions_total: int = 1000,
    heatmap_rows: list[dict] | None = None,
) -> dict:
    """合成一份 v3.3 形状的 census：§1 的新字段全在，测某条阈值时只改那一个参数。

    默认值刻意让 8 类硬标签「一条都不命中」（40 天 / 5 天连肝 / 6% 半夜 / 50M Token …），
    这样每个用例都能只突出被测的那一类，兜底用例也能从干净的 0 命中起步。
    """
    total_tokens = int(tokens_total)
    input_side = int(round(total_tokens * input_ratio))
    output_tokens = total_tokens - input_side
    cached_tokens = int(round(input_side * cache_hit_ratio))
    rest = input_side - cached_tokens
    input_tokens = min(int(round(total_tokens * 0.10)), rest)
    cache_write_tokens = rest - input_tokens
    return {
        "schema": "pam.annual_report.census/2",
        "year": 2026,
        "timezone": "Asia/Shanghai",
        "language": language,
        "empty": False,
        "tokens": {
            "input": input_tokens,
            "cached_input": cached_tokens,
            "cache_write": cache_write_tokens,
            "output": output_tokens,
            "total": total_tokens,
            "input_ratio": input_ratio,
            "output_ratio": round(1.0 - input_ratio, 4),
            "cache_hit_ratio": cache_hit_ratio,
        },
        "cost": {
            "usd": round(raw_cost_usd / 2, 2),
            "cache_savings_usd": cache_savings_usd,
            "raw_cost_usd": raw_cost_usd,
            "currency": "USD",
            "by_model": [],
        },
        "sessions": {"human": sessions_total - subagent_sessions, "spawned": subagent_sessions,
                     "total": sessions_total, "with_usage": sessions_total, "estimated": 0},
        "agents": [
            {"id": f"agent{i}", "name": f"Agent {i}", "sessions": count, "human": count,
             "tokens": count * 1000, "usd": 1.0, "share": 0.1}
            for i, count in enumerate(agent_sessions)
        ],
        "activity": {
            "days_active": days_active,
            "streak_days": streak_days,
            "night_share": night_share,
            "night_sessions": night_sessions,
            "latest_night": {"date": "2026-12-16", "local_time": latest_night,
                             "agent": "Codex", "project": "harbor 排障", "text": "再跑一遍"},
            "subagent_ratio": subagent_ratio,
            "weekend_share": weekend_share,
            "weekend_days": weekend_days,
            "median_active_day_sessions": median_day_sessions,
            "busiest_day": {"date": busiest_date, "sessions": busiest_sessions,
                            "tokens": 1_000_000, "project": "harbor 排障"},
            "heatmap": heatmap_rows if heatmap_rows is not None else [],
        },
    }


def heatmap(*, weekend_days: int = 0, weekend_sessions: int = 0,
            weekday_days: int = 0, weekday_sessions: int = 0) -> list[dict]:
    """按 2026 真实日历造 heatmap：前 weekend_days 个周六周日 / 前 weekday_days 个工作日各给固定 Session。"""
    rows: list[dict] = []
    weekend_left, weekday_left = weekend_days, weekday_days
    day = date(2026, 1, 1)
    while day.year == 2026:
        sessions = 0
        if day.weekday() >= 5 and weekend_left > 0:
            sessions = weekend_sessions
            weekend_left -= 1
        elif day.weekday() < 5 and weekday_left > 0:
            sessions = weekday_sessions
            weekday_left -= 1
        rows.append({"date": day.isoformat(), "tokens": sessions * 10_000, "sessions": sessions})
        day += timedelta(days=1)
    return rows


def heavy_hits(board: dict) -> list[str]:
    """只取 8 类硬标签的命中 id（兜底项单独测）。"""
    verdicts = badges.evaluate(board)
    return [rule_id for rule_id in badges.HEAVY_IDS if verdicts[rule_id]["hit"]]


# ---------------------------------------------------------------- 接口形状


def test_evaluate_shape_is_nine_classes():
    """evaluate 固定 9 个键：8 类硬标签 + 兜底汇总项，值只有 hit/tier/metric 三个字段。"""
    verdicts = badges.evaluate(census())
    assert set(verdicts) == set(badges.ALL_IDS)
    assert len(verdicts) == 9
    for verdict in verdicts.values():
        assert set(verdict) == {"hit", "tier", "metric"}
        assert isinstance(verdict["hit"], bool)
        assert verdict["tier"] in {"mid", "high", ""}
        assert isinstance(verdict["metric"], float)


def test_labels_shape_and_no_display_jargon():
    """labels 的每行只有 id/label/desc/tier/metric，且不出现任何展示类黑名单措辞。"""
    board = census(days_active=358, streak_days=68, tokens_total=2_450_000_000, raw_cost_usd=16_257.4,
                   cache_hit_ratio=0.88, cache_savings_usd=12_609.17, agent_sessions=(700, 640, 60, 20, 17, 1),
                   subagent_ratio=0.9527, subagent_sessions=1370, sessions_total=1438)
    rows = badges.labels(board)
    assert rows
    for row in rows:
        assert set(row) == {"id", "label", "desc", "tier", "metric"}
        assert row["label"] and row["desc"]
        assert isinstance(row["metric"], float)
    banned = ("邮票", "徽章", "AI 分身", "数字分身", "热敏小票", "武器库", "指挥句式", "含估算来源", "含代理价",
              "置信度", "硅谷 VC", "深夜咨询师", "确诊病历体", "Bonjour")
    blob = "".join(row["label"] + row["desc"] for row in rows)
    assert not [word for word in banned if word in blob]


# ---------------------------------------------------------------- 1. grinder


@pytest.mark.parametrize(("days", "streak", "tier"), [
    (60, 3, "mid"),  # 整 60 天，刚过中档
    (59, 6, ""),  # 两条都差一点
    (150, 3, "high"),  # 整 150 天，刚过高档
    (149, 13, "mid"),  # 高档差一天，中档稳稳的
    (10, 14, "high"),  # 天数很少，但连肝 14 天过硬线
    (10, 7, "mid"),  # 连肝线单独撑起中档
])
def test_grinder_boundary(days: int, streak: int, tier: str):
    """grinder：≥60 天或连肝 ≥7 中档；≥150 天或连肝 ≥14 高档。"""
    verdict = badges.evaluate(census(days_active=days, streak_days=streak))["grinder"]
    assert verdict["hit"] is bool(tier)
    assert verdict["tier"] == tier


def test_grinder_metric_is_the_deciding_branch():
    """metric 报真正决定档位那条指标的真实数值：连肝赢就报连肝，天数赢就报天数。"""
    assert badges.evaluate(census(days_active=10, streak_days=14))["grinder"]["metric"] == 14.0
    assert badges.evaluate(census(days_active=150, streak_days=3))["grinder"]["metric"] == 150.0


def test_grinder_desc_counts_real_days():
    """desc 用真实数字拼：连肝 68 天 + 全年 358 天。"""
    rows = badges.labels(census(days_active=358, streak_days=68))
    assert rows[0]["id"] == "grinder"
    assert rows[0]["label"] == "真·肝帝"
    assert rows[0]["desc"] == "连肝 68 天不带喘，全年 358 天在干活"


# ---------------------------------------------------------------- 2. night_owl


@pytest.mark.parametrize(("share", "sessions", "latest", "tier"), [
    (0.10, 10, "23:40", "mid"),  # 10% + 10 次，刚够中档
    (0.099, 50, "23:40", ""),  # 占比差 0.1 个点
    (0.30, 9, "23:40", ""),  # 占比够高但半夜只有 9 次，中档也不成立
    (0.15, 5, "04:25", "high"),  # 高档照表只要 15% + 03:00–05:30 记录
    (0.15, 20, "03:00", "high"),  # 03:00 是区间下限，算
    (0.15, 20, "05:30", "high"),  # 05:30 是区间上限，算
    (0.15, 20, "05:31", "mid"),  # 过了 05:30，掉回中档
    (0.15, 20, "02:59", "mid"),  # 没到 03:00，掉回中档
    (0.30, 9, "05:31", ""),  # 又深又高但次数不够、也没进区间
])
def test_night_owl_boundary(share: float, sessions: int, latest: str, tier: str):
    """night_owl：≥10% 且 ≥10 次中档；≥15% 且有 03:00–05:30 记录高档。"""
    verdict = badges.evaluate(census(night_share=share, night_sessions=sessions,
                                     latest_night=latest))["night_owl"]
    assert verdict["hit"] is bool(tier)
    assert verdict["tier"] == tier
    assert verdict["metric"] == pytest.approx(share)


def test_night_owl_desc_has_share_and_latest_time():
    """desc 拼占比与最晚时间（§4 样例口径）。"""
    rows = badges.labels(census(night_share=0.177, night_sessions=180, latest_night="04:25"))
    assert rows[0]["id"] == "night_owl"
    assert rows[0]["label"] == "凌晨四点在岗"
    assert rows[0]["desc"] == "17.7% 在半夜，最晚 04:25"


def test_night_owl_desc_falls_back_to_session_count():
    """没到 03:00 就是中档，desc 用半夜对话数补上第二个数字。"""
    rows = badges.labels(census(night_share=0.12, night_sessions=120, latest_night="01:10"))
    assert rows[0]["desc"] == "12.0% 在半夜，120 个对话在半夜"


# ---------------------------------------------------------------- 3. big_spender


@pytest.mark.parametrize(("total", "raw", "tier"), [
    (100_000_000, 100.0, "mid"),  # 整 100M，刚过中档
    (99_999_999, 499.0, ""),  # 两条都差一点
    (10_000_000_000, 100.0, "high"),  # 整 10B，刚过高档
    (5_000_000, 500.0, "mid"),  # 钱单独撑中档
    (5_000_000, 10_000.0, "high"),  # 钱单独撑高档
    (9_500_000_000, 9_999.0, "mid"),  # 两条都差一点，掉回中档
])
def test_big_spender_boundary(total: int, raw: float, tier: str):
    """big_spender：≥100M Token 或 ≥$500 中档；≥10B 或 ≥$10,000 高档。"""
    verdict = badges.evaluate(census(tokens_total=total, raw_cost_usd=raw))["big_spender"]
    assert verdict["hit"] is bool(tier)
    assert verdict["tier"] == tier


def test_big_spender_metric_reports_money_when_money_decides():
    """只靠钱过高档时 metric 报原价，而不是那个没到 10B 的 Token 数。"""
    verdict = badges.evaluate(census(tokens_total=2_450_000_000, raw_cost_usd=16_257.4))["big_spender"]
    assert verdict["tier"] == "high"
    assert verdict["metric"] == pytest.approx(16_257.4)


def test_big_spender_labels_scale_with_real_magnitude():
    """标签按真实量级给，别拿 10B 硬叫「千亿」。"""
    assert badges.labels(census(tokens_total=114_700_000_000, raw_cost_usd=452_000.0))[0]["label"] == "千亿烧钱大户"
    assert badges.labels(census(tokens_total=12_000_000_000))[0]["label"] == "十亿级烧钱大户"
    assert badges.labels(census(tokens_total=150_000_000))[0]["label"] == "Token 大户"


def test_big_spender_desc_has_tokens_and_raw_cost():
    """desc 拼全年 Token 与无缓存原价，都用 §1 的 human 格式。"""
    rows = badges.labels(census(tokens_total=114_700_000_000, raw_cost_usd=452_000.0))
    assert rows[0]["desc"] == "全年 114.7B Token，无缓存原价 $452,000"


# ---------------------------------------------------------------- 4. multi_agent


@pytest.mark.parametrize(("agent_sessions", "tier"), [
    ((700, 400, 60), "mid"),  # 3 款够 5 个 Session
    ((700, 40, 2), ""),  # 只有 2 款够 5 个 Session
    ((700, 400, 60, 20, 17, 9), "high"),  # 6 款，刚过高档
    ((700, 400, 60, 20, 17), "mid"),  # 5 款，还是中档
    ((700,), ""),  # 单款
    ((4, 4, 4, 4, 4, 4), ""),  # 6 款但每款都不到 5 个 Session，不算
])
def test_multi_agent_boundary(agent_sessions: tuple[int, ...], tier: str):
    """multi_agent：≥5 个 Session 的 Agent 数 ≥3 中档、≥6 高档。"""
    verdict = badges.evaluate(census(agent_sessions=agent_sessions))["multi_agent"]
    assert verdict["hit"] is bool(tier)
    assert verdict["tier"] == tier


def test_multi_agent_desc_counts_agents():
    """desc 报真实重度款数，并明确每款至少 5 次，不把重度款数冒充全部 Agent。"""
    board = census(agent_sessions=(700, 400, 300, 200, 150, 90, 40, 20, 10, 5, 3))
    rows = badges.labels(board)
    assert rows[0]["id"] == "multi_agent"
    assert rows[0]["label"] == "工具收集癖"
    assert rows[0]["desc"] == "有 10 款 Agent 各使用了至少 5 次"


@pytest.mark.parametrize("language", ["zh", "en"])
def test_multi_agent_desc_limits_claim_to_the_five_session_threshold(language: str):
    """5+5+5+1 共 4 款，但重度口径只算 3 款；描述必须写清“各至少 5 次”的限定。"""
    board = census(language=language, agent_sessions=(5, 5, 5, 1))
    verdict = badges.evaluate(board)["multi_agent"]
    assert verdict == {"hit": True, "tier": "mid", "metric": 3.0}
    row = next(item for item in badges.labels(board) if item["id"] == "multi_agent")
    assert row["desc"] == ("有 3 款 Agent 各使用了至少 5 次" if language == "zh"
                           else "3 AI agents with at least 5 sessions each")
    if language == "en":
        assert _no_cjk([row])


# ---------------------------------------------------------------- 5. orchestrator


@pytest.mark.parametrize(("ratio", "sessions", "hit"), [
    (0.25, 50, True),  # 两条都刚好压线
    (0.249, 5000, False),  # 占比差一点
    (0.60, 49, False),  # 个数差一个
    (0.90, 9000, True),
])
def test_orchestrator_boundary(ratio: float, sessions: int, hit: bool):
    """orchestrator：后台占比 ≥25% 且 ≥50 个 Session（单档）。"""
    verdict = badges.evaluate(census(subagent_ratio=ratio, subagent_sessions=sessions))["orchestrator"]
    assert verdict["hit"] is hit
    assert verdict["tier"] == ("mid" if hit else "")
    assert verdict["metric"] == pytest.approx(ratio)


def test_orchestrator_desc_has_sessions_and_share():
    """desc：6,954 个对话丢给后台 + 占比。"""
    rows = badges.labels(census(subagent_ratio=0.69, subagent_sessions=6954, sessions_total=10_000))
    assert rows[0]["id"] == "orchestrator"
    assert rows[0]["label"] == "赛博包工头"
    assert rows[0]["desc"] == "6,954 个对话丢给后台（占 69.0%）"


# ---------------------------------------------------------------- 6. cache_saver


@pytest.mark.parametrize(("ratio", "savings", "hit"), [
    (0.70, 500.0, True),  # 两条都刚好压线
    (0.699, 9999.0, False),  # 命中率差一点
    (0.95, 499.0, False),  # 省下的钱差一美元
])
def test_cache_saver_boundary(ratio: float, savings: float, hit: bool):
    """cache_saver：缓存命中 ≥70% 且省下 ≥$500（单档）。"""
    verdict = badges.evaluate(census(cache_hit_ratio=ratio, cache_savings_usd=savings))["cache_saver"]
    assert verdict["hit"] is hit
    assert verdict["tier"] == ("mid" if hit else "")
    assert verdict["metric"] == pytest.approx(ratio)


def test_cache_saver_desc_has_ratio_and_money():
    """desc：命中率 + 省下的钱。"""
    rows = badges.labels(census(cache_hit_ratio=0.889, cache_savings_usd=412_964.0))
    assert rows[0]["id"] == "cache_saver"
    assert rows[0]["label"] == "缓存省钱王"
    assert rows[0]["desc"] == "缓存命中 88.9%，大部分输入走缓存"  # v4.2 §3.2：省钱数不再上屏


# ---------------------------------------------------------------- 7. weekend_worker


@pytest.mark.parametrize(("share", "days", "hit"), [
    (0.28, 12, True),  # 两条都刚好压线
    (0.279, 60, False),  # 占比差一点
    (0.60, 11, False),  # 天数差一天
])
def test_weekend_worker_boundary(share: float, days: int, hit: bool):
    """weekend_worker：周末占比 ≥28% 且 ≥12 天（单档）。"""
    verdict = badges.evaluate(census(weekend_share=share, weekend_days=days))["weekend_worker"]
    assert verdict["hit"] is hit
    assert verdict["tier"] == ("mid" if hit else "")
    assert verdict["metric"] == pytest.approx(share)


def test_weekend_worker_desc_is_number_based():
    """desc 用占比与天数，不写「三成」这种模糊话。"""
    rows = badges.labels(census(weekend_share=0.30, weekend_days=41))
    assert rows[0]["id"] == "weekend_worker"
    assert rows[0]["label"] == "周末不休"
    assert rows[0]["desc"] == "30.0% 的对话落在周末（41 天）"


# ---------------------------------------------------------------- 8. burst_sprinter


@pytest.mark.parametrize(("busiest", "median", "hit"), [
    (320, 40, True),  # 整 8 倍 + 320 个
    (319, 40, False),  # 7.975 倍，差一点
    (30, 3, True),  # 10 倍 + 刚够 30 个
    (29, 3, False),  # 倍数够但单日不到 30 个
    (100, 40, False),  # 2.5 倍
])
def test_burst_sprinter_boundary(busiest: int, median: int, hit: bool):
    """burst_sprinter：单日/中位数 ≥8 倍 且 单日 ≥30 个 Session（单档）。"""
    verdict = badges.evaluate(census(busiest_sessions=busiest, median_day_sessions=median))["burst_sprinter"]
    assert verdict["hit"] is hit
    assert verdict["tier"] == ("mid" if hit else "")
    assert verdict["metric"] == pytest.approx(busiest / median)


def test_burst_sprinter_desc_has_date_and_count():
    """desc：12-14 单日 1,394 个对话（平时的 34.9 倍）。"""
    rows = badges.labels(census(busiest_sessions=1394, median_day_sessions=40, busiest_date="2026-12-14"))
    assert rows[0]["id"] == "burst_sprinter"
    assert rows[0]["label"] == "突击赶工王"
    assert rows[0]["desc"] == "12-14 单日 1,394 个对话（平时的 34.9 倍）"


def test_burst_sprinter_works_from_heatmap_fallback():
    """老盘面没有 busiest_day.sessions / median_active_day_sessions 时，从 heatmap 同口径推。"""
    rows = heatmap(weekend_days=1, weekend_sessions=100, weekday_days=20, weekday_sessions=4)
    board = census(heatmap_rows=rows)
    del board["activity"]["busiest_day"]["sessions"]
    del board["activity"]["median_active_day_sessions"]
    verdict = badges.evaluate(board)["burst_sprinter"]
    assert verdict["hit"] is True
    assert verdict["metric"] == pytest.approx(25.0)  # 100 / 中位数 4
    spike = next(row["date"] for row in rows if row["sessions"] == 100)
    desc = badges.labels(board)[0]["desc"]
    assert desc == f"{date.fromisoformat(spike).strftime('%m-%d')} 单日 100 个对话（平时的 25.0 倍）"


def test_weekend_worker_works_from_heatmap_fallback():
    """weekend_share / weekend_days 缺失时，heatmap 按真实日历算周末占比与天数。"""
    rows = heatmap(weekend_days=14, weekend_sessions=10, weekday_days=10, weekday_sessions=4)
    board = census(heatmap_rows=rows)
    del board["activity"]["weekend_share"]
    del board["activity"]["weekend_days"]
    verdict = badges.evaluate(board)["weekend_worker"]
    assert verdict["hit"] is True
    assert verdict["metric"] == pytest.approx(140 / 180, abs=1e-6)
    assert badges.labels(board)[0]["desc"] == "77.8% 的对话落在周末（14 天）"


# ---------------------------------------------------------------- 9. 兜底事实标签


def test_fallback_emits_two_fact_labels_when_no_heavy_hit():
    """0 个重度命中且四条事实判据都成立 → 只补 2 条（规律作息 + 专一党，按 §4 顺序）。"""
    board = census(night_share=0.02, agent_sessions=(900,), weekend_share=0.10, weekend_days=20,
                   input_ratio=0.95)
    assert heavy_hits(board) == []
    rows = badges.labels(board)
    assert [row["id"] for row in rows] == ["steady_calm", "steady_calm_focus"]
    assert [row["label"] for row in rows] == ["规律作息", "专一党"]
    assert all(row["tier"] == "" for row in rows)
    assert rows[0]["desc"] == "半夜只占 2.0%，作息基本在白天"
    assert rows[1]["desc"] == "本次读到的记录里有 1 款 Agent"


def test_fallback_fact_rows_report_real_metrics():
    """兜底标签的 metric 就是判定用的那个真实指标值。"""
    board = census(night_share=0.02, agent_sessions=(900,), weekend_share=0.10, input_ratio=0.95)
    rows = badges.labels(board)
    assert rows[0]["metric"] == pytest.approx(0.02)
    assert rows[1]["metric"] == pytest.approx(1.0)


def test_fallback_appends_after_single_heavy_hit():
    """只有 1 个重度命中（<2）时，重度在前、兜底在后，总数 3 条。"""
    board = census(days_active=70, night_share=0.02, agent_sessions=(600, 40, 2), input_ratio=0.95)
    assert heavy_hits(board) == ["grinder"]
    rows = badges.labels(board)
    assert [row["id"] for row in rows] == ["grinder", "steady_calm", "steady_calm_reader"]
    assert rows[2]["desc"] == "喂进去的上下文占 95.0%，自己写的很少"


def test_fallback_not_used_when_two_heavy_hits():
    """重度命中 ≥2 就不补兜底（§4 的门槛），哪怕事实判据成立。"""
    board = census(days_active=70, weekend_share=0.30, weekend_days=41, night_share=0.01, input_ratio=0.99)
    assert heavy_hits(board) == ["grinder", "weekend_worker"]
    rows = badges.labels(board)
    assert [row["id"] for row in rows] == ["grinder", "weekend_worker"]
    assert badges.evaluate(board)["steady_calm"] == {"hit": False, "tier": "", "metric": 0.0}


def test_fallback_evaluate_summarises_fact_count():
    """evaluate 里兜底项一条：hit=兜底是否启用，metric=命中的事实标签条数。"""
    board = census(night_share=0.02, agent_sessions=(900,), weekend_share=0.10, input_ratio=0.95)
    assert badges.evaluate(board)["steady_calm"] == {"hit": True, "tier": "", "metric": 2.0}
    assert badges.evaluate(census())["steady_calm"] == {"hit": False, "tier": "", "metric": 0.0}


def test_fallback_silent_when_no_fact_condition_holds():
    """薄盘面：0 个重度命中、四条事实都不成立 → 一条都不给（宁缺不编）。"""
    assert badges.labels(census()) == []
    assert heavy_hits(census()) == []


# ---------------------------------------------------------------- 排序与上限


def test_labels_cap_at_five():
    """8 类全命中时最多 5 条（高档优先）。"""
    board = census(days_active=358, streak_days=68, night_share=0.20, night_sessions=300, latest_night="04:25",
                   tokens_total=114_700_000_000, raw_cost_usd=452_000.0, cache_hit_ratio=0.9,
                   cache_savings_usd=412_964.0, agent_sessions=(700, 400, 300, 200, 150, 90),
                   subagent_ratio=0.69, subagent_sessions=6954, sessions_total=10_000,
                   weekend_share=0.30, weekend_days=41, busiest_sessions=1394, median_day_sessions=40)
    assert len(heavy_hits(board)) == 8
    rows = badges.labels(board)
    assert len(rows) == badges.MAX_LABELS == 5
    assert rows[0]["tier"] == "high"


def test_high_tier_always_before_mid_tier():
    """高档一律排在中档前面，哪怕中档的超出量大得多。"""
    board = census(tokens_total=10_100_000_000, weekend_share=0.90, weekend_days=100)
    rows = badges.labels(board)
    assert [row["id"] for row in rows] == ["big_spender", "weekend_worker"]
    assert [row["tier"] for row in rows] == ["high", "mid"]


def test_same_tier_sorted_by_relative_excess():
    """同档按「离阈值的相对超出量」降序：周末 2 倍线 > 缓存刚压线。"""
    board = census(weekend_share=0.56, weekend_days=24, cache_hit_ratio=0.84, cache_savings_usd=1000.0)
    rows = badges.labels(board)
    assert [row["id"] for row in rows] == ["weekend_worker", "cache_saver"]


def test_same_tier_same_excess_falls_back_to_table_order():
    """超出量并列时按 §4 表内顺序（multi_agent 在 weekend_worker 之前）。"""
    board = census(agent_sessions=(600, 40, 20), weekend_share=0.28, weekend_days=12)
    rows = badges.labels(board)
    assert [row["id"] for row in rows] == ["multi_agent", "weekend_worker"]
    assert [row["metric"] for row in rows] == [3.0, pytest.approx(0.28)]


def test_fixed_u04_board_labels_snapshot():
    """固定盘面全量快照：id / label / desc 三列都锁死，数字必须回指 census。"""
    board = census(days_active=358, streak_days=68, night_share=0.0876, night_sessions=126,
                   latest_night="03:08", tokens_total=2_450_000_000, raw_cost_usd=16_257.4,
                   cache_hit_ratio=0.88, cache_savings_usd=12_609.17,
                   agent_sessions=(700, 640, 60, 20, 17, 1), subagent_ratio=0.9527,
                   subagent_sessions=1370, sessions_total=1438, weekend_share=0.2345, weekend_days=72,
                   busiest_sessions=120, median_day_sessions=40, busiest_date="2026-09-19",
                   input_ratio=0.9971)
    rows = badges.labels(board)
    assert [(row["id"], row["label"], row["desc"], row["tier"]) for row in rows] == [
        ("grinder", "真·肝帝", "连肝 68 天不带喘，全年 358 天在干活", "high"),
        ("big_spender", "十亿级烧钱大户", "全年 2.45B Token，无缓存原价 $16,257", "high"),
        ("orchestrator", "赛博包工头", "1,370 个对话丢给后台（占 95.3%）", "mid"),
        ("multi_agent", "多开党", "有 5 款 Agent 各使用了至少 5 次", "mid"),
        ("cache_saver", "缓存省钱王", "缓存命中 88.0%，大部分输入走缓存", "mid"),  # v4.2 §3.2：省钱数不上屏
    ]


# ---------------------------------------------------------------- 空盘与坏数据


def test_empty_board_returns_nothing():
    """空盘（{} / empty=True / 全 0）→ evaluate 全部不命中，labels 回 []。"""
    for board in ({}, {"empty": True}, {"tokens": {"total": 0}, "activity": {"days_active": 0,
                                                                           "streak_days": 0,
                                                                           "night_share": 0.0,
                                                                           "night_sessions": 0,
                                                                           "heatmap": []}}):
        verdicts = badges.evaluate(board)
        assert set(verdicts) == set(badges.ALL_IDS)
        assert not any(verdict["hit"] for verdict in verdicts.values())
        assert badges.labels(board) == []


def test_broken_board_does_not_raise():
    """坏数据（块类型全错 / 键缺失）一律当指标不可用，不抛异常。"""
    board = {"tokens": [], "cost": "x", "sessions": None, "agents": {}, "activity": 42}
    assert badges.labels(board) == []
    verdicts = badges.evaluate(board)
    assert verdicts["grinder"] == {"hit": False, "tier": "", "metric": 0.0}


def test_missing_new_fields_fall_back_to_sessions_block():
    """老盘面缺 subagent_ratio / night_sessions / =input_ratio 时，从 sessions 与 tokens 同口径推。"""
    board = census(subagent_sessions=700, sessions_total=1000, night_share=0.2, cache_hit_ratio=0.9,
                   cache_savings_usd=900.0)
    del board["activity"]["subagent_ratio"]
    del board["activity"]["night_sessions"]
    del board["tokens"]["input_ratio"]
    verdicts = badges.evaluate(board)
    assert verdicts["orchestrator"]["metric"] == pytest.approx(0.7)
    assert verdicts["night_owl"]["hit"] is True  # 半夜 20% × 1000 = 200 次，够中档
    assert verdicts["steady_calm"]["hit"] is False  # 已经有 ≥2 个重度命中


# ---------------------------------------------------------------- 英文（census["language"] = "en"）


def _no_cjk(rows: list[dict]) -> bool:
    """英文行不许出现 CJK（标签/描述都是给英文报告直接上屏的）。"""
    return not any(CJK.search(str(row.get("label") or "") + str(row.get("desc") or "")) for row in rows)


def test_english_fixed_board_snapshot_is_native_english():
    """en 固定盘面：label/desc 全部英文原生文案，数值仍回指同一份 census。"""
    board = census(language="en", days_active=358, streak_days=68, night_share=0.0876, night_sessions=126,
                   latest_night="03:08", tokens_total=2_450_000_000, raw_cost_usd=16_257.4,
                   cache_hit_ratio=0.88, cache_savings_usd=12_609.17,
                   agent_sessions=(700, 640, 60, 20, 17, 1), subagent_ratio=0.9527,
                   subagent_sessions=1370, sessions_total=1438, weekend_share=0.2345, weekend_days=72,
                   busiest_sessions=120, median_day_sessions=40, busiest_date="2026-09-19",
                   input_ratio=0.9971)
    rows = badges.labels(board)
    assert [(row["id"], row["label"], row["desc"], row["tier"]) for row in rows] == [
        ("grinder", "True Grindmaster", "68-day streak, no breaks, active 358 days this year", "high"),
        ("big_spender", "Billion-Token Spender", "2.45B tokens this year, $16,257 at uncached rates", "high"),
        ("orchestrator", "Cyber Foreman", "1,370 sessions handed to the background (95.3%)", "mid"),
        ("multi_agent", "Multi-Agent Runner", "5 AI agents with at least 5 sessions each", "mid"),
        ("cache_saver", "Cache Savings Champ", "88.0% cache hit rate, most input served from cache", "mid"),
    ]
    assert _no_cjk(rows)


def test_english_sparse_board_uses_english_fact_rows():
    """en 薄盘面：0 个重度命中时，兜底事实行也用英文，且 id / 顺序 / metric 与中文一致。"""
    kwargs = dict(night_share=0.02, agent_sessions=(900,), weekend_share=0.10, weekend_days=20,
                  input_ratio=0.95)
    zh = badges.labels(census(language="zh", **kwargs))
    en = badges.labels(census(language="en", **kwargs))
    assert [(row["id"], row["tier"], row["metric"]) for row in en] == [
        (row["id"], row["tier"], row["metric"]) for row in zh]
    assert [(row["id"], row["label"], row["desc"]) for row in en] == [
        ("steady_calm", "Regular Hours", "Only 2.0% after dark, mostly daytime"),
        ("steady_calm_focus", "Single-Agent Loyalist", "1 AI agent in the records read"),
    ]
    assert _no_cjk(en)


def test_english_single_heavy_plus_fact_rows_keep_order():
    """en 只有 1 个重度命中（<2）时，重度在前、事实行在后，补位与中文同序。"""
    kwargs = dict(days_active=70, night_share=0.02, agent_sessions=(600, 40, 2), input_ratio=0.95)
    zh = badges.labels(census(language="zh", **kwargs))
    en = badges.labels(census(language="en", **kwargs))
    assert [row["id"] for row in en] == ["grinder", "steady_calm", "steady_calm_reader"]
    assert [row["id"] for row in en] == [row["id"] for row in zh]
    assert [row["label"] for row in en] == ["Steady Daily Grinder", "Regular Hours", "Reads More Than Writes"]
    assert en[2]["desc"] == "95.0% of input is context, little written by hand"
    assert _no_cjk(en)


def test_english_full_board_matches_chinese_ids_metrics_and_cap():
    """en 8 类全命中：仍是最多 5 条、高档优先；id / tier / metric / 顺序与中文完全相同。"""
    kwargs = dict(days_active=358, streak_days=68, night_share=0.20, night_sessions=300,
                  latest_night="04:25", tokens_total=114_700_000_000, raw_cost_usd=452_000.0,
                  cache_hit_ratio=0.9, cache_savings_usd=412_964.0,
                  agent_sessions=(700, 400, 300, 200, 150, 90), subagent_ratio=0.69,
                  subagent_sessions=6954, sessions_total=10_000, weekend_share=0.30,
                  weekend_days=41, busiest_sessions=1394, median_day_sessions=40)
    zh = badges.labels(census(language="zh", **kwargs))
    en = badges.labels(census(language="en", **kwargs))
    assert len(en) == badges.MAX_LABELS == 5
    assert [(row["id"], row["tier"], row["metric"]) for row in en] == [
        (row["id"], row["tier"], row["metric"]) for row in zh]
    assert en[0]["tier"] == "high"
    assert _no_cjk(en)
    assert [row["label"] for row in en] != [row["label"] for row in zh]


@pytest.mark.parametrize(("kwargs", "expected_id", "expected_label", "expected_desc"), [
    (dict(days_active=358, streak_days=68), "grinder", "True Grindmaster",
     "68-day streak, no breaks, active 358 days this year"),
    (dict(days_active=70), "grinder", "Steady Daily Grinder", "active 70 days this year"),
    (dict(night_share=0.177, night_sessions=180, latest_night="04:25"), "night_owl", "On Duty at 4 A.M.",
     "17.7% of sessions after dark, latest 04:25"),
    (dict(night_share=0.12, night_sessions=120, latest_night="01:10"), "night_owl", "Night Owl",
     "12.0% of sessions after dark, 120 sessions after dark"),
    (dict(tokens_total=114_700_000_000, raw_cost_usd=452_000.0), "big_spender", "Hundred-Billion Token Burner",
     "114.7B tokens this year, $452,000 at uncached rates"),
    (dict(tokens_total=12_000_000_000, raw_cost_usd=100.0), "big_spender", "Billion-Token Spender",
     "12B tokens this year, $100 at uncached rates"),
    (dict(tokens_total=150_000_000), "big_spender", "Token Heavyweight",
     "150M tokens this year, $300 at uncached rates"),
    (dict(agent_sessions=(700, 400, 300, 200, 150, 90)), "multi_agent", "Tool Collector",
     "6 AI agents with at least 5 sessions each"),
    (dict(agent_sessions=(700, 400, 60)), "multi_agent", "Multi-Agent Runner",
     "3 AI agents with at least 5 sessions each"),
    (dict(subagent_ratio=0.69, subagent_sessions=6954, sessions_total=10_000), "orchestrator", "Cyber Foreman",
     "6,954 sessions handed to the background (69.0%)"),
    (dict(cache_hit_ratio=0.889, cache_savings_usd=412_964.0), "cache_saver", "Cache Savings Champ",
     "88.9% cache hit rate, most input served from cache"),
    (dict(weekend_share=0.30, weekend_days=41), "weekend_worker", "Weekend Warrior",
     "30.0% of sessions on weekends (41 days)"),
    (dict(busiest_sessions=1394, median_day_sessions=40, busiest_date="2026-12-14"), "burst_sprinter",
     "Deadline Sprinter", "1,394 sessions on 12-14 (34.9x the usual day)"),
], ids=["grinder-high", "grinder-mid", "night-high", "night-mid", "spender-100b", "spender-10b",
        "spender-mid", "multi-high", "multi-mid", "orchestrator", "cache", "weekend", "burst"])
def test_english_heavy_labels_cover_every_branch(kwargs, expected_id, expected_label, expected_desc):
    """en 8 类硬标签的每一档 / 每一档文案分支都有原生英文 label + desc，数字仍是同一份 facts。"""
    rows = badges.labels(census(language="en", **kwargs))
    assert rows[0]["id"] == expected_id
    assert (rows[0]["label"], rows[0]["desc"]) == (expected_label, expected_desc)
    assert _no_cjk(rows[:1])


def test_english_weekend_fact_row_is_english():
    """兜底里第四条事实（到点下班）在 en 下也用英文，不被前三条的文案分支漏掉。"""
    rows = badges.labels(census(language="en", night_share=0.06, weekend_share=0.10, weekend_days=20))
    assert [(row["id"], row["label"], row["desc"]) for row in rows] == [
        ("steady_calm_offwork", "Off the Clock", "Only 10.0% on weekends, time off is time off"),
    ]
    assert _no_cjk(rows)


def test_english_burst_sprinter_without_date_has_no_cjk():
    """busiest_day 没日期时也不能把中文占位「最忙那天」漏进英文文案。"""
    rows = badges.labels(census(language="en", busiest_sessions=1394, median_day_sessions=40, busiest_date=""))
    assert rows[0]["id"] == "burst_sprinter"
    assert rows[0]["desc"] == "1,394 sessions on the busiest day (34.9x the usual day)"
    assert _no_cjk(rows)


def test_english_and_chinese_share_ids_metrics_and_order_across_boards():
    """同一批有数据 / 薄盘面：中英结果的 id、tier、metric、顺序逐项相同，英文不含 CJK。"""
    boards = [
        dict(days_active=358, streak_days=68, night_share=0.0876, night_sessions=126, latest_night="03:08",
             tokens_total=2_450_000_000, raw_cost_usd=16_257.4, cache_hit_ratio=0.88,
             cache_savings_usd=12_609.17, agent_sessions=(700, 640, 60, 20, 17, 1), subagent_ratio=0.9527,
             subagent_sessions=1370, sessions_total=1438, weekend_share=0.2345, weekend_days=72,
             busiest_sessions=120, median_day_sessions=40, busiest_date="2026-09-19", input_ratio=0.9971),
        dict(night_share=0.02, agent_sessions=(900,), weekend_share=0.10, weekend_days=20, input_ratio=0.95),
        dict(days_active=70, night_share=0.02, agent_sessions=(600, 40, 2), input_ratio=0.95),
        dict(),  # 有数据但一条都不成立 → 中英都回 []
    ]
    for kwargs in boards:
        zh = badges.labels(census(language="zh", **kwargs))
        en = badges.labels(census(language="en", **kwargs))
        assert [(row["id"], row["tier"], row["metric"]) for row in en] == [
            (row["id"], row["tier"], row["metric"]) for row in zh]
        assert _no_cjk(en)


def test_english_empty_board_returns_nothing():
    """en 空盘 / 全零 / 坏数据：仍是 []，不因为换语言编出标签。"""
    boards = [
        {"language": "en"},
        {"language": "en", "empty": True},
        {"language": "en", "tokens": {"total": 0},
         "activity": {"days_active": 0, "streak_days": 0, "night_share": 0.0,
                      "night_sessions": 0, "heatmap": []}},
        {"language": "en", "tokens": [], "cost": "x", "sessions": None, "agents": {}, "activity": 42},
    ]
    for board in boards:
        assert badges.labels(board) == []
        assert not any(verdict["hit"] for verdict in badges.evaluate(board).values())


def test_missing_or_non_english_language_keeps_chinese():
    """没有 language / 非 en 的 census 一律保持中文原文（不误伤既有盘面）。"""
    kwargs = dict(days_active=70, night_share=0.02, agent_sessions=(600, 40, 2), input_ratio=0.95)
    expected = badges.labels(census(language="zh", **kwargs))
    without = census(**kwargs)
    del without["language"]
    assert badges.labels(without) == expected
    assert badges.labels(census(language="fr", **kwargs)) == expected
    assert not _no_cjk(expected)  # 中文行本来就有 CJK


# ---------------------------------------------------------------- D-01 实际 Agent 款数 ≠ 重度 Agent 数


@pytest.mark.parametrize(("agent_sessions", "heavy_count"), [
    ((20, 1), 1.0),  # 真实回归：20 次 Claude Code + 1 次 Familiar，旧实现误报“专一党”
    ((5, 4), 1.0),   # 只有一款到 5 次线，另一款实际也用过
    ((5, 5), 2.0),   # 两款都到重度阈值，但仍不是“只有一款”
], ids=["20+1", "5+4", "5+5"])
@pytest.mark.parametrize("language", ["zh", "en"])
def test_multiple_real_agents_never_emit_single_agent_fact(
        agent_sessions: tuple[int, ...], heavy_count: float, language: str):
    """多款真实 Agent 不得出单款断言；multi_agent 的 >=5 次计数和阈值保持原样。"""
    board = census(language=language, agent_sessions=agent_sessions, night_share=0.02)
    multi = badges.evaluate(board)["multi_agent"]
    assert multi == {"hit": False, "tier": "", "metric": heavy_count}
    rows = badges.labels(board)
    assert [row["id"] for row in rows] == ["steady_calm"]
    blob = json.dumps(rows, ensure_ascii=False)
    for claim in ("专一党", "Single-Agent Loyalist", "本次读到的记录里有 1 款 Agent",
                  "1 AI agent in the records read"):
        assert claim not in blob


@pytest.mark.parametrize("agent_sessions", [(1,), (4,)], ids=["one-session", "below-heavy-threshold"])
@pytest.mark.parametrize("language", ["zh", "en"])
def test_single_real_agent_keeps_single_fact_even_below_heavy_threshold(
        agent_sessions: tuple[int, ...], language: str):
    """实际只有一款就保留单款事实；不要求它达到 >=5 次的重度阈值。"""
    board = census(language=language, agent_sessions=agent_sessions)
    assert badges.evaluate(board)["multi_agent"] == {"hit": False, "tier": "", "metric": 0.0}
    rows = badges.labels(board)
    assert [row["id"] for row in rows] == ["steady_calm_focus"]
    focus = rows[0]
    assert focus["metric"] == 1.0
    if language == "zh":
        assert focus["label"] == "专一党"
        assert focus["desc"] == "本次读到的记录里有 1 款 Agent"
    else:
        assert focus["label"] == "Single-Agent Loyalist"
        assert focus["desc"] == "1 AI agent in the records read"
        assert _no_cjk(rows)


@pytest.mark.parametrize("variant", ["missing", "scan-only", "no-sessions", "zero-sessions", "malformed-row"])
@pytest.mark.parametrize("language", ["zh", "en"])
def test_unknown_agent_count_never_emits_single_agent_fact(variant: str, language: str):
    """实际款数无法从报告明细确认时宁缺不编；scan 列表、缺字段或坏行都不能当成“只有一款”。"""
    board = census(language=language, agent_sessions=(20, 1))
    if variant == "missing":
        del board["agents"]
    elif variant == "scan-only":
        board["agents"] = []
        board["scan"] = {"agents": ["claude"]}
    elif variant == "no-sessions":
        board["agents"] = [{"id": "claude", "name": "Claude Code"}]
    elif variant == "zero-sessions":
        board["agents"] = [{"id": "claude", "name": "Claude Code", "sessions": 0}]
    else:
        board["agents"] = [{"id": "claude", "name": "Claude Code", "sessions": 10}, "junk"]
    assert badges.evaluate(board)["steady_calm"] == {"hit": False, "tier": "", "metric": 0.0}
    assert badges.labels(board) == []


@pytest.mark.parametrize(("agent_sessions", "expected_ids"), [
    ((20, 1), ["steady_calm"]),
    ((5, 4), ["steady_calm"]),
    ((5, 5), ["steady_calm"]),
    ((4,), ["steady_calm", "steady_calm_focus"]),
], ids=["20+1", "5+4", "5+5", "single-below-heavy"])
@pytest.mark.parametrize("language", ["zh", "en"])
def test_narrative_p1_labels_and_labels_note_agree_with_badges(
        agent_sessions: tuple[int, ...], expected_ids: list[str], language: str):
    """报告首屏、叙事标签卡与 P4 labels_note 跟 badges 用同一份实际 Agent 款数。"""
    from pam.annual_report import narrative as nar

    board = census(language=language, agent_sessions=agent_sessions, night_share=0.02)
    out = nar.build(board, lang=language)
    if len(agent_sessions) == 1:
        expected_headline = ("2026，你在一个 AI Agent 上烧了 50M Token" if language == "zh"
                             else "2026: you burned 50M tokens on a single AI agent")
    else:
        expected_headline = (f"2026，你在 {len(agent_sessions)} 个 AI Agent 上一共烧了 50M Token"
                             if language == "zh" else
                             f"2026: you burned 50M tokens across {len(agent_sessions)} AI agents")
    assert out["p1"]["headline"] == expected_headline
    assert [row["id"] for row in out["labels"]] == expected_ids
    assert out["labels"] == badges.labels(board)
    assert out["p4"]["labels_note"] == ""
    blob = "\n".join(nar.public_texts(out).values())
    if len(agent_sessions) > 1:
        for claim in ("专一党", "Single-Agent Loyalist", "本次读到的记录里有 1 款 Agent",
                      "1 AI agent in the records read"):
            assert claim not in blob
    else:
        assert ("专一党" if language == "zh" else "Single-Agent Loyalist") in blob
