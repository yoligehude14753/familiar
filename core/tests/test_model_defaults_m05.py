"""M05：RuntimeHealth 探测租约的所有权与 fail-closed 定向回归。"""
from __future__ import annotations

import inspect

from pam.model import runtime_health
from pam.model.runtime_health import RuntimeHealth


def test_single_probe_removed_and_owner_required():
    assert not hasattr(RuntimeHealth, "acquire_probe")
    sig = inspect.signature(RuntimeHealth.acquire_probes)
    assert sig.parameters["owner"].default is inspect.Parameter.empty


def test_empty_owner_fails_closed_without_claiming_or_sharing():
    health = RuntimeHealth({}, {})
    assert health.acquire_probes(["p", "p|m"], "gen-1", "", ttl=5.0) is None
    assert not health.probe_active("p")
    assert not health.probe_active("p|m")

    held = health.acquire_probes(["p"], "gen-1", "owner-a", ttl=5.0)
    assert held and health.lease_active(held[0])
    assert health.acquire_probes(["p"], "gen-1", "", ttl=5.0) is None
    assert health.lease_active(held[0])
    assert health.release_probe(held[0]) is True


def test_different_owners_are_mutually_exclusive_and_batch_is_all_or_nothing():
    health = RuntimeHealth({}, {})
    keys = ["p", "p|m"]
    owner_a = health.acquire_probes(keys, "gen-1", "owner-a", ttl=5.0)
    assert owner_a and [lease.key for lease in owner_a] == keys
    assert health.acquire_probes(keys, "gen-1", "owner-b", ttl=5.0) is None
    assert all(health.lease_active(lease) for lease in owner_a)

    # 释放第一个键后，owner-b 请求整批仍因第二个键被占而失败，且不能留下半份资格。
    assert health.release_probe(owner_a[0]) is True
    assert health.acquire_probes(keys, "gen-1", "owner-b", ttl=5.0) is None
    assert not health.probe_active("p")
    assert health.probe_active("p|m")
    assert health.lease_active(owner_a[1])
    assert health.release_probe(owner_a[1]) is True


def test_expired_lease_cannot_release_renewed_lease(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(runtime_health.time, "monotonic", lambda: now[0])
    window = 2.0
    keys = ["p", "p|m"]
    health = RuntimeHealth({}, {})

    old = health.acquire_probes(keys, "gen-1", "owner-a", ttl=window)
    assert old
    now[0] += 3.0
    assert not health.probe_active("p")
    new = health.acquire_probes(keys, "gen-1", "owner-b", ttl=window)
    assert new
    assert [health.release_probe(lease) for lease in old] == [False, False]
    assert all(health.lease_active(lease) for lease in new)
    assert health.release_probe(new[0]) is True
    assert not health.lease_active(new[0]) and health.lease_active(new[1])
    assert health.release_probe(new[1]) is True

    # 同一 owner 过期后重新领取也会推进 seq：旧租约不能释放新租约。
    old_same = health.acquire_probes(["p|m"], "gen-1", "owner-b", ttl=window)
    assert old_same
    now[0] += 3.0
    new_same = health.acquire_probes(["p|m"], "gen-1", "owner-b", ttl=window)
    assert new_same
    assert health.release_probe(old_same[0]) is False
    assert health.lease_active(new_same[0])
