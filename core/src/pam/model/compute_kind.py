# 这一步走哪种算力（用户 11-11）：own = 自己的——平台组（config.toml / 部署生成的）、本机 / 局域网 / tailnet 上的模型；
# share = 朋友分享的、官方免费算力（中继签名的来源）；paid = 用户自己填的、按量计费的云端 key（地址不在本机局域网）。
# 后台的活（主动判断、画像整理、目标 loop、定时任务、整理管线 …）按 own → share → paid 排；链里有 share 时不用 paid——
# 朋友额度用完就停、第二天接着，不自动换到要付费的模型。闲时档（记忆整理、常驻目标…）不走朋友的（用户 11-13，llm.idle_now），只有朋友的时先不做。没有朋友分享时，自己的连不上照旧走 D9 的「付费兜底要你同意」
# （llm._hold_paid：每次问 / 他点过「换」才用）；只有付费 key 的用户，后台照旧用它（按 D9 和他自设的预算）。
# 前台（用户自己发起的回合）不走这里，按他在 设置 › 模型 里排的顺序。按计费定额度的（目标 loop）用 step_kind(app, role) == "paid" 判断。
# 用法：kind_of(cfg, model)；provider_kind(provider)（模型门按后端记名额用，pam.model_gate）；background_chain(cfg, models)；step_kind(app, role)
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..app import App
    from ..conf.config import Config

OWN, SHARE, PAID = "own", "share", "paid"
RANK = {OWN: 0, SHARE: 1, PAID: 2}


def provider_kind(p) -> str:
    """一条路（provider）是哪类算力。"""
    from .model_sources import is_paid

    if getattr(p, "sign", None):
        return SHARE
    return PAID if getattr(p, "user", False) and is_paid(getattr(p, "base_url", "")) else OWN


def kind_of(cfg: "Config", model: str) -> str | None:
    """一个模型候选落在哪类算力上；没有 provider 服务它返回 None。一个候选有多条路时，有一条是自己的就算自己的。"""
    kinds = {provider_kind(p) for p in cfg.providers_for(model)}
    if not kinds:
        return None
    return OWN if OWN in kinds else SHARE if SHARE in kinds else PAID


def share_blocked_for_bg(cfg: "Config", model: str) -> bool:
    """这个候选在后台调用里不能用：它的路全是朋友分享的（非官方免费算力），而用户没在 设置 › 模型 给它开「后台也用」（H-02 / D-PRO-22）。没有 provider 的候选不算。"""
    provs = cfg.providers_for(model)
    pref = getattr(cfg, "bg_share_pref", None) or {}
    return bool(provs) and all(getattr(p, "friend", False) and not pref.get(model) for p in provs)


def background_chain(cfg: "Config", models: list[str]) -> list[str]:
    """后台候选：自己的在前、朋友的在后、付费的最后（同类保持原顺序）；有朋友的就不留付费的。没人服务的候选原样放最后（由调用方报错）。"""
    kinds = {m: kind_of(cfg, m) for m in models}
    shared = any(k == SHARE for k in kinds.values())
    keep = [m for m in models if not (shared and kinds[m] == PAID)]
    return sorted(keep, key=lambda m: RANK.get(kinds[m], 3))


def step_kind(app: "App", role: str) -> str | None:
    """后台这一步（role）会先走哪类算力：own / share / paid / None（没有可用来源）。"""
    cfg = app.cfg
    models = cfg.chain_for(role) if cfg.sources else [cfg.model_for(role), *cfg.role_fallback.get(role, []), *cfg.fallback]
    chain = background_chain(cfg, [m for m in models if not share_blocked_for_bg(cfg, m)])
    return kind_of(cfg, chain[0]) if chain else None
