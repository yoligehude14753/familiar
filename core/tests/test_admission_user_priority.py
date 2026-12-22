"""用户优先 + 后台让路（默认口径，不用手配）：用户当面的那一轮独占模型，后台排队而不是并行。

修的是一个真实体验缺陷（现场证据：一回合里 2–3 件后台任务同时打模型）：
单卡端点聚合解码封顶 ~110 tok/s、按并发路数严格摊薄（1 路 62–78 / 2 路 49 / 4 路 27.8 tok/s），
9M 的 qwen 线从 80.2 掉到 21.2 tok/s，8L 里 118 s 能收的轮次被拉到 449 s、撞 420 s 的 turn 闸产出空回复。
原来默认的错误在「按后端宣称的并行度开闸」：Strata --parallel 8 → best_estimate 把 8 当能耐 → N=4 → best_own 2 →
最大并发 4 → 总数上限 8，`core.log` 里就是「在办 3 / 上限 8」。

默认口径（runs.toml）：
  admission.user_priority = 1                 用户当面的回合在跑时后台可用名额压到 0，回合结束立刻放；
  admission.max_background_concurrent = 1     其余时候后台同时在调模型最多 1 件（准入按它拦新活，模型门按同一份口径拦已放行的调用）；
  model.estimate_from_backend = 0             不再把后端宣称的并行路数当这台机器的能耐（认不出显卡按 own_default）。
三条都留了回到旧行为的开关（值写 0 / 1）。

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
    assert gate.status()["priority"] == {"user_waiting": True, "background_max": 1, "background_active": 0}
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
def test_only_one_background_task_uses_the_model_at_a_time(gate):
    e = open_call(gate, "g1")
    assert gate.background_load() == 1  # 一件后台真在打模型
    assert gate.request("loop", "g2", "目标一圈", rank="routine") is False
    assert gate.tickets["g2"].reason == "bg"  # 后台已经顶到上限：第二件等着（不是不做）
    assert gate.status()["priority"]["background_max"] == 1
    close_call(gate, e)
    assert gate.request("loop", "g2", "目标一圈", rank="routine") is True  # 前面那件做完就轮到它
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
    assert gate.background_limits() == (1 << 30, False)


def test_attach_installs_the_policy_on_the_model_gate(gate):
    assert gate.mgate.background_limits is not None  # 真机上 App 接线时由 Admission.attach 装上
    assert gate.mgate.background_limits() == (1, True)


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
    keys = [f"q{i}" for i in range(5)]
    turn.start()
    for k in keys:
        assert gate.request("loop", k, k, rank="routine") is False
    clock = gate.test_clock
    admitted, es = [], {}
    for rnd in range(3):
        turn.end()  # 这一轮说完了
        clock.t += 1
        if admitted:  # 上一件后台的模型调用做完了，把名额还回来
            close_call(gate, es[admitted[-1]])
        for k in keys:  # 主人们都被叫醒、各自再来问一次
            if gate.request("loop", k, k, rank="routine") is True and k not in admitted:
                admitted.append(k)
                es[k] = open_call(gate, k)  # 它开始调模型了
                assert gate.background_load() == 1  # 同时在调的还是只有一件
        turn.start()  # 下一轮用户又问
        for k in keys:
            if k not in admitted:
                assert gate.request("loop", k, k, rank="routine") is False
    assert admitted == ["q0", "q1", "q2"]  # 按先来后到推进，没有反复抢同一个
    assert [t.key for t in gate.waiting()] == ["q3", "q4"]  # 剩下的还在队里，没被清掉
    assert all(t.reason == "user" for t in gate.waiting())
    ln = gate.mgate.lane(gate.prov)
    for e in list(ln.inflight):  # 还在调的那一件做完了
        close_call(gate, e)
    assert ln.inflight == []
    assert gate.background_load() == 0


# ---------- 7. 端到端：2 件后台 + 1 个用户回合，用户回合期间模型调用并发 = 1 ----------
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
    assert st["user_waiting"] is True and st["in_flight"] == 0 and st["max"] == 1
    assert not any(t.done() for t in bg)

    user_call_out.set()  # 用户这一轮说完
    await user
    turn.end()
    gate.user_turn_done()
    assert await asyncio.wait_for(asyncio.gather(*bg), 5.0) == ["bg1", "bg2"]
    assert live["peak"] == 1  # 整个过程中模型调用并发从没超过 1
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
