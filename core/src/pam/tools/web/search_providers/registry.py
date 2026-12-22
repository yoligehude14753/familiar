# 搜索提供者注册表：动态注册与实例化
from __future__ import annotations

import importlib
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .base import Provider

log = logging.getLogger("pam.web")

# 全局注册表：name -> Provider 类
_REGISTRY: dict[str, type[Provider]] = {}


def register(name: str, provider_cls: type[Provider]) -> None:
    """注册一个搜索提供者

    Args:
        name: 提供者名称（如 "grok", "bing"）
        provider_cls: Provider 子类
    """
    if name in _REGISTRY:
        log.warning(f"搜索提供者 {name!r} 已存在，将被覆盖")
    _REGISTRY[name] = provider_cls
    log.debug(f"已注册搜索提供者: {name}")


def get_provider_class(name: str) -> type[Provider] | None:
    """获取已注册的提供者类

    Args:
        name: 提供者名称

    Returns:
        Provider 子类，如果未注册则返回 None
    """
    return _REGISTRY.get(name)


def list_providers() -> list[str]:
    """列出所有已注册的提供者名称"""
    return sorted(_REGISTRY.keys())


def is_registered(name: str) -> bool:
    """检查提供者是否已注册"""
    return name in _REGISTRY


# 自动注册内置提供者
def _register_builtin_providers() -> None:
    """注册内置的搜索提供者：grok（主，HTTP 或本机脚本）/ searxng / tavily / brave（配置即生效、未配静默跳过）/ bing（永远兜底）。"""
    for name, mod, cls in (("grok", "grok", "GrokProvider"), ("searxng", "searxng", "SearxngProvider"),
                           ("tavily", "tavily", "TavilyProvider"), ("brave", "brave", "BraveProvider"),
                           ("bing", "bing", "BingProvider")):
        try:
            register(name, getattr(importlib.import_module(f".{mod}", __package__), cls))
        except (ImportError, AttributeError) as e:
            log.warning(f"无法注册 {name} 提供者: {e}")


_register_builtin_providers()
