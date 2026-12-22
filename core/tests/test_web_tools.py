# web_search / web_fetch（pam.tools.web.tool）：搜索结果带 ref；open 用 ref、分页 next_offset、缓存不重复抓；find 纯文本与正则；
# cite 精确命中给 cite_url、找不到给 candidates；旧名 browser.open 不带 action 照常执行；chat 下发新名不下发旧名。全部 monkeypatch，不联网。
# 跑：python -m pytest tests/test_web_tools.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import pytest

from pam.tools.web import tool as web_tools
from pam.base.tool_api import ToolContext, wire_name

PAGE = "\n".join([
    "第一行：欢迎来到示例站点",
    "Apple pricing starts at 999 dollars for the base model today",
    "第三行：库存信息以官网为准",
    "第四行：Contact us at sales@example.com",
    "最后一行：版权所有",
])


@pytest.fixture
def fake_web(monkeypatch):
    calls = {"fetch": [], "search": []}

    async def fake_fetch(url, max_chars=8000, timeout_s=30, proxy=None):
        calls["fetch"].append((url, max_chars))
        calls.setdefault("proxy", []).append(proxy)
        text = PAGE if "long" not in url else "x" * 25000
        return {"url": url, "status": 200, "title": "示例", "text": text[:max_chars], "truncated": len(text) > max_chars}

    async def fake_search(cfg, query, max_results=None):
        calls["search"].append(query)
        return {"query": query, "answer": "答" * 1000, "xposts": [{"n": i} for i in range(5)], "results": [
            {"title": "一", "url": "https://example.com/a", "snippet": "s" * 900, "published": ""},
            {"title": "二", "url": "https://example.com/long", "snippet": "b", "published": "2026-10-01"}]}

    monkeypatch.setattr(web_tools, "web_fetch", fake_fetch)
    monkeypatch.setattr(web_tools, "web_search", fake_search)
    return calls


def run(app, tool, sid="main", **a):
    t = app.tools.get(tool, a) if hasattr(app.tools, "resolve") else app.tools.get(tool)
    assert t is not None, tool
    return t.handler(app, ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), a)


async def test_search_refs_and_open_by_ref(app, fake_web):
    r = await run(app, "web_search", query="q")
    assert [x["ref"] for x in r["results"]] == ["r1", "r2"]
    assert len(r["answer"]) == 800 and len(r["results"][0]["snippet"]) == 400 and len(r["xposts"]) == 3
    again = await run(app, "web_search", query="q2")
    assert [x["ref"] for x in again["results"]] == ["r1", "r2"]  # 同一 url 沿用原 ref

    o = await run(app, "web_fetch", action="open", ref="r2", max_chars=20000)  # 超过单页上限 9000 按 9000 给
    assert o["url"] == "https://example.com/long" and o["page"] == "p1"
    assert o["offset"] == 0 and o["next_offset"] == 9000 and o["truncated"] is True and len(o["text"]) == 9000
    o2 = await run(app, "web_fetch", action="open", page="p1", offset=o["next_offset"], max_chars=9000)
    o3 = await run(app, "web_fetch", action="open", ref="p1", offset=o2["next_offset"], max_chars=9000)
    assert o2["next_offset"] == 18000 and o3["next_offset"] is None and o3["truncated"] is False and len(o3["text"]) == 7000
    assert len(fake_web["fetch"]) == 1  # 分页走缓存
    assert fake_web["proxy"] == [app.cfg.egress_proxy]  # 抓页带上 [llm] egress_proxy，直连不通时回退

    # ref 按会话记：别的会话认不出
    other = await run(app, "web_fetch", sid="other", action="open", ref="r1")
    assert "error" in other
    bad = await run(app, "web_fetch", action="open", url="file:///etc/passwd")
    assert "error" in bad and not any(u.startswith("file:") for u, _ in fake_web["fetch"])


async def test_find_text_and_regex(app, fake_web):
    r = await run(app, "web_fetch", action="find", url="https://example.com/a", pattern="APPLE")
    assert r["total"] == 1 and r["matches"][0]["line"] == 2
    assert "第一行" in r["matches"][0]["text"] and "第三行" in r["matches"][0]["text"]
    assert PAGE[r["matches"][0]["offset"]:].startswith("Apple")
    rx = await run(app, "web_fetch", action="find", page=r["page"], pattern=r"/\d+ dollars|[a-z]+@example\.com/")
    assert rx["total"] == 2 and [m["line"] for m in rx["matches"]] == [2, 4]
    one = await run(app, "web_fetch", action="find", page=r["page"], pattern="/行/", max_results=1)
    assert one["total"] == 4 and len(one["matches"]) == 1
    assert "error" in await run(app, "web_fetch", action="find", page=r["page"], pattern="/(/")
    assert len(fake_web["fetch"]) == 1


async def test_cite_found_and_candidates(app, fake_web):
    q = "Apple   pricing starts at 999 dollars for the base model today"
    r = await run(app, "web_fetch", action="cite", url="https://example.com/a#old", quote=q)
    assert r["found"] is True and r["line"] == 2 and r["snippet"].startswith("Apple pricing")
    assert r["cite_url"] == "https://example.com/a#:~:text=Apple%20pricing%20starts%20at%20999,for%20the%20base%20model%20today"
    short = await run(app, "web_fetch", action="cite", page=r["page"], quote="库存信息")
    assert short["found"] is True and short["cite_url"].endswith("#:~:text=" + web_tools._frag("库存信息"))
    miss = await run(app, "web_fetch", action="cite", page=r["page"], quote="Apple price starts at 899 dollars for base model")
    assert miss["found"] is False and 1 <= len(miss["candidates"]) <= 3 and miss["candidates"][0]["line"] == 2


async def test_old_name_without_action(app, fake_web):
    r = await run(app, "browser.open", url="https://example.com/a")
    assert r["title"] == "示例" and r["page"] == "p1" and r["next_offset"] is None
    out = await app.tool_executor.exec_tool("c1", "browser.open", {"url": "https://example.com/a"}, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "m1")
    assert out["status"] == "ok" and '"title": "示例"' in out["content"] and '"page": "p1"' in out["content"]
    assert (await run(app, "browser.search", query="q"))["results"][0]["ref"] == "r1"


def test_schemas_new_names_only(app):
    names = {s["function"]["name"] for s in app.tools.openai_schemas(audience="chat")}
    for n in ("web_search", "web_fetch"):
        assert app.tools.get(n).wire in names
    for old, new in (("browser.search", "web_search"), ("browser.open", "web_fetch")):
        if old != new:
            t = app.tools.get(old)
            # 旧名仍可调用（S1 下经 alias 解析到新工具），但旧名本身不下发 schema
            assert t is not None and wire_name(old) not in {s["function"]["name"] for s in app.tools.openai_schemas(audience="chat", app=app, ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL))}
