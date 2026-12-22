# 执行资源配额（pam.jobs.resources）的验收：池只按资源建、改容量就地生效、共用资源的类型合在一起限、等审批不占资源、usage 与准入同一份账。
from __future__ import annotations

import asyncio
import threading

import pytest

from pam.jobs import policy, resources, run_center
from pam.jobs.resources import ResourceQuota


def _quota(capacities: dict[str, int]) -> ResourceQuota:
    return ResourceQuota(lambda resource_id: capacities[resource_id])


async def test_changing_capacity_mutates_the_same_pool_and_keeps_usage():
    quota = _quota({"model": 2})
    first = await quota.acquire("model", "run-1")
    second = await quota.acquire("model", "run-2")
    pool_before = quota._pools["model"]
    quota.set_capacity("model", 1)  # 调小：在跑的两个照常跑完
    assert quota._pools["model"] is pool_before and quota.resource_ids() == ["model"]
    assert quota.usage("model").occupied == 2 and quota.usage("model").capacity == 1
    waiting = asyncio.ensure_future(quota.acquire("model", "run-3"))
    await asyncio.sleep(0.01)
    assert not waiting.done() and quota.usage("model").waiting == 1
    quota.release(first)
    await asyncio.sleep(0.01)
    assert not waiting.done()  # 还有一个在跑，新容量 1 已满
    quota.release(second)
    third = await asyncio.wait_for(waiting, 1)
    assert quota.usage("model").holders == ("run-3",)
    quota.set_capacity("model", 3)  # 调大也是同一个池
    assert quota._pools["model"] is pool_before
    quota.release(third)
    assert quota.usage("model").occupied == 0


async def test_configured_capacity_change_also_mutates_the_existing_pool():
    capacities = {"heavy": 1}
    quota = _quota(capacities)
    ticket = await quota.acquire("heavy", "run-1")
    pool_before = quota._pools["heavy"]
    capacities["heavy"] = 2  # 配置改了：下一次进池就按新容量放行
    second = await asyncio.wait_for(quota.acquire("heavy", "run-2"), 1)
    assert quota._pools["heavy"] is pool_before and quota.usage("heavy").occupied == 2
    quota.release(ticket)
    quota.release(second)


async def test_two_kinds_mapped_to_one_resource_are_bounded_together(app):
    policy.override_resource("shared_disk", 1)
    policy.override("kind_a", where="thread", resource="shared_disk", timeout_s=5)
    policy.override("kind_b", where="thread", resource="shared_disk", timeout_s=5)
    assert policy.spec("kind_a").resource == policy.spec("kind_b").resource == "shared_disk"
    active, peak, release = [0], [0], threading.Event()
    lock = threading.Lock()

    def work():
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
        release.wait(2)
        with lock:
            active[0] -= 1

    jm = app.job_manager
    first = asyncio.ensure_future(jm.thread(work, kind="kind_a"))
    second = asyncio.ensure_future(jm.thread(work, kind="kind_b"))
    await asyncio.sleep(0.1)
    usage = jm.resources.usage("shared_disk")
    assert usage.occupied == 1 and usage.waiting == 1 and peak[0] == 1
    release.set()
    await asyncio.gather(first, second)
    assert peak[0] == 1 and jm.resources.usage("shared_disk").occupied == 0


def test_start_thread_and_async_thread_share_the_same_pool(app):
    policy.override_resource("shared_net", 1)
    policy.override("kind_net", where="thread", resource="shared_net", timeout_s=5)
    quota = resources.shared()
    gate, started = threading.Event(), threading.Event()

    def hold():
        started.set()
        gate.wait(3)

    holder = app.job_manager.bg.start_thread(hold, kind="kind_net")
    assert started.wait(2)
    assert quota.usage("shared_net").occupied == 1 and app.job_manager.resources is quota
    gate.set()
    holder.join(3)
    assert quota.usage("shared_net").occupied == 0


async def test_a_run_awaiting_approval_holds_no_model_resource(app):
    quota = app.job_manager.resources
    quota.set_capacity("scheduled", 1)
    waiting_for_approval = run_center.Slot(app, "scheduled", "run-approval")
    await waiting_for_approval.acquire()
    token = run_center.SLOT.set(waiting_for_approval)
    try:
        async with run_center.yielded():  # 等审批：仍在办，执行资源还回去
            assert quota.usage("scheduled").occupied == 0
            other = run_center.Slot(app, "scheduled", "run-other")
            await asyncio.wait_for(other.acquire(), 1)  # 别的运行这时拿得到唯一的执行位
            assert quota.usage("scheduled").holders == ("run-other",)
            other.release()
        assert quota.usage("scheduled").holders == ("run-approval",)  # 批完重新拿票
    finally:
        run_center.SLOT.reset(token)
        waiting_for_approval.release()


async def test_usage_is_the_same_record_admission_decides_on(app):
    quota = app.job_manager.resources
    quota.set_capacity("heavy", 1)
    ticket = await quota.acquire("heavy", "job-1")
    assert not quota.has_room("heavy")
    blocked = asyncio.ensure_future(quota.acquire("heavy", "job-2"))
    await asyncio.sleep(0.01)
    usage = quota.usage("heavy")
    assert (usage.capacity, usage.occupied, usage.waiting, usage.holders) == (1, 1, 1, ("job-1",))
    from pam.jobs import pools

    assert pools.POOLS["heavy"].owner_used(app) == usage.occupied and pools.POOLS["heavy"].limit(app) == usage.capacity
    status_row = next(r for r in app.job_manager.status()["resources"] if r["resource_id"] == "heavy")
    assert status_row == {"resource_id": "heavy", "capacity": 1, "occupied": 1, "waiting": 1, "holders": ["job-1"]}
    quota.release(ticket)
    second = await asyncio.wait_for(blocked, 1)
    assert quota.usage("heavy").holders == ("job-2",)
    quota.release(second)


async def test_each_parallel_step_holds_its_own_ticket():
    quota = _quota({"thread": 4})
    tickets = await asyncio.gather(*(quota.acquire("thread", f"step-{index}") for index in range(3)))
    assert len({ticket.ticket_id for ticket in tickets}) == 3
    assert sorted(quota.usage("thread").holders) == ["step-0", "step-1", "step-2"]
    quota.release(tickets[1])
    quota.release(tickets[1])  # 同一张票还两次只算一次
    assert sorted(quota.usage("thread").holders) == ["step-0", "step-2"]


async def test_cancelled_waiter_leaves_the_queue_without_leaking():
    quota = _quota({"model": 1})
    held = await quota.acquire("model", "run-1")
    waiter = asyncio.ensure_future(quota.acquire("model", "run-2"))
    await asyncio.sleep(0.01)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert quota.usage("model").waiting == 0
    quota.release(held)
    assert quota.usage("model").occupied == 0


def test_a_resource_without_configured_capacity_is_refused():
    with pytest.raises(KeyError):
        policy.resource_capacity("never_declared")
    assert policy.spec("asr_decode").resource == ""  # resource = "none"：只登记和计时
    assert policy.spec("db_checkpoint").resource == "db_checkpoint" and policy.resource_capacity("db_checkpoint") == 1
