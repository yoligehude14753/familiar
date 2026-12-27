"""显式物理资源（Provider.resource_id / max_inflight）在模型门上的硬闸与分组。

只用真实 ModelGate / Provider 和受控 asyncio.Event 协程（全部带界等待），不连任何真实模型服务。
覆盖：同组硬上限 1 / 2 的各档（含朋友）、别名抢占后取消清理延迟、排队取消不丢槽、
独立资源不受其它资源 429 / 用户影响、显式资源内的 _drop_eager / _user_quiet 作用域、
后台总上限与用户优先按组、share 与 total_max 不越界、同名 provider 切资源正常释放。
"""
from __future__ import annotations

import asyncio

import pytest

from pam.conf.config import ModelResource, Provider
from pam.model import model_gate as mg

VALS = {
    "poll_s": 0.02,
    "backoff_base_s": 0.05,
    "max_backoff_s": 0.4,
    "retry_after_cap_s": 1.0,
    "age_promote_s": 0,
    "total_max": 24,
    "max_redo": 3,
    "log_wait_s": 0,
    "preempt_on_user": [],
}


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    vals = dict(VALS)
    monkeypatch.setattr(mg, "pol", lambda k, d: vals.get(k, d))
    return vals


def prov(name, concurrency=4, *, resource_id=None, max_inflight=None, sign=None, rpm=0, tpm=0, user=False, base_url=None):
    return Provider(
        name=name,
        base_url=base_url or f"http://{name}.local/v1",
        concurrency=concurrency,
        resource=ModelResource(resource_id, max_inflight) if resource_id is not None else None,
        sign=sign,
        rpm=rpm,
        tpm=tpm,
        user=user,
    )


class Runner:
    """受控协程：开始时 set 一个 Event，结束时等另一个 Event；取消时也会留下记录。"""

    def __init__(self):
        self.log: list[str] = []
        self._started: dict[str, asyncio.Event] = {}
        self._release: dict[str, asyncio.Event] = {}

    def started(self, tag: str) -> asyncio.Event:
        return self._started.setdefault(tag, asyncio.Event())

    def release_event(self, tag: str) -> asyncio.Event:
        return self._release.setdefault(tag, asyncio.Event())

    def call(self, tag: str):
        async def go():
            self.log.append(f"start {tag}")
            self.started(tag).set()
            try:
                await self.release_event(tag).wait()
            except asyncio.CancelledError:
                self.log.append(f"cancel {tag}")
                raise
            self.log.append(f"end {tag}")
            return tag

        return go

    def let(self, tag: str) -> None:
        self.release_event(tag).set()

    def release_all(self) -> None:
        for ev in self._release.values():
            ev.set()


async def wait_started(r: Runner, tag: str, timeout: float = 1.0) -> None:
    await asyncio.wait_for(r.started(tag).wait(), timeout)


async def not_started(r: Runner, tag: str, timeout: float = 0.08) -> None:
    try:
        await asyncio.wait_for(r.started(tag).wait(), timeout)
    except asyncio.TimeoutError:
        return
    raise AssertionError(f"{tag} 不应启动（硬槽 / 分组限制）")


async def wait_until(pred, timeout: float = 1.0, msg: str = "条件未满足") -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not pred():
        if loop.time() >= end:
            raise AssertionError(msg)
        await asyncio.sleep(0.01)


async def cleanup(r: Runner, tasks) -> None:
    r.release_all()
    for t in tasks:
        if not t.done():
            t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def run_eager(g: mg.ModelGate, p: Provider, call, prio: int, name: str = "first_screen"):
    with mg.job(name):
        return await g.run(p, call, prio=prio)


TIER_CASES = [
    pytest.param(mg.USER, False, id="user"),
    pytest.param(mg.DELEGATED, False, id="delegated"),
    pytest.param(mg.SCHEDULED, False, id="scheduled"),
    pytest.param(mg.IDLE, False, id="background"),
    pytest.param(mg.DELEGATED, True, id="friend-delegated"),
    pytest.param(mg.IDLE, True, id="friend-background"),
]


@pytest.mark.parametrize("limit", [1, 2])
@pytest.mark.parametrize("prio,friend", TIER_CASES)
async def test_shared_resource_hard_cap_all_tiers(limit, prio, friend):
    g = mg.ModelGate()
    a = prov("alias-a", resource_id="engine-x", max_inflight=limit)
    b = prov("alias-b", resource_id="engine-x", max_inflight=limit)
    r, tasks = Runner(), []
    try:
        for i in range(limit):
            tag = f"hold{i}"
            t = asyncio.create_task(g.run(a, r.call(tag), prio=mg.IDLE, preemptible=lambda: False))
            tasks.append(t)
            await wait_started(r, tag)
        used = lambda: sum(len(g.lane(x).inflight) for x in (a, b))
        assert used() == limit

        async def contend():
            if friend:
                with mg.as_friend():
                    return await g.run(b, r.call("waiter"), prio=prio)
            return await g.run(b, r.call("waiter"), prio=prio)

        waiter = asyncio.create_task(contend())
        tasks.append(waiter)
        await not_started(r, "waiter")
        assert not waiter.done()
        assert used() == limit

        r.let("hold0")
        await wait_started(r, "waiter")
        assert used() <= limit
    finally:
        await cleanup(r, tasks)


@pytest.mark.parametrize("caps", [(1, 64), (64, 1)])
async def test_extreme_alias_caps_use_smaller_limit(caps):
    g = mg.ModelGate()
    a = prov("a", resource_id="engine-extreme", max_inflight=caps[0])
    b = prov("b", resource_id="engine-extreme", max_inflight=caps[1])
    g.lane(a), g.lane(b)
    r, tasks = Runner(), []
    try:
        hold = asyncio.create_task(g.run(b, r.call("hold"), prio=mg.IDLE, preemptible=lambda: False))
        tasks.append(hold)
        await wait_started(r, "hold")
        waiter = asyncio.create_task(g.run(a, r.call("wait"), prio=mg.USER))
        tasks.append(waiter)
        await not_started(r, "wait")
        assert not waiter.done()
        assert sum(len(g.lane(x).inflight) for x in (a, b)) == 1
        r.let("hold")
        await wait_started(r, "wait")
        assert sum(len(g.lane(x).inflight) for x in (a, b)) <= 1
    finally:
        await cleanup(r, tasks)


async def test_alias_preemption_waits_for_cleanup_release_then_user_wins():
    g = mg.ModelGate()
    a = prov("a", resource_id="engine-p", max_inflight=1)
    b = prov("b", resource_id="engine-p", max_inflight=1)
    r, tasks = Runner(), []
    bg_started, bg_cancelled = asyncio.Event(), asyncio.Event()
    cleanup_go, redo_started, redo_release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    attempts = {"n": 0}

    async def bg_call():
        attempts["n"] += 1
        if attempts["n"] == 1:
            bg_started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                bg_cancelled.set()
                await cleanup_go.wait()  # 取消后收尾延迟：还没真正 release
                raise
        redo_started.set()
        await redo_release.wait()
        return "bg"

    bg = user = None
    try:
        bg = asyncio.create_task(g.run(a, bg_call, prio=mg.IDLE))
        tasks.append(bg)
        await asyncio.wait_for(bg_started.wait(), 1.0)

        user = asyncio.create_task(g.run(b, r.call("user"), prio=mg.USER))
        tasks.append(user)
        await asyncio.wait_for(bg_cancelled.wait(), 1.0)

        assert len(g.lane(a).inflight) == 1 and g.lane(a).inflight[0].preempted
        assert g.lane(b).inflight == []
        await not_started(r, "user")
        assert not user.done()

        cleanup_go.set()
        await wait_started(r, "user")
        assert not redo_started.is_set()  # 被撤下的后台排回去，但用户先走
        r.let("user")
        assert await asyncio.wait_for(user, 1.0) == "user"
        await asyncio.wait_for(redo_started.wait(), 1.0)
        redo_release.set()
        assert await asyncio.wait_for(bg, 1.0) == "bg"
    finally:
        cleanup_go.set()
        redo_release.set()
        await cleanup(r, tasks)


async def test_cancelled_queued_waiter_does_not_lose_resource_slot():
    g = mg.ModelGate()
    a = prov("a", resource_id="engine-q", max_inflight=1)
    b = prov("b", resource_id="engine-q", max_inflight=1)
    r, tasks = Runner(), []
    try:
        hold = asyncio.create_task(g.run(a, r.call("hold"), prio=mg.IDLE, preemptible=lambda: False))
        tasks.append(hold)
        await wait_started(r, "hold")

        cancelled = asyncio.create_task(g.run(b, r.call("cancelled"), prio=mg.DELEGATED))
        tasks.append(cancelled)
        await not_started(r, "cancelled")
        assert not cancelled.done()

        nxt = asyncio.create_task(g.run(a, r.call("next"), prio=mg.IDLE))
        tasks.append(nxt)
        await wait_until(lambda: len(g.lane(b).waiting) == 1 and len(g.lane(a).waiting) == 1)

        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        assert g.lane(b).waiting == [] and g.lane(b).inflight == []
        assert len(g.lane(a).waiting) == 1

        r.let("hold")
        await wait_started(r, "next")
        assert sum(len(g.lane(x).inflight) for x in (a, b)) == 1
        r.let("next")
        assert await asyncio.wait_for(nxt, 1.0) == "next"
        assert sum(len(g.lane(x).inflight) for x in (a, b)) == 0

        e = await asyncio.wait_for(g.acquire(b, mg.DELEGATED), 1.0)
        g.release(b, e)
        assert g.lane(a).inflight == [] and g.lane(b).inflight == []
    finally:
        await cleanup(r, tasks)


async def test_release_wakes_sibling_lane_without_poll(fast):
    fast["poll_s"] = 10.0  # 不能靠 poll 兜底：同组释放必须立刻唤醒另一个别名
    g = mg.ModelGate()
    a = prov("a", resource_id="engine-w", max_inflight=1)
    b = prov("b", resource_id="engine-w", max_inflight=1)
    r, tasks = Runner(), []
    try:
        hold = asyncio.create_task(g.run(a, r.call("hold"), prio=mg.IDLE, preemptible=lambda: False))
        tasks.append(hold)
        await wait_started(r, "hold")
        waiter = asyncio.create_task(g.run(b, r.call("wait"), prio=mg.SCHEDULED))
        tasks.append(waiter)
        await wait_until(lambda: len(g.lane(b).waiting) == 1)
        await not_started(r, "wait", timeout=0.05)
        r.let("hold")
        await wait_started(r, "wait", timeout=0.5)
    finally:
        await cleanup(r, tasks)


async def test_429_is_per_provider_and_does_not_block_independent_resource(fast):
    fast["retry_after_cap_s"] = 5.0
    g = mg.ModelGate()
    a = prov("a", resource_id="res-a", max_inflight=1)
    b = prov("b", resource_id="res-b", max_inflight=1)
    g.backoff(a, 429, "5")
    assert g.cooling(a) > 0 and g.cooling(b) == 0
    r, tasks = Runner(), []
    try:
        a_bg = asyncio.create_task(g.run(a, r.call("a-bg"), prio=mg.IDLE))
        tasks.append(a_bg)
        await wait_until(lambda: len(g.lane(a).waiting) == 1)
        b_bg = asyncio.create_task(g.run(b, r.call("b-bg"), prio=mg.IDLE))
        tasks.append(b_bg)
        await wait_started(r, "b-bg")
        await not_started(r, "a-bg", timeout=0.08)
        assert not a_bg.done()
        r.let("b-bg")
        assert await asyncio.wait_for(b_bg, 1.0) == "b-bg"
    finally:
        await cleanup(r, tasks)


async def test_explicit_user_and_eager_are_scoped_to_resource(fast):
    fast["preempt_on_user"] = ["first_screen"]
    g = mg.ModelGate()
    g.background_limits = lambda: (4, True)
    a = prov("a", resource_id="res-a", max_inflight=2)
    b = prov("b", resource_id="res-b", max_inflight=2)
    r, tasks = Runner(), []
    try:
        user = asyncio.create_task(g.run(a, r.call("user-a"), prio=mg.USER, preemptible=lambda: False))
        tasks.append(user)
        await wait_started(r, "user-a")

        b_bg = asyncio.create_task(g.run(b, r.call("b-bg"), prio=mg.SCHEDULED))
        tasks.append(b_bg)
        await wait_started(r, "b-bg")  # 独立资源 B 不受 A 上用户影响

        a_bg = asyncio.create_task(g.run(a, r.call("a-bg"), prio=mg.SCHEDULED))
        tasks.append(a_bg)
        await not_started(r, "a-bg")  # 同组有用户在途：后台让路
        assert not a_bg.done()

        r.let("b-bg")
        assert await asyncio.wait_for(b_bg, 1.0) == "b-bg"

        b_feed = asyncio.create_task(run_eager(g, b, r.call("b-feed"), mg.IDLE))
        tasks.append(b_feed)
        await wait_started(r, "b-feed")  # _user_quiet 只看本资源：A 上用户在途不挡 B

        a_feed = asyncio.create_task(run_eager(g, a, r.call("a-feed"), mg.IDLE))
        tasks.append(a_feed)
        await not_started(r, "a-feed")  # 同资源 A：_user_quiet 等用户说完
        assert not a_feed.done()

        r.let("user-a")
        assert await asyncio.wait_for(user, 1.0) == "user-a"
    finally:
        await cleanup(r, tasks)


async def test_drop_eager_only_same_resource(fast):
    fast["preempt_on_user"] = ["feed"]
    g = mg.ModelGate()
    a = prov("a", resource_id="res-de-a", max_inflight=4)
    b = prov("b", resource_id="res-de-b", max_inflight=4)
    r, tasks = Runner(), []
    try:
        a_feed = asyncio.create_task(run_eager(g, a, r.call("a-feed"), mg.IDLE, "feed"))
        b_feed = asyncio.create_task(run_eager(g, b, r.call("b-feed"), mg.IDLE, "feed"))
        tasks.extend([a_feed, b_feed])
        await wait_started(r, "a-feed")
        await wait_started(r, "b-feed")

        user = asyncio.create_task(g.run(a, r.call("user-a"), prio=mg.USER))
        tasks.append(user)
        await wait_started(r, "user-a")
        await wait_until(lambda: "cancel a-feed" in r.log)
        assert "cancel b-feed" not in r.log
        assert not b_feed.done()

        r.let("b-feed")
        assert await asyncio.wait_for(b_feed, 1.0) == "b-feed"
        r.let("user-a")
        assert await asyncio.wait_for(user, 1.0) == "user-a"
    finally:
        await cleanup(r, tasks)


async def test_background_limit_sums_per_resource_group():
    g = mg.ModelGate()
    g.background_limits = lambda: (1, True)
    a1 = prov("a1", resource_id="res-bg-a", max_inflight=4)
    a2 = prov("a2", resource_id="res-bg-a", max_inflight=4)
    b = prov("b", resource_id="res-bg-b", max_inflight=4)
    r, tasks = Runner(), []
    try:
        bg1 = asyncio.create_task(g.run(a1, r.call("bg1"), prio=mg.SCHEDULED))
        tasks.append(bg1)
        await wait_started(r, "bg1")

        bg2 = asyncio.create_task(g.run(a2, r.call("bg2"), prio=mg.SCHEDULED))
        tasks.append(bg2)
        await not_started(r, "bg2")  # 同组别名加总已经 1 件后台
        assert not bg2.done()

        bg_b = asyncio.create_task(g.run(b, r.call("bg-b"), prio=mg.SCHEDULED))
        tasks.append(bg_b)
        await wait_started(r, "bg-b")  # 独立资源各自算

        r.let("bg1")
        await wait_started(r, "bg2")
        r.let("bg2")
        r.let("bg-b")
        assert await asyncio.wait_for(asyncio.gather(bg2, bg_b), 1.0) == ["bg2", "bg-b"]
    finally:
        await cleanup(r, tasks)


async def test_background_user_hold_is_scoped_to_same_resource():
    g = mg.ModelGate()
    g.background_limits = lambda: (4, True)
    a1 = prov("a1", resource_id="res-hu-a", max_inflight=2)
    a2 = prov("a2", resource_id="res-hu-a", max_inflight=2)
    b = prov("b", resource_id="res-hu-b", max_inflight=2)
    r, tasks = Runner(), []
    try:
        user = asyncio.create_task(g.run(a1, r.call("user"), prio=mg.USER, preemptible=lambda: False))
        tasks.append(user)
        await wait_started(r, "user")

        a_bg = asyncio.create_task(g.run(a2, r.call("a-bg"), prio=mg.SCHEDULED))
        tasks.append(a_bg)
        await not_started(r, "a-bg")  # 同组别的别名也有用户在途：后台让路
        assert not a_bg.done()

        b_bg = asyncio.create_task(g.run(b, r.call("b-bg"), prio=mg.SCHEDULED))
        tasks.append(b_bg)
        await wait_started(r, "b-bg")  # 独立资源 B 只看自己组里有没有用户在等
    finally:
        await cleanup(r, tasks)


async def test_explicit_share_cap_still_holds(fast):
    g = mg.ModelGate()
    share = prov("share:x#1", concurrency=1, resource_id="res-share", max_inflight=2,
                 sign=lambda method, url, body: {})
    r, tasks = Runner(), []
    try:
        first = asyncio.create_task(g.run(share, r.call("first"), prio=mg.USER, preemptible=lambda: False))
        tasks.append(first)
        await wait_started(r, "first")

        second = asyncio.create_task(g.run(share, r.call("second"), prio=mg.USER))
        tasks.append(second)
        await not_started(r, "second")  # 朋友的分享名额 1：硬上限 2 也不多占
        assert not second.done()
        assert g.busy(g.lane(share)) == 1

        r.let("first")
        await wait_started(r, "second")
        assert g.busy(g.lane(share)) <= 1
        r.let("second")
        assert await asyncio.wait_for(second, 1.0) == "second"
    finally:
        await cleanup(r, tasks)


async def test_explicit_total_max_still_holds(fast):
    fast["total_max"] = 2
    g = mg.ModelGate()
    a = prov("a", resource_id="res-tm-a", max_inflight=2)
    b = prov("b", resource_id="res-tm-b", max_inflight=2)
    r, tasks = Runner(), []
    try:
        a1 = asyncio.create_task(g.run(a, r.call("a1"), prio=mg.DELEGATED, preemptible=lambda: False))
        b1 = asyncio.create_task(g.run(b, r.call("b1"), prio=mg.DELEGATED, preemptible=lambda: False))
        tasks.extend([a1, b1])
        await wait_started(r, "a1")
        await wait_started(r, "b1")
        assert g.total() == 2

        user = asyncio.create_task(g.run(a, r.call("u"), prio=mg.USER))
        bg = asyncio.create_task(g.run(a, r.call("bg"), prio=mg.SCHEDULED))
        tasks.extend([user, bg])
        await not_started(r, "u")
        assert not r.started("bg").is_set() and not user.done() and not bg.done()

        r.let("a1")
        await wait_started(r, "u")  # 总闸满着时放出：同组队头用户先走
        assert g.total() <= 2
        r.let("u")
        assert await asyncio.wait_for(user, 1.0) == "u"
        await wait_started(r, "bg")
        assert g.total() <= 2
        r.let("b1")
        r.let("bg")
        assert await asyncio.wait_for(asyncio.gather(bg, b1), 1.0) == ["bg", "b1"]
    finally:
        await cleanup(r, tasks)


async def test_same_name_provider_switching_resource_uses_distinct_lane_and_release():
    g = mg.ModelGate()
    pa = prov("same", concurrency=1, resource_id="res-a", max_inflight=1)
    pb = prov("same", concurrency=1, resource_id="res-b", max_inflight=1)
    la, lb = g.lane(pa), g.lane(pb)
    assert la is not lb
    assert la.key == lb.key == "same"
    keys = {id(v): k for k, v in g.lanes.items()}
    assert keys[id(la)] != keys[id(lb)]

    ea = await asyncio.wait_for(g.acquire(pa, mg.DELEGATED), 1.0)
    eb = await asyncio.wait_for(g.acquire(pb, mg.DELEGATED), 1.0)
    assert la.inflight == [ea] and lb.inflight == [eb]

    g.release(pb, ea)  # release 用 e.lane：传新组同名 provider 也放下旧组那条
    assert la.inflight == [] and lb.inflight == [eb]
    g.release(pa, eb)
    assert la.inflight == [] and lb.inflight == []


async def test_resource_key_is_distinct_from_delimited_alias_name():
    g = mg.ModelGate()
    x = prov("edge#a", resource_id="b", max_inflight=1)
    y = prov("edge", resource_id="a#b", max_inflight=1)
    legacy = Provider("edge#a#b", "http://legacy.local/v1")
    assert len({g.lane(x), g.lane(y), g.lane(legacy)}) == 3


@pytest.mark.parametrize("fail_at", ["start", "factory", "rate"])
async def test_failure_during_dispatch_releases_physical_slot(fail_at, monkeypatch):
    g = mg.ModelGate()
    p = prov("a", resource_id="gpu", max_inflight=1, rpm=1)
    lane = g.lane(p)

    def fail():
        raise RuntimeError("dispatch failed")

    async def rate_failure(_cost):
        fail()

    if fail_at == "rate":
        monkeypatch.setattr(lane, "rpm_limiter", object())
        monkeypatch.setattr(lane, "rate_take", rate_failure)
    with mg.start_hook(fail if fail_at == "start" else None):
        with pytest.raises(RuntimeError, match="dispatch failed"):
            await g.run(p, fail, prio=mg.SCHEDULED)
    assert not lane.inflight
    entry = await asyncio.wait_for(g.acquire(p, mg.USER), 1.0)
    g.release(p, entry)


async def test_long_queue_keeps_only_the_current_waker(monkeypatch):
    g = mg.ModelGate()
    p = prov("a", resource_id="gpu", max_inflight=1)
    holder = await g.acquire(p, mg.USER)
    lane = g.lane(p)
    polled = asyncio.Event()
    real_wait = asyncio.wait
    calls = 0

    async def counted(fs, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 4:
            polled.set()
        return await real_wait(fs, **kwargs)

    monkeypatch.setattr(asyncio, "wait", counted)
    waiting = asyncio.create_task(g.acquire(p, mg.SCHEDULED))
    try:
        await asyncio.wait_for(polled.wait(), 1)
        assert len(lane.wakers) == 1
    finally:
        waiting.cancel()
        await asyncio.gather(waiting, return_exceptions=True)
        g.release(p, holder)
    assert not lane.wakers and not lane.waiting


class FakeClock:
    """假时钟：模型门的排队 / 自适应时刻都从它读，测试里手动拨。"""

    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.mark.parametrize("bound", [False, True])
async def test_scheduled_old_ticket_can_start_with_user_inflight_on_two_own_seats(bound):
    g = mg.ModelGate()
    g.clock = FakeClock()
    g.background_limits = lambda: (1, True)
    seen: list[str] = []

    def due(key: str, queued_s: float) -> bool:
        seen.append(key)
        return key == "due-1"

    g.scheduled_waiting = due
    p = prov("own", concurrency=2, resource_id="res-sched" if bound else None, max_inflight=2 if bound else None)
    r, tasks = Runner(), []
    try:
        user = asyncio.create_task(g.run(p, r.call("user"), prio=mg.USER, preemptible=lambda: False))
        tasks.append(user)
        await wait_started(r, "user")
        lane = g.lane(p)
        assert g.spare_for_schedule(lane) is True

        async def old_ticket():
            with mg.task_scope("due-1"):
                return await g.run(p, r.call("sched"), prio=mg.SCHEDULED)

        sched = asyncio.create_task(old_ticket())
        tasks.append(sched)
        await wait_started(r, "sched")
        assert {e.prio for e in lane.inflight if not e.preempted} == {mg.USER, mg.SCHEDULED}
        assert "cancel user" not in r.log
        with mg.task_scope("due-1"):
            assert g.background_room(lane) is False  # 公开入口不传档位：保守拒绝
        assert seen and seen[0] == "due-1"
        r.let("user")
        r.let("sched")
        assert await asyncio.wait_for(asyncio.gather(user, sched), 1.0) == ["user", "sched"]
    finally:
        await cleanup(r, tasks)


@pytest.mark.parametrize("case", ["no_callback", "not_due", "no_task", "goal", "invalid_policy"])
async def test_scheduled_exception_requires_due_scheduled_task_in_scope(case):
    g = mg.ModelGate()
    g.clock = FakeClock()
    g.background_limits = lambda: (4, True)
    def due(key, queued_s):
        if case == "invalid_policy":
            raise ValueError("bad wait threshold")
        return case != "not_due"

    g.scheduled_waiting = None if case == "no_callback" else due
    p = prov("own", concurrency=2)
    r, tasks = Runner(), []
    try:
        user = asyncio.create_task(g.run(p, r.call("user"), prio=mg.USER, preemptible=lambda: False))
        tasks.append(user)
        await wait_started(r, "user")
        lane = g.lane(p)

        async def ticket():
            if case == "no_task":
                return await g.run(p, r.call("blocked"), prio=mg.SCHEDULED)
            with mg.task_scope("due-1"):
                return await g.run(p, r.call("blocked"), prio=mg.GOAL if case == "goal" else mg.SCHEDULED)

        blocked = asyncio.create_task(ticket())
        tasks.append(blocked)
        await wait_until(lambda: len(lane.waiting) == 1)
        await not_started(r, "blocked", timeout=0.12)
        assert not blocked.done()
        assert g.spare_for_schedule(lane) is True  # 容量本身有空位，挡它的是到点条件 / 档位
        r.let("user")
        assert await asyncio.wait_for(user, 1.0) == "user"
    finally:
        await cleanup(r, tasks)


async def test_scheduled_exception_blocked_by_unreleased_preempted_background():
    g = mg.ModelGate()
    g.clock = FakeClock()
    g.background_limits = lambda: (4, True)
    g.scheduled_waiting = lambda key, queued_s: True
    p = prov("own", concurrency=2)
    r, tasks = Runner(), []
    cleanup_go = asyncio.Event()
    bg_started, bg_cancelled = asyncio.Event(), asyncio.Event()
    attempts = {"n": 0}

    async def old_bg():
        attempts["n"] += 1
        if attempts["n"] == 1:
            bg_started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                bg_cancelled.set()
                await cleanup_go.wait()  # 取消后清理延迟：还没真正释放
                raise
        await asyncio.Event().wait()

    try:
        hold = asyncio.create_task(g.run(p, r.call("hold"), prio=mg.SCHEDULED, preemptible=lambda: False))
        tasks.append(hold)
        await wait_started(r, "hold")
        bg = asyncio.create_task(g.run(p, old_bg, prio=mg.IDLE))
        tasks.append(bg)
        await asyncio.wait_for(bg_started.wait(), 1.0)

        user = asyncio.create_task(g.run(p, r.call("user"), prio=mg.USER, preemptible=lambda: False))
        tasks.append(user)
        await asyncio.wait_for(bg_cancelled.wait(), 1.0)

        # W2 零瞬时超额契约：被撤下但还没真正 release 的后台仍占名额，当面也不能在释放前进门。
        lane = g.lane(p)
        assert len(lane.inflight) == 2 and sum(1 for e in lane.inflight if e.preempted) == 1
        assert g.spare_for_schedule(lane) is False
        await not_started(r, "user", timeout=0.12)

        async def old_ticket():
            with mg.task_scope("due-1"):
                return await g.run(p, r.call("sched"), prio=mg.SCHEDULED)

        sched = asyncio.create_task(old_ticket())
        tasks.append(sched)
        await wait_until(lambda: len(lane.waiting) == 2)
        await not_started(r, "sched", timeout=0.12)
        assert not sched.done()

        g.user_active = lambda: True
        r.let("hold")
        assert await asyncio.wait_for(hold, 1.0) == "hold"
        await wait_started(r, "user")
        assert len(lane.inflight) == 2 and any(e.preempted for e in lane.inflight)
        assert g.spare_for_schedule(lane) is False
        await not_started(r, "sched", timeout=0.12)

        cleanup_go.set()
        await wait_until(lambda: not lane.inflight or all(not e.preempted for e in lane.inflight))
        await wait_started(r, "sched")
        r.let("sched")
        assert await asyncio.wait_for(sched, 1.0) == "sched"
        r.let("user")
        assert await asyncio.wait_for(user, 1.0) == "user"
    finally:
        cleanup_go.set()
        await cleanup(r, tasks)


async def test_scheduled_exception_respects_global_queued_foreground_across_unbound_groups():
    g = mg.ModelGate()
    g.clock = FakeClock()
    g.background_limits = lambda: (4, True)
    g.scheduled_waiting = lambda key, queued_s: True
    a = prov("a", concurrency=1)
    b = prov("b", concurrency=2)
    r, tasks = Runner(), []
    try:
        user_a = asyncio.create_task(g.run(a, r.call("user-a"), prio=mg.USER, preemptible=lambda: False))
        tasks.append(user_a)
        await wait_started(r, "user-a")
        deleg_a = asyncio.create_task(g.run(a, r.call("deleg-a"), prio=mg.DELEGATED))
        tasks.append(deleg_a)
        await wait_until(lambda: len(g.lane(a).waiting) == 1)
        await not_started(r, "deleg-a", timeout=0.1)
        assert g.spare_for_schedule(g.lane(b)) is False  # 未绑定组：全局还有 USER / DELEGATED 在排队

        async def old_ticket():
            with mg.task_scope("due-1"):
                return await g.run(b, r.call("sched-b"), prio=mg.SCHEDULED)

        sched_b = asyncio.create_task(old_ticket())
        tasks.append(sched_b)
        await wait_until(lambda: len(g.lane(b).waiting) == 1)
        await not_started(r, "sched-b", timeout=0.12)
        assert not sched_b.done()
    finally:
        await cleanup(r, tasks)


@pytest.mark.parametrize("case", ["single", "hard1", "reduced", "total_max1", "share", "paid"])
async def test_scheduled_exception_forbidden_configs(case, fast):
    g = mg.ModelGate()
    g.clock = FakeClock()
    g.background_limits = lambda: (4, True)
    g.scheduled_waiting = lambda key, queued_s: True
    if case == "single":
        p = prov("own", concurrency=1)
    elif case == "hard1":
        p = prov("own", concurrency=2, resource_id="res-h1", max_inflight=1)
    elif case == "reduced":
        p = prov("own", concurrency=2)
    elif case == "total_max1":
        p = prov("own", concurrency=2)
        fast["total_max"] = 1
    elif case == "share":
        p = prov("share", concurrency=2, sign=lambda *a: {})
    else:
        p = prov("paid", concurrency=2, user=True, base_url="https://api.example.com/v1")
    lane = g.lane(p)
    if case == "reduced":
        g.step_down(p, "error")
        assert g.cap(lane) == 1
    assert g.spare_for_schedule(lane) is False
    if case == "hard1":
        return
    g.user_active = lambda: True
    r, tasks = Runner(), []
    try:
        async def old_ticket():
            with mg.task_scope("due-1"):
                return await g.run(p, r.call("blocked"), prio=mg.SCHEDULED)

        blocked = asyncio.create_task(old_ticket())
        tasks.append(blocked)
        await wait_until(lambda: len(lane.waiting) == 1)
        await not_started(r, "blocked", timeout=0.12)
        assert not blocked.done()
    finally:
        await cleanup(r, tasks)


async def test_only_one_scheduled_ticket_advances_while_user_inflight():
    g = mg.ModelGate()
    g.clock = FakeClock()
    g.background_limits = lambda: (1, True)
    g.scheduled_waiting = lambda key, queued_s: True
    p = prov("own", concurrency=2)
    r, tasks = Runner(), []
    try:
        user = asyncio.create_task(g.run(p, r.call("user"), prio=mg.USER, preemptible=lambda: False))
        tasks.append(user)
        await wait_started(r, "user")
        lane = g.lane(p)

        async def old_ticket(key: str, tag: str):
            with mg.task_scope(key):
                return await g.run(p, r.call(tag), prio=mg.SCHEDULED)

        first = asyncio.create_task(old_ticket("due-1", "first"))
        tasks.append(first)
        await wait_started(r, "first")
        second = asyncio.create_task(old_ticket("due-2", "second"))
        tasks.append(second)
        await wait_until(lambda: len(lane.waiting) == 1)
        await not_started(r, "second", timeout=0.12)
        assert g.spare_for_schedule(lane) is False
        assert not second.done()
        r.let("user")
        r.let("first")
        assert await asyncio.wait_for(first, 1.0) == "first"
    finally:
        await cleanup(r, tasks)


async def test_scheduled_exception_waiter_cancel_cleans_up_and_next_can_advance():
    g = mg.ModelGate()
    g.clock = FakeClock()
    g.background_limits = lambda: (1, True)
    due = {"ok": False}
    g.scheduled_waiting = lambda key, queued_s: due["ok"] and key == "due-1"
    p = prov("own", concurrency=2)
    r, tasks = Runner(), []
    try:
        user = asyncio.create_task(g.run(p, r.call("user"), prio=mg.USER, preemptible=lambda: False))
        tasks.append(user)
        await wait_started(r, "user")
        lane = g.lane(p)

        async def old_ticket(tag: str):
            with mg.task_scope("due-1"):
                return await g.run(p, r.call(tag), prio=mg.SCHEDULED)

        first = asyncio.create_task(old_ticket("first"))
        tasks.append(first)
        await wait_until(lambda: len(lane.waiting) == 1 and "due-1" in lane.waiting_owner.values())
        await not_started(r, "first", timeout=0.1)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        assert lane.waiting == [] and lane.waiting_owner == {} and lane.friend_waiting == set()

        due["ok"] = True
        second = asyncio.create_task(old_ticket("second"))
        tasks.append(second)
        await wait_started(r, "second")
        assert [e.prio for e in lane.inflight].count(mg.SCHEDULED) == 1
        r.let("user")
        r.let("second")
        assert await asyncio.wait_for(asyncio.gather(user, second), 1.0) == ["user", "second"]
        assert lane.waiting == [] and lane.waiting_owner == {}
    finally:
        await cleanup(r, tasks)


async def test_scheduled_cannot_use_last_slot_before_user_request_arrives(fast):
    fast["total_max"] = 2
    g = mg.ModelGate()
    g.user_active = lambda: True
    p = prov("own", concurrency=2)
    for other in (p, prov("second", concurrency=2)):
        delegated = await g.acquire(other, mg.DELEGATED)
        try:
            assert not g.spare_for_schedule(g.lane(p))
        finally:
            g.release(other, delegated)
