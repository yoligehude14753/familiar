# 跨平台小工具 pam.oscompat：Mac / Linux 上行为和原来直接调用一样；Windows 分支在这里把 WINDOWS 打开、用本机能跑的替身验证。
# 运行：cd core && uv run pytest tests/test_oscompat.py -q
from __future__ import annotations

import errno
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import pytest

from pam.base import oscompat, schedule
from pam.store import workspace

ROOT = Path(__file__).resolve().parents[1]


def _windows_like_fsync(real):
    """Windows 上对只读句柄 fsync（FlushFileBuffers）报 EBADF：本机用文件状态标志模拟同样的限制。"""
    import fcntl

    def fsync(fd):
        if fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY:
            raise OSError(errno.EBADF, "Bad file descriptor")
        return real(fd)
    return fsync


@pytest.mark.skipif(sys.platform == "win32", reason="用 fcntl 模拟 Windows 的限制")
def test_write_atomic_fsyncs_on_writable_handle(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "fsync", _windows_like_fsync(os.fsync))
    p = tmp_path / "USER.md"
    workspace.write_atomic(p, "第一行\n第二行\r\n")
    assert p.read_bytes() == "第一行\n第二行\r\n".encode("utf-8")  # 原样写字节，不做换行转换
    oscompat.write_atomic(p, b"\x00bin")
    assert p.read_bytes() == b"\x00bin"


def test_write_atomic_keeps_old_file_on_failure(tmp_path, monkeypatch):
    p = tmp_path / "a.json"
    p.write_text("old", encoding="utf-8")

    def full(fd):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(OSError):
        oscompat.write_atomic(p, "new", suffix=".pam-tmp")
    monkeypatch.undo()
    assert p.read_text(encoding="utf-8") == "old"
    assert sorted(x.name for x in tmp_path.iterdir()) == ["a.json"]


@pytest.mark.skipif(sys.platform == "win32", reason="权限位只在 POSIX 上有意义")
def test_write_atomic_mode(tmp_path):
    p = tmp_path / "core.json"
    oscompat.write_atomic(p, "{}", mode=0o600)
    assert p.stat().st_mode & 0o777 == 0o600


def test_chmod_is_noop_on_windows(tmp_path, monkeypatch):
    p = tmp_path / "x"
    p.write_text("x", encoding="utf-8")
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    called = []
    monkeypatch.setattr(os, "chmod", lambda *a: called.append(a))
    oscompat.chmod(p, 0o400)
    assert called == []


def test_replace_retries_while_busy_on_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    src, dst = tmp_path / "s", tmp_path / "d"
    src.write_text("s", encoding="utf-8")
    real, tries = os.replace, []

    def flaky(a, b):
        tries.append(1)
        if len(tries) < 3:
            raise PermissionError(13, "另一个程序正在使用此文件")
        real(a, b)

    monkeypatch.setattr(os, "replace", flaky)
    oscompat.replace(src, dst)
    assert len(tries) == 3 and dst.read_text(encoding="utf-8") == "s"
    tries.clear()
    src.write_text("s", encoding="utf-8")
    monkeypatch.setattr(os, "replace", lambda a, b: (_ for _ in ()).throw(PermissionError(13, "busy")))
    with pytest.raises(PermissionError):
        oscompat.replace(src, dst, wait_s=0.1)


def test_rmtree_clears_readonly_files_on_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    obj = tmp_path / "w.git" / "objects" / "ab" / "cdef"
    obj.parent.mkdir(parents=True)
    obj.write_text("x", encoding="utf-8")
    os.chmod(obj, stat.S_IREAD)

    def windows_rmtree(path, onexc):
        for f in sorted(Path(path).rglob("*"), key=lambda q: len(q.parts), reverse=True):
            if f.is_file():
                if not f.stat().st_mode & stat.S_IWRITE:
                    onexc(os.unlink, str(f), PermissionError(13, "read-only"))
                else:
                    f.unlink()
            else:
                f.rmdir()
        Path(path).rmdir()

    monkeypatch.setattr(shutil, "rmtree", windows_rmtree)
    oscompat.rmtree(tmp_path / "w.git", ignore_errors=True)
    assert not (tmp_path / "w.git").exists()


def test_rmtree_windows_ignore_errors_flag(tmp_path, monkeypatch):
    monkeypatch.setattr(oscompat, "WINDOWS", True)

    def busy(path, onexc):
        raise PermissionError(13, "busy")

    monkeypatch.setattr(shutil, "rmtree", busy)
    oscompat.rmtree(tmp_path, ignore_errors=True, wait_s=0.1)
    with pytest.raises(PermissionError):
        oscompat.rmtree(tmp_path, wait_s=0.1)


def test_rmtree_posix_passthrough(tmp_path):
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "f").write_text("x", encoding="utf-8")
    oscompat.rmtree(tmp_path / "d")
    assert not (tmp_path / "d").exists()
    oscompat.rmtree(tmp_path / "missing", ignore_errors=True)
    with pytest.raises(FileNotFoundError):
        oscompat.rmtree(tmp_path / "missing")


def test_walk_files_and_open_in_posix(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "f.txt").write_text("hi", encoding="utf-8")
    (tmp_path / "link").symlink_to(tmp_path / "a")
    seen = []
    for handle, d, dirs, files in oscompat.walk_files(tmp_path):
        seen.append((Path(d).name, sorted(dirs), sorted(files)))
        for n in files:
            fd = oscompat.open_in(handle, n)
            assert os.read(fd, 10) == b"hi"
            os.close(fd)
    assert any(x[2] == ["f.txt"] for x in seen)
    with pytest.raises(OSError):
        os.close(oscompat.open_nofollow(tmp_path / "link"))


def test_walk_files_and_open_in_windows_branch(tmp_path, monkeypatch):
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    monkeypatch.setattr(os, "O_BINARY", 0, raising=False)
    monkeypatch.setattr(oscompat, "_linked", lambda st: stat.S_ISLNK(st.st_mode))
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "f.txt").write_text("hi", encoding="utf-8")
    (tmp_path / "link").symlink_to(tmp_path / "a")
    (tmp_path / "flink").symlink_to(tmp_path / "a" / "f.txt")
    walked = {Path(d).name: (sorted(dirs), sorted(files)) for _, d, dirs, files in oscompat.walk_files(tmp_path)}
    assert walked[tmp_path.name] == (["a"], [])
    assert walked["a"] == ([], ["f.txt"])
    fd = oscompat.open_in(str(tmp_path / "a"), "f.txt")
    assert os.read(fd, 10) == b"hi"
    os.close(fd)
    with pytest.raises(OSError):
        oscompat.open_nofollow(tmp_path / "flink")


def test_replace_posix_no_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(oscompat, "WINDOWS", False)
    tries = []

    def busy(a, b):
        tries.append(1)
        raise PermissionError(13, "denied")

    monkeypatch.setattr(os, "replace", busy)
    with pytest.raises(PermissionError):
        oscompat.replace(tmp_path / "a", tmp_path / "b")
    assert len(tries) == 1


def test_lock_nb_contention(tmp_path):
    p = tmp_path / "core.lock"
    a = os.open(p, os.O_RDWR | os.O_CREAT, 0o600)
    b = os.open(p, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        assert oscompat.lock_nb(a) is True
        assert oscompat.lock_nb(b) is False
        oscompat.unlock(a)
        assert oscompat.lock_nb(b) is True
        oscompat.unlock(b)
    finally:
        os.close(a)
        os.close(b)


def test_safe_filename(monkeypatch):
    monkeypatch.setattr(oscompat, "WINDOWS", False)
    assert oscompat.safe_filename("a:b?c") == "a:b?c"  # POSIX 只换 / 和 NUL，和原来一样
    assert oscompat.safe_filename("a/b") == "a_b"
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    assert oscompat.safe_filename('报告: v2 <终稿>?. ') == "报告_ v2 _终稿__"
    assert oscompat.safe_filename("CON") == "_CON" and oscompat.safe_filename("nul.txt") == "_nul.txt"
    assert oscompat.safe_filename("...") == "_"


def test_user_key(monkeypatch):
    if hasattr(os, "getuid"):
        assert oscompat.user_key() == str(os.getuid())
    monkeypatch.delattr(os, "getuid", raising=False)
    monkeypatch.setenv("USERNAME", "tester")
    monkeypatch.setenv("LOGNAME", "tester")
    monkeypatch.setenv("USER", "tester")
    assert oscompat.user_key() == "tester"


def test_detach_kwargs(monkeypatch):
    monkeypatch.setattr(oscompat, "WINDOWS", False)
    assert oscompat.detach_kwargs() == {"start_new_session": True}
    assert oscompat.no_window_kwargs() == {}
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    assert set(oscompat.detach_kwargs()) == {"creationflags"} and "preexec_fn" not in oscompat.low_priority_kwargs()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX 进程组")
def test_pid_alive_and_kill_tree():
    assert oscompat.pid_alive(os.getpid())
    p = subprocess.Popen(["/bin/sh", "-c", "sleep 30 & sleep 30; wait"], **oscompat.detach_kwargs())
    try:
        for _ in range(50):
            kids = oscompat.descendants([p.pid])
            if kids:
                break
            time.sleep(0.05)
        assert kids and oscompat.group_leader(p.pid)
        assert oscompat.kill_tree(p.pid) is True
        p.wait(5)
        for _ in range(50):
            if not any(oscompat.pid_alive(k) for k in kids):
                break
            time.sleep(0.05)
        assert not any(oscompat.pid_alive(k) for k in kids)  # 整组都结束了
    finally:
        if p.poll() is None:
            p.kill()
    assert not oscompat.pid_alive(p.pid)
    assert oscompat.kill_tree(p.pid) is False


def test_kill_tree_windows_uses_taskkill(monkeypatch):
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: calls.append(argv) or subprocess.CompletedProcess(argv, 0))
    assert oscompat.kill_tree(1234) and oscompat.kill_tree(1234, force=False)
    assert calls == [["taskkill", "/PID", "1234", "/T", "/F"], ["taskkill", "/PID", "1234", "/T"]]


async def test_on_stop_signal_windows_branch(monkeypatch):
    """Windows 的事件循环没有 add_signal_handler：改用 signal.signal，信号来了转回事件循环调 callback。"""
    import asyncio

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    monkeypatch.setattr(loop, "add_signal_handler", lambda *a: (_ for _ in ()).throw(NotImplementedError()))
    got: dict = {}
    monkeypatch.setattr(signal, "signal", lambda sig, h: got.__setitem__(sig, h))
    hit = asyncio.Event()
    oscompat.on_stop_signal(loop, hit.set)
    assert signal.SIGINT in got and signal.SIGTERM in got
    got[signal.SIGTERM](signal.SIGTERM, None)
    await asyncio.wait_for(hit.wait(), 2)


async def test_on_stop_signal_posix_unchanged(monkeypatch):
    import asyncio

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(oscompat, "WINDOWS", False)
    added = []
    monkeypatch.setattr(loop, "add_signal_handler", lambda sig, cb: added.append(sig))
    oscompat.on_stop_signal(loop, lambda: None)
    assert added == [signal.SIGINT, signal.SIGTERM]


def test_utf8_stdio(monkeypatch):
    import io

    raw = io.BytesIO()
    s = io.TextIOWrapper(raw, encoding="gbk")
    monkeypatch.setattr(sys, "stdout", s)
    monkeypatch.setattr(sys, "stderr", s)
    oscompat.utf8_stdio()
    print("免登录 › ✓")
    s.flush()
    assert raw.getvalue().decode("utf-8").strip() == "免登录 › ✓"


def test_tzdata_on_windows_and_schedule_validate_without_tzdb(monkeypatch):
    """Windows 没有系统时区库：tzdata 只在 Windows 上装，锁文件里有；schedule.validate 不依赖时区库。"""
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    assert any(d.replace(" ", "").startswith("tzdata==") and "sys_platform=='win32'" in d.replace(" ", "").replace('"', "'") for d in deps)
    lock = (ROOT / "uv.lock").read_text(encoding="utf-8")
    assert 'name = "tzdata"' in lock and """{ name = "tzdata", marker = "sys_platform == 'win32'" }""" in lock

    def no_tzdb(*a, **k):
        from zoneinfo import ZoneInfoNotFoundError

        raise ZoneInfoNotFoundError("No time zone found with key UTC")

    monkeypatch.setattr(schedule, "ZoneInfo", no_tzdb)
    schedule.validate("daily@09:00")
    with pytest.raises(schedule.ScheduleError):
        schedule.validate("daily@25:00")


# ---------- N02：Windows 作业对象（非 Windows 上是空操作；标志位拼得对；4 类脱离作业的调用点） ----------

@pytest.mark.skipif(sys.platform == "win32", reason="验非 Windows 上的空操作")
def test_job_functions_are_noops_off_windows():
    assert oscompat.core_job_init() is False
    assert oscompat.task_job(os.getpid()) is None
    oscompat.task_job_close(os.getpid())  # 不抛


def test_detach_kwargs_outlive_breakaway_flag(monkeypatch):
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    monkeypatch.setattr(oscompat, "_core_job_state", "none")
    assert oscompat.detach_kwargs(outlive=True)["creationflags"] & 0x01000000
    assert not oscompat.detach_kwargs()["creationflags"] & 0x01000000
    assert not oscompat.detach_kwargs(outlive=False)["creationflags"] & 0x01000000
    monkeypatch.setattr(oscompat, "_core_job_state", "failed")  # 总作业没建起来：不带脱离标志
    assert not oscompat.detach_kwargs(outlive=True)["creationflags"] & 0x01000000


def test_detach_kwargs_outlive_posix_unchanged(monkeypatch):
    monkeypatch.setattr(oscompat, "WINDOWS", False)
    assert oscompat.detach_kwargs(outlive=True) == oscompat.detach_kwargs() == {"start_new_session": True}


def _capture_popen(monkeypatch):
    seen: list[dict] = []

    class P:
        pid = 4242

        def wait(self, *a, **k):
            return 0

        def poll(self):
            return 0

    def fake(*a, **kw):
        seen.append(kw)
        return P()

    monkeypatch.setattr(subprocess, "Popen", fake)
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    monkeypatch.setattr(oscompat, "_core_job_state", "none")
    return seen


def test_uninstall_cleanup_outlives_core(monkeypatch, tmp_path):
    from pam.datalife import uninstall

    seen = _capture_popen(monkeypatch)
    uninstall.spawn_cleanup({"how": "plain"})
    assert seen and seen[-1]["creationflags"] & 0x01000000


def test_successor_outlives_core(monkeypatch, tmp_path):
    from pam import core_env
    from pam.datalife import deps_status

    seen = _capture_popen(monkeypatch)
    py = tmp_path / "envs" / "e1" / "python"
    py.parent.mkdir(parents=True)
    py.write_text("")
    monkeypatch.setenv(deps_status.SELF_RESTART, "1")
    monkeypatch.setenv(deps_status.ENV, str(tmp_path / "status.json"))
    monkeypatch.setattr(deps_status, "read", lambda: {"env": "e1"})
    monkeypatch.setattr(core_env, "env_python", lambda d: py)
    monkeypatch.delenv("PAM_PID_FILE", raising=False)
    assert deps_status.successor() == 4242
    assert seen[-1]["creationflags"] & 0x01000000


def test_engine_install_and_selfupdate_outlive_core(monkeypatch):
    src = (ROOT / "src/pam")
    for name in ("model/engines.py", "datalife/selfupdate.py", "datalife/uninstall.py", "tools/setup/__init__.py", "datalife/deps_status.py"):
        text = (src / name).read_text(encoding="utf-8")
        assert "detach_kwargs(outlive=True)" in text or "outlive=True" in text, name  # M18 后经 subproc.start(outlive=True) 转给 detach_kwargs
