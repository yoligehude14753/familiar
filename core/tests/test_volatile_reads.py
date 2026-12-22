# T-161 会变的只读查询（命令日志、设备状态、产物状态、定时任务状态、被改过的文件）不走同参数回放缓存；不变的只读查询照旧回放。
# 用法：cd core && uv run pytest tests/test_volatile_reads.py
from __future__ import annotations

import json
import os

from pam.turn.turn_tools import StepBudget

from conftest import tool_call


def test_volatile_reads_are_not_replayed(app):
    b = StepBudget(12, "zh", ws=app.ws, tools=app.tools)
    for name, a in (("exec.log", {"proc_id": "p1"}), ("device.state", {"device_id": "d1"}), ("artifact.status", {"artifact_id": "a1"}),
                    ("cron.status", {"job_id": "j1"}), ("exec.list", {})):
        assert app.tools.trait(name, "read_only") and app.tools.trait(name, "volatile_read")
        b.record(name, a, "old", "ok")
        assert b.seen(name, a) is None
    b.record("memory.search", {"query": "房租"}, "结果", "ok")
    assert "结果" in b.seen("memory.search", {"query": "房租"})  # 不会自己变的照旧回放


def test_file_read_replays_only_while_file_unchanged(app):
    p = app.ws.path("out.log")
    p.write_text("step 1\n")
    b = StepBudget(12, "zh", ws=app.ws, tools=app.tools)
    a = {"path": "out.log"}
    b.record("file.read", a, "step 1", "ok")
    assert "step 1" in b.seen("file.read", a)
    p.write_text("step 1\nstep 2\n")  # 后台命令接着往里写
    st = p.stat()
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert b.seen("file.read", a) is None
    assert b.seen("file.read", {"path": "/Users/x/a.txt", "device_id": "mac1"}) is None


async def test_polling_exec_log_runs_each_time(app, fake_llm):
    calls = []

    async def fake_log(app_, ctx, a):
        calls.append(a)
        return {"output": f"第 {len(calls)} 次"}

    app.tools._tools["exec"].actions["log"].handler = fake_log
    fake_llm.push(tool_call("exec", action="log", proc_id="p1"), tool_call("exec", action="log", proc_id="p1"), "好了")
    await app.agent.run_turn("看看日志", session_id="main")
    tools = [r for r in app.db.all("SELECT content FROM messages WHERE session_id='main' AND role='tool' ORDER BY created_at")]
    assert len(calls) == 2, [r["content"][:300] for r in tools]
    assert "第 2 次" in tools[-1]["content"] and "重复" not in tools[-1]["content"]
    assert json.loads(tools[-1]["content"]).get("output") == "第 2 次"
