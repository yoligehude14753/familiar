# S1 工作流工具（T21）：一个 workflow 工具 + action（save/list/view/run/pause/resume/stop/runs），非常驻；旧名 workflow.status 等经别名照常执行；
# 审批卡、grant 按显示名 workflow.run；pause 后已派出的步骤跑完、后面的 agent() 等 resume；暂停中可 stop。
# 跑：PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_s1_workflow.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL

import asyncio
import json

import pytest

from pam.base.tool_api import ToolContext

ON = pytest.mark.cfg(modules={"workflows": True})

TWO = '''
meta = {"name": "两步", "description": "先后两个 agent"}
a = await agent("第一步", label="1")
b = await agent("第二步", label="2")
return a + "|" + b
'''


def ctx() -> ToolContext:
    return ToolContext(session_id="main", origin="chat", turn_id="turn_t", turn={"message_id": None}, allow=ALLOW_ALL)


def task_of(messages) -> str:
    for m in messages:
        c = m.get("content") or ""
        if isinstance(c, str) and "[子任务]\n" in c:
            return c.split("[子任务]\n", 1)[1]
    return ""


async def call(app, action: str, **a):
    t = app.tools.get("workflow", {"action": action})
    assert t is not None and t.name == f"workflow.{action}"
    return await t.handler(app, ctx(), {"action": action, **a})


async def until(pred, timeout: float = 10.0):
    for _ in range(int(timeout / 0.05)):
        if pred():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("等不到条件成立")


async def approve(app, rid: str) -> None:
    await until(lambda: app.db.one("SELECT approval_id FROM wf_runs WHERE run_id=?", (rid,))["approval_id"])
    app.sentinel.decide(app.db.one("SELECT approval_id FROM wf_runs WHERE run_id=?", (rid,))["approval_id"], "allow_once")


def status(app, rid: str) -> str:
    return app.db.one("SELECT status FROM wf_runs WHERE run_id=?", (rid,))["status"]


def steps(app, rid: str) -> list[dict]:
    return app.db.all("SELECT label, status FROM wf_steps WHERE run_id=? ORDER BY seq", (rid,))


@ON
async def test_one_tool_with_actions_not_resident(app):
    schemas = {s["function"]["name"]: s["function"] for s in app.tools.openai_schemas(audience="chat", app=app, ctx=ctx())}
    assert "workflow" in schemas and not any(n.startswith("workflow__") for n in schemas)
    assert set(schemas["workflow"]["parameters"]["properties"]["action"]["enum"]) == \
        {"save", "list", "view", "run", "pause", "resume", "stop", "runs"}
    t = next(t for t in app.tools.all() if t.name == "workflow")
    assert t.resident is False and t.summary
    assert not app.tools.is_resident(t)
    assert not any(s["function"]["name"] == "workflow" for s in app.tools.openai_schemas(audience="subagent", depth=1, app=app, ctx=ctx()))
    # 旧名照常解析到新动作
    assert app.tools.get("workflow.runs").name == "workflow.runs"
    assert app.tools.get("workflow.run").name == "workflow.run"


async def test_disabled_hides_tool(app):
    assert app.tools.get("workflow", {"action": "list"}) is None
    names = [s["function"]["name"] for s in app.tools.openai_schemas(audience="chat", app=app, ctx=ctx())]
    assert "workflow" not in names


@ON
async def test_save_list_view(app):
    r = await call(app, "save", name="两步", script=TWO)
    assert r["path"] == "workflows/两步.py" and r["agents_estimate"] == 2
    lst = await call(app, "list")
    assert [x["name"] for x in lst["saved"]] == ["两步"] and lst["recent_runs"] == []
    v = await call(app, "view", name="两步")
    assert v["script"] == TWO and v["title"] == "两步" and v["description"] == "先后两个 agent" and v["agents_estimate"] == 2
    assert "error" in await call(app, "view", name="没有这个")


@ON
async def test_run_approval_uses_display_name(app):
    r = await call(app, "run", script=TWO)
    assert r["status"] == "queued"
    row = app.db.one("SELECT approval_id FROM wf_runs WHERE run_id=?", (r["run_id"],))
    assert app.db.one("SELECT tool FROM approvals WHERE approval_id=?", (row["approval_id"],))["tool"] == "workflow.run"
    assert "error" in await call(app, "pause", run_id=r["run_id"])  # 等确认时不能暂停
    assert (await call(app, "stop", run_id=r["run_id"]))["status"] == "cancelled"


@ON
async def test_pause_resume_and_runs(app, fake_llm):
    gate = asyncio.Event()

    async def hook(messages):
        if task_of(messages).startswith("第一步"):
            await gate.wait()

    fake_llm.hook = hook
    fake_llm.responder = lambda m, role, tools: ("A" if task_of(m).startswith("第一步") else "B") if role == "subagent" and task_of(m) else "好的。"
    r = await call(app, "run", script=TWO)
    rid = r["run_id"]
    await approve(app, rid)
    await until(lambda: [s["status"] for s in steps(app, rid)] == ["running"])
    assert (await call(app, "pause", run_id=rid))["status"] == "paused"
    assert (await call(app, "pause", run_id=rid))["status"] == "paused"  # 重复暂停原样返回
    gate.set()  # 已派出的第一步跑完
    await until(lambda: [s["status"] for s in steps(app, rid)] == ["succeeded"])
    await asyncio.sleep(0.5)
    assert len(steps(app, rid)) == 1 and status(app, rid) == "paused"  # 第二步没开始
    d = await call(app, "runs", run_id=rid)
    assert d["status"] == "paused" and [s["label"] for s in d["steps"]] == ["1"]
    assert (await call(app, "resume", run_id=rid))["status"] == "running"
    await until(lambda: status(app, rid) == "succeeded")
    assert json.loads(app.db.one("SELECT result FROM wf_runs WHERE run_id=?", (rid,))["result"]) == "A|B"
    lst = await call(app, "runs")
    assert [x["run_id"] for x in lst["runs"]] == [rid] and lst["runs"][0]["status"] == "succeeded"
    assert "error" in await call(app, "runs", run_id="wfr_none")


@ON
async def test_stop_while_paused(app, fake_llm):
    gate = asyncio.Event()

    async def hook(messages):
        if task_of(messages):
            await gate.wait()

    fake_llm.hook = hook
    r = await call(app, "run", script=TWO)
    rid = r["run_id"]
    await approve(app, rid)
    await until(lambda: [s["status"] for s in steps(app, rid)] == ["running"])
    await call(app, "pause", run_id=rid)
    assert (await call(app, "stop", run_id=rid))["status"] == "cancelled"
    await until(lambda: rid not in app.workflows.procs)
    assert all(s["status"] == "cancelled" for s in steps(app, rid))
    assert (await call(app, "resume", run_id=rid))["status"] == "cancelled"  # 不是暂停中：原样返回
    gate.set()


@ON
async def test_legacy_names_still_run(app):
    t = app.tools.get("workflow.save")
    r = await t.handler(app, ctx(), {"name": "两步", "script": TWO})
    assert r["name"] == "两步"
    t = app.tools.get("workflow.runs", {})
    assert t.name == "workflow.runs"
    assert "runs" in await t.handler(app, ctx(), {})
