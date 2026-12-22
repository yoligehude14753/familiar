# device.invoke 直接发 system.run / system.applescript 也要过危险命令闸（和 exec.run{device_id} 同一件事，不能绕路）。
# 跑：uv run pytest tests/test_device_invoke_danger.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL

import asyncio
import json

import pytest

from conftest import unwrap_external
from pam.base.tool_api import ToolContext
from pam.jobs.approval_card import DANGER_TOOL
from pam.store.db import new_id

pytestmark = pytest.mark.asyncio
MAC = "mac-invoke-test"


def mac(app, frames):
    async def send_(frame):
        frames.append(frame)
    app.nodes.register(MAC, "Mac Studio", "macos", [{"name": "system.run", "timeout_ms": 120_000}, {"name": "system.applescript", "timeout_ms": 120_000}])
    app.nodes.attach(MAC, send_)


async def invoke(app, command, params):
    ctx = ToolContext("main", origin="chat", turn_id=new_id("turn"), allow=ALLOW_ALL)
    return await app.tool_executor.exec_tool(new_id("call"), "device", {"action": "invoke", "node_id": MAC, "command": command, "params": params}, ctx, "msg-host")


async def card(app):
    for _ in range(400):
        rows = app.db.all("SELECT * FROM approvals WHERE tool=? AND status='pending' AND audit=0", (DANGER_TOOL,))
        if rows:
            return app.sentinel.view(rows[-1])
        await asyncio.sleep(0.01)
    raise AssertionError("没出危险命令卡")


async def test_dangerous_system_run_waits_for_card_and_denied_is_not_sent(app):
    frames: list = []
    mac(app, frames)
    t = asyncio.create_task(invoke(app, "system.run", {"cmd": "rm -rf ~/Downloads/old"}))
    v = await card(app)
    assert v["kind"] == "danger" and v["card"]["device_id"] == MAC and [x["key"] for x in v["card"]["classes"]] == ["rm_rf"]
    assert not frames and not t.done()  # 批之前命令没发给 Mac
    app.sentinel.decide(v["approval_id"], "deny", by={"via": "card"})
    out = await t
    assert not frames and "没有执行" in out["content"]
    body = json.loads(unwrap_external(out["content"]))
    assert out["status"] == "denied" and out["approval"]["approval_id"] == v["approval_id"]
    assert body["business_status"] == "not_run" and body["retryable"] is False
    assert body["fail"]["kind"] == "denied" and body["fail"]["tool"] == "device.invoke"


async def test_dangerous_applescript_approved_is_sent_and_card_gets_real_result(app):
    frames: list = []
    mac(app, frames)
    t = asyncio.create_task(invoke(app, "system.applescript", {"script": 'do shell script "rm -rf /tmp/x" with administrator privileges'}))
    v = await card(app)
    assert v["card"]["lang"] == "applescript"
    app.sentinel.decide(v["approval_id"], "allow_once", by={"via": "card"})
    for _ in range(200):
        if frames:
            break
        await asyncio.sleep(0.01)
    assert frames and frames[0]["command"] == "system.applescript"
    assert app.nodes.resolve(frames[0]["id"], True, {"exit_code": 3, "stderr": "boom"}, owner={MAC})
    await t
    o = app.sentinel.view(app.db.one("SELECT * FROM approvals WHERE approval_id=?", (v["approval_id"],)))["outcome"]
    assert o["state"] == "ran_failed"  # 卡上写真实结果：命令报错，不是「已执行」


async def test_harmless_system_run_goes_straight_through_without_card(app):
    frames: list = []
    mac(app, frames)
    t = asyncio.create_task(invoke(app, "system.run", {"cmd": "uptime"}))
    for _ in range(200):
        if frames:
            break
        await asyncio.sleep(0.01)
    assert frames and frames[0]["params"]["cmd"] == "uptime"
    assert app.nodes.resolve(frames[0]["id"], True, {"exit_code": 0, "stdout": "up"}, owner={MAC})
    out = await t
    assert out["status"] == "ok" and "up" in unwrap_external(out["content"])
    assert not app.db.all("SELECT 1 FROM approvals WHERE tool=?", (DANGER_TOOL,))
