# 叙事层 v4.2（N-narrative）单测：5 屏说人话 JSON、禁用词/键名 0 命中、P1 三比率与 census 一致、
# 模型写脏话被换兜底并进 dropped、angles 传入时 p5 用它、空盘诚实、零值隐藏、缓存命中不重调。
# v4.2 迁移点（CONTRACT-v4.2 §3.1 / §3.2），期望值全部按新契约重算：
#   ① p5 多了 `skin` / `card_badge` / `subtitle`；`verdict_title` 只是 `card_badge` 的兼容副本（不再是长判词），
#      `angle` / `angle_title` 同理为 `skin` / `subtitle` 的副本；
#   ② 卡 1 的 `bill_note` 只写「折合官方 API 价 ≈ $X」，无缓存原价 / 缓存少花的钱一律不上屏；
#   ③ `mini_stats` 标签改名：Token / 对话 / 折合 API 价 / 活跃天数 / 最晚凌晨（旧「实估花费」已不存在）；
#   ④ 四套皮肤的 `subtitle` 是同一句默认文案，不再要求 4 个不同标题；
#   ⑤ 用户可见文本 0「会话」，0「损友锐评 / 离谱夸夸榜 / 《人物》侧写 / 年度确诊单」，皮肤名也不上屏。
# 口径：只用一份手写 census（形状照 CONTRACT-v3.3 §1，数字照 §0 的示例量级；cost 里的 raw_cost_usd 仍留着，
#       只是不再上屏），不读真实 $HOME、不联网、不调真实模型。
from __future__ import annotations

import copy
import json
import re

import pytest

from pam.annual_report import narrative as nar
from pam.annual_report import render
from pam.annual_report.census import UNNAMED_PROJECT_LABEL
from pam.annual_report.types import human_tokens, human_usd, pct

# ---------------------------------------------------------------- 夹具
# 数字故意贴契约 v3.3 §0 的示例：114.73B Token / 11 个 Agent / 缓存省 $412,964 / 实估 $153,847。
TOKENS_TOTAL = 114_730_000_000


def census_v33() -> dict:
    """一份 v3.3 口径的非空 census：tokens 六项自洽，cost 有 raw_cost_usd，activity 有 busiest/latest_night。"""
    agents = [
        {"id": "codex", "name": "Codex", "sessions": 6_954, "human": 320, "tokens": 61_000_000_000,
         "usd": 82_000.0, "share": 0.53},
        {"id": "claude", "name": "Claude Code", "sessions": 5_120, "human": 240, "tokens": 45_000_000_000,
         "usd": 61_000.0, "share": 0.39},
        {"id": "dsh", "name": "DSH", "sessions": 812, "human": 60, "tokens": 4_000_000_000,
         "usd": 8_000.0, "share": 0.04},
    ]
    for index in range(8):  # 凑到 11 款 Agent（契约示例里就是 11 个）
        agents.append({"id": f"extra{index}", "name": f"Agent {index + 1}", "sessions": 60 + index,
                       "human": 3, "tokens": 100_000_000, "usd": 500.0, "share": 0.001})
    return {
        "schema": "pam.annual_report.census/1", "year": 2026, "timezone": "Asia/Shanghai",
        "language": "zh", "generated_at": "2026-12-16T12:00:00+08:00", "empty": False,
        "scan": {"agents": [a["id"] for a in agents], "files": 6_500, "sessions": 13_000,
                 "bytes": 900_000_000, "elapsed_ms": 14_000, "estimated_sessions": 20,
                 "estimated_share": 0.0015},
        "tokens": {"input": 3_000_000_000, "cached_input": 101_720_000_000, "cache_write": 9_700_000_000,
                   "output": 310_000_000, "total": TOKENS_TOTAL,
                   "input_ratio": 0.9973, "output_ratio": 0.0027, "cache_hit_ratio": 0.889,
                   "new_input_ratio": 0.0261},
        "cost": {"usd": 153_847.0, "cache_savings_usd": 412_964.0, "raw_cost_usd": 566_811.0,
                 "currency": "USD",
                 "by_model": [{"model": "claude-sonnet-4-6", "name": "Claude Sonnet 4.6",
                               "usd": 90_000.0, "share": 0.58, "proxied": False}],
                 "long_context_sessions": 3, "service_tiers": {"priority": 2}},
        "sessions": {"human": 620, "spawned": 12_380, "total": 13_000, "with_usage": 12_900,
                     "estimated": 20},
        "agents": agents,
        "models": [{"id": "claude-sonnet-4-6", "name": "Claude Sonnet 4.6", "sessions": 7_000,
                    "tokens": 66_000_000_000, "usd": 90_000.0, "share": 0.58},
                   {"id": "gpt-5-codex", "name": "GPT-5 Codex", "sessions": 5_000,
                    "tokens": 40_000_000_000, "usd": 55_000.0, "share": 0.35}],
        "projects": {"count": 48, "top": [{"name": "Familiar 开源发版与文档筹备", "sessions": 3_000,
                                           "tokens": 40_000_000_000}]},
        "channels": [{"id": "official_subscription", "share": 0.7, "usd": 0.0},
                     {"id": "official_api", "share": 0.3, "usd": 153_847.0}],
        "activity": {"days_active": 320, "first_day": "2026-02-03", "last_day": "2026-12-16",
                     "streak_days": 22, "streak_start": "2026-11-25", "streak_end": "2026-12-16",
                     "longest_session_minutes": 305,
                     "busiest_day": {"date": "2026-12-14", "tokens": 88_000_000_000, "turns": 410,
                                     "sessions": 1_394, "project": "Familiar 开源发版与文档筹备",
                                     "agents": ["codex"]},
                     "latest_night": {"date": "2026-12-16", "local_time": "04:25", "agent": "Codex",
                                      "agent_id": "codex", "project": "Familiar 开源发版与文档筹备",
                                      "text": "我终于敢把这一版发出去了"},
                     "night_share": 0.177, "weekend_share": 0.31,
                     "median_active_day_sessions": 12, "night_sessions": 230,
                     "subagent_ratio": 0.95, "avg_user_chars": 210.5,
                     "heatmap": [{"date": "2026-01-01", "tokens": 0, "sessions": 0}],
                     "heatmap_quantiles": [10, 20, 30, 40],
                     "hourly": [0] * 20 + [40, 60, 80, 30]},
        "keywords": {"top": [{"word": "缓存", "count": 12}, {"word": "发版", "count": 9}],
                     "phrases": [{"phrase": "先读 CLAUDE.md 再动代码", "count": 42}]},
        "archetype": {"id": "NIGHT_ALCHEMIST", "name": "深夜炼金术士", "subtag": "+ 凌晨四点调间距"},
        "badges": [{"id": "grinder", "label": "真·肝帝", "desc": "连肝 22 天不带喘", "unlocked": True},
                   {"id": "cache_saver", "label": "缓存省钱王", "desc": "省下 $412,964", "unlocked": True},
                   {"id": "big_spender", "label": "千亿烧钱大户", "desc": "全年 114.73B Token",
                    "unlocked": True},
                   {"id": "locked_one", "label": "锁着的", "desc": "未解锁", "unlocked": False}],
        "privacy": {"redactions": 2, "masked_projects": 0},
        "notes": [],
    }


def census_empty() -> dict:
    """空盘：所有量为 0、badges 空、latest_night 为 null（兜底文案在这条路上不许编任何数字）。"""
    census = census_v33()
    census.update({"empty": True, "agents": [], "models": [], "channels": [], "badges": [],
                   "archetype": {}, "keywords": {"top": [], "phrases": []},
                   "projects": {"count": 0, "top": []}})
    census["tokens"] = {"input": 0, "cached_input": 0, "cache_write": 0, "output": 0, "total": 0,
                        "input_ratio": 0.0, "output_ratio": 0.0, "cache_hit_ratio": 0.0,
                        "new_input_ratio": 0.0}
    census["cost"] = {"usd": 0.0, "cache_savings_usd": 0.0, "raw_cost_usd": 0.0, "currency": "USD",
                      "by_model": []}
    census["sessions"] = {"human": 0, "spawned": 0, "total": 0, "with_usage": 0, "estimated": 0}
    census["activity"] = {"days_active": 0, "first_day": None, "last_day": None, "streak_days": 0,
                          "longest_session_minutes": 0, "busiest_day": None, "latest_night": None,
                          "night_share": 0.0, "heatmap": [], "hourly": [0] * 24}
    return census


def _d02_theme_doc(lang: str = "zh") -> dict:
    """D-02 实测 G2 的离线主题块（art_ee81b515d815，themes.engine=offline）。"""
    if lang == "en":
        return {
            "themes": [
                {"title": "Troubleshooting back and forth", "summary": "A year of fixing errors.",
                 "share": 0.058},
                {"title": "Another round of troubleshooting", "summary": "More fixes from the logs.",
                 "share": 0.058},
            ],
            "prompts": [],
            "engine": "offline",
        }
    return {
        "themes": [
            {"title": "排障上的来回", "summary": "这一年常挂在嘴边的是「报错，看不懂。只给一行。」",
             "share": 0.058},
            {"title": "反复排障的一段", "summary": "这一年常挂在嘴边的是「日志里的报错，按类型，统计。」",
             "share": 0.058},
        ],
        "prompts": [],
        "engine": "offline",
    }


def _d02_g2_census() -> dict:
    """D-02 真实复现输入：从 G2 实测 census 摘录，只有零散记录、没有具名项目。"""
    census = census_v33()
    census.update({
        "year": 2026,
        "empty": False,
        "tokens": {
            "input": 138_287, "cached_input": 1_438_851, "cache_write": 688_844,
            "output": 17_528, "total": 2_283_510,
            "input_ratio": 0.9923, "output_ratio": 0.0077, "cache_hit_ratio": 0.635,
            "new_input_ratio": 0.0606,
        },
        "cost": {
            "usd": 3.28, "cache_savings_usd": 3.68, "raw_cost_usd": 6.96,
            "currency": "USD", "by_model": [], "long_context_sessions": 0,
            "service_tiers": {"standard": 20},
        },
        "sessions": {"human": 21, "spawned": 0, "total": 21, "with_usage": 21, "estimated": 0},
        "agents": [
            {"id": "claude", "name": "Claude Code", "sessions": 20, "tokens": 2_213_603,
             "share": 0.9694},
            {"id": "familiar", "name": "Familiar", "sessions": 1, "tokens": 69_907,
             "share": 0.0306},
        ],
        "models": [
            {"id": "claude-sonnet-4-5", "name": "Claude Sonnet 4.5", "sessions": 17,
             "tokens": 2_031_915, "share": 0.8898},
            {"id": "claude-haiku-4-5", "name": "Claude Haiku 4.5", "sessions": 3,
             "tokens": 181_688, "share": 0.0796},
        ],
        "projects": {
            "count": 0, "excluded": 1, "passersby": 0, "unnamed": 1,
            "top": [{
                "name": "Claude Code 里的日常", "sessions": 20, "tokens": 2_213_603,
                "unnamed": True, "agents": ["claude", "familiar"],
                "unnamed_label": UNNAMED_PROJECT_LABEL,
            }],
        },
        "badges": [],
        "keywords": {"top": [{"word": "别动", "count": 4}], "phrases": []},
        "activity": {
            "days_active": 21, "streak_days": 1, "first_day": "2026-01-08",
            "last_day": "2026-12-20", "night_share": 0.0, "latest_night": None,
            "busiest_day": {
                "date": "2026-04-16", "tokens": 220_317, "sessions": 1, "turns": 5,
                "project": UNNAMED_PROJECT_LABEL, "project_unnamed": True, "agents": ["claude"],
            },
            "heatmap": [], "hourly": [0] * 9 + [5, 5, 2, 0, 1, 2, 2, 4] + [0] * 7,
        },
    })
    return census


def _d02_named_census() -> dict:
    """同一主题、有 1 个具名项目的对照盘面。"""
    census = _d02_g2_census()
    census["projects"] = {
        "count": 1, "excluded": 0, "passersby": 0, "unnamed": 0,
        "top": [{"name": "Atlas Rebuild", "sessions": 20, "tokens": 2_213_603}],
    }
    busiest = census["activity"]["busiest_day"]
    busiest.pop("project_unnamed", None)
    busiest["project"] = "Atlas Rebuild"
    return census


def _texts(narrative: dict) -> dict[str, str]:
    """产出的所有「给人看」的文案（evidence 这类内部路径不算），自检与断言共用。"""
    return nar.public_texts(narrative)


# ---------------------------------------------------------------- A. 兜底 JSON 结构
def test_offline_json_has_exactly_five_screens():
    out = nar.build(census_v33())
    assert out["lang"] == "zh" and out["engine"] == "offline"
    assert out["dropped"] == []
    assert set(out) == {"lang", "engine", "billing", "p1", "p2", "p3", "p4", "p5", "labels", "dropped"}
    assert set(out["p1"]) == {"headline", "input_line", "output_line", "bill_note"}
    assert set(out["p2"]) == {"headline", "agent_note", "model_note"}
    assert set(out["p3"]) == {"headline", "busiest_note", "late_note"}
    assert set(out["p4"]) == {"headline", "labels_note"}
    # v4.2 §3.1：p5 = skin（机器字段）+ card_badge（称号）+ subtitle（副标题）+ 三个兼容副本 + insights/golden_quote/mini_stats
    assert set(out["p5"]) == {"skin", "card_badge", "subtitle", "angle", "angle_title",
                              "verdict_title", "insights", "golden_quote", "golden_quote_source",
                              "letter", "letter_preview", "letter_salutation", "letter_signoff",
                              "letter_date_label", "letter_export_default_hidden", "mini_stats"}
    # 金句来源：`user` = 他的原话，`fact` = 事实兜底（渲染层据此不给它「他的话」的位置）
    assert out["p5"]["golden_quote_source"] in ("user", "fact")
    # 兼容副本必须与主字段逐字相同：verdict_title 不再是另一句长判词
    assert out["p5"]["verdict_title"] == out["p5"]["card_badge"]
    assert out["p5"]["angle_title"] == out["p5"]["subtitle"]
    assert out["p5"]["angle"] == out["p5"]["skin"]
    assert out["p5"]["card_badge"] and out["p5"]["subtitle"]
    for slot in ("p1", "p2", "p3", "p4"):
        for value in out[slot].values():
            assert isinstance(value, str)
    assert out["p5"]["angle"] in nar.ANGLES
    assert out["p5"]["skin"] in nar.ANGLES
    for insight in out["p5"]["insights"]:
        assert set(insight) == {"text", "evidence"} and isinstance(insight["evidence"], list)
    for row in out["p5"]["mini_stats"]:
        assert set(row) == {"label", "value"}
    assert isinstance(out["labels"], list) and out["labels"]
    for row in out["labels"]:
        assert set(row) == {"id", "label", "desc", "tier", "metric"}
        assert row["label"] and not isinstance(row["metric"], bool)


def test_json_is_serialisable_without_nan():
    payload = json.dumps(nar.build(census_v33()), ensure_ascii=False, allow_nan=False)
    assert "NaN" not in payload and "null" not in payload


# ---------------------------------------------------------------- B. 禁用词 / 键名 0 命中
def test_offline_copy_has_no_banned_term_and_no_key_path():
    out = nar.build(census_v33())
    assert nar.self_check(out) == [], f"兜底文案命中禁用词/键名：{nar.self_check(out)}"
    # 黑名单本身要有牙齿：把禁用词塞进去必须能被抓到
    dirty = nar.build(census_v33())
    dirty["p1"]["headline"] = "你把 114.73B token 交给了 11 个 AI 分身"
    assert nar.self_check(dirty) == [("p1.headline", "AI 分身")]
    dirty["p2"]["agent_note"] = "cost.cache_savings_usd 是省下的钱"
    assert nar.banned_hits(dirty["p2"]["agent_note"]) == ["cost.cache_savings_usd"]


def test_banned_scan_ignores_sentence_final_sessions_word():
    # 英文句末的 "sessions." 后面跟空格是正常句子，不算键名
    assert nar.banned_hits("You opened 620 sessions. Then you stopped.") == []
    assert nar.banned_hits("sessions.total 是总数") == ["sessions.total"]


def test_banned_scan_does_not_turn_session_into_a_global_ban():
    assert nar.banned_hits("20 个 Session") == []
    assert nar.banned_hits("Session 总数 20") == []
    assert nar.banned_hits("You opened 620 Sessions.", "en") == []
    assert nar.banned_hits("sessions.total 是总数") == ["sessions.total"]


def test_chinese_llm_copy_with_field_language_and_valid_numbers_is_kept():
    clean = nar.build(census_v33())
    payload = copy.deepcopy({k: v for k, v in clean.items() if k.startswith("p")})
    # W25 起 Session 数量必须绑定 sessions.total；旧句拿 scan.estimated_sessions=20
    # 冒充全年 Session 数，属于跨字段换数，已按新事实契约改为同一个真实总数。
    payload["p1"]["headline"] = "13,000 个对话，13,000 个 Session 都在本机"
    call, _calls = _llm_stub(payload)
    out = nar.build(census_v33(), call=call)
    assert "p1.headline" not in out["dropped"]
    assert out["p1"]["headline"] == payload["p1"]["headline"]


# ---------------------------------------------------------------- C. P1 三个比率与 census 一致
def test_p1_three_ratios_match_census():
    census = census_v33()
    out = nar.build(census)
    p1 = out["p1"]
    assert pct(census["tokens"]["input_ratio"]) == "99.7%"
    assert pct(census["tokens"]["cache_hit_ratio"]) == "88.9%"
    assert pct(census["tokens"]["output_ratio"]) == "0.3%"
    assert "99.7%" in p1["input_line"] and "88.9%" in p1["input_line"]
    assert "0.3%" in p1["output_line"]
    # v4.2 §3.2：账单第三句只报「折合官方 API 价」（human_usd(153_847.0) == "$153,847"）。
    # 无缓存原价 ($566,811) 与缓存少花的钱 ($412,964) 一律不上屏：省下的钱留在 census 里核算。
    assert p1["bill_note"] == f"折合官方 API 价 {human_usd(census['cost']['usd'])}"
    assert human_usd(census["cost"]["usd"]) in p1["bill_note"]
    assert human_usd(census["cost"]["raw_cost_usd"]) not in p1["bill_note"]
    assert human_usd(census["cost"]["cache_savings_usd"]) not in p1["bill_note"]
    assert nar._P1_SAVINGS_RE.search(p1["bill_note"]) is None, "卡 1 不许出现省钱/原价口径"
    assert human_tokens(census["tokens"]["total"]) in p1["headline"]
    # 契约 §0 的示例句：主标题就说人话，不用「分身」那套
    assert p1["headline"] == "2026，你在 11 个 AI Agent 上一共烧了 114.73B Token"


def test_p2_p3_use_census_numbers():
    census = census_v33()
    out = nar.build(census)
    assert "Codex" in out["p2"]["headline"] and "Claude Code" in out["p2"]["headline"]
    assert "6,954" in out["p2"]["agent_note"] and "5,120" in out["p2"]["agent_note"]
    assert "Claude Sonnet 4.6" in out["p2"]["model_note"]
    assert out["p3"]["headline"] == "2 月到 12 月几乎没停过"
    assert "04:25" in out["p3"]["late_note"]
    assert human_tokens(census["activity"]["busiest_day"]["tokens"]) in out["p3"]["busiest_note"]
    assert "48" in out["p4"]["headline"]


def test_labels_follow_badges_and_are_scannable():
    """标签卡是 P4 的数据源：来自 badges.labels，且标签名 + 说明都进得了自检表（渲染端会画）。"""
    out = nar.build(census_v33())
    assert [row["label"] for row in out["labels"]], "非空盘应当有标签卡"
    texts = {k: v for k, v in nar.public_texts(out).items() if k.startswith("labels[")}
    assert texts, "标签文案要能被 self_check 扫到"
    assert nar.self_check(out) == []
    # 脏标签（混进禁用词）会被整条丢掉并记 dropped
    dirty = copy.deepcopy(out)
    dirty["labels"] = [{"id": "x", "label": "AI 分身收集者", "desc": "", "tier": "", "metric": None}]
    checked = nar.scrub(dirty, census_v33(), anchor_numbers=False)
    assert "labels[0]" in checked["dropped"]
    assert "AI 分身收集者" not in json.dumps(checked["narrative"]["labels"], ensure_ascii=False)


def test_mini_stats_come_from_census():
    census = census_v33()
    out = nar.build(census)
    stats = {row["label"]: row["value"] for row in out["p5"]["mini_stats"]}
    # v4.2 标签改名后的完整清单（旧「实估花费」不存在了）；顺序即渲染顺序
    assert [row["label"] for row in out["p5"]["mini_stats"]] == [
        "Token", "对话", "折合 API 价", "活跃天数", "最晚凌晨"]
    assert "实估花费" not in stats
    assert len(out["p5"]["mini_stats"]) <= nar.MINI_STAT_CAP
    # 每个值都能在 census 里原样找到：Token=114.73B / 对话=13,000 / API 价=$153,847 / 320 天 / 04:25
    assert stats["Token"] == human_tokens(census["tokens"]["total"]) == "114.73B"
    assert stats["对话"] == "13,000"
    assert stats["对话"] == f"{census['sessions']['total']:,}"
    assert stats["折合 API 价"] == human_usd(census["cost"]["usd"]) == "$153,847"
    assert stats["活跃天数"] == f"{census['activity']['days_active']} 天"
    assert stats["最晚凌晨"] == census["activity"]["latest_night"]["local_time"] == "04:25"
    # 底条不许把卡 1 撤掉的省钱口径又带回来
    assert human_usd(census["cost"]["cache_savings_usd"]) not in stats.values()


# ---------------------------------------------------------------- D. call 返回违法文案 → 换兜底 + dropped
def _llm_stub(payload: dict):
    """假模型：无论提示词是什么都回同一份 JSON（不联网、不解析提示词）。"""
    calls: list[str] = []

    def call(prompt: str) -> str:
        calls.append(prompt)
        return json.dumps(payload, ensure_ascii=False)

    return call, calls


def test_dirty_llm_copy_is_replaced_and_recorded():
    clean = nar.build(census_v33())
    payload = {
        "lang": "zh",
        "p1": {"headline": "你把 114.73B token 交给了 11 个 AI 分身",        # 禁用词
               "input_line": "99.7% 都在读上下文，其中 88.9% 命中缓存",       # 合法
               "output_line": "真正写出来的只有 0.3%",
               "bill_note": "无缓存原价约 $566,811，缓存替你省下 $412,964，折合实估 $153,847"},
        "p2": {"headline": "今年最常用的是 Codex 与 Claude Code",
               "agent_note": "Codex 跑了 9,999 个对话",                  # 编造数字
               "model_note": "见 tokens.cache_hit_ratio"},                   # 键名
        "p3": {"headline": "2 月到 12 月几乎没停过",
               "busiest_note": "最狠的一天是 12 月 14 日",
               "late_note": "最晚的一条记录是 04:25"},
        "p4": {"headline": "今年在折腾 48 个项目", "labels_note": ""},
    }
    call, calls = _llm_stub(payload)
    out = nar.build(census_v33(), call=call)
    assert out["engine"] == "llm"
    assert any("唯一事实源" in prompt for prompt in calls), "叙事提示词没送到模型"
    assert "p1.headline" in out["dropped"] and "p2.agent_note" in out["dropped"]
    assert "p2.model_note" in out["dropped"]
    # 被换掉的槽位等于兜底句；合法的那几句原样留下
    assert out["p1"]["headline"] == clean["p1"]["headline"]
    assert out["p2"]["agent_note"] == clean["p2"]["agent_note"]
    assert out["p2"]["model_note"] == clean["p2"]["model_note"]
    assert out["p1"]["input_line"] == payload["p1"]["input_line"]
    assert out["p3"]["busiest_note"] == payload["p3"]["busiest_note"]
    assert nar.self_check(out) == []


def test_broken_llm_json_falls_back_to_offline():
    out = nar.build(census_v33(), call=lambda _p: "抱歉，我不能……")
    assert out["engine"] == "offline"
    assert out["p1"]["headline"] == nar.build(census_v33())["p1"]["headline"]


def test_fenced_llm_json_is_accepted():
    payload = {"p1": {"headline": "2026，你在 11 个 AI Agent 上一共烧了 114.73B Token"}}
    call, _calls = _llm_stub(payload)
    out = nar.build(census_v33(), call=lambda p: "```json\n" + call(p) + "\n```")
    assert out["engine"] == "llm" and out["p1"]["headline"] == payload["p1"]["headline"]
    assert out["p1"]["input_line"] == nar.build(census_v33())["p1"]["input_line"]


def test_llm_p5_is_not_taken_from_model():
    """P5 归 angles：模型就算写了 p5 也不采纳。"""
    fallback = nar.build(census_v33())
    payload = copy.deepcopy({k: v for k, v in fallback.items() if k.startswith("p")})
    payload["p5"] = {"angle": "roast", "angle_title": "模型自己写的标题",
                     "verdict_title": "", "insights": [], "golden_quote": ""}
    call, _calls = _llm_stub(payload)
    out = nar.build(census_v33(), call=call)
    assert out["p5"]["angle_title"] != "模型自己写的标题"


# ---------------------------------------------------------------- E. angles 传入时 p5 用它
def test_given_angles_result_is_used_for_p5():
    """v4.2 §3.1：angles 传 dict 时，skin / card_badge / subtitle 三个新字段原样落到 p5。

    旧用例传的是 v1 形状（angle + 长判词 verdict_title + 皮肤旧名 angle_title="损友锐评"）；
    新契约里称号与副标题分开，且皮肤旧名是禁用词，所以夹具整体换成 v4.2 形状。
    """
    census = census_v33()
    built = {"skin": "roast",
             "card_badge": "开了 13,000 场的人",
             "subtitle": "你的 2026 AI 年度侧写",
             "insights": [{"text": "88.9% 的输入命中缓存", "evidence": ["tokens.cache_hit_ratio"]},
                          {"text": "17.7% 的对话落在半夜", "evidence": ["activity.night_share"]}],
             "golden_quote": "我终于敢把这一版发出去了"}
    out = nar.build(census, angle=built)
    p5 = out["p5"]
    assert p5["skin"] == "roast"
    assert p5["card_badge"] == built["card_badge"]
    assert p5["subtitle"] == built["subtitle"]
    # 兼容副本逐字相同（§3.1），不是另写一句判词
    assert p5["angle"] == p5["skin"] == "roast"
    assert p5["verdict_title"] == p5["card_badge"]
    assert p5["angle_title"] == p5["subtitle"]
    assert [i["text"] for i in p5["insights"]] == [i["text"] for i in built["insights"]]
    assert p5["insights"][0]["evidence"] == ["tokens.cache_hit_ratio"]
    # evidence 只许引用 census 里真实存在的路径
    allowed = nar.evidence_index(census)
    for insight in p5["insights"]:
        assert set(insight["evidence"]) <= allowed, f"evidence 不在白名单：{insight['evidence']}"
    assert p5["golden_quote"] == built["golden_quote"]
    assert p5["mini_stats"], "angles 结果不带 mini_stats，本模块要补上"
    assert not [slot for slot in out["dropped"] if slot.startswith("p5.")], \
        f"干净的 angles 结果不该被换成兜底：{out['dropped']}"


def test_p5_subtitle_is_the_same_default_across_four_skins():
    """v4.2 §3.1：四套皮肤共用一句副标题（你的 2026 AI 年度侧写），皮肤名与旧叫法一个都不上屏。"""
    census = census_v33()
    subtitles: dict[str, str] = {}
    for skin in nar.ANGLES:
        p5 = nar.build(census, angle=skin)["p5"]
        assert p5["skin"] == skin
        assert p5["subtitle"] == "你的 2026 AI 年度侧写"
        assert p5["angle_title"] == p5["subtitle"]
        subtitles[skin] = p5["subtitle"]
        # 称号是「这个人专属」的 6–12 字：既不是皮肤名，也不含皮肤旧叫法 / 侧写体口号
        badge = p5["card_badge"]
        assert badge == p5["verdict_title"] and 6 <= len(badge) <= 12
        assert badge not in nar.ANGLES and badge != p5["subtitle"]
        for word in ("损友", "确诊", "侧写", "夸夸", "diagnosis", "roast", "hype", "magazine"):
            assert word not in badge, f"称号里出现 {word}：{badge}"
    assert len(set(subtitles.values())) == 1, "四套皮肤的副标题是同一句默认文案"


def test_p5_angle_string_keeps_angle_id_when_angles_module_missing():
    out = nar.build(census_v33(), angle="diagnosis")
    assert out["p5"]["angle"] == "diagnosis"
    assert isinstance(out["p5"]["insights"], list)


def test_p5_fallback_evidence_paths_exist_in_census():
    """最小兜底（angles 未落地时的那条路）：evidence 必须是 census 里真实存在的路径。"""
    census = census_v33()
    facts = nar._facts(census, "zh")
    p5 = nar._p5_fallback(census, "magazine", "zh", facts)
    allowed = nar.evidence_index(census)
    assert p5["insights"], "非空盘至少要有一句能核对的话"
    for insight in p5["insights"]:
        assert insight["evidence"], "每句都要带依据"
        for key in insight["evidence"]:
            assert key in allowed, f"evidence 不在白名单：{key}"
    # v4.2 §3.1：兜底层拿不到用户原话池 → 金句必须留空（不许编一句），这里从「长度 15–30」改判「必须为空」
    assert p5["golden_quote"] == ""
    # 兜底的称号 / 副标题也要是 v4.2 形状：skin 是机器字段，card_badge 与它分开、不带皮肤名
    assert p5["skin"] == "magazine" and p5["angle"] == "magazine"
    assert p5["card_badge"] == "2026 年度记录" == p5["verdict_title"]
    assert p5["subtitle"] == "你的 2026 AI 年度侧写" == p5["angle_title"]
    assert p5["card_badge"] not in nar.ANGLES
    # 兜底不给底条数字：mini_stats 由 _build_p5 补，_p5_fallback 自己一律给空
    assert p5["mini_stats"] == []


def test_user_visible_copy_has_zero_v42_banned_terms():
    """v4.2 §3.2：用户可见文本 0「会话」+ 0 四个旧口号，皮肤名（含中文释义）一个都不上屏。"""
    for label, census in (("非空", census_v33()), ("空盘", census_empty())):
        out = nar.build(census)
        texts = nar.public_texts(out)
        joined = "\n".join(texts.values())
        for word in ("会话", "损友锐评", "离谱夸夸榜", "《人物》侧写", "年度确诊单"):
            assert word not in joined, f"{label}盘把 {word} 写上屏了：{texts}"
        for skin in nar.ANGLES:
            assert skin not in joined, f"{label}盘把皮肤名 {skin} 写上屏了"
        # 统计单位统一叫「对话」：中文正文不只没有「会话」，也不再混英文 Session
        if not census.get("empty"):
            assert "对话" in joined
            assert "Session" not in joined
            assert any(row["label"] == "对话" for row in out["p5"]["mini_stats"])
        assert nar.self_check(out) == []


# ---------------------------------------------------------------- F. 空盘 / 零值 / 缓存 / 提示词
def test_empty_census_copy_is_honest():
    out = nar.build(census_empty())
    texts = _texts(out)
    assert out["p5"]["mini_stats"] == [], "空盘没有可上底条的数字"
    assert out["labels"] == [], "空盘不贴标签"
    assert out["p1"]["input_line"] == "" and out["p1"]["output_line"] == ""
    assert out["p1"]["bill_note"] == "" and out["p2"]["agent_note"] == ""
    assert out["p4"]["labels_note"] == "", "一年没有记录时不许贴标签"
    assert out["p1"]["headline"] and out["p2"]["headline"] and out["p3"]["headline"]
    for slot_id, text in texts.items():
        assert "%" not in text, f"{slot_id} 出现了百分比：{text}"
        assert "$" not in text, f"{slot_id} 出现了金额：{text}"
    assert nar.self_check(out) == []


def test_zero_values_are_hidden_not_printed_as_zero():
    census = census_v33()
    census["cost"]["cache_savings_usd"] = 0.0
    census["activity"]["night_share"] = 0.0
    # 比例由四项整数重算：缓存命中为 0 要真的把 cached_input 归零并保持四项守恒。
    census["tokens"].update({"cached_input": 0, "cache_hit_ratio": 0.0,
                             "total": 3_000_000_000 + 9_700_000_000 + 310_000_000})
    census["badges"] = []
    out = nar.build(census)
    assert "$0" not in out["p1"]["bill_note"] and "省下" not in out["p1"]["bill_note"]
    assert "0.0%" not in out["p1"]["input_line"] and "命中缓存" not in out["p1"]["input_line"]
    assert out["p3"]["late_note"] == "最晚的一条记录是 04:25，人还在 Familiar 开源发版与文档筹备"
    # 标签由 badges.py 按指标算：省下 0 就不该出现「缓存省钱王」这类要钱才成立的标签
    assert "缓存省钱王" not in [row["label"] for row in out["labels"]]
    assert out["p4"]["labels_note"] == "", "标签卡已经上屏，同一屏不再重念一遍"


def test_cache_hit_skips_second_model_call():
    cache: dict = {}
    calls: list[str] = []

    def call(prompt: str) -> str:
        calls.append(prompt)
        return json.dumps({"p1": {"headline": "2026，你在 11 个 AI Agent 上一共烧了 114.73B Token"}},
                          ensure_ascii=False)

    first = nar.build(census_v33(), call=call, cache=cache)
    after_first = len(calls)
    assert after_first >= 1, "第一次该真的调模型"
    second = nar.build(census_v33(), call=call, cache=cache)
    assert len(calls) == after_first, "同视角同语言第二次应当命中缓存，不再调模型"
    assert first == second and cache
    # 换视角是另一个键，必须重新生成
    nar.build(census_v33(), call=call, cache=cache, angle="roast")
    assert len(calls) > after_first


def test_prompt_covers_five_screens_and_says_p5_is_not_mine():
    text = nar.prompt(census_v33())
    assert "{{" not in text, "提示词里有没被渲染的占位符"
    for key in ("p1", "p2", "p3", "p4", "p5"):
        assert key in text
    assert "angles.py" in text and "不归你写" in text
    assert "114.73B" in text, "提示词里要能看到切片里的事实"
    assert "禁用词" in text and "AI 分身" in text, "禁用词表要写进提示词（含反例）"


def test_prompt_carries_angle_and_theme_hints():
    """v4.2 §3.1：视角线索 = 「口吻描述（skin id）」，皮肤旧中文名不许再当提示词线索。"""
    text = nar.prompt(census_v33(), angle="roast",
                      themes={"themes": [{"title": "Familiar 发版与开源"}]},
                      semantic={"projects": [{"name": "Familiar 开源发版与文档筹备"}]})
    assert "老朋友口吻（roast）" in text
    assert "损友锐评（roast）" not in text, "皮肤旧名不再是视角线索（它只在禁用词清单里出现）"
    assert "Familiar 发版与开源" in text
    assert "Familiar 开源发版与文档筹备" in text


def test_d02_prompt_requires_complete_p4_sentence_in_zh_and_en():
    """D-02 根因：主题线索只是措辞方向，第四屏必须显式要求改写成完整短句。"""
    zh = nar.prompt(_d02_g2_census(), "zh", angle="magazine",
                    semantic={"projects": []}, themes=_d02_theme_doc("zh"))
    assert "主题 排障上的来回、反复排障的一段" in zh
    assert "不是可直接上屏的 headline 文案" in zh
    assert "这些零散记录主要围绕排障展开" in zh
    assert "这一年留下的零散记录，主要在排障上的来回" in zh
    assert "语法完整、自然、可独立成立的短句" in zh
    assert "不能直接照搬 `themes_hint` 里的主题短语" in zh
    assert "不能把中英文词生硬拼成残句" in zh
    assert "不能虚构项目" in zh
    assert "{{" not in zh

    en = nar.prompt(_d02_g2_census(), "en", angle="magazine",
                    semantic={"projects": []}, themes=_d02_theme_doc("en"))
    assert "Troubleshooting back and forth" in en
    assert "grammatically complete, natural, standalone sentence" in en
    assert "Never paste a raw theme title" in en
    assert "splice Chinese and English fragments" in en
    assert "invent projects or project counts" in en
    assert "Keep real project names, tool brands and model names verbatim" in en
    assert "{{" not in en


def test_d02_real_g2_unnamed_theme_rewrite_survives_build():
    """真实复现输入：零散记录主题「排障上的来回」改写成完整短句后，build 原样保留。"""
    census = _d02_g2_census()
    themes = _d02_theme_doc()
    rewritten = "这些零散记录主要围绕排障展开"
    calls: list[str] = []

    def call(prompt_text: str) -> str:
        calls.append(prompt_text)
        return json.dumps({"p4": {"headline": rewritten}}, ensure_ascii=False)

    out = nar.build(census, call=call, angle="magazine", semantic={"projects": []},
                    themes=themes, lang="zh")
    assert calls and "排障上的来回" in calls[0]
    assert '"unnamed":true' in calls[0] and "唯一事实源" in calls[0]
    assert "语法完整、自然、可独立成立的短句" in calls[0]
    assert out["p4"]["headline"] == rewritten
    assert "p4.headline" not in out["dropped"]
    assert "项目" not in out["p4"]["headline"]


@pytest.mark.parametrize("raw", [
    "排障上的来回",
    "这一年留下的零散记录，主要在排障上的来回",
    "这一年留下的零散记录，主要在排障上的来回。",
])
def test_d02_real_g2_raw_theme_copy_falls_back_to_offline(raw: str):
    """最小兜底：零散记录盘面整句照搬主题名或命中已知残句，交回既有离线兜底句。"""
    out = nar.build(
        _d02_g2_census(), call=lambda _prompt: json.dumps({"p4": {"headline": raw}},
                                                         ensure_ascii=False),
        angle="magazine", semantic={"projects": []}, themes=_d02_theme_doc(), lang="zh",
    )
    assert "p4.headline" in out["dropped"]
    assert out["p4"]["headline"] == "今年在折腾什么"


def test_d02_short_topic_word_in_rewritten_sentence_is_not_blocked():
    """兜底比对本次主题标题，不设主题词黑名单；短主题词仍可自然写入完整句。"""
    themes = {"themes": [{"title": "排障", "summary": "围绕报错排查展开的一年。", "share": 1.0}]}
    rewritten = "这些零散记录主要围绕排障展开"
    out = nar.build(
        _d02_g2_census(),
        call=lambda _prompt: json.dumps({"p4": {"headline": rewritten}}, ensure_ascii=False),
        angle="magazine", semantic={"projects": []}, themes=themes, lang="zh",
    )
    assert out["p4"]["headline"] == rewritten
    assert "p4.headline" not in out["dropped"]


def test_d02_english_raw_theme_copy_falls_back_to_offline():
    census = _d02_g2_census()
    census["language"] = "en"
    raw = "Troubleshooting back and forth."
    out = nar.build(
        census, call=lambda _prompt: json.dumps({"p4": {"headline": raw}}, ensure_ascii=False),
        angle="magazine", semantic={"projects": []}, themes=_d02_theme_doc("en"), lang="en",
    )
    assert "p4.headline" in out["dropped"]
    assert out["p4"]["headline"] == "What you were building this year"


@pytest.mark.parametrize(("lang", "title", "rewritten"), [
    ("zh", "数据库性能优化", "你把大部分时间花在数据库性能优化上。"),
    ("en", "API error handling", "You improved API error handling this year."),
])
def test_d02_long_theme_title_in_natural_complete_sentence_is_preserved(
        lang: str, title: str, rewritten: str):
    """复审反例：长主题名自然写入语法完整句时不得被子串匹配误丢。"""
    census = _d02_g2_census()
    census["language"] = lang
    themes = {"themes": [{"title": title, "summary": "", "share": 1.0}], "engine": "offline"}
    out = nar.build(
        census, call=lambda _prompt: json.dumps({"p4": {"headline": rewritten}},
                                                ensure_ascii=False),
        angle="magazine", semantic={"projects": []}, themes=themes, lang=lang,
    )
    assert out["p4"]["headline"] == rewritten
    assert "p4.headline" not in out["dropped"]


def test_d02_named_project_theme_rewrite_keeps_real_project_without_inventing():
    """有具名项目时同一主题仍可成句，只提真实项目，不泄漏零散聚合名、不编造项目。"""
    rewritten = "今年做了 1 个项目，主要在 Atlas Rebuild 里反复排障"
    out = nar.build(
        _d02_named_census(),
        call=lambda _prompt: json.dumps({"p4": {"headline": rewritten}}, ensure_ascii=False),
        angle="magazine", semantic={"projects": [{"name": "Atlas Rebuild"}]},
        themes=_d02_theme_doc(), lang="zh",
    )
    assert out["p4"]["headline"] == rewritten
    assert "p4.headline" not in out["dropped"]
    assert "Atlas Rebuild" in out["p4"]["headline"]
    assert "Claude Code 里的日常" not in out["p4"]["headline"]


def test_quote_source_survives_the_scrub_pass() -> None:
    """`golden_quote_source` 不许在自检那一步被盖成 `user`（那会让事实句重新占「他的话」的位置）。

    实测过的坑：`scrub` 里把整个 p5 dict 当成「来源」传进归一函数，`str(dict)` 永远认不出 `fact`，
    于是模型路 / 兜底路都把 fact 洗成 user —— 渲染层照旧把事实句当他的话。
    """
    census = _mini_census()
    fact = {"skin": "hot", "card_badge": "稳稳天天肝", "subtitle": "你的 2026 AI 年度侧写",
            "golden_quote": "最晚的一条记录停在 04:35。", "golden_quote_source": "fact",
            "verdict_title": "稳稳天天肝",
            "insights": [{"text": "战果：全年折合 $17,472。", "evidence": ["cost.usd"]}]}
    user = dict(fact, golden_quote="我学会了先读接口文档", golden_quote_source="user")

    def fake(_prompt, **_kw):
        return '{"p1":{},"p2":{},"p3":{},"p4":{},"p5":{}}'

    for doc, want in ((fact, "fact"), (user, "user")):
        for call in (None, fake):  # 兜底路 / 模型路都要一致
            out = nar.build(census, angle=doc, semantic={}, themes={}, call=call, lang="zh")
            assert out["p5"]["golden_quote_source"] == want, (want, out["p5"]["golden_quote_source"])


def _mini_census() -> dict:
    """一份够用的 census（五个屏都要有数字可写，但不需要真实盘面）。"""
    return {
        "year": 2026, "lang": "zh", "empty": False, "timezone": "Asia/Shanghai",
        "tokens": {"total": 11_127_343_294, "input": 10, "cached_input": 9_000_000_000, "cache_write": 10,
                   "output": 10, "cache_hit_ratio": 0.9},
        "sessions": {"total": 437, "human": 400, "spawned": 37},
        "cost": {"usd": 17472.0, "cache_savings_usd": 1000.0, "raw_cost_usd": 18472.0},
        "activity": {"days_active": 69, "streak_days": 10,
                     "latest_night": {"local_time": "04:35", "text": "x", "date": "2026-12-01"},
                     "busiest_day": {"date": "2026-12-02", "sessions": 4, "project": "p"},
                     "night_share": 0.1, "subagent_ratio": 0.08},
        "agents": [{"id": "claude", "name": "Claude Code", "tokens": 10, "sessions": 3, "brand_id": "claude_code"}],
        "models": [{"id": "claude-sonnet-4-6", "name": "Claude Sonnet 4.6", "tokens": 10, "usd": 1.0, "brand_id": "anthropic"}],
        "projects": {"count": 2, "top": []}, "prompt_pool": ["随便一句原话在这里"],
        "badges": [], "keywords": {"top": [], "phrases": []},
    }


# ---------------------------------------------------------------- D-05：Token 份额不能写成对话占比
def _d05_census(lang: str = "zh") -> dict:
    """台账 D-05 上表数据：Token 份额 89.0% / 96.9% / 3.1%，对话份额 17/21、20/21、1/21。"""
    census = _d02_g2_census()
    census["language"] = lang
    census["tokens"].update({"total": 2_283_769})
    census["sessions"] = {"human": 21, "spawned": 0, "total": 21, "with_usage": 21, "estimated": 0}
    census["agents"] = [
        {"id": "claude", "name": "Claude Code", "sessions": 20, "tokens": 2_213_603, "share": 0.9694},
        {"id": "familiar", "name": "Familiar", "sessions": 1, "tokens": 70_166, "share": 0.0307},
    ]
    census["models"] = [
        {"id": "claude-sonnet-4-5", "name": "Claude Sonnet 4.5", "sessions": 17,
         "tokens": 2_031_915, "share": 0.8897},
        {"id": "claude-haiku-4-5", "name": "Claude Haiku 4.5", "sessions": 3,
         "tokens": 181_688, "share": 0.0796},
    ]
    return census


def _d05_partial_census(lang: str = "zh") -> dict:
    """部分账单：总量不可用，但对话次数和模型/Agent 会话数仍完整。"""
    census = _d05_census(lang)
    dims = {}
    for dim in ("input", "cached_input", "cache_write", "output"):
        value = int(census["tokens"][dim])
        dims[dim] = {
            "value": value, "known_sum": value, "reported": True, "available": True,
            "derived": False, "status": "reported", "records": 21, "reported_records": 21,
            "derived_records": 0,
        }
    dims["cache_write"].update({
        "value": None, "reported": False, "available": False, "status": "missing",
        "reported_records": 0,
    })
    dims["total"] = {
        "value": None, "known_sum": 2_283_769, "reported": False, "available": False,
        "derived": False, "status": "partial", "records": 21,
        "reported_records": 0, "derived_records": 0,
    }
    census["tokens"].update({
        "available": False, "reported": False, "status": "partial", "dimensions": dims,
        "input_ratio": None, "output_ratio": None, "cache_hit_ratio": None,
        "new_input_ratio": None,
    })
    return census


def _d05_injected(text: str, *, field: str = "model_note", lang: str = "zh",
                  census: dict | None = None) -> dict:
    data = census if census is not None else _d05_census(lang)
    payload = {"lang": lang, "p2": {field: text}}
    return nar.build(
        data, lang=lang,
        call=lambda _prompt: json.dumps(payload, ensure_ascii=False),
    )


def test_d05_slices_mark_share_denominators_without_changing_rankings():
    sections = nar.slices(_d05_census())
    agents = sections["share"]["by_agent"]
    models = sections["models"]
    assert [(row["name"], row["share_pct"], row["sessions"]) for row in agents] == [
        ("Claude Code", "96.9%", 20), ("Familiar", "3.1%", 1)]
    assert [(row["name"], row["share_pct"], row["sessions"]) for row in models] == [
        ("Claude Sonnet 4.5", "89.0%", 17), ("Claude Haiku 4.5", "8.0%", 3)]
    assert {row["share_denominator"] for row in agents} == {"tokens.total"}
    assert {row["share_denominator"] for row in models} == {"tokens.total"}

    zero_tokens = _d05_census()
    zero_tokens["tokens"]["total"] = 0
    fallback_agents = nar.slices(zero_tokens)["share"]["by_agent"]
    assert {row["share_denominator"] for row in fallback_agents} == {"sessions.total"}


@pytest.mark.parametrize(("lang", "text"), [
    ("zh", "主力是 Claude Sonnet 4.5，占了 89.0% 的对话"),
    ("zh", "占了 89.0% 的对话，主力是 Claude Sonnet 4.5"),
    ("zh", "Claude Haiku 4.5 占了 8.0% 的对话"),
    ("zh", "主力模型占了 89.0% 的对话"),
    ("zh", "Claude Sonnet 4.5 的对话占比为 89.0%。"),
    ("en", "Claude Sonnet 4.5 accounted for 89.0% of sessions"),
    ("en", "89.0% of sessions were handled by Claude Sonnet 4.5"),
    ("en", "Claude Haiku 4.5 accounted for 8.0% of sessions"),
    ("en", "The leading model accounted for 89.0% of sessions"),
    ("en", "Of all sessions, Claude Sonnet 4.5 handled 89.0%."),
])
def test_d05_wrong_token_share_as_dialogue_share_falls_back_to_model_counts(lang: str, text: str):
    census = _d05_census(lang)
    fallback = nar.build(census, lang=lang)
    out = _d05_injected(text, lang=lang)
    assert "p2.model_note" in out["dropped"]
    assert out["p2"]["model_note"] == fallback["p2"]["model_note"]
    assert "%" not in out["p2"]["model_note"]
    expected = ("Claude Sonnet 4.5 用于 21 个对话中的 17 个" if lang == "zh"
                else "Of 21 sessions, Claude Sonnet 4.5 appeared in 17 and Claude Haiku 4.5 in 3.")
    assert expected in out["p2"]["model_note"]


@pytest.mark.parametrize(("lang", "text"), [
    ("zh", "Claude Code 占了 96.9% 的对话，Familiar 占了 3.1% 的对话"),
    ("zh", "Claude Code 占了 95.2% 的对话，Familiar 占了 3.1% 的对话"),
    ("zh", "Claude Code 的对话占比为 96.9%。"),
    ("en", "Claude Code accounted for 96.9% of sessions and Familiar for 3.1% of sessions"),
    ("en", "Claude Code accounted for 95.2% of sessions and Familiar for 3.1% of sessions"),
    ("en", "Of all sessions, Claude Code handled 96.9%."),
])
def test_d05_two_agents_in_one_sentence_bind_each_session_share(lang: str, text: str):
    census = _d05_census(lang)
    fallback = nar.build(census, lang=lang)
    out = _d05_injected(text, field="agent_note", lang=lang)
    assert "p2.agent_note" in out["dropped"]
    assert out["p2"]["agent_note"] == fallback["p2"]["agent_note"]
    assert "%" not in out["p2"]["agent_note"]
    assert "20" in out["p2"]["agent_note"] and "1" in out["p2"]["agent_note"]


@pytest.mark.parametrize(("lang", "text", "expected"), [
    ("zh", "Claude Sonnet 4.5 占了 81.0% 的对话",
     "Claude Sonnet 4.5 用于 17 个对话，Claude Haiku 4.5 用于 3 个对话"),
    ("en", "Claude Sonnet 4.5 accounted for 81.0% of sessions",
     "Claude Sonnet 4.5 was used in 17 sessions, and Claude Haiku 4.5 was used in 3 sessions"),
])
def test_d05_zero_session_denominator_rejects_percentage_but_keeps_count_fallback(
        lang: str, text: str, expected: str):
    census = _d05_census(lang)
    census["sessions"]["total"] = 0
    out = _d05_injected(text, lang=lang, census=census)
    assert "p2.model_note" in out["dropped"]
    assert out["p2"]["model_note"] == expected
    assert "%" not in out["p2"]["model_note"] and "21" not in out["p2"]["model_note"]


@pytest.mark.parametrize(("lang", "field", "text"), [
    ("zh", "model_note", "Claude Sonnet 4.5 用于 21 个对话中的 17 个"),
    ("en", "model_note", "Claude Sonnet 4.5 was used in 17 of 21 sessions"),
    ("zh", "model_note", "主力是 Claude Sonnet 4.5，占了 81.0% 的对话"),
    ("zh", "model_note", "占了 81.0% 的对话，主力是 Claude Sonnet 4.5"),
    ("zh", "model_note", "Claude Sonnet 4.5 的对话占比为 81.0%。"),
    ("en", "model_note", "Claude Sonnet 4.5 accounted for 81.0% of sessions"),
    ("en", "model_note", "81.0% of conversations were handled by Claude Sonnet 4.5"),
    ("en", "model_note", "Of all sessions, Claude Sonnet 4.5 handled 81.0%."),
    ("zh", "agent_note", "Claude Code 用于 21 个对话中的 20 个，Familiar 用于 21 个对话中的 1 个"),
    ("en", "agent_note", "Claude Code was used in 20 of 21 sessions, and Familiar was used in 1 of 21 sessions"),
    ("zh", "agent_note", "Claude Code 占了 95.2% 的对话，Familiar 占了 4.8% 的对话"),
    ("zh", "agent_note", "Claude Code 的对话占比为 95.2%。"),
    ("zh", "agent_note", "Claude Code 和 Familiar 分别占 95.2% 和 4.8% 的对话"),
    ("en", "agent_note", "Claude Code accounted for 95.2% of sessions and Familiar for 4.8% of sessions"),
    ("en", "agent_note", "Claude Code and Familiar accounted for 95.2% and 4.8% of sessions respectively"),
    ("en", "agent_note", "Of all sessions, Claude Code handled 95.2%."),
])
def test_d05_correct_dialogue_counts_and_shares_are_preserved(lang: str, field: str, text: str):
    out = _d05_injected(text, field=field, lang=lang)
    assert f"p2.{field}" not in out["dropped"]
    assert out["p2"][field] == text


@pytest.mark.parametrize(("lang", "text"), [
    ("zh", "Claude Sonnet 4.5 用于 20 个对话中的 17 个"),
    ("zh", "Claude Sonnet 4.5 用于 21 个对话中的 20 个"),
    ("en", "Claude Sonnet 4.5 was used in 17 of 20 sessions"),
    ("en", "Claude Sonnet 4.5 was used in 20 of 21 sessions"),
])
def test_d05_wrong_count_fraction_denominator_or_numerator_is_rejected(lang: str, text: str):
    out = _d05_injected(text, lang=lang)
    assert "p2.model_note" in out["dropped"]
    assert "%" not in out["p2"]["model_note"]


@pytest.mark.parametrize(("lang", "field", "text"), [
    ("zh", "model_note", "所有对话中，Claude Sonnet 4.5 和 Claude Haiku 4.5 合计占 89.0%。"),
    ("en", "model_note", "Of all sessions, Claude Sonnet 4.5 and Claude Haiku 4.5 handled 89.0%."),
    ("zh", "agent_note", "所有对话中，Claude Code 和 Familiar 合计占 96.9%。"),
    ("en", "agent_note", "Of all sessions, Claude Code and Familiar handled 96.9%."),
])
def test_d05_ambiguous_fronted_dialogue_share_falls_back_to_counts_and_p2(
        lang: str, field: str, text: str):
    census = _d05_census(lang)
    fallback = nar.build(census, lang=lang)
    out = _d05_injected(text, field=field, lang=lang)
    assert f"p2.{field}" in out["dropped"]
    assert out["p2"][field] == fallback["p2"][field]
    assert "%" not in out["p2"][field]
    painted = copy.deepcopy(out)
    if field == "agent_note":
        painted["p2"]["model_note"] = ""
    p2_text = _p2_visible_text(census, painted, lang)
    compact = lambda value: re.sub(r"\s+", "", value)  # noqa: E731
    assert compact(out["p2"]["headline"]) in p2_text
    assert compact(text) not in p2_text
    assert "%" not in p2_text


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_d05_partial_billing_prefers_count_sentences_for_both_notes(lang: str):
    census = _d05_partial_census(lang)
    out = nar.build(census, lang=lang)
    assert out["billing"]["total"]["available"] is False
    assert out["p2"]["model_note"] == nar.build(_d05_census(lang), lang=lang)["p2"]["model_note"]
    assert "%" not in out["p2"]["model_note"] and "%" not in out["p2"]["agent_note"]
    assert "17" in out["p2"]["model_note"] and "20" in out["p2"]["agent_note"]


def _p2_visible_text(census: dict, story: dict, lang: str) -> str:
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Chromium unavailable: {exc}")
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.set_content(render.render_html(census, story, lang=lang), wait_until="load")
            page.wait_for_function("document.querySelectorAll('#p2-pairs .pair').length > 0")
            raw = page.locator("#p2").inner_text()
        finally:
            browser.close()
    return re.sub(r"\s+", "", raw)


@pytest.mark.parametrize("lang", ["zh", "en"])
def test_d05_paint2_shows_truthful_rankings_without_note_shares(lang: str):
    census = _d05_census(lang)
    story = nar.build(census, lang=lang)
    compact = lambda value: re.sub(r"\s+", "", value)  # noqa: E731

    p2_text = _p2_visible_text(census, story, lang)
    assert compact(story["p2"]["headline"]) in p2_text
    for name in ("Claude Code", "Familiar", "Claude Sonnet 4.5", "Claude Haiku 4.5"):
        assert compact(name) in p2_text
    assert "%" not in p2_text

    # 模型 / Agent 的对话份额句不再画进 P2；就算被塞进份额百分比也不许泄漏到页面
    poisoned = copy.deepcopy(story)
    poisoned["p2"]["model_note"] = "Claude Sonnet 4.5 89.0%"
    poisoned["p2"]["agent_note"] = "Claude Code 96.9%"
    poisoned_text = _p2_visible_text(census, poisoned, lang)
    assert poisoned_text == p2_text
    assert "89.0%" not in poisoned_text and "96.9%" not in poisoned_text
    assert "%" not in poisoned_text


@pytest.mark.parametrize(("lang", "field", "wrong", "right", "correct_pct"), [
    ("zh", "model_note", "Claude Sonnet 4.5 的对话占比为 89.0%。",
     "Claude Sonnet 4.5 的对话占比为 81.0%。", "81.0%"),
    ("en", "model_note", "Of all sessions, Claude Sonnet 4.5 handled 89.0%.",
     "Of all sessions, Claude Sonnet 4.5 handled 81.0%.", "81.0%"),
    ("zh", "agent_note", "Claude Code 的对话占比为 96.9%。",
     "Claude Code 的对话占比为 95.2%。", "95.2%"),
    ("en", "agent_note", "Of all sessions, Claude Code handled 96.9%.",
     "Of all sessions, Claude Code handled 95.2%.", "95.2%"),
])
def test_d05_fixed_replies_are_scrubbed_and_p2_dom_never_paints_share_percentages(
        lang: str, field: str, wrong: str, right: str, correct_pct: str):
    census = _d05_census(lang)
    fallback = nar.build(census, lang=lang)
    compact = lambda value: re.sub(r"\s+", "", value)  # noqa: E731

    def paint(story: dict) -> str:
        painted = copy.deepcopy(story)
        if field == "agent_note":
            painted["p2"]["model_note"] = ""
        return _p2_visible_text(census, painted, lang)

    rejected = _d05_injected(wrong, field=field, lang=lang)
    assert f"p2.{field}" in rejected["dropped"]
    assert rejected["p2"][field] == fallback["p2"][field]
    rejected_p2 = paint(rejected)
    assert compact(rejected["p2"]["headline"]) in rejected_p2
    assert compact(wrong) not in rejected_p2
    assert correct_pct not in rejected_p2 and "%" not in rejected_p2

    accepted = _d05_injected(right, field=field, lang=lang)
    assert f"p2.{field}" not in accepted["dropped"]
    assert accepted["p2"][field] == right
    assert correct_pct in accepted["p2"][field]
    accepted_p2 = paint(accepted)
    assert compact(accepted["p2"]["headline"]) in accepted_p2
    assert compact(right) not in accepted_p2
    assert correct_pct not in accepted_p2 and "%" not in accepted_p2


# ---------------------------------------------------------------- F-07 / F-09 回归
@pytest.mark.parametrize("lang", ["zh", "en"])
def test_f07_partial_bill_scrubs_fabricated_model_share(lang: str):
    census = _d05_partial_census(lang)
    wrong = ("Claude Sonnet 4.5 占全年 Token 的 89.0%。" if lang == "zh"
             else "Claude Sonnet 4.5 took 89.0% of the year's tokens.")
    assert nar.fact_claim_reason(wrong, census)
    out = _d05_injected(wrong, lang=lang, census=census)
    assert "p2.model_note" in out["dropped"]
    assert "%" not in out["p2"]["model_note"]
    assert "17" in out["p2"]["model_note"]
    cut = nar.slices(census)
    assert all(row["share_pct"] == "" for row in cut["models"])
    assert all(row["share_denominator"] == "" for row in cut["models"])
    assert all(row["share_pct"] == "" for row in cut["share"]["by_agent"])

    clean = nar.build(census, lang=lang)
    dirty = copy.deepcopy(clean)
    dirty["p5"]["insights"] = [{"text": wrong,
                                "evidence": ["models.count", "tokens.total"]}]
    checked = nar.scrub(dirty, census, anchor_numbers=True)
    assert "p5.insights[0]" in checked["dropped"]
    texts = "\n".join(nar.public_texts(checked["narrative"]).values())
    assert wrong not in texts and "89.0%" not in texts


def _f07_full_share_census(lang: str = "zh") -> dict:
    census = census_v33()
    census["language"] = lang
    census["models"][0].update({"id": "claude-opus-4-5", "name": "Claude Opus 4.5",
                                "share": 0.62})
    return census


@pytest.mark.parametrize(("lang", "bad", "good"), [
    ("zh", "主力工具 Claude Opus 4.5 占了 62%。",
     "主力模型 Claude Opus 4.5 占全年 Token 的 62%。"),
    ("zh", "主力模型 Claude Opus 4.5 占了 62%。",
     "模型与工具：主力模型 Claude Opus 4.5 占全年 Token 的 62%。"),
    ("zh", "主力工具 Claude Opus 4.5 占全年 Token 的 62%。",
     "Claude Opus 4.5 的全年 Token 份额为 62%。"),
    ("en", "The top tool Claude Opus 4.5 took 62% of the year's tokens.",
     "Top model Claude Opus 4.5 took 62% of the year's tokens."),
    ("en", "Claude Opus 4.5 took 62%.",
     "Model & tools: Top model Claude Opus 4.5 took 62% of the year's tokens."),
    ("en", "The tools: Claude Opus 4.5 carried 62% of the year's tokens.",
     "Claude Opus 4.5 accounts for 62% of the year's tokens."),
])
def test_f07_full_bill_llm_model_share_needs_year_token_denominator_and_model_label(
        lang: str, bad: str, good: str):
    census = _f07_full_share_census(lang)
    assert nar.fact_claim_reason(good, census) == ""
    assert nar.fact_claim_reason(bad, census)
    accepted = nar.build(
        census, lang=lang,
        call=lambda _prompt: json.dumps({"p2": {"model_note": good}}, ensure_ascii=False),
    )
    assert "p2.model_note" not in accepted["dropped"]
    assert accepted["p2"]["model_note"] == good
    rejected = nar.build(
        census, lang=lang,
        call=lambda _prompt: json.dumps({"p2": {"model_note": bad}}, ensure_ascii=False),
    )
    assert "p2.model_note" in rejected["dropped"]
    assert rejected["p2"]["model_note"] != bad
    assert "%" not in rejected["p2"]["model_note"]
    assert bad not in "\n".join(nar.public_texts(rejected).values())

    clean = nar.build(census, lang=lang)
    dirty = copy.deepcopy(clean)
    dirty["p5"]["insights"] = [{"text": bad,
                                "evidence": ["models.count", "tokens.total"]}]
    checked = nar.scrub(dirty, census, anchor_numbers=True)
    assert "p5.insights[0]" in checked["dropped"]
    assert bad not in "\n".join(nar.public_texts(checked["narrative"]).values())


@pytest.mark.parametrize(("lang", "bad", "good"), [
    ("zh", "Codex 占了 53%。", "Codex 占全年 Token 的 53%。"),
    ("en", "Codex took 53%.", "Codex took 53% of the year's tokens."),
])
def test_f07_full_bill_llm_agent_token_share_also_needs_year_token_denominator(
        lang: str, bad: str, good: str):
    census = _f07_full_share_census(lang)
    assert nar.fact_claim_reason(good, census) == ""
    assert nar.fact_claim_reason(bad, census)
    accepted = nar.build(
        census, lang=lang,
        call=lambda _prompt: json.dumps({"p2": {"agent_note": good}}, ensure_ascii=False),
    )
    assert "p2.agent_note" not in accepted["dropped"]
    assert accepted["p2"]["agent_note"] == good
    rejected = nar.build(
        census, lang=lang,
        call=lambda _prompt: json.dumps({"p2": {"agent_note": bad}}, ensure_ascii=False),
    )
    assert "p2.agent_note" in rejected["dropped"]
    assert rejected["p2"]["agent_note"] != bad


def test_f07_f09_narrative_prompt_states_share_and_streak_contracts():
    text = nar.prompt(census_v33())
    for needle in (
        "模型不是工具",
        "占全年 Token 的 x%",
        "只写次数句",
        "`streak_days` 是有用户原话的自然日最长连续天数",
        "`longest_session_minutes` 是单场对话跨度分钟数",
        "两者不得互换",
    ):
        assert needle in text, needle


def _f09_census(lang: str = "zh") -> dict:
    census = census_v33()
    census["language"] = lang
    census["activity"].update({"days_active": 320, "streak_days": 32,
                               "longest_session_minutes": 32})
    return census


@pytest.mark.parametrize(("lang", "text"), [
    ("zh", "你在线了整整 32 天没下线。"),
    ("zh", "最长连续在线 32 天。"),
    ("zh", "最长连续停留 32 天。"),
    ("zh", "单次使用时长 32 天。"),
    ("zh", "单场连续在线 32 天。"),
    ("zh", "最长一次停留 32 天没断。"),
    ("en", "The longest continuous stay was 32 days."),
    ("en", "Longest session duration: 32 days."),
    ("en", "A single session lasted 32 days in a row."),
    ("en", "You stayed online for 32 consecutive days."),
    ("en", "You were online non-stop for 32 days."),
    ("en", "Longest single-session span: 32 days."),
])
def test_f09_duration_sentences_cannot_bind_streak_days_and_are_scrubbed(
        lang: str, text: str):
    census = _f09_census(lang)
    assert nar.fact_claim_reason(text, census)
    built = nar.build(
        census, lang=lang,
        call=lambda _prompt: json.dumps({"p3": {"busiest_note": text}},
                                         ensure_ascii=False),
    )
    assert "p3.busiest_note" in built["dropped"]
    assert built["p3"]["busiest_note"] != text
    assert text not in "\n".join(nar.public_texts(built).values())


@pytest.mark.parametrize(("lang", "text"), [
    ("zh", "最长连续有记录 32 天。"),
    ("zh", "连续活跃 32 天。"),
    ("zh", "连续 32 天有记录。"),
    ("zh", "最长连着 32 天没断。"),
    ("zh", "全年 320 天有记录，最长连着 32 天没断。"),
    ("en", "32 consecutive active days on record."),
    ("en", "The longest streak was 32 days."),
    ("en", "The longest continuous streak was 32 days."),
    ("en", "A 32-day streak at the longest."),
])
def test_f09_legitimate_natural_day_streak_is_preserved(lang: str, text: str):
    census = _f09_census(lang)
    assert nar.fact_claim_reason(text, census) == ""
    built = nar.build(
        census, lang=lang,
        call=lambda _prompt: json.dumps({"p3": {"busiest_note": text}},
                                         ensure_ascii=False),
    )
    assert "p3.busiest_note" not in built["dropped"]
    assert built["p3"]["busiest_note"] == text


@pytest.mark.parametrize(("lang", "text"), [
    ("zh", "最长连续在线 32 分钟。"),
    ("en", "The longest single-session span was 32 minutes."),
])
def test_f09_single_session_minutes_are_not_misblocked(lang: str, text: str):
    census = _f09_census(lang)
    assert nar.fact_claim_reason(text, census) == ""
    built = nar.build(
        census, lang=lang,
        call=lambda _prompt: json.dumps({"p3": {"busiest_note": text}},
                                         ensure_ascii=False),
    )
    assert "p3.busiest_note" not in built["dropped"]
    assert built["p3"]["busiest_note"] == text


def test_f09_topic_support_tightens_duration_evidence():
    census = _f09_census()
    assert "activity.streak_days" not in nar._topic_support("最长连续停留 32 天", census)
    assert "activity.streak_days" not in nar._topic_support(
        "The longest continuous stay was 32 days.", census)
    assert "activity.streak_days" not in nar._topic_support(
        "你在线了整整 32 天没下线。", census)
    assert "activity.streak_days" not in nar._topic_support(
        "You were online non-stop for 32 days.", census)
    assert "activity.streak_days" in nar._topic_support("最长连续有记录 32 天", census)
    assert "activity.streak_days" in nar._topic_support("最长连着 32 天没断", census)
    assert "activity.longest_session_minutes" in nar._topic_support(
        "最长连续在线 32 分钟", census)
    assert nar.fact_claim_reason("最长连续停留 32 天", census,
                                 evidence=["activity.streak_days"])
    assert nar.fact_claim_reason("最长连续在线 32 分钟", census,
                                 evidence=["activity.longest_session_minutes"]) == ""


def test_english_p3_raw_decimal_ratio_is_blocked_and_falls_back_to_formatted_pct():
    """P3 英文模型句把 0.3333 裸小数抄上屏时必须拦截，回落成格式化百分比句。"""
    census = census_v33()
    census["language"] = "en"
    census["activity"]["night_share"] = 0.3333
    census["activity"]["latest_night"] = {
        "date": "2026-12-16", "local_time": "01:14",
        "project": UNNAMED_PROJECT_LABEL, "project_unnamed": True,
    }
    cut = nar.slices(census)
    assert cut["rhythm"]["night_pct"] == "33.3%"
    assert "night_share" not in cut["rhythm"]
    prompt_text = nar.prompt(census, "en")
    assert '"night_pct":"33.3%"' in prompt_text
    assert "0.3333" not in prompt_text

    bad = ("The latest record was at 01:14 in Everyday, unclassified; "
           "0.3333 of your time was at night.")
    assert nar.fact_claim_reason(bad, census)
    out = nar.build(
        census, lang="en",
        call=lambda _prompt: json.dumps({"p3": {"late_note": bad}}, ensure_ascii=False),
    )
    assert "p3.late_note" in out["dropped"]
    assert out["p3"]["late_note"] == "33.3% of sessions took place after midnight."
    assert "0.3333" not in "\n".join(nar.public_texts(out).values())
