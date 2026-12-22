# 一次性外部命令的统一跑法：起、等输出、超时 / 被取消时整组结束并等它退干净（M-06 审计出的缺口：超时只 kill 不 wait、取消时子进程留着）。
# 长驻进程（后台命令、浏览器、手机任务）不在这里，走 procs.py / 各自的登记。
# 用法：rc, out, err, out_path = await subproc.run(["systemctl", "--user", "stop", unit], 30, stderr=asyncio.subprocess.PIPE)
#   超时 → 整组结束后抛 asyncio.TimeoutError；被取消 → 整组结束后原样抛 CancelledError；起不来 → OSError 原样抛（调用方各自翻成自己的说法）。
#   输出：内存里最多留 output_cap 字节；调用方传了 out_dir 就把完整输出另写一份 <out_dir>/<编号>.log，out_path 指向它（没超就是 None）；不传 out_dir 就只截断。
# 长驻 / 流式读的子进程走 start()：返回句柄（pid、stdin / stdout / stderr 流、wait()、stop()），默认自成进程组；detach=True 的不等它，outlive=True 的还要活得比 Core 久。
# 同步线程里一次性跑的走 run_sync()：必须带超时，超时整组结束后抛 subprocess.TimeoutExpired；返回 subprocess.CompletedProcess。
# 停一个已经起来的异步进程只走 stop()：先请它停 → 等几秒 → 强杀整组（同步版是 oscompat.stop_tree，两者共用 oscompat 里的小函数）。
# 环境：三条通道（run / start / run_sync）都过 oscompat.child_env —— 默认只给安全基础变量白名单，不再整份继承 Core 的密钥（C5-11）；
#   要透传别的变量写 allow_vars=("NAME",)，或显式传 env={...}（执行器传密文真值走 oscompat.secret_env_scope，不经过这里的参数）。
from __future__ import annotations

import asyncio
import secrets
import subprocess
from pathlib import Path
from typing import Any

from ..base import oscompat

# 调用方要的常量和异常类从这里取，不用自己 import subprocess
PIPE, STDOUT, DEVNULL = subprocess.PIPE, subprocess.STDOUT, subprocess.DEVNULL
SubprocessError, TimeoutExpired, CalledProcessError = subprocess.SubprocessError, subprocess.TimeoutExpired, subprocess.CalledProcessError
CompletedProcess = subprocess.CompletedProcess

GRACE_S = oscompat.STOP_GRACE_S  # 礼貌停之后等这么久再强杀（键名 grace_s 以后进策略表）
OUTPUT_CAP = 262_144  # run 默认：输出在内存里最多留这么多字节
_CHUNK = 65536


async def stop(proc: "asyncio.subprocess.Process", grace_s: float = GRACE_S) -> bool:
    """停一个异步进程连同它的整组 / 整棵树：礼貌停（SIGTERM；Windows 不带 /F 的 taskkill）→ 等 grace_s 秒 → 强杀 → 再等最多 oscompat.KILL_WAIT_S 秒。
    返回是否确认全部退出；进程已经退出是空操作（True）。等待用 asyncio，不阻塞事件循环；等的时候被取消，先把整组强杀了再把取消原样抛出去。"""
    if proc.returncode is not None:
        oscompat.task_job_close(proc.pid)
        return True
    pid = proc.pid
    pids = await asyncio.to_thread(oscompat.tree_pids, pid)
    try:
        await asyncio.to_thread(oscompat.send_stop, pid, pids, False)
        if await _drained(proc, pids, grace_s):
            oscompat.task_job_close(pid)
            return True
    except BaseException:
        oscompat.send_stop(pid, pids, True)
        raise
    await asyncio.to_thread(oscompat.send_stop, pid, pids, True)
    gone = await _drained(proc, pids, oscompat.KILL_WAIT_S)
    if gone:
        oscompat.task_job_close(pid)
    return gone


async def _drained(proc: "asyncio.subprocess.Process", pids: list[int], secs: float) -> bool:
    """leader 退出、且它的后代也都不在了，算退干净。"""
    loop = asyncio.get_running_loop()
    end = loop.time() + secs
    try:
        await asyncio.wait_for(proc.wait(), secs)
    except asyncio.TimeoutError:
        return False
    rest = [p for p in pids if p != proc.pid]
    while await asyncio.to_thread(oscompat.running, rest):
        if loop.time() >= end:
            return False
        await asyncio.sleep(0.05)
    return True


class FileSink:
    """持有一个可选的输出文件 self._f，close 把它关掉（输出收集和后台命令输出文件共用这一份）。"""

    _f: Any = None

    def close(self) -> None:
        if self._f is not None:
            self._f.close()
            self._f = None


class _Sink(FileSink):
    """收一路输出：内存里最多留 cap 字节（None = 不限）；超出后若给了 out_dir，完整内容另存一份文件。"""

    def __init__(self, cap: int | None, out_dir: Path | None) -> None:
        self.buf = bytearray()
        self.cap = cap
        self.dir = Path(out_dir) if out_dir else None
        self.path: Path | None = None
        self._f: Any = None

    def feed(self, chunk: bytes) -> None:
        if self._f is not None:
            self._f.write(chunk)
            return
        if self.cap is None or len(self.buf) + len(chunk) <= self.cap:
            self.buf += chunk
            return
        take = self.cap - len(self.buf)
        if self.dir is not None:
            self.dir.mkdir(parents=True, exist_ok=True)
            self.path = self.dir / f"{secrets.token_hex(6)}.log"
            self._f = self.path.open("wb")
            self._f.write(bytes(self.buf) + chunk)
        self.buf += chunk[:take]


async def _pump(stream: "asyncio.StreamReader | None", sink: _Sink) -> None:
    if stream is None:
        return
    while chunk := await stream.read(_CHUNK):
        sink.feed(chunk)


async def run(argv: list[str], timeout: float | None, *, stderr: Any = asyncio.subprocess.STDOUT, output_cap: int | None = OUTPUT_CAP,
              out_dir: Path | None = None, allow_vars: "tuple[str, ...] | list[str]" = (), **kw: Any) -> tuple[int, bytes, bytes, Path | None]:
    """跑 argv（不经 shell，stdin 默认接空），等到退出或 timeout 秒（None = 不限）：返回 (退出码, stdout, stderr, 输出文件)。
    stderr 合并到 stdout 或丢弃时第三项是空；stdout 超过 output_cap 且传了 out_dir 时第四项是存着完整 stdout 的文件，否则是 None；stderr 超过 output_cap 只截断。
    环境：**每条命令都过 oscompat.child_env**（安全基础变量白名单，C5-11）——不传 env 时子进程不再继承 Core 的密钥；
    要透传名单外的变量写 allow_vars=("NAME",)，或显式传 env={...}。"""
    kw.setdefault("stdin", asyncio.subprocess.DEVNULL)
    kw["env"] = oscompat.child_env(kw.get("env"), allow_vars=allow_vars)
    proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.PIPE, stderr=stderr, **_flags(kw), **kw)
    oscompat.task_job(proc.pid)  # Windows：放进自己的子作业，停的时候整棵树一次杀；别处是空操作
    out, err = _Sink(output_cap, out_dir), _Sink(output_cap, None)

    async def collect() -> None:
        await asyncio.gather(_pump(proc.stdout, out), _pump(proc.stderr, err), proc.wait())

    try:
        await asyncio.wait_for(collect(), timeout)
    except BaseException:  # 超时、被取消、其他错：子进程不能留在后面
        await stop(proc)
        raise
    finally:
        oscompat.task_job_close(proc.pid)
        out.close()
    return proc.returncode or 0, bytes(out.buf), bytes(err.buf), out.path


def _flags(kw: dict, outlive: bool = False) -> dict:
    """进程组参数（detach_kwargs）合上调用方另带的 creationflags（如 oscompat.low_priority_kwargs() / no_window_kwargs() 的内容）；kw 里的 creationflags 被取走。"""
    flags = oscompat.detach_kwargs(outlive=outlive)
    extra = kw.pop("creationflags", 0)
    if extra:
        flags["creationflags"] = flags.get("creationflags", 0) | extra
    return flags


class Handle:
    """start() 起来的长驻子进程。"""

    def __init__(self, proc: "asyncio.subprocess.Process", detached: bool) -> None:
        self.proc = proc
        self.detached = detached

    @property
    def pid(self) -> int:
        return self.proc.pid

    @property
    def returncode(self) -> int | None:
        return self.proc.returncode

    @property
    def stdin(self) -> "asyncio.StreamWriter | None":
        return self.proc.stdin

    @property
    def stdout(self) -> "asyncio.StreamReader | None":
        return self.proc.stdout

    @property
    def stderr(self) -> "asyncio.StreamReader | None":
        return self.proc.stderr

    async def wait(self) -> int:
        return await self.proc.wait()

    async def stop(self, grace_s: float = GRACE_S) -> bool:
        return await stop(self.proc, grace_s)


async def start(argv: list[str], *, cwd: Any = None, env: dict | None = None, stdin: Any = None, stdout: Any = None, stderr: Any = None,
                detach: bool = False, outlive: bool = False, allow_vars: "tuple[str, ...] | list[str]" = (), allow_secrets: bool | None = None,  # allow_secrets 默认 None = 脱手的进程不给密文真值（比 True 更严，A3 新参数，category=stricter-default，登记在 ops/ci/sensitive_default_baseline.json）
                **kw: Any) -> Handle:
    """起一个长驻子进程（不经 shell），自成进程组，返回句柄；起不来 OSError 原样抛。
    detach=True：调用方不等它，句柄丢了也由事件循环收尸（不留僵尸）；outlive=True：Windows 上脱离 Core 的作业，Core 退出它还活着（本机引擎、自更新安装器）。
    stdin / stdout / stderr 不给就继承；要读输出传 subproc.PIPE，要写文件传文件对象。额外的 kw 原样给 create_subprocess_exec（如 oscompat.low_priority_kwargs() 的内容）。
    环境同 run()：白名单 + allow_vars + 显式 env，不传就**不继承** Core 的密钥。
    allow_secrets：默认 None = 脱手的（detach / outlive）**不给密文真值**——分离出去的长驻进程活得比这次调用久，租约撤不掉它（A3）；
    确实要真值就显式写 allow_secrets=True（只在前台一次性命令上这么做）。"""
    flags = _flags(kw, outlive)
    give = (not (detach or outlive)) if allow_secrets is None else bool(allow_secrets)
    proc = await asyncio.create_subprocess_exec(*argv, cwd=None if cwd is None else str(cwd),
                                                env=oscompat.child_env(env, allow_vars=allow_vars, allow_secrets=give),
                                                stdin=stdin, stdout=stdout, stderr=stderr, **flags, **kw)
    if detach:
        asyncio.get_running_loop().create_task(_reap(proc))
    return Handle(proc, detach)


async def _reap(proc: "asyncio.subprocess.Process") -> None:
    await proc.wait()


def _spawn_sync(argv: list[str], *, stdin: Any, stdout: Any, stderr: Any, allow_vars: "tuple[str, ...] | list[str]",
                cwd: Any = None, env: dict | None = None, **kw: Any) -> "subprocess.Popen":
    """同步起进程的唯一一处：run_sync（一次跑完、把全文收下来）与 open_stream（把句柄交出去流式读）都从这里起。
    环境照 run() 的白名单走（不继承 Core 的密钥）；进程组参数由 _flags 合上调用方另带的 creationflags。"""
    return subprocess.Popen(argv, cwd=None if cwd is None else str(cwd), env=oscompat.child_env(env, allow_vars=allow_vars),
                            stdin=stdin, stdout=stdout, stderr=stderr, **_flags(kw), **kw)


def open_stream(argv: list[str], *, allow_vars: "tuple[str, ...] | list[str]", cwd: Any = None, env: dict | None = None,
                **kw: Any) -> "subprocess.Popen":
    """同步起一个**流式**子进程，把句柄交给调用方自己边读边用（stdout=PIPE、stdin 接空、stderr 丢掉），返回 Popen：read / close 归调用方。
    只给「得先拿到句柄再按偏移读、整份进内存会炸」的场合（git cat-file 读历史版本里的大文件，见 store/workspace.py 的 open_blob）：
    run / run_sync 都要等进程跑完、把输出整份收下来，做不了流式。环境照 run()/run_sync() 的白名单走，不继承 Core 的密钥。
    收尾：调用方关句柄时按 oscompat.stop_tree 停（含整棵树），别自己 kill()。
    allow_vars 必填（同 oscompat.child_env 的口径）：白名单由调用方明写，不靠「缺省就是空」的默契。"""
    return _spawn_sync(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                       cwd=cwd, env=env, allow_vars=allow_vars, **kw)


def run_sync(argv: list[str], *, timeout: float, cwd: Any = None, env: dict | None = None, input: "str | bytes | None" = None, check: bool = False,
             text: bool = False, stderr: Any = subprocess.PIPE, allow_vars: "tuple[str, ...] | list[str]" = (), **kw: Any) -> "subprocess.CompletedProcess":
    """同步版的一次性执行，给工作线程里和启动前用：必须带超时；超时 / 被打断都整组结束（oscompat.stop_tree）再抛 subprocess.TimeoutExpired。
    stdin 默认接空（给了 input 就写进去）；stdout 总是收下来，stderr 默认也收（可传 subproc.STDOUT / subproc.DEVNULL）。check=True 非 0 退出码抛 CalledProcessError。
    text=True：输出按文本（utf-8，坏字节替换）解码。起不来 OSError 原样抛。
    环境同 run()：白名单 + allow_vars + 显式 env，不传就**不继承** Core 的密钥。"""
    p = _spawn_sync(argv, stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=stderr, cwd=cwd, env=env, allow_vars=allow_vars, **kw)
    # 按 utf-8 + surrogateescape 编：Linux 上可以有非 UTF-8 的文件名（ext4 只认字节），os 层把它们解码成代理字符
    # （os.fsdecode），再喂给 git（check-ignore --stdin / index-info）时必须还原成本来的字节，否则
    # UnicodeEncodeError: surrogates not allowed 会把「记一版」整条链路打断。正常文本编出来的字节一字不差。
    data = input.encode("utf-8", "surrogateescape") if isinstance(input, str) else input
    try:
        out, err = p.communicate(data, timeout=timeout)
    except BaseException as e:  # 超时、被打断：子进程不能留在后面
        oscompat.stop_tree(p.pid)
        try:
            p.communicate(timeout=oscompat.KILL_WAIT_S)
        except Exception:  # noqa: BLE001  收不干净也不挡着原来的错
            pass
        if isinstance(e, subprocess.TimeoutExpired):
            raise subprocess.TimeoutExpired(argv, timeout) from None
        raise
    if text:
        out = out.decode("utf-8", "replace") if out is not None else None
        err = err.decode("utf-8", "replace") if err is not None else None
    rc = p.returncode
    if check and rc:
        raise subprocess.CalledProcessError(rc, argv, out, err)
    return subprocess.CompletedProcess(argv, rc, out, err)
