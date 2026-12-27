# 用内存中的 Noise 连接验证年报访客只能读取一份有效的 HTML。
# 在 core 目录执行 pytest tests/test_annual_view.py。
# 依赖项目的临时 app 夹具和 test_noise 的握手辅助函数，无需中继服务。
import asyncio
import json
import threading
from unittest.mock import AsyncMock, Mock

import pytest
from test_noise import client as noise_client, pair

from pam.entry.gateway import Gateway
from pam.identity import trust
from pam.works.artifacts import GUEST_VIEW_MAX_BYTES, SHARE_EXPIRES, SHARE_OF

DENIED = {"type": "error", "error": {"code": "not_found"}}
REPORT = "<html><body>" + "年度回顾" * 7000 + "</body></html>"


def share(app, *, annual=True):
    app.cfg.internet_url = "https://core.example.org"
    if annual:
        data = app.artifacts.create_for_delivery("AI 年报", REPORT, "html", session_id=None, delivery_owner="annual_report")
    else:
        data = app.artifacts.create("普通网页", REPORT, "html")
    aid = data["artifact_id"]
    assert app.artifacts.share(aid, link=True)["shared"]
    return aid, app.db.kv_get(SHARE_OF + aid)


async def view_hello(gw, hello):
    local, remote = pair()
    async with asyncio.timeout(5):
        server = asyncio.create_task(gw.noise_session(remote, "relay", True, "relay"))
        try:
            channel, _ = await noise_client(local, bytes(range(32)), hello, pin=gw.app.keys.noise_pub)
            await server
            kind, body = await channel.recv()
            assert kind == "text" and await channel.recv() is None
            return json.loads(body)
        finally:
            if not server.done():
                server.cancel()
                await asyncio.gather(server, return_exceptions=True)


async def view(gw, token, **extra):
    return await view_hello(gw, {"type": "hello", "mode": "annual_view", "token": token, **extra})


async def test_guest_reads_one_report_without_device_login(app, monkeypatch):
    gw = Gateway(app)
    _, token = share(app)
    before = app.db.all("SELECT node_id FROM devices")
    monkeypatch.setattr(trust, "authenticate", Mock(side_effect=AssertionError("访客不应登录")))
    assert await view(gw, token) == {"type": "annual_view", "html": REPORT}
    assert not gw.conns and not gw.bulks
    assert app.db.all("SELECT node_id FROM devices") == before


async def test_guest_read_goes_through_admit_twice_and_reads_in_a_worker_thread(app, monkeypatch):
    gw = Gateway(app)
    _, token = share(app)
    seen_origins = []
    real_admit = trust.admit

    def admit(a, origin, **kw):
        seen_origins.append(origin)
        return real_admit(a, origin, **kw)

    monkeypatch.setattr(trust, "admit", admit)
    loop_thread = threading.get_ident()
    read_threads = []
    real_read = app.artifacts.shared_guest_html

    def read(tok):
        read_threads.append(threading.get_ident())
        return real_read(tok)

    monkeypatch.setattr(app.artifacts, "shared_guest_html", read)
    assert await view(gw, token) == {"type": "annual_view", "html": REPORT}
    assert len(seen_origins) == 2  # 读之前 + 发之前各一次，均走真实 trust.admit
    assert all(o.public() and o.route == "relay" and o.relayed and o.via_noise for o in seen_origins)
    assert read_threads and read_threads[0] != loop_thread  # 文件读取不在事件循环线程


async def test_guest_drops_report_if_admit_fails_after_read(app, monkeypatch):
    gw = Gateway(app)
    _, token = share(app)
    calls = []
    real_admit = trust.admit

    def admit(a, origin, **kw):
        calls.append(origin)
        if len(calls) == 2:
            raise trust.Denied(403, "lan_only", "changed while reading")
        return real_admit(a, origin, **kw)

    monkeypatch.setattr(trust, "admit", admit)
    assert await view(gw, token) == DENIED
    assert len(calls) == 2


@pytest.mark.parametrize("reason", ["revoked", "expired", "trash", "removed", "other_html", "annual_markdown", "unknown"])
async def test_guest_cannot_read_unavailable_report_or_other_artifact(app, reason):
    if reason == "annual_markdown":
        app.cfg.internet_url = "https://core.example.org"
        aid = app.artifacts.create_for_delivery("年报文本", REPORT, "markdown", session_id=None, delivery_owner="annual_report")["artifact_id"]
        assert app.artifacts.share(aid, link=True)["shared"]
        token = app.db.kv_get(SHARE_OF + aid)
    else:
        aid, token = share(app, annual=reason not in ("other_html", "annual_markdown"))
    if reason == "revoked":
        app.artifacts.unshare(aid)
    elif reason == "expired":
        app.db.kv_set(SHARE_EXPIRES + aid, "1")
    elif reason == "trash":
        app.artifacts.trash(aid)
    elif reason == "removed":
        app.artifacts.remove(aid)
    elif reason == "unknown":
        token = "a" * 24
    assert await view(Gateway(app), token) == DENIED


async def test_bad_guest_hello_plain_ws_and_lan_only_never_read_file(app, monkeypatch):
    gw = Gateway(app)
    read = Mock(side_effect=AssertionError("请求无效时不应读年报"))
    monkeypatch.setattr(app.artifacts, "shared_guest_html", read)
    monkeypatch.setattr(trust, "authenticate", Mock(side_effect=AssertionError("访客不应登录")))
    valid = "a" * 24
    for token in (None, [], {}, True, 1, "", "a" * 23, "a" * 25, "a" * 23 + "/"):
        assert await view(gw, token) == DENIED
    for extra in ({"type": "req"}, {"access_token": "invalid"}, {"last_seq": []}, {"path": "other.html"}):
        assert await view(gw, valid, **extra) == DENIED
    for hello in (
        {"type": "hello", "mode": "annual_view"},  # 缺 token
        {"mode": "annual_view", "token": valid},  # 缺 type
        {"type": "req", "mode": "annual_view", "token": valid},
    ):
        assert await view_hello(gw, hello) == DENIED
    ws = AsyncMock()
    await gw.session(ws, {"type": "hello", "mode": "annual_view", "token": valid}, None, "127.0.0.1", False, "lan")
    ws.send_json.assert_awaited_once_with(DENIED)
    ws.close.assert_awaited_once_with(code=4404)
    app.access.set_mode("lan")
    assert await view(gw, valid) == DENIED
    read.assert_not_called()


async def test_guest_hello_missing_mode_is_not_routed_to_annual_view(app, monkeypatch):
    read = Mock(side_effect=AssertionError("缺 mode 的 hello 不应进年报访客通道"))
    monkeypatch.setattr(app.artifacts, "shared_guest_html", read)
    res = await view_hello(Gateway(app), {"type": "hello", "token": "a" * 24})
    assert res["type"] == "error" and "html" not in res
    read.assert_not_called()


async def test_lan_only_rejection_really_goes_through_admit_before_read(app, monkeypatch):
    gw = Gateway(app)
    _, token = share(app)
    app.access.set_mode("lan")
    calls = []
    real_admit = trust.admit

    def admit(a, origin, **kw):
        calls.append(origin)
        return real_admit(a, origin, **kw)

    monkeypatch.setattr(trust, "admit", admit)
    read = Mock(side_effect=AssertionError("LanOnly 应在读文件之前被 admit 拦住"))
    monkeypatch.setattr(app.artifacts, "shared_guest_html", read)
    assert await view(gw, token) == DENIED
    assert len(calls) == 1  # 只有准入那一次，被真实的 trust.admit 以 lan_only 拒掉
    assert calls[0].public() and calls[0].route == "relay" and calls[0].relayed and calls[0].via_noise
    read.assert_not_called()


async def test_guest_rejects_invalid_utf8_or_oversized_body(app, monkeypatch):
    for body in (b"\xff", b"x" * (GUEST_VIEW_MAX_BYTES + 1)):
        monkeypatch.setattr(app.artifacts, "shared_guest_html", Mock(return_value=body))
        assert await view(Gateway(app), "a" * 24) == DENIED


def test_wrapped_html_filters_synthetic_model_by_id_and_display_name():
    """census._model_name maps '<synthetic>' -> '未标注模型'; wrapped.html P1/P2 model filters must inspect both id and name."""
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "src/pam/annual_report/templates/wrapped.html").read_text(encoding="utf-8")
    assert html.count(r"\u672a\u6807\u6ce8\u6a21\u578b") >= 2
    assert "text(item && (item.id || item.model))" in html
    assert "text(model && (model.id || model.model))" in html
    assert r"!/^(?:unknown|<synthetic>|synthetic|\u672a\u6807\u6ce8\u6a21\u578b)$/i.test(rawName)" in html
    assert r"!/^(?:<synthetic>|unknown|synthetic|\u672a\u6807\u6ce8\u6a21\u578b)$/i.test(rawName)" in html
