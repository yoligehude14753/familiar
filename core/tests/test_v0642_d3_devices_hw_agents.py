# v0.6.4.2 D3：设备与 Agent 管理 —— hardware 真实采集上报/持久化、devices.list 跨会话任务与 Agent 视图。
# 全部用合成设备 / 合成命令，不连接真实硬件（Agent Computer 探测函数按需 monkeypatch 成确定值）。
from __future__ import annotations

from types import SimpleNamespace

import pytest

from pam.conf import edition
from pam.entry import agent_workers as agent_workers_module
from pam.entry.agent_workers import AgentWorkers
from pam.entry.rpc import Rpc
from pam.runtime import capabilities as cap

pytestmark = pytest.mark.real_edition

CAP = "agent.computer.dsh"
CODEX = "agent.computer.codex"


class _Clock:
    def __init__(self, t: float = 5_000.0) -> None:
        self.t = float(t)

    def __call__(self) -> float:
        return self.t


def _rpc(app, online: dict | None = None) -> Rpc:
    online_map = online if online is not None else {}

    async def close_node(_nid, except_conn=None):
        return None

    gw = SimpleNamespace(online_nodes=lambda: dict(online_map), close_node=close_node)
    return Rpc(app, background=lambda _c: None, gateway=gw)


async def _register(rpc: Rpc, node_id: str, *, platform: str = "macos", hardware=None) -> None:
    params = {"node_id": node_id, "display_name": node_id, "platform": platform, "commands": []}
    if hardware is not None:
        params["hardware"] = hardware
    assert await rpc.call("node.register", params) == {}


# ---------- 1. hardware 结构与归一化 ----------

def test_normalize_hardware_keeps_real_fields_and_drops_invalid_ones():
    raw = {
        "ram_total_gb": 32.0, "ram_avail_gb": 18.4, "disk_total_gb": 994.0, "disk_free_gb": 412.5,
        "chip": " Apple M3 ", "cpu_cores": 8,
        "gpus": [
            {"name": "NVIDIA RTX 5090 D", "vram_total_gb": 32.0, "vram_used_gb": 1.2},
            {"name": "", "vram_total_gb": 16.0},
        ],
        "unified_memory": True,
    }
    assert cap.normalize_hardware(raw) == {
        "ram_total_gb": 32.0, "ram_avail_gb": 18.4, "disk_total_gb": 994.0, "disk_free_gb": 412.5,
        "chip": "Apple M3", "cpu_cores": 8,
        "gpus": [{"name": "NVIDIA RTX 5090 D", "vram_total_gb": 32.0, "vram_used_gb": 1.2}],
        "unified_memory": True,
    }
    assert cap.normalize_hardware({"ram_total_gb": -1, "cpu_cores": True, "chip": "  ", "gpus": [{"name": ""}]}) is None
    assert cap.normalize_hardware("not-a-dict") is None


def test_host_hardware_probe_uses_real_sources_and_caches_30s(monkeypatch):
    cap.clear_hardware_cache()
    clock = [100.0]
    calls = {"mem": 0, "disk": 0, "chip": 0, "cores": 0, "gpu": 0, "unified": 0}

    def mem():
        calls["mem"] += 1
        return 32.0, 18.4

    def disk(root=None):
        calls["disk"] += 1
        return 994.0, 412.5

    def chip():
        calls["chip"] += 1
        return "Apple M3"

    def cores():
        calls["cores"] += 1
        return 8

    def gpu():
        calls["gpu"] += 1
        return [{"name": "NVIDIA RTX 5090 D", "vram_total_gb": 32.0, "vram_used_gb": 1.2}]

    def unified():
        calls["unified"] += 1
        return True

    monkeypatch.setattr(cap.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(cap, "_probe_memory_gb", mem)
    monkeypatch.setattr(cap, "_probe_disk_gb", disk)
    monkeypatch.setattr(cap, "_probe_chip", chip)
    monkeypatch.setattr(cap, "_probe_cpu_cores", cores)
    monkeypatch.setattr(cap, "_probe_gpus", gpu)
    monkeypatch.setattr(cap, "_probe_unified_memory", unified)
    try:
        first = cap.host_hardware()
        second = cap.host_hardware()
        expected = {
            "ram_total_gb": 32.0, "ram_avail_gb": 18.4, "disk_total_gb": 994.0, "disk_free_gb": 412.5,
            "chip": "Apple M3", "cpu_cores": 8,
            "gpus": [{"name": "NVIDIA RTX 5090 D", "vram_total_gb": 32.0, "vram_used_gb": 1.2}],
            "unified_memory": True,
        }
        assert first == second == expected
        assert calls == {"mem": 1, "disk": 1, "chip": 1, "cores": 1, "gpu": 1, "unified": 1}
        # 调用方改返回值不污染缓存
        first["gpus"][0]["name"] = "changed"
        assert cap.host_hardware()["gpus"][0]["name"] == "NVIDIA RTX 5090 D"
        clock[0] = 130.5
        assert cap.host_hardware() == expected
        assert calls["mem"] == 2 and calls["gpu"] == 2
    finally:
        cap.clear_hardware_cache()


def test_probe_gpus_parses_nvidia_smi_with_two_second_timeout(monkeypatch):
    seen: dict = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        seen["timeout"] = kwargs.get("timeout")
        return SimpleNamespace(returncode=0, stdout="NVIDIA RTX 5090 D, 32768, 1229\n")

    monkeypatch.setattr(cap.shutil, "which", lambda name: "/usr/bin/nvidia-smi" if name == "nvidia-smi" else None)
    monkeypatch.setattr(cap.subprocess, "run", fake_run)
    assert cap._probe_gpus() == [{"name": "NVIDIA RTX 5090 D", "vram_total_gb": 32.0, "vram_used_gb": 1.2}]
    assert seen["argv"][0] == "/usr/bin/nvidia-smi"
    assert "--query-gpu=name,memory.total,memory.used" in seen["argv"]
    assert seen["timeout"] == 2.0

    monkeypatch.setattr(cap.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(TimeoutError()))
    assert cap._probe_gpus() == []
    monkeypatch.setattr(cap.shutil, "which", lambda name: None)
    assert cap._probe_gpus() == []


# ---------- 2. node.register hardware 持久化：重连保留、新上报刷新 ----------

async def test_node_register_persists_hardware_and_refreshes_on_new_report(app, monkeypatch):
    monkeypatch.setattr(cap, "host_hardware", lambda root=None: {"cpu_cores": 4})
    online = {"mac1": 100.0}
    rpc = _rpc(app, online)
    hardware = {
        "ram_total_gb": 32.0, "ram_avail_gb": 18.4, "disk_total_gb": 994.0, "disk_free_gb": 412.5,
        "chip": "Apple M3", "cpu_cores": 8,
        "gpus": [{"name": "NVIDIA RTX 5090 D", "vram_total_gb": 32.0, "vram_used_gb": 1.2}],
        "unified_memory": True,
    }
    await _register(rpc, "mac1", hardware=hardware)
    dev = {d["node_id"]: d for d in (await rpc.call("devices.list", {}))["devices"]}["mac1"]
    assert dev["hardware"] == hardware

    # 重连没带 hardware：保留上次的值
    await _register(rpc, "mac1")
    dev = {d["node_id"]: d for d in (await rpc.call("devices.list", {}))["devices"]}["mac1"]
    assert dev["hardware"] == hardware

    # 新上报刷新（整份替换，不残留旧字段）
    refreshed = {"ram_total_gb": 64.0, "ram_avail_gb": 40.0, "chip": "Apple M4", "cpu_cores": 12, "unified_memory": True}
    await _register(rpc, "mac1", hardware=refreshed)
    dev = {d["node_id"]: d for d in (await rpc.call("devices.list", {}))["devices"]}["mac1"]
    assert dev["hardware"] == refreshed

    # 坏上报不覆盖有效的上次值
    await _register(rpc, "mac1", hardware={"ram_total_gb": -3, "cpu_cores": 0, "gpus": [{"name": ""}]})
    dev = {d["node_id"]: d for d in (await rpc.call("devices.list", {}))["devices"]}["mac1"]
    assert dev["hardware"] == refreshed


async def test_client_register_capabilities_forwards_hardware(app, monkeypatch):
    monkeypatch.setattr(cap, "host_hardware", lambda root=None: None)
    rpc = _rpc(app)
    out = await rpc.call("client.register_capabilities", {
        "client_id": "phone1", "platform": "android", "display_name": "Pixel",
        "capabilities": {"device_commands": {}},
        "hardware": {"ram_total_gb": 8.0, "ram_avail_gb": 3.5, "cpu_cores": 8},
    })
    assert out == {}
    dev = {d["node_id"]: d for d in (await rpc.call("devices.list", {}))["devices"]}["phone1"]
    assert dev["hardware"] == {"ram_total_gb": 8.0, "ram_avail_gb": 3.5, "cpu_cores": 8}


# ---------- 3. devices.list 的 Agent / 跨会话任务 / host / 未分配任务 / 统一开关 ----------

async def test_devices_list_derives_device_agents_and_cross_session_tasks(app, monkeypatch):
    monkeypatch.setattr(cap, "host_hardware", lambda root=None: {"cpu_cores": 12, "chip": "Test Host"})
    online = {"mac1": 100.0}  # linux1 离线，但它的任务仍按目标 / 实际设备归属
    rpc = _rpc(app, online)
    await _register(rpc, "mac1", hardware={"ram_total_gb": 16.0})
    await _register(rpc, "linux1", platform="linux", hardware={"ram_total_gb": 64.0})
    workers = app.agent_workers
    workers.register_node("mac1", [CAP, CODEX, f"{CAP}.project:p1"], max_concurrency=2)
    workers.register_node("linux1", [CODEX], max_concurrency=1)

    # 跨会话：main 之外的会话任务也必须出现
    workers.enqueue("task_dsh", "other-session", "agent.computer.subtask", {"title": "跑测试"}, CAP, target_node_id="mac1")
    claimed = workers.claim("mac1", task_id="task_dsh")
    assert claimed and claimed["worker_node_id"] == "mac1"
    workers.enqueue("task_codex_q", "third-session", "agent.computer.subtask", {"title": "代码检视"}, CODEX, target_node_id="mac1")
    workers.enqueue("task_linux_run", "main", "agent.computer.subtask", {"title": "Linux 上跑"}, CODEX, target_node_id="linux1")
    claimed_linux = workers.claim("linux1", task_id="task_linux_run")
    assert claimed_linux and claimed_linux["worker_node_id"] == "linux1"
    workers.enqueue("task_linux_q", "third-session", "agent.computer.subtask", {"title": "Linux 排队"}, CODEX, target_node_id="linux1")
    workers.enqueue("task_unassigned", "other-session", "agent.computer.subtask", {"title": "还没分设备"}, CAP, target_node_id=None)

    monkeypatch.setattr(edition, "orchestration_unlimited", lambda: True)
    result = await rpc.call("devices.list", {})
    assert result["orchestration_unlimited"] is True
    monkeypatch.setattr(edition, "orchestration_unlimited", lambda: False)
    assert (await rpc.call("devices.list", {}))["orchestration_unlimited"] is False

    by_id = {d["node_id"]: d for d in result["devices"]}
    mac = by_id["mac1"]
    linux = by_id["linux1"]
    # 100% 向后兼容既有字段
    assert {"node_id", "name", "device_family", "platform", "online", "last_seen_at", "permissions",
            "build", "route", "seen_route", "connected_at", "behind", "latest_version", "approved"} <= set(mac)
    assert mac["hardware"] == {"ram_total_gb": 16.0}
    assert linux["hardware"] == {"ram_total_gb": 64.0}

    # mac1：两个执行器 DSH / Codex，按注册能力派生；DSH 忙碌、Codex 空闲
    assert [a["kind"] for a in mac["agents"]] == ["dsh", "codex"]
    dsh = next(a for a in mac["agents"] if a["kind"] == "dsh")
    codex = next(a for a in mac["agents"] if a["kind"] == "codex")
    assert dsh["name"] == "DSH" and dsh["status"] == "busy"
    assert (dsh["max_concurrency"], dsh["active"], dsh["available"]) == (2, 1, 1)
    assert codex["name"] == "Codex" and codex["status"] == "ready"
    assert (codex["max_concurrency"], codex["active"], codex["available"]) == (2, 0, 1)
    assert [t["task_id"] for t in dsh["tasks"]] == ["task_dsh"]
    assert [t["task_id"] for t in codex["tasks"]] == ["task_codex_q"]
    assert set(dsh["tasks"][0]) == {"task_id", "title", "status", "started_at"}
    assert dsh["tasks"][0]["title"] == "跑测试" and dsh["tasks"][0]["status"] == "running"
    assert isinstance(dsh["tasks"][0]["started_at"], int) and dsh["tasks"][0]["started_at"] > 0
    assert mac["online"] is True
    assert mac["running_tasks_count"] == 1 and mac["queued_tasks_count"] == 1
    assert {t["task_id"] for t in mac["active_tasks"]} == {"task_dsh", "task_codex_q"}
    assert all(set(t) == {"task_id", "title", "status", "started_at"} for t in mac["active_tasks"])

    # linux1：离线设备上的 Agent 状态为 offline、可用 0；它的运行中 / 排队中任务照常归属到它
    assert linux["online"] is False
    linux_codex = linux["agents"][0]
    assert linux_codex["kind"] == "codex" and linux_codex["status"] == "offline" and linux_codex["available"] == 0
    assert linux_codex["active"] == 1
    assert {t["task_id"] for t in linux_codex["tasks"]} == {"task_linux_run", "task_linux_q"}
    assert linux["running_tasks_count"] == 1 and linux["queued_tasks_count"] == 1
    assert {t["task_id"] for t in linux["active_tasks"]} == {"task_linux_run", "task_linux_q"}

    # 未指定设备的排队任务单独列出，不混进任何设备
    assert [t["task_id"] for t in result["unassigned_tasks"]] == ["task_unassigned"]
    assert result["unassigned_tasks"][0]["status"] == "queued"
    assert all("task_unassigned" not in {t["task_id"] for t in d["active_tasks"]} for d in result["devices"])

    # host：自身状态 + 硬件 + 本机内置子任务 Agent
    host = result["host"]
    assert host["online"] is True and host["name"] and host["platform"] in ("macos", "windows", "linux")
    assert host["hardware"] == {"cpu_cores": 12, "chip": "Test Host"}
    assert any(a["id"] == "local:subagent" and a["kind"] == "subagent" for a in host["agents"])


async def test_host_view_includes_builtin_subagent_and_local_registered_agent_tasks(app, monkeypatch):
    monkeypatch.setattr(cap, "host_hardware", lambda root=None: {"cpu_cores": 8})
    rpc = _rpc(app, {"local-box": 100.0})
    with app.db.write() as c:
        c.execute(
            "INSERT INTO subagents(agent_id,parent_session_id,session_id,depth,title,task,status,model,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            ("sub_local", "other-session", "s_sub", 1, "整理笔记", "整理笔记", "running", "", 1000.0),
        )
    app.agent_workers.register_node("local-box", [CAP], max_concurrency=2, is_local=True)
    app.agent_workers.enqueue("aw_local", "other-session", "agent.computer.subtask", {"title": "本地整理"}, CAP, target_node_id="local-box")
    assert app.agent_workers.claim("local-box", task_id="aw_local") is not None

    host = (await rpc.call("devices.list", {}))["host"]
    builtin = next(a for a in host["agents"] if a["id"] == "local:subagent")
    assert builtin["kind"] == "subagent" and builtin["status"] == "busy"
    assert builtin["active"] == 1 and builtin["available"] >= 0
    assert builtin["tasks"] == [{"task_id": "sub_local", "title": "整理笔记", "status": "running", "started_at": 1_000_000}]

    local_agent = next(a for a in host["agents"] if a["kind"] == "dsh")
    assert local_agent["name"] == "DSH" and local_agent["max_concurrency"] == 2
    assert local_agent["active"] == 1 and local_agent["status"] == "busy"
    assert [t["task_id"] for t in local_agent["tasks"]] == ["aw_local"]
    assert {t["task_id"] for t in host["active_tasks"]} == {"sub_local", "aw_local"}


def test_device_agent_lease_expiry_marks_offline(app, monkeypatch):
    clock = _Clock(5_000.0)
    workers = AgentWorkers(app, lease_s=10.0, node_lease_s=30.0, clock=clock)
    monkeypatch.setattr(app, "agent_workers", workers)
    app.nodes.register("mac-1", "Mac", "macos", [])
    workers.register_node("mac-1", [CAP], max_concurrency=2)

    overview = cap.device_task_overview(app, device_ids=["mac-1"], online={"mac-1": True})
    agent = overview["devices"]["mac-1"]["agents"][0]
    assert agent["kind"] == "dsh" and agent["status"] == "ready" and agent["available"] == 2

    clock.t = 5_031.0  # 节点租约过期
    overview = cap.device_task_overview(app, device_ids=["mac-1"], online={"mac-1": True})
    agent = overview["devices"]["mac-1"]["agents"][0]
    assert agent["status"] == "offline" and agent["available"] == 0

    # 租约无效时即使在线也不派发（worker 注册过期后能力不可用）
    assert workers.select_unique_candidate([CAP], None, {"mac-1"}) is None
    assert agent_workers_module.EXECUTOR_CAPABILITIES == (CAP, CODEX)


async def test_devices_remove_drops_persisted_hardware(app, monkeypatch):
    from pam.entry import nodes_rpc

    monkeypatch.setattr(cap, "host_hardware", lambda root=None: None)
    rpc = _rpc(app)
    await _register(rpc, "mac1", hardware={"ram_total_gb": 16.0})
    assert nodes_rpc._load_device_hardware(app, "mac1") == {"ram_total_gb": 16.0}
    await rpc.call("devices.remove", {"node_id": "mac1"})
    assert nodes_rpc._load_device_hardware(app, "mac1") is None
