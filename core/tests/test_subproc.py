# 一次性外部命令的统一跑法（subproc.run）：正常取输出；超时、被取消时整组结束，命令派生的后台子进程也不留（M-06）；大输出落文件；subproc.stop 先礼貌停再强杀整组（M10）。
# 跑：cd core && uv run pytest tests/test_subproc.py
from __future__ import annotations

import asyncio
import os
import sys
import time

import pytest

from pam.model import engines
from pam.base import oscompat
from pam.tools import setup as setup_tools
from pam.guard import subproc

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="用 sh 起后台子进程")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _spawner(tmp_path) -> tuple[list[str], "os.PathLike"]:
    pidf = tmp_path / "child.pid"
    return ["sh", "-c", f"sleep 60 & echo $! > {pidf}; wait"], pidf


async def _child_pid(pidf) -> int:
    for _ in range(100):
        if pidf.exists() and pidf.read_text().strip():
            return int(pidf.read_text())
        await asyncio.sleep(0.05)
    raise AssertionError("命令没起来")


async def _gone(pid: int) -> bool:
    for _ in range(60):
        if not _alive(pid):
            return True
        await asyncio.sleep(0.05)
    return False


async def test_run_returns_code_and_output():
    rc, out, err, _ = await subproc.run(["sh", "-c", "echo hi; echo oops >&2; exit 3"], 5)
    assert rc == 3 and out == b"hi\noops\n" and err == b""  # 默认 stderr 并进 stdout
    rc, out, err, path = await subproc.run(["sh", "-c", "echo hi; echo oops >&2"], 5, stderr=asyncio.subprocess.PIPE)
    assert (rc, out, err, path) == (0, b"hi\n", b"oops\n", None)


async def test_timeout_kills_the_whole_group(tmp_path):
    argv, pidf = _spawner(tmp_path)
    t0 = time.monotonic()
    task = asyncio.ensure_future(subproc.run(argv, 0.5))
    pid = await _child_pid(pidf)
    with pytest.raises(asyncio.TimeoutError):
        await task
    assert time.monotonic() - t0 < 10 and await _gone(pid)


async def test_cancel_kills_the_whole_group(tmp_path):
    argv, pidf = _spawner(tmp_path)
    task = asyncio.ensure_future(subproc.run(argv, 60))
    pid = await _child_pid(pidf)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await _gone(pid)


async def test_missing_program_raises_oserror():
    with pytest.raises(OSError):
        await subproc.run(["/no/such/program"], 5)


async def test_sh_helper_keeps_its_return_shape(tmp_path):
    assert await setup_tools._sh("sh", "-c", "echo ok; exit 2") == (2, "ok\n")
    rc, text = await setup_tools._sh("sh", "-c", "sleep 30", timeout=0.3)
    assert rc == 124 and "没跑完" in text
    rc, text = await setup_tools._sh("/no/such/program")
    assert rc == 127


async def test_engines_script_timeout_leaves_no_process(tmp_path, monkeypatch):
    argv, pidf = _spawner(tmp_path)
    script = tmp_path / "detect.sh"
    script.write_text(f"sleep 60 &\necho $! > {pidf}\nwait\n")
    monkeypatch.setattr(engines, "SCRIPT", script)
    monkeypatch.setattr(engines, "_nt", lambda: False)
    real = subproc.run
    monkeypatch.setattr(subproc, "run", lambda a, timeout, **kw: real(a, 0.5, **kw))  # 25 秒改成 0.5 秒
    task = asyncio.ensure_future(engines._script())
    pid = await _child_pid(pidf)
    assert await task == {}
    assert await _gone(pid)


async def test_big_output_stays_out_of_memory_and_lands_in_a_file(tmp_path):
    """输出 10 MB：返回值里内存部分不超过上限，output_path 指向的文件里有完整内容；没超就没有文件。"""
    size, cap = 10 * 1024 * 1024, 100_000
    argv = ["sh", "-c", f"head -c {size} /dev/zero | tr '\\0' 'a'; echo END"]
    rc, out, err, path = await subproc.run(argv, 30, output_cap=cap, out_dir=tmp_path / "out")
    assert rc == 0 and len(out) == cap and out == b"a" * cap and err == b""
    assert path is not None and path.parent == tmp_path / "out" and path.stat().st_size == size + 4
    assert path.read_bytes().endswith(b"aaaaEND\n")
    rc, out, _, path = await subproc.run(["sh", "-c", "echo hi"], 5, output_cap=cap, out_dir=tmp_path / "out")
    assert (rc, out, path) == (0, b"hi\n", None)


async def test_big_output_without_dir_is_only_truncated():
    rc, out, _, path = await subproc.run(["sh", "-c", "head -c 1000000 /dev/zero | tr '\\0' 'a'"], 30, output_cap=1000)
    assert rc == 0 and len(out) == 1000 and path is None
    rc, out, _, _ = await subproc.run(["sh", "-c", "head -c 400000 /dev/zero | tr '\\0' 'a'"], 30)
    assert len(out) == subproc.OUTPUT_CAP  # 默认上限 262,144 字节


async def test_stop_is_polite_first_then_kills_the_group(tmp_path):
    pidf = tmp_path / "gc.pid"
    proc = await asyncio.create_subprocess_exec("sh", "-c", f"trap '' TERM; sleep 60 & echo $! > {pidf}; while true; do sleep 1; done",
                                                **oscompat.detach_kwargs())
    gc = await _child_pid(pidf)
    t0 = time.monotonic()
    assert await subproc.stop(proc) is True
    assert 0.8 < time.monotonic() - t0 < 6 and proc.returncode == -9 and await _gone(gc)
    assert await subproc.stop(proc) is True  # 已退出：空操作


# ---------- start / run_sync（M18） ----------

@pytest.mark.asyncio
async def test_start_runs_in_own_group_and_stop_takes_grandchildren(tmp_path):
    argv, pidf = _spawner(tmp_path)
    h = await subproc.start(argv)
    child = await _child_pid(pidf)
    assert os.getpgid(h.pid) == h.pid != os.getpgid(os.getpid())  # 自成一组
    assert await h.stop(grace_s=1.0)
    assert await _gone(child) and h.returncode is not None


@pytest.mark.asyncio
async def test_start_streams_stdout():
    h = await subproc.start(["sh", "-c", "echo a; echo b"], stdout=subproc.PIPE)
    assert (await h.stdout.readline()) == b"a\n"
    assert await h.wait() == 0


@pytest.mark.asyncio
async def test_detached_process_is_reaped_without_the_handle(tmp_path):
    h = await subproc.start(["sh", "-c", "exit 0"], detach=True, outlive=True)
    pid = h.pid
    del h
    assert await _gone(pid)  # 没有人 wait 它也不留僵尸：kill(pid, 0) 对僵尸仍成功，所以 _gone 为真就说明已被收掉


def test_run_sync_returns_completed_process():
    r = subproc.run_sync(["sh", "-c", "echo out; echo err >&2; exit 3"], timeout=10, text=True)
    assert (r.returncode, r.stdout, r.stderr) == (3, "out\n", "err\n")
    assert subproc.run_sync(["cat"], timeout=10, input="x").stdout == b"x"
    with pytest.raises(subproc.CalledProcessError):
        subproc.run_sync(["sh", "-c", "exit 1"], timeout=10, check=True)


def test_run_sync_timeout_ends_the_whole_group(tmp_path):
    argv, pidf = _spawner(tmp_path)
    t0 = time.monotonic()
    with pytest.raises(subproc.TimeoutExpired):
        subproc.run_sync(argv, timeout=0.5)
    assert time.monotonic() - t0 < 10
    assert not _alive(int(pidf.read_text()))
