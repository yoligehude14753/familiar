# 补扫 核心3c（chat / entry）：点卡后话没发出去要退回
import asyncio
import os
import time

import pytest

import pam.ingest.uploads as up
from conftest import tool_call
from pam.base.rpc_base import RpcError
from pam.chat import user_input
from pam.entry.rpc import Rpc
from test_gateway import client, login  # noqa: F401  （client 是夹具）


def rpc(app):
    return Rpc(app, background=lambda c: asyncio.ensure_future(c))


# ---------- 组 1：点卡 → 话没发出去，卡不能留在「已选」 ----------
def _boom(*a, **k):
    raise RpcError("text_too_long", "这条消息太长了")


async def test_list_card_click_that_cannot_send_leaves_card_selectable(app, monkeypatch):
    p = app.presentations.create("generic_list", {"title": "", "items": [{"title": "甲店", "sendText": "订甲店"}]}, "main")
    r, pid = rpc(app), p["presentation_id"]
    monkeypatch.setattr(user_input, "take", _boom)
    with pytest.raises(RpcError) as e:
        await r.call("chat.list.select", {"presentation_id": pid, "index": 1})
    assert e.value.code == "text_too_long"
    assert app.presentations.get(pid)["state"] == {}  # 没发出去：不能显示「已选」
    monkeypatch.undo()
    out = await r.call("chat.list.select", {"presentation_id": pid, "index": 1})  # 还能再点，这回发出去
    assert out["state"]["selectedText"] == "订甲店"


async def test_option_card_click_that_cannot_send_restores_state_and_event(app, monkeypatch):
    p = app.presentations.create("option", {"prompt": "", "options": [{"text": "订周五"}, {"text": "订周六"}]}, "main")
    r, pid = rpc(app), p["presentation_id"]
    monkeypatch.setattr(user_input, "take", _boom)
    with pytest.raises(RpcError):
        await r.call("chat.option.select", {"presentation_id": pid, "index": 1})
    assert app.presentations.get(pid)["state"] == {}
    last = [e["payload"] for e in app.bus.since(0, 100000) if e["event"] == "delta.presentation"][-1]
    assert last["presentation_id"] == pid and last["state"] == {} and last["update"] is True  # 各端也退回可点
    monkeypatch.undo()
    assert (await r.call("chat.option.select", {"presentation_id": pid, "index": 2}))["state"]["selectedText"] == "订周六"


