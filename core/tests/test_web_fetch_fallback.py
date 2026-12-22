# web_fetch 打不开一手来源时（0.3.9.1 MVP M5：daheng 出网连不上 reddit / hackmd，每次干等 30 秒、失败后也不换浏览器）：
# 连接超时缩到 8 秒；出网失败的错误里让模型改用 browser.browse；同一站点这一轮连续失败 2 次后不再发请求；正文为空也提示；
# 工具描述和系统提示里要求没读到的来源不能当成读过。全部 monkeypatch，不联网。
# 跑：python -m pytest tests/test_web_fetch_fallback.py
import httpx
import pytest

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

from pam.tools.web import backend as web
from pam.tools.web import tool as web_tools
from pam.base.tool_api import ToolContext

class Calls(list):
    down: set


@pytest.fixture
def fake_net(monkeypatch):
    calls = Calls()
    calls.down = {"reddit.com", "hackmd.io"}  # 服务器出网连不上的站点

    async def fake_fetch(url, max_chars=8000, timeout_s=20, proxy=None):
        calls.append(url)
        if web_tools._site(url) in calls.down:
            raise httpx.ConnectTimeout("")
        body = "" if "empty" in url else "正文内容"
        return {"url": url, "status": 200, "title": "t", "text": body, "truncated": False}

    monkeypatch.setattr(web_tools, "web_fetch", fake_fetch)
    return calls


def open_(app, ctx, url):
    a = {"action": "open", "url": url}
    tool = "web_fetch"
    t = app.tools.get(tool, a) if hasattr(app.tools, "resolve") else app.tools.get(tool)
    return t.handler(app, ctx, a)


async def test_connect_timeout_is_short(monkeypatch):
    seen = {}

    class FakeClient:
        def __init__(self, **kw):
            seen.update(kw)

        async def __aenter__(self):
            raise httpx.ConnectTimeout("")

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(web.httpx, "AsyncClient", FakeClient)
    with pytest.raises(httpx.ConnectTimeout):
        await web.web_fetch("https://www.reddit.com/r/x")
    t = seen["timeout"]
    assert t.connect == 8 and t.read == 20


async def test_network_failure_tells_model_to_use_browser(app, fake_net):
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    r = await open_(app, ctx, "https://www.reddit.com/r/LocalLLaMA/comments/1")
    assert "ConnectTimeout" in r["error"] and "browser.browse" in r["error"] and "不能当成读过" in r["error"]
    assert len(fake_net) == 1


async def test_same_site_skipped_after_two_failures_this_turn(app, fake_net):
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    await open_(app, ctx, "https://www.reddit.com/r/a")
    await open_(app, ctx, "https://old.reddit.com/r/b")  # 子域名不同也是同一站点
    r = await open_(app, ctx, "https://www.reddit.com/r/c")
    assert len(fake_net) == 2  # 第三次没再发请求，不再干等
    assert "没有再发请求" in r["error"] and "browser.browse" in r["error"]
    ok = await open_(app, ctx, "https://example.com/a")  # 别的站点照常
    assert ok["text"] == "正文内容" and "note" not in ok
    # 下一轮（新的 ctx.turn）重新给机会
    await open_(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "https://www.reddit.com/r/d")
    assert len(fake_net) == 4


async def test_success_resets_consecutive_count(app, fake_net):
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    await open_(app, ctx, "https://hackmd.io/a")       # 失败 1 次
    fake_net.down.discard("hackmd.io")
    assert (await open_(app, ctx, "https://hackmd.io/b"))["text"] == "正文内容"  # 中间成功：计数清零
    fake_net.down.add("hackmd.io")
    await open_(app, ctx, "https://hackmd.io/c")       # 重新数：1
    r = await open_(app, ctx, "https://hackmd.io/d")   # 2，仍然真的去试
    assert "ConnectTimeout" in r["error"] and len(fake_net) == 4
    await open_(app, ctx, "https://hackmd.io/e")       # 连续 2 次之后才跳过
    assert len(fake_net) == 4


async def test_empty_body_is_not_a_read(app, fake_net):
    r = await open_(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "https://blog.51cto.com/empty/1")
    assert r["status"] == 200 and r["text"] == ""
    assert "正文是空的" in r["note"] and "browser.browse" in r["note"]


def test_site_grouping():
    assert web_tools._site("https://old.reddit.com/r/x") == "reddit.com"
    assert web_tools._site("https://www.bbc.co.uk/news") == "bbc.co.uk"
    assert web_tools._site("https://hackmd.io/@a/b") == "hackmd.io"
