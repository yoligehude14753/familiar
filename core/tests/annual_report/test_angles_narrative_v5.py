# 视角层 + 叙事层 v5.0 回归（CONTRACT v4.2 §3.1 / §3.2 / §6.2）。
#
# 覆盖五件事：
#   ① `angles` 输出形状逐字对齐 §3.1：skin 只控皮肤不上屏 / card_badge 6–12 字且专属 / subtitle 默认句 /
#      golden_quote ≤40 字且逐字来自他的原话池 / verdict_title == card_badge / insights 恰好 3 条各带 evidence；
#   ② 四套皮肤的**离线兜底**洞察各自 3 条、互相不同、不含皮肤名（空盘与极稀疏盘面各测一遍）；
#   ③ 产物字符串 0 命中 §3.2 的 20 个禁用词（旧 15 + v4.2 新增 5）；
#   ④ 卡 1 只讲总 Token / 读·写比例 / 折合官方 API 价，「缓存省下」与「无缓存原价」一个字都不上屏；
#   ⑤ `FamiliarContext` 是软依赖：给了就改变产物（护栏③ 遗忘词把金句整句拿掉），None / 垃圾对象一律不炸。
#
# 口径：夹具全部手写（形状照 CONTRACT §1 / §5，另加 §6.2 需要的 prompt_pool），
# 不读真实 $HOME、不联网、不调真实模型；禁用词表**照契约另抄一份**（不 import angles.BANNED），
# 否则删掉模块里一条黑名单就等于删掉一条测试。
from __future__ import annotations

import json
import re

import pytest

from pam.annual_report import angles, narrative
from pam.annual_report.types import human_tokens, human_usd, pct

SKINS = ("diagnosis", "roast", "hype", "magazine")
SUBTITLE = "你的 2026 AI 年度侧写"

# §3.2 全量禁用词：旧 15 条 + v4.2 新增 5 条（损友锐评 / 离谱夸夸榜 / 《人物》侧写 / 年度确诊单 / 会话）
FORBIDDEN = (
    "AI 分身", "数字分身", "热敏小票", "跨平台武器库", "武器库", "邮票", "指挥句式",
    "含估算来源", "含代理价", "置信度", "硅谷 VC", "VC 尽调", "深夜咨询师", "确诊病历体", "Bonjour",
    "损友锐评", "离谱夸夸榜", "《人物》侧写", "年度确诊单", "会话",
)
# 四套皮肤的名字（英文）与它们旧的中文叫法：§3.1 说它们只控视觉，绝不上屏
SKIN_WORDS_EN = ("diagnosis", "roast", "hype", "magazine")
SKIN_WORDS_ZH = ("确诊", "锐评", "夸夸", "侧写", "损友", "病历", "人物志")
GUSHING = ("感谢不平凡的你", "致敬努力的自己", "未来的你会感谢", "活成自己喜欢的样子", "你值得拥有")


def _flex(word: str) -> re.Pattern[str]:
    """禁用词 → 正则：词内空格可有可无、英文不分大小写（与 ops/ci/check_annual_words.py 同一把尺子）。"""
    return re.compile(r"\s*".join(re.escape(piece) for piece in word.split()), re.IGNORECASE)


FORBIDDEN_RE = tuple((word, _flex(word)) for word in FORBIDDEN)


def banned_hits(text: object) -> list[str]:
    """一段文案命中的禁用词（空列表 = 干净）。"""
    raw = str(text or "")
    return [word for word, pattern in FORBIDDEN_RE if pattern.search(raw)]


# ---------------------------------------------------------------- 夹具
def census_full() -> dict:
    """一份「什么都有」的盘面：三个事实轴（节律 / 工具 / 账目）都能落地，另有原话池。"""
    return {
        "schema": "pam.annual_report.census/1", "year": 2026, "timezone": "Asia/Shanghai",
        "language": "zh", "generated_at": "2026-12-16T12:00:00+08:00", "empty": False,
        "scan": {"agents": ["Claude Code", "Codex"], "files": 812, "sessions": 9_000, "bytes": 12_345_678,
                 "elapsed_ms": 4321, "estimated_sessions": 0, "estimated_share": 0.0},
        "tokens": {"input": 9_800_000, "cached_input": 2_200_000_000, "cache_write": 240_000_000,
                   "output": 10_000_000, "total": 114_700_000_000,
                   "input_ratio": 0.0027, "output_ratio": 0.0009, "cache_hit_ratio": 0.889},
        "cost": {"usd": 153_847.0, "cache_savings_usd": 412_964.0, "raw_cost_usd": 566_811.0,
                 "currency": "USD", "by_model": []},
        "sessions": {"human": 68, "spawned": 1_200, "total": 9_000, "with_usage": 9_000, "estimated": 0},
        "agents": [
            {"id": "claude-code", "name": "Claude Code", "sessions": 5_200, "human": 260},
            {"id": "codex", "name": "Codex", "sessions": 2_400, "human": 120},
        ],
        "models": [{"id": "claude-opus-4-5", "name": "Claude Opus 4.5", "sessions": 5_400, "share": 0.62}],
        "projects": {"count": 12, "top": [{"name": "Familiar", "sessions": 300, "tokens": 1_200_000_000}]},
        "channels": [],
        "activity": {
            "days_active": 200, "streak_days": 22, "longest_session_minutes": 182,
            "busiest_day": {"date": "2026-03-02", "tokens": 123_456_789, "turns": 45, "sessions": 120,
                            "project": "Familiar", "agents": ["codex"]},
            "latest_night": {"date": "2026-12-08", "local_time": "04:25", "agent": "Codex",
                             "project": "Familiar", "text": "显存又爆了，这个 b 站视频先放一边"},
            "night_share": 0.177, "night_sessions": 1_593, "weekend_share": 0.12, "weekend_days": 20,
            "median_active_day_sessions": 9, "subagent_ratio": 0.1333,
            "heatmap": [{"date": "2026-03-02", "tokens": 100, "sessions": 120}], "hourly": [0] * 24,
        },
        "keywords": {"top": [{"word": "Familiar", "count": 120}], "phrases": []},
        "archetype": {}, "badges": [], "privacy": {"redactions": 0, "masked_projects": 0}, "notes": [],
        "prompt_pool": ["显存又爆了，这个 b 站视频先放一边",
                        "帮我把这个爬虫改成异步的，别再阻塞了",
                        "年终总结的图画得好看一点，别太像报表"],
    }


def census_thin() -> dict:
    """极稀疏盘面：三条事实轴一格数字都没有，只能走「备用句」那一档（每皮肤 3 句互不相同）。"""
    return {
        "year": 2026, "empty": False,
        "tokens": {"total": 0, "input_ratio": 0.0, "output_ratio": 0.0, "cache_hit_ratio": 0.0},
        "cost": {"usd": 0.0, "cache_savings_usd": 0.0, "raw_cost_usd": 0.0},
        "sessions": {"total": 42, "human": 42, "spawned": 0},
        "agents": [], "models": [], "projects": {"count": 0, "top": []}, "channels": [],
        "activity": {"days_active": 0, "streak_days": 0, "night_share": 0.0, "night_sessions": 0,
                     "weekend_share": 0.0, "weekend_days": 0, "latest_night": None, "busiest_day": None,
                     "median_active_day_sessions": 0},
        "keywords": {"top": []}, "archetype": {}, "badges": [], "prompt_pool": [],
    }


def census_empty() -> dict:
    """空盘：census 形状完整但每个数字都是 0（§0 铁律 2：零值一律不上屏）。"""
    census = census_full()
    census["empty"] = True
    census["tokens"] = {"input": 0, "cached_input": 0, "cache_write": 0, "output": 0, "total": 0,
                        "input_ratio": 0.0, "output_ratio": 0.0, "cache_hit_ratio": 0.0}
    census["cost"] = {"usd": 0.0, "cache_savings_usd": 0.0, "raw_cost_usd": 0.0, "currency": "USD",
                      "by_model": []}
    census["sessions"] = {"human": 0, "spawned": 0, "total": 0, "with_usage": 0, "estimated": 0}
    census["agents"] = []
    census["models"] = []
    census["projects"] = {"count": 0, "top": []}
    census["activity"] = {"days_active": 0, "streak_days": 0, "night_share": 0.0, "night_sessions": 0,
                          "weekend_share": 0.0, "weekend_days": 0, "latest_night": None,
                          "busiest_day": None, "median_active_day_sessions": 0}
    census["keywords"] = {"top": []}
    census["prompt_pool"] = []
    return census


def quote_pool(census: dict) -> tuple[str, ...]:
    """他自己留下的原话（金句的唯一合法来源）：prompt_pool + 凌晨那句，都按空白归一后比对。"""
    pool = [" ".join(str(item).split()) for item in census.get("prompt_pool") or []]
    latest = (census.get("activity") or {}).get("latest_night")
    if isinstance(latest, dict) and latest.get("text"):
        pool.append(" ".join(str(latest["text"]).split()))
    return tuple(pool)


def product_texts(doc: dict) -> dict[str, str]:
    """angles 产物里所有会出现在屏幕上的字符串（skin / angle / engine 这类机器字段不算）。"""
    rows = {
        "card_badge": str(doc.get("card_badge") or ""),
        "subtitle": str(doc.get("subtitle") or ""),
        "golden_quote": str(doc.get("golden_quote") or ""),
        "verdict_title": str(doc.get("verdict_title") or ""),
        "angle_title": str(doc.get("angle_title") or ""),
    }
    for index, item in enumerate(doc.get("insights") or []):
        rows[f"insights[{index}]"] = str((item or {}).get("text") or "")
    return rows


def assert_shape(doc: dict, skin: str) -> None:
    """§3.1 的输出形状（四个皮肤共用同一份断言，一个字都不放宽）。"""
    assert isinstance(doc, dict)
    for key in ("skin", "card_badge", "subtitle", "golden_quote", "verdict_title", "insights"):
        assert key in doc, f"产物缺字段 {key}"
    assert doc["skin"] == skin
    assert doc["angle"] == skin, "angle 是 skin 的兼容副本"

    badge = doc["card_badge"]
    assert isinstance(badge, str) and badge.strip() == badge
    assert 6 <= len(badge) <= 12, f"card_badge 必须是 6–12 字：{badge!r}"
    assert badge == doc["verdict_title"], "verdict_title 必须与 card_badge 逐字相同"
    assert badge == doc["angle_title"] or doc["angle_title"] == doc["subtitle"]

    assert doc["subtitle"] == SUBTITLE

    quote = doc["golden_quote"]
    assert isinstance(quote, str)
    assert len(quote) <= angles.QUOTE_MAX, f"golden_quote 超过 40 字：{quote!r}"

    insights = doc["insights"]
    assert isinstance(insights, list) and len(insights) == angles.INSIGHT_COUNT, "insights 必须恰好 3 条"
    texts: set[str] = set()
    for row in insights:
        assert isinstance(row, dict) and set(row) == {"text", "evidence"}
        text = row["text"]
        assert isinstance(text, str) and text.strip()
        assert len(text) <= angles.INSIGHT_CAP
        assert isinstance(row["evidence"], list)
        assert text not in texts, "三条 insight 不许雷同"
        texts.add(text)
    assert doc.get("engine") in ("offline", "llm")


# ---------------------------------------------------------------- ① 形状
@pytest.mark.parametrize("skin", SKINS)
def test_offline_shape_matches_contract(skin: str) -> None:
    """四套皮肤的确定性兜底逐字段对齐 §3.1。"""
    census = census_full()
    doc = angles.build(census, skin)
    assert_shape(doc, skin)
    assert doc["engine"] == "offline"
    # 每条 insight 的 evidence 都得落在 narrative.evidence_index 的白名单里（同一份证据语义，别另立一套）
    allowed = narrative.evidence_index(census)
    for row in doc["insights"]:
        assert row["evidence"], "非空盘面的每条 insight 都得能回指 census"
        assert set(row["evidence"]) <= allowed, f"evidence 不在白名单：{row['evidence']}"


@pytest.mark.parametrize("skin", SKINS)
def test_empty_census_keeps_shape(skin: str) -> None:
    """空盘也必须是同一份形状：3 条诚实短句、6–12 字称号、金句留空（没有原话就不编）。"""
    doc = angles.build(census_empty(), skin)
    assert_shape(doc, skin)
    assert doc["golden_quote"] == "", "空盘没有原话可引，金句必须是空串"
    assert "0" not in " ".join(row["text"] for row in doc["insights"]), "零值不许上屏"


@pytest.mark.parametrize("skin", SKINS)
def test_golden_quote_is_his_own_words(skin: str) -> None:
    """金句 ≤40 字，且逐字来自 prompt_pool / 凌晨那句（找不到就空串，绝不写一句「金句」）。"""
    census = census_full()
    doc = angles.build(census, skin)
    quote = doc["golden_quote"]
    assert quote, "这份夹具里有原话，金句不该是空的"
    assert len(quote) <= 40
    pool = quote_pool(census)
    assert any(quote in entry for entry in pool), f"金句不在原话池里：{quote!r}"


@pytest.mark.parametrize("skin", SKINS)
def test_skin_name_never_on_screen(skin: str) -> None:
    """skin 只控视觉：四套皮肤名（英文 / 旧中文叫法）一个都不许出现在称号与短评里。"""
    doc = angles.build(census_full(), skin)
    rows = product_texts(doc)
    # 副标题是契约原文「你的 2026 AI 年度侧写」，其中「侧写」属于契约指定用语，不在此列
    for slot, text in rows.items():
        low = text.lower()
        for word in SKIN_WORDS_EN:
            assert word not in low, f"{slot} 泄了皮肤名 {word}：{text!r}"
    for slot in ("card_badge", "verdict_title", "insights[0]", "insights[1]", "insights[2]"):
        for word in SKIN_WORDS_ZH:
            assert word not in rows[slot], f"{slot} 泄了皮肤旧叫法 {word}：{rows[slot]!r}"
    for word in GUSHING:
        assert all(word not in text for text in rows.values()), f"鸡汤回流：{word}"


# ---------------------------------------------------------------- ② 四套皮肤的兜底洞察
def test_offline_insights_differ_across_skins() -> None:
    """极稀疏盘面走「备用句」那一档：每套皮肤 3 条，12 条两两不同，且都不含皮肤名。"""
    census = census_thin()
    seen: dict[str, str] = {}
    for skin in SKINS:
        doc = angles.build(census, skin)
        assert_shape(doc, skin)
        texts = [row["text"] for row in doc["insights"]]
        assert len(set(texts)) == 3, f"{skin} 的三条 insight 有重复：{texts}"
        for text in texts:
            assert not any(word in text for word in SKIN_WORDS_ZH), f"{skin} 的备用句含皮肤名：{text!r}"
            assert not any(word.lower() in text.lower() for word in SKIN_WORDS_EN)
            assert text not in seen, f"{skin} 与 {seen[text]} 撞了同一句：{text!r}"
            seen[text] = skin
    assert len(seen) == len(SKINS) * angles.INSIGHT_COUNT


def test_four_skins_all_reachable_and_distinct() -> None:
    """四套皮肤在同一份盘面上都能出卡，且洞察各说各的（皮肤只改语气外壳，不改事实）。"""
    census = census_full()
    texts: list[str] = []
    for skin in SKINS:
        doc = angles.build(census, skin)
        texts.extend(row["text"] for row in doc["insights"])
    assert len(set(texts)) == len(SKINS) * angles.INSIGHT_COUNT


# ---------------------------------------------------------------- ③ 禁用词 0 命中
@pytest.mark.parametrize("skin", SKINS)
def test_product_text_hits_no_banned_word(skin: str) -> None:
    """§3.2 全量 20 个禁用词：视角产物的每个上屏字段都得 0 命中。"""
    for census in (census_full(), census_thin(), census_empty()):
        doc = angles.build(census, skin)
        for slot, text in product_texts(doc).items():
            hits = banned_hits(text)
            assert not hits, f"{slot} 命中禁用词 {hits}：{text!r}"


@pytest.mark.parametrize("lang", ("zh", "en"))
def test_narrative_product_hits_no_banned_word(lang: str) -> None:
    """叙事五屏（含标签卡与迷你底条）同样 0 命中；键名路径也一个都不许漏。"""
    census = census_full()
    story = narrative.offline(census, lang=lang)
    rows = narrative.public_texts(story)
    assert rows, "叙事产物不该是空的"
    for slot, text in rows.items():
        hits = banned_hits(text)
        assert not hits, f"{slot} 命中禁用词 {hits}：{text!r}"
    assert narrative.self_check(story) == []


# ---------------------------------------------------------------- ④ 卡 1 的三项指标
@pytest.mark.parametrize("builder", ("offline", "build"))
def test_card1_three_metrics_and_no_cache_savings(builder: str) -> None:
    """卡 1 只讲总 Token / 读·写比例 / 折合官方 API 价；缓存省下的钱与无缓存原价一个字都不上屏。"""
    census = census_full()
    story = narrative.offline(census) if builder == "offline" else narrative.build(census)
    p1 = story["p1"]
    assert human_tokens(census["tokens"]["total"]) in p1["headline"], "总 Token 要在标题里"
    assert pct(census["tokens"]["input_ratio"]) in p1["input_line"], "读的比例要在"
    assert pct(census["tokens"]["output_ratio"]) in p1["output_line"], "写的比例要在"
    assert human_usd(census["cost"]["usd"]) in p1["bill_note"], "折合官方 API 价要在"

    savings = human_usd(census["cost"]["cache_savings_usd"])
    raw = human_usd(census["cost"]["raw_cost_usd"])
    joined = " ".join(str(value or "") for value in p1.values())
    for banned in (savings, raw, "省下", "原价"):
        assert banned not in joined, f"卡 1 还在展示缓存省钱（{banned}）：{joined!r}"


def test_card1_llm_savings_sentence_is_replaced() -> None:
    """模型照旧模板写「无缓存原价…缓存替你省下…」：数字对得上 census，锚定拦不住，必须由省钱口径换掉。"""
    census = census_full()
    payload = {
        "lang": "zh",
        "p1": {"headline": "2026，你在 2 个 AI Agent 上一共烧了 114.70B Token",
               "input_line": "0.3% 都在读上下文，其中 88.9% 命中缓存",
               "output_line": "真正写出来的只有 0.1%",
               "bill_note": (f"无缓存原价约 {human_usd(census['cost']['raw_cost_usd'])}，"
                             f"缓存替你省下 {human_usd(census['cost']['cache_savings_usd'])}，"
                             f"折合实估 {human_usd(census['cost']['usd'])}")},
        "p2": {}, "p3": {}, "p4": {},
    }
    story = narrative.build(census, call=lambda _prompt, **_kwargs: json.dumps(payload, ensure_ascii=False))
    assert "p1.bill_note" in story["dropped"], "省钱那一句必须被换掉并记账"
    bill = story["p1"]["bill_note"]
    assert "省下" not in bill and "原价" not in bill
    assert human_usd(census["cost"]["usd"]) in bill, "换掉之后仍然要报折合官方 API 价"


# ---------------------------------------------------------------- ⑤ FamiliarContext 软依赖
def _context():
    """真的 `FamiliarContext`（§6.2）：模块不在就跳过这条集成断言。"""
    module = pytest.importorskip("pam.annual_report.familiar_context")
    return module.FamiliarContext(
        projects=({"name": "年度报告重写", "source": "goal"},),
        goals=("把年度报告做完",),
        portrait={"习惯": ["早上写代码"]},
        claims=("他说要早睡",),
    )


@pytest.mark.parametrize("skin", SKINS)
def test_familiar_context_changes_the_product(skin: str) -> None:
    """给了画像就吃画像：同样 census 下产物必须与「没有画像」时不同，且形状照样成立。"""
    census = census_full()
    plain = angles.build(census, skin)
    with_ctx = angles.build(census, skin, context=_context())
    assert_shape(with_ctx, skin)
    assert product_texts(with_ctx) != product_texts(plain), "注入了 FamiliarContext，产物却一字未变"
    for slot, text in product_texts(with_ctx).items():
        assert not banned_hits(text), f"{slot} 命中禁用词：{text!r}"


def test_familiar_context_soft_dependency_never_raises() -> None:
    """None / 空上下文 / 垃圾对象：一律退纯 census 口径，不抛。"""
    census = census_full()
    baseline = product_texts(angles.build(census, "magazine"))
    for context in (None, object(), "not-a-context", 42):
        assert product_texts(angles.build(census, "magazine", context=context)) == baseline


def test_forgotten_terms_are_scrubbed_from_the_quote() -> None:
    """§6.2 护栏③：`forget_block` 词条命中的原话整句不进池，金句只能换成另一句还在的原话。"""
    module = pytest.importorskip("pam.annual_report.familiar_context")
    census = census_full()
    before = angles.build(census, "magazine")["golden_quote"]
    assert "显存" in before
    context = module.FamiliarContext(forgotten=("显存",))
    after = angles.build(census, "magazine", context=context)
    assert "显存" not in after["golden_quote"], "遗忘词命中的原话仍然被引成金句"
    assert after["golden_quote"], "池里还有别的原话，不该直接留空"
    assert any(after["golden_quote"] in entry for entry in quote_pool(census))


# ---------------------------------------------------------------- ⑥ 模型垃圾 / 挂掉
def _forged_payload() -> dict:
    """一份「看起来像 JSON、其实全过不了闸」的回包：称号 2 字、金句编的、洞察编数字。"""
    return {
        "card_badge": "确诊",
        "golden_quote": "我这一年过得非常充实且有意义",
        "insights": [{"text": "全年 999 天在干活", "evidence": ["activity.days_active"]} for _ in range(3)],
    }


@pytest.mark.parametrize("mode", ("garbage", "raises", "forged", "empty"))
def test_llm_junk_still_returns_contract_shape(mode: str) -> None:
    """模型写垃圾 / 直接抛 / 编数字 / 回空：产物形状一步都不许退。"""
    census = census_full()

    def call(_prompt: str, **_kwargs):
        if mode == "raises":
            raise RuntimeError("模型挂了")
        if mode == "garbage":
            return "抱歉，我不能……"
        if mode == "empty":
            return ""
        return _forged_payload()

    doc = angles.build(census, "roast", call=call)
    assert_shape(doc, "roast")
    assert doc["engine"] == "offline", "一句都没被采信时必须整份退回确定性模板"
    assert doc["golden_quote"] and doc["card_badge"] != _forged_payload()["card_badge"]
    allowed = narrative.evidence_index(census)
    for row in doc["insights"]:
        assert set(row["evidence"]) <= allowed


def test_llm_partial_payload_is_stitched_sentence_by_sentence() -> None:
    """模型只写对一部分：过闸的那几句采用，其余换兜底；verdict_title 跟着 card_badge 走。"""
    census = census_full()
    payload = {
        "card_badge": "凌晨 04:25 常驻",
        "golden_quote": "这不是他的原话，编的",
        "insights": [{"text": "全年 200 天有记录", "evidence": ["activity.days_active"]},
                     {"text": "全年 999 天在干活", "evidence": ["activity.days_active"]},
                     {"text": "账单这一栏我不说", "evidence": []}],
    }
    doc = angles.build(census, "diagnosis", call=lambda _prompt, **_kwargs: json.dumps(
        payload, ensure_ascii=False))
    assert_shape(doc, "diagnosis")
    assert doc["engine"] == "llm"
    assert doc["card_badge"] == "凌晨 04:25 常驻"
    assert doc["verdict_title"] == doc["card_badge"]
    assert doc["insights"][0]["text"] == "全年 200 天有记录", "过闸的第一句该被采用"
    assert doc["insights"][0]["evidence"] == ["activity.days_active"]
    assert doc["golden_quote"] != payload["golden_quote"], "编出来的金句不许上屏"


# ---------------------------------------------------------------- ⑦ 提示词（P1–P4 那一份）
def test_narrative_prompt_renders_and_carries_v42_rules() -> None:
    """`narrative.prompt()` 能渲染（v5.0 改名后曾漏 `_ANGLE_LABELS` 直接 NameError），且带上 v4.2 的口径。"""
    census = census_full()
    text = narrative.prompt(census, "zh", angle="roast")
    assert text and "{{" not in text, "提示词里有没被渲染的占位符"
    for key in ("p1", "p2", "p3", "p4", "p5"):
        assert key in text
    assert "angles.py" in text and "不归你写" in text, "P5 的归属要写给模型"
    # §3.2：卡 1 只讲三件事，禁用词表要把 v4.2 新增的五个词也列出来
    assert "只写折合官方 API 价" in text, "卡 1 的钱那一栏只许写折合官方 API 价"
    for word in ("损友锐评", "离谱夸夸榜", "《人物》侧写", "年度确诊单", "会话"):
        assert word in text, f"禁用词表里少了 v4.2 新增的 {word}"


def test_angles_prompt_only_carries_this_skin_rules() -> None:
    """四段语气规范都在文件里，但只有本次那一段交给模型（混着写语气一定糊）。"""
    census = census_full()
    for skin in SKINS:
        text = angles.prompt(census, skin)
        assert "{{" not in text
        assert skin in text
        for other in SKINS:
            if other == skin:
                continue
            assert f"<!-- skin:{other} -->" not in text, f"{skin} 的提示词里带了 {other} 的规范块"
