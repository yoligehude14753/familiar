# Brave Search 提供者（注册名 "brave"）：GET https://api.search.brave.com/res/v1/web/search，头 X-Subscription-Token。
# key 只从文件或环境变量读（[search] brave_token_file 或 PAM_BRAVE_API_KEY），不落 config.toml 明文；没配就静默跳过。
# 字段映射：web.results[].title → title，url → url，description → snippet，page_age → published，thumbnail.src → image（只收 https）。
# 429 抛 RateLimited（按 [search] rate_limit_cooldown_s 冷却）。
from __future__ import annotations

import re

from .base import Provider, SearchOutput, SearchResult, image_url, plain_text, pub_date, request_json

API_URL = "https://api.search.brave.com/res/v1/web/search"
_HTTP = re.compile(r"(?i)^https?://")


def _clean(v, n: int = 600) -> str:
    """Brave 的 description / 标题里带 <strong> 这类高亮标签：先去掉标签再按通用口径压空白、截断。"""
    return plain_text(re.sub(r"(?is)<[^>]+>", " ", str(v or "")), n)


class BraveProvider(Provider):
    """Brave Web Search API。key 由 backend._make_provider 从文件 / 环境变量读好传进来（没读到就不会实例化）。"""

    def __init__(self, api_key: str, timeout_s: float = 12, proxy: str | None = None, country: str = "cn", lang: str = "zh-hans"):
        self.api_key = (api_key or "").strip()
        self.timeout_s = timeout_s
        self.proxy = (proxy or "").strip() or None
        self.country = country
        self.lang = lang

    @property
    def name(self) -> str:
        return "brave"

    async def search(self, query: str, max_results: int) -> SearchOutput:
        n = max(1, min(int(max_results), 20))  # Brave 一次最多 20 条
        data = await request_json(
            "GET", API_URL, name="brave", timeout_s=self.timeout_s, proxy=self.proxy,
            params={"q": query, "count": str(n), "country": self.country, "search_lang": self.lang},
            headers={"X-Subscription-Token": self.api_key, "Accept": "application/json",
                     "User-Agent": "Mozilla/5.0 pam/0.1"},
        )
        web = data.get("web") if isinstance(data.get("web"), dict) else {}
        out: list[SearchResult] = []
        seen: set[str] = set()
        for r in web.get("results") or []:
            if not isinstance(r, dict):
                continue
            url = str(r.get("url") or "").strip()
            if not _HTTP.match(url) or url in seen:
                continue
            seen.add(url)
            thumb = r.get("thumbnail") if isinstance(r.get("thumbnail"), dict) else {}
            out.append(SearchResult(
                url=url,
                title=(_clean(r.get("title"), 200) or url),
                snippet=_clean(r.get("description")),
                source="brave",
                rank=len(out),
                published=pub_date(r.get("page_age") or r.get("age")),
                image=image_url(thumb.get("src") or thumb.get("original")),
            ))
            if len(out) >= n:
                break
        return SearchOutput(query=query, answer="", results=out, xposts=[])
