# 联网步骤的摘要（MVP B8「过程看得见」、0.3.9.1 冒烟 M6）：web_search 搜了什么、web_fetch 打开了哪个网址、有没有打开。
# browser.browse 不算：派出时只是排队、还没读到，端上另有浏览器卡片报它的进度和结果。
# 放进 delta.tool_started / delta.tool_completed 的 web 字段，并随工具结果存进 meta，chat.history 的 tools[].web 原样带回（proto/CONTRACT.md）。
# 用法：step(name, args, raw=None, sess=None) → {"kind": "search"|"open"|"find", "query"?, "sources"?, "url"?, "title"?, "error"?} 或 None；
# sources = 搜索完成时的前几条结果 [{title, url}]（来源清单）
from __future__ import annotations

from typing import Any

SEARCH = ("web_search", "browser.search")
OPEN = ("web_fetch.open", "browser.open", "web_fetch")
FIND = ("web_fetch.find", "web_fetch.cite")
MAX = 300  # 搜索词 / 网址 / 标题各最多这么多字
ERR_MAX = 120
SOURCES = 8  # 搜索完成时带回前几条结果（来源清单）
TITLE_MAX = 120


def _s(v: Any, n: int = MAX) -> str:
    return str(v or "").strip()[:n]


def _url(args: dict, raw: Any, sess: Any) -> str:
    """真正打开的网址：结果里的（跳转后的）→ 参数 url → 按 ref / page 从会话缓存里找回。"""
    if isinstance(raw, dict) and raw.get("url"):
        return _s(raw["url"])
    if args.get("url"):
        return _s(args["url"])
    key = str(args.get("page") or args.get("ref") or "").strip()  # 同 web_tools._resolve：page 优先，r1 / p1 两种都可能填在任一个里
    if sess is not None and key:
        if key in getattr(sess, "pages", {}):
            return _s(sess.pages[key].get("url"))
        if key in getattr(sess, "refs", {}):
            return _s(sess.refs[key])
    return ""


def step(name: str, args: dict | None, raw: Any = None, sess: Any = None) -> dict | None:
    """工具不是联网搜索 / 打开网页就回 None。raw = 工具原始返回（完成时才有）；sess = browser.web_tools 的会话缓存。"""
    args = args if isinstance(args, dict) else {}
    if name in SEARCH:
        out: dict = {"kind": "search", "query": _s(args.get("query") or args.get("q"))}
        if isinstance(raw, dict) and isinstance(raw.get("results"), list):
            out["sources"] = [{"title": _s(r.get("title"), TITLE_MAX), "url": _s(r.get("url"))}
                              for r in raw["results"] if isinstance(r, dict) and r.get("url")][:SOURCES]
    elif name in OPEN or name in FIND:
        out = {"kind": "open" if name in OPEN else "find"}
        url = _url(args, raw, sess)
        if url:
            out["url"] = url
        if isinstance(raw, dict) and raw.get("title"):
            out["title"] = _s(raw["title"])
    else:
        return None
    if isinstance(raw, dict) and raw.get("error"):
        out["error"] = _s(raw["error"], ERR_MAX)
    elif isinstance(raw, dict) and out["kind"] == "open" and isinstance(code := raw.get("status"), int) and (code >= 400 or not str(raw.get("text") or "").strip()):
        out["error"] = f"HTTP {code}" if code >= 400 else "正文是空的"  # 403 拦截页、空页：端上列进「没打开」，不算看过
    return out


def session_of(app: Any, sid: str) -> Any:
    """已有的会话缓存（不新建、不挪 LRU 顺序）；没有就 None。"""
    store = getattr(app, "__dict__", {}).get("_web_tools_sessions")
    return store.get(sid) if store else None
