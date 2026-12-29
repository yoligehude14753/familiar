"""活跃并发（docs/design/task-system.md）：并发的限制和计算看「此刻有多少请求真在占推理」，不是派出去多少、登记了多少。
口径：已发给推理端、还没结束的调用（预填充 + 流式生成）；排队等名额的、等工具 / 审批 / 手机的、已收尾的都不算；本机引擎的和朋友分享的分开记。
覆盖：计数口径、等工具的任务不挤准入、借用与归还、用户当面优先（不抢在途）、只在顶到名额时才加回、实测最佳并发、重启从零开始、运行中心显示。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from conftest import ui_rows
from pam.base import design
from pam.model import concurrency, model_gate as mg
from pam.jobs import admission, run_center
from pam.jobs.admission import Admission


def prov(name="p", concurrency=4):
    return SimpleNamespace(name=name, concurrency=concurrency, sign=None, user=False, base_url="")


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    vals = {"poll_s": 0.05, "backoff_base_s": 0.05, "max_backoff_s": 0.4, "retry_after_cap_s": 1.0}
    monkeypatch.setattr(mg, "pol", lambda k, d: vals.get(k, d))
    acts: dict = {}
    monkeypatch.setattr(mg, "act_pol", lambda k, d: acts.get(k, d))
    return acts


@pytest.fixture
def acts(fast):
    return fast


async def settle(n=5):
    for _ in range(n):
        await asyncio.sleep(0.01)


def call(first: asyncio.Event | None, end: asyncio.Event, log: list | None = None, tag: str = ""):
    """假上游调用：等 first 才算收到首字（first_token），等 end 才算结束；被撤记 cancel。"""
    async def go():
        if log is not None:
            log.append(f"start {tag}")
        try:
            if first is not None:
                await first.wait()
                mg.first_token()
            await end.wait()
        except asyncio.CancelledError:
            if log is not None:
                log.append(f"cancel {tag}")
            raise
        return SimpleNamespace(usage=None)
    return go


def spawn(coro, *, friend=False, task=None):
    """在指定的上下文里起一个 task（task 创建时复制上下文）：朋友的请求 / 属于哪个后台任务。"""
    with mg.as_friend(friend), mg.task_scope(task):
        return asyncio.create_task(coro)


# ---------- 计数口径 ----------
async def test_prefill_and_streaming_count_queued_and_finished_do_not():
    g, p = mg.ModelGate(), prov(concurrency=2)
    first, end = asyncio.Event(), asyncio.Event()
    ts = [spawn(g.run(p, call(first, end), prio=mg.SCHEDULED)) for _ in range(3)]
    await settle()
    a = g.activity(p)
    assert (a["mine"], a["prefill"], a["streaming"], a["waiting"], a["friends"]) == (2, 2, 0, 1, 0)  # 第 3 个在排队：不算
    first.set()
    await settle()
    a = g.activity(p)
    assert a["mine"] == 2 and a["prefill"] == 0 and a["streaming"] == 2  # 收到首字：预填充 → 流式，仍算
    end.set()
    await asyncio.gather(*ts)
    a = g.activity(p)
    assert (a["mine"], a["friends"], a["waiting"]) == (0, 0, 0)  # 做完的不算
    assert a["peak"] == 2  # 峰值记着


async def test_prefill_can_be_left_out_by_policy(acts):
    acts["count_prefill"] = False
    g, p = mg.ModelGate(), prov(concurrency=2)
    first, end = asyncio.Event(), asyncio.Event()
    t = spawn(g.run(p, call(first, end), prio=mg.SCHEDULED))
    await settle()
    assert g.activity(p)["mine"] == 0 and g.activity(p)["prefill"] == 1  # 还没收到首字：只在预填充里，不算活跃
    first.set()
    await settle()
    assert g.activity(p)["mine"] == 1
    end.set()
    await t


async def test_friends_requests_are_counted_apart_from_mine():
    g, p = mg.ModelGate(), prov(concurrency=4)
    first, end = asyncio.Event(), asyncio.Event()
    mine = spawn(g.run(p, call(first, end), prio=mg.SCHEDULED))
    fr = [spawn(g.run(p, call(first, end), prio=mg.SCHEDULED), friend=True) for _ in range(2)]
    await settle()
    a = g.activity(p)
    assert (a["mine"], a["friends"], a["active"]) == (1, 2, 3)
    assert g.own_active()["mine"] == 1 and g.own_active()["friends"] == 2
    first.set()
    end.set()
    await asyncio.gather(mine, *fr)


async def test_a_task_waiting_on_a_tool_has_no_open_request():
    """一个任务：调一次模型 → 等工具（审批、手机、浏览器）→ 再调一次。等的那段没有开着的上游请求，所以不算活跃。"""
    g, p = mg.ModelGate(), prov(concurrency=4)
    first, end, tool = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def agent():
        await g.run(p, call(first, end), prio=mg.GOAL)
        await tool.wait()  # 等工具
        await g.run(p, call(None, end), prio=mg.GOAL)

    t = spawn(agent(), task="k1")
    await settle()
    first.set()
    end.set()
    await settle()
    assert g.activity(p)["mine"] == 0 and "k1" not in g.own_active()["owners"]  # 第一次做完、在等工具：不占
    tool.set()
    await t


async def test_first_token_outside_a_call_is_harmless():
    mg.first_token()  # 没有在途调用：什么都不发生


# ---------- 用户当面优先：不抢在途，只有用户说话才撤 ----------
async def test_user_face_to_face_preempts_background_but_background_never_preempts_in_flight():
    g, p = mg.ModelGate(), prov(concurrency=1)
    log: list[str] = []
    bg_first, bg_end, u_end = asyncio.Event(), asyncio.Event(), asyncio.Event()
    bg = spawn(g.run(p, call(bg_first, bg_end, log, "bg"), prio=mg.IDLE))
    await settle()
    sched = spawn(g.run(p, call(None, asyncio.Event(), log, "sched"), prio=mg.SCHEDULED))  # 更靠前的后台档来了：不撤在途的
    await settle()
    assert "cancel bg" not in log and g.activity(p)["mine"] == 1 and g.activity(p)["waiting"] == 1
    user = spawn(g.run(p, call(None, u_end, log, "user"), prio=mg.USER))  # 用户当面：撤掉后台档最晚开始的那个
    await settle()
    assert "cancel bg" in log and log.count("start user") == 1
    a = g.activity(p)
    assert a["mine"] == 1  # 被撤的不算活跃，只数用户这一个
    u_end.set()
    await user
    for t in (bg, sched):
        t.cancel()
    await asyncio.gather(bg, sched, return_exceptions=True)


# ---------- 自适应：只在顶到名额时才加回；变慢按活跃并发比 ----------
def gate_at(t: list[float]) -> mg.ModelGate:
    g = mg.ModelGate()
    g.clock = lambda: t[0]
    return g


def saturate(ln: mg.Lane, n: int, t: list[float]) -> list:
    es = [mg.Entry(mg.GOAL, first_at=0.0, lane=ln, clk=lambda: t[0]) for _ in range(n)]
    ln.inflight += es
    ln.note(t[0])
    return es


def halved(g: mg.ModelGate, p, t) -> mg.Lane:
    for _ in range(3):
        g.backoff(p, 503)
    ln = g.lane(p)
    assert g.cap(ln) == 4  # 8 → 4
    return ln


def test_calm_alone_does_not_raise_the_limit_idle_does_not_need_more():
    t = [1000.0]
    g, p = gate_at(t), prov(concurrency=8)
    ln = halved(g, p, t)
    t[0] += 3600  # 平稳一小时，但没有人在用
    assert g.cap(ln) == 4 and g.lane_view(p)["why"] == "error"


def test_raises_one_when_active_concurrency_reached_the_limit():
    t = [1000.0]
    g, p = gate_at(t), prov(concurrency=8)
    ln = halved(g, p, t)
    t[0] += 601
    assert g.cap(ln) == 4  # 平稳够久，但最近一直没顶到名额
    saturate(ln, 4, t)  # 4 个都在算：顶到了
    assert g.cap(ln) == 5 and g.lane_view(p)["now"] == 5
    t[0] += 601
    assert g.cap(ln) == 6  # 5 个名额里 4 个在算（≥ 0.8 × 名额）：还算顶到，照加
    while ln.inflight:  # 人都走了
        ln.inflight.pop()
    ln.note(t[0])
    t[0] += 700
    assert g.cap(ln) == 6  # 平稳很久、但窗口里没人用：不再加


def test_does_not_raise_when_saturated_but_each_request_is_slow(monkeypatch):
    t = [1000.0]
    g, p = gate_at(t), prov(concurrency=8)
    ln = halved(g, p, t)
    ln.solo.extend([300.0] * 3)
    ln.rates.extend([40.0] * 6)  # 每个请求只有单个时的 13%：已经在拖了
    ln.ks.extend([3.0] * 6)
    t[0] += 601
    saturate(ln, 4, t)
    assert g.efficiency(ln) < 1 / 3
    assert g.cap(ln) == 4  # 顶到了、但速度掉了：不加


def _res(tokens: int):
    return SimpleNamespace(usage={"completion_tokens": tokens})


def test_slowness_is_judged_against_how_many_were_active():
    """同样每个请求 90 token/s（单个时 300）：活跃 2 个就这么慢是引擎有问题（降），活跃 8 个按份额摊是正常（不降）。"""
    for k, expect_down in ((2, True), (8, False)):
        g, p = mg.ModelGate(), prov(concurrency=4)
        for _ in range(3):
            g.observe(p, _res(300), 1.0, True, gen_s=1.0)  # 单个时 300 token/s
        for _ in range(5):
            g.observe(p, _res(90), 1.0, False, active=k, gen_s=1.0)
        view = g.lane_view(p)
        assert (view["now"] < view["set"]) is expect_down, (k, view)
        assert view["why"] == ("slow" if expect_down else None)


# ---------- 实测最佳并发 ----------
def feed(g: mg.ModelGate, p, rows: dict[int, float], n=3, t=1000.0):
    ln = g.lane(p)
    for k, rate in rows.items():
        for _ in range(n):
            ln.perf.append((t, float(k), rate, 0.5))


def test_measured_best_is_where_total_throughput_stops_growing():
    g, p = gate_at([1000.0]), prov(concurrency=4)
    feed(g, p, {1: 100, 2: 90, 3: 70, 4: 50, 5: 40})  # 总吞吐 100 / 180 / 210 / 200 / 200
    m = g.measured_best(p)
    assert m["best"] == 3 and m["at_least"] is None
    assert [c["total"] for c in m["curve"]] == [100.0, 180.0, 210.0, 200.0, 200.0]


def test_measured_best_says_at_least_when_still_growing_and_none_when_not_enough_samples():
    g, p = gate_at([1000.0]), prov(concurrency=4)
    feed(g, p, {1: 100, 2: 95, 3: 90})  # 100 / 190 / 270：还在涨
    m = g.measured_best(p)
    assert m["best"] is None and m["at_least"] == 3
    g2, p2 = gate_at([1000.0]), prov(concurrency=4)
    feed(g2, p2, {2: 90})  # 只有一档
    assert g2.measured_best(p2)["best"] is None and g2.measured_best(p2)["at_least"] is None
    feed(g2, p2, {3: 80}, n=2)  # 样本不够的档不算
    assert g2.measured_best(p2)["curve"] == [{"k": 2, "per_req": 90, "total": 180.0, "n": 3}]


def test_measured_best_ignores_old_samples():
    t = [100000.0]
    g, p = gate_at(t), prov(concurrency=4)
    feed(g, p, {1: 100, 2: 90, 3: 70}, t=1000.0)  # 很久以前的
    assert g.measured_best(p)["samples"] == 0


# ---------- 重启从零开始 ----------
def test_restart_starts_statistics_from_zero_without_crashing(app, monkeypatch):
    g, p = mg.ModelGate(), prov()
    assert g.activity(p) == {"mine": 0, "friends": 0, "active": 0, "prefill": 0, "streaming": 0, "waiting": 0, "waiting_friends": 0, "avg": 0.0, "peak": 0}
    assert g.measured_best(p) == {"best": None, "at_least": None, "samples": 0, "curve": []}
    assert g.own_active()["mine"] == 0
    tg = Admission(app)
    monkeypatch.setattr(app.llm, "gate", g, raising=False)  # app 用的是 FakeLLM，没有门；测试结束自动还原
    assert tg.split() == {"computing": 0, "starting": 0, "parked": 0}
    assert tg.status()["active"]["mine"] == 0


# ---------- 任务闸门：准入看活跃并发 ----------
@pytest.fixture
def agate(app, monkeypatch):
    """最佳并发 4、给朋友 2 → best_own 2 → 最大并发 4 → 总任务上限 8；模型门接真的（假上游），借用打开。
    这一组测的是「活跃并发怎么数、准入怎么按它放行」：后台让路那两条（admission.user_priority / max_background_concurrent）
    在这里关掉，免得同时压着两套规则看不清是哪一条在拦；它们自己的用例在 test_admission_user_priority.py。"""
    real = design.policy("runs").get
    monkeypatch.setattr(admission, "pol", lambda k, d: 0 if k == "user_priority" else 99 if k == "max_background_concurrent" else real(f"admission.{k}", d))
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.compute_share.shared_cap = 2
    g = mg.ModelGate()
    p = prov(concurrency=4)
    monkeypatch.setattr(app.llm, "gate", g, raising=False)
    tg = app.job_manager.gate
    tg.attach()
    tg.tickets.clear()
    tg._swept = float("inf")
    clock = SimpleNamespace(t=1_000_000.0)
    tg.clock, tg._boot = lambda: clock.t, clock.t
    tg.test_clock, tg.mgate, tg.prov = clock, g, p
    yield tg


def open_call(tg: Admission, owner: str | None, *, friend=False, streaming=True):
    """在模型门里放一个开着的上游请求（任务 owner 的 / 朋友的）。"""
    ln = tg.mgate.lane(tg.prov)
    e = mg.Entry(mg.GOAL, owner=owner, friend=friend, first_at=1.0 if streaming else None, lane=ln, clk=lambda: 0.0)
    ln.inflight.append(e)
    ln.note(0.0)
    if owner:
        tg.called(owner)
    return e


def close_call(tg: Admission, e: mg.Entry) -> None:
    ln = tg.mgate.lane(tg.prov)
    ln.inflight.remove(e)
    ln.note(0.0)


def test_active_cap_follows_how_many_friends_are_really_using(agate):
    """容量公式：best_own=2 → 最大并发 4（best_own × max_factor）→ 总数上限 8；活跃模型请求上限按实际朋友占用借用/让出（4/3/2），不乘 max_factor。"""
    cap = agate.capacity()
    assert (cap.best_own, cap.max_concurrency, cap.total_cap) == (2, 4, 8)
    assert agate.active_cap(cap, agate.engine()) == 4  # 朋友没人用：借走（best）
    f1 = open_call(agate, None, friend=True)
    assert agate.active_cap(cap, agate.engine()) == 3  # 朋友用 1 个：自己 3
    f2 = open_call(agate, None, friend=True)
    assert agate.active_cap(cap, agate.engine()) == 2  # 朋友用满他们的 2 个：回到静态公式
    close_call(agate, f1)
    close_call(agate, f2)
    assert agate.active_cap(cap, agate.engine()) == 4  # 还回来又能借


def test_borrowing_can_be_switched_off_back_to_the_static_formula(agate, acts):
    acts["borrow"] = False
    cap = agate.capacity()
    assert agate.active_cap(cap, agate.engine()) == 2
    assert agate.friends_cap(2) == 2


def test_busy_admission_looks_at_active_requests_and_waits_with_a_reason(agate, app):
    open_call(agate, None, friend=True)
    open_call(agate, None, friend=True)  # 朋友用满：自己最大并发 2
    es = {}
    for i in range(2):
        assert agate.request("loop", f"t{i}", f"t{i}", rank="routine") is True
        es[i] = open_call(agate, f"t{i}")
    assert agate.in_flight() == 2 < agate.capacity().total_cap  # 总数还没到 4
    assert agate.request("loop", "t2", "t2", rank="routine") is False  # 但 2 个都在占模型：第 3 个等
    row = next(r for r in ui_rows(app) if r["key"] == "t2")
    assert row["state"] == "queued" and "正忙" in row["why"] and "上限 2" in row["why"]
    app.cfg.language = "en"
    try:
        assert "busy" in next(r for r in ui_rows(app) if r["key"] == "t2")["why"]
    finally:
        app.cfg.language = "zh"


def test_a_task_waiting_on_tool_or_approval_does_not_crowd_new_compute_tasks_but_counts_toward_total(agate):
    open_call(agate, None, friend=True)
    open_call(agate, None, friend=True)
    es = []
    for i in range(2):
        assert agate.request("loop", f"t{i}", f"t{i}", rank="routine") is True
        es.append(open_call(agate, f"t{i}"))
    assert agate.request("loop", "t2", "t2", rank="routine") is False
    close_call(agate, es[0])  # t0 去等工具 / 审批了：没有开着的请求
    assert agate.split()["parked"] == 1 and agate.split()["computing"] == 1
    assert agate.request("loop", "t2", "t2", rank="routine") is True  # t0 不占活跃名额：新的算力型任务进来
    assert agate.in_flight() == 3  # 等工具的照样算在总任务数里
    e2 = open_call(agate, "t2")
    assert agate.request("loop", "t3", "t3", rank="routine") is False  # 2 个在占模型：再来的等
    assert agate.tickets["t3"].reason == "busy" and agate.in_flight() == 3 < agate.capacity().total_cap
    for e in (es[1], e2):
        close_call(agate, e)  # 全都去等工具了
    assert agate.split()["parked"] == 3 and agate.split()["computing"] == 0
    assert agate.request("loop", "t3", "t3", rank="routine") is True
    agate.called("t3")  # 这些票都不在调模型（parked），只看总任务数口径
    assert agate.in_flight() == 4
    # 总任务数口径：best_own 2 × max_factor 2 = 最大并发 4，再 × total_factor 2 = 总数上限 8。
    for i in range(4, 8):
        assert agate.request("loop", f"t{i}", f"t{i}", rank="routine") is True
        agate.called(f"t{i}")
    assert agate.in_flight() == 8  # 凑到总数上限 8
    assert agate.request("loop", "t8", "t8", rank="routine") is False  # 总数到了：不论在等什么都排队（防堆积）
    assert "已经有 8 件" in next(r for r in ui_rows(agate.app) if r["key"] == "t8")["why"]


def test_just_admitted_task_holds_a_slot_until_it_calls_the_model_or_the_grace_runs_out(agate):
    open_call(agate, None, friend=True)
    open_call(agate, None, friend=True)
    for i in range(2):
        assert agate.request("loop", f"t{i}", f"t{i}", rank="routine") is True  # 刚放行，还没调过模型
    assert agate.split()["starting"] == 2
    assert agate.request("loop", "t2", "t2", rank="routine") is False  # 先各按占 1 个算：不然一口气放出去一堆
    agate.test_clock.t += 31  # 放行 30 s 都没调模型：它在等别的（工具 / 审批 / 手机）
    assert agate.split() == {"computing": 0, "starting": 0, "parked": 2}
    assert agate.request("loop", "t2", "t2", rank="routine") is True


def test_waiting_in_the_model_gate_counts_as_wanting_compute(agate):
    """在模型门里排着等名额的请求还没占推理，但它要算力：准入照样把它算在需要算力的里面，不然会无限往里放。"""
    ln = agate.mgate.lane(agate.prov)
    ln.waiting.append((mg.GOAL, 1, 0.0))
    ln.waiting_owner[1] = "w1"
    assert agate.request("loop", "w1", "w1", rank="routine") is True
    eng = agate.engine()
    assert eng["waiting"] == 1 and "w1" in eng["owners"] and agate.split(eng)["computing"] == 1
    assert agate.load(eng) == 1  # 它自己只算一份


def test_friends_borrow_idle_own_slots_and_give_them_back_without_cancelling(agate, app):
    cs = app.compute_share
    assert agate.friends_cap(2) == 4  # 自己一个都没在用：朋友能用整台机器
    assert cs.borrowed_cap(2) == 4
    mine = [open_call(agate, f"t{i}") for i in range(2)]
    assert agate.friends_cap(2) == 2  # 自己用上 2 个：只剩 4 − 2 = 2
    friends = [open_call(agate, None, friend=True) for _ in range(3)]  # 借用时已经放进来 3 个
    mine.append(open_call(agate, "t2"))
    assert agate.friends_cap(2) == 2  # 自己又起来了：新进的朋友请求按分享名额排；
    assert all(e in agate.mgate.lane(agate.prov).inflight and not e.preempted for e in friends)  # 在途的朋友请求一个都没撤
    assert agate.friends_cap(0) == 0  # 只有一个名额的机器（不分享）不借
    assert Admission(app).friends_cap(None) is None


def test_friends_get_only_the_reserved_part_when_own_work_is_queued(agate):
    ln = agate.mgate.lane(agate.prov)
    ln.waiting.append((mg.GOAL, 1, 0.0))  # 自己的活在模型门里排着
    assert agate.friends_cap(2) == 2
    ln.waiting.clear()
    assert agate.request("loop", "q0", "q0") is True
    for i in range(1, 9):
        agate.request("loop", f"q{i}", f"q{i}")  # 8 个满了，第 9 个排队
    assert agate.waiting() and agate.friends_cap(2) == 2  # 闸门里有排队的：朋友不借


def test_gate_failure_in_reading_activity_falls_back_to_total_cap_only(agate, monkeypatch):
    monkeypatch.setattr(agate.mgate, "own_active", lambda *a, **k: 1 / 0)
    assert agate.engine() is None
    assert agate.request("loop", "x", "x") is True  # 读不出活跃并发：只按总数，放行
    assert agate.friends_cap(2) == 2


def test_run_center_shows_active_slots_total_and_queued_per_source(agate, app):
    open_call(agate, "a1")
    open_call(agate, "a2", streaming=False)
    open_call(agate, None, friend=True)
    agate.request("loop", "a1", "a1")
    agate.called("a1")
    agate.request("loop", "tool", "tool")
    agate.test_clock.t += 31  # tool 没调过模型：在等别的
    st = run_center.status(app)["gate"]
    a = st["active"]
    assert (a["mine"], a["friends"], a["prefill"], a["streaming"]) == (2, 1, 1, 2)
    assert a["cap"] == 3 and a["slots"] == 4 and a["parked"] == 1 and a["computing"] == 1
    assert a["requests"] == 3 and st["active_model_requests"] == 3 and st["parked_total"] == 1
    assert (st["total_cap"], st["in_flight"], st["queued"]) == (8, 2, 0)
    src = st["sources"][0]
    assert src["active"]["mine"] == 2 and src["active"]["friends"] == 1 and src["slots"] == 4
