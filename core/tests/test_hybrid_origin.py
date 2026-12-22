# 混合执行：本机核把要在云端跑的工具交给云端时，发起方（定时任务 / 主动 / 后台）原样带过去，云端按它判审批，不当成当面聊天（原则 23）。
# 运行：cd core && uv run pytest tests/test_hybrid_origin.py -q
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN

import asyncio
import uuid

from pam.hybrid.identity import digest
from pam.hybrid.remote import RemoteError
from pam.hybrid.sessions import SessionOwners
from pam.base.tool_api import ToolContext


async def _remote_call(app, monkeypatch, ctx_extra: dict) -> ToolContext:
    seen: list[ToolContext] = []

    async def spy(call_id, name, args, ctx, mid, *, progress=None):
        seen.append(ctx)
        return {"id": call_id, "name": name, "args": {}, "status": "ok", "content": "{}"}

    monkeypatch.setattr(app.tool_executor, "exec_tool", spy)
    owner = SessionOwners(app).claim("mac-local", "main")
    rc = "rc_" + uuid.uuid4().hex
    await app.hybrid.tools.call("mac-local", {"rc_id": rc, "tool_call_id": "call_1", "name": "file.read", "args": {"path": "a.txt"},
                                              "args_sha256": digest({"path": "a.txt"}),
                                              # allow 是这次委托声明的工具范围（F06）：声明了才照它收窄，没声明不是「不限」
                                              "ctx": {"session_id": "main", "owner_epoch": owner["epoch"], "audience": "chat", "allow": "all", **ctx_extra}})
    await asyncio.wait({app.hybrid.tools.tasks[("mac-local", rc)]})
    return seen[0]


async def test_cloud_runs_remote_tool_with_callers_origin(app, monkeypatch):
    ctx = await _remote_call(app, monkeypatch, {"origin": "schedule", "job_id": "job_1", "goal_id": "goal_1"})
    assert ctx.origin == "schedule" and ctx.job_id == "job_1" and ctx.goal_id == "goal_1"


async def test_old_local_core_or_junk_origin_falls_back_to_chat(app, monkeypatch):
    assert (await _remote_call(app, monkeypatch, {})).origin == "chat"
    bad = await _remote_call(app, monkeypatch, {"origin": "Chat; DROP", "job_id": 7})
    # 旧本机核连 allow 都不带：不是「不限」，远端直接拒（见 tests/test_repair_grants.py 的反例）
    assert bad.origin == "chat" and bad.job_id is None


async def test_local_core_sends_origin_with_the_call(app, monkeypatch):
    sent: list[dict] = []

    class Link:
        term = 0

        async def request(self, method, params):
            sent.append(params)
            raise RemoteError("denied", "测试：不真发")

    async def claim(sid):
        return {"epoch": 1}

    monkeypatch.setattr(app.hybrid, "link", Link())
    monkeypatch.setattr(app.hybrid, "claim", claim)
    ctx = ToolContext(session_id="main", origin="proactive", job_id="job_9", audience="chat", turn_id=NO_TURN, allow=ALLOW_ALL)
    await app.hybrid.execute("call_1", app.tools.get("file.read"), {"path": "a.txt"}, ctx, "msg_1")
    assert sent[0]["ctx"]["origin"] == "proactive" and sent[0]["ctx"]["job_id"] == "job_9"
