# 浏览历史解析器（C0 设计 §2.1 C）：采集方读到的访问记录 [{url, title, visit_time, browser?}] → 按本地日期一条「这天浏览了什么」观察，
# 里面按域名聚合（访问次数、去重后的页面标题）。只留 scheme + 域名 + 路径，查询串和 # 片段丢掉（里面常有 token、搜索词以外的会话信息）；
# 搜索引擎的搜索词单独列出（那是最直接的兴趣信号）。本机地址、浏览器内部页不记。
# 用法：parse([{"url": "https://github.com/x/y", "title": "x/y", "visit_time": 1762700000}], tz=tz)
from __future__ import annotations

from collections import defaultdict
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import clip, day_of, observation, one_line, to_epoch

SKIP_SCHEMES = ("chrome", "edge", "about", "file", "safari-resource", "chrome-extension", "moz-extension", "data", "blob", "javascript")
SKIP_HOSTS = ("localhost", "127.0.0.1", "0.0.0.0", "[::1]")
SEARCH = {"www.google.com": "q", "google.com": "q", "www.bing.com": "q", "cn.bing.com": "q", "www.baidu.com": "wd", "duckduckgo.com": "q",
          "search.yahoo.com": "p", "www.sogou.com": "query", "so.com": "q", "www.so.com": "q", "kagi.com": "q", "www.perplexity.ai": "q",
          "search.brave.com": "q", "www.zhihu.com": "q", "search.bilibili.com": "keyword", "www.youtube.com": "search_query", "s.taobao.com": "q"}
TITLES_PER_DOMAIN = 8
DOMAINS_PER_DAY = 40


def domain(host: str) -> str:
    host = host.lower().split(":")[0]
    return host[4:] if host.startswith("www.") else host


def parse(raw: Any, *, tz=None, browser: str = "") -> list[dict]:
    visits = raw.get("visits", []) if isinstance(raw, dict) else list(raw or [])
    days: dict[str, dict] = defaultdict(lambda: {"domains": defaultdict(lambda: {"n": 0, "titles": []}), "queries": [], "first": None, "last": None})
    for v in visits:
        if not isinstance(v, dict):
            continue
        url, ts = str(v.get("url") or ""), to_epoch(v.get("visit_time") or v.get("time") or v.get("last_visit_time"))
        if not url or not ts:
            continue
        try:
            u = urlsplit(url)
        except ValueError:
            continue
        if u.scheme in SKIP_SCHEMES or not u.hostname or u.hostname in SKIP_HOSTS:
            continue
        d = days[day_of(ts, tz)]
        d["first"] = min(d["first"] or ts, ts)
        d["last"] = max(d["last"] or ts, ts)
        key = SEARCH.get(u.hostname.lower())
        if key:
            q = one_line((parse_qs(u.query).get(key) or [""])[0])
            if q and q not in d["queries"]:
                d["queries"].append(clip(q, 80))
        dm = d["domains"][domain(u.hostname)]
        dm["n"] += 1
        title = clip(one_line(str(v.get("title") or "")), 90)
        if title and title not in dm["titles"] and len(dm["titles"]) < TITLES_PER_DOMAIN:
            dm["titles"].append(title)
    out = []
    who = browser or (raw.get("browser") if isinstance(raw, dict) else "") or ""
    for day, d in sorted(days.items()):
        ranked = sorted(d["domains"].items(), key=lambda kv: -kv[1]["n"])[:DOMAINS_PER_DAY]
        total = sum(x["n"] for x in d["domains"].values())
        lines = [f"{day} 在{who or '浏览器'}里访问了 {total} 个页面、{len(d['domains'])} 个网站。"]
        if d["queries"]:
            lines.append("搜索过：" + "；".join(d["queries"][:30]))
        for name, x in ranked:
            lines.append(f"- {name}（{x['n']} 次）" + ("：" + "；".join(x["titles"]) if x["titles"] else ""))
        ents = [{"type": "url", "value": name} for name, _ in ranked[:20]]
        out.append(observation("visit", "\n".join(lines), d["last"], ents, dedup_key=f"browser:{who}:{day}:{total}"))
    return out
