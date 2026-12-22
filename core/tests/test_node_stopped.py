# 用户在 Mac 上点停止 / 按 Esc（T-133）：Mac 回 {"ok": false, "error": {"code": "stopped"}}，Core 按用户停止结束这一轮（r2 S13-F4）。
# 入口只在 Nodes.invoke：任何节点命令回 stopped 都同样处理，不靠 computer 工具自己判断，同一轮里 system.run 之类的后续命令不会再发出。
# 跑：uv run pytest tests/test_node_stopped.py
from __future__ import annotations

import asyncio

import pytest

from pam.base.turn_context import CURRENT_SESSION
from pam.mesh.nodes import stopped_by_user

pytestmark = pytest.mark.asyncio

NID = "mac-stop"
CMDS = [{"name": "computer.click", "timeout_ms": 10_000}, {"name": "system.run", "timeout_ms": 10_000}]
STOPPED = {"code": "stopped", "message": "用户在这台 Mac 上停下了 Familiar 的操作，不要再接着操作。"}


def _replying(app, seen: list, ok: bool, error: dict | None = None):
    """假 Mac：记下 invoke 帧，下一拍按给定结果回。"""
    async def send_(frame):
        seen.append(frame)
        if frame.get("type") == "invoke":
            asyncio.get_running_loop().call_soon(lambda: app.nodes.resolve(frame["id"], ok, None, error, owner={NID}))
    return send_


def _mac(app, seen: list, ok: bool, error: dict | None = None):
    app.nodes.register(NID, "MacBook", "macos", CMDS)
    app.nodes.attach(NID, _replying(app, seen, ok, error))


async def test_stopped_by_user_shape():
    assert stopped_by_user({"ok": False, "error": {"code": "stopped"}})
    assert not stopped_by_user({"ok": False, "error": {"code": "busy"}})
    assert not stopped_by_user({"ok": True, "result": {}})
    assert not stopped_by_user({"ok": False, "error": "stopped"})
    assert not stopped_by_user(None)


async def test_node_stopped_ends_turn(app):
    stops: list[str] = []
    app.nodes.on_user_stop = stops.append
    seen: list = []
    _mac(app, seen, ok=False, error=STOPPED)
    token = CURRENT_SESSION.set("s-main")
    try:
        out = await app.nodes.invoke(NID, "computer.click", {"x": 1, "y": 2})
    finally:
        CURRENT_SESSION.reset(token)
    assert out["error"]["code"] == "stopped"  # 结果照常交回（模型和日志看得到为什么停）
    assert stops == ["s-main"]  # 这一轮按用户停止收尾


async def test_other_failures_do_not_stop_turn(app):
    stops: list[str] = []
    app.nodes.on_user_stop = stops.append
    _mac(app, [], ok=False, error={"code": "busy", "message": "Safari 正被另一段对话使用"})
    token = CURRENT_SESSION.set("s-main")
    try:
        await app.nodes.invoke(NID, "computer.click", {"x": 1, "y": 2})
    finally:
        CURRENT_SESSION.reset(token)
    assert stops == []


async def test_stopped_outside_a_turn_is_ignored(app):
    stops: list[str] = []
    app.nodes.on_user_stop = stops.append
    _mac(app, [], ok=False, error=STOPPED)
    await app.nodes.invoke(NID, "computer.click", {"x": 1, "y": 2})  # 没有当前会话：不知道停哪一轮，什么都不做
    assert stops == []


async def test_app_wires_stop_to_user_cancel(app, monkeypatch):
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(app.agent, "cancel", lambda sid, how="user": calls.append((sid, how)) or True)
    _mac(app, [], ok=False, error=STOPPED)
    token = CURRENT_SESSION.set("s-main")
    try:
        await app.nodes.invoke(NID, "system.run", {"cmd": "ls"})
    finally:
        CURRENT_SESSION.reset(token)
    assert calls == [("s-main", "user")]  # 和端上 chat.cancel 同一个停法


async def test_stopped_turn_sends_no_second_invoke(app):
    """回合被停后，同一轮里排在后面的那条命令不再发到 Mac。"""
    seen: list = []
    _mac(app, seen, ok=False, error=STOPPED)

    async def turn():
        await app.nodes.invoke(NID, "computer.click", {"x": 1, "y": 2})
        await asyncio.sleep(0)  # 回合任务被 cancel 后停在这里
        await app.nodes.invoke(NID, "system.run", {"cmd": "rm -rf /tmp/x"})

    task: asyncio.Task | None = None
    app.nodes.on_user_stop = lambda sid: task.cancel()
    token = CURRENT_SESSION.set("s-main")
    try:
        task = asyncio.ensure_future(turn())
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        CURRENT_SESSION.reset(token)
    commands = [f["command"] for f in seen if f.get("type") == "invoke"]
    assert commands == ["computer.click"]
