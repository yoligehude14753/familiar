# Provider 的描述与工厂（WP-05 / RAI 坑 #3）：**只描述「一条 Provider 长什么样」和「is_cloud 怎么判」**，
# 不做任何装配 —— 谁要它谁来 ``pam.model.registry.bootstrap(app)`` 显式登记。
#
# 三条硬规则（对应规格 §2.2 契约 C / WP-05 DoD）：
#   ① 本模块 import 之后全局注册数必须还是 0：顶层只定义类与纯函数，没有 register() 调用、不碰网络、不写文件；
#   ② 不写死任何云端模型 id：模型名只从 config.toml 的 [[providers]] / 用户来源（pam.model_sources）/ 设置里读，
#      「默认检视模型」这种事在这里一个字符都不许出现（REV-06：硬编码云端模型 = 敏感底稿静默外发）；
#   ③ ``is_cloud`` 由 base_url 推：空地址 / 本机 / 局域网 / 私网 IP = 不是云端（发不出去），其余一律按云端算（保守）。
#
# 用法::
#
#     from pam.model.providers import ProviderSpec, is_local_base_url
#     spec = ProviderSpec(id="mock_cloud", label="Mock 云端", is_cloud=True,
#                         models=("mock-cloud-v1",), runner=fake_call)
#     await spec.complete({"prompt": "…"})       # runner 为空时抛 ProviderNotWired（没有接线就绝不假装调过）
from __future__ import annotations

import inspect
import ipaddress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Iterable, Mapping
from urllib.parse import urlsplit

if TYPE_CHECKING:  # 只为类型：运行时不 import 配置层，免得 registry/providers 反向拖进 httpx
    from ..conf.config import Config, Provider

# 名字里直接就是本机的几个（不加端口判断：urlsplit 已经剥掉了）
LOCAL_NAMES: frozenset[str] = frozenset({
    "localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback",
    "host.docker.internal", "host.containers.internal", "gateway.docker.internal",
})
# 局域网 / 家庭网络常见后缀：命中即本机侧，不当云端
LOCAL_SUFFIXES: tuple[str, ...] = (".local", ".lan", ".localdomain", ".internal", ".home.arpa", ".intranet")


class ProviderNotWired(LookupError):
    """这条 Provider 只有描述、没有调用入口（装配阶段没接线）：调用它就直接报错，不静默返回空。"""


def is_local_base_url(url: str | None) -> bool:
    """这个 base_url 是不是「发不出本机/局域网」的地址。

    空地址 = 没有可用出口（不会发出去），按本地算；回环 / 私网 / 链路本地 IP 与 localhost / *.local 一类名字算本地；
    域名（除非命中 LOCAL_NAMES / LOCAL_SUFFIXES）一律按公网算 —— 判不准的时候往「是云端」靠，才拦得住。
    """
    raw = str(url or "").strip()
    if not raw:
        return True
    try:
        host = urlsplit(raw).hostname or ""
    except ValueError:
        return False
    host = host.strip().strip("[]").lower().rstrip(".")
    if not host:
        return True
    if host in LOCAL_NAMES or host.endswith(LOCAL_SUFFIXES):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False  # 普通域名：不知道，就按云端
    return bool(ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_unspecified)


def is_cloud_base_url(url: str | None) -> bool:
    """``is_local_base_url`` 的反面（判不准就往云端靠，见上）。"""
    return not is_local_base_url(url)


@dataclass(frozen=True, slots=True)
class ProviderSpec:
    """一条 Provider：谁（id / label）、算不算云端（is_cloud）、服务哪些模型、怎么调用（runner）。

    ``runner`` 为空 = 这条 Provider 只有描述（装配了但模型轴还没接线，B4 的 Reviewer 接进来时才给它 runner）：
    这时 ``complete()`` 抛 ``ProviderNotWired``，绝不发请求也不假装调过。
    """

    id: str
    label: str
    is_cloud: bool
    models: tuple[str, ...] = ("*",)
    base_url: str = ""
    runner: Callable[[Mapping[str, Any]], Any] | None = field(default=None, compare=False, repr=False)

    def serves(self, model: str) -> bool:
        name = str(model or "")
        return "*" in self.models or name in self.models

    def exact_serves(self, model: str) -> bool:
        """点名服务这个模型（不含 ``*`` 通配）：挑 Provider 时点名优先于通配。"""
        return str(model or "") in self.models

    def describe(self) -> dict[str, Any]:
        """给端上 / 日志看的一行（不含 runner，也不含任何凭据）。"""
        return {"id": self.id, "label": self.label, "is_cloud": bool(self.is_cloud),
                "models": list(self.models), "wired": self.runner is not None}

    async def complete(self, payload: Mapping[str, Any]) -> Any:
        """调一次这条 Provider。没接线直接抛错；runner 是协程就等它。"""
        if self.runner is None:
            raise ProviderNotWired(self.id)
        out = self.runner(payload)
        if inspect.isawaitable(out):
            out = await out
        return out

    def __call__(self, payload: Mapping[str, Any]) -> Awaitable[Any] | Any:  # pragma: no cover - 便利写法
        return self.complete(payload)


def provider_from_config(p: "Provider") -> ProviderSpec:
    """config.toml 的一条 [[providers]] / 一条用户来源 → ProviderSpec（is_cloud 由 base_url 推，不写死）。"""
    base_url = str(getattr(p, "base_url", "") or "")
    models = tuple(str(m) for m in (getattr(p, "models", None) or ("*",)))
    return ProviderSpec(id=str(getattr(p, "name", "") or ""), label=str(getattr(p, "name", "") or ""),
                        is_cloud=is_cloud_base_url(base_url), models=models or ("*",), base_url=base_url)


def providers_from_config(cfg: "Config | None") -> tuple[ProviderSpec, ...]:
    """配置里当前所有出口 → 一列 ProviderSpec（纯读，不探测、不联网、不登记）。

    只装配「有名字、有地址」的出口；同名只留第一条（config 里同名会覆盖，这里按出现顺序去重）。
    """
    if cfg is None:
        return ()
    seen: set[str] = set()
    out: list[ProviderSpec] = []
    for p in tuple(getattr(cfg, "providers", ()) or ()):
        spec = provider_from_config(p)
        if not spec.id or spec.id in seen:
            continue
        seen.add(spec.id)
        out.append(spec)
    return tuple(out)


def register_all(providers: Iterable[ProviderSpec], target: Any) -> int:
    """把一列 ProviderSpec 登记进一个 registry（装配阶段用；``target`` 只要实现了 ``register``）。

    返回这次真正登记的条数。**不是**模块顶层行为：只在 registry.bootstrap 里被调用一次。
    """
    n = 0
    for spec in providers:
        target.register(spec)
        n += 1
    return n


__all__ = [
    "LOCAL_NAMES", "LOCAL_SUFFIXES", "ProviderNotWired", "ProviderSpec",
    "is_cloud_base_url", "is_local_base_url", "provider_from_config", "providers_from_config", "register_all",
]
