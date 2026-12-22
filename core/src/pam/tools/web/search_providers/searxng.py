# SearXNG 搜索提供者（注册名 "searxng"）：自己搭的 SearXNG 实例的 JSON 接口，不要 key、地址自己配（[search] searxng_url）。
# 一个实例背后聚合好几家引擎，结果比单抓一个结果页稳；拿不到结果就是这一路没结果，不熔断别的后端。
# 走 GET {base_url}/search?q=…&format=json&language=zh-CN（实例的 settings.yml 里 search.formats 要开着 json，否则回 403/HTML）；
# 字段映射：title → title，url → url，content → snippet，publishedDate → published，img_src / thumbnail → image（只收 https）。
# 429 抛 RateLimited（按 [search] rate_limit_cooldown_s 冷却）。出口代理、超时跟 [search] 一起配（proxy 用 [llm] egress_proxy）。
from __future__ import annotations

import re

from .base import Provider, SearchOutput, SearchResult, image_url, plain_text, pub_date, request_json

_HTTP = re.compile(r"(?i)^https?://")


class SearxngProvider(Provider):
    """SearXNG JSON 搜索。只读、无凭据：地址配了就用（见 backend._make_provider，没配静默跳过）。"""

    def __init__(self, base_url: str, timeout_s: float = 12, proxy: str | None = None, language: str = "zh-CN"):
        self.base_url = (base_url or "").strip().rstrip("/")
        self.timeout_s = timeout_s
        self.proxy = (proxy or "").strip() or None
        self.language = language

    @property
    def name(self) -> str:
        return "searxng"

    async def search(self, query: str, max_results: int) -> SearchOutput:
        n = max(1, int(max_results))
        data = await request_json(
            "GET", f"{self.base_url}/search", name="searxng", timeout_s=self.timeout_s, proxy=self.proxy,
            params={"q": query, "format": "json", "language": self.language},
            headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0 pam/0.1"},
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
                snippet=plain_text(r.get("content")),
                source="searxng",
                rank=len(out),
                published=pub_date(r.get("publishedDate")),
                image=image_url(r.get("img_src") or r.get("thumbnail")),
            ))
            if len(out) >= n:
                break
        # 实例回了 200 但一条都没有：这一路就是没结果（不算故障、不额外熔断；answer 只有个别引擎给，取第一个非空的）
        answer = next((str(a) for a in (data.get("answers") or []) if str(a).strip()), "")
        return SearchOutput(query=query, answer=answer[:1500], results=out, xposts=[])
