"""模型门（pam.model_gate）：按后端记名额、四档排队、用户当面说话插队并撤掉最低档、整个后端一起退避。
只用假后端（协程里等事件），不连任何真实模型服务。"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from pam.model import model_gate as mg


def prov(name="p", concurrency=1, **kw):
    return SimpleNamespace(name=name, concurrency=concurrency, sign=kw.get("sign"), user=kw.get("user", False), base_url=kw.get("base_url", ""))


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    vals = {"poll_s": 0.05, "backoff_base_s": 0.05, "max_backoff_s": 0.4, "retry_after_cap_s": 1.0}
    monkeypatch.setattr(mg, "pol", lambda k, d: vals.get(k, d))


class Fake:
    """假后端：每次调用记一笔，等 release 事件才返回。"""

    def __init__(self):
        self.log: list[str] = []
        self.gates: dict[str, asyncio.Event] = {}

    def call(self, tag: str):
        async def go():
            self.log.append(f"start {tag}")
            ev = self.gates.setdefault(tag, asyncio.Event())
            try:
                await ev.wait()
            except asyncio.CancelledError:
                self.log.append(f"cancel {tag}")
                raise
            self.gates.pop(tag, None)
            self.log.append(f"end {tag}")
            return tag
        return go

    def release(self, tag: str):
        self.gates.setdefault(tag, asyncio.Event()).set()


async def settle(n=5):
    for _ in range(n):
        await asyncio.sleep(0.01)


async def test_waiting_turn_only_promotes_its_own_queued_compaction():
    gate, provider = mg.ModelGate(), prov(concurrency=4)
    gate.background_limits = lambda: (1, True)
    gate.user_active = lambda: True
    waiting = set()

    async def compact(sid):
        async def upstream():
            return mg.ENTRY.get().prio

        with mg.compaction_scope(waited=lambda: sid in waiting):
            return await gate.run(provider, upstream)

    other = asyncio.create_task(compact("other"))
    same = asyncio.create_task(compact("same"))
    try:
        await settle()
        assert [w[0] for w in gate.lane(provider).waiting] == [mg.IDLE, mg.IDLE]
        waiting.add("same")
        gate.wake_all()
        assert await asyncio.wait_for(same, 1) == mg.DELEGATED
        assert not other.done()
        gate.user_active = lambda: False
        gate.wake_all()
        assert await asyncio.wait_for(other, 1) == mg.IDLE
    finally:
        for task in (same, other):
            task.cancel()
        await asyncio.gather(same, other, return_exceptions=True)


async def test_queue_by_tier_then_fifo_within_tier():
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    first = asyncio.create_task(g.run(p, f.call("first"), prio=mg.USER))  # 在途的是当面：交办不撤它（在途是系统发起的活时交办会让它让路，见 test_gate_delegated_priority）
    await settle()
    bg1 = asyncio.create_task(g.run(p, f.call("bg1"), prio=mg.IDLE))
    await settle()
    bg2 = asyncio.create_task(g.run(p, f.call("bg2"), prio=mg.IDLE))
    await settle()
    dl = asyncio.create_task(g.run(p, f.call("dl"), prio=mg.DELEGATED))
    await settle()
    st = g.status()
    assert st["queued"] == {"user": 0, "delegated": 1, "scheduled": 0, "event": 0, "goal": 0, "background": 2}
    assert st["backends"][0]["in_flight"]["user"] == 1 and st["backends"][0]["capacity"] == 1
    for tag in ("first", "dl", "bg1", "bg2"):
        f.release(tag)
        await settle()
    await asyncio.gather(first, bg1, bg2, dl)
    assert [x for x in f.log if x.startswith("start")] == ["start first", "start dl", "start bg1", "start bg2"]


async def test_user_jumps_queue_and_preempts_lowest_which_is_redone():
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=2)
    low = asyncio.create_task(g.run(p, f.call("low"), prio=mg.IDLE))
    mid = asyncio.create_task(g.run(p, f.call("mid"), prio=mg.SCHEDULED))
    await settle()
    waiting = asyncio.create_task(g.run(p, f.call("waiting"), prio=mg.SCHEDULED))  # 排着的不能是交办档（交办会先撤 low，见 test_gate_delegated_priority）
    await settle()
    user = asyncio.create_task(g.run(p, f.call("user"), prio=mg.USER))
    await settle()
    assert "cancel low" in f.log and "cancel mid" not in f.log  # 撤的是最低档的那个
    assert "start user" in f.log and "start waiting" not in f.log  # 用户不排队；被撤的名额给了用户
    assert g.status()["preempted"] == 1
    f.release("user")
    await settle()
    assert await user == "user"
    assert f.log.count("start waiting") == 1  # 让出来的名额先给队里档高的
    f.release("waiting")
    await settle()
    assert f.log.count("start low") == 2  # 被撤的回到队里、轮到了从头重做
    f.release("low")
    f.release("mid")
    assert await low == "low" and await mid == "mid" and await waiting == "waiting"
    assert g.status()["backends"][0]["preempted"] == 1


async def test_preempted_call_tells_its_on_preempt_hook():
    """被撤下排回去时叫一下这一段的 ON_PREEMPT（朋友的请求：分享方告诉朋友「分享方正忙，稍后继续」）；没被撤的不叫。"""
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    told: list[str] = []

    async def friend():
        with mg.preempt_hook(lambda: told.append("busy")):
            return await g.run(p, f.call("friend"), prio=mg.IDLE)

    low = asyncio.create_task(friend())
    await settle()
    user = asyncio.create_task(g.run(p, f.call("user"), prio=mg.USER))
    await settle()
    assert told == ["busy"] and "cancel friend" in f.log
    f.release("user")
    assert await user == "user"
    await settle()
    f.release("friend")
    assert await low == "friend" and told == ["busy"]


async def test_user_preempts_from_delegated_floor_without_inversion():
    """W2-T3：USER 与 DELEGATED 共用交办档下限（scheduled 起），不会出现交办能撤到点、当面却只能撤闲时的倒挂。"""
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    sched = asyncio.create_task(g.run(p, f.call("sched"), prio=mg.SCHEDULED))
    await settle()
    user = asyncio.create_task(g.run(p, f.call("user"), prio=mg.USER))
    await settle()
    assert "cancel sched" in f.log and "start user" in f.log and g.preempted == 1
    f.release("user")
    await settle()
    assert f.log.count("start sched") == 2
    f.release("sched")
    assert await user == "user" and await sched == "sched"


async def test_user_admitted_over_capacity_when_nothing_preemptible():
    """W2-T3：取消超额放行——不可抢占的请求占满物理名额时，当面也排队等真实释放。"""
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    streaming = asyncio.create_task(g.run(p, f.call("streaming"), prio=mg.IDLE, preemptible=lambda: False))
    await settle()
    user = asyncio.create_task(g.run(p, f.call("user"), prio=mg.USER))
    await settle()
    assert "start user" not in f.log and "cancel streaming" not in f.log  # 不可抢占：不撤，也不超额放行
    assert g.status()["queued"] == {"user": 1, "delegated": 0, "scheduled": 0, "event": 0, "goal": 0, "background": 0}
    f.release("streaming")
    await settle()
    assert "start user" in f.log and g.busy(g.lane(p)) == 1
    f.release("user")
    assert await user == "user" and await streaming == "streaming"


async def test_preempted_entry_holds_slot_until_actual_release():
    """被撤下、还没真正退出的请求仍占名额 / 总闸：撤下到 release 之间绝不短暂超额放行。"""
    g = mg.ModelGate()
    p = prov("p", concurrency=1)
    release_cancel = asyncio.Event()
    log: list[str] = []
    calls = 0

    async def low_call():
        nonlocal calls
        calls += 1
        tag = f"low{calls}"
        log.append("start " + tag)
        if calls == 1:
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                log.append("cancel low1 waiting release")
                await release_cancel.wait()
                raise
        return tag

    async def user_call():
        log.append("start user")
        return "user"

    low = asyncio.create_task(g.run(p, low_call, prio=mg.IDLE))
    await settle()
    user = asyncio.create_task(g.run(p, user_call, prio=mg.USER))
    for _ in range(100):
        if g.lane(p).inflight and g.lane(p).inflight[0].preempted:
            break
        await asyncio.sleep(0.01)
    await settle()
    lane = g.lane(p)
    assert len(lane.inflight) == 1 and lane.inflight[0].preempted
    assert g.busy(lane) == 0  # 活跃统计仍不把被撤下的算进去
    assert g.total() == 1 and g.total_ok() is False  # 真实未释放的在途仍占总闸
    assert not user.done() and "start user" not in log  # 名额未真正释放，不能放下一路
    release_cancel.set()
    await asyncio.gather(low, user)
    assert log.count("start low1") == 1 and "start low2" in log and "start user" in log
    assert lane.inflight == []


async def test_cancel_from_outside_is_not_treated_as_preemption():
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1)
    t = asyncio.create_task(g.run(p, f.call("x"), prio=mg.IDLE))
    await settle()
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert f.log.count("start x") == 1 and g.status()["preempted"] == 0
    assert g.lane(p).inflight == []


async def test_503_backs_off_whole_backend_for_background_but_not_user():
    g, p = mg.ModelGate(), prov(concurrency=4)
    d = g.backoff(p, 503, "0.3")  # 推理服务给了 Retry-After：照它等
    assert d == pytest.approx(0.3)
    started: dict[str, float] = {}

    def call(tag):
        async def go():
            started[tag] = time.monotonic()
            return tag
        return go

    t0 = time.monotonic()
    await asyncio.gather(g.run(p, call("bg"), prio=mg.IDLE), g.run(p, call("sched"), prio=mg.SCHEDULED),
                         g.run(p, call("user"), prio=mg.USER))
    assert started["user"] - t0 < 0.1  # 用户当面说话不在门口等
    assert started["bg"] - t0 >= 0.28 and started["sched"] - t0 >= 0.28  # 其余一起等到退避结束
    assert g.status()["backends"][0]["errors"] == 1
    g.ok(p)
    assert g.lane(p).errors == 0


async def test_consecutive_errors_grow_backoff_on_the_backend():
    g, p = mg.ModelGate(), prov()
    ds = [g.backoff(p, 503) for _ in range(5)]
    # base 0.05、上限 0.4：第 n 次在 [ceiling/2, ceiling]，ceiling = min(0.4, 0.05·2^n)
    for n, d in enumerate(ds):
        c = min(0.4, 0.05 * 2 ** n)
        assert c / 2 <= d <= c
    assert g.cooling(p) > 0
    other = prov(name="q")
    assert g.cooling(other) == 0  # 退避只记在出错的后端上


def test_retry_policy_translation():
    rp = mg.RetryPolicy(jitter=lambda: 0.0)
    assert rp.delay_for(429, None, 0) == 0.5 and rp.delay_for(429, None, 1) == 1.0 and rp.delay_for(503, None, 2) == 2.0
    assert mg.RetryPolicy(jitter=lambda: 1.0).delay_for(500, None, 2) == 4.0
    assert rp.delay_for(None, None, 0) == 0.5  # 连不上 / 断流也算一时的
    assert rp.delay_for(429, None, 3) is None  # 超过 max_retries
    assert rp.delay_for(400, None, 0) is None and rp.delay_for(401, None, 0) is None  # 不是一时的
    assert rp.delay_for(429, "7", 0) == 7.0 and rp.delay_for(429, "600", 0) == 30.0  # Retry-After 有上限
    assert rp.delay_for(429, "Wed, 21 Oct 2015 07:28:00 GMT", 0) == 0.5  # 日期格式不认
    assert rp.delay_for(429, "7", 0, waited_in_task=295.0) is None  # 超过本任务的等待预算
    assert mg.RetryPolicy(jitter=lambda: 0.0, max_retries=99).delay_for(503, None, 10) == 4.0  # 封顶 8s 的一半起


def test_tier_names():
    assert [mg.tier_of(n) for n in mg.TIERS] == [mg.USER, mg.DELEGATED, mg.SCHEDULED, mg.EVENT, mg.GOAL, mg.IDLE]
    assert mg.tier_of("background") == mg.tier_of("idle") == mg.IDLE == mg.IDLE  # 旧档名照旧能用
    assert mg.tier_of(None) == mg.DELEGATED and mg.tier_of("root") == mg.DELEGATED and mg.tier_of(0) == mg.DELEGATED


def test_turn_priority_by_origin():
    assert mg.turn_priority("chat") == mg.USER
    assert mg.turn_priority("chat", buffered=True) == mg.DELEGATED  # 缓冲回合（替用户转达结果）：不算当面，交回 = 交办
    assert mg.turn_priority("proactive", buffered=True) == mg.IDLE
    assert mg.turn_priority("chat", background=True) == mg.GOAL  # 他开的目标 loop 一圈
    assert mg.turn_priority("schedule") == mg.SCHEDULED
    assert mg.turn_priority("proactive") == mg.IDLE
    assert mg.turn_priority("handoff") == mg.DELEGATED
    with mg.level(mg.USER):
        assert mg.turn_priority("subagent") == mg.DELEGATED  # 子 agent 不再算「用户当面」
    with mg.level(mg.IDLE):
        assert mg.turn_priority("subagent") == mg.IDLE
        with mg.at_least(mg.DELEGATED):
            assert mg.guess("chat") == mg.IDLE  # 后台派的还是后台
    assert mg.guess("chat") == mg.DELEGATED and mg.guess("feed_writer") == mg.IDLE


def test_capacity_from_provider_or_kind_default(monkeypatch):
    vals = {"own_default": 3, "paid_default": 9, "share_default": 1}
    monkeypatch.setattr(mg, "pol", lambda k, d: vals.get(k, d))
    assert mg.capacity_of(prov(concurrency=5)) == 5  # 后端自己写的（朋友分享的按朋友给的上限）
    assert mg.capacity_of(prov(concurrency=None)) == 3
    assert mg.capacity_of(prov(concurrency=None, sign=object())) == 1
    assert mg.capacity_of(prov(concurrency=None, user=True, base_url="https://api.example.com/v1")) == 9
    assert mg.capacity_of(prov(concurrency=None, user=True, base_url="http://192.168.1.5:8000/v1")) == 3  # 局域网的算自己的机器


async def test_user_on_friend_share_preempts_event_and_below_even_with_room():
    """用户 11-13「后台不能挤掉当面那句」：朋友的分享上，当面说话来了就撤在途的事件档及以下（不看本机名额满没满——
    朋友那边的中继按分享方所有朋友合计排队）；到点的、交办的不撤。别的后端照旧只在名额满时撤闲时档。"""
    g, f = mg.ModelGate(), Fake()
    share = prov("share", concurrency=4, sign=object())
    ev = asyncio.create_task(g.run(share, f.call("event"), prio=mg.EVENT))
    goal = asyncio.create_task(g.run(share, f.call("goal"), prio=mg.GOAL))
    sch = asyncio.create_task(g.run(share, f.call("sched"), prio=mg.SCHEDULED))
    await settle()
    user = asyncio.create_task(g.run(share, f.call("user"), prio=mg.USER))
    await settle()
    assert "cancel event" in f.log and "cancel goal" in f.log and "cancel sched" not in f.log
    assert "start user" in f.log
    f.release("user")
    assert await user == "user"
    await settle()
    for tag in ("event", "goal", "sched"):
        f.release(tag)
    assert await ev == "event" and await goal == "goal" and await sch == "sched"  # 撤下的排回去重做
    own = prov("own", concurrency=4)
    ev2 = asyncio.create_task(g.run(own, f.call("event2"), prio=mg.EVENT))
    await settle()
    user2 = asyncio.create_task(g.run(own, f.call("user2"), prio=mg.USER))
    await settle()
    assert "cancel event2" not in f.log
    f.release("user2")
    f.release("event2")
    assert await user2 == "user2" and await ev2 == "event2"
