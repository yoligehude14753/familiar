# 统一的停进程（M10）：先请它停 → 等几秒 → 强杀整组。同步版 oscompat.stop_tree、协程版 subproc.stop 都走这一套。
# ① 忽略 SIGTERM 的脚本连它的孙进程：宽限一过整组被强杀；② 响应 SIGTERM 的脚本：礼貌退出，没走到强杀；③ 已退出的进程：空操作。
# 跑：cd core && uv run pytest tests/test_stop_tree.py
from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import time

import pytest

from pam.base import oscompat
from pam.guard import subproc

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="用 sh 起进程组")

STUBBORN = "trap '' TERM; sleep 60 & echo $! > {pidf}; while true; do sleep 1; done"  # 忽略 TERM，孙进程 sleep 也继承了忽略
POLITE = "sleep 60 & echo $! > {pidf}; wait"  # 默认处理 TERM：shell 收到就退出
HANDLED = "trap 'exit 7' TERM; sleep 60 & echo $! > {pidf}; wait"  # 自己处理 TERM，用自己的退出码退


def _alive(pid: int) -> bool:
    return bool(oscompat.running([pid]))


def _wait_pid(pidf, secs: float = 5.0) -> int:
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if pidf.exists() and pidf.read_text().strip():
            return int(pidf.read_text())
        time.sleep(0.02)
    raise AssertionError("脚本没起来")


def _gone(pid: int, secs: float = 5.0) -> bool:
    end = time.monotonic() + secs
    while time.monotonic() < end:
        if not _alive(pid):
            return True
        time.sleep(0.02)
    return False


# ---------- 同步：oscompat.stop_tree ----------
def test_stop_tree_force_kills_a_script_that_ignores_term_and_its_grandchild(tmp_path):
    pidf = tmp_path / "gc.pid"
    p = subprocess.Popen(["sh", "-c", STUBBORN.format(pidf=pidf)], **oscompat.detach_kwargs())
    try:
        gc = _wait_pid(pidf)
        t0 = time.monotonic()
        assert oscompat.stop_tree(p.pid, grace_s=1.0) is True
        took = time.monotonic() - t0
        assert 0.9 < took < 6  # 约 1 秒宽限后强杀
        assert p.wait(5) == -signal.SIGKILL and _gone(gc)  # 强杀的；孙进程也不在
    finally:
        if p.poll() is None:
            p.kill()


def test_stop_tree_is_polite_when_the_script_answers_term(tmp_path):
    pidf = tmp_path / "gc.pid"
    p = subprocess.Popen(["sh", "-c", POLITE.format(pidf=pidf)], **oscompat.detach_kwargs())
    try:
        gc = _wait_pid(pidf)
        t0 = time.monotonic()
        assert oscompat.stop_tree(p.pid, grace_s=5.0) is True
        assert time.monotonic() - t0 < 3  # 没等满宽限，更没走到强杀
        assert p.wait(5) == -signal.SIGTERM and _gone(gc)
    finally:
        if p.poll() is None:
            p.kill()


def test_stop_tree_lets_the_script_exit_with_its_own_code(tmp_path):
    pidf = tmp_path / "gc.pid"
    p = subprocess.Popen(["sh", "-c", HANDLED.format(pidf=pidf)], **oscompat.detach_kwargs())
    try:
        _wait_pid(pidf)
        assert oscompat.stop_tree(p.pid, grace_s=5.0) is True
        assert p.wait(5) == 7
    finally:
        if p.poll() is None:
            p.kill()


def test_stop_tree_on_an_exited_process_is_a_noop():
    p = subprocess.Popen(["sh", "-c", "exit 0"], **oscompat.detach_kwargs())
    p.wait(5)
    t0 = time.monotonic()
    assert oscompat.stop_tree(p.pid) is True and time.monotonic() - t0 < 1


def test_pids_that_are_not_a_process_to_stop_send_nothing(monkeypatch):
    """0 / 1 / 负数 / None / 自己都不是「要停的进程」：kill(0) 会给自己整个进程组发信号，descendants([0]) 是整台机器的进程。
    信号函数换成记账的，真出了回归也不会真发。"""
    sent = []
    monkeypatch.setattr(oscompat.os, "kill", lambda *a: sent.append(("kill", a)))
    monkeypatch.setattr(oscompat.os, "killpg", lambda *a: sent.append(("killpg", a)), raising=False)
    me = os.getpid()
    for bad in (0, 1, -5, None, me):
        assert oscompat.stop_tree(bad) is True
    assert oscompat.stop_trees([0, 1, None, me]) is True and oscompat.tree_pids(0) == []
    oscompat.send_stop(0, [0, 1, me], True)
    oscompat.send_stop(me, [me], False)
    assert sent == []


def test_stop_trees_shares_one_grace_window(tmp_path):
    ps = []
    try:
        pidfs = [tmp_path / f"gc{i}.pid" for i in range(3)]
        ps = [subprocess.Popen(["sh", "-c", STUBBORN.format(pidf=f)], **oscompat.detach_kwargs()) for f in pidfs]
        gcs = [_wait_pid(f) for f in pidfs]
        t0 = time.monotonic()
        assert oscompat.stop_trees([p.pid for p in ps], grace_s=1.0) is True
        assert time.monotonic() - t0 < 4  # 三个一起等一段宽限，不是排队各等一轮
        assert all(_gone(g) for g in gcs) and all(p.wait(5) == -signal.SIGKILL for p in ps)
    finally:
        for p in ps:
            if p.poll() is None:
                p.kill()


def test_kill_tree_windows_taskkill_has_a_timeout(monkeypatch):
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    seen = {}

    def run(argv, **kw):
        seen.update(kw)
        raise subprocess.TimeoutExpired(argv, kw["timeout"])

    monkeypatch.setattr(subprocess, "run", run)
    assert oscompat.kill_tree(123) is False and seen["timeout"] == oscompat.TASKKILL_TIMEOUT_S == 5.0


# ---------- 协程：subproc.stop ----------
async def _spawn(script: str, tmp_path) -> tuple["asyncio.subprocess.Process", int]:
    pidf = tmp_path / "gc.pid"
    proc = await asyncio.create_subprocess_exec("sh", "-c", script.format(pidf=pidf), **oscompat.detach_kwargs())
    for _ in range(200):
        if pidf.exists() and pidf.read_text().strip():
            return proc, int(pidf.read_text())
        await asyncio.sleep(0.02)
    raise AssertionError("脚本没起来")


async def test_async_stop_force_kills_after_grace_and_takes_the_grandchild(tmp_path):
    proc, gc = await _spawn(STUBBORN, tmp_path)
    t0 = time.monotonic()
    assert await subproc.stop(proc, 1.0) is True
    assert 0.9 < time.monotonic() - t0 < 6 and proc.returncode == -signal.SIGKILL
    assert await asyncio.to_thread(_gone, gc)


async def test_async_stop_is_polite_when_the_script_answers_term(tmp_path):
    proc, gc = await _spawn(POLITE, tmp_path)
    t0 = time.monotonic()
    assert await subproc.stop(proc, 5.0) is True
    assert time.monotonic() - t0 < 3 and proc.returncode == -signal.SIGTERM
    assert await asyncio.to_thread(_gone, gc)


async def test_async_stop_on_an_exited_process_is_a_noop(tmp_path):
    proc = await asyncio.create_subprocess_exec("sh", "-c", "exit 0", **oscompat.detach_kwargs())
    await proc.wait()
    assert await subproc.stop(proc) is True


async def test_async_stop_does_not_block_the_event_loop(tmp_path):
    proc, _ = await _spawn(STUBBORN, tmp_path)
    ticks = []

    async def ticker():
        while True:
            ticks.append(time.monotonic())
            await asyncio.sleep(0.05)

    t = asyncio.ensure_future(ticker())
    await subproc.stop(proc, 1.0)
    t.cancel()
    assert len(ticks) >= 10 and max(b - a for a, b in zip(ticks, ticks[1:])) < 0.5  # 等宽限期间事件循环照常转


async def test_cancel_during_the_grace_wait_still_kills_the_group(tmp_path):
    proc, gc = await _spawn(STUBBORN, tmp_path)
    task = asyncio.ensure_future(subproc.stop(proc, 30.0))
    await asyncio.sleep(0.3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.wait_for(proc.wait(), 5)  # 被取消也先把整组强杀了
    assert proc.returncode == -signal.SIGKILL and await asyncio.to_thread(_gone, gc)


def test_nothing_in_core_kills_a_single_process_behind_our_back():
    """验收：除 oscompat / subproc 外，只剩故意保留的 .kill() / .terminate()（同步流读取、独立脚本、与停进程无关的同名方法）。"""
    import re
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src" / "pam"
    keep = {"base/oscompat.py", "guard/subproc.py", "store/workspace.py", "core_env.py", "browser/runtime.py"}  # runtime.py：一处是页面里 JS 的 worker.terminate()，一处是 BrowserRuntime.kill() 自己的方法
    hits = []
    for f in src.rglob("*.py"):
        rel = f.relative_to(src).as_posix()
        if rel in keep or rel.startswith("agent_ingest/scanner"):
            continue
        for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"\.kill\(\)|\.terminate\(\)", line) and not line.lstrip().startswith("#"):
                hits.append(f"{rel}:{i}: {line.strip()}")
    assert not hits, "停进程请走 oscompat.stop_tree / subproc.stop：\n" + "\n".join(hits)


def test_windows_stop_tree_asks_politely_then_uses_taskkill_f(monkeypatch):
    """Windows：先不带 /F 的 taskkill /T，宽限后还在就 /F（N02 之后会换成作业对象）。"""
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    calls = []
    monkeypatch.setattr(oscompat, "descendants", lambda roots: [])
    monkeypatch.setattr(oscompat, "running", lambda pids: list(pids))  # 一直不退
    monkeypatch.setattr(oscompat, "KILL_WAIT_S", 0.1)
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: calls.append(argv) or subprocess.CompletedProcess(argv, 0))
    assert oscompat.stop_tree(4321, grace_s=0.1) is False  # 强杀后还在：不确认退出
    assert calls == [["taskkill", "/PID", "4321", "/T"], ["taskkill", "/PID", "4321", "/T", "/F"]]
