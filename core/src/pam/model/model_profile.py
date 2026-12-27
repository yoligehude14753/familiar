# 模型的生效窗口（docs/design/context-budget.md §4）：一个模型这一步按多大的上下文窗口算预算。
# 生效窗口 = min(档位, 引擎自报的窗口, 撞过超长后学到的上限)，三者里没有的不参与。
#   档位：familiar.env 的 PAM_CONTEXT_TIER（256k / 1m，缺省 256k），对所有来源生效（不做设置页，用户 11-25 定）。
#   引擎自报：同步来源时读引擎接口记在 Provider.engine_ctx（Strata /v1/status context.native、/v1/models meta.n_ctx，llama.cpp /props n_ctx）。
#   学到的上限：撞「上下文超长」后由 LLMClient 记下（token 单位，落库），见 llm.py。
# 每一步按这一步实际用的模型重新算：回合中途换到窗口小的模型也不会超。
from __future__ import annotations

import logging
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from ..conf import familiar_env

if TYPE_CHECKING:
    from ..conf.config import Config

log = logging.getLogger("pam.model_profile")

TIER_KEY = "PAM_CONTEXT_TIER"
TIERS: dict[str, int] = {"256k": 262144, "1m": 1048576}
DEFAULT_TIER = "256k"
# 新装的本地模型（引擎还没报窗口、也没撞过长）：按保守的 32K 算，让首轮裁剪能真正生效；
# 引擎/目录一报出更大的窗口就用 min(档位, 自报)，不会锁死在 32K。
LOCAL_UNKNOWN_WINDOW = 32768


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


def _local_unknown(cfg: "Config", model: str) -> bool:
    """这个模型只由用户加的本地 / 局域网 / tailnet 来源服务、且没报窗口：需要一个保守的本地缺省窗口。
    平台组本机后端（config.toml / deploy_config 那组）由引擎自报窗口；测试替身也没报时保留档位，不改旧行为。"""
    providers = list(cfg.providers_for(model))
    if not providers or not all(getattr(provider, "user", False) for provider in providers):
        return False
    try:
        from ..runtime import netpolicy
    except (ImportError, AttributeError):
        return False
    for provider in providers:
        host = (urlsplit(str(getattr(provider, "base_url", "") or "").strip()).hostname or "").lower()
        if not host or netpolicy.is_public(host):
            return False
    return True


def context_window(cfg: "Config", model: str, learned_tokens: int | None = None) -> int:
    """生效窗口（token）。learned_tokens：调用方（LLMClient）记下的、这个模型撞过超长后的上限。"""
    candidates = [tier_window(cfg)]
    reported = engine_window(cfg, model)
    if reported:
        candidates.append(reported)
    elif _local_unknown(cfg, model):
        candidates.append(LOCAL_UNKNOWN_WINDOW)
    if learned_tokens:
        candidates.append(learned_tokens)
    return min(candidates)


def describe(cfg: "Config", model: str, learned_tokens: int | None = None) -> dict:
    """给状态和协议用：档位、档位窗口、引擎自报、学到的、生效值。"""
    return {"context_tier": tier_of(cfg), "tier_window": tier_window(cfg), "engine_ctx": engine_window(cfg, model),
            "learned_ctx": learned_tokens or None, "context_window": context_window(cfg, model, learned_tokens)}
