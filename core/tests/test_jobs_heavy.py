# 重活执行器（M33：jobs/heavy.py + jobs/policy.py + 对账 enforce + runs.status 的 heavy 一栏）。
# 顶层函数放在本模块里：子进程按名字 import 得到。子进程冷启动的耗时算进超时，所以超时用例给 3 秒而不是 1 秒。
from __future__ import annotations

from pam.jobs.registry import MIRRORED, NO_DELEGATION, NO_PARENT, NO_SESSION, OWNER_FAMILIAR, SYSTEM_ORIGIN

import asyncio
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from anyio import BrokenWorkerProcess

from pam.base import oscompat
from pam.jobs import run_center
from pam.jobs import heavy, policy
from pam.jobs import registry as R

KIND = "heavy_selftest"


# ---------- 在子进程 / 线程里跑的函数（必须是模块顶层） ----------
def sleep_forever(pid_file: str) -> str:
    Path(pid_file).write_text(str(os.getpid()))
    time.sleep(999)
    return "never"


def count_and_sleep(counter: str, delay: float) -> str:
    with open(counter, "a") as f:
        f.write("x\n")
    time.sleep(delay)
    return "done"


def span(log: str, delay: float) -> int:
    with open(log, "a") as f:
        f.write(f"s {time.time()}\n")
    time.sleep(delay)
    with open(log, "a") as f:
        f.write(f"e {time.time()}\n")
    return 1


def crash() -> None:
    os._exit(3)


def fail_once_counted(counter: str) -> str:
    with open(counter, "a") as f:
        f.write("x\n")
    raise ValueError("boom")


def make_result(n: int) -> dict:
    return {"n": n, "text": "中文"}


def block(seconds: float) -> str:
    time.sleep(seconds)
    return "late"


def add(a: int, b: int) -> int:
    return a + b


@pytest.fixture(autouse=True)
def _clean_policy():
    policy.reset()
    yield
    policy.reset()


def _record(app) -> list[tuple]:
    ev: list[tuple] = []
    app.job_manager.registry.listeners.append(lambda j, old, new: ev.append((j.job_id, new, j.reason_code, j.attempt, j.retry_of, j.result_path, j.result_len)))
    return ev


def _gone(pid: int) -> bool:
    return not oscompat.pid_alive(pid)  # Windows 上 os.kill(pid, 0) 会抛 WinError 87 / 直接结束进程


async def _wait_file(p: Path, t: float = 20.0) -> None:
    end = time.time() + t
    while not p.exists():
        assert time.time() < end, f"{p} 没有出现"
        await asyncio.sleep(0.02)


class Ticker:
    """事件循环最大延迟：每 10 毫秒睡一次，记最大的超出量。"""

    def __init__(self) -> None:
        self.max_gap = 0.0
        self._t: asyncio.Task | None = None

    async def __aenter__(self) -> "Ticker":
        async def loop() -> None:
            while True:
                t0 = time.monotonic()
                await asyncio.sleep(0.01)
                self.max_gap = max(self.max_gap, time.monotonic() - t0 - 0.01)

        self._t = asyncio.ensure_future(loop())
        return self

    async def __aexit__(self, *a) -> None:
        assert self._t is not None
        self._t.cancel()


# ---------- 1 超时：子进程被杀、记 failed(timeout)、事件循环不卡 ----------
async def test_timeout_kills_worker_and_records_failed_timeout(app, tmp_path):
    policy.override(KIND, timeout_s=3)
    ev = _record(app)
    pid_file = tmp_path / "pid"
    async with Ticker() as tk:
        with pytest.raises(TimeoutError):
            await app.job_manager.heavy(KIND, "t1", sleep_forever, str(pid_file))
    assert pid_file.exists()
    assert _gone(int(pid_file.read_text()))
    last = [e for e in ev if e[0] == f"{KIND}:t1"][-1]
    assert last[1] == R.FAILED and last[2] == "timeout"
    assert tk.max_gap < 0.5, tk.max_gap
    assert app.loop_monitor.snapshot()["loop_lag_max_ms"] < 500
    assert app.job_manager.registry.get(KIND, "t1") is None


# ---------- 2 同 (kind, key) 并发两次：只跑一次，拿同一个结果 ----------
async def test_same_kind_key_runs_once(app, tmp_path):
    counter = tmp_path / "count"
    a, b = await asyncio.gather(app.job_manager.heavy(KIND, "same", count_and_sleep, str(counter), 0.5),
                                app.job_manager.heavy(KIND, "same", count_and_sleep, str(counter), 0.5))
    assert a == b == "done"
    assert counter.read_text().count("x") == 1


# ---------- 3 取消：子进程不在，登记 cancelled ----------
async def test_cancel_kills_worker_and_records_cancelled(app, tmp_path):
    ev = _record(app)
    pid_file = tmp_path / "pid"
    t = asyncio.ensure_future(app.job_manager.heavy(KIND, "c1", sleep_forever, str(pid_file)))
    await _wait_file(pid_file)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert _gone(int(pid_file.read_text()))
    last = [e for e in ev if e[0] == f"{KIND}:c1"][-1]
    assert last[1] == R.CANCELLED
    assert app.job_manager.resources.usage("heavy").occupied == 0


async def test_one_waiter_cancelling_does_not_cancel_the_shared_run(app, tmp_path):
    counter = tmp_path / "count"
    t1 = asyncio.ensure_future(app.job_manager.heavy(KIND, "sh", count_and_sleep, str(counter), 1.0))
    t2 = asyncio.ensure_future(app.job_manager.heavy(KIND, "sh", count_and_sleep, str(counter), 1.0))
    await _wait_file(counter)
    t1.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t1
    assert await t2 == "done"


# ---------- 崩溃与重试 ----------
async def test_worker_crash_records_worker_crashed(app):
    ev = _record(app)
    with pytest.raises(BrokenWorkerProcess):
        await app.job_manager.heavy(KIND, "crash", crash)
    last = [e for e in ev if e[0] == f"{KIND}:crash"][-1]
    assert last[1] == R.FAILED and last[2] == "worker_crashed"


async def test_retries_are_new_registrations(app, tmp_path):
    policy.override(KIND, retries=1)
    ev = _record(app)
    counter = tmp_path / "count"
    with pytest.raises(ValueError):
        await app.job_manager.heavy(KIND, "r1", fail_once_counted, str(counter))
    assert counter.read_text().count("x") == 2
    fails = [e for e in ev if e[0] == f"{KIND}:r1" and e[1] == R.FAILED]
    assert [f[3] for f in fails] == [1, 2]
    assert fails[1][4] == f"{KIND}:r1" and fails[0][4] == ""
    assert all(f[2] == "error" for f in fails)


# ---------- 4 对账 enforce ----------
def _stale(reg, kind: str, key: str, state: str = R.RUNNING) -> R.Job:
    j = reg.begin(kind, key, label="old", via="heavy", counts=False, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    reg.jobs.pop(j.job_id, None)
    j.state, j.boot_id = state, "boot-old"
    reg.prev[j.job_id] = j
    return j


def test_reconcile_enforce_only_acts_on_heavy_kinds(app, monkeypatch):
    policy.override("t_never", replay="never")
    policy.override("t_safe", replay="safe")
    monkeypatch.setattr(policy, "reconcile_mode", lambda: "enforce")
    reg = app.job_manager.registry
    ev = _record(app)
    _stale(reg, "t_never", "a")
    _stale(reg, "t_safe", "b")
    other = reg.begin("loop_round", "g1", label="goal", state=R.RUNNING, claims=[("bg_agent", 1)], owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    reg.jobs.pop(other.job_id)
    other.boot_id = "boot-old"
    reg.prev[other.job_id] = other
    rep = app.job_manager.reconcile("boot")
    items = {i["job_id"]: i for i in rep["items"]}
    assert items["t_never:a"]["now"] == "failed" and items["t_never:a"]["reason"] == "outcome_unknown"
    assert any(e[0] == "t_never:a" and e[1] == R.FAILED and e[2] == "outcome_unknown" for e in ev)
    assert reg.get("t_never", "a") is None  # 不重新入队
    assert items["t_safe:b"]["now"] == "requeued"
    q = reg.get("t_safe", "b")
    assert q is not None and q.state == R.QUEUED
    assert items["loop_round:g1"]["now"] != "failed" or items["loop_round:g1"]["reason"] != "outcome_unknown"
    assert not any(e[0] == "loop_round:g1" and e[2] == "outcome_unknown" for e in ev)
    assert rep["mode"] == "enforce"


def test_reconcile_report_mode_changes_nothing_for_heavy(app, monkeypatch):
    policy.override("t_never", replay="never")
    monkeypatch.setattr(policy, "reconcile_mode", lambda: "report")
    reg = app.job_manager.registry
    ev = _record(app)
    _stale(reg, "t_never", "a")
    app.job_manager.reconcile("boot")
    assert not any(e[2] == "outcome_unknown" for e in ev)


async def test_requeued_safe_job_is_adopted_when_resubmitted(app, tmp_path, monkeypatch):
    policy.override("t_safe", replay="safe", where="process")
    reg = app.job_manager.registry
    _stale(reg, "t_safe", "b")
    monkeypatch.setattr(policy, "reconcile_mode", lambda: "enforce")
    app.job_manager.reconcile("boot")
    enq = reg.get("t_safe", "b").enq_at
    assert await app.job_manager.heavy("t_safe", "b", add, 1, 2) == 3
    assert reg.get("t_safe", "b") is None and enq > 0


# ---------- 5 结果文件 ----------
async def test_file_result_is_written_atomically_and_registered_by_path(app):
    policy.override(KIND, result="file")
    ev = _record(app)
    path = await app.job_manager.heavy(KIND, "f1", make_result, 7)
    assert json.loads(Path(path).read_text(encoding="utf-8")) == {"n": 7, "text": "中文"}
    assert Path(path).parent == app.cfg.data_dir / "work"
    last = [e for e in ev if e[0] == f"{KIND}:f1"][-1]
    assert last[1] == R.SUCCEEDED and last[5] == path and last[6] == Path(path).stat().st_size
    assert [p.name for p in Path(path).parent.iterdir()] == [Path(path).name]


def test_write_atomic_leaves_nothing_when_it_crashes_midway(tmp_path, monkeypatch):
    target = tmp_path / "work" / "x.json"

    def boom(*a, **k):
        raise OSError("disk")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        heavy.write_atomic(target, b"{}")
    assert not target.exists()
    assert list(target.parent.iterdir()) == []


async def test_inline_result_over_cap_fails(app):
    policy.override(KIND, output_cap=10)
    with pytest.raises(heavy.OutputTooLarge):
        await app.job_manager.heavy(KIND, "big", make_result, 1)


# ---------- 6 名额：最多 2 个在跑，不占在办总数 ----------
async def test_pool_limit_two_and_not_counted_in_jobs(app, tmp_path):
    policy.override_resource("heavy", 2)
    log = tmp_path / "span.log"
    reg = app.job_manager.registry
    quota = app.job_manager.resources
    tasks = [asyncio.ensure_future(app.job_manager.heavy(KIND, f"p{i}", span, str(log), 0.8)) for i in range(3)]
    peak_heavy = peak_jobs = 0
    while not all(t.done() for t in tasks):
        peak_heavy = max(peak_heavy, quota.usage("heavy").occupied)
        peak_jobs = max(peak_jobs, reg.used("jobs"))
        await asyncio.sleep(0.02)
    await asyncio.gather(*tasks)
    assert peak_heavy == 2 and peak_jobs == 0
    cur = best = 0
    for line in sorted(log.read_text().splitlines(), key=lambda s: float(s.split()[1])):
        cur += 1 if line[0] == "s" else -1
        best = max(best, cur)
    assert best == 2


# ---------- 7 分步开关全关（出厂默认）时照样登记，runs.status 有这一栏 ----------
async def test_registered_and_listed_in_run_center_with_all_flags_off(app, tmp_path, monkeypatch):
    monkeypatch.setattr(app.llm, "gate", SimpleNamespace(status=lambda: {}), raising=False)  # 假模型没有模型门；runs.status 只读它的名额
    log = tmp_path / "span.log"
    t = asyncio.ensure_future(app.job_manager.heavy(KIND, "rc", span, str(log), 0.8, label="测试重活"))
    await _wait_file(log)
    rows = run_center.status(app)["heavy"]
    assert [(r["kind"], r["key"], r["label"], r["state"]) for r in rows] == [(KIND, "rc", "测试重活", R.RUNNING)]
    assert rows[0]["started_at"] and rows[0]["ended_at"] is None
    await t
    assert run_center.status(app)["heavy"] == []


# ---------- 8 thread 分支 ----------
async def test_thread_where_times_out_and_registers(app):
    policy.override("t_thread", where="thread", timeout_s=0.3)
    ev = _record(app)
    with pytest.raises(TimeoutError):
        await app.job_manager.heavy("t_thread", "a", block, 1.0)
    last = [e for e in ev if e[0] == "t_thread:a"][-1]
    assert last[1] == R.FAILED and last[2] == "timeout"
    assert await app.job_manager.heavy("t_thread", "ok", add, 1, 2) == 3


async def test_thread_without_resource_does_not_queue(app):
    policy.override_resource("t_full_res", 1)
    policy.override("t_full", where="thread", resource="t_full_res", timeout_s=10)
    policy.override("t_free", where="thread", resource="none", timeout_s=10)
    ev = _record(app)
    reg = app.job_manager.registry
    hold = asyncio.ensure_future(app.job_manager.heavy("t_full", "h1", block, 1.0))
    wait = asyncio.ensure_future(app.job_manager.heavy("t_full", "h2", block, 0.1))
    await asyncio.sleep(0.2)
    assert reg.get("t_full", "h1").state == R.RUNNING and reg.get("t_full", "h2").state == R.QUEUED  # 名额占满，第二个在排队
    t0 = time.monotonic()
    assert await app.job_manager.heavy("t_free", "f", add, 1, 1) == 2
    assert time.monotonic() - t0 < 0.5
    ran = [e for e in ev if e[0] == "t_free:f"]
    assert ran and ran[-1][1] == R.SUCCEEDED  # 只登记、不排队（不占执行资源）
    assert app.job_manager.resources.usage("t_full_res").holders == ("t_full:h1",)
    await asyncio.gather(hold, wait)


# ---------- 入口校验与策略表 ----------
async def test_entry_rejects_non_toplevel_functions(app):
    with pytest.raises(TypeError):
        await app.job_manager.heavy(KIND, "bad", lambda: 1)
    with pytest.raises(ValueError):
        await app.job_manager.heavy(KIND, "bad2", add, "x" * 100000, 1)
    assert app.job_manager.registry.get(KIND, "bad") is None


def test_policy_defaults_and_toml_values():
    sp = policy.spec(KIND)
    assert (sp.where, sp.resource, sp.replay, sp.result, sp.retries, sp.grace_s, sp.drain) == ("process", "heavy", "never", "inline", 0, 1.0, "cancel")
    assert sp.timeout_s == 30 and sp.counts_now is False
    assert policy.resource_capacity("heavy") == 2 and policy.resource_capacity("thread") == 8 and policy.work("output_file_max_mb", 0) == 16
    unknown = policy.spec("nobody")
    assert unknown.where == "process" and unknown.timeout_s == 600.0 and unknown.counts_now is False
    policy.override("t_bad", where="nonsense", replay="x", timeout_s=-1)
    bad = policy.spec("t_bad")
    assert (bad.where, bad.replay, bad.timeout_s) == ("process", "never", 600.0)


async def test_stop_heavy_cancels_running_and_waits_for_exit(app, tmp_path):
    pid_file = tmp_path / "pid"
    t = asyncio.ensure_future(app.job_manager.heavy(KIND, "s1", sleep_forever, str(pid_file)))
    await _wait_file(pid_file)
    res = await app.job_manager.stop_heavy(2.0)
    assert res["cancelled"] == 1 and res["left"] == []
    with pytest.raises(asyncio.CancelledError):
        await t
    assert _gone(int(pid_file.read_text()))
