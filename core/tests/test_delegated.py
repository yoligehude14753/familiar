# 「交办的事」（T-021，pam.delegated）：chat.delegated 列出一个会话派出去、还在做的事，每行能单停（runs.stop）；
# 停止键 / chat.cancel / /stop 只停这一轮、不连带，停止汇报和 chat.cancel 都说后台还有几件；删对话时全部停；
# 浏览器任务从哪停都记已停止、收回窗口；定时任务「停止这一次」。
# 跑：uv run pytest tests/test_delegated.py
from __future__ import annotations

import asyncio

import pytest

from pam.jobs import delegated, run_center, stop_report
from pam.store.db import now
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from test_mac_exec_bg import MAC, Clock, call, first as first_invoke, mac



@pytest.fixture
def quiet(app, monkeypatch):
    app.told = []
    monkeypatch.setattr(app.agent.recovery, "handoff_ready", lambda sid: app.told.append(sid))
    app.nodes.clock = Clock()
    return app


def rpc(app):
    return Rpc(app, background=lambda c: None)


def wf_row(app, rid: str, sid: str = "main", status: str = "running") -> None:
    with app.db.write() as c:
        c.execute("INSERT INTO wf_runs(run_id, session_id, name, script_sha, script_path, status, created_at, started_at) VALUES(?,?,?,?,?,?,?,?)",
                  (rid, sid, "整理周报", "x", "/tmp/x.py", status, now(), now()))


async def test_list_and_stop_one_command_while_chat_cancel_leaves_it(quiet):
    app, frames = quiet, []
    mac(app, frames)
    r = await call(app, "exec.run", command="sleep 1000", device_id=MAC, yield_ms=0)
    items = (await rpc(app).call("chat.delegated", {"session_id": "main"}, None))["items"]
    assert [(x["kind"], x["key"], x["state"]) for x in items] == [("command", r["proc_id"], "running")]
    assert items[0]["title"].startswith("sleep 1000") and items[0]["started_at"] and items[0]["view"] == {"proc_id": r["proc_id"]}
    assert app.agent.background_count("main") == 1
    got = await rpc(app).call("chat.cancel", {"session_id": "main"}, None)  # 停止键：只停这一轮
    # 块2：回执带 stopped / turn_id（C1-04）——这里没有在跑的回合，停的是「这一轮 / 派出去的事」这个整体，stopped 照旧按停没停下来判
    assert {k: got[k] for k in ("how", "background")} == {"how": "user", "background": 1} and "stopped" in got and "turn_id" in got
    assert app.procs.items[r["proc_id"]]["status"] == "running"
    view = await rpc(app).call("chat.delegated.view", {"kind": "command", "key": r["proc_id"]}, None)
    assert view["kind"] == "command" and view["status"] == "running"
    assert (await rpc(app).call("runs.stop", {"kind": "command", "key": r["proc_id"]}, None))["status"] == "stopping"  # 只是请求停止：Mac 确认退出前不算停
    await asyncio.sleep(0.01)
    assert [f["type"] for f in frames] == ["invoke", "invoke.cancel"]
    stopping_items = (await rpc(app).call("chat.delegated", {"session_id": "main"}, None))["items"]
    assert [(x["key"], x["state"]) for x in stopping_items] == [(r["proc_id"], "stopping")]
    assert (await rpc(app).call("chat.delegated", {}, None))["items"] == stopping_items
    assert app.agent.background_count("main") == 1
    invoke_id = next(f["id"] for f in frames if f["type"] == "invoke")
    assert app.nodes.resolve(invoke_id, True, {"exit_code": -15}, owner={MAC})
    await app.procs.items[r["proc_id"]]["task"]
    assert app.procs.items[r["proc_id"]]["status"] == "cancelled"
    assert (await rpc(app).call("chat.delegated", {"session_id": "main"}, None))["items"] == []


async def test_subagent_is_queued_until_it_takes_a_session_slot(quiet, fake_llm, monkeypatch):
    from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext

    app = quiet
    monkeypatch.setattr(app.subagents, "_per_session", lambda pol: 1)
    ctx = ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    running, finish = asyncio.Event(), asyncio.Event()

    async def hold(messages):
        running.set()
        await finish.wait()

    fake_llm.hook = hold
    a = await app.subagents.spawn(ctx, "整理会议纪要", target_node_id=None)
    # 同步登记，尚未取位，即使 position 为零也还没有开工。
    assert app.subagents.position(a["agent_id"], "main") == 0
    assert delegated.items(app, "main")[0]["state"] == "queued"
    await asyncio.wait_for(running.wait(), 5)
    b = await app.subagents.spawn(ctx, "核对时间", target_node_id=None)
    tasks = [app.subagents.tasks[x["agent_id"]] for x in (a, b)]
    try:
        rows = (await rpc(app).call("chat.delegated", {"session_id": "main"}))["items"]
        assert [(x["key"], x["state"]) for x in rows] == [(a["agent_id"], "running"), (b["agent_id"], "queued")]
        assert rows[1]["position"] == 1
    finally:
        finish.set()
        await asyncio.gather(*tasks)
    assert delegated.items(app, "main") == []


async def test_workflow_row_and_stop(app):
    wf_row(app, "wf_1")
    items = delegated.items(app, "main")
    assert [(x["kind"], x["key"], x["title"]) for x in items] == [("workflow", "wf_1", "整理周报")] and items[0]["view"] == {"run_id": "wf_1"}
    assert delegated.items(app, "other") == []
    await rpc(app).call("runs.stop", {"kind": "workflow", "key": "wf_1"}, None)
    assert app.db.one("SELECT status FROM wf_runs WHERE run_id='wf_1'")["status"] == "cancelled"
    assert delegated.items(app, "main") == []


async def test_runs_stop_unknown(app):
    with pytest.raises(RpcError) as e:
        await rpc(app).call("runs.stop", {"kind": "subagent", "key": "nope"}, None)
    assert e.value.code == "not_found"
    with pytest.raises(RpcError) as e:
        await rpc(app).call("runs.stop", {"kind": "goal", "key": "x"}, None)
    assert e.value.code == "bad_request"  # 块 6：参数不对对外只有一个码（invalid_params 已并入 bad_request）
    with pytest.raises(RpcError) as e:
        await rpc(app).call("runs.stop", {"kind": "scheduled", "key": "run_x"}, None)
    assert e.value.code == "not_found"


async def test_delete_session_stops_everything(app):
    wf_row(app, "wf_2", sid="side1")
    await app.agent.stop_and_wait(["side1"], timeout_s=0.1)
    assert app.db.one("SELECT status FROM wf_runs WHERE run_id='wf_2'")["status"] == "cancelled"


async def test_stop_report_says_how_many_are_still_going():
    assert stop_report.with_going(None, 0, "zh") is None
    assert stop_report.with_going("已停止。停下之前做了 1 步：", 0, "zh") == "已停止。停下之前做了 1 步："
    one = stop_report.with_going(None, 2, "zh")
    assert one.startswith("已停止。后台还有 2 件在做") and "交办的事" in one
    assert stop_report.with_going("x", 1, "en").endswith("above the input.")


async def test_scheduled_stop_this_once_for_a_stale_running_row(app):
    with app.db.write() as c:
        c.execute("INSERT INTO tasks(job_id, kind, title, schedule_key, enabled, created_at, updated_at) VALUES('job_1','agent','每天看天气','every:1d',1,?,?)",
                  (now(), now()))
        c.execute("INSERT INTO task_runs(run_id, job_id, trigger, status, started_at) VALUES('run_1','job_1','schedule','running',?)", (now(),))
    assert (await rpc(app).call("runs.stop", {"kind": "scheduled", "key": "run_1"}, None))["status"] == "cancelled"
    row = app.db.one("SELECT status, error FROM task_runs WHERE run_id='run_1'")
    assert (row["status"], row["error"]) == ("cancelled", "stopped")
    assert app.db.one("SELECT enabled FROM tasks WHERE job_id='job_1'")["enabled"] == 1  # 任务本身照排程


# ---- 2026-11-16 V3：底栏「1 件事在后台做 · 后台命令 · ls -lh …已做 N 分钟」留了 20 多分钟，还带着 Mac 的路径 ----

async def test_mac_command_leaves_bar_when_mac_stays_offline_and_returns_with_it(quiet):
    app, frames = quiet, []
    conn = mac(app, frames)
    r = await call(app, "exec.run", command="ls -lh /Users/yoli/Movies", device_id=MAC, yield_ms=0)
    inv = await first_invoke(frames)
    app.nodes.detach(MAC, conn)  # Mac 睡了 / App 退出：连接断开，命令留着等它连回来补交
    keys = lambda: [x["key"] for x in delegated.items(app, "main")]  # noqa: E731
    assert keys() == [r["proc_id"]] and delegated.count(app, "main") == 1  # 刚断：当它在重连，条还在
    app.nodes._left[MAC] -= delegated.OFFLINE_SHOW_S + 1  # 断了一阵还没回来
    assert keys() == [] and delegated.count(app, "main") == 0
    assert app.procs.items[r["proc_id"]]["status"] == "running"  # 命令本身没丢：等 Mac 连回来补交
    assert [x["key"] for x in run_center.delegated_rows(app) if x["kind"] == "command"] == [r["proc_id"]]  # 运行中心还看得到、能停

    async def send2(frame):
        frames.append(frame)
    app.nodes.attach(MAC, send2)  # 连回来：条目自己回来，补交的结果照样交回
    assert keys() == [r["proc_id"]]
    assert app.nodes.resolve(inv["id"], True, {"exit_code": 0, "stdout": ""}, owner={MAC})
    await asyncio.wait_for(app.procs.items[r["proc_id"]]["task"], 1)
    assert keys() == []


async def test_online_mac_command_is_never_hidden_by_age(quiet):
    app, frames = quiet, []
    mac(app, frames)
    r = await call(app, "exec.run", command="sleep 1000", device_id=MAC, yield_ms=0)
    app.procs.items[r["proc_id"]]["started_at"] -= 3600  # 在线、跑了一小时：照样列着，不能因为久就收
    assert [x["key"] for x in delegated.items(app, "main")] == [r["proc_id"]]


@pytest.mark.parametrize("command,title", [
    ("ls -lh /Users/yoligehude/Documents/familiar-demo-videos/raw/V3", "ls -lh V3"),
    ("ls -lh ~/Movies/a.mp4", "ls -lh a.mp4"),
    ("cd /Users/yoli/proj && make test", "cd proj && make test"),
    ("dir C:\\Users\\yoli\\Videos\\clip.mov", "dir clip.mov"),
    ("cat x 2>/dev/null", "cat x 2>/dev/null"),
    ("curl -sO https://example.com/a/b/c.zip", "curl -sO https://example.com/a/b/c.zip"),
    ("ls /tmp", "ls /tmp"),
    ("src/app/main.py --flag", "src/app/main.py --flag"),
    ("echo hi\nrm -rf /Users/yoli/secret", "echo hi"),
    ("", ""),
])
def test_command_title_hides_absolute_paths(command, title):
    assert delegated.command_title(command) == title
    assert delegated.command_title(command).count("/Users") == 0


async def test_command_title_in_delegated_row_has_no_absolute_path(quiet):
    app, frames = quiet, []
    mac(app, frames)
    await call(app, "exec.run", command="ls -lh /Users/yoli/Movies/take04.mp4", device_id=MAC, yield_ms=0)
    [row] = delegated.items(app, "main")
    assert row["title"] == "ls -lh take04.mp4" and "/Users" not in row["title"]
    assert [x["title"] for x in run_center.delegated_rows(app) if x["kind"] == "command"] == ["ls -lh take04.mp4"]
