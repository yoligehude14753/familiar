# MVP T8（调研出 PPT）链路上的工具问题：目录、分类页（认不出条目规则的）web_fetch 给 links 能点进去（列表页的 items 归 fix-0393-search）、403 这类拦截算抓取失败（连续两次转云浏览器）、
# 404 不算；被拦的网页在联网步骤里列为没打开、browser.browse 不算打开（端上有浏览器卡片）；停止汇报写实际打开的网址；file.read 读 pptx 给结构不报解码错；分享链接打开 pptx 先给预览页、?download=1 给原文件。
# 全部 monkeypatch，不联网。跑：uv run pytest tests/test_fix0394_t8.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from pam.jobs import stop_report
from pam.tools.web import steps as websteps
from pam.tools.web import tool as web_tools
from pam.entry.gateway import Gateway
from pam.base.tool_api import ToolContext
from pam.tools.web.backend import page_links
from conftest import gw_tasks

# 分享链接是发给别人的：access.open_base 默认不给局域网 / tailnet 地址（http://192.168.x.x 只有同一张 Wi-Fi 里打得开），
# 所以要有一个对外入口（https 公网）；局域网地址照旧配着，用来证明它不会被拼进分享链接。
# 没有对外入口时按契约回 no_public_base、不给 /#/artifacts?a=… 和 /v1/shared/<tok> 这种裸路径。
@pytest.fixture(autouse=True)
def _lan_base(app):
    app.cfg.gw_hosts = ["127.0.0.1", "192.168.1.20"]
    app.cfg.internet_url = "https://familiar.example.org"  # 分享链接要一个对外入口：局域网地址不再当作分享地址（open_base 默认跳过 lan）

LIST_HTML = """<html><head><title>Issues · ollama/ollama</title></head><body>
<a href="/login">Sign in</a><a href="#start">跳到正文</a><a href="javascript:void(0)">x</a>
<a href="/ollama/ollama/issues/101"><span>Model unloads after 5 minutes</span></a>
<a href='https://github.com/ollama/ollama/issues/102'>OOM with 70B on 48GB</a>
<a href="/ollama/ollama/issues/103">Tool calls break with qwen template</a>
<a href="/ollama/ollama/issues/101">#101</a>
<a href="/ollama/ollama/issues?q=is%3Aopen">Open</a>
<a href="mailto:a@b.c">mail</a><a href="/site/terms">Terms</a>
</body></html>"""
CAT_HTML = """<html><body><a href="/about/">About</a><a href="/privacy/">Privacy</a>
<a href="/guides/pi-agent-local-models-ollama/">Best Local Models for PI Agent: Qwen 3.6, Gemma 4</a>
<a href="/guides/local-alternatives-claude-code-2026/">Best Local Alternatives to Claude Code in 2026</a>
</body></html>"""


async def call(app, name, sid="main", **args):
    out = await app.tool_executor.exec_tool("c", name, args, ToolContext(session_id=sid, origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    return out, json.loads(out["content"]) if out["content"].lstrip().startswith("{") else out["content"]


def run(app, tool, sid="main", ctx=None, **a):
    return app.tools.get(tool, a).handler(app, ctx or ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), a)


@pytest.fixture
def pages(monkeypatch):
    calls: list[str] = []
    table = {"https://github.com/ollama/ollama/issues": (200, "列表页正文", page_links(LIST_HTML, "https://github.com/ollama/ollama/issues")),
             "https://github.com/ollama/ollama/issues/101": (200, "详情：5 分钟后模型被卸载，设 OLLAMA_KEEP_ALIVE=-1 解决", []),
             "https://insiderllm.com/categories/agents/": (200, "分类页正文", page_links(CAT_HTML, "https://insiderllm.com/categories/agents/"))}

    async def fake_fetch(url, max_chars=8000, timeout_s=20, proxy=None, **_):
        calls.append(url)
        if "zhihu.com" in url:
            return {"url": url, "status": 403, "title": "", "text": "", "truncated": False, "links": []}
        if url not in table:
            return {"url": url, "status": 404, "title": "Not Found", "text": "Not Found", "truncated": False, "links": []}
        st, text, links = table[url]
        return {"url": url, "status": st, "title": "t", "text": text, "truncated": False, "links": links}

    monkeypatch.setattr(web_tools, "web_fetch", fake_fetch)
    return calls


async def test_list_page_items_win_and_directory_page_gives_links(app, pages):
    fetch = "web_fetch"
    o = await run(app, fetch, action="open", url="https://github.com/ollama/ollama/issues")
    assert [x["url"][-3:] for x in o["items"]] == ["101", "102", "103"] and "links" not in o  # 认得出的列表页走 items，不重复给 links
    c = await run(app, fetch, action="open", url="https://insiderllm.com/categories/agents/")
    assert "items" not in c and "点进去" in c["links_note"]
    assert c["links"][0].startswith("r") and "Best Local Models for PI Agent" in c["links"][0]
    assert not any("/about" in x or "/privacy" in x for x in c["links"])  # 站点导航不给
    ref = c["links"][0].split()[0]
    d = await run(app, fetch, action="open", ref=ref)
    assert d["url"] == "https://insiderllm.com/guides/pi-agent-local-models-ollama/"
    assert "links" not in await run(app, fetch, action="open", page=c["page"], offset=2)  # 翻页不再重复给链接


async def test_open_with_links_keeps_text_short_enough(app, monkeypatch):
    async def big(url, max_chars=8000, timeout_s=20, proxy=None, **_):
        return {"url": url, "status": 200, "title": "", "text": "字" * 20000, "truncated": False,
                "links": [{"url": f"https://ex.com/item/{i}", "text": f"第 {i} 条帖子的标题"} for i in range(200)]}

    monkeypatch.setattr(web_tools, "web_fetch", big)
    o = await run(app, "web_fetch", action="open", url="https://ex.com/list")
    assert len(o["text"]) == 7000 and o["next_offset"] == 7000 and o["truncated"]
    assert 10 < len(o["links"]) < 200 and sum(len(x) + 1 for x in o["links"]) <= 2200
    assert len(json.dumps(o, ensure_ascii=False)) < 10000  # 工具结果整体 1 万字截中间：链接不被截掉


async def test_blocked_status_counts_as_fail_but_404_does_not(app, pages):
    fetch = "web_fetch"
    ctx = ToolContext(session_id="s403", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)  # 同一轮
    a = await run(app, fetch, ctx=ctx, action="open", url="https://www.zhihu.com/question/1")
    assert "browse" in a["note"]
    await run(app, fetch, ctx=ctx, action="open", url="https://www.zhihu.com/question/2")
    n = len(pages)
    third = await run(app, fetch, ctx=ctx, action="open", url="https://www.zhihu.com/question/3")
    assert "error" in third and "browse" in third["error"] and len(pages) == n  # 连续两次被拦：不再发请求，直接让它换云浏览器
    for i in range(3):  # 猜错的网址 404：不算站点不通，github 照样能开
        await run(app, fetch, ctx=ctx, action="open", url=f"https://github.com/guess/repo{i}")
    ok = await run(app, fetch, ctx=ctx, action="open", url="https://github.com/ollama/ollama/issues/101")
    assert "error" not in ok and "OLLAMA_KEEP_ALIVE" in ok["text"]


def test_web_steps_blocked_page_failed_and_browse_not_opened():
    assert websteps.step("browser.browse", {"task_id": "new", "task": "打开 https://www.reddit.com/r/x/comments/abc/ 读评论"}) is None  # 派出只是排队，还没读到
    assert websteps.step("browser.windows", {}) is None
    blocked = websteps.step("web_fetch.open", {"url": "https://www.reddit.com/r/x"}, {"url": "https://www.reddit.com/r/x", "status": 403, "text": "blocked"})
    assert blocked["error"] == "HTTP 403"
    assert websteps.step("web_fetch.open", {"url": "https://a.com"}, {"url": "https://a.com", "status": 200, "text": " "})["error"] == "正文是空的"
    assert "error" not in websteps.step("web_fetch.open", {"url": "https://a.com"}, {"url": "https://a.com", "status": 200, "text": "正文"})
    assert "error" not in websteps.step("web_fetch.find", {"page": "p1"}, {"url": "https://a.com", "matches": []})


def test_stop_report_uses_url_actually_opened():
    typed = "https://www.marktechpost.com/2026-09-18/best-harnesses/"  # 模型拼错，站点跳转到了正确地址
    got = json.dumps({"page": "p1", "url": "https://www.marktechpost.com/2026/09/18/best-harnesses/", "status": 200}, ensure_ascii=False)
    assert stop_report.step_label("web_fetch.open", {"url": typed}, got, "zh") == "打开网页 https://www.marktechpost.com/2026/09/18/best-harnesses/"
    assert stop_report.step_label("web_fetch.open", {"url": typed}, '{"error": "抓取失败"}', "zh").endswith(typed)  # 没打开：照参数写


async def test_file_read_pptx_gives_outline(app):
    _, r = await call(app, "artifact", action="create_file", format="pptx", title="本地 Agent 选型",
                      slides=[{"title": "本地 Agent 选型", "subtitle": "给团队"}, {"title": "结论", "bullets": ["先用 A", "B 有坑"]}])
    _, got = await call(app, "file.read", path=f"outputs/本地 Agent 选型.pptx")
    assert "error" not in got and got["artifact_id"] == r["artifact_id"]
    assert [s["title"] for s in got["slides"]] == ["本地 Agent 选型", "结论"] and "B 有坑" in got["slides"][1]["text"]
    assert "artifact.edit" in got["note"]


@pytest.fixture
async def gateway_client(app):
    gateway = Gateway(app)
    async with TestClient(TestServer(gateway.make_app())) as client:
        yield client
        for t in list(gw_tasks()):
            t.cancel()
        await asyncio.gather(*gw_tasks(), return_exceptions=True)


async def test_shared_pptx_link_opens_preview_page(app, gateway_client):
    client = gateway_client
    _, r = await call(app, "artifact", action="create_file", format="pptx", title="分享的幻灯片",
                      slides=[{"title": "分享的幻灯片"}, {"title": "第二页", "bullets": ["要点一"]}])
    _, sh = await call(app, "artifact", action="share", artifact_id=r["artifact_id"])
    page = await client.get(sh["share_path"])
    body = await page.text()
    assert page.status == 200 and page.headers["Content-Type"].startswith("text/html")
    assert "下载原文件" in body and "要点一" in body and page.headers["Referrer-Policy"] == "no-referrer"
    raw = await client.get(sh["share_path"] + "?download=1")
    assert raw.status == 200 and raw.headers["Content-Disposition"].startswith("attachment") and (await raw.read())[:2] == b"PK"
    _, md = await call(app, "artifact", action="create_file", format="markdown", title="纯文本", content="# hi")
    _, sh2 = await call(app, "artifact", action="share", artifact_id=md["artifact_id"])
    assert await (await client.get(sh2["share_path"])).text() == "# hi"  # 非 office 照旧给原文件


def test_pptx_preview_paragraph_scales_with_slide(tmp_path):
    from pptx import Presentation
    from pptx.util import Pt

    from pam.works.office_preview import pptx_html

    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[6])
    tf = s.shapes.add_textbox(0, 0, prs.slide_width, prs.slide_height // 2).text_frame
    tf.text = "正文一"
    tf.paragraphs[0].runs[0].font.size = Pt(22)
    tf.add_paragraph().text = "没设字号"
    p = tmp_path / "a.pptx"
    prs.save(p)
    html = pptx_html(p)
    want = f"font-size:{Pt(22) / prs.slide_width * 100:.3f}cqw"
    assert f"<p style=';{want}'><span style='{want}'>正文一" in html  # 段落本身也按幻灯片宽度缩放，行距不撑出文本框
    assert "<p style=''>没设字号" in html and "font-size:1.875cqw" in html


def test_pptx_preview_table_not_clipped(tmp_path):
    from pptx import Presentation

    from pam.works.office_preview import pptx_html

    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[6])
    t = s.shapes.add_table(6, 2, 0, 0, prs.slide_width, prs.slide_height // 4).table
    t.cell(5, 0).text = "最后一行"
    p = tmp_path / "t.pptx"
    prs.save(p)
    html = pptx_html(p)
    assert "<div class='sp tb'" in html and ".slide .sp.tb{overflow:visible}" in html and "最后一行" in html  # 表格行随内容长高，框高只是起始值
