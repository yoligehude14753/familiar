from __future__ import annotations

import asyncio

import pytest

from conftest import wait_background
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.entry.rpc import Rpc

CAPABILITY = "agent.computer.dsh"


def _main_ctx() -> ToolContext:
    return ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)


def _worker_node(node_id: str, *, online: bool = True, platform: str = "macos") -> dict:
    return {
        "node_id": node_id,
        "display_name": node_id,
        "platform": platform,
        "online": online,
        "commands": [{"name": CAPABILITY}],
    }


def _install_project_policy(monkeypatch, authorized: list[str]) -> None:
    from pam.project import rpc as project_rpc

    monkeypatch.setattr(project_rpc, "project_worker_node_ids", lambda app, project_id: list(authorized), raising=False)


async def _wait_for_worker_status(app, task_id: str, status: str) -> dict:
    async def wait() -> dict:
        while True:
            row = app.agent_workers.get(task_id)
            if row is not None and row["status"] == status:
                return row
            await asyncio.sleep(0.01)

    return await asyncio.wait_for(wait(), timeout=2.0)


async def test_core_default_spawn_stays_local(app, fake_llm, monkeypatch):
    fake_llm.responder = lambda messages, role, tools: "合成本地结果"

    result = await app.subagents.spawn(_main_ctx(), "合成任务", title="本地默认", target_node_id=None)
    aid = result["agent_id"]
    task = app.subagents.tasks[aid]
    await asyncio.wait_for(task, timeout=2.0)

    row = app.db.one("SELECT * FROM subagents WHERE agent_id=?", (aid,))
    assert row["status"] == "succeeded"
    assert row["result"] == "合成本地结果"
    assert app.agent_workers.get(aid) is None
    await wait_background(app)


def test_project_auto_route_requires_one_authorized_online_registered_worker(app, monkeypatch):
    from pam.conf import edition

    monkeypatch.setattr(edition, "orchestration_unlimited", lambda: True)
    ctx = _main_ctx()
    ctx.turn["project_id"] = "project-a"
    scoped_capability = f"{CAPABILITY}.project:project-a"
    nodes = [_worker_node("worker-a")]
    monkeypatch.setattr(app.nodes, "list", lambda: nodes)
    app.agent_workers.register_node("worker-a", [CAPABILITY, scoped_capability])
    _install_project_policy(monkeypatch, ["worker-a"])

    assert app.agent_workers.select_unique_candidate(
        [CAPABILITY, scoped_capability], ["worker-a"], {"worker-a"}
    ) == "worker-a"
    assert app.subagents._worker_target(ctx, None) == ("worker-a", None)

    nodes.append(_worker_node("worker-b"))
    app.agent_workers.register_node("worker-b", [CAPABILITY, scoped_capability])
    _install_project_policy(monkeypatch, ["worker-a", "worker-b"])
    assert app.agent_workers.select_unique_candidate(
        [CAPABILITY, scoped_capability], ["worker-a", "worker-b"], {"worker-a", "worker-b"}
    ) == "worker-a"
    assert app.subagents._worker_target(ctx, None) == ("worker-a", None)

    nodes[:] = [_worker_node("worker-a", online=False)]
    assert app.agent_workers.select_unique_candidate([CAPABILITY, scoped_capability], ["worker-a"], set()) is None
    assert app.subagents._worker_target(ctx, None) == (None, None)

    nodes[:] = [_worker_node("worker-a")]
    _install_project_policy(monkeypatch, ["worker-b"])
    assert app.agent_workers.select_unique_candidate(
        [CAPABILITY, scoped_capability], ["worker-b"], {"worker-a"}
    ) is None
    assert app.subagents._worker_target(ctx, None) == (None, None)


def test_explicit_offline_target_is_sticky_and_requires_registered_worker(app, monkeypatch):
    ctx = _main_ctx()
    ctx.turn["project_id"] = "project-a"
    _install_project_policy(monkeypatch, ["worker-a"])
    app.agent_workers.register_node("worker-a", [CAPABILITY])
    monkeypatch.setattr(
        app.nodes,
        "describe",
        lambda node_id: _worker_node(node_id, online=False) if node_id in ("worker-a", "worker-b") else None,
    )

    assert app.subagents._worker_target(ctx, "worker-a") == (
        None,
        "指定设备还没有设置这个项目的文件夹。",
    )
    assert app.subagents._worker_target(ctx, "unknown") == (None, "找不到指定的 Agent Computer。")
    app.cfg.language = "en"
    assert app.subagents._worker_target(ctx, "unknown") == (None, "The selected Agent Computer is unavailable.")
    assert app.subagents._worker_target(ctx, "worker-a") == (None, "This device has no folder set up for this project.")

    app.agent_workers.register_node("worker-a", [CAPABILITY, f"{CAPABILITY}.project:project-a"])
    assert app.subagents._worker_target(ctx, "worker-a") == ("worker-a", None)


def test_agent_worker_routes_are_registered_in_app_rpc(app):
    rpc = Rpc(app, background=lambda coroutine: None)
    assert rpc.has("agent_worker.enqueue")
    assert rpc.has("agent_worker.claim")
    assert rpc.has("agent_worker.heartbeat")
    assert rpc.has("agent_worker.complete")


async def test_worker_completion_bridges_to_existing_subagent_handoff(app, monkeypatch):
    app.agent_workers.register_node("worker-a", [CAPABILITY])
    monkeypatch.setattr(app.nodes, "describe", lambda node_id: _worker_node(node_id, online=True))
    monkeypatch.setattr(app.subagents, "_land", lambda row, result: "")
    handoffs: list[str] = []
    monkeypatch.setattr(app.agent.recovery, "handoff_ready", handoffs.append)

    result = await app.subagents.spawn(_main_ctx(), "合成 worker 任务", target_node_id="worker-a")
    aid = result["agent_id"]
    queued = await _wait_for_worker_status(app, aid, "queued")
    assert queued["target_node_id"] == "worker-a"
    assert queued["parent_session_id"] == "main"

    claimed = app.agent_workers.claim("worker-a", task_id=None)
    assert claimed is not None and claimed["task_id"] == aid
    app.agent_workers.complete("worker-a", aid, claimed["attempt"], claimed["fence"], {"text": "合成远端结果"})
    await asyncio.wait_for(app.subagents.tasks[aid], timeout=2.0)

    row = app.db.one("SELECT * FROM subagents WHERE agent_id=?", (aid,))
    assert row["status"] == "succeeded"
    assert row["result"] == "合成远端结果"
    assert handoffs == ["main"]


async def test_worker_cancel_updates_durable_task_and_subagent(app, monkeypatch):
    app.agent_workers.register_node("worker-a", [CAPABILITY])
    monkeypatch.setattr(app.nodes, "describe", lambda node_id: _worker_node(node_id, online=True))

    result = await app.subagents.spawn(_main_ctx(), "等待取消", target_node_id="worker-a")
    aid = result["agent_id"]
    await _wait_for_worker_status(app, aid, "queued")

    closed = app.subagents.close(_main_ctx(), aid, "测试取消")
    assert closed["status"] == "cancelled"
    assert app.agent_workers.get(aid)["status"] == "cancelled"
    await asyncio.gather(app.subagents.tasks[aid], return_exceptions=True)
    assert app.db.one("SELECT status FROM subagents WHERE agent_id=?", (aid,))["status"] == "cancelled"


async def test_worker_send_is_rejected_without_mutating_local_inbox(app, monkeypatch):
    app.agent_workers.register_node("worker-a", [CAPABILITY])
    monkeypatch.setattr(app.nodes, "describe", lambda node_id: _worker_node(node_id, online=True))
    result = await app.subagents.spawn(_main_ctx(), "正在等待", target_node_id="worker-a")
    aid = result["agent_id"]
    await _wait_for_worker_status(app, aid, "queued")

    sent = app.subagents.send(_main_ctx(), aid, "请继续")
    assert "error" in sent and "不支持追加指示" in sent["error"]
    sid = app.db.one("SELECT session_id FROM subagents WHERE agent_id=?", (aid,))["session_id"]
    assert app.subagents.inbox.get(sid) is None
    assert app.agent_workers.get(aid)["payload"]["instruction"] == "[子任务]\n正在等待"
    app.subagents.close(_main_ctx(), aid, "cleanup")


async def test_worker_resume_requeues_same_target_with_new_durable_task_id(app, monkeypatch):
    app.agent_workers.register_node("worker-a", [CAPABILITY])
    app.agent_workers.register_node("worker-b", [CAPABILITY])
    monkeypatch.setattr(
        app.nodes,
        "describe",
        lambda node_id: _worker_node(node_id, online=True)
        if node_id in ("worker-a", "worker-b") else None,
    )
    result = await app.subagents.spawn(_main_ctx(), "重新跑", target_node_id="worker-a")
    aid = result["agent_id"]
    old = await _wait_for_worker_status(app, aid, "queued")
    app.agent_workers.cancel(aid, reason="模拟前次停止", node_id=None, attempt=None, fence=None)
    await asyncio.wait_for(app.subagents.tasks[aid], timeout=2.0)
    assert app.db.one("SELECT status FROM subagents WHERE agent_id=?", (aid,))["status"] == "cancelled"

    resumed = app.subagents.resume(_main_ctx(), aid, "从头检查")
    assert resumed["status"] == "running"
    assert resumed["target_node_id"] == "worker-a"
    context = app.session_store.session(
        app.db.one("SELECT session_id FROM subagents WHERE agent_id=?", (aid,))["session_id"]
    )["context"]
    new_task_id = context["agent_worker_dispatch"]["task_id"]
    assert new_task_id != old["task_id"]
    assert context["agent_worker_dispatch"]["target_node_id"] == "worker-a"
    queued = await _wait_for_worker_status(app, new_task_id, "queued")
    assert queued["target_node_id"] == "worker-a"
    assert queued["payload"]["instruction"].startswith("[补充指示]")
    assert "dsh_session_id" not in queued["payload"]["context"]
    app.subagents.close(_main_ctx(), aid, "cleanup")


async def test_worker_resume_preserves_dsh_session_separately_from_familiar_session(app, monkeypatch):
    app.agent_workers.register_node("worker-a", [CAPABILITY])
    monkeypatch.setattr(app.nodes, "describe", lambda node_id: _worker_node(node_id))
    monkeypatch.setattr(app.agent.recovery, "handoff_ready", lambda parent: None)
    result = await app.subagents.spawn(_main_ctx(), "首轮", target_node_id="worker-a")
    aid, sid = result["agent_id"], result["session_id"]
    await _wait_for_worker_status(app, aid, "queued")
    first = app.agent_workers.claim("worker-a", task_id=None)
    assert first["payload"]["context"] == {"session_id": sid, "parent_session_id": "main"}
    app.agent_workers.complete(
        "worker-a", aid, first["attempt"], first["fence"], {"text": "首轮完成", "session_id": "session-dsh-first"},
    )
    await asyncio.wait_for(app.subagents.tasks[aid], timeout=2.0)
    assert app.agent_workers.get(aid)["result"]["session_id"] == "session-dsh-first"

    resumed = app.subagents.resume(_main_ctx(), aid, "接着做")
    assert resumed["target_node_id"] == "worker-a"
    dispatch = app.session_store.session(sid)["context"]["agent_worker_dispatch"]
    assert dispatch["task_id"] != aid
    queued = await _wait_for_worker_status(app, dispatch["task_id"], "queued")
    assert queued["target_node_id"] == "worker-a"
    assert queued["payload"]["context"] == {
        "session_id": sid, "parent_session_id": "main", "dsh_session_id": "session-dsh-first",
    }
    assert dispatch["dsh_session_id"] == "session-dsh-first"
    app.subagents.close(_main_ctx(), aid, "cleanup")


async def test_worker_restart_reuses_same_durable_task_and_bridges_result(app, monkeypatch):
    app.agent_workers.register_node("worker-a", [CAPABILITY])
    monkeypatch.setattr(app.nodes, "describe", lambda node_id: _worker_node(node_id, online=True))
    monkeypatch.setattr(app.subagents, "_land", lambda row, result: "")
    handoffs: list[str] = []
    monkeypatch.setattr(app.agent.recovery, "handoff_ready", handoffs.append)

    result = await app.subagents.spawn(_main_ctx(), "重启后续接", target_node_id="worker-a")
    aid = result["agent_id"]
    await _wait_for_worker_status(app, aid, "queued")

    old = app.subagents.tasks.pop(aid)
    old.cancel()
    await asyncio.gather(old, return_exceptions=True)
    recovered = app.subagents.recover()
    assert aid in recovered["resumed"]
    assert app.db.one("SELECT COUNT(*) AS n FROM agent_worker_tasks WHERE task_id=?", (aid,))["n"] == 1

    claimed = app.agent_workers.claim("worker-a", task_id=None)
    assert claimed is not None and claimed["task_id"] == aid
    app.agent_workers.complete("worker-a", aid, claimed["attempt"], claimed["fence"], {"text": "恢复后的结果"})
    await asyncio.wait_for(app.subagents.tasks[aid], timeout=2.0)

    row = app.db.one("SELECT * FROM subagents WHERE agent_id=?", (aid,))
    assert row["status"] == "succeeded"
    assert row["result"] == "恢复后的结果"
    assert handoffs == ["main"]


async def test_auto_worker_route_with_local_upload_falls_back_to_core(app, monkeypatch):
    ctx = _main_ctx()
    ctx.turn["project_id"] = "project-a"
    app.agent_workers.register_node("worker-a", [CAPABILITY])
    monkeypatch.setattr(app.nodes, "list", lambda: [_worker_node("worker-a")])
    _install_project_policy(monkeypatch, ["worker-a"])
    monkeypatch.setattr(
        app.uploads,
        "resolve",
        lambda file_ids: [{"file_id": "file-a", "path": "/core/private/file-a.txt", "name": "file-a.txt",
                           "mime": "text/plain", "kind": "file", "size": 1}],
    )
    started: list[tuple[str, dict | None, asyncio.Task]] = []

    def local_start(aid, parent_ctx, text, meta=None, **kwargs):
        task = asyncio.create_task(asyncio.sleep(0))
        started.append((aid, meta, task))
        return task

    monkeypatch.setattr(app.subagents, "_start", local_start)

    result = await app.subagents.spawn(
        ctx, "读取附件", items=[{"type": "file", "file_id": "file-a"}]
    , target_node_id=None)
    aid = result["agent_id"]
    await asyncio.wait_for(started[0][2], timeout=2.0)
    assert app.agent_workers.get(aid) is None
    assert started and started[0][0] == aid
    assert started[0][1]["attachments"][0]["path"] == "/core/private/file-a.txt"


async def test_explicit_worker_target_with_local_upload_is_rejected_before_session_creation(app, monkeypatch):
    app.agent_workers.register_node("worker-a", [CAPABILITY])
    monkeypatch.setattr(app.nodes, "describe", lambda node_id: _worker_node(node_id))
    monkeypatch.setattr(
        app.uploads,
        "resolve",
        lambda file_ids: [{"file_id": "file-a", "path": "/core/private/file-a.txt", "name": "file-a.txt"}],
    )
    before = app.db.one("SELECT COUNT(*) AS n FROM subagents")["n"]

    result = await app.subagents.spawn(
        _main_ctx(), "读取附件", items=[{"type": "file", "file_id": "file-a"}], target_node_id="worker-a"
    )
    assert "error" in result and "附件" in result["error"]
    assert app.db.one("SELECT COUNT(*) AS n FROM subagents")["n"] == before
