# W2-T5：CapabilityManifest 的只读运行态快照（设备 / Agent / 交办 / 负载 / 额度 / 编排开关）与提示注入。
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from pam.conf import edition
from pam.runtime import capabilities as cap

pytestmark = pytest.mark.real_edition


@pytest.fixture
def snapshot_app(app, monkeypatch):
    from pam.model import concurrency

    monkeypatch.setattr(concurrency, "model_capacity", lambda app=None: 3)
    app.nodes.register("mac-1", "MacBook", "macos", [{"name": "exec.run"}])
    app.nodes.attach("mac-1", lambda *_a, **_k: None)
    workers = app.agent_workers
    workers.register_node("mac-1", ["agent.computer.dsh", "agent.computer.dsh.project:p1"], max_concurrency=2)
    app.db.kv_set("project.worker_nodes:p1", '["mac-1"]')
    task = workers.enqueue("task_run_1", "main", "agent.computer.subtask",
                           {"project_id": "p1", "title": "整理日志", "instruction": "整理"}, "agent.computer.dsh", "mac-1")
    claimed = workers.claim("mac-1", task_id="task_run_1")
    assert claimed and claimed["status"] == "running"
    from pam.jobs import delegated as delegated_module

    monkeypatch.setattr(delegated_module, "items", lambda _app, sid: ([
        {"kind": "browser", "key": "bt_1", "title": "查资料", "state": "running", "started_at": 1,
         "progress": "第 2 步", "asking": {"ask_id": "a1", "kind": "ask", "question": "选哪个？", "options": ["甲"]},
         "device_id": "mac-1"},
    ] if sid == "main" else []))
    monkeypatch.setattr(app.llm, "gate", SimpleNamespace(status=lambda: {"backends": [{
        "backend": "platform", "resource_id": "res_main", "physical_max": 4, "capacity_set": 3, "capacity": 3,
        "in_flight": {"user": 1, "delegated": 1}, "queued": {"user": 0, "delegated": 2},
        "available": 1, "capacity_basis": "engine",
    }]}), raising=False)
    monkeypatch.setattr(app.model_sources, "quota_snapshot", lambda: [{
        "id": "platform", "kind": "model", "name": "平台模型", "state": "ok", "remaining_pct": 80.0,
        "resets_at": None, "max_concurrency": 3, "active": 2, "available": 1, "windows": [],
    }])
    yield app
    workers.cancel_for_project("p1")


def test_facts_gather_devices_agents_delegated_load_quota_and_orchestration(snapshot_app):
    app = snapshot_app
    edition.set_orchestration_unlimited(True)
    try:
        facts = cap.facts_from_app(app, audience="chat", session_id="main")
        assert facts.orchestration_unlimited is True
        device = next(d for d in facts.devices if d["id"] == "mac-1")
        assert device["name"] == "MacBook" and device["platform"] == "macos" and device["state"] == "online"
        assert {"agent.computer.dsh", "agent.computer.dsh.project:p1", "exec.run"} <= set(device["capabilities"])
        assert (device["max_concurrency"], device["active"], device["available"]) == (2, 1, 1)

        worker_agent = next(a for a in facts.agents if a["id"] == "task_run_1")
        assert worker_agent == {"id": "task_run_1", "kind": "agent.computer.subtask", "location": "thin_node",
                                "state": "running", "title": "整理日志", "device_id": "mac-1"}

        delegated = facts.delegated[0]
        assert delegated["id"] == "bt_1" and delegated["kind"] == "browser" and delegated["state"] == "running"
        assert delegated["progress"] == "第 2 步" and delegated["question"] == "选哪个？" and delegated["device_id"] == "mac-1"

        load = facts.load[0]
        assert load["resource_id"] == "res_main" and load["physical_max"] == 4 and load["max_concurrency"] == 3
        assert load["active"] == 2 and load["queued"] == 2 and load["available"] == 1 and load["capacity_basis"] == "engine"

        assert next(q for q in facts.quota if q.get("id") == "platform")["remaining_pct"] == 80.0
        assert any(q.get("subject_kind") == "device" and q.get("subject_id") == "mac-1" for q in facts.quota)
        assert any(q.get("subject_kind") == "agent" and q.get("subject_id") == "task_run_1" for q in facts.quota)
    finally:
        edition.set_orchestration_unlimited(False)


def test_supervisor_snapshot_schema_and_manifest_method(snapshot_app):
    app = snapshot_app
    snap = cap.supervisor_snapshot(app, session_id="main")
    assert snap["schema"] == "capability-manifest/v2"
    assert set(snap) == {"schema", "orchestration_unlimited", "devices", "agents", "delegated", "load", "quota"}
    assert snap["orchestration_unlimited"] is False
    assert snap["devices"] and snap["agents"] and snap["delegated"] and snap["load"] and snap["quota"]

    manifest = cap.for_app(app, audience="chat", session_id="main")
    via_method = manifest.supervisor_snapshot()
    assert via_method["schema"] == "capability-manifest/v2" and via_method["devices"] == snap["devices"]
    assert manifest.supervisor_snapshot(app, session_id="main")["agents"] == snap["agents"]
    built = cap.CapabilityManifest.build(cap.facts_from_app(app, audience="chat", session_id="main"))
    assert built.devices and built.load and built.quota

    rendered = cap.render_supervisor(app, "main")
    parsed = json.loads(rendered)
    assert parsed["schema"] == "capability-manifest/v2" and parsed["devices"] == snap["devices"]


def test_supervisor_snapshot_injected_only_into_main_and_side_chat(snapshot_app):
    app = snapshot_app
    main_system, main_turn = app.agent.prompt.build_prompt("main", "你好", None)
    assert "# 当前运行态快照" in main_turn and "capability-manifest/v2" in main_turn
    assert "# 当前运行态快照" not in main_system  # 运行态不破系统提示前缀
    side = app.session_store.new_session("side", title="旁聊")
    _sys, side_turn = app.agent.prompt.build_prompt(side, "你好", None, layout="side_chat")
    assert "# 当前运行态快照" in side_turn
    _sys2, sub_turn = app.agent.prompt.build_prompt("main", "你好", None, layout="subagent")
    assert "# 当前运行态快照" not in sub_turn


def test_supervisor_snapshot_never_leaks_other_sessions_subagents_or_worker_tasks(app):
    workers = app.agent_workers
    workers.enqueue("task_main", "main", "agent.computer.subtask", {"title": "主会话任务"}, "agent.computer.dsh", None)
    workers.enqueue("task_other", "other-session", "agent.computer.subtask", {"title": "别的会话任务"}, "agent.computer.dsh", None)
    with app.db.write() as c:
        c.execute(
            "INSERT INTO subagents(agent_id,parent_session_id,session_id,depth,title,task,status,model,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            ("sub_main", "main", "sub_s1", 1, "主会话子任务", "主", "running", "", 1.0),
        )
        c.execute(
            "INSERT INTO subagents(agent_id,parent_session_id,session_id,depth,title,task,status,model,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            ("sub_other", "other-session", "sub_s2", 1, "别的会话子任务", "别", "running", "", 1.0),
        )

    main = cap.supervisor_snapshot(app, session_id="main")
    assert {a["id"] for a in main["agents"]} == {"sub_main", "task_main"}
    assert all("别的会话" not in a["title"] and a["id"] not in ("sub_other", "task_other") for a in main["agents"])

    other = cap.supervisor_snapshot(app, session_id="other-session")
    assert {a["id"] for a in other["agents"]} == {"sub_other", "task_other"}
    assert all(a["id"] not in ("sub_main", "task_main") for a in other["agents"])


def test_load_snapshot_reports_unknown_physical_max_and_available_as_none(app, monkeypatch):
    from pam.model import concurrency

    monkeypatch.setattr(concurrency, "model_capacity", lambda app=None: 3)
    monkeypatch.setattr(app.llm, "gate", SimpleNamespace(status=lambda: {"backends": [{
        "backend": "platform", "resource_id": "res_unknown", "capacity_set": 3,
        "in_flight": {"user": 1, "delegated": 1}, "queued": {"user": 0, "delegated": 1},
        "capacity_basis": "engine",
    }]}), raising=False)
    load = cap.facts_from_app(app, audience="chat", session_id="main").load[0]
    assert load["physical_max"] is None  # 不拿 capacity_set 冒充物理上限
    assert load["available"] == 1  # 权威 available 由 concurrency.available(active=2, fg_reserve=0, M=3) 算出
    assert load["max_concurrency"] == 3 and load["active"] == 2 and load["queued"] == 1

    monkeypatch.setattr(app, "resource_leases", SimpleNamespace(
        configs={"res_lease": SimpleNamespace(capacity=6)}
    ), raising=False)
    monkeypatch.setattr(app.llm, "gate", SimpleNamespace(status=lambda: {"backends": [{
        "backend": "own", "resource_id": "res_lease", "capacity_set": 8,
        "in_flight": {"user": 0}, "queued": {}, "available": 4, "capacity_basis": "set",
    }]}), raising=False)
    leased = cap.facts_from_app(app, audience="chat", session_id="main").load[0]
    assert leased["physical_max"] == 6 and leased["fg_reserve"] == 1
    assert leased["available"] == 3  # res_lease 独立计算：min(上限 8, 物理 6, 门余量 4) - 前台预留 1


def test_offline_or_reconnecting_worker_has_zero_available():
    from types import SimpleNamespace
    from pam.runtime.capabilities import _gather_devices

    class _Nodes:
        def list(self):
            return [
                {"node_id": "n-on", "display_name": "On", "platform": "linux", "online": True, "commands": []},
                {"node_id": "n-rec", "display_name": "Rec", "platform": "linux", "online": False, "reconnecting": True, "commands": []},
                {"node_id": "n-off", "display_name": "Off", "platform": "linux", "online": False, "commands": []},
            ]

    class _Workers:
        def worker_snapshot(self):
            return [
                {"node_id": "n-on", "capabilities": ["agent.computer.dsh"], "max_concurrency": 3, "active": 1, "available": 2},
                {"node_id": "n-rec", "capabilities": ["agent.computer.dsh"], "max_concurrency": 2, "active": 0, "available": 2},
                {"node_id": "n-off", "capabilities": ["agent.computer.dsh"], "max_concurrency": 2, "active": 0, "available": 2},
            ]

    devs = {d["id"]: d for d in _gather_devices(SimpleNamespace(nodes=_Nodes(), agent_workers=_Workers()))}
    assert devs["n-on"]["state"] == "online" and devs["n-on"]["available"] == 2
    assert devs["n-rec"]["state"] == "reconnecting" and devs["n-rec"]["available"] == 0
    assert devs["n-off"]["state"] == "offline" and devs["n-off"]["available"] == 0
