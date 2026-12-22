# Tavily 搜索提供者（注册名 "tavily"）：POST https://api.tavily.com/search，Bearer key，一次就回 JSON（带 answer）。
# key 只从文件或环境变量读（[search] tavily_token_file 或 PAM_TAVILY_API_KEY），不落 config.toml 明文；没配就静默跳过。
# 字段映射：results[].title → title，url → url，content → snippet，published_date → published，image / thumbnail → image（只收 https）；
# 顶层 answer → SearchOutput.answer。429 抛 RateLimited（按 [search] rate_limit_cooldown_s 冷却）。
from __future__ import annotations

import re

from .base import Provider, SearchOutput, SearchResult, image_url, plain_text, pub_date, request_json

API_URL = "https://api.tavily.com/search"
_HTTP = re.compile(r"(?i)^https?://")


class TavilyProvider(Provider):
    """Tavily 搜索 API。key 由 backend._make_provider 从文件 / 环境变量读好传进来（没读到就不会实例化）。"""

    def __init__(self, api_key: str, timeout_s: float = 12, proxy: str | None = None, search_depth: str = "basic"):
        self.api_key = (api_key or "").strip()
        self.timeout_s = timeout_s
        self.proxy = (proxy or "").strip() or None
        self.search_depth = search_depth

    @property
    def name(self) -> str:
        return "tavily"

    async def search(self, query: str, max_results: int) -> SearchOutput:
        n = max(1, int(max_results))
        data = await request_json(
            "POST", API_URL, name="tavily", timeout_s=self.timeout_s, proxy=self.proxy, body={
                "query": query, "max_results": n, "include_answer": True, "search_depth": self.search_depth,
            },
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json",
                     "Accept": "application/json"},
        )
        out: list[SearchResult] = []
        seen: set[str] = set()
        for r in data.get("results") or []:
            if not isinstance(r, dict):
                continue
            url = str(r.get("url") or "").strip()
            if not _HTTP.match(url) or url in seen:
                continue
            seen.add(url)
            out.append(SearchResult(
                url=url,
                title=(str(r.get("title") or "").strip() or url)[:200],
                snippet=plain_text(r.get("content") or r.get("raw_content")),
                source="tavily",
                rank=len(out),
                published=pub_date(r.get("published_date")),
                image=image_url(r.get("image") or r.get("thumbnail")),
            ))
            if len(out) >= n:
                break
        return SearchOutput(query=query, answer=plain_text(data.get("answer"), 1500), results=out, xposts=[])
