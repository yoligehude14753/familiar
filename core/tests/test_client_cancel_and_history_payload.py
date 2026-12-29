# 通过真实 WS 入口验证请求取消、历史分页和年报卡内容。
# 在 core 下运行 .venv/bin/python -m pytest -s tests/test_client_cancel_and_history_payload.py
# 使用项目的测试 Core、临时 SQLite 和年报模板，不连接外部服务。
import asyncio
import gzip
import hashlib
import json
import logging
from pathlib import Path

import pytest
import test_gateway
from pam.annual_report import render
from pam.annual_report.rpc import PREVIEW_HEIGHT, PREVIEW_HIDE_ACTIONS
from pam.base.rpc_base import Route
from pam.tools.widget import _with_csp

client = test_gateway.client


async def _connect(client, app, node):
    login_data = await test_gateway.login(client, app, node)
    ws, hello = await test_gateway.connect(client, login_data["access_token"], node_id=node)
    assert hello["type"] == "hello_ok"
    return ws


async def test_repeated_late_cancels_are_clean_acks(client, app, caplog):
    caplog.set_level(logging.INFO, logger="pam")
    ws = await _connect(client, app, "late")
    try:
        for n in range(51):
            rid = f"expired-{n}"
            await ws.send({"type": "req", "id": f"cancel-{rid}", "method": "client.cancel", "params": {"id": rid}})
        await ws.until(lambda f: f.get("id") == "cancel-expired-50")
        replies = [f for f in ws.frames if f["type"] == "res"]
        assert len(replies) == 51
        assert all(f["ok"] and f["result"] == {"ok": True, "cancelled": False} for f in replies)
        assert "unknown_method" not in caplog.text
    finally:
        await ws.ws.close()


async def test_cancel_removes_only_matching_queued_response(client, app, monkeypatch):
    ws = await _connect(client, app, "queued")
    blocked, release, queued, cancelled = (asyncio.Event() for _ in range(4))
    conn = next(iter(client.gw.conns))
    original_write, original_offer = conn._write, conn.offer
    rid = 'slow"\\请求'

    async def block_first(text, queued_at):
        if '"id": "first"' in text:
            blocked.set()
            await release.wait()
        await original_write(text, queued_at)

    def watch_queue(text, droppable=False):
        original_offer(text, droppable)
        frame = json.loads(text)
        if frame.get("id") == rid:
            queued.set()
        if frame.get("id") == "cancel":
            cancelled.set()

    async def reply(p, c):
        return {"blob": "x" * p.get("size", 1)}

    client.gw.rpc.register([Route("demo.reply", reply, owner="test", kind="read")])
    monkeypatch.setattr(conn, "_write", block_first)
    monkeypatch.setattr(conn, "offer", watch_queue)
    try:
        await ws.send({"type": "req", "id": "first", "method": "demo.reply"})
        await asyncio.wait_for(blocked.wait(), 5)
        await ws.send({"type": "req", "id": rid + "2", "method": "demo.reply"})
        await ws.send({"type": "req", "id": rid, "method": "demo.reply", "params": {"size": 530_000}})
        await asyncio.wait_for(queued.wait(), 5)
        await ws.send({"type": "req", "id": "too-late", "method": "client.cancel", "params": {"id": "first"}})
        await ws.send({"type": "req", "id": "cancel", "method": "client.cancel", "params": {"id": rid}})
        await asyncio.wait_for(cancelled.wait(), 5)
        release.set()
        assert (await ws.until(lambda f: f.get("id") == "cancel"))["result"] == {"ok": True, "cancelled": True}
        assert (await ws.until(lambda f: f.get("id") == "too-late"))["result"] == {"ok": True, "cancelled": False}
        assert [f["id"] for f in ws.frames if f["type"] == "res"] == ["first", rid + "2", "too-late", "cancel"]
        for invalid in ({}, {"request_id": rid}, {"id": True}, {"id": []}, {"id": ""}):
            assert (await ws.req("client.cancel", invalid))["error"]["code"] == "bad_request"
    finally:
        release.set()
        await ws.ws.close()


async def test_cancel_matches_only_same_connection_and_never_sends_stale_result(client, app, caplog):
    caplog.set_level(logging.INFO, logger="pam")
    a, b = await _connect(client, app, "left"), await _connect(client, app, "right")
    started = {node: asyncio.Event() for node in ("left", "right")}
    release = asyncio.Event()
    cancelled = []

    async def slow(p, conn):
        node = conn.who["node_id"]
        started[node].set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.append(node)
            raise
        return {"node": node}

    client.gw.rpc.register([Route("demo.slow", slow, owner="test", kind="read")])
    request = {"type": "req", "id": "original", "method": "demo.slow", "params": {}}
    try:
        for ws in (a, b):
            await ws.send(request)
        await asyncio.wait_for(asyncio.gather(*(e.wait() for e in started.values())), 5)
        await a.send({"type": "req", "id": "cancel-original", "method": "client.cancel", "params": {"id": "original"}})
        ack = await a.until(lambda f: f.get("id") == "cancel-original")
        assert ack == {"type": "res", "ok": True, "id": "cancel-original", "result": {"ok": True, "cancelled": True}}
        assert (await a.req("client.cancel", {"id": "original"}))["result"] == {"ok": True, "cancelled": False}
        release.set()
        assert (await b.until(lambda f: f.get("id") == "original"))["result"] == {"node": "right"}
        assert (await b.req("client.cancel", {"id": "original"}))["result"] == {"ok": True, "cancelled": False}
        assert cancelled == ["left"]
        assert not any(f.get("id") == "original" for f in a.frames)
        assert all(not conn.inflight for conn in client.gw.conns)
        assert "unknown_method" not in caplog.text
    finally:
        release.set()
        await a.ws.close()
        await b.ws.close()


def _size(frame):
    return len(json.dumps(frame, ensure_ascii=False).encode())


@pytest.fixture(scope="module")
def report_cards():
    census = json.loads(Path(__file__).with_name("annual_report").joinpath("fixtures/census_real_2026.json").read_text())
    cards = []
    for version in range(1, 8):
        source = render.render_html(census, {}, angles={"letter": f"第 {version} 版岁末来信"})
        html = _with_csp(source, PREVIEW_HIDE_ACTIONS)
        # 换行在源文件占 1 字节、JSON 中占 2 字节，恰好补足全用空格时超出的部分。
        padding = 530_000 - _size(html)
        newlines = max(0, len(source.encode()) + padding - (512 << 10))
        source += "\n" * newlines + " " * (padding - 2 * newlines)
        assert len(source.encode()) <= 512 << 10
        html = _with_csp(source, PREVIEW_HIDE_ACTIONS)
        assert _size(html) == 530_000
        cards.append({"annual_report": True, "artifact_id": "art_0123456789ab", "artifact_version": version,
                      "artifact_sha256": hashlib.sha256(source.encode()).hexdigest(), "title": "2026 年终总结",
                      "url": "/v1/artifacts/art_0123456789ab/file", "height": PREVIEW_HEIGHT,
                      "network": False, "sandbox": "allow-scripts", "html": html})
    return cards


def _seed(app, cards):
    sid = app.session_store.main_session_id()
    for i in range(50):
        mid = app.session_store.add_message(sid, "assistant", f"消息 {i}", message_id=f"msg_{i:012d}")
        if i >= 43:
            app.presentations.create_attached("html_widget", cards[i - 43], sid, mid)


async def test_history_keeps_each_version_renderable_across_pages(client, app, report_cards):
    _seed(app, report_cards)
    ws = await _connect(client, app, "history")
    # 无连接的内部调用保留原始整页。按网关相同的 UTF-8 JSON 口径比较完整响应。
    original = await client.gw.rpc.call("chat.history", {"limit": 50})
    before = _size({"type": "res", "id": "r1", "ok": True, "result": original})
    pages = []
    sizes = []
    params = {"limit": 50}
    try:
        for _ in range(8):
            frame = await ws.req("chat.history", params)
            assert frame["ok"]
            sizes.append(_size(frame))
            page = frame["result"]
            pages.append(page["messages"])
            if not page["has_more"]:
                break
            params["before"] = page["messages"][0]["message_id"]
        assert not page["has_more"]
        messages = [m for rows in reversed(pages) for m in rows]
        assert [m["text"] for m in messages] == [f"消息 {i}" for i in range(50)]
        assert messages == original["messages"]
        cards = [p for m in messages for p in m["presentations"]]
        assert [p["data"] for p in cards] == report_cards
        for index, p in enumerate(cards, 1):
            html = p["data"]["html"]
            assert all(f'data-screen="{n}"' in html for n in range(1, 7))
            payload = json.loads(html.split(render._tag(), 1)[1].split("</script>", 1)[0])
            assert payload["angles"]["letter"] == f"第 {index} 版岁末来信"
        assert all(p["kind"] == "html_widget" and p["presentation_id"] == p["id"] for p in cards)
        assert pages[0][-1]["presentations"][0] == cards[-1]
        print("history bytes", before, "->", sizes)
        assert before > 3_700_000 and max(sizes) < 560_000
        assert sizes[0] < before * 0.15
    finally:
        await ws.ws.close()


@pytest.mark.parametrize("with_user", [False, True])
async def test_widget_page_does_not_replay_tool_cards_or_shorten_delegated_view(client, app, report_cards, with_user):
    sid = app.session_store.main_session_id()
    add = app.session_store.add_message
    app.presentations.create_attached("html_widget", report_cards[0], sid, add(sid, "assistant", "A"))
    if with_user:
        add(sid, "user", "再生成一次")
    app.presentations.create_attached("file", {"title": "日志"}, sid, add(sid, "assistant", ""))
    app.presentations.create_attached("html_widget", report_cards[1], sid, add(sid, "assistant", "B"))
    with app.db.write() as db:
        db.execute("INSERT INTO subagents(agent_id,parent_session_id,session_id,depth,title,task,status,created_at)"
                   " VALUES('sub','parent',?,1,'报告','报告','done',1)", (sid,))
    ws = await _connect(client, app, "toolcards")
    try:
        expected = (await client.gw.rpc.call("chat.history", {}))["messages"]
        page = (await ws.req("chat.history"))["result"]
        assert page["has_more"] is with_user
        messages = page["messages"]
        if with_user:
            previous = (await ws.req("chat.history", {"before": messages[0]["message_id"]}))["result"]
            messages = previous["messages"] + messages
        assert messages == expected
        detail = await ws.req("chat.delegated.view", {"kind": "subagent", "key": "sub"})
        assert [m["text"] for m in detail["result"]["messages"]] == [m["text"] for m in expected]
        assert [p["data"] for m in detail["result"]["messages"] for p in m["presentations"] if p["kind"] == "html_widget"] == report_cards[:2]
        token = (await test_gateway.login(client, app, "wan", "windows"))["access_token"]
        reader, _ = await _reader(client, token, lazy_widget_html=True)
        try:
            detail = await reader.req("chat.delegated.view", {"kind": "subagent", "key": "sub"})
            assert [m["text"] for m in detail["result"]["messages"]] == [m["text"] for m in expected]
            assert _size(detail) < 5_000 and json.dumps(detail).count("widget_html_url") == 2
        finally:
            await reader.ws.close()
    finally:
        await ws.ws.close()


async def test_compression_negotiation_and_inline_widget_delivery(client, app, report_cards):
    token = (await test_gateway.login(client, app, "deflate", "windows"))["access_token"]
    ws = test_gateway.WS(await client.ws_connect("/v1/ws", compress=15))
    try:
        assert ws.ws.compress == 15
        await ws.send({"type": "hello", "stream_modes": ["v2"], "access_token": token,
                       "node_id": "deflate", "platform": "windows", "last_seq": 0})
        await ws.until(lambda f: f.get("type") == "hello_ok")
        sid = app.session_store.main_session_id()
        mid = app.session_store.add_message(sid, "assistant", "年报")
        payload = app.presentations.create_attached("html_widget", report_cards[-1], sid, mid)
        event = await ws.until(lambda f: f.get("event") == "delta.presentation")
        assert event["payload"]["data"] == report_cards[-1]
        assert event["payload"]["presentation_id"] == payload["presentation_id"]
        print("inline event bytes", _size(event))
        assert (await ws.req("chat.history"))["result"]["messages"][-1]["presentations"][0]["data"] == report_cards[-1]
    finally:
        await ws.ws.close()


async def _reader(client, token, **extra):
    ws = test_gateway.WS(await client.ws_connect("/v1/ws"))
    await ws.send({"type": "hello", "stream_modes": ["v2"], "connection_role": "reader",
                   "access_token": token, "node_id": "wan", "platform": "windows", **extra})
    hello = await ws.until(lambda f: f.get("type") in ("hello_ok", "error"))
    assert hello["type"] == "hello_ok"
    return ws, hello


async def _wire(ws, key, value):
    """直接量网关发来的 UTF-8 文本，不用二次 JSON 序列化代替实测。"""
    async with asyncio.timeout(8):
        while True:
            text = await ws.ws.receive_str()
            frame = json.loads(text)
            if frame.get(key) == value:
                return frame, len(text.encode())


async def test_lazy_history_live_replay_and_pinned_http(client, app, report_cards):
    token = (await test_gateway.login(client, app, "wan", "windows"))["access_token"]
    headers = {"Authorization": f"Bearer {token}", "Accept-Encoding": "gzip"}
    old, _ = await _reader(client, token)
    lazy, hello = await _reader(client, token, lazy_widget_html=True)
    try:
        _seed(app, report_cards)
        request = {"type": "req", "method": "chat.history", "id": "r1", "params": {"limit": 50}}
        await lazy.send(request)
        inline, live, urls = [], [], []
        for data in report_cards:
            original, n = await _wire(old, "event", "delta.presentation")
            event, size = await _wire(lazy, "event", "delta.presentation")
            pid = original["payload"]["presentation_id"]
            url = f"/v1/presentations/{pid}/html"
            urls.append(url)
            assert original["payload"]["data"] == data
            light = {k: v for k, v in data.items() if k != "html"} | {"widget_html_url": url}
            assert event == {**original, "payload": {**original["payload"], "data": light}}
            assert n > 530_000 and size < 5_000
            inline.append(n)
            live.append((event, size))
        result, after = await _wire(lazy, "id", "r1")
        assert result["ok"] and not result["result"]["has_more"] and len(result["result"]["messages"]) == 50
        original = await client.gw.rpc.call("chat.history", request["params"])
        before = _size({"type": "res", "id": "r1", "ok": True, "result": original})
        assert before > 3_700_000 and after < 50_000
        print("history UTF-8", before, "->", after, "live UTF-8", inline, "->", [s for _, s in live])
        cards = [p for m in result["result"]["messages"] for p in m["presentations"]]
        assert len(cards) == 7
        for index, (p, url) in enumerate(zip(cards, urls, strict=True)):
            assert p["data"] == live[index][0]["payload"]["data"]
            assert p["data"].pop("widget_html_url") == url
            response = await client.get(url, headers=headers, auto_decompress=False)
            assert response.status == 200
            assert response.headers["Content-Type"] == "text/html; charset=utf-8"
            assert response.headers["Cache-Control"] == "private, max-age=31536000, immutable"
            assert response.headers["Content-Encoding"] == "gzip"
            assert {"authorization", "accept-encoding"} <= set(response.headers["Vary"].lower().split(", "))
            assert "sandbox" in response.headers["Content-Security-Policy"]
            packed = await response.read()
            html = gzip.decompress(packed)
            if index == 0:
                print("HTTP raw -> gzip", len(html), "->", len(packed))
            assert len(packed) < len(html)
            assert html == report_cards[index]["html"].encode()
            p["data"]["html"] = html.decode()
        assert result["result"] == original
        await old.send(request)
        page, legacy = await _wire(old, "id", "r1")
        print("R9 first page UTF-8", legacy)
        assert page["result"]["has_more"] and page["result"]["messages"] == original["messages"][-1:]
        replay, _ = await _reader(client, token, lazy_widget_html=True, last_seq=hello["seq"], epoch=hello["epoch"])
        try:
            assert [await _wire(replay, "event", "delta.presentation") for _ in live] == live
        finally:
            await replay.ws.close()
    finally:
        await old.ws.close()
        await lazy.ws.close()


async def test_widget_http_auth_scope_and_cors(client, app):
    import test_participant_http as guests

    owner = (await test_gateway.login(client, app, "wan", "windows"))["access_token"]
    sid = app.session_store.main_session_id()
    other = app.session_store.new_session()
    html = _with_csp("<p>第一版</p>" + "年" * 17_000)

    def attach(session, *, hidden=False, kind="html_widget"):
        mid = app.session_store.add_message(session, "assistant", "网页", meta={"hidden": hidden})
        pid = app.presentations.create_attached(kind, {"html": html}, session, mid)["presentation_id"]
        return f"/v1/presentations/{pid}/html"

    url, foreign, hidden, wrong_kind = attach(sid), attach(other), attach(sid, hidden=True), attach(sid, kind="file")
    invite = await guests._invite(client, owner, sid)
    guest = await guests._redeem(client, invite["token"], "访客")
    auth = guests._auth(guest["participant_token"])
    assert (await client.get(url)).status == 401
    assert (await client.get(url, headers=guests._auth("invalid"))).status == 401
    assert (await client.get(url, params={"access_token": guest["participant_token"]})).status == 401
    assert (await client.get(wrong_kind, headers=guests._auth(owner))).status == 404
    assert (await client.get("/v1/presentations/wgt_missing/html", headers=guests._auth(owner))).status == 404
    for path in (foreign, hidden, foreign + "?session_id=" + sid):
        assert (await client.get(path, headers=auth)).status == 404
    response = await client.get(url, headers={**auth, "Accept-Encoding": "gzip;q=0"})
    assert response.status == 200 and "Content-Encoding" not in response.headers and await response.text() == html
    origin = "http://127.0.0.1:8123"
    preflight = await client.options(url, headers={"Origin": origin, "Access-Control-Request-Headers": "Authorization",
                                                  "Access-Control-Request-Method": "GET"})
    assert preflight.status == 204 and preflight.headers["Access-Control-Allow-Origin"] == origin
    assert "Authorization" in preflight.headers["Access-Control-Allow-Headers"]
    assert (await client.options(url, headers={"Origin": "https://outside.invalid"})).status == 403
    response = await client.get(url, headers={**guests._auth(owner), "Origin": origin})
    assert response.headers["Access-Control-Allow-Origin"] == origin and await response.text() == html
    revoked = await client.post("/v1/participant/revoke", headers=guests._auth(owner),
                                json={"session_id": sid, "participant_id": guest["participant_id"]})
    assert revoked.status == 200
    assert (await client.get(url, headers=auth)).status == 401
    app.auth.remove_device("wan")
    assert (await client.get(url, headers=guests._auth(owner))).status == 401


async def test_only_explicit_true_and_large_html_widgets_are_lazy(client, app):
    token = (await test_gateway.login(client, app, "wan", "windows"))["access_token"]
    sid = app.session_store.main_session_id()
    mid = app.session_store.add_message(sid, "assistant", "网页")
    cards = [app.presentations.create_attached(kind, {"html": "x" * n}, sid, mid)
             for kind, n in [("html_widget", 16_384), ("html_widget", 16_385), ("file", 16_385)]]
    for flag in (True, False, "true", 1):
        ws, _ = await _reader(client, token, lazy_widget_html=flag)
        try:
            history = (await ws.req("chat.history"))["result"]["messages"][-1]["presentations"]
            for card, expected in zip(history, cards, strict=True):
                if flag is True and card["presentation_id"] == cards[1]["presentation_id"]:
                    assert card["data"] == {"widget_html_url": f"/v1/presentations/{card['presentation_id']}/html"}
                else:
                    assert card["data"] == expected["data"]
        finally:
            await ws.ws.close()


@pytest.mark.parametrize("encoding,extra,status,coding", [
    ("gzip", {}, 200, "gzip"),
    ("identity", {}, 200, None),
    ("gzip", {"Range": "bytes=0-49151", "If-Range": '"stale"'}, 200, "gzip"),
    ("identity", {"Range": "bytes=120001-", "If-Range": '"stale"'}, 200, None),
    ("gzip, identity;q=0", {"Range": "bytes=0-49151"}, 200, "gzip"),
    ("identity;q=0", {"Range": "bytes=0-49151"}, 406, None),
    ("gzip;q=0, *;q=0", {}, 406, None),
    ("*;q=0, identity", {"Range": "bytes=0-49151"}, 206, None),
])
async def test_widget_http_representation(client, app, encoding, extra, status, coding):
    token = (await test_gateway.login(client, app, "wan", "windows"))["access_token"]
    sid = app.session_store.main_session_id()
    mid = app.session_store.add_message(sid, "assistant", "网页")
    html = "x" + "年" * 40_000
    pid = app.presentations.create_attached("html_widget", {"html": html}, sid, mid)["presentation_id"]
    url = f"/v1/presentations/{pid}/html"
    headers = {"Authorization": f"Bearer {token}", "Accept-Encoding": encoding, **extra}
    response = await client.get(url, headers=headers, auto_decompress=False)
    body = await response.read()
    assert response.status == status and response.headers.get("Content-Encoding") == coding
    if status == 206:
        assert response.headers["Content-Range"] == "bytes 0-49151/120001"
        assert body == html.encode()[:49152]
        return
    assert "Content-Range" not in response.headers
    if status == 200:
        assert (gzip.decompress(body) if coding else body) == html.encode()
        assert response.content_length == len(body)
    head = await client.head(url, headers=headers, auto_decompress=False)
    assert head.status == status and await head.read() == b""
    assert head.headers.get("Content-Encoding") == coding
    if status == 200:
        assert head.content_length == len(body)


async def test_native_rendering_opt_in_is_connection_local_and_ranges_are_exact(client, app, report_cards):
    token = (await test_gateway.login(client, app, "wan", "windows"))["access_token"]
    shell, _ = await _reader(client, token)
    old, _ = await _reader(client, token)
    try:
        rendering = {"supported_presentations": ["html_widget"], "lazy_widget_html": True}
        register = {"type": "req", "method": "client.register_capabilities", "id": "render",
                    "params": {"client_id": "wan", "platform": "web", "capabilities": {"rendering": rendering}}}
        assert not (await old.req(register["method"], {**register["params"], "client_id": "another"}))["ok"]
        _seed(app, report_cards)
        await shell.send(register)
        await shell.send({"type": "req", "id": "history", "method": "chat.history", "params": {"limit": 50}})
        assert (await shell.until(lambda f: f.get("id") == "render"))["ok"]
        result = (await shell.until(lambda f: f.get("id") == "history"))["result"]
        assert len(result["messages"]) == 50 and not result["has_more"]
        assert (await old.req("chat.history"))["result"]["has_more"]
        sid = app.session_store.main_session_id()
        mid = app.session_store.add_message(sid, "assistant", "新年报")
        pid = app.presentations.create_attached("html_widget", report_cards[-1], sid, mid)["presentation_id"]
        for ws, lazy in [(shell, True), (old, False)]:
            event = await ws.until(lambda f: f.get("event") == "delta.presentation" and f["payload"]["presentation_id"] == pid)
            assert ("html" not in event["payload"]["data"]) is lazy
        url = result["messages"][-1]["presentations"][0]["data"]["widget_html_url"]
        expected = report_cards[-1]["html"].encode()
        buf = bytearray()
        step = 48 * 1024
        for start in range(0, len(expected), step):
            end = start + step - 1
            headers = {"Authorization": f"Bearer {token}", "Range": f"bytes={start}-{end}"}
            r = await client.get(url, headers=headers)
            assert r.status == 206 and "Content-Encoding" not in r.headers
            assert r.headers["Content-Range"] == f"bytes {start}-{min(end, len(expected)-1)}/{len(expected)}"
            buf.extend(await r.read())
        assert buf == expected
        assert (await client.get(url, headers={**headers, "Range": f"bytes={len(buf)}-"})).status == 416
        assert (await client.get(url, headers={"Range": "bytes=0-99"})).status == 401
    finally:
        await shell.ws.close()
        await old.ws.close()
