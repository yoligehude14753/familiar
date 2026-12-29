"""Host Core local CLI agent auto-discovery, deduplication, live process state, and concurrency derivation."""
from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from pam.base import design
from pam.conf import edition
from pam.entry.rpc import Rpc
from pam.model import concurrency
from pam.runtime import capabilities as cap

pytestmark = pytest.mark.real_edition

CAP_DSH = "agent.computer.dsh"
CAP_CODEX = "agent.computer.codex"
CAP_CLAUDE = "agent.computer.claude"


def _rpc(app, online: dict | None = None) -> Rpc:
    online_map = online if online is not None else {}

    async def close_node(_nid, except_conn=None):
        return None

    gw = SimpleNamespace(online_nodes=lambda: dict(online_map), close_node=close_node)
    return Rpc(app, background=lambda _c: None, gateway=gw)


def _mk_exec(path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(path, 0o755)
    return str(path)


def test_probe_host_cli_agents_discovers_path_known_dirs_and_env_overrides(tmp_path):
    fake_home = tmp_path / "home"
    path_bin = tmp_path / "path_bin"
    dsh_bin = _mk_exec(path_bin / "dsh")
    codex_bin = _mk_exec(fake_home / ".local" / "bin" / "codex")
    claude_bin = _mk_exec(fake_home / ".npm-global" / "bin" / "claude")

    # Even when PATH omits ~/.local/bin and ~/.npm-global/bin (systemd/launchd), all 3 are found.
    found = cap.probe_host_cli_agents(
        env={"PATH": str(path_bin)},
        home=str(fake_home),
    )
    by_kind = {item["kind"]: item for item in found}
    assert [item["kind"] for item in found] == ["dsh", "codex", "claude"]
    assert by_kind["dsh"] == {"base": CAP_DSH, "kind": "dsh", "name": "DSH", "executable": dsh_bin}
    assert by_kind["codex"] == {"base": CAP_CODEX, "kind": "codex", "name": "Codex", "executable": codex_bin}
    assert by_kind["claude"] == {"base": CAP_CLAUDE, "kind": "claude", "name": "Claude Code", "executable": claude_bin}
    assert all("agent.computer." not in item["name"] and "agent.computer." not in item["kind"] for item in found)

    # Non-executable files and directories with matching names are ignored.
    bad_dir = tmp_path / "bad_bin"
    (bad_dir / "dsh").mkdir(parents=True)
    non_exec = bad_dir / "codex"
    non_exec.write_text("not executable", encoding="utf-8")
    os.chmod(non_exec, 0o644)
    assert cap.probe_host_cli_agents(env={"PATH": ""}, home=str(tmp_path / "empty"), search_dirs=[str(bad_dir)]) == []

    # Explicit env override wins even when PATH and search_dirs are empty.
    custom_codex = _mk_exec(tmp_path / "custom" / "my-codex")
    overridden = cap.probe_host_cli_agents(
        env={"PATH": "", "PAM_CODEX_BIN": custom_codex},
        home=str(tmp_path / "empty"),
        search_dirs=[],
    )
    assert overridden == [{"base": CAP_CODEX, "kind": "codex", "name": "Codex", "executable": custom_codex}]


def test_host_cli_agents_caches_30s_and_returns_defensive_copies(monkeypatch):
    cap.clear_host_cli_agents_cache()
    clock = [200.0]
    calls = {"n": 0}

    def fake_probe():
        calls["n"] += 1
        return [{"base": CAP_CODEX, "kind": "codex", "name": "Codex", "executable": "/fake/codex"}]

    monkeypatch.setattr(cap.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(cap, "probe_host_cli_agents", fake_probe)
    try:
        first = cap.host_cli_agents()
        second = cap.host_cli_agents()
        assert first == second
        assert calls["n"] == 1
        first[0]["name"] = "mutated"
        assert cap.host_cli_agents()[0]["name"] == "Codex"
        clock[0] = 230.5
        assert cap.host_cli_agents()[0]["name"] == "Codex"
        assert calls["n"] == 2
    finally:
        cap.clear_host_cli_agents_cache()


async def test_host_cli_agents_merge_and_deduplicate_with_local_workers(app, monkeypatch):
    monkeypatch.setattr(cap, "host_hardware", lambda root=None: {"cpu_cores": 16})
    monkeypatch.setattr(
        cap,
        "host_cli_agents",
        lambda: [
            {"base": CAP_DSH, "kind": "dsh", "name": "DSH", "executable": "/usr/local/bin/dsh"},
            {"base": CAP_CODEX, "kind": "codex", "name": "Codex", "executable": "/home/ai/.local/bin/codex"},
            {"base": CAP_CLAUDE, "kind": "claude", "name": "Claude Code", "executable": "/home/ai/.local/bin/claude"},
        ],
    )
    for key in tuple(os.environ):
        if key.endswith("WORKER_MAX_CONCURRENCY"):
            monkeypatch.delenv(key)

    rpc = _rpc(app, {"local-box": 100.0})
    app.agent_workers.register_node("local-box", [CAP_DSH], max_concurrency=2, is_local=True)
    app.agent_workers.enqueue(
        "aw_local_dsh", "other-session", "agent.computer.subtask", {"title": "本地 DSH 任务"}, CAP_DSH, target_node_id="local-box"
    )
    assert app.agent_workers.claim("local-box", task_id="aw_local_dsh") is not None

    host = (await rpc.call("devices.list", {}))["host"]
    agents = host["agents"]
    kinds = [a["kind"] for a in agents]
    # Built-in subagent + registered DSH (not duplicated!) + discovered Codex + discovered Claude Code.
    assert kinds == ["subagent", "dsh", "codex", "claude"]
    assert kinds.count("dsh") == 1

    dsh = next(a for a in agents if a["kind"] == "dsh")
    assert dsh["id"] == "local-box:dsh" and dsh["name"] == "DSH"
    assert (dsh["max_concurrency"], dsh["active"], dsh["available"], dsh["status"]) == (2, 1, 1, "busy")
    assert [t["task_id"] for t in dsh["tasks"]] == ["aw_local_dsh"]

    codex = next(a for a in agents if a["kind"] == "codex")
    assert codex["id"] == "local:codex" and codex["name"] == "Codex"
    assert (codex["max_concurrency"], codex["active"], codex["available"], codex["status"]) == (None, 0, None, "ready")
    assert codex["derived_from"] is None and codex["tasks"] == []

    claude = next(a for a in agents if a["kind"] == "claude")
    assert claude["id"] == "local:claude" and claude["name"] == "Claude Code"
    assert (claude["max_concurrency"], claude["active"], claude["available"], claude["status"]) == (None, 0, None, "ready")
    assert claude["derived_from"] is None and claude["tasks"] == []

    # Zero internal capability strings leak into display names.
    assert all("agent.computer." not in str(a.get("name") or "") for a in agents)

    monkeypatch.setattr(app.procs, "running", lambda: [
        {"proc_id": "local_cmd", "command": "codex exec audit", "status": "running", "started_at": 2000},
    ])
    app.agent_workers.register_node("local-box", [CAP_DSH, CAP_CODEX], is_local=True)
    current = (await rpc.call("devices.list", {}))["host"]
    registered = [a for a in current["agents"] if a["kind"] == "codex"]
    assert len(registered) == 1 and registered[0]["id"] == "local-box:codex"
    assert registered[0]["active"] == 1 and registered[0]["status"] == "busy"
    assert [t["task_id"] for t in registered[0]["tasks"]] == ["local_cmd"]
    assert sorted(t["task_id"] for t in current["active_tasks"]) == ["aw_local_dsh", "local_cmd"]


def test_host_cli_agents_reflect_live_host_procs_and_ignore_non_agent_commands(app, monkeypatch):
    monkeypatch.setattr(cap, "host_hardware", lambda root=None: {"cpu_cores": 8})
    monkeypatch.setattr(
        cap,
        "host_cli_agents",
        lambda: [
            {"base": CAP_DSH, "kind": "dsh", "name": "DSH", "executable": "/usr/local/bin/dsh"},
            {"base": CAP_CODEX, "kind": "codex", "name": "Codex", "executable": "/home/ai/.local/bin/codex"},
            {"base": CAP_CLAUDE, "kind": "claude", "name": "Claude Code", "executable": "/home/ai/.local/bin/claude"},
        ],
    )
    monkeypatch.setenv("PAM_HOST_WORKER_MAX_CONCURRENCY", "4")
    monkeypatch.setattr(
        app.procs,
        "running",
        lambda: [
            {
                "proc_id": "proc_codex_1",
                "command": "/home/ai/.local/bin/codex exec 'audit repo'",
                "status": "running",
                "started_at": 2_000.0,
                "device_id": None,
            },
            {
                "proc_id": "proc_claude_1",
                "command": "FOO=1 bash -lc 'claude -p summarize'",
                "status": "running",
                "started_at": 2_100.0,
                "device_id": None,
            },
            {
                "proc_id": "proc_remote_dsh",
                "command": "dsh --profile headless",
                "status": "running",
                "started_at": 2_200.0,
                "device_id": "mac-remote",
            },
            {
                "proc_id": "proc_grep_noise",
                "command": "grep -rn codex core/",
                "status": "running",
                "started_at": 2_300.0,
                "device_id": None,
            },
        ],
    )

    host = cap.device_task_overview(app)["host"]
    by_kind = {a["kind"]: a for a in host["agents"]}

    assert by_kind["codex"]["status"] == "busy"
    assert by_kind["codex"]["derived_from"] == "env"
    assert (by_kind["codex"]["active"], by_kind["codex"]["max_concurrency"], by_kind["codex"]["available"]) == (1, 4, 3)
    assert by_kind["codex"]["tasks"] == [{
        "task_id": "proc_codex_1",
        "title": "/home/ai/.local/bin/codex exec 'audit repo'",
        "status": "running",
        "started_at": 2_000_000,
    }]

    assert by_kind["claude"]["status"] == "busy"
    assert (by_kind["claude"]["active"], by_kind["claude"]["max_concurrency"], by_kind["claude"]["available"]) == (1, 4, 3)
    assert [t["task_id"] for t in by_kind["claude"]["tasks"]] == ["proc_claude_1"]

    assert by_kind["dsh"]["status"] == "ready"
    assert (by_kind["dsh"]["active"], by_kind["dsh"]["max_concurrency"], by_kind["dsh"]["available"]) == (0, 4, 4)
    assert by_kind["dsh"]["tasks"] == []

    assert {t["task_id"] for t in host["active_tasks"]} == {"proc_codex_1", "proc_claude_1"}


def test_subagent_concurrency_derivation_matches_model_capacity_and_runs_toml(app, monkeypatch):
    monkeypatch.setattr(cap, "host_hardware", lambda root=None: {"cpu_cores": 8})
    monkeypatch.setattr(cap, "host_cli_agents", lambda: [])

    # M = 3 -> runs.subagents = M * 2 = 6, even when orchestration_unlimited is enabled (matches subagents._cap).
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 3)
    monkeypatch.setattr(edition, "orchestration_unlimited", lambda: True)
    overview = cap.device_task_overview(app)
    assert overview["orchestration_unlimited"] is True
    builtin = next(a for a in overview["host"]["agents"] if a["id"] == "local:subagent")
    assert (builtin["max_concurrency"], builtin["active"], builtin["available"]) == (6, 0, 6)
    assert builtin["derived_from"] == "model_concurrency"
    assert builtin["model_concurrency"] == 3

    # No own local model backend (M = None) -> policy default 12.
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: None)
    builtin_default = next(a for a in cap.device_task_overview(app)["host"]["agents"] if a["id"] == "local:subagent")
    assert builtin_default["max_concurrency"] == 12
    assert builtin_default["derived_from"] == "policy_default"
    assert builtin_default["model_concurrency"] is None

    # Explicit runs.toml override takes precedence and reports runs_override.
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 3)
    dd = design.design_dir()
    assert dd is not None
    (dd / "policies").mkdir(parents=True, exist_ok=True)
    runs_override = dd / "policies" / "runs.toml"
    old = runs_override.read_text(encoding="utf-8") if runs_override.exists() else None
    try:
        runs_override.write_text("[runs]\nsubagents = 10\n", encoding="utf-8")
        builtin_override = next(a for a in cap.device_task_overview(app)["host"]["agents"] if a["id"] == "local:subagent")
        assert builtin_override["max_concurrency"] == 10
        assert builtin_override["derived_from"] == "runs_override"
        assert builtin_override["model_concurrency"] == 3
    finally:
        if old is None:
            runs_override.unlink(missing_ok=True)
        else:
            runs_override.write_text(old, encoding="utf-8")


def test_host_cli_concurrency_only_uses_explicit_positive_values(monkeypatch):
    monkeypatch.setattr(cap, "_host_platform", lambda: "macos")
    monkeypatch.setattr(cap, "_probe_cpu_cores", lambda: pytest.fail("CLI 并发不应探测 CPU"))
    assert cap.host_cli_max_concurrency(env={}) is None
    assert cap.host_cli_max_concurrency(env={"PAM_WORKER_MAX_CONCURRENCY": "0"}) is None
    assert cap.host_cli_max_concurrency(env={"PAM_MAC_WORKER_MAX_CONCURRENCY": "bad",
                                              "PAM_WORKER_MAX_CONCURRENCY": "6"}) == 6
    assert cap.host_cli_max_concurrency(env={"PAM_MAC_WORKER_MAX_CONCURRENCY": "999",
                                              "PAM_WORKER_MAX_CONCURRENCY": "6"}) == 999
