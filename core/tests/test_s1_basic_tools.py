# S1 基础执行工具（第一期契约 T1–T5、T12、T24、T26）：file / exec / tool_search / todo / nothing_to_do / context / memory / device 新注册、
# exec 后台进程管理（list/poll/log/write_stdin/kill）、device_id 路由校验、device.unpair 要确认。
# 用法：cd core && uv run pytest tests/test_s1_basic_tools.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json

from pam.base.tool_api import Action, Tool, ToolContext, action_tool, bind

from conftest import tool_call

RESIDENT = {"file": ["read", "write", "edit"], "exec": ["run", "list", "poll", "log", "write_stdin", "kill"], "tool_search": ["load"],
            "todo": ["write"], "context": ["fetch", "notifications", "media_list", "media_read", "agent_sessions", "explain_run"], "memory": ["search", "get", "note", "close", "explain"],
            "device": ["list", "describe", "state", "invoke", "unpair"]}


def _call(app, name, sid="main", audience="chat", **a):
    t = app.tools.get(name, a)
    return t.handler(app, ToolContext(sid, audience=audience, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), a)


def test_registered_resident_and_old_names_gone(app):
    reg = app.tools
    for n, acts in RESIDENT.items():
        t = reg._tools[n]
        assert t.resident and list(t.actions) == acts
    for n in ("nothing_to_do", "skill_search", "connector_search"):
        assert reg._tools[n].resident and not reg._tools[n].actions
    assert not [n for n in reg.names() if n.startswith(("pam.", "todo.", "device.", "cron.", "user_goal.", "subagent.", "widget."))]


def test_tool_placement_group_default_and_action_override():
    async def handler(app, ctx, args):
        return {"ok": True}

    grouped = action_tool("hybrid_test", "test", {
        "local": Action(handler, placement="local"),
        "inherit": Action(handler),
    }, placement="dual", approval="never")
    assert grouped.placement == "dual"
    assert bind(grouped, "local").placement == "local"
    assert bind(grouped, "inherit").placement == "dual"
    assert Tool("legacy", "", {}, handler, approval="never").placement is None


async def test_file_roundtrip(app, fake_llm):
    fake_llm.push(tool_call("file", action="write", path="notes.md", content="一"), tool_call("file", action="read", path="notes.md"), "好")
    r = await app.agent.run_turn("写个文件", session_id="main")
    assert [c["status"] for c in r["tool_calls"]] == ["ok", "ok"]
    assert r["tool_calls"][0]["name"] == "file.write" and "一" in json.loads(r["tool_calls"][1]["content"])["content"]


async def _logged(app, pid, text, timeout=15):
    end = asyncio.get_running_loop().time() + timeout
    while text not in (await _call(app, "exec.log", proc_id=pid))["output"]:
        assert asyncio.get_running_loop().time() < end, f"{pid} 的输出里一直没有 {text!r}"
        await asyncio.sleep(0.02)


async def test_exec_background_stdin_poll_log_kill(app):
    r = await _call(app, "exec.run", command="read x; echo got-$x; read y; echo end", yield_ms=100, keep_stdin=True)
    assert r["status"] == "running_in_background"
    pid = r["proc_id"]
    w = await _call(app, "exec.write_stdin", proc_id=pid, text="hello\n")
    assert w["written"] == 6 and w["stdin_open"] is True
    await _logged(app, pid, "got-hello")
    p1 = await _call(app, "exec.poll", proc_id=pid)
    assert "got-hello" in p1["output"]
    w = await _call(app, "exec.write_stdin", proc_id=pid, text="go\n", close=True)
    assert w["written"] == 3 and w["stdin_open"] is False
    assert [x["proc_id"] for x in (await _call(app, "exec.list"))["procs"]] == [pid]
    assert (await _call(app, "exec.list", sid="other"))["procs"] == []  # 只看本会话
    await app.procs.wait("main")
    p2 = await _call(app, "exec.poll", proc_id=pid)
    assert p2["status"] == "succeeded" and p2["output"].strip() == "end"  # 从上次 poll 的位置起
    assert (await _call(app, "exec.log", proc_id=pid, lines=1))["output"] == "end"
    slow = await _call(app, "exec.run", command="sleep 5", yield_ms=50)
    k = await _call(app, "exec.kill", proc_id=slow["proc_id"])
    assert k["status"] in ("running", "stopping", "failed")  # 只请求停止；进程确认退出后才写终态、归还名额
    for _ in range(250):
        p = await _call(app, "exec.poll", proc_id=slow["proc_id"])
        if p["status"] == "failed":
            break
        await asyncio.sleep(0.02)
    assert (p["status"], p["reason_code"]) == ("failed", "killed") and not app.procs.undelivered("main")


async def test_exec_stdin_closed_by_default(app):
    r = await _call(app, "exec.run", command="cat; echo done")
    assert r["exit_code"] == 0 and r["output"].strip() == "done"


async def test_device_id_routing_checks(app):
    assert "不是 Mac" in (await _call(app, "file.read", path="x", device_id="echo"))["error"]
    assert "没有设备" in (await _call(app, "exec.run", command="ls", device_id="nope"))["error"]
    assert "只能在 Mac" in (await _call(app, "exec.run", command="beep", lang="applescript"))["error"]


async def test_mac_node_fs_and_run(app):
    app.nodes.register("mac1", "我的 Mac", "macos", [{"name": "fs.read"}, {"name": "fs.write"}, {"name": "system.run"}])
    sent = []

    async def send(frame):
        sent.append(frame)
        res = {"fs.read": {"text": "a\nb"}, "fs.write": {}, "system.run": {"stdout": "ok", "exit_code": 0}}[frame["command"]]
        app.nodes.resolve(frame["id"], True, res)

    app.nodes.attach("mac1", send)
    r = await _call(app, "file.read", path="/Users/me/Documents/x.txt", device_id="mac1")
    assert r["content"] == "a\nb" and r["device_id"] == "mac1"
    e = await _call(app, "file.edit", path="/Users/me/Documents/x.txt", old_string="b", new_string="c", device_id="mac1")
    assert e["replaced"] == 1 and sent[-1]["params"]["content"] == "a\nc"
    x = await _call(app, "exec.run", command="uname", device_id="mac1")
    assert x["stdout"] == "ok" and sent[-1]["command"] == "system.run" and sent[-1]["params"]["cmd"] == "uname"


async def test_device_describe_state_unpair(app):
    d = await _call(app, "device.describe", node_id="echo")
    assert {c["name"] for c in d["commands"]} >= {"echo", "notify"}
    s = await _call(app, "device.state", node_id="echo")
    assert s["unavailable"] == ["battery", "network"]
    said = ToolContext("main", turn={"input_id": app.session_store.add_message("main", "user", "移除这台")}, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    assert "没有设备" in (await app.tools.get("device.unpair", {"node_id": "x"}).handler(app, said, {"node_id": "x"}))["error"]
    assert "对话里" in (await _call(app, "device.unpair", audience="worker", node_id="x"))["error"]  # 出卡与确认见 test_device_unpair.py


async def test_tool_search_load(app):
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    groups = [x["group"] for x in app.tools.deferred_index("chat", 0, app, ctx)]
    assert groups and "file" not in groups
    r = await _call(app, "tool_search.load", groups=[groups[0], "no_such_group"])
    assert groups[0] in r["loaded"] and r["failed"]["no_such_group"] == "没有这个组"
    assert groups[0] in app.tools.loaded(app, "main")
    assert "error" in await _call(app, "tool_search.load")
