# R11j：主机助手归并、权限页异步读取、提示词旧品牌清洗。
# 在 core 下运行 .venv/bin/python -m pytest -n 0 -q tests/test_v0642_r11j_workers_grants_prompt.py
# 使用项目的临时 App、SQLite 和工作区夹具。
from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from pam.base import design
from pam.entry import approvals_rpc
from pam.entry.rpc import Rpc
from pam.runtime import capabilities as cap
from pam.tasking import task_grants


DSH = "agent.computer.dsh"
CODEX = "agent.computer.codex"


@pytest.fixture
def host(app, monkeypatch):
    state = SimpleNamespace(now=1000.0, online={}, cli=[])
    monkeypatch.setattr(app.agent_workers, "clock", lambda: state.now)
    monkeypatch.setattr(cap, "host_hardware", lambda root: None)
    monkeypatch.setattr(cap, "host_cli_agents", lambda: state.cli)
    monkeypatch.setattr(cap, "_host_cli_proc_tasks", lambda app: {})
    state.rpc = Rpc(app, asyncio.create_task, gateway=SimpleNamespace(online_nodes=state.online.copy))
    return state


async def test_three_local_pairings_and_two_independent_remote_workers(app, host):
    host.cli = [{"base": base, "kind": kind, "name": name} for base, (kind, name) in cap.AGENT_LABELS.items()]
    for nid in ("mac-z", "mac-a", "mac-m", "LL", "SUNNY"):
        local = nid.startswith("mac-")
        if local:
            host.online.clear()
            host.now += 120
        host.online[nid] = host.now
        app.auth.upsert_device(nid, "macos", nid)
        conn = SimpleNamespace(who={"node_id": nid, "platform": "macos"}, via="local" if local else "lan")
        await host.rpc.call("agent_worker.register", {"capabilities": [DSH, CODEX], "lease_s": 60, "max_concurrency": 5}, conn)
    app.agent_workers.enqueue("working", "main", "subtask", {"title": "整理"}, DSH, "mac-m")
    assert app.agent_workers.claim("mac-m", task_id="working")
    result = await host.rpc.call("devices.list", {})
    assert [(a["id"], a["status"]) for a in result["host"]["agents"]] == [
        ("local:subagent", "ready"), ("mac-m:dsh", "busy"), ("mac-m:codex", "ready"), ("local:claude", "ready"),
    ]
    dsh = result["host"]["agents"][1]
    assert (dsh["active"], dsh["available"], dsh["tasks"][0]["task_id"]) == (1, 4, "working")
    devices = {d["node_id"]: d for d in result["devices"]}
    for nid in ("LL", "SUNNY"):
        assert [(a["id"], a["status"]) for a in devices[nid]["agents"]] == [
            (f"{nid}:dsh", "ready"), (f"{nid}:codex", "ready"),
        ]


async def test_last_offline_local_worker_is_visible_until_device_removal(app, host):
    app.auth.upsert_device("old", "macos", "Mac")
    app.agent_workers.register_node("old", [DSH], is_local=True, lease_s=10)
    host.now += 11
    result = await host.rpc.call("devices.list", {})
    _, agent = result["host"]["agents"]
    assert (agent["id"], agent["status"], agent["available"]) == ("old:dsh", "offline", 0)
    app.auth.remove_device("old")
    result = await host.rpc.call("devices.list", {})
    assert [a["kind"] for a in result["host"]["agents"]] == ["subagent"]


async def test_removed_local_identity_cannot_win_an_unexpired_lease_tie(app, host):
    app.auth.upsert_device("mac-z", "macos", "Mac")
    app.agent_workers.register_node("mac-z", [DSH, CODEX], is_local=True)
    app.auth.remove_device("mac-z")
    app.auth.upsert_device("mac-a", "macos", "Mac")
    app.agent_workers.register_node("mac-a", [DSH], is_local=True)
    host.online["mac-a"] = host.now
    result = await host.rpc.call("devices.list", {})
    assert [a["id"] for a in result["host"]["agents"]] == ["local:subagent", "mac-a:dsh"]


def test_local_preference_is_per_kind_and_accounts_for_connection_and_renewal(app, host):
    workers = app.agent_workers
    workers.register_node("a", [DSH, CODEX], is_local=True, lease_s=60)
    host.now += 1
    workers.register_node("b", [DSH], is_local=True, lease_s=60)
    host.now += 1
    workers.register_node("z", [DSH, CODEX], is_local=True, lease_s=60)
    online = {"a": True, "b": True, "z": False}

    def selected():
        overview = cap.device_task_overview(app, device_ids=iter(online), online=online)
        assert set(overview["devices"]) == set(online)
        return sorted(a["id"] for a in overview["host"]["agents"])

    assert selected() == ["a:codex", "b:dsh", "local:subagent"]
    host.now += 1
    workers.renew_node("a", lease_s=60)
    assert selected() == ["a:codex", "a:dsh", "local:subagent"]
    host.now += 61
    assert selected() == ["a:codex", "a:dsh", "local:subagent"]
    host.cli = [{"base": DSH, "kind": "dsh", "name": "DSH"}]
    assert selected() == ["a:codex", "local:dsh", "local:subagent"]


async def test_concurrent_grants_slow_sql_keeps_loop_responsive(app, monkeypatch):
    app.tasks.create("每日核对", "核对", "daily@09:00", job_id="job_r11j")
    with app.db.write() as db:
        db.executemany(
            "INSERT INTO grants(grant_id,tool,effect,scope_kind,scope_value,lifetime,created_at,expires_at,scope_type,scope_id) "
            "VALUES(?,?,'allow',?,'delete',?,?,?,'schedule','job_r11j')",
            [("older", "message.use", "tool", "durable", 1, None),
             ("newer", "exec.danger", "danger_class", "session", 2, None),
             ("hidden", "message.use", "tool", "session", 3, None),
             ("expired", "message.use", "tool", "durable", 4, 5)],
        )
    rpc = Rpc(app, asyncio.create_task)
    fetch = app.db._fetch
    reads = []

    def slow_fetch(c, sql, args, one):
        if "FROM grants" in sql or "FROM tasks WHERE job_id" in sql:
            reads.append((one, threading.get_ident()))
            if not one:
                time.sleep(0.606)
        return fetch(c, sql, args, one)

    monkeypatch.setattr(app.db, "_fetch", slow_fetch)
    loop = asyncio.get_running_loop()
    ticks = [loop.time()]
    replies = asyncio.gather(*(rpc.call("grants.list", {}) for _ in range(3)))
    while not replies.done():
        await asyncio.sleep(0.002)
        ticks.append(loop.time())
    for reply in await replies:
        assert [(g["grant_id"], g["scope_title"]) for g in reply["grants"]] == [("newer", "每日核对"), ("older", "每日核对")]
    gap_ms = 1000 * max(b - a for a, b in zip(ticks, ticks[1:]))
    print(f"grants.list x3: {len(ticks) - 1} ticks, max gap {gap_ms:.2f} ms")
    assert gap_ms < 20
    assert sum(not one for one, _ in reads) == 3 and sum(one for one, _ in reads) == 6
    assert all(tid != threading.get_ident() for _, tid in reads)


async def test_permission_page_related_reads_leave_event_loop(app, monkeypatch):
    rpc = Rpc(app, asyncio.create_task)
    monkeypatch.setattr(task_grants, "live_turns", lambda app: {"turn": {"kind": "chat"}})
    fetch, mode_view = app.db._fetch, approvals_rpc._mode_view
    reads = []

    def probe(c, sql, args, one):
        if any(f"FROM {table}" in sql for table in ("approvals", "grants", "devices")):
            reads.append(threading.get_ident())
        return fetch(c, sql, args, one)

    def policy_view(app):
        reads.append(threading.get_ident())
        return mode_view(app)

    monkeypatch.setattr(app.db, "_fetch", probe)
    monkeypatch.setattr(approvals_rpc, "_mode_view", policy_view)
    for method, params in (("approvals.list", {}), ("approvals.list", {"session_id": "main"}),
                           ("grants.task.list", {}), ("permissions.index", {}), ("permissions.list", {}),
                           ("permissions.execution_mode.get", {})):
        reads.clear()
        await rpc.call(method, params)
        assert reads and threading.get_ident() not in reads, method


@pytest.mark.parametrize("mode", ["portrait", "full"])
def test_runtime_files_clean_only_brand_prose_and_keep_source_bytes(app, monkeypatch, mode):
    import json
    from pathlib import Path
    b = json.loads((Path(__file__).resolve().parents[1] / "src/pam/data/pre_rename_identity.json").read_text(encoding="utf-8"))["product_names"][0]
    bl = b.lower()
    monkeypatch.setitem(design.policy("memory").data["inject"], "memory_mode", mode)
    ids = f"{bl}-worker ~/{bl} /opt/{b}/bin {bl}://open `{bl}`"
    files = {"USER.md": f"我常用 {b}。{ids}\n", "MEMORY.md": f"## 近况\n- 用{b}整理笔记。{ids}\n"}
    for name, raw in files.items():
        app.ws.write(name, raw)
    prompt = app.agent.prompt.runtime_files()
    assert "我常用 Familiar。" in prompt
    assert "用Familiar整理笔记。" in prompt
    assert prompt.count(ids) == 2
    if mode == "portrait":
        assert "用Familiar整理笔记。" in app.agent.prompt.memory_digest()
    for name, raw in files.items():
        assert app.ws.path(name).read_bytes() == raw.encode()
