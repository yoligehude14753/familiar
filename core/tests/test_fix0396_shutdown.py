# 0.3.9.6 第 8 条：Core 带着浏览器窗口、定时任务在跑时收到 SIGTERM 半分钟不退（T3：重启脚本以为重启了，其实还是旧进程在服务）。
# 关停顺序：先关浏览器（取消在途任务 → 各窗口一起 close → 到点杀进程树），再停调度器（在跑的定时任务等几秒就取消）；
# 整个关停另有上限（shutdown.arm）：到点还没退就结束浏览器进程并强制退出。全部用假浏览器 / 假进程，不起 Chromium。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import os
import socket
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from conftest import mk
from pam.runtime import shutdown
from pam.browser import get_manager, manager as manager_mod, runtime as runtime_mod
from pam.browser.manager import BrowserManager
from pam.browser.runtime import BrowserRuntime
from pam.tasking.tasks import Scheduler


class Rt:
    """假窗口：记下被调用的顺序；hang=True 时 close 永远不回来。"""

    def __init__(self, name: str, log: list, hang: bool = False):
        self.task_id, self.log, self.hang, self.killed = name, log, hang, False

    async def save_state(self, path):
        self.log.append(f"save:{self.task_id}")

    async def close(self):
        self.log.append(f"close:{self.task_id}")
        if self.hang:
            await asyncio.sleep(3600)
        self.log.append(f"closed:{self.task_id}")

    def kill(self):
        self.killed = True
        self.log.append(f"kill:{self.task_id}")
        return []


def _entry(mgr, name: str, rt, run=None):
    e = SimpleNamespace(run=run, runtime=rt, lock=asyncio.Lock(), profile="default", task=SimpleNamespace(clipboard_supported=True))
    mgr.entries[name] = e
    return e


async def _working(log: list, name: str, stubborn: bool = False):
    """在途浏览器任务：被取消时记一笔；stubborn=True 时不理会取消（启动到一半卡住的 Chromium）。"""
    try:
        await asyncio.sleep(3600)
    except asyncio.CancelledError:
        log.append(f"cancel:{name}")
        if stubborn:
            await asyncio.shield(asyncio.sleep(3600))
        raise


# ---------- 浏览器：先取消任务，再关窗口，到点强杀 ----------
async def test_browser_shutdown_cancels_tasks_then_closes_windows(app):
    mgr, log = mk(app, BrowserManager), []
    run = asyncio.ensure_future(_working(log, "a"))
    e = _entry(mgr, "a", Rt("a", log), run)
    idle = _entry(mgr, "b", Rt("b", log))
    await asyncio.sleep(0)
    t0 = time.monotonic()
    await mgr.shutdown()
    assert time.monotonic() - t0 < 1
    assert run.cancelled() and e.runtime is None and idle.runtime is None
    assert log[0] == "cancel:a" and log.index("cancel:a") < log.index("close:a")  # 在途任务先取消，再关窗口
    assert {"save:a", "closed:a", "save:b", "closed:b"} <= set(log) and not [x for x in log if x.startswith("kill")]


async def test_browser_shutdown_kills_window_whose_close_hangs(app, monkeypatch):
    """close 卡住：到点直接结束这个窗口的进程，别的窗口照常关；整个 shutdown 不超过上限。"""
    monkeypatch.setattr(manager_mod, "SHUTDOWN_CLOSE_S", 0.3)
    mgr, log = mk(app, BrowserManager), []
    stuck, fine = Rt("stuck", log, hang=True), Rt("fine", log)
    _entry(mgr, "stuck", stuck)
    _entry(mgr, "fine", fine)
    t0 = time.monotonic()
    await mgr.shutdown()
    assert time.monotonic() - t0 < 2
    assert stuck.killed and not fine.killed and "closed:fine" in log and "closed:stuck" not in log


async def test_browser_shutdown_kills_what_a_stubborn_task_left(app, monkeypatch):
    """任务取消后迟迟不收尾（窗口启动到一半，还没挂到 entry 上）：到点把本进程里还活着的浏览器进程都结束。"""
    monkeypatch.setattr(manager_mod, "SHUTDOWN_CANCEL_S", 0.2)
    swept = []
    monkeypatch.setattr(runtime_mod, "kill_live", lambda: swept.append(1) or [])
    mgr, log = mk(app, BrowserManager), []
    run = asyncio.ensure_future(_working(log, "boot", stubborn=True))
    _entry(mgr, "boot", None, run)
    await asyncio.sleep(0)
    t0 = time.monotonic()
    await mgr.shutdown()
    assert time.monotonic() - t0 < 2 and swept == [1] and log == ["cancel:boot"]
    run.cancel()


async def test_no_new_window_once_shutdown_started(app, fake_llm):
    """关停开始后不再开新窗口：任务被停后交回的回合重派浏览器时，不会在 Core 退出前后留下没人关的 Xvfb / x11vnc。"""
    from pam.base.tool_api import ToolContext
    from test_browser import FakeRuntime

    mgr, started = get_manager(app), []

    async def start(task_id, root, state):
        started.append(task_id)
        return await FakeRuntime.start(task_id, root, state)

    mgr.runtime_factory = start
    await mgr.shutdown()
    out = await mgr.browse(ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"task_id": "new", "task": "打开 12306", "title": "查票"})
    e = mgr.entries[out["task_id"]]
    await asyncio.wait_for(e.run, 10)
    assert started == [] and e.runtime is None and e.task.status == "failed"


def test_runtime_kill_takes_driver_and_display_process_trees(tmp_path, monkeypatch):
    """窗口的强杀：Playwright driver（下面挂着 Chromium）和虚拟显示的进程，整棵树；已经退出的不碰。"""
    got = []
    monkeypatch.setattr(shutdown, "kill_tree", lambda roots: got.extend(roots) or list(roots))
    rt = BrowserRuntime("browser-task:x", tmp_path)
    rt.display = SimpleNamespace(slot=7, procs=[SimpleNamespace(pid=101, returncode=None), SimpleNamespace(pid=102, returncode=0)])
    rt.pw = SimpleNamespace(_impl_obj=SimpleNamespace(_connection=SimpleNamespace(_transport=SimpleNamespace(_proc=SimpleNamespace(pid=201, returncode=None)))))
    runtime_mod._live.add(rt)
    assert runtime_mod.kill_live() == [101, 201] and got == [101, 201]
    assert rt in runtime_mod._live and rt.pw is not None and rt.display is not None
    runtime_mod._live.discard(rt)  # 假进程没有真实退出回调，清理本测试的登记


@pytest.mark.skipif(sys.platform == "win32", reason="ps / SIGKILL")
def test_kill_tree_kills_children_too():
    p = subprocess.Popen(["sh", "-c", "sleep 300 & sleep 300 & wait"])
    try:
        for _ in range(50):
            kids = shutdown.descendants([p.pid])
            if len(kids) == 2:
                break
            time.sleep(0.1)
        assert len(kids) == 2
        killed = shutdown.kill_tree([p.pid])
        assert set(killed) == {p.pid, *kids}
        assert p.wait(timeout=5) != 0
        for k in kids:  # 孩子也没了（被杀后由 init 回收，稍等一下）
            for _ in range(50):
                try:
                    os.kill(k, 0)
                except OSError:
                    break
                time.sleep(0.1)
            else:
                raise AssertionError(f"子进程 {k} 还在")
    finally:
        if p.poll() is None:
            p.kill()


# ---------- 调度器：在跑的定时任务不干等 ----------
async def test_scheduler_cancels_running_jobs_on_stop(app, monkeypatch):
    monkeypatch.setattr("pam.tasking.tasks.STOP_GRACE_S", 0.2)
    sch, log = mk(app, Scheduler), []
    job = asyncio.ensure_future(_working(log, "job"))
    quick = asyncio.ensure_future(asyncio.sleep(0.05))  # 快收尾的让它收完
    for t in (job, quick):
        sch.running.add(t)
        t.add_done_callback(sch.running.discard)
    stop = asyncio.Event()
    stop.set()
    t0 = time.monotonic()
    await sch.run_forever(stop)
    assert time.monotonic() - t0 < 2
    assert job.cancelled() and log == ["cancel:job"] and quick.done() and not quick.cancelled()


# ---------- 整个关停：浏览器在调度器之前；到点强退 ----------
def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


async def test_serve_closes_browser_before_waiting_for_scheduler(app, tmp_path, monkeypatch):
    """收到停止信号：浏览器先关，然后才等调度器收尾（旧顺序先等调度器 35 s，浏览器排在最后）。"""
    from pam.entry.gateway import serve

    order = []
    browser_started = asyncio.Event()

    async def drain(self):
        # 调度器的 drain 在 stop.set() 时由循环的 stop 事件触发，浏览器要等 resume 阶段（quiesce / farewell / procs.stop）走完才开始关，
        # 所以不能用固定 sleep 和它赛跑（机器一忙就反过来）；改成：drain 等浏览器开关，等不到（浏览器被排在调度器后面）5 s 后才收尾
        try:
            await asyncio.wait_for(browser_started.wait(), 5)
        except asyncio.TimeoutError:
            pass
        order.append("scheduler")

    async def close_browsers(self):
        order.append("browser")
        browser_started.set()

    monkeypatch.setattr(Scheduler, "drain", drain)
    monkeypatch.setattr(BrowserManager, "shutdown", close_browsers)
    get_manager(app)
    stop = asyncio.Event()
    t = asyncio.ensure_future(serve(app, ["127.0.0.1"], _free_port(), tmp_path, stop))
    await asyncio.sleep(0.5)
    assert not t.done()
    stop.set()
    await asyncio.wait_for(t, 20)
    assert order == ["browser", "scheduler"]


async def test_shutdown_limit_kills_browsers_and_exits(monkeypatch):
    """整个关停的上限：到点还没退，先结束浏览器进程，再强制退出（退出码 1）；重复 arm 只算第一次。"""
    monkeypatch.setattr(shutdown, "_armed", None)
    log = []
    t = shutdown.arm(0.1, kill=lambda: log.append("kill-browsers"), exit=lambda code: log.append(f"exit:{code}"))
    assert shutdown.arm(60, kill=lambda: log.append("again"), exit=lambda code: log.append("again")) is t and t.daemon
    await asyncio.sleep(0.5)
    assert log == ["kill-browsers", "exit:1"]


async def test_shutdown_limit_still_exits_when_kill_fails(monkeypatch):
    monkeypatch.setattr(shutdown, "_armed", None)
    log = []

    def boom():
        raise RuntimeError("ps 不在")

    shutdown.arm(0.05, kill=boom, exit=lambda code: log.append(code))
    await asyncio.sleep(0.4)
    assert log == [1]


def test_stop_signal_arms_the_limit():
    """pam serve 的信号处理：收到停止信号就开始计时（不是等关停流程走到某一步才开始）。"""
    import inspect

    from pam import cli

    src = inspect.getsource(cli.cmd_serve)
    assert "shutdown.arm()" in src and src.index("shutdown.arm()") < src.index("stop.set()")
