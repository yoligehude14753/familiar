# allowCloudReview 硬门禁（WP-05 ② / 规格 §2.2 契约 C）：云端模型在「没开闸」时**一次请求都不许发**。
#
# 判定公式（逐字照契约）：
#
#     effective_allow = enterprise_policy.allow_cloud_review（存在且为 False 一票否决）
#                       AND (project.allow_cloud_review 或 global.allow_cloud_review)
#
# 实现口径（比公式更严的那一侧）：
#   * 缺省是**关**：项目 / 全局都没写这个键 = False。新装、老配置、脏数据都拦得住；
#   * 项目写了就以项目为准（项目显式关 = 全局开了也不放行）；项目没写才看全局；
#   * 企业只读策略存在且 ``force_disable_cloud_review = true``（或 ``allow_cloud_review = false``）= 一票否决，
#     用户把本地设置改成 true 也开不了（WP-12 的 policy_locked 是上游那道，这里是最后一道）；
#   * ``is_cloud`` 判不准时（有域名地址的出口）按「是云端」算 —— 宁可拦下，不可外发。
#
# 拦在哪：**调用 Provider 之前**。``pam.review.rpc.reviews_start`` 的顺序是
#   解析模型 → 挑 Provider → 过门禁 → （放行了才）调 Provider；
# 门禁抛的是 ``GroupError("cloud_review_disabled")``（CODES 里登记为 403），RPC 侧逐字保留这个码。
#
# 用法::
#
#     gate = evaluate(resolved, provider=spec, cfg=app.cfg,
#                     project_settings=project_settings(app, pid), global_settings=global_settings(app))
#     require(gate)                     # 不放行就抛 403 cloud_review_disabled
#     await spec.complete(payload)      # 到这里才允许发出去
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Mapping

from ..conf import enterprise_policy
from ..group_core.errors import GroupError

ALLOW_KEY = "allow_cloud_review"
POLICY_DISABLE_KEY = "force_disable_cloud_review"  # 企业只读策略：true = 一票否决
POLICY_ALLOW_KEY = "allow_cloud_review"
DISABLED = "cloud_review_disabled"
ENTERPRISE_POLICY_ENV = enterprise_policy.ENV_ALIAS  # 老名字（准名 FAMILIAR_ENTERPRISE_POLICY，见 pam.conf.enterprise_policy）
ENTERPRISE_POLICY_FILE = str(enterprise_policy.DEFAULT_PATH)
REASON_DEFAULT_OFF = "default_off"       # 没开闸（默认关）
REASON_PROJECT_OFF = "project_disabled"  # 项目显式关
REASON_GLOBAL_OFF = "global_disabled"    # 全局显式关
REASON_POLICY_VETO = "policy_veto"       # 企业策略一票否决
REASON_ALLOWED = "allowed"


@dataclass(frozen=True, slots=True)
class Gate:
    """一次门禁判定的结果（页面、日志、测试都读这一份，不各自再推一遍）。"""

    model_id: str
    is_cloud: bool
    allow: bool
    reason: str
    provider_id: str = ""  # default-ok: 空串 = 这次判定没有 Provider / 来源层（blocked 只看 is_cloud 与 allow，这格不参与拦截）
    source: str = ""  # default-ok: 空串 = 这次判定没有来源层（blocked 只看 is_cloud 与 allow，这格不参与拦截）；留痕用：模型是哪一层定的（request / project / global）
    vetoed: bool = False  # 企业策略一票否决

    @property
    def blocked(self) -> bool:
        return self.is_cloud and not self.allow

    def describe(self) -> dict[str, Any]:
        return {"model_id": self.model_id, "is_cloud": bool(self.is_cloud), "allow_cloud_review": bool(self.allow),
                "blocked": bool(self.blocked), "reason": self.reason, "provider": self.provider_id,
                "origin": self.source, "policy_veto": bool(self.vetoed)}


def _flag(settings: Mapping[str, Any] | None, key: str = ALLOW_KEY) -> bool | None:
    """设置里的一格 → True / False / None（没写）。宽容解析：bool 直接用，"true"/"false"/"1"/"0" 认，其它算没写。"""
    if not isinstance(settings, Mapping):
        return None
    if key not in settings:
        return None
    value = settings.get(key)
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1", "yes", "on"):
            return True
        if text in ("false", "0", "no", "off"):
            return False
    return None


def enterprise_veto(policy: Mapping[str, Any] | None) -> bool | None:
    """企业只读策略是不是一票否决：True / False / None（没有策略或没写）。

    ``force_disable_cloud_review = true`` 或 ``allow_cloud_review = false`` 都是一票否决（契约 C 的公式逐字如此）；
    ``allow_cloud_review = true`` 只是「不否决」，不放宽本地的关（缺省仍是关）。
    E2E 实测踩到的真 bug：这里原先把 ``allow_cloud_review = false`` 直接返回出去，调用方按 ``is True`` 判断，
    于是「管理员写了 allow_cloud_review = false」等于没写 —— 门禁照样放行云端。
    """
    if not isinstance(policy, Mapping):
        return None
    if _flag(policy, POLICY_DISABLE_KEY) is True:
        return True
    allowed = _flag(policy, POLICY_ALLOW_KEY)
    if allowed is None:
        return None
    return not allowed


def effective_allow(project_settings: Mapping[str, Any] | None = None,
                    global_settings: Mapping[str, Any] | None = None,
                    enterprise_policy: Mapping[str, Any] | None = None) -> tuple[bool, str, bool]:  # default-ok: None = 这台电脑没有企业策略（标准版）；缺省关的判定在 effective_allow 里，None 不会变成放行
    """``(是否放行, 原因, 是否被企业策略一票否决)``；缺省 / 冲突一律取更严的那一侧。"""
    if enterprise_veto(enterprise_policy) is True:
        return False, REASON_POLICY_VETO, True
    project = _flag(project_settings)
    if project is not None:
        return project, (REASON_ALLOWED if project else REASON_PROJECT_OFF), False
    glob = _flag(global_settings)
    if glob is not None:
        return glob, (REASON_ALLOWED if glob else REASON_GLOBAL_OFF), False
    return False, REASON_DEFAULT_OFF, False


def load_enterprise_policy(path: str | os.PathLike[str] | None = None) -> dict[str, Any] | None:
    """企业只读策略（``/etc/familiar/enterprise_policy.toml``）。

    读取入口只有一个：``pam.conf.enterprise_policy``（FAMILIAR_ENTERPRISE_POLICY 为准，PAM_ENTERPRISE_POLICY 是别名）。
    这里不许自己再开 tomllib、自己再认一个环境变量 —— WP-12 的 policy_loader、管理面的策略写入读的都是同一份，
    不然「管理员写了一份策略、门禁看的却是另一个路径」这种事会静默发生。

    文件不存在 / 读不了 = None（没有策略）：标准版就是这样。读坏了也按 None 处理 —— 但缺省关的判定在
    ``effective_allow`` 里，所以「读坏了」不会变成「放行云端」。
    """
    try:
        snapshot = enterprise_policy.load(path)
    except enterprise_policy.PolicyError:
        return None
    return dict(snapshot.raw) if snapshot.present else None


def model_is_cloud(model_id: str, *, provider: Any = None, cfg: Any = None) -> bool:  # default-ok: None = 没指定 Provider：按配置找出口，一条都没有就算发不出去（不算云端），不会因此放宽
    """这个模型发不发得出去本机：Provider 上写了 is_cloud 就以它为准；没有就看配置里谁服务这个模型。

    一条出口都没有 = 发不出去 = 不算云端（没 Provider 就没有外发动作，门禁在 Provider 之前拦的是「外发」）。
    """
    if provider is not None:
        return bool(getattr(provider, "is_cloud", False))
    name = str(model_id or "")
    if not name or cfg is None:
        return False
    from ..model.providers import is_cloud_base_url  # 函数内 import：只在这个保守判定里用

    providers = []
    lookup = getattr(cfg, "providers_for", None)
    if callable(lookup):
        try:
            providers = list(lookup(name) or ())
        except (AttributeError, KeyError, TypeError, ValueError):  # pragma: no cover - 配置对象形状不认识时按空表算
            providers = []
    if not providers:
        providers = [p for p in (getattr(cfg, "providers", ()) or ())
                     if callable(getattr(p, "serves", None)) and p.serves(name)]
    return any(is_cloud_base_url(getattr(p, "base_url", "")) for p in providers)


def evaluate(resolved: Any, *, provider: Any = None, cfg: Any = None,  # default-ok: None = 没指定 Provider：按配置找出口，一条都没有就算发不出去（不算云端），不会因此放宽
             project_settings: Mapping[str, Any] | None = None,
             global_settings: Mapping[str, Any] | None = None,
             enterprise_policy: Mapping[str, Any] | None = None) -> Gate:  # default-ok: None = 这台电脑没有企业策略（标准版）；缺省关的判定在 effective_allow 里，None 不会变成放行
    """按契约算这一次检视放不放行（纯判定，不发请求）。"""
    model_id = str(getattr(resolved, "model_id", "") or resolved or "")
    allow, reason, vetoed = effective_allow(project_settings, global_settings, enterprise_policy)
    return Gate(model_id=model_id, is_cloud=model_is_cloud(model_id, provider=provider, cfg=cfg),
                allow=allow, reason=reason, provider_id=str(getattr(provider, "id", "") or ""),
                source=str(getattr(resolved, "origin", "") or ""), vetoed=vetoed)


def require(gate: Gate) -> Gate:
    """不放行就抛 ``cloud_review_disabled``（403）；放行原样返回 gate，调用方接着调 Provider。"""
    if gate.blocked:
        detail = (f"这次检视要用云端模型 {gate.model_id}，但「允许把底稿发到云端」没开（{gate.reason}）；"
                  "打开项目检视设置或全局设置里的这个开关后才会真的发出去")
        if gate.vetoed:
            detail = (f"这次检视要用云端模型 {gate.model_id}，但企业策略强制关闭了云端检视（{gate.reason}）；"
                      "本地的开关改不动它")
        raise GroupError(DISABLED, detail)
    return gate


__all__ = [
    "ALLOW_KEY", "DISABLED", "ENTERPRISE_POLICY_ENV", "ENTERPRISE_POLICY_FILE", "Gate", "POLICY_ALLOW_KEY",
    "POLICY_DISABLE_KEY", "REASON_ALLOWED", "REASON_DEFAULT_OFF", "REASON_GLOBAL_OFF", "REASON_POLICY_VETO",
    "REASON_PROJECT_OFF", "effective_allow", "enterprise_veto", "evaluate", "load_enterprise_policy",
    "model_is_cloud", "require",
]
