# 任务准入闸门（pam.task_gate，docs/design/task-system.md）：在办的后台任务总数不超过「最大并发的两倍」，超出的新任务排队不丢。
# 公式：best_own = max(1, 最佳并发 − 给朋友的名额)；最大并发 = best_own × model.max_factor；总任务数上限 = 最大并发 × total_factor。
# 同时覆盖 R-07（朋友自报的档位压到第 3 档）、R-05（等算力计入、可见、可取消、不自动作废）、闸门出错放行、重启恢复、用户当面说话不受限。
from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest
from conftest import finish, mk, ui_rows

from pam.model import concurrency, model_gate
from pam.base import design
from pam.jobs import run_center
from pam.jobs import admission
from pam.jobs.admission import DELEGATED, IDLE, PROACTIVE, ROUTINE, Admission


class Clock:
    def __init__(self, t: float = 1_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def best4_friends2(app, monkeypatch):
    """本文件多数用例用最佳并发 4、给朋友 2 → best_own 2 → 最大并发 4 → 总数上限 8（保持原满额 8 的测试形状）。"""
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.compute_share.shared_cap = 2
    return app


@pytest.fixture
def gate(app, best4_friends2):
    clock = Clock()
    g = app.job_manager.gate  # 用 App 自己接好线的那个（主人们登记的叫醒、取消的收尾都在上面），只换钟、清空
    g.clock, g._boot = clock, clock()
    g.tickets.clear()
    g.test_clock = clock
    g._swept = float("inf")  # 测试里手动拨钟：不让顺手清孤儿插进来（清孤儿有自己的用例）
    return g


def fill(g: Admission, n: int, kind: str = "loop", rank: str = "routine", prefix: str = "t") -> list[str]:
    keys = [f"{prefix}{i}" for i in range(n)]
    for k in keys:
        assert g.request(kind, k, k, rank=rank) is True, k
    return keys


# ---------- 容量公式 ----------
def test_capacity_formula_best4_friends2_total8(gate, monkeypatch):
    """最佳并发 4、给朋友 2 → best_own 2 → 最大并发 2 × max_factor 2 = 4 → 总数上限 4 × total_factor 2 = 8。"""
    gate.app.compute_share.shared_cap = 2
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    cap = Admission(gate.app).capacity()
    assert (cap.best, cap.friends, cap.best_own, cap.max_concurrency, cap.total_cap, cap.basis) == (4, 2, 2, 4, 8, "own")
    assert gate.status()["total_cap"] == 8


def test_capacity_follows_the_same_sources_as_model_gate_and_share(app, monkeypatch):
    """N 取模型门的名额（设置里设的优先），朋友名额取分享方合计（compute_share 同一个算法：自己有后端时 N // 2）；不另造一套。"""
    g, n = Admission(app), {"v": 4}
    monkeypatch.setattr(concurrency, "n_of", lambda a: n["v"])
    monkeypatch.setattr(concurrency, "main_backend", lambda a: object())
    monkeypatch.setattr(app.compute_share, "machine_slots", lambda: n["v"])
    app.compute_share.shared_cap = None  # 没单独设
    assert g.capacity().as_dict() == {"best": 4, "friends": 2, "best_own": 2, "max_concurrency": 4, "total_cap": 8, "basis": "own"}
    n["v"] = 6
    assert (g.capacity().friends, g.capacity().best_own, g.capacity().total_cap) == (3, 3, 12)  # 6 − 3 = 3 → 最大 6 → 总 12
    n["v"] = 1
    assert (g.capacity().friends, g.capacity().best_own, g.capacity().total_cap) == (0, 1, 4)  # 只有 1 个名额：不分，自己 1 → 最大 2 → 总 4
    app.compute_share.shared_cap = 1
    n["v"] = 6
    assert g.capacity().total_cap == 20  # 设置里写了朋友 1：best_own 5 → 最大 10 → 总 20


def test_best_own_is_at_least_one(app, monkeypatch):
    g = Admission(app)
    monkeypatch.setattr(concurrency, "n_of", lambda a: 2)
    app.compute_share.shared_cap = 5  # 朋友名额比最佳并发还大
    cap = g.capacity()
    assert (cap.best_own, cap.max_concurrency, cap.total_cap) == (1, 2, 4)
    monkeypatch.setattr(concurrency, "n_of", lambda a: 1)
    app.compute_share.shared_cap = None
    assert g.capacity().best_own == 1


def test_sharing_unlimited_keeps_one_for_myself(app, monkeypatch):
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    monkeypatch.setattr(app.compute_share, "max_shared_concurrency", lambda: None)  # 分享不限
    assert Admission(app).capacity().best_own == 1


def test_friends_reserved_when_sharing_only(app, monkeypatch):
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.compute_share.shared_cap = 2
    monkeypatch.setattr(app.compute_share, "on", lambda: False)
    g = Admission(app)
    assert g.capacity().total_cap == 8  # 默认 always：没开分享也照扣（数稳定）
    monkeypatch.setattr(admission, "pol", lambda k, d: "when_sharing" if k == "friends_reserved" else design.policy("runs").get(f"admission.{k}", d))
    assert g.capacity().total_cap == 16  # 只在开着分享时扣：没开 → 自己全用（best 4 → 最大 8 → 总 16）


def test_factors_and_threshold_come_from_policy(gate, monkeypatch):
    real = design.policy("runs").get
    monkeypatch.setattr(admission, "pol", lambda k, d: 3 if k == "total_factor" else design.policy("runs").get(f"admission.{k}", d))
    assert gate.capacity().total_cap == 12  # 最大并发 4 × 3
    monkeypatch.setattr(model_gate, "pol", lambda k, d: 3 if k == "max_factor" else real(f"model.{k}", d))
    assert gate.capacity().max_concurrency == 6 and gate.capacity().total_cap == 18  # best_own 2 × max_factor 3 = 6，再 × total_factor 3 = 18


# ---------- 第 9 个排队、不丢 ----------
def test_ninth_task_queues_and_is_not_lost(gate, app):
    fill(gate, 8)
    assert gate.in_flight() == 8
    assert gate.request("proactive_work", "w9", "第九个", rank="proactive") is False  # 超过 8 个：暂停进入排队
    assert [t.key for t in gate.waiting()] == ["w9"]
    j = app.job_manager.registry.jobs[admission.job_id_of("proactive_work", "w9", app)]  # 票就是登记表里的 job：落了盘，重启不丢
    assert j.state == "queued" and (j.gate_kind, j.gate_key) == ("proactive_work", "w9") and app.db.kv_get(admission.PRE_REGISTRY_KV) is None  # 不再另写 kv
    assert gate.request("proactive_work", "w9", "第九个", rank="proactive") is False  # 重复问是同一件事，不重复登记、先后不变
    assert len(gate.waiting()) == 1


def test_freed_slot_lets_the_queued_one_start(gate):
    keys = fill(gate, 8)
    assert gate.request("proactive_work", "w9", "x", rank="proactive") is False
    gate.release(keys[0])  # 一个做完
    assert gate.request("proactive_work", "w9", "x", rank="proactive") is True
    assert gate.in_flight() == 8 and gate.waiting() == []


def test_new_arrival_cannot_jump_ahead_of_a_waiting_better_one(gate):
    keys = fill(gate, 8)
    assert gate.request("loop", "g1", "目标", rank="routine") is False
    gate.release(keys[0])
    # 空出一个位子，但排在前面的 g1 还没来取（主人还没再问）：后来的闲时任务不能插队
    assert gate.request("ingest", "i1", "摄入", rank="idle") is False
    assert gate.request("loop", "g1", "目标", rank="routine") is True
    assert gate.request("ingest", "i1", "摄入", rank="idle") is False  # 位子又满了


# ---------- 出队顺序：优先级，再先来后到 ----------
def test_dequeue_order_by_priority_then_fifo(gate):
    keys = fill(gate, 8)
    clock = gate.test_clock
    for key, kind, rank in (("idle1", "ingest", "idle"), ("sched1", "scheduled", "routine"), ("work1", "proactive_work", "proactive"),
                            ("idle2", "ingest", "idle"), ("goal1", "loop", "routine"), ("work2", "proactive_work", "proactive")):
        clock.t += 1
        assert gate.request(kind, key, key, rank=rank) is False
    assert [t.key for t in gate.waiting()] == ["work1", "work2", "sched1", "goal1", "idle1", "idle2"]  # 主动 > 目标 / 定时（同级先来先到）> 摄入 / 闲时
    order = []
    for i in range(6):
        gate.release(keys[i])
        for w in list(gate.waiting()):  # 谁来问都一样，只有队头能进
            if gate.request(w.kind, w.key, w.label) is True:
                order.append(w.key)
    assert order == ["work1", "work2", "sched1", "goal1", "idle1", "idle2"]


def test_user_delegated_goes_first_and_respects_total_cap(gate):
    fill(gate, 8)
    assert gate.request("scheduled", "remind1", "到点提醒", rank="delegated") is False  # 总在办已满：交办也不能绕过总上限
    assert gate.in_flight() == 8 and gate.tickets["remind1"].state == admission.WAITING
    assert gate.tickets["remind1"].reason == "full"
    gate.release("t0")
    assert gate.request("scheduled", "remind1", "到点提醒", rank="delegated") is True
    assert gate.in_flight() == 8 and gate.waiting() == []
    assert gate.request("loop", "g", "目标", rank="routine") is False


def test_delegated_bypass_can_be_turned_off(gate, monkeypatch):
    monkeypatch.setattr(admission, "pol", lambda k, d: False if k == "delegated_bypass" else design.policy("runs").get(f"admission.{k}", d))
    fill(gate, 8)
    assert gate.request("scheduled", "remind1", "提醒", rank="delegated") is False  # 关了旁路：照样排队，但排最前
    assert gate.request("proactive_work", "w", "w", rank="proactive") is False
    assert [t.key for t in gate.waiting()] == ["remind1", "w"]


# ---------- 取消 ----------
def test_cancel_removes_from_queue_and_hands_slot_to_next(gate, app):
    keys = fill(gate, 8)
    for k, kind, rank in (("a", "ingest", "idle"), ("b", "loop", "routine"), ("c", "ingest", "idle")):
        gate.test_clock.t += 1
        assert gate.request(kind, k, k, rank=rank) is False
    seen = []
    gate.hooks["ingest"] = seen.append
    assert gate.cancel("a") is True and seen == ["a"]
    assert [t.key for t in gate.waiting()] == ["b", "c"]
    assert admission.job_id_of("ingest", "a", app) not in app.job_manager.registry.jobs  # 登记表里的也撤了
    assert gate.cancel("nope") is False
    assert gate.cancel(keys[0]) is False  # 已经在跑的由各自的停止管，闸门不碰
    gate.release(keys[0])
    assert gate.request("loop", "b", "b") is True


async def test_admit_waits_in_place_and_raises_when_cancelled(gate):
    keys = fill(gate, 8)
    t = asyncio.create_task(gate.admit("scheduled", "s1", "定时", rank="routine"))
    await asyncio.sleep(0.05)
    assert not t.done() and gate.waiting()[0].key == "s1"
    gate.release(keys[0])
    await asyncio.wait_for(t, 3)  # 位子空出来：被叫醒，排上
    assert gate.in_flight() == 8
    fill_more = asyncio.create_task(gate.admit("scheduled", "s2", "定时二", rank="routine"))
    await asyncio.sleep(0.05)
    assert gate.cancel("s2") is True
    with pytest.raises(asyncio.CancelledError):
        await fill_more


async def test_wait_seat_takes_the_callers_session_and_refuses_an_empty_one(gate):
    """排位这一层不替调用方补空会话：session_id 必填，漏传当场 TypeError；传了，票上落的就是这个会话。
    票上的会话是「这件活是哪位在等」的唯一来源（运行中心、取消、前后台让路都按它认人），补一个空串就等于「不知道也照排」。"""
    with pytest.raises(TypeError):
        await gate._wait_seat("scheduled", "s1", "定时", rank="routine")
    keys = fill(gate, 8)
    t = asyncio.create_task(gate._wait_seat("scheduled", "s2", "定时二", rank="routine", session_id="sess-9"))
    await asyncio.sleep(0.05)
    assert not t.done() and gate.tickets["s2"].session_id == "sess-9"
    gate.release(keys[0])
    await asyncio.wait_for(t, 3)
    assert gate.tickets["s2"].session_id == "sess-9"  # 排上之后票上的会话不变


# ---------- 重启恢复 ----------
def test_queue_survives_restart_with_original_order(gate, app):
    fill(gate, 8)
    for k, kind, rank in (("late-work", "proactive_work", "proactive"), ("early-idle", "ingest", "idle"), ("goal", "loop", "routine")):
        gate.test_clock.t += 10
        assert gate.request(kind, k, k, rank=rank) is False
    first_enq = {t.key: t.enq for t in gate.waiting()}
    reborn = Admission(app, clock=gate.test_clock)  # 进程重启：新的闸门对象读同一份库
    reborn._swept = float("inf")
    assert [t.key for t in reborn.waiting()] == ["late-work", "goal", "early-idle"]
    assert {t.key: t.enq for t in reborn.waiting()} == first_enq  # 先来后到没变
    assert reborn.counted() == 0  # 上个进程开了工的不恢复
    for i in range(8):  # 重启后又满了（交办的旁路计数）
        assert reborn.request("scheduled", f"r{i}", "提醒", rank="delegated") is True
    assert reborn.request("proactive_work", "late-work", "late-work") is False
    assert reborn.request("ingest", "early-idle", "early-idle") is False
    reborn.release("r0")
    assert reborn.request("ingest", "early-idle", "early-idle") is False  # 轮不到：goal 排在前面
    assert reborn.request("loop", "goal", "goal") is False  # 轮不到：late-work 排在前面
    assert reborn.request("proactive_work", "late-work", "late-work") is True
    reborn.release("r1")
    assert reborn.request("loop", "goal", "goal") is True
    assert [t.key for t in reborn.waiting()] == ["early-idle"]


def test_queue_survives_a_registry_reload(gate, app):
    """真重启：登记表从落盘的 kv 重新读（不是同一个内存对象），排着的票先后不变，上个进程开了工的不恢复。"""
    from pam.jobs.registry import Registry

    fill(gate, 8)
    for k, kind, rank in (("late-work", "proactive_work", "proactive"), ("goal", "loop", "routine")):
        gate.test_clock.t += 10
        assert gate.request(kind, k, k, rank=rank) is False
    first_enq = {t.key: t.enq for t in gate.waiting()}
    app.job_manager._registry = Registry(app, gate.test_clock, boot_id="boot_next")
    reborn = Admission(app, clock=gate.test_clock)
    reborn._swept = float("inf")
    assert [t.key for t in reborn.waiting()] == ["late-work", "goal"] and {t.key: t.enq for t in reborn.waiting()} == first_enq
    assert reborn.counted() == 0


def test_a_legacy_kv_queue_is_migrated_into_the_registry_once(gate, app):
    """升级前的库：票只在 kv task_gate.queue 里。启动迁移把它们写进登记表、删旧键；再起一次从登记表读，同一份。"""
    gate.test_clock.t += 5
    app.db.kv_set(admission.PRE_REGISTRY_KV, json.dumps({
        "g-old": {"kind": "loop", "label": "旧目标", "rank": ROUTINE, "state": "waiting", "enq": 123.0, "reason": "", "session_id": "s1", "compute_since": 0},
        "c-old": {"kind": "loop", "label": "等算力的", "rank": ROUTINE, "state": "compute", "enq": 124.0, "reason": "模型暂时用不了", "session_id": "", "compute_since": 99.0}}))
    old = Admission(app, clock=gate.test_clock)
    assert sorted(old.tickets) == ["c-old", "g-old"]  # 旧库的票读进来了（排着的和等算力的）
    old.migrate()
    assert app.db.kv_get(admission.PRE_REGISTRY_KV) is None  # 旧键删了
    reg = app.job_manager.registry
    jg, jc = reg.jobs[admission.job_id_of("loop", "g-old", app)], reg.jobs[admission.job_id_of("loop", "c-old", app)]
    assert jg.state == "queued" and jg.enq_at == 123.0 and jc.state == "waiting_compute" and jc.wait_since == 99.0
    again = Admission(app, clock=gate.test_clock)  # 再起一次：从登记表读
    assert sorted(again.tickets) == ["c-old", "g-old"] and again.tickets["c-old"].compute_since == 99.0
    assert again.migrate() == 0 and app.db.kv_get(admission.PRE_REGISTRY_KV) is None


def test_orphan_tickets_are_swept(gate, app):
    fill(gate, 8)
    assert gate.request("ingest", "gone", "x", rank="idle") is False
    gate.test_clock.t += float(design.policy("runs").get("admission.orphan_s", 21600)) + 1
    assert gate.sweep() == 1 and gate.waiting() == []


# ---------- 用户当面说话不受限 ----------
async def test_user_chat_turn_is_not_limited_by_the_gate(gate, app, fake_llm):
    fill(gate, 8)
    gate.request("proactive_work", "w", "w", rank="proactive")  # 满了，还有一个在排队
    before = (gate.in_flight(), [t.key for t in gate.waiting()])
    fake_llm.push("在的")
    await asyncio.wait_for(app.agent.run_turn("在吗", session_id="main"), 20)
    assert app.db.one("SELECT content FROM messages WHERE role='assistant' ORDER BY created_at DESC LIMIT 1")["content"] == "在的"  # 照常回
    assert (gate.in_flight(), [t.key for t in gate.waiting()]) == before  # 当面的回合不进闸门、不计数、不排队


# ---------- 容量变小：已经在办的不杀，只拦新进来的 ----------
def test_shrinking_capacity_never_kills_running_ones(gate, app, monkeypatch):
    keys = fill(gate, 8)
    app.compute_share.shared_cap = 3  # 朋友从 2 加到 3：best_own 1 → 最大 2 → 总数 4
    assert gate.capacity().total_cap == 4
    assert gate.in_flight() == 8 and all(gate.tickets[k].state == admission.HELD for k in keys)  # 已经在办的 8 个一个不动
    assert gate.request("proactive_work", "new", "new", rank="proactive") is False  # 新来的排队
    for k in keys[:4]:
        gate.release(k)
    assert gate.request("proactive_work", "new", "new", rank="proactive") is False  # 在办 4 个，等于新上限：还是满的
    gate.release(keys[4])
    assert gate.request("proactive_work", "new", "new", rank="proactive") is True


# ---------- 闸门自己出错：放行并记警告 ----------
def test_gate_fault_lets_everything_through(gate, caplog, monkeypatch):
    def boom(self):
        raise RuntimeError("坏了")

    monkeypatch.setattr(Admission, "capacity", boom)
    with caplog.at_level(logging.WARNING, logger="pam.task_gate"):
        assert all(gate.request("loop", f"x{i}", "x") is True for i in range(30))  # 远超 8 个也照放
    assert "任务闸门出错，放行" in caplog.text
    gate.release("x1")  # 释放不抛
    assert gate.cancel("x2") is False


def test_gate_save_failure_does_not_block(gate, monkeypatch, caplog):
    monkeypatch.setattr(gate.app.db, "kv_set", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    with caplog.at_level(logging.WARNING, logger="pam.jobs"):
        fill(gate, 8)
        assert gate.request("loop", "ninth", "x") is False  # 照常判断，只是这一条没存下
    assert "落盘失败" in caplog.text


def test_gate_off_switch(gate, monkeypatch):
    monkeypatch.setattr(admission, "pol", lambda k, d: False if k == "enabled" else design.policy("runs").get(f"admission.{k}", d))
    assert all(gate.request("loop", f"y{i}", "y") for i in range(20))
    assert gate.in_flight() == 0  # 关了就不登记


# ---------- 等算力：计入、可见、可取消、不自动作废 ----------
def test_compute_wait_counts_is_visible_and_cancelable(gate, app):
    fill(gate, 7)
    assert gate.request("proactive_judge", "trg:t1", "他发来的消息", rank="proactive") is True
    gate.mark_compute("trg:t1", "share_daily")
    seen: list[str] = []
    assert gate.tickets["trg:t1"].state == admission.COMPUTE
    assert gate.in_flight() == 8  # 等算力也计入总数
    assert gate.request("proactive_work", "w", "w", rank="proactive") is False
    gate.hooks["proactive_judge"] = lambda key: seen.append(key)
    row = next(r for r in ui_rows(app) if r["key"] == "trg:t1")
    assert row["state"] == "waiting_compute" and row["stop"]["kind"] == "proactive_judge" and any(x["id"] == "cancel" for x in row["actions"])
    assert "模型暂时用不了" in row["why"]
    assert gate.cancel("trg:t1") is True and seen == ["trg:t1"]
    assert gate.request("proactive_work", "w", "w", rank="proactive") is True  # 取消后不再占着名额


def test_since_compute_is_kept_across_retries(gate):
    gate.request("proactive_judge", "trg:a", "a", rank="proactive")
    gate.mark_compute("trg:a")
    first = gate.tickets["trg:a"].compute_since
    gate.test_clock.t += 600
    assert gate.request("proactive_judge", "trg:a", "a", rank="proactive") is True  # 下一拍再判：本来就占着名额，不多占
    gate.mark_compute("trg:a")
    assert gate.tickets["trg:a"].compute_since == first and gate.in_flight() == 1


# ---------- 主动判断接入闸门 ----------
async def test_judge_waits_in_new_when_full_and_runs_when_a_slot_frees(gate, app, monkeypatch):
    keys = fill(gate, 8)
    tr = app.proactive
    judged = []

    async def judge(t):
        judged.append(t["trigger_id"])
        with app.db.write() as c:
            c.execute("UPDATE proactive_triggers SET status='cancelled', reason_code='quiet' WHERE trigger_id=?", (t["trigger_id"],))
        return {"trigger_id": t["trigger_id"], "outcome": "quiet"}

    monkeypatch.setattr(tr, "judge", judge)
    monkeypatch.setattr(tr, "kick", lambda *a, **k: None)
    tid = tr.record("event", "gate:msg1", title="他发来一条消息")
    out = await tr.process()
    assert judged == [] and out["pending"] == 1  # 满了：不判，留在 new
    assert app.db.one("SELECT status FROM proactive_triggers WHERE trigger_id=?", (tid,))["status"] == "queued"
    assert gate.waiting()[0].key == f"trg:{tid}" and gate.waiting()[0].kind == "proactive_judge"
    gate.release(keys[0])
    await tr.process()
    assert judged == [tid]
    assert f"trg:{tid}" not in gate.tickets  # 判完让出名额


async def test_judge_compute_wait_keeps_slot_and_is_cancelable(gate, app, monkeypatch):
    tr = app.proactive

    async def judge(t):
        return {"trigger_id": t["trigger_id"], "outcome": "wait", "reason": "share_daily"}

    monkeypatch.setattr(tr, "judge", judge)
    monkeypatch.setattr(tr, "kick", lambda *a, **k: None)
    tid = tr.record("event", "gate:msg2", title="x")
    await tr.process()
    assert gate.tickets[f"trg:{tid}"].state == admission.COMPUTE and gate.in_flight() == 1  # 等算力：仍占着、可见
    assert any(r["state"] == "waiting_compute" and any(a["id"] == "cancel" for a in r["actions"]) for r in ui_rows(app))
    assert gate.cancel(f"trg:{tid}") is True
    row = app.db.one("SELECT status, reason FROM proactive_triggers WHERE trigger_id=?", (tid,))
    assert row["status"] == "cancelled" and "你取消了" in row["reason"]
    assert gate.in_flight() == 0


async def test_strong_judge_ranks_above_weak(gate, app, monkeypatch):
    tr = app.proactive
    fill(gate, 8)

    async def judge(t):
        raise AssertionError("满了不该判")

    monkeypatch.setattr(tr, "judge", judge)
    monkeypatch.setattr(tr, "kick", lambda *a, **k: None)
    weak = tr.record("feed", "gate:feed1", title="weak")
    strong = tr.record("event", "gate:msg3", title="strong")
    await tr.process()
    assert [t.key for t in gate.waiting()] == [f"trg:{strong}", f"trg:{weak}"]


# ---------- 主动工作单接入闸门 ----------
async def test_proactive_work_pump_respects_gate_and_resumes_on_release(gate, app, monkeypatch):
    from test_proactive_work import BRIEF, TRIGGER, claim

    pw = app.proactive_work
    started = []

    async def run_one(wid):
        started.append(wid)

    monkeypatch.setattr(pw, "run_one", run_one)
    monkeypatch.setattr(pw, "foreground", lambda: False)
    monkeypatch.setattr(pw, "blocked", lambda: None)
    keys = fill(gate, 8)
    wid = pw.enqueue(TRIGGER, [claim(app)], BRIEF)["work_id"]
    await asyncio.sleep(0.05)
    assert started == []  # 在办的已经满 8 个：不开工
    assert app.db.one("SELECT status FROM proactive_work WHERE work_id=?", (wid,))["status"] == "queued"  # 没丢
    assert gate.waiting()[0].key == wid and gate.waiting()[0].kind == "proactive_work"
    gate.release(keys[0])  # 位子空出来：闸门叫 background 的 hand_over → pump
    for _ in range(100):
        await asyncio.sleep(0.02)
        if started:
            break
    assert started == [wid]
    await pw.wait_idle()
    assert wid not in gate.tickets  # 做完让出


# ---------- 定时任务接入闸门 ----------
async def test_scheduled_run_waits_for_gate(gate, app, monkeypatch):
    from pam.tasking.tasks import Scheduler

    ran = []

    async def execute(task, trigger, rid, scheduled_for):
        ran.append(task["job_id"])
        return "ok", None

    monkeypatch.setattr(app.tasks, "_execute", execute)
    sch = mk(app, Scheduler)
    task = app.tasks.create("每周整理", "整理", "interval@1h")
    rid = app.tasks.claim_run(task["job_id"], "scheduled", due_at=task["next_run_at"])
    keys = fill(gate, 8)
    t = asyncio.create_task(sch._run(rid))
    await asyncio.sleep(0.1)
    assert ran == [] and gate.waiting()[0].key == f"sched:{task['job_id']}"
    gate.release(keys[0])
    await asyncio.wait_for(t, 5)
    assert ran == [task["job_id"]] and f"sched:{task['job_id']}" not in gate.tickets


async def test_reminders_are_delegated_but_still_bounded_by_total_cap(gate, app, monkeypatch):
    from pam.tasking.tasks import Scheduler

    ran = []

    async def execute(task, trigger, rid, scheduled_for):
        ran.append(task["job_id"])
        return "ok", None

    monkeypatch.setattr(app.tasks, "_execute", execute)
    keys = fill(gate, 8)
    task = app.tasks.create("喝水", "提醒我喝水", "interval@1h", remind="check")
    rid = app.tasks.claim_run(task["job_id"], "scheduled", due_at=task["next_run_at"])
    t = asyncio.create_task(mk(app, Scheduler)._run(rid))
    await asyncio.sleep(0.1)
    assert ran == [] and gate.waiting()[0].key == f"sched:{task['job_id']}" and gate.waiting()[0].reason == "full"  # 交办排在队头，但总在办硬上限满了也不能越界
    gate.release(keys[0])
    await asyncio.wait_for(t, 5)
    assert ran == [task["job_id"]]


# ---------- 摄入接入闸门 ----------
async def test_ingest_batch_stays_unsummarized_when_full(gate, app, monkeypatch):
    src, called = "android.sms", []
    app.ingest.register_source(src, platform="android", origin_kind="message")
    app.ingest.put_observations(src, [{"kind": "sms", "text": "快递已到楼下驿站", "dedup_key": "1"}])

    async def summarize(app_, obs):
        called.append(len(obs))
        return [{"text": "用户的快递到了楼下驿站"}]

    app.ingest.register_summarizer(summarize, sources=[src])
    monkeypatch.setattr(app.ingest_summarizer, "on_slot_free", lambda: None)  # 本用例直接调 observations_to_items，不让 on_free 再旁起一轮
    keys = fill(gate, 8)
    out = await app.ingest.observations_to_items()
    assert called == [] and out["items"] == 0  # 满了：这批留着不摘
    assert app.db.one("SELECT summarized_at FROM observations WHERE source=?", (src,))["summarized_at"] is None
    assert gate.waiting()[0].key == f"ingest:{src}" and gate.waiting()[0].kind == "ingest"
    gate.release(keys[0])
    out = await app.ingest.observations_to_items()
    assert called == [1] and out["items"] == 1 and f"ingest:{src}" not in gate.tickets


# ---------- 运行中心 ----------
def test_run_center_lists_queued_with_wait_and_reason_and_zh_en(gate, app, monkeypatch):
    monkeypatch.setattr(app.job_manager, "clock", gate.test_clock)  # 等了多久 = 管理器的钟 − 登记表记的时刻（登记表的钟）：都跟闸门的假钟对齐
    monkeypatch.setattr(app.job_manager.registry, "clock", gate.test_clock)
    fill(gate, 8)
    gate.request("proactive_work", "pwk1", "整理川藏线资料", rank="proactive")
    gate.test_clock.t += 125
    gate.request("ingest", "ingest:x", "x", rank="idle")
    rows = [r for r in ui_rows(app) if r["state"] == "queued"]
    first = next(r for r in rows if r["key"] == "pwk1")
    assert first["position"] == 1 and first["waited_s"] == 125 and "8 件" in first["why"] and "上限 8" in first["why"]
    assert next(r for r in rows if r["key"] == "ingest:x")["position"] == 2
    monkeypatch.setattr(app.llm, "gate", SimpleNamespace(status=lambda: {}), raising=False)  # FakeLLM 没有模型门
    st = run_center.status(app)
    assert st["gate"]["total_cap"] == 8 and st["gate"]["queued"] == 2 and st["gate"]["in_flight"] == 8
    app.cfg.language = "en"
    try:
        en = next(r for r in ui_rows(app) if r["key"] == "pwk1")["why"]
    finally:
        app.cfg.language = "zh"
    assert "already running" in en


async def test_runs_stop_cancels_a_queued_task(gate, app, monkeypatch):
    from pam.entry.rpc import Rpc

    tr = app.proactive
    monkeypatch.setattr(tr, "kick", lambda *a, **k: None)
    fill(gate, 8)
    tid = tr.record("event", "gate:stop", title="x")
    assert gate.request("proactive_judge", f"trg:{tid}", "x", rank="proactive") is False
    out = await Rpc(app, background=lambda c: None).call("runs.stop", {"kind": "proactive_judge", "key": f"trg:{tid}"}, None)
    assert out == {"status": "cancelled", "queued": True}
    assert app.db.one("SELECT status FROM proactive_triggers WHERE trigger_id=?", (tid,))["status"] == "cancelled"
    assert gate.waiting() == []


# ---------- 迁移：线上那 4 条 failed 触发 ----------
def failed_trigger(app, key: str, at: float) -> str:
    tid = app.proactive.record("feed", key, title=f"标题 {key}")
    with app.db.write() as c:
        c.execute("UPDATE proactive_triggers SET status='failed', reason=NULL, handled_at=? WHERE trigger_id=?", (at, tid))
    return tid


def test_migration_marks_old_failed_triggers_and_they_do_not_hold_capacity(gate, app):
    ids = [failed_trigger(app, f"old{i}", gate.clock() - 112 * 3600) for i in range(4)]
    assert gate.migrate() == 4
    assert gate.migrate() == 0  # 补完就没有可补的了（幂等）
    for tid in ids:
        r = app.db.one("SELECT status, reason FROM proactive_triggers WHERE trigger_id=?", (tid,))
        assert r["status"] == "failed" and r["reason"].startswith("没处理成")
    assert gate.in_flight() == 0 and gate.waiting() == []  # 终态：不占容量、不在队里
    assert gate.status()["in_flight"] == 0
    assert sorted(r["key"] for r in gate.failed_rows()) == sorted(ids)  # 运行中心列出来（112 小时 < 7 天）


def test_failed_triggers_show_in_run_center_for_a_week(gate, app, monkeypatch):
    monkeypatch.setattr(app.llm, "gate", SimpleNamespace(status=lambda: {}), raising=False)
    tid = failed_trigger(app, "fail1", gate.clock() - 54 * 3600)
    gate.migrate()
    rows = run_center.status(app)["failed"]
    assert [r["key"] for r in rows] == [tid] and rows[0]["reason"].startswith("没处理成") and rows[0]["state"] == "failed"
    with app.db.write() as c:
        c.execute("UPDATE proactive_triggers SET handled_at=? WHERE trigger_id=?", (gate.clock() - 8 * 86400, tid))
    assert run_center.status(app)["failed"] == []


def test_work_failure_reason_is_copied_to_the_trigger(app):
    tr = app.proactive
    tr._executor = None
    w = tr.enqueue_work({"kind": "material", "key": "gate:wf1", "origin": "upload", "title": "t"}, [], {"topic": "t", "title": "t"})
    tr.work_update(w["work_id"], status="failed", error="ValueError: 模型没交出结果")
    r = app.db.one("SELECT status, reason FROM proactive_triggers WHERE work_id=?", (w["work_id"],))
    assert r["status"] == "failed" and "模型没交出结果" in r["reason"]  # 以前这里是空的，线上排障看不到为什么


# ---------- R-07：朋友自报的档位不能高于第 3 档 ----------
def test_friend_tier_is_clamped_to_third_tier():
    for claimed, got in (("user", model_gate.SCHEDULED), ("delegated", model_gate.SCHEDULED), ("scheduled", model_gate.SCHEDULED),
                         ("event", model_gate.EVENT), ("goal", model_gate.GOAL), ("background", model_gate.IDLE)):
        assert model_gate.friend_tier(model_gate.tier_of(claimed)) == got, claimed
    assert model_gate.friend_tier(model_gate.tier_of("root")) == model_gate.SCHEDULED  # 认不出按交办 → 也压到第 3 档
    assert model_gate.friend_tier(model_gate.tier_of(None)) == model_gate.SCHEDULED


def test_friend_tier_cap_is_policy_and_user_means_no_cap(monkeypatch):
    real = design.policy("runs").get
    monkeypatch.setattr(model_gate, "pol", lambda k, d: "user" if k == "share_max_tier" else real(f"model.{k}", d))
    assert model_gate.friend_tier(model_gate.USER) == model_gate.USER  # 写 user = 旧行为
    monkeypatch.setattr(model_gate, "pol", lambda k, d: "event" if k == "share_max_tier" else real(f"model.{k}", d))
    assert model_gate.friend_tier(model_gate.SCHEDULED) == model_gate.EVENT


def test_policy_defaults_are_the_documented_ones():
    p = design.policy("runs")
    assert p.get("admission.total_factor", 0) == 2
    assert p.get("admission.friends_reserved", "") == "always" and p.get("admission.delegated_bypass", False) is True
    assert p.get("model.max_factor", 0) == 2 and p.get("model.share_max_tier", "") == "scheduled"
    # 用户优先 + 后台让路（默认开，不用手配）：用户在等 → 后台 0 件；其余时候后台同时在调 1 件；排队不算预算；不信后端宣称的并行路数
    assert p.get("admission.user_priority", -1) == 1 and p.get("admission.max_background_concurrent", -1) == 0  # 0 = 按容量派生
    assert p.get("admission.queue_counts_as_run", -1) == 0 and p.get("model.estimate_from_backend", -1) == 0
    assert [p.get(f"admission.rank.{k}", "") for k in ("proactive_work", "proactive_judge", "loop", "scheduled", "ingest")] == \
        ["proactive", "proactive", "routine", "routine", "idle"]
    assert (DELEGATED, PROACTIVE, ROUTINE, IDLE) == (0, 1, 2, 3)
    assert finish  # 引用 conftest，保持导入


def test_user_facing_text_has_no_internal_words(app):
    from pam.base import locale as i18n

    for key in ("gate.why.full", "gate.cancelled"):
        for lang in ("zh", "en"):
            text = i18n.t(key, lang, n=8, cap=8)
            for bad in ("Core", "中继", "同步", "token", "Token", "relay", "sync"):
                assert bad not in text, (key, lang, bad)
        assert i18n.STRINGS[key]["zh"] and i18n.STRINGS[key]["en"]
