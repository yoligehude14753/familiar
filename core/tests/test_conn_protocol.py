# 连接协议（T-375 / T-379 / T-380 / T-384 / T-389）：落后超过补推上限、端带的 epoch 不对时 hello_ok.reset + reset_reason，端全量重拉，不悄悄缺一段；
# 恢复 / 重置后已连的端靠 data.replaced 重拉、错过的带旧 epoch 重连时 reset；握手带协议版本，太旧的端收到 client_too_old；health / hello_ok 带 started_at；停服先发 bye；
# 「只局域网」名册照样完整、由 Core 拒绝公网连接；给手机和外人的地址遵守「只局域网」。
# 跑：uv run pytest tests/test_conn_protocol.py
from __future__ import annotations

import asyncio

import pytest
from test_gateway import WS, client, connect, login  # noqa: F401  夹具

from pam.entry import gateway as gw_mod
from pam.store.events import SESSIONS_UPDATED


def _fill(app, n: int) -> int:
    for i in range(n):
        app.bus.emit(SESSIONS_UPDATED, {"session_id": "main", "i": i})
    return app.bus.last_seq()


async def hello(client, tok, **extra):
    w = WS(await client.ws_connect("/v1/ws"))
    await w.send({"type": "hello", "stream_modes": ["v2"], "access_token": tok, "node_id": "mac1", "platform": "macos", **extra})
    return w, await w.until(lambda f: f.get("type") in ("hello_ok", "error"))


async def test_far_behind_client_told_to_reload_instead_of_partial_replay(client, app):
    app.cfg.replay_max = 5
    tok = (await login(client, app))["access_token"]
    first = _fill(app, 3)
    cur = _fill(app, 10)
    w, ok = await hello(client, tok, last_seq=first, epoch=app.epoch)
    assert ok["reset"] is True and ok["reset_reason"] == "gap" and ok["seq"] >= cur
    await w.send({"type": "ping"})
    await w.until(lambda f: f.get("type") == "pong")
    assert not [f for f in w.frames if f.get("type") == "event" and f["seq"] <= cur]  # 不补最后一段
    await w.ws.close()
    app.cfg.replay_max = 50  # 连上 / 断开本身也会发设备在线事件
    w, ok = await hello(client, tok, last_seq=cur - 3, epoch=app.epoch)  # 没超过上限：照常补推
    assert "reset" not in ok
    await w.until(lambda f: f.get("type") == "event" and f["seq"] == cur)
    await w.ws.close()


async def test_epoch_mismatch_and_seq_rollback_reasons(client, app):
    tok = (await login(client, app))["access_token"]
    cur = _fill(app, 2)
    w, ok = await hello(client, tok, last_seq=cur, epoch="ep_old")
    assert ok["reset_reason"] == "epoch" and ok["epoch"] == app.epoch
    await w.ws.close()
    w, ok = await hello(client, tok, last_seq=cur + 100, epoch=app.epoch)
    assert ok["reset_reason"] == "seq"
    await w.ws.close()


async def test_reset_rpc_notifies_other_devices_and_stale_epoch_reloads(client, app):
    """data.reset 真走一遍：另一台在线设备收到 data.replaced 整页重拉（连接不断）；错过通知、带旧 epoch 重连的端收到 reset_reason=epoch。"""
    from pam.datalife import data_controls as dc

    tok = (await login(client, app))["access_token"]
    w, _ = await connect(client, tok)
    other, _ = await connect(client, (await login(client, app, node_id="phone9"))["access_token"], node_id="phone9")
    old = app.epoch
    r = None
    for _ in range(50):  # 刚连上时后台还在忙（同 test_data_controls.req_while_busy）
        r = await w.req("data.reset", {"verify": {"device": True}, "confirm_name": dc.agent_name(app)}, timeout=30)
        if r.get("error", {}).get("code") != "busy":
            break
        await asyncio.sleep(0.2)
    assert r["result"]["epoch"] != old
    f = await other.until(lambda f: f.get("type") == "event" and f.get("event") == "data.replaced", 5)
    assert f["payload"]["epoch"] == app.epoch
    w2, ok = await hello(client, tok, last_seq=0, epoch=old)
    assert ok["reset_reason"] == "epoch"
    await w2.ws.close()


async def test_old_client_told_to_upgrade_app(client, app, monkeypatch):
    tok = (await login(client, app))["access_token"]
    w, ok = await hello(client, tok, last_seq=0, proto=gw_mod.PROTO)
    assert ok["type"] == "hello_ok" and ok["proto"] == gw_mod.PROTO and ok["min_proto"] == gw_mod.MIN_CLIENT_PROTO
    assert isinstance(ok["started_at"], int) and ok["started_at"] == client.gw.started_at
    await w.ws.close()
    monkeypatch.setattr(gw_mod, "MIN_CLIENT_PROTO", 2)
    w, err = await hello(client, tok, last_seq=0)  # 老端不带 proto 按 0
    assert err["type"] == "error" and err["error"]["code"] == "client_too_old" and "升级" in err["error"]["message"]
    assert err["error"]["min_proto"] == 2


async def test_health_reports_start_time_and_protocol(client, app):
    h = await (await client.get("/v1/health")).json()
    assert h["started_at"] == client.gw.started_at and h["proto"] == gw_mod.PROTO and h["min_proto"] == gw_mod.MIN_CLIENT_PROTO


async def test_bye_sent_before_stopping(client, app):
    tok = (await login(client, app))["access_token"]
    w, _ = await connect(client, tok)
    await client.gw.say_bye()
    assert (await w.until(lambda f: f.get("type") == "bye"))["reason"] == "stopping"


async def test_lan_only_keeps_full_roster_and_open_base_stays_local(client, app):
    app.cfg.public_url, app.cfg.public_url_kind = "", ""
    app.cfg.gw_hosts, app.cfg.internet_url = ["127.0.0.1", "192.168.1.20"], "https://familiar.example.com"
    port = app.cfg.gw_port
    assert app.access.open_base(allow_lan=True) == f"http://192.168.1.20:{port}"  # 给本机手机直接打开：名册第一个（局域网最快）
    assert app.access.open_base() == "https://familiar.example.com"  # 默认（分享 / 对外）：不给局域网地址，有公网入口就用它
    assert app.access.open_base(prefer_public=True) == "https://familiar.example.com"  # 托管网页 / 公网连进来：先给公网（离开家也能开）
    app.access.set_mode("lan")
    assert [r["url"] for r in app.auth.roster()] == [f"http://192.168.1.20:{port}", "https://familiar.example.com"]
    assert app.access.open_base(prefer_public=True) == ""  # 只局域网：公网入口会被拒、局域网也不当对外地址
    assert app.access.open_base(prefer_public=True, allow_lan=True) == f"http://192.168.1.20:{port}"
    from pam.works import workplace
    assert workplace.open_base(app) == f"http://192.168.1.20:{port}"
    app.access.set_mode("public")
    app.cfg.internet_url = ""
