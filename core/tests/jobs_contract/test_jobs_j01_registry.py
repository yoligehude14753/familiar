# LLM 任务管理器 · 步 1 契约（docs/design/task-system.md）：J1 登记幂等、J2 状态机合法、J3 持有守恒、J4 失败放行、J5 容量变小不杀在办、
# J24 不记朋友的请求内容（静态）、J26 纯脚本不进。各 owner 原生登记（M44-d 删了镜像）的几条也在这里：同一件事在几处出现合成一个 job、登记表出错不挡 owner。
from __future__ import annotations

from pam.jobs.registry import MIRRORED, NO_DELEGATION, NO_PARENT, NO_SESSION, OWNER_FAMILIAR, SYSTEM_ORIGIN

import json

import pytest
from jobs_contract_helpers import Clock, set_flags

from pam.model import concurrency
from pam.jobs import admission, native
from pam.jobs import registry as R
from pam.jobs.registry import IllegalTransition, Job, Registry


@pytest.fixture
def reg(app):
    r = Registry(app, Clock())
    return r


@pytest.fixture
def observe(app, monkeypatch):
    set_flags(monkeypatch, observe=True)
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.compute_share.shared_cap = 2
    return app


# ---------- J1 登记幂等 ----------
def test_j1_same_kind_key_is_one_job_and_enq_at_is_kept(reg):
    reg.clock.t = 100.0
    a = reg.begin("loop_round", "g1", label="目标 A", claims=[("jobs", 1)], owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    reg.clock.t = 200.0
    b = reg.begin("loop_round", "g1", label="换个名字不影响", claims=[("jobs", 1)], owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    assert a is b and b.enq_at == 100.0 and len(reg.jobs) == 1
    assert a.job_id == "loop_round:g1"


def test_j1_order_survives_restart(app):
    reg = Registry(app, Clock())
    reg.clock.t = 10.0
    reg.begin("card_gen", "w1", label="先来的", owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    reg.clock.t = 20.0
    reg.begin("card_gen", "w2", label="后来的", owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    reg.clock.t = 30.0
    run = reg.begin("loop_round", "g1", state=R.RUNNING, claims=[("jobs", 1)], owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    assert reg.save()
    again = Registry(app, Clock(), boot_id="boot_next")  # 重启：同一个库、新的 boot_id
    assert again.boot_id != reg.boot_id
    assert [(j.key, j.enq_at) for j in sorted(again.jobs.values(), key=lambda j: j.enq_at)] == [("w1", 10.0), ("w2", 20.0)]  # 排队的先后保持
    assert run.job_id in again.prev and run.job_id not in again.jobs  # 上次在办的进 prev（对账用），不占名额
    assert again.used("jobs") == 0


def test_j1_dedupe_returns_the_same_job_even_after_a_state_change(reg):
    j = reg.begin("card_gen", "trg:1", owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    reg.transition(j, R.STARTING)
    assert reg.begin("card_gen", "trg:1", owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION) is j and j.state == R.STARTING


# ---------- J2 状态机合法 ----------
def test_j2_illegal_transitions_are_rejected(reg):
    j = reg.begin("loop_round", "g1", owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    with pytest.raises(IllegalTransition):
        reg.transition(j, R.PARKED)  # queued 不能直接 parked
    reg.transition(j, R.STARTING)
    reg.transition(j, R.RUNNING)
    reg.transition(j, R.PARKED)
    reg.transition(j, R.RUNNING)
    with pytest.raises(IllegalTransition):
        reg.transition(j, R.QUEUED)  # 在办的不会回到排队（orphaned → queued 才是回队的路）


def test_j2_terminal_states_cannot_change_and_leave_the_live_table(reg):
    j = reg.begin("loop_round", "g1", state=R.RUNNING, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    reg.finish(j, R.SUCCEEDED)
    assert "loop_round:g1" not in reg.jobs
    with pytest.raises(IllegalTransition):
        reg.transition(j, R.RUNNING)
    with pytest.raises(IllegalTransition):
        reg.finish(j, R.FAILED, "再收一次")


@pytest.mark.parametrize("outcome", [R.FAILED, R.EXPIRED, R.CANCELLED])
def test_j2_failed_expired_cancelled_need_a_reason(reg, outcome):
    j = reg.begin("loop_round", f"g-{outcome}", state=R.RUNNING if outcome != R.EXPIRED else R.WAITING_COMPUTE, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    with pytest.raises(IllegalTransition):
        reg.finish(j, outcome, "")
    with pytest.raises(IllegalTransition):
        reg.finish(j, outcome, "   ")
    assert j.live  # 被拒了，没半途改状态
    reg.finish(j, outcome, "有原因")
    assert j.outcome == outcome and j.outcome_reason == "有原因"


def test_j2_orphaned_goes_back_to_queue_or_fails(reg):
    a = reg.begin("subagent", "a1", state=R.RUNNING, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    reg.transition(a, R.ORPHANED)
    reg.transition(a, R.QUEUED)
    assert a.state == R.QUEUED and a.wait_kind == "queued"
    b = reg.begin("subagent", "a2", state=R.RUNNING, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    reg.transition(b, R.ORPHANED)
    with pytest.raises(IllegalTransition):
        reg.finish(b, R.FAILED, "")
    reg.finish(b, R.FAILED, "被重启打断")


def test_j2_waiting_compute_remembers_when_the_wait_began(reg):
    j = reg.begin("card_gen", "trg:1", state=R.RUNNING, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    reg.clock.t = 500.0
    reg.transition(j, R.WAITING_COMPUTE, "模型暂时用不了")
    since = j.wait_since
    reg.clock.t = 900.0
    reg.transition(j, R.RUNNING)
    reg.transition(j, R.WAITING_COMPUTE)
    assert since == 500.0 and j.wait_since == 900.0  # 好了又坏了是新的一段等待；同一段里重复进入不重置在 gate 层处理


# ---------- J3 持有守恒 ----------
CLAIMS = {"card_gen": [("jobs", 1), ("bg_agent", 1)], "loop_round": [("jobs", 1), ("bg_agent", 1)], "scheduled_run": [("jobs", 1), ("scheduled", 1)],
          "ingest_batch": [("jobs", 1), ("ingest_summarize", 1)], "subagent": [("jobs", 1), ("subagent", 1)], "workflow_run": [("jobs", 1), ("workflow_step", 1)]}


@pytest.mark.parametrize("kind", sorted(CLAIMS))
@pytest.mark.parametrize("ending", ["normal", "failed", "cancelled", "timeout", "shutdown"])
def test_j3_no_leak_after_any_ending(reg, kind, ending):
    j = reg.begin(kind, "k1", claims=CLAIMS[kind], owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    assert reg.usage() == {}  # 排队不占
    reg.transition(j, R.STARTING)
    reg.transition(j, R.RUNNING)
    assert reg.used("jobs") == 1 and all(reg.used(p) == n for p, n in j.claims)
    reg.transition(j, R.PARKED)  # 等工具：仍占名额（§3.5）
    assert reg.used("jobs") == 1
    reg.transition(j, R.RUNNING)
    if ending == "normal":
        reg.finish(j, R.SUCCEEDED)
    elif ending == "failed":
        reg.finish(j, R.FAILED, "没做成")
    elif ending == "cancelled":
        reg.finish(j, R.CANCELLED, "你取消了")
    elif ending == "timeout":
        reg.finish(j, R.FAILED, "做太久了")
    else:
        reg.transition(j, R.ORPHANED)  # 关停 / 重启：先成孤儿再被收
        reg.finish(j, R.FAILED, "被重启打断")
    assert reg.usage() == {} and reg.used("jobs") == 0  # 终态后无泄漏


def test_j3_pool_used_is_the_sum_of_holds_and_matches_the_matrix(reg):
    reg.begin("loop_round", "q", claims=[("jobs", 1), ("bg_agent", 1)], owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)                                  # 排队：不占
    reg.begin("loop_round", "r", state=R.RUNNING, claims=[("jobs", 1), ("bg_agent", 1)], owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)                 # 在办：都占
    reg.begin("card_gen", "c", state=R.WAITING_COMPUTE, claims=[("jobs", 1), ("bg_agent", 1)], owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)           # 等算力：只占在办总数
    reg.begin("card_gen", "p", state=R.PAUSED, claims=[("jobs", 1), ("bg_agent", 1)], owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)                    # 暂停：冻结，占
    reg.begin("turn", "t", state=R.RUNNING, claims=[("jobs", 1)], owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)                                        # 当面一轮：不计数
    assert reg.usage() == {"jobs": 3, "bg_agent": 2}
    assert reg.used("jobs", skip="loop_round:r") == 2
    assert sum(sum(reg.holds(j).values()) for j in reg.jobs.values()) == 5


def test_j3_awaiting_user_releases_everything_in_one_write(reg):
    j = reg.begin("scheduled_run", "sched:x", state=R.RUNNING, claims=[("jobs", 1), ("scheduled", 1)], owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    assert reg.used("scheduled") == 1
    reg.transition(j, R.AWAITING_USER)
    assert reg.usage() == {}  # 待你批准：整件释放；批准后是新 job（retry_of），不是这一件复活
    reg.finish(j, R.SUCCEEDED)


# ---------- J4 失败放行 ----------
def test_j4_registry_errors_never_reach_the_owner(app, observe, monkeypatch):
    monkeypatch.setattr(R.Registry, "begin", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("坏了")))
    app.background.enter("loop", "g1", "目标 A")  # 不抛
    assert native.put(app, "loop_round", "g2", label="x") is None and native.end(app, "loop_round", "g2") is None
    app.job_manager.tick()


# ---------- J5 容量变小不杀在办（登记表只观察，不会因为上限变化去动在办的） ----------
def test_j5_shrinking_capacity_leaves_the_mirrored_running_jobs_alone(app, observe, monkeypatch):
    g = app.job_manager.gate
    for i in range(8):
        assert g.request("loop", f"g{i}", f"目标{i}", rank="routine") is True
    jm = app.job_manager
    assert jm.registry.used("jobs") == 8
    monkeypatch.setattr(concurrency, "n_of", lambda a: 3)  # 上限从 8 降到 4（能自己用的 1 个 × 2 × 2）
    assert g.capacity().total_cap == 4
    assert g.request("proactive_work", "w9", "新来的", rank="proactive") is False  # 新进来的按新上限排队
    assert jm.registry.used("jobs") == 8 and all(j.state == R.RUNNING for j in jm.registry.jobs.values() if j.kind == "loop_round")
    assert jm.registry.get("card_gen", "w9").state == R.QUEUED


# ---------- 各 owner 原生登记 ----------
def test_native_registers_gate_tickets_background_and_delegated_as_jobs_without_changing_admission(app, observe):
    g = app.job_manager.gate
    assert g.request("loop", "g1", "目标 A", rank="routine") is True
    assert g.request("proactive_judge", "trg:1", "判断一条", rank="proactive") is True
    app.background.enter("loop", "g1", "目标 A")
    kw = dict(label="x", tier=2, session_id="s1", owner="user", delegated=True, enq_at=1_000_000.0)
    native.put(app, "phone_task", "r1", state=R.RUNNING, claims=[("jobs", 1)], **kw)
    native.put(app, "subagent", "a1", state=R.RUNNING, claims=[("jobs", 1), ("subagent", 1)], **kw)
    native.put(app, "workflow_run", "wf1", state=R.QUEUED, claims=[("jobs", 1)], **kw)
    jm = app.job_manager
    reg = jm.registry
    loop = reg.get("loop_round", "g1")
    assert loop.claims and {p for p, _ in loop.claims} == {"jobs", "bg_agent"} and loop.state == R.RUNNING  # 闸门票 + 后台位合成一个 job，名额取并集
    assert reg.get("card_gen", "trg:1").stage == "judge"
    assert reg.get("phone_task", "r1").delegated and reg.get("subagent", "a1").claims[-1] == ("subagent", 1)
    assert reg.get("workflow_run", "wf1").state == R.QUEUED
    assert reg.used("jobs") == g.in_flight() == 4  # 闸门 2 张 + 交办里在做的 2 件（排队的不算）
    assert reg.used("bg_agent") == len(app.background.active) == 1


def test_native_finishes_what_leaves_and_asks_the_owner_how_it_ended(app, observe):
    with app.db.write() as c:
        c.execute("INSERT INTO proactive_work(work_id, trigger_id, kind, status, trigger, brief, error, created_at, updated_at) VALUES('w1','tg_w1','material','failed','{}','{}','模型报错',1,1)")
    app.background.enter("proactive_work", "w1", "一张工单")
    jm = app.job_manager
    assert jm.registry.get("card_gen", "trg:tg_w1").stage == "make"
    app.background.leave("w1")
    assert jm.registry.get("card_gen", "trg:tg_w1") is None and jm.registry.get("card_gen", "w1") is None  # 收了，终态不留在活账里


def test_native_follows_gate_state_queued_then_running_then_compute(app, observe):
    g, jm = app.job_manager.gate, app.job_manager
    for i in range(8):
        g.request("loop", f"f{i}", f"目标{i}", rank="routine")
    assert g.request("proactive_judge", "trg:9", "排着的判断", rank="proactive") is False
    assert jm.registry.get("card_gen", "trg:9").state == R.QUEUED
    g.release("f0")
    assert g.request("proactive_judge", "trg:9", "排着的判断", rank="proactive") is True
    g.mark_compute("trg:9", "模型暂时用不了")
    j = jm.registry.get("card_gen", "trg:9")
    assert j.state == R.WAITING_COMPUTE and j.wait_since == g.tickets["trg:9"].compute_since
    assert jm.registry.used("jobs") == g.in_flight() == 8


def test_native_turns_are_listed_but_not_counted(app, observe, monkeypatch):
    from conftest import hold_turn

    monkeypatch.setattr(app.agent, "busy", lambda sid: sid == "s1")
    holder = hold_turn(app.agent, "s1", run={"origin": "chat", "tier": 0, "started_at": 5.0})
    try:
        jm = app.job_manager
        t = jm.registry.get("turn", "s1")
        assert t is not None and jm.registry.used("jobs") == 0
    finally:
        app.agent.turns.finish(holder, "done")


# ---------- J26 纯脚本不进 ----------
@pytest.mark.parametrize("name", ["trash_purge", "ingest-ttl", "self_update", "media_text"])
def test_j26_pure_scripts_cannot_be_registered(reg, name):
    with pytest.raises(ValueError):
        reg.begin(name, "x", owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)


def test_j26_pure_script_work_is_not_registered_but_keeps_counting_its_slots_outside_the_registry(app, observe):
    jm = app.job_manager
    app.background.enter("trash_purge", "trash_purge", "清回收站")
    assert jm.registry.find("trash_purge") is None and jm.registry.used("bg_agent") == 0
    assert len(app.background.active) == 1  # 它今天仍占一个后台位：在后台位自己的账上，不在登记表里


@pytest.mark.parametrize("kind,prompt,name", [("trash_purge", "", "trash_purge"), ("self_update", "", "self_update"), ("ingest", "ttl", "ingest-ttl"), ("ingest", "media_text", "media_text")])
def test_j26_scheduled_runs_of_script_jobs_are_not_jobs(app, observe, kind, prompt, name):
    assert admission.script_name(kind, prompt) == name
    jid = f"script-{name}"
    with app.db.write() as c:
        c.execute("INSERT INTO tasks(job_id, kind, title, prompt, schedule_key, enabled, created_by, created_at, updated_at) VALUES(?,?,?,?,?,1,'system',1,1)",
                  (jid, kind, name, prompt, "daily@03:00"))
        c.execute("INSERT INTO task_runs(run_id, job_id, trigger, status, started_at) VALUES(?,?,?,?,?)", (f"run-{name}", jid, "scheduled", "running", 10.0))
    assert app.job_manager.gate.request("scheduled", f"sched:{jid}", name, rank="routine") is True
    jm = app.job_manager
    assert jm.registry.find(f"sched:{jid}") is None
    assert jm.registry.used("jobs") == 0 and app.job_manager.gate.in_flight() == 1  # 闸门行为原样（仍计一个），登记表里不算


def test_j26_an_llm_scheduled_job_is_registered(app, observe, monkeypatch):
    jid = "llm-job"
    with app.db.write() as c:
        c.execute("INSERT INTO tasks(job_id, kind, title, prompt, schedule_key, enabled, created_by, created_at, updated_at) VALUES(?,?,?,?,?,1,'user',1,1)",
                  (jid, "agent", "每周周报", "写周报", "daily@17:00"))
        c.execute("INSERT INTO task_runs(run_id, job_id, trigger, status, started_at) VALUES(?,?,?,?,?)", ("run-llm", jid, "scheduled", "running", 10.0))
    assert app.job_manager.gate.request("scheduled", f"sched:{jid}", "每周周报", rank="routine") is True
    jm = app.job_manager
    j = jm.registry.get("scheduled_run", f"sched:{jid}")
    assert j is not None and {p for p, _ in j.claims} == {"jobs"} and j.owner == "user"  # 执行位占用只记在执行资源配额里，登记表只记在办


# ---------- J24 不记朋友的请求内容（静态） ----------
def test_j24_persisted_fields_have_no_request_body_or_friend_content():
    banned = {"content", "prompt", "messages", "text", "body", "request", "friend_request"}
    assert not banned & set(Job.__dataclass_fields__)
    j = Job("loop_round", "g1", label="x" * 200, owner="friend:share1:member1", origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    assert set(j.dump()) == set(Job.__dataclass_fields__)  # 落盘字段就是这些，label 另有 60 字上限（begin 里截）
    from pam.jobs.registry import Registry as RR

    r = RR(None, Clock())
    assert len(r.begin("loop_round", "g2", label="y" * 200, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION).label) == 60


def test_j24_friend_requests_are_not_jobs_at_all():
    assert not any(k.startswith("friend") for k in R.KINDS)  # 朋友的请求是模型门里 friend 那一路的 Entry，不进登记表


# ---------- 运行环境的三个事件：只记，不替环境改状态 ----------
def test_env_events_are_recorded_and_never_change_job_state(reg):
    j = reg.begin("browser_task", "t1", state=R.RUNNING, owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    reg.on_env_event("lease.lost", j.job_id, why="容量被收走")
    reg.on_env_event("env.needs_user", j.job_id, why="等验证码")
    assert j.state == R.RUNNING and j.reason_code == "env.needs_user" and [e["event"] for e in reg.env_events] == ["lease.lost", "env.needs_user"]
    with pytest.raises(ValueError):
        reg.on_env_event("lease.something", j.job_id)


def test_the_registry_block_is_json_in_kv_and_small(app, reg):
    for i in range(5):
        reg.begin("card_gen", f"w{i}", label="排队", owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    reg.begin("loop_round", "g", state=R.RUNNING, claims=[("jobs", 1)], owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    reg.save()
    raw = json.loads(app.db.kv_get(R.KV))
    assert raw["v"] == 2 and raw["boot_id"] == reg.boot_id and len(raw["jobs"]) == 6
    assert set(raw["jobs"]["loop_round:g"]) <= set(Job.__dataclass_fields__) and "label" in raw["jobs"]["loop_round:g"]
    n_before = app.db.one("SELECT COUNT(*) AS n FROM sqlite_master WHERE type='table'")["n"]
    reg.save(force=True)
    assert app.db.one("SELECT COUNT(*) AS n FROM sqlite_master WHERE type='table'")["n"] == n_before  # 不建表，不升库版本
