# 主栏跨设备同步（pam.nav_bar，proto/CONTRACT.md「主栏」）：默认三个（聊 / 动态 / 目标，D7）、存 kv、发 nav.bar.updated、null 恢复默认、坏输入 bad_request。
# 产物（artifacts）已移进设置、日记（diaries）已下线：这两项读出来丢掉、set 也不收。
import asyncio

import pytest

from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


def rpc(app):
    return Rpc(app, background=lambda c: asyncio.ensure_future(c))


def events(app):
    return [e["payload"] for e in app.bus.since(0, 100000) if e["event"] == "nav.bar.updated"]


async def test_default_is_three_main_entries(app):
    assert await rpc(app).call("nav.bar.get", {}) == {"pinned": ["chat", "feed", "goals"], "default": ["chat", "feed", "goals"], "max": 5, "custom": False}


async def test_set_persists_and_emits(app):
    r = rpc(app)
    out = await r.call("nav.bar.set", {"pinned": ["memory", "chat", "goals", "memory", "diaries"]})
    assert out["pinned"] == ["memory", "chat", "goals"] and out["custom"] is True
    assert (await r.call("nav.bar.get", {}))["pinned"] == ["memory", "chat", "goals"]
    assert events(app)[-1]["pinned"] == ["memory", "chat", "goals"]
    # 聊天移不走：没带就补在最前；不认识的页面 id 原样留着（新版端加的页面，旧端忽略）
    assert (await r.call("nav.bar.set", {"pinned": ["feed", "future_page"]}))["pinned"] == ["chat", "feed", "future_page"]


async def test_artifacts_and_diaries_are_never_stored(app):
    """产物进设置、日记下线：老的 kv / 老端存进来都要被丢掉（一台改了，别的设备一起消失）。"""
    r = rpc(app)
    assert (await r.call("nav.bar.set", {"pinned": ["artifacts", "diaries"]}))["pinned"] == ["chat"]
    app.db.kv_set("nav.bar", '["chat", "artifacts", "feed", "diaries"]')  # 升级前存下的
    assert (await r.call("nav.bar.get", {}))["pinned"] == ["chat", "feed"]


async def test_null_resets_to_default(app):
    r = rpc(app)
    await r.call("nav.bar.set", {"pinned": ["chat", "memory"]})
    out = await r.call("nav.bar.set", {"pinned": None})
    assert out["pinned"] == ["chat", "feed", "goals"] and out["custom"] is False
    assert app.db.kv_get("nav.bar") is None
    assert events(app)[-1]["custom"] is False


@pytest.mark.parametrize("bad", [{}, {"pinned": "chat"}, {"pinned": [1]}, {"pinned": ["Chat"]}, {"pinned": ["../x"]}, {"pinned": ["a"] * 33}])
async def test_bad_input_rejected(app, bad):
    r = rpc(app)
    with pytest.raises(RpcError) as e:
        await r.call("nav.bar.set", bad)
    assert e.value.code == "bad_request"
    assert (await r.call("nav.bar.get", {}))["custom"] is False


async def test_corrupt_kv_falls_back_to_default(app):
    app.db.kv_set("nav.bar", "{not json")
    assert (await rpc(app).call("nav.bar.get", {}))["pinned"] == ["chat", "feed", "goals"]
