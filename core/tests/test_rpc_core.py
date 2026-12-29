# rpc.py 单元测试：RpcError、need()、ms()、call() 路由、核心方法签名/返回格式。
# 跑：uv run pytest tests/test_rpc_core.py
from __future__ import annotations

import asyncio
import threading

import pytest

from pam.entry.rpc import Rpc
from pam.chat.sessions import KIND
from pam.base.rpc_base import RpcError, need
from pam.base.timeconv import ms


# ---------- RpcError ----------

def test_rpc_error_carries_code():
    e = RpcError("not_found", "没有这个会话")
    assert e.code == "not_found" and "没有这个会话" in str(e)


def test_rpc_error_is_exception():
    with pytest.raises(RpcError) as exc:
        raise RpcError("bad_request", "缺参")
    assert exc.value.code == "bad_request"


# ---------- need() ----------

def test_need_passes_when_all_present():
    need({"a": 1, "b": 2}, "a", "b")  # 不抛


def test_need_raises_on_missing():
    with pytest.raises(RpcError) as exc:
        need({"a": 1}, "a", "b")
    assert exc.value.code == "bad_request" and "b" in str(exc.value)


def test_need_treats_empty_string_as_missing():
    with pytest.raises(RpcError):
        need({"a": ""}, "a")


def test_need_treats_none_as_missing():
    with pytest.raises(RpcError):
        need({"a": None}, "a")


# ---------- ms() 时间转换 ----------

def test_ms_converts_to_epoch_millis():
    assert ms(1.5) == 1500


def test_ms_none_returns_none():
    assert ms(None) is None


def test_ms_zero_returns_none():
    assert ms(0) is None


# ---------- KIND 映射 ----------

def test_kind_main():
    assert KIND["main"] == "main"


def test_kind_side():
    assert KIND["side"] == "side"


def test_kind_feed_maps_to_discuss():
    assert KIND["feed"] == "discuss"


def test_kind_goal_maps_to_side():
    assert KIND["goal"] == "side"


def test_kind_idea():
    assert KIND["idea"] == "idea"


def test_kind_task():
    assert KIND["task"] == "task"


# ---------- call() 路由 ----------

async def test_call_unknown_method_raises(app):
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    with pytest.raises(RpcError) as exc:
        await rpc.call("nonexistent.method", {})
    assert exc.value.code == "unknown_method"


async def test_call_sessions_get_returns_session(app):
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    app.session_store.main_session_id()
    r = await rpc.call("sessions.get", {"session_id": "main"})
    assert r["session_id"] == "main" and r["is_primary"]


async def test_call_sessions_get_missing_param_raises(app):
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    with pytest.raises(RpcError) as exc:
        await rpc.call("sessions.get", {})
    assert exc.value.code == "bad_request"


async def test_call_sessions_get_not_found(app):
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    with pytest.raises(RpcError) as exc:
        await rpc.call("sessions.get", {"session_id": "nonexistent"})
    assert exc.value.code == "not_found"


async def test_call_sessions_list_returns_list(app):
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    app.session_store.main_session_id()
    r = await rpc.call("sessions.list", {})
    assert "sessions" in r and isinstance(r["sessions"], list)


async def test_call_chat_history_returns_messages(app):
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    app.session_store.main_session_id()
    app.session_store.add_message("main", "user", "你好")
    app.session_store.add_message("main", "assistant", "你好！")
    r = await rpc.call("chat.history", {"session_id": "main"})
    assert "messages" in r and len(r["messages"]) >= 2


async def test_call_chat_history_no_sid_falls_back_to_main(app):
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    app.session_store.main_session_id()
    r = await rpc.call("chat.history", {})  # 缺 session_id → 回退到 main，不报错
    assert "messages" in r and isinstance(r["messages"], list)


async def test_call_session_archive_and_unarchive(app):
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    sid = app.session_store.new_session("side", title="旁聊")
    app.session_store.add_message(sid, "user", "hi")
    await rpc.call("session.archive", {"session_id": sid})
    assert sid not in [x["session_id"] for x in (await rpc.call("sessions.list", {}))["sessions"]]
    await rpc.call("session.unarchive", {"session_id": sid})
    assert sid in [x["session_id"] for x in (await rpc.call("sessions.list", {}))["sessions"]]


async def test_call_session_rename(app):
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    sid = app.session_store.new_session("side", title="旧")
    app.session_store.add_message(sid, "user", "hi")
    await rpc.call("session.rename", {"session_id": sid, "title": "新"})
    rows = await rpc.call("sessions.list", {})
    row = next(x for x in rows["sessions"] if x["session_id"] == sid)
    assert row["title"] == "新"


async def test_call_session_pin(app):
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    sid = app.session_store.new_session("side", title="置顶")
    app.session_store.add_message(sid, "user", "hi")
    await rpc.call("session.pin", {"session_id": sid})
    rows = await rpc.call("sessions.list", {})
    row = next(x for x in rows["sessions"] if x["session_id"] == sid)
    assert row["pinned"]


async def test_call_chat_mark_seen(app):
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    sid = app.session_store.new_session("side")
    app.session_store.add_message(sid, "user", "hi")
    await rpc.call("chat.mark_seen", {"session_id": sid})
    row = app.db.one("SELECT seen_at FROM sessions WHERE session_id=?", (sid,))
    assert row["seen_at"] is not None


async def test_call_artifacts_list_returns_list(app):
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    app.session_store.main_session_id()
    r = await rpc.call("artifacts.list", {"session_id": "main"})
    assert "artifacts" in r and isinstance(r["artifacts"], list)


async def test_call_goals_list_returns_list(app):
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    app.session_store.main_session_id()
    r = await rpc.call("goals.list", {})
    assert "goals" in r and isinstance(r["goals"], list)


async def test_call_devices_list_returns_list(app, monkeypatch):
    rpc = Rpc(app, background=lambda c: asyncio.ensure_future(c))
    app.auth.note_node("mac1", "macos", "书房")
    main = threading.get_ident()
    reads = []
    devices = app.auth.devices

    def read_devices():
        reads.append(threading.get_ident())
        return devices()

    monkeypatch.setattr(app.auth, "devices", read_devices)
    r = await rpc.call("devices.list", {})
    assert "devices" in r and isinstance(r["devices"], list)
    assert any(d["node_id"] == "mac1" and d["name"] == "书房" for d in r["devices"])
    assert len(reads) == 1 and reads[0] != main


