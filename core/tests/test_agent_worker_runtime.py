# 合成数据单测：只测异步 durable-task worker runner 的契约，不连接真实 Core / 外机、不启动真实 dsh。
# 运行：cd core && PYTHONDONTWRITEBYTECODE=1 HOME=<证据目录> PYTHONPATH=$PWD/src:$PWD/../diary/src <python> -m pytest -n0 -p no:cacheprovider -q tests/test_agent_worker_runtime.py
from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from types import SimpleNamespace
from typing import Any

import pytest

from pam.tools.subagent import agent_worker_runtime
from pam.tools.subagent.agent_worker_runtime import (
    AgentWorkerRuntime,
    ClaimedTask,
    HeartbeatReply,
    RunnerConfig,
    StaleAttemptError,
    TaskTerminal,
)

TASK_BODY_MARKER = "UNIQUE_SYNTHETIC_TASK_BODY_064"
PERSIST_SESSION = "session-synthetic-persist"


def _make_task(
    task_id: str = "task-1",
    *,
    attempt: int = 1,
    fence: int = 1,
    lease_seconds: float = 5.0,
    instruction: str = TASK_BODY_MARKER,
    context: dict[str, Any] | None = None,
    capability: dict[str, Any] | None = None,
) -> ClaimedTask:
    return ClaimedTask(
        task_id=task_id,
        attempt=attempt,
        fence=fence,
        task={"kind": "synthetic", "instruction": instruction},
        capability=capability if capability is not None else {"tools": ["file.read"]},
        context=context if context is not None else {},
        lease_seconds=lease_seconds,
    )


def _success_lines(session_id: str = "session-synthetic", text: str = "final answer synthetic") -> list[str]:
    return [
        json.dumps({"type": "session", "sessionId": session_id, "cwd": "/synthetic/workdir"}) + "\n",
        json.dumps({"type": "status", "phase": "turn_end", "turn": 1, "reason": {"kind": "completed"}}) + "\n",
        json.dumps({
            "type": "final",
            "sessionId": session_id,
            "reason": {"kind": "completed"},
            "text": text,
        }) + "\n",
    ]


def _final_lines(reason_kind: str, text: str = "") -> list[str]:
    return [
        json.dumps({"type": "session", "sessionId": "session-synthetic"}) + "\n",
        json.dumps({
            "type": "final",
            "sessionId": "session-synthetic",
            "reason": {"kind": reason_kind},
            "text": text,
        }) + "\n",
    ]


async def _wait_until(predicate, *, timeout: float = 2.0, what: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError(f"timed out waiting for {what}")
        await asyncio.sleep(0.005)


class _FakeStream:
    def __init__(self, chunks: list[str] | list[bytes] | tuple[str, ...] = ()) -> None:
        self._chunks = [c.encode("utf-8") if isinstance(c, str) else bytes(c) for c in chunks]

    async def readline(self) -> bytes:
        await asyncio.sleep(0)
        if not self._chunks:
            return b""
        return self._chunks.pop(0)

    async def read(self, n: int = -1) -> bytes:
        await asyncio.sleep(0)
        if not self._chunks:
            return b""
        if n is None or n < 0:
            data = b"".join(self._chunks)
            self._chunks.clear()
            return data
        data = self._chunks.pop(0)
        while self._chunks and len(data) < n:
            data += self._chunks.pop(0)
        if len(data) > n:
            self._chunks.insert(0, data[n:])
            data = data[:n]
        return data


class _FakeStdin:
    def __init__(self) -> None:
        self.data = bytearray()
        self.closed = False

    def write(self, data: bytes) -> None:
        self.data.extend(data)

    async def drain(self) -> None:
        await asyncio.sleep(0)

    def close(self) -> None:
        self.closed = True

    async def wait_closed(self) -> None:
        await asyncio.sleep(0)


class FakeProcess:
    def __init__(
        self,
        argv: tuple[str, ...],
        kwargs: dict[str, Any],
        *,
        pid: int,
        stdout_lines: list[str] | tuple[str, ...] = (),
        stderr_lines: list[str] | tuple[str, ...] = (),
        rc: int = 0,
        hold: bool = False,
        ignore_terminate: bool = False,
        on_finish=None,
    ) -> None:
        self.argv = tuple(argv)
        self.kwargs = dict(kwargs)
        self.pid = pid
        self.stdin = _FakeStdin()
        self.stdout = _FakeStream(stdout_lines)
        self.stderr = _FakeStream(stderr_lines)
        self.returncode: int | None = None
        self.terminate_called = False
        self.kill_called = False
        self._ignore_terminate = ignore_terminate
        self._scripted_rc = rc
        self._done = asyncio.Event()
        self._on_finish = on_finish
        if not hold:
            self._finish(rc)

    def _finish(self, rc: int) -> None:
        if self.returncode is not None:
            return
        self.returncode = rc
        self._done.set()
        if self._on_finish is not None:
            self._on_finish(self)

    def finish(self, rc: int | None = None) -> None:
        self._finish(self._scripted_rc if rc is None else rc)

    async def wait(self) -> int:
        await self._done.wait()
        assert self.returncode is not None
        return self.returncode

    def terminate(self) -> None:
        self.terminate_called = True
        if not self._ignore_terminate:
            self._finish(-15)

    def kill(self) -> None:
        self.kill_called = True
        self._finish(-9)


class FakeSpawn:
    def __init__(
        self,
        *,
        stdout_lines: list[str] | tuple[str, ...] = (),
        stderr_lines: list[str] | tuple[str, ...] = (),
        rc: int = 0,
        hold: bool = False,
        ignore_terminate: bool = False,
        specs=None,
    ) -> None:
        self.stdout_lines = list(stdout_lines)
        self.stderr_lines = list(stderr_lines)
        self.rc = rc
        self.hold = hold
        self.ignore_terminate = ignore_terminate
        self.specs = specs
        self.processes: list[FakeProcess] = []
        self.active = 0
        self.max_active = 0
        self._next_pid = 41000

    def _finished(self, _proc: FakeProcess) -> None:
        self.active -= 1

    async def __call__(self, *argv: str, **kwargs: Any) -> FakeProcess:
        await asyncio.sleep(0)
        index = len(self.processes)
        spec: dict[str, Any] = {}
        if callable(self.specs):
            spec = dict(self.specs(index, argv) or {})
        elif isinstance(self.specs, (list, tuple)) and index < len(self.specs):
            spec = dict(self.specs[index] or {})
        stdout_lines = spec.pop("stdout_lines", self.stdout_lines)
        stderr_lines = spec.pop("stderr_lines", self.stderr_lines)
        rc = spec.pop("rc", self.rc)
        hold = spec.pop("hold", self.hold)
        ignore_terminate = spec.pop("ignore_terminate", self.ignore_terminate)
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        self._next_pid += 1
        proc = FakeProcess(
            tuple(argv),
            kwargs,
            pid=self._next_pid,
            stdout_lines=stdout_lines,
            stderr_lines=stderr_lines,
            rc=rc,
            hold=hold,
            ignore_terminate=ignore_terminate,
            on_finish=self._finished,
        )
        self.processes.append(proc)
        return proc


class FakeAPI:
    def __init__(self, tasks: list[Any] | tuple[Any, ...] = ()) -> None:
        self._queue = deque(tasks)
        self.claims: list[tuple[str, Any, Any]] = []
        self.heartbeats: list[tuple[str, int, int]] = []
        self.progresses: list[tuple[str, int, int, dict[str, Any]]] = []
        self.completes: list[tuple[str, int, int, dict[str, Any]]] = []
        self.fails: list[tuple[str, int, int, dict[str, Any]]] = []
        self.cancels: list[tuple[str, int, int, str]] = []
        self.current_attempts: dict[str, int] = {}
        self.current_fences: dict[str, int] = {}
        self.server_status: dict[str, str] = {}
        self.heartbeat_reply = HeartbeatReply(lease_seconds=0.5)
        self.heartbeat_error: Exception | None = None
        self.heartbeat_hook = None
        self.progress_error: Exception | None = None
        self.complete_reply = TaskTerminal("completed")
        self.fail_reply = TaskTerminal("failed")
        self.cancel_reply = TaskTerminal("cancelled")
        self.claim_error: Exception | None = None

    async def claim(self, worker_id: str):
        await asyncio.sleep(0)
        if self.claim_error is not None:
            raise self.claim_error
        if not self._queue:
            return None
        task = self._queue.popleft()
        task_id = getattr(task, "task_id", None)
        attempt = getattr(task, "attempt", None)
        self.claims.append((worker_id, task_id, attempt))
        if isinstance(task, ClaimedTask):
            self.current_attempts[task.task_id] = max(self.current_attempts.get(task.task_id, 0), task.attempt)
            self.current_fences[task.task_id] = max(self.current_fences.get(task.task_id, 0), task.fence)
            self.server_status.setdefault(task.task_id, "running")
        return task

    def _fence(self, task_id: str, attempt: int, fence: int, op: str) -> None:
        current = self.current_attempts.get(task_id, attempt)
        current_fence = self.current_fences.get(task_id, fence)
        if attempt != current or fence != current_fence:
            raise StaleAttemptError(f"{op} rejected by fencing", status=self.server_status.get(task_id, "stale"))

    def supersede(self, task_id: str, new_attempt: int = 2, new_fence: int = 2, status: str = "superseded") -> None:
        self.current_attempts[task_id] = new_attempt
        self.current_fences[task_id] = new_fence
        self.server_status[task_id] = status

    async def heartbeat(self, task_id: str, attempt: int, fence: int) -> HeartbeatReply:
        await asyncio.sleep(0)
        self.heartbeats.append((task_id, attempt, fence))
        if self.heartbeat_hook is not None:
            reply = self.heartbeat_hook(task_id, attempt, fence, len(self.heartbeats))
            if asyncio.iscoroutine(reply):
                reply = await reply
            if isinstance(reply, Exception):
                raise reply
            if reply is not None:
                return reply
        if self.heartbeat_error is not None:
            raise self.heartbeat_error
        self._fence(task_id, attempt, fence, "heartbeat")
        return self.heartbeat_reply

    async def progress(self, task_id: str, attempt: int, fence: int, progress: dict[str, Any]) -> None:
        await asyncio.sleep(0)
        self.progresses.append((task_id, attempt, fence, dict(progress)))
        if self.progress_error is not None:
            raise self.progress_error
        self._fence(task_id, attempt, fence, "progress")

    async def complete(self, task_id: str, attempt: int, fence: int, result: dict[str, Any]) -> TaskTerminal:
        await asyncio.sleep(0)
        self.completes.append((task_id, attempt, fence, dict(result)))
        self._fence(task_id, attempt, fence, "complete")
        self.server_status[task_id] = self.complete_reply.status
        return self.complete_reply

    async def fail(self, task_id: str, attempt: int, fence: int, error: dict[str, Any]) -> TaskTerminal:
        await asyncio.sleep(0)
        self.fails.append((task_id, attempt, fence, dict(error)))
        self._fence(task_id, attempt, fence, "fail")
        self.server_status[task_id] = self.fail_reply.status
        return self.fail_reply

    async def cancel(self, task_id: str, attempt: int, fence: int, reason: str) -> TaskTerminal:
        await asyncio.sleep(0)
        self.cancels.append((task_id, attempt, fence, reason))
        self._fence(task_id, attempt, fence, "cancel")
        self.server_status[task_id] = self.cancel_reply.status
        return self.cancel_reply


def _config(**overrides: Any) -> RunnerConfig:
    base = dict(
        worker_id="worker-1",
        max_concurrency=1,
        heartbeat_interval=0.01,
        terminate_grace=0.05,
        poll_interval=0.005,
        workdir="/synthetic/workdir",
    )
    base.update(overrides)
    return RunnerConfig(**base)


@pytest.mark.asyncio
async def test_default_spawn_uses_guarded_subprocess_start(monkeypatch):
    handle = SimpleNamespace(pid=123, returncode=None)
    seen: list[tuple[list[str], dict[str, Any]]] = []

    async def guarded_start(argv: list[str], **kwargs: Any):
        seen.append((argv, kwargs))
        return handle

    monkeypatch.setattr(agent_worker_runtime.subproc, "start", guarded_start)
    result = await agent_worker_runtime._default_spawn(
        "dsh", "--profile", "headless", cwd="/worker/project",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, limit=4096,
    )

    assert result is handle
    assert seen == [(
        ["dsh", "--profile", "headless"],
        {
            "cwd": "/worker/project",
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "limit": 4096,
        },
    )]


# ---------- claim / fencing / structured input validation ----------


def test_claimed_task_requires_task_id_fencing_attempt_and_structured_input():
    base = dict(fence=1, task={"instruction": "synthetic"}, capability={}, context={}, lease_seconds=5.0)
    with pytest.raises(ValueError):
        ClaimedTask(task_id="", attempt=1, **base)
    with pytest.raises(ValueError):
        ClaimedTask(task_id="   ", attempt=1, **base)
    with pytest.raises(ValueError):
        ClaimedTask(task_id="task-1", attempt=0, **base)
    with pytest.raises(ValueError):
        ClaimedTask(task_id="task-1", attempt=-1, **base)
    with pytest.raises(ValueError):
        ClaimedTask(task_id="task-1", attempt=True, **base)
    with pytest.raises(ValueError):
        ClaimedTask(task_id="task-1", attempt=1, fence=0, **{k: v for k, v in base.items() if k != "fence"})
    with pytest.raises(ValueError):
        ClaimedTask(task_id="task-1", attempt=1, fence=True, **{k: v for k, v in base.items() if k != "fence"})
    with pytest.raises(ValueError):
        ClaimedTask(task_id="task-1", attempt=1, fence=1, task="not-structured", capability={}, context={}, lease_seconds=5.0)
    with pytest.raises(ValueError):
        ClaimedTask(task_id="task-1", attempt=1, fence=1, task={"x": object()}, capability={}, context={}, lease_seconds=5.0)
    with pytest.raises(ValueError):
        ClaimedTask(task_id="task-1", attempt=1, fence=1, task={}, capability={}, context={}, lease_seconds=0)
    with pytest.raises(ValueError):
        ClaimedTask(task_id="task-1", attempt=1, fence=1, task={}, capability={}, context={"dsh_session_id": ""}, lease_seconds=1)
    with pytest.raises(ValueError):
        ClaimedTask(task_id="task-1", attempt=1, fence=1, task={}, capability={}, context={"dsh_session_id": 7}, lease_seconds=1)
    with pytest.raises(ValueError):
        ClaimedTask(task_id="task-1", attempt=1, fence=1, task={}, capability={}, context={"dsh_session_id": "bad\x00id"}, lease_seconds=1)


async def test_runner_refuses_unclaimed_or_malformed_task_without_spawning():
    api = FakeAPI()
    spawn = FakeSpawn()
    runtime = AgentWorkerRuntime(api, _config(), spawn=spawn)
    malformed = SimpleNamespace(task_id="task-1", attempt=0, fence=0, task={}, capability={}, context={}, lease_seconds=1)
    with pytest.raises(TypeError):
        await runtime.process(malformed)  # type: ignore[arg-type]

    class InvalidClaimAPI(FakeAPI):
        async def claim(self, worker_id: str):
            await asyncio.sleep(0)
            self.claims.append((worker_id, None, None))
            return SimpleNamespace(task_id="", attempt=0, task={}, capability={}, context={}, lease_seconds=1)

    api2 = InvalidClaimAPI()
    runtime2 = AgentWorkerRuntime(api2, _config(), spawn=spawn)
    stop = asyncio.Event()
    loop_task = asyncio.create_task(runtime2.run(stop))
    await _wait_until(lambda: len(api2.claims) >= 1, what="invalid claim attempt")
    stop.set()
    await asyncio.wait_for(loop_task, timeout=1.0)
    assert spawn.processes == []
    assert api.completes == [] and api.fails == [] and api.cancels == []
    assert api2.completes == [] and api2.fails == [] and api2.cancels == []


def test_restricted_headless_config_rejects_unrestricted_modes():
    with pytest.raises(ValueError):
        _config(permission_mode="danger-full-access")
    with pytest.raises(ValueError):
        _config(approval_policy="ask")
    with pytest.raises(ValueError):
        _config(max_concurrency=0)
    with pytest.raises(ValueError):
        _config(worker_id="")
    with pytest.raises(ValueError):
        _config(dsh_command=())


# ---------- daemon / concurrency / success path ----------


async def test_daemon_without_explicit_limit_claims_past_64():
    tasks = [_make_task(f"task-{i}", lease_seconds=5.0) for i in range(65)]
    api = FakeAPI(tasks)
    spawn = FakeSpawn(stdout_lines=_success_lines(), hold=True)
    runner = AgentWorkerRuntime(api, RunnerConfig(worker_id="worker-1"), spawn=spawn)
    stop = asyncio.Event()
    loop_task = asyncio.create_task(runner.run(stop))
    try:
        await _wait_until(lambda: spawn.max_active == 65, what="all unbounded tasks active")
        assert len(api.claims) == 65
        for proc in spawn.processes:
            proc.finish(0)
        await _wait_until(lambda: len(api.completes) == 65, what="all unbounded tasks complete")
    finally:
        stop.set()
        await loop_task
    assert not api.fails and not api.cancels


async def test_daemon_enforces_exact_bounded_concurrency():
    tasks = [_make_task(f"task-{i}", lease_seconds=5.0) for i in range(5)]
    api = FakeAPI(tasks)
    spawn = FakeSpawn(stdout_lines=_success_lines(), hold=True)
    runtime = AgentWorkerRuntime(api, _config(max_concurrency=2, heartbeat_interval=0.05), spawn=spawn)
    stop = asyncio.Event()
    loop_task = asyncio.create_task(runtime.run(stop))
    try:
        await _wait_until(lambda: len(spawn.processes) == 2, what="two active workers")
        await asyncio.sleep(0.03)
        assert len(spawn.processes) == 2
        assert spawn.max_active == 2
        assert len(api.claims) == 2
        spawn.processes[0].finish(0)
        await _wait_until(lambda: len(spawn.processes) == 3, what="third task after slot freed")
        assert spawn.max_active == 2
        deadline = time.monotonic() + 2.0
        while len(api.completes) < 5:
            assert time.monotonic() < deadline, "daemon did not finish all synthetic tasks"
            alive = [p for p in spawn.processes if p.returncode is None]
            if alive:
                alive[0].finish(0)
            await asyncio.sleep(0.005)
        await _wait_until(lambda: len(api.completes) == 5, what="all completions")
    finally:
        stop.set()
        await asyncio.wait_for(loop_task, timeout=1.0)
    assert spawn.max_active == 2
    assert len(spawn.processes) == 5
    assert sorted(item[0] for item in api.completes) == [f"task-{i}" for i in range(5)]
    assert all(attempt == 1 and fence == 1 for _, attempt, fence, _ in api.completes)
    assert api.fails == [] and api.cancels == []


async def test_success_builds_restricted_headless_command_structured_stdin_and_safe_logs(caplog):
    task = _make_task(
        instruction=TASK_BODY_MARKER,
        context={"dsh_session_id": PERSIST_SESSION},
        capability={"tools": ["file.read"], "read_only": True},
    )
    api = FakeAPI([task])
    spawn = FakeSpawn(stdout_lines=_success_lines(session_id=PERSIST_SESSION))
    runtime = AgentWorkerRuntime(api, _config(), spawn=spawn)
    stop = asyncio.Event()
    loop_task = asyncio.create_task(runtime.run(stop))
    with caplog.at_level(logging.DEBUG):
        await _wait_until(lambda: len(api.completes) == 1, what="successful completion")
        stop.set()
        await asyncio.wait_for(loop_task, timeout=1.0)
    assert len(spawn.processes) == 1
    proc = spawn.processes[0]
    argv = list(proc.argv)
    assert argv[:3] == ["dsh", "--profile", "headless"]
    assert "--json" in argv
    assert argv[argv.index("--permission-mode") + 1] == "workspace-write"
    assert argv[argv.index("--approval-policy") + 1] == "never"
    assert argv[argv.index("--session-id") + 1] == PERSIST_SESSION
    assert argv[-1] == "-"
    assert "--add-dir" not in argv
    assert TASK_BODY_MARKER not in " ".join(argv)
    assert proc.kwargs["cwd"] == "/synthetic/workdir"
    assert proc.stdin.closed is True
    payload = json.loads(proc.stdin.data.decode("utf-8"))
    assert set(payload) == {"task", "capability", "context"}
    assert payload["task"] == dict(task.task)
    assert payload["capability"] == dict(task.capability)
    assert payload["context"] == dict(task.context)
    assert api.claims == [("worker-1", "task-1", 1)]
    assert len(api.completes) == 1
    task_id, attempt, fence, result = api.completes[0]
    assert (task_id, attempt) == ("task-1", 1)
    assert fence == 1
    assert result["text"] == "final answer synthetic"
    assert result["session_id"] == PERSIST_SESSION
    assert api.fails == [] and api.cancels == []
    assert api.progresses and all(p[1] == 1 and p[2] == 1 for p in api.progresses)
    assert all(set(p[3]) <= {"phase", "pid"} for p in api.progresses)
    dumped_progress = json.dumps(api.progresses, ensure_ascii=False, default=str)
    assert TASK_BODY_MARKER not in caplog.text
    assert TASK_BODY_MARKER not in dumped_progress


def test_project_workdir_is_the_only_additional_writable_directory():
    task = _make_task(instruction="synthetic project task")
    task = ClaimedTask(
        task_id=task.task_id,
        attempt=task.attempt,
        fence=task.fence,
        task=task.task,
        capability=task.capability,
        context=task.context,
        lease_seconds=task.lease_seconds,
        execution_workdir="/worker/local/project",
    )
    runtime = AgentWorkerRuntime(FakeAPI([task]), _config(workdir="/worker/private/workspace"))

    argv = runtime._build_argv(task)

    assert argv[argv.index("--add-dir") + 1] == "/worker/local/project"
    assert argv[-1] == "-"


@pytest.mark.asyncio
async def test_project_workdir_is_used_as_child_cwd():
    task = ClaimedTask(
        task_id="task-project",
        attempt=1,
        fence=1,
        task={"instruction": "synthetic"},
        capability={},
        context={},
        lease_seconds=60,
        execution_workdir="/worker/local/project",
    )
    api = FakeAPI([task])
    spawn = FakeSpawn(stdout_lines=_success_lines())
    runtime = AgentWorkerRuntime(api, _config(workdir="/worker/private/workspace"), spawn=spawn)

    outcome = await runtime.process(task)

    assert outcome.status == "completed"
    assert spawn.processes[0].kwargs["cwd"] == "/worker/local/project"


@pytest.mark.asyncio
async def test_dsh_session_id_is_added_to_argv_only_from_worker_context():
    task = _make_task(context={"dsh_session_id": "synthetic-dsh-session"})
    runtime = AgentWorkerRuntime(FakeAPI([task]), _config())

    argv = runtime._build_argv(task)

    assert argv[argv.index("--session-id") + 1] == "synthetic-dsh-session"


async def test_session_id_is_optional_and_fresh_session_is_reported():
    task = _make_task(instruction="fresh session synthetic")
    api = FakeAPI([task])
    spawn = FakeSpawn(stdout_lines=_success_lines(session_id="session-fresh-1"))
    runtime = AgentWorkerRuntime(api, _config(), spawn=spawn)
    outcome = await runtime.process(task)
    assert outcome.status == "completed"
    argv = list(spawn.processes[0].argv)
    assert "--session-id" not in argv
    assert api.completes[0][3]["session_id"] == "session-fresh-1"


# ---------- heartbeat / abnormal / cancel / lease expiry / stale attempt ----------


async def test_heartbeat_loop_renews_lease_and_uses_fencing_attempt():
    task = _make_task(lease_seconds=0.05)
    api = FakeAPI([task])
    api.heartbeat_reply = HeartbeatReply(lease_seconds=0.05)
    spawn = FakeSpawn(stdout_lines=_success_lines(), hold=True)
    runtime = AgentWorkerRuntime(api, _config(heartbeat_interval=0.01), spawn=spawn)
    run_task = asyncio.create_task(runtime.process(task))
    await _wait_until(lambda: len(api.heartbeats) >= 2, what="heartbeat renewal")
    assert all(attempt == 1 and fence == 1 for _, attempt, fence in api.heartbeats)
    spawn.processes[0].finish(0)
    outcome = await asyncio.wait_for(run_task, timeout=1.0)
    assert outcome.status == "completed"
    assert len(api.completes) == 1 and api.completes[0][1] == 1
    assert len(spawn.processes) == 1


@pytest.mark.parametrize(
    ("rc", "stdout_lines", "expected_code"),
    [
        (1, [json.dumps({"type": "session", "sessionId": "session-x"}) + "\n"], "process_exit_1"),
        (0, [json.dumps({"type": "session", "sessionId": "session-x"}) + "\n"], "missing_final"),
        (0, _final_lines("error"), "final_not_completed"),
    ],
    ids=["nonzero-exit", "missing-final", "final-not-completed"],
)
async def test_abnormal_process_fails_unknown_once_and_follows_server_terminal(rc, stdout_lines, expected_code):
    task = _make_task()
    api = FakeAPI([task])
    api.fail_reply = TaskTerminal("cancelled")
    spawn = FakeSpawn(stdout_lines=stdout_lines, rc=rc)
    runtime = AgentWorkerRuntime(api, _config(), spawn=spawn)
    outcome = await runtime.process(task)
    assert outcome.status == "cancelled"
    assert outcome.stale is False
    assert len(spawn.processes) == 1
    assert len(api.fails) == 1
    task_id, attempt, fence, error = api.fails[0]
    assert (task_id, attempt, fence) == ("task-1", 1, 1)
    assert error == {"outcome": "unknown", "code": expected_code}
    assert api.completes == [] and api.cancels == []


async def test_heartbeat_cancel_request_stops_child_without_duplicate_terminal_report():
    task = _make_task(lease_seconds=5.0)
    api = FakeAPI([task])
    api.heartbeat_reply = HeartbeatReply(lease_seconds=None, cancel_requested=True, status="cancelled")
    api.server_status["task-1"] = "cancelled"
    spawn = FakeSpawn(stdout_lines=_success_lines(), hold=True)
    runtime = AgentWorkerRuntime(api, _config(heartbeat_interval=0.01), spawn=spawn)
    run_task = asyncio.create_task(runtime.process(task))
    await _wait_until(lambda: spawn.processes and spawn.processes[0].returncode is not None, what="cancelled child exit")
    outcome = await asyncio.wait_for(run_task, timeout=1.0)
    proc = spawn.processes[0]
    assert outcome.status == "cancelled"
    assert proc.terminate_called is True
    assert api.cancels == []
    assert api.completes == [] and api.fails == []
    assert len(spawn.processes) == 1


async def test_explicit_cancel_escalates_to_kill_and_fences_late_result():
    task = _make_task()
    api = FakeAPI([task])
    spawn = FakeSpawn(stdout_lines=_success_lines(), hold=True, ignore_terminate=True)
    runtime = AgentWorkerRuntime(api, _config(terminate_grace=0.02), spawn=spawn)
    run_task = asyncio.create_task(runtime.process(task))
    await _wait_until(lambda: len(spawn.processes) == 1, what="spawn")
    cancelled = await runtime.cancel("task-1", "operator_cancel")
    outcome = await asyncio.wait_for(run_task, timeout=1.0)
    proc = spawn.processes[0]
    assert cancelled is True
    assert proc.terminate_called is True
    assert proc.kill_called is True
    assert proc.returncode == -9
    assert outcome.status == "cancelled"
    assert api.cancels == [("task-1", 1, 1, "operator_cancel")]
    assert api.completes == [] and api.fails == []
    assert len(spawn.processes) == 1


async def test_lease_expiry_stops_child_and_fences_late_result():
    task = _make_task(lease_seconds=0.04)
    api = FakeAPI([task])
    api.heartbeat_error = RuntimeError("synthetic transport down")
    spawn = FakeSpawn(stdout_lines=_success_lines(), hold=True)
    runtime = AgentWorkerRuntime(api, _config(heartbeat_interval=0.01, terminate_grace=0.05), spawn=spawn)
    outcome = await asyncio.wait_for(runtime.process(task), timeout=1.0)
    proc = spawn.processes[0]
    assert outcome.status == "stale"
    assert outcome.stale is True
    assert proc.returncode is not None
    assert proc.terminate_called is True
    assert api.completes == [] and api.fails == [] and api.cancels == []
    assert len(spawn.processes) == 1


async def test_heartbeat_stale_reply_stops_child_without_terminal_report():
    task = _make_task()
    api = FakeAPI([task])
    api.heartbeat_reply = HeartbeatReply(lease_seconds=0.5, stale=True, status="reclaimed")
    spawn = FakeSpawn(stdout_lines=_success_lines(), hold=True)
    runtime = AgentWorkerRuntime(api, _config(heartbeat_interval=0.01), spawn=spawn)
    outcome = await asyncio.wait_for(runtime.process(task), timeout=1.0)
    assert outcome.status == "reclaimed"
    assert outcome.stale is True
    assert spawn.processes[0].returncode is not None
    assert api.completes == [] and api.fails == [] and api.cancels == []
    assert len(spawn.processes) == 1


async def test_stale_attempt_rejects_late_complete_without_auto_retry():
    task = _make_task()
    api = FakeAPI([task])
    spawn = FakeSpawn(stdout_lines=_success_lines(), hold=True)
    runtime = AgentWorkerRuntime(api, _config(heartbeat_interval=10.0), spawn=spawn)
    run_task = asyncio.create_task(runtime.process(task))
    await _wait_until(lambda: len(spawn.processes) == 1, what="spawn")
    api.supersede("task-1", new_attempt=2, new_fence=2, status="superseded")
    spawn.processes[0].finish(0)
    outcome = await asyncio.wait_for(run_task, timeout=1.0)
    assert outcome.status == "superseded"
    assert outcome.stale is True
    assert len(api.completes) == 1
    assert api.completes[0][0:3] == ("task-1", 1, 1)
    assert api.fails == [] and api.cancels == []
    assert len(spawn.processes) == 1


async def test_unready_spawn_fails_unknown_without_retry():
    task = _make_task()
    api = FakeAPI([task])

    async def broken_spawn(*argv: str, **kwargs: Any):
        raise FileNotFoundError("synthetic dsh missing")

    runtime = AgentWorkerRuntime(api, _config(), spawn=broken_spawn)
    outcome = await runtime.process(task)
    assert outcome.status == "failed"
    assert outcome.stale is False
    assert api.fails == [("task-1", 1, 1, {"outcome": "unknown", "code": "spawn_error"})]
    assert api.completes == [] and api.cancels == []
