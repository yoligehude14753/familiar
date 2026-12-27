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
import sys
import threading
from collections.abc import Mapping
from typing import Any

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
WORKER_CAPABILITIES = ("agent.computer.dsh",)
PROJECT_SCOPE_ERROR = (
    "local_project_unavailable: 这台电脑没有可用的本机项目目录映射，"
    "Worker 未启动 DSH，也没有接收或上传项目路径。"
)
ATTACHMENT_SCOPE_ERROR = (
    "local_attachment_unavailable: 远程 DSH Worker 不接收本机附件路径，"
    "请在本机执行该任务。"
)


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

    def _write(self, frame: Mapping[str, Any]) -> None:
        raw = json.dumps(dict(frame), ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        with self._write_lock:
            self._output.write(raw + "\n")
            self._output.flush()

    async def request(self, method: str, params: Mapping[str, Any]) -> dict:
        if self.stop.is_set():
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

    async def read_replies(self) -> None:
        """One reader resolves concurrent heartbeats and terminal RPC replies."""
        while not self.stop.is_set():
            line = await asyncio.to_thread(self._input.readline)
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
        if self.stop.is_set():
            return
        self.stop.set()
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


async def _run(start: dict) -> int:
    worker_id = start.get("worker_id")
    dsh_command = start.get("dsh_command")
    workspace = start.get("workspace")
    project_roots = _validate_project_roots(start.get("project_roots", {}))
    max_concurrency = start.get("max_concurrency", 1)
    if not isinstance(worker_id, str) or not worker_id:
        raise ValueError("worker_id is required")
    if not isinstance(dsh_command, list) or not dsh_command or not all(isinstance(x, str) and x for x in dsh_command):
        raise ValueError("dsh_command must be a non-empty string array")
    if not isinstance(workspace, str) or not workspace:
        raise ValueError("workspace is required")
    if isinstance(max_concurrency, bool) or not isinstance(max_concurrency, int) or not 1 <= max_concurrency <= 4096:
        raise ValueError("max_concurrency must be an integer between 1 and 4096")
    bridge = StdioRpcBridge()
    reader = asyncio.create_task(bridge.read_replies())
    try:
        capabilities = [*WORKER_CAPABILITIES, *(f"agent.computer.dsh.project:{pid}" for pid in project_roots)]
        await bridge.request("agent_worker.register", {
            "capabilities": capabilities,
            "max_concurrency": max_concurrency,
        })
        runtime = AgentWorkerRuntime(
            MacWorkerApi(bridge, project_roots),
            RunnerConfig(
                worker_id=worker_id,
                max_concurrency=max_concurrency,
                dsh_command=tuple(dsh_command),
                workdir=workspace,
                poll_interval=0.5,
            ),
        )
        await runtime.run(bridge.stop)
        return 0
    finally:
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
