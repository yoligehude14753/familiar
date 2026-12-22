# Exa 搜索提供者（注册名 "exa"，D9 服务卡里的「Exa」）：POST https://api.exa.ai/search，x-api-key 走请求头。
# 和其它 HTTP 后端共用一套口径（base.request_json：一次建连、一个总超时、支持出口代理、429 抛 RateLimited）。
# key 只从 familiar.env（PAM_EXA_API_KEY）或进程环境变量读，不落 config.toml 明文；没配就静默跳过（backend._make_provider）。
# 字段映射：results[].title → title，url → url，text → snippet（正文摘要，contents.text 要来的一截正文），
#           publishedDate → published，imageLinks[0] / extras.imageLinks[0] / image → image（只收 https，见 base.image_url）。
# 顶层 costDollars / requestId 之类的用量字段不往外带：结果只要网页那几条和 answer。
from __future__ import annotations

import re

from .base import Provider, SearchOutput, SearchResult, image_url, plain_text, pub_date, request_json
from .registry import register

API_URL = "https://api.exa.ai/search"
_HTTP = re.compile(r"(?i)^https?://")
TEXT_MAX = 700  # 每条的正文摘要取多少字（够模型判断相关性，又不把上下文塞满）


class ExaProvider(Provider):
    """Exa 搜索 API。key 由 backend._make_provider 从 familiar.env / 进程环境变量读好传进来（没读到就不会实例化）。"""

    def __init__(self, api_key: str, timeout_s: float = 12, proxy: str | None = None, search_type: str = "auto"):
        self.api_key = (api_key or "").strip()
        self.timeout_s = timeout_s
        self.proxy = (proxy or "").strip() or None
        self.search_type = search_type

    @property
    def name(self) -> str:
        return "exa"

    async def search(self, query: str, max_results: int) -> SearchOutput:
        n = max(1, int(max_results))
        data = await request_json(
            "POST", API_URL, name="exa", timeout_s=self.timeout_s, proxy=self.proxy, body={
                "query": query, "numResults": n, "type": self.search_type,
                "contents": {"text": {"maxCharacters": TEXT_MAX}},  # 正文摘要：比标题+高亮更经得起追问
                "extras": {"imageLinks": 1},  # 缩略图（今日动态头图用，拿不到就是空串）
            },
            headers={"x-api-key": self.api_key, "Content-Type": "application/json", "Accept": "application/json"},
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
                snippet=plain_text(r.get("text") or r.get("summary")),
                source="exa",
                rank=len(out),
                published=pub_date(r.get("publishedDate") or r.get("published_date")),
                image=image_url(_first_link(r)),
            ))
            if len(out) >= n:
                break
        return SearchOutput(query=query, answer=plain_text(data.get("answer"), 1500), results=out, xposts=[])


def _first_link(r: dict) -> str:
    """结果里的缩略图：Exa 放在 extras.imageLinks（新版）或顶层 imageLinks / image（老版）。"""
    extras = r.get("extras")
    for links in (r.get("imageLinks"), (extras or {}).get("imageLinks") if isinstance(extras, dict) else None):
        if isinstance(links, list) and links:
            return str(links[0])
    return str(r.get("image") or "")


register("exa", ExaProvider)  # 导入即注册（backend 只负责把它接进竞速；名字也能写进 config.toml [search] backends）
