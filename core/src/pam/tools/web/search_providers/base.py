# Web 搜索提供者基类与数据模型
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from ....runtime import netpolicy


@dataclass
class SearchResult:
    """搜索结果项：URL、标题、摘要、来源、排名（用于去重合并）"""
    url: str
    title: str
    snippet: str
    source: str  # 提供者名称："grok" / "bing" 等
    rank: int  # 在该提供者内的排名（0-based）
    published: str = ""  # 发布日期（格式：YYYY-MM-DD），可选
    # 缩略图（能零成本拿到的后端才填：searxng / tavily / brave）。只收 https 地址，拿不到就是空串；
    # 默认空串：老后端不给这一项，构造 SearchResult(...) 的调用一个字都不用改。
    image: str = ""


@dataclass
class SearchOutput:
    """搜索响应完整结果"""
    query: str
    answer: str  # 摘要回答
    results: list[SearchResult]
    xposts: list[dict[str, Any]]  # X 平台帖子（仅 grok）


class RateLimited(RuntimeError):
    """后端在限流（HTTP 202 验证页、429）：web_search 按 [search] rate_limit_cooldown_s 冷却，不按普通失败的递增冷却。"""


class Stalled(TimeoutError):
    """任务交上去了，但服务端队列一直没开始处理（grok 公共服务 status=queued 不动）。"""


class Provider(ABC):
    """Web 搜索提供者抽象基类。keyword = 抓结果页的关键词搜索，结果要按搜索词做相关性过滤（relevance.py）"""

    keyword: bool = False

    @property
    @abstractmethod
    def name(self) -> str:
        """提供者名称（如 'grok', 'bing'）"""
        ...

    @abstractmethod
    async def search(self, query: str, max_results: int) -> SearchOutput:
        """
        执行搜索查询。

        Args:
            query: 搜索词
            max_results: 最多返回的结果数

        Returns:
            SearchOutput 对象，包含 query、answer、results、xposts

        Raises:
            TimeoutError: 超时
            RuntimeError: 搜索失败
        """
        ...

    def __repr__(self) -> str:
        return f"<{self.__class__.__name__} name={self.name!r}>"


def image_url(v: Any) -> str:
    """结果里带的缩略图地址：只要 https 的绝对地址，其余（http、相对路径、协议相对 //host/x、data:）一律当没有。
    网页 / 数据源会把这一项直接塞进 <img src>（WP6 今日动态头图），所以口径必须收紧在这里。"""
    s = str(v or "").strip()
    return s if s.startswith("https://") and len(s) <= 2000 else ""


def pub_date(v: Any) -> str:
    """各后端五花八门的日期字段（publishedDate / published_date / page_age / ISO 时间串）统一成 YYYY-MM-DD，取不出就空串。"""
    m = re.search(r"([0-9]{4}-[0-9]{2}-[0-9]{2})", str(v or ""))
    return m.group(1) if m else ""


def plain_text(v: Any, n: int = 600) -> str:
    """摘要：压掉换行和连续空白、去掉首尾空白、截到 n 字（各 HTTP 后端共用一份口径）。"""
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def is_local_target(url: str) -> bool:
    """请求目标是本机 / 内网（不是公网）时为 True：本机搜索实例不能被系统代理劫持，公网目标保留环境代理。"""
    try:
        host = (urlsplit(str(url or "")).hostname or "").strip("[]").lower()
    except ValueError:
        return False
    return bool(host) and not netpolicy.is_public(host)


async def request_json(method: str, url: str, *, name: str = "", timeout_s: float = 12, proxy: str | None = None,
                       headers: dict[str, str] | None = None, params: dict[str, Any] | None = None,  # default-ok: 查询参数只用来拼 URL，缺省=不带参数；鉴权走 headers
                       body: dict[str, Any] | None = None) -> dict:  # default-ok: 请求体缺省=GET 无体；key 一律走 headers / 显式 body
    """只读 HTTP 后端（searxng / tavily / brave）共用的一次性 JSON 请求：一次建连、一个总超时、支持出口代理。
    429（限流）抛 RateLimited（web_search 按 rate_limit_cooldown_s 冷却，不按普通失败的递增冷却）；其余非 200 / 非 JSON 抛 RuntimeError。"""
    kw: dict[str, Any] = {"timeout": httpx.Timeout(timeout_s, connect=min(8.0, timeout_s)), "follow_redirects": True}
    if is_local_target(url):
        kw["trust_env"] = False
    if proxy:
        kw["proxy"] = proxy
    who = name or url
    async with httpx.AsyncClient(**kw) as c:
        r = await c.request(method, url, headers=headers or {}, params=params, json=body)
    if r.status_code == 429:
        raise RateLimited(f"HTTP 429 限流（{who}）")
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}（{who}）：{r.text[:200]}")
    try:
        data = r.json()
    except ValueError:
        raise RuntimeError(f"返回的不是 JSON（{who}）：{r.text[:200]}") from None
    if not isinstance(data, dict):
        raise RuntimeError(f"返回的不是 JSON 对象（{who}）：{str(data)[:200]}")
    return data
