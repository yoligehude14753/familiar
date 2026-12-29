"""v0.6.4.2 D2：无限模式统一多 Agent 编排、节点租约/择优/重路由、resume 复检、DSH+Codex 适配器与额度快照。

全部使用合成节点 / 合成 RPC，不连接真实设备或真实模型。
"""
from __future__ import annotations

import asyncio
import io
import json
import threading
from types import SimpleNamespace

import pytest

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.conf import edition
from pam.entry.agent_workers import AgentWorkers
from pam.entry.rpc import Rpc
from pam.model import concurrency
from pam.runtime import capabilities as cap
from pam.tools.subagent import agent_worker_client as client
from pam.tools.subagent import agent_worker_runtime as runtime

pytestmark = pytest.mark.real_edition

CAP = "agent.computer.dsh"
CODEX = "agent.computer.codex"


def _ctx(project_id: str | None = None) -> ToolContext:
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    if project_id:
        ctx.turn["project_id"] = project_id
    return ctx


def _node(node_id: str, *, online: bool = True, local: bool = False, platform: str = "macos") -> dict:
    return {
        "node_id": node_id,
        "display_name": node_id,
        "platform": platform,
        "online": online,
        "local": local,
        "commands": [],
    }


def _node_conn(node_id: str, platform: str = "macos"):
    return SimpleNamespace(
        who={"node_id": node_id, "platform": platform},
        platform=platform,
        node_ids={node_id},
        via="lan",
        public=False,
        origin=SimpleNamespace(route="lan", this_machine=lambda: False),
    )


async def _wait(predicate, *, timeout: float = 4.0):
    async def inner():
        while not predicate():
            await asyncio.sleep(0.01)
        return True

    await asyncio.wait_for(inner(), timeout=timeout)


class _Clock:
    def __init__(self, t: float = 1_000_000.0) -> None:
        self.t = float(t)

    def __call__(self) -> float:
        return self.t


def _register_online(app, monkeypatch, *nodes: str, local: str | None = None, online: bool = True):
    rows = [_node(nid, online=online, local=(nid == local)) for nid in nodes]
    monkeypatch.setattr(app.nodes, "list", lambda: rows)
    monkeypatch.setattr(
        app.nodes, "describe",
        lambda node_id: next((row for row in rows if row["node_id"] == node_id), None),
    )


# ---------- 1. 统一开关：个人 / 项目模式自动派发与择优 ----------

async def test_personal_mode_auto_selects_local_worker_then_remote_when_unlimited(app, monkeypatch):
    monkeypatch.setattr(edition, "orchestration_unlimited", lambda: True)
    _register_online(app, monkeypatch, "local-worker", "remote-worker", local="local-worker")
    app.agent_workers.register_node("local-worker", [CAP], max_concurrency=1, is_local=True)
    app.agent_workers.register_node("remote-worker", [CAP], max_concurrency=4)

    assert app.subagents._worker_target(_ctx(), None) == ("local-worker", None)
    picked = app.agent_workers.select_candidate_for_executors(
        None, None, {"local-worker", "remote-worker"}
    )
    assert picked == ("local-worker", CAP)

    monkeypatch.setattr(edition, "orchestration_unlimited", lambda: False)
    assert app.subagents._worker_target(_ctx(), None) == (None, None)


async def test_cli_does_not_use_local_model_slots_or_block_local_work(app, monkeypatch):
    from pam.jobs import native, pools, run_center

    original_limit = run_center.limit
    monkeypatch.setattr(run_center, "limit", lambda key, default: (
        1 if key in ("runs.subagents", "runs.subagents_per_session") else original_limit(key, default)
    ))
    _register_online(app, monkeypatch, "mac", local="mac")
    app.agent_workers.register_node("mac", [CAP, CODEX], is_local=True)
    monkeypatch.setattr(edition, "orchestration_unlimited", lambda: True)
    ctx = _ctx()
    aids = []
    try:
        for i in range(6):
            result = await app.subagents.spawn(ctx, f"CLI {i}", target_node_id=None if i % 2 else "mac")
            assert result["status"] == "running"
            aids.append(result["agent_id"])
        await _wait(lambda: all(app.agent_workers.get(aid) for aid in aids))
        assert not app.subagents.waiting and not app.subagents.holding
        assert app.subagents._cap("main", None) == ""
        assert app.subagents._would_queue("main", {}) == 0
        assert pools.used_subagent(app) == 0
        jobs = [app.job_manager.registry.get("subagent", aid) for aid in aids]
        assert all(native.state_word(j) == "queued" and ("subagent", 1) not in j.claims for j in jobs)
        assert {a["state"] for a in cap._gather_agents(app, "main")} == {"queued"}
        for aid in aids:
            assert app.agent_workers.claim("mac", task_id=aid) is not None
        await _wait(lambda: all(native.state_word(j) == "running" for j in jobs))
        assert pools.used_subagent(app) == 0
        assert {a["state"] for a in cap._gather_agents(app, "main")} == {"running"}
        host = cap.device_task_overview(app)["host"]
        agents = {agent["kind"]: agent for agent in host["agents"]}
        assert agents["subagent"]["active"] == 0
        assert agents["dsh"]["active"] == 6 and agents["dsh"]["status"] == "busy"
        assert agents["codex"]["active"] == 0 and agents["codex"]["status"] == "ready"
        for kind in ("dsh", "codex"):
            assert agents[kind]["max_concurrency"] is None and agents[kind]["available"] is None
        device = next(d for d in cap._gather_devices(app) if d["id"] == "mac")
        assert (device["max_concurrency"], device["available"], device["active"]) == (None, None, 6)
    finally:
        pending = [app.subagents.tasks[aid] for aid in aids if aid in app.subagents.tasks]
        for aid in aids:
            app.subagents.close(ctx, aid, "cleanup")
        await asyncio.gather(*pending, return_exceptions=True)
    assert all(aid not in app.subagents.tasks for aid in aids)


def test_multi_candidate_selection_prefers_available_then_load_ratio_then_node_id(app, monkeypatch):
    _register_online(app, monkeypatch, "node-a", "node-b", "node-c")
    app.agent_workers.register_node("node-a", [CAP], max_concurrency=1)
    app.agent_workers.register_node("node-b", [CAP], max_concurrency=4)
    app.agent_workers.register_node("node-c", [CAP], max_concurrency=2)
    # node-b 占 2 个槽（已满一半），node-c 空闲；都可用 2 但 node-c 负载率更低
    for task_id in ("b1", "b2"):
        app.agent_workers.enqueue(task_id, "main", "subtask", {"instruction": task_id}, CAP, target_node_id="node-b")
        assert app.agent_workers.claim("node-b", task_id=task_id) is not None
    picked = app.agent_workers.select_candidate_for_executors(
        None, None, {"node-a", "node-b", "node-c"}
    )
    assert picked == ("node-c", CAP)

    # node-c 被占满后回退到 node-b；node-a 无空闲槽位永不入选
    app.agent_workers.enqueue("c1", "main", "subtask", {"instruction": "c1"}, CAP, target_node_id="node-c")
    assert app.agent_workers.claim("node-c", task_id="c1") is not None
    assert app.agent_workers.select_candidate_for_executors(
        None, None, {"node-a", "node-b", "node-c"}
    ) == ("node-b", CAP)

    # 多候选绝不再返回 None
    app.agent_workers.cancel("b1")
    app.agent_workers.cancel("b2")
    app.agent_workers.cancel("c1")
    app.agent_workers.register_node("node-b", [CAP], max_concurrency=4)
    app.agent_workers.register_node("node-c", [CAP], max_concurrency=2)
    assert app.agent_workers.select_unique_candidate([CAP], None, {"node-b", "node-c"}) == "node-b"


def test_project_mode_uses_project_authorization_and_codex_capability(app, monkeypatch):
    from pam.project import rpc as project_rpc

    monkeypatch.setattr(edition, "orchestration_unlimited", lambda: True)
    _register_online(app, monkeypatch, "dsh-node", "codex-node")
    app.agent_workers.register_node("dsh-node", [CAP, f"{CAP}.project:p1"], max_concurrency=2)
    app.agent_workers.register_node("codex-node", [CODEX, f"{CODEX}.project:p1"], max_concurrency=2)
    monkeypatch.setattr(project_rpc, "project_worker_node_ids", lambda _app, _pid: ["codex-node"])

    picked = app.agent_workers.select_candidate_for_executors(
        "p1", ["codex-node"], {"dsh-node", "codex-node"}
    )
    assert picked == ("codex-node", CODEX)
    assert app.subagents._worker_target(_ctx("p1"), None) == ("codex-node", None)

    # 项目授权撤销后自动派发回退本机
    monkeypatch.setattr(project_rpc, "project_worker_node_ids", lambda _app, _pid: [])
    assert app.subagents._worker_target(_ctx("p1"), None) == (None, None)


# ---------- 2. 节点租约、续租、注销与额快照 ----------

async def test_node_lease_heartbeat_unregister_and_snapshot_active_lease(app, monkeypatch):
    clock = _Clock(2_000.0)
    workers = AgentWorkers(app, lease_s=10.0, node_lease_s=30.0, clock=clock)
    app.agent_workers = workers
    rpc = Rpc(app, background=lambda _c: None)
    from pam.entry.agent_workers import routes

    missing = [route for route in routes(app) if not rpc.has(route.name)]
    if missing:
        rpc.register(missing)

    registered = await rpc.call(
        "agent_worker.register", {"capabilities": [CAP], "max_concurrency": 2}, _node_conn("node-a")
    )
    assert registered["node"]["lease_expires_at"] == 2_030.0
    assert workers.node_lease_valid("node-a") is True
    assert workers.select_unique_candidate([CAP], None, {"node-a"}) == "node-a"

    workers.enqueue("task-run", "main", "subtask", {"instruction": "运行"}, CAP, target_node_id="node-a")
    claimed = workers.claim("node-a", task_id="task-run")
    assert claimed is not None and claimed["lease_expires_at"] == 2_010.0
    assert workers.worker_snapshot()[0]["active"] == 1

    clock.t = 2_011.0  # task lease 过期，但 noded 租约仍有效
    assert workers.worker_snapshot()[0]["active"] == 0
    renewed = await rpc.call("agent_worker.heartbeat", {"lease_s": 30.0}, _node_conn("node-a"))
    assert renewed["renewed"] is True and renewed["node"]["lease_expires_at"] == 2_041.0

    clock.t = 2_060.0  # node 租约过期：候选、快照、额度共用同一份判定
    assert workers.node_lease_valid("node-a") is False
    assert workers.select_unique_candidate([CAP], None, {"node-a"}) is None
    snap = workers.worker_snapshot()[0]
    assert snap["lease_valid"] is False and snap["available"] == 0 and snap["online"] is False

    removed = await rpc.call("agent_worker.unregister", {}, _node_conn("node-a"))
    assert removed == {"node_id": "node-a", "unregistered": True}
    assert workers.registered_nodes() == []
    assert workers.select_unique_candidate([CAP], None, {"node-a"}) is None


def test_capabilities_does_not_fabricate_device_or_agent_slots(app, monkeypatch):
    class _Nodes:
        def list(self):
            return [
                _node("plain-online"),
                _node("worker-online"),
            ]

    class _Workers:
        def worker_snapshot(self):
            return [{
                "node_id": "worker-online", "capabilities": [CAP], "max_concurrency": 2,
                "active": 1, "available": 1, "lease_valid": True,
            }]

    devices = {
        d["id"]: d for d in cap._gather_devices(SimpleNamespace(nodes=_Nodes(), agent_workers=_Workers()))
    }
    assert (devices["plain-online"]["max_concurrency"], devices["plain-online"]["active"],
            devices["plain-online"]["available"]) == (0, 0, 0)
    assert (devices["worker-online"]["max_concurrency"], devices["worker-online"]["active"],
            devices["worker-online"]["available"]) == (2, 1, 1)

    quota = cap._gather_quota(
        SimpleNamespace(model_sources=None),
        devices=list(devices.values()),
        agents=[{"id": "task-1", "title": "运行任务", "state": "running", "device_id": "worker-online"},
                {"id": "task-2", "title": "排队任务", "state": "queued", "device_id": "worker-online"}],
    )
    agents = [q for q in quota if q.get("subject_kind") == "agent"]
    assert agents and all(q["available"] == 0 and q["max_concurrency"] == 0 for q in agents)


def test_load_snapshot_derives_fg_reserve_and_authoritative_available_once(app, monkeypatch):
    monkeypatch.setattr(concurrency, "model_capacity", lambda app=None: 4)
    monkeypatch.setattr(app.llm, "gate", SimpleNamespace(status=lambda: {"backends": [{
        "backend": "own", "resource_id": "res", "capacity": 4, "capacity_set": 4,
        "in_flight": {"delegated": 1}, "queued": {"delegated": 1},
        "available": 3, "capacity_basis": "set",
    }]}), raising=False)
    load = cap.facts_from_app(app, audience="chat", session_id="main").load[0]
    assert load["fg_reserve"] == 1
    assert load["available"] == 2  # M4 - active1 - fg_reserve1，不叠加 status.available=3 造成双扣

    monkeypatch.setattr(app.llm, "gate", SimpleNamespace(status=lambda: {"backends": [{
        "backend": "own", "resource_id": "res", "capacity": 4, "capacity_set": 4,
        "in_flight": {"user": 1, "delegated": 1}, "queued": {},
        "available": 2, "capacity_basis": "set",
    }]}), raising=False)
    load2 = cap.facts_from_app(app, audience="chat", session_id="main").load[0]
    assert load2["fg_reserve"] == 0
    assert load2["available"] == 2


def test_supervisor_snapshot_exposes_unified_switch(app):
    edition.set_orchestration_unlimited(True)
    try:
        assert cap.supervisor_snapshot(app, session_id="main")["orchestration_unlimited"] is True
    finally:
        edition.set_orchestration_unlimited(False)
    assert cap.supervisor_snapshot(app, session_id="main")["orchestration_unlimited"] is False


# ---------- 3. 等待中任务节点失联重路由；任何终态释放父会话 slot ----------

async def test_waiting_worker_task_reroutes_to_another_eligible_node(app, monkeypatch):
    from pam.project import rpc as project_rpc

    monkeypatch.setattr(project_rpc, "project_worker_node_ids", lambda _app, _pid: ["worker-a", "worker-b"])
    _register_online(app, monkeypatch, "worker-a", "worker-b")
    app.agent_workers.register_node("worker-a", [CAP], max_concurrency=1)
    app.agent_workers.register_node("worker-b", [CAP], max_concurrency=1)
    monkeypatch.setattr(app.subagents, "_land", lambda row, result: "")

    result = await app.subagents.spawn(_ctx(), "重路由任务", target_node_id="worker-a")
    aid = result["agent_id"]
    await _wait(lambda: (row := app.agent_workers.get(aid)) is not None and row["status"] == "queued")
    app.agent_workers.unregister_node("worker-a")
    await _wait(lambda: (row := app.agent_workers.get(aid)) is not None and row["target_node_id"] == "worker-b")

    claimed = app.agent_workers.claim("worker-b", task_id=aid)
    assert claimed is not None and claimed["target_node_id"] == "worker-b"
    app.agent_workers.complete("worker-b", aid, claimed["attempt"], claimed["fence"], {"text": "换节点完成"})
    await asyncio.wait_for(app.subagents.tasks[aid], timeout=3.0)
    row = app.db.one("SELECT * FROM subagents WHERE agent_id=?", (aid,))
    assert row["status"] == "succeeded" and row["result"] == "换节点完成"
    assert not app.subagents.holding.get("main")


async def test_waiting_worker_task_without_other_node_finishes_and_releases_slot(app, monkeypatch):
    _register_online(app, monkeypatch, "worker-a")
    app.agent_workers.register_node("worker-a", [CAP], max_concurrency=1)
    result = await app.subagents.spawn(_ctx(), "无路可走", target_node_id="worker-a")
    aid = result["agent_id"]
    await _wait(lambda: (row := app.agent_workers.get(aid)) is not None and row["status"] == "queued")
    app.agent_workers.unregister_node("worker-a")
    await asyncio.wait_for(app.subagents.tasks[aid], timeout=4.0)
    row = app.db.one("SELECT * FROM subagents WHERE agent_id=?", (aid,))
    assert row["status"] == "failed" and "目标设备失联" in (row["error"] or "")
    assert app.agent_workers.get(aid)["status"] == "cancelled"
    assert not app.subagents.holding.get("main")


# ---------- 4. subagent.resume 真实能力 / 项目授权 / 租约在线复检 ----------

async def test_resume_uses_saved_codex_capability_and_no_legacy_commands_check(app, monkeypatch):
    _register_online(app, monkeypatch, "codex-node")
    app.agent_workers.register_node("codex-node", [CODEX], max_concurrency=1)
    result = await app.subagents.spawn(_ctx(), "codex 续跑", target_node_id="codex-node")
    aid, sid = result["agent_id"], result["session_id"]
    await _wait(lambda: (row := app.agent_workers.get(aid)) is not None and row["status"] == "queued")
    dispatch = app.session_store.session(sid)["context"]["agent_worker_dispatch"]
    assert dispatch["required_capability"] == CODEX
    app.agent_workers.cancel(aid, reason="模拟结束")
    await asyncio.wait_for(app.subagents.tasks[aid], timeout=2.0)

    resumed = app.subagents.resume(_ctx(), aid, "继续")
    assert resumed["status"] == "running" and resumed["target_node_id"] == "codex-node"
    assert app.session_store.session(sid)["context"]["agent_worker_dispatch"]["task_id"] != dispatch["task_id"]
    await _wait(lambda: app.agent_workers.get(
        app.session_store.session(sid)["context"]["agent_worker_dispatch"]["task_id"]
    ) is not None)
    app.subagents.close(_ctx(), aid, "cleanup")
    await asyncio.gather(app.subagents.tasks[aid], return_exceptions=True)


async def test_resume_rejects_missing_capability_revoked_project_auth_and_offline_without_mutation(app, monkeypatch):
    from pam.project import rpc as project_rpc

    monkeypatch.setattr(project_rpc, "project_worker_node_ids", lambda _app, _pid: ["worker-a"])
    _register_online(app, monkeypatch, "worker-a")
    app.agent_workers.register_node("worker-a", [CAP, f"{CAP}.project:p1"], max_concurrency=1)
    result = await app.subagents.spawn(_ctx("p1"), "项目续跑", target_node_id="worker-a")
    aid = result["agent_id"]
    await _wait(lambda: (row := app.agent_workers.get(aid)) is not None and row["status"] == "queued")
    app.agent_workers.cancel(aid, reason="模拟结束")
    await asyncio.wait_for(app.subagents.tasks[aid], timeout=2.0)
    assert not app.subagents.holding.get("main")

    def _status() -> str:
        return app.db.one("SELECT status FROM subagents WHERE agent_id=?", (aid,))["status"]

    # 项目授权撤销
    monkeypatch.setattr(project_rpc, "project_worker_node_ids", lambda _app, _pid: [])
    denied = app.subagents.resume(_ctx("p1"), aid, "撤销后")
    assert "error" in denied and "获准" in denied["error"]
    assert _status() == "cancelled" and not app.subagents.holding.get("main")

    # 能力注销
    monkeypatch.setattr(project_rpc, "project_worker_node_ids", lambda _app, _pid: ["worker-a"])
    app.agent_workers.unregister_node("worker-a")
    denied = app.subagents.resume(_ctx("p1"), aid, "能力没了")
    assert "error" in denied and "执行能力" in denied["error"]
    assert _status() == "cancelled" and not app.subagents.holding.get("main")

    # 节点离线 / 租约无效
    app.agent_workers.register_node("worker-a", [CAP, f"{CAP}.project:p1"], max_concurrency=1)
    monkeypatch.setattr(app.nodes, "describe", lambda node_id: _node(node_id, online=False))
    denied = app.subagents.resume(_ctx("p1"), aid, "离线")
    assert "error" in denied and "离线" in denied["error"]
    assert _status() == "cancelled" and not app.subagents.holding.get("main")


# ---------- 5. client / runtime：仅显式限制并发、多执行器真实检测、codex exec、bridge 退出 ----------

async def test_client_validates_concurrency_and_capability_limit():
    assert client.MAX_CAPABILITIES == 64
    base = {"worker_id": "w", "dsh_command": ["dsh"], "workspace": "/w", "project_roots": {}}
    for bad in (0, -1, True, "4", 1.5):
        with pytest.raises(ValueError):
            await client._run({**base, "max_concurrency": bad})
    roots = {f"prj_{i}": f"/tmp/{i}" for i in range(31)}
    assert len(client._worker_capability_list((CAP,), (CODEX,), roots)) == 64
    with pytest.raises(ValueError, match="64"):
        client._worker_capability_list((CAP,), (CODEX,), {**roots, "prj_31": "/tmp/31"})


def test_client_executor_detection_only_registers_real_executables(monkeypatch):
    monkeypatch.setattr(client.shutil, "which", lambda name: f"/found/{name}" if name in ("dsh", "codex") else None)
    assert client._resolve_executor_commands({"dsh_command": ["dsh"], "codex_enabled": True}) == (
        ("dsh",), ("codex",)
    )
    monkeypatch.setattr(client.shutil, "which", lambda name: "/found/dsh" if name == "dsh" else None)
    assert client._resolve_executor_commands({"dsh_command": ["dsh"], "codex_enabled": True}) == (
        ("dsh",), None
    )
    monkeypatch.setattr(client.shutil, "which", lambda name: "/found/codex" if name == "codex" else None)
    assert client._resolve_executor_commands({"dsh_command": ["dsh"], "codex_enabled": True}) == (
        None, ("codex",)
    )


@pytest.mark.parametrize("limit", [None, 2, 999])
async def test_client_registers_both_executors_and_unregisters_on_exit(monkeypatch, tmp_path, limit):
    monkeypatch.setenv("PAM_HOST_WORKER_MAX_CONCURRENCY", str(limit) if limit else "")
    for key in tuple(client.os.environ):
        if key.endswith("WORKER_MAX_CONCURRENCY") and key != "PAM_HOST_WORKER_MAX_CONCURRENCY":
            monkeypatch.delenv(key)
    root = tmp_path / "project"
    metadata = root / ".familiar" / "project.json"
    metadata.parent.mkdir(parents=True)
    metadata.write_text('{"project_id":"prj_synthetic"}', encoding="utf-8")
    monkeypatch.setattr(client.shutil, "which", lambda name: f"/found/{name}" if name in ("dsh", "codex") else None)
    seen = {}

    class Bridge:
        def __init__(self):
            self.stop = asyncio.Event()
            self.calls = []

        async def request(self, method, params):
            self.calls.append((method, dict(params)))
            return {}

        def close(self):
            self.stop.set()

        async def read_replies(self):
            await self.stop.wait()

    class LocalRuntime:
        def __init__(self, api, config):
            seen["config"] = config

        async def run(self, stop):
            stop.set()

    bridge = Bridge()
    monkeypatch.setattr(client, "StdioRpcBridge", lambda: bridge)
    monkeypatch.setattr(client, "AgentWorkerRuntime", LocalRuntime)
    assert await client._run({
        "worker_id": "mac-synthetic",
        "dsh_command": ["dsh"],
        "codex_command": ["codex"],
        "workspace": "/worker/workspace",
        "project_roots": {"prj_synthetic": str(root)},
    }) == 0
    method, params = bridge.calls[0]
    assert method == "agent_worker.register"
    assert params["max_concurrency"] == seen["config"].max_concurrency == limit
    assert set(params["capabilities"]) == {
        CAP, f"{CAP}.project:prj_synthetic", CODEX, f"{CODEX}.project:prj_synthetic",
    }
    assert seen["config"].codex_command == ("codex",)
    assert bridge.calls[-1][0] == "agent_worker.unregister"


async def test_runtime_codex_exec_adapter_and_missing_executor_fails_without_dsh(monkeypatch):
    from test_agent_worker_runtime import FakeAPI, FakeSpawn, _config, _make_task, _wait_until

    task = _make_task(
        task_id="task-codex",
        instruction="只做 codex 合成验证",
        capability={"required": CODEX},
    )
    codex_lines = [
        json.dumps({"type": "thread.started", "thread_id": "thread-codex-1"}) + "\n",
        json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "codex 完成"}}) + "\n",
        json.dumps({"type": "turn.completed"}) + "\n",
    ]
    api = FakeAPI([task])
    spawn = FakeSpawn(stdout_lines=codex_lines)
    cfg = _config(codex_command=("codex",))
    rt = runtime.AgentWorkerRuntime(api, cfg, spawn=spawn)
    stop = asyncio.Event()
    loop_task = asyncio.create_task(rt.run(stop))
    await _wait_until(lambda: len(api.completes) == 1, what="codex completion")
    stop.set()
    await asyncio.wait_for(loop_task, timeout=2.0)
    proc = spawn.processes[0]
    argv = list(proc.argv)
    assert argv[:2] == ["codex", "exec"] and "--json" in argv and argv[-1] == "-"
    assert proc.kwargs["cwd"] == "/synthetic/workdir"
    assert b"codex" in proc.stdin.data or "只做 codex 合成验证".encode() in proc.stdin.data
    assert api.completes[0][3]["text"] == "codex 完成"
    assert api.completes[0][3]["session_id"] == "thread-codex-1"

    api2 = FakeAPI([task])
    spawn2 = FakeSpawn()
    rt2 = runtime.AgentWorkerRuntime(api2, _config(), spawn=spawn2)
    stop2 = asyncio.Event()
    loop2 = asyncio.create_task(rt2.run(stop2))
    await _wait_until(lambda: len(api2.fails) == 1, what="missing codex executor failed")
    stop2.set()
    await asyncio.wait_for(loop2, timeout=2.0)
    assert spawn2.processes == []
    assert api2.fails[0][3]["code"] == "executor_unavailable"


async def test_stdio_bridge_close_unblocks_reader_and_uses_daemon_thread():
    class BlockingInput:
        def __init__(self):
            self.started = threading.Event()
            self.release = threading.Event()

        def readline(self):
            self.started.set()
            self.release.wait(5)
            return ""

    stream = BlockingInput()
    bridge = client.StdioRpcBridge(input_stream=stream, output_stream=io.StringIO())
    reader = asyncio.create_task(bridge.read_replies())
    await asyncio.to_thread(stream.started.wait, 1.0)
    bridge.close()
    await asyncio.wait_for(reader, timeout=1.0)
    assert bridge._reader_thread is not None and bridge._reader_thread.daemon is True
    stream.release.set()


async def test_client_node_heartbeat_loop_renews_node_lease():
    class Bridge:
        def __init__(self):
            self.stop = asyncio.Event()
            self.calls = []

        async def request(self, method, params):
            self.calls.append((method, dict(params)))
            self.stop.set()
            return {}

    bridge = Bridge()
    await asyncio.wait_for(client._node_heartbeat_loop(bridge, interval=0.01), timeout=1.0)
    assert bridge.calls and bridge.calls[0] == ("agent_worker.heartbeat", {})
