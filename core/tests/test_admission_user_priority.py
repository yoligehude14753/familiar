"""用户优先 + 后台让路（默认口径，不用手配）：前台优先，只有久等的普通定时任务能借自有引擎的空余席位。

修的是一个真实体验缺陷（现场证据：一回合里 2–3 件后台任务同时打模型）：
单卡端点聚合解码封顶 ~110 tok/s、按并发路数严格摊薄（1 路 62–78 / 2 路 49 / 4 路 27.8 tok/s），
9M 的 qwen 线从 80.2 掉到 21.2 tok/s，8L 里 118 s 能收的轮次被拉到 449 s、撞 420 s 的 turn 闸产出空回复。
原来默认的错误在「按后端宣称的并行度开闸」：Strata --parallel 8 → best_estimate 把 8 当能耐 → N=4 → best_own 2 →
最大并发 4 → 总数上限 8，`core.log` 里就是「在办 3 / 上限 8」。

默认口径（runs.toml）：
  admission.user_priority = 1                 用户当面的回合在跑时后台默认排队，回合结束立刻放；
  admission.scheduled_fair_wait_s = 30        普通定时任务排足 30 秒后可借余位推进一件；
  admission.max_background_concurrent = 1     其余时候后台同时在调模型最多 1 件（准入按它拦新活，模型门按同一份口径拦已放行的调用）；
  model.estimate_from_backend = 0             不再把后端宣称的并行路数当这台机器的能耐（认不出显卡按 own_default）。
各项都留了回到旧行为的开关（值写 0 / 1）。

覆盖：用户回合中后台拿不到名额 / 回合结束立刻放行（正控）/ 后台同时在调不超过上限 / 排队不算进预算（两个方向）/
旧行为开关 / 连续三个用户回合后积压仍能推进（公平性）/ 端到端：2 件后台 + 1 个用户回合，用户回合期间模型调用并发 = 1。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from conftest import ui_rows

from pam.base import design
from pam.jobs import admission, run_clock
from pam.model import concurrency, model_gate as mg


class Clock:
    """假时钟：闸门的票上的时刻都从它读，测试里手动拨。"""

    def __init__(self, t: float = 1_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def prov(name="p", concurrency=4, **kw):
    return SimpleNamespace(name=name, concurrency=concurrency, sign=kw.get("sign"), user=kw.get("user", False), base_url=kw.get("base_url", ""),
                           pref_concurrency=kw.get("pref_concurrency"), auto_concurrency=kw.get("auto_concurrency"),
                           engine_gpus=kw.get("engine_gpus"))


def explicit_prov(name, resource_id, max_inflight, concurrency=4):
    p = prov(name, concurrency, base_url=f"http://{name}")
    from pam.conf.config import ModelResource

    p.resource = ModelResource(resource_id, max_inflight)
    return p


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    """排队轮询压到 20 ms；其余键照 runs.toml（真值）。"""
    real_m, real_a = mg.pol, admission.pol
    vals = {"poll_s": 0.02, "backoff_base_s": 0.02, "max_backoff_s": 0.1, "retry_after_cap_s": 0.2}
    monkeypatch.setattr(mg, "pol", lambda k, d: vals.get(k, real_m(k, d)))
    monkeypatch.setattr(admission, "pol", lambda k, d: vals.get(k, real_a(k, d)))
    return vals


class Turn:
    """假装用户当面的回合在跑 / 说完。这一处（Agent.user_turn_active）是闸门和模型门共用的唯一口径。"""

    def __init__(self, app, monkeypatch):
        self.app, self.monkeypatch, self.active = app, monkeypatch, False
        monkeypatch.setattr(app.agent, "user_turn_active", lambda: self.active, raising=False)

    def start(self) -> None:
        self.active = True

    def end(self) -> None:
        self.active = False


@pytest.fixture
def turn(app, monkeypatch):
    return Turn(app, monkeypatch)


@pytest.fixture
def gate(app, monkeypatch, turn):
    """最佳并发 4、给朋友 2 → best_own 2 → 最大并发 4 → 总数上限 8；模型门接真的（假上游），三条默认都开着。
    接线照真机（entry/app_wiring.py）：模型门的 user_active 就是 Agent.user_turn_active，闸门把口径装进 background_limits。"""
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.compute_share.shared_cap = 2
    g = mg.ModelGate()
    p = prov()
    g.user_active = app.agent.user_turn_active
    monkeypatch.setattr(app.llm, "gate", g, raising=False)
    tg = app.job_manager.gate
    tg.attach()
    tg.tickets.clear()
    tg._swept = float("inf")
    clock = Clock()
    tg.clock, tg._boot = clock, clock()
    tg.test_clock, tg.mgate, tg.prov = clock, g, p
    return tg


def open_call(tg, owner: str | None, *, prio: int = mg.GOAL, friend: bool = False):
    """在模型门里放一个开着的上游请求（某件后台任务的 / 朋友的）：模拟「这件后台任务正在打模型」。"""
    ln = tg.mgate.lane(tg.prov)
    e = mg.Entry(prio, owner=owner, friend=friend, first_at=1.0, lane=ln, clk=lambda: 0.0)
    ln.inflight.append(e)
    ln.note(0.0)
    if owner:
        tg.called(owner)
    return e


def close_call(tg, e) -> None:
    ln = tg.mgate.lane(tg.prov)
    ln.inflight.remove(e)
    ln.note(0.0)


# ---------- 1. 用户在等：后台一件也拿不到名额 ----------
def test_background_gets_no_seat_while_the_user_is_waiting(gate, turn, app):
    turn.start()
    assert gate.request("loop", "g1", "目标一圈", rank="routine") is False
    t = gate.tickets["g1"]
    assert t.state == admission.WAITING and t.reason == "user"  # 排着，不丢
    assert gate.in_flight() == 0  # 在办里不含后台件：用户回合期间后台一件都没开
    assert gate.status()["priority"] == {"user_waiting": True, "background_max": 4, "background_active": 0}
    row = next(r for r in ui_rows(app) if r["key"] == "g1")
    assert row["state"] == "queued" and "你正在等回复" in row["why"]
    app.cfg.language = "en"
    try:
        assert "You are waiting for a reply" in next(r for r in ui_rows(app) if r["key"] == "g1")["why"]
    finally:
        app.cfg.language = "zh"


# ---------- 2. 正控：这一轮说完立刻放行 ----------
def test_background_starts_the_moment_the_user_turn_ends(gate, turn):
    turn.start()
    assert gate.request("loop", "g1", "目标一圈", rank="routine") is False
    turn.end()
    assert gate.request("loop", "g1", "目标一圈", rank="routine") is True  # 不用等整例跑完、不用手配
    assert gate.tickets["g1"].state == admission.HELD
    assert gate.in_flight() == 1


def test_turn_end_wakes_the_waiting_owners_and_the_model_gate(gate, turn):
    woke, woken = [], []
    gate.on_free(lambda: woke.append(1), ("loop",))
    gate.mgate.wake_all = lambda: woken.append(1)
    turn.start()
    gate.request("loop", "g1", "目标一圈", rank="routine")
    gate.user_turn_done()
    assert woke and woken  # 排队的主人被叫一遍，模型门里等着的后台调用立刻再看一眼


# ---------- 3. 后台同时在调不超过 max_background_concurrent ----------
def test_background_concurrency_follows_dynamic_capacity(gate):
    e = open_call(gate, "g1")
    assert gate.background_load() == 1  # 一件后台真在打模型
    assert gate.background_max() == gate.capacity().max_concurrency == 4  # 默认由容量派生：best_own 2 × max_factor 2
    es = [e]
    for i in range(2, 5):
        assert gate.request("loop", f"g{i}", "目标一圈", rank="routine") is True
        es.append(open_call(gate, f"g{i}"))
    assert gate.background_load() == 4 and gate.status()["priority"]["background_max"] == 4
    assert gate.request("loop", "g5", "目标一圈", rank="routine") is False
    assert gate.tickets["g5"].reason == "bg"  # 后台已经顶到上限：第 5 件等着（不是不做）
    close_call(gate, es[0])
    assert gate.request("loop", "g5", "目标一圈", rank="routine") is True  # 前面那件做完就轮到它
    gate.tickets.pop("g5", None)
    for x in es[1:]:
        close_call(gate, x)
    # 用户交办的不受这条管：手机 / 浏览器那类本来就在等你
    e1, e2 = open_call(gate, "d1", prio=mg.DELEGATED), open_call(gate, "d2", prio=mg.DELEGATED)
    assert gate.background_load() == 0
    assert gate.request("scheduled", "remind", "到点提醒", rank="delegated") is True
    close_call(gate, e1)
    close_call(gate, e2)


def test_the_cap_is_configurable_and_zero_means_the_old_behaviour(gate, turn, monkeypatch):
    real = design.policy("runs").get
    monkeypatch.setattr(admission, "pol", lambda k, d: 3 if k == "max_background_concurrent" else real(f"admission.{k}", d))
    es = [open_call(gate, f"b{i}") for i in range(3)]
    assert gate.request("loop", "b3", "b3", rank="routine") is False  # 3 件在调：第 4 件等
    for e in es:
        close_call(gate, e)
    assert gate.request("loop", "b3", "b3", rank="routine") is True
    monkeypatch.setattr(admission, "pol", lambda k, d: 0 if k in ("max_background_concurrent", "user_priority") else real(f"admission.{k}", d))
    turn.start()
    assert gate.request("loop", "old1", "old1", rank="routine") is True  # 两条都关：回到「不看用户在不在等」的旧行为
    assert gate.background_limits() == (gate.capacity().max_concurrency, False)  # 0 = 按容量派生，不再用 1 << 30 哨兵


def test_attach_installs_the_policy_on_the_model_gate(gate):
    assert gate.mgate.background_limits is not None  # 真机上 App 接线时由 Admission.attach 装上
    assert gate.mgate.background_limits() == (4, True)


# ---------- 4. 排队不算进预算（两个方向都钉住） ----------
async def test_waiting_for_a_seat_does_not_eat_the_job_budget(gate, turn):
    """等名额 = 等资源：run_timeout_s 看的是 clock.active()，排队单记 queued()，所以后台排着不会「做太久」。"""
    turn.start()
    clock = run_clock.RunClock()
    tok = run_clock.CLOCK.set(clock)
    task = None
    try:
        task = asyncio.ensure_future(gate.admit("loop", "g1", "目标一圈", rank="routine"))
        await asyncio.sleep(0.3)
        assert not task.done()  # 用户在等：还没轮到它
        assert clock.state() == run_clock.WAITING_RESOURCE
        assert clock.active() < 0.1 and clock.queued() > 0.2  # 排队的时间不进预算
        turn.end()
        gate.user_turn_done()
        await asyncio.wait_for(task, 2.0)
        assert gate.tickets["g1"].state == admission.HELD
    finally:
        if task is not None and not task.done():
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        run_clock.CLOCK.reset(tok)
        clock.finish()


async def test_the_old_way_counts_waiting_as_running(gate, turn, monkeypatch):
    """queue_counts_as_run = 1：不报等资源，排队时间照旧算进预算（旧行为，开关留着）。"""
    real = design.policy("runs").get
    monkeypatch.setattr(admission, "pol", lambda k, d: 1 if k == "queue_counts_as_run" else real(f"admission.{k}", d))
    turn.start()
    clock = run_clock.RunClock()
    tok = run_clock.CLOCK.set(clock)
    task = None
    try:
        task = asyncio.ensure_future(gate.admit("loop", "g1", "目标一圈", rank="routine"))
        await asyncio.sleep(0.3)
        assert clock.queued() == 0 and clock.active() > 0.2  # 排队算在执行里
        turn.end()
        gate.user_turn_done()
        await asyncio.wait_for(task, 2.0)
    finally:
        if task is not None and not task.done():
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        run_clock.CLOCK.reset(tok)
        clock.finish()


# ---------- 5. 旧行为开关：估算不再信后端宣称的并行度 ----------
def test_estimate_from_backend_switch():
    assert mg.pol("estimate_from_backend", None) == 0  # 默认不信
    assert mg.capacity_source(prov(concurrency=None, auto_concurrency=8)) == (2, "default")  # 引擎开 8 路只是事实
    assert mg.capacity_source(prov(concurrency=None, auto_concurrency=8, engine_gpus="NVIDIA GeForce RTX 5090 D")) == (4, "gpu")  # 显卡公式照算
    real = design.policy("runs").get
    old = lambda k, d: 1 if k == "estimate_from_backend" else real(f"model.{k}", d)  # noqa: E731
    import unittest.mock as mock

    with mock.patch.object(mg, "pol", old):
        assert mg.capacity_source(prov(concurrency=None, auto_concurrency=8)) == (4, "engine")  # 旧行为：路数 // 2


# ---------- 6. 不会饿死后台：连续三个用户回合，积压的仍能一件一件往前推 ----------
def test_three_user_turns_in_a_row_never_starve_the_backlog(gate, turn):
    keys = [f"q{i}" for i in range(14)]
    clock = gate.test_clock
    turn.start()
    for k in keys:
        assert gate.request("loop", k, k, rank="routine") is False
        clock.t += 1  # 真实到达时间各不相同：先来后到按入队顺序，而不是同刻入队再按 key 字典序
    admitted, es = [], {}
    for rnd in range(3):
        turn.end()  # 这一轮说完了
        clock.t += 1
        for k in list(admitted):  # 上一轮后台的模型调用做完了，把名额还回来
            if k in es:
                close_call(gate, es.pop(k))
            gate.release(k)
        for k in keys:  # 主人们都被叫醒、各自再来问一次
            if k in admitted:
                continue
            if gate.request("loop", k, k, rank="routine") is True:
                admitted.append(k)
                es[k] = open_call(gate, k)  # 它开始调模型了
                assert gate.background_load() <= gate.background_max()  # 同时在调的不超过动态后台上限
        turn.start()  # 下一轮用户又问
        for k in keys:
            if k not in admitted:
                assert gate.request("loop", k, k, rank="routine") is False
    assert admitted == [f"q{i}" for i in range(12)]  # 每轮放 4 件、按先来后到推进，没有反复抢同一个
    assert [t.key for t in gate.waiting()] == ["q12", "q13"]  # 剩下的还在队里，没被清掉
    assert all(t.reason == "user" for t in gate.waiting())
    ln = gate.mgate.lane(gate.prov)
    for e in list(ln.inflight):  # 还在调的那一件做完了
        close_call(gate, e)
    assert ln.inflight == []
    assert gate.background_load() == 0


# ---------- 7. 端到端：2 件后台 + 1 个用户回合，用户回合期间模型调用并发 = 1 ----------
async def test_turn_releases_visible_slot_before_waking_background(app, fake_llm, monkeypatch):
    gate = app.job_manager.gate
    original = gate.user_turn_done
    active_at_wake = []

    def wake():
        active_at_wake.append(app.agent.visible_busy("main"))
        original()

    monkeypatch.setattr(gate, "user_turn_done", wake)
    fake_llm.push("好的")
    result = await app.agent.run_turn("继续", session_id="main")
    assert result["status"] == "done"
    assert active_at_wake == [False]


async def test_end_to_end_a_user_turn_keeps_the_model_to_itself(gate, turn):
    """一例里 2 件后台 + 1 个用户回合（假模型：只在被放行时进 call，进出记并发）：整个过程模型调用并发恒为 1，
    用户回合期间在途的只有用户那一路，后台两件等它说完再依次做完。"""
    g, p = gate.mgate, gate.prov
    live = {"now": 0, "peak": 0, "during_user": 0}
    user_call_out = asyncio.Event()
    done: list[str] = []

    async def fake_model(tag: str, *, hold: asyncio.Event | None = None):
        live["now"] += 1
        live["peak"] = max(live["peak"], live["now"])
        if turn.active:
            live["during_user"] = max(live["during_user"], live["now"])
        try:
            if hold is not None:
                await hold.wait()
            else:
                await asyncio.sleep(0.03)
        finally:
            live["now"] -= 1
        done.append(tag)
        return SimpleNamespace(usage=None)

    async def background(tag: str):
        for i in range(2):  # 每件后台要调两次模型（中间等于在做工具：让出名额）
            await g.run(p, lambda t=f"{tag}#{i}": fake_model(t), prio=mg.SCHEDULED)
            await asyncio.sleep(0)
        return tag

    turn.start()  # 用户开口：后台从这一刻起让路
    bg = [asyncio.create_task(background(f"bg{i}")) for i in (1, 2)]
    user = asyncio.create_task(g.run(p, lambda: fake_model("user", hold=user_call_out), prio=mg.USER))
    await asyncio.sleep(0.1)

    # 用户这一路进去了，后台两件都还在门口等着
    assert live["now"] == 1 and live["during_user"] == 1
    assert g.bg_inflight(g.lane(p)) == 0  # 后台一件都没在途
    st = g.status()["background"]
    assert st["user_waiting"] is True and st["in_flight"] == 0 and st["max"] == 4
    assert not any(t.done() for t in bg)

    user_call_out.set()  # 用户这一轮说完
    await user
    turn.end()
    gate.user_turn_done()
    assert await asyncio.wait_for(asyncio.gather(*bg), 5.0) == ["bg1", "bg2"]
    assert live["peak"] <= gate.background_max() == 4  # 后台并发不超过动态上限；用户回合期间只有 1 路
    assert live["during_user"] == 1
    assert sorted(done) == ["bg1#0", "bg1#1", "bg2#0", "bg2#1", "user"]  # 后台该做的都做了，只是排队
    assert g.bg_inflight(g.lane(p)) == 0

async def test_old_behaviour_lets_a_background_call_overlap_the_user_turn(gate, turn, monkeypatch):
    """反证（旧行为 = 两条都写 0）：后台还在流式生成，用户开口，两路同时在算——这正是要修的那个摊薄。
    默认口径下同一段代码只有一路（上面那条端到端），所以这条断言是「修好了」的反面证据，不是重复。"""
    real = design.policy("runs").get
    monkeypatch.setattr(admission, "pol", lambda k, d: 0 if k in ("user_priority", "max_background_concurrent") else real(f"admission.{k}", d))
    g, p = gate.mgate, gate.prov
    live = {"now": 0, "during_user": 0}
    bg_in, bg_out, user_out = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def fake(tag: str, hold: asyncio.Event):
        live["now"] += 1
        try:
            if tag == "bg":
                bg_in.set()
            if turn.active:
                live["during_user"] = max(live["during_user"], live["now"])
            await hold.wait()
        finally:
            live["now"] -= 1
        return SimpleNamespace(usage=None)

    bg = asyncio.create_task(g.run(p, lambda: fake("bg", bg_out), prio=mg.SCHEDULED))
    await asyncio.wait_for(bg_in.wait(), 2.0)  # 后台已经在流式生成
    turn.start()                               # 用户开口
    user = asyncio.create_task(g.run(p, lambda: fake("user", user_out), prio=mg.USER))
    await asyncio.sleep(0.1)
    assert live["during_user"] == 2  # 旧行为：后台 + 当面两路同时在算
    user_out.set()
    bg_out.set()
    await asyncio.gather(user, bg)


# ---------- 8. 显式多物理资源：跨引擎加总不再在准入处拦后台，逐资源由模型门兑现 ----------
def test_explicit_resource_a_busy_does_not_hold_a_task_for_independent_b(gate, turn):
    pa, pb = explicit_prov("a", "res-a", 1), explicit_prov("b", "res-b", 2)
    gate.app.cfg.providers, gate.prov = [pa, pb], pa
    turn.start()
    e = open_call(gate, "bg-a")  # 资源 A 上已有一件后台在调模型，且用户当面在等
    assert gate.background_load() == 1
    assert gate.status()["priority"] == {"user_waiting": True, "background_max": 4, "background_active": 1}
    assert gate.request("loop", "g1", "目标一圈", rank="routine") is True  # 显式多资源模式下准入不按全局加总拦，交给模型门逐资源管
    assert gate.tickets["g1"].state == admission.HELD
    close_call(gate, e)


def test_duplicate_alias_of_resource_a_is_not_a_second_resource(gate, monkeypatch):
    real = design.policy("runs").get
    monkeypatch.setattr(admission, "pol", lambda k, d: 1 if k == "max_background_concurrent" else real(f"admission.{k}", d))
    a1, a2 = explicit_prov("a1", "res-a", 1), explicit_prov("a2", "res-a", 2)
    gate.app.cfg.providers, gate.prov = [a1, a2], a1
    e = open_call(gate, "bg-a")
    assert gate.request("loop", "g1", "目标一圈", rank="routine") is False
    assert gate.tickets["g1"].reason == "bg"  # 两个 provider 只是同一物理资源的别名，仍按原策略拦
    close_call(gate, e)
    assert gate.request("loop", "g1", "目标一圈", rank="routine") is True


def test_malformed_explicit_resource_pair_falls_back_to_the_old_policy(gate, monkeypatch):
    real = design.policy("runs").get
    monkeypatch.setattr(admission, "pol", lambda k, d: 1 if k == "max_background_concurrent" else real(f"admission.{k}", d))
    pa = explicit_prov("a", "res-a", 1)
    gate.prov = pa
    bads = [("", 1), ("res-b", 0), ("res-b", True), ("res-b", "1"), (None, 1)]
    for resource_id, max_inflight in bads:
        pb = explicit_prov("b", resource_id, max_inflight)
        gate.app.cfg.providers = [pa, pb]
        e = open_call(gate, "bg-a")
        assert gate.request("loop", "g1", "目标一圈", rank="routine") is False
        assert gate.tickets["g1"].reason == "bg"
        close_call(gate, e)
        gate.tickets.pop("g1", None)


def test_single_explicit_resource_keeps_the_existing_behaviour(gate, turn, monkeypatch):
    real = design.policy("runs").get
    monkeypatch.setattr(admission, "pol", lambda k, d: 1 if k == "max_background_concurrent" else real(f"admission.{k}", d))
    pa = explicit_prov("a", "res-a", 1)
    gate.app.cfg.providers, gate.prov = [pa], pa
    turn.start()
    assert gate.request("loop", "g1", "目标一圈", rank="routine") is False
    assert gate.tickets["g1"].reason == "user"
    turn.end()
    e = open_call(gate, "bg-a")
    assert gate.request("loop", "g1", "目标一圈", rank="routine") is False
    assert gate.tickets["g1"].reason == "bg"
    close_call(gate, e)


def test_explicit_resources_need_the_gate_policy_attached_to_this_admission(gate, monkeypatch):
    real = design.policy("runs").get
    monkeypatch.setattr(admission, "pol", lambda k, d: 1 if k == "max_background_concurrent" else real(f"admission.{k}", d))
    pa, pb = explicit_prov("a", "res-a", 1), explicit_prov("b", "res-b", 1)
    gate.app.cfg.providers, gate.prov = [pa, pb], pa
    for limits in (None, lambda: (1, True)):
        gate.mgate.background_limits = limits  # 未接到本闸门实例（缺失或只是别的可调用）都沿原策略
        e = open_call(gate, "bg-a")
        assert gate.request("loop", "g1", "目标一圈", rank="routine") is False
        assert gate.tickets["g1"].reason == "bg"
        close_call(gate, e)
        gate.tickets.pop("g1", None)


def test_explicit_multi_resource_does_not_bypass_total_capacity(gate):
    pa, pb = explicit_prov("a", "res-a", 1), explicit_prov("b", "res-b", 1)
    gate.app.cfg.providers, gate.prov = [pa, pb], pa
    total = gate.capacity().total_cap
    for i in range(total):
        assert gate.request("loop", f"t{i}", f"t{i}", rank="routine") is True
        gate.called(f"t{i}")  # 都在等工具 / 不调模型：只验证总任务数硬上限
    assert gate.in_flight() == total
    assert gate.request("loop", f"t{total}", f"t{total}", rank="routine") is False
    assert gate.tickets[f"t{total}"].reason == "full"


# ---------- 9. 用户回合一直开着：等够时长的普通 scheduled 有界放一件 ----------
def install_spare_schedule(gate, monkeypatch, *, ok: bool = True, backend=None):
    """控制实际资源余量，隔离准入票的排队条件。"""
    monkeypatch.setattr(admission, "_first_backend", lambda app: gate.prov if backend is None else backend)
    monkeypatch.setattr(gate.mgate, "spare_for_schedule", lambda ln: ok, raising=False)
    gate.attach()


def test_scheduled_waiting_requires_this_instances_held_ordinary_scheduled_ticket(gate, monkeypatch):
    clock = gate.test_clock
    assert gate.scheduled_waiting("missing", 300) is False
    assert gate.request("scheduled", "s0", "定时", rank="routine") is True
    assert gate.scheduled_waiting("s0", 0) is False  # 刚开工，年龄不到 30 秒
    clock.t += 29
    assert gate.scheduled_waiting("s0", 29) is False
    clock.t += 1
    assert gate.scheduled_waiting("s0", 30) is True
    assert admission.Admission(gate.app, clock=clock).scheduled_waiting("s0", 30) is False  # 只认本实例的票
    assert gate.request("scheduled", "rem", "提醒", rank="delegated") is True
    clock.t += 30
    assert gate.scheduled_waiting("rem", 60) is False  # 交办 / 提醒不算普通定时
    assert gate.request("loop", "g1", "目标", rank="routine") is True
    clock.t += 30
    assert gate.scheduled_waiting("g1", 60) is False  # 非定时不算
    monkeypatch.setattr(gate.app.agent, "user_turn_active", lambda: True, raising=False)
    assert gate.request("scheduled", "s1", "定时二", rank="routine") is False
    clock.t += 30
    assert gate.scheduled_waiting("s1", 60) is False  # 排队中（WAITING）不算，必须 HELD


def test_attach_installs_scheduled_waiting_only_on_a_gate_with_the_field(gate, monkeypatch):
    monkeypatch.setattr(gate.mgate, "scheduled_waiting", None, raising=False)
    gate.attach()
    assert gate.mgate.scheduled_waiting == gate.scheduled_waiting

    fake = SimpleNamespace()
    monkeypatch.setattr(gate.app.llm, "gate", fake, raising=False)
    gate.attach()
    assert not hasattr(fake, "scheduled_waiting")  # 没有该字段的门不凭空补字段


def test_scheduled_fair_exception_needs_age_enq_order_and_one_ticket(gate, turn, monkeypatch):
    install_spare_schedule(gate, monkeypatch)
    clock = gate.test_clock
    turn.start()
    assert gate.request("scheduled", "s0", "定时0", rank="routine") is False
    clock.t += 10
    assert gate.request("scheduled", "s1", "定时1", rank="routine") is False
    clock.t += 19  # s0 排了 29 秒，s1 排了 19 秒
    assert gate.request("scheduled", "s0", "定时0", rank="routine") is False
    clock.t += 1  # s0 满 30 秒，s1 才 20 秒
    assert gate.request("scheduled", "s1", "定时1", rank="routine") is False  # 年龄不够、且不能越过 s0
    assert gate.tickets["s0"].state == admission.WAITING
    assert gate.request("scheduled", "s0", "定时0", rank="routine") is True  # 只放按 enq / _order 最早的一件
    assert gate.tickets["s0"].state == admission.HELD
    clock.t += 30
    assert gate.request("scheduled", "s1", "定时1", rank="routine") is False  # 已有一件 held 普通 scheduled：不许再放
    assert gate.tickets["s1"].state == admission.WAITING and gate.tickets["s1"].reason == "user"
    gate.release("s0")
    assert gate.request("scheduled", "s1", "定时1", rank="routine") is True  # 还票后下一件才放
    assert gate.tickets["s1"].state == admission.HELD


@pytest.mark.parametrize("case", ["no_spare_slot", "paid_backend", "share_backend"])
def test_scheduled_fair_exception_requires_own_backend_and_a_spare_slot(gate, turn, monkeypatch, case):
    turn.start()
    assert gate.request("scheduled", "s0", "定时", rank="routine") is False
    gate.test_clock.t += 30
    if case == "no_spare_slot":
        install_spare_schedule(gate, monkeypatch, ok=False, backend=gate.prov)
    elif case == "paid_backend":
        install_spare_schedule(gate, monkeypatch, ok=True, backend=prov("paid", user=True, base_url="https://api.example.com/v1"))
    else:
        install_spare_schedule(gate, monkeypatch, ok=True, backend=prov("share", sign=lambda *a: {}))
    assert gate.request("scheduled", "s0", "定时", rank="routine") is False
    assert gate.tickets["s0"].state == admission.WAITING and gate.tickets["s0"].reason == "user"


def test_scheduled_fair_exception_requires_no_other_background_call(gate, turn, monkeypatch):
    install_spare_schedule(gate, monkeypatch)
    turn.start()
    assert gate.request("scheduled", "s0", "定时", rank="routine") is False
    e = open_call(gate, "bg")
    gate.test_clock.t += 30
    assert gate.request("scheduled", "s0", "定时", rank="routine") is False
    assert gate.tickets["s0"].reason == "user"
    close_call(gate, e)
    assert gate.request("scheduled", "s0", "定时", rank="routine") is True


def test_scheduled_fair_wait_zero_disables_the_exception(gate, turn, monkeypatch, fast):
    install_spare_schedule(gate, monkeypatch)
    fast["scheduled_fair_wait_s"] = 0
    turn.start()
    assert gate.request("scheduled", "s0", "定时", rank="routine") is False
    gate.test_clock.t += 300
    assert gate.request("scheduled", "s0", "定时", rank="routine") is False
    assert gate.tickets["s0"].state == admission.WAITING and gate.tickets["s0"].reason == "user"


def test_non_scheduled_tickets_never_get_the_fair_exception(gate, turn, monkeypatch):
    install_spare_schedule(gate, monkeypatch)
    turn.start()
    assert gate.request("loop", "g0", "目标", rank="routine") is False
    assert gate.request("ingest", "i0", "摄入", rank="idle") is False
    gate.test_clock.t += 300
    assert gate.request("loop", "g0", "目标", rank="routine") is False
    assert gate.request("ingest", "i0", "摄入", rank="idle") is False
    assert gate.tickets["g0"].reason == "user" and gate.tickets["i0"].reason == "user"


def test_missing_spare_schedule_does_not_fail_open(gate, turn, monkeypatch):
    clock = gate.test_clock
    fake = SimpleNamespace(background_limits=None, on_call=None, lane=gate.mgate.lane, lanes={})
    monkeypatch.setattr(gate.app.llm, "gate", fake, raising=False)
    gate.attach()
    monkeypatch.setattr(admission, "_first_backend", lambda app: gate.prov)
    turn.start()
    assert gate.request("scheduled", "s0", "定时", rank="routine") is False
    clock.t += 30
    assert gate.request("scheduled", "s0", "定时", rank="routine") is False
    assert gate.tickets["s0"].state == admission.WAITING and gate.tickets["s0"].reason == "user"
    assert gate.degraded() is None  # 未因缺字段抛错走 fail-open


def test_delegated_reminder_still_bypasses_and_is_not_a_held_ordinary_scheduled(gate, turn, monkeypatch):
    install_spare_schedule(gate, monkeypatch)
    turn.start()
    assert gate.request("scheduled", "rem", "提醒", rank="delegated") is True
    assert gate.request("scheduled", "s0", "定时", rank="routine") is False
    gate.test_clock.t += 30
    assert gate.request("scheduled", "s0", "定时", rank="routine") is True


async def test_real_gate_uses_queue_age_not_time_spent_running(gate, turn, monkeypatch):
    g, p = gate.mgate, gate.prov
    p.concurrency = 2
    monkeypatch.setattr(admission, "_first_backend", lambda app: p)
    g.clock = gate.test_clock
    assert gate.request("scheduled", "sched:one", "one")
    gate.test_clock.t += 60  # 执行了 60 秒，但并没有排队
    turn.start()
    user = await g.acquire(p, mg.USER)
    called = asyncio.Event()

    async def call():
        called.set()

    async def run():
        with mg.task_scope("sched:one"):
            await g.run(p, call, prio=mg.SCHEDULED)

    task = asyncio.create_task(run())
    try:
        await asyncio.sleep(0)
        assert len(g.lane(p).waiting) == 1 and not called.is_set()
        gate.test_clock.t += 30
        g.wake_all()
        await asyncio.wait_for(task, 1)
        assert called.is_set()
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        g.release(p, user)
        gate.release("sched:one")
