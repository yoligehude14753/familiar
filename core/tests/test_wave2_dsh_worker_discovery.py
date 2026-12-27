# W2-T5：AgentWorkers 的 DSH 能力权威（registered_nodes / worker_snapshot / cancel_for_project），
# 项目 Worker 候选只看 durable 注册 + 项目目录映射，删除项目时取消该项目任务。
from __future__ import annotations

from types import SimpleNamespace

import pytest

from pam.base.rpc_base import RpcError
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.conf import edition
from pam.entry.agent_workers import AgentWorkers
from pam.entry.rpc import Rpc
from pam.project import service as project_service
from pam.team import store as team_store

CAP = "agent.computer.dsh"
GROUP_MODULES = ("team", "project", "iteration", "review", "share_sync")


class Conn:
    def __init__(self, **who):
        self.who = who or None
        self.public = False


def rpc(app):
    return Rpc(app, background=lambda _c: None)


def stage(app, tmp_path):
    for module in GROUP_MODULES:
        app.modules.set(module, True)
    team_store.ensure_schema(app.db)
    root = tmp_path / "项目"
    root.mkdir(parents=True, exist_ok=True)
    pid = project_service.create_project(app.db, root, name="Worker 项目", kind="finance",
                                         owner_member="mem_owner", team_id="tm_local")
    return pid


def test_registered_nodes_worker_snapshot_and_cancel_for_project(app):
    w = AgentWorkers(app)
    w.register_node("node-b", [CAP, f"{CAP}.project:p1"], max_concurrency=2)
    w.register_node("node-a", [CAP], max_concurrency=1)
    app.db.kv_set("project.worker_nodes:p1", '["node-b"]')
    registered = w.registered_nodes()
    assert [n["node_id"] for n in registered] == ["node-a", "node-b"]
    assert registered[1]["capabilities"] == [CAP, f"{CAP}.project:p1"] and registered[1]["max_concurrency"] == 2
    assert registered[0]["updated_at"] >= 0

    # 两个项目任务 + 一个别的项目任务；node-b 跑一个，active / available 如实反映
    w.enqueue("t-run", "main", "subtask", {"project_id": "p1", "title": "运行"}, CAP, "node-b")
    w.enqueue("t-queue", "main", "subtask", {"project_id": "p1", "title": "排队"}, CAP, "node-b")
    app.db.kv_set("project.worker_nodes:p2", '["node-b"]')
    w.enqueue("t-other", "main", "subtask", {"project_id": "p2", "title": "别的项目"}, CAP, "node-b")
    claimed = w.claim("node-b", task_id="t-run")
    assert claimed and claimed["status"] == "running"
    snap = {n["node_id"]: n for n in w.worker_snapshot()}
    assert snap["node-b"]["active"] == 1 and snap["node-b"]["available"] == 1 and snap["node-b"]["max_concurrency"] == 2
    assert snap["node-a"]["active"] == 0 and snap["node-a"]["available"] == 1

    cancelled = w.cancel_for_project("p1", reason="project_deleted")
    assert cancelled == 2
    assert w.get("t-run")["status"] == "cancelled" and w.get("t-run")["cancel_reason"] == "project_deleted"
    assert w.get("t-queue")["status"] == "cancelled" and w.get("t-queue")["cancel_reason"] == "project_deleted"
    assert w.get("t-other")["status"] == "queued"  # 别的项目不受影响
    assert w.get("t-run")["fence"] == claimed["fence"] + 1
    # 已终态任务再取消不重复计数
    assert w.cancel_for_project("p1") == 0


async def test_project_worker_candidates_use_registered_nodes_and_mapping(app, tmp_path):
    pid = stage(app, tmp_path)
    app.nodes.register("mac-worker", "Mac Worker", "macos", [{"name": CAP}, {"name": "exec.run"}])
    app.nodes.register("declared-only", "Declared Only", "macos", [{"name": CAP}])
    app.nodes.register("ordinary-mac", "普通 Mac", "macos", [{"name": "ingest.status"}])
    app.nodes.register("offline-worker", "Offline Worker", "macos", [{"name": CAP}])
    app.nodes.register("fake-worker", "Fake Worker", "fake", [{"name": CAP}])
    app.nodes.attach("mac-worker", lambda *_a, **_k: None)  # online 只来自设备清单
    w = AgentWorkers(app)
    w.register_node("mac-worker", [CAP, f"{CAP}.project:{pid}"], max_concurrency=2)
    w.register_node("offline-worker", [CAP], max_concurrency=1)  # 已登记但未映射本项目目录
    w.register_node("fake-worker", [CAP])
    app.agent_workers = w

    r = rpc(app)
    got = await r.call("project.worker_nodes.get", {"project_id": pid}, Conn())
    by = {n["node_id"]: n for n in got["candidates"]}
    assert set(by) == {"mac-worker", "offline-worker"}  # declared-only 只在设备清单声明、没 durable 登记：不再当候选
    assert by["mac-worker"]["online"] is True and by["mac-worker"]["mapped"] is True
    assert by["mac-worker"]["capabilities"] == [CAP, f"{CAP}.project:{pid}"]
    assert by["offline-worker"]["online"] is False and by["offline-worker"]["mapped"] is False
    assert "ordinary-mac" not in by and "fake-worker" not in by

    # 设授权只接受已登记 + 当前项目已映射目录的设备
    saved = await r.call("project.worker_nodes.set", {"project_id": pid, "node_ids": ["mac-worker"]}, Conn())
    assert saved == {"project_id": pid, "node_ids": ["mac-worker"]}
    for bad in ("offline-worker", "declared-only", "ordinary-mac", "missing"):
        with pytest.raises(RpcError) as exc:
            await r.call("project.worker_nodes.set", {"project_id": pid, "node_ids": [bad]}, Conn())
        assert exc.value.code == "bad_request"
        assert str(exc.value) == "指定设备尚未登记当前项目的本地目录映射，不能安全派发"
    import json

    assert json.loads(app.db.kv_get(f"project.worker_nodes:{pid}")) == ["mac-worker"]


async def test_projects_delete_cancels_project_worker_tasks(app, tmp_path):
    pid = stage(app, tmp_path)
    app.nodes.register("mac-worker", "Mac Worker", "macos", [{"name": CAP}])
    w = AgentWorkers(app)
    w.register_node("mac-worker", [CAP, f"{CAP}.project:{pid}"], max_concurrency=2)
    app.agent_workers = w
    r = rpc(app)
    await r.call("project.worker_nodes.set", {"project_id": pid, "node_ids": ["mac-worker"]}, Conn())

    running = w.enqueue("p-run", "main", "subtask", {"project_id": pid, "instruction": "运行中"}, CAP, "mac-worker")
    claimed = w.claim("mac-worker", task_id=running["task_id"])
    assert claimed and claimed["status"] == "running"
    queued = w.enqueue("p-queue", "main", "subtask", {"project_id": pid, "instruction": "排队"}, CAP, "mac-worker")
    other = w.enqueue("other-run", "main", "subtask", {"project_id": "other", "instruction": "别的"}, CAP, "mac-worker")

    deleted = await r.call("projects.delete", {"project_id": pid}, Conn())
    assert deleted == {"project_id": pid, "deleted": True}
    assert w.get("p-run")["status"] == "cancelled" and w.get("p-run")["cancel_reason"] == "project_deleted"
    assert w.get("p-run")["fence"] == claimed["fence"] + 1
    assert w.get("p-queue")["status"] == "cancelled" and w.get("p-queue")["cancel_reason"] == "project_deleted"
    assert w.get("other-run")["status"] == "queued"


def test_project_worker_candidates_fail_closed_without_registration_service(app):
    from pam.project import rpc as project_rpc

    app.nodes.register("mac-worker", "Mac Worker", "macos", [{"name": CAP}])
    app.agent_workers = SimpleNamespace()  # 没有 registered_nodes
    with pytest.raises(RpcError) as exc:
        project_rpc._agent_worker_candidates(app, "p1")
    assert exc.value.code == "agent_worker_unavailable"


def test_dispatch_authority_is_durable_worker_registration_not_nodes_commands(app, monkeypatch):
    """节点清单只提供在线状态；能不能派 / 映射目录只认 durable AgentWorkers 登记。"""
    app.nodes.register("mac-worker", "Mac Worker", "macos", [{"name": "exec.run"}])
    app.nodes.attach("mac-worker", lambda *_a, **_k: None)
    w = AgentWorkers(app)
    app.agent_workers = w
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    ctx.turn["project_id"] = "p1"
    monkeypatch.setattr(edition, "orchestration_unlimited", lambda: True)
    from pam.project import rpc as project_rpc

    monkeypatch.setattr(project_rpc, "project_worker_node_ids", lambda _app, _pid: ["mac-worker"])

    # 设备清单没写 agent.computer.dsh 命令，但 durable worker 没登记：不能派
    assert app.subagents._worker_target(ctx, "mac-worker") == (
        None, "指定设备尚未登记当前项目的本地目录映射，不能安全派发"
    )
    assert app.subagents._worker_target(ctx, None) == (None, None)

    # durable 登记了能力 + 当前项目目录映射：设备清单不需要声明命令，显式与自动都可派
    w.register_node("mac-worker", [CAP, f"{CAP}.project:p1"], max_concurrency=2)
    assert app.subagents._worker_target(ctx, "mac-worker") == ("mac-worker", None)
    assert app.subagents._worker_target(ctx, None) == ("mac-worker", None)

    # 只有设备清单声明命令、没有 durable 登记，仍然不可派
    app.nodes.register("declared-only", "Declared Only", "macos", [{"name": CAP}])
    app.nodes.attach("declared-only", lambda *_a, **_k: None)
    monkeypatch.setattr(project_rpc, "project_worker_node_ids", lambda _app, _pid: ["declared-only"])
    assert app.subagents._worker_target(ctx, "declared-only") == (
        None, "指定设备尚未登记当前项目的本地目录映射，不能安全派发"
    )
    assert app.subagents._worker_target(ctx, None) == (None, None)

    # 普通会话（无项目映射）显式指定：durable 能力登记才认，设备清单命令不算
    plain = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    assert app.subagents._worker_target(plain, "declared-only") == (
        None, "指定设备尚未登记 DSH worker capability"
    )
