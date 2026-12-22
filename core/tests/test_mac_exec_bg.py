# 落到 Mac 的命令当后台任务（T-135，G-D08-02/03/08/09）：exec.run 带 device_id 前台没等完就转后台、exec.poll 看 Mac 流式报回的输出、
# exec.kill / 聊天停止 / 超时都给 Mac 发 invoke.cancel、这一轮被停时前台那条也发、命令跑到一半 Mac 断线：照结果未知说，连回来补交的结果照样交回、
# Mac 报 confirming 的时间不算执行时限。
# 假 Mac 节点：只记下发给它的帧，由测试决定回什么；执行时限用假时钟（Nodes.clock）推。
# 跑：uv run pytest tests/test_mac_exec_bg.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, Origin

import asyncio
import json

import pytest

from conftest import unwrap_external
from pam.jobs import run_center
from pam.store.db import new_id
from pam.mesh.nodes import UNKNOWN
from pam.runtime.procs import BG_MAX_S
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.tool_api import ToolContext

pytestmark = pytest.mark.asyncio

MAC = "mac-studio-test"
CMDS = [{"name": "system.run", "timeout_ms": 120_000}, {"name": "system.applescript", "timeout_ms": 120_000},
        {"name": "computer.type", "timeout_ms": 30_000}]


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def mac(app, frames: list):
    async def send_(frame):
        frames.append(frame)
    app.nodes.register(MAC, "Mac Studio", "macos", CMDS)
    app.nodes.attach(MAC, send_)
    return send_


async def first(frames: list, typ: str = "invoke") -> dict:
    for _ in range(200):
        hit = [f for f in frames if f["type"] == typ]
        if hit:
            return hit[0]
        await asyncio.sleep(0.005)
    raise AssertionError(f"没发 {typ}")


async def call(app, name, sid="main", **args):
    out = await app.tool_executor.exec_tool(new_id("call"), name, args, ToolContext(sid, turn_id="t-mac", origin=Origin.CHAT, allow=ALLOW_ALL), "mac-host")
    return json.loads(unwrap_external(out["content"]))  # Mac 命令输出算外来内容，交给模型前包了标记（sec T-008）


@pytest.fixture
def quiet(app, monkeypatch):
    app.told = []
    monkeypatch.setattr(app.agent.recovery, "handoff_ready", lambda sid: app.told.append(sid))
    app.nodes.clock = Clock()
    return app


async def test_mac_command_moves_to_background_with_progress_and_result(quiet):
    app, frames = quiet, []
    mac(app, frames)
    r = await call(app, "exec.run", command="sleep 600; echo done", device_id=MAC, yield_ms=0)
    assert r["status"] == "running_in_background" and r["device_id"] == MAC and "不要重跑" in r["note"]
    inv = await first(frames)
    assert inv["command"] == "system.run" and inv["timeout_ms"] == BG_MAX_S * 1000 + 10_000  # Mac 自己的上限给到后台上限
    assert app.nodes.progress(inv["id"], output="step 1\n", owner={MAC})
    p = await call(app, "exec.poll", proc_id=r["proc_id"])
    assert p["status"] == "running" and "step 1" in p["output"] and p["device_id"] == MAC
    row = next(x for x in run_center.delegated_rows(app) if x["kind"] == "command")
    assert row["key"] == r["proc_id"] and row["title"].startswith("sleep 600") and row["last_line"] == "step 1"
    assert {"kind": "device", "name": MAC} in row["resources"]
    assert app.nodes.resolve(inv["id"], True, {"exit_code": 0, "stdout": "done\n"}, owner={MAC})
    await app.procs.items[r["proc_id"]]["task"]
    item = app.procs.items[r["proc_id"]]
    assert item["status"] == "succeeded" and item["result"]["stdout"] == "done\n" and item["result"]["device_id"] == MAC
    assert app.told == ["main"]  # 交回会话
    assert not [f for f in frames if f["type"] == "invoke.cancel"]


async def test_exec_kill_and_chat_stop_really_stop_the_mac_process(quiet):
    app, frames = quiet, []
    mac(app, frames)
    a = await call(app, "exec.run", command="tail -f /var/log/system.log", device_id=MAC, yield_ms=0)
    b = await call(app, "exec.run", command="sleep 1000", device_id=MAC, yield_ms=0)
    ids = [f["id"] for f in frames if f["type"] == "invoke"]
    k = await call(app, "exec.kill", proc_id=a["proc_id"])
    assert k["status"] == "stopping"
    assert app.procs.items[a["proc_id"]]["status"] == "running"
    await asyncio.sleep(0.01)
    assert app.nodes.resolve(ids[0], True, {"exit_code": -15}, owner={MAC})
    await app.procs.items[a["proc_id"]]["task"]
    await asyncio.sleep(0.01)
    assert [f["id"] for f in frames if f["type"] == "invoke.cancel"] == [ids[0]]
    app.agent.cancel("main")  # 聊天里按停止只停这一轮（T-021）：转后台的命令不跟着停
    await asyncio.sleep(0.01)
    assert [f["id"] for f in frames if f["type"] == "invoke.cancel"] == [ids[0]]
    assert app.procs.items[b["proc_id"]]["status"] == "running"
    from pam.jobs import delegated

    assert [(x["kind"], x["key"]) for x in delegated.items(app, "main")] == [("command", b["proc_id"])]
    await delegated.stop(app, "command", b["proc_id"])  # 「交办的事」那一行的停止
    await asyncio.sleep(0.01)
    assert [f["id"] for f in frames if f["type"] == "invoke.cancel"] == ids
    assert app.procs.items[b["proc_id"]]["status"] == "running"
    assert app.nodes.resolve(ids[1], True, {"exit_code": -15}, owner={MAC})
    await app.procs.items[b["proc_id"]]["task"]
    assert app.procs.items[b["proc_id"]]["status"] == "cancelled"
    assert app.told == []


async def test_runs_stop_rpc_stops_a_mac_command(quiet):
    app, frames = quiet, []
    mac(app, frames)
    r = await call(app, "exec.run", command="sleep 1000", device_id=MAC, yield_ms=0)
    assert (await Rpc(app, background=lambda c: None).call("runs.stop", {"kind": "command", "key": r["proc_id"]}, None))["status"] == "stopping"
    await asyncio.sleep(0.01)
    assert [f["type"] for f in frames] == ["invoke", "invoke.cancel"]
    assert [x for x in run_center.delegated_rows(app) if x["kind"] == "command"]
    assert app.nodes.resolve(frames[0]["id"], True, {"exit_code": -15}, owner={MAC})
    await app.procs.items[r["proc_id"]]["task"]
    assert not [x for x in run_center.delegated_rows(app) if x["kind"] == "command"]


async def test_background_limit_counts_run_time_and_stops_mac(quiet, monkeypatch):
    from pam.runtime import procs as procs_mod

    app, frames = quiet, []
    mac(app, frames)
    monkeypatch.setattr(procs_mod, "BG_MAX_S", 100)
    r = await call(app, "exec.run", command="make all", device_id=MAC, yield_ms=0)
    inv = await first(frames)
    app.nodes.progress(inv["id"], phase="confirming", owner={MAC})
    app.nodes.clock.t += 500  # 等确认框 500 s：不算
    app.nodes.progress(inv["id"], phase="running", owner={MAC})
    await asyncio.sleep(0.01)
    assert app.procs.items[r["proc_id"]]["status"] == "running"
    app.nodes.clock.t += 101  # 真跑了 101 s：超了
    app.nodes.progress(inv["id"], output="x", owner={MAC})
    await first(frames, "invoke.cancel")
    item = app.procs.items[r["proc_id"]]
    assert item["status"] == "running" and item["reason_code"] == "stopping"
    assert app.nodes.resolve(inv["id"], True, {"exit_code": -15}, owner={MAC})
    await asyncio.wait_for(item["task"], 1)
    assert (item["status"], item.get("reason_code")) == ("failed", "killed")
    await asyncio.sleep(0.01)
    assert [f["id"] for f in frames if f["type"] == "invoke.cancel"] == [inv["id"]]


async def test_confirm_time_not_counted_in_foreground_wait(quiet):
    app, frames = quiet, []
    mac(app, frames)
    job = asyncio.ensure_future(call(app, "exec.run", command="ls ~", device_id=MAC, yield_ms=10_000))
    inv = await first(frames)
    app.nodes.progress(inv["id"], phase="confirming", owner={MAC})
    app.nodes.clock.t += 300  # 用户 5 分钟后才点「允许」
    app.nodes.progress(inv["id"], phase="running", owner={MAC})
    app.nodes.clock.t += 2
    app.nodes.progress(inv["id"], output="Desktop\n", owner={MAC})
    await asyncio.sleep(0.01)
    assert not job.done()
    app.nodes.resolve(inv["id"], True, {"exit_code": 0, "stdout": "Desktop\n"}, owner={MAC})
    r = await asyncio.wait_for(job, 1)
    assert r["exit_code"] == 0 and r["stdout"] == "Desktop\n" and "proc_id" not in r


async def test_foreground_timeout_counts_without_confirm(quiet):
    app, frames = quiet, []
    mac(app, frames)
    job = asyncio.ensure_future(call(app, "exec.run", command="ls ~", device_id=MAC, yield_ms=10_000))
    inv = await first(frames)
    app.nodes.clock.t += 11
    app.nodes.progress(inv["id"], output=".", owner={MAC})
    r = await asyncio.wait_for(job, 1)
    assert r["status"] == "running_in_background"  # 没等确认、真跑超了才转后台


async def test_turn_cancel_stops_foreground_mac_command(quiet):
    app, frames = quiet, []
    mac(app, frames)
    job = asyncio.ensure_future(app.nodes.invoke(MAC, "computer.type", {"text": "很长的一段字"}))
    inv = await first(frames)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    await asyncio.sleep(0.01)
    assert [f for f in frames if f["type"] == "invoke.cancel"] == [{"type": "invoke.cancel", "id": inv["id"]}]


async def test_invoke_timeout_stops_mac_action(quiet):
    app, frames = quiet, []
    mac(app, frames)
    job = asyncio.ensure_future(app.nodes.invoke(MAC, "computer.type", {"text": "x"}))
    inv = await first(frames)
    app.nodes.clock.t += 31
    app.nodes._inv[inv["id"]].changed.set()
    with pytest.raises(Exception) as e:
        await asyncio.wait_for(job, 1)
    assert getattr(e.value, "outcome", None) == UNKNOWN and "超时" in str(e.value)
    await asyncio.sleep(0.01)
    assert [f["id"] for f in frames if f["type"] == "invoke.cancel"] == [inv["id"]]


async def test_cancel_while_offline_sent_on_reconnect(quiet):
    app, frames = quiet, []
    conn = mac(app, frames)
    r = await call(app, "exec.run", command="sleep 1000", device_id=MAC, yield_ms=0)
    inv = await first(frames)
    app.nodes.detach(MAC, conn)
    await call(app, "exec.kill", proc_id=r["proc_id"])
    assert not [f for f in frames if f["type"] == "invoke.cancel"]
    later: list = []

    async def send2(frame):
        later.append(frame)
    app.nodes.attach(MAC, send2)
    await asyncio.sleep(0.01)
    assert later == [{"type": "invoke.cancel", "id": inv["id"]}]


async def test_android_invokes_never_get_invoke_cancel(quiet):
    app, frames = quiet, []

    async def send_(frame):
        frames.append(frame)
    app.nodes.register("android-x", "Phone", "android", [{"name": "phone.task", "timeout_ms": 10_000}])
    app.nodes.attach("android-x", send_)
    job = asyncio.ensure_future(app.nodes.invoke("android-x", "phone.task", {}))
    await first(frames)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    await asyncio.sleep(0.01)
    assert [f["type"] for f in frames] == ["invoke"]


async def test_progress_rpc_checks_owner(quiet):
    app, frames = quiet, []
    mac(app, frames)
    await call(app, "exec.run", command="sleep 1000", device_id=MAC, yield_ms=0)
    inv = await first(frames)

    class Conn:
        node_ids = {"someone-else"}
    rpc = Rpc(app, background=lambda c: None)
    with pytest.raises(RpcError):
        await rpc.call("client.invoke.progress", {"invoke_id": inv["id"], "output": "spoof"}, Conn())
    Conn.node_ids = {MAC}
    assert await rpc.call("client.invoke.progress", {"invoke_id": inv["id"], "output": "ok", "phase": "confirming"}, Conn()) == {}
    assert app.nodes._inv[inv["id"]].phase == "confirming"


async def test_mac_drops_mid_command_result_handed_back_after_reconnect(quiet):
    app, frames = quiet, []
    conn = mac(app, frames)
    job = asyncio.ensure_future(call(app, "exec.run", command="sleep 50 && date > ~/done.txt", device_id=MAC))
    inv = await first(frames)
    app.nodes.detach(MAC, conn)  # 用户关了 App / 网络断了
    r = await asyncio.wait_for(job, 1)
    assert r["outcome"] == UNKNOWN and "不要说没做成" in r["note"] and "自动交回" in r["note"] and r["status"] == "running_in_background"
    item = app.procs.items[r["proc_id"]]
    assert item["status"] == "running"

    async def send2(frame):
        frames.append(frame)
    app.nodes.attach(MAC, send2)  # Mac 连回来，补交留着的结果
    assert app.nodes.resolve(inv["id"], True, {"exit_code": 0, "stdout": ""}, owner={MAC})
    await asyncio.wait_for(item["task"], 1)
    assert item["status"] == "succeeded" and item["result"]["exit_code"] == 0 and app.told == ["main"]


async def test_mac_command_when_background_full_stops_instead_of_moving(quiet, monkeypatch):
    """后台命令到顶（gate 第 4 块）：Mac 上的命令照样发出去在前台等；跑不完转不了后台，叫 Mac 停掉。"""
    app, frames = quiet, []
    mac(app, frames)
    orig = run_center.limit
    monkeypatch.setattr(run_center, "limit", lambda k, d: 1 if k == "runs.bg_commands" else orig(k, d))
    monkeypatch.setattr(app.cfg, "exec_timeout_s", 0.2)
    app.procs.items["proc_x"] = {"status": "running", "session_id": "main"}
    try:
        job = asyncio.create_task(call(app, "exec.run", command="sleep 600", device_id=MAC, yield_ms=0))
        inv = await first(frames)
        app.nodes.clock.t += 1
        app.nodes.progress(inv["id"], output="waiting", owner={MAC})
        r = await job
        assert "转不了后台" in r["error"] and r["device_id"] == MAC
        assert any(f["type"] == "invoke" for f in frames)  # 前台照起：命令确实发到了 Mac
        await first(frames, "invoke.cancel")
        assert [k for k, i in app.procs.items.items() if i["status"] == "running"] == ["proc_x"]
    finally:
        app.procs.items.pop("proc_x", None)
