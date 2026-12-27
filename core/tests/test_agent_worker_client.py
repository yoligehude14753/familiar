"""Agent Computer stdio RPC adapter contract tests.

Run: cd core && PYTHONPATH=src pytest -q tests/test_agent_worker_client.py
Needs: synthetic RPC replies only. Never starts DSH or reads user credentials.
"""
from __future__ import annotations

import pytest

from pam.tools.subagent.agent_worker_client import (
    ATTACHMENT_SCOPE_ERROR,
    PROJECT_SCOPE_ERROR,
    MacWorkerApi,
    _run,
    _project_root_matches,
    _validate_project_roots,
)
from pam.tools.subagent.agent_worker_runtime import ClaimedTask


class FakeBridge:
    def __init__(self, replies: list[dict]):
        self.replies = list(replies)
        self.calls: list[tuple[str, dict]] = []

    async def request(self, method: str, params: dict) -> dict:
        self.calls.append((method, dict(params)))
        if not self.replies:
            return {}
        return self.replies.pop(0)


def claim_row(*, payload: dict | None = None) -> dict:
    return {
        "task_id": "sub_synthetic",
        "attempt": 2,
        "fence": 7,
        "payload": payload or {
            "instruction": "只做合成验证",
            "agent_type": "researcher",
            "attachments": [],
            "context": {"session_id": "owner-session"},
        },
        "required_capability": "agent.computer.dsh",
        "lease_s": 60.0,
    }


@pytest.mark.asyncio
async def test_claim_translates_fenced_task_without_exporting_session_path():
    bridge = FakeBridge([{"task": claim_row()}])
    api = MacWorkerApi(bridge)

    claimed = await api.claim("mac-synthetic")

    assert isinstance(claimed, ClaimedTask)
    assert (claimed.task_id, claimed.attempt, claimed.fence) == ("sub_synthetic", 2, 7)
    assert claimed.task == {"instruction": "只做合成验证", "agent_type": "researcher"}
    assert claimed.context == {}
    assert "owner-session" not in str(claimed)
    assert bridge.calls == [("agent_worker.claim", {})]


@pytest.mark.asyncio
async def test_project_task_fails_closed_with_exact_local_mapping_reason():
    bridge = FakeBridge([
        {"task": claim_row(payload={
            "instruction": "synthetic project task",
            "agent_type": "general",
            "project_id": "prj_synthetic",
            "attachments": [],
            "context": {},
        })},
        {"task": {"task_id": "sub_synthetic", "status": "failed"}},
    ])
    api = MacWorkerApi(bridge)

    claimed = await api.claim("mac-synthetic")

    assert claimed is None
    assert bridge.calls[0] == ("agent_worker.claim", {})
    method, params = bridge.calls[1]
    assert method == "agent_worker.fail"
    assert params == {
        "task_id": "sub_synthetic",
        "attempt": 2,
        "fence": 7,
        "error": PROJECT_SCOPE_ERROR,
    }
    assert "prj_synthetic" not in params["error"]
    assert "/Users/" not in str(params)


def test_project_root_registration_is_local_and_requires_matching_project_metadata(tmp_path):
    root = tmp_path / "project"
    metadata = root / ".familiar" / "project.json"
    metadata.parent.mkdir(parents=True)
    metadata.write_text('{"project_id":"prj_synthetic","name":"Synthetic"}', encoding="utf-8")

    assert _validate_project_roots({"prj_synthetic": str(root)}) == {"prj_synthetic": str(root.resolve())}
    assert _project_root_matches(str(root), "prj_synthetic")
    assert _validate_project_roots({}) == {}

    metadata.write_text('{"project_id":"prj_other"}', encoding="utf-8")
    with pytest.raises(ValueError, match="does not match"):
        _validate_project_roots({"prj_synthetic": str(root)})


@pytest.mark.asyncio
async def test_mapped_project_task_uses_only_matching_local_root(tmp_path):
    root = tmp_path / "project"
    metadata = root / ".familiar" / "project.json"
    metadata.parent.mkdir(parents=True)
    metadata.write_text('{"project_id":"prj_synthetic","name":"Synthetic"}', encoding="utf-8")
    bridge = FakeBridge([{"task": claim_row(payload={
        "instruction": "synthetic project task",
        "agent_type": "general",
        "project_id": "prj_synthetic",
        "attachments": [],
        "context": {
            "dsh_session_id": "synthetic-dsh-session",
            "session_id": "familiar-session-must-not-pass",
            "parent_session_id": "familiar-parent-must-not-pass",
        },
    })}])
    api = MacWorkerApi(bridge, {"prj_synthetic": str(root)})

    claimed = await api.claim("mac-synthetic")

    assert isinstance(claimed, ClaimedTask)
    assert claimed.execution_workdir == str(root.resolve())
    assert claimed.context == {"dsh_session_id": "synthetic-dsh-session"}
    assert str(root) not in str(bridge.calls)


@pytest.mark.asyncio
async def test_claim_drops_familiar_session_ids_and_untrusted_context_fields():
    bridge = FakeBridge([{"task": claim_row(payload={
        "instruction": "synthetic task",
        "agent_type": "general",
        "attachments": [],
        "context": {
            "session_id": "familiar-session-must-not-pass",
            "parent_session_id": "familiar-parent-must-not-pass",
            "dsh_session_id": "synthetic-dsh-session",
            "owner_root": "/owner/private",
        },
    })}])
    claimed = await MacWorkerApi(bridge).claim("mac-synthetic")

    assert isinstance(claimed, ClaimedTask)
    assert claimed.context == {"dsh_session_id": "synthetic-dsh-session"}
    assert "familiar-session-must-not-pass" not in str(claimed)
    assert "/owner/private" not in str(claimed)


@pytest.mark.asyncio
async def test_unmapped_project_task_fails_without_echoing_project_id_or_root():
    bridge = FakeBridge([
        {"task": claim_row(payload={
            "instruction": "synthetic project task",
            "agent_type": "general",
            "project_id": "prj_private",
            "attachments": [],
            "context": {},
        })},
        {"task": {"task_id": "sub_synthetic", "status": "failed"}},
    ])
    api = MacWorkerApi(bridge, {"prj_other": "/worker/local/other"})

    assert await api.claim("mac-synthetic") is None
    assert "prj_private" not in str(bridge.calls[1])
    assert "/worker/local" not in str(bridge.calls[1])


@pytest.mark.asyncio
async def test_worker_registration_advertises_project_ids_without_sending_roots(monkeypatch, tmp_path):
    import pam.tools.subagent.agent_worker_client as client_module

    root = tmp_path / "project"
    metadata = root / ".familiar" / "project.json"
    metadata.parent.mkdir(parents=True)
    metadata.write_text('{"project_id":"prj_synthetic"}', encoding="utf-8")

    class LocalBridge:
        def __init__(self):
            import asyncio
            self.stop = asyncio.Event()
            self.calls = []

        async def request(self, method: str, params: dict) -> dict:
            self.calls.append((method, dict(params)))
            return {}

        def close(self):
            self.stop.set()

        async def read_replies(self):
            await self.stop.wait()

    class LocalRuntime:
        def __init__(self, api, config):
            self.api = api
            self.config = config

        async def run(self, stop):
            stop.set()

    bridge = LocalBridge()
    monkeypatch.setattr(client_module, "StdioRpcBridge", lambda: bridge)
    monkeypatch.setattr(client_module, "AgentWorkerRuntime", LocalRuntime)

    result = await _run({
        "worker_id": "mac-synthetic",
        "dsh_command": ["dsh"],
        "workspace": "/worker/workspace",
        "project_roots": {"prj_synthetic": str(root)},
        "max_concurrency": 4,
    })

    assert result == 0
    method, params = bridge.calls[0]
    assert method == "agent_worker.register"
    assert params["capabilities"] == ["agent.computer.dsh", "agent.computer.dsh.project:prj_synthetic"]
    assert str(root) not in str(bridge.calls)


@pytest.mark.asyncio
async def test_project_attachment_task_fails_without_passing_paths_to_core():
    bridge = FakeBridge([
        {"task": claim_row(payload={
            "instruction": "synthetic attachment task",
            "agent_type": "general",
            "attachments": [{"path": "/Users/owner/private.txt"}],
            "context": {},
        })},
        {"task": {"task_id": "sub_synthetic", "status": "failed"}},
    ])
    api = MacWorkerApi(bridge)

    assert await api.claim("mac-synthetic") is None
    method, params = bridge.calls[1]
    assert method == "agent_worker.fail"
    assert params["error"] == ATTACHMENT_SCOPE_ERROR
    assert "/Users/owner/private.txt" not in str(params)


@pytest.mark.asyncio
async def test_heartbeat_and_progress_use_attempt_and_fence():
    bridge = FakeBridge([
        {"cancel_requested": True, "stale": False, "status": "cancelled"},
        {"task": {"task_id": "sub_synthetic", "status": "running"}},
    ])
    api = MacWorkerApi(bridge)

    heartbeat = await api.heartbeat("sub_synthetic", 2, 7)
    await api.progress("sub_synthetic", 2, 7, {"phase": "started"})

    assert heartbeat.cancel_requested is True and heartbeat.stale is False
    assert bridge.calls == [
        ("agent_worker.heartbeat", {"task_id": "sub_synthetic", "attempt": 2, "fence": 7}),
        ("agent_worker.progress", {
            "task_id": "sub_synthetic", "attempt": 2, "fence": 7, "progress": {"phase": "started"},
        }),
    ]
