# Provider 注册表（WP-05 §2.2 契约 C）：**显式装配**，import 零副作用。
#
# 为什么要有这个文件（RAI 坑 #3 的真实形态）：以前「有哪些 Provider」是在模块 import 时就 register 进全局变量的 ——
# 一 import 就登记，单测之间互相污染、edition 隔离失效、``python -c "import pam.review"`` 都可能顺手把云端出口装上。
# 现在的规矩：
#   ① 顶层只建一个**空的** ``REGISTRY``：不登记、不读配置、不联网、不写文件；
#   ② 装配只有一个入口 ``bootstrap(app)``（由 review 的 RPC 处理函数在自己的生命周期里显式调用一次），
#      它把 ``pam.model.providers.providers_from_config(app.cfg)`` 登记进去；重复调用是幂等的；
#   ③ 谁想查「现在注册了几个」就问 ``count()``：没 bootstrap 之前恒为 0（DoD：干净子进程 import 后注册数 0）。
#
# 用法::
#
#     from pam.model import registry
#     reg = registry.registry_for(app)     # 第一次调用时 bootstrap 一次（幂等）
#     spec = reg.for_model("some-model")  # 点名服务的优先，其次 "*"
#     registry.count()                    # 全局注册表的条数（没显式 bootstrap = 0）
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Iterator

if TYPE_CHECKING:
    from ..app import App
    from .providers import ProviderSpec

APP_ATTR = "review_providers"  # App 上挂这份注册表的属性名（每个 App 一份，进程内单例由 App 持有）


class ProviderRegistry:
    """id → ProviderSpec 的小表。只做登记 / 查 / 按模型挑，不认识模型内容，也不发请求。"""

    def __init__(self, name: str = "global") -> None:
        self.name = name
        self._items: dict[str, Any] = {}
        self._configured: dict[str, ProviderSpec] | None = None
        self._cfg: Any = None

    # ---- 写

    def register(self, provider: Any) -> Any:
        """登记一条 Provider（同 id 覆盖）。返回登记进去的那个对象。"""
        pid = str(getattr(provider, "id", "") or "")
        if not pid:
            raise ValueError("Provider 要有 id")
        self._items[pid] = provider
        return provider

    def unregister(self, provider_id: str) -> bool:
        return self._items.pop(str(provider_id or ""), None) is not None

    def clear(self) -> None:
        self._items.clear()
        self._configured = None
        self._cfg = None

    # ---- 读

    def count(self) -> int:
        return len(self._items)

    def ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._items))

    def get(self, provider_id: str) -> Any | None:
        return self._items.get(str(provider_id or ""))

    def all(self) -> tuple[Any, ...]:
        return tuple(self._items[key] for key in sorted(self._items))

    def for_model(self, model: str) -> Any | None:
        """服务这个模型的 Provider：先找点名服务的，再找 ``*`` 通配的；都没有就 None（= 没有出口）。"""
        name = str(model or "")
        if not name:
            return None
        candidates = list(self._items.values())
        if self._configured is not None and callable(getattr(self._cfg, "providers_for", None)):
            enabled = {p.name for p in self._cfg.providers_for(name)}
            if callable(getattr(self._cfg, "is_disabled", None)) and self._cfg.is_disabled(name):
                enabled.clear()
            candidates = [p for p in candidates if self._configured.get(p.id) is not p or p.id in enabled]
        exact = [p for p in candidates if callable(getattr(p, "exact_serves", None)) and p.exact_serves(name)]
        matches = exact + [p for p in candidates if p not in exact and callable(getattr(p, "serves", None)) and p.serves(name)]
        if not matches:
            return None
        chosen = matches[0]
        # LLMClient 对同一模型的多条路会重新排序。只要其中一条可能出网就要先征得允许。
        if (self._configured or {}).get(chosen.id) is chosen and not chosen.is_cloud and any(
                getattr(p, "is_cloud", True) for p in matches):
            from dataclasses import replace

            return replace(chosen, is_cloud=True)
        return chosen

    def describe(self) -> list[dict[str, Any]]:
        return [p.describe() for p in self.all() if callable(getattr(p, "describe", None))]

    def __len__(self) -> int:
        return len(self._items)

    def __contains__(self, provider_id: object) -> bool:
        return str(provider_id) in self._items

    def __iter__(self) -> Iterator[Any]:
        return iter(self.all())

    def __repr__(self) -> str:  # pragma: no cover - 只给日志
        return f"ProviderRegistry({self.name!r}, {sorted(self._items)!r})"


GLOBAL = ProviderRegistry("global")
"""全局注册表：import 时是空的，只有显式 ``bootstrap()`` / ``register()`` 才往里放东西。"""


def global_registry() -> ProviderRegistry:
    """进程级注册表（工具、测试、``python -c`` 自检用；业务代码用 ``registry_for(app)``）。"""
    return GLOBAL


def bootstrap(app: "App | None" = None, *, registry: ProviderRegistry | None = None) -> ProviderRegistry:
    """显式装配：把 ``app.cfg`` 里当前的出口登记进注册表（幂等，不联网、不写文件）。

    没有 app 时只返回目标注册表（当「空装配」用，方便测试挑一个明确的目录）。
    """
    from .providers import providers_from_config  # 函数内 import：顶层不拉配置层

    target = registry if registry is not None else GLOBAL
    if app is None:
        return target
    cfg = getattr(app, "cfg", None)
    configured = {spec.id: spec for spec in providers_from_config(cfg)}
    if target._configured != configured:
        # 只替换上轮从配置装配的对象。调用方显式注册的同名 runner 应保持原样。
        for pid, previous in (target._configured or {}).items():
            if target.get(pid) is previous:
                target.unregister(pid)
        for spec in configured.values():
            if spec.id not in target:
                target.register(spec)
        target._configured = configured
    target._cfg = cfg
    return target


def registry_for(app: "App") -> ProviderRegistry:
    """复用本 App 的表，来源变化后同步。外部直接装配的注册表由其调用方管理。"""
    reg = getattr(app, APP_ATTR, None)
    if isinstance(reg, ProviderRegistry):
        return reg if reg._configured is None else bootstrap(app, registry=reg)
    reg = ProviderRegistry(f"app:{id(app)}")
    bootstrap(app, registry=reg)
    setattr(app, APP_ATTR, reg)
    return reg


def register(provider: Any, *, registry: ProviderRegistry | None = None) -> Any:
    """往（默认全局）注册表登记一条 Provider；这是显式动作，任何模块 import 时都不许调用它。"""
    return (registry if registry is not None else GLOBAL).register(provider)


def count(*, registry: ProviderRegistry | None = None) -> int:
    """（默认全局）注册表里现在有几条 Provider —— 没显式 bootstrap / register 时必须为 0。"""
    return (registry if registry is not None else GLOBAL).count()


def reset(*, registry: ProviderRegistry | None = None) -> None:
    """清空（默认全局）注册表：测试之间、以及 App 重装配前用。"""
    (registry if registry is not None else GLOBAL).clear()


__all__ = [
    "APP_ATTR", "GLOBAL", "ProviderRegistry", "bootstrap", "count", "global_registry", "register", "registry_for",
    "reset",
]
