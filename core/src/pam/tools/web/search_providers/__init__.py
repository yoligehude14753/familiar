# 搜索提供者模块：插件化搜索后端
from ....conf import config
from .base import Provider, RateLimited, SearchOutput, SearchResult, Stalled, image_url
from .bing import BingProvider
from .brave import BraveProvider
from .grok import GrokProvider
from .registry import get_provider_class, is_registered, list_providers, register
from .searxng import SearxngProvider
from .tavily import TavilyProvider



def _check_backends(names: list[str]) -> tuple[list[str], list[str]]:
    """config.toml [search] backends 的检查：(没登记的名字, 可用名单)；config.load_config 经 register_check 问到这里。"""
    return [x for x in names if not is_registered(x)], list_providers()


config.register_check("search.backends", _check_backends)

__all__ = [
    "Provider",
    "SearchOutput",
    "SearchResult",
    "image_url",
    "GrokProvider",
    "SearxngProvider",
    "TavilyProvider",
    "BraveProvider",
    "BingProvider",
    "RateLimited",
    "Stalled",
    "register",
    "get_provider_class",
    "list_providers",
    "is_registered",
]
