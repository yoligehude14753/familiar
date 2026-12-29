# 模型的生效窗口（docs/design/context-budget.md §4）：一个模型这一步按多大的上下文窗口算预算。
# 生效窗口 = min(档位, 引擎自报的窗口, 撞过超长后学到的上限)，三者里没有的不参与。
#   档位：familiar.env 的 PAM_CONTEXT_TIER（256k / 1m，缺省 256k），对所有来源生效（不做设置页，用户 11-25 定）。
#   引擎自报：同步来源时读引擎接口记在 Provider.engine_ctx（Strata /v1/status context.native、/v1/models meta.n_ctx，llama.cpp /props n_ctx）。
#   学到的上限：撞「上下文超长」后由 LLMClient 记下（token 单位，落库），见 llm.py。
# 每一步按这一步实际用的模型重新算：回合中途换到窗口小的模型也不会超。
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..conf import familiar_env

if TYPE_CHECKING:
    from ..conf.config import Config

log = logging.getLogger("pam.model_profile")

TIER_KEY = "PAM_CONTEXT_TIER"
TIERS: dict[str, int] = {"256k": 262144, "1m": 1048576}
DEFAULT_TIER = "256k"
# 原先把「引擎没报窗口的用户本地来源」夹到 32768；现在不再用它把未知模型夹死到 32K：
# 已知模型家族用家族窗口，真正未知的模型先按档位使用，等上游真实报上下文超长时再由 LLMClient 学习缩小。
LOCAL_UNKNOWN_WINDOW = 32768

# 常见模型家族/目录窗口（token）。引擎没自报 n_ctx 时（例如 127.0.0.1:9009 这类本地代理），
# 优先按模型名/上游真实模型名查这张表，而不是把 DeepSeek/Qwen/Claude/GPT 这类 128K+ 模型压成 32K。
MODEL_FAMILY_WINDOWS: tuple[tuple[tuple[str, ...], int], ...] = (
    (("deepseek",), 131072),
    (("qwen", "qwq"), 131072),
    (("claude", "anthropic"), 131072),
    (("gpt", "openai", "o1", "o3", "o4"), 131072),
    (("kimi", "moonshot"), 131072),
    (("glm", "chatglm", "zhipu"), 131072),
    (("gemini",), 131072),
    (("grok",), 131072),
)


def tier_of(cfg: "Config") -> str:
    """当前档位名；familiar.env 写了不认识的值时按默认档并记一次告警。"""
    raw = (familiar_env.get(TIER_KEY, cfg.data_dir) or "").strip().lower()
    if not raw:
        return DEFAULT_TIER
    if raw not in TIERS:
        log.warning("%s=%r 不认识，按 %s 算（可选 %s）", TIER_KEY, raw, DEFAULT_TIER, " / ".join(TIERS))
        return DEFAULT_TIER
    return raw


def tier_window(cfg: "Config") -> int:
    return TIERS[tier_of(cfg)]


def engine_window(cfg: "Config", model: str) -> int | None:
    """能服务这个模型的后端里，引擎 / 目录自报窗口的最小值；都没报为 None。"""
    reported: list[int] = []
    for provider in cfg.providers_for(model):
        for attr in ("engine_ctx", "context_window", "catalog_ctx", "max_context"):
            value = getattr(provider, attr, None)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and int(value) > 0:
                reported.append(int(value))
    return min(reported) if reported else None


def _family_names(cfg: "Config", model: str) -> list[str]:
    names = [str(model or "")]
    if cfg is not None:
        try:
            providers = cfg.providers_for(model)
        except (AttributeError, KeyError, TypeError, ValueError):
            providers = ()
        for provider in providers:
            try:
                wire = provider.upstream_model(model)
            except (AttributeError, KeyError, TypeError, ValueError):
                wire = ""
            if wire:
                names.append(str(wire))
            upstream = getattr(provider, "upstream", None)
            if isinstance(upstream, dict):
                if upstream.get(model):
                    names.append(str(upstream[model]))
                names.extend(str(v) for v in upstream.values() if v)
    return list(dict.fromkeys(names))


def model_family_window(cfg: "Config", model: str) -> int | None:
    """模型名 / 上游真实模型名命中的已知家族窗口；不在表里返回 None（不猜）。"""
    for name in _family_names(cfg, model):
        base = name.strip().lower().rsplit("/", 1)[-1]
        if not base:
            continue
        for prefixes, window in MODEL_FAMILY_WINDOWS:
            if base.startswith(prefixes):
                return window
    return None


def context_window(cfg: "Config", model: str, learned_tokens: int | None = None) -> int:
    """生效窗口（token）。learned_tokens：调用方（LLMClient）记下的、这个模型撞过超长后的上限。"""
    candidates = [tier_window(cfg)]
    reported = engine_window(cfg, model)
    if reported:
        candidates.append(reported)
    else:
        family = model_family_window(cfg, model)
        if family:
            candidates.append(family)
    if learned_tokens:
        candidates.append(learned_tokens)
    return min(candidates)


def describe(cfg: "Config", model: str, learned_tokens: int | None = None) -> dict:
    """给状态和协议用：档位、档位窗口、引擎自报、学到的、生效值。"""
    return {"context_tier": tier_of(cfg), "tier_window": tier_window(cfg), "engine_ctx": engine_window(cfg, model),
            "learned_ctx": learned_tokens or None, "context_window": context_window(cfg, model, learned_tokens)}
