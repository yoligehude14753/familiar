# P5 视角层单测（CONTRACT v4.2 §3.1 / §3.2）：四套皮肤的分流顺序、build 的 §3.1 形状、数字回指 census、
# 专属称号（6–12 字）、金句逐字来自他的原话、禁用词与键名硬锁、LLM 坏 JSON 兜底。
# v3.3 → v4.2 的字段搬家（本文件从 v3.3 形状改过来的，就是这几处，期望值全部按新契约重算）：
#   `angle` → `skin`（只控视觉、绝不上屏；`angle` 留作兼容副本）；
#   `verdict_title` 从「长判词」变成 `card_badge`（6–12 字专属称号）的**逐字副本**；
#   原来的长标题位由 `subtitle`（契约原文「你的 {year} AI 年度侧写」）承担，`angle_title` 是它的兼容副本；
#   `golden_quote` 不再是「15–30 字金句」，而是他自己的一句原话（≤40 字、逐字截取，没有原话时是空串）。
# 口径：只用四份手写 census 画像（形状照契约 §1/§5）+ 一份空态 + 一份极稀疏盘面，不读真实 $HOME、不联网、不调真实模型。
from __future__ import annotations

import json
import re

import pytest

from pam.annual_report import angles, llm, narrative
from pam.annual_report.types import human_tokens, human_usd, pct

# ---------------------------------------------------------------- 夹具
# §0 铁律 4 / §3.2 的禁用词：这里**照契约另抄一份**（不 import angles.BANNED），否则删掉模块里一条就等于删掉一条测试
# v4.2 新增的五个词（损友锐评 / 离谱夸夸榜 / 《人物》侧写 / 年度确诊单 / 会话）就是整改点，必须在这里拦住。
FORBIDDEN = (
    "AI 分身", "数字分身", "热敏小票", "跨平台武器库", "武器库", "邮票", "指挥句式",
    "含估算来源", "含代理价", "置信度", "硅谷 VC", "VC 尽调", "深夜咨询师", "确诊病历体", "Bonjour",
    "损友锐评", "离谱夸夸榜", "《人物》侧写", "年度确诊单", "会话",
)
# 文案硬锁（团队门禁口径）：产物里这四个旧卡片名与「会话」一个字都不许出现，单独再列一遍
HARD_LOCK = ("会话", "损友锐评", "离谱夸夸榜", "《人物》侧写", "年度确诊单")
# 四套皮肤旧的中文叫法：称号与三句 insight 里一个都不许有（副标题是契约原文，不在这一档）
SKIN_WORDS_ZH = ("确诊", "锐评", "夸夸", "侧写", "损友", "病历", "人物志")
GUSHING = ("感谢不平凡的你", "致敬努力的自己", "未来的你会感谢", "活成自己喜欢的样子", "你值得拥有",
           "继续发光", "闪闪发光", "yyds", "绝绝子", "遥遥领先")
# 键名形态：点号路径或 snake_case（渲染文案里出现即视为把内部字段泄了出去）；v4.2 新增四个可泄字段
_KEY_FORM = re.compile(r"(?:tokens|cost|sessions|scan|activity|projects|models|agents|keywords|archetype"
                       r"|badges|privacy|angles?|insights|golden_quote|verdict_title|angle_title"
                       r"|card_badge|subtitle|skin)\."
                       r"[a-z_.]+|[a-z][a-z0-9]*(?:_[a-z0-9]+)+")

# 金句的唯一合法来源：census 里这几个原话池键 + 凌晨那一句（与产品侧同一份口径，但测试自己列一份）
POOL_KEYS = ("prompt_pool", "prompts_pool", "user_texts", "user_lines", "user_sentences",
             "corpus", "quotes", "first_prompts", "sample_prompts")


def make_census(*, tokens: int, usd: float, savings: float, cache: float, days: int, streak: int,
                night_share: float, night_sessions: int, night_time: str, weekend_share: float,
                weekend_days: int, sessions_total: int, spawned: int, agents: list[tuple[str, int]],
                model: tuple[str, int], projects: int = 12, median: int = 8, busiest: int = 40,
                empty: bool = False) -> dict:
    """手写 census：只放本任务要读的块，数字全部来自参数（不碰真实数据）。"""
    rows = [{"id": f"agent-{index}", "name": name, "sessions": sessions, "human": max(1, sessions // 20),
             "tokens": sessions * 1_000_000, "usd": float(sessions), "share": 1.0 / max(1, len(agents))}
            for index, (name, sessions) in enumerate(agents)]
    model_rows = [{"id": "model-x", "name": model[0], "sessions": model[1],
                   "tokens": model[1] * 1_000_000, "usd": float(model[1]), "share": 0.62}]
    return {
        "schema": "pam.annual_report.census/1", "year": 2026, "timezone": "Asia/Shanghai",
        "language": "zh", "generated_at": "2026-12-16T12:00:00+08:00", "empty": empty,
        "scan": {"agents": [name for name, _ in agents], "files": 812, "sessions": sessions_total,
                 "bytes": 12_345_678, "elapsed_ms": 4321, "estimated_sessions": 0, "estimated_share": 0.0},
        "tokens": {"input": 9_800_000, "cached_input": 2_200_000_000, "cache_write": 240_000_000,
                   "output": 10_000_000, "total": tokens, "cache_hit_ratio": cache},
        "cost": {"usd": usd, "cache_savings_usd": savings, "raw_cost_usd": usd + savings, "currency": "USD",
                 "by_model": []},
        "sessions": {"human": 68, "spawned": spawned, "total": sessions_total, "with_usage": sessions_total,
                     "estimated": 0},
        "agents": rows,
        "models": model_rows,
        "projects": {"count": projects, "top": [{"name": "familiar", "sessions": 300, "tokens": 1_200_000_000}]},
        "channels": [],
        "activity": {"days_active": days, "streak_days": streak, "longest_session_minutes": 182,
                     "busiest_day": {"date": "2026-03-02", "tokens": 123_456_789, "turns": 45,
                                     "sessions": busiest, "project": "familiar", "agents": ["codex"]},
                     "latest_night": ({"date": "2026-12-08", "local_time": night_time, "agent": "Codex",
                                       "project": "familiar", "text": "我做到了啊"} if night_time else None),
                     "night_share": night_share, "night_sessions": night_sessions,
                     "weekend_share": weekend_share, "weekend_days": weekend_days,
                     "median_active_day_sessions": median, "subagent_ratio": (spawned / sessions_total)
                     if sessions_total else 0.0,
                     "heatmap": [{"date": "2026-03-02", "tokens": 100, "sessions": busiest}], "hourly": [0] * 24},
        "keywords": {"top": [], "phrases": []},
        "archetype": {}, "badges": [], "privacy": {"redactions": 0, "masked_projects": 0}, "notes": [],
    }


def profile_hype() -> dict:
    """大额 + 缓存省钱 + 连肝：big_spender 高档，命中 hype。"""
    return make_census(tokens=114_700_000_000, usd=12_345.0, savings=412_964.0, cache=0.889,
                       days=200, streak=22, night_share=0.04, night_sessions=30, night_time="01:20",
                       weekend_share=0.12, weekend_days=20, sessions_total=9_000, spawned=1_200,
                       agents=[("Claude Code", 5_200), ("Codex", 2_400), ("DSH", 1_400)],
                       model=("Claude Opus 4.5", 5_400), busiest=120, median=9)


def profile_diagnosis() -> dict:
    """夜猫 + 多开：night_owl 与 multi_agent 同时命中，命中 diagnosis。"""
    return make_census(tokens=3_200_000_000, usd=980.0, savings=120.0, cache=0.72,
                       days=95, streak=12, night_share=0.177, night_sessions=45, night_time="04:25",
                       weekend_share=0.20, weekend_days=8, sessions_total=6_000, spawned=120,
                       agents=[("Claude Code", 1_800), ("Codex", 1_400), ("DSH", 1_000),
                               ("Cursor", 900), ("Kimi", 700)],
                       model=("GPT-5 Codex", 2_400), busiest=40, median=8)


def profile_roast() -> dict:
    """把活全丢给后台 + 单日爆量：orchestrator 与 burst_sprinter 命中，命中 roast。"""
    return make_census(tokens=1_500_000_000, usd=880.0, savings=150.0, cache=0.68,
                       days=120, streak=9, night_share=0.03, night_sessions=6, night_time="",
                       weekend_share=0.30, weekend_days=26, sessions_total=8_000, spawned=6_954,
                       agents=[("Claude Code", 5_000), ("Codex", 3_000)],
                       model=("Claude Sonnet 4.6", 4_400), busiest=300, median=7)


def profile_magazine() -> dict:
    """轻中度、作息规律、均衡：什么都不命中，落回 magazine。"""
    return make_census(tokens=520_000_000, usd=140.0, savings=35.0, cache=0.55,
                       days=40, streak=3, night_share=0.06, night_sessions=4, night_time="00:40",
                       weekend_share=0.10, weekend_days=4, sessions_total=120, spawned=10,
                       agents=[("Claude Code", 80), ("Codex", 40)],
                       model=("Kimi K2", 60), busiest=12, median=3)


def profile_empty() -> dict:
    """空态：0 会话，任何展示字段都不许出现 0 / 0%。"""
    return make_census(tokens=0, usd=0.0, savings=0.0, cache=0.0, days=0, streak=0, night_share=0.0,
                       night_sessions=0, night_time="", weekend_share=0.0, weekend_days=0,
                       sessions_total=0, spawned=0, agents=[], model=("", 0), projects=0,
                       median=0, busiest=0, empty=True)


PROFILES = {
    "hype": profile_hype,
    "diagnosis": profile_diagnosis,
    "roast": profile_roast,
    "magazine": profile_magazine,
}

SEMANTIC = {"projects": [{"cwd": "/Users/someone/familiar", "name": "Familiar 发版与文档筹备", "sessions": 300}],
            "busiest_day": {"date": "2026-03-02", "name": "发版当天的联调", "quote": "打包又挂了"},
            "latest_night": {"date": "2026-12-08", "local_time": "04:25", "name": "显存排障",
                             "quote": "我做到了啊"}}

# 夹具里凌晨那句原话（5 字）：低于本实现的金句下限，用来验证「宁可不写也不编」
NIGHT_TEXT = "我做到了啊"


def with_quotes(census: dict, *lines: str) -> dict:
    """给一份 census 挂上他自己留下的原话（`prompt_pool` 是金句的唯一合法来源，§3.1）。"""
    patched = dict(census)
    patched["prompt_pool"] = list(lines)
    return patched


def quote_pool_of(census: dict) -> list[str]:
    """他自己留下的原话池（原话池键 + 凌晨那句），空白归一后逐条返回。"""
    rows: list[str] = []
    for key in POOL_KEYS:
        for item in census.get(key) or []:
            if isinstance(item, str) and item.strip():
                rows.append(" ".join(item.split()))
    night = census.get("activity")
    latest = night.get("latest_night") if isinstance(night, dict) else None
    if isinstance(latest, dict) and latest.get("text"):
        rows.append(" ".join(str(latest["text"]).split()))
    return rows

# ---------------------------------------------------------------- 数字回指（测试自己的独立实现，不 import angles 的内部函数）
_NUM = re.compile(r"\$?\d+(?:,\d{3})*(?:\.\d+)?(?:[ ]*(?:%|[KMB]))?")


def _norm(token: str) -> str:
    """数字归一：去掉 $ / 千分位 / 空格，K/M/B 大写（与渲染口径一致）。"""
    value = str(token).strip().replace("$", "").replace(",", "").replace(" ", "")
    if value and value[-1] in "kKmMbB":
        value = value[:-1] + value[-1].upper()
    return value


def _forms(value: object) -> set[str]:
    """一个标量在文案里可能出现的写法：整数 / 千分位 / human_tokens / human_usd / pct。"""
    if isinstance(value, bool) or value is None:
        return set()
    if isinstance(value, int):
        return {_norm(f"{value}"), _norm(f"{value:,}"), _norm(human_tokens(value))}
    if isinstance(value, float):
        out = {f"{value:g}", f"{value:.1f}", f"{value:.2f}", pct(value, 0), pct(value, 1),
               f"{value:,.0f}", human_usd(value)}
        if abs(value) >= 1000:
            out.add(human_tokens(int(value)))
        return {_norm(item) for item in out}
    if isinstance(value, str):
        return {_norm(item) for item in _NUM.findall(value)} | {_norm(item) for item in re.findall(r"\d+", value)}
    return set()


def number_pool(census: dict) -> set[str]:
    """census 里所有数字的允许写法（含列表条数）。"""
    out: set[str] = {"0"}

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            out.update(_forms(len(node)))
            for value in node:
                walk(value)
        else:
            out.update(_forms(node))

    walk(census)
    return out


def numbers_in(text: str) -> list[str]:
    """句中的数字 token（归一后的写法）。"""
    return [_norm(token) for token in _NUM.findall(text)]


def zero_numbers(text: str) -> list[str]:
    """句中的「零值」写法（0 / 0.0 / 0% / 0.0%）；`3.00M` 里的 0 不算——那是真数字的一部分。"""
    return [token for token in (_norm(item) for item in _NUM.findall(text))
            if re.fullmatch(r"0+(?:\.0+)?%?", token)]


def public_texts(bundle: dict) -> list[tuple[str, str]]:
    """会出现在页面上的文案（槽位, 文字）；`skin` / `angle` / `engine` / `evidence` 是机器字段，不在里面。

    §3.1 起上屏的是 `card_badge` / `subtitle` / `golden_quote` 与三条 insight；`verdict_title` 是
    `card_badge` 的副本、`angle_title` 是 `subtitle` 的副本——两个副本也照列一遍，副本走样同样算产物错。
    """
    rows = [("card_badge", bundle["card_badge"]), ("verdict_title", bundle["verdict_title"]),
            ("subtitle", bundle["subtitle"]), ("angle_title", bundle["angle_title"]),
            ("golden_quote", bundle["golden_quote"])]
    rows += [(f"insight[{index}]", item["text"]) for index, item in enumerate(bundle["insights"])]
    return [(slot, text) for slot, text in rows if text]


def scored_texts(bundle: dict) -> list[tuple[str, str]]:
    """要做「每个数字都能回指 census」的槽位：金句除外（那是他的原话，逐字引用不做数字对账，§3.1）。"""
    return [(slot, text) for slot, text in public_texts(bundle) if slot != "golden_quote"]


def body_texts(bundle: dict) -> list[tuple[str, str]]:
    """称号与三条 insight（皮肤旧的中文叫法在这一档一个都不许有；副标题是契约原文，不在此列）。"""
    return [(slot, text) for slot, text in public_texts(bundle)
            if slot in ("card_badge", "verdict_title") or slot.startswith("insight")]


# ---------------------------------------------------------------- match：四条分支各命中一次
@pytest.mark.parametrize("expected", ["hype", "diagnosis", "roast", "magazine"])
def test_match_hits_each_branch(expected: str) -> None:
    census = PROFILES[expected]()
    assert angles.match(census) == expected
    assert angles.match(census) == expected  # 确定性：同输入同输出


def test_match_survives_missing_badges(monkeypatch: pytest.MonkeyPatch) -> None:
    """badges 模块没落地时走最小自算兜底：四条分支照样判得对（阈值同为 §4 的表）。"""
    monkeypatch.setattr(angles, "_badges_evaluate", None)
    for expected, factory in PROFILES.items():
        assert angles.match(factory()) == expected


def test_match_uses_badges_evaluate(monkeypatch: pytest.MonkeyPatch) -> None:
    """badges.evaluate 在场时以它为准（不自己另算一套）；它回了坏形状才退回自算兜底。"""
    # diagnosis 现在要 night_owl **高档**（夜里只干一成多不算节律异常，那条归 hype），
    # 所以这条用例用「night_owl 高档 + multi_agent 命中」来驱动 diagnosis 分支。
    monkeypatch.setattr(angles, "_badges_evaluate",
                        lambda census: {"multi_agent": {"hit": True, "tier": "mid", "metric": 4.0},
                                        "night_owl": {"hit": True, "tier": "high", "metric": 0.6}})
    assert angles.match(profile_diagnosis()) == "diagnosis"
    # 只给 night_owl、不给 multi_agent / grinder：diagnosis 的第二个条件不成立 → 不该判 diagnosis
    monkeypatch.setattr(angles, "_badges_evaluate",
                        lambda census: {"night_owl": {"hit": True, "tier": "mid", "metric": 0.2}})
    assert angles.match(profile_diagnosis()) == "magazine"
    # 空判定 = 不合形 → 退回自算兜底：结果必须与「压根没有 badges 模块」时逐字一致
    monkeypatch.setattr(angles, "_badges_evaluate", lambda census: {})
    with_broken_stub = angles.match(profile_diagnosis())
    monkeypatch.setattr(angles, "_badges_evaluate", None)
    assert with_broken_stub == angles.match(profile_diagnosis())


def test_hot_delegation_roast_beats_hype() -> None:
    """后台占比过半 + orchestrator 命中 → 判 roast（损友锐评），不许被 hype 抢去当战绩。

    这是 16 位真实用户批量出卡后的校准：`local`（6,423/11k 派给后台）与 `U04`（0.95）本该是 roast。
    """
    hot = make_census(tokens=2_450_000_000, usd=3_648.0, savings=20_000.0, cache=0.85,
                      days=358, streak=30, night_share=0.08, night_sessions=20, night_time="",
                      weekend_share=0.30, weekend_days=40, sessions_total=1_440, spawned=1_370,
                      agents=[("Claude Code", 700), ("Codex", 400), ("DSH", 200), ("Cursor", 100),
                              ("Kimi", 60), ("Gemini CLI", 40)],
                      model=("Claude Sonnet 4.6", 900), busiest=60, median=10)
    assert angles.match(hot) == "roast"
    # 同一份画像把派活量压到 13%：orchestrator 不再命中高占比 → hype（重度烧钱但自己动手）
    cold = dict(hot, sessions={"human": 1_250, "spawned": 190, "total": 1_440,
                               "with_usage": 1_440, "estimated": 0},
                activity=dict(hot["activity"], subagent_ratio=0.13))
    assert angles.match(cold) == "hype"


def test_roast_hot_gate_is_half_delegation() -> None:
    """orchestrator 命中但占比只有 30%：先让 hype 判（重度烧钱 + 缓存省钱），落不到「其余触发」那条。"""
    census = make_census(tokens=12_000_000_000, usd=9_000.0, savings=4_000.0, cache=0.8,
                         days=120, streak=9, night_share=0.02, night_sessions=4, night_time="",
                         weekend_share=0.10, weekend_days=6, sessions_total=400, spawned=120,
                         agents=[("Claude Code", 260), ("Codex", 140)],
                         model=("Claude Opus 4.5", 300), busiest=40, median=10)
    assert angles.HOT_DELEGATION_RATIO == 0.50
    assert angles.match(census) == "hype"


def test_diagnosis_beats_hype_when_night_owl() -> None:
    """节律真的歪了（夜里占比到高档）+ 连肝，比「烧钱」更具体：diagnosis 排在 hype 前面。

    注意 night_share 要用**确实很晚**的量级（这里 0.46）：只有 13% 的夜里活动不叫夜猫子，
    那种盘面归 hype（重度烧钱、主力自己出手），这条口径是 16 人真实画廊校准出来的。
    """
    census = make_census(tokens=11_127_343_294, usd=25_553.0, savings=5_000.0, cache=0.8,
                         days=69, streak=12, night_share=0.46, night_sessions=460, night_time="03:50",
                         weekend_share=0.11, weekend_days=6, sessions_total=1_000, spawned=0,
                         agents=[("Claude Code", 800), ("Codex", 200)],
                         model=("Claude Opus 4.5", 700), busiest=40, median=12)
    assert angles.match(census) == "diagnosis"
    # 同一份盘面只把夜里那一条降到「一成多」→ 不再是节律异常，归 hype（数据一样重度、自己出手）
    milder = make_census(tokens=11_127_343_294, usd=25_553.0, savings=5_000.0, cache=0.8,
                         days=69, streak=12, night_share=0.128, night_sessions=128, night_time="03:50",
                         weekend_share=0.11, weekend_days=6, sessions_total=1_000, spawned=0,
                         agents=[("Claude Code", 800), ("Codex", 200)],
                         model=("Claude Opus 4.5", 700), busiest=40, median=12)
    assert angles.match(milder) == "hype"


def test_hype_needs_low_delegation_even_without_orchestrator_badge() -> None:
    """占比过半但派活量太小（orchestrator 不成立）：hype 也不抢——这条口径写在 hype 的第三道条件里。"""
    census = make_census(tokens=12_000_000_000, usd=9_000.0, savings=4_000.0, cache=0.8,
                         days=40, streak=5, night_share=0.02, night_sessions=2, night_time="",
                         weekend_share=0.10, weekend_days=3, sessions_total=60, spawned=40,
                         agents=[("Claude Code", 40), ("Codex", 20)],
                         model=("Claude Opus 4.5", 50), busiest=10, median=5)
    assert angles.match(census) == "magazine"


def test_long_names_still_keep_a_number_in_every_insight() -> None:
    """真实盘面的长名字（`Gemini 3 Pro Preview` + 长项目名）不许把句子顶成「没有数字的备用句」。

    这是 U03 / U04 在 judge_l2 上判红的原因：roast 的 tools 句拼上项目就 64 字 > 单句上限，
    整句被换成备用句，判官判「无法回指 census」。修法是超长时整段丢补充信息，保住主数字。
    """
    census = make_census(tokens=186_000_000, usd=232.0, savings=90.0, cache=0.6,
                         days=42, streak=8, night_share=0.321, night_sessions=24, night_time="02:10",
                         weekend_share=0.28, weekend_days=14, sessions_total=420, spawned=230,
                         agents=[("Claude Code", 240), ("Codex", 120), ("Gemini CLI", 60)],
                         model=("Gemini 3 Pro Preview", 280), busiest=30, median=8)
    semantic = {"projects": [{"cwd": "/x", "name": "Vendor Scripts 相关折腾", "sessions": 200}]}
    for skin in angles.ANGLES:
        bundle = angles.build(census, skin, semantic=semantic)
        for item in bundle["insights"]:
            assert numbers_in(item["text"]), f"{skin} 有一句没有数字：{item['text']}"
            assert len(item["text"]) <= angles.INSIGHT_CAP
    assert "Gemini 3 Pro Preview" in " ".join(
        item["text"] for item in angles.build(census, "roast", semantic=semantic)["insights"])


def test_match_empty_and_garbage_are_magazine() -> None:
    assert angles.match(profile_empty()) == "magazine"
    assert angles.match({}) == "magazine"


# ---------------------------------------------------------------- build：结构 / 数字 / 字数 / 措辞
@pytest.mark.parametrize("skin", list(angles.ANGLES))
def test_build_offline_structure_and_numbers(skin: str) -> None:
    """§3.1 的输出形状：皮肤只进机器字段、称号 6–12 字、副本逐字跟随、三句 insight 各带真 evidence。"""
    census = profile_hype()  # 数字最全的一份画像：四套皮肤都要能写满三句
    bundle = angles.build(census, skin, semantic=SEMANTIC)

    assert bundle["skin"] == skin        # v4.2 的主字段
    assert bundle["angle"] == skin       # v3.3 的 `angle` 现在只是 `skin` 的兼容副本
    assert bundle["engine"] == "offline"
    assert set(bundle) == {"skin", "card_badge", "subtitle", "golden_quote", "verdict_title",
                           "golden_quote_source", "insights", "angle", "angle_title", "engine", "letter",
                           "letter_preview", "letter_salutation", "letter_signoff",
                           "letter_date_label", "letter_export_default_hidden"}

    # 称号：6–12 字、专属（不是通用词）、不是判词（不收句尾标点）；verdict_title 是它的逐字副本
    badge = bundle["card_badge"]
    assert isinstance(badge, str) and badge.strip() == badge
    assert angles.BADGE_MIN <= len(badge) <= angles.BADGE_MAX, f"{skin} 的称号不是 6–12 字：{badge!r}"
    assert badge not in angles.GENERIC_BADGES
    assert badge[-1] not in "。.！!？?"                 # 长判词那一档已经废掉了
    assert bundle["verdict_title"] == badge              # §3.1：逐字副本，不是另一句话
    assert not any(word in badge for word in SKIN_WORDS_ZH)

    # 副标题：契约原文那一句（带年份）；angle_title 是它的兼容副本
    subtitle = bundle["subtitle"]
    assert isinstance(subtitle, str) and subtitle.strip()
    assert str(census["year"]) in subtitle
    assert bundle["angle_title"] == subtitle

    assert len(bundle["insights"]) == angles.INSIGHT_COUNT
    allowed = angles.evidence_index(census)
    texts: set[str] = set()
    for item in bundle["insights"]:
        assert set(item) == {"text", "evidence"}
        assert item["text"].strip()
        assert len(item["text"]) <= angles.INSIGHT_CAP
        assert item["text"] not in texts                  # 三条不许雷同
        texts.add(item["text"])
        assert item["evidence"] and set(item["evidence"]) <= allowed

    pool = number_pool(census)
    for slot, text in scored_texts(bundle):
        assert not any(word.lower() in text.lower() for word in FORBIDDEN), f"{slot} 命中禁用词：{text}"
        assert not any(word.lower() in text.lower() for word in GUSHING), f"{slot} 命中鸡汤：{text}"
        assert not _KEY_FORM.search(text), f"{slot} 出现键名：{text}"
        for token in numbers_in(text):
            assert token in pool, f"{slot} 的数字 {token} 在 census 里找不到出处：{text}"
    # 金句逐字引用他的原话：不做数字对账，但要落在原话池里（见 test_golden_quote_is_his_own_words）
    quote = bundle["golden_quote"]
    assert isinstance(quote, str) and len(quote) <= angles.QUOTE_MAX
    assert not _KEY_FORM.search(quote)


def test_build_every_insight_carries_a_number_on_real_profile() -> None:
    """非空盘面：三条 insight 都必须落在真实数字上（judge_l2 的口径）。"""
    census = profile_diagnosis()
    for skin in angles.ANGLES:
        for item in angles.build(census, skin, semantic=SEMANTIC)["insights"]:
            assert numbers_in(item["text"]), f"{skin} 有一句没有数字：{item['text']}"


@pytest.mark.parametrize("skin", list(angles.ANGLES))
def test_golden_quote_is_his_own_words(skin: str) -> None:
    """§3.1：`golden_quote` 是他自己的一句原话（≤40 字、逐字截取），不是「15–30 字的金句」。

    v3.3 那条「必须 15–30 字且非空」连同语义一起废掉了：新契约只卡上限 40，且 census 里没有可用
    原话时不许自己写一句「金句」。v4.2 收口后这一格分两种来源（`golden_quote_source`）：
    池子里有原话就逐字引它（`user`，必须落在原话池里）；没有就用他自己数据里的事实句（`fact`，
    句中的数字要能回指 census，且**不许**出现在原话池里假装他说过）；连事实都没有才是空串。
    """
    for factory in (profile_hype, profile_diagnosis, profile_roast, profile_magazine):
        census = factory()
        bundle = angles.build(census, skin, semantic=SEMANTIC)
        quote, source = bundle["golden_quote"], bundle["golden_quote_source"]
        assert isinstance(quote, str)
        assert len(quote) <= angles.QUOTE_MAX, f"{skin} 金句超过 40 字：{quote!r}"
        assert not _KEY_FORM.search(quote)
        if source == "user":
            assert quote
            assert any(quote in entry for entry in quote_pool_of(census)), \
                f"{skin} 金句不是他的原话：{quote!r}"
        else:
            assert source == "fact" and quote, f"{skin} 没有原话时应当退到事实句：{bundle!r}"
            assert not any(quote in entry for entry in quote_pool_of(census)), \
                f"{skin} 事实句混进了原话池：{quote!r}"
            pool = number_pool(census)
            for token in numbers_in(quote):
                assert token in pool, f"{skin} 事实句的数字 {token} 找不到出处：{quote!r}"
    # 夹具里唯一的原话是「我做到了啊」（5 字，≥ QUOTE_MIN）→ 就引这一句，逐字来自原话池
    short = angles.build(profile_hype(), skin)["golden_quote"]
    assert short == NIGHT_TEXT, f"{skin} 短原话（5 字）应当被引出来：{short!r}"
    assert any(short in entry for entry in quote_pool_of(profile_hype()))
    # 挂上真正的原话就得逐字引它，且仍在 40 字以内（原话本身是唯一合法来源）
    quoted = with_quotes(profile_hype(), "我终于明白今晚可以睡个好觉了", "我终于明白了这个报错")
    picked = angles.build(quoted, skin)["golden_quote"]
    assert picked and any(picked in entry for entry in quote_pool_of(quoted))
    assert 0 < len(picked) <= angles.QUOTE_MAX


@pytest.mark.parametrize("skin", list(angles.ANGLES))
def test_golden_quote_never_invented_when_pool_is_short(skin: str) -> None:
    """低于下限的碎句不许当金句；够长的短原话（5 字）要如实引出来，宁缺毋滥 ≠ 一律留空。

    下限从 6 降到 3（v4.2 §3.1 只卡上限 40）：真用户的大量原话就是「又崩了」「跑通了」这种三五字，
    按 6 字卡会把卡面引语位长期空着——这也是 Self-check 里 `golden_quote` 常年为空的原因。
    """
    census = profile_diagnosis()
    assert quote_pool_of(census) == [NIGHT_TEXT]          # 夹具就这一句原话
    assert angles.QUOTE_MIN <= len(NIGHT_TEXT) <= angles.QUOTE_MAX
    assert angles.build(census, skin)["golden_quote"] == NIGHT_TEXT
    # 低于下限的碎句（2 字）仍然不许当金句：这一层口径没变（它们连事实句都顶不掉）。
    # 原话池里除了 prompt_pool 还有「凌晨那句」，所以两处都要换成 2 字碎句，才真的只剩碎句。
    tiny = with_quotes(profile_diagnosis(), "在吗", "好的")
    tiny["activity"] = {**(tiny.get("activity") or {}), "latest_night": None}
    assert all(len(item) < angles.QUOTE_MIN for item in quote_pool_of(tiny)), quote_pool_of(tiny)
    tiny_bundle = angles.build(tiny, skin)
    assert tiny_bundle["golden_quote_source"] == "fact"      # 碎句顶不上，退到事实句
    assert tiny_bundle["golden_quote"] and tiny_bundle["golden_quote"] not in ("在吗", "好的")
    # 空盘留空（没有原话，也没有一格事实可写，绝不编）
    assert angles.build(profile_empty(), skin)["golden_quote"] == ""
    # 没有原话池但有事实的盘面：金句退到事实句，来源标 fact（不是他说的话，渲染层换引号样式）
    roast_bundle = angles.build(profile_roast(), skin)
    assert roast_bundle["golden_quote_source"] == "fact"
    assert roast_bundle["golden_quote"] and not any(
        roast_bundle["golden_quote"] in entry for entry in quote_pool_of(profile_roast()))


def test_skins_are_distinct_but_share_one_subtitle() -> None:
    """皮肤改的是称号与三句话的语气，不是副标题；金句是「他的原话」，四套皮肤共用同一句。

    v3.3 那条「四套 `angle_title` / `verdict_title` 互不相同」在 v4.2 下已经不成立：
    副标题是契约原文那一句（skin 不上屏），`verdict_title` 是称号的副本。互不相同的部分挪到
    称号与三条 insight 上，并保留四套皮肤的固定语气指纹（换实现时这条会先响）。
    """
    census = profile_hype()
    bundles = {skin: angles.build(census, skin, semantic=SEMANTIC) for skin in angles.ANGLES}
    badges = {skin: bundle["card_badge"] for skin, bundle in bundles.items()}
    bodies = {skin: tuple(item["text"] for item in bundle["insights"]) for skin, bundle in bundles.items()}
    subtitles = {skin: bundle["subtitle"] for skin, bundle in bundles.items()}
    quotes = {skin: bundle["golden_quote"] for skin, bundle in bundles.items()}

    assert len(set(badges.values())) == len(angles.ANGLES)   # 称号是「这个人 + 这套皮肤」的，不许撞
    assert len(set(bodies.values())) == len(angles.ANGLES)   # 三句的顺序与外壳随皮肤变
    assert set(subtitles.values()) == {"你的 2026 AI 年度侧写"}  # 契约原文：副标题只跟 census 走
    assert len(set(quotes.values())) == 1                    # 同一句原话，四套皮肤都引它

    # 每种皮肤的固定语气指纹：先说什么、用哪个外壳说话都写在模板里
    assert bodies["diagnosis"][0].startswith("主诉：")
    assert bodies["diagnosis"][1].startswith("用药记录：")
    assert bodies["diagnosis"][2].startswith("费用：")
    assert bodies["roast"][0].endswith("算你会过。")
    assert bodies["roast"][1].endswith("这强度我服。")
    assert bodies["roast"][2].startswith("模型与工具：")
    assert bodies["hype"][0].startswith("战果：")
    assert bodies["hype"][1].startswith("远征记录：")
    assert bodies["hype"][2].startswith("阵中主力：")
    assert bodies["magazine"][1].startswith("账面：")
    assert bodies["magazine"][2].startswith("模型与工具：")


def test_semantic_project_name_is_used() -> None:
    """semantic 的人话项目名要真的进文案（P5 引用项目时说人话，不甩目录名）。"""
    census = profile_hype()
    texts = " ".join(item["text"] for item in angles.build(census, "hype", semantic=SEMANTIC)["insights"])
    assert "Familiar 发版与文档筹备" in texts
    # 没给 semantic 时退回 census 的项目名，仍然是真名字
    without = " ".join(item["text"] for item in angles.build(census, "hype")["insights"])
    assert "familiar" in without


def test_semantic_project_name_digits_are_stripped() -> None:
    """项目名里的数字要去掉：句中的数字只允许来自 census 的量，否则数字回指会对不上。"""
    semantic = {"projects": [{"cwd": "/x", "name": "GPT-5 迁移 2026 版", "sessions": 120}]}
    texts = " ".join(item["text"] for item in angles.build(profile_hype(), "magazine", semantic=semantic)["insights"])
    assert "GPT" in texts
    assert "GPT-5" not in texts and "GPT- " not in texts  # 去掉数字后不许留下半截连接符
    pool = number_pool(profile_hype())
    for token in numbers_in(texts):
        assert token in pool


def test_census_model_name_keeps_its_digits() -> None:
    """census 自己的名字（含型号数字）原样保留：那些数字本来就在 census 里，不算编。"""
    census = profile_diagnosis()  # 主力模型名是 `GPT-5 Codex`
    texts = " ".join(item["text"] for item in angles.build(census, "diagnosis")["insights"])
    assert "GPT-5 Codex" in texts
    pool = number_pool(census)
    for token in numbers_in(texts):
        assert token in pool


def test_unknown_skin_falls_back_to_match() -> None:
    """传进来的皮肤名不认识（或空）：按 census 重新匹配；大小写归一，`angle` 副本跟着 `skin` 走。"""
    census = profile_roast()
    assert angles.build(census, "unknown-angle")["skin"] == "roast"
    assert angles.build(census, "unknown-angle")["angle"] == "roast"
    assert angles.build(census, "")["skin"] == "roast"
    assert angles.build(census, "")["angle"] == "roast"
    assert angles.build(census, "MAGAZINE")["skin"] == "magazine"  # 大小写归一而不是重新匹配
    assert angles.build(census, "MAGAZINE")["angle"] == "magazine"


# ---------------------------------------------------------------- 空盘 / 稀疏盘：零值不上屏
def test_empty_census_hides_zero_values() -> None:
    census = profile_empty()
    for skin in angles.ANGLES:
        bundle = angles.build(census, skin)
        assert bundle["skin"] == skin
        assert bundle["engine"] == "offline"
        # 空盘照样要有 6–12 字的专属称号（不带数字那一档）与逐字副本
        assert angles.BADGE_MIN <= len(bundle["card_badge"]) <= angles.BADGE_MAX
        assert bundle["verdict_title"] == bundle["card_badge"]
        assert bundle["angle_title"] == bundle["subtitle"]
        assert bundle["golden_quote"] == ""      # 没有原话可引：留空，绝不编一句
        assert len(bundle["insights"]) == angles.INSIGHT_COUNT
        for slot, text in public_texts(bundle):
            assert not zero_numbers(text), f"空盘 {skin} 的 {slot} 写了零值：{text}"
            assert not any(word.lower() in text.lower() for word in FORBIDDEN)
        for item in bundle["insights"]:
            assert item["text"].strip() and len(item["text"]) <= angles.INSIGHT_CAP
            assert item["evidence"] and set(item["evidence"]) <= angles.evidence_index(census)


def test_sparse_census_keeps_three_honest_sentences() -> None:
    """只有会话数与 token 的薄盘面：三句照样齐，但不许冒出 0 / 0%，也不许编项目与模型。"""
    census = {"year": 2026, "empty": False, "tokens": {"total": 3_000_000},
              "sessions": {"total": 40, "spawned": 0}, "cost": {"usd": 0.0, "cache_savings_usd": 0.0},
              "activity": {"days_active": 0, "streak_days": 0, "night_share": 0.0}, "agents": [], "models": [],
              "projects": {"count": 0, "top": []}}
    bundle = angles.build(census, "magazine", semantic=SEMANTIC)
    assert bundle["skin"] == "magazine"
    assert len(bundle["insights"]) == angles.INSIGHT_COUNT
    assert angles.BADGE_MIN <= len(bundle["card_badge"]) <= angles.BADGE_MAX
    assert bundle["verdict_title"] == bundle["card_badge"]
    # 没有原话池 → 退到事实句（来源 `fact`），句中数字照样要能在 census 里找到出处
    assert bundle["golden_quote_source"] == "fact"
    assert bundle["golden_quote"]
    for token in numbers_in(bundle["golden_quote"]):
        assert token in number_pool(census), f"事实句的数字 {token} 找不到出处：{bundle['golden_quote']!r}"
    joined = " ".join(text for _, text in public_texts(bundle))
    assert not zero_numbers(joined)
    assert "Familiar 发版与文档筹备" not in joined  # census 里没有项目，semantic 的名字也不许硬塞
    for item in bundle["insights"]:
        assert item["evidence"] and set(item["evidence"]) <= angles.evidence_index(census)


# ---------------------------------------------------------------- LLM 这条路
def test_llm_bad_json_falls_back_to_offline() -> None:
    census = profile_diagnosis()
    offline = angles.build(census, "diagnosis", semantic=SEMANTIC)
    for raw in ("这不是 JSON", "", None, "{半截"):
        broken = angles.build(census, "diagnosis", call=lambda prompt, raw=raw: raw, semantic=SEMANTIC)
        assert broken["engine"] == "offline"
        assert {slot: text for slot, text in public_texts(broken)} == {slot: text for slot, text in public_texts(offline)}


def test_llm_call_raising_falls_back_to_offline() -> None:
    """真模型这条路什么都可能抛：收口成「没有回包」，退回确定性模板，不把异常漏给上层。"""
    def boom(prompt: str) -> str:
        raise RuntimeError("端点挂了")

    bundle = angles.build(profile_roast(), "roast", call=boom)
    assert bundle["engine"] == "offline"
    assert len(bundle["insights"]) == angles.INSIGHT_COUNT


def test_llm_good_json_is_accepted() -> None:
    """合形的回包整份采信：称号 6–12 字、三句 insight 过闸、金句逐字落在原话池里。"""
    census = with_quotes(profile_hype(), "我终于明白今晚可以睡个好觉了", "我终于明白了这个报错")
    payload = {
        "skin": "magazine",              # 回包里的皮肤字段不看：skin 只由调用方 / 匹配决定
        "card_badge": "算力远征 114.7B",
        "subtitle": "模型乱写的副标题",   # 副标题是契约原文那一句，模型写什么都不采信
        "insights": [
            {"text": "全年 200 天有记录，最长连着 22 天没断。",
             "evidence": ["activity.days_active", "activity.streak_days"]},
            {"text": "主力模型 Claude Opus 4.5 占全年 Token 的 62%，主力一直是它。", "evidence": ["models.count"]},
            {"text": "缓存命中 88.9%，账单 $12,345。", "evidence": ["tokens.cache_hit_ratio", "cost.usd"]},
        ],
        # 原话池里那句 18 字的花名不是兜底会挑的（兜底挑更早的一句），所以这条能证明是「采信了模型的」
        "golden_quote": "我终于明白了这个报错",
    }
    bundle = angles.build(census, "hype", call=lambda prompt, **_: payload, semantic=SEMANTIC)
    assert bundle["engine"] == "llm"
    assert bundle["skin"] == "hype"                            # 回包里的 skin 不生效
    assert bundle["angle"] == "hype"
    assert bundle["card_badge"] == payload["card_badge"]
    assert bundle["verdict_title"] == payload["card_badge"]     # 副本跟着称号走
    assert bundle["subtitle"] == "你的 2026 AI 年度侧写"        # 副标题不采信模型的
    assert bundle["angle_title"] == bundle["subtitle"]
    assert [item["text"] for item in bundle["insights"]] == [row["text"] for row in payload["insights"]]
    assert [item["evidence"] for item in bundle["insights"]] == [row["evidence"] for row in payload["insights"]]
    assert bundle["golden_quote"] == payload["golden_quote"]
    assert angles.BADGE_MIN <= len(bundle["card_badge"]) <= angles.BADGE_MAX


def test_llm_hallucination_only_kills_that_one_sentence() -> None:
    """编的称号 / 编的数字 / 不在白名单的 evidence / 不是他原话的金句：都只换掉那一条，其余照用。"""
    census = with_quotes(profile_hype(), "我终于明白今晚可以睡个好觉了")
    offline = angles.build(census, "hype", semantic=SEMANTIC)
    payload = {
        "card_badge": "年度确诊单",          # 旧卡片名（§3.2 禁用词）→ 称号整条退回兜底
        "insights": [
            {"text": "主力模型 Claude Opus 4.5 占全年 Token 的 62%，主力一直是它。", "evidence": ["models.count"]},
            {"text": "你在 7 个城市开着 12 台机器。", "evidence": ["tokens.not_exists"]},  # 依据不合法
            {"text": "缓存命中 88.9%，账单 $12,345。", "evidence": ["tokens.cache_hit_ratio", "cost.usd"]},  # 两个声明各自绑定证据
        ],
        # 39 字、听着像金句，但不是他的原话（不在 quote_pool 里）→ 换兜底
        "golden_quote": "这一年你把所有的夜晚都交给了屏幕前的自己，值得被记住，也值得被认真感谢。",
    }
    bundle = angles.build(census, "hype", call=lambda prompt, **_: payload, semantic=SEMANTIC)
    assert bundle["engine"] == "llm"                              # 三句 insight 被采信，不算整份作废
    assert bundle["card_badge"] == offline["card_badge"]          # 称号整条换兜底
    assert bundle["verdict_title"] == bundle["card_badge"]        # 副本跟着兜底走
    assert bundle["golden_quote"] == offline["golden_quote"]      # 编的金句换成他真正的原话
    assert bundle["golden_quote"] and any(
        bundle["golden_quote"] in entry for entry in quote_pool_of(census))
    assert bundle["insights"][0]["text"] == payload["insights"][0]["text"]
    assert bundle["insights"][1]["text"] == offline["insights"][1]["text"]  # 整句换兜底
    assert bundle["insights"][2] == {"text": payload["insights"][2]["text"],
                                     "evidence": ["tokens.cache_hit_ratio", "cost.usd"]}
    allowed = angles.evidence_index(census)
    for item in bundle["insights"]:
        assert item["evidence"] and set(item["evidence"]) <= allowed


def test_llm_gushing_quote_is_rejected() -> None:
    """鸡汤金句（字数合法也不行）→ 换兜底那一句。"""
    census = profile_roast()
    offline = angles.build(census, "roast", semantic=SEMANTIC)
    payload = {"golden_quote": "未来的你会感谢现在拼命的自己，继续发光。"}
    bundle = angles.build(census, "roast", call=lambda prompt: payload, semantic=SEMANTIC)
    assert bundle["golden_quote"] == offline["golden_quote"]
    assert bundle["engine"] == "offline"  # 只有金句被给了且不合格 → 一句都没采信


def test_llm_empty_payload_is_offline() -> None:
    """回包是个空对象 → 一句都没采信 → engine=offline，整份等于确定性模板。"""
    census = profile_magazine()
    offline = angles.build(census, "magazine", semantic=SEMANTIC)
    bundle = angles.build(census, "magazine", call=lambda prompt: {}, semantic=SEMANTIC)
    assert bundle["engine"] == "offline"
    assert public_texts(bundle) == public_texts(offline)


def test_llm_never_asked_for_empty_census() -> None:
    """空盘不问模型：没有事实可写，编不得；call 一次都不该被调。"""
    calls: list[str] = []
    angles.build(profile_empty(), "diagnosis", call=lambda prompt: calls.append(prompt) or "")
    assert calls == []


# ---------------------------------------------------------------- 提示词与 evidence 口径
def test_evidence_index_reuses_narrative() -> None:
    """evidence 白名单不另立一套：与叙事层同一口径（渲染/判官共用一份）。"""
    for factory in (profile_hype, profile_roast, profile_empty):
        census = factory()
        assert angles.evidence_index(census) == narrative.evidence_index(census)


def test_prompt_carries_only_the_chosen_rules() -> None:
    """P5 岁末短来信提示词（方案 B）：年份 / 事实 / 分档 Few-Shot / 空原话说明都渲染齐全。"""
    census = profile_roast()
    text = angles.prompt(census, "roast", SEMANTIC)
    assert "{{" not in text and "}}" not in text
    assert "岁末来信" in text
    assert "2026" in text                                  # {{year}} 渲染了真实年份
    assert "分档 Few-Shot" in text and "1800" in text
    assert "\\n\\n" in text                             # 1–14 小段的分段要求
    assert angles.build(census, "roast")["skin"] == "roast"
    assert "1.5B" in text                                  # 事实切片真的塞进去了
    assert "has_prompt_text" in text and "named_projects_count" in text
    assert "（他今年没有留下可用的原话" in text              # 这份画像没有原话池 → 明确让模型留空
    assert "短格式修复" in text and "脱敏占位" in text


def test_prompt_is_deterministic() -> None:
    census = profile_hype()
    assert angles.prompt(census, "hype", SEMANTIC) == angles.prompt(census, "hype", SEMANTIC)


# ---------------------------------------------------------------- 文案硬锁（v4.2 §3.2 / 皮肤不上屏）
def test_hard_locked_words_never_reach_the_screen() -> None:
    """硬锁：全部画像 × 四套皮肤的产物里 0「会话」、0 四个旧卡片名（含《人物》侧写 / 年度确诊单）。"""
    profiles = list(PROFILES.items()) + [("empty", profile_empty)]
    profiles.append(("quoted", lambda: with_quotes(profile_diagnosis(), "我终于明白今晚可以睡个好觉了")))
    for name, factory in profiles:
        for skin in angles.ANGLES:
            bundle = angles.build(factory(), skin, semantic=SEMANTIC)
            for slot, text in public_texts(bundle):
                for word in HARD_LOCK:
                    assert word not in text, f"{name}/{skin} 的 {slot} 命中硬锁词 {word}：{text}"


def test_skin_name_never_reaches_the_screen() -> None:
    """`skin` 只控视觉：四套皮肤的英文名与旧中文叫法都不许进称号、副标题、金句与三句 insight。"""
    profiles = list(PROFILES.items()) + [("empty", profile_empty)]
    for name, factory in profiles:
        for skin in angles.ANGLES:
            bundle = angles.build(factory(), skin, semantic=SEMANTIC)
            for slot, text in public_texts(bundle):
                assert skin not in text.lower(), f"{name}/{slot} 泄了皮肤英文名 {skin}：{text}"
                for other in angles.ANGLES:
                    assert other not in text.lower(), f"{name}/{slot} 泄了皮肤英文名 {other}：{text}"
            # 副标题是契约原文（「你的 2026 AI 年度侧写」），那三个字不在这一档禁列里
            for slot, text in body_texts(bundle):
                for word in SKIN_WORDS_ZH:
                    assert word not in text, f"{name}/{slot} 泄了皮肤旧叫法 {word}：{text}"


def test_verdict_title_is_the_badge_copy_not_a_sentence() -> None:
    """`verdict_title` 在 v4.2 里是称号的逐字副本：与 `card_badge` 相同、6–12 字、不带句尾标点。"""
    for name, factory in list(PROFILES.items()) + [("empty", profile_empty)]:
        for skin in angles.ANGLES:
            bundle = angles.build(factory(), skin, semantic=SEMANTIC)
            assert bundle["verdict_title"] == bundle["card_badge"], f"{name}/{skin} 的副本对不上"
            assert angles.BADGE_MIN <= len(bundle["verdict_title"]) <= angles.BADGE_MAX
            assert bundle["verdict_title"][-1] not in "。.！!？?"
            assert bundle["verdict_title"] not in angles.GENERIC_BADGES


# ---------------------------------------------------------------- D04 partial billing fallback


def partial_billing_census(*, language: str = "zh", with_known_usage: bool = True,
                           with_priced_subtotal: bool = True) -> dict:
    """Partial bill fixture: output reported, cache dimensions incomplete, exact total/ratios unknown."""
    board = profile_magazine()
    board["language"] = language
    sessions = board["sessions"]["total"]
    output_value = 72_000
    input_value = 180_000
    cached_known = 60_000
    cache_write_known = 12_000
    total_known = input_value + cached_known + cache_write_known + output_value

    def dim(value: int, state: str, known: int = 0) -> dict:
        if state == "reported":
            return {"value": value, "known_sum": value, "reported": True, "available": True,
                    "derived": False, "status": "reported", "records": sessions,
                    "reported_records": sessions, "derived_records": 0, "missing_records": 0,
                    "estimated_records": 0, "unverified_records": 0}
        return {"value": None, "known_sum": known, "reported": False, "available": False,
                "derived": False, "status": state, "records": sessions,
                "reported_records": 0, "derived_records": 0, "missing_records": sessions,
                "estimated_records": 0, "unverified_records": 0}

    if with_known_usage:
        dims = {
            "input": dim(input_value, "reported"),
            "cached_input": dim(0, "partial", cached_known),
            "cache_write": dim(0, "partial", cache_write_known),
            "output": dim(output_value, "reported"),
            "total": dim(0, "partial", total_known),
        }
        raw_input, raw_cached, raw_write, raw_output = input_value, cached_known, cache_write_known, output_value
        status = "partial"
    else:
        dims = {name: dim(0, "missing") for name in ("input", "cached_input", "cache_write", "output", "total")}
        raw_input = raw_cached = raw_write = raw_output = 0
        status = "missing"
    board["tokens"] = {
        "input": raw_input, "cached_input": raw_cached, "cache_write": raw_write,
        "output": raw_output, "total": raw_input + raw_cached + raw_write + raw_output,
        "available": False, "reported": False, "status": status,
        "input_ratio": None, "output_ratio": None, "cache_hit_ratio": None,
        "new_input_ratio": None, "read_ratio": None, "write_ratio": None,
        "dimensions": dims, "records": sessions, "sessions": sessions,
        "estimated_sessions": 0, "missing_sessions": sessions, "unverified_sessions": 0,
    }
    priced_usd = 4.25 if with_priced_subtotal else 0.0
    board["cost"] = {
        "usd": priced_usd, "cache_savings_usd": 0.0, "raw_cost_usd": priced_usd,
        "currency": "USD",
        "by_model": ([{"model": "claude-sonnet-4-5", "name": "Claude Sonnet 4.5",
                       "usd": priced_usd, "tokens": total_known, "sessions": sessions}]
                     if with_priced_subtotal else []),
        "available": False, "priced": False, "status": "partial",
        "price_source": {"as_of": "2026-01-01", "currency": "USD"},
        "has_priced_usage": bool(with_priced_subtotal),
        "unpriced_tokens": 0, "unpriced_models": [],
    }
    return board


def _d04_angles_wrong_line(language: str, sessions: int) -> str:
    count = f"{sessions:,}"
    if language == "zh":
        return f"账面上没有留下数字，全年 {count} 个对话。"
    return f"No figure remains on the ledger; {count} sessions in all."


def _d04_angles_neutral_line(language: str, sessions: int) -> str:
    count = f"{sessions:,}"
    if language == "zh":
        return f"账单仅含部分记录，全年 {count} 个对话。"
    return f"The bill only includes some records; {count} sessions in all."


@pytest.mark.parametrize("language", ["zh", "en"])
@pytest.mark.parametrize("skin", list(angles.SKINS))
def test_partial_bill_offline_money_spare_is_neutral_and_keeps_sessions_evidence(
        language: str, skin: str) -> None:
    board = partial_billing_census(language=language)
    sessions = board["sessions"]["total"]
    bundle = angles.build(board, skin)
    insights = bundle["insights"]
    joined = " ".join(item["text"] for item in insights)
    neutral = _d04_angles_neutral_line(language, sessions)
    assert neutral in joined
    assert any(neutral == item["text"] and "sessions.total" in item["evidence"] for item in insights)
    if language == "zh":
        assert "账面上没有留下数字" not in joined and "账面没有数字" not in joined
    else:
        assert "No figure remains on the ledger" not in joined
        assert "No number on the ledger" not in joined
    assert "$" not in joined
    assert board["cost"]["usd"] > 0 and str(board["cost"]["usd"]) not in joined
    assert not any("tokens.total" in item["evidence"] or "cost.usd" in item["evidence"] for item in insights)


@pytest.mark.parametrize("language", ["zh", "en"])
def test_partial_bill_priced_subtotal_alone_also_gets_neutral_spare(language: str) -> None:
    board = partial_billing_census(language=language, with_known_usage=False, with_priced_subtotal=True)
    sessions = board["sessions"]["total"]
    bundle = angles.build(board, "magazine")
    joined = " ".join(item["text"] for item in bundle["insights"])
    assert _d04_angles_neutral_line(language, sessions) in joined
    if language == "zh":
        assert "账面上没有留下数字" not in joined
    else:
        assert "No figure remains on the ledger" not in joined


@pytest.mark.parametrize("language", ["zh", "en"])
def test_partial_bill_model_empty_ledger_insight_is_rejected(language: str) -> None:
    board = partial_billing_census(language=language)
    sessions = board["sessions"]["total"]
    wrong = _d04_angles_wrong_line(language, sessions)
    neutral = _d04_angles_neutral_line(language, sessions)
    bundle = angles.build(
        board, "magazine",
        call=lambda *_args, **_kwargs: {
            "insights": [{"text": wrong, "evidence": ["sessions.total"]}],
        },
    )
    texts = [item["text"] for item in bundle["insights"]]
    assert wrong not in texts
    assert neutral in texts
    assert any(neutral == item["text"] and "sessions.total" in item["evidence"]
               for item in bundle["insights"])


# ---------------------------------------------------------------- F-07 / F-09 模型份额与账单口径
def test_f07_full_bill_model_share_states_full_year_tokens_and_labels() -> None:
    census = profile_hype()
    facts = angles._facts(census, {}, None)
    assert facts["model_share"] == "62%"
    assert facts["model_sessions"] == "5,400"
    for skin in angles.SKINS:
        bundle = angles.build(census, skin, semantic=SEMANTIC)
        tools = next(item for item in bundle["insights"] if "models.count" in item["evidence"])
        assert "主力模型 Claude Opus 4.5 占全年 Token 的 62%" in tools["text"]
        assert "tokens.total" in tools["evidence"]
        assert "工具这块：" not in tools["text"] and "常用工具：" not in tools["text"]
        if skin in ("roast", "magazine"):
            assert tools["text"].startswith("模型与工具：")
        else:
            assert "工具" not in tools["text"]


@pytest.mark.parametrize("language", ["zh", "en"])
def test_f07_incomplete_bill_withholds_model_share_and_keeps_count_sentence(language: str) -> None:
    partial = partial_billing_census(language=language)
    missing = partial_billing_census(language=language, with_known_usage=False,
                                     with_priced_subtotal=False)
    unpriced = profile_hype()
    unpriced["language"] = language
    unpriced["cost"] = {
        "usd": 0.0, "available": False, "priced": False, "status": "unpriced",
        "currency": "USD", "has_priced_usage": False,
        "unpriced_tokens": 60_000_000, "unpriced_models": ["claude-opus-4-5"],
    }
    for name, board in (("partial", partial), ("missing", missing), ("unpriced", unpriced)):
        facts = angles._facts(board, {}, None)
        assert facts["model"] and facts["model_sessions"], name
        assert facts["model_share"] == "" and facts["flags"]["model_share"] is False, name
        for skin in angles.SKINS:
            bundle = angles.build(board, skin)
            tools = next(item for item in bundle["insights"] if "models.count" in item["evidence"])
            if language == "zh":
                expected = f"主力模型 {facts['model']} 用在 {facts['model_sessions']} 个对话"
            else:
                expected = f"Top model {facts['model']} was used in {facts['model_sessions']} sessions"
            assert expected in tools["text"], (name, language, skin, tools["text"])
            assert "%" not in tools["text"]
            assert {"models.count", "sessions.total"} <= set(tools["evidence"])
            assert narrative.fact_claim_reason(tools["text"], board,
                                               evidence=tools["evidence"]) == ""


@pytest.mark.parametrize("language", ["zh", "en"])
def test_f07_partial_bill_rejects_fabricated_model_share_across_all_skins(language: str) -> None:
    board = partial_billing_census(language=language)
    board["models"][0]["share"] = 0.89
    name = board["models"][0]["name"]
    fake = (f"主力模型 {name} 占全年 Token 的 89%" if language == "zh"
            else f"Top model {name} took 89% of the year's tokens")
    assert narrative.fact_claim_reason(fake, board)
    for skin in angles.SKINS:
        offline = angles.build(board, skin)
        offline_text = " ".join(item["text"] for item in offline["insights"])
        assert fake not in offline_text and "89%" not in offline_text
        payload = {"insights": [{"text": fake,
                                  "evidence": ["models.count", "tokens.total"]}]}
        bundle = angles.build(board, skin, call=lambda *_args, **_kwargs: payload)
        joined = " ".join(item["text"] for item in bundle["insights"])
        assert fake not in joined and "89%" not in joined
        assert bundle["engine"] == "offline"
        assert str(board["models"][0]["sessions"]) in joined  # fallback count sentence stays visible


def test_f07_event_prompt_declares_model_and_partial_billing_rules() -> None:
    text = angles.prompt(partial_billing_census(), "magazine")
    assert "模型不是工具" in text
    assert "占全年 Token 的 x%" in text
    assert "账单不完整只写次数" in text
    assert "model_share" in text and "只写次数" in text


@pytest.mark.parametrize(("language", "legal", "bad_lines"), [
    ("zh", "主力模型 Claude Opus 4.5 占全年 Token 的 62%。", (
        "主力工具 Claude Opus 4.5 占了 62%。",
        "主力工具 Claude Opus 4.5 占全年 Token 的 62%。",
        "Claude Opus 4.5 占了 62%。",
    )),
    ("en", "Top model Claude Opus 4.5 took 62% of the year's tokens.", (
        "The top tool Claude Opus 4.5 took 62% of the year's tokens.",
        "Claude Opus 4.5 took 62%.",
    )),
])
def test_f07_full_bill_angles_stitch_rejects_tool_misnaming_and_missing_denominator(
        language: str, legal: str, bad_lines: tuple[str, ...]) -> None:
    census = profile_hype()
    census["language"] = language
    evidence = ["models.count", "tokens.total"]
    for skin in angles.SKINS:
        accepted = angles.build(
            census, skin,
            call=lambda *_args, **_kwargs: {"insights": [{"text": legal, "evidence": evidence}]},
        )
        assert accepted["engine"] == "llm"
        assert accepted["insights"][0] == {"text": legal, "evidence": evidence}
        for bad in bad_lines:
            bundle = angles.build(
                census, skin,
                call=lambda *_args, _bad=bad, **_kwargs: {
                    "insights": [{"text": _bad, "evidence": evidence}]},
            )
            joined = "\n".join(item["text"] for item in bundle["insights"])
            assert bad not in joined
            assert bundle["engine"] == "offline"


# ---------------------------------------------------------------- rc6 D：阶段解析 / 一次修复 / 诊断
def _full_angle_payload() -> dict:
    return {
        "card_badge": "算力远征 114.7B",
        "insights": [
            {"text": "全年 200 天有记录，最长连着 22 天没断。",
             "evidence": ["activity.days_active", "activity.streak_days"]},
            {"text": "主力模型 Claude Opus 4.5 占全年 Token 的 62%，主力一直是它。",
             "evidence": ["models.count"]},
            {"text": "缓存命中 88.9%，账单 $12,345。",
             "evidence": ["tokens.cache_hit_ratio", "cost.usd"]},
        ],
        "golden_quote": "我终于明白了这个报错",
    }


def test_angle_diagnostic_wrapper_keeps_contract_mapping_and_distinguishes_skips() -> None:
    offline = angles.build(profile_hype(), "hype")
    assert set(offline) == {"skin", "card_badge", "subtitle", "golden_quote", "verdict_title",
                            "golden_quote_source", "insights", "angle", "angle_title", "engine", "letter",
                            "letter_preview", "letter_salutation", "letter_signoff",
                            "letter_date_label", "letter_export_default_hidden"}
    diag = llm.stage_diagnostic(offline)
    assert diag == {"stage": "angles", "attempted": False, "finish_reason": None, "body_length": 0,
                    "parse_result": "not_attempted", "accepted_slots": 0, "fallback_reason": "not_configured",
                    "stage_failure_kind": "model_not_configured", "gate_reason": None}
    empty = angles.build(profile_empty(), "diagnosis")
    assert llm.stage_diagnostic(empty)["fallback_reason"] == "no_material"
    plain, taken = llm.take_stage_diagnostic(offline)
    assert type(plain) is dict and taken == diag and "_stage_diagnostic" not in plain
    assert "stage" not in json.loads(json.dumps(offline, ensure_ascii=False))


def test_angle_invalid_json_repairs_once_with_clean_facts_not_raw_error() -> None:
    board = with_quotes(profile_hype(), "我终于明白今晚可以睡个好觉了", "我终于明白了这个报错")
    calls: list[tuple[str, dict]] = []
    bad = '说明 RAW_ANGLE_SECRET 不是 JSON'

    def call(prompt: str, **kwargs):
        calls.append((prompt, dict(kwargs)))
        if len(calls) == 1:
            return bad
        return json.dumps(_full_angle_payload(), ensure_ascii=False)

    bundle = angles.build(board, "hype", call=call, semantic=SEMANTIC)
    assert len(calls) == 2 and calls[1][1].get("retries") == 0
    assert calls[0][1].get("system") == llm.JSON_ONLY_SYSTEM
    assert calls[1][1].get("system") == llm.JSON_ONLY_SYSTEM
    repair_prompt = calls[1][0]
    assert bad not in repair_prompt and "RAW_ANGLE_SECRET" not in repair_prompt
    assert "114.7B" in repair_prompt
    assert "我终于明白了这个报错" in repair_prompt
    assert '"letter"' in repair_prompt
    assert "card_badge" not in repair_prompt and "golden_quote" not in repair_prompt
    assert bundle["engine"] == "llm" and bundle["card_badge"] == "算力远征 114.7B"
    diag = llm.stage_diagnostic(bundle)
    assert diag["attempted"] is True and diag["parse_result"] == "ok"
    assert diag["accepted_slots"] == 5 and diag["fallback_reason"] is None
    assert diag["body_length"] == len(json.dumps(_full_angle_payload(), ensure_ascii=False))


def test_angle_truncated_repair_attempts_two_focused_repairs_without_raw_log(caplog) -> None:
    import logging

    class TruncatedAngle:
        finish_reason = None

        def __init__(self):
            self.calls: list[tuple[str, dict]] = []

        def __call__(self, prompt: str, **kwargs):
            self.calls.append((prompt, dict(kwargs)))
            self.finish_reason = "length"
            return '{"card_badge":"RAW_ANGLE_SECRET 半截'

    call = TruncatedAngle()
    with caplog.at_level(logging.DEBUG, logger="pam.annual_report.angles"):
        bundle = angles.build(profile_hype(), "hype", call=call, semantic=SEMANTIC)
    assert len(call.calls) == 3
    assert call.calls[1][1].get("retries") == 0 and call.calls[2][1].get("retries") == 0
    assert bundle["engine"] == "offline"
    diag = llm.stage_diagnostic(bundle)
    assert diag["attempted"] is True and diag["finish_reason"] == "length"
    assert (diag["parse_result"], diag["fallback_reason"]) == ("truncated", "truncated")
    assert diag["stage_failure_kind"] == "llm_output_invalid"
    assert diag["body_length"] == len('{"card_badge":"RAW_ANGLE_SECRET 半截')
    assert diag["accepted_slots"] == 0
    assert "RAW_ANGLE_SECRET" not in caplog.text


def test_angle_schema_mismatch_repairs_once_and_stays_structure_specific() -> None:
    board = profile_hype()
    calls: list[str] = []
    raw = '{"foo":"RAW_ANGLE_SECRET"}'
    bundle = angles.build(board, "hype", call=lambda p, **kw: calls.append(p) or raw, semantic=SEMANTIC)
    assert len(calls) == 3 and "RAW_ANGLE_SECRET" not in calls[1] and "RAW_ANGLE_SECRET" not in calls[2]
    diag = llm.stage_diagnostic(bundle)
    assert (diag["parse_result"], diag["fallback_reason"]) == ("schema_mismatch", "schema_mismatch")
    assert diag["stage_failure_kind"] == "llm_output_invalid"
    assert diag["attempted"] is True and diag["accepted_slots"] == 0


def test_angle_partial_bad_slot_is_fact_rejected_without_repair() -> None:
    calls: list[str] = []
    payload = _full_angle_payload()
    payload["insights"][0] = {"text": "你在 7 个城市开着 12 台机器。", "evidence": ["tokens.not_exists"]}
    bundle = angles.build(
        with_quotes(profile_hype(), "我终于明白今晚可以睡个好觉了", "我终于明白了这个报错"),
        "hype", semantic=SEMANTIC,
        call=lambda p, **kw: calls.append(p) or payload,
    )
    assert len(calls) == 1
    assert bundle["engine"] == "llm"
    assert bundle["card_badge"] == payload["card_badge"]
    assert bundle["insights"][0]["text"] != payload["insights"][0]["text"]
    assert [bundle["insights"][i]["text"] for i in (1, 2)] == [payload["insights"][i]["text"] for i in (1, 2)]
    diag = llm.stage_diagnostic(bundle)
    assert diag["parse_result"] == "ok" and diag["accepted_slots"] == 4
    assert diag["fallback_reason"] == "fact_rejected"


def test_angle_partial_wrong_type_is_schema_mismatch_without_repair() -> None:
    calls: list[str] = []
    payload = {"card_badge": "算力远征 114.7B", "insights": "not-a-list"}
    bundle = angles.build(
        profile_hype(), "hype", semantic=SEMANTIC,
        call=lambda p, **kw: calls.append(p) or payload,
    )
    assert len(calls) == 1 and bundle["engine"] == "llm"
    diag = llm.stage_diagnostic(bundle)
    assert diag["parse_result"] == "ok" and diag["accepted_slots"] == 1
    assert diag["fallback_reason"] == "schema_mismatch"


def test_angle_service_privacy_errors_do_not_repair() -> None:
    service_calls = 0

    def boom(prompt: str, **kw):
        nonlocal service_calls
        service_calls += 1
        raise RuntimeError("service unavailable")

    bundle = angles.build(profile_hype(), "hype", call=boom, semantic=SEMANTIC)
    assert service_calls == 1 and bundle["engine"] == "offline"
    diag = llm.stage_diagnostic(bundle)
    assert (diag["attempted"], diag["parse_result"], diag["fallback_reason"]) == (
        True, "not_attempted", "service_error")

    privacy_calls = 0

    def denied(prompt: str, **kw):
        nonlocal privacy_calls
        privacy_calls += 1
        raise RuntimeError("privacy policy denied")

    bundle = angles.build(profile_hype(), "hype", call=denied, semantic=SEMANTIC)
    assert privacy_calls == 1
    diag = llm.stage_diagnostic(bundle)
    assert (diag["attempted"], diag["fallback_reason"]) == (True, "privacy_denied")


def test_angle_compound_example_only_repairs_once_and_never_reaches_output() -> None:
    calls: list[str] = []
    example = (
        "示例输出如下："
        + json.dumps({
            "card_badge": "示例里的工具称号",
            "insights": [{"text": "这是示例里的工具搭配", "evidence": ["models.count"]}],
            "golden_quote": "这是示例原话",
        }, ensure_ascii=False)
    )
    bundle = angles.build(
        with_quotes(profile_hype(), "这是示例原话"),
        "hype", semantic=SEMANTIC,
        call=lambda prompt, **kwargs: calls.append(prompt) or example,
    )
    assert len(calls) == 3
    diag = llm.stage_diagnostic(bundle)
    assert diag["attempted"] is True
    assert diag["parse_result"] == "schema_mismatch"
    assert diag["fallback_reason"] == "schema_mismatch"
    assert diag["accepted_slots"] == 0
    assert bundle["engine"] == "offline"
    blob = json.dumps(bundle, ensure_ascii=False)
    assert "示例里的工具称号" not in blob and "这是示例里的工具搭配" not in blob
