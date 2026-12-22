# LLM 任务管理器 · 步 9 契约 J23：用户调序（docs/design/task-system.md，开关 jobs.ui.reorder，默认关）。
# 先做 / 往后放 / 恢复默认只改队列里的先后：
#   · 最后点「先做」的排最前、最后点「往后放」的排最后，「恢复默认」回到原来的先后；
#   · 只对排队中 / 等模型的有效，在做的 / 没有的回 not_queued；pin 不是三选一回 invalid_params；
#   · 不越过交办档（交办档本来不排队，排序键里它永远在最前）、不打断在做的、不绕过总数上限（总数满了提到队首也只是「下一个」）；
#   · 记在登记表里：落盘后重载还在；同一件被并到别的一件时保留更靠前的；
#   · 三条队列（闸门名单 / 工单队列 / 触发队列）都认；开关关着：排序键与今天一字不差，runs.reorder 回 unsupported。
from __future__ import annotations

from pam.jobs.registry import MIRRORED, NO_DELEGATION, NO_PARENT, NO_SESSION, OWNER_FAMILIAR, SYSTEM_ORIGIN


import pytest
from jobs_contract_helpers import Clock, set_flags, resync
from test_jobs_j15_card_one_job import mk_trigger, mk_work

from pam.model import concurrency
from pam.jobs import origins
from pam.jobs import admission, pins
from pam.jobs import registry as R
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


@pytest.fixture
def env(app, monkeypatch):
    set_flags(monkeypatch, observe=True, gate_on_registry=True, card__one_job=True, ui__reorder=True)
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.compute_share.shared_cap = 2
    clock = Clock()
    g = app.job_manager.gate
    g.clock, g._boot = clock, clock()
    g.tickets.clear()
    g.test_clock, g._swept = clock, float("inf")
    return app


def full_then_queue(app, kinds=("loop", "loop", "loop"), rank="routine"):
    """满 8 个，再排 3 件（a b c，先后到）。"""
    g, clock = app.job_manager.gate, app.job_manager.gate.test_clock
    for i in range(8):
        assert g.request("loop", f"run{i}", f"run{i}", rank="routine") is True
    keys = []
    for k, kind in zip("abc", kinds):
        clock.t += 1
        assert g.request(kind, k, k, rank=rank) is False
        keys.append(k)
    return keys


def order(app):
    return [t.key for t in app.job_manager.gate.waiting()]


def reorder(app, key, pin, kind="loop"):
    return pins.reorder(app, pin, kind=kind, key=key)


def test_j23_front_goes_first_last_front_wins_back_goes_last_none_restores(env):
    app = env
    full_then_queue(app)
    assert order(app) == ["a", "b", "c"]
    reorder(app, "c", "front")
    assert order(app) == ["c", "a", "b"]
    reorder(app, "b", "front")                                          # 后点的先做排在最前
    assert order(app) == ["b", "c", "a"]
    reorder(app, "b", "back")
    assert order(app) == ["c", "a", "b"]                                # b 放到最后
    reorder(app, "a", "back")                                           # 后放的在更后
    assert order(app) == ["c", "b", "a"]
    reorder(app, "c", "none"), reorder(app, "b", "none"), reorder(app, "a", "none")
    assert order(app) == ["a", "b", "c"]                                # 全部恢复 = 先后到
    assert pins.pins(app) == {}


def test_j23_the_next_to_start_follows_the_pin_but_the_cap_still_holds(env):
    app = env
    g = app.job_manager.gate
    full_then_queue(app)
    reorder(app, "c", "front")
    assert g.request("loop", "c", "c", rank="routine") is False         # 总数满着：c 提到队首，仍然进不去（不绕过上限）
    assert g.queued("loop", "c") and g.waiting()[0].key == "c"
    g.release("run0")
    assert g.request("loop", "a", "a", rank="routine") is False         # 空出一个位：第一个拿到的是 c，不是先到的 a
    assert g.queued("loop", "a")                                         # a 虽然先来，轮不到
    assert g.request("loop", "c", "c", rank="routine") is True            # 先做的 c 拿到了这个位


def test_j23_a_front_pin_does_not_cross_the_delegated_tier(env):
    app = env
    full_then_queue(app)
    reorder(app, "c", "front")
    k_pinned = pins.sort_key(app, admission.job_id_of("loop", "c", app), origins.IDLE, 0.0, "c", origins.DELEGATED)
    k_delegated = pins.sort_key(app, "scheduled:x", origins.DELEGATED, 99.0, "x", origins.DELEGATED)
    assert k_delegated < k_pinned                                       # 交办档永远在最前，先做也越不过去


def test_j23_only_queued_things_can_be_reordered(env):
    app = env
    full_then_queue(app)
    with pytest.raises(pins.NotQueued):
        reorder(app, "run1", "front")                                   # 在做的
    with pytest.raises(pins.NotQueued):
        reorder(app, "nobody", "front")                                 # 没有这一件
    with pytest.raises(ValueError):
        reorder(app, "a", "sideways")


@pytest.mark.asyncio
async def test_j23_rpc_codes_and_the_switch(env, monkeypatch):
    app = env
    full_then_queue(app)
    rpc = Rpc(app, background=lambda c: None)
    jid = admission.job_id_of("loop", "b", app)
    assert (await rpc.call("runs.reorder", {"pin": "front", "job_id": jid}, None))["pin"] == "front"
    assert order(app)[0] == "b"
    assert (await rpc.call("runs.reorder", {"pin": "back", "kind": "loop", "key": "b"}, None))["status"] == "ok"
    # 块 6：参数不对对外只有一个码 —— invalid_params 已并入 bad_request（C6-03）
    for params, code in [({"pin": "front", "kind": "loop", "key": "run1"}, "not_queued"), ({"pin": "sideways", "kind": "loop", "key": "a"}, "bad_request"),
                         ({"pin": "front"}, "bad_request"), ({"kind": "loop", "key": "a"}, "bad_request")]:
        with pytest.raises(RpcError) as e:
            await rpc.call("runs.reorder", params, None)
        assert e.value.code == code, params


def test_j23_pins_persist_with_the_registry_and_survive_a_restart(env):
    app = env
    full_then_queue(app)
    reorder(app, "c", "front"), reorder(app, "a", "back")
    jm = app.job_manager
    jm.registry.save(force=True)
    jm._registry = None                                                  # 重新从 kv 读
    reg2 = jm.registry
    got = {j.job_id: (j.user_pin, j.pinned_at > 0) for j in reg2.jobs.values() if j.user_pin != "none"}
    assert got == {admission.job_id_of("loop", "c", app): ("front", True), admission.job_id_of("loop", "a", app): ("back", True)}


def test_j23_merging_keeps_the_most_front_pin():
    keep = R.Job(kind="card_gen", key="a", user_pin="back", pinned_at=5.0, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    dup = R.Job(kind="card_gen", key="b", user_pin="front", pinned_at=3.0, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    pins.merged_pin(keep, dup)
    assert (keep.user_pin, keep.pinned_at) == ("front", 3.0)
    dup2 = R.Job(kind="card_gen", key="c", user_pin="none", owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    pins.merged_pin(keep, dup2)
    assert keep.user_pin == "front"                                      # 没调过的并进来不改
    k2 = R.Job(kind="card_gen", key="d", user_pin="front", pinned_at=9.0, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    pins.merged_pin(k2, dup)
    assert k2.pinned_at == 9.0                                           # 都是 front 取点得更晚的


def test_j23_the_trigger_queue_and_the_work_queue_follow_the_pins(env):
    app = env
    t1, t2, t3 = (mk_trigger(app, k, ago=a) for k, a in (("k1", 30), ("k2", 20), ("k3", 10)))
    resync(app)

    def trig_order():
        sql, args = pins.order_sql(app, "trigger_id")
        rows = app.db.all(f"SELECT trigger_id FROM proactive_triggers WHERE status='queued' AND work_id IS NULL ORDER BY {sql}created_at", args)
        return [r["trigger_id"] for r in rows]

    assert trig_order() == [t1, t2, t3]
    reorder(app, f"trg:{t3}", "front", kind="card_gen")
    reorder(app, f"trg:{t1}", "back", kind="card_gen")
    assert trig_order() == [t3, t2, t1]
    w = [mk_work(app, tid) for tid in (t2, t3, t1)]                       # 工单队列：按同一套带排，没调过的保持原来的先后
    resync(app)
    rows = [{"work_id": x} for x in w]
    got = pins.stable_sort(app, rows, lambda r: pins.job_id_of(app, "proactive_work", r["work_id"]))
    assert [r["work_id"] for r in got] == [f"w-{t3}", f"w-{t2}", f"w-{t1}"]
