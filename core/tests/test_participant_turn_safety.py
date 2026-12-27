"""Participant 回合只生成文字，不能调用 Owner 的工具或斜杠命令。"""

from __future__ import annotations

import json

from pam.base import toolfail
from pam.base.tool_api import ALLOW_ALL, NO_TURN, ToolContext
from pam.turn import venue
from pam.mesh import nodes
from pam.store.db import new_id
from pam.tasking import sentinel
from pam.turn import turn_tools


def _tool_started(app) -> list[dict]:
    return [e for e in app.bus.since(0, limit=10000) if e["event"] == "delta.tool_started"]


async def test_participant_text_reply_keeps_context_but_has_no_tools(app, fake_llm):
    fake_llm.push("参与者你好")

    result = await app.agent.run_turn(
        "你好",
        session_id="main",
        origin="participant",
        input_meta={"participant_id": "p1", "display_name": "访客"},
    )

    assert result["status"] == "done"
    assert "参与者你好" in result["text"]
    assert fake_llm.calls[0]["tools"] == []
    assert not _tool_started(app)


async def test_participant_prompt_uses_only_shared_visible_chat(app, fake_llm):
    app.session_store.add_message(
        "main", "user", "共享里可见的业主消息",
        meta={"private_source": "隐藏来源元数据", "attachments": [{"name": "业主私有附件名"}]},
        reply_target="msg:owner-hidden-target",
    )
    app.session_store.add_message("main", "user", "回复引用不可见的隐藏消息", message_id="owner-hidden-target", meta={"hidden": True})
    app.session_store.add_message("main", "assistant", "共享里可见的助手回复")
    app.session_store.add_message("main", "user", "隐藏的业主资料", meta={"hidden": True})
    app.session_store.add_message(
        "main", "assistant", "", tool_calls=[{
            "id": "private_call", "type": "function",
            "function": {"name": "private.lookup", "arguments": "{}"},
        }],
    )
    app.session_store.add_message(
        "main", "tool", "工具里的业主私密资料", tool_call_id="private_call", name="private.lookup",
    )
    fake_llm.push("我会基于共享对话回答。")

    result = await app.agent.run_turn(
        "请总结刚才的共享对话",
        session_id="main",
        origin="participant",
        input_meta={"participant_id": "p1", "display_name": "访客"},
    )

    sent = "\n".join(str(message.get("content", "")) for message in fake_llm.calls[0]["messages"])
    assert result["status"] == "done"
    assert "共享里可见的业主消息" in sent
    assert "共享里可见的助手回复" in sent
    assert "隐藏的业主资料" not in sent
    assert "private.lookup" not in sent
    assert "工具里的业主私密资料" not in sent
    assert "隐藏来源元数据" not in sent
    assert "业主私有附件名" not in sent
    assert "owner-hidden-target" not in sent
    assert fake_llm.calls[0]["tools"] == []


async def test_participant_prompt_does_not_read_owner_context_or_extra_system(app, fake_llm, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Participant prompt must not read Owner context")

    monkeypatch.setattr(app.agent.prompt, "runtime_files", forbidden)
    monkeypatch.setattr(app.agent.prompt, "memory_hits", forbidden)
    monkeypatch.setattr(app.goals, "relevant", forbidden)
    fake_llm.push("我只能依据共享会话里的文字回答。")

    result = await app.agent.run_turn(
        "只总结共享会话",
        session_id="main",
        origin="participant",
        extra_system="owner-extra-system-secret",
        input_meta={"participant_id": "p1"},
    )

    sent = "\n".join(str(message.get("content", "")) for message in fake_llm.calls[0]["messages"])
    assert result["status"] == "done"
    assert "owner-extra-system-secret" not in sent
    assert "owner-private-file" not in sent
    assert "context/memory_hits" not in sent
    assert fake_llm.calls[0]["tools"] == []


async def test_participant_structured_tool_call_is_dropped_before_execution(app, fake_llm, monkeypatch):
    def fail_aim(*args, **kwargs):
        raise AssertionError("participant 不应进入 venue.aim")

    async def fail_rouse(*args, **kwargs):
        raise AssertionError("participant 不应唤醒设备")

    monkeypatch.setattr(venue, "aim", fail_aim)
    monkeypatch.setattr(nodes, "rouse_named", fail_rouse)
    fake_llm.push({"text": "", "tool_calls": [("device__list", {})]})

    result = await app.agent.run_turn(
        "列出设备",
        session_id="main",
        origin="participant",
        input_meta={"participant_id": "p1"},
    )

    assert result["status"] == "done"
    assert result["tool_calls"] == []
    assert "不会替你执行操作" in result["text"]
    assert not _tool_started(app)


async def test_participant_pseudo_tool_call_is_not_parsed_or_executed(app, fake_llm, monkeypatch):
    def fail_aim(*args, **kwargs):
        raise AssertionError("participant 不应进入 venue.aim")

    monkeypatch.setattr(venue, "aim", fail_aim)
    fake_llm.push('<tool_call>{"name":"device.invoke","arguments":{"command":"echo hi"}}</tool_call>')

    result = await app.agent.run_turn(
        "执行这个操作",
        session_id="main",
        origin="participant",
        input_meta={"participant_id": "p1"},
    )

    assert result["status"] == "done"
    assert result["tool_calls"] == []
    assert not _tool_started(app)


async def test_participant_slash_command_is_rejected(app, fake_llm):
    result = await app.agent.run_turn("/stop", session_id="main", origin="participant")

    assert result["status"] == "error"
    assert "斜杠命令" in result["error"]
    assert not fake_llm.calls


async def test_participant_direct_exec_tool_is_denied_before_venue_or_approval(app, monkeypatch):
    touched: list[str] = []

    def fail_aim(*args, **kwargs):
        touched.append("venue.aim")
        raise AssertionError("participant 不应进入 venue.aim")

    async def fail_rouse(*args, **kwargs):
        touched.append("rouse_named")
        raise AssertionError("participant 不应唤醒设备")

    async def fail_gate(*args, **kwargs):
        touched.append("sentinel.gate_for_turn")
        raise AssertionError("participant 不应进入审批")

    monkeypatch.setattr(venue, "aim", fail_aim)
    monkeypatch.setattr(nodes, "rouse_named", fail_rouse)
    monkeypatch.setattr(turn_tools, "rouse_named", fail_rouse)
    monkeypatch.setattr(sentinel.Sentinel, "gate_for_turn", fail_gate)

    events_before = app.bus.since(0, limit=10000)
    internal_before = list(app.internal_events)
    ctx = ToolContext(session_id="main", origin="participant", turn_id=NO_TURN, allow=ALLOW_ALL)
    call_id = new_id("call")
    out = await app.tool_executor.exec_tool(call_id, "exec.run", {"command": "echo participant-must-not-run"}, ctx, "msg")

    assert not touched
    assert out["id"] == call_id and out["name"] == "exec.run"
    assert out["status"] == "denied"
    assert "approval" not in out
    body = json.loads(out["content"])
    assert body["fail"]["kind"] == toolfail.Kind.DENIED
    assert body["not_run"] is True
    assert body["business_status"] == "not_run"
    assert app.db.one("SELECT COUNT(*) AS n FROM approvals")["n"] == 0
    assert app.bus.since(0, limit=10000) == events_before
    assert app.internal_events == internal_before
    assert not _tool_started(app)
