# 计价层（WP-A1）：价目快照完整性 + 模型规范化 + 四维计费 + 缓存省钱 + 长上下文阶梯 + service_tier + 覆盖深合并。
#
# 盯的是 CONTRACT §3 的三件事：
#   ① 快照里真的有 130+ 条价、覆盖清单里点名的模型一条不缺，且没有编出来的价（cache_write 一律 input × 1.25 兜底）；
#   ② `normalize_model` 能把各家会话里五花八门的模型名（路由前缀 / 日期后缀 / 别名 / 兜底前缀）收敛成同一 id；
#   ③ 计费公式严格照抄：四维相加、缓存省钱按「缓存读价 vs input 价」、长上下文按 input + cached_input > threshold、
#      service_tier 四档（显式 priority 价优先，否则 ×2 / ×6 / ×0.5）。
# 断言里的期望值都是从快照与契约公式手算出来的定值，不是「跑一遍看看」。
from __future__ import annotations

import json
import logging

import pytest

from pam.annual_report.pricing import (
    DEFAULT_PRICE,
    PRICE_BOOK_PATH,
    Price,
    PriceBook,
    breakdown,
    cache_savings,
    cost,
    normalize_model,
)
from pam.annual_report.types import Usage

# 一份「像真的」四维用量：input 已扣掉缓存读（CONTRACT §2 口径），output 含 reasoning。
SAMPLE = Usage(input=1_000_000, cached_input=2_000_000, cache_write=400_000, output=100_000)

# 覆盖清单（CONTRACT §3.1 末段点名必须有的模型）：canonical id → 展示名。
REQUIRED_MODELS = [
    ("gpt-6.1", "GPT-6.1"),
    ("gpt-6", "GPT-6"),
    ("gpt-5.6", "GPT-5.6"),
    ("gpt-5.5", "GPT-5.5"),
    ("gpt-5.4", "GPT-5.4"),
    ("gpt-5.3-codex", "GPT-5.3 Codex"),
    ("gpt-5.2", "GPT-5.2"),
    ("gpt-5.1", "GPT-5.1"),
    ("gpt-5", "GPT-5"),
    ("claude-opus-4-8", "Claude Opus 4.8"),
    ("claude-opus-4-7", "Claude Opus 4.7"),
    ("claude-opus-4-6", "Claude Opus 4.6"),
    ("claude-opus-4-5", "Claude Opus 4.5"),
    ("claude-sonnet-5", "Claude Sonnet 5"),
    ("claude-sonnet-4-6", "Claude Sonnet 4.6"),
    ("claude-sonnet-4-5", "Claude Sonnet 4.5"),
    ("claude-haiku-4-5", "Claude Haiku 4.5"),
    ("claude-fable-5", "Claude Fable 5"),
    ("claude-mythos-5", "Claude Mythos 5"),
    ("gemini-3.5-flash", "Gemini 3.5 Flash"),
    ("gemini-3.1-pro", "Gemini 3.1 Pro Preview"),
    ("gemini-3.1-flash-lite", "Gemini 3.1 Flash Lite"),
    ("gemini-3-pro", "Gemini 3 Pro Preview"),
    ("gemini-3-flash", "Gemini 3 Flash Preview"),
    ("gemini-2.5-pro", "Gemini 2.5 Pro"),
    ("gemini-2.5-flash", "Gemini 2.5 Flash"),
    ("deepseek-v4-pro", "DeepSeek V4 Pro"),
    ("deepseek-v4-flash", "DeepSeek V4 Flash"),
    ("deepseek-v3.2", "DeepSeek V3.2"),
    ("deepseek-r1", "DeepSeek R1"),
    ("grok-4.7", "Grok 4.7"),
    ("grok-4.3", "Grok 4.3"),
    ("grok-4.20", "Grok 4.20"),
    ("kimi-k2.7-code", "Kimi K2.7 Code"),
    ("kimi-k2.6", "Kimi K2.6"),
    ("kimi-k2.5", "Kimi K2.5"),
    ("qwen3.7-max", "Qwen3.7 Max"),
    ("qwen3.7-plus", "Qwen3.7 Plus"),
    ("qwen3.6-plus", "Qwen3.6 Plus"),
    ("qwen3.5-plus", "Qwen3.5 Plus"),
    ("qwen3-coder-plus", "Qwen3 Coder Plus"),
    ("glm-5.2", "GLM-5.2"),
    ("glm-5.1", "GLM-5.1"),
    ("glm-5", "GLM-5"),
    ("minimax-m3", "MiniMax M3"),
    ("minimax-m2.7", "MiniMax M2.7"),
    ("doubao-seed-2-1-pro", "Doubao Seed 2.1 Pro"),
    ("doubao-seed-2-0-code", "Doubao Seed 2.0 Code"),
]


@pytest.fixture(scope="module")
def book() -> PriceBook:
    """内置快照（不套用户覆盖：断言必须可复现）。"""
    return PriceBook.load(with_override=False)


# ---------------------------------------------------------------- 快照完整性

def test_price_book_has_enough_models(book: PriceBook) -> None:
    """契约要求不少于 130 条；两处源合并去重后应该明显多于此。"""
    assert len(book) >= 130
    assert len(book.models) == len(book.canonical_ids())


def test_price_book_meta(book: PriceBook) -> None:
    """内部实例保留 schema / currency / as_of / source，公开 snapshot 只暴露 currency / as_of。"""
    assert book.schema == "pam.annual_report.price_book/1"
    assert book.currency == "USD"
    assert book.as_of == "2026-12-16"
    assert "cockpit" in book.source and "cc-switch" in book.source
    assert book.snapshot() == {"currency": "USD", "as_of": "2026-12-16"}


def test_price_book_entry_shape() -> None:
    """每一条都要有四维价与展示名 / 厂牌；不许出现负价或空名字（生数据要能直接渲染）。"""
    raw = json.loads(PRICE_BOOK_PATH.read_text(encoding="utf-8"))
    assert len(raw["models"]) >= 130
    for model_id, entry in raw["models"].items():
        for key in ("name", "provider", "input", "cached_input", "cache_write", "output"):
            assert key in entry, f"{model_id} 缺 {key}"
        assert entry["name"].strip(), f"{model_id} 展示名为空"
        assert entry["provider"].strip(), f"{model_id} 厂牌为空"
        for key in ("input", "cached_input", "cache_write", "output"):
            assert isinstance(entry[key], (int, float)), f"{model_id}.{key} 不是数字"
            assert entry[key] >= 0, f"{model_id}.{key} 是负价"


def test_cache_write_defaults_to_input_times_1_25() -> None:
    """缓存写没有显式价时按 input × 1.25；抽查非 Claude 的几条（Claude 行显式价本来也等于 1.25×）。"""
    raw = json.loads(PRICE_BOOK_PATH.read_text(encoding="utf-8"))
    for model_id in ("gpt-6.1-sol", "gpt-5.6", "gpt-5.2-codex", "gemini-3.5-flash",
                     "grok-4.7", "deepseek-v4-pro", "glm-5", "minimax-m3"):
        entry = raw["models"][model_id]
        assert entry["cache_write"] == pytest.approx(entry["input"] * 1.25), model_id


@pytest.mark.parametrize("model_id, display_name", REQUIRED_MODELS, ids=[m for m, _ in REQUIRED_MODELS])
def test_required_models_present(book: PriceBook, model_id: str, display_name: str) -> None:
    """覆盖清单逐条必须有，且能解析出正价的四维。"""
    assert model_id in book.models, f"缺 {model_id}"
    entry = book.models[model_id]
    assert entry["name"] == display_name
    canonical, price = book.resolve(model_id)
    assert canonical == model_id
    assert price.input > 0 and price.output > 0
    assert price.cached_input <= price.input  # 缓存读不该比全价输入还贵


# ---------------------------------------------------------------- 规范化

@pytest.mark.parametrize(
    "raw, expected",
    [
        # 路由 / 厂牌前缀（叠几层也剥干净）
        ("cpa/gpt-5.6", "gpt-5.6"),
        ("openrouter/anthropic/claude-opus-4-8", "claude-opus-4-8"),
        ("openai/gpt-5.5", "gpt-5.5"),
        ("google/gemini-3.5-flash", "gemini-3.5-flash"),
        ("my-relay-7/gpt-5.6-luna", "gpt-5.6-luna"),
        ("anthropic.claude-3-5-sonnet-20241022", "claude-3-5-sonnet"),
        # 大小写 / 空白 / 下划线
        ("  Claude-Opus-4-8  ", "claude-opus-4-8"),
        ("deepseek_v4_pro", "deepseek-v4-pro"),
        # 日期后缀与版本戳
        ("claude-sonnet-4-5-20250929", "claude-sonnet-4-5"),
        ("claude-opus-4-6-20260206", "claude-opus-4-6"),
        ("gpt-5.6-2026-03-05", "gpt-5.6"),
        ("claude-3-5-sonnet-20241022-v1:0", "claude-3-5-sonnet"),
        ("gpt-5.2-codex@latest", "gpt-5.2-codex"),
        # 别名 / 拼写变体
        ("gpt5.4mini", "gpt-5.4-mini"),
        ("gpt5.4nano", "gpt-5.4-nano"),
        ("gpt-5.3codex", "gpt-5.3-codex"),
        ("kimi-k2.7-code", "kimi-k2.7-code"),
        ("gemini-3.5-pro-preview", "gemini-3.5-pro"),
        ("gemini-3.1-flash-lite-preview", "gemini-3.1-flash-lite"),
        ("grok-4.7-latest", "grok-4.7"),
        ("grok-4-7", "grok-4.7"),
        ("sonnet-4-5", "claude-sonnet-4-5"),
        # 认不出的原样返回（交给 resolve 记 warning + 兜底价）
        ("totally-made-up-9", "totally-made-up-9"),
        ("", ""),
    ],
)
def test_normalize_model(raw: str, expected: str) -> None:
    """规范化之后必须落成快照里的 id（或原样返回，绝不猜出一个假 id）。"""
    assert normalize_model(raw) == expected


def test_normalize_model_is_idempotent() -> None:
    """已经规范化的名字再走一遍不能再变（census 会对同一个模型反复调）。"""
    for raw in ("cpa/gpt-5.6", "openrouter/anthropic/claude-opus-4-8", "gpt5.4mini",
                "gemini-3.5-pro-preview", "claude-3-5-sonnet-20241022-v1:0", "grok-4-7"):
        once = normalize_model(raw)
        assert normalize_model(once) == once


def test_resolve_prefix_fallback(book: PriceBook) -> None:
    """前缀兜底：带后缀壳的名字落到官方档位（`gpt-6.1-terra-x` → `gpt-6.1-terra`）。"""
    canonical, price = book.resolve("gpt-6.1-terra-x")
    assert canonical == "gpt-6.1-terra"
    assert price == Price(input=1.0, cached_input=0.05, cache_write=1.25, output=5.0)
    # 更长的键优先：gpt-5.6-luna-high 不能落到 gpt-5.6
    assert book.resolve("gpt-5.6-luna-high")[0] == "gpt-5.6-luna"
    assert book.resolve("vendor-shell/some-gpt-5.6-sol-thing")[0] == "gpt-5.6-sol"


def test_resolve_roundtrip_for_required_models(book: PriceBook) -> None:
    """覆盖清单里的 id 直接 resolve 必须命中自己（不许跑到别的模型上）。"""
    for model_id, _ in REQUIRED_MODELS:
        assert book.resolve(model_id)[0] == model_id
        assert book.has(model_id)


def test_resolve_unknown_model_returns_zero_price(book: PriceBook, caplog) -> None:
    """v3.3 §8.2：查不到价给 ("unknown", 0 价) 并记一条 debug（不再回落 Sonnet 价、不刷 warning）。"""
    import logging

    with caplog.at_level(logging.DEBUG, logger="pam.annual_report.pricing"):
        canonical, price = book.resolve("mystery-model-9000")
    assert canonical == "unknown"
    assert price == DEFAULT_PRICE == Price(0.0, 0.0, 0.0, 0.0)
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
    assert len([r for r in caplog.records if r.levelno == logging.DEBUG]) == 1

def test_breakdown_four_dimensions() -> None:
    """四维各算各的，total 是四项之和（手算：5 + 1 + 2.5 + 2.5）。"""
    price = Price(input=5.0, cached_input=0.5, cache_write=6.25, output=25.0)
    parts = breakdown(SAMPLE, price)
    assert parts["input"] == pytest.approx(5.0)
    assert parts["cached_input"] == pytest.approx(1.0)
    assert parts["cache_write"] == pytest.approx(2.5)
    assert parts["output"] == pytest.approx(2.5)
    assert parts["total"] == pytest.approx(11.0)
    assert parts["total"] == pytest.approx(sum(parts[k] for k in ("input", "cached_input", "cache_write", "output")))


def test_cost_equals_breakdown_total(book: PriceBook) -> None:
    """cost() 与 breakdown().total 必须同源：census 用前者，渲染拆账用后者，对不上就是两套口径。"""
    _, price = book.resolve("claude-opus-4-8")
    assert cost(SAMPLE, price) == pytest.approx(breakdown(SAMPLE, price)["total"])
    # 手算：1M×5 + 2M×0.5 + 0.4M×6.25 + 0.1M×25 = 5 + 1 + 2.5 + 2.5 = 11.0
    assert cost(SAMPLE, price) == pytest.approx(11.0)


def test_cost_zero_usage_is_zero() -> None:
    """空会话（解析不到 usage）不该产生花费，也不该炸。"""
    assert cost(Usage(), DEFAULT_PRICE) == 0.0
    assert breakdown(Usage(), DEFAULT_PRICE)["total"] == 0.0


def test_cost_uses_effective_price_from_book(book: PriceBook) -> None:
    """走 book 的生效单价算钱：同一个用量在 priority 档必须更贵。"""
    standard = cost(SAMPLE, book.priced("gpt-5.6"))
    priority = cost(SAMPLE, book.priced("gpt-5.6", service_tier="priority"))
    assert standard == pytest.approx(4 + 0.8 + 2 + 2)  # 1M×4 + 2M×0.4 + 0.4M×5 + 0.1M×20 = 8.8
    assert priority > standard
    assert priority == pytest.approx(standard * 2)  # gpt-5.6 的显式 priority 价正好是标准价 ×2


def test_reasoning_does_not_double_bill(book: PriceBook) -> None:
    """reasoning 只用于展示（output 已含它），计费不许把 reasoning 再加一遍。"""
    _, price = book.resolve("claude-sonnet-5")
    plain = Usage(input=1000, output=500)
    with_reasoning = Usage(input=1000, output=500, reasoning=300)
    assert cost(plain, price) == cost(with_reasoning, price)


# ---------------------------------------------------------------- 缓存省钱

def test_cache_savings_formula(book: PriceBook) -> None:
    """Savings = cached × (input 价 − 缓存读价) / 1e6：1M 缓存读省 (3.0 − 0.3) = 2.7。"""
    _, price = book.resolve("claude-sonnet-5")
    usage = Usage(input=0, cached_input=1_000_000)
    assert cache_savings(usage, price) == pytest.approx(2.7)


def test_cache_savings_zero_without_cache_read(book: PriceBook) -> None:
    """没有缓存读就没有省钱。"""
    _, price = book.resolve("claude-opus-4-8")
    assert cache_savings(Usage(input=1_000_000, output=500_000), price) == 0.0


def test_cache_savings_is_zero_when_no_discount() -> None:
    """缓存读价与 input 价相同（不折扣）时不省钱，也不该变成负数。"""
    flat = Price(input=2.0, cached_input=2.0, cache_write=2.5, output=8.0)
    assert cache_savings(Usage(cached_input=5_000_000), flat) == 0.0


def test_cache_savings_scales_with_tier(book: PriceBook) -> None:
    """档位价越高，缓存读省下的绝对金额越大（渲染时要说清是「按本次实际单价省」）。"""
    usage = Usage(cached_input=1_000_000)
    standard = cache_savings(usage, book.priced("gpt-5.6"))
    priority = cache_savings(usage, book.priced("gpt-5.6", service_tier="priority"))
    assert standard == pytest.approx(3.6)  # 4.0 − 0.4
    assert priority == pytest.approx(7.2)  # 8.0 − 0.8


def test_savings_plus_paid_equals_full_price(book: PriceBook) -> None:
    """口径自检：缓存读实付 + 省下的 = 「按 input 全价算」，一分不差。"""
    _, price = book.resolve("claude-opus-4-8")
    usage = Usage(cached_input=3_000_000)
    paid = breakdown(usage, price)["cached_input"]
    full = usage.cached_input * price.input / 1_000_000
    assert paid + cache_savings(usage, price) == pytest.approx(full)


# ---------------------------------------------------------------- 长上下文阶梯

def test_long_context_openai_272k(book: PriceBook) -> None:
    """OpenAI 族 272k 档：input ×2 / cached ×2 / output ×1.5（缓存写跟 input 同倍数）。"""
    assert book.priced("gpt-5.6") == Price(input=4.0, cached_input=0.4, cache_write=5.0, output=20.0)
    assert book.priced("gpt-5.6", long_context=True) == Price(
        input=8.0, cached_input=0.8, cache_write=10.0, output=30.0)
    # gpt-6 族同样走 272k
    assert book.priced("gpt-6-astra", long_context=True) == Price(
        input=20.0, cached_input=2.0, cache_write=25.0, output=75.0)


def test_long_context_threshold_is_input_plus_cached(book: PriceBook) -> None:
    """阈值口径是 input + cached_input > 272000（等于阈值不算长上下文）。"""
    standard = Price(input=4.0, cached_input=0.4, cache_write=5.0, output=20.0)
    long = Price(input=8.0, cached_input=0.8, cache_write=10.0, output=30.0)
    assert book.price_for_usage("gpt-5.6", Usage(input=272_000)) == standard
    assert book.price_for_usage("gpt-5.6", Usage(input=200_000, cached_input=72_000)) == standard
    assert book.price_for_usage("gpt-5.6", Usage(input=200_000, cached_input=72_001)) == long
    assert book.price_for_usage("gpt-5.6", Usage(input=0, cached_input=272_001)) == long


def test_long_context_grok_200k_all_double(book: PriceBook) -> None:
    """grok-4.7 的档位是 200k 全价 ×2（input/cached/写/输出一起翻倍）。"""
    assert book.priced("grok-4.7") == Price(input=2.0, cached_input=0.5, cache_write=2.5, output=6.0)
    assert book.priced("grok-4.7", long_context=True) == Price(
        input=4.0, cached_input=1.0, cache_write=5.0, output=12.0)
    assert book.price_for_usage("grok-4.7", Usage(input=200_000)).input == pytest.approx(2.0)
    # 刚好卡在阈值上（199_999 + 1 = 200_000，不满足严格大于）仍是标准价
    assert book.price_for_usage("grok-4.7", Usage(input=199_999, cached_input=1)).input == pytest.approx(2.0)


def test_long_context_claude_family_200k(book: PriceBook) -> None:
    """Claude 4/5 族 >200k 走缺省乘数（input ×2 / cached ×2 / output ×1.5）。"""
    assert book.priced("claude-opus-4-8", long_context=True) == Price(
        input=10.0, cached_input=1.0, cache_write=12.5, output=37.5)
    assert book.priced("claude-sonnet-5", long_context=True).input == pytest.approx(6.0)
    assert book.price_for_usage("claude-opus-4-8", Usage(input=200_001)).output == pytest.approx(37.5)
    assert book.price_for_usage("claude-opus-4-8", Usage(input=200_000)).output == pytest.approx(25.0)


def test_long_context_absent_for_old_claude(book: PriceBook) -> None:
    """Claude 3.x 不在「Claude 4/5 族」里，长上下文开关对它无效。"""
    plain = book.priced("claude-3-5-sonnet")
    assert book.priced("claude-3-5-sonnet", long_context=True) == plain
    assert book.price_for_usage("claude-3-5-sonnet", Usage(input=500_000)) == plain


def test_long_context_composes_with_tier(book: PriceBook) -> None:
    """档位与长上下文是叠加的（cockpit：显式 priority 价再乘长上下文倍数）。"""
    assert book.priced("gpt-5.6", long_context=True, service_tier="priority") == Price(
        input=16.0, cached_input=1.6, cache_write=20.0, output=60.0)
    assert book.priced("gpt-5.6", long_context=True, service_tier="flex") == Price(
        input=4.0, cached_input=0.4, cache_write=5.0, output=15.0)


# ---------------------------------------------------------------- service_tier

def test_service_tier_four_levels(book: PriceBook) -> None:
    """四档乘数：standard 原价、priority（显式价）、ultrafast ×6、flex ×0.5。"""
    assert book.priced("gpt-5.6") == Price(input=4.0, cached_input=0.4, cache_write=5.0, output=20.0)
    assert book.priced("gpt-5.6", service_tier="standard") == book.priced("gpt-5.6")
    assert book.priced("gpt-5.6", service_tier="default") == book.priced("gpt-5.6")
    assert book.priced("gpt-5.6", service_tier="priority") == Price(
        input=8.0, cached_input=0.8, cache_write=10.0, output=40.0)
    assert book.priced("gpt-5.6", service_tier="ultrafast") == Price(
        input=24.0, cached_input=2.4, cache_write=30.0, output=120.0)
    assert book.priced("gpt-5.6", service_tier="flex") == Price(
        input=2.0, cached_input=0.2, cache_write=2.5, output=10.0)


def test_service_tier_priority_without_explicit_rates_doubles(book: PriceBook) -> None:
    """没有显式 priority 价就 ×2（Claude 全族都没有）。"""
    assert book.priced("claude-opus-4-8", service_tier="priority") == Price(
        input=10.0, cached_input=1.0, cache_write=12.5, output=50.0)
    # `fast` 是 priority 的同义词（cockpit 的 service_tier 归一）
    assert book.priced("claude-opus-4-8", service_tier="fast") == book.priced(
        "claude-opus-4-8", service_tier="priority")


def test_service_tier_unknown_value_is_standard(book: PriceBook) -> None:
    """认不出的 tier 按标准档算，绝不放大利器倍数。"""
    assert book.priced("gpt-5.6", service_tier="turbo-max") == book.priced("gpt-5.6")
    assert book.priced("gpt-5.6", service_tier="  ") == book.priced("gpt-5.6")


def test_price_is_frozen_value_object() -> None:
    """Price 是不可变值对象：同值相等、可直接比较、scaled 不改原对象。"""
    price = Price(input=1.0, cached_input=0.1, cache_write=1.25, output=2.0)
    assert price.scaled(2.0) == Price(input=2.0, cached_input=0.2, cache_write=2.5, output=4.0)
    assert price.input == 1.0
    assert price.scaled(1.0) is price
    assert price.as_dict()["cache_write"] == 1.25


# ---------------------------------------------------------------- 覆盖深合并

@pytest.fixture
def design_override(tmp_path):
    """把 design_dir 指到临时目录：覆盖价目落在 <design_dir>/policies/annual_price_book.json。"""
    from pam.base import design

    previous = design.design_dir()
    design_dir = tmp_path / "design"
    policies = design_dir / "policies"
    policies.mkdir(parents=True)
    design.configure(design_dir)
    try:
        yield policies
    finally:
        design.configure(previous)


def test_override_deep_merges_models(design_override, book: PriceBook) -> None:
    """覆盖文件只写要改的字段，其余字段与条目全部沿用内置快照（深合并，不是整条替换）。"""
    payload = {
        "as_of": "2026-12-16-override",
        "models": {
            "claude-opus-4-8": {"input": 9.0},
            "my-local-model": {"name": "My Local Model", "provider": "local",
                               "input": 1.0, "cached_input": 0.1, "output": 2.0},
        },
    }
    (design_override / "annual_price_book.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    merged = PriceBook.load()
    assert merged.override_path == design_override / "annual_price_book.json"
    assert merged.as_of == "2026-12-16-override"
    assert merged.currency == "USD"  # 没覆盖的顶层字段保留
    opus = merged.resolve("claude-opus-4-8")[1]
    assert opus.input == pytest.approx(9.0)
    assert opus.cached_input == pytest.approx(0.5)  # 深合并：没写的字段保留快照值
    assert opus.output == pytest.approx(25.0)
    assert opus.cache_write == pytest.approx(6.25)
    added = merged.resolve("my-local-model")[1]
    assert added.input == pytest.approx(1.0)
    assert added.cache_write == pytest.approx(1.25)  # 缺 cache_write 按 input × 1.25
    assert len(merged) == len(book) + 1


def test_override_deep_merges_nested_long_context(design_override) -> None:
    """嵌套字典也逐键合并：只改 output_mult，阈值与其它乘数保留。"""
    payload = {"models": {"gpt-5.6": {"long_context": {"output_mult": 4.0, "threshold": 100_000}}}}
    (design_override / "annual_price_book.json").write_text(json.dumps(payload), encoding="utf-8")

    merged = PriceBook.load()
    entry = merged.models["gpt-5.6"]
    assert entry["long_context"]["output_mult"] == 4.0
    assert entry["long_context"]["threshold"] == 100_000
    assert entry["long_context"]["input_mult"] == 2.0  # 内置值没被抹掉
    priced = merged.priced("gpt-5.6", long_context=True)
    assert priced.output == pytest.approx(80.0)  # 20 × 4
    assert priced.input == pytest.approx(8.0)  # 4 × 2
    # 阈值被覆盖到 100k：100_001 就该进长上下文档
    assert merged.price_for_usage("gpt-5.6", Usage(input=100_001)).output == pytest.approx(80.0)


def test_override_absent_when_design_dir_unset(book: PriceBook) -> None:
    """design_dir() 返回 None 时直接跳过覆盖（默认安装就是这个状态）。"""
    assert book.override_path is None
    assert PriceBook.load().override_path is None


def test_explicit_path_skips_override_by_default(design_override, tmp_path) -> None:
    """显式给 path 时默认不套覆盖（临时快照可复现）；要覆盖就显式传 with_override=True。"""
    (design_override / "annual_price_book.json").write_text(
        json.dumps({"models": {"claude-opus-4-8": {"input": 9.0}}}), encoding="utf-8")
    plain = PriceBook.load(with_override=False)
    assert plain.override_path is None
    assert plain.resolve("claude-opus-4-8")[1].input == pytest.approx(5.0)
    forced = PriceBook.load(with_override=True)
    assert forced.resolve("claude-opus-4-8")[1].input == pytest.approx(9.0)
    # 自造一份最小快照：显式 path 只读它，不碰内置表
    tiny = tmp_path / "tiny.json"
    tiny.write_text(json.dumps({"models": {"only-model": {"name": "Only", "provider": "test",
                                                          "input": 7.0, "cached_input": 0.7,
                                                          "cache_write": 8.75, "output": 14.0}}}),
                    encoding="utf-8")
    loaded = PriceBook.load(tiny)
    assert len(loaded) == 1
    assert loaded.resolve("only-model")[1].input == pytest.approx(7.0)
    assert loaded.resolve("gpt-5.6")[1] == DEFAULT_PRICE  # 内置条目不在，走兜底价


def test_override_broken_json_is_ignored(design_override, caplog: pytest.LogCaptureFixture) -> None:
    """覆盖文件写坏了按内置快照算，并记一条 warning（绝不因为用户改坏配置就崩掉年终总结）。"""
    (design_override / "annual_price_book.json").write_text("{ not json", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="pam.annual_report.pricing"):
        loaded = PriceBook.load()
    assert loaded.override_path is None
    assert loaded.resolve("claude-opus-4-8")[1].input == pytest.approx(5.0)
    assert any("覆盖价目读不了" in record.message for record in caplog.records)
