# 作业领域的结构修复（repair-jobs）：取消、领取、结束读同一份持久事实。
#   · 取消落成 task_runs 的终态 + 链根上的 cancel_requested_at；领取（Scheduler.claim 的续领分支）、开跑（Tasks.run 的资格 CAS）、
#     结束（_finish）与接续（add_continuation）都读它；
#   · 同一 run_id 只有一个启动 owner（run_tasks，登记在第一个 await 之前）：后来的调用只 shield 等待，不取票、不清理；
#   · 取消 ≠ 退出：取消只提交意图，执行资源由执行体真正退出时才归还；准入票归那一次执行体，不跨接续转交。
# 跑：uv run pytest tests/test_repair_jobs.py
from __future__ import annotations

import asyncio
import contextlib

import pytest

from pam.jobs import run_ledger
from pam.store.db import dumps, now
from pam.tasking.tasks import Scheduler


def make_task(app, key: str = "interval@1h", title: str = "每周整理") -> dict:
    return app.tasks.create(title, "整理一下资料", key)


def claim_scheduled(app, task: dict) -> str:
    rid = app.tasks.claim_run(task["job_id"], "scheduled", due_at=app.tasks.get(task["job_id"])["next_run_at"])
    assert rid
    return rid


def run_row(app, rid: str) -> dict:
    row = app.db.one("SELECT * FROM task_runs WHERE run_id=?", (rid,))
    assert row is not None
    return row


def mark_running(app, rid: str) -> None:
    with app.db.write() as c:
        c.execute("UPDATE task_runs SET status='running', started_at=? WHERE run_id=?", (now(), rid))


def queued_continuation(app, parent: str) -> dict | None:
    return app.db.one("SELECT * FROM task_runs WHERE continues_run_id=? AND status='queued'", (parent,))


def count_calls(monkeypatch, gate, quota) -> dict:
    """owner 实际做了几次准入 / 还准入票 / 拿执行资源票：验收要的是次数，不是「看起来没跑」。"""
    calls = {"admit": 0, "gate_release": 0, "acquire": 0}
    real_admit, real_gate_release, real_acquire = gate.admit, gate.release, quota.acquire

    async def admit(*a, **k):
        calls["admit"] += 1
        return await real_admit(*a, **k)

    def gate_release(key):
        calls["gate_release"] += 1
        return real_gate_release(key)

    async def acquire(resource_id: str, run_id: str):
        if resource_id == "scheduled":
            calls["acquire"] += 1
        return await real_acquire(resource_id, run_id)

    monkeypatch.setattr(gate, "admit", admit)
    monkeypatch.setattr(gate, "release", gate_release)
    monkeypatch.setattr(quota, "acquire", acquire)
    return calls


# ---------- 取消是持久事实：多拍 / 重启都不能再领取 ----------
def test_cancelled_queued_run_is_terminal_and_never_reclaimed(app):
    Scheduler(app, app.db, app.cfg)
    task = make_task(app)
    rid = claim_scheduled(app, task)
    got = app.tasks.cancel_run(rid)
    assert got == {"status": "cancelled", "run_id": rid, "executing": False}
    row = run_row(app, rid)
    assert row["status"] == "cancelled" and row["finished_at"] is not None and row["error"] == "stopped"
    assert row["cancel_requested_at"] is not None  # 取消意图写在这一次执行的链根上，不是只在内存 / 登记表里
    assert app.tasks.claim_run(task["job_id"], "continuation", continuation_id=rid) is None  # 续领不认它
    at = now() + 60
    assert rid not in Scheduler(app, app.db, app.cfg).claim(at)  # 推进一拍不认领
    app.tasks.run_tasks.clear()  # 重启：进程里的东西都没了，只剩库
    app.tasks.user_stopped.clear()
    assert rid not in Scheduler(app, app.db, app.cfg).claim(at)  # 重启后也不认领
    # 下一次计划执行是新的一条链（新 root），不被旧的取消影响
    nxt = app.tasks.get(task["job_id"])["next_run_at"]
    assert nxt and nxt > at
    fresh = app.tasks.claim_run(task["job_id"], "scheduled", due_at=nxt)
    assert fresh and fresh != rid
    assert run_row(app, fresh)["root_run_id"] == fresh and run_row(app, fresh)["cancel_requested_at"] is None


# ---------- 开跑资格：拿到资源后仍要按同一事务判定 ----------
async def test_cancel_while_waiting_for_the_execution_slot_never_starts(app, monkeypatch):
    Scheduler(app, app.db, app.cfg, concurrency=1)
    task = make_task(app)
    rid = claim_scheduled(app, task)
    ran = []

    async def execute(t, trigger, r, when):
        ran.append(r)
        return "ok", None

    monkeypatch.setattr(app.tasks, "_execute", execute)
    blocker = await app.job_manager.resources.acquire("scheduled", "blocker-run")  # 唯一执行位被占着
    runner = asyncio.create_task(app.tasks.run(rid))
    await asyncio.sleep(0.1)
    assert ran == [] and app.tasks.run_tasks.get(rid) is runner
    got = app.tasks.cancel_run(rid)
    assert got["executing"] is False  # 还没有执行体开跑：取消直接落成终态（运行行仍旧是 queued，等资源的那段不再有资格）
    app.job_manager.resources.release(blocker)
    out = await asyncio.wait_for(runner, 5)
    assert ran == []  # 资格 CAS 更新 0 行：一次都没开跑
    assert out["status"] == "cancelled"
    usage = app.job_manager.resources.usage("scheduled")
    assert usage.occupied == 0  # 拿到的那张执行资源票已经还了
    assert rid not in app.tasks.run_tasks


# ---------- 取消优先于迟到的结果，且结束结果只提交一次 ----------
def test_late_success_cannot_overwrite_the_cancel(app):
    task = make_task(app)
    rid = claim_scheduled(app, task)
    mark_running(app, rid)
    got = app.tasks.cancel_run(rid)
    assert got["executing"] is True
    assert run_row(app, rid)["status"] == "running"  # 取消已请求 ≠ 执行体已退出
    app.tasks._finish(app.tasks.get(task["job_id"]), rid, "scheduled", "succeeded", "做完了", None, None)
    row = run_row(app, rid)
    assert (row["status"], row["error"], row["result"]) == ("cancelled", "stopped", "")
    app.tasks._finish(app.tasks.get(task["job_id"]), rid, "scheduled", "succeeded", "又做完了", None, None)
    again = run_row(app, rid)
    assert (again["status"], again["result"], again["finished_at"]) == (row["status"], row["result"], row["finished_at"])


# ---------- 取消先提交则接续不能再生（失败重试 / 审批恢复同一条路） ----------
def test_cancel_closes_queued_retry_and_blocks_new_continuations(app):
    task = make_task(app)
    parent = claim_scheduled(app, task)
    mark_running(app, parent)
    child = app.tasks.add_continuation(parent, "failed", ready_at=now())
    assert child and run_row(app, child)["status"] == "queued"
    app.tasks.cancel_run(parent)
    assert run_row(app, child)["status"] == "cancelled"  # 本链还没开跑的尝试在同一事务里收掉
    assert app.tasks.add_continuation(parent, "failed", ready_at=now()) is None
    assert app.tasks.add_continuation(parent, "interrupted", ready_at=now()) is None
    assert queued_continuation(app, parent) is None


def test_approval_resume_after_cancel_does_not_create_a_continuation(app):
    task = make_task(app)
    parent = claim_scheduled(app, task)
    mark_running(app, parent)
    with app.db.write() as c:  # 一张已经批准、还没恢复的卡（later 记了它属于这次运行）
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,created_at,job_id,later) "
                  "VALUES(?,?,?,?,?,?,?,?,?,?)",
                  ("appr_cancel", "message.send", "{}", "{}", "schedule", "sid_x", "approved", now(), task["job_id"],
                   dumps({"run_id": parent, "parked_at": 1})))
    app.tasks.cancel_run(parent)
    assert app.tasks.queue_approvals() == 0
    assert queued_continuation(app, parent) is None


# ---------- 唯一启动 owner：后来的调用只等，不取票、不清理 ----------
async def test_second_starter_is_only_a_joiner(app, monkeypatch):
    Scheduler(app, app.db, app.cfg)
    gate, quota = app.job_manager.gate, app.job_manager.resources
    calls = count_calls(monkeypatch, gate, quota)
    entered, release = asyncio.Event(), asyncio.Event()

    async def execute(*a):
        entered.set()
        await release.wait()
        return "ok", None

    monkeypatch.setattr(app.tasks, "_execute", execute)
    task = make_task(app)
    rid = claim_scheduled(app, task)
    owner = asyncio.create_task(Scheduler(app, app.db, app.cfg)._run(rid))
    await asyncio.wait_for(entered.wait(), 5)
    assert app.tasks.run_tasks.get(rid) is owner
    real_run, joined = app.tasks.run, asyncio.Event()

    async def join_run(run_id: str):
        joined.set()
        return await real_run(run_id)

    joiner = asyncio.create_task(join_run(rid))
    await asyncio.wait_for(joined.wait(), 5)
    assert not joiner.done()
    assert calls["admit"] == 1 and calls["acquire"] == 1  # 只有 owner 取票
    held = gate.tickets.get(f"sched:{task['job_id']}")
    assert held is not None and held.state == "held"
    joiner.cancel()  # 取消 joiner：它不得动 owner 的票与登记
    with contextlib.suppress(asyncio.CancelledError):
        await joiner
    assert app.tasks.run_tasks.get(rid) is owner
    assert gate.tickets.get(f"sched:{task['job_id']}") is not None
    assert quota.usage("scheduled").occupied == 1
    release.set()
    await asyncio.wait_for(owner, 5)
    assert run_row(app, rid)["status"] == "succeeded"
    assert calls["admit"] == 1 and calls["gate_release"] == 1 and calls["acquire"] == 1  # 各自只发生一次
    assert f"sched:{task['job_id']}" not in gate.tickets
    assert quota.usage("scheduled").occupied == 0


async def test_same_coroutine_re_entry_is_refused(app):
    """同一协程再去开跑同一条运行：明确拒绝（不递归启动、不覆盖 owner 登记）。"""
    task = make_task(app)
    rid = claim_scheduled(app, task)
    app.tasks.run_tasks[rid] = asyncio.current_task()
    with pytest.raises(RuntimeError):
        await app.tasks.run(rid)
    assert app.tasks.run_tasks[rid] is asyncio.current_task()


# ---------- 取消 ≠ 退出：资源在真实退出前不归还 ----------
async def test_cancel_does_not_release_the_slot_before_the_body_exits(app, monkeypatch):
    Scheduler(app, app.db, app.cfg, concurrency=1)
    started, release = asyncio.Event(), asyncio.Event()

    async def execute(*a):
        started.set()
        await release.wait()
        return "ok", None

    monkeypatch.setattr(app.tasks, "_execute", execute)
    task = make_task(app)
    rid = claim_scheduled(app, task)
    runner = asyncio.create_task(app.tasks.run(rid))
    await asyncio.wait_for(started.wait(), 5)
    quota = app.job_manager.resources
    assert not quota.has_room("scheduled")
    assert app.tasks.cancel_run(rid)["executing"] is True
    assert run_row(app, rid)["status"] == "running"  # 只提交了取消意图
    assert not quota.has_room("scheduled")  # 旧执行体还在真跑：执行位不能被新任务重用
    release.set()
    done = await asyncio.wait_for(runner, 5)
    assert (done["status"], done["error"]) == ("cancelled", "stopped")
    assert quota.has_room("scheduled") and quota.usage("scheduled").occupied == 0


# ---------- 准入票归那一次执行体：不跨接续转交 ----------
async def test_failed_run_returns_its_gate_ticket_before_the_retry_starts(app, monkeypatch):
    Scheduler(app, app.db, app.cfg)
    gate = app.job_manager.gate
    task = make_task(app)
    seen = {}

    async def boom(*a):
        seen["held"] = f"sched:{task['job_id']}" in gate.tickets
        raise RuntimeError("模型挂了")

    monkeypatch.setattr(app.tasks, "_execute", boom)
    rid = claim_scheduled(app, task)
    out = await app.tasks.run(rid)
    assert out["status"] == "failed" and seen.get("held") is True  # 这次执行体真的持有过准入票
    child = queued_continuation(app, rid)
    assert child is not None
    assert f"sched:{task['job_id']}" not in gate.tickets  # 上一执行体退出就把票还了，不留 HELD 给还没开跑的接续
    app.tasks.cancel_run(child["run_id"])
    assert f"sched:{task['job_id']}" not in gate.tickets  # 取消接续不会遗留 HELD


# ---------- 启动恢复只接续有证据可恢复的实例 ----------
def test_recover_closes_a_user_cancelled_chain_without_continuing(app):
    task = make_task(app)
    rid = claim_scheduled(app, task)
    mark_running(app, rid)
    app.tasks.cancel_run(rid)  # 用户停过：意图在根行上
    assert run_row(app, rid)["status"] == "running"
    assert app.tasks.recover() == 1
    row = run_row(app, rid)
    assert (row["status"], row["error"]) == ("cancelled", "stopped")
    assert queued_continuation(app, rid) is None  # 取消链里不再新开执行


def test_recover_keeps_an_unknown_outer_action_and_does_not_auto_retry(app):
    task = make_task(app)
    rid = claim_scheduled(app, task)
    mark_running(app, rid)
    run_ledger.record(app.db, rid, rid, "message.send", {"recipient": "bob@example.com"}, "发邮件", pending=True)
    assert app.tasks.recover() == 1
    assert queued_continuation(app, rid) is None  # 对外动作结果未知：不自动重跑，也不假称成功
    row = run_row(app, rid)
    assert (row["status"], row["reason_code"]) == ("failed", "interrupted")


def test_recover_still_continues_a_clean_interrupted_run(app):
    """正常路径：没有取消、没有未决对外动作的中断，照旧按重试链接续一次。"""
    task = make_task(app)
    rid = claim_scheduled(app, task)
    mark_running(app, rid)
    assert app.tasks.recover() == 1
    child = queued_continuation(app, rid)
    assert child is not None and child["trigger"] == "interrupted" and child["attempt"] == 2
    assert app.tasks.get(task["job_id"])["retry_count"] == 1
    assert app.tasks.recover() == 0  # 幂等：同一条链不会多出第二条接续


# ---------- 运行中心的停止目标就是这次运行的 run_id ----------
def test_run_center_stop_target_is_the_run_id(app):
    from pam.jobs import ui as jobs_ui

    Scheduler(app, app.db, app.cfg)
    task = make_task(app)
    rid = claim_scheduled(app, task)
    row = next(r for r in jobs_ui.payload(app)["rows"] if r["key"] == f"sched:{task['job_id']}")
    assert row["stop"] == {"kind": "scheduled", "key": rid}
