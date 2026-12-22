# 节点短暂断线（bugs-0.3.9.2 A5 / A9）：invoke(survive_s>0) 断线后不立即失败，节点 survive_s 秒内重连并交结果就算数；
# 有意踢掉（detach(send=None)）照旧立即失败；left_within / wait_online 给 phone.use 判「在重连」。
# 跑：uv run pytest tests/test_node_survive.py
from __future__ import annotations

import asyncio

import pytest

from pam.mesh.nodes import NodeError

pytestmark = pytest.mark.asyncio

NID = "android-survive"
CMDS = [{"name": "phone.task", "timeout_ms": 10_000}]


def _hold(seen: list):
    async def send_(frame):
        seen.append(frame)
    return send_


async def _started(seen: list) -> dict:
    for _ in range(100):
        if seen:
            return seen[-1]
        await asyncio.sleep(0.01)
    raise AssertionError("invoke 没发出去")


async def test_survivable_invoke_takes_result_after_reconnect(app):
    app.nodes.register(NID, "Note 13", "android", CMDS)
    seen: list = []
    first = _hold(seen)
    app.nodes.attach(NID, first)
    job = asyncio.ensure_future(app.nodes.invoke(NID, "phone.task", {"goal": "x"}, survive_s=5))
    frame = await _started(seen)
    app.nodes.detach(NID, first)  # 心跳误判 / 网络抖一下
    assert app.nodes.left_within(NID, 30) and not app.nodes.online(NID)
    await asyncio.sleep(0.05)
    assert not job.done()  # 没当场判失败
    app.nodes.attach(NID, _hold(seen))
    assert not app.nodes.left_within(NID, 30)
    assert app.nodes.resolve(frame["id"], True, {"outcome": "done"}, owner={NID})
    assert (await job)["result"] == {"outcome": "done"}


async def test_survivable_invoke_fails_when_node_stays_away(app):
    app.nodes.register(NID, "Note 13", "android", CMDS)
    seen: list = []
    first = _hold(seen)
    app.nodes.attach(NID, first)
    job = asyncio.ensure_future(app.nodes.invoke(NID, "phone.task", {}, survive_s=0.2))
    await _started(seen)
    app.nodes.detach(NID, first)
    with pytest.raises(NodeError) as e:
        await asyncio.wait_for(job, 2)
    assert "没连回来" in str(e.value)


async def test_plain_invoke_and_kick_still_fail_immediately(app):
    app.nodes.register(NID, "Note 13", "android", CMDS)
    seen: list = []
    first = _hold(seen)
    app.nodes.attach(NID, first)
    plain = asyncio.ensure_future(app.nodes.invoke(NID, "phone.task", {}))
    await _started(seen)
    app.nodes.detach(NID, first)
    with pytest.raises(NodeError):
        await asyncio.wait_for(plain, 1)
    app.nodes.attach(NID, first)
    kept = asyncio.ensure_future(app.nodes.invoke(NID, "phone.task", {}, survive_s=30))
    await asyncio.sleep(0.02)
    app.nodes.detach(NID)  # 移除设备 / 重新配对
    with pytest.raises(NodeError):
        await asyncio.wait_for(kept, 1)


async def test_wait_online(app):
    app.nodes.register(NID, "Note 13", "android", CMDS)
    assert not await app.nodes.wait_online(NID, 0.05, poll_s=0.01)
    asyncio.get_running_loop().call_later(0.05, app.nodes.attach, NID, _hold([]))
    assert await app.nodes.wait_online(NID, 1, poll_s=0.01)
