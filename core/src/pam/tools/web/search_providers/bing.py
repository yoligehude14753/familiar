# Bing 网页搜索提供者：抓 bing.com/search 结果页解析，不要 key，当 grok 不可用时的兜底。
# 出口：先直连（国内服务器直连 bing.com 会跳到 cn.bing.com，可用），直连不通或没解析出结果再走 [llm] egress_proxy；两条路共用一个总超时。
# （曾试过 DuckDuckGo lite：对服务器出口大半请求回 202 验证页，已删。）
from __future__ import annotations

import asyncio
import base64
import html
import logging
import re
import time
from urllib.parse import parse_qs, urlsplit

import httpx

from . import relevance
from .base import Provider, SearchOutput, SearchResult

log = logging.getLogger("pam.web")

BING_URL = "https://www.bing.com/search"
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
_ITEM = re.compile(r'(?is)<li\s+class="b_algo"')
_LINK = re.compile(r'(?is)<h2[^>]*>\s*<a\b[^>]*?href="([^"]+)"[^>]*>(.*?)</a>')
_SNIP = re.compile(r"(?is)<p\b[^>]*>(.*?)</p>")


def _text(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def real_url(href: str) -> str:
    """Bing 跳转链接 bing.com/ck/a?...&u=a1<base64url> 还原成目标地址；其他原样返回。"""
    href = html.unescape(href).strip()
    p = urlsplit(href)
    if (p.hostname or "").endswith("bing.com") and p.path.startswith("/ck/"):
        u = (parse_qs(p.query).get("u") or [""])[0]
        if u.startswith("a1"):
            raw = u[2:]
            try:
                return base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8")
            except (ValueError, UnicodeDecodeError):
                return href
    return href


def parse_results(page: str, max_results: int) -> list[SearchResult]:
    out: list[SearchResult] = []
    seen = set()
    for chunk in _ITEM.split(page)[1:]:
        m = _LINK.search(chunk)
        if not m:
            continue
        url = real_url(m.group(1))
        if not re.match(r"(?i)^https?://", url) or url in seen:
            continue
        seen.add(url)
        sn = _SNIP.search(chunk)
        out.append(SearchResult(url=url, title=_text(m.group(2))[:200] or url, snippet=_text(sn.group(1))[:600] if sn else "",
                                source="bing", rank=len(out)))
        if len(out) >= max_results:
            break
    return out


class BingProvider(Provider):
    """Bing 结果页搜索（无 key）。服务器抓的结果页基本只按第一个词检索（见 relevance.py），所以原句之外把关键实体各单独搜一条，
    并发发出、按名次轮流合并；相关性过滤在 web.py 按整句做。"""

    keyword = True

    def __init__(self, timeout_s: float = 20, proxy: str | None = None, base_url: str = BING_URL):
        self.timeout_s = timeout_s
        self.proxy = (proxy or "").strip() or None
        self.base_url = base_url

    @property
    def name(self) -> str:
        return "bing"

    async def _get(self, query: str, n: int, proxy: str | None, budget: float) -> str:
        kw = {"proxy": proxy} if proxy else {}
        async with httpx.AsyncClient(timeout=httpx.Timeout(budget, connect=min(8.0, budget)), follow_redirects=True,
                                     headers={"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}, **kw) as c:
            r = await asyncio.wait_for(c.get(self.base_url, params={"q": query, "count": str(n)}), timeout=budget)
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code}")
        return r.text

    async def search(self, query: str, max_results: int) -> SearchOutput:
        qs = relevance.variants(query)
        outs = await asyncio.gather(*(self._search_one(q, max_results) for q in qs), return_exceptions=True)
        if isinstance(outs[0], asyncio.CancelledError):
            raise outs[0]
        ok = [o for o in outs if isinstance(o, SearchOutput)]
        if not ok:
            raise outs[0]
        merged: list[SearchResult] = []
        seen = set()
        for rank in range(max(len(o.results) for o in ok)):
            for o in ok:
                if rank < len(o.results) and o.results[rank].url not in seen:
                    seen.add(o.results[rank].url)
                    merged.append(SearchResult(**{**o.results[rank].__dict__, "rank": len(merged)}))
        return SearchOutput(query=query, answer="", results=merged, xposts=[])

    async def _search_one(self, query: str, max_results: int) -> SearchOutput:
        n = max(1, min(int(max_results), 20))
        deadline = time.monotonic() + self.timeout_s
        errors = []
        for proxy in [None] + ([self.proxy] if self.proxy else []):
            route = "经出口代理" if proxy else "直连"
            budget = deadline - time.monotonic()
            if budget <= 0.5:
                errors.append(f"{route}没时间了")
                break
            try:
                results = parse_results(await self._get(query, n, proxy, budget), n)
            except asyncio.TimeoutError:
                errors.append(f"{route} TimeoutError")
                continue
            except (httpx.HTTPError, RuntimeError) as e:
                errors.append(f"{route} {type(e).__name__}: {e}")
                continue
            if results:
                return SearchOutput(query=query, answer="", results=results, xposts=[])
            errors.append(f"{route}结果页没解析到结果")
        raise RuntimeError("；".join(errors) + f"（总超时 {self.timeout_s:g}s）")
