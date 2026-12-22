# bing 兜底与 web_fetch 出口代理回退（httpx.MockTransport，不联网）：结果页解析（ck/a 跳转还原、去重、非 http 丢弃）；
# grok 挂时 bing 接住（线上 0.3.9.1 晚报：grok 排队超时，全部失败）；bing 直连不通改走代理、两条都不通报清楚；
# web_fetch 直连连不上改走代理、本机地址不走代理、没代理照常抛错。
# 跑：uv run pytest tests/test_web_search_bing.py
import base64
import sys
from types import SimpleNamespace

import httpx
import pytest

from pam.tools.web import backend as web
from pam.conf.config import load_config
from pam.tools.web.search_providers.bing import BingProvider, parse_results, real_url

PROXY = "socks5h://127.0.0.1:18830"


def ck(target: str) -> str:
    u = "a1" + base64.urlsafe_b64encode(target.encode()).decode().rstrip("=")
    return f"https://www.bing.com/ck/a?!&amp;&amp;p=abc&amp;u={u}&amp;ntb=1"


PAGE = f"""<html><body><ol id="b_results">
<li class="b_algo" data-id iid=SERP.1><div class="b_tpcn"><a href="https://x.example/">icon</a></div>
<h2><a target="_blank" href="https://aidaily.fyi/zh/t/openai" h="ID=SERP,1"><strong>OpenAI</strong> 最新动态 &#183; AI 日报</a></h2>
<div class="b_caption"><p class="b_lineclamp2">1 天前&ensp;&#0183;&ensp;OpenAI 是一家   开发 <strong>ChatGPT</strong> 的公司</p></div></li>
<li class="b_algo"><h2><a href="{ck('https://github.com/openai/')}">OpenAI · GitHub</a></h2><p>repos</p></li>
<li class="b_algo"><h2><a href="https://aidaily.fyi/zh/t/openai">重复</a></h2></li>
<li class="b_algo"><h2><a href="javascript:void(0)">坏链接</a></h2></li>
<li class="b_algo"><h2><a href="https://third.example/p">Third</a></h2></li>
</ol></body></html>"""


@pytest.fixture
def net(monkeypatch):
    """httpx.AsyncClient 换成 MockTransport；handler(req, proxy) 决定怎么回，proxy 是这个 client 建时传的出口代理。"""
    st = SimpleNamespace(calls=[], handler=lambda req, proxy: httpx.Response(200, text=PAGE))

    class Client(httpx.AsyncClient):
        def __init__(self, **kw):
            proxy = kw.pop("proxy", None)

            async def dispatch(req):
                st.calls.append((req.url.host, proxy))
                return st.handler(req, proxy)

            super().__init__(**{**kw, "transport": httpx.MockTransport(dispatch)})

    monkeypatch.setattr(httpx, "AsyncClient", Client)
    return st


def refuse(req):
    raise httpx.ConnectError("connection reset", request=req)


def test_parse_results():
    rs = parse_results(PAGE, 8)
    assert [r.url for r in rs] == ["https://aidaily.fyi/zh/t/openai", "https://github.com/openai/", "https://third.example/p"]
    assert rs[0].title == "OpenAI 最新动态 · AI 日报" and rs[0].snippet.endswith("OpenAI 是一家 开发 ChatGPT 的公司")
    assert [r.rank for r in rs] == [0, 1, 2] and {r.source for r in rs} == {"bing"} and rs[2].snippet == ""
    assert [r.url for r in parse_results(PAGE, 2)] == ["https://aidaily.fyi/zh/t/openai", "https://github.com/openai/"]
    assert parse_results("<html>验证页</html>", 8) == []
    assert real_url("https://example.com/a?u=a1xx") == "https://example.com/a?u=a1xx"


async def test_grok_down_bing_answers(tmp_path, net, caplog):
    caplog.set_level("INFO", logger="pam.web")
    cfg = load_config(tmp_path / "pam")
    assert cfg.search_backends == ["grok", "searxng", "tavily", "brave", "bing"]  # 默认 5 个；没配的后端零开销跳过
    p = tmp_path / "grok.py"
    p.write_text('import sys; print("grok-public-web-search: job_id=x; status=queued; completed_attempts=0", file=sys.stderr); sys.exit(4)\n')
    cfg.search_script, cfg.search_python = p, sys.executable
    r = await web.web_search(cfg, "OpenAI latest news", 5)
    assert [x["url"] for x in r["results"]][:2] == ["https://aidaily.fyi/zh/t/openai", "https://github.com/openai/"]
    assert r["answer"] == "" and r["xposts"] == []
    assert "grok 失败" in caplog.text and "没有兜底" not in caplog.text
    # bing 和 grok 同时发，不再请求 duckduckgo；bing 另把关键实体 OpenAI 单独搜一条；grok 失败后进冷却
    assert sorted(net.calls) == [("www.bing.com", None), ("www.bing.com", None)]
    assert web.cooling_left(cfg, "grok") > 0 and web.cooling_left(cfg, "bing") == 0


async def test_bing_direct_fails_then_proxy(net):
    net.handler = lambda req, proxy: httpx.Response(200, text=PAGE) if proxy else refuse(req)
    out = await BingProvider(timeout_s=10, proxy=PROXY).search("q", 8)
    assert len(out.results) == 3 and net.calls == [("www.bing.com", None), ("www.bing.com", PROXY)]

    net.calls.clear()
    net.handler = lambda req, proxy: httpx.Response(202, text="anomaly") if proxy else httpx.Response(200, text="<html>空</html>")
    with pytest.raises(RuntimeError) as e:
        await BingProvider(timeout_s=10, proxy=PROXY).search("q", 8)
    assert "直连结果页没解析到结果" in str(e.value) and "经出口代理 RuntimeError: HTTP 202" in str(e.value)

    net.calls.clear()
    net.handler = lambda req, proxy: refuse(req)
    with pytest.raises(RuntimeError, match="直连 ConnectError"):
        await BingProvider(timeout_s=10).search("q", 8)
    assert net.calls == [("www.bing.com", None)]  # 没配代理只试直连


async def test_web_fetch_falls_back_to_proxy(net):
    html = "<html><head><title>一手来源</title></head><body><p>正文</p></body></html>"
    net.handler = lambda req, proxy: httpx.Response(200, text=html, headers={"content-type": "text/html"}) if proxy else refuse(req)
    r = await web.web_fetch("https://openai.com/index/x", proxy=PROXY)
    assert r["title"] == "一手来源" and r["text"].endswith("正文") and net.calls == [("openai.com", None), ("openai.com", PROXY)]

    net.calls.clear()
    with pytest.raises(httpx.ConnectError):
        await web.web_fetch("https://openai.com/index/x")  # 没代理：照旧抛直连的错
    with pytest.raises(web.FetchBlocked):
        await web.web_fetch("http://192.168.1.5/a", proxy=PROXY)  # 内网地址不读（sec T-045），也不走代理
    assert net.calls == [("openai.com", None)]

    net.handler = lambda req, proxy: refuse(req)
    with pytest.raises(RuntimeError, match="直连 ConnectError.*经出口代理 ConnectError"):
        await web.web_fetch("https://openai.com/index/x", proxy=PROXY)
