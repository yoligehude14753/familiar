# 联网搜索提速与相关性（0.3.9.2 Mac 第三轮 N7 / T8）：grok 公共服务排队不动时 8 秒内放弃、失败后熔断冷却（连续失败翻倍、限流冷却更久、全在冷却照样试）、
# 后端同时发（最靠前的先回就用，靠后的够数时最多等到 prefer_wait_s）；关键词后端（bing）
# 结果按搜索词过滤（用 daheng 实测回来的无关结果做样本），全被滤掉时给 note；列表页给可点的 items、
# 反复开同一列表页提醒；抓不到时把云浏览器载进会话；搜索完成事件带来源清单。全部用假脚本 / MockTransport，不联网。
# 跑：uv run pytest tests/test_search_race.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import sys
import time
from types import SimpleNamespace

import httpx
import pytest

from pam.tools.web import backend as web
from pam.tools.web import steps as websteps
from pam.tools.web import tool as web_tools
from pam.conf.config import load_config
from pam.tools.web.search_providers import relevance
from pam.tools.web.search_providers.base import SearchResult
from pam.tools.web.search_providers.grok import GrokProvider
from pam.base.tool_api import ToolContext

GROK_STALL = """
import sys, time
print("grok-public-web-search: job_id=searchjob_x; polling existing job; resume with --job-id searchjob_x", file=sys.stderr, flush=True)
print("grok-public-web-search: job_id=searchjob_x; status=queued; completed_attempts=0", file=sys.stderr, flush=True)
time.sleep(30)
"""
GROK_RUNNING_SLOW = """
import json, sys, time
print("grok-public-web-search: job_id=searchjob_x; status=running; completed_attempts=0", file=sys.stderr, flush=True)
time.sleep({delay})
q = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--query=")), None) or sys.argv[sys.argv.index("--query") + 1]
print(json.dumps({{"answer": "grok answer", "webSearchResults": [{{"title": "Grok " + q, "url": "https://g.example/1", "preview": q}}], "xposts": []}}))
"""
GROK_MARK = """
import pathlib, sys
pathlib.Path(sys.argv[0]).with_suffix(".ran").write_text("x")
print("boom", file=sys.stderr); sys.exit(3)
"""


def bing_page(items):
    rows = "".join(f'<li class="b_algo"><h2><a href="{u}">{t}</a></h2><p>{s}</p></li>' for t, u, s in items)
    return f"<html><body><ol>{rows}</ol></body></html>"




@pytest.fixture
def cfg(tmp_path):
    c = load_config(tmp_path / "pam")
    c.search_python = sys.executable
    c.egress_proxy = ""
    return c


def script(cfg, tmp_path, src):
    p = tmp_path / "grok_search.py"
    p.write_text(src)
    cfg.search_script = p
    return p


@pytest.fixture
def net(monkeypatch):
    """bing 的 httpx.AsyncClient 换成 MockTransport；handler(req) 决定怎么回，按 host 记请求。"""
    st = SimpleNamespace(calls=[], handler=lambda req: httpx.Response(404))

    async def dispatch(req):
        st.calls.append(req.url.host)
        r = st.handler(req)
        return await r if hasattr(r, "__await__") else r

    class Client(httpx.AsyncClient):
        def __init__(self, **kw):
            kw.pop("proxy", None)
            super().__init__(**{**kw, "transport": httpx.MockTransport(dispatch)})

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    return st


# ---------- grok：排队不动就放弃 ----------
async def test_grok_stalled_queue_gives_up_fast(tmp_path):
    p = tmp_path / "s.py"
    p.write_text(GROK_STALL)
    t = time.monotonic()
    with pytest.raises(TimeoutError, match="排队"):
        await GrokProvider(p, sys.executable, timeout_s=20, queue_timeout_s=0.8).search("q", 3)
    # 只证明「没等满 timeout_s=20」：队列窗口 0.8s 就抛。上界放到 15s 是因为整套测试跑在 xdist 上，
    # 起一个 python 子进程本身就可能被负载拖到几秒（5s 的老上界在 128 并发下会假红）。
    assert time.monotonic() - t < 15


async def test_grok_running_is_not_cut_by_queue_timeout(tmp_path):
    p = tmp_path / "s.py"
    p.write_text(GROK_RUNNING_SLOW.format(delay=1.2))
    out = await GrokProvider(p, sys.executable, timeout_s=20, queue_timeout_s=0.5).search("hello", 3)
    assert out.results[0].url == "https://g.example/1"


# ---------- race ----------
async def test_race_returns_fallback_without_waiting_for_slow_grok(cfg, tmp_path, net):
    script(cfg, tmp_path, GROK_RUNNING_SLOW.format(delay=8))
    cfg.search_backends = ["grok", "bing"]
    cfg.search_prefer_wait_s = 0.5
    net.handler = lambda req: httpx.Response(200, text=bing_page([(f"llama-swap 教程 {i}", f"https://b.example/{i}", "llama-swap 配置") for i in range(4)]))
    t = time.monotonic()
    r = await web.web_search(cfg, "llama-swap", 5)
    assert time.monotonic() - t < 4
    assert r["backends"] == ["bing"] and r["results"][0]["url"].startswith("https://b.example/")
    assert web.cooling_left(cfg, "grok") == 0  # 只是被抢先，不算 grok 失败


async def test_race_waits_for_primary_within_prefer_wait_and_merges(cfg, tmp_path, net):
    script(cfg, tmp_path, GROK_RUNNING_SLOW.format(delay=0.6))
    cfg.search_backends = ["grok", "bing"]
    cfg.search_prefer_wait_s = 10
    net.handler = lambda req: httpx.Response(200, text=bing_page([(f"hello world {i}", f"https://b.example/{i}", "hello") for i in range(4)]))
    r = await web.web_search(cfg, "hello", 5)
    assert r["backends"] == ["grok", "bing"] and r["answer"] == "grok answer"
    assert r["results"][0]["url"] == "https://g.example/1" and "note" not in r  # grok 排第一；有主搜索结果时不提示兜底


async def test_primary_first_cancels_rest(cfg, tmp_path, net):
    script(cfg, tmp_path, GROK_RUNNING_SLOW.format(delay=0))

    async def slow(req):
        import asyncio
        await asyncio.sleep(5)
        return httpx.Response(200, text=bing_page([("x", "https://b.example/x", "")]))

    net.handler = slow
    cfg.search_backends = ["grok", "bing"]
    t = time.monotonic()
    r = await web.web_search(cfg, "hello", 5)
    assert r["backends"] == ["grok"] and time.monotonic() - t < 4


# ---------- 熔断 ----------
async def test_failed_backend_cools_down_and_doubles(cfg, tmp_path, net):
    marker = script(cfg, tmp_path, GROK_MARK).with_suffix(".ran")
    cfg.search_backends = ["grok", "bing"]
    cfg.search_cooldown_s, cfg.search_cooldown_max_s = 60, 900
    net.handler = lambda req: httpx.Response(200, text=bing_page([("hello a", "https://b.example/a", "hello"), ("hello b", "https://b.example/b", "hello"),
                                                                   ("hello c", "https://b.example/c", "hello")]))
    await web.web_search(cfg, "hello", 5)
    assert marker.exists() and 55 < web.cooling_left(cfg, "grok") <= 60
    marker.unlink()
    r = await web.web_search(cfg, "hello", 5)  # 冷却中：不再起 grok 脚本
    assert not marker.exists() and r["backends"] == ["bing"]
    web._health(cfg)["grok"]["until"] = 0  # 冷却到期再失败：翻倍
    await web.web_search(cfg, "hello", 5)
    assert marker.exists() and 115 < web.cooling_left(cfg, "grok") <= 120


async def test_all_cooling_still_tries(cfg, tmp_path, net):
    script(cfg, tmp_path, GROK_RUNNING_SLOW.format(delay=0))
    cfg.search_backends = ["grok"]
    web._mark_fail(cfg, "grok")
    r = await web.web_search(cfg, "hello", 5)
    assert r["results"][0]["url"] == "https://g.example/1" and web.cooling_left(cfg, "grok") == 0  # 成功清掉熔断


async def test_rate_limited_backend_cools_long(cfg, net, monkeypatch):
    """后端抛 RateLimited（HTTP 202 验证页、429）：按 rate_limit_cooldown_s 冷却，不按普通失败的 60 秒起步递增。"""
    from pam.tools.web.search_providers import RateLimited
    from pam.tools.web.search_providers.grok import GrokProvider

    async def limited(self, query, max_results):
        raise RateLimited("HTTP 429 限流验证页")

    monkeypatch.setattr(GrokProvider, "search", limited)
    cfg.search_backends = ["grok", "bing"]
    cfg.search_script = __file__  # 脚本存在即可（search 已被换掉）
    cfg.search_rate_limit_cooldown_s = 1800
    net.handler = lambda req: httpx.Response(200, text=bing_page([("hello a", "https://b.example/a", "hello")]))
    r = await web.web_search(cfg, "hello", 5)
    assert r["backends"] == ["bing"] and web.cooling_left(cfg, "grok") > 1700


# ---------- 相关性 ----------
def R(title, url, snippet=""):
    return SearchResult(url=url, title=title, snippet=snippet, source="bing", rank=0)


def test_relevance_drops_unrelated_results_seen_on_daheng():
    # 0.3.9.2 N7 / daheng 实测：直连 cn.bing 回抖音小说，经代理回爱马仕官网
    rs = [R("《寒月 貌美 》后续2大结局来咯", "https://www.douyin.com/note/7706083064874766783"),
          R("The official Hermes online store | Hermès USA", "https://www.hermes.com/us/en/"),
          R("Hermes AI Agent by Nous Research | Official Site", "https://hermes-agent.nousresearch.com/"),
          R("Local Models | Hermes Agent", "https://hermes-agent.nousresearch.com/docs/local", "run tool calling with a local model")]
    kept, dropped = relevance.filter_results(rs, "hermes-agent tool calling local model")
    assert [r.url for r in kept] == ["https://hermes-agent.nousresearch.com/docs/local", "https://hermes-agent.nousresearch.com/"] and dropped == 2
    rs = [R("一文读懂 LLaMA - 知乎", "https://zhuanlan.zhihu.com/p/1930326295067199098"), R("Llama · Your AI, on your computer", "https://llama.app/"),
          R("本地多模型切换利器—— Llama-Swap 全攻略-CSDN博客", "https://blog.csdn.net/x/article/details/1"),
          R("GitHub - mostlygeek/ llama-swap : Reliable model swapping", "https://github.com/mostlygeek/llama-swap")]
    kept, _ = relevance.filter_results(rs, "llama-swap 本地模型切换 踩坑")
    assert [r.url for r in kept] == ["https://blog.csdn.net/x/article/details/1", "https://github.com/mostlygeek/llama-swap"]
    rs = [R("Welcome to Python .org", "https://www.python.org/"), R("Python Release Python 3.14 .0 | Python.org", "https://www.python.org/downloads/release/python-3140/"),
          R("Python 3.14 有什么新变化", "https://docs.python.org/zh-cn/3.14/whatsnew/3.14.html")]
    kept, _ = relevance.filter_results(rs, "Python 3.14 发布 新特性")
    assert sorted(r.url for r in kept) == ["https://docs.python.org/zh-cn/3.14/whatsnew/3.14.html", "https://www.python.org/downloads/release/python-3140/"]


def test_relevance_variants_and_noop():
    assert relevance.variants("llama-swap 本地模型切换 踩坑") == ["llama-swap 本地模型切换 踩坑", "llama-swap"]
    assert relevance.variants("Python 3.14 发布 新特性") == ["Python 3.14 发布 新特性", "Python3.14"]
    assert relevance.variants("site:reddit.com hermes-agent") == ["site:reddit.com hermes-agent"]  # 有运算符照原样
    assert relevance.variants("天气") == ["天气"]
    rs = [R("a", "https://a.example/")]
    assert relevance.filter_results(rs, "q") == (rs, 0)  # 没有可用的词：不过滤


async def test_all_filtered_gives_note_not_junk(cfg, net):
    cfg.search_backends = ["bing"]
    net.handler = lambda req: httpx.Response(200, text=bing_page([("best（英语单词）_百度百科", "https://baike.baidu.com/item/best", "")]))
    r = await web.web_search(cfg, "hermes-agent tool calling", 5)
    assert r["results"] == [] and "对不上" in r["note"]


async def test_keyword_only_results_carry_note(cfg, net):
    cfg.search_backends = ["bing"]
    net.handler = lambda req: httpx.Response(200, text=bing_page([("llama-swap 教程", "https://b.example/1", "llama-swap")]))
    r = await web.web_search(cfg, "llama-swap", 5)
    assert r["results"] and "关键词兜底" in r["note"] and "一个具体名字" in r["note"]


# ---------- 列表页、云浏览器、来源清单 ----------
GH_LIST = ('<html><title>Issues · ollama/ollama</title><body><script type="application/json">'
           '{"issue":{"number":19524,"title":"[Bug] Qwen3 fail native tool calling"}},{"issue":{"number":19492,"title":"Responses API truncates \\"input\\""}},'
           '{"issue":{"number":19616,"title":"OLLAMA_LOAD_TIMEOUT too short"}}</script></body></html>')


def test_github_list_page_items_from_embedded_json():
    links = web.page_links(GH_LIST, "https://github.com/ollama/ollama/issues?q=bug")
    s = web_tools._Sess()
    items = web_tools._list_items(s, "https://github.com/ollama/ollama/issues?q=bug", links)
    assert [i["url"] for i in items] == ["https://github.com/ollama/ollama/issues/19524", "https://github.com/ollama/ollama/issues/19492",
                                         "https://github.com/ollama/ollama/issues/19616"]
    assert items[1]["title"] == '#19492 Responses API truncates "input"' and s.refs[items[0]["ref"]] == items[0]["url"]
    assert web_tools._list_items(s, "https://github.com/ollama/ollama/issues/19524", links) == []  # 本身是条目页


def test_reddit_list_page_items_from_anchors():
    page = "".join(f'<a href="/r/LocalLLaMA/comments/abc{i}/title_{i}/">Thread about local agents {i}</a>' for i in range(4)) + '<a href="/r/LocalLLaMA/top/">Top</a>'
    links = web.page_links(page, "https://www.reddit.com/r/LocalLLaMA/")
    items = web_tools._list_items(web_tools._Sess(), "https://www.reddit.com/r/LocalLLaMA/", links)
    assert len(items) == 4 and all("/comments/" in i["url"] for i in items)


def open_(app, ctx, url):
    a = {"action": "open", "url": url}
    return app.tools.get("web_fetch", a).handler(app, ctx, a)


async def test_open_list_page_gives_items_and_warns_on_repeats(app, monkeypatch):
    async def fake_fetch(url, max_chars=8000, timeout_s=20, proxy=None):
        return {"url": url, "status": 200, "title": "Issues", "text": "列表", "truncated": False,
                "links": web.page_links(GH_LIST, url)}

    monkeypatch.setattr(web_tools, "web_fetch", fake_fetch)
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    r = await open_(app, ctx, "https://github.com/ollama/ollama/issues?q=bug")
    assert len(r["items"]) == 3 and "列表页" in r["note"] and "已经开了" not in r["note"]
    r = await open_(app, ctx, "https://github.com/ollama/ollama/issues?q=tool+calling")
    assert "已经开了 2 个版本的这个列表页" in r["note"]
    page = await open_(app, ctx, "https://example.com/post")
    assert "items" not in page and "note" not in page


async def test_fetch_failure_loads_cloud_browser(app, monkeypatch):
    async def down(url, max_chars=8000, timeout_s=20, proxy=None):
        raise httpx.ConnectTimeout("")

    monkeypatch.setattr(web_tools, "web_fetch", down)
    t = app.tools.get("browser.browse")
    r = await open_(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "https://www.reddit.com/r/LocalLLaMA/comments/1")
    if t is None or not app.modules.enabled("browser"):
        assert "browser.browse" in r["error"] and "已经给你载上" not in r["error"]
    else:
        assert "已经给你载上" in r["error"] and t.group in app.tools.loaded(app, "main")
    sub = ToolContext(session_id="sub1", allow=frozenset({"web_search", "web_fetch"}), origin=Origin.CHAT, turn_id=NO_TURN)  # researcher 子 agent 没有浏览器：不载，提示交回
    r = await open_(app, sub, "https://www.reddit.com/r/LocalLLaMA/comments/2")
    assert "已经给你载上" not in r["error"] and "交回" in r["error"]


def test_search_step_carries_sources():
    raw = {"query": "q", "results": [{"title": "A" * 200, "url": "https://a.example/1"}, {"title": "B", "url": ""}] +
           [{"title": f"t{i}", "url": f"https://x.example/{i}"} for i in range(10)]}
    w = websteps.step("web_search", {"query": "q"}, raw)
    assert w["query"] == "q" and len(w["sources"]) == websteps.SOURCES and len(w["sources"][0]["title"]) == websteps.TITLE_MAX
    assert all(s["url"] for s in w["sources"])
    assert "sources" not in websteps.step("web_search", {"query": "q"})  # 开始时没有
