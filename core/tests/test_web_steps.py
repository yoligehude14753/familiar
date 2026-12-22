# 联网步骤摘要（0.3.9.1 冒烟 M6）：web_search / web_fetch 的 tool_started、tool_completed 和 chat.history.tools[] 带 web
# （搜索词、实际打开的网址和标题、没打开的原因），按 ref 打开的由 Core 换成网址；其他工具不带。
from __future__ import annotations

import asyncio
import json

from pam.tools.web import steps as websteps
from pam.tools.web import tool as web_tools
from pam.entry.rpc import Rpc


def rpc(app):
    return Rpc(app, lambda coro: asyncio.ensure_future(coro))


def test_step_shapes():
    assert websteps.step("web_search", {"query": "日本 人口"}) == {"kind": "search", "query": "日本 人口"}
    assert websteps.step("web_fetch.open", {"url": "https://a.example/x"}) == {"kind": "open", "url": "https://a.example/x"}
    done = websteps.step("web_fetch.open", {"ref": "r1"}, {"url": "https://a.example/final", "title": "A"})
    assert done == {"kind": "open", "url": "https://a.example/final", "title": "A"}
    bad = websteps.step("web_fetch.open", {"url": "https://b.example"}, {"error": "抓取失败：ConnectError: " + "x" * 300})
    assert bad["url"] == "https://b.example" and bad["error"].startswith("抓取失败") and len(bad["error"]) == websteps.ERR_MAX
    assert websteps.step("web_fetch.find", {"page": "p1", "pattern": "x"}) == {"kind": "find"}
    assert websteps.step("cron.list", {}) is None and websteps.step("file.read", {"path": "a"}, {"url": "x"}) is None


def test_ref_and_page_resolve_from_session():
    s = web_tools._Sess()
    s.refs["r2"] = "https://r.example/2"
    s.pages["p1"] = {"url": "https://p.example/1"}
    assert websteps.step("web_fetch.open", {"ref": "r2"}, sess=s)["url"] == "https://r.example/2"
    assert websteps.step("web_fetch.find", {"page": "p1", "pattern": "a"}, sess=s)["url"] == "https://p.example/1"
    assert websteps.step("web_fetch.open", {"ref": "p1"}, sess=s)["url"] == "https://p.example/1"
    assert "url" not in websteps.step("web_fetch.open", {"ref": "r9"}, sess=s)


async def test_events_and_history_carry_web(app, fake_llm, monkeypatch):
    async def search(cfg, q, n=None):
        return {"results": [{"title": "A", "url": "https://a.example/1", "snippet": "a"},
                            {"title": "B", "url": "https://b.example/2", "snippet": "b"}]}

    async def fetch(url, max_chars=None, proxy=None):
        if "b.example" in url:
            raise RuntimeError("连接被重置")
        return {"url": url + "?final", "status": 200, "title": "A 页", "text": "正文"}

    monkeypatch.setattr(web_tools, "web_search", search)
    monkeypatch.setattr(web_tools, "web_fetch", fetch)
    seen: list[tuple[str, dict]] = []
    app.bus.observe(lambda ev: seen.append((ev["event"], ev["payload"])) if ev["event"].startswith("delta.tool_") else None)
    fake_llm.push({"text": "", "tool_calls": [("web_search", {"query": "测试 新闻"})]},
                  {"text": "", "tool_calls": [("web_fetch", {"action": "open", "ref": "r1"}), ("web_fetch", {"action": "open", "ref": "r2"})]},
                  {"text": "", "tool_calls": [("cron.list", {})]},
                  "查好了")
    r = rpc(app)
    await r.call("chat.stream", {"text": "帮我查一下新闻"})
    await asyncio.wait({app.agent.turns.task("main")})

    started = [p.get("web") for t, p in seen if t == "delta.tool_started"]
    done = [p.get("web") for t, p in seen if t == "delta.tool_completed"]
    assert started == [{"kind": "search", "query": "测试 新闻"}, {"kind": "open", "url": "https://a.example/1"},
                       {"kind": "open", "url": "https://b.example/2"}, None]
    assert done[0] == {"kind": "search", "query": "测试 新闻",  # 完成时带来源清单（前几条结果的标题和网址）
                       "sources": [{"title": "A", "url": "https://a.example/1"}, {"title": "B", "url": "https://b.example/2"}]}
    assert done[1] == {"kind": "open", "url": "https://a.example/1?final", "title": "A 页"}
    assert done[2]["url"] == "https://b.example/2" and "连接被重置" in done[2]["error"] and done[3] is None

    tools = (await r.call("chat.history", {}))["messages"][-1]["tools"]
    assert [t["name"] for t in tools] == ["web_search", "web_fetch.open", "web_fetch.open", "cron.list"]
    assert [t.get("web") for t in tools] == done  # 刷新后同实时一致
    assert tools[2]["status"] == "error"


async def test_history_of_old_rows_falls_back_to_args(app, fake_llm, monkeypatch):
    """0.3.9.2 之前入库的结果行 meta 里没有 web：从参数现算出搜索词 / 网址，失败的标 error。"""
    async def search(cfg, q, n=None):
        raise RuntimeError("搜索后端都不可用")

    monkeypatch.setattr(web_tools, "web_search", search)
    fake_llm.push({"text": "", "tool_calls": [("web_search", {"query": "旧记录"})]}, "好")
    r = rpc(app)
    await r.call("chat.stream", {"text": "搜一下"})
    await asyncio.wait({app.agent.turns.task("main")})
    with app.db.write() as c:
        for row in c.execute("SELECT message_id, meta FROM messages WHERE role='tool'").fetchall():
            m = json.loads(row["meta"] or "{}")
            m.pop("web", None)
            c.execute("UPDATE messages SET meta=? WHERE message_id=?", (json.dumps(m), row["message_id"]))
    tools = (await r.call("chat.history", {}))["messages"][-1]["tools"]
    assert tools[0]["web"] == {"kind": "search", "query": "旧记录", "error": "error"}
