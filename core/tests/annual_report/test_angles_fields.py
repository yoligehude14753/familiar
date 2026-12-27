# P1 收口（16 人画廊契约 v4.2 字段齐）：金句兜底 + brand_id 兜底 + 四套皮肤在真实量级上的分布。
#
# 实测证据（16 份 wrapped.html 实扫，就是本文件要守住的那三条）：
#   ① `golden_quote` 缺 / 空 10/16 —— 金句只认「原话池里的原话」，而大量用户的池子里没有够用的原话
#      （只剩系统提示词 / 工具回显 / 被清洗掉），于是卡面引语位长期空着；
#   ② `brand_id` 缺 1/16 —— 前端拿不到牌号就查不到图标；
#   ③ 视角分布 diagnosis 4 / roast 3 / hype 0 / magazine 9 —— hype 的判据（big_spender **高档**）在
#      16 人真实量级上实际不可达，magazine 成了兜底大坑。
#
# 本文件的口径（都是「产物级」断言，不读真实 $HOME、不联网、不调模型）：
#   ① 池子里无原话但有凌晨记录 → 金句退到**事实句**，来源标 `fact`，且句中的数字都能回指 census；
#   ② 池子里有原话 → 来源 `user`，逐字来自池子（事实句不许抢）；
#   ③ 空盘 → 金句与来源都是空串，渲染层不塞空壳（整个视角块缺失时也不造空键）；
#   ④ 渲染产物里每个 agent / model 行都带非空 `brand_id`（缺 / 空 / `unknown` 时按闭集表现算，再退 `id`）；
#   ⑤ 16 组代表性盘面：旧判据复现实测分布（hype 0 / magazine 9），新判据 hype 1–3、magazine 不过半、四种都出现；
#   ⑥ 所有产物字符串 0 命中禁用词（含四套皮肤名与「会话」这两个硬锁）。
from __future__ import annotations

import json
import re

import pytest

from pam.annual_report import angles, render
from pam.annual_report.types import human_tokens, human_usd

# ---------------------------------------------------------------- 禁用词（照契约另抄一份，不 import angles.BANNED）
# §3.2 的黑名单 + 团队硬锁：删掉模块里一条，这里照样拦得住。
BANNED = (
    "AI 分身", "数字分身", "热敏小票", "跨平台武器库", "武器库", "邮票", "指挥句式",
    "含估算来源", "含代理价", "置信度", "硅谷 VC", "VC 尽调", "深夜咨询师", "确诊病历体", "Bonjour",
    "某个凌晨的一次求助", "某个凌晨的一次", "Project A",
    "损友锐评", "离谱夸夸榜", "《人物》侧写", "年度确诊单", "会话",
)
GUSHING = ("感谢不平凡的你", "致敬努力的自己", "未来的你会感谢", "继续发光", "活成自己喜欢的样子",
           "感谢现在的你", "你值得拥有", "闪闪发光", "加油", "yyds", "绝绝子", "栓Q", "遥遥领先",
           "破防", "情绪价值", "向上的力量")
# 四套皮肤的名字与旧中文叫法：skin 只控视觉，一个都不许上屏（副标题的「侧写」是契约原文，不在此列）
SKIN_WORDS = ("diagnosis", "roast", "hype", "magazine", "确诊", "锐评", "夸夸", "损友", "病历", "人物志")
# 金句的唯一合法来源（与产品侧同一份枚举，测试自己列一份）
POOL_KEYS = ("prompt_pool", "prompts_pool", "user_texts", "user_lines", "user_sentences",
             "corpus", "quotes", "first_prompts", "sample_prompts")
SKINS = ("diagnosis", "roast", "hype", "magazine")


# ---------------------------------------------------------------- 数字回指（测试自己的独立实现）
_NUM = re.compile(r"\$?\d+(?:,\d{3})*(?:\.\d+)?(?:[ ]*(?:%|[KMB]))?")


def _norm(token: str) -> str:
    value = str(token).strip().replace("$", "").replace(",", "").replace(" ", "")
    return value[:-1] + value[-1].upper() if value and value[-1] in "kKmMbB" else value


def _forms(value: object) -> set[str]:
    """一个标量可能出现的全部数字写法（整数 / 千分位 / 浮点 / 百分号 / KMB 人话格式 / 日期串里的段）。"""
    out: set[str] = set()
    if isinstance(value, bool) or value is None:
        return out
    if isinstance(value, int):
        out.update({f"{value}", f"{value:,}", human_tokens(value)})
    elif isinstance(value, float):
        out.update({f"{value:g}", f"{value:.1f}", f"{value:.2f}", f"{value:,.0f}", f"{value:,.2f}"})
        out.add(f"{round(value * 100)}%")
        out.add(f"{value * 100:.1f}%")
        out.add(human_usd(value))
        if abs(value) >= 1000:
            out.add(human_tokens(int(value)))
    elif isinstance(value, str):
        out.update(_NUM.findall(value))
        out.update(re.findall(r"\d+", value))
    return {_norm(item) for item in out if item}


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
    return [_norm(token) for token in _NUM.findall(str(text or ""))]


def quote_pool(census: dict) -> list[str]:
    """他自己留下的原话（金句的唯一「他说的话」来源）：原话池键 + 凌晨那句，空白归一。"""
    rows: list[str] = []
    for key in POOL_KEYS:
        for item in census.get(key) or []:
            if isinstance(item, str) and item.strip():
                rows.append(" ".join(item.split()))
    latest = (census.get("activity") or {}).get("latest_night")
    if isinstance(latest, dict) and latest.get("text"):
        rows.append(" ".join(str(latest["text"]).split()))
    return rows


def public_texts(bundle: dict) -> list[tuple[str, str]]:
    """会出现在屏幕上的字符串（skin / angle / engine / evidence 是机器字段，不在里面；来源字段也是机器字段）。"""
    rows = [("card_badge", bundle["card_badge"]), ("verdict_title", bundle["verdict_title"]),
            ("subtitle", bundle["subtitle"]), ("angle_title", bundle["angle_title"]),
            ("golden_quote", bundle["golden_quote"])]
    rows += [(f"insight[{index}]", item["text"]) for index, item in enumerate(bundle["insights"])]
    return [(slot, text) for slot, text in rows if text]


# ---------------------------------------------------------------- 盘面夹具（16 组代表性数字）
def make_census(*, tokens: int, cache: float, days: int, streak: int, night_share: float,
                night_sessions: int, night_time: str | None, weekend_share: float, weekend_days: int,
                sessions_total: int, spawned: int, median: int, busiest: int,
                usd: float | None = None, savings: float | None = None, projects: int = 12,
                agents: tuple[tuple[str, int], ...] = (("claude", 900), ("codex", 400), ("dsh", 120)),
                pool: tuple[str, ...] = (), empty: bool = False) -> dict:
    """一份形状照契约 §1 的 census：只放本任务要读的块，数字全部来自参数。

    `usd` / `savings` 不给时按 $0.9/1M token 与 2.6 倍省钱推（真实盘面的量级），这样「原始成本」
    这条线也能被覆盖到。`pool` 是他自己留下的原话；`latest_night` 只放时间与项目，不放 text，
    免得「事实句」与「他的原话」两条路互相盖住（这条区分是本文件 ①② 的核心）。
    """
    usd = tokens / 1e6 * 0.9 if usd is None else usd
    savings = usd * 2.6 if savings is None else savings
    census = {
        "schema": "pam.annual_report.census/1", "year": 2026, "timezone": "Asia/Shanghai",
        "language": "zh", "empty": empty,
        "tokens": {"input": tokens * 0.01, "cached_input": tokens * 0.90, "cache_write": tokens * 0.05,
                   "output": tokens * 0.04, "total": tokens, "cache_hit_ratio": cache},
        "cost": {"usd": usd, "cache_savings_usd": savings, "raw_cost_usd": usd + savings,
                 "currency": "USD", "by_model": []},
        "sessions": {"human": max(0, sessions_total - spawned), "spawned": spawned,
                     "total": sessions_total, "with_usage": sessions_total, "estimated": 0},
        "agents": [{"id": key, "name": key.title(), "sessions": count, "human": max(1, count // 20),
                    "tokens": int(tokens / max(1, len(agents))), "usd": float(count),
                    "share": 1.0 / len(agents)} for key, count in agents],
        "models": [{"id": "claude-opus-4-5", "name": "Claude Opus 4.5", "sessions": sessions_total // 2,
                    "tokens": int(tokens * 0.6), "usd": usd * 0.6, "share": 0.6},
                   {"id": "gpt-5-codex", "name": "GPT-5 Codex", "sessions": sessions_total // 3,
                    "tokens": int(tokens * 0.3), "usd": usd * 0.3, "share": 0.3}],
        "projects": {"count": projects,
                     "top": [{"name": "familiar", "sessions": 300, "tokens": int(tokens * 0.4)}]},
        "channels": [],
        "activity": {
            "days_active": days, "streak_days": streak,
            "busiest_day": {"date": "2026-03-02", "tokens": int(tokens * 0.05), "turns": 45,
                            "sessions": busiest, "project": "familiar", "agents": ["claude"]},
            "latest_night": ({"date": "2026-12-08", "local_time": night_time,
                              "agent": "Codex", "project": "familiar"} if night_time else None),
            "night_share": night_share, "night_sessions": night_sessions,
            "weekend_share": weekend_share, "weekend_days": weekend_days,
            "median_active_day_sessions": median,
            "subagent_ratio": (spawned / sessions_total) if sessions_total else 0.0,
            "heatmap": [{"date": "2026-03-02", "tokens": 100, "sessions": busiest}], "hourly": [0] * 24,
        },
        "keywords": {"top": [], "phrases": []}, "archetype": {}, "badges": [],
        "privacy": {"redactions": 0, "masked_projects": 0}, "notes": [],
    }
    if pool:
        census["prompt_pool"] = list(pool)
    return census


def empty_census() -> dict:
    """空盘：形状完整、每个数字都是 0（§0 铁律 2：零值一律不上屏）。"""
    census = make_census(tokens=0, cache=0.0, days=0, streak=0, night_share=0.0, night_sessions=0,
                         night_time=None, weekend_share=0.0, weekend_days=0, sessions_total=0,
                         spawned=0, median=0, busiest=0, projects=0, agents=(), empty=True)
    census["activity"].pop("busiest_day", None)
    census["cost"] = {"usd": 0.0, "cache_savings_usd": 0.0, "raw_cost_usd": 0.0,
                      "currency": "USD", "by_model": []}
    return census


def gallery16() -> list[tuple[str, dict]]:
    """16 组代表性盘面（tokens_total 1e9–2e12、cache_hit_ratio 0.51–0.94、subagent_ratio 0–0.63）。

    这 16 组数字照 16 份实测 wrapped.html 的量级手工排的：三个「一半以上丢给子 Agent」的派活户、
    四个夜里还有活的人、三个「够重 + 够省 / 够肝 + 白天干活」的人，其余六个是轻中度均衡盘。
    旧判据在这 16 组上跑出来的分布是 hype 0 / diagnosis 4 / roast 3 / magazine 9（见 ⑤ 的断言），
    与实扫结果一致，所以它可以直接当「校准前后」的对照。
    """
    return [
        ("派活狂魔", make_census(tokens=2_000_000_000_000, cache=0.94, days=280, streak=41,
                              night_share=0.12, night_sessions=3_200, night_time="02:40",
                              weekend_share=0.24, weekend_days=60, sessions_total=11_015,
                              spawned=6_954, median=18, busiest=1_394)),
        ("派活大户", make_census(tokens=800_000_000_000, cache=0.91, days=245, streak=30,
                              night_share=0.14, night_sessions=2_100, night_time="03:10",
                              weekend_share=0.30, weekend_days=52, sessions_total=7_400,
                              spawned=4_100, median=15, busiest=620)),
        ("派活中等", make_census(tokens=120_000_000_000, cache=0.88, days=210, streak=22,
                              night_share=0.11, night_sessions=1_100, night_time="01:50",
                              weekend_share=0.26, weekend_days=44, sessions_total=5_600,
                              spawned=2_950, median=12, busiest=410)),
        ("凌晨病灶", make_census(tokens=400_000_000_000, cache=0.89, days=214, streak=40,
                              night_share=0.19, night_sessions=2_400, night_time="04:25",
                              weekend_share=0.20, weekend_days=40, sessions_total=9_000,
                              spawned=1_200, median=9, busiest=320)),
        ("夜班多开", make_census(tokens=9_000_000_000, cache=0.84, days=190, streak=18,
                              night_share=0.21, night_sessions=900, night_time="03:40",
                              weekend_share=0.14, weekend_days=20, sessions_total=4_200,
                              spawned=380, median=8, busiest=260,
                              agents=(("claude", 2_000), ("codex", 1_500), ("dsh", 500), ("cursor", 200)))),
        ("夜猫小户", make_census(tokens=2_400_000_000, cache=0.76, days=120, streak=10,
                              night_share=0.12, night_sessions=60, night_time=None,
                              weekend_share=0.18, weekend_days=12, sessions_total=1_400,
                              spawned=90, median=6, busiest=90)),
        ("夜班小户", make_census(tokens=1_800_000_000, cache=0.72, days=100, streak=9,
                              night_share=0.11, night_sessions=40, night_time=None,
                              weekend_share=0.16, weekend_days=10, sessions_total=900,
                              spawned=40, median=5, busiest=60)),
        ("中量省钱", make_census(tokens=5_200_000_000, cache=0.90, days=190, streak=18,
                              night_share=0.06, night_sessions=20, night_time="01:30",
                              weekend_share=0.14, weekend_days=16, sessions_total=3_400,
                              spawned=300, median=20, busiest=120, usd=1_600.0, savings=4_200.0)),
        ("白天重度", make_census(tokens=4_600_000_000, cache=0.86, days=240, streak=30,
                              night_share=0.05, night_sessions=18, night_time="00:50",
                              weekend_share=0.10, weekend_days=14, sessions_total=6_000,
                              spawned=600, median=24, busiest=180, usd=1_300.0, savings=3_400.0,
                              projects=20)),
        ("缓存高手", make_census(tokens=3_600_000_000, cache=0.74, days=170, streak=15,
                              night_share=0.04, night_sessions=12, night_time=None,
                              weekend_share=0.12, weekend_days=10, sessions_total=2_800,
                              spawned=180, median=16, busiest=110, usd=1_100.0, savings=3_000.0,
                              projects=16)),
        ("周末派", make_census(tokens=2_200_000_000, cache=0.60, days=90, streak=8, night_share=0.06,
                            night_sessions=8, night_time=None, weekend_share=0.12, weekend_days=8,
                            sessions_total=900, spawned=20, median=5, busiest=30)),
        ("稳定中量", make_census(tokens=1_800_000_000, cache=0.68, days=110, streak=9, night_share=0.07,
                              night_sessions=10, night_time=None, weekend_share=0.10, weekend_days=6,
                              sessions_total=700, spawned=15, median=6, busiest=40)),
        ("均衡轻量", make_census(tokens=1_300_000_000, cache=0.62, days=70, streak=6, night_share=0.05,
                              night_sessions=5, night_time=None, weekend_share=0.08, weekend_days=4,
                              sessions_total=400, spawned=5, median=4, busiest=24)),
        ("起步", make_census(tokens=1_100_000_000, cache=0.55, days=45, streak=4, night_share=0.04,
                          night_sessions=3, night_time=None, weekend_share=0.06, weekend_days=2,
                          sessions_total=220, spawned=0, median=3, busiest=16)),
        ("薄盘", make_census(tokens=1_000_000_000, cache=0.51, days=30, streak=2, night_share=0.03,
                          night_sessions=2, night_time=None, weekend_share=0.05, weekend_days=1,
                          sessions_total=120, spawned=0, median=2, busiest=12)),
        ("半新", make_census(tokens=1_500_000_000, cache=0.65, days=85, streak=7, night_share=0.09,
                          night_sessions=9, night_time=None, weekend_share=0.09, weekend_days=5,
                          sessions_total=520, spawned=8, median=4, busiest=22)),
    ]


# ---------------------------------------------------------------- ① 事实句兜底
def test_fact_quote_when_pool_is_empty() -> None:
    """池子里没有原话、但有凌晨记录 → 金句退到事实句：非空、来源 `fact`、句中数字能回指 census。"""
    census = make_census(tokens=3_000_000_000, cache=0.80, days=120, streak=9, night_share=0.03,
                         night_sessions=6, night_time="04:25", weekend_share=0.10, weekend_days=6,
                         sessions_total=900, spawned=90, median=6, busiest=120)
    assert quote_pool(census) == []                    # 池子是真空的：连凌晨那句原文都没有
    for skin in SKINS:
        bundle = angles.build(census, skin)
        quote, source = bundle["golden_quote"], bundle["golden_quote_source"]
        assert quote, f"{skin} 有凌晨记录却没有金句，卡面引语位又空了"
        assert source == "fact", f"{skin} 事实句的来源标记错了：{source!r}"
        assert "04:25" in quote, f"{skin} 事实句没落在 latest_night 上：{quote!r}"
        assert len(quote) <= angles.QUOTE_MAX
        # 事实句必须能在 census 里找到出处：句中每个数字都是 census 里真有的写法
        allowed = number_pool(census)
        for token in numbers_in(quote):
            assert token in allowed, f"{skin} 事实句的数字 {token} 在 census 里找不到出处：{quote!r}"
        # 而且它不许假装是他的原话：池子里根本没有这一句
        assert not any(quote in entry for entry in quote_pool(census))


def test_fact_quote_falls_back_to_busiest_day_then_days() -> None:
    """凌晨那句取不到时用最忙的一天，再取不到用活跃天数：一路都是真数字，不编。"""
    base = dict(tokens=2_000_000_000, cache=0.70, days=88, streak=7, weekend_share=0.10,
                weekend_days=6, sessions_total=600, spawned=20)
    busiest = make_census(night_share=0.02, night_sessions=2, night_time=None, median=6,
                          busiest=120, **base)
    quote = angles.build(busiest, "magazine")
    assert quote["golden_quote_source"] == "fact"
    assert "120" in quote["golden_quote"]
    # 连 busiest_day 都取不到：退到活跃天数
    thin = make_census(night_share=0.02, night_sessions=2, night_time=None, median=0, busiest=0, **base)
    thin["activity"].pop("busiest_day", None)
    quote = angles.build(thin, "magazine")
    assert quote["golden_quote_source"] == "fact"
    assert "88" in quote["golden_quote"]
    assert numbers_in(quote["golden_quote"]) and all(
        token in number_pool(thin) for token in numbers_in(quote["golden_quote"]))
    # 一路退到 token 那一格（大数走 K/M/B 人话格式）：句中的写法照样能回指 census
    deep = {"year": 2026, "tokens": {"total": 3_000_000_000},
            "sessions": {"total": 0}, "activity": {"days_active": 0, "streak_days": 0}}
    quote = angles.build(deep, "magazine")
    assert quote["golden_quote_source"] == "fact"
    assert "3B" in quote["golden_quote"]
    assert all(token in number_pool(deep) for token in numbers_in(quote["golden_quote"]))


# ---------------------------------------------------------------- ② 原话优先，事实句不许抢
def test_user_quote_wins_over_fact() -> None:
    """池子里有合格原话 → 来源 `user` 且逐字来自池子；同期存在的凌晨记录只当事实，不许抢金句位。"""
    census = make_census(tokens=3_000_000_000, cache=0.80, days=120, streak=9, night_share=0.03,
                         night_sessions=6, night_time="04:25", weekend_share=0.10, weekend_days=6,
                         sessions_total=900, spawned=90, median=6, busiest=120,
                         pool=("把这个报错翻译成人话", "我终于敢跑第一版了"))
    for skin in SKINS:
        bundle = angles.build(census, skin)
        quote, source = bundle["golden_quote"], bundle["golden_quote_source"]
        assert source == "user", f"{skin} 有原话却标成了 {source!r}"
        assert any(quote in entry for entry in quote_pool(census)), f"{skin} 引的不是他的原话：{quote!r}"
        assert quote != "最晚的一条记录停在 04:25。"      # 事实句不许抢


def test_llm_quote_keeps_user_source() -> None:
    """模型那条路采信的原话也必须是 `user`：它同样逐字落在原话池里（`_pool_quote` 已经卡过）。"""
    census = make_census(tokens=3_000_000_000, cache=0.80, days=120, streak=9, night_share=0.03,
                         night_sessions=6, night_time="04:25", weekend_share=0.10, weekend_days=6,
                         sessions_total=900, spawned=90, median=6, busiest=120,
                         pool=("把这个报错翻译成人话", "我终于敢跑第一版了"))
    bundle = angles.build(census, "roast", call=lambda prompt, **_: {
        "golden_quote": "我终于敢跑第一版了",
        "insights": [{"text": "全年 120 天有记录", "evidence": ["activity.days_active"]}],
    })
    assert bundle["golden_quote"] == "我终于敢跑第一版了"
    assert bundle["golden_quote_source"] == "user"


# ---------------------------------------------------------------- ③ 空盘：留空，且不造空壳
def _payload_of(html_text: str) -> dict:
    """取注入的 JSON（顺便确认注入点只有一个、能被 JSON.parse 吃下）。"""
    found = re.findall(r'<script\b[^>]*\bid="' + re.escape(render.DATA_ID) + r'"[^>]*>(.*?)</script>',
                       html_text, re.S)
    assert len(found) == 1, f"注入块必须恰好 1 个，实际 {len(found)} 个"
    return json.loads(found[0])


def test_empty_disk_leaves_quote_empty_and_no_shell() -> None:
    """空盘：金句与来源都是空串；渲染层不塞空壳（整个视角块缺失时也不造空键）。"""
    census = empty_census()
    for skin in SKINS:
        bundle = angles.build(census, skin)
        assert bundle["golden_quote"] == "", f"{skin} 空盘却写了金句：{bundle['golden_quote']!r}"
        assert bundle["golden_quote_source"] == ""
    html_text = render.render_html(census, {}, angles=angles.build(census, "magazine"))
    payload = _payload_of(html_text)
    assert payload["angles"]["golden_quote"] == ""
    assert payload["angles"]["golden_quote_source"] == ""
    # 渲染层不许替空金句编一句：事实句的几种句式模板一个都不许出现在产物里
    for sentence in ("最晚的一条记录停在", "单日最多记了", "个对话都留在这台机器上", "这一年走过"):
        assert sentence not in html_text, f"空盘产物里冒出了兜底话术：{sentence}"
    # 视角块整个缺失时不造空壳键（没料就是没料）；默认导出仍标记完整来信已包含
    assert render.boot_payload(census, {}, angles=None)["angles"] == {"letter_full_included": True}
    # 来源字段归一：认不出的来源按 user（v4.2 之前的金句只可能是他的真原话），空金句则两个字段一起空
    normalized = render.boot_payload(census, {}, angles={"golden_quote": "  ", "golden_quote_source": "fact"})
    assert normalized["angles"] == {"golden_quote": "", "golden_quote_source": "",
                                    "letter_full_included": True}
    legacy = render.boot_payload(census, {}, angles={"golden_quote": "我终于敢跑第一版了"})
    assert legacy["angles"]["golden_quote_source"] == "user"
    assert legacy["angles"]["letter_full_included"] is True


def test_insight_language_is_checked_per_field_not_by_banning_session():
    """字段级语言校验：中文句里的准确技术词 Session 可保留；整句没写成中文才换兜底。"""
    normalized, reason = angles._insight("20 个 Session 落在半夜", "zh")
    assert normalized == "20 个 Session 落在半夜"
    assert reason == ""
    _normalized_en, reason_en = angles._insight("20 Sessions landed after midnight", "en")
    assert reason_en == ""
    _normalized_zh, reason_zh = angles._insight("20 Sessions landed after midnight", "zh")
    assert reason_zh.startswith("字段语言不符：zh")


# ---------------------------------------------------------------- ④ brand_id 兜底
def test_every_agent_and_model_row_has_brand_id() -> None:
    """渲染产物里每一行都带非空 `brand_id`：有就照用，缺 / 空 / unknown 现算，认不出的回落 id。"""
    census = make_census(tokens=3_000_000_000, cache=0.80, days=120, streak=9, night_share=0.03,
                         night_sessions=6, night_time="04:25", weekend_share=0.10, weekend_days=6,
                         sessions_total=900, spawned=90, median=6, busiest=120)
    census["agents"] = [
        {"id": "claude", "name": "Claude Code", "sessions": 400},                  # 缺 brand_id
        {"id": "codex", "name": "Codex", "sessions": 300, "brand_id": "   "},      # 空串
        {"id": "pi", "name": "Pi", "sessions": 90, "brand_id": "pi"},              # 有：数据层优先
        {"id": "cursor-db", "name": "Cursor", "sessions": 60, "brand_id": "unknown"},
        {"id": "自家脚本", "name": "自家脚本", "sessions": 5},                       # 表里认不出
    ]
    census["models"] = [
        {"id": "claude-opus-4-5", "name": "Claude Opus 4.5", "sessions": 500},     # 缺 → anthropic
        {"id": "gpt-5-codex", "name": "GPT-5 Codex", "sessions": 200, "brand_id": ""},  # 空 → openai
        {"id": "deepseek-v3", "name": "DeepSeek V3", "sessions": 80, "brand_id": "deepseek"},
        {"id": "lab-model-x", "name": "Lab X", "sessions": 3, "brand_id": None},   # 认不出 → 回落 id
    ]
    payload = _payload_of(render.render_html(census, {}, angles=None))
    rows = payload["census"]["agents"] + payload["census"]["models"]
    assert rows, "夹具应该有行"
    for row in rows:
        assert isinstance(row.get("brand_id"), str) and row["brand_id"].strip(), \
            f"这一行的 brand_id 是空的：{row}"
    by_id = {row["id"]: row["brand_id"] for row in rows}
    assert by_id["claude"] == "claude_code"
    assert by_id["codex"] == "codex"
    assert by_id["pi"] == "pi"                 # 数据层给的照用
    assert by_id["cursor-db"] == "cursor"      # unknown 也现算一次
    assert by_id["自家脚本"] == "自家脚本"      # 表里没有 → 回落 id（前端至少有一张能查的牌）
    assert by_id["claude-opus-4-5"] == "anthropic"
    assert by_id["gpt-5-codex"] == "openai"
    assert by_id["deepseek-v3"] == "deepseek"
    assert by_id["lab-model-x"] == "lab-model-x"
    # 数据层已经给全的时候，渲染层一个字都不改
    clean = make_census(tokens=1_000_000, cache=0.5, days=3, streak=1, night_share=0.0,
                        night_sessions=0, night_time=None, weekend_share=0.0, weekend_days=0,
                        sessions_total=10, spawned=0, median=1, busiest=2)
    clean["agents"] = [{"id": "claude", "name": "Claude Code", "sessions": 10, "brand_id": "claude_code"}]
    clean["models"] = [{"id": "kimi-k2", "name": "Kimi K2", "sessions": 10, "brand_id": "moonshot"}]
    kept = _payload_of(render.render_html(clean, {}, angles=None))
    assert [row["brand_id"] for row in kept["census"]["agents"]] == ["claude_code"]
    assert [row["brand_id"] for row in kept["census"]["models"]] == ["moonshot"]


# ---------------------------------------------------------------- ⑤ 16 人皮肤分布（校准前后）
def _old_match(census: dict) -> str:
    """v4.2 校准**之前**的 `match()`（白盒对照用）：big_spender 只认高档、hype 排在 diagnosis 之后。

    这里直接复用模块自己的判定（`_verdicts` / `_hit` / `_high` / `_subagent_ratio`），只把顺序与门槛
    按旧实现摆回去——目的是复现「实扫 16 份 = hype 0 / magazine 9」这个现场，好让校准前后的分布
    能在同一条测试里对照，而不是另写一套口径。
    """
    verdicts = angles._verdicts(census)
    ratio = angles._subagent_ratio(census, verdicts)
    if angles._hit(verdicts, "orchestrator") and ratio >= angles.HOT_DELEGATION_RATIO:
        return "roast"
    if angles._hit(verdicts, "night_owl") and (angles._hit(verdicts, "multi_agent")
                                               or angles._hit(verdicts, "grinder")):
        return "diagnosis"
    if (angles._high(verdicts, "big_spender")
            and (angles._hit(verdicts, "cache_saver") or angles._high(verdicts, "grinder"))
            and ratio < angles.HOT_DELEGATION_RATIO):
        return "hype"
    if (angles._hit(verdicts, "orchestrator") or angles._hit(verdicts, "burst_sprinter")
            or angles._hit(verdicts, "weekend_worker")):
        return "roast"
    return "magazine"


def _tally(rows: list[tuple[str, dict]], pick) -> dict[str, int]:
    out: dict[str, int] = {}
    for _, census in rows:
        skin = pick(census)
        out[skin] = out.get(skin, 0) + 1
    return out


def test_sixteen_profiles_skin_distribution() -> None:
    """16 组代表性盘面：旧判据复现实测分布，新判据 hype 可达、magazine 不再是兜底大坑。"""
    rows = gallery16()
    assert len(rows) == 16
    old = _tally(rows, _old_match)
    new = _tally(rows, angles.match)
    # 校准前：与 16 份 wrapped.html 实扫一致（hype 零命中，magazine 兜了 9 个）
    assert old.get("hype", 0) == 0, f"旧判据应当复现 hype 0/16：{old}"
    assert old.get("magazine", 0) == 9, f"旧判据应当复现 magazine 9/16：{old}"
    assert old.get("diagnosis", 0) == 4 and old.get("roast", 0) == 3, old
    # 校准后：hype 至少 1（且不轻易命中）；magazine 不过半；四套皮肤都出现。
    # 分布（校准后实测）：roast 5 / diagnosis 2 / hype 3 / magazine 6 —— diagnosis 收紧到「夜里真的歪了」
    # 之后，那两位夜里只有一成多的重度用户回到 hype，连肝派活的归 roast。
    assert new == {"roast": 5, "diagnosis": 2, "hype": 3, "magazine": 6}, new
    assert new.get("hype", 0) <= 3, f"hype 变得太容易命中（超过 3/16）：{new}"
    assert new.get("magazine", 0) <= len(rows) // 2, f"magazine 还是兜底大坑：{new}"
    assert set(new) == set(SKINS), f"四套皮肤没有同时出现：{new}"
    # 派活占一半以上的人照旧归 roast（校准没有把这条弄丢）
    assert new["roast"] >= old["roast"], new
    # 确定性：同输入同输出
    assert _tally(rows, angles.match) == new


def test_hype_criteria_edges() -> None:
    """hype 四条的边界：夜里有 03:00–05:30 记录、占比过半、够重但没效率证据，都不给 hype。"""
    base = dict(tokens=6_000_000_000, cache=0.92, days=200, streak=20, weekend_share=0.10,
                weekend_days=8, sessions_total=3_000, spawned=200, median=20, busiest=160)
    # 够重 + 够省 + 白天干活 + 自己出手 → hype
    assert angles.match(make_census(night_share=0.04, night_sessions=10, night_time=None, **base)) == "hype"
    # 同样够重够省，但凌晨 04:25 还有记录（night_owl 高档）→ 节律病灶更具体，归 diagnosis
    assert angles.match(make_census(night_share=0.18, night_sessions=400, night_time="04:25",
                                    **base)) == "diagnosis"
    # 占比过半（活都丢给后台）→ roast
    heavy = make_census(night_share=0.04, night_sessions=10, night_time=None,
                        **{**base, "spawned": 1_800})
    assert angles.match(heavy) == "roast"
    # 够重但既没省钱也没连肝（效率/密度一条硬证据都没有）→ 不给 hype
    plain = make_census(night_share=0.04, night_sessions=10, night_time=None,
                        **{**base, "cache": 0.60, "days": 90, "streak": 9, "savings": 10.0})
    assert angles.match(plain) != "hype"
    # 投入不够（token 与原始成本两条线都没过）→ 不给 hype
    light = make_census(night_share=0.04, night_sessions=10, night_time=None,
                        **{**base, "tokens": 900_000_000, "usd": 200.0, "savings": 300.0})
    assert angles.match(light) != "hype"


# ---------------------------------------------------------------- ⑥ 禁用词 / 皮肤名 / 硬锁
def test_no_banned_words_in_any_bundle() -> None:
    """16 组盘面 × 四套皮肤：称号、副标题、金句、三条短评里 0 命中禁用词、鸡汤、皮肤名与「会话」。"""
    rows = gallery16() + [("空盘", empty_census())]
    for name, census in rows:
        for skin in SKINS:
            bundle = angles.build(census, skin)
            for slot, text in public_texts(bundle):
                low = str(text).lower()
                for word in BANNED:
                    assert word.lower() not in low, f"{name}/{skin} 的 {slot} 命中禁用词 {word}：{text!r}"
                for word in GUSHING:
                    assert word.lower() not in low, f"{name}/{skin} 的 {slot} 命中鸡汤 {word}：{text!r}"
                for word in SKIN_WORDS:
                    assert word.lower() not in low, f"{name}/{skin} 的 {slot} 泄了皮肤名 {word}：{text!r}"
            assert len(bundle["insights"]) == angles.INSIGHT_COUNT
            for item in bundle["insights"]:
                assert item["text"].strip() and item["evidence"]


@pytest.mark.parametrize("skin", list(SKINS))
def test_golden_quote_source_shape(skin: str) -> None:
    """来源字段的闭集：非空金句只有 `user` / `fact` 两种，空金句的来源必须是空串。"""
    for name, census in gallery16():
        bundle = angles.build(census, skin)
        quote, source = bundle["golden_quote"], bundle["golden_quote_source"]
        if quote:
            assert source in angles.GOLDEN_QUOTE_SOURCES, f"{name}/{skin} 来源不合法：{source!r}"
            assert len(quote) <= angles.QUOTE_MAX
        else:
            assert source == "", f"{name}/{skin} 空金句不该带来源：{source!r}"
