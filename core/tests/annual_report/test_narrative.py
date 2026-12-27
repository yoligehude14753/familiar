# 叙事层（N-narrative v4.2）基础设施单测：切片预算、证据白名单、提示词装配、残缺 census 的稳健性。
# 五屏文案本身（结构 / 禁用词 / 三比率 / dropped / angles / p5 新字段）在 test_narrative_v33.py，这里只管底座。
# v4.2 迁移点：提示词里的禁用词清单必须同步带上 §3.2 新增的五个词（「会话」与四个旧口号），
#             否则模型照着旧模板写回来；切片里的 cache_savings 仍在（内部核算要用），只是不再上屏。
# 口径：只用一份手写 census（形状照 v3.3 §1，但比率仍用 v1 的 read_ratio/write_ratio，
#       顺便把「旧键兼容」这条路也钉住）+ 一份空态 census，不读真实 $HOME、不联网、不调真实模型。
from __future__ import annotations

import json

import pytest

from pam.annual_report import narrative as nar
from pam.annual_report.types import human_tokens

_AGENTS = [
    {"id": "claude", "name": "Claude Code", "sessions": 600, "human": 40, "tokens": 1_000_000_000,
     "usd": 700.0, "share": 0.42},
    {"id": "codex", "name": "Codex", "sessions": 500, "human": 20, "tokens": 900_000_000,
     "usd": 300.0, "share": 0.35},
    {"id": "dsh", "name": "DSH", "sessions": 338, "human": 8, "tokens": 550_000_000,
     "usd": 234.56, "share": 0.23},
]


def census_sample() -> dict:
    """一份非空 census：比率故意只用 v1 的 read_ratio / write_ratio / cache_hit_ratio。"""
    return {
        "schema": "pam.annual_report.census/1", "year": 2026, "timezone": "Asia/Shanghai",
        "language": "zh", "generated_at": "2026-12-16T12:00:00+08:00", "empty": False,
        "scan": {"agents": ["claude", "codex", "dsh"], "files": 812, "sessions": 420,
                 "bytes": 12_345_678, "elapsed_ms": 4321, "estimated_sessions": 12,
                 "estimated_share": 0.021},
        "tokens": {"input": 9_800_000, "cached_input": 2_200_000_000, "cache_write": 240_000_000,
                   "output": 10_000_000, "total": 2_450_000_000, "read_ratio": 0.9963,
                   "write_ratio": 0.0041, "cache_hit_ratio": 0.8805},
        "cost": {"usd": 1234.56, "cache_savings_usd": 789.01, "currency": "USD",
                 "by_model": [{"model": "claude-sonnet-4-6", "name": "Claude Sonnet 4.6",
                               "usd": 900.0, "share": 0.73}],
                 "long_context_sessions": 2, "service_tiers": {"priority": 3}},
        "sessions": {"human": 68, "spawned": 1370, "total": 1438, "with_usage": 1400, "estimated": 12},
        "agents": [dict(a) for a in _AGENTS],
        "models": [{"id": "claude-sonnet-4-6", "name": "Claude Sonnet 4.6", "sessions": 900,
                    "tokens": 1_800_000_000, "usd": 900.0, "share": 0.73},
                   {"id": "gpt-5-codex", "name": "GPT-5 Codex", "sessions": 400,
                    "tokens": 500_000_000, "usd": 300.0, "share": 0.21},
                   {"id": "kimi-k2", "name": "Kimi K2", "sessions": 138, "tokens": 150_000_000,
                    "usd": 34.56, "share": 0.06}],
        "projects": {"count": 48, "top": [
            {"name": "Familiar 开源发版与文档筹备", "sessions": 300, "tokens": 1_200_000_000},
            {"name": "站点改版", "sessions": 120, "tokens": 300_000_000},
            {"name": "日记同步", "sessions": 80, "tokens": 200_000_000},
            {"name": "评测集", "sessions": 60, "tokens": 150_000_000},
            {"name": "运维脚本", "sessions": 40, "tokens": 100_000_000}]},
        "channels": [{"id": "official_subscription", "share": 0.6, "usd": 0.0},
                     {"id": "official_api", "share": 0.3, "usd": 900.0},
                     {"id": "relay", "share": 0.1, "usd": 334.56},
                     {"id": "local", "share": 0.0, "usd": 0.0}],
        "activity": {"days_active": 101, "first_day": "2026-01-04", "last_day": "2026-12-11",
                     "streak_days": 101, "streak_start": "2026-09-02", "streak_end": "2026-12-11",
                     "longest_session_minutes": 182,
                     "busiest_day": {"date": "2026-12-10", "tokens": 123_456_789, "turns": 45,
                                     "project": "Familiar 开源发版与文档筹备", "agents": ["codex"]},
                     "latest_night": {"date": "2026-12-08", "local_time": "03:42", "agent": "Codex",
                                      "agent_id": "codex", "project": "Familiar 开源发版与文档筹备",
                                      "text": "4090 OOM 显存泄漏"},
                     "night_share": 0.34,
                     "heatmap": [{"date": "2026-01-01", "tokens": 10, "sessions": 1}],
                     "hourly": [0] * 22 + [40, 60]},
        "keywords": {"top": [{"word": w, "count": c} for w, c in
                             [("向量检索", 12), ("缓存", 9), ("编译", 8), ("报错", 7),
                              ("测试", 6), ("渲染", 5), ("音频", 4), ("部署", 3)]],
                     "phrases": [{"phrase": "帮我看看", "count": 30}]},
        "archetype": {"id": "NIGHT_ALCHEMIST", "name": "深夜炼金术士", "subtag": "+ 凌晨四点调间距"},
        "badges": [{"id": "CACHE_BURNER", "label": "缓存省钱王", "desc": "缓存命中 88%", "unlocked": True},
                   {"id": "SUBAGENT_ARMY", "label": "赛博包工头", "desc": "1,370 个 Session 丢给后台",
                    "unlocked": True},
                   {"id": "NIGHT_SHIFT", "label": "凌晨四点在岗", "desc": "34% 的活儿在凌晨干",
                    "unlocked": True},
                   {"id": "CENTURION", "label": "真·肝帝", "desc": "连续 101 天没断", "unlocked": True}],
        "privacy": {"redactions": 3, "masked_projects": 1},
        "notes": [],
    }


def census_empty() -> dict:
    """空态 census：0 会话时其余字段给 0 / 空数组 / null。"""
    return {
        "schema": "pam.annual_report.census/1", "year": 2026, "timezone": "Asia/Shanghai",
        "language": "zh", "generated_at": "2026-01-01T00:00:00+08:00", "empty": True,
        "scan": {"agents": [], "files": 0, "sessions": 0, "bytes": 0, "elapsed_ms": 3,
                 "estimated_sessions": 0, "estimated_share": 0.0},
        "tokens": {"input": 0, "cached_input": 0, "cache_write": 0, "output": 0, "total": 0,
                   "read_ratio": 0.0, "write_ratio": 0.0, "cache_hit_ratio": 0.0},
        "cost": {"usd": 0.0, "cache_savings_usd": 0.0, "currency": "USD", "by_model": [],
                 "long_context_sessions": 0, "service_tiers": {}},
        "sessions": {"human": 0, "spawned": 0, "total": 0, "with_usage": 0, "estimated": 0},
        "agents": [], "models": [],
        "projects": {"count": 0, "top": []},
        "channels": [],
        "activity": {"days_active": 0, "first_day": None, "last_day": None, "streak_days": 0,
                     "streak_start": None, "streak_end": None, "longest_session_minutes": 0,
                     "busiest_day": None, "latest_night": None, "night_share": 0.0,
                     "heatmap": [], "hourly": [0] * 24},
        "keywords": {"top": [], "phrases": []},
        "archetype": {}, "badges": [],
        "privacy": {"redactions": 0, "masked_projects": 0}, "notes": [],
    }


# ---------------------------------------------------------------- 切片
def test_estimate_tokens_follows_contract_formula():
    text = "abc def"
    assert nar.estimate_tokens(text) == pytest.approx(len(text) / 2.2 + 2 * 1.3)


def test_slices_only_contract_sections():
    cut = nar.slices(census_sample())
    assert set(cut) == {"totals", "contrast", "share", "models", "projects", "rhythm",
                        "keywords", "archetype", "quotes", "meta"}
    assert len(cut["models"]) <= 5
    assert len(cut["projects"]["top"]) <= 5
    assert len(cut["keywords"]) <= 8
    assert len(cut["quotes"]) <= nar.QUOTE_CAP
    # 节律只送 6 个数字 + 1 个已格式化百分比；原始 night_share 浮点不再暴露给文案模型
    rhythm_numbers = {k: v for k, v in cut["rhythm"].items() if isinstance(v, (int, float))}
    assert set(rhythm_numbers) == {"days_active", "streak_days",
                                   "longest_session_minutes", "busiest_day_tokens",
                                   "busiest_day_turns", "peak_hour"}
    assert "night_share" not in cut["rhythm"]
    assert cut["rhythm"]["night_pct"] == "34.0%"
    assert cut["totals"]["tokens_human"] == human_tokens(2_450_000_000)
    assert cut["archetype"]["subtag"] == "+ 凌晨四点调间距"
    # 反差段用 v3.3 的三项比率（旧键 read_ratio/write_ratio 也要能顶上来）
    assert cut["contrast"]["input_ratio_pct"] == "99.6%"
    assert cut["contrast"]["output_ratio_pct"] == "0.4%"
    assert cut["contrast"]["cache_hit_pct"] == "88.0%"
    assert cut["contrast"]["raw_cost_usd"] == "$2,024"


def test_slices_respect_budget_and_truncate_by_priority():
    full = nar.slices(census_sample())
    assert full["meta"]["estimated_tokens"] <= nar.DEFAULT_BUDGET
    assert full["meta"]["truncated"] == []

    cut = nar.slices(census_sample(), budget=600)
    body = {k: v for k, v in cut.items() if k != "meta"}
    assert nar.estimate_tokens(json.dumps(body, ensure_ascii=False, separators=(",", ":"))) <= 600
    assert cut["meta"]["estimated_tokens"] <= 600
    assert cut["meta"]["truncated"], "超预算必须记录截断动作"
    # 原话最先被砍，总量永远留着
    assert len(cut.get("quotes", [])) <= len(full["quotes"])
    assert "totals" in cut


def test_slices_empty_census_has_no_quotes_and_zero_totals():
    cut = nar.slices(census_empty())
    assert cut["meta"]["empty"] is True
    assert "quotes" not in cut
    assert cut["totals"]["sessions_total"] == 0
    assert cut["totals"]["empty"] is True


# ---------------------------------------------------------------- 证据白名单
def test_evidence_index_lists_census_paths():
    keys = nar.evidence_index(census_sample())
    assert "tokens.total" in keys
    assert "cost.cache_savings_usd" in keys
    assert "activity.night_share" in keys
    assert "agents.count" in keys and "projects.count" in keys
    # latest_night 是 dict，登记的是它的字段而不是它自己
    assert "activity.latest_night.local_time" in keys
    # 空态里 latest_night 为 null：不登记（引用它本来就没有依据）
    empty_keys = nar.evidence_index(census_empty())
    assert "activity.latest_night" not in empty_keys


def test_evidence_index_survives_wrong_input():
    assert nar.evidence_index({}) == set()
    assert nar.evidence_index(None) == set()  # type: ignore[arg-type]


# ---------------------------------------------------------------- Prompt
def test_prompt_embeds_slices_and_evidence_keys():
    census = census_sample()
    text = nar.prompt(census, "zh", angle="diagnosis")
    cut = nar.slices(census)
    compact = json.dumps(cut["totals"], ensure_ascii=False, separators=(",", ":"))[1:-1]
    assert compact in text, "切片真的塞进去了"
    assert "activity.night_share" in text, "evidence 键目录要在"
    # v4.2 §3.1：视角线索送进提示词的是「写法描述（skin id）」，皮肤旧中文名只许出现在禁用词清单里
    assert "门诊记录口吻（diagnosis）" in text, "视角线索要写进提示词"
    assert "损友锐评（roast）" not in text
    assert "只输出一个 JSON 对象" in text
    assert "yyds" in text, "禁止清单里点名，模型才看得见"
    assert "{{" not in text, "渲染后不该有占位符"


def test_prompt_carries_v42_ban_list_to_the_model():
    """v4.2 §3.2：新增的五个禁用词必须出现在提示词的禁止清单里（含反例），模型才躲得开。"""
    text = nar.prompt(census_sample())
    for word in ("损友锐评", "离谱夸夸榜", "《人物》侧写", "年度确诊单", "会话"):
        assert word in text, f"v4.2 新增禁用词没写进提示词：{word}"
    # 「会话」的替代写法也点明了：改 Session 或改人话
    assert "Session" in text


def test_prompt_lists_no_p5_fields_to_the_model():
    text = nar.prompt(census_sample())
    assert "不归你写" in text
    assert '"p5"' not in text.split("## 输出")[1], "输出 schema 里不许把 p5 写给模型"


# ---------------------------------------------------------------- 残缺 census
def test_offline_stays_grounded_on_partial_census():
    """残缺 census（缺 cost / projects / archetype）也要自洽：只写能核对的东西，缺的整句不写。"""
    census = {"year": 2026, "empty": False,
              "tokens": {"total": 1_420_000, "read_ratio": 0.9, "write_ratio": 0.1, "cache_hit_ratio": 0.8},
              "sessions": {"human": 18, "spawned": 0, "total": 18},
              "agents": [{"id": "claude", "name": "Claude Code", "sessions": 18, "human": 18, "share": 1.0}],
              "activity": {"days_active": 6, "streak_days": 6, "night_share": 0.0,
                           "longest_session_minutes": 30, "busiest_day": None, "latest_night": None,
                           "hourly": [0] * 24, "first_day": "2026-03-02", "last_day": "2026-03-09"}}
    n = nar.build(census)
    assert "1.42M" in n["p1"]["headline"]
    assert n["p3"]["late_note"] == "全年没有留下凌晨的记录"
    assert n["p1"]["bill_note"] == "", "没有 cost 就不许写钱"
    # 标签由 badges.py 按指标算；没有花费数据时，「缓存省钱王」这种要钱才成立的标签不该出现
    assert "缓存省钱王" not in [row["label"] for row in n["labels"]]
    assert nar.self_check(n) == []
    whitelist = nar.evidence_index(census)
    for insight in n["p5"]["insights"]:
        assert set(insight["evidence"]) <= whitelist


def test_wrong_census_types_do_not_raise():
    """census 形状不对（None / 列表 / 缺块）一律按空处理，不许抛。"""
    for bad in (None, [], {"tokens": None, "agents": "x", "activity": 3}):
        out = nar.build(bad)  # type: ignore[arg-type]
        assert out["lang"] == "zh" and out["engine"] == "offline"
        assert set(out) >= {"p1", "p2", "p3", "p4", "p5"}
