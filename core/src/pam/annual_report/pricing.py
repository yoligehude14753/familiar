# 定价模块：模型名规范化 → 价目解析 → 四维计费 / 长上下文阶梯 / service_tier 乘数 / 缓存省钱。
# 口径（见 CONTRACT §3，逐条对齐，别在这里另立口径）：
#   - 价目单位 USD / 1M tokens，四维：input（未命中缓存的输入）/ cached_input（缓存读）/
#     cache_write（缓存写）/ output（含 reasoning）；
#   - Cost = (in·P_in + cached·P_cache_read + write·P_cache_write + out·P_out) / 1e6；
#   - Savings = cached·(P_in − P_cache_read) / 1e6，即「这批缓存读要是按全价 input 算」会多花多少；
#   - 长上下文：input + cached_input > threshold 时乘模型条目里的 long_context；
#   - service_tier：priority（条目有显式 priority 价就用显式价，否则 ×2）/ ultrafast ×6 / flex ×0.5 / 其余 ×1；
#   - 覆盖：<design_dir>/policies/annual_price_book.json 存在时与包内快照深合并（design_dir 沿用 base.design）。
#
# v3.3 §8.2（未知模型 0 价，覆盖 v1 / v3.0 的「退到 Sonnet 价」）：价目里查不到的模型
#   resolve() 一律返回 ("unknown", Price(0,0,0,0))，只记一次 debug（真实盘面会撞几千次，不刷 warning）；
#   Token 照常进 tokens.total，usd 记 0，不进 cost.by_model。价目里 source == "family-proxy" 的
#   同族代理条目仍是「真实有价」，resolve() 返回它自己的 canonical id，is_proxied() 才为 True。
#   快照里的 `default` 现在是 **null**：没有兜底价，`bill()` 对无价模型给 priced=False / cost=None
#   （0 与 None 不是一回事：None = 没算，0 = 有价但这次不花钱）。产物里的取价日期照 as_of 标注。
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any

from .types import Session, Usage

log = logging.getLogger("pam.annual_report.pricing")

TOKENS_PER_UNIT = 1_000_000  # 价目是「每 1M token」，计费时统一除以它
PRICE_DECIMALS = 6  # 乘完之后把单价收敛到 6 位小数：0.4×6 不该变成 2.4000000000000004
MONEY_DECIMALS = 2  # 账单 / 成本落盘到分；先按未舍入总额求和，最后一步才 half-up
DEFAULT_CACHE_WRITE_MULT = 1.25  # 缓存写没有显式价时按 input × 1.25
DEFAULT_LONG_INPUT_MULT = 2.0  # OpenAI 族 / Claude 4-5 族长上下文缺省：input ×2
DEFAULT_LONG_CACHED_MULT = 2.0  # 同上：缓存读 ×2
DEFAULT_LONG_OUTPUT_MULT = 1.5  # 同上：输出 ×1.5
DEFAULT_LONG_THRESHOLD = 272_000  # OpenAI 族的长上下文阈值（cockpit rust 的 272_000）
DEFAULT_LONG_THRESHOLD_CLAUDE = 200_000  # Claude 4/5 族与 grok-4.7 的阈值
OPENAI_LONG_THRESHOLD = DEFAULT_LONG_THRESHOLD
GROK_LONG_THRESHOLD = DEFAULT_LONG_THRESHOLD_CLAUDE

TIER_PRIORITY = "priority"
TIER_ULTRAFAST = "ultrafast"
TIER_FLEX = "flex"
TIER_STANDARD = "standard"
_TIER_MULTIPLIERS: dict[str, float] = {TIER_PRIORITY: 2.0, TIER_ULTRAFAST: 6.0, TIER_FLEX: 0.5}
_TIER_ALIASES: dict[str, str] = {
    "priority": TIER_PRIORITY,
    "fast": TIER_PRIORITY,
    "ultrafast": TIER_ULTRAFAST,
    "flex": TIER_FLEX,
    "standard": TIER_STANDARD,
    "default": TIER_STANDARD,
    "auto": TIER_STANDARD,
}


def round_money(value: Any, digits: int = MONEY_DECIMALS) -> float:
    """金额按十进制定点数四舍五入（half-up），避免二进制浮点与双重舍入把一分钱算歪。"""
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return 0.0
    if not amount.is_finite():
        return 0.0
    quantum = Decimal(1).scaleb(-int(digits))
    return float(amount.quantize(quantum, rounding=ROUND_HALF_UP))

# 路由前缀（中转 / 网关 / 本地代理）：见到就剥，剥完剩下的才是模型名。
_ROUTE_PREFIXES_PATH = Path(__file__).with_name("route_prefixes.json")
_ROUTE_PREFIXES = frozenset(
    str(item).strip().lower()
    for item in json.loads(_ROUTE_PREFIXES_PATH.read_text(encoding="utf-8"))["prefixes"]
)
# 厂牌前缀：`anthropic/claude-…`、`openai/gpt-…`、`google/gemini-…` 这类也要剥，只留模型名。
_VENDOR_PREFIXES = frozenset({
    "anthropic", "claude", "openai", "google", "googledeepmind", "deepmind", "xai", "x-ai",
    "meta", "meta-llama", "llama", "mistral", "mistralai", "deepseek", "moonshot", "moonshotai",
    "alibaba", "alibabacloud", "dashscope", "qwen", "zhipu", "zhipuai", "bigmodel", "minimax",
    "bytedance", "volcengine", "doubao", "cohere", "microsoft", "nvidia", "xiaomi", "stepfun",
})
# 「第一段不在已知厂牌内就丢」的判据：剩下的部分里出现了模型族关键词，说明第一段确实是路由壳。
_FAMILY_HINTS = (
    "gpt", "claude", "gemini", "gemma", "grok", "deepseek", "kimi", "qwen", "qwq", "glm",
    "minimax", "doubao", "seed", "mistral", "codestral", "devstral", "magistral", "command",
    "mimo", "step", "llama", "abab", "codex", "sonnet", "opus", "haiku", "fable", "mythos",
)
# 拼写变体（源里历史上出现过的写法）：统一到快照里的 canonical id。
_SPELLING_FIXES: tuple[tuple[str, str], ...] = (
    ("gpt-5.4mini", "gpt-5.4-mini"),
    ("gpt-5.4nano", "gpt-5.4-nano"),
    ("gpt-5.3-codexspark", "gpt-5.3-codex-spark"),
    ("gpt-5.3codexmax", "gpt-5.3-codex-max"),
    ("gpt-5.3codex", "gpt-5.3-codex"),
    ("gpt-5.2codex", "gpt-5.2-codex"),
    ("gpt-5.1codex", "gpt-5.1-codex"),
    ("gpt-5codex", "gpt-5-codex"),
    ("gpt-6.1sol", "gpt-6.1-sol"),
    ("gpt-6.1terra", "gpt-6.1-terra"),
    ("gpt-6astra", "gpt-6-astra"),
    ("gpt-6sol", "gpt-6-sol"),
    ("gpt-6luna", "gpt-6-luna"),
    ("gpt-5.6sol", "gpt-5.6-sol"),
    ("gpt-5.6terra", "gpt-5.6-terra"),
    ("gpt-5.6luna", "gpt-5.6-luna"),
)
# 别名表（契约 §3.2 点名的那几条 + 各家会话里真实出现过的写法）。
_ALIASES: dict[str, str] = {
    **{f"claude-opus-{version}-{effort}": "claude-opus-5.5"
       for version in ("5-5", "5.5") for effort in ("high", "medium", "max")},
    "gpt5": "gpt-5",
    "gpt-5-turbo": "gpt-5",
    "claude-sonnet-4-5": "claude-sonnet-4-5",
    "claude-4-5-sonnet": "claude-sonnet-4-5",
    "claude-4-6-sonnet": "claude-sonnet-4-6",
    "claude-4-5-opus": "claude-opus-4-5",
    "claude-4-6-opus": "claude-opus-4-6",
    "claude-4-7-opus": "claude-opus-4-7",
    "claude-4-8-opus": "claude-opus-4-8",
    "claude-opus-5-5": "claude-opus-5.5",  # 真实盘面同一型号的两种写法（-5-5 / 5.5），合并成一条免得账单里出现两行
    # 同一型号的变体写法（v4.2 §2 品牌/展示名不重名的要求）：sol / astra 是同一个官方档的别名，
    # 合并到 claude-sonnet-5 这一行；不带它们的显式映射时，`claude-sonnet-5-sol` 会走前缀兜底落到
    # 同一行、而 `claude-sonnet-5.5` 会走「包含兜底」错误落到 5.0 那一行（价目同档但型号名不对）。
    "claude-sonnet-5-sol": "claude-sonnet-5",
    "claude-sonnet-5-astra": "claude-sonnet-5",
    "claude-sonnet-5.5": "claude-sonnet-5-5",
    "claude-5-sonnet": "claude-sonnet-5",
    "sonnet-4-5": "claude-sonnet-4-5",
    "sonnet-4-6": "claude-sonnet-4-6",
    "sonnet-5": "claude-sonnet-5",
    "sonnet-5.5": "claude-sonnet-5-5",
    "opus-4-5": "claude-opus-4-5",
    "opus-4-6": "claude-opus-4-6",
    "opus-4-7": "claude-opus-4-7",
    "opus-4-8": "claude-opus-4-8",
    "haiku-4-5": "claude-haiku-4-5",
    "fable-5": "claude-fable-5",
    "mythos-5": "claude-mythos-5",
    "grok-4-7": "grok-4.7",
    "grok-4.7-latest": "grok-4.7",
    "grok-4-3": "grok-4.3",
    "kimi-k2.7-code": "kimi-k2.7-code",
    "gemini-3.5-pro": "gemini-3.5-pro",
    "deepseek-v4-pro": "deepseek-v4-pro",
}
# 尾巴剥离：先砍「预览 / 最新 / 免费」这类部署与计费标记，再砍日期与 v1:0 版本戳。
_TRAILING_WORDS = ("-preview-latest", "-preview", "-latest", "-free")
# 计费口径后缀：账单 / 网关把「怎么计费」也写进模型名尾巴（`-percall` `-per-call` `-per-token`
# `-flat` `-metered`），这一段不是型号的一部分，见到就剥。只剥结尾那一段：`claude-percall-x`
# 里的 percall 是中间段，原样保留（否则会把一个真模型名劈成两截）。
# normalize_model 进来第一件事就是整串 lower，所以表里写小写字面量即等于大小写不敏感。
_BILLING_SUFFIXES = ("-per-call", "-per-token", "-percall", "-metered", "-flat")
_DATE_SUFFIXES = (
    re.compile(r"-(?:19|20)\d{2}-\d{2}-\d{2}-v\d+$"),  # -2026-03-05-v1（bedrock 风格版本戳叠在日期后）
    re.compile(r"-(?:19|20)\d{6}-v\d+$"),  # -20241022-v1
    re.compile(r"-(?:19|20)\d{2}-\d{2}-\d{2}$"),  # -2026-03-05
    re.compile(r"-(?:19|20)\d{6}$"),  # -20250929
    re.compile(r"-\d{8}$"),  # -20251101（不带世纪的写法也认）
    re.compile(r"(?<=[a-z])-(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])$"),  # -1017（MMDD 版本戳：月份 01-12、日 01-31，前面必须是字母，别误伤 -9000）
    re.compile(r"-v\d+:\d+$"),  # -v1:0（必须带冒号，否则会吃掉 deepseek-v3）
)
# Claude 4/5 族（长上下文 200k 档）；gpt-6.x / 5.6 / 5.5 / 5.4 走 272k 档。
_CLAUDE_LONG_RE = re.compile(r"^claude-(?:opus|sonnet|haiku|fable|mythos)-(\d+)")
_OPENAI_LONG_IDS = frozenset({
    "gpt-6.1", "gpt-6.1-sol", "gpt-6.1-terra", "gpt-6", "gpt-6-astra", "gpt-6-sol", "gpt-6-luna",
    "gpt-5.6", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna", "gpt-5.5", "gpt-5.4", "codex-auto-review",
})
_OPENAI_LONG_PREFIXES = ("gpt-5.6-", "gpt-6-", "gpt-6.")
_GROK_LONG_IDS = frozenset({"grok-4.7"})

PRICE_BOOK_PATH = Path(__file__).with_name("price_book.json")
OVERRIDE_RELATIVE = ("policies", "annual_price_book.json")


@dataclass(frozen=True)
class Price:
    """一档生效单价（USD / 1M tokens），四维齐全。"""

    input: float = 0.0
    cached_input: float = 0.0
    cache_write: float = 0.0
    output: float = 0.0

    def scaled(self, mult: float) -> "Price":
        """四维同乘一个系数（service_tier 乘数 / grok 的全档长上下文都用它）。"""
        if mult == 1.0:
            return self
        return _tidy(Price(self.input * mult, self.cached_input * mult, self.cache_write * mult, self.output * mult))

    def as_dict(self) -> dict[str, float]:
        """转成 JSON 友好的四维字典（渲染与调试用）。"""
        return {"input": self.input, "cached_input": self.cached_input,
                "cache_write": self.cache_write, "output": self.output}


# 未收录模型的价（v3.3 §8.2）：四维全 0，不再退到到 Claude Sonnet 的 $3 / $15。
# 名字沿用 DEFAULT_PRICE 只为不打破旧 import，语义已经是「查不到价 = 0」。
UNKNOWN_MODEL_ID = "unknown"  # resolve() 对未知模型统一给这个 canonical id（census 靠它过滤 by_model）
UNKNOWN_PRICE = Price(input=0.0, cached_input=0.0, cache_write=0.0, output=0.0)  # 未知模型价：四维全 0
DEFAULT_PRICE = UNKNOWN_PRICE  # 对齐旧名：含义已从「Sonnet 兜底价」改成「查不到价 = 0」
# 无价模型在产物里的标记：成本记 `None`（不是 0），并且不进 `cost.by_model`。
UNPRICED_MODEL_ID = UNKNOWN_MODEL_ID  # 同义名：写「无价」的地方读它，比 "unknown" 更说得清意图
# 同族代理价条目的标记（价目表里 source 字段的取值）：有价、可按代理价正常计费，但不是官方价。
PROXY_SOURCE = "family-proxy"


@dataclass(frozen=True)
class ModelBill:
    """单个模型的账单记录（产物里「这个模型花了多少」的唯一来源）。

    `cost=None` 与 `cost=0.0` 是两件事，别混：
      - `cost=None` + `priced=False`：价目里没这个模型的价 —— **没算**，不是「免费」，
        它的 token 仍计入总量（`tokens`），只是不进 `cost.by_model`；
      - `cost=0.0` + `priced=True`：有价，只是这一份用量正好不花钱（比如 0 token）。
    """

    model: str  # canonical（查不到价时留规范化名，让产物说得清是哪个模型没价；名字为空才是 UNPRICED_MODEL_ID）
    priced: bool
    tokens: int
    cost: float | None


# ---------------------------------------------------------------- 规范化

def normalize_model(raw: str) -> str:
    """把各家会话里的原始模型名规范化成快照里的 canonical id（纯字符串规则，不查表）。

    依次：去空白与大小写 → 剥路由/厂牌前缀（`cpa/` `openrouter/` `anthropic/` `openai/` `google/` …，
    第一段不是已知厂牌但后面确实是模型名也丢）→ 去 `@` 版本尾巴与 `:` 版本戳 → 下划线转连字符 →
    拼写变体（`gpt5.4mini` → `gpt-5.4-mini`）→ 去 `-preview` / `-latest` / 计费口径后缀
    （`-percall` / `-per-call` / `-per-token` / `-flat` / `-metered`）/ 日期后缀 / `-v1:0` → 已知别名表。

    前缀兜底（`gpt-6.1-terra-x` → `gpt-6.1-terra`）需要价目表，落在 `PriceBook.resolve()` 里。
    """
    s = (raw or "").strip().lower()
    if not s:
        return ""
    # 1) 路由 / 厂牌前缀：可能叠好几层（openrouter/anthropic/claude-…），一层层剥。
    while "/" in s:
        head, tail = s.split("/", 1)
        tail = tail.strip()
        if not tail:
            s = head
            break
        if head in _ROUTE_PREFIXES or head in _VENDOR_PREFIXES:
            s = tail
            continue
        if any(hint in tail for hint in _FAMILY_HINTS):
            s = tail
            continue
        break
    # bedrock 风格 `anthropic.claude-3-5-sonnet`：点号厂牌前缀同样剥掉。
    if "." in s:
        head, tail = s.split(".", 1)
        if tail and (head in _ROUTE_PREFIXES or head in _VENDOR_PREFIXES):
            s = tail
    # 2) `@` 后的版本尾巴 / `:` 版本戳（`-v1:0` / `:0`）都不参与比价。
    if "@" in s:
        s = s.split("@", 1)[0]
    if ":" in s:
        s = s.split(":", 1)[0]
    s = s.replace("_", "-")
    while "--" in s:
        s = s.replace("--", "-")
    s = s.strip("-")
    # 3) 官方 id 里 `gpt5` 一律写成 `gpt-5`（cockpit rust 同款规则）。
    if s.startswith("gpt5"):
        s = "gpt-5" + s[4:]
    for from_, to_ in _SPELLING_FIXES:
        s = s.replace(from_, to_)
    # 4) 尾巴：预览词 / 计费口径 → 日期 → 版本戳（循环，因为可能叠着 `-preview-latest-20260305`，
    #    或者 `-percall-20260101`：剥掉日期后尾巴才露出 `-percall`，得再来一轮）。
    changed = True
    while changed and s:
        changed = False
        for word in (*_TRAILING_WORDS, *_BILLING_SUFFIXES):
            if s.endswith(word) and len(s) > len(word):
                s = s[: -len(word)]
                changed = True
        for pattern in _DATE_SUFFIXES:
            trimmed = pattern.sub("", s)
            if trimmed and trimmed != s:
                s = trimmed
                changed = True
    # 5) 别名表：只认完整匹配（`claude-sonnet-4-5` 这种已经是 canonical，表里留着是为了可读性）。
    return _ALIASES.get(s, s)


# 未收录新模型的同族近亲估算：按模型家族（brand）+ 子系列（opus/sol/flash…）+ 版本距离挑最近条目。
# 只给真实模型名兜底，认不出家族的占位/乱名仍走「未计价」路径（不 invent 一个美元数）。
_MODEL_SUBFAMILY_WORDS: tuple[str, ...] = (
    "opus", "sonnet", "haiku", "fable", "mythos", "astra", "sol", "luna", "terra",
    "flash", "pro", "max", "plus", "mini", "nano", "codex", "coder", "reasoner",
    "thinking", "instruct", "chat", "preview", "lite",
)
# 占位 / 测试用的假模型名继续保留「未计价」边界（不拿通用入门参考价给它编钱）。
_UNPRICED_MARKERS: tuple[str, ...] = (
    "mystery", "nope", "synthetic", "unpriced", "placeholder", "fixture",
    "made-up", "madeup", "not-a-model",
)
_PLACEHOLDER_TOKENS = frozenset({
    "unknown", "dummy", "fake", "test", "demo", "sample", "example",
    "null", "none", "nan", "fixture", "unpriced",
})
# 无厂牌可认、或同族候选都缺席时，用入门档参考价估一个正数单价（不再把真实模型记成 —）。
_GENERIC_REFERENCE_IDS: tuple[str, ...] = (
    "deepseek-v4-flash", "qwen3.8-flash", "gemini-2.5-flash",
)
_MODEL_DISPLAY_BRANDS: tuple[tuple[str, str], ...] = (
    ("chatgpt", "ChatGPT"), ("deepseek", "DeepSeek"), ("minimax", "MiniMax"),
    ("doubao", "Doubao"), ("chatglm", "ChatGLM"), ("qwen", "Qwen"), ("qwq", "QwQ"),
    ("gpt", "GPT"), ("glm", "GLM"), ("claude", "Claude"), ("gemini", "Gemini"),
    ("gemma", "Gemma"), ("grok", "Grok"), ("kimi", "Kimi"), ("moonshot", "Moonshot"),
    ("mimo", "MiMo"),
    ("llama", "Llama"), ("mistral", "Mistral"), ("codestral", "Codestral"),
    ("devstral", "Devstral"), ("magistral", "Magistral"), ("pixtral", "Pixtral"),
    ("command", "Command"), ("nova", "Nova"), ("step", "Step"), ("seed", "Seed"),
    ("abab", "ABAB"), ("o1", "o1"), ("o3", "o3"), ("o4", "o4"),
)

# 快照里的 canonical id → 展示名（只读内置快照，供 product_model_display 在 persona policy 未命中时使用）。
_SNAPSHOT_DISPLAY_CACHE: tuple[dict[str, str], tuple[str, ...]] | None = None


def _snapshot_display_data() -> tuple[dict[str, str], tuple[str, ...]]:
    global _SNAPSHOT_DISPLAY_CACHE
    if _SNAPSHOT_DISPLAY_CACHE is None:
        names: dict[str, str] = {}
        try:
            data = json.loads(PRICE_BOOK_PATH.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        models = data.get("models") if isinstance(data, dict) else None
        if isinstance(models, dict):
            for key, entry in models.items():
                if isinstance(entry, dict):
                    name = str(entry.get("name") or "").strip()
                    if name:
                        names[str(key)] = name
        prefix_keys = tuple(sorted(names, key=lambda key: (-len(key), key)))
        _SNAPSHOT_DISPLAY_CACHE = (names, prefix_keys)
    return _SNAPSHOT_DISPLAY_CACHE


def _snapshot_display_name(canonical: str) -> str:
    """快照里已收录的 canonical id → 官方展示名；未收录返回空串（交给通用格式化）。"""
    names, prefix_keys = _snapshot_display_data()
    if not canonical or not names:
        return ""
    if canonical in names:
        return names[canonical]
    alias = _ALIASES.get(canonical)
    if alias and alias in names:
        return names[alias]
    for key in prefix_keys:
        if not canonical.startswith(key + "-"):
            continue
        # 尾巴是另一段版本号（`claude-opus-5-7` / `gpt-6-3-astra`）时不要吞成短版本；
        # 只有 `-next…` / `-high` / `-x` 这类非数字后缀才沿用快照展示名（别制造假型号）。
        if not any(ch.isdigit() for ch in canonical[len(key) + 1:]):
            return names[key]
    return ""


def _is_placeholder_model(canonical: str) -> bool:
    """占位 / 测试假名判据：命中的名字保持「未计价」，不许被通用入门参考价兜成美元数。"""
    low = (canonical or "").strip().lower()
    if not low or low.startswith("<"):
        return True
    if any(marker in low for marker in _UNPRICED_MARKERS):
        return True
    tokens = {token for token in re.split(r"[-_/ .:]+", low) if token}
    return bool(tokens & _PLACEHOLDER_TOKENS)


def _looks_like_real_model(canonical: str) -> bool:
    """排除空串 / 占位名之后，像模型 id 的规范名才走通用入门参考价。"""
    low = (canonical or "").strip().lower()
    if len(low) < 2 or _is_placeholder_model(low):
        return False
    return any(ch.isalnum() for ch in low)


def product_model_display(model: str) -> str:
    """产品 `model_display` 规范：内部模型 id → 给用户看的名字。

    persona policy 的 `model_display.names` 命中时以 policy 为准；未命中时不再直接吐小写 kebab-case，
    而是先查价目快照里的官方展示名，再按品牌大小写 / 版本号规则格式化，保证知名与长尾模型都输出
    规范的展示名（如 `deepseek-v4.1-flash` → `DeepSeek V4.1 Flash`、`claude-opus-5.5` →
    `Claude Opus 5.5`、`gpt-6.3-astra` → `GPT-6.3 Astra`）；`-next…` 这类部署后缀连同后面的
    Gyro 重复声一起裁掉。
    """
    raw = str(model or "").strip()
    if not raw:
        return ""
    normalized = normalize_model(raw) or raw
    try:
        from ..chat.persona import model_display
    except ImportError:
        policy_shown = re.sub(r"-next\b.*$", "", normalized)
        policy_fallback = policy_shown
    else:
        policy_shown = str(model_display(normalized) or "").strip()
        policy_fallback = re.sub(r"-next\b.*$", "", normalized)
    if policy_shown and policy_shown != policy_fallback:
        # 命中 persona policy 的产品名：信任 policy 文案，只做轻量的幂等格式化。
        return _format_model_id(policy_shown)
    shown = policy_shown or policy_fallback or normalized
    known = _snapshot_display_name(shown) or _snapshot_display_name(normalized)
    if known:
        return known
    return _format_model_id(shown)


def _title_token(token: str) -> str:
    low = token.lower()
    if low in {"gpt", "glm", "ai"}:
        return low.upper()
    if low in {"qwen", "qwq"}:
        return "Qwen" if low == "qwen" else "QwQ"
    hit = re.fullmatch(r"(\d+)([a-z]+)", low)
    if hit:
        return hit.group(1) + hit.group(2).upper()
    return low[:1].upper() + low[1:]


def _join_model_parts(parts: list[str]) -> list[str]:
    """标题化 token；连续 1-2 位数字（`4-8` / `3-5`）合成点分版本号 `4.8` / `3.5`。"""
    out: list[str] = []
    index = 0
    while index < len(parts):
        part = parts[index]
        if part.isdigit() and index + 1 < len(parts) and parts[index + 1].isdigit():
            nums = [part]
            index += 1
            while (index < len(parts) and parts[index].isdigit()
                   and len(parts[index]) <= 2 and len(nums[-1]) <= 2):
                nums.append(parts[index])
                index += 1
            out.append(".".join(nums))
            continue
        out.append(_title_token(part))
        index += 1
    return out


def _format_model_id(model_id: str) -> str:
    """canonical / policy 展示名兜底成产品可读写法：`gpt-6.3-astra` → `GPT-6.3 Astra`。"""
    raw = str(model_id or "").strip()
    if not raw:
        return ""
    s = raw.replace("_", "-").replace(" ", "-").replace("/", "-")
    while "--" in s:
        s = s.replace("--", "-")
    s = s.strip("-").lower()
    # policy 已给出带内部大小写的产品名（如 Qwen3.8-Flash）时原样返回。
    if any(ch.isupper() for ch in raw[1:]):
        return raw
    hit = re.match(r"^(gpt)(?:-?(\d+(?:\.\d+)?))?(?:-(.*))?$", s)
    if hit:
        brand, ver, rest = hit.group(1), hit.group(2), hit.group(3)
        rest_parts = [part for part in (rest or "").split("-") if part]
        if ver and rest_parts and rest_parts[0].isdigit() and len(rest_parts[0]) <= 2:
            ver = f"{ver}.{rest_parts[0]}"
            rest_parts = rest_parts[1:]
        out = "GPT" + (f"-{ver}" if ver else "")
        if rest_parts:
            out += " " + " ".join(_join_model_parts(rest_parts))
        return out
    hit = re.match(r"^(qwen|qwq)(?:-?(\d+(?:\.\d+)?))?(?:-(.*))?$", s)
    if hit:
        brand, ver, rest = hit.group(1), hit.group(2), hit.group(3)
        out = _title_token(brand) + (ver or "")
        if rest:
            out += "-" + "-".join(_join_model_parts([part for part in rest.split("-") if part]))
        return out
    hit = re.match(r"^(deepseek)-?(v?\d+(?:\.\d+)?)?(?:-(.*))?$", s)
    if hit:
        brand, ver, rest = hit.group(1), hit.group(2), hit.group(3)
        if ver:
            version = ver[1:] if ver.lower().startswith("v") else ver
            out = f"DeepSeek V{version.replace('-', ' ')}"
        else:
            out = "DeepSeek"
        if rest:
            out += " " + " ".join(_join_model_parts([part for part in rest.split("-") if part]))
        return out
    if s.startswith("glm-"):
        rest = s[4:]
        if rest and rest[0].isdigit():
            parts = [part for part in rest.split("-") if part]
            return "GLM-" + " ".join(_join_model_parts(parts))
    for prefix, label in _MODEL_DISPLAY_BRANDS:
        if s.startswith(prefix):
            rest = s[len(prefix):].lstrip("-")
            parts = [part for part in rest.split("-") if part]
            return label + ((" " + " ".join(_join_model_parts(parts))) if parts else "")
    return " ".join(_join_model_parts([part for part in s.split("-") if part]))


# ---------------------------------------------------------------- 单价换算

def _tidy(price: Price) -> Price:
    """乘完把单价收敛到 6 位小数（浮点噪声不该漏进 JSON 和断言里）。"""
    return Price(
        input=round(price.input, PRICE_DECIMALS),
        cached_input=round(price.cached_input, PRICE_DECIMALS),
        cache_write=round(price.cache_write, PRICE_DECIMALS),
        output=round(price.output, PRICE_DECIMALS),
    )


def _as_float(value: Any) -> float | None:
    """JSON 里的数字可能是 int / float / 字符串；认不出返回 None（不猜）。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return None
    return None


def _price_from_entry(entry: dict[str, Any] | None, fallback: Price | None = None) -> Price:
    """条目 → 四维标准价。缺 cache_write 按 input × 1.25；缺 cached_input 按不打折（同 cockpit 口径）。

    `fallback=None`（默认）表示**没有兜底价**：条目里缺的那一维按 0 记。为什么不再借用 Sonnet 档：
    价目里 `default` 是空的，一旦缺字段就折成 $3 / $15，账单里就会冒出一个价目表根本没写过的数字，
    而用户看到的是「这台机器今年花了多少钱」——宁可记成没算，也不许编。显式传 `fallback` 才用兜底价。
    """
    if not isinstance(entry, dict):
        return fallback if fallback is not None else UNKNOWN_PRICE
    inp = _as_float(entry.get("input"))
    out = _as_float(entry.get("output"))
    base_in = fallback.input if fallback is not None else 0.0
    base_out = fallback.output if fallback is not None else 0.0
    inp = base_in if inp is None or inp < 0 else inp
    out = base_out if out is None or out < 0 else out
    cached = _as_float(entry.get("cached_input"))
    cached = inp if cached is None or cached < 0 else cached
    write = _as_float(entry.get("cache_write"))
    write = inp * DEFAULT_CACHE_WRITE_MULT if write is None or write < 0 else write
    return _tidy(Price(input=inp, cached_input=cached, cache_write=write, output=out))


def _priority_price(entry: dict[str, Any] | None, standard: Price) -> Price | None:
    """条目里的显式 priority 价（cockpit rust 的 priority 三档）；没有就返回 None（走 ×2）。"""
    if not isinstance(entry, dict):
        return None
    block = entry.get("priority")
    if not isinstance(block, dict):
        return None
    picked: dict[str, float] = {}
    for key in ("input", "cached_input", "cache_write", "output"):
        value = _as_float(block.get(key))
        if value is not None and value > 0:
            picked[key] = value
    if not picked:
        return None
    inp = picked.get("input", standard.input)
    return _tidy(Price(
        input=inp,
        cached_input=picked.get("cached_input", standard.cached_input),
        cache_write=picked.get("cache_write", inp * DEFAULT_CACHE_WRITE_MULT),
        output=picked.get("output", standard.output),
    ))


def _tier_key(service_tier: str) -> str:
    """service_tier 归一：`fast` 与 `priority` 同档，`standard`/`default`/`auto`/空都算标准档。"""
    return _TIER_ALIASES.get((service_tier or "").strip().lower(), TIER_STANDARD)


def _scale_long(price: Price, spec: dict[str, Any]) -> Price:
    """按 long_context 条目放大：显式绝对价优先，其次 all_mult，最后 input/cached/output 三档乘数。"""
    explicit: dict[str, float] = {}
    for key in ("input", "cached_input", "cache_write", "output"):
        value = _as_float(spec.get(key))
        if value is not None and value > 0:
            explicit[key] = value
    all_mult = _as_float(spec.get("all_mult"))
    if all_mult is not None and all_mult > 0:
        scaled = price.scaled(all_mult)
        return Price(
            input=explicit.get("input", scaled.input),
            cached_input=explicit.get("cached_input", scaled.cached_input),
            cache_write=explicit.get("cache_write", scaled.cache_write),
            output=explicit.get("output", scaled.output),
        )
    input_mult = _as_float(spec.get("input_mult")) or DEFAULT_LONG_INPUT_MULT
    cached_mult = _as_float(spec.get("cached_mult")) or DEFAULT_LONG_CACHED_MULT
    output_mult = _as_float(spec.get("output_mult")) or DEFAULT_LONG_OUTPUT_MULT
    return _tidy(Price(
        input=explicit.get("input", price.input * input_mult),
        cached_input=explicit.get("cached_input", price.cached_input * cached_mult),
        # 缓存写跟 input 价同倍数放大（缓存写本来就没有独立费率表，口径同 input × 1.25）。
        cache_write=explicit.get("cache_write", price.cache_write * input_mult),
        output=explicit.get("output", price.output * output_mult),
    ))


def _long_spec(canonical: str, entry: dict[str, Any] | None) -> dict[str, Any] | None:
    """长上下文规格：条目里写了就用条目的；覆盖价目没写时按契约的族表兜底。"""
    if isinstance(entry, dict):
        spec = entry.get("long_context")
        if isinstance(spec, dict):
            threshold = _as_float(spec.get("threshold"))
            if threshold is not None and threshold > 0:
                return spec
    if canonical in _GROK_LONG_IDS:
        return {"threshold": GROK_LONG_THRESHOLD, "all_mult": 2.0}
    if canonical in _OPENAI_LONG_IDS or canonical.startswith(_OPENAI_LONG_PREFIXES):
        return {"threshold": OPENAI_LONG_THRESHOLD, "input_mult": DEFAULT_LONG_INPUT_MULT,
                "cached_mult": DEFAULT_LONG_CACHED_MULT, "output_mult": DEFAULT_LONG_OUTPUT_MULT}
    hit = _CLAUDE_LONG_RE.match(canonical)
    if hit and int(hit.group(1)) >= 4:
        return {"threshold": DEFAULT_LONG_THRESHOLD_CLAUDE}
    return None


def _long_threshold(canonical: str, entry: dict[str, Any] | None) -> int | None:
    """这个模型的长上下文阈值（token）；没有长上下文档返回 None。"""
    spec = _long_spec(canonical, entry)
    if spec is None:
        return None
    threshold = _as_float(spec.get("threshold"))
    return int(threshold) if threshold else None


# ---------------------------------------------------------------- 价目表

def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """深合并：字典逐键递归，其余（数字 / 字符串 / 列表）整体替换。"""
    merged = dict(base)
    for key, value in override.items():
        current = merged.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = _deep_merge(current, value)
        else:
            merged[key] = value
    return merged


def _override_path() -> Path | None:
    """覆盖价目路径：<design_dir>/policies/annual_price_book.json；没配置 design_dir 就返回 None。

    data_dir 的解析沿用仓库既有的 `pam.base.design.design_dir()`，本模块不另造路径规则。
    """
    from ..base import design as design_module

    directory = design_module.design_dir()
    if directory is None:
        return None
    return Path(directory).joinpath(*OVERRIDE_RELATIVE)


class PriceBook:
    """价目快照 + 覆盖合并 + 解析。用 `PriceBook.load()` 拿实例，别直接 new。"""

    def __init__(self, data: dict[str, Any], *, path: Path | None = None,
                 override_path: Path | None = None) -> None:
        self.path = path
        self.override_path = override_path
        self.provided_models: set[str] = set()
        self.schema = str(data.get("schema") or "pam.annual_report.price_book/1")
        self.currency = str(data.get("currency") or "USD")
        # 取价日期（快照里的 `as_of`）：价目是一份**快照**，不是实时价，所以日期必须跟着产物走。
        # 标注点已经存在，不在这里另造一份：`census._notes()` 落成「价格快照 <日期>」进 `census.notes`，
        # `rpc` 再按目标语言重写成 "Price snapshot <日期>"（英文渠道）。要改口径就改那一处。
        self.as_of = str(data.get("as_of") or "")
        self.source = str(data.get("source") or "")
        models = data.get("models")
        self.models: dict[str, dict[str, Any]] = {
            str(key): dict(value) for key, value in (models.items() if isinstance(models, dict) else ())
            if isinstance(value, dict)
        }
        # 价目快照可选的兜底价：`default` 缺失 / 为 null（**当前快照就是 null**）时是 `None`，
        # 表示「价目表不声明兜底价」——未知模型记 unpriced（cost=None、priced=false），
        # 查到了条目但缺字段的那一维按 0 记。带上它也只补位已知条目的缺字段，绝不参与未知模型计价。
        declared_default = data.get("default")
        self.default: Price | None = (
            _price_from_entry(declared_default) if isinstance(declared_default, dict) else None)
        # 前缀兜底用的键表：长的优先（`gpt-5.6-sol` 要赢过 `gpt-5.6`）。
        self._prefix_keys = sorted(self.models, key=lambda key: (-len(key), key))
        # 一份价目快照内，同一型号只归一、匹配一次。档位和用量仍逐片计算，换表不复用。
        self._model_entries: dict[str, tuple[str, dict[str, Any] | None]] = {}
        self._noted: set[str] = set()  # 未知模型已记过 debug 的规范名（只记一次，别刷日志）

    # ---- 构造

    @classmethod
    def load(cls, path: str | Path | None = None, *, with_override: bool | None = None) -> "PriceBook":
        """读价目快照；默认读包内 price_book.json，再深合并 <design_dir>/policies/annual_price_book.json。

        `path` 显式给出时默认不套覆盖（测试 / 临时快照要可复现），需要覆盖就传 `with_override=True`。
        """
        explicit = path is not None
        book_path = Path(path) if explicit else PRICE_BOOK_PATH
        try:
            data = json.loads(book_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            if explicit:
                raise
            log.error("内置价目快照读不了，按空表处理（v3.3 口径：查不到价即 0 价）：%s（%s）", book_path, exc)
            data = {}
        if not isinstance(data, dict):
            raise ValueError(f"价目快照顶层必须是对象：{book_path}")
        apply_override = (not explicit) if with_override is None else with_override
        override_path: Path | None = None
        provided_models: set[str] = set()
        if apply_override:
            candidate = _override_path()
            if candidate is not None and candidate.exists():
                try:
                    override = json.loads(candidate.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    log.warning("覆盖价目读不了，按内置快照算：%s（%s）", candidate, exc)
                else:
                    if isinstance(override, dict):
                        data = _deep_merge(data, override)
                        if isinstance(override.get("models"), dict):
                            provided_models.update(override["models"])
                        override_path = candidate
                    else:
                        log.warning("覆盖价目顶层不是对象，忽略：%s", candidate)
        book = cls(data, path=book_path, override_path=override_path)
        book.provided_models = provided_models
        return book

    # ---- 查询

    def __len__(self) -> int:
        return len(self.models)

    def canonical_ids(self) -> list[str]:
        """快照里的全部 canonical id（排序后返回，渲染与自检用）。"""
        return sorted(self.models)

    def has(self, model: str) -> bool:
        """这个原始模型名能不能命中价目（精确 / 别名 / 前缀兜底，任一即算）。"""
        canonical, entry = self._lookup(model)
        return entry is not None and canonical != "unknown"

    def resolve(self, model: str) -> tuple[str, Price]:
        """原始模型名 → (canonical id, 标准档单价)。

        v3.3 §8.2：查不到价一律返回 `("unknown", Price(0,0,0,0))`（不再退到 Claude Sonnet 价），
        只记一次 debug。同族代理条目（`source == "family-proxy"`）算「有价」，
        返回它自己的 canonical id，调用方再用 `is_proxied()` 判断这是代理价而非官方价。
        """
        canonical, entry = self._lookup(model)
        if entry is None:
            self._note_unknown(model)
            return UNKNOWN_MODEL_ID, UNKNOWN_PRICE
        return canonical, _price_from_entry(entry, self.default)

    def is_priced(self, model: str) -> bool:
        """这个模型有没有真实价（供 census 过滤 `cost.by_model`）。

        真 = 价目里查到了条目、且四维不全是 0。同族代理价算真（它有可用的代理价）；
        查不到价的返回 False —— 这类模型 Token 照常计入总数，只是不进账单榜。
        """
        _, entry = self._lookup(model)
        if entry is None:
            return False
        price = _price_from_entry(entry, self.default)
        return price.input > 0 or price.cached_input > 0 or price.cache_write > 0 or price.output > 0

    def is_proxied(self, model: str) -> bool:
        """这个模型是不是按同族代理价计费的（`source == "family-proxy"`，官方价未收录）。"""
        _, entry = self._lookup(model)
        if entry is None:
            return False
        return str(entry.get("source") or "") == PROXY_SOURCE

    def price_basis(self, model: str) -> str:
        canonical, entry = self._lookup(model)
        if entry is None or not self.is_priced(model):
            return "unpriced"
        if self.is_proxied(model):
            return "family-proxy"
        if self.path != PRICE_BOOK_PATH or canonical in self.provided_models:
            return "provided"
        return "reference"

    def snapshot(self) -> dict[str, Any]:
        """公开的价目快照元数据（仅 currency / as_of，跟着产物走；缺字段不编造日期/来源）。

        schema / override_path / default / source 等内部信息只留在 PriceBook 实例上供计价与排障，
        不进入公开 snapshot。
        """
        return {
            "currency": self.currency,
            "as_of": self.as_of,
        }

    def display_name(self, model: str) -> str:
        """canonical 模型 id → 产品展示名：价目条目优先，其次走产品 `model_display` 规范。"""
        canonical, entry = self._lookup(model)
        if isinstance(entry, dict):
            name = str(entry.get("name") or "").strip()
            if name:
                return name
        label = canonical or str(model or "").strip()
        if not label or label.startswith("<") or "synthetic" in label.lower():
            return "未标注模型"
        shown = product_model_display(label)
        return _format_model_id(shown)

    def proxied_from(self, model: str) -> str:
        """同族代理价条目 → 代理自哪个型号（官方条目 / 未知返回空串）。"""
        canonical, entry = self._lookup(model)
        if not isinstance(entry, dict) or str(entry.get("source") or "") != PROXY_SOURCE:
            return ""
        return str(entry.get("proxied_from") or "")

    def bill(self, model: str, usage: Usage | None = None, *, long_context: bool = False,
             service_tier: str = "") -> ModelBill:  # default-ok: 空=沿用会话标准档，由调用方解析
        """单个模型的账单记录：`{model, priced, tokens, cost}`。

        价目里查不到的模型一律 `priced=False` / `cost=None`（**不进** `cost.by_model`，`cost.usd` 也不含它），
        它的 token 仍按 `tokens` 记账 —— 这就是「未知模型不会出现在 cost 里」的唯一实现点：
        无价 = 没算，不给任何兜底价（价目快照的 `default` 现在是 null）。
        `usage=None` 只问「这个模型有没有价」，`tokens` 给 0。
        `cost` 保留未舍入的精确美元金额；落盘 / 展示前的 half-up 留到账单汇总出口做一次。
        """
        canonical, entry = self._lookup(model)
        tokens = int(usage.total) if usage is not None else 0
        if entry is None or not self.is_priced(model):
            self._note_unknown(model)
            return ModelBill(model=canonical or UNPRICED_MODEL_ID, priced=False, tokens=tokens, cost=None)
        if usage is None:
            return ModelBill(model=canonical, priced=True, tokens=0, cost=0.0)
        # 这里与 `price_session` 走同一把尺（priced + cost），别再另写一份乘加
        price = self.priced(model, long_context=long_context, service_tier=service_tier)
        return ModelBill(model=canonical, priced=True, tokens=tokens,
                         cost=cost(usage, price))

    def priced(self, model: str, *, long_context: bool = False, service_tier: str = "") -> Price:  # default-ok: 空=default 档（价目乘数 ×1），不是安全默认值
        """原始模型名 → 生效单价（已按 service_tier 与长上下文档放大）。

        `long_context=True` 表示调用方已判定这次会话走长上下文档（census 用 Session.long_context）；
        要按用量自动判阈值，用 `price_for_usage()`。
        """
        canonical, entry = self._lookup(model)
        if entry is None:
            self._note_unknown(model)
            return UNKNOWN_PRICE  # 未知模型：任何档位乘出来都是 0，直接给 0 免得白算
        return self._effective(canonical, entry, long_context=long_context, service_tier=service_tier)

    def price_for_usage(self, model: str, usage: Usage, *, service_tier: str = "") -> Price:  # default-ok: 空=default 档（价目乘数 ×1），不是安全默认值
        """按单轮上下文判档，Claude 上下文包括缓存写入。"""
        canonical, entry = self._lookup(model)
        if entry is None:
            self._note_unknown(model)
            return UNKNOWN_PRICE  # 同上：查不到价就是 0，长上下文/档位都无从谈起
        threshold = _long_threshold(canonical, entry)
        used = _context_tokens(canonical, usage)
        long_context = threshold is not None and used > threshold
        return self._effective(canonical, entry, long_context=long_context, service_tier=service_tier)

    # ---- v4.2 §1.5：长上下文阈值（公开包装）+ 逐片计费

    def long_threshold(self, model: str) -> int | None:
        """这个模型的长上下文阈值（token）；没有长上下文档 / 查不到价返回 None。

        公开包装：解析层手里的 `PriceBook` 实例也能问阈值，不必再走模块级 `long_threshold()`
        重新加载一份快照（那一条给「手上没有价目」的场景用）。
        """
        canonical, entry = self._lookup(model)
        return _long_threshold(canonical, entry)

    def price_session(self, session: Session) -> SessionPrice:
        """一场会话的钱（USD）——**逐片**口径，v4.2 唯一合法口径。

        为什么不再整场累计判阈值：`Session.usage` 是整场相加，一场 60 轮 × 5K 的老会话累计 300K，
        拿它比 200K 阈值就会把整场乘 2 倍长上下文价（2,144 场虚高的根因，见 census L665–674）。
        现在只认解析层逐轮判定的 `UsageSlice.long_context`：

          - `session.slices` 非空：逐片 `priced(slice.model or session.model, long_context=slice.long_context,
            service_tier=slice.service_tier or session.service_tier)`，`usd += cost(slice.usage, price)`；
          - `session.slices` 为空（老数据 / 估算会话 / 拿不到逐轮粒度）：按 `session.long_context`
            （默认 False）单一档计一次，**绝不**拿累计 token 自动判阈值；
          - 未知 / 无价模型：0 价、记进 `unknown_models`，不进账单名次（census 靠它过滤 by_model）。
        """
        total = Decimal(0)
        savings = Decimal(0)
        long_slices = 0
        unknown: list[str] = []
        seen: set[str] = set()
        rows: list[SlicePrice] = []

        def charge(raw_model: str, usage: Usage, long_context: bool, service_tier: str) -> None:
            """一片（或老会话那唯一一档）：累加金额、吃长上下文的片数、无价模型名、逐片明细。"""
            nonlocal total, savings, long_slices
            if not usage.total and not usage.reasoning:
                return  # 没有任何 token 的片（空会话 / 全 0 轮）既不花钱也不占 unknown 名额
            name = (raw_model or "").strip()
            canonical, entry = self._lookup(name)
            price = self.priced(name, long_context=long_context, service_tier=service_tier)
            # 只要模型有可计算的参考价（含同族代理价 / 未收录新模型的近亲估算价），就按四维算钱。
            # 只有真的查不到任何参考价的乱名 / 占位才记 unpriced，不把 incomplete_rollout 整项归零。
            if entry is None or not _is_real_price(price):
                key = canonical or UNKNOWN_MODEL_ID
                if key not in seen:  # 同一场里同一个无价模型只记一次，别让 unknown_models 里堆重复
                    seen.add(key)
                    unknown.append(key)
                rows.append(SlicePrice(model=key, long_context=bool(long_context), tokens=int(usage.total),
                                       usd=0.0, cache_savings_usd=0.0, unpriced_tokens=usage.total))
                return  # 0 价：金额不加（也不进账单名次，census 用 unknown_models 过滤）
            # 按生效价（而不是价目原始字段）覆盖四维：缺 cached_input / cache_write 时 _price_from_entry
            # 已给出推导价，token 仍要按该估算价计入，不能因为原始条目没写那一维就整项当未计价。
            covered = Usage(**{dim: getattr(usage, dim) for dim in ("input", "cached_input", "cache_write", "output")
                               if getattr(price, dim) > 0
                               and not (dim == "input" and usage.unsplit_input())})
            piece = _exact_cost(covered, price)
            saved = _exact_cache_savings(covered, price)
            total += piece
            savings += saved
            rows.append(SlicePrice(model=canonical, long_context=bool(long_context), tokens=int(usage.total),
                                   usd=float(piece), cache_savings_usd=float(saved),
                                   usd_exact=piece, cache_savings_usd_exact=saved,
                                   unpriced_tokens=usage.total - covered.total))
            # 只有「这个模型真的有长上下文档」时，long_context=True 的片子才真吃到了放大价
            if long_context and _long_threshold(canonical, entry) is not None:
                long_slices += 1

        if session.slices and not session.estimated:
            for item in session.slices:
                charge(item.model or session.model, item.usage.measured(), bool(item.long_context),
                       item.service_tier or session.service_tier)
        elif not session.estimated:
            charge(session.model, session.measured_usage(), bool(session.long_context), session.service_tier)
        # 中间逐片 / 逐场都用未舍入的十进制定点成本累计，最终出口由 billing 一次 half-up。
        return SessionPrice(usd=float(total), long_context_slices=long_slices,
                            unknown_models=tuple(unknown), by_slice=tuple(rows),
                            cache_savings_usd=float(savings),
                            usd_exact=total, cache_savings_usd_exact=savings)

    # ---- 内部

    def _lookup(self, model: str) -> tuple[str, dict[str, Any] | None]:
        """原始名 → (canonical, 条目)：精确 → 别名 → 前缀兜底 → 包含兜底。"""
        raw = (model or "").strip()
        if not raw:
            return "unknown", None
        if raw not in self._model_entries:
            self._model_entries[raw] = self._resolve_entry(raw)
        return self._model_entries[raw]

    def _resolve_entry(self, raw: str) -> tuple[str, dict[str, Any] | None]:
        canonical = normalize_model(raw)
        entry = self.models.get(canonical)
        if entry is not None:
            return canonical, entry
        alias = _ALIASES.get(canonical)
        if alias and alias in self.models:
            return alias, self.models[alias]
        prefixed = self._match_prefix(canonical)
        if prefixed is not None:
            return prefixed, self.models[prefixed]
        contained = self._match_contains(canonical)
        if contained is not None:
            return contained, self.models[contained]
        family = self._match_family(canonical)
        if family is not None:
            return canonical, family
        return canonical or "unknown", None

    def _match_family(self, canonical: str) -> dict[str, Any] | None:
        """未收录的新模型：按家族 + 子系列 + 版本距离找同族近亲条目，合成估算价。

        价目表有同品牌的按同族找近亲；没有同品牌候选但像真实模型 id 的
        （如 `hy4-flash`），按共同子系列（flash / pro / mini…）找通用参考价，没有子系列时用
        入门档参考条目；占位名 / 空名仍返回 None，保留「查不到价 = 未计价」的诚实边界。
        合成条目不写回 self.models，只随本次查询生效。
        """
        if not canonical or _is_placeholder_model(canonical):
            return None
        brand = model_brand_id(canonical)
        canon_low = canonical.lower()
        canon_sub = {word for word in _MODEL_SUBFAMILY_WORDS if word in canon_low}
        candidates = []
        if brand != BRAND_UNKNOWN:
            candidates = [key for key in self.models if model_brand_id(key) == brand]
        if not candidates:
            if not _looks_like_real_model(canonical):
                return None
            if canon_sub:
                candidates = [
                    key for key in self.models
                    if canon_sub & {word for word in _MODEL_SUBFAMILY_WORDS if word in key.lower()}
                ]
            if not candidates:
                # 只认列出的参考型号。自定义快照中任意一条有价记录不能代表缺席的品牌。
                candidates = [key for key in _GENERIC_REFERENCE_IDS if key in self.models]
        if not candidates:
            return None
        canon_vers = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", canon_low)]
        canon_tokens = {token for token in re.split(r"[- ]+", canon_low) if token}

        def sort_key(key: str) -> tuple[Any, ...]:
            low = key.lower()
            sub = {word for word in _MODEL_SUBFAMILY_WORDS if word in low}
            sub_penalty = 0 if (not canon_sub or canon_sub & sub) else 1
            extra = len(sub - canon_sub) if canon_sub else 0
            key_vers = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", low)]
            if canon_vers and key_vers:
                dist = abs(canon_vers[0] - key_vers[0])
            elif canon_vers:
                dist = 999.0
            else:
                dist = 0.0
            key_tokens = {token for token in re.split(r"[- ]+", low) if token}
            overlap = -len(canon_tokens & key_tokens)
            return (sub_penalty, extra, dist, overlap, -len(key), key)

        chosen = min(candidates, key=sort_key)
        entry = dict(self.models[chosen])
        entry["name"] = _format_model_id(product_model_display(canonical))
        entry["source"] = "family-near"
        entry["proxied_from"] = chosen
        return entry

    def _match_prefix(self, canonical: str) -> str | None:
        """前缀匹配兜底：`gpt-6.1-terra-x` → `gpt-6.1-terra`（边界必须是 `-`，避免 gpt-5 抢 gpt-5.5）。"""
        for key in self._prefix_keys:
            if canonical.startswith(key + "-"):
                tail = canonical[len(key) + 1:]
                # 尾巴是另一段版本号（`gpt-6-3-astra` / `claude-opus-5-7`）时交给同族/展示格式化，
                # 不要把它吞成短版本（否则账单里会冒出 `GPT-6` / `Claude Opus 5` 的假型号）。
                if tail[:1].isdigit():
                    continue
                return key
        return None

    def _match_contains(self, canonical: str) -> str | None:
        """包含兜底：`some-gpt-5.6-luna-thing` 这类带前缀壳的名字也能落到官方档位。"""
        for key in self._prefix_keys:
            if len(key) < 6 or key not in canonical:
                continue
            index = canonical.find(key)
            tail = canonical[index + len(key):]
            if tail[:1].isdigit() or (len(tail) > 1 and tail[0] in ".-" and tail[1].isdigit()):
                continue
            return key
        return None

    def _effective(self, canonical: str, entry: dict[str, Any] | None, *, long_context: bool,
                   service_tier: str) -> Price:
        """标准价 → （长上下文放大）→ service_tier 乘数，顺序与 cockpit rust 一致。"""
        standard = _price_from_entry(entry, self.default)
        tier = _tier_key(service_tier)
        priority = _priority_price(entry, standard) if tier == TIER_PRIORITY else None
        if priority is not None:
            price, multiplier = priority, 1.0  # 显式 priority 价即最终价，不再乘 ×2
        else:
            price, multiplier = standard, _TIER_MULTIPLIERS.get(tier, 1.0)
        if long_context:
            spec = _long_spec(canonical, entry)
            if spec is not None:
                price = _scale_long(price, spec)
        return price.scaled(multiplier)

    def _note_unknown(self, model: str) -> None:
        """未知模型只记一条 debug（扫 6500 个文件时同一个怪名字会撞上千次，别刷 warning）。"""
        key = normalize_model(model) or (model or "").strip().lower()
        if not key or key in self._noted:
            return
        self._noted.add(key)
        log.debug("价目表里没有 %r（规范化后 %r），按 0 价计入", model, key)


# ---------------------------------------------------------------- 计费

_MILLION = Decimal(TOKENS_PER_UNIT)


def _exact_breakdown(usage: Usage, price: Price) -> dict[str, Decimal]:
    """四维花费的十进制精确拆账（USD），未到落盘 / 展示出口不舍入。"""
    parts = {
        "input": Decimal(int(usage.input)) * Decimal(str(price.input)) / _MILLION,
        "cached_input": Decimal(int(usage.cached_input)) * Decimal(str(price.cached_input)) / _MILLION,
        "cache_write": Decimal(int(usage.cache_write)) * Decimal(str(price.cache_write)) / _MILLION,
        "output": Decimal(int(usage.output)) * Decimal(str(price.output)) / _MILLION,
    }
    parts["total"] = parts["input"] + parts["cached_input"] + parts["cache_write"] + parts["output"]
    return parts


def _exact_cost(usage: Usage, price: Price) -> Decimal:
    return _exact_breakdown(usage, price)["total"]


def breakdown(usage: Usage, price: Price) -> dict[str, float]:
    """四维花费拆账（USD）：{input, cached_input, cache_write, output, total}。"""
    return {key: float(value) for key, value in _exact_breakdown(usage, price).items()}


def cost(usage: Usage, price: Price) -> float:
    """一份用量按一档单价要花多少钱（USD，未舍入的精确金额）。"""
    return float(_exact_cost(usage, price))


def _exact_cache_savings(usage: Usage, price: Price) -> Decimal:
    return (Decimal(int(usage.cached_input))
            * (Decimal(str(price.input)) - Decimal(str(price.cached_input))) / _MILLION)


def cache_savings(usage: Usage, price: Price) -> float:
    """缓存读省下来的钱（USD，未舍入）：cached_input × (input 价 − 缓存读价) / 1e6。"""
    return float(_exact_cache_savings(usage, price))


# ---------------------------------------------------------------- 长上下文阈值（v4.2 契约 §1，解析层逐轮判定用）
# 解析器在**每一轮**回包上就要判断「这一轮自己的输入上下文有没有超该模型的阈值」，好把它落进正确的
# UsageSlice。它们手里没有 PriceBook（扫描层不该为了读一个阈值去构造整份价目），所以这里给一组
# 模块级入口：只读默认价目快照，阈值表按需构建一次并缓存。价目覆盖文件改动后由 clear_threshold_cache() 失效。

_THRESHOLD_CACHE: dict[str, int | None] = {}


def long_threshold(model: str) -> int | None:
    """这个模型的长上下文阈值（token）；没有长上下文档 / 未知模型返回 None。"""
    key = (model or "").strip()
    if key in _THRESHOLD_CACHE:
        return _THRESHOLD_CACHE[key]
    canonical, entry = PriceBook.load()._lookup(key)  # 同模块内复用私有查询，别再抄一份规范化
    threshold = _long_threshold(canonical, entry)
    _THRESHOLD_CACHE[key] = threshold
    return threshold


def _context_tokens(canonical: str, usage: Usage) -> int:
    return usage.input + usage.cached_input + (usage.cache_write if canonical.startswith("claude-") else 0)


def is_long_context(model: str, usage: Usage) -> bool:
    """按与 price_for_usage 相同的口径判档。"""
    threshold = long_threshold(model)
    if not threshold:
        return False
    return _context_tokens(normalize_model(model), usage) > threshold


def clear_threshold_cache() -> None:
    """价目覆盖改动 / 测试换快照后调用：阈值缓存同时整表作废（含 `price_session` 的默认价目句柄）。"""
    global _SNAPSHOT_DISPLAY_CACHE
    _THRESHOLD_CACHE.clear()
    _SNAPSHOT_DISPLAY_CACHE = None
    _reset_default_book()


# ---------------------------------------------------------------- 逐片计费（v4.2 契约 §1.5）
# 一场会话的钱不再由「整场累计 token 猜长上下文」得出，而是解析层逐轮判定的切片相加：
#   usd = Σ cost(slice.usage, priced(slice.model or session.model, long_context=slice.long_context, ...))
# 老数据（slices 为空）退回单档 `session.long_context`（默认 False），宁可少算也不许再乘错 2 倍。


@dataclass(frozen=True)
class SlicePrice:
    """一片的钱与归属（census 的 models 榜靠它把多模型会话按当时跑的模型分开记）。"""

    model: str  # canonical（已规范化；"unknown" 表示查不到价，census 会把它挡在榜外）
    long_context: bool
    tokens: int
    usd: float
    cache_savings_usd: float  # 这一片缓存读省下来的钱（按同一档单价算）
    # 内部精确十进制值：下游汇总必须用它们，不能把已转成 float 的中间结果再加总 / 舍入。
    usd_exact: Decimal = Decimal(0)
    cache_savings_usd_exact: Decimal = Decimal(0)
    unpriced_tokens: int = 0


@dataclass(frozen=True)
class SessionPrice:
    """一场会话的账单（USD）+ 审计信息，census 直接落成 `cost.usd` / `cost.long_context_sessions`。"""

    usd: float
    long_context_slices: int  # 真吃了长上下文放大价的切片条数（flag=True 但模型无长上下文档的不算）
    unknown_models: tuple[str, ...]  # 无价模型（0 价，不进账单名次）；同一场里同名只记一次
    by_slice: tuple[SlicePrice, ...] = ()  # 逐片明细（老的空切片会话只有一条，model 取 session.model）
    cache_savings_usd: float = 0.0  # 全片缓存省下的钱之和
    # 未舍入的精确十进制总额：billing.build_cost / census 汇总只吃这两个字段，最终出口再 half-up。
    usd_exact: Decimal = Decimal(0)
    cache_savings_usd_exact: Decimal = Decimal(0)


_DEFAULT_BOOK: "PriceBook | None" = None


def _reset_default_book() -> None:
    """丢掉缓存的默认价目句柄（价目覆盖改动 / 测试换快照后由 clear_threshold_cache 触发）。"""
    global _DEFAULT_BOOK
    _DEFAULT_BOOK = None


def _default_book() -> PriceBook:
    """默认价目（含 <design_dir>/policies/annual_price_book.json 覆盖），进程内只读一次。

    扫 6500 个文件时 census 会对每场会话调一次 `price_session`，每次都重新解析那份 JSON 是纯浪费。
    """
    global _DEFAULT_BOOK
    if _DEFAULT_BOOK is None:
        _DEFAULT_BOOK = PriceBook.load()
    return _DEFAULT_BOOK


def _is_real_price(price: Price) -> bool:
    """四维里有任意一维 > 0 才算「这个模型真有价」（与 is_priced 同口径，供逐片计费快速过滤）。"""
    return price.input > 0 or price.cached_input > 0 or price.cache_write > 0 or price.output > 0


def price_session(session: Session, *, book: PriceBook | None = None) -> SessionPrice:
    """一场会话的钱（逐片口径）。`book=None` 时用默认价目（含 design_dir 覆盖，进程内缓存）。"""
    return (book or _default_book()).price_session(session)


# ---------------------------------------------------------------- 品牌标识闭集（v4.2 契约 §2）
# 数据层给出规范 brand_id，前端只查表、绝不用名字正则猜图标。两处映射是**同一份闭集枚举**：
# 认不出的统一 `unknown`，前端拿到 `unknown` / 空时回退用 id 或 name。小写 snake。

BRAND_UNKNOWN = "unknown"

# §2.1 agent 键 → brand_id（Harness 与模型家族严格分离：claude → claude_code，不是 anthropic）。
AGENT_BRAND_IDS: dict[str, str] = {
    "claude": "claude_code",
    "codex": "codex",
    "dsh": "dsh",
    "familiar": "familiar",
    "antigravity": "antigravity",
    "gemini": "gemini_cli",
    "cursor": "cursor",
    "cursor_db": "cursor",  # cursor 的 SQLite（state.vscdb）解析器：同一个产品
    "opencode": "opencode",
    "pi": "pi",
    "devin": "devin",
    "qoder": "qoder",
    "workbuddy": "workbuddy",
    "grok_bot": "grok_bot",
    "omp": "omp",
    "zcode": "zcode",
    "craft_agents": "craft_agents",
    "kilo": "kilo",
    "mimo_code": "mimo_code",
    "grok": "grok",
    "kimi": "kimi",
    "cline": "cline",
    "copilot": "copilot",
    "codebuddy": "codebuddy",
    "hermes": "hermes",
    "openclaw": "openclaw",
    "droid": "droid",
    "muse": "muse",
    "windsurf": "windsurf",  # 预留（本轮无解析器）
    "kiro": "kiro",  # 预留（本轮无解析器）
}

# 源里 / 前端传过来的写法变体（大小写、连字符、下划线、产品全名）：归一后再查上面那张闭集表。
_AGENT_BRAND_ALIASES: dict[str, str] = {
    "claude_code": "claude_code",
    "claudecli": "claude_code",
    "gemini_cli": "gemini_cli",
    "geminicli": "gemini_cli",
    "codex_cli": "codex",
    "copilot_cli": "copilot",
    "gh_copilot": "copilot",
    "github_copilot": "copilot",
    "kimi_code": "kimi",
    "factory_droid": "droid",
    "cursor_cli": "cursor",
    "grok_build": "grok",
    "deepseek_harness": "dsh",
    "qoder_cli": "qoder",
    "hermes_agent": "hermes",
    "oh_my_pi": "omp",
    "ompi": "omp",
    "kilo_code": "kilo",
    "work_buddy": "workbuddy",
    "z_code": "zcode",
}

# §2.2 canonical 模型 id 前缀 → 模型家族 brand_id（先 normalize_model，再按这张表判）。
MODEL_BRAND_PREFIXES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("claude-",), "anthropic"),
    (("gpt-", "o1", "o3", "o4", "codex-", "chatgpt-"), "openai"),
    (("deepseek-",), "deepseek"),
    (("gemini-", "gemma-"), "google"),
    (("grok-",), "xai"),
    (("kimi-", "moonshot-", "k2"), "moonshot"),
    (("qwen", "qwq-", "tongyi-"), "alibaba"),
    (("llama-",), "meta"),
    (("mistral-", "codestral-", "devstral-", "magistral-", "pixtral-"), "mistral"),
    (("chatglm-", "glm-"), "zhipu"),
    (("minimax-", "abab-"), "minimax"),
    (("doubao-", "seed-"), "bytedance"),
    (("command-",), "cohere"),
    (("nova-",), "amazon"),
)


def _brand_key(raw: str) -> str:
    """agent 键归一：小写、连字符/空格/点一律当分隔符折成下划线，多余下划线折掉。"""
    s = (raw or "").strip().lower()
    for sep in ("-", " ", ".", "\\", "/"):
        s = s.replace(sep, "_")
    while "__" in s:
        s = s.replace("__", "_")
    return s.strip("_")


def agent_brand_id(agent_id: str) -> str:
    """agent 键（`sources.agent` / `Source.id`）→ 规范 brand_id（§2.1 闭集；认不出 `unknown`）。

    大小写 / 连字符 / 下划线容错：`Cursor_DB`、`cursor-db`、`cursor db` 都是 `cursor`。
    """
    key = _brand_key(agent_id)
    if not key:
        return BRAND_UNKNOWN
    brand = AGENT_BRAND_IDS.get(key)
    if brand:
        return brand
    return _AGENT_BRAND_ALIASES.get(key, BRAND_UNKNOWN)


def model_brand_id(model_id: str) -> str:
    """canonical 模型 id → 模型家族 brand_id（§2.2 闭集；认不出 `unknown`）。

    先走 `normalize_model`（剥路由/厂牌前缀、去日期与计费口径尾巴、并入别名），再按前缀判族；
    `claude-sonnet-5` → `anthropic`、`gpt-5.4` → `openai`、`doubao-seed-2-1-pro` → `bytedance`。
    """
    canonical = normalize_model(model_id)
    if not canonical:
        return BRAND_UNKNOWN
    for prefixes, brand in MODEL_BRAND_PREFIXES:
        if canonical.startswith(prefixes):
            return brand
    return BRAND_UNKNOWN
