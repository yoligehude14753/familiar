# 首屏互装建议（home.install_hint / .dismiss）：电脑端没手机、手机端没电脑时出卡；浏览器临时登录不算电脑（Windows 版除外）；关掉跨设备一致。
from __future__ import annotations

import json

import pytest

from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


async def show(r, want):
    return (await r.call("home.install_hint", {"want": want}))["show"]


async def test_no_devices_shows_both(app):
    r = rpc(app)
    assert await show(r, "phone") and await show(r, "computer")
    with pytest.raises(RpcError):
        await r.call("home.install_hint", {"want": "tablet"})


async def test_installed_app_hides_card(app):
    r = rpc(app)
    app.auth.upsert_device("and-1", "android", "Redmi")
    assert not await show(r, "phone") and await show(r, "computer")
    app.auth.upsert_device("mac-1", "macos", "MacBook")
    assert not await show(r, "computer")


async def test_browser_login_is_not_a_computer_but_windows_app_is(app):
    r = rpc(app)
    app.auth.upsert_device("web-1", "web", "浏览器")
    app.auth.upsert_device("web-2", "web", "Android 浏览器", "phone")
    assert await show(r, "computer") and await show(r, "phone")
    app.db.kv_set("agent_ingest.devices", json.dumps({"web-1": {"platform": "windows", "home": "C:\\Users\\u"}}))
    assert not await show(r, "computer")


async def test_removed_device_counts_as_missing(app):
    r = rpc(app)
    app.auth.upsert_device("and-1", "android", "Redmi")
    app.auth.remove_device("and-1")
    assert await show(r, "phone")


async def test_dismiss_is_shared_and_per_kind(app):
    r = rpc(app)
    seq0 = app.db.one("SELECT COALESCE(MAX(seq),0) AS s FROM events")["s"]
    d = await r.call("home.install_hint.dismiss", {"want": "phone"})
    assert d == {"want": "phone", "has": False, "dismissed": True, "show": False}
    assert not await show(rpc(app), "phone")  # 另一台设备的连接看到的也是关掉
    assert await show(r, "computer")
    ev = app.db.all("SELECT payload FROM events WHERE type='home.updated' AND seq>?", (seq0,))
    assert json.loads(ev[-1]["payload"]) == {"change": "install_hint"}
