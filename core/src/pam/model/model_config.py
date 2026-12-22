# 模型配置的统一入口（docs/design/model-config.md）：一个模型的全部属性从这里取，调用点不再各自去翻 Config / Provider / policies。
# 只读门面：不存状态、不复制配置、不改任何判断，每个字段都转调现有的权威实现——
#   角色与兜底链 Config.chain_for / model_for / base_model_for；请求体附加字段、结构化方式、思考强度 Config.model_options / structured_mode / effort_for；
#   名额 model_gate.capacity_of、限流 Provider.rpm / tpm（policies/model_limits.toml 经 config_check.rate_limits 装上）；
#   看图 vision_route.Images；思考开关 thinking.view；上下文 model_profile.describe（学到的上限经 LLMClient.learned_ctx(model)，没有这个方法时为 None）；
#   按任务的调用参数 llm_kinds.kind_cfg；服务商预设 providers.json（本目录，随包分发）。
# 本模块顶层只 import conf.config 和 base.respath：model_gate / thinking / vision_route / kind_call 可以在顶层 import 它，
#   它对这些模块的依赖一律在函数里延迟 import，不成环。
# 用法：spec = model_config.spec_for(app, "src:abc")；model_config.chain_for(app, "chat")；model_config.preset_catalogue()。
from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from ..base import respath
from ..conf.config import PLATFORM, SRC_PREFIX

if TYPE_CHECKING:
    from ..app import App
    from ..conf.config import Config, Provider
    from .llm_kinds import KindCfg

PRESETS_FILE = respath.pkg_file("model", "providers.json")
# 能力标记 capability：chat | embedding。现在所有来源都是对话模型；向量模型以后单独登记成 "embedding"
# （Strata 不支持 /embeddings，不能拿对话来源顶），到时 spec_for 改读登记值、选链按能力过滤
CHAT = "chat"


@dataclass(frozen=True)
class ModelSpec:
    """一个模型别名此刻的全部属性（取值那一刻的快照，不随配置变化而更新）。
    concurrency / rpm / tpm 按后端（provider 名）分开：模型门是按后端记名额和限流的，同一个模型可以由几个后端服务。
    vision：True 看得了 / False 看不了 / None 不知道（只用不出网的判断，来源 /models 自报要走 vision_sees）。
    context：model_profile.describe 的结果（档位、引擎自报、学到的、生效窗口）。"""

    alias: str
    upstream: str
    source_id: str
    source_kind: str
    paid: bool | None
    providers: tuple[str, ...]
    capability: str = CHAT
    model_options: dict = field(default_factory=dict)
    structured_mode: str = "tool"
    effort_by_role: dict = field(default_factory=dict)
    concurrency: dict = field(default_factory=dict)
    rpm: dict = field(default_factory=dict)
    tpm: dict = field(default_factory=dict)
    vision: bool | None = None
    thinking_available: bool = False
    context: dict = field(default_factory=dict)


def _config(app: "App") -> "Config":
    """门面里取 App 配置的唯一一处。"""
    return app.cfg


# ---------- 角色用哪个模型、兜底链（Config） ----------
def chain_of(cfg: "Config", role: str) -> list[str]:
    """角色的模型候选链（来源顺序展开）。cfg 级入口：调用方手里只有 Config 时用它。"""
    return cfg.chain_for(role)


def chain_for(app: "App", role: str) -> list[str]:
    return chain_of(_config(app), role)


def model_for(app: "App", role: str) -> str:
    """角色此刻默认用的模型（有用户来源时是链首，否则 config.toml [models]）。"""
    return _config(app).model_for(role)


def base_model_for(app: "App", role: str) -> str:
    """config.toml [models] 里这个角色的平台模型，不看用户来源。"""
    return _config(app).base_model_for(role)


def upstream_of(cfg: "Config", model: str) -> str:
    return cfg.upstream_of(model)


# ---------- 请求体附加字段、结构化输出方式、思考强度（Config） ----------
def model_options(cfg: "Config", model: str) -> dict:
    """[model_options."<模型>"]：原对象（只读，不要改）；没有时空 dict。"""
    return cfg.model_options.get(model) or {}


def structured_mode(cfg: "Config", model: str) -> str:
    return cfg.structured_mode(model)


def effort_for(cfg: "Config", role: str) -> str | None:
    """[models.effort] 按角色的 reasoning_effort；思考强度是按角色配的，不按模型。"""
    return cfg.effort_for(role)


# ---------- 按任务的调用参数（policies/llm_kinds.toml） ----------
def kind_for(app: "App | None", kind: str) -> "KindCfg":
    from .llm_kinds import kind_cfg

    return kind_cfg(app, kind)


# ---------- 后端的名额与限流（Provider 运行时载体；名额推导在 model_gate） ----------
def configured_concurrency(prov: Any) -> tuple[Any, Any]:
    """(设置 › 模型 里设的, config.toml / 来源自己写的)；都可能是 None。"""
    return getattr(prov, "pref_concurrency", None), getattr(prov, "concurrency", None)


def engine_slots(prov: Any) -> Any:
    """引擎自报开了几路（只是事实，不当上限）。"""
    return getattr(prov, "auto_concurrency", None)


def engine_gpus(prov: Any) -> Any:
    return getattr(prov, "engine_gpus", None)


def rate_limits_of(prov: Any) -> tuple[Any, Any]:
    """(rpm, tpm)：数值来自 policies/model_limits.toml，同步来源时装到 Provider 上；0 = 不限。"""
    return getattr(prov, "rpm", 0), getattr(prov, "tpm", 0)


def concurrency_of(prov: "Provider") -> int:
    """模型门平时按它排的名额 N（出错 / 变慢时门里实际用的可能更少）。"""
    from .model_gate import capacity_of

    return capacity_of(prov)


# ---------- 看图、思考开关 ----------
def vision_manual(cfg: "Config", model: str) -> bool | None:
    """设置 › 模型「识图」手动定的：True / False；没定 None。"""
    from .thinking import pref_key

    return (getattr(cfg, "vision_pref", None) or {}).get(pref_key(model))


def _images(app: "App") -> Any:
    from .model_sources import images_of
    from .vision_route import Images

    imgs = images_of(app)
    return imgs if imgs is not None else Images(app)


def vision_known(app: "App", model: str) -> bool | None:
    """不出网就能知道的看图能力：手动定的 > tools.toml 标注 > 本进程收图报过不支持 > 「测试」里看图一项；都没有 None。"""
    imgs = _images(app)
    manual = imgs.manual(model)
    return manual if manual is not None else imgs.auto(model)


async def vision_sees(app: "App", model: str) -> bool | None:
    """含来源 /models 自报的完整判断（可能出网，结论缓存 10 分钟）。"""
    return await _images(app).sees(model)


def thinking_view(cfg: "Config", model: str) -> dict:
    from . import thinking

    return thinking.view(cfg, model)


# ---------- 上下文 ----------
def learned_ctx(app: "App", model: str) -> int | None:
    """撞过「上下文超长」后学到的上限（token）：LLMClient.learned_ctx(model)；客户端还没有这个方法时 None。"""
    getter = getattr(getattr(app, "llm", None), "learned_ctx", None)
    return getter(model) if callable(getter) else None


def context_of(app: "App", model: str) -> dict:
    from .model_profile import describe

    return describe(_config(app), model, learned_ctx(app, model))


# ---------- 来源 ----------
def source_of_model(app: "App", model: str) -> dict:
    """{id, kind, paid}：有来源管理时照 ModelSources.source_info；没有（测试替身）时按 Provider 推：共享来源带签名，付费看地址。"""
    sources = getattr(getattr(app, "llm", None), "sources", None)
    info = sources.source_info(model) if sources is not None and getattr(sources, "managed", False) else None
    if info is not None:
        return {"id": info.get("id"), "kind": info.get("kind"), "paid": info.get("paid")}
    if not model.startswith(SRC_PREFIX):
        return {"id": PLATFORM, "kind": "platform", "paid": False}
    from .model_sources import is_paid

    provs = _config(app).providers_for(model)
    kind = "share" if any(p.sign for p in provs) else "user"
    user_provs = [p for p in provs if p.user]
    paid = None if not user_provs else kind == "user" and all(is_paid(p.base_url) for p in user_provs)
    return {"id": model[len(SRC_PREFIX):], "kind": kind, "paid": paid}


# ---------- 汇总 ----------
def spec_for(app: "App", model: str) -> ModelSpec:
    """这个模型别名的全部属性。会读 kv、policies 和 familiar.env，不出网；热路径请用上面按字段的函数。"""
    cfg = _config(app)
    provs = cfg.providers_for(model)
    source = source_of_model(app, model)
    rates = {p.name: rate_limits_of(p) for p in provs}
    return ModelSpec(
        alias=model,
        upstream=upstream_of(cfg, model),
        source_id=str(source.get("id") or ""),
        source_kind=str(source.get("kind") or ""),
        paid=source.get("paid"),
        providers=tuple(p.name for p in provs),
        capability=CHAT,
        model_options=copy.deepcopy(model_options(cfg, model)),
        structured_mode=structured_mode(cfg, model),
        effort_by_role=dict(cfg.effort),
        concurrency={p.name: concurrency_of(p) for p in provs},
        rpm={name: limits[0] for name, limits in rates.items()},
        tpm={name: limits[1] for name, limits in rates.items()},
        vision=vision_known(app, model),
        thinking_available=bool(thinking_view(cfg, model).get("available")),
        context=context_of(app, model),
    )


# ---------- 服务商预设 ----------
@lru_cache(maxsize=1)
def _presets() -> tuple[dict, ...]:
    return tuple(json.loads(PRESETS_FILE.read_text(encoding="utf-8")))


def preset_catalogue() -> list[dict]:
    """设置 › 模型「添加来源」的服务商预设：id / name / name_en / base_url / model（默认填的值，用户可改）/ key_url / capability / region（cn / global，自定义为空）。
    每次返回新拷贝，调用方改了不影响别人。"""
    return copy.deepcopy(list(_presets()))
