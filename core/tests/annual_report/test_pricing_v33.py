# 计价层 v3.3 §8.2：未知模型 0 价（不再回落 Claude Sonnet 的 3 / 15）+ 同族代理价 + census 过滤用的
# is_priced / is_proxied 真值表。
#
# 盯的三件事：
#   ① 查不到价的模型：resolve() 给 ("unknown", Price(0,0,0,0))，priced() / price_for_usage() 同步走 0 价，
#      账单 usd == 0.0，且只记一条 debug（真实盘面几千次，不许刷 warning）；
#   ② 价目里 source == "family-proxy" 的同族代理条目仍然按代理价正常计价：resolve() 返回自己的 canonical id
#      （不是 "unknown"），usd > 0，is_proxied() 为 True；
#   ③ is_priced / is_proxied 的取值决定了 cost.by_model 里谁能进榜：查不到价的进不去，代理价进得去。
from __future__ import annotations

import logging

import pytest

from pam.annual_report.pricing import (
    PROXY_SOURCE,
    UNKNOWN_MODEL_ID,
    UNKNOWN_PRICE,
    Price,
    PriceBook,
    breakdown,
    cache_savings,
    cost,
    normalize_model,
)
from pam.annual_report.types import Usage

# 同一份「像真的」四维用量（口径同 test_pricing.py：input 已扣掉缓存读，output 含 reasoning）。
SAMPLE = Usage(input=1_000_000, cached_input=2_000_000, cache_write=400_000, output=100_000)

# 四维全 0：未知模型的价，也是「一分钱都不该记」的判据。
ZERO_PRICE = Price(input=0.0, cached_input=0.0, cache_write=0.0, output=0.0)

# 查不到价的几种写法：随手编的、空的、只有空白、源里的占位名（<synthetic> / <Synthetic>）、带路由壳的。
UNKNOWN_MODELS = ("mystery-model-9000", "", "   ", "<synthetic>", "<Synthetic>", "vendor/nope-1")


@pytest.fixture()
def book() -> PriceBook:
    """内置快照（不套用户覆盖）。函数级：`_noted` 是实例状态，别让日志断言串味。"""
    return PriceBook.load(with_override=False)


def _proxy_ids(book: PriceBook) -> list[str]:
    """价目里所有同族代理条目的 id（来源是快照本身，不手抄清单）。"""
    return sorted(key for key, entry in book.models.items()
                  if isinstance(entry, dict) and str(entry.get("source") or "") == PROXY_SOURCE)


# ---------------------------------------------------------------- 未知模型：0 价

@pytest.mark.parametrize("model", UNKNOWN_MODELS, ids=repr)
def test_unknown_resolve_returns_zero_price(book: PriceBook, model: str) -> None:
    """resolve 查不到价 → canonical 是 "unknown"，价是四维全 0（不再回落 3 / 15）。"""
    canonical, price = book.resolve(model)
    assert canonical == UNKNOWN_MODEL_ID
    assert price == ZERO_PRICE
    assert price == UNKNOWN_PRICE
    assert price.as_dict() == {"input": 0.0, "cached_input": 0.0, "cache_write": 0.0, "output": 0.0}


@pytest.mark.parametrize("model", UNKNOWN_MODELS, ids=repr)
def test_unknown_usd_is_zero(book: PriceBook, model: str) -> None:
    """未知模型的账单必须是 0.0：Token 照常进 tokens.total，钱一分不记。"""
    for price in (book.priced(model),
                  book.price_for_usage(model, SAMPLE),
                  book.resolve(model)[1]):
        assert cost(SAMPLE, price) == 0.0
        assert breakdown(SAMPLE, price)["total"] == 0.0
        assert cache_savings(SAMPLE, price) == 0.0


@pytest.mark.parametrize("tier", ["", "standard", "priority", "ultrafast", "flex", "turbo-max"])
def test_unknown_price_zero_for_every_tier(book: PriceBook, tier: str) -> None:
    """档位乘数乘在 0 上还是 0：priority ×2 / ultrafast ×6 都不许把未知模型变出钱来。"""
    assert book.priced("mystery-model-9000", service_tier=tier) == ZERO_PRICE
    assert book.priced("mystery-model-9000", long_context=True, service_tier=tier) == ZERO_PRICE
    assert book.price_for_usage("mystery-model-9000", SAMPLE, service_tier=tier) == ZERO_PRICE


def test_unknown_price_for_usage_is_all_zero(book: PriceBook) -> None:
    """price_for_usage 对 unknown 返回全 0（长上下文阈值判不出来也无所谓，本来就没有价）。"""
    huge = Usage(input=5_000_000, cached_input=5_000_000, cache_write=0, output=1_000_000)
    price = book.price_for_usage("mystery-model-9000", huge)
    assert price == ZERO_PRICE
    assert breakdown(huge, price) == {"input": 0.0, "cached_input": 0.0, "cache_write": 0.0,
                                      "output": 0.0, "total": 0.0}


def test_unknown_canonical_is_literal_unknown_not_normalized_name(book: PriceBook) -> None:
    """canonical 必须是字面 "unknown"：census 拿它当 by_model 的键，不能漏出各家奇怪的原始名。"""
    for model in ("mystery-model-9000", "OpenRouter/Vendor/Some-Mystery-9", "vendor/nope-1"):
        canonical, _ = book.resolve(model)
        assert canonical == UNKNOWN_MODEL_ID
        assert canonical != normalize_model(model)


def test_unknown_only_logs_debug_once(book: PriceBook, caplog: pytest.LogCaptureFixture) -> None:
    """未知模型记一条 debug，且同一个名字只记一次；全程不许有 warning（真实盘面会撞几千次）。"""
    with caplog.at_level(logging.DEBUG, logger="pam.annual_report.pricing"):
        book.resolve("mystery-model-9000")
    debug_records = [r for r in caplog.records if r.levelno == logging.DEBUG]
    assert len(debug_records) == 1
    assert "0 价" in debug_records[0].message

    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="pam.annual_report.pricing"):
        book.resolve("mystery-model-9000")
        book.priced("mystery-model-9000")
        book.price_for_usage("mystery-model-9000", SAMPLE)
    assert not caplog.records  # 同一个怪名字不再刷第二条

    # 换一个名字才会再记一条
    with caplog.at_level(logging.DEBUG, logger="pam.annual_report.pricing"):
        book.resolve("another-mystery-1")
    assert len([r for r in caplog.records if r.levelno == logging.DEBUG]) == 1


def test_unknown_never_warns(book: PriceBook, caplog: pytest.LogCaptureFixture) -> None:
    """整条未知模型路径（resolve / priced / price_for_usage）一个 warning 都不许出。"""
    with caplog.at_level(logging.DEBUG, logger="pam.annual_report.pricing"):
        for model in UNKNOWN_MODELS:
            book.resolve(model)
            book.priced(model, service_tier="priority")
            book.price_for_usage(model, SAMPLE)
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_unknown_is_not_priced_and_not_proxied(book: PriceBook) -> None:
    """查不到价 = 不 priced、也不 proxied（代理价是「有价」，未知是「没价」）。"""
    for model in UNKNOWN_MODELS:
        assert book.is_priced(model) is False
        assert book.is_proxied(model) is False
        assert book.has(model) is False


# ---------------------------------------------------------------- 代理价：照常计价

def test_proxy_ids_exist_in_snapshot(book: PriceBook) -> None:
    """快照里确实有同族代理条目（v3.3 允许它们按代理价计价），否则下面的用例就是空跑。"""
    assert len(_proxy_ids(book)) >= 1


@pytest.mark.parametrize("model_id", [
    "claude-opus-5",
    "claude-opus-5.5",
    "claude-sonnet-5-5",
    "claude-haiku-5",
    "deepseek-v4.1-pro",
    "deepseek-v4.1-flash",
])
def test_proxy_model_resolves_to_itself_with_positive_price(book: PriceBook, model_id: str) -> None:
    """代理价条目的 resolve() 返回自己的 canonical id（不是 "unknown"），且价 > 0。"""
    canonical, price = book.resolve(model_id)
    assert canonical == model_id
    assert canonical != UNKNOWN_MODEL_ID
    assert price.input > 0
    assert price.output > 0
    assert price.cache_write > 0


def test_proxy_model_usd_positive(book: PriceBook) -> None:
    """代理价模型的账单是正数（不是被 0 价顺手抹掉）。"""
    for model_id in _proxy_ids(book):
        usd = cost(SAMPLE, book.price_for_usage(model_id, SAMPLE))
        assert usd > 0.0, model_id


def test_proxy_price_is_the_proxy_entry_not_the_canonical_parent(book: PriceBook) -> None:
    """代理条目按条目自己的价计费（claude-opus-5 用它自己的 5/0.5/6.25/25）。"""
    canonical, price = book.resolve("claude-opus-5")
    assert canonical == "claude-opus-5"
    assert price == Price(input=5.0, cached_input=0.5, cache_write=6.25, output=25.0)
    entry = book.models["claude-opus-5"]
    assert str(entry.get("source") or "") == PROXY_SOURCE
    assert str(entry.get("proxied_from") or "") == "claude-opus-4-8"  # 代理自谁，只写在条目里给 census 标


def test_proxy_survives_route_prefix_and_alias(book: PriceBook) -> None:
    """带路由壳 / 走别名的代理名字也必须落到同一条代理价上。"""
    assert book.resolve("anthropic/claude-opus-5") == ("claude-opus-5",
                                                       Price(input=5.0, cached_input=0.5,
                                                             cache_write=6.25, output=25.0))
    assert book.resolve("anthropic/claude-sonnet-5-5")[0] == "claude-sonnet-5-5"
    assert book.resolve("deepseek-v4.1-pro")[0] == "deepseek-v4.1-pro"


def test_all_proxy_entries_are_priced_and_proxied(book: PriceBook) -> None:
    """快照里每一条代理价条目：is_priced 与 is_proxied 都必须为 True。"""
    for model_id in _proxy_ids(book):
        assert book.is_priced(model_id) is True, model_id
        assert book.is_proxied(model_id) is True, model_id
        assert book.has(model_id) is True, model_id


# ---------------------------------------------------------------- is_priced / is_proxied 真值表

@pytest.mark.parametrize("model, priced, proxied", [
    # 官方价：有价、不是代理
    ("gpt-5.6", True, False),
    ("claude-opus-4-8", True, False),
    ("deepseek-v4-pro", True, False),
    ("gpt-6.1-terra-x", True, False),  # 前缀兜底命中的官方条目
    # 同族代理价：有价、是代理
    ("claude-opus-5", True, True),
    ("claude-sonnet-5-5", True, True),
    ("deepseek-v4.1-flash", True, True),
    ("openrouter/anthropic/claude-haiku-5", True, True),  # 剥了路由壳还是代理条目
    # 查不到价：没价、也不是代理
    ("mystery-model-9000", False, False),
    ("", False, False),
    ("<synthetic>", False, False),
    ("vendor/nope-1", False, False),
])
def test_truth_table(book: PriceBook, model: str, priced: bool, proxied: bool) -> None:
    """is_priced / is_proxied 的真值表（census 的 by_model 过滤就是这张表）。"""
    assert book.is_priced(model) is priced
    assert book.is_proxied(model) is proxied


def test_truth_table_is_consistent_with_resolve(book: PriceBook) -> None:
    """真值表与 resolve() 对得上：priced 为真 ⇔ canonical 不是 "unknown"；proxied 为真 ⇒ priced 为真。"""
    for model in ("gpt-5.6", "claude-opus-5", "deepseek-v4.1-pro", "mystery-model-9000", "<synthetic>"):
        canonical, price = book.resolve(model)
        assert book.is_priced(model) is (canonical != UNKNOWN_MODEL_ID)
        if book.is_proxied(model):
            assert book.is_priced(model)
        assert (price == ZERO_PRICE) is (canonical == UNKNOWN_MODEL_ID)


# ---------------------------------------------------------------- by_model 过滤（census 的用法）

def test_by_model_filter_keeps_proxy_and_drops_unknown(book: PriceBook) -> None:
    """census 按 is_priced 过滤 by_model：未知模型进不了榜，代理价模型进得去且 usd > 0。"""
    sessions = [
        ("gpt-5.6", SAMPLE),
        ("claude-opus-5", SAMPLE),
        ("deepseek-v4.1-flash", SAMPLE),
        ("mystery-model-9000", SAMPLE),  # 有 Token、没价 → 不进榜
        ("<synthetic>", SAMPLE),  # 同上
    ]
    usd_total = 0.0
    by_model: dict[str, float] = {}
    for model, usage in sessions:
        usd = cost(usage, book.price_for_usage(model, usage))
        usd_total += usd  # 总数里，未知模型的 0 也是 0，不影响其它模型
        if not book.is_priced(model):  # 只有真有钱的才进榜
            continue
        canonical, _ = book.resolve(model)
        by_model[canonical] = by_model.get(canonical, 0.0) + usd

    assert set(by_model) == {"gpt-5.6", "claude-opus-5", "deepseek-v4.1-flash"}
    assert UNKNOWN_MODEL_ID not in by_model
    assert all(value > 0.0 for value in by_model.values())
    assert usd_total == pytest.approx(sum(by_model.values()))  # 未知模型贡献 0，账对得上

    render_rows = [
        {"model": model, "usd": round(usd, 6),
         "share": round(usd / sum(by_model.values()), 4),
         "proxied": book.is_proxied(model)}
        for model, usd in by_model.items()
    ]
    # share 保留 4 位小数，三条各让掉半个末位，合计允许 1e-3 的舍入余量
    assert sum(row["share"] for row in render_rows) == pytest.approx(1.0, abs=1e-3)
    assert {row["model"] for row in render_rows if row["proxied"]} == {"claude-opus-5", "deepseek-v4.1-flash"}
    assert all(row["usd"] > 0 for row in render_rows)
