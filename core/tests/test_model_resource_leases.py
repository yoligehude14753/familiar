"""独立 SQLite 资源租约 authority 的回归测试（合成文件，不接真实数据/服务）。

覆盖：字段校验、同 Core/跨 Core 名额持久共享、到期回收、租约 fencing/幂等，
以及 multiprocessing spawn 两个独立进程同时争最后一槽只产生一张 grant。
"""
from __future__ import annotations

import multiprocessing as mp
from pathlib import Path

import pytest

from pam.model.resource_lease_store import (
    MAX_TTL_S,
    LeaseStatus,
    ResourceLeaseStore,
)


class FakeClock:
    def __init__(self, now: float) -> None:
        self.now = float(now)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += float(seconds)


BAD_IDS = [
    "",
    " ",
    " core",
    "core ",
    "co re",
    "co\nre",
    "co\x00re",
    "x" * 257,
    1,
    True,
    None,
    b"core",
]

BAD_ATTEMPTS = [0, -1, True, False, 1.0, "1", None, 2**63]

BAD_TTLS = [
    0,
    0.0,
    -1,
    -0.01,
    True,
    False,
    float("nan"),
    float("inf"),
    float("-inf"),
    "5",
    None,
    MAX_TTL_S + 0.001,
    10**400,
]


def _spawn_acquire_worker(
    db_path: str,
    resource_id: str,
    owner_core: str,
    owner_task: str,
    attempt: int,
    ttl_s: float,
    barrier,
    out_queue,
) -> None:
    """spawn 子进程入口：等待同一屏障后同时争抢一个资源槽。"""
    try:
        store = ResourceLeaseStore(db_path)
        barrier.wait(timeout=20)
        result = store.acquire(resource_id, owner_core, owner_task, attempt, ttl_s)
        out_queue.put({
            "owner_core": owner_core,
            "status": result.status.value,
            "lease_id": result.lease_id,
            "expires_at": result.expires_at,
        })
    except BaseException as exc:  # 子进程异常也要回传，父进程才能及时回收
        try:
            out_queue.put({"owner_core": owner_core, "status": "error", "error": repr(exc)})
        except Exception:
            pass


def test_field_validation_rejects_bad_inputs_without_mutating(tmp_path):
    clock = FakeClock(100.0)
    store = ResourceLeaseStore(tmp_path / "leases.sqlite3", clock=clock)

    for bad in BAD_IDS:
        with pytest.raises(ValueError):
            store.configure(bad, 1)
    for bad in [0, -1, True, False, 1.0, "1", None, 2**63]:
        with pytest.raises(ValueError):
            store.configure("gpu", bad)

    assert store.active_count("gpu") == 0
    assert store.acquire("gpu", "core-a", "task-1", 1, 5.0).status == LeaseStatus.CAPACITY_UNAVAILABLE
    assert store.active_count("unconfigured") == 0
    assert store.configure("gpu", 2).capacity == 2

    bad_calls = [
        {"resource_id": bad} for bad in BAD_IDS
    ] + [
        {"owner_core": bad} for bad in BAD_IDS
    ] + [
        {"owner_task": bad} for bad in BAD_IDS
    ] + [
        {"attempt": bad} for bad in BAD_ATTEMPTS
    ] + [
        {"ttl_s": bad} for bad in BAD_TTLS
    ]
    for override in bad_calls:
        kwargs = {
            "resource_id": "gpu",
            "owner_core": "core-a",
            "owner_task": "task-1",
            "attempt": 1,
            "ttl_s": 5.0,
        }
        kwargs.update(override)
        with pytest.raises(ValueError):
            store.acquire(**kwargs)
    assert store.active_count("gpu") == 0

    granted = store.acquire("gpu", "core-a", "task-1", 1, MAX_TTL_S)
    assert granted.status == LeaseStatus.GRANTED
    assert granted.lease_id
    assert granted.expires_at == pytest.approx(100.0 + MAX_TTL_S)

    lease_id = granted.lease_id
    for bad in BAD_IDS:
        with pytest.raises(ValueError):
            store.renew(bad, "core-a", 5.0)
        with pytest.raises(ValueError):
            store.renew(lease_id, bad, 5.0)
        with pytest.raises(ValueError):
            store.release(bad, "core-a")
        with pytest.raises(ValueError):
            store.release(lease_id, bad)
    for bad in BAD_TTLS:
        with pytest.raises(ValueError):
            store.renew(lease_id, "core-a", bad)
    assert store.active_count("gpu") == 1

    assert store.renew("lease_never_issued", "core-a", 5.0).status == LeaseStatus.LEASE_LOST
    assert store.release("lease_never_issued", "core-a").status == LeaseStatus.LEASE_LOST
    assert store.active_count("gpu") == 1


def test_same_core_and_cross_core_share_persistent_capacity(tmp_path):
    clock = FakeClock(1000.0)
    db_path = tmp_path / "shared-leases.sqlite3"
    store_a = ResourceLeaseStore(db_path, clock=clock)
    store_b = ResourceLeaseStore(db_path, clock=clock)

    store_a.configure("gpu", 2)
    first = store_a.acquire("gpu", "core-a", "task-1", 1, 30.0)
    second = store_a.acquire("gpu", "core-a", "task-2", 1, 30.0)
    assert first.status == LeaseStatus.GRANTED
    assert second.status == LeaseStatus.GRANTED
    assert first.lease_id != second.lease_id
    assert store_b.active_count("gpu") == 2

    third = store_b.acquire("gpu", "core-b", "task-3", 1, 30.0)
    assert third.status == LeaseStatus.CAPACITY_UNAVAILABLE
    assert third.lease_id is None
    assert third.capacity == 2
    assert third.active_count == 2
    assert store_a.active_count("gpu") == 2

    released = store_b.release(first.lease_id, "core-a")
    assert released.status == LeaseStatus.RELEASED
    assert released.lease_id == first.lease_id
    assert store_a.active_count("gpu") == 1

    third_retry = store_b.acquire("gpu", "core-b", "task-3", 1, 30.0)
    assert third_retry.status == LeaseStatus.GRANTED
    assert store_a.active_count("gpu") == 2

    store_a.configure("cpu", 1)
    cpu = store_b.acquire("cpu", "core-b", "task-9", 1, 10.0)
    assert cpu.status == LeaseStatus.GRANTED
    assert store_a.active_count("cpu") == 1
    assert store_a.active_count("gpu") == 2

    assert store_a.release(second.lease_id, "core-a").status == LeaseStatus.RELEASED
    assert store_a.release(third_retry.lease_id, "core-b").status == LeaseStatus.RELEASED
    assert store_b.release(cpu.lease_id, "core-b").status == LeaseStatus.RELEASED
    assert store_a.active_count("gpu") == 0
    assert store_b.active_count("cpu") == 0


def test_expiry_reclaims_capacity_and_expired_lease_cannot_act(tmp_path):
    clock = FakeClock(1000.0)
    store = ResourceLeaseStore(tmp_path / "expiry-leases.sqlite3", clock=clock)
    store.configure("gpu", 1)

    first = store.acquire("gpu", "core-a", "task-a", 1, 10.0)
    assert first.status == LeaseStatus.GRANTED
    assert first.expires_at == pytest.approx(1010.0)
    assert store.active_count("gpu") == 1

    clock.now = 1009.9
    assert store.active_count("gpu") == 1
    blocked = store.acquire("gpu", "core-b", "task-b", 1, 5.0)
    assert blocked.status == LeaseStatus.CAPACITY_UNAVAILABLE

    clock.now = 1010.0
    assert store.active_count("gpu") == 0
    assert store.renew(first.lease_id, "core-a", 30.0).status == LeaseStatus.LEASE_LOST
    assert store.release(first.lease_id, "core-a").status == LeaseStatus.LEASE_LOST
    reused = store.acquire("gpu", "core-a", "task-a", 1, 5.0)
    assert reused.status == LeaseStatus.LEASE_LOST
    assert reused.lease_id is None
    assert store.active_count("gpu") == 0

    second = store.acquire("gpu", "core-a", "task-a", 2, 20.0)
    assert second.status == LeaseStatus.GRANTED
    assert second.lease_id != first.lease_id
    assert second.expires_at == pytest.approx(1030.0)
    assert store.active_count("gpu") == 1

    # 旧 lease 不能释放或延长同任务的新 lease；旧 attempt 也不能复活。
    assert store.renew(first.lease_id, "core-a", 60.0).status == LeaseStatus.LEASE_LOST
    assert store.release(first.lease_id, "core-a").status == LeaseStatus.LEASE_LOST
    assert store.acquire("gpu", "core-a", "task-a", 1, 60.0).status == LeaseStatus.LEASE_LOST
    replay = store.acquire("gpu", "core-a", "task-a", 2, 60.0)
    assert replay.status == LeaseStatus.GRANTED
    assert replay.lease_id == second.lease_id
    assert replay.expires_at == pytest.approx(1030.0)
    assert replay.replayed is True
    assert store.active_count("gpu") == 1

    assert store.release(second.lease_id, "core-a").status == LeaseStatus.RELEASED
    assert store.active_count("gpu") == 0
    other = store.acquire("gpu", "core-b", "task-b", 1, 5.0)
    assert other.status == LeaseStatus.GRANTED
    assert store.release(other.lease_id, "core-b").status == LeaseStatus.RELEASED


def test_acquire_idempotency_already_active_renew_release_fencing(tmp_path):
    clock = FakeClock(200.0)
    store = ResourceLeaseStore(tmp_path / "fencing-leases.sqlite3", clock=clock)
    store.configure("gpu", 2)

    first = store.acquire("gpu", "core-a", "task-1", 1, 30.0)
    assert first.status == LeaseStatus.GRANTED
    assert first.expires_at == pytest.approx(230.0)
    assert store.active_count("gpu") == 1

    clock.now = 205.0
    replay = store.acquire("gpu", "core-a", "task-1", 1, 30.0)
    assert replay.status == LeaseStatus.GRANTED
    assert replay.lease_id == first.lease_id
    assert replay.expires_at == pytest.approx(230.0)
    assert replay.replayed is True
    assert store.active_count("gpu") == 1

    old_attempt_active = store.acquire("gpu", "core-a", "task-1", 2, 30.0)
    assert old_attempt_active.status == LeaseStatus.ALREADY_ACTIVE
    assert old_attempt_active.lease_id is None
    assert old_attempt_active.active_lease_id == first.lease_id
    assert old_attempt_active.active_attempt == 1
    assert old_attempt_active.active_expires_at == pytest.approx(230.0)
    assert store.active_count("gpu") == 1

    second = store.acquire("gpu", "core-b", "task-2", 1, 30.0)
    assert second.status == LeaseStatus.GRANTED
    assert store.active_count("gpu") == 2
    # 槽满时同任务的旧 attempt 仍报 already_active，而不是容量不足。
    full_task_active = store.acquire("gpu", "core-a", "task-1", 3, 30.0)
    assert full_task_active.status == LeaseStatus.ALREADY_ACTIVE

    # owner_core 不匹配不能续租、释放或探测租约。
    assert store.renew(first.lease_id, "core-b", 30.0).status == LeaseStatus.LEASE_LOST
    assert store.release(first.lease_id, "core-b").status == LeaseStatus.LEASE_LOST
    assert store.active_count("gpu") == 2
    unchanged = store.acquire("gpu", "core-a", "task-1", 1, 30.0)
    assert unchanged.lease_id == first.lease_id
    assert unchanged.expires_at == pytest.approx(230.0)

    clock.now = 215.0
    renewed = store.renew(first.lease_id, "core-a", 40.0)
    assert renewed.status == LeaseStatus.GRANTED
    assert renewed.renewed is True
    assert renewed.lease_id == first.lease_id
    assert renewed.expires_at == pytest.approx(255.0)
    assert store.active_count("gpu") == 2

    clock.now = 216.0
    replay_after_renew = store.acquire("gpu", "core-a", "task-1", 1, 100.0)
    assert replay_after_renew.status == LeaseStatus.GRANTED
    assert replay_after_renew.lease_id == first.lease_id
    assert replay_after_renew.expires_at == pytest.approx(255.0)
    assert replay_after_renew.replayed is True

    released = store.release(first.lease_id, "core-a")
    assert released.status == LeaseStatus.RELEASED
    assert released.lease_id == first.lease_id
    assert store.active_count("gpu") == 1
    assert store.release(first.lease_id, "core-a").status == LeaseStatus.LEASE_LOST
    assert store.acquire("gpu", "core-a", "task-1", 1, 30.0).status == LeaseStatus.LEASE_LOST
    assert store.active_count("gpu") == 1

    third = store.acquire("gpu", "core-a", "task-1", 2, 10.0)
    assert third.status == LeaseStatus.GRANTED
    assert third.lease_id != first.lease_id
    assert store.active_count("gpu") == 2
    assert store.renew(first.lease_id, "core-a", 30.0).status == LeaseStatus.LEASE_LOST
    assert store.release(first.lease_id, "core-a").status == LeaseStatus.LEASE_LOST
    assert store.acquire("gpu", "core-a", "task-1", 1, 30.0).status == LeaseStatus.LEASE_LOST
    replay_third = store.acquire("gpu", "core-a", "task-1", 2, 30.0)
    assert replay_third.status == LeaseStatus.GRANTED
    assert replay_third.lease_id == third.lease_id
    assert replay_third.expires_at == pytest.approx(226.0)
    assert store.active_count("gpu") == 2

    assert store.release(second.lease_id, "core-b").status == LeaseStatus.RELEASED
    assert store.release(third.lease_id, "core-a").status == LeaseStatus.RELEASED
    assert store.active_count("gpu") == 0


def test_same_request_id_cannot_be_active_on_two_cores(tmp_path):
    store = ResourceLeaseStore(tmp_path / "request-id-fencing.sqlite3")
    store.configure("gpu", 2)

    first = store.acquire("gpu", "core-a", "task:1:1", 1, 30.0)
    assert first.status == LeaseStatus.GRANTED

    retry_from_other_core = store.acquire("gpu", "core-b", "task:1:1", 1, 30.0)
    assert retry_from_other_core.status == LeaseStatus.ALREADY_ACTIVE
    assert retry_from_other_core.active_lease_id == first.lease_id
    assert retry_from_other_core.active_attempt == 1
    assert store.active_count("gpu") == 1

    assert store.release(first.lease_id, "core-b").status == LeaseStatus.LEASE_LOST
    assert store.release(first.lease_id, "core-a").status == LeaseStatus.RELEASED


def test_multiprocess_spawn_last_slot_only_one_grant(tmp_path):
    db_path = tmp_path / "spawn-leases.sqlite3"
    store = ResourceLeaseStore(db_path)
    store.configure("shared-gpu", 1)

    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(3)
    out_queue = ctx.Queue()
    procs = [
        ctx.Process(
            target=_spawn_acquire_worker,
            args=(
                str(db_path),
                "shared-gpu",
                "core-a",
                "task-a",
                1,
                30.0,
                barrier,
                out_queue,
            ),
        ),
        ctx.Process(
            target=_spawn_acquire_worker,
            args=(
                str(db_path),
                "shared-gpu",
                "core-b",
                "task-b",
                1,
                30.0,
                barrier,
                out_queue,
            ),
        ),
    ]
    try:
        for proc in procs:
            proc.start()
        barrier.wait(timeout=20)
        for proc in procs:
            proc.join(timeout=20)
        assert all(not proc.is_alive() for proc in procs)
        assert [proc.exitcode for proc in procs] == [0, 0]

        results = [out_queue.get(timeout=10) for _ in procs]
        assert all("error" not in result for result in results), results
        statuses = sorted(result["status"] for result in results)
        assert statuses == ["capacity_unavailable", "granted"]
        granted = [result for result in results if result["status"] == "granted"]
        assert len(granted) == 1
        assert granted[0]["lease_id"]
        assert grant_owners(results) == {"core-a", "core-b"}

        assert store.active_count("shared-gpu") == 1
        assert store.release(granted[0]["lease_id"], granted[0]["owner_core"]).status == LeaseStatus.RELEASED
        assert store.active_count("shared-gpu") == 0
    finally:
        for proc in procs:
            if proc.is_alive():
                proc.terminate()
            proc.join(timeout=10)
            if proc.is_alive():
                proc.kill()
                proc.join(timeout=5)
        try:
            barrier.abort()
        except Exception:
            pass
        out_queue.close()
        out_queue.join_thread()


def grant_owners(results: list[dict]) -> set[str]:
    return {result["owner_core"] for result in results}
