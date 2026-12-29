# 跨平台小工具：Core 里只有 POSIX 才有、或在 Windows 上行为不同的系统调用都走这里，别处不直接写 if windows。
# tests/test_windows_compat_scan.py 静态扫描 core/src：别的文件直接用 add_signal_handler、fork、fcntl、getuid、killpg、SIGKILL、start_new_session、
# preexec_fn、os.chmod、os.kill(pid, 0) 这类调用，或文本读写不写 encoding，用例就失败。设计见 docs/design/windows-core.md。
# Mac / Linux 上每个函数的行为和原来直接调用一样；Windows 上换成能达到同样目的的写法。
from __future__ import annotations

import contextlib
import contextvars
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

WINDOWS = sys.platform == "win32"
SIGKILL = getattr(signal, "SIGKILL", signal.SIGTERM)
_NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)  # 只有 Windows 上的 subprocess 有这几个常量；别处为 0
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_BREAKAWAY = 0x01000000  # CREATE_BREAKAWAY_FROM_JOB：新进程不进父进程所在的作业（subprocess 模块没有这个常量）
_BELOW_NORMAL = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)  # Windows 没有 SIGKILL；os.kill 在 Windows 上任何信号都是 TerminateProcess
TASKKILL_TIMEOUT_S = 5.0  # Windows 上 taskkill 最多等这么久，不让停进程本身卡住调用方
BUSY_WAIT_S = 2.0  # Windows 上目标文件被别的进程（杀毒、索引、正在读它的命令行）短暂占着时，改名 / 删除重试这么久
_ILLEGAL = set('<>:"/\\|?*') | {chr(c) for c in range(32)}
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


# ---------- 文件 ----------

def _retry(op: Callable[[], None], wait_s: float) -> None:
    """Windows：别的进程开着文件且没给删除共享时，改名 / 删除报 PermissionError（WinError 5 / 32），一般几十毫秒就放开，重试到 wait_s。"""
    if not WINDOWS:
        op()
        return
    end = time.monotonic() + wait_s
    delay = 0.02
    while True:
        try:
            op()
            return
        except PermissionError:
            if time.monotonic() >= end:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 0.25)


def replace(src, dst, wait_s: float = BUSY_WAIT_S) -> None:
    """os.replace；Windows 上目标被占用时短暂重试。"""
    _retry(lambda: os.replace(src, dst), wait_s)


def remove(path, missing_ok: bool = True, wait_s: float = BUSY_WAIT_S) -> None:
    """删文件；Windows 上被占用时短暂重试。"""
    def op() -> None:
        try:
            os.remove(path)
        except FileNotFoundError:
            if not missing_ok:
                raise
    _retry(op, wait_s)


def _clear_readonly(func, path, exc) -> None:
    if not isinstance(exc, PermissionError):
        raise exc
    os.chmod(path, stat.S_IWRITE)
    func(path)


def rmtree(path, ignore_errors: bool = False, wait_s: float = BUSY_WAIT_S) -> None:
    """shutil.rmtree；Windows 上 git 的对象 / 包文件是只读的，普通 rmtree 删不掉（ignore_errors=True 时静默留下，用户要求删除的内容还在版本库里），
    这里先去掉只读位再删，被别的进程短暂占着时重试。"""
    if not WINDOWS:
        shutil.rmtree(path, ignore_errors=ignore_errors)
        return
    try:
        _retry(lambda: shutil.rmtree(path, onexc=_clear_readonly), wait_s)
    except OSError:
        if not ignore_errors:
            raise


_REPARSE = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT：软链、目录联接


def _linked(st: os.stat_result) -> bool:
    return bool(getattr(st, "st_file_attributes", 0) & _REPARSE)


def walk_files(root):
    """root 下的目录逐级往下走、不跟软链，每个目录给 (句柄, 子目录名列表, 文件名列表)；调用方原地改子目录名列表来剪枝。
    POSIX 的句柄是钉住这个目录的 fd（走完之后把中间目录换成软链也带不出 root 外的文件，open_in 用它打开）；Windows 没有目录 fd，句柄就是目录路径，
    软链 / 联接点（Windows 上建它们要权限）当作不是目录也不是普通文件，不进 dirs、不进 files。"""
    if not WINDOWS:
        for d, dirs, files, dfd in os.fwalk(root, follow_symlinks=False):
            yield dfd, d, dirs, files
        return
    for d, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [n for n in dirs if not _linked(os.lstat(os.path.join(d, n)))]
        yield d, d, dirs, [n for n in files if not _linked(os.lstat(os.path.join(d, n)))]


def open_in(handle, name: str) -> int:
    """打开 walk_files 给的目录句柄下的一个文件：不跟软链、不会因为没人在写的 FIFO 而卡住（POSIX）。失败抛 OSError。"""
    if not WINDOWS:
        return os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=handle)
    return open_nofollow(os.path.join(handle, name))


def open_nofollow(path) -> int:
    """按路径只读打开、最后一级是软链就拒绝。"""
    if not WINDOWS:
        return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    if _linked(os.lstat(path)):
        raise OSError(f"{path} 是链接")
    return os.open(path, os.O_RDONLY | os.O_BINARY)


def write_atomic(p, data: str | bytes, suffix: str = ".tmp", mode: int | None = None) -> None:
    """先写同目录的临时文件并刷到盘，再整体换上：磁盘满、进程被杀、断电时旧文件原样留着，不会变成空的或半截。
    写和 fsync 用同一个可写句柄（Windows 上对只读句柄 fsync 报 EBADF）；str 按 UTF-8 原样写字节，不做换行转换。
    mode 给了就在换上之前设好权限位（Windows 上见 chmod）。"""
    p = Path(p)
    fd, tmp = tempfile.mkstemp(prefix=f".{p.name}.", suffix=suffix, dir=p.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data.encode("utf-8") if isinstance(data, str) else data)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            chmod(tmp, mode)
        replace(tmp, p)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def chmod(path, mode: int) -> None:
    """设权限位。Windows 只有「只读」一位：用户目录的 ACL 本来只给本人；去掉写位只会让之后的替换、删除失败，所以不动。"""
    if WINDOWS:
        return
    os.chmod(path, mode)


def lock_nb(fd: int) -> bool:
    """对已打开的 fd 加排他锁，不等待：拿到 True，别的进程占着 False，其余错误（文件系统不支持锁等）照原样抛 OSError。
    进程退出（含被硬杀）时系统释放。POSIX 用 flock 锁整个文件；Windows 用 msvcrt 锁第 0 个字节（锁文件只当锁用，不读写内容）。"""
    if WINDOWS:
        import errno
        import msvcrt

        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError as e:
            if e.errno in (errno.EACCES, errno.EDEADLK):
                return False
            raise
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def unlock(fd: int) -> None:
    try:
        if WINDOWS:
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


def posix(rel) -> str:
    """路径统一成正斜杠、去掉开头的 `./`：Windows 上 `\\` 也归一，检查点 / 账本才跨平台可读。"""
    s = str(rel or "").replace("\\", "/").strip()
    while s.startswith("./"):
        s = s[2:]
    return s


def safe_id(value) -> str:
    """归档文件名 / 锚点里只留安全字符（正常 id 原样）。与 safe_filename 的分工：这一支不处理 Windows 保留名，
    按归档命名约定保留 `:`（`safe_filename` 是给用户可见文件名用的，那套会换掉 `:`）。"""
    return re.sub(r"[^A-Za-z0-9_.:-]", "_", str(value or "unknown")) or "unknown"


def safe_filename(name: str, repl: str = "_") -> str:
    """把一段文字变成在本机能用的文件名（不含目录）。POSIX 只换掉 / 和 NUL；Windows 还换掉 <>:"\\|?* 和控制字符、
    去掉结尾的点和空格、避开 CON / NUL / COM1 这类保留名。"""
    if not WINDOWS:
        s = name.replace("/", repl).replace("\0", repl)
        return s if s not in ("", ".", "..") else repl
    s = "".join(repl if c in _ILLEGAL else c for c in name).rstrip(" .")
    if not s:
        return repl
    if s.split(".")[0].upper() in _RESERVED:
        s = repl + s
    return s


# ---------- 进程 ----------

def current_uid() -> int | None:
    """当前用户的 uid；Windows 上没有 uid 返回 None（别处不要直接用 os.getuid）。"""
    return os.getuid() if hasattr(os, "getuid") else None


def user_key() -> str:
    """当前用户的稳定标识，拼临时目录名、按用户分开的路径用：POSIX 是 uid，Windows 是用户名（去掉文件名非法字符）。"""
    if hasattr(os, "getuid"):
        return str(os.getuid())
    import getpass

    try:
        return safe_filename(getpass.getuser()) or "user"
    except Exception:  # noqa: BLE001  没有用户名环境变量
        return "user"


def detach_kwargs(outlive: bool = False) -> dict:
    """subprocess.Popen 的参数：子进程自成一组，之后 kill_tree 能整组结束；不跟着 Core 的 Ctrl+C 一起停。
    POSIX：新会话（start_new_session）；Windows：新进程组 + 不弹控制台窗口（Core 在后台没有控制台）。
    outlive=True：这个进程要比 Core 活得久（本机引擎及其安装器、自更新安装器、接班的 Core、卸载清理）。Windows 上再带 CREATE_BREAKAWAY_FROM_JOB，
    不进 Core 的总作业（core_job_init），Core 退出 / 崩溃时不被系统带走；总作业没建起来时不带（外层作业不允许脱离时带了反而起不来）。POSIX 上无此参数的效果。"""
    if WINDOWS:
        return {"creationflags": _NEW_GROUP | _NO_WINDOW | (_BREAKAWAY if outlive and _core_job_state != "failed" else 0)}
    return {"start_new_session": True}


def no_window_kwargs() -> dict:
    """只要求 Windows 上不弹控制台窗口（不另开进程组）；POSIX 为空。"""
    return {"creationflags": _NO_WINDOW} if WINDOWS else {}


def low_priority_kwargs() -> dict:
    """后台下载、安装这类子进程降低优先级：POSIX nice 10，Windows BELOW_NORMAL_PRIORITY_CLASS。"""
    if WINDOWS:
        return {"creationflags": _BELOW_NORMAL | _NO_WINDOW}
    return {"preexec_fn": lambda: os.nice(10)}


def pid_alive(pid: int) -> bool:
    """进程还在不在。POSIX 用 kill(pid, 0)；Windows 上 os.kill(pid, 0) 会直接结束那个进程，改查进程的退出码。"""
    if not pid or pid <= 0:
        return False
    if not WINDOWS:
        try:
            os.kill(pid, 0)
            return True
        except PermissionError:  # 进程在，属于别的用户
            return True
        except OSError:
            return False
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED：进程在，只是没权限查
    try:
        code = wintypes.DWORD()
        return bool(k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def _parent_map() -> dict[int, list[int]]:
    """{父 pid: [子 pid…]}。POSIX 读一次 ps；Windows 用 Toolhelp 快照（没有 ps）。读不到返回空。"""
    kids: dict[int, list[int]] = {}
    if WINDOWS:
        import ctypes
        from ctypes import wintypes

        class Entry(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                        ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                        ("szExeFile", ctypes.c_wchar * 260)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == wintypes.HANDLE(-1).value:
            return kids
        try:
            e = Entry()
            e.dwSize = ctypes.sizeof(Entry)
            ok = k32.Process32FirstW(snap, ctypes.byref(e))
            while ok:
                kids.setdefault(int(e.th32ParentProcessID), []).append(int(e.th32ProcessID))
                ok = k32.Process32NextW(snap, ctypes.byref(e))
        finally:
            k32.CloseHandle(snap)
        return kids
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, timeout=5, encoding="utf-8", errors="replace").stdout
    except (OSError, subprocess.SubprocessError):
        return kids
    for line in out.splitlines():
        p = line.split()
        if len(p) == 2 and p[0].isdigit() and p[1].isdigit():
            kids.setdefault(int(p[1]), []).append(int(p[0]))
    return kids


def descendants(roots) -> list[int]:
    """roots 的全部后代 pid（不含 roots 自己）。先列完再杀：父进程没了以后孩子会被收养，就找不到了。"""
    roots = [int(r) for r in roots]
    if not roots:
        return []
    kids = _parent_map()
    found, todo = [], list(roots)
    while todo:
        for k in kids.get(todo.pop(), []):
            if k not in found and k not in roots:
                found.append(k)
                todo.append(k)
    return found


def group_leader(pid: int) -> bool:
    """pid 是不是自己那一组的组长（detach_kwargs 起的子进程是）。Windows 没有进程组号可查，返回 False。"""
    if WINDOWS:
        return False
    try:
        return os.getpgid(pid) == pid
    except OSError:
        return False


def kill(pid: int) -> bool:
    """立即结束一个进程（不含它的子进程）。返回是否发出去了。"""
    try:
        os.kill(int(pid), SIGKILL)
        return True
    except OSError:
        return False


# ---------- Windows 作业对象 ----------
# Core 启动时建一个总作业（KILL_ON_JOB_CLOSE）把自己放进去：之后它起的进程默认继承，Core 退出或被强杀时系统自动杀掉全部后代，不靠按父子关系找。
# 每个任务（后台命令、一次性命令）再放进自己的子作业（嵌套作业，Windows 8 起），停任务时 TerminateJobObject 一次杀整棵树。非 Windows 上全是空操作。
# 只用 ctypes；ctypes.windll 只在 WINDOWS 分支里碰。
_JOB_KILL_ON_CLOSE = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
_JOB_BREAKAWAY_OK = 0x0800  # JOB_OBJECT_LIMIT_BREAKAWAY_OK
_JOB_EXT_LIMIT_CLASS = 9  # JobObjectExtendedLimitInformation
_core_job = None  # 总作业句柄：进程活着就不关、不可继承
_core_job_state = "none"  # none / ok / failed
_task_jobs: dict[int, object] = {}  # pid → 子作业句柄
_task_jobs_lock = threading.Lock()
_k32_cache = None


def _k32():
    """kernel32，带上 64 位下必须的参数类型（句柄默认按 int 传会被截断）。"""
    global _k32_cache
    if _k32_cache is None:
        import ctypes
        from ctypes import wintypes

        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k.SetInformationJobObject.restype = wintypes.BOOL
        k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k.AssignProcessToJobObject.restype = wintypes.BOOL
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k.TerminateJobObject.restype = wintypes.BOOL
        k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k.OpenProcess.restype = wintypes.HANDLE
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.GetCurrentProcess.restype = wintypes.HANDLE
        k.GetCurrentProcess.argtypes = []
        k.CloseHandle.restype = wintypes.BOOL
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        _k32_cache = k
    return _k32_cache


def _make_job(flags: int):
    """建一个作业并设限制标志；返回 (句柄, 错误码)，失败句柄为 None。"""
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t), ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD), ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class IoCounters(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOps", "WriteOps", "OtherOps", "ReadBytes", "WriteBytes", "OtherBytes")]

    class Ext(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("Io", IoCounters), ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k = _k32()
    job = k.CreateJobObjectW(None, None)
    if not job:
        return None, ctypes.get_last_error()
    info = Ext()
    info.Basic.LimitFlags = flags
    if not k.SetInformationJobObject(job, _JOB_EXT_LIMIT_CLASS, ctypes.byref(info), ctypes.sizeof(info)):
        err = ctypes.get_last_error()
        k.CloseHandle(job)
        return None, err
    return job, 0


def _assign(job, pid: int | None) -> int:
    """把进程（pid=None 是自己）放进作业；返回 0 或错误码。"""
    import ctypes

    k = _k32()
    if pid is None:
        return 0 if k.AssignProcessToJobObject(job, k.GetCurrentProcess()) else ctypes.get_last_error()
    h = k.OpenProcess(0x0101, False, int(pid))  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
    if not h:
        return ctypes.get_last_error()
    try:
        return 0 if k.AssignProcessToJobObject(job, h) else ctypes.get_last_error()
    finally:
        k.CloseHandle(h)


def limit_core_malloc_arenas() -> None:
    """多核 Linux 上让网关的工作线程复用堆，避免各自长期保留读库和拼提示词的峰值。"""
    if sys.platform != "linux" or "MALLOC_ARENA_MAX" in os.environ or "glibc.malloc.arena_max=" in os.environ.get("GLIBC_TUNABLES", ""):
        return
    import ctypes

    libc = ctypes.CDLL(None)
    if not hasattr(libc, "gnu_get_libc_version"):
        return
    # glibc malloc.h 的 M_ARENA_MAX。主堆和工作线程共用的第二个堆，不限制线程数或可分配字节数。
    if libc.mallopt(-8, 2) != 1:
        import logging

        logging.getLogger("pam.oscompat").warning("glibc 未接受 Core 的内存分配区上限")


def core_job_init() -> bool:
    """Core（serve / daemon）启动时调一次：建总作业并把自己放进去。成功返回 True；非 Windows、已建过返回 False / True 不重复建。
    失败（外层作业不允许嵌套、接口报错）不抛：记 warning 写明错误码，返回 False，之后停进程退回 taskkill。"""
    global _core_job, _core_job_state
    if not WINDOWS:
        return False
    if _core_job is not None:
        return True
    import logging

    try:
        job, err = _make_job(_JOB_KILL_ON_CLOSE | _JOB_BREAKAWAY_OK)
        if job is not None:
            err = _assign(job, None)
            if err:
                _k32().CloseHandle(job)
                job = None
    except Exception as e:  # noqa: BLE001  ctypes 层面的任何问题都不能挡启动
        job, err = None, repr(e)
    if job is None:
        _core_job_state = "failed"
        logging.getLogger("pam.oscompat").warning("Windows 作业对象没建起来（错误 %s）：退出时靠 taskkill 按父子关系收进程", err)
        return False
    _core_job, _core_job_state = job, "ok"
    return True


def task_job(pid: int):
    """给刚起的子进程建子作业（嵌套作业）并放进去，句柄记在 pid 下，之后 kill_tree / stop_tree 用 TerminateJobObject。
    起完才能放进去：子进程在这之前派生的孙进程不在子作业里（仍在 Core 总作业里）。非 Windows、建不起来返回 None（停进程退回 taskkill）。"""
    if not WINDOWS or not pid or int(pid) <= 0:
        return None
    try:
        job, _err = _make_job(0)
        if job is None:
            return None
        if _assign(job, int(pid)):
            _k32().CloseHandle(job)
            return None
    except Exception:  # noqa: BLE001
        return None
    with _task_jobs_lock:
        old = _task_jobs.pop(int(pid), None)
        _task_jobs[int(pid)] = job
    if old is not None:
        _k32().CloseHandle(old)
    return job


def task_job_close(pid: int) -> None:
    """任务结束后放掉子作业句柄（不杀进程：子作业没设 KILL_ON_JOB_CLOSE）。"""
    if not WINDOWS:
        return
    with _task_jobs_lock:
        job = _task_jobs.pop(int(pid), None)
    if job is not None:
        _k32().CloseHandle(job)


def _terminate_task_job(pid: int) -> bool:
    """用子作业结束整棵树；没有子作业或失败返回 False。"""
    with _task_jobs_lock:
        job = _task_jobs.get(int(pid))
    if job is None:
        return False
    try:
        return bool(_k32().TerminateJobObject(job, 1))
    except Exception:  # noqa: BLE001
        return False


def kill_tree(pid: int, force: bool = True) -> bool:
    """结束 detach_kwargs 起的子进程和它派生的整组 / 整棵树。force=False 时先礼貌地停（POSIX SIGTERM；Windows 不带 /F 的 taskkill）。
    返回是否发出去了（进程已不在返回 False）。Windows 强杀：有 task_job 子作业就 TerminateJobObject；没有（总作业 / 子作业没建起来）时回退 taskkill，最多等 TASKKILL_TIMEOUT_S 秒。"""
    pid = int(pid)
    if WINDOWS:
        if force and _terminate_task_job(pid):  # 有子作业：一次杀整棵树（不看父子关系）
            return True
        try:  # 回退：没有子作业（总作业没建起来、建子作业失败、礼貌停）
            r = subprocess.run(["taskkill", "/PID", str(pid), "/T", *(["/F"] if force else [])],
                               capture_output=True, timeout=TASKKILL_TIMEOUT_S, **no_window_kwargs())
        except subprocess.TimeoutExpired:
            return False
        return r.returncode == 0
    sig = SIGKILL if force else signal.SIGTERM
    try:
        os.killpg(pid, sig)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        try:
            os.kill(pid, sig)
            return True
        except OSError:
            return False


# ---------- 统一的停进程：先请它停 → 等几秒 → 强杀整组 ----------
# 全仓停一个进程只走这一处：同步用 stop_tree，协程用 subproc.stop（两者共用下面这几个小函数）。
# 与 shutdown.kill_tree(roots) 的分工：那个是 Core 关停时的兜底强杀（不等、不礼貌，按后代列表逐个 SIGKILL），不是「停一个任务」。
STOP_GRACE_S = 1.0  # 礼貌停之后等这么久；之后强杀（键名 grace_s 以后进策略表）
KILL_WAIT_S = 5.0  # 强杀之后最多再等这么久确认退出


def _is_zombie(pid: int) -> bool:
    """POSIX：进程已死但还没被父进程收走（pid_alive 对它仍为真）。Linux 读 /proc，别处问 ps。"""
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as f:
            return f.read().rpartition(")")[2].split()[:1] == ["Z"]
    except OSError:
        pass
    try:
        out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, timeout=5, encoding="utf-8", errors="replace").stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return out.strip().startswith("Z")


def _stoppable(pid) -> bool:
    """能当「要停的进程」的 pid：不是 0（kill(0) 是给自己整个进程组发信号）、不是 1（init）、不是自己。0 / 负数 / None 一律当「没有这个进程」，绝不往下走——
    descendants([0]) 会列出整台机器的进程。"""
    try:
        return int(pid) > 1 and int(pid) != os.getpid()
    except (TypeError, ValueError):
        return False


def tree_pids(pid: int) -> list[int]:
    """[pid, 它的全部后代…]。先列完再停：父进程没了以后孩子会被收养，就找不到了。pid 不是可停的进程（0、1、自己）返回空。"""
    return [int(pid), *descendants([pid])] if _stoppable(pid) else []


def running(pids) -> list[int]:
    """pids 里还在跑的（已死未收的僵尸不算）。"""
    return [p for p in pids if pid_alive(p) and (WINDOWS or not _is_zombie(p))]


def send_stop(pid: int, pids, force: bool) -> None:
    """给 pid 那一组 / 那棵树发停止（force=False 礼貌，True 强杀），再逐个补给 pids（后代里自立门户的）。组长才有整组；不是组长就只靠逐个。"""
    if not _stoppable(pid):
        return
    pid = int(pid)
    if WINDOWS:
        kill_tree(pid, force)
        return
    sig = SIGKILL if force else signal.SIGTERM
    if group_leader(pid):
        try:
            os.killpg(pid, sig)
        except OSError:
            pass
    for p in pids:
        if not _stoppable(p):
            continue
        try:
            os.kill(int(p), sig)
        except OSError:
            pass


def stop_tree(pid: int, grace_s: float = STOP_GRACE_S) -> bool:
    """同步地停一个进程连同它的整组 / 整棵树：礼貌停（POSIX SIGTERM；Windows 不带 /F 的 taskkill）→ 等 grace_s 秒 → 强杀（SIGKILL / taskkill /F）
    → 再等最多 KILL_WAIT_S 秒。返回是否确认全部退出；进程本来就不在是空操作，返回 True。"""
    return stop_trees([pid], grace_s)


def stop_trees(roots, grace_s: float = STOP_GRACE_S) -> bool:
    """同时停好几个进程树：一起礼貌停、共用同一段宽限、再一起强杀（关停时用，不让 N 个进程排队各等一轮宽限）。语义同 stop_tree。"""
    roots = [int(r) for r in roots if _stoppable(r)]
    if not roots:
        return True
    pids = list(dict.fromkeys([*roots, *descendants(roots)]))  # 先列完再停
    if not running(pids):
        return True
    for force, secs in ((False, grace_s), (True, KILL_WAIT_S)):
        for i, r in enumerate(roots):
            send_stop(r, pids if i == 0 else [], force)
        if _wait_gone(pids, secs):
            for r in roots:
                task_job_close(r)
            return True
    return False


def _wait_gone(pids, secs: float) -> bool:
    end = time.monotonic() + max(0.0, secs)
    while running(pids):
        if time.monotonic() >= end:
            return False
        time.sleep(0.05)
    return True


# ---------- 信号与标准输出 ----------

def on_stop_signal(loop, callback: Callable[[], None]) -> None:
    """收到停止请求（Ctrl+C、服务管理器的停止）时在事件循环里调 callback。
    POSIX：loop.add_signal_handler(SIGINT / SIGTERM)。Windows 的事件循环不支持 add_signal_handler：用 signal.signal 接 SIGINT、
    SIGBREAK（控制台的 Ctrl+Break / 关闭）和 SIGTERM，再转回事件循环（ProactorEventLoop 用 wakeup fd，收到信号会醒）。
    Windows 上外部 taskkill /F 是直接结束，不经过这里；数据目录锁随进程释放，下次启动照常恢复。"""
    if not WINDOWS:
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, callback)
        return

    def handler(_signum, _frame) -> None:
        loop.call_soon_threadsafe(callback)

    for name in ("SIGINT", "SIGBREAK", "SIGTERM"):
        sig = getattr(signal, name, None)
        if sig is not None:
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):  # 不在主线程（测试里）
                pass


def on_posix_signal(loop, name: str, callback: Callable[[], None]) -> bool:
    """只有 POSIX 才有的信号（SIGUSR1 等）：有就挂到事件循环上，返回 True；Windows 上没有，什么都不做。"""
    sig = getattr(signal, name, None)
    if WINDOWS or sig is None:
        return False
    loop.add_signal_handler(sig, callback)
    return True


UTF8_ENV = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


def _is_utf8(stream) -> bool:
    return (getattr(stream, "encoding", None) or "").lower().replace("-", "") == "utf8"


def utf8_stdio() -> None:
    """标准输入 / 输出 / 错误按 UTF-8 读写：Windows 上重定向到文件或管道时默认是本地代码页（GBK），中文和表情会写成乱码甚至抛 UnicodeEncodeError。
    已经是 UTF-8（Mac / Linux、或设了 PYTHONUTF8=1）时不动。"""
    for s in (sys.stdin, sys.stdout, sys.stderr):
        if s is not None and not _is_utf8(s) and hasattr(s, "reconfigure"):
            try:
                s.reconfigure(encoding="utf-8", errors="backslashreplace" if s is not sys.stdin else "replace")
            except (ValueError, OSError):
                pass


def utf8_logging(logger=None) -> None:
    """日志 handler 的流也按 UTF-8：handler 在 utf8_stdio 之前建好、或绑了别的流（文件 / 重定向）时，流的编码仍是本地代码页。
    文件 handler 在建的时候就要给 encoding；这里只收拾 StreamHandler 的流，已经是 UTF-8 的不动。"""
    import logging

    seen = set()
    for lg in (logger or logging.getLogger(), logging.getLogger("uvicorn"), logging.getLogger("uvicorn.error"), logging.getLogger("uvicorn.access")):
        for h in lg.handlers:
            st = getattr(h, "stream", None)
            if st is None or id(st) in seen:
                continue
            seen.add(id(st))
            if not _is_utf8(st) and hasattr(st, "reconfigure"):
                try:
                    st.reconfigure(encoding="utf-8", errors="backslashreplace")
                except (ValueError, OSError):
                    pass


# 子进程默认能看到的变量（白名单）：只够程序正常跑（找命令、找家目录、按 UTF-8 说话、写临时文件、知道自己是谁）。
# 不在名单里的一律不继承——**父进程环境里的密钥（*_API_KEY / TOKEN / PASSWORD / 各种连接串）不再默认泄漏给每一条子进程**（C5-11）。
# 要透传别的变量，调用方显式写 allow_vars=（subproc.run / start / run_sync 都有这个参数），别改这张表。
SAFE_ENV_KEYS = (
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "PWD", "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "TZ", "TERM", "TMPDIR",
    "PYTHONPATH",  # 只影响子进程的 import 路径（Core 自己起的 python -m 模块要用；和 PATH 同一类，不含密钥）
    # Windows：没有这几个连 cmd / powershell / Python 都起不来（SystemRoot、PATHEXT、COMSPEC 是运行时地基，不是用户数据）
    "SYSTEMROOT", "SystemRoot", "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA",
    "PROGRAMFILES", "PROGRAMFILES(X86)", "NUMBER_OF_PROCESSORS", "TEMP", "TMP", "HOMEDRIVE", "HOMEPATH", "USERNAME",
)

# 前缀放行的一族变量（整族都不是凭据，且子进程按它们决定行为）：ENGINE_* 是本机引擎安装器的诊断钩子
# （engine_win 的 --plan 在子进程里跑，靠它们判断平台 / 显卡 / 内存；不带它们等于让安装器认不出自己这台机器）。
SAFE_ENV_PREFIXES = ("ENGINE_",)

# 执行器经「受控环境变量」传给子进程的真值（结构化 Secret 传递，C5-15）：只认这个前缀，别的名字进不来。
SECRET_ENV_PREFIX = "PAM_SECRET_"


class SecretLease:
    """一次工具执行领到的密文真值（C5-15 / R5）：**只在领到它的那个 task 上有效**。

    以前真值直接挂在 ContextVar 里、child_env 无条件 merge，于是「作用域内 await 期间创建的任何 task」都继承 PAM_SECRET_*
    —— handler 里 bg.spawn 的后台作业、看门狗、procs 起的后台命令，之后在自己链上起的子进程都能拿到明文；docstring 说的
    「只给这一次子进程」退化成「这一小段时间内所有子进程」。
    现在作用域里挂的是一份**带持有者**的租约：ContextVar 副本照样会被子 task 继承，但 `child_env` 交真值前先问「你是不是
    领到它的那个 task」，不是就不给（空 dict）。结构化传递的价值于是落在一次执行链上，而不是一段时间上。"""

    __slots__ = ("env", "task")

    def __init__(self, env: dict, task: object):
        self.env = env
        self.task = task  # 进入作用域的那个 task（同步调用栈里是 None：没有 task 可分，按「都在同一条链上」办）

    def mine(self, task: object | None = None) -> bool:
        """这份租约归不归当前 task：作用域在同步栈上（task is None）时无从区分，按归它办。"""
        return self.task is None or (task if task is not None else _current_task()) is self.task


def _current_task() -> object | None:
    """当前 asyncio task；不在事件循环里 / 线程里调用返回 None（不抛）。"""
    try:
        import asyncio

        return asyncio.current_task()
    except (RuntimeError, ImportError):  # 没有事件循环 / 没有 asyncio：同步调用栈
        return None


_SECRET_LEASE: contextvars.ContextVar[SecretLease | None] = contextvars.ContextVar("pam_secret_lease", default=None)


@contextlib.contextmanager
def secret_env_scope(env: "dict | None"):
    """执行一个工具期间把密文真值挂在这一条执行链上：只有**这个 task** 起的子进程能拿到（PAM_SECRET_<代号>）。
    作用域里 await 期间 create_task / bg.spawn 出来的后台作业拿到的是同一个 ContextVar 副本，但它们的 task 不是这一条 →
    `child_env` 不给真值（见 SecretLease）。别的回合、别的会话、并发起的别的子进程同样看不到（不改 os.environ）。"""
    clean = {str(k): str(v) for k, v in (env or {}).items() if str(k).startswith(SECRET_ENV_PREFIX)}
    lease = SecretLease(clean, _current_task())
    token = _SECRET_LEASE.set(lease)
    try:
        yield clean
    finally:
        _SECRET_LEASE.reset(token)


async def secret_call(env: "dict | None", start: Callable[[], "object"]):
    """在**这条执行链自己的 task 里**挂上密文真值再跑 start()（R5）：执行器把作用域放进来，而不是包在创建子任务的那一层。
    这样创建子任务的那一层从头到尾都没有真值——后台作业连「继承了之后用不上」这一步都省了。"""
    if not env:
        return await start()
    with secret_env_scope(env):
        return await start()


def secret_env() -> dict:
    """当前执行链上挂着的密文真值（PAM_SECRET_*）；不是领到它的那个 task 就是空 dict。"""
    lease = _SECRET_LEASE.get()
    if lease is None or not lease.mine():
        return {}
    return dict(lease.env)


def child_env(env: "dict | None" = None, *, allow_vars: "tuple[str, ...] | list[str]" = (), allow_secrets: bool = True) -> dict:
    """子进程环境 = 安全基础变量白名单 + UTF-8 开关 + 显式 allow_vars + 当前执行链的密文真值 + 调用方显式给的值。

    env=None 不再等于「继承整个父环境」：以前那样每条子进程都带着 Core 的密钥（TAVILY_API_KEY 之类），一行 env 或一段异常堆栈就带出来了（C5-11）。
    要透传名单外的变量，调用方写 allow_vars=("MY_VAR",)；调用方显式给的值（env={...}）照旧原样生效，不受白名单限制。
    密文真值（PAM_SECRET_*）只交给领到租约的那个 task（R5）：作用域里 await 期间 bg.spawn / 看门狗起的子进程拿不到。
    allow_secrets=False：这条子进程**一个真值也不给**（后台 / 长驻进程用，A3）——租约只覆盖一次前台执行链，
    后台进程活得比这次调用久，环境在起的那一刻就抄走了，事后再撤不掉；连 env={...} 里夹带的 PAM_SECRET_* 也一并剔掉。"""
    out = {k: os.environ[k] for k in SAFE_ENV_KEYS if k in os.environ}
    out.update({k: v for k, v in os.environ.items() if k.startswith(SAFE_ENV_PREFIXES)})
    out.update(UTF8_ENV)
    for k in allow_vars or ():
        if k in os.environ:
            out[str(k)] = os.environ[str(k)]
    if allow_secrets:
        out.update(secret_env())
    if env:
        out.update({str(k): str(v) for k, v in env.items() if v is not None})
    if not allow_secrets:  # 显式剔除（不是「没加上」）：调用方给的 env 里带 PAM_SECRET_* 也不许过
        out = {k: v for k, v in out.items() if not str(k).startswith(SECRET_ENV_PREFIX)}
    return out


def utf8_runtime() -> None:
    """Core 启动时统一设好 UTF-8：标准流、日志 handler 的流、以及本进程环境（之后所有继承环境的子进程都是 UTF-8 模式，
    Python 子进程的 stdout 也不再按 GBK 写）。不覆盖用户显式设的值。"""
    for k, v in UTF8_ENV.items():
        os.environ.setdefault(k, v)
    utf8_stdio()
    utf8_logging()
