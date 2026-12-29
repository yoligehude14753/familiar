# 计价层 v4.2 §1.5 + §2：逐片计费（`price_session` / `SessionPrice`）+ 品牌标识闭集（`agent_brand_id` /
# `model_brand_id`）+ 价目核准（deepseek 缓存读价、claude-sonnet-5 变体不重名）。
#
# 盯的四件事：
#   ① 一场会话的钱 = 逐片相加，**不是**拿整场累计 token 判长上下文。老会话（slices 为空）按
#      `session.long_context`（默认 False）单档算一次；整场 300K 但逐轮 5K × 60 的会话不许吃 2×
#      —— 那就是 2,144 场虚高的复现夹具；
#   ② `SessionPrice.long_context_slices` 只数「真吃到放大价」的片（flag=True 但模型没有长上下文档的不算）；
#      未知 / 无价模型 0 价进 `unknown_models`，不进账单名次；
#   ③ `agent_brand_id` / `model_brand_id` 是同一份闭集枚举，逐行覆盖契约 §2.1 全表与 §2.2 全表；
#   ④ 价目：`deepseek-v4.1-flash` 缓存读价 > 0 且 < input 价（1/10 口径）；`claude-sonnet-5*` 无重名。
#
# 断言里的金额都是从价目与乘数手推出来的定值，不是「跑一遍看看」。
from __future__ import annotations

import pytest

from pam.annual_report.brand_marks import BRAND_MARKS
from pam.annual_report.pricing import (
    AGENT_BRAND_IDS,
    BRAND_UNKNOWN,
    MODEL_BRAND_PREFIXES,
    SessionPrice,
    PriceBook,
    agent_brand_id,
    clear_threshold_cache,
    cost,
    is_long_context,
    long_threshold,
    model_brand_id,
    normalize_model,
    price_session,
)
from pam.annual_report.types import Session, Usage, usage_of

# 60 轮 × 5K 的老会话：整场累计 300K（> Claude 200K 阈值），但每一轮都只有 5K。
# 旧口径（census L665–674）拿整场累计判长上下文 → 整场 ×2；新口径必须 0 条长上下文片。
ROUNDS = 60
PER_ROUND = 5_000
LEGACY_TOTAL = ROUNDS * PER_ROUND  # 300_000

CLAUDE = "claude-opus-4-8"  # 标准价 input 5 / cached 0.5 / write 6.25 / output 25；长上下文 ×2 / ×2 / ×1.5
GPT = "gpt-5.4"  # 有显式 priority 价（input 5 / cached 0.5 / write 6.25 / output 30）
GEMINI = "gemini-2.5-flash"  # 没有长上下文档：input 0.3 / output 2.5
DEEPSEEK = "deepseek-v4.1-flash"  # 同族代理价，同样没有长上下文档


@pytest.fixture()
def book() -> PriceBook:
    """内置快照（不套用户覆盖：断言必须可复现）。`clear_threshold_cache` 保证默认价目句柄不吃旧快照。"""
    clear_threshold_cache()
    return PriceBook.load(with_override=False)


def _session(model: str, *, service_tier: str = "") -> Session:
    return Session(source="claude", agent="claude", session_id="s1", path="/tmp/s1.jsonl",
                   started_at=0.0, ended_at=1.0, model=model, service_tier=service_tier)


# ---------------------------------------------------------------- §1.5 逐片计费

def test_multislice_session_price_is_summed_per_slice(book: PriceBook) -> None:
    """三片不同模型 / 不同档位 / 一片长上下文：金额逐片手算后相加 = 3.215。"""
    session = _session(CLAUDE)
    session.push_slice(Usage(input=250_000, output=2_000), model=CLAUDE, long_context=True)
    session.push_slice(Usage(input=10_000, cached_input=20_000, output=1_000), model=GPT, service_tier="priority")
    session.push_slice(Usage(input=1_000_000, output=100_000), model=GEMINI)
    assert len(session.slices) == 3

    priced = book.price_session(session)
    # ① claude 长上下文档：input 5×2=10、output 25×1.5=37.5 → 250K×10/1e6 + 2K×37.5/1e6 = 2.575
    # ② gpt priority 显式价：input 5、cached 0.5、output 30 → 0.05 + 0.01 + 0.03 = 0.09
    # ③ gemini 标准档：input 0.3、output 2.5 → 0.3 + 0.25 = 0.55
    assert priced.usd == pytest.approx(3.215, abs=1e-9)
    assert priced.usd == pytest.approx(2.575 + 0.09 + 0.55, abs=1e-9)
    assert priced.long_context_slices == 1
    assert priced.unknown_models == ()


def test_multislice_equals_sum_of_per_slice_cost(book: PriceBook) -> None:
    """逐片金额与 `priced()` + `cost()` 手工逐片算出来的完全一致（口径可复核，不是另一套算法）。"""
    session = _session(CLAUDE)
    rows = (
        (Usage(input=250_000, output=2_000), CLAUDE, "", True),
        (Usage(input=10_000, cached_input=20_000, output=1_000), GPT, "priority", False),
        (Usage(input=1_000_000, output=100_000), GEMINI, "", False),
        (Usage(input=42_000, cached_input=8_000, output=900), DEEPSEEK, "", False),
    )
    expected = 0.0
    for usage, model, tier, long_ctx in rows:
        session.push_slice(usage, model=model, service_tier=tier, long_context=long_ctx)
        expected += cost(usage, book.priced(model, long_context=long_ctx, service_tier=tier))
    assert book.price_session(session).usd == pytest.approx(expected, abs=1e-9)


def test_session_usage_is_sum_of_slices(book: PriceBook) -> None:
    """不变量 I1：切片累加 ≡ 会话用量（逐片计费的前提，别让两者漂移）。"""
    session = _session(CLAUDE)
    for _ in range(ROUNDS):
        session.push_slice(Usage(input=PER_ROUND, output=100), model=CLAUDE)
    assert session.usage == usage_of(session.slices)
    assert session.usage.input == LEGACY_TOTAL
    assert book.price_session(session).usd == pytest.approx(ROUNDS * (PER_ROUND * 5 + 100 * 25) / 1e6, abs=1e-9)


def test_regression_300k_total_but_5k_per_round_is_not_long_context(book: PriceBook) -> None:
    """回归夹具（2,144 场虚高的复现）：整场 300K、逐轮 5K → 新口径 0 条长上下文片，旧口径整场 ×2。"""
    session = _session(CLAUDE)
    for _ in range(ROUNDS):
        session.push_slice(Usage(input=PER_ROUND), model=CLAUDE)  # 解析层逐轮判定：5K < 200K → False
    assert session.usage.input == LEGACY_TOTAL

    priced = book.price_session(session)
    assert priced.long_context_slices == 0
    assert priced.usd == pytest.approx(LEGACY_TOTAL * 5 / 1e6, abs=1e-9)  # 1.5

    # 旧口径（census 现状）会把整场乘 2 倍：同一条数据 3.0 vs 1.5，正好 2×。
    legacy_price = book.price_for_usage(CLAUDE, session.usage)
    legacy_usd = cost(session.usage, legacy_price)
    assert legacy_price.input == 10.0
    assert legacy_usd == pytest.approx(LEGACY_TOTAL * 10 / 1e6, abs=1e-9)
    assert legacy_usd == pytest.approx(priced.usd * 2, abs=1e-9)


@pytest.mark.parametrize("model", [CLAUDE, GPT], ids=["claude", "gpt"])
def test_old_session_without_slices_is_priced_on_single_bucket(book: PriceBook, model: str) -> None:
    """无切片老会话：按 `long_context=False`（默认）单档算一次，绝不拿累计 token 自动判阈值。"""
    session = _session(model)
    session.usage = Usage(input=LEGACY_TOTAL)  # 老数据只有累计值，没有逐轮粒度
    session.long_context = False
    assert session.slices == ()

    priced = book.price_session(session)
    standard = book.priced(model, long_context=False)
    assert priced.usd == pytest.approx(cost(session.usage, standard), abs=1e-9)
    assert priced.long_context_slices == 0
    # 与「自动判阈值」的旧口径对照：300K 已经超过两族阈值，旧口径会放大。
    assert cost(session.usage, book.price_for_usage(model, session.usage)) > priced.usd


def test_old_session_honours_session_long_context_flag(book: PriceBook) -> None:
    """老会话显式标了 long_context=True（= 当时确实整场走长上下文档）→ 单档就按长上下文算。"""
    session = _session(CLAUDE)
    session.usage = Usage(input=250_000)
    session.long_context = True
    priced = book.price_session(session)
    assert priced.usd == pytest.approx(250_000 * 10 / 1e6, abs=1e-9)  # 2.5，不是 1.25
    assert priced.long_context_slices == 1


def test_long_context_slices_counts_only_models_with_long_doc(book: PriceBook) -> None:
    """flag=True 但模型根本没有长上下文档（deepseek / gemini）→ 不吃放大价，也不计入片数。"""
    session = _session(DEEPSEEK)
    session.push_slice(Usage(input=400_000), model=DEEPSEEK, long_context=True)
    session.push_slice(Usage(input=400_000), model=GEMINI, long_context=True)
    priced = book.price_session(session)
    assert priced.long_context_slices == 0
    assert priced.usd == pytest.approx(400_000 * 0.14 / 1e6 + 400_000 * 0.3 / 1e6, abs=1e-9)
    assert priced.by_slice[0].unpriced_tokens == 0


@pytest.mark.parametrize(("model", "brand"), [("llama-3.1-70b", "meta"), ("nova-pro-v1", "amazon")])
def test_recognized_brand_without_prices_uses_reference(book, model, brand):
    canonical, price = book.resolve(model)
    assert canonical == model and model_brand_id(canonical) == brand
    assert book.price_basis(model) == "reference"
    assert price.input > 0 and price.output > 0
    session = _session(model)
    session.push_slice(Usage(input=1_000_000, output=100_000), model=model)
    result = book.price_session(session)
    assert result.usd == pytest.approx(price.input + 0.1 * price.output)
    assert not result.unknown_models and result.by_slice[0].unpriced_tokens == 0
    assert not PriceBook({"models": {}}).is_priced(model)
    assert not book.is_priced(model + "-mystery")


def test_unknown_model_is_zero_priced_and_reported(book: PriceBook) -> None:
    """未知模型：0 价、进 unknown_models（只记一次），不进账单金额。"""
    session = _session("mystery-model-9000")
    session.push_slice(Usage(input=1_000_000, output=500_000), model="mystery-model-9000")
    session.push_slice(Usage(input=1_000_000), model="mystery-model-9000")
    priced = book.price_session(session)
    assert priced.usd == 0.0
    assert priced.unknown_models == ("mystery-model-9000",)  # 同名只记一次
    assert priced.long_context_slices == 0


def test_unknown_model_does_not_fall_back_to_sonnet_price(book: PriceBook) -> None:
    """不许退到 Sonnet 价（v3.3 §8.2）：未知模型 1M input + 1M output 仍然是 0 USD。"""
    session = _session("")
    session.usage = Usage(input=1_000_000, output=1_000_000)
    session.push_slice(Usage(input=1_000_000, output=1_000_000), model="vendor/nope-1")
    priced = book.price_session(session)
    assert priced.usd == 0.0
    assert priced.unknown_models == ("vendor/nope-1",)


def test_unknown_and_known_slices_mix(book: PriceBook) -> None:
    """一场里混着有价/无价模型：只把有价那片计入金额，无价那名照实报出来。"""
    session = _session(CLAUDE)
    session.push_slice(Usage(input=1_000_000), model=CLAUDE)
    session.push_slice(Usage(input=9_000_000), model="mystery-model-9000")
    priced = book.price_session(session)
    assert priced.usd == pytest.approx(1_000_000 * 5 / 1e6, abs=1e-9)
    assert priced.unknown_models == ("mystery-model-9000",)


def test_slice_inherits_session_model_and_tier(book: PriceBook) -> None:
    """切片里的 model / service_tier 是空串时沿用会话级（`push_slice` 的契约：空=沿用）。"""
    session = _session(CLAUDE, service_tier="priority")
    session.push_slice(Usage(input=1_000_000), model="", service_tier="")  # 空=沿用会话级
    assert session.slices[0].model == CLAUDE
    assert session.slices[0].service_tier == "priority"
    expected = cost(Usage(input=1_000_000), book.priced(CLAUDE, service_tier="priority"))
    assert book.price_session(session).usd == pytest.approx(expected, abs=1e-9)


def test_module_level_price_session_uses_default_book(book: PriceBook) -> None:
    """模块级 `price_session(session)`（book=None）走进程内缓存的默认价目，结果与显式传参一致。"""
    session = _session(CLAUDE)
    for _ in range(ROUNDS):
        session.push_slice(Usage(input=PER_ROUND), model=CLAUDE)
    via_module = price_session(session)
    assert isinstance(via_module, SessionPrice)
    assert via_module == price_session(session, book=book)
    assert via_module.usd == pytest.approx(LEGACY_TOTAL * 5 / 1e6, abs=1e-9)


def test_price_session_returns_frozen_dataclass(book: PriceBook) -> None:
    """`SessionPrice` 是 frozen：账单结果不许被下游就地改（census 只读）。"""
    priced = book.price_session(_session(CLAUDE))
    with pytest.raises(Exception):
        priced.usd = 1.0  # type: ignore[misc]


def test_empty_session_prices_to_zero(book: PriceBook) -> None:
    """空会话（没有 usage）→ 0 USD、0 条长上下文片、无 unknown（别把空模型名当未知模型刷账）。"""
    priced = book.price_session(_session(""))
    assert priced == SessionPrice(usd=0.0, long_context_slices=0, unknown_models=())
    assert priced.usd == 0.0


def test_existing_api_keeps_working(book: PriceBook) -> None:
    """既有公开面不许退化：`priced` / `price_for_usage` / `breakdown` / `cost` / `cache_savings` 语义与签名不变。"""
    usage = Usage(input=1_000_000, cached_input=2_000_000, cache_write=400_000, output=100_000)
    price = book.priced(CLAUDE)
    assert price.input == 5.0 and price.cached_input == 0.5 and price.output == 25.0
    assert book.priced(CLAUDE, long_context=True).input == 10.0
    assert book.price_for_usage(CLAUDE, Usage(input=300_000)).input == 10.0
    assert book.price_for_usage(CLAUDE, Usage(input=100_000)).input == 5.0
    assert cost(usage, price) == pytest.approx(
        1_000_000 * 5 / 1e6 + 2_000_000 * 0.5 / 1e6 + 400_000 * 6.25 / 1e6 + 100_000 * 25 / 1e6, abs=1e-9)


# ---------------------------------------------------------------- §1.5 长上下文阈值三族

@pytest.mark.parametrize(
    "model, threshold",
    [
        (CLAUDE, 200_000),  # Claude 4/5 族
        ("claude-sonnet-4-5", 200_000),
        ("grok-4.7", 200_000),  # grok-4.7 同 200K 档
        (GPT, 272_000),  # OpenAI 族
        ("gpt-5.5", 272_000),
        ("gpt-6.1-sol", 272_000),
        (DEEPSEEK, None),  # DeepSeek 没有长上下文档
        ("qwen3.7-max", None),
        ("kimi-k2.7-code", None),
        ("glm-5.2", None),
        ("minimax-m3", None),
        ("doubao-seed-2-1-pro", None),
        ("mistral-large-3-2512", None),
        ("llama-3.1-405b", None),
        ("mystery-model-9000", None),  # 未知模型没有阈值
        ("", None),
    ],
    ids=repr,
)
def test_long_threshold_three_families(book: PriceBook, model: str, threshold: int | None) -> None:
    """`PriceBook.long_threshold`（公开包装）与模块级 `long_threshold` 口径一致：claude 200K / gpt 272K / 其余 None。"""
    assert book.long_threshold(model) == threshold
    assert long_threshold(model) == threshold


def test_module_is_long_context_matches_threshold(book: PriceBook) -> None:
    """逐轮判定入口 `is_long_context` 仍是「该轮 input + cached_input > 阈值」，且与 price_session 无耦合。"""
    assert is_long_context(CLAUDE, Usage(input=250_000)) is True
    assert is_long_context(CLAUDE, Usage(input=150_000, cached_input=100_000)) is True
    assert is_long_context(CLAUDE, Usage(input=150_000)) is False
    assert is_long_context(DEEPSEEK, Usage(input=10_000_000)) is False


# ---------------------------------------------------------------- §2.1 agent → brand_id（全表）

AGENT_BRAND_CASES: tuple[tuple[str, str], ...] = (
    ("claude", "claude_code"),
    ("codex", "codex"),
    ("dsh", "dsh"),
    ("familiar", "familiar"),
    ("antigravity", "antigravity"),
    ("gemini", "gemini_cli"),
    ("cursor", "cursor"),
    ("cursor_db", "cursor"),
    ("opencode", "opencode"),
    ("pi", "pi"),
    ("devin", "devin"),
    ("qoder", "qoder"),
    ("grok", "grok"),
    ("kimi", "kimi"),
    ("cline", "cline"),
    ("copilot", "copilot"),
    ("codebuddy", "codebuddy"),
    ("hermes", "hermes"),
    ("openclaw", "openclaw"),
    ("droid", "droid"),
    ("muse", "muse"),
    ("windsurf", "windsurf"),
    ("kiro", "kiro"),
)


@pytest.mark.parametrize("agent_id, brand", AGENT_BRAND_CASES, ids=[c[0] for c in AGENT_BRAND_CASES])
def test_agent_brand_id_full_table(agent_id: str, brand: str) -> None:
    """契约 §2.1 全表逐行：agent 键 → brand_id。"""
    assert agent_brand_id(agent_id) == brand


@pytest.mark.parametrize(
    "raw, brand",
    [
        ("Claude", "claude_code"),
        ("CLAUDE", "claude_code"),
        ("  codex  ", "codex"),
        ("Cursor_DB", "cursor"),
        ("cursor-db", "cursor"),
        ("cursor db", "cursor"),
        ("Cursor", "cursor"),
        ("gemini_cli", "gemini_cli"),
        ("Gemini CLI", "gemini_cli"),
        ("claude-code", "claude_code"),
        ("claude_code", "claude_code"),
        ("GitHub Copilot", "copilot"),
        ("gh_copilot", "copilot"),
        ("Factory Droid", "droid"),
        ("kimi-code", "kimi"),
        ("DSH", "dsh"),
        ("Kiro", "kiro"),
    ],
    ids=repr,
)
def test_agent_brand_id_is_case_and_separator_tolerant(raw: str, brand: str) -> None:
    """大小写 / 连字符 / 下划线 / 空格容错（源里与前端传进来的写法都要认）。"""
    assert agent_brand_id(raw) == brand


@pytest.mark.parametrize("raw", ["", "   ", "mystery_cli", "nobody", "aider", "<unknown>"],
                         ids=repr)
def test_agent_brand_id_unknown_falls_back(raw: str) -> None:
    """认不出的 agent 键统一 `unknown`（前端拿到 unknown 时回退用 id / name）。"""
    assert agent_brand_id(raw) == BRAND_UNKNOWN


def test_agent_brand_closed_set() -> None:
    """含 Wake 预留键，cursor / cursor_db 合并。"""
    assert len(AGENT_BRAND_IDS) == 30
    assert agent_brand_id("workbuddy") == "workbuddy"
    assert set(AGENT_BRAND_IDS.values()) == {
        "claude_code", "codex", "dsh", "familiar", "antigravity", "gemini_cli", "cursor", "opencode",
        "pi", "devin", "qoder", "grok", "kimi", "cline", "copilot", "codebuddy", "hermes", "openclaw",
        "droid", "muse", "windsurf", "kiro",
        "workbuddy", "grok_bot", "omp", "zcode", "craft_agents", "kilo", "mimo_code",
    }
    # 表里每一行都必须能被函数认出来（防止表改了函数没跟上）
    for agent_id, brand in AGENT_BRAND_IDS.items():
        assert agent_brand_id(agent_id) == brand


# ---------------------------------------------------------------- §2.2 model → brand_id（全表）

MODEL_BRAND_CASES: tuple[tuple[str, str], ...] = (
    ("claude-sonnet-5", "anthropic"),
    ("claude-opus-4-8", "anthropic"),
    ("claude-sonnet-5-5", "anthropic"),
    ("anthropic/claude-sonnet-4-5", "anthropic"),
    ("gpt-5.4", "openai"),
    ("gpt-6.1-sol", "openai"),
    ("gpt5", "openai"),
    ("o1", "openai"),
    ("o1-mini", "openai"),
    ("o3-pro", "openai"),
    ("o4-mini", "openai"),
    ("codex-mini", "openai"),
    ("codex-auto-review", "openai"),
    ("chatgpt-5", "openai"),
    ("deepseek-v4.1-flash", "deepseek"),
    ("deepseek-chat", "deepseek"),
    ("deepseek-r1", "deepseek"),
    ("gemini-3-pro", "google"),
    ("gemini-2.5-flash", "google"),
    ("gemma-3", "google"),
    ("grok-4.7", "xai"),
    ("grok-3-mini", "xai"),
    ("kimi-k2.7-code", "moonshot"),
    ("moonshot-v1", "moonshot"),
    ("k2-thinking", "moonshot"),
    ("qwen3.7-max", "alibaba"),
    ("qwen3-coder-480b", "alibaba"),
    ("qwq-32b", "alibaba"),
    ("tongyi-qwen", "alibaba"),
    ("llama-3.1-405b", "meta"),
    ("mistral-large-3-2512", "mistral"),
    ("codestral-2508", "mistral"),
    ("devstral-2-2512", "mistral"),
    ("magistral-medium", "mistral"),
    ("pixtral-large", "mistral"),
    ("glm-4.7", "zhipu"),
    ("chatglm-4", "zhipu"),
    ("minimax-m3", "minimax"),
    ("abab-7", "minimax"),
    ("doubao-seed-2-1-pro", "bytedance"),
    ("seed-1.6", "bytedance"),
    ("command-a", "cohere"),
    ("command-r-plus", "cohere"),
    ("nova-pro", "amazon"),
)


@pytest.mark.parametrize("model_id, brand", MODEL_BRAND_CASES, ids=[c[0] for c in MODEL_BRAND_CASES])
def test_model_brand_id_full_table(model_id: str, brand: str) -> None:
    """契约 §2.2 全表逐行：canonical 模型 id 前缀 → 家族 brand_id。"""
    assert model_brand_id(model_id) == brand


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "mystery-model-9000", "<synthetic>", "synthetic", "unknown", "qoder-something-else"],
    ids=repr,
)
def test_model_brand_id_unknown_falls_back(raw: str) -> None:
    """认不出的模型族统一 `unknown`（不退到任何已知家族）。"""
    assert model_brand_id(raw) == BRAND_UNKNOWN


@pytest.mark.parametrize(
    "raw, brand",
    [
        ("openrouter/anthropic/claude-opus-4-8", "anthropic"),
        ("  GPT-5.4  ", "openai"),
        ("gpt-5.4-mini-preview", "openai"),
        ("claude-opus-5-5-percall", "anthropic"),
        ("modelscope/qwen3-max", "alibaba"),
    ],
    ids=repr,
)
def test_model_brand_id_normalizes_first(raw: str, brand: str) -> None:
    """先 `normalize_model`（剥路由/厂牌前缀、去预览与计费口径尾巴）再判族。"""
    assert model_brand_id(raw) == brand
    assert model_brand_id(normalize_model(raw)) == brand


def test_model_brand_closed_set() -> None:
    """§2.2 是闭集：14 个模型家族 + unknown，没有表外取值。"""
    assert {brand for _, brand in MODEL_BRAND_PREFIXES} == {
        "anthropic", "openai", "deepseek", "google", "xai", "moonshot", "alibaba", "meta",
        "mistral", "zhipu", "minimax", "bytedance", "cohere", "amazon",
    }
    assert BRAND_UNKNOWN not in {brand for _, brand in MODEL_BRAND_PREFIXES}


def test_agent_and_model_brands_are_disjoint_namespaces() -> None:
    """两处映射是**同一份闭集**的两面：agent 侧不出现模型家族名，模型侧不出现 Harness 名。"""
    agent_brands = set(AGENT_BRAND_IDS.values())
    model_brands = {brand for _, brand in MODEL_BRAND_PREFIXES}
    assert agent_brands & model_brands == set()
    # `claude` 是 Harness（claude_code），不是模型家族（anthropic）：这两个绝不许混
    assert agent_brand_id("claude") == "claude_code" != model_brand_id("claude-opus-4-8")


# ---------------------------------------------------------------- 价目核准（price_book.json）

def test_deepseek_flash_cached_input_is_calibrated(book: PriceBook) -> None:
    """`deepseek-v4.1-flash` 的缓存读价必须 > 0 且 < input 价（1/10 口径，不是 0.0 白嫖）。"""
    for model in (DEEPSEEK, "deepseek-v4-flash"):
        price = book.resolve(model)[1]
        assert price.cached_input > 0, f"{model} 的 cached_input 还是 0（cc-switch 导出的 cache_read 空洞）"
        assert price.cached_input < price.input, f"{model} 的缓存读价不该高于 input 价"
        assert price.cached_input == pytest.approx(price.input / 10, abs=1e-9), "同族比例应为 1/10"


def test_deepseek_cache_saving_is_positive_after_calibration(book: PriceBook) -> None:
    """校准之后「缓存读比全价 input 便宜」这块省钱额才是正数（原来是 input 全额，虚高）。"""
    from pam.annual_report.pricing import cache_savings

    usage = Usage(input=0, cached_input=1_000_000)
    price = book.resolve(DEEPSEEK)[1]
    assert cache_savings(usage, price) == pytest.approx(1_000_000 * (0.14 - 0.014) / 1e6, abs=1e-9)
    assert book.price_session(_priced_session(DEEPSEEK, usage)).usd == pytest.approx(0.014, abs=1e-9)
    assert book.price_session(_priced_session("deepseek-v4-flash", usage)).usd == pytest.approx(0.014, abs=1e-9)


def _priced_session(model: str, usage: Usage) -> Session:
    session = _session(model)
    session.push_slice(usage, model=model)
    return session


def test_claude_sonnet_5_variants_do_not_collide(book: PriceBook) -> None:
    """`claude-sonnet-5*` 不许出现两行同名：变体在别名表里合并/落到不同展示名。"""
    names = [str(entry.get("name") or "") for key, entry in book.models.items()
             if key.startswith("claude-sonnet-5")]
    assert names, "价目里应有 claude-sonnet-5 家族条目"
    assert len(names) == len(set(names)), f"claude-sonnet-5 家族展示名重名：{names}"

    # sol / astra 是同一个官方档的变体 → 合并到同一行（不是两行同名）
    sol, astra = book.resolve("claude-sonnet-5-sol")[0], book.resolve("claude-sonnet-5-astra")[0]
    assert sol == astra == "claude-sonnet-5"
    # 5.5 是独立型号，别名表必须把它落到自己那条，而不是落回 5.0 那行
    assert book.resolve("claude-sonnet-5.5")[0] == "claude-sonnet-5-5"
    assert book.resolve("sonnet-5.5")[0] == "claude-sonnet-5-5"


def test_unknown_model_entry_is_still_zero_priced(book: PriceBook) -> None:
    """v3.3 §8.2 口径不变：价目里查不到 = 四维全 0，绝不退到 Sonnet 的 3 / 15。"""
    _, price = book.resolve("mystery-model-9000")
    assert (price.input, price.cached_input, price.cache_write, price.output) == (0.0, 0.0, 0.0, 0.0)
    assert book.is_priced("mystery-model-9000") is False


def test_wake_agent_keys_and_display_names_have_distinct_real_marks() -> None:
    wake = {
        "claude_code": "Claude Code", "codex": "Codex", "grok": "Grok Build", "grok_bot": "Grok Bot",
        "dsh": "DeepSeek Harness", "cursor": "Cursor", "opencode": "OpenCode", "pi": "Pi",
        "omp": "Oh My Pi", "kiro": "Kiro", "kimi": "Kimi Code", "gemini_cli": "Gemini CLI",
        "copilot": "Copilot CLI", "antigravity": "Antigravity", "qoder": "Qoder CLI",
        "hermes": "Hermes Agent", "openclaw": "OpenClaw", "codebuddy": "CodeBuddy",
        "workbuddy": "WorkBuddy", "zcode": "ZCode", "craft_agents": "Craft Agents", "devin": "Devin",
        "kilo": "Kilo Code", "mimo_code": "MiMo Code",
    }
    art = set()
    for key, display in wake.items():
        assert agent_brand_id(key) == agent_brand_id(display) == agent_brand_id(display.replace(" ", "-")) == key
        mark = BRAND_MARKS[f"agent:{key}"]
        assert mark["source"] != "self-drawn" and mark["art"].strip()
        art.add(mark["art"])
    assert len(art) == 24
    assert agent_brand_id("ompi") == "omp"
