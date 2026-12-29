# 异步 durable-task worker runner：只运行由注入 API client claim 过、带 task_id / fencing attempt 的任务，
# 每任务起一个受限的 `dsh --profile headless` 子进程，由 runner 负责租约心跳、取消、租约过期停机与迟到结果 fencing。
# 不读数据库/凭据、不假设 RPC credentials；任务输入只接受结构化 task/capability/context，任务正文不写日志。
# 当前仓内没有可信的跨进程 task transport 契约，因此这里只用 Protocol 界定 awaitable 接口，不实现/捏造具体 RPC。
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Mapping, Protocol, runtime_checkable

from ...guard import subproc

log = logging.getLogger("pam.tools.subagent.agent_worker_runtime")

DSH_CAPABILITY = "agent.computer.dsh"
CODEX_CAPABILITY = "agent.computer.codex"
EXECUTOR_CAPABILITIES = (DSH_CAPABILITY, CODEX_CAPABILITY)
EXECUTOR_DSH = "dsh"
EXECUTOR_CODEX = "codex"

# 受限 headless：官方默认预设里只选 workspace-write，并在无人值守时 fail-closed；不暴露 danger-full-access / ask。
RESTRICTED_PERMISSION_MODE = "workspace-write"
RESTRICTED_APPROVAL_POLICY = "never"
ALLOWED_PERMISSION_MODES = frozenset({RESTRICTED_PERMISSION_MODE})
ALLOWED_APPROVAL_POLICIES = frozenset({RESTRICTED_APPROVAL_POLICY})
TERMINAL_STATUSES = frozenset({"completed", "succeeded", "failed", "cancelled", "canceled", "aborted"})
STRUCTURED_FIELDS = ("task", "capability", "context")
_TRANSPORT_ERRORS = (OSError, RuntimeError, TimeoutError, ValueError)
_PROCESS_START_ERRORS = (OSError, subprocess.SubprocessError, ValueError)
_PROCESS_IO_ERRORS = (OSError, subprocess.SubprocessError, EOFError, RuntimeError, ValueError)


class StaleAttemptError(RuntimeError):
    """服务端 fencing 拒绝：调用方持有的 attempt 已不是当前 attempt。"""

    def __init__(self, message: str = "stale attempt", *, status: str | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class ClaimedTask:
    """claim 返回的任务：必须带非空 task_id 与 attempt/fence，输入只含结构化三字段。"""

    task_id: str
    attempt: int
    fence: int
    task: Mapping[str, Any]
    capability: Mapping[str, Any]
    context: Mapping[str, Any]
    lease_seconds: float
    execution_workdir: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.task_id, str) or not self.task_id.strip() or "\x00" in self.task_id:
            raise ValueError("task_id 必须是非空字符串")
        if isinstance(self.attempt, bool) or not isinstance(self.attempt, int) or self.attempt < 1:
            raise ValueError("attempt 必须是 >=1 的整数栅栏序号")
        if isinstance(self.fence, bool) or not isinstance(self.fence, int) or self.fence < 1:
            raise ValueError("fence 必须是 >=1 的整数栅栏序号")
        for name in STRUCTURED_FIELDS:
            value = getattr(self, name)
            if not isinstance(value, Mapping):
                raise ValueError(f"{name} 必须是结构化对象")
            try:
                copied = dict(value)
                json.dumps(copied, ensure_ascii=False, allow_nan=False)
            except (TypeError, ValueError):
                raise ValueError(f"{name} 必须是可 JSON 序列化的结构化对象") from None
            object.__setattr__(self, name, copied)
        session_id = self.context.get("dsh_session_id")
        if session_id is not None and (
            not isinstance(session_id, str) or not session_id.strip() or "\x00" in session_id
        ):
            raise ValueError("context.dsh_session_id 必须是非空字符串")
        if isinstance(self.lease_seconds, bool) or not isinstance(self.lease_seconds, (int, float)):
            raise ValueError("lease_seconds 必须是正数")
        if not math.isfinite(float(self.lease_seconds)) or float(self.lease_seconds) <= 0:
            raise ValueError("lease_seconds 必须是正数")
        if self.execution_workdir is not None and (
            not isinstance(self.execution_workdir, str)
            or not self.execution_workdir
            or "\x00" in self.execution_workdir
        ):
            raise ValueError("execution_workdir 必须是有效本机目录或 None")


@dataclass(frozen=True)
class HeartbeatReply:
    """heartbeat 返回：可续租、通知取消，或声明服务端当前状态 / stale。"""

    lease_seconds: float | None = None
    cancel_requested: bool = False
    stale: bool = False
    status: str | None = None
    progress: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if self.lease_seconds is not None:
            if isinstance(self.lease_seconds, bool) or not isinstance(self.lease_seconds, (int, float)):
                raise ValueError("heartbeat lease_seconds 必须是正数")
            if not math.isfinite(float(self.lease_seconds)) or float(self.lease_seconds) <= 0:
                raise ValueError("heartbeat lease_seconds 必须是正数")
        if self.status is not None and (not isinstance(self.status, str) or not self.status.strip()):
            raise ValueError("heartbeat status 必须是非空字符串或 None")
        if self.progress is not None:
            if not isinstance(self.progress, Mapping):
                raise ValueError("heartbeat progress 必须是对象或 None")
            try:
                json.dumps(dict(self.progress), ensure_ascii=False, allow_nan=False)
            except (TypeError, ValueError):
                raise ValueError("heartbeat progress 必须是可 JSON 序列化对象") from None
            object.__setattr__(self, "progress", dict(self.progress))


@dataclass(frozen=True)
class TaskTerminal:
    """complete / fail / cancel 的 ack：以服务端返回的终态为准，stale=True 表示已被 fencing。"""

    status: str
    stale: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.status, str) or not self.status.strip():
            raise ValueError("terminal status 必须是非空字符串")


@dataclass(frozen=True)
class TaskOutcome:
    task_id: str
    attempt: int
    status: str
    stale: bool = False
    session_id: str | None = field(kw_only=True)


@runtime_checkable
class WorkerApi(Protocol):
    """具体 transport 适配器实现的 awaitable 契约；runner 不自行访问数据库或凭据。"""

    async def claim(self, worker_id: str) -> ClaimedTask | None: ...

    async def heartbeat(self, task_id: str, attempt: int, fence: int) -> HeartbeatReply: ...

    async def progress(self, task_id: str, attempt: int, fence: int, progress: Mapping[str, Any]) -> None: ...

    async def complete(self, task_id: str, attempt: int, fence: int, result: Mapping[str, Any]) -> TaskTerminal: ...

    async def fail(self, task_id: str, attempt: int, fence: int, error: Mapping[str, Any]) -> TaskTerminal: ...

    async def cancel(self, task_id: str, attempt: int, fence: int, reason: str) -> TaskTerminal: ...


@runtime_checkable
class SubprocessHandle(Protocol):
    pid: int
    returncode: int | None
    stdin: Any
    stdout: Any
    stderr: Any

    async def wait(self) -> int: ...

    async def stop(self, grace_s: float) -> bool: ...

    def terminate(self) -> None: ...

    def kill(self) -> None: ...


class SpawnFn(Protocol):
    async def __call__(self, *argv: str, **kwargs: Any) -> SubprocessHandle: ...


@dataclass(frozen=True)
class RunnerConfig:
    worker_id: str
    max_concurrency: int | None = None
    heartbeat_interval: float = 10.0
    terminate_grace: float = 2.0
    poll_interval: float = 0.05
    dsh_command: tuple[str, ...] = ("dsh",)
    codex_command: tuple[str, ...] | None = None
    permission_mode: str = RESTRICTED_PERMISSION_MODE
    approval_policy: str = RESTRICTED_APPROVAL_POLICY
    workdir: str | None = None
    max_line_bytes: int = 16 * 1024 * 1024

    def __post_init__(self) -> None:
        if not isinstance(self.worker_id, str) or not self.worker_id.strip():
            raise ValueError("worker_id 必须是非空字符串")
        if self.max_concurrency is not None and (type(self.max_concurrency) is not int or self.max_concurrency < 1):
            raise ValueError("max_concurrency 必须是正整数或 null")
        for name, allow_zero in (("heartbeat_interval", False), ("terminate_grace", True), ("poll_interval", False)):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{name} 必须是数字")
            if not math.isfinite(float(value)) or (float(value) < 0 if allow_zero else float(value) <= 0):
                raise ValueError(f"{name} 取值不合法")
        if not isinstance(self.dsh_command, (tuple, list)):
            raise ValueError("dsh_command 必须是字符串数组")
        command = tuple(self.dsh_command)
        if not all(isinstance(part, str) and part for part in command):
            raise ValueError("dsh_command 每项必须是非空字符串")
        codex_command: tuple[str, ...] | None = None
        if self.codex_command is not None:
            if not isinstance(self.codex_command, (tuple, list)):
                raise ValueError("codex_command 必须是字符串数组或 None")
            codex_command = tuple(self.codex_command)
            if not codex_command or not all(isinstance(part, str) and part for part in codex_command):
                raise ValueError("codex_command 每项必须是非空字符串")
        if not command and codex_command is None:
            raise ValueError("dsh_command 不能为空")
        object.__setattr__(self, "dsh_command", command)
        object.__setattr__(self, "codex_command", codex_command)
        if self.permission_mode not in ALLOWED_PERMISSION_MODES:
            raise ValueError(f"permission_mode 仅允许受限预设：{sorted(ALLOWED_PERMISSION_MODES)}")
        if self.approval_policy not in ALLOWED_APPROVAL_POLICIES:
            raise ValueError(f"approval_policy 仅允许受限策略：{sorted(ALLOWED_APPROVAL_POLICIES)}")
        if self.workdir is not None and (not isinstance(self.workdir, str) or not self.workdir):
            raise ValueError("workdir 必须是非空字符串或 None")
        if isinstance(self.max_line_bytes, bool) or not isinstance(self.max_line_bytes, int) or self.max_line_bytes < 1:
            raise ValueError("max_line_bytes 必须是正整数")


@dataclass
class _ActiveRun:
    claimed: ClaimedTask
    lease_deadline: float
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    finished: asyncio.Event = field(default_factory=asyncio.Event)
    cancel_reason: str = ""
    stale: bool = False
    stale_reason: str = ""
    server_status: str | None = None
    proc: Any = None


@dataclass(frozen=True)
class _StreamResult:
    session_id: str | None
    final_text: str = ""
    final_reason_kind: str | None = None
    has_final: bool = False
    error: str | None = None


def _is_windows(platform: str | None = None) -> bool:
    return (os.name if platform is None else platform) == "nt"


def _windows_creationflags(platform: str | None = None) -> dict[str, int]:
    """Windows：隐藏子进程控制台窗口（CREATE_NO_WINDOW 存在才带；macOS / Linux 永远空 dict，不改原行为）。"""
    if not _is_windows(platform):
        return {}
    flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return {"creationflags": int(flag)} if flag else {}


def resolve_dsh_argv(argv: list[str] | tuple[str, ...], *, platform: str | None = None, which: Any = shutil.which,
                     env: Mapping[str, str] | None = None) -> tuple[list[str], dict[str, int]]:
    """把 DSH 命令整理成各平台能直接 create_subprocess_exec 的形状：
    - macOS / Linux 原样返回、不加参数；
    - Windows 的 `.cmd` / `.bat`（PATH 上的 dsh 包装器大多是 .cmd）必须经 `cmd.exe /d /s /c` 启动，PowerShell / 原生 `.exe` 直接启动；
      同时带上 CREATE_NO_WINDOW（可用时），避免每次任务闪一个控制台窗口。"""
    args = [str(part) for part in argv]
    plat = os.name if platform is None else platform
    if not _is_windows(plat) or not args:
        return args, {}
    environment = os.environ if env is None else env
    resolved = which(args[0], path=environment.get("PATH")) or args[0]
    low = resolved.lower()
    if low.endswith((".cmd", ".bat")):
        comspec = environment.get("COMSPEC") or "cmd.exe"
        command_line = subprocess.list2cmdline([resolved, *args[1:]])
        return [comspec, "/d", "/s", "/c", command_line], _windows_creationflags(plat)
    args[0] = resolved
    return args, _windows_creationflags(plat)


async def _default_spawn(*argv: str, **kwargs: Any) -> Any:
    # 复用统一环境白名单、进程组登记和回收；测试注入假 spawn，不启动真实 dsh。
    resolved, extra = resolve_dsh_argv(list(argv))
    return await subproc.start(resolved, **kwargs, **extra)


def _is_terminal_status(status: str | None) -> bool:
    return bool(status) and status.strip().lower() in TERMINAL_STATUSES


def _session_id_of(context: Mapping[str, Any]) -> str | None:
    session_id = context.get("dsh_session_id")
    return session_id if isinstance(session_id, str) else None


class AgentWorkerRuntime:
    """有界并发的 durable-task worker 守护循环与单任务执行器。"""

    def __init__(
        self,
        api: WorkerApi,
        config: RunnerConfig,
        *,
        spawn: SpawnFn | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._api = api
        self.config = config
        self._spawn = spawn if spawn is not None else _default_spawn
        self._clock = clock
        self._active: dict[str, _ActiveRun] = {}

    # ---------- 守护循环 ----------

    async def run(self, stop: asyncio.Event | None = None) -> None:
        stop_event = stop if stop is not None else asyncio.Event()
        workers: set[asyncio.Task[TaskOutcome]] = set()
        try:
            while not stop_event.is_set():
                done = {task for task in workers if task.done()}
                for task in done:
                    workers.discard(task)
                    try:
                        task.result()
                    except asyncio.CancelledError:
                        pass
                    except _TRANSPORT_ERRORS as exc:
                        log.warning("worker task crashed: %s", type(exc).__name__)

                limit = self.config.max_concurrency
                while not stop_event.is_set() and (limit is None or len(workers) < limit):
                    try:
                        claimed = await self._api.claim(self.config.worker_id)
                    except asyncio.CancelledError:
                        raise
                    except _TRANSPORT_ERRORS as exc:
                        log.warning("worker %s claim failed: %s", self.config.worker_id, type(exc).__name__)
                        break
                    if claimed is None:
                        break
                    if not isinstance(claimed, ClaimedTask):
                        log.warning("worker %s refused invalid claim without task_id/attempt/fence", self.config.worker_id)
                        break
                    workers.add(asyncio.create_task(self.process(claimed)))

                if stop_event.is_set():
                    break
                await self._wait_or_stop(workers, stop_event, self.config.poll_interval)
        finally:
            for task in list(workers):
                if not task.done():
                    task.cancel()
            if workers:
                await asyncio.gather(*workers, return_exceptions=True)

    async def _wait_or_stop(
        self,
        workers: set[asyncio.Task[TaskOutcome]],
        stop_event: asyncio.Event,
        timeout: float,
    ) -> None:
        stop_task = asyncio.create_task(stop_event.wait())
        waiters = set(workers)
        waiters.add(stop_task)
        try:
            await asyncio.wait(waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            if not stop_task.done():
                stop_task.cancel()
            await asyncio.gather(stop_task, return_exceptions=True)

    async def cancel(self, task_id: str, reason: str = "cancel_requested") -> bool:
        """取消当前活跃任务的子进程并等待收尾；仅对这次仍持有 attempt 的任务上报 cancel。"""
        run = self._active.get(str(task_id or ""))
        if run is None:
            return False
        if not run.cancel_reason:
            run.cancel_reason = reason or "cancel_requested"
        run.cancel_event.set()
        await run.finished.wait()
        return True

    # ---------- 单任务 ----------

    async def process(self, claimed: ClaimedTask) -> TaskOutcome:
        """只接受已 claim 的 ClaimedTask（带 task_id 与 fencing attempt），不自动重试。"""
        if not isinstance(claimed, ClaimedTask):
            raise TypeError("process 只接受 WorkerApi.claim 返回的 ClaimedTask")
        if claimed.task_id in self._active:
            raise RuntimeError(f"task {claimed.task_id} 已在运行")
        run = _ActiveRun(claimed=claimed, lease_deadline=self._clock() + float(claimed.lease_seconds))
        self._active[claimed.task_id] = run
        try:
            return await self._execute(run)
        finally:
            self._active.pop(claimed.task_id, None)
            run.finished.set()

    def _build_argv(self, claimed: ClaimedTask) -> list[str]:
        # 任务正文只走 stdin，不进入 argv/日志。项目目录只能来自本机 transport 注入的映射。
        executor = self._executor_of(claimed)
        session_id = _session_id_of(claimed.context)
        if executor == EXECUTOR_CODEX:
            command = self.config.codex_command
            if not command:
                raise ValueError("codex executor is not configured")
            argv = [
                *command,
                "exec",
                "--json",
                "--skip-git-repo-check",
                "--color",
                "never",
                "--sandbox",
                self.config.permission_mode,
                "-c",
                f'approval_policy="{self.config.approval_policy}"',
            ]
            if claimed.execution_workdir is not None:
                argv.extend(["--add-dir", claimed.execution_workdir])
            if session_id is not None:
                argv.extend(["resume", session_id, "-"])
            else:
                argv.append("-")
            return [str(part) for part in argv]
        argv = [
            *self.config.dsh_command,
            "--profile",
            "headless",
            "--json",
            "--permission-mode",
            self.config.permission_mode,
            "--approval-policy",
            self.config.approval_policy,
        ]
        if claimed.execution_workdir is not None:
            argv.extend(["--add-dir", claimed.execution_workdir])
        if session_id is not None:
            argv.extend(["--session-id", session_id])
        argv.append("-")
        return [str(part) for part in argv]

    @staticmethod
    def _executor_of(claimed: ClaimedTask) -> str:
        required = claimed.capability.get("required") if isinstance(claimed.capability, Mapping) else None
        if isinstance(required, str):
            if required == CODEX_CAPABILITY or required.startswith(f"{CODEX_CAPABILITY}."):
                return EXECUTOR_CODEX
            if required == DSH_CAPABILITY or required.startswith(f"{DSH_CAPABILITY}."):
                return EXECUTOR_DSH
        return EXECUTOR_DSH

    def _build_payload(self, claimed: ClaimedTask) -> bytes:
        if self._executor_of(claimed) == EXECUTOR_CODEX:
            instruction = claimed.task.get("instruction")
            if isinstance(instruction, str) and instruction.strip():
                return (instruction.rstrip("\n") + "\n").encode("utf-8")
            return (
                json.dumps(dict(claimed.task), ensure_ascii=False, allow_nan=False, sort_keys=True,
                           separators=(",", ":")) + "\n"
            ).encode("utf-8")
        payload = {
            "task": dict(claimed.task),
            "capability": dict(claimed.capability),
            "context": dict(claimed.context),
        }
        return (
            json.dumps(payload, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")) + "\n"
        ).encode("utf-8")

    async def _execute(self, run: _ActiveRun) -> TaskOutcome:
        claimed = run.claimed
        task_id, attempt = claimed.task_id, claimed.attempt
        executor = self._executor_of(claimed)
        if executor == EXECUTOR_CODEX and not self.config.codex_command:
            log.warning("worker task %s attempt %s codex executor unavailable", task_id, attempt)
            return await self._fail_unknown(run, "executor_unavailable")
        argv = self._build_argv(claimed)
        payload = self._build_payload(claimed)
        proc: Any = None
        exit_task: asyncio.Task[Any] | None = None
        heartbeat_task: asyncio.Task[Any] | None = None
        out_task: asyncio.Task[Any] | None = None
        err_task: asyncio.Task[Any] | None = None
        cancel_task: asyncio.Task[Any] | None = None
        try:
            try:
                proc = await self._spawn(
                    *argv,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=claimed.execution_workdir or self.config.workdir,
                    limit=self.config.max_line_bytes,
                )
            except asyncio.CancelledError:
                raise
            except _PROCESS_START_ERRORS as exc:
                log.warning("worker task %s attempt %s spawn failed: %s", task_id, attempt, type(exc).__name__)
                return await self._fail_unknown(run, "spawn_error")
            run.proc = proc
            log.info("worker task %s attempt %s started pid=%s", task_id, attempt, getattr(proc, "pid", None))
            exit_task = asyncio.create_task(proc.wait())
            heartbeat_task = asyncio.create_task(self._heartbeat_loop(run))
            out_task = asyncio.create_task(self._read_stdout(proc, task_id, attempt, executor=executor))
            err_task = asyncio.create_task(self._drain(proc.stderr))
            await self._write_stdin(proc, payload)
            await self._report_progress(run, {"phase": "started", "pid": getattr(proc, "pid", None)})
            cancel_task = asyncio.create_task(run.cancel_event.wait())
            await asyncio.wait({exit_task, cancel_task}, return_when=asyncio.FIRST_COMPLETED)
            cancelled = run.cancel_event.is_set()
            if cancelled:
                await self._terminate_process(proc, exit_task)
            else:
                try:
                    await exit_task
                except asyncio.CancelledError:
                    raise
                except _PROCESS_IO_ERRORS as exc:
                    log.warning("worker task %s attempt %s wait failed: %s", task_id, attempt, type(exc).__name__)
                    return await self._fail_unknown(run, "wait_error")
            await self._stop_task(heartbeat_task)
            heartbeat_task = None
            await self._stop_task(cancel_task)
            cancel_task = None
            if cancelled:
                await self._stop_task(out_task)
                out_task = None
                await self._stop_task(err_task)
                err_task = None
                if run.stale:
                    return TaskOutcome(task_id, attempt, run.server_status or "stale", True, session_id=None)
                if run.server_status == "cancelled":
                    return TaskOutcome(task_id, attempt, "cancelled", session_id=None)
                if self._clock() >= run.lease_deadline:
                    return TaskOutcome(task_id, attempt, run.server_status or "stale", True, session_id=None)
                return await self._report_cancel(run, run.cancel_reason or "cancelled")
            stream = await self._collect_stream(out_task)
            out_task = None
            await self._stop_task(err_task)
            err_task = None
            if run.stale or run.cancel_event.is_set():
                if run.stale:
                    return TaskOutcome(task_id, attempt, run.server_status or "stale", True, session_id=None)
                if run.server_status == "cancelled":
                    return TaskOutcome(task_id, attempt, "cancelled", session_id=None)
                return await self._report_cancel(run, run.cancel_reason or "cancelled")
            if self._clock() >= run.lease_deadline:
                return TaskOutcome(task_id, attempt, run.server_status or "stale", True, session_id=None)
            if stream.error is not None:
                return await self._fail_unknown(run, stream.error)
            rc = getattr(proc, "returncode", None)
            if rc == 0 and stream.has_final and stream.final_reason_kind == "completed":
                session_id = stream.session_id or _session_id_of(claimed.context)
                result = {"text": stream.final_text, "session_id": session_id}
                return await self._report_complete(run, result, session_id)
            if stream.has_final and stream.final_reason_kind not in (None, "completed"):
                code = "final_not_completed"
            elif rc is None:
                code = "process_unknown_exit"
            elif rc != 0:
                code = f"process_exit_{rc}" if rc > 0 else f"process_signal_{-rc}"
            elif not stream.has_final:
                code = "missing_final"
            else:
                code = "unknown_result"
            return await self._fail_unknown(run, code)
        except asyncio.CancelledError:
            if proc is not None:
                await self._terminate_process(proc, exit_task)
            raise
        except _TRANSPORT_ERRORS as exc:
            log.warning("worker task %s attempt %s runtime error: %s", task_id, attempt, type(exc).__name__)
            if proc is not None and getattr(proc, "returncode", None) is None:
                await self._terminate_process(proc, exit_task)
            return await self._fail_unknown(run, "runtime_error")
        finally:
            for task in (heartbeat_task, out_task, err_task, cancel_task):
                if task is not None and not task.done():
                    task.cancel()
            if proc is not None and getattr(proc, "returncode", None) is None:
                await self._terminate_process(proc, exit_task)
            leftovers = [task for task in (heartbeat_task, out_task, err_task, cancel_task, exit_task) if task is not None]
            if leftovers:
                await asyncio.gather(*leftovers, return_exceptions=True)
            run.finished.set()

    # ---------- 心跳 / 租约 / 上报 ----------

    async def _heartbeat_loop(self, run: _ActiveRun) -> None:
        claimed = run.claimed
        interval = float(self.config.heartbeat_interval)
        next_heartbeat = self._clock() + min(interval, float(claimed.lease_seconds) * 0.5)
        while not run.cancel_event.is_set():
            now = self._clock()
            if now >= run.lease_deadline:
                self._mark_stale(run, "lease_expired")
                return
            wait_until = min(next_heartbeat, run.lease_deadline)
            delay = max(0.0, wait_until - now)
            try:
                await asyncio.wait_for(run.cancel_event.wait(), timeout=delay)
                return
            except asyncio.TimeoutError:
                pass
            if run.cancel_event.is_set():
                return
            now = self._clock()
            if now >= run.lease_deadline:
                self._mark_stale(run, "lease_expired")
                return
            timeout = max(0.001, run.lease_deadline - now)
            try:
                reply = await asyncio.wait_for(
                    self._api.heartbeat(claimed.task_id, claimed.attempt, claimed.fence),
                    timeout=timeout,
                )
            except asyncio.TimeoutError:
                self._mark_stale(run, "lease_expired")
                return
            except StaleAttemptError as exc:
                self._mark_stale(run, "heartbeat_stale", exc.status)
                return
            except asyncio.CancelledError:
                raise
            except _TRANSPORT_ERRORS as exc:
                log.warning(
                    "worker task %s attempt %s heartbeat failed: %s",
                    claimed.task_id,
                    claimed.attempt,
                    type(exc).__name__,
                )
                remaining = run.lease_deadline - self._clock()
                if remaining <= 0:
                    self._mark_stale(run, "lease_expired")
                    return
                next_heartbeat = self._clock() + min(interval, max(remaining * 0.5, 0.001))
                continue
            if not isinstance(reply, HeartbeatReply):
                log.warning("worker task %s attempt %s invalid heartbeat reply", claimed.task_id, claimed.attempt)
                remaining = run.lease_deadline - self._clock()
                if remaining <= 0:
                    self._mark_stale(run, "lease_expired")
                    return
                next_heartbeat = self._clock() + min(interval, max(remaining * 0.5, 0.001))
                continue
            if reply.stale:
                self._mark_stale(run, "heartbeat_stale", reply.status)
                return
            if reply.cancel_requested:
                run.server_status = reply.status or "cancelled"
                self._request_cancel(run, "server_cancelled")
                return
            if _is_terminal_status(reply.status):
                self._mark_stale(run, "server_terminal", reply.status)
                return
            if reply.lease_seconds is not None:
                run.lease_deadline = self._clock() + float(reply.lease_seconds)
                next_heartbeat = self._clock() + min(interval, max(float(reply.lease_seconds) * 0.5, 0.001))
            else:
                remaining = run.lease_deadline - self._clock()
                if remaining <= 0:
                    self._mark_stale(run, "lease_expired")
                    return
                next_heartbeat = self._clock() + min(interval, max(remaining * 0.5, 0.001))

    def _mark_stale(self, run: _ActiveRun, reason: str, status: str | None = None) -> None:
        run.stale = True
        if not run.stale_reason:
            run.stale_reason = reason
        if status:
            run.server_status = status
        if not run.cancel_reason:
            run.cancel_reason = reason
        run.cancel_event.set()

    @staticmethod
    def _request_cancel(run: _ActiveRun, reason: str) -> None:
        if not run.cancel_reason:
            run.cancel_reason = reason
        run.cancel_event.set()

    def _fenced_outcome(self, run: _ActiveRun) -> TaskOutcome | None:
        claimed = run.claimed
        if run.stale or self._clock() >= run.lease_deadline:
            return TaskOutcome(claimed.task_id, claimed.attempt, run.server_status or "stale", True, session_id=None)
        return None

    @staticmethod
    def _stale_from_exception(run: _ActiveRun, exc: StaleAttemptError) -> TaskOutcome:
        return TaskOutcome(
            run.claimed.task_id,
            run.claimed.attempt,
            exc.status or run.server_status or "stale",
            True,
            session_id=None,
        )

    @staticmethod
    def _terminal_outcome(
        run: _ActiveRun,
        reply: Any,
        default_status: str,
        session_id: str | None,
    ) -> TaskOutcome:
        status = getattr(reply, "status", default_status)
        if not isinstance(status, str) or not status.strip():
            status = default_status
        stale = bool(getattr(reply, "stale", False))
        return TaskOutcome(run.claimed.task_id, run.claimed.attempt, status, stale, session_id=session_id)

    async def _report_progress(self, run: _ActiveRun, progress: Mapping[str, Any]) -> None:
        if run.stale or self._clock() >= run.lease_deadline:
            return
        claimed = run.claimed
        try:
            await self._api.progress(claimed.task_id, claimed.attempt, claimed.fence, progress)
        except StaleAttemptError as exc:
            self._mark_stale(run, "progress_stale", exc.status)
        except asyncio.CancelledError:
            raise
        except _TRANSPORT_ERRORS as exc:
            log.warning(
                "worker task %s attempt %s progress failed: %s",
                claimed.task_id,
                claimed.attempt,
                type(exc).__name__,
            )

    async def _report_complete(
        self,
        run: _ActiveRun,
        result: Mapping[str, Any],
        session_id: str | None,
    ) -> TaskOutcome:
        fenced = self._fenced_outcome(run)
        if fenced is not None:
            return fenced
        claimed = run.claimed
        try:
            reply = await self._api.complete(claimed.task_id, claimed.attempt, claimed.fence, result)
        except StaleAttemptError as exc:
            log.warning("worker task %s attempt %s complete fenced", claimed.task_id, claimed.attempt)
            return self._stale_from_exception(run, exc)
        except asyncio.CancelledError:
            raise
        except _TRANSPORT_ERRORS as exc:
            log.warning(
                "worker task %s attempt %s complete failed: %s",
                claimed.task_id,
                claimed.attempt,
                type(exc).__name__,
            )
            return await self._fail_unknown(run, "complete_transport_error")
        return self._terminal_outcome(run, reply, "completed", session_id)

    async def _fail_unknown(self, run: _ActiveRun, code: str) -> TaskOutcome:
        fenced = self._fenced_outcome(run)
        if fenced is not None:
            return fenced
        claimed = run.claimed
        try:
            reply = await self._api.fail(
                claimed.task_id,
                claimed.attempt,
                claimed.fence,
                {"outcome": "unknown", "code": code},
            )
        except StaleAttemptError as exc:
            return self._stale_from_exception(run, exc)
        except asyncio.CancelledError:
            raise
        except _TRANSPORT_ERRORS as exc:
            log.warning(
                "worker task %s attempt %s fail report failed: %s",
                claimed.task_id,
                claimed.attempt,
                type(exc).__name__,
            )
            return TaskOutcome(claimed.task_id, claimed.attempt, "unknown", False, session_id=None)
        return self._terminal_outcome(run, reply, "failed", session_id=None)

    async def _report_cancel(self, run: _ActiveRun, reason: str) -> TaskOutcome:
        fenced = self._fenced_outcome(run)
        if fenced is not None:
            return fenced
        claimed = run.claimed
        try:
            reply = await self._api.cancel(claimed.task_id, claimed.attempt, claimed.fence, reason)
        except StaleAttemptError as exc:
            return self._stale_from_exception(run, exc)
        except asyncio.CancelledError:
            raise
        except _TRANSPORT_ERRORS as exc:
            log.warning(
                "worker task %s attempt %s cancel report failed: %s",
                claimed.task_id,
                claimed.attempt,
                type(exc).__name__,
            )
            return TaskOutcome(claimed.task_id, claimed.attempt, "unknown", False, session_id=None)
        return self._terminal_outcome(run, reply, "cancelled", session_id=None)

    # ---------- 子进程 I/O / 终止 ----------

    @staticmethod
    async def _write_stdin(proc: Any, payload: bytes) -> None:
        stdin = getattr(proc, "stdin", None)
        if stdin is None:
            return
        try:
            stdin.write(payload)
            drain = getattr(stdin, "drain", None)
            if drain is not None:
                await drain()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            close = getattr(stdin, "close", None)
            if close is not None:
                try:
                    close()
                except OSError:
                    pass
            wait_closed = getattr(stdin, "wait_closed", None)
            if wait_closed is not None:
                try:
                    await wait_closed()
                except (BrokenPipeError, ConnectionResetError):
                    pass

    async def _read_stdout(self, proc: Any, task_id: str, attempt: int,
                           *, executor: str = EXECUTOR_DSH) -> _StreamResult:
        stream = getattr(proc, "stdout", None)
        if stream is None:
            return _StreamResult(session_id=None)
        session_id: str | None = None
        final_text = ""
        final_reason_kind: str | None = None
        has_final = False
        parse_error: str | None = None
        try:
            while True:
                raw = await stream.readline()
                if not raw:
                    break
                if isinstance(raw, (bytes, bytearray)):
                    try:
                        line = bytes(raw).decode("utf-8")
                    except UnicodeDecodeError:
                        parse_error = parse_error or "stdout_decode_error"
                        continue
                else:
                    line = str(raw)
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except (TypeError, ValueError):
                    parse_error = parse_error or "stdout_malformed"
                    continue
                if not isinstance(event, dict):
                    parse_error = parse_error or "stdout_malformed"
                    continue
                etype = event.get("type")
                if executor == EXECUTOR_CODEX:
                    if etype in ("thread.started", "thread.resumed", "session.created"):
                        sid = event.get("thread_id") or event.get("session_id") or event.get("id")
                        if isinstance(sid, str) and sid:
                            session_id = sid
                    elif etype == "item.completed":
                        item = event.get("item") if isinstance(event.get("item"), dict) else event
                        itype = item.get("type") if isinstance(item, dict) else None
                        if itype in ("agent_message", "assistant_message", "message"):
                            text = item.get("text")
                            if not isinstance(text, str) and isinstance(item.get("content"), list):
                                text = "".join(
                                    str(part.get("text") or "") for part in item["content"]
                                    if isinstance(part, dict) and isinstance(part.get("text"), str)
                                )
                            if isinstance(text, str):
                                final_text = text
                                has_final = True
                                final_reason_kind = "completed"
                    elif etype in ("final", "response.completed"):
                        has_final = True
                        text = event.get("text")
                        if isinstance(text, str):
                            final_text = text
                        final_reason_kind = "completed"
                    elif etype in ("agent_message", "assistant_message"):
                        text = event.get("text") or event.get("message")
                        if isinstance(text, str):
                            final_text = text
                            has_final = True
                            final_reason_kind = "completed"
                    elif etype in ("turn.failed", "error", "stream_error"):
                        parse_error = parse_error or "codex_turn_failed"
                        final_reason_kind = "failed"
                    elif etype == "turn.completed" and has_final:
                        final_reason_kind = "completed"
                    continue
                if etype == "session":
                    sid = event.get("sessionId")
                    if isinstance(sid, str) and sid:
                        session_id = sid
                elif etype == "final":
                    sid = event.get("sessionId")
                    if isinstance(sid, str) and sid:
                        session_id = sid
                    has_final = True
                    text = event.get("text")
                    final_text = text if isinstance(text, str) else ""
                    reason = event.get("reason")
                    if isinstance(reason, dict) and isinstance(reason.get("kind"), str):
                        final_reason_kind = reason["kind"]
                    else:
                        final_reason_kind = None
        except asyncio.CancelledError:
            raise
        except _PROCESS_IO_ERRORS as exc:
            log.warning("worker task %s attempt %s stdout read failed: %s", task_id, attempt, type(exc).__name__)
            return _StreamResult(session_id=session_id, error="stdout_read_error")
        return _StreamResult(
            session_id=session_id,
            final_text=final_text,
            final_reason_kind=final_reason_kind,
            has_final=has_final,
            error=parse_error,
        )

    @staticmethod
    async def _drain(stream: Any) -> None:
        if stream is None:
            return
        try:
            read = getattr(stream, "read", None)
            if read is not None:
                while await read(65536):
                    pass
                return
            readline = getattr(stream, "readline", None)
            if readline is not None:
                while await readline():
                    pass
        except asyncio.CancelledError:
            raise
        except _PROCESS_IO_ERRORS:
            # stderr 是诊断输出，绝不写日志（避免任务正文/敏感内容落日志）。
            return

    async def _collect_stream(self, task: asyncio.Task[Any] | None) -> _StreamResult:
        if task is None:
            return _StreamResult(session_id=None, error="stdout_missing")
        timeout = max(0.2, float(self.config.terminate_grace))
        try:
            result = await asyncio.wait_for(task, timeout=timeout)
        except asyncio.TimeoutError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            return _StreamResult(session_id=None, error="stdout_timeout")
        except asyncio.CancelledError:
            raise
        if not isinstance(result, _StreamResult):
            return _StreamResult(session_id=None, error="stdout_error")
        return result

    async def _terminate_process(self, proc: Any, wait_task: asyncio.Task[Any] | None) -> None:
        if getattr(proc, "returncode", None) is not None:
            return
        stop = getattr(proc, "stop", None)
        if callable(stop):
            await stop(float(self.config.terminate_grace))
            return
        terminate = getattr(proc, "terminate", None)
        if terminate is not None:
            try:
                terminate()
            except ProcessLookupError:
                return
            except OSError as exc:
                log.warning("worker child pid %s terminate failed: %s", getattr(proc, "pid", None), type(exc).__name__)
        try:
            if wait_task is not None:
                await asyncio.wait_for(asyncio.shield(wait_task), timeout=float(self.config.terminate_grace))
            else:
                await asyncio.wait_for(proc.wait(), timeout=float(self.config.terminate_grace))
            return
        except (asyncio.TimeoutError, TimeoutError):
            pass
        except asyncio.CancelledError:
            raise
        except _PROCESS_IO_ERRORS:
            pass
        if getattr(proc, "returncode", None) is not None:
            return
        kill = getattr(proc, "kill", None)
        if kill is not None:
            try:
                kill()
            except ProcessLookupError:
                return
            except OSError as exc:
                log.warning("worker child pid %s kill failed: %s", getattr(proc, "pid", None), type(exc).__name__)
        try:
            if wait_task is not None:
                await asyncio.wait_for(asyncio.shield(wait_task), timeout=max(1.0, float(self.config.terminate_grace)))
            else:
                await asyncio.wait_for(proc.wait(), timeout=max(1.0, float(self.config.terminate_grace)))
        except (asyncio.TimeoutError, TimeoutError):
            log.warning("worker child pid %s did not exit after kill", getattr(proc, "pid", None))
        except asyncio.CancelledError:
            raise
        except _PROCESS_IO_ERRORS:
            pass

    @staticmethod
    async def _stop_task(task: asyncio.Task[Any] | None) -> Any:
        if task is None:
            return None
        if not task.done():
            task.cancel()
        try:
            return await task
        except asyncio.CancelledError:
            return None
