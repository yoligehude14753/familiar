# 文件卡链路：回复结束时自动登记 exec/write 写出的文件（和 artifact.create 去重）、卡片挂到这条回复并发 delta.presentation、
# chat.history 回放、GET /v1/artifacts/{id}/file 下载（鉴权、Content-Type、Content-Disposition、Range、HTML sandbox）、浏览器下载走同一条链路。
import json
import sys
import zipfile
from types import SimpleNamespace

import pytest

from conftest import tool_call
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）


def make_pptx(path, slides=("今日新闻 · 8 条", "第二页", "第三页")):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        for i, t in enumerate(slides, 1):
            z.writestr(f"ppt/slides/slide{i}.xml", f'<p:sld xmlns:a="a" xmlns:p="p"><a:t>{t}</a:t><a:t>副标题</a:t></p:sld>')
    return path


DECK = '<!doctype html><title>新闻演示</title><div class="slide on">1</div><div class="slide">2</div>'


async def test_reply_end_registers_files_and_dedups(app, fake_llm, tmp_path):
    src = make_pptx(tmp_path / "deck.pptx")
    fake_llm.push(
        tool_call("exec.run", command=f"mkdir -p outputs && cp {src} 'outputs/今日新闻简报.pptx' && echo '{{}}' > scratch.json"),
        tool_call("artifact.create_file", title="今日新闻（演示）", content=DECK, kind="html"),
        tool_call("file.write", path="summary.md", content="# 今日要闻\n- 一"),
        tool_call("file.write", path="memory/notes.md", content="自己的笔记"),
        "做好了，HTML 演示和 pptx 都在下面。",  # 没写 embed_token
    )
    res = await app.agent.run_turn("做个介绍今天新闻的 ppt", session_id="main")
    cards = [p["data"] for p in res["presentations"]]
    assert [c["ext"] for c in cards] == ["html", "pptx", "md"]  # artifact.create 的那张不重复；scratch.json、memory/ 不算
    html, pptx, summary = cards
    assert pptx["name"] == "今日新闻简报.pptx" and pptx["path"] == "outputs/今日新闻简报.pptx" and pptx["pages"] == 3 and pptx["page_unit"] == "slides"
    assert pptx["mime"].endswith("presentationml.presentation") and pptx["size"] == src.stat().st_size and pptx["summary"].startswith("今日新闻")
    assert pptx["url"] == f"/v1/artifacts/{pptx['artifact_id']}/file"
    assert html["viewer"] == "html" and html["name"] == html["path"].split("-", 1)[1] and html["pages"] == 2 and html["chars"] == len(DECK)
    assert summary["title"] == "summary" and summary["summary"] == "今日要闻"
    host = res["message_ids"][-1]
    assert all(p["host_message_id"] == host for p in res["presentations"])
    assert [p["data"]["artifact_id"] for p in app.presentations.for_message(host)] == [c["artifact_id"] for c in cards]
    evs = app.db.all("SELECT payload FROM events WHERE type='delta.presentation' ORDER BY seq")
    assert [json.loads(e["payload"])["host_message_id"] for e in evs] == [host] * 3
    assert {a["path"] for a in app.artifacts.list()} == {html["path"], "outputs/今日新闻简报.pptx", "summary.md"}
    # 下一轮没有新文件：不再挂卡
    fake_llm.push("好的。")
    assert (await app.agent.run_turn("谢谢", session_id="main"))["presentations"] == []


async def test_builder_publish_card_attaches_once(app, fake_llm, tmp_path):
    """生成工具（artifact-builders）按 CONTRACT：写进 outputs/ 后调 app.artifacts.publish；卡在回复结束时挂上，collect 不重复建。"""
    from pam.base.tool_api import Tool

    async def build(app_, ctx, a):
        rel = "outputs/周报.pptx"
        make_pptx(app_.ws.path("outputs").mkdir(parents=True, exist_ok=True) or app_.ws.path(rel))
        return app_.artifacts.publish(rel, ctx.session_id, title="周报")

    app.tools.register(Tool("artifact.test_pptx", "测试用生成工具", {"type": "object", "properties": {}}, build, approval="never"))
    fake_llm.push(tool_call("artifact.test_pptx"), "周报做好了。")
    res = await app.agent.run_turn("做周报", session_id="main")
    assert [(p["kind"], p["data"]["name"], p["data"]["title"]) for p in res["presentations"]] == [("file", "周报.pptx", "周报")]
    assert res["presentations"][0]["host_message_id"] == res["message_ids"][-1]


async def test_file_card_stream_history_and_download(client, app, fake_llm, tmp_path):  # noqa: F811
    tok = (await login(client, app))["access_token"]
    w, _ = await connect(client, tok)
    src = make_pptx(tmp_path / "deck.pptx")
    fake_llm.push(tool_call("exec.run", command=f"mkdir -p outputs && cp {src} 'outputs/今日新闻简报.pptx'"), "做好了。")
    await w.req("chat.stream", {"text": "做个 ppt"})
    await w.until(lambda f: f.get("event") == "delta.turn_done")
    pres = next(f["payload"] for f in w.frames if f.get("event") == "delta.presentation")
    done = [f["payload"]["message_id"] for f in w.frames if f.get("event") == "delta.message_done"]
    assert pres["kind"] == "file" and pres["host_message_id"] == done[-1] and not pres["update"]
    h = (await w.req("chat.history", {}))["result"]["messages"]
    card = h[-1]["presentations"][0]
    assert card["kind"] == "file" and card["data"]["name"] == "今日新闻简报.pptx"
    url, body = card["data"]["url"], src.read_bytes()
    assert (await client.get(url)).status == 401
    r = await client.get(url, headers={"Authorization": f"Bearer {tok}"})
    assert r.status == 200 and await r.read() == body
    assert r.headers["Content-Type"] == "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    cd = r.headers["Content-Disposition"]
    assert cd.startswith("attachment;") and "filename*=UTF-8''%E4%BB%8A%E6%97%A5" in cd and 'filename="' in cd
    r = await client.get(url + f"?access_token={tok}", headers={"Range": "bytes=10-19"})
    assert r.status == 206 and await r.read() == body[10:20] and r.headers["Content-Range"] == f"bytes 10-19/{len(body)}"
    # 手机断点续传（docs/design/media-fetch.md）：200 整份带 Last-Modified；接着下带 Range + If-Range: <Last-Modified>，文件没变回 206 尾段，
    # 文件比 If-Range 的时间新（被改写）回 200 整份，端上据此从头写；Range 起点超出文件回 416 + Content-Range: bytes */总数（.part 已满的收尾判断）
    full = await client.get(url, headers={"Authorization": f"Bearer {tok}"})
    lm = full.headers["Last-Modified"]
    r = await client.get(url, headers={"Authorization": f"Bearer {tok}", "Range": "bytes=100-", "If-Range": lm})
    assert r.status == 206 and await r.read() == body[100:] and r.headers["Content-Range"] == f"bytes 100-{len(body) - 1}/{len(body)}"
    r = await client.get(url, headers={"Authorization": f"Bearer {tok}", "Range": "bytes=100-", "If-Range": "Mon, 01 Jan 2001 00:00:00 GMT"})
    assert r.status == 200 and await r.read() == body
    r = await client.get(url, headers={"Authorization": f"Bearer {tok}", "Range": f"bytes={len(body)}-"})
    assert r.status == 416 and r.headers["Content-Range"] == f"bytes */{len(body)}"
    lst = (await w.req("artifacts.list"))["result"]["artifacts"]
    assert lst[0]["ext"] == "pptx" and lst[0]["preview"] == "" and lst[0]["size"] == len(body)
    got = (await w.req("artifacts.get", {"artifact_id": card["data"]["artifact_id"]}))["result"]
    assert got["binary"] and got["content"] == "" and got["file"]["pages"] == 3
    # HTML 在线看：inline + CSP sandbox
    a = app.artifacts.create("演示", DECK, "html")
    r = await client.get(f"/v1/artifacts/{a['artifact_id']}/file?inline=1", headers={"Authorization": f"Bearer {tok}"})
    assert r.headers["Content-Type"] == "text/html; charset=utf-8" and r.headers["Content-Disposition"].startswith("inline;")
    assert r.headers["Content-Security-Policy"].startswith("sandbox allow-scripts")
    assert (await client.get("/v1/artifacts/art_nope/file", headers={"Authorization": f"Bearer {tok}"})).status == 404


async def test_video_artifact_streams_with_range_inline(client, app):  # noqa: F811
    """视频成果原地播放（docs/design/inline-video.md）靠的契约：卡片给 ext=mp4 + /file 地址；?inline=1 给 inline + video/mp4 + Accept-Ranges，
    任意区间 Range（起播取头、moov 在尾时取尾、拖动取中段）都回 206 + Content-Range，不是 200 整文件；越界区间 416。"""
    tok = (await login(client, app))["access_token"]
    body = bytes(range(256)) * 400  # 100 KiB，够切几段
    app.ws.flush()
    p = app.ws.root / "outputs" / "卡点成片-24秒.mp4"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(body)
    a = app.artifacts.register(p.relative_to(app.ws.root).as_posix(), session_id=None, title="卡点成片")
    info = app.artifacts.file_info(a)
    assert info["ext"] == "mp4" and info["mime"] == "video/mp4" and info["url"] == f"/v1/artifacts/{a['artifact_id']}/file"
    url, h = info["url"] + "?inline=1", {"Authorization": f"Bearer {tok}"}
    r = await client.get(url, headers=h)
    assert r.status == 200 and r.headers["Accept-Ranges"] == "bytes" and r.headers["Content-Type"] == "video/mp4"
    assert r.headers["Content-Disposition"].startswith("inline;") and int(r.headers["Content-Length"]) == len(body)
    for rng, lo, hi in (("bytes=0-1023", 0, 1023), ("bytes=-2048", len(body) - 2048, len(body) - 1), ("bytes=50000-", 50000, len(body) - 1)):
        r = await client.get(url, headers={**h, "Range": rng})  # 起播取头 / moov 在尾取尾 / 拖动取中段
        assert r.status == 206 and await r.read() == body[lo : hi + 1], rng
        assert r.headers["Content-Range"] == f"bytes {lo}-{hi}/{len(body)}" and r.headers["Content-Type"] == "video/mp4"
    r = await client.get(url + f"&access_token={tok}", headers={"Range": "bytes=0-9"})  # <video src> 带不了头：查询参数令牌也走 Range
    assert r.status == 206 and await r.read() == body[:10]
    assert (await client.get(url, headers={**h, "Range": f"bytes={len(body)}-"})).status == 416
    assert (await client.get(url, headers={"Range": "bytes=0-9"})).status == 401


async def test_browser_download_becomes_file_card(app, tmp_path):
    from pam.browser import get_manager
    from pam.browser.lease import BrowserTask
    from pam.browser.manager import Entry

    f = tmp_path / "abc123_报告.pdf"
    f.write_bytes(b"%PDF-1.4\n1 0 obj << /Type /Page >> endobj\n2 0 obj << /Type /Page >> endobj\n%%EOF\n")
    m = get_manager(app)
    e = Entry(task=BrowserTask(task_id="browser-task:x", session_id="main", title="下报告"), parent_session_id="main")
    e.runtime = SimpleNamespace(downloads=[{"file": str(f), "name": "报告.pdf", "url": "https://example.com/r.pdf"}])
    m._register_downloads(e)
    m._register_downloads(e)  # 重复收尾不重复登记
    arts = app.artifacts.list()
    assert [a["path"] for a in arts] == ["outputs/downloads/abc123_报告.pdf"] and app.ws.path(arts[0]["path"]).read_bytes() == f.read_bytes()
    msg = app.db.one("SELECT * FROM messages WHERE session_id='main' AND role='assistant' ORDER BY created_at DESC LIMIT 1")  # 会话空闲：单独发一条带卡的消息
    card = app.presentations.for_message(msg["message_id"])
    assert len(card) == 1 and card[0]["data"]["source"] == "browser" and card[0]["data"]["pages"] == 2 and card[0]["data"]["mime"] == "application/pdf"
    assert "outputs/downloads/abc123_报告.pdf" in m.handoff_text(e, {"status": "completed"})
