"""W2-T3 准入、来源让路权与后台让路收口。

覆盖：origins.GATE_ORIGINS / holds_owner_gate、Applicant RANK_TIER / TIER_OF_RANK（routine 不再漂到 GOAL）、
删除 DELEGATED_KINDS、Capacity 不再双乘 max_factor、background_max/background_limits 动态派生且无哨兵、
user_turn_hold 与 background.user_busy 统一走 agent.user_turn_active、
step_yield/model_call 不再按全局 user_busy 阻塞。
"""
from __future__ import annotations

import pytest

from pam.base import design
from pam.jobs import admission, origins


# ---------- origins ----------
def test_gate_origins_and_holds_owner_gate():
    assert origins.GATE_ORIGINS == frozenset({"chat", "side", "user", "upload", "artifact", "card_confirm", "feed", "idea"})
    for origin in origins.GATE_ORIGINS:
        assert origins.holds_owner_gate(origin) is True
    assert origins.holds_owner_gate(None) is True
    assert origins.holds_owner_gate("") is True
    for origin in ("participant", "comm", "comm_idle", "hook", "schedule", "subagent", "workflow",
                   "proactive", "proactive_work", "proactive_extra", "inspiration", "unknown"):
        assert origins.holds_owner_gate(origin) is False, origin


# ---------- admission rank / tier ----------
def test_rank_tier_mapping_uses_origins_constants():
    assert admission.RANK_TIER == {
        "delegated": origins.DELEGATED,
        "proactive": origins.SCHEDULED,
        "routine": origins.SCHEDULED,
        "idle": origins.IDLE,
    }
    assert admission.TIER_OF_RANK == (1, 2, 2, 5)  # 不再把 routine 映成 GOAL(4)
    assert admission.TIER_OF_RANK == tuple(admission.RANK_TIER[r] for r in admission.RANKS)
    assert admission.TIER_OF_RANK[admission.ROUTINE] == origins.SCHEDULED != origins.GOAL
    assert not hasattr(admission, "DELEGATED_KINDS")


# ---------- capacity / active_cap ----------
def test_capacity_and_active_cap_do_not_multiply_max_factor_twice(app, monkeypatch):
    from pam.model import concurrency, model_gate

    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.compute_share.shared_cap = 2
    g = admission.Admission(app)
    cap = g.capacity()
    assert (cap.best, cap.friends, cap.best_own, cap.max_concurrency, cap.total_cap) == (4, 2, 2, 4, 8)
    real = design.policy("runs").get
    monkeypatch.setattr(admission, "pol", lambda k, d: 3 if k == "total_factor" else real(f"admission.{k}", d))
    assert g.capacity().total_cap == 12  # max_concurrency 4 × total_factor 3
    monkeypatch.setattr(admission, "pol", lambda k, d: real(f"admission.{k}", d))
    monkeypatch.setattr(model_gate, "pol", lambda k, d: 9 if k == "max_factor" else real(f"model.{k}", d))
    assert g.capacity().max_concurrency == 18 and g.capacity().total_cap == 36  # max_factor 只进容量公式一次
    assert g.active_cap(g.capacity(), {"friends": 0, "waiting_friends": 0}) == 4  # 活跃模型请求上限按借到 best=4，不乘 max_factor
    assert g.active_cap(g.capacity(), {"friends": 1, "waiting_friends": 0}) == 3
    assert g.active_cap(g.capacity(), {"friends": 2, "waiting_friends": 0}) == 2
    monkeypatch.setattr(model_gate, "act_pol", lambda k, d: False if k == "borrow" else d)
    assert g.active_cap(cap, {"friends": 0, "waiting_friends": 0}) == 2


# ---------- background_max / background_limits ----------
def test_background_max_explicit_wins_else_derives_from_capacity(app, monkeypatch):
    from pam.model import concurrency

    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.compute_share.shared_cap = 2
    g = admission.Admission(app)
    real = design.policy("runs").get
    monkeypatch.setattr(admission, "pol", lambda k, d: 0 if k == "max_background_concurrent" else real(f"admission.{k}", d))
    assert g.background_max() == g.capacity().max_concurrency == 4
    assert g.background_limits() == (4, bool(real("admission.user_priority", 1)))
    monkeypatch.setattr(admission, "pol", lambda k, d: 3 if k == "max_background_concurrent" else real(f"admission.{k}", d))
    assert g.background_max() == 3 and g.background_limits()[0] == 3
    # 容量读不出来时不设额外上限：None，不再是 1 << 30 哨兵
    monkeypatch.setattr(admission, "pol", lambda k, d: 0 if k in ("max_background_concurrent", "user_priority") else real(f"admission.{k}", d))
    monkeypatch.setattr(g, "capacity", lambda: (_ for _ in ()).throw(RuntimeError("capacity failed")))
    assert g.background_max() is None
    assert g.background_limits() == (None, False)
    assert g.background_hold() is None


def test_background_max_follows_live_model_capacity_step_down(app, monkeypatch):
    from pam.model import concurrency

    app.compute_share.shared_cap = 1
    real = design.policy("runs").get
    monkeypatch.setattr(admission, "pol", lambda k, d: 0 if k == "max_background_concurrent" else real(f"admission.{k}", d))
    g = admission.Admission(app)
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 6)
    assert g.background_max() == 10  # 实时有效容量 6 − 分给朋友保留 1 = best_own 5，再 × max_factor 2
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 2)  # 模型门降档后有效容量掉到 2
    assert g.background_max() == 2  # best_own max(1, 2 − 1) = 1，再 × max_factor 2
    monkeypatch.setattr(admission, "pol", lambda k, d: 4 if k == "max_background_concurrent" else real(f"admission.{k}", d))
    assert g.background_max() == 4  # 显式正数配置优先


# ---------- 用户让路统一口径 ----------
def test_user_turn_hold_routes_through_agent_user_turn_active(app, monkeypatch):
    g = admission.Admission(app)
    monkeypatch.setattr(app.background, "user_busy", lambda: True)  # 旧口径为真也不能影响
    monkeypatch.setattr(app.agent, "user_turn_active", lambda: False, raising=False)
    assert g.user_turn_hold() is False
    monkeypatch.setattr(app.agent, "user_turn_active", lambda: True, raising=False)
    assert g.user_turn_hold() is True
    real = design.policy("runs").get
    monkeypatch.setattr(admission, "pol", lambda k, d: 0 if k == "user_priority" else real(f"admission.{k}", d))
    assert g.user_turn_hold() is False


def test_background_user_busy_delegates_to_agent_user_turn_active(app, monkeypatch):
    monkeypatch.setattr(app.agent, "user_turn_active", lambda: False, raising=False)
    assert app.background.user_busy() is False
    monkeypatch.setattr(app.agent, "user_turn_active", lambda: True, raising=False)
    assert app.background.user_busy() is True


async def test_step_yield_and_model_call_do_not_globally_wait_on_user_busy(app, monkeypatch):
    monkeypatch.setattr(app.background, "user_busy", lambda: True)
    assert await app.background.step_yield() == 0.0  # 没有暂停/冻结/排空/磁盘问题就不等前台
    calls = []

    async def call():
        calls.append("called")
        return "ok"

    assert await app.background.model_call(call, wait=True) == "ok"
    assert await app.background.model_call(call, wait=False, yield_user=True) == "ok"  # yield_user 不再触发全局让路
    assert calls == ["called", "called"]
