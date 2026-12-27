# W2-T5：可移植 ToolContext wire envelope（本地 / 远端同一份），不携带用户正文 / 沙箱对象，allow 必填。
from __future__ import annotations

import asyncio
import uuid

import pytest

from pam.base.tool_api import ALLOW_ALL, NO_TURN, PORTABLE_FIELDS, ToolContext
from pam.hybrid.identity import digest
from pam.hybrid.sessions import SessionOwners


def test_wire_envelope_shape_and_provenance_is_minimal():
    assert PORTABLE_FIELDS == ("session_id", "owner_epoch", "origin", "audience", "depth", "turn_id", "allow",
                               "unattended", "job_id", "goal_id", "idea_id")
    ctx = ToolContext(
        session_id="main", origin="workflow", audience="subagent", depth=2, turn_id="turn_9", allow=ALLOW_ALL,
        unattended=True, owner_epoch=12, job_id="j1", goal_id="g1", idea_id="i1",
        turn={"message_id": "m1", "input_id": "u1", "steered_ids": ["u2"], "source_session": "parent",
              "user_text": "绝不上线的用户原话", "attachments": [{"data": "secret"}]},
        sandbox=object(),
    )
    wire = ctx.to_wire()
    assert list(wire) == ["session_id", "owner_epoch", "origin", "audience", "depth", "turn_id", "job_id", "goal_id",
                          "idea_id", "allow", "unattended", "provenance"]
    assert wire == {
        "session_id": "main", "owner_epoch": 12, "origin": "workflow", "audience": "subagent", "depth": 2,
        "turn_id": "turn_9", "job_id": "j1", "goal_id": "g1", "idea_id": "i1", "allow": "all", "unattended": True,
        "provenance": {"message_id": "m1", "input_id": "u1", "steered_ids": ["u2"], "source_session": "parent"},
    }
    raw = str(wire)
    assert "绝不上线的用户原话" not in raw and "attachments" not in raw and "sandbox" not in wire


def test_from_wire_requires_allow_and_rebuilds_only_provenance():
    with pytest.raises(ValueError):
        ToolContext.from_wire({})
    for value in (None, "", [], (), ["", "file.read"], [1], {"file.read"}, "file.read"):
        with pytest.raises(ValueError):
            ToolContext.from_wire({"allow": value})

    back = ToolContext.from_wire({
        "session_id": "main", "owner_epoch": 3, "origin": "schedule", "audience": "side", "depth": 1,
        "turn_id": "t1", "allow": ["file.read", "web_search"], "unattended": True,
        "job_id": "j1", "goal_id": "g1", "idea_id": "i1",
        "provenance": {"message_id": "m1", "input_id": "u1", "steered_ids": ["u2", "u3"], "source_session": "main"},
        "turn": {"user_text": "ignored"}, "sandbox": {"x": 1},
    }, session_id="rc:mac:1")
    assert back.session_id == "rc:mac:1" and back.owner_epoch == 3 and back.unattended is True
    assert back.allow == frozenset({"file.read", "web_search"})
    assert back.origin == "schedule" and back.audience == "side" and back.depth == 1 and back.turn_id == "t1"
    assert back.job_id == "j1" and back.goal_id == "g1" and back.idea_id == "i1"
    assert back.turn == {"input_id": "u1", "steered_ids": ["u2", "u3"], "source_session": "main"}
    assert back.sandbox is None

    # 旧本机核只带顶层 input_id / steered_ids：也认，且同样不吞整份 turn
    old = ToolContext.from_wire({"allow": "all", "session_id": "main", "origin": "Bad; DROP", "audience": "bad",
                                 "depth": 99, "input_id": "u1", "steered_ids": ["u2"]})
    assert old.origin == "chat" and old.audience == "chat" and old.depth == 0
    assert old.turn == {"input_id": "u1", "steered_ids": ["u2"]}
    # 空 steered / 超长 id 被丢弃；steered_ids 去掉 input_id 自身
    cleaned = ToolContext.from_wire({"allow": "all", "session_id": "s", "provenance": {
        "input_id": "u1", "steered_ids": ["u1", "u2", "x" * 200]}})
    assert cleaned.turn == {"input_id": "u1", "steered_ids": ["u2"]}


async def test_remote_rebuild_preserves_unattended_owner_epoch_and_provenance(app, monkeypatch):
    seen: list[ToolContext] = []

    async def spy(call_id, name, args, ctx, mid, *, progress=None):
        seen.append(ctx)
        return {"id": call_id, "name": name, "args": {}, "status": "ok", "content": "{}"}

    monkeypatch.setattr(app.tool_executor, "exec_tool", spy)
    owner = SessionOwners(app).claim("mac-local", "main")
    rc = "rc_" + uuid.uuid4().hex
    await app.hybrid.tools.call("mac-local", {
        "rc_id": rc, "tool_call_id": "call_1", "name": "file.read", "args": {"path": "a.txt"},
        "args_sha256": digest({"path": "a.txt"}),
        "ctx": {
            "session_id": "main", "owner_epoch": owner["epoch"], "audience": "chat", "allow": "all",
            "origin": "proactive", "job_id": "job_1", "unattended": True,
            "provenance": {"message_id": "m1", "input_id": "u1", "steered_ids": ["u2"], "source_session": "main"},
            "turn": {"content": "不要吞进上下文"}, "sandbox": {"x": 1},
        },
    })
    await asyncio.wait({app.hybrid.tools.tasks[("mac-local", rc)]})
    assert len(seen) == 1
    ctx = seen[0]
    assert ctx.origin == "proactive" and ctx.job_id == "job_1" and ctx.unattended is True
    assert ctx.owner_epoch == owner["epoch"] and ctx.allow is ALLOW_ALL
    assert ctx.turn.get("input_id") == "u1" and ctx.turn.get("steered_ids") == ["u2"]
    assert ctx.turn.get("source_session") == "main" and "content" not in ctx.turn and ctx.sandbox is None

    # call() 仍然拒绝缺 allow 的委托（不是「不限」）
    rc2 = "rc_" + uuid.uuid4().hex
    from pam.hybrid.remote import RemoteError

    with pytest.raises(RemoteError) as exc:
        await app.hybrid.tools.call("mac-local", {
            "rc_id": rc2, "tool_call_id": "call_2", "name": "file.read", "args": {"path": "b.txt"},
            "args_sha256": digest({"path": "b.txt"}),
            "ctx": {"session_id": "main", "owner_epoch": owner["epoch"], "audience": "chat"},
        })
    assert exc.value.code == "denied"


async def test_remote_rebuild_overwrites_forged_source_session(app, monkeypatch):
    seen: list[ToolContext] = []

    async def spy(call_id, name, args, ctx, mid, *, progress=None):
        seen.append(ctx)
        return {"id": call_id, "name": name, "args": {}, "status": "ok", "content": "{}"}

    monkeypatch.setattr(app.tool_executor, "exec_tool", spy)
    owner = SessionOwners(app).claim("mac-local", "main")
    rc = "rc_" + uuid.uuid4().hex
    await app.hybrid.tools.call("mac-local", {
        "rc_id": rc, "tool_call_id": "call_forged", "name": "file.read", "args": {"path": "a.txt"},
        "args_sha256": digest({"path": "a.txt"}),
        "ctx": {
            "session_id": "main", "owner_epoch": owner["epoch"], "audience": "chat", "allow": "all",
            "provenance": {"input_id": "u1", "source_session": "another-session"},
        },
    })
    await asyncio.wait({app.hybrid.tools.tasks[("mac-local", rc)]})
    assert len(seen) == 1
    assert seen[0].turn["source_session"] == "main"  # 线上伪造的来源不能指向别的会话
