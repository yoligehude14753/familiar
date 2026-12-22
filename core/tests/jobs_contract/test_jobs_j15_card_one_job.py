# LLM 任务管理器 · 步 5 契约：「生成卡片」一条触发一个 job（docs/design/task-system.md / J18，开关 jobs.card.one_job，默认关）。
# J15 一触发一 job：判断 → 做 → 出卡同一个 job_id，登记表里始终 1 份，阶段交接 enq_at 不变；
# J18 出卡即放：触发走到头（出卡 / 不出声 / 过期 / 失败）后 job 终态、名额同一次写入里放光，等你回复期间零占用；
# 另外：wait_since 自己存（跨同步、跨重启）、静音是 paused(snoozed) 而不是等算力、判断票交给工单（不重排、不多占）、开关关着时一字不变。
from __future__ import annotations

from pam.jobs.registry import MIRRORED, NO_DELEGATION, NO_PARENT, NO_SESSION, OWNER_FAMILIAR, SYSTEM_ORIGIN

import json
import time

import pytest
from jobs_contract_helpers import set_flags, resync

from pam.model import concurrency, model_gate
from pam.initiative import proactive_settings as ps
from pam.jobs import card
from pam.jobs import registry as R

@pytest.fixture
def env(app, monkeypatch):
    set_flags(monkeypatch, observe=True, card__one_job=True)
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.compute_share.shared_cap = 2
    app.job_manager.gate.tickets.clear()
    return app


def mk_trigger(app, key, ago=0.0, reason=None, kind="event"):
    tid = app.proactive.record(kind, key, title=f"他发来的{key}")
    with app.db.write() as c:
        c.execute("UPDATE proactive_triggers SET created_at=?, reason=? WHERE trigger_id=?", (time.time() - ago, reason, tid))
    app.job_manager.registry.jobs.pop(f"card_gen:trg:{tid}", None)  # 直接改了表里的时刻 / 原因：把 record 时登记的那件撤了，重新按表登记
    card.book(app, tid)
    return tid


def mk_work(app, tid, wid=None):
    wid = wid or f"w-{tid}"
    t = time.time()
    with app.db.write() as c:
        c.execute("INSERT INTO proactive_work(work_id,trigger_id,kind,origin,topic,fp,claim_ids,brief,commitment,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  (wid, tid, "event", "", "做点什么", f"fp-{wid}", "[]", json.dumps({"title": "做点什么"}), "normal", t, t))
        c.execute("UPDATE proactive_triggers SET status='queued', work_id=? WHERE trigger_id=?", (wid, tid))
    return wid


def job(app, tid):
    resync(app)
    return app.job_manager.registry.get("card_gen", f"trg:{tid}")


def jobs_used(app):
    return app.job_manager.registry.used("jobs")


# ---------- J15 ----------
def test_j15_a_pending_trigger_is_one_queued_job_holding_nothing(env):
    app = env
    tid = mk_trigger(app, "k1", ago=100)
    j = job(app, tid)
    r = app.db.one("SELECT created_at FROM proactive_triggers WHERE trigger_id=?", (tid,))
    assert j.state == R.QUEUED and j.stage == "judge" and j.claims == [] and jobs_used(app) == 0
    assert abs(j.enq_at - r["created_at"]) < 1e-6  # enq_at＝触发进来的时刻


def test_j15_judge_to_make_is_one_job_with_enq_at_unchanged_and_one_share_of_the_total(env):
    app = env
    gate = app.job_manager.gate
    tid = mk_trigger(app, "k2", ago=50)
    first = job(app, tid)
    enq0, seen = first.enq_at, []
    assert gate.request("proactive_judge", f"trg:{tid}", "判断", rank="proactive") is True
    j = job(app, tid)
    seen.append(jobs_used(app))
    assert j is first and j.state == R.RUNNING and j.stage == "judge" and j.claims == [("jobs", 1)]
    wid = mk_work(app, tid)                         # 判断结果：入队做一份东西
    gate.release(f"trg:{tid}")                      # 判断的 finally 放票
    j = job(app, tid)
    seen.append(jobs_used(app))
    assert j is first and j.state == R.QUEUED and j.stage == "make" and j.claims == [] and j.enq_at == enq0  # 同一个 job，阶段前进，名额放掉，顺序不重置
    assert gate.request("proactive_work", wid, "做点什么", rank="proactive") is True  # pump 来要名额
    j = job(app, tid)
    seen.append(jobs_used(app))
    assert j is first and j.state == R.RUNNING and j.stage == "make" and j.enq_at == enq0 and j.job_id == f"card_gen:trg:{tid}"
    assert max(seen) == 1 and card.job_key(app, "proactive_work", wid) == f"trg:{tid}"
    assert [x.job_id for x in app.job_manager.registry.live_jobs() if x.kind == "card_gen"] == [f"card_gen:trg:{tid}"]  # 登记表里始终 1 份


def test_j15_the_judge_ticket_is_handed_to_the_work_not_doubled(env):
    app = env
    gate = app.job_manager.gate
    tid = mk_trigger(app, "k3")
    assert gate.request("proactive_judge", f"trg:{tid}", "判断", rank="proactive") is True
    wid = mk_work(app, tid)                         # 判断还没放票，工单已经来要了
    assert gate.in_flight() == 1
    assert gate.request("proactive_work", wid, "做点什么", rank="proactive") is True
    assert gate.in_flight() == 1 and set(gate.tickets) == {wid}  # 票交过来，在办总数仍是 1 份
    gate.release(f"trg:{tid}")                      # 判断那一头的 finally 再放一次：没有这张票了，什么都不发生
    assert gate.in_flight() == 1 and set(gate.tickets) == {wid}
    j = job(app, tid)
    assert jobs_used(app) == 1 and j.stage == "make" and j.state == R.RUNNING


def test_j15_work_tickets_keep_the_triggers_order_so_a_handoff_does_not_go_to_the_back(env):
    app = env
    gate = app.job_manager.gate
    old, new = mk_trigger(app, "old", ago=500), mk_trigger(app, "new", ago=5)
    for i in range(8):
        assert gate.request("loop", f"t{i}", "占位", rank="routine") is True
    w_new, w_old = mk_work(app, new), mk_work(app, old)
    assert gate.request("proactive_work", w_new, "后进的", rank="proactive") is False  # 总数满：都排队，先请求的是后来的触发
    assert gate.request("proactive_work", w_old, "先进的", rank="proactive") is False
    assert [t.key for t in gate.waiting()] == [w_old, w_new]                           # 按触发进来的先后，不按谁先来问
    assert gate.tickets[w_old].enq < gate.tickets[w_new].enq


def test_j15_a_weak_trigger_judge_keeps_its_rank_and_gets_the_trigger_time(env):
    app = env
    gate = app.job_manager.gate
    tid = mk_trigger(app, "k4", ago=300, kind="material")
    assert gate.request("proactive_judge", f"trg:{tid}", "判断", rank=gate.rank_of("proactive_judge", weak=True)) is True
    created = app.db.one("SELECT created_at FROM proactive_triggers WHERE trigger_id=?", (tid,))["created_at"]
    assert abs(gate.tickets[f"trg:{tid}"].enq - created) < 1e-6
    j = job(app, tid)
    assert model_gate.TIERS[j.tier] == "background"  # 弱信号 = 闲时档，用的还是闸门那一张表


# ---------- 等算力 / 静音 ----------
def test_waiting_compute_without_a_ticket_is_a_job_that_stores_its_own_wait_since(env):
    app = env
    tid = mk_trigger(app, "k5", reason="等算力：share_daily")
    j = job(app, tid)
    assert j.state == R.WAITING_COMPUTE and j.claims == [] and jobs_used(app) == 0  # 没有票：不占在办总数
    since = j.wait_since
    assert since > 0
    time.sleep(0.01)
    app.job_manager.registry.clock = lambda: time.time() + 3600
    app.job_manager.clock = app.job_manager.registry.clock
    j2 = job(app, tid)
    assert j2.wait_since == since                                                  # 之后每次同步都从登记表读回，起点不漂
    app.job_manager.registry.save(force=True)
    reloaded = R.Registry(app)
    assert reloaded.get("card_gen", f"trg:{tid}").wait_since == since and reloaded.get("card_gen", f"trg:{tid}").state == R.WAITING_COMPUTE  # 跨重启


def test_a_gate_ticket_in_compute_wait_gives_the_precise_start(env):
    app = env
    gate = app.job_manager.gate
    tid = mk_trigger(app, "k6", reason="等算力：x")
    assert gate.request("proactive_judge", f"trg:{tid}", "判断", rank="proactive") is True
    gate.mark_compute(f"trg:{tid}", "x")
    gate.tickets[f"trg:{tid}"].compute_since = time.time() - 7200
    gate._save()  # 直接改了票的字段：重新投影进登记表
    j = job(app, tid)
    assert j.state == R.WAITING_COMPUTE and abs(j.wait_since - gate.tickets[f"trg:{tid}"].compute_since) < 1e-6 and j.claims == [("jobs", 1)]


def test_snooze_is_paused_not_waiting_compute_and_holds_nothing(env, monkeypatch):
    app = env
    plain, waiting = mk_trigger(app, "k7"), mk_trigger(app, "k8", reason="等算力：x")
    monkeypatch.setattr(ps, "snoozed_until", lambda a: object())  # 静音中
    a, b = job(app, plain), job(app, waiting)
    assert a.state == R.PAUSED and a.reason_code == "snoozed" and a.claims == [] and jobs_used(app) == 0
    assert b.state == R.WAITING_COMPUTE  # 真在等算力的仍是等算力：它到点会作废，不因为静音就不算
    monkeypatch.setattr(ps, "snoozed_until", lambda a: None)
    assert job(app, plain).state == R.QUEUED  # 放开后回到排队，是同一个 job
    assert job(app, plain) is a


def test_state_machine_extensions_for_pause_and_wait_are_legal_and_the_rest_still_illegal():
    reg = R.Registry(None)
    j = reg.begin("card_gen", "trg:x", state=R.QUEUED, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    reg.transition(j, R.PAUSED, reason_code="snoozed")
    reg.transition(j, R.QUEUED)
    reg.transition(j, R.WAITING_COMPUTE)
    reg.transition(j, R.QUEUED)
    reg.transition(j, R.WAITING_COMPUTE)
    reg.transition(j, R.MERGED, "并进了前一条")
    k = reg.begin("card_gen", "trg:y", state=R.PAUSED, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    with pytest.raises(R.IllegalTransition):
        reg.transition(k, R.WAITING_COMPUTE)  # 暂停中不会直接变成等算力（判断都没发生过）
    with pytest.raises(R.IllegalTransition):
        reg.transition(reg.begin("card_gen", "trg:z", state=R.RUNNING, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION), R.QUEUED)  # 在办的回排队只有阶段交接这一条路


def test_registry_handoff_only_goes_forward_for_live_card_gen_and_keeps_enq_at():
    reg = R.Registry(None)
    j = reg.begin("card_gen", "trg:h", state=R.RUNNING, claims=[("jobs", 1), ("bg_agent", 1)], stage="judge", enq_at=123.0, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    reg.handoff(j, "make", R.QUEUED)
    assert j.stage == "make" and j.state == R.QUEUED and j.claims == [] and j.enq_at == 123.0 and reg.used("jobs") == 0
    with pytest.raises(R.IllegalTransition):
        reg.handoff(j, "judge", R.QUEUED)  # 阶段只能往前
    with pytest.raises(R.IllegalTransition):
        reg.handoff(reg.begin("loop_round", "g1", state=R.RUNNING, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION), "make")
    reg.finish(j, R.SUCCEEDED)
    with pytest.raises(R.IllegalTransition):
        reg.handoff(j, "deliver")


# ---------- J18 出卡即放 ----------
@pytest.mark.parametrize("status,code,reason,want", [
    ("succeeded", "", "suggest：他关心的事", R.SUCCEEDED),
    ("cancelled", "quiet", "[quiet] 没有新东西，不出声", R.SUCCEEDED),
    ("expired", "wait_timeout", "[quiet] 等了 24 小时模型还是用不了，已归档不再等（最后一次：x）", R.EXPIRED),
    ("failed", "judge_failed", "[quiet] 判断连续 3 次失败：boom", R.FAILED),
    ("merged", "duplicate", "[quiet] " + card.MERGED_PREFIX + "，已并进去", R.MERGED),
    ("failed", "error", "没处理成：boom", R.FAILED),
])
def test_j18_a_finished_trigger_releases_everything_in_one_write_and_records_how_it_ended(env, status, code, reason, want):
    app = env
    gate = app.job_manager.gate
    tid = mk_trigger(app, f"k-{status}-{code}-{want}")
    assert gate.request("proactive_judge", f"trg:{tid}", "判断", rank="proactive") is True
    assert job(app, tid).state == R.RUNNING and jobs_used(app) == 1
    with app.db.write() as c:
        c.execute("UPDATE proactive_triggers SET status=?, reason_code=?, reason=? WHERE trigger_id=?", (status, code, reason, tid))
    gate.release(f"trg:{tid}")
    resync(app)
    reg = app.job_manager.registry
    assert reg.get("card_gen", f"trg:{tid}") is None and jobs_used(app) == 0                    # 终态、同一次写入里放光
    assert f"trg:{tid}" not in json.loads(app.db.kv_get(R.KV) or "{}").get("jobs", {})           # 落盘的账里也没有它（卡在等你回复，零占用）
    assert card.outcome(app, tid)[0] == want


def test_j18_a_card_waiting_for_the_user_holds_nothing_in_the_registry(env):
    app = env
    tid = mk_trigger(app, "k9")
    with app.db.write() as c:
        c.execute("UPDATE proactive_triggers SET status='succeeded', reason='suggest：x' WHERE trigger_id=?", (tid,))
    card.book(app, tid)  # 触发走到头：owner 在改状态的地方叫这一下
    assert app.job_manager.registry.get("card_gen", f"trg:{tid}") is None and app.job_manager.registry.usage() == {}
