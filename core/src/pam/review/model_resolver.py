# 检视模型的三级解析（WP-05 ① / 规格 §2.2 契约 C）：**Request > Project > Global**。
#
# 为什么单独一个文件：以前检视模型只有一个来源（policies/review.toml 的 ``model_id = "inherit"``），
# 而且没人拦「继承来的其实是个云端模型」——主会话用云端模型时，点一下检视就把敏感底稿静默外发（REV-06）。
# 现在解析与门禁分开：
#   * 本文件只回答「这次检视该用哪个模型、是哪儿定下来的」，不做任何网络/Provider 判断；
#   * 云端判断与放行由 ``pam.review.cloud_gate`` 做，且必须在**调用 Provider 之前**做完。
#
# 三条硬规则：
#   ① 严格三级：请求（reviews.start / 检视档给的 model_id）> 项目设置 > 全局设置；前一层给了值就不再往下找。
#   ② 一级都没有 → 抛 ``RpcError(UNCONFIGURED)``（码 = review_model_unconfigured）；**没有默认模型**，尤其没有默认云端模型
#      （本包任何角落都不许出现具体模型 id 字面量，见 core/tests/group/test_review_cloud_gate.py）。
#   ③ ``inherit``（继承主会话模型）是显式取值：解析成主会话真正的模型 id，并打上 ``inherited=True``；
#      继承来的若是云端模型，照样受 ``allowCloudReview`` 门禁约束（cloud_gate 只看 is_cloud，不看来源）。
#
# 用法::
#
#     from pam.review.model_resolver import resolve, main_session_model
#     r = resolve(request_model=p.get("model_id") or profile_model,
#                 project_settings=project_review_settings(app, pid),
#                 global_settings=global_review_settings(app),
#                 main_model=main_session_model(app.cfg),
#                 defaults=policy_defaults())
#     r.model_id, r.origin, r.inherited      # ("MODEL_ID", "project", False)
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from ..base import respath
from ..base.rpc_base import RpcError

INHERIT = "inherit"
"""显式取值：继承主会话模型（主会话也没有模型时算「没配」，不猜）。"""

ORIGIN_REQUEST = "request"
ORIGIN_PROJECT = "project"
ORIGIN_GLOBAL = "global"
ORIGIN_PROFILE = "profile"
"""``profile``：检视档里点名的模型（档是这次请求的一部分），以及档写 ``inherit`` 时最后落到的主会话模型。"""
ORIGINS: tuple[str, ...] = (ORIGIN_REQUEST, ORIGIN_PROFILE, ORIGIN_PROJECT, ORIGIN_GLOBAL)

REQUEST_KEYS: tuple[str, ...] = ("model_id", "review_model_id")
PROJECT_KEYS: tuple[str, ...] = ("review_model_id", "default_review_model_id")
GLOBAL_KEYS: tuple[str, ...] = ("default_review_model_id", "review_model_id")

POLICY_FILE = "policies/review.toml"
UNCONFIGURED = "review_model_unconfigured"


@dataclass(frozen=True, slots=True)
class ResolvedModel:
    """解析结果：用哪个模型（model_id）、哪一层定的（origin）、命中的键（key）、是不是继承来的（inherited）。"""

    model_id: str
    origin: str
    key: str = ""
    inherited: bool = False

    def to_review_model(self, **extra: Any) -> dict[str, Any]:
        """塞进 ``review.json::model``（schema 只强校验 id / role，多给的键原样留着给页面看）。"""
        out: dict[str, Any] = {"id": self.model_id, "role": "reviewer",
                               "origin": self.origin, "inherited": bool(self.inherited)}
        out.update({k: v for k, v in extra.items() if v is not None})
        return out


def policy_defaults() -> dict[str, Any]:
    """包内默认（``pam/policies/review.toml``）：只用它对「全局设置」兜底，绝不当第四级模型来源。

    读不到 / 写坏了就当空表：默认值只能是「没有默认模型、不放开云端」，不能因为文件坏了反而变宽松。
    """
    path = Path(respath.pkg_file("policies", "review.toml"))
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _text(value: Any) -> str:
    """设置里的一格 → 去空白后的字符串；bool / 数字 / None 一律算「没写」（不许把 true 当模型名）。"""
    if not isinstance(value, str):
        return ""
    return value.strip()


def _first(mapping: Mapping[str, Any] | None, keys: tuple[str, ...]) -> tuple[str, str]:
    if not isinstance(mapping, Mapping):
        return "", ""
    for key in keys:
        got = _text(mapping.get(key))
        if got:
            return got, key
    return "", ""


def main_session_model(cfg: Any) -> str:
    """主会话模型（``inherit`` 要继承的那个）：主对话角色的模型；没有就是空串（= 继承不到，算没配）。"""
    for role in ("chat", "default"):
        then = getattr(cfg, "model_for", None)
        if callable(then):
            try:
                got = _text(then(role))
            except (AttributeError, KeyError, TypeError, ValueError):  # pragma: no cover - 配置对象不认识这个角色时退回下面
                got = ""
            if got:
                return got
    models = getattr(cfg, "models", None)
    if isinstance(models, Mapping):
        return _text(models.get("chat"))
    return ""


def resolve(request_model: Any = None, project_settings: Mapping[str, Any] | None = None,  # default-ok: None = 这一层没指定模型（严格三级解析往下落，全空抛 review_model_unconfigured，不猜默认）
            global_settings: Mapping[str, Any] | None = None, *, main_model: Any = None,  # default-ok: None = 这一层没指定模型（严格三级解析往下落，全空抛 review_model_unconfigured，不猜默认）
            defaults: Mapping[str, Any] | None = None, profile_model: Any = None) -> ResolvedModel:  # default-ok: None = 这一层没指定模型（严格三级解析往下落，全空抛 review_model_unconfigured，不猜默认）
    """严格 ``Request > Project > Global`` 解析检视模型；都空抛 ``review_model_unconfigured``。

    * ``request_model``：这次请求点名的模型（``reviews.start`` 的 ``model_id``）。
    * ``profile_model``：检视档里选的模型。档里写的是**具体模型** → 跟请求同一层（请求点名优先）；
      档里写的是 ``inherit`` → 等于「档这一层不定模型」，让项目 / 全局设置说话，都没有才继承主会话模型。
      （默认档就是 ``inherit``：它不许挡掉用户在项目里显式选的模型。）
    * ``project_settings`` / ``global_settings``：两层的设置 dict（键见 PROJECT_KEYS / GLOBAL_KEYS）。
    * ``defaults``：包内默认表，**只补全局层缺的键**（默认表里没有模型 id，所以它不会凭空变出一个模型）。
    * ``main_model``：``inherit`` 时要落到的主会话模型。

    返回值里的 ``origin`` / ``key`` 说清「这个模型是哪一层定的」，页面和日志都按它解释，不猜。
    """
    profile_text = _text(profile_model)
    profile_pins = bool(profile_text) and profile_text.lower() != INHERIT
    layers: list[tuple[str, Mapping[str, Any] | None, tuple[str, ...]]] = [
        (ORIGIN_REQUEST, {REQUEST_KEYS[0]: request_model} if request_model is not None else None, REQUEST_KEYS),
        (ORIGIN_PROFILE, {"model_id": profile_text} if profile_pins else None, ("model_id",)),
        (ORIGIN_PROJECT, project_settings, PROJECT_KEYS),
        (ORIGIN_GLOBAL, _merged_global(global_settings, defaults), GLOBAL_KEYS),
    ]
    for origin, settings, keys in layers:
        value, key = _first(settings, keys)
        if not value:
            continue
        if value.lower() == INHERIT:
            return _resolve_inherit(origin, key, main_model)
        return ResolvedModel(value, origin, key)
    if profile_model is not None:  # 档写的是 inherit（或档没写模型）：最后一格才继承主会话
        return _resolve_inherit(ORIGIN_PROFILE, "model_id", main_model)
    raise RpcError(UNCONFIGURED,
                   "没有配置检视模型：请先选定检视模型（项目检视设置或全局默认），"
                   "或把检视档设成继承主会话模型；系统不会自动替你挑云端模型",
                   origin="", key="")


def _resolve_inherit(origin: str, key: str, main_model: Any) -> ResolvedModel:
    """``inherit`` 落到实处：主会话模型就是检视模型（是否云端由 cloud_gate 判，继承来的照样受门禁）。"""
    main = _text(main_model)
    if not main or main.lower() == INHERIT:
        raise RpcError(UNCONFIGURED,
                       f"检视模型是「继承主会话模型」（{origin} 层的 {key}），但主会话还没有设定模型；"
                       "请先在设置里选一个模型，或在项目检视设置里直接指定检视模型",
                       origin=origin, key=key, inherited=True)
    return ResolvedModel(main, origin, key, inherited=True)


def _merged_global(global_settings: Mapping[str, Any] | None, defaults: Mapping[str, Any] | None) -> dict[str, Any]:
    """全局层 = 包内默认 叠 运行时设置（运行时优先）；默认表只补键，不提供模型 id。"""
    out: dict[str, Any] = dict(defaults or {})
    if isinstance(global_settings, Mapping):
        out.update({k: v for k, v in global_settings.items()})
    return out


__all__ = [
    "GLOBAL_KEYS", "INHERIT", "ORIGINS", "ORIGIN_GLOBAL", "ORIGIN_PROFILE", "ORIGIN_PROJECT", "ORIGIN_REQUEST",
    "POLICY_FILE",
    "PROJECT_KEYS", "REQUEST_KEYS", "ResolvedModel", "UNCONFIGURED", "main_session_model", "policy_defaults", "resolve",
]
