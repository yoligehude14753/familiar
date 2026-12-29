"""Local stdio transport adapter for the desktop Agent Worker (macOS / Windows / Linux).

Run: python -m pam.tools.subagent.agent_worker_client
Input: one local start frame, then RPC replies or a stop frame on stdin.
Output: JSON RPC request frames on stdout. The Swift host owns the authenticated CoreClient.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import sys
import threading
from collections.abc import Mapping
from typing import Any

from ...runtime.capabilities import host_cli_max_concurrency
from .agent_worker_runtime import (
    AgentWorkerRuntime,
    ClaimedTask,
    HeartbeatReply,
    RunnerConfig,
    StaleAttemptError,
    TaskTerminal,
)

log = logging.getLogger("pam.tools.subagent.agent_worker_client")
MAX_FRAME_BYTES = 2 * 1024 * 1024
DSH_CAPABILITY = "agent.computer.dsh"
CODEX_CAPABILITY = "agent.computer.codex"
MAX_CAPABILITIES = 64
NODE_HEARTBEAT_INTERVAL_S = 20.0
PROJECT_SCOPE_ERROR = "这台电脑找不到对应的项目文件夹，请先选择项目目录。"
ATTACHMENT_SCOPE_ERROR = "另一台设备无法读取本地附件，请在附件所在的设备上运行任务。"
SCOPE_ERRORS_EN = {
    PROJECT_SCOPE_ERROR: "Select the matching project folder on the device running this task.",
    ATTACHMENT_SCOPE_ERROR: "Run the task on the device where the attachments are stored.",
}


class WorkerTransportError(RuntimeError):
    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(message or code)


class StdioRpcBridge:
    """Multiplex WorkerApi calls over JSON lines without owning Core credentials."""

    def __init__(self, *, input_stream=None, output_stream=None) -> None:
        self._input = input_stream or sys.stdin
        self._output = output_stream or sys.stdout
        self._write_lock = threading.Lock()
        self._next_id = 0
        self._pending: dict[int, asyncio.Future] = {}
        self.stop = asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue[str | None] | None = None
        self._reader_started = False
        self._reader_thread: threading.Thread | None = None

    def _write(self, frame: Mapping[str, Any]) -> None:
        raw = json.dumps(dict(frame), ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        with self._write_lock:
            self._output.write(raw + "\n")
            self._output.flush()

    async def request(self, method: str, params: Mapping[str, Any], *, allow_stopped: bool = False) -> dict:
        if self.stop.is_set() and not allow_stopped:
            raise WorkerTransportError("offline", "主机连接已断开")
        loop = asyncio.get_running_loop()
        self._next_id += 1
        request_id = self._next_id
        future = loop.create_future()
        self._pending[request_id] = future
        try:
            self._write({"type": "rpc", "id": request_id, "method": method, "params": dict(params)})
            reply = await future
        finally:
            self._pending.pop(request_id, None)
        if not isinstance(reply, dict):
            raise WorkerTransportError("bad_reply", "RPC reply must be an object")
        return reply

    def _push_line(self, line: str | None) -> None:
        queue = self._queue
        if queue is not None:
            queue.put_nowait(line)

    def _start_reader_thread(self, loop: asyncio.AbstractEventLoop) -> None:
        if self._reader_started:
            return
        self._reader_started = True
        self._loop = loop
        self._queue = asyncio.Queue()

        def _reader() -> None:
            try:
                while not self.stop.is_set():
                    line = self._input.readline()
                    if not line:
                        break
                    try:
                        loop.call_soon_threadsafe(self._push_line, line)
                    except RuntimeError:
                        return
            except (OSError, ValueError, RuntimeError):
                pass
            finally:
                try:
                    loop.call_soon_threadsafe(self._push_line, None)
                except RuntimeError:
                    pass

        thread = threading.Thread(target=_reader, name="pam-worker-stdio-reader", daemon=True)
        self._reader_thread = thread
        thread.start()

    async def read_replies(self) -> None:
        """One daemon reader resolves concurrent heartbeats and terminal RPC replies; close() wakes it up."""
        loop = asyncio.get_running_loop()
        self._start_reader_thread(loop)
        queue = self._queue
        assert queue is not None
        while not self.stop.is_set():
            line = await queue.get()
            if self.stop.is_set():
                return
            if not line:
                self.close()
                return
            if len(line.encode("utf-8", errors="replace")) > MAX_FRAME_BYTES:
                log.warning("local worker bridge refused oversized reply")
                continue
            try:
                frame = json.loads(line)
            except (TypeError, ValueError):
                log.warning("local worker bridge refused malformed reply")
                continue
            if not isinstance(frame, dict):
                continue
            if frame.get("type") == "stop":
                self.close()
                return
            if frame.get("type") != "reply":
                continue
            request_id = frame.get("id")
            if isinstance(request_id, bool) or not isinstance(request_id, int):
                continue
            future = self._pending.get(request_id)
            if future is None or future.done():
                continue
            if frame.get("ok") is True:
                future.set_result(frame.get("result") if isinstance(frame.get("result"), dict) else {})
            else:
                error = frame.get("error")
                if isinstance(error, dict):
                    future.set_exception(WorkerTransportError(
                        str(error.get("code") or "remote_error"),
                        str(error.get("message") or error.get("code") or "remote error"),
                    ))
                else:
                    future.set_exception(WorkerTransportError("remote_error", str(error or "remote error")))

    def close(self) -> None:
        self.stop.set()
        close_input = getattr(self._input, "close", None)
        if callable(close_input):
            try:
                close_input()
            except (AttributeError, OSError, RuntimeError, ValueError):
                pass
        loop, queue = self._loop, self._queue
        if loop is not None and queue is not None:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, None)
            except RuntimeError:
                pass
        for future in tuple(self._pending.values()):
            if not future.done():
                future.set_exception(WorkerTransportError("offline", "主机连接已断开"))


class MacWorkerApi:
    """WorkerApi implementation. Every device request is sent through the Swift CoreClient."""

    def __init__(self, bridge: StdioRpcBridge, project_roots: Mapping[str, str] | None = None) -> None:
        self.bridge = bridge
        self.project_roots = dict(project_roots or {})

    async def claim(self, worker_id: str) -> ClaimedTask | None:
        reply = await self.bridge.request("agent_worker.claim", {})
        row = reply.get("task")
        if row is None:
            return None
        if not isinstance(row, dict):
            raise WorkerTransportError("bad_reply", "claim task must be an object or null")
        task_id = _string(row, "task_id")
        attempt = _integer(row, "attempt")
        fence = _integer(row, "fence")
        payload = row.get("payload")
        if not isinstance(payload, dict):
            await self._fail(task_id, attempt, fence, "bad_worker_payload: task payload must be an object")
            return None
        project_id = payload.get("project_id")
        execution_workdir = None
        if project_id is not None:
            if not isinstance(project_id, str) or (execution_workdir := self.project_roots.get(project_id)) is None:
                await self._fail(task_id, attempt, fence, PROJECT_SCOPE_ERROR)
                return None
            if not _project_root_matches(execution_workdir, project_id):
                await self._fail(task_id, attempt, fence, PROJECT_SCOPE_ERROR)
                return None
        attachments = payload.get("attachments")
        if isinstance(attachments, list) and attachments:
            await self._fail(task_id, attempt, fence, ATTACHMENT_SCOPE_ERROR)
            return None
        instruction = payload.get("instruction")
        if not isinstance(instruction, str) or not instruction.strip():
            await self._fail(task_id, attempt, fence, "bad_worker_payload: instruction is required")
            return None
        raw_context = payload.get("context")
        dsh_session_id = raw_context.get("dsh_session_id") if isinstance(raw_context, dict) else None
        context = {"dsh_session_id": dsh_session_id} if (
            isinstance(dsh_session_id, str) and dsh_session_id.strip() and "\x00" not in dsh_session_id
        ) else {}
        lease = row.get("lease_s")
        if isinstance(lease, bool) or not isinstance(lease, (int, float)) or float(lease) <= 0:
            raise WorkerTransportError("bad_reply", "claim lease_s must be a positive number")
        return ClaimedTask(
            task_id=task_id,
            attempt=attempt,
            fence=fence,
            task={
                "instruction": instruction,
                "agent_type": str(payload.get("agent_type") or "general"),
            },
            capability={"required": str(row.get("required_capability") or "")},
            context=context,
            lease_seconds=float(lease),
            execution_workdir=execution_workdir,
        )

    async def heartbeat(self, task_id: str, attempt: int, fence: int) -> HeartbeatReply:
        reply = await self.bridge.request("agent_worker.heartbeat", {
            "task_id": task_id, "attempt": attempt, "fence": fence,
        })
        if not isinstance(reply.get("cancel_requested"), bool) or not isinstance(reply.get("stale"), bool):
            raise WorkerTransportError("bad_reply", "heartbeat reply is missing cancel/stale flags")
        lease = reply.get("lease_seconds")
        if lease is not None and (
            isinstance(lease, bool) or not isinstance(lease, (int, float)) or float(lease) <= 0
        ):
            raise WorkerTransportError("bad_reply", "heartbeat lease_seconds is invalid")
        return HeartbeatReply(
            lease_seconds=float(lease) if lease is not None else None,
            cancel_requested=reply["cancel_requested"],
            stale=reply["stale"],
            status=str(reply.get("status") or "") or None,
            progress=reply.get("progress") if isinstance(reply.get("progress"), dict) else None,
        )

    async def progress(self, task_id: str, attempt: int, fence: int, progress: Mapping[str, Any]) -> None:
        await self._write("agent_worker.progress", task_id, attempt, fence, {"progress": dict(progress)})

    async def complete(
        self, task_id: str, attempt: int, fence: int, result: Mapping[str, Any]
    ) -> TaskTerminal:
        reply = await self._write("agent_worker.complete", task_id, attempt, fence, {"result": dict(result)})
        row = reply.get("task")
        if not isinstance(row, dict):
            raise WorkerTransportError("bad_reply", "complete reply is missing task")
        return TaskTerminal(str(row.get("status") or ""), stale=str(row.get("status") or "") == "stale")

    async def fail(
        self, task_id: str, attempt: int, fence: int, error: Mapping[str, Any]
    ) -> TaskTerminal:
        message = str(error.get("message") or error.get("code") or "worker_failed")
        reply = await self._write("agent_worker.fail", task_id, attempt, fence, {"error": message})
        row = reply.get("task")
        if not isinstance(row, dict):
            raise WorkerTransportError("bad_reply", "fail reply is missing task")
        return TaskTerminal(str(row.get("status") or ""), stale=str(row.get("status") or "") == "stale")

    async def cancel(self, task_id: str, attempt: int, fence: int, reason: str) -> TaskTerminal:
        reply = await self._write("agent_worker.cancel", task_id, attempt, fence, {"reason": reason})
        row = reply.get("task")
        if not isinstance(row, dict):
            raise WorkerTransportError("bad_reply", "cancel reply is missing task")
        return TaskTerminal(str(row.get("status") or ""), stale=str(row.get("status") or "") == "stale")

    async def _fail(self, task_id: str, attempt: int, fence: int, message: str) -> None:
        # This is an exact terminal reason, not a DSH process attempt. The owner Core can
        # show why this node refused the project task while keeping the project path local.
        await self._write("agent_worker.fail", task_id, attempt, fence, {"error": message})

    async def _write(
        self, method: str, task_id: str, attempt: int, fence: int, extra: Mapping[str, Any]
    ) -> dict:
        reply = await self.bridge.request(method, {
            "task_id": task_id,
            "attempt": attempt,
            "fence": fence,
            **dict(extra),
        })
        return reply


def _string(row: dict, key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value:
        raise WorkerTransportError("bad_reply", f"claim field {key} is invalid")
    return value


def _integer(row: dict, key: str) -> int:
    value = row.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise WorkerTransportError("bad_reply", f"claim field {key} is invalid")
    return value


def _command_available(command: list[str] | tuple[str, ...], *, which=None) -> bool:
    """真实检测可执行文件（绝对路径 / 带目录分隔符检查文件可执行，裸命令查 PATH）。"""
    if not command or not isinstance(command[0], str) or not command[0]:
        return False
    resolver = shutil.which if which is None else which
    executable = command[0]
    if os.path.sep in executable or (os.path.altsep and os.path.altsep in executable):
        return os.path.isfile(executable) and os.access(executable, os.X_OK)
    return resolver(executable) is not None


def _resolve_executor_commands(start: dict) -> tuple[tuple[str, ...] | None, tuple[str, ...] | None]:
    raw_dsh = start.get("dsh_command")
    dsh_command: tuple[str, ...] | None = None
    if raw_dsh is not None:
        if not isinstance(raw_dsh, list) or not all(isinstance(x, str) and x for x in raw_dsh):
            raise ValueError("dsh_command must be a string array")
        if raw_dsh and _command_available(raw_dsh):
            dsh_command = tuple(raw_dsh)
    raw_codex = start.get("codex_command")
    enabled = start.get("codex_enabled", start.get("enable_codex"))
    if enabled is None and isinstance(start.get("codex"), bool):
        enabled = start.get("codex")
    executors = start.get("executors")
    if enabled is None and isinstance(executors, (list, tuple)):
        enabled = any(str(item) in ("codex", CODEX_CAPABILITY) for item in executors)
    codex_command: tuple[str, ...] | None = None
    if raw_codex is not None:
        if not isinstance(raw_codex, list) or not raw_codex or not all(isinstance(x, str) and x for x in raw_codex):
            raise ValueError("codex_command must be a non-empty string array")
        if enabled is not False and _command_available(raw_codex):
            codex_command = tuple(raw_codex)
    elif enabled:
        if _command_available(["codex"]):
            codex_command = ("codex",)
    return dsh_command, codex_command


def _worker_capability_list(
    dsh_command: tuple[str, ...] | None,
    codex_command: tuple[str, ...] | None,
    project_roots: Mapping[str, str],
) -> list[str]:
    capabilities: list[str] = []
    for base, command in ((DSH_CAPABILITY, dsh_command), (CODEX_CAPABILITY, codex_command)):
        if command is None:
            continue
        capabilities.append(base)
        capabilities.extend(f"{base}.project:{project_id}" for project_id in project_roots)
    if len(capabilities) > MAX_CAPABILITIES:
        raise ValueError(f"total capabilities must not exceed {MAX_CAPABILITIES}")
    return capabilities


async def _node_heartbeat_loop(bridge: Any, *, interval: float | None = None) -> None:
    step = NODE_HEARTBEAT_INTERVAL_S if interval is None else interval
    while not bridge.stop.is_set():
        try:
            await asyncio.wait_for(bridge.stop.wait(), timeout=step)
            return
        except asyncio.TimeoutError:
            pass
        if bridge.stop.is_set():
            return
        try:
            await bridge.request("agent_worker.heartbeat", {})
        except asyncio.CancelledError:
            raise
        except (OSError, ValueError, KeyError, TypeError, RuntimeError, WorkerTransportError) as exc:
            log.warning("worker node heartbeat failed: %s", type(exc).__name__)


async def _run(start: dict) -> int:
    worker_id = start.get("worker_id")
    workspace = start.get("workspace")
    project_roots = _validate_project_roots(start.get("project_roots", {}))
    max_concurrency = start["max_concurrency"] if "max_concurrency" in start else host_cli_max_concurrency()
    if not isinstance(worker_id, str) or not worker_id:
        raise ValueError("worker_id is required")
    if not isinstance(workspace, str) or not workspace:
        raise ValueError("workspace is required")
    if max_concurrency is not None and (type(max_concurrency) is not int or max_concurrency < 1):
        raise ValueError("max_concurrency must be a positive integer or null")
    dsh_command, codex_command = _resolve_executor_commands(start)
    if dsh_command is None and codex_command is None:
        raise ValueError("no available agent executor (dsh/codex)")
    capabilities = _worker_capability_list(dsh_command, codex_command, project_roots)
    bridge = StdioRpcBridge()
    reader = asyncio.create_task(bridge.read_replies())
    heartbeat_task: asyncio.Task | None = None
    registered = False
    try:
        register_reply = await bridge.request("agent_worker.register", {
            "capabilities": capabilities,
            "max_concurrency": max_concurrency,
        })
        registered = True
        node = register_reply.get("node") if isinstance(register_reply, dict) else None
        lease_seconds = node.get("lease_seconds") if isinstance(node, dict) else None
        interval = (
            float(lease_seconds) / 3.0
            if isinstance(lease_seconds, (int, float)) and not isinstance(lease_seconds, bool)
            and float(lease_seconds) > 0
            else None
        )
        heartbeat_task = asyncio.create_task(_node_heartbeat_loop(bridge, interval=interval))
        runtime = AgentWorkerRuntime(
            MacWorkerApi(bridge, project_roots),
            RunnerConfig(
                worker_id=worker_id,
                max_concurrency=max_concurrency,
                dsh_command=dsh_command or (),
                codex_command=codex_command,
                workdir=workspace,
                poll_interval=0.5,
            ),
        )
        await runtime.run(bridge.stop)
        return 0
    finally:
        if heartbeat_task is not None:
            heartbeat_task.cancel()
            await asyncio.gather(heartbeat_task, return_exceptions=True)
        if registered:
            try:
                try:
                    pending = bridge.request("agent_worker.unregister", {}, allow_stopped=True)
                except TypeError:
                    pending = bridge.request("agent_worker.unregister", {})
                await asyncio.wait_for(pending, timeout=1.0)
            except (OSError, ValueError, KeyError, TypeError, RuntimeError, asyncio.TimeoutError):
                pass
        bridge.close()
        await asyncio.gather(reader, return_exceptions=True)


def main() -> int:
    """Read one local config frame, then run until the Swift host sends stop or closes stdin."""
    first = sys.stdin.readline()
    if not first:
        return 2
    try:
        start = json.loads(first)
    except ValueError:
        return 2
    if not isinstance(start, dict) or start.get("type") != "start":
        return 2
    try:
        return asyncio.run(_run(start))
    except KeyboardInterrupt:
        return 130
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError) as exc:
        # Never echo task content or local paths to stderr.
        log.warning("worker adapter stopped: %s", type(exc).__name__)
        return 1


def _project_root_matches(root: str, project_id: str) -> bool:
    """Recheck the selected local project identity before using its directory."""
    try:
        if not _is_absolute_local_path(root):
            return False
        real_root = os.path.realpath(root)
        if not os.path.isdir(real_root):
            return False
        with open(os.path.join(real_root, ".familiar", "project.json"), "r", encoding="utf-8-sig") as stream:
            metadata = json.load(stream)
        return isinstance(metadata, dict) and metadata.get("project_id") == project_id
    except (OSError, ValueError, TypeError):
        return False


_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")
_WINDOWS_UNC = re.compile(r"^\\\\[^\\/]+[\\/][^\\/]+")


def _is_absolute_local_path(path: str) -> bool:
    """POSIX 绝对路径与 Windows 盘符 / UNC 路径都认（在 Linux 上校验 Windows 节点配置时也不把盘符路径误判成相对路径）。"""
    if not isinstance(path, str) or not path or "\x00" in path:
        return False
    return os.path.isabs(path) or bool(_WINDOWS_DRIVE.match(path) or _WINDOWS_UNC.match(path))


def _validate_project_roots(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ValueError("project_roots must be an object")
    roots: dict[str, str] = {}
    for project_id, root in value.items():
        if not isinstance(project_id, str) or not re.fullmatch(r"prj_[A-Za-z0-9_-]{1,64}", project_id):
            raise ValueError("project_roots contains an invalid project ID")
        if not isinstance(root, str) or not root or not _is_absolute_local_path(root):
            raise ValueError("project_roots contains an invalid local root")
        normalized = os.path.realpath(root)
        if not _project_root_matches(normalized, project_id):
            raise ValueError("project_roots does not match its local project metadata")
        roots[project_id] = normalized
    return roots


if __name__ == "__main__":
    raise SystemExit(main())
