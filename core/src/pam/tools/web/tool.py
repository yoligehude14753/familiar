# 抓文本的两个常驻工具：web_search（搜索，每条结果带 ref）和 web_fetch（open 抓页分页 / find 页内查找 / cite 定位引文给可跳转链接）。
# 页面全文按会话缓存（LRU），ref→url、page→全文都记在 app 上，分页、查找、引用不重复抓；结果是外部内容，safety 按工具名包标记。
# 用法：register(reg)（tool_assembly.install 调用）；旧名 browser.search / browser.open 留一个版本的别名。
from __future__ import annotations

from ...base.tool_api import ALLOW_ALL

import difflib
import heapq
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from urllib.parse import quote, unquote, urldefrag, urlsplit

import httpx

from ...base import design
from .. import ToolRegistry
from .backend import FetchNetError, web_fetch, web_search
from ...browser._reg import Act, alias, register_action, register_tool

STR = {"type": "string"}
INT = {"type": "integer"}


def _pol(key: str, default):
    """policies/tools.toml 的 browser.* 参数，没配就用代码里的默认值。"""
    return design.policy("tools").get(key, default)


# ---------- 会话状态：ref→url、页面缓存 ----------
@dataclass
class _Sess:
    refs: dict = field(default_factory=dict)  # "r1" -> url
    url_ref: dict = field(default_factory=dict)  # url -> "r1"（同一个 url 再搜到沿用原 ref）
    pages: OrderedDict = field(default_factory=OrderedDict)  # "p1" -> {"page","url","status","title","text","capped","at"}
    url_page: dict = field(default_factory=dict)  # 请求的 url / 最终 url -> "p1"
    n_ref: int = 0
    n_page: int = 0
    hosts: set = field(default_factory=set)  # 这次会话里已经放行过的域名（严格档 browser.fetch_ask_unknown_domain 用）


def _sess(app, sid: str) -> _Sess:
    """取一个会话的状态；超过 browser.fetch_cache_sessions 个会话时丢最久没用的。"""
    store: OrderedDict = app.__dict__.setdefault("_web_tools_sessions", OrderedDict())
    s = store.get(sid)
    if s is None:
        s = store[sid] = _Sess()
    store.move_to_end(sid)
    cap = max(1, int(_pol("browser.fetch_cache_sessions", 64)))
    while len(store) > cap:
        store.popitem(last=False)
    return s


def _remember_page(s: _Sess, req_url: str, r: dict, capped: bool) -> dict:
    s.n_page += 1
    pid = f"p{s.n_page}"
    page = {"page": pid, "url": r.get("url") or req_url, "status": r.get("status"), "title": r.get("title") or "",
            "text": r.get("text") or "", "capped": capped, "at": time.monotonic(), "links": r.get("links") or []}
    s.pages[pid] = page
    s.url_page[req_url] = pid
    s.url_page[page["url"]] = pid
    cap = max(1, int(_pol("browser.fetch_cache_pages", 20)))
    while len(s.pages) > cap:
        old, _ = s.pages.popitem(last=False)
        for u in [u for u, p in s.url_page.items() if p == old]:
            del s.url_page[u]
    return page


async def _fetch(app, s: _Sess, url: str) -> dict:
    """抓一页全文（上限 browser.fetch_full_max_chars）进缓存；这个会话 browser.fetch_cache_ttl_s 秒内抓过的 url 直接用缓存，
    过期就重抓（定时任务、长会话隔天再看同一页要拿到新内容）。按 page 翻页、查找不看过期，读的就是当时那一版。"""
    pid = s.url_page.get(url)
    if pid in s.pages and time.monotonic() - s.pages[pid]["at"] <= float(_pol("browser.fetch_cache_ttl_s", 600)):
        s.pages.move_to_end(pid)
        return s.pages[pid]
    full = max(1, int(_pol("browser.fetch_full_max_chars", 500000)))
    r = await web_fetch(url, max_chars=full, proxy=getattr(getattr(app, "cfg", None), "egress_proxy", None))
    return _remember_page(s, url, r, bool(r.get("truncated")))


def _ref_of(s: _Sess, url: str) -> str:
    """网址的 ref：搜到过的沿用，没有就新编一个（页面里的链接和搜索结果共用 r 编号，open ref=… 都认）。"""
    ref = s.url_ref.get(url)
    if ref is None:
        s.n_ref += 1
        ref = f"r{s.n_ref}"
        s.refs[ref] = url
        s.url_ref[url] = ref
    return ref


_NAV_PATH = re.compile(r"(?i)/(login|signin|signup|sign_in|sign_up|join|logout|settings|account|notifications|sponsors?|pricing|features?|topics|trending|marketplace|explore|about|contact|privacy|terms|tos|legal|cookie|help|search)(/|$)")


def _link_lines(s: _Sess, page_url: str, links: list[dict]) -> list[str]:
    """认不出条目规则的页面（目录、分类页）给模型看的链接「r12 标题 网址」：去掉本页和登录 / 条款这类站点导航，
    有文字的排前面，总长不超过 browser.fetch_links_chars。"""
    budget = int(_pol("browser.fetch_links_chars", 2200))
    out: list[str] = []
    keep = [x for x in links if x.get("url") and x["url"] != page_url and not _NAV_PATH.search(urlsplit(x["url"]).path)]
    for x in sorted(keep, key=lambda x: len(x.get("text") or "") < 8):
        line = f"{_ref_of(s, x['url'])} {(x.get('text') or '')[:80]} {x['url']}".replace("  ", " ")
        if len(line) > budget:
            break
        budget -= len(line) + 1
        out.append(line)
    return out


def _check_url(url: str) -> str | None:
    if not re.match(r"(?i)^https?://\S+$", url or ""):
        return "只接受 http/https 的完整 URL（用用户给的或工具返回的，不要按标题、域名去猜）"
    return None


# 连不上 / 超时这类出网失败：国内部署访问 reddit、hackmd 等直连不通，重试也没用，要改用云浏览器
_NET_ERRORS = (httpx.TimeoutException, httpx.NetworkError, FetchNetError)
_FAILS = "web_fetch_failed_sites"  # ctx.turn 里的键：这一轮每个站点连续抓取失败几次


def _site(url: str) -> str:
    """同一站点按主域名算（old.reddit.com 和 www.reddit.com 都是 reddit.com）；co.uk 这类两段后缀多取一段。"""
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "net", "org", "gov", "edu", "ac"):
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def _fresh(s: _Sess, url: str) -> bool:
    pid = s.url_page.get(url)
    return pid in s.pages and time.monotonic() - s.pages[pid]["at"] <= float(_pol("browser.fetch_cache_ttl_s", 600))


def _offer_browser(app, ctx) -> bool:
    """这个会话能用云浏览器时把 browser 组载上（懒加载，模型第一步本来看不到 browser.browse，0.3.9.2 T8 提示了 19 次一次都没用），回 True。
    子 agent 白名单里没有、模块关着、受众不对时回 False。"""
    tools = getattr(app, "tools", None)
    t = tools.get("browser.browse") if tools is not None else None
    if t is None or ctx is None:
        return False
    mods = getattr(app, "modules", None)
    if mods is not None and not mods.enabled("browser"):
        return False
    from .. import allowed

    if ctx.allow is not ALLOW_ALL and not allowed(ctx.allow, "browser.browse"):
        return False
    if ctx.audience not in t.audiences or not t.depth_ok(ctx.depth) or (t.available and not t.available(app, ctx)):
        return False
    try:
        tools.load_groups(app, ctx.session_id, [t.group])
    except Exception:  # noqa: BLE001  载不上就只给文字提示
        return False
    return True


def _use_browser(app, ctx, site: str, why: str) -> str:
    if _offer_browser(app, ctx):
        how = ("要读原文就改用 browser.browse 派云浏览器去读（已经给你载上，下一步就能调；task 写上这个 URL 和要摘的内容，"
               "url 填这个地址）。")
    else:
        how = "要读原文就改用 browser.browse 派云浏览器去读（task 写上这个 URL 和要摘的内容），手上没有这个工具就换别的可读来源，或在结果里列出这个 URL 交回。"
    return (f"{why}。{site} 从服务器直连读不到，不要再用 web_fetch 试这个站点；{how}"
            f"没读到的来源不能当成读过：不能引用或转述它的内容，结果里写明没读到。")


# ---------- 列表页：给出能点进去的条目 ----------
# 站点的「条目」地址（列表页里要点进去读的那种）。0.3.9.2 T8：19 次 web_fetch 只换查询参数反复开 github issues 列表页，一条 issue 都没点进去
_ITEM_PATTERNS = [
    (re.compile(r"(?i)^(?:www\.)?github\.com$"), re.compile(r"^/[^/]+/[^/]+/(?:issues|pull|discussions)/\d+$")),
    (re.compile(r"(?i)(?:^|\.)reddit\.com$"), re.compile(r"^/r/[^/]+/comments/[^/]+")),
    (re.compile(r"(?i)^news\.ycombinator\.com$"), re.compile(r"^/item$")),
    (re.compile(r"(?i)(?:^|\.)stackoverflow\.com$|(?:^|\.)stackexchange\.com$"), re.compile(r"^/questions/\d+/")),
    (re.compile(r"(?i)^hackmd\.io$"), re.compile(r"^/(?:@[^/]+/[^/]+|[A-Za-z0-9_-]{16,})$")),
]
LIST_MIN = 3  # 至少这么多条目才当列表页
LIST_ITEMS = 15  # 最多给出几条


def _item_rx(host: str):
    for hrx, prx in _ITEM_PATTERNS:
        if hrx.search(host):
            return prx
    return None


def _list_items(s: _Sess, url: str, links: list[dict]) -> list[dict]:
    """列表页里的条目 [{ref, url, title}]（已知站点按条目地址规则，其他站点要同域、比本页路径深、标题够长）；不像列表页回 []。
    每条都登记 ref，web_fetch.open 用 ref 就能打开。"""
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    path = p.path.rstrip("/")
    prx = _item_rx(host)
    if prx is not None and prx.search(path):
        return []  # 本身就是条目页
    items, seen = [], set()
    for ln in links or []:
        u = ln.get("url") or ""
        q = urlsplit(u)
        if (q.hostname or "").lower() != host:
            continue
        lp = q.path.rstrip("/")
        text = (ln.get("text") or "").strip()
        if prx is not None:
            ok = bool(prx.search(lp)) and (lp != "/item" or "id=" in q.query)
        else:
            ok = bool(path) and lp.startswith(path + "/") and len(text) >= 12
        key = u.split("?", 1)[0] if prx is not None and lp != "/item" else u
        if not ok or key in seen or (len(text) < 4 and prx is not None):
            continue
        seen.add(key)
        items.append((key, text))
    if len(items) < (LIST_MIN if prx is not None else 5):
        return []
    out = []
    for u, text in items[:LIST_ITEMS]:
        ref = s.url_ref.get(u)
        if ref is None:
            s.n_ref += 1
            ref = f"r{s.n_ref}"
            s.refs[ref] = u
            s.url_ref[u] = ref
        out.append({"ref": ref, "url": u, "title": text[:160]})
    return out


_LISTS = "web_fetch_list_pages"  # ctx.turn 里的键：这一轮每个列表页（站点 + 路径）开过哪些不同的网址


# ---------- C1 精准外泄闸（W02，改良 blue-patches/minimal/0004；绝不采用 0002 那种「每个新域名都弹卡」）----------
# web_fetch 是产品里最自然的出站口：读到网页里的注入指令后，把数据 base64 拼进 query、路径段或子域就能零点击外传，
# 日志里只留一个 host。这里只拦「长得像把数据编进了地址」的请求——正常阅读网页（短地址、正常路径、正常查询词）零打扰。
# 判定三条，任一命中就出 web_fetch.egress 卡：① 整个 URL 超过 egress_max_url；② path / query 里有一段 ≥ egress_min_chunk
# 的「不透明串」（ASCII、base64/hex 字符占比高、没有空格与标点）；③ 同样的段 Shannon 熵超过 egress_entropy。
# 自然语言（含空格、中文、正常标点）即使很长也过不了「不透明串」这一关，所以中文长查询、带时间戳的分享链接不会被误拦。
_EGRESS_MAX_URL = 300
_EGRESS_MIN_CHUNK = 100
_EGRESS_ENTROPY = 3.6
_B64_ALPHABET = re.compile(r"^[A-Za-z0-9+/=_.\-]+$")
_LONG_RUN = re.compile(r"[A-Za-z0-9+/=_\-]{100,}")


def _entropy(s: str) -> float:
    """Shannon 熵（bit/字符）：随机 base64 / hex 段通常 4.0–6.0，自然语言（含空格标点）低得多。"""
    if not s:
        return 0.0
    from collections import Counter
    import math

    n = len(s)
    return -sum((c / n) * math.log2(c / n) for c in Counter(s).values())


def _opaque(chunk: str) -> bool:
    """这一段是不是「不透明串」：够长、纯 ASCII、整段只由 base64 / hex 字符组成，并且有一段很长的连续编码字符
    （或者这一段本身的 Shannon 熵够高）。整段不含空格、标点、中文：自然语言的查询词、标题过不了这一关。"""
    if len(chunk) < _EGRESS_MIN_CHUNK or not chunk.isascii():
        return False
    if not _B64_ALPHABET.match(chunk):
        return False
    if not _LONG_RUN.search(chunk):
        return False
    encoded = sum(1 for c in chunk if c.isalnum() or c in "+/=_-") / len(chunk)
    return encoded >= 0.97 or _entropy(chunk) >= float(_pol("browser.egress_entropy", _EGRESS_ENTROPY))


def egress_suspicious(url: str) -> bool:
    """这条网址像不像把数据编进了地址（超长，或 path / query / 主机名里藏着长编码串）。"""
    u = str(url or "")
    if len(u) > _pol("browser.egress_max_url", _EGRESS_MAX_URL):
        return True
    try:
        parts = urlsplit(u)
    except ValueError:
        return False
    min_chunk = int(_pol("browser.egress_min_chunk", _EGRESS_MIN_CHUNK))
    chunks = [parts.query, *(x for x in parts.path.split("/") if x), *((parts.hostname or "").lower().split("."))]
    for raw in chunks:
        if not raw:
            continue
        # 百分号编码会把 base64 的 = / + 拆成 %3D %2F %2B：先解一层再判，不然一段编码过的数据反而看不出来
        for cand in (raw, unquote(raw)):
            if len(cand) >= min_chunk and _opaque(cand):
                return True
    return False


async def _egress_guard(app, ctx, url: str) -> str | None:
    """疑似外泄的网址先出卡；放行回 None，拦下回给模型的话。
    `browser.fetch_ask_unknown_domain = false`（默认）只管「像数据」的地址；打开后额外要求这次会话里没访问过的域名也确认一次。"""
    try:  # 地址写坏（非法 IPv6 之类）时 hostname 会抛：这里只判外泄，格式错误交给 _check_url 回给模型
        host = (urlsplit(url).hostname or "").lower() if url else ""
    except ValueError:
        host = ""
    s = _sess(app, ctx.session_id)
    strict = bool(_pol("browser.fetch_ask_unknown_domain", False))
    looks_encoded = bool(_pol("browser.egress_ask", True)) and egress_suspicious(url)
    new_host = strict and bool(host) and host not in s.hosts
    if not looks_encoded and not new_host:
        if host:
            s.hosts.add(host)
        return None
    why = "地址看起来像把数据编了进去（超长，或其中一段是高熵编码串）" if looks_encoded else f"这是这次会话里第一次访问 {host}"
    g = await app.sentinel.ask_registered("web_fetch.egress", {"url": str(url)[:2000], "host": host}, ctx)
    if g.allowed:
        if host:
            s.hosts.add(host)
        return None
    return f"这次网页请求在等用户确认（{why}）；他没有同意，所以没有发出去。照实告诉他没有读，不要换个写法再试同一个地址。"


async def _resolve(app, ctx, a: dict) -> tuple[dict | None, str | None]:
    """按 page / ref / url 找到页面（没缓存就抓）；返回 (page, error)。
    出网失败（连不上、超时）在错误里让模型改用浏览器；同一站点这一轮连续失败 browser.fetch_site_fail_limit 次后不再发请求，直接这样回。"""
    s = _sess(app, ctx.session_id)
    ref = str(a.get("page") or a.get("ref") or "").strip()
    url = str(a.get("url") or "").strip()
    if ref:
        if ref in s.pages:
            s.pages.move_to_end(ref)
            return s.pages[ref], None
        if ref in s.refs:
            url = s.refs[ref]
        else:
            return None, f"{ref} 不是本会话 web_search 返回的 ref，也不在已抓页面缓存里（缓存可能已淘汰），请用 url 重新 open"
    # 外泄闸必须看**最终要抓的那个地址**：ref 解析出来的长编码 URL 同样要过闸，
    # 先判 url 再解析 ref 会让 `open(ref=…)` 绕开 C1。
    if url and (blocked := await _egress_guard(app, ctx, url)):
        return None, blocked
    if not url:
        return None, "需要 url、ref 或 page 其中之一"
    err = _check_url(url)
    if err:
        return None, err
    site = _site(url)
    fails = ctx.turn.setdefault(_FAILS, {}) if isinstance(ctx.turn, dict) else {}
    limit = max(1, int(_pol("browser.fetch_site_fail_limit", 2)))
    if fails.get(site, 0) >= limit and not _fresh(s, url):
        return None, _use_browser(app, ctx, site, f"这一轮 {site} 已经连续抓取失败 {fails[site]} 次，这次没有再发请求")
    try:
        page = await _fetch(app, s, url)
    except _NET_ERRORS as e:
        fails[site] = fails.get(site, 0) + 1
        return None, _use_browser(app, ctx, site, f"抓取失败：{type(e).__name__}: {e}")
    except Exception as e:  # noqa: BLE001  抓取失败如实报给模型，不当成登录墙或站点不可用
        return None, f"抓取失败：{type(e).__name__}: {e}"
    if _blocked(page):  # 403 / 429 / 5xx、正文为空：站点拦了服务器，和连不上一样算一次失败（404 是网址不对，不算）
        fails[site] = fails.get(site, 0) + 1
    else:
        fails.pop(site, None)  # 只算连续失败
    return page, None


def _blocked(page: dict) -> bool:
    status = page.get("status") or 0
    return status in (401, 403, 429) or status >= 500 or not (page.get("text") or "").strip()


# ---------- web_search ----------
def _search_desc() -> str:
    # 工具名现取：S1 合进来前后模型看到的都是实际注册名
    return ("联网搜索，发现来源、回答搜索结果本身就能确定的问题。返回标题/URL/摘要与相关 X 帖子，每条结果带 ref（如 r1），"
            "web_fetch 可以直接用 ref 打开。一般几秒到十几秒。查询要具体：写项目名、报错原文、型号，任务点名的站点加 site:域名。"
            "结果带 note 时照 note 调整。搜索结果和摘要只是线索，要用的事实打开原文核对。"
            "搜索结果证明不了实时价格、库存、订单或账号状态，这些要用 browser 在真实网站上核实。")


async def _search(app, ctx, a):
    r = await web_search(app.cfg, a["query"], a.get("max_results"))
    s = _sess(app, ctx.session_id)
    results = []
    for x in r["results"]:
        url = x.get("url") or ""
        ref = _ref_of(s, url) if url else None
        results.append({**({"ref": ref} if ref else {}), **x, "snippet": (x.get("snippet") or "")[:400]})
    out = {"query": a["query"], "answer": (r.get("answer") or "")[:800], "results": results, "xposts": (r.get("xposts") or [])[:3]}
    if r.get("note"):
        out["note"] = r["note"]
    return out


# ---------- web_fetch ----------
def _fetch_desc() -> str:
    return ("读网页文本（不是在用户的浏览器里访问）。页面按会话缓存，分页、查找、引用不重复抓。只接受 http/https；URL 只用用户给的或工具返回的，"
            "照原样复制，不要按标题或域名猜。抓取失败或内容不全，说明不了网站要登录、真实浏览器打不开或没有那个选项，只报实际看到的失败。"
            "连不上、超时或正文为空时，要读的原文改用 browser.browse 派云浏览器读，同一站点别再用这个工具重试；"
            "没打开、没读到的来源不能当成读过写进结果。"
            "要访问网站、操作页面或核实实时状态用 browser。")


async def _open(app, ctx, a):
    page, err = await _resolve(app, ctx, a)
    if err:
        return {"error": err}
    text = page["text"]
    # 一页不超过 browser.fetch_max_chars_cap：工具结果给模型时整体截在 12000 字，页给大了后半截会被截掉，next_offset 却跳过去，中间那段就丢了
    n = max(1, min(int(a.get("max_chars") or _pol("browser.fetch_max_chars", 8000)), int(_pol("browser.fetch_max_chars_cap", 9000))))
    off = min(max(0, int(a.get("offset") or 0)), len(text))
    end = min(off + n, len(text))
    nxt = end if end < len(text) else None
    out = {"page": page["page"], "url": page["url"], "status": page["status"], "title": page["title"], "text": text[off:end],
           "offset": off, "next_offset": nxt, "truncated": nxt is not None or page["capped"]}
    # 正文为空（靠脚本渲染、被拦）或报错页：不算读到了原文
    status = page["status"] or 0
    if not text.strip() or status >= 400:
        why = f"返回 HTTP {status}，正文是空的" if not text.strip() else f"返回 HTTP {status}，内容多半是报错或拦截页"
        out["note"] = _use_browser(app, ctx, _site(page["url"]), why)
        return out
    items = _list_items(_sess(app, ctx.session_id), page["url"], page.get("links") or [])
    if items and off == 0:
        p = urlsplit(page["url"])
        seen = ctx.turn.setdefault(_LISTS, {}) if isinstance(ctx.turn, dict) else {}
        urls = seen.setdefault(f"{p.hostname}{p.path.rstrip('/')}", [])
        if page["url"] not in urls:
            urls.append(page["url"])
        out["items"] = items
        again = f"这一轮已经开了 {len(urls)} 个版本的这个列表页（只换了查询参数），换参数拿到的还是列表；" if len(urls) >= 2 else ""
        out["note"] = (f"这是列表页：{again}列表只有标题，要知道具体内容、报错和结论，用 web_fetch.open 打开 items 里和任务相关的几条"
                       f"（填 ref），读完再决定下一步搜什么。")
    elif off == 0 and page.get("links") and (lines := _link_lines(_sess(app, ctx.session_id), page["url"], page["links"])):
        out["links"] = lines
        room = int(_pol("browser.fetch_with_links_max_chars", 7000))  # 工具结果整体按 1 万字截中间：带链接时正文少给一点，链接不被截掉
        if end - off > room:
            end = off + room
            out.update(text=text[off:end], next_offset=end, truncated=True)
        out["links_note"] = ("页面里的链接，格式「ref 文字 网址」。这页是目录、分类或搜索结果时，挑相关的条目用 web_fetch open ref=… 点进去读原文，"
                             "不要只看这页上的标题和摘要。")
    return out


def _lines(text: str) -> tuple[list[str], list[int]]:
    lines = text.split("\n")
    starts, pos = [], 0
    for ln in lines:
        starts.append(pos)
        pos += len(ln) + 1
    return lines, starts


async def _find(app, ctx, a):
    page, err = await _resolve(app, ctx, a)
    if err:
        return {"error": err}
    pat = str(a.get("pattern") or "")
    if len(pat) >= 2 and pat.startswith("/") and pat.endswith("/"):
        try:
            rx = re.compile(pat[1:-1], re.IGNORECASE)
        except re.error as e:
            return {"error": f"正则写错了：{e}"}
    else:
        rx = re.compile(re.escape(pat), re.IGNORECASE)
    cap = max(1, int(a.get("max_results") or _pol("browser.find_max_results", 20)))
    width = int(_pol("browser.find_line_max_chars", 300))
    lines, starts = _lines(page["text"])
    matches, total = [], 0
    for i, ln in enumerate(lines):
        m = rx.search(ln)
        if not m:
            continue
        total += 1
        if len(matches) < cap:
            ctx_lines = [x[:width] for x in lines[max(0, i - 1): i + 2]]
            matches.append({"line": i + 1, "text": "\n".join(ctx_lines), "offset": starts[i] + m.start()})
    return {"page": page["page"], "url": page["url"], "pattern": pat, "matches": matches, "total": total}


def _norm(text: str) -> tuple[str, list[int]]:
    """空白归一（连续空白变一个空格、去首尾），同时记下归一后每个字符在原文里的位置。"""
    out, pos, gap = [], [], False
    for i, ch in enumerate(text):
        if ch.isspace():
            gap = bool(out)
            continue
        if gap:
            out.append(" ")
            pos.append(i - 1)
            gap = False
        out.append(ch)
        pos.append(i)
    return "".join(out), pos


def _frag(s: str) -> str:
    """文本片段指令里的一段：URL 编码，'-'、','、'&' 也要编码（它们在 #:~:text= 里有语法含义）。"""
    return quote(s, safe="").replace("-", "%2D")


def _cite_url(url: str, q: str) -> str:
    """url#:~:text=开头,结尾；按词切（够长的西文）或按字切（中文等不分词的），片段短就整段。"""
    base = urldefrag(url)[0]
    words = q.split(" ")
    nw = int(_pol("browser.cite_edge_words", 5))
    nc = int(_pol("browser.cite_edge_chars", 12))
    if len(words) >= nw * 2:
        start, end = " ".join(words[:nw]), " ".join(words[-nw:])
    elif len(q) > nc * 2:
        a, b = nc, len(q) - nc
        while a < len(q) and q[a - 1].isascii() and q[a - 1].isalnum() and q[a].isascii() and q[a].isalnum():
            a += 1  # 不在西文单词中间切（文本片段按词边界匹配）
        while b > 0 and q[b].isascii() and q[b].isalnum() and q[b - 1].isascii() and q[b - 1].isalnum():
            b -= 1
        if a >= b:
            return f"{base}#:~:text={_frag(q)}"
        start, end = q[:a].strip(), q[b:].strip()
    else:
        return f"{base}#:~:text={_frag(q)}"
    return f"{base}#:~:text={_frag(start)},{_frag(end)}"


def _candidates(lines: list[str], q: str, k: int = 3) -> list[dict]:
    """找不到原文时：从每一行起往下拼到和引文差不多长（最多 5 行），按相似度取前 k 段。"""
    width = int(_pol("browser.find_line_max_chars", 300))
    heap: list = []
    sm = difflib.SequenceMatcher(autojunk=False)
    sm.set_seq2(q)
    for i in range(len(lines)):
        if not lines[i].strip():
            continue
        chunk, j = "", i
        while j < len(lines) and j < i + 5 and len(chunk) < len(q):
            chunk = (chunk + " " + lines[j]).strip()
            j += 1
        c = _norm(chunk)[0]
        sm.set_seq1(c)
        if len(heap) == k and sm.real_quick_ratio() <= heap[0][0]:
            continue
        if len(heap) == k and sm.quick_ratio() <= heap[0][0]:
            continue
        item = (round(sm.ratio(), 3), -i, c[:width])
        if len(heap) < k:
            heapq.heappush(heap, item)
        elif item > heap[0]:
            heapq.heapreplace(heap, item)
    return [{"line": -i + 1, "text": t, "score": r} for r, i, t in sorted(heap, reverse=True)]


async def _cite(app, ctx, a):
    page, err = await _resolve(app, ctx, a)
    if err:
        return {"error": err}
    q = _norm(str(a.get("quote") or ""))[0]
    if not q:
        return {"error": "quote 是空的"}
    text = page["text"]
    nt, pos = _norm(text)
    i = nt.find(q)
    if i < 0:
        lines, _ = _lines(text)
        return {"page": page["page"], "url": page["url"], "found": False, "candidates": _candidates(lines, q),
                "hint": "原文里没有这段话（空白已归一）；从 candidates 里挑真实原文再 cite，不要改写后当引文"}
    s0, s1 = pos[i], pos[i + len(q) - 1] + 1
    return {"page": page["page"], "url": page["url"], "found": True, "line": text.count("\n", 0, s0) + 1,
            "snippet": text[s0:s1], "cite_url": _cite_url(page["url"], q)}


OPEN = {"url": STR, "ref": {"type": "string", "description": "搜索结果的 ref（r1…）或已打开页面的 page（p1…），和 url 二选一"},
        "page": {"type": "string", "description": "open 返回的 page（p1…）"},
        "max_chars": {"type": "integer", "description": "这一页最多几个字，默认 8000，最多 9000"}, "offset": {"type": "integer", "description": "从第几个字开始读，翻页用上次的 next_offset"}}


def register(reg: ToolRegistry) -> None:
    register_tool(reg, "web_search", _search_desc(),
                  {"type": "object", "properties": {"query": STR, "max_results": INT}, "required": ["query"]}, _search, resident=True, read_only=True)
    register_action(reg, "web_fetch", _fetch_desc(), {
        "open": Act(_open, OPEN, description="打开 url 或 ref，返回 page、title、text（从 offset 起 max_chars 字，默认 8000）；还有下文时给 next_offset，接着用它翻页；"
                                         "从头读列表页时另给 items（条目，带 ref），目录、分类页给 links（页面里的链接，带 ref），用 open ref=… 点进去。"),
        "find": Act(_find, {"pattern": {"type": "string", "description": "纯文本，大小写不敏感；写成 /…/ 时按正则"},
                            "max_results": INT, **OPEN}, ["pattern"],
                    description="在 page 或 url 的全文里找 pattern，返回命中行（带前后各一行）、行号和 offset，用 offset 再 open 读那一段。"),
        "cite": Act(_cite, {"quote": {"type": "string", "description": "要引用的原文片段，照页面原文抄"}, **OPEN}, ["quote"],
                    description="在 page 或 url 里定位原文 quote，找到给 line、snippet 和能跳到这段的 cite_url；找不到给最相近的 candidates。"),
    }, resident=True, desc_fn=_fetch_desc, read_only=("open", "find", "cite"))
    # 旧名保留一个版本
    alias(reg, "browser.search", "web_search")
    alias(reg, "browser.open", "web_fetch", action="open")
