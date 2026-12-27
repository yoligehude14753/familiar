"""项目级 DSH Worker 授权的最小后端回归。

干什么：锁住 Owner-only、真实 DSH 候选、fail-closed 与 KV 持久化。
怎么跑：cd core && PYTHONPATH=src <python> -m pytest tests/group/test_project_worker_policy.py -q
需要：现有 app 夹具，不访问真实设备或网络。
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from pam.base.rpc_base import RpcError
from pam.entry.agent_workers import AgentWorkers
from pam.entry.rpc import Rpc
from pam.project import service as project_service
from pam.team import store as team_store


GROUP_MODULES = ("team", "project", "iteration", "review", "share_sync")


class Conn:
    """RPC 连接替身。空 claims 按单用户核语义解析为 local_owner。"""

    def __init__(self, **who):
        self.who = who or None
        self.public = False


class WorkerRegistry:
    def __init__(self, rows: list[dict], registered: set[str]) -> None:
        self.rows = rows
        self.registered = registered

    def list(self) -> list[dict]:
        return list(self.rows)

    def supports_node(self, node_id: str, capability: str) -> bool:
        return node_id in self.registered and capability == "agent.computer.dsh"

    def cancel_project_tasks_tx(self, connection, project_id: str, node_ids: list[str]) -> int:
        return 0


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda _c: None)


def stage(app, tmp_path: Path, *, project_owner: str = "mem_owner") -> tuple[str, Path]:
    for module in GROUP_MODULES:
        app.modules.set(module, True)
    team_store.ensure_schema(app.db)
    root = tmp_path / "项目"
    root.mkdir(parents=True, exist_ok=True)
    pid = project_service.create_project(
        app.db,
        root,
        name="Worker 项目",
        kind="finance",
        owner_member=project_owner,
        team_id="tm_local",
    )
    return pid, root


def dsh(node_id: str, *, online: bool = True) -> dict:
    return {
        "node_id": node_id,
        "display_name": node_id.upper(),
        "online": online,
        "commands": [{"name": "agent.computer.dsh"}],
    }


@pytest.fixture
def registry(app):
    reg = WorkerRegistry([
        dsh("mac-worker"),
        dsh("declared-only"),
        {
            "node_id": "ordinary-mac",
            "display_name": "普通 Mac",
            "online": True,
            "commands": [{"name": "ingest.status"}],
        },
        dsh("offline-worker", online=False),
        {**dsh("fake-worker"), "platform": "fake"},
    ], {"mac-worker", "offline-worker", "fake-worker"})
    app.nodes.list = reg.list
    app.agent_workers = reg
    return reg


async def test_owner_get_set_filters_non_dsh_and_persists_in_core_kv(app, tmp_path, registry):
    pid, _root = stage(app, tmp_path)
    r = rpc(app)

    got = await r.call("project.worker_nodes.get", {"project_id": pid}, Conn())
    assert [node["node_id"] for node in got["candidates"]] == ["mac-worker", "offline-worker"]
    assert got["node_ids"] == []

    saved = await r.call(
        "project.worker_nodes.set",
        {"project_id": pid, "node_ids": ["offline-worker", "mac-worker"]},
        Conn(),
    )
    assert saved == {"project_id": pid, "node_ids": ["mac-worker", "offline-worker"]}
    assert json.loads(app.db.kv_get(f"project.worker_nodes:{pid}")) == ["mac-worker", "offline-worker"]

    # Worker 掉线时，durable 注册与本地项目授权仍保留。
    registered = WorkerRegistry([dsh("mac-worker"), dsh("offline-worker", online=False)],
                                {"mac-worker", "offline-worker"})
    app.nodes.list = registered.list
    app.agent_workers = registered
    after = await r.call("project.worker_nodes.get", {"project_id": pid}, Conn())
    assert after["node_ids"] == ["mac-worker", "offline-worker"]
    assert [node["node_id"] for node in after["candidates"]] == ["mac-worker", "offline-worker"]


async def test_worker_service_missing_fails_closed_without_reading_policy(app, tmp_path):
    pid, _root = stage(app, tmp_path)
    r = rpc(app)
    app.nodes.list = None

    with pytest.raises(RpcError) as exc:
        await r.call("project.worker_nodes.get", {"project_id": pid}, Conn())
    assert exc.value.code == "agent_worker_unavailable"


async def test_set_rejects_non_dsh_or_unknown_node_without_overwriting(app, tmp_path, registry):
    pid, _root = stage(app, tmp_path)
    r = rpc(app)
    await r.call("project.worker_nodes.set", {"project_id": pid, "node_ids": ["mac-worker"]}, Conn())

    with pytest.raises(RpcError) as exc:
        await r.call("project.worker_nodes.set", {"project_id": pid, "node_ids": ["ordinary-mac"]}, Conn())
    assert exc.value.code == "bad_request"
    assert json.loads(app.db.kv_get(f"project.worker_nodes:{pid}")) == ["mac-worker"]

    with pytest.raises(RpcError) as exc:
        await r.call("project.worker_nodes.set", {"project_id": pid, "node_ids": ["declared-only"]}, Conn())
    assert exc.value.code == "bad_request"

    with pytest.raises(RpcError) as exc:
        await r.call("project.worker_nodes.set", {"project_id": pid, "node_ids": ["missing"]}, Conn())
    assert exc.value.code == "bad_request"
    assert json.loads(app.db.kv_get(f"project.worker_nodes:{pid}")) == ["mac-worker"]


async def test_team_member_cannot_read_or_write_local_owner_policy(app, tmp_path, registry):
    pid, _root = stage(app, tmp_path)
    r = rpc(app)
    member = Conn(
        plane="team_member",
        member_id="mem_write",
        team_id="tm_local",
        project_roles={pid: "write"},
    )

    for method, params in (
        ("project.worker_nodes.get", {"project_id": pid}),
        ("project.worker_nodes.set", {"project_id": pid, "node_ids": []}),
    ):
        with pytest.raises(RpcError) as exc:
            await r.call(method, params, member)
        assert exc.value.code == "role_insufficient"


async def test_local_owner_policy_is_independent_of_shared_project_owner(app, tmp_path, registry):
    pid, _root = stage(app, tmp_path, project_owner="mem_alice")
    got = await rpc(app).call("project.worker_nodes.get", {"project_id": pid}, Conn())
    assert got["project_id"] == pid
    assert got["node_ids"] == []


async def test_corrupt_policy_fails_closed_without_overwriting(app, tmp_path, registry):
    pid, _root = stage(app, tmp_path)
    r = rpc(app)
    app.db.kv_set(f"project.worker_nodes:{pid}", "{bad")

    with pytest.raises(RpcError) as exc:
        await r.call("project.worker_nodes.get", {"project_id": pid}, Conn())
    assert exc.value.code == "worker_policy_unavailable"
    assert app.db.kv_get(f"project.worker_nodes:{pid}") == "{bad"


async def test_revoking_project_worker_cancels_queued_and_running_tasks_atomically(app, tmp_path, registry):
    pid, _root = stage(app, tmp_path)
    worker_service = AgentWorkers(app)
    worker_service.register_node(
        "mac-worker",
        ["agent.computer.dsh", f"agent.computer.dsh.project:{pid}"],
    )
    app.agent_workers = worker_service
    registry.rows[:] = [dsh("mac-worker"), dsh("offline-worker", online=False)]
    registry.registered.clear()
    registry.registered.update({"mac-worker", "offline-worker"})
    r = rpc(app)
    await r.call("project.worker_nodes.set", {"project_id": pid, "node_ids": ["mac-worker"]}, Conn())
    from pam.project.rpc import project_worker_node_ids

    assert project_worker_node_ids(app, pid) == ["mac-worker"]
    assert worker_service.supports_node("mac-worker", "agent.computer.dsh")

    running = worker_service.enqueue(
        "project-running",
        "main",
        "agent.computer.subtask",
        {"project_id": pid, "instruction": "合成运行中任务"},
        "agent.computer.dsh",
        "mac-worker",
    )
    claim = worker_service.claim("mac-worker", task_id=running["task_id"])
    assert claim is not None
    queued = worker_service.enqueue(
        "project-queued",
        "main",
        "agent.computer.subtask",
        {"project_id": pid, "instruction": "合成排队任务"},
        "agent.computer.dsh",
        "mac-worker",
    )

    await r.call("project.worker_nodes.set", {"project_id": pid, "node_ids": []}, Conn())
    cancelled_running = worker_service.get(running["task_id"])
    cancelled_queued = worker_service.get(queued["task_id"])
    assert cancelled_running["status"] == "cancelled"
    assert cancelled_running["fence"] == claim["fence"] + 1
    assert cancelled_queued["status"] == "cancelled"
    assert worker_service.heartbeat(
        "mac-worker", claim["task_id"], claim["attempt"], claim["fence"]
    )["cancel_requested"] is True
    with pytest.raises(RpcError) as exc:
        worker_service.complete(
            "mac-worker", claim["task_id"], claim["attempt"], claim["fence"], {"text": "迟到结果"}
        )
    assert exc.value.code == "conflict"


async def test_claim_revalidates_project_worker_allowlist(app, tmp_path, registry):
    pid, _root = stage(app, tmp_path)
    worker_service = AgentWorkers(app)
    worker_service.register_node(
        "mac-worker",
        ["agent.computer.dsh", f"agent.computer.dsh.project:{pid}"],
    )
    app.agent_workers = worker_service
    registry.rows[:] = [dsh("mac-worker")]
    registry.registered.clear()
    registry.registered.add("mac-worker")
    r = rpc(app)
    await r.call("project.worker_nodes.set", {"project_id": pid, "node_ids": ["mac-worker"]}, Conn())
    queued = worker_service.enqueue(
        "project-revalidate",
        "main",
        "agent.computer.subtask",
        {"project_id": pid, "instruction": "合成任务"},
        "agent.computer.dsh",
        "mac-worker",
    )
    assert queued["status"] == "queued"
    app.db.kv_set(f"project.worker_nodes:{pid}", "[]")

    assert worker_service.claim("mac-worker", task_id=queued["task_id"]) is None
    assert worker_service.get(queued["task_id"])["status"] == "queued"
