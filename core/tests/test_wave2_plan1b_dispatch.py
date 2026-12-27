# W2-T1 Plan 1B：并行派发交接（browser.browse / exec.run / workflow.run）的结构化派发识别与派发即收尾。
# 跑：cd core && .venv/bin/python -m pytest tests/test_wave2_plan1b_dispatch.py -q
from __future__ import annotations

import pytest

from pam.base.tool_api import Tool
from pam.turn.session_loop import _WHO, body_of, dispatch_of, held_note


# ---------- dispatch_of 契约 ----------

def test_browser_browse_new_window_is_a_dispatch():
    body = {"accepted": True, "task_id": "browser-task:b1", "status": "queued", "presentation_id": "p1"}
    assert dispatch_of("browser.browse", {"task": "查西湖酒店", "task_id": "new"}, body) == {
        "tool": "browser.browse", "family": "browser", "audience": "browser", "handoff": True,
        "task_id": "browser-task:b1",
    }


@pytest.mark.parametrize("body", [
    {"accepted": True, "status": "queued"},  # 没有 task_id
    {"accepted": False, "task_id": "browser-task:b1"},
    {"task_id": "browser-task:b1", "queued": 1, "steer": {"target": {"kind": "browser", "id": "browser-task:b1"}, "state": "queued"}},  # 已有窗口追加
    {"accepted": True, "task_id": "browser-task:b1", "queued": 1},  # E2E 合约：已有窗口追加即使带 accepted 也不算新派发
    {"accepted": True, "task_id": "browser-task:b1", "status": "queued", "reused": True},  # 显式 reused 标记
    {"accepted": True, "task_id": "browser-task:b1", "status": "queued", "steered": True},  # 显式 steered 标记
    {"error": "窗口还在工作"},
])
def test_browser_existing_window_append_or_refused_is_not_a_dispatch(body):
    assert dispatch_of("browser.browse", {"task": "再看含早的", "task_id": "browser-task:b1"}, body) is None


def test_browser_fresh_new_window_without_status_field_is_still_a_dispatch():
    body = {"accepted": True, "task_id": "browser-task:b2"}
    assert dispatch_of("browser.browse", {"task": "查酒店", "task_id": "new"}, body) == {
        "tool": "browser.browse", "family": "browser", "audience": "browser", "handoff": True,
        "task_id": "browser-task:b2",
    }


def test_exec_background_command_is_a_dispatch():
    body = {"status": "running_in_background", "proc_id": "proc_42", "pid": 123, "output_path": "/tmp/out.log"}
    assert dispatch_of("exec.run", {"command": "sleep 10"}, body) == {
        "tool": "exec.run", "family": "exec", "audience": "command", "handoff": True, "proc_id": "proc_42",
    }


@pytest.mark.parametrize("body", [
    {"status": "running_in_background"},
    {"status": "succeeded", "proc_id": "proc_42", "exit_code": 0},
    {"exit_code": 0, "output": "ok"},
    {"error": "命令没有执行"},
])
def test_exec_foreground_or_incomplete_is_not_a_dispatch(body):
    assert dispatch_of("exec.run", {"command": "ls"}, body) is None


def test_workflow_running_is_a_dispatch_but_queued_approval_is_not():
    args = {"script": "def main(ctx): pass"}
    assert dispatch_of("workflow.run", args, {"run_id": "wf_1", "status": "running", "note": "已在后台开始跑。"}) == {
        "tool": "workflow.run", "family": "workflow", "audience": "workflow", "handoff": True, "run_id": "wf_1",
    }
    assert dispatch_of("workflow.run", args, {"run_id": "wf_2", "status": "queued", "note": "已出确认卡"}) is None
    assert dispatch_of("workflow.run", args, {"status": "running"}) is None
    assert dispatch_of("workflow.run", args, {"run_id": "wf_3", "status": "cancelled"}) is None


def test_phone_and_subagent_dispatch_shapes_are_kept():
    phone_body = {
        "ok": True, "business_status": "in_progress", "run_id": "prun_1", "status": "running",
        "effect": {"executed": True, "handoff": True},
    }
    out = dispatch_of("phone.use", {"action": "run", "goal": "看物流"}, phone_body)
    assert out and out["family"] == "phone" and out["audience"] == "phone" and out["run_id"] == "prun_1" and out["handoff"] is True

    sub = dispatch_of("subagent.spawn", {"task": "调研"}, {"status": "running", "agent_id": "sub_1"})
    assert sub == {"tool": "subagent.spawn", "family": "subagent", "audience": "subagent", "handoff": True,
                   "agent_id": "sub_1", "task": "调研"}


# ---------- 派发后提醒文案：新家族都有各自的称呼 ----------

def test_held_note_labels_cover_browser_command_and_workflow():
    assert {"phone", "subagent", "browser", "command", "workflow"} <= set(_WHO)
    b = held_note("zh", {"audience": "browser", "task_id": "browser-task:b1", "tool": "browser.browse"})
    assert "浏览器" in b and "browser-task:b1" in b and "派出去" in b
    c = held_note("zh", {"audience": "command", "proc_id": "proc_42", "tool": "exec.run"})
    assert "后台命令" in c and "proc_42" in c
    w = held_note("zh", {"audience": "workflow", "run_id": "wf_1", "tool": "workflow.run"})
    assert "工作流" in w and "wf_1" in w
    assert "the browser" in held_note("en", {"audience": "browser", "task_id": "b1", "tool": "browser.browse"})
    assert "a background command" in held_note("en", {"audience": "command", "proc_id": "p1", "tool": "exec.run"})
    assert "a workflow" in held_note("en", {"audience": "workflow", "run_id": "w1", "tool": "workflow.run"})


# ---------- 真回合：三类派发都走同一套「派发即收尾」 ----------

def _stub(name: str, body: dict):
    async def h(app_, ctx, a):
        return body

    return Tool(name, "测试用派发工具", {"type": "object", "properties": {}}, h, approval="never")


@pytest.mark.parametrize("tool_name,args,body,field,expected_id", [
    ("browser.browse", {"task": "查酒店"}, {"accepted": True, "task_id": "browser-task:b9", "status": "queued"},
     "task_id", "browser-task:b9"),
    ("exec.run", {"command": "sleep 30"}, {"status": "running_in_background", "proc_id": "proc_9", "pid": 9},
     "proc_id", "proc_9"),
    ("workflow.run", {"script": "def main(ctx): pass"}, {"run_id": "wf_9", "status": "running", "note": "已在后台跑"},
     "run_id", "wf_9"),
])
async def test_parallel_dispatch_ends_turn_and_holds_late_writes(app, fake_llm, tool_name, args, body, field, expected_id):
    app.modules.set("workflows", True)
    app.tools.register(_stub(tool_name, body))
    fake_llm.push({"text": "已经派出去了，做完我在这个对话里告诉你。", "tool_calls": [
        (tool_name, args),
        ("memory.note", {"text": "他在等这件事的结果", "kind": "event", "quote": "帮我办一下"}),
    ]})
    res = await app.agent.run_turn("帮我办一下", session_id="main")
    assert res["status"] == "done" and res.get("end_reason") == "dispatched", res
    assert len(fake_llm.calls) == 1  # 派发即收尾：不再请求第二次模型
    assert res["dispatch_held"] == ["memory.note"]
    assert app.db.one("SELECT count(*) AS n FROM memory_claims")["n"] == 0
    assert body_of(res["tool_calls"][0]["content"]).get(field) == expected_id
    held = body_of(res["tool_calls"][1]["content"])
    assert held["dispatch_held"] and held["end_reason"] == "dispatched"


async def test_workflow_queued_approval_does_not_end_turn(app, fake_llm):
    app.modules.set("workflows", True)
    app.tools.register(_stub("workflow.run", {"run_id": "wf_wait", "status": "queued", "note": "已出确认卡"}))
    fake_llm.push({"text": "", "tool_calls": [("workflow.run", {"script": "def main(ctx): pass"})]},
                  "已经出了确认卡，你点运行后它就在后台跑。")
    res = await app.agent.run_turn("帮我并行派两个 agent", session_id="main")
    assert res["status"] == "done" and "end_reason" not in res
    assert len(fake_llm.calls) == 2  # 等审批不是派发，照常走下一步收尾
    assert res["tool_calls"][0]["name"] == "workflow.run"
