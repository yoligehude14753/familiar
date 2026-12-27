# 共享算力并发（调查 2026-11-16：「同时几个请求」只有 1、顶部却是「最多分出去 3」、「现在 3 个」但列表只有一份在用）：
#   1) 口径自洽：整台合计（max_shared_concurrency）= 名额的一半（或被 config / runs.share_host 明确改了），单份上限 = 合计，两处不再各取一半；
#   2) 计数不泄漏：放行 +1 / 结束 -1 在放行后的每条路径（正常、上游出错、取消、撤销、移出、断线、排队超时、被拒）都成对，排队中被撤也不留登记；
#   3) 时间窗截面：现在几个 + 最近 5 分钟最多 / 平均几个 + 排过几次队、最长等多久（只在内存里，不记请求内容，准入仍看瞬时数）。
# 跑：uv run pytest tests/test_share_concurrency.py；不连网。
from __future__ import annotations

import asyncio
import json

import pytest

from pam.model import concurrency, model_gate
from pam.compute_share import load as load_mod
from pam.compute_share.load import Gauge, Load
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


@pytest.fixture(autouse=True)
def tiny_reply(monkeypatch):
    monkeypatch.setattr("pam.compute_share.forward.MIN_REPLY", 1)


@pytest.fixture
def on(app, monkeypatch):
    app.modules.set("compute_share", True)
    monkeypatch.setattr(app.compute_share, "model_ready", lambda: True)
    monkeypatch.setattr(app.compute_share, "machine_slots", lambda: 8)
    return app


def req(sid, mid, rid, text="你好"):
    return {"t": "req", "id": rid, "share_id": sid, "member_id": mid, "body": {"messages": [{"role": "user", "content": text}]}}


class Wire:
    """假的回给 relay 的那一路：记帧；fail_after = 发到第几帧开始 ConnectionError（朋友中途断开）。"""

    def __init__(self, fail_after: int | None = None):
        self.frames: list[dict] = []
        self.fail_after = fail_after

    async def __call__(self, f):
        if self.fail_after is not None and len(self.frames) >= self.fail_after:
            raise ConnectionError("gone")
        self.frames.append(f)

    def last(self, rid):
        return [f for f in self.frames if f.get("id") == rid][-1]


def settled(app, sid, mid):
    fw = app.compute_share.forward
    assert fw.active.get(sid, 0) == 0 and fw.active_member.get(mid, 0) == 0
    assert fw.reserved.get(sid, 0) == 0 and fw.running.get(sid, 0) == 0
    assert fw.waiting == [] and fw.killed == {} and fw.tasks == {}


async def drain(app):
    for _ in range(100):
        if not app.compute_share.forward.tasks:
            return
        await asyncio.sleep(0.02)


def set_runs_override(app, text):
    f = app.cfg.data_dir / "design" / "policies" / "runs.toml"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)


# ---------- 1) 口径自洽 ----------
@pytest.mark.parametrize("slots", [1, 2, 3, 4, 5, 6, 8, 10])
def test_host_total_and_per_share_cap_agree_by_default(on, monkeypatch, slots):
    """没改任何东西：合计 = 名额的一半（只有 1 个不分），单份上限 = 合计（至少 1）。两个数来自同一处。"""
    svc = on.compute_share
    monkeypatch.setattr(concurrency, "main_backend", lambda app: object())
    monkeypatch.setattr(svc, "machine_slots", lambda: slots)
    svc.shared_cap = None
    host = svc.max_shared_concurrency()
    assert host == (slots // 2 if slots >= 2 else 0)
    assert svc.unlimited_cap() == max(1, host) == max(1, slots // 2)


def test_override_share_host_lifts_per_share_cap_too(on, monkeypatch):
    """线上 daheng 的真实情况：名额 3、runs.share_host = 3（用户要求保住 3）。以前合计 3、单份只能选 1；现在单份也能到 3。"""
    svc = on.compute_share
    monkeypatch.setattr(concurrency, "main_backend", lambda app: object())
    monkeypatch.setattr(svc, "machine_slots", lambda: 3)
    svc.shared_cap = None
    assert svc.max_shared_concurrency() == 1 and svc.unlimited_cap() == 1  # 没覆盖：3 // 2 = 1
    set_runs_override(on, "[runs]\nshare_host = 3\n")
    assert svc.max_shared_concurrency() == 3 and svc.unlimited_cap() == 3


def test_per_share_cap_never_above_host_total(on, monkeypatch):
    svc = on.compute_share
    monkeypatch.setattr(concurrency, "main_backend", lambda app: object())
    monkeypatch.setattr(svc, "machine_slots", lambda: 8)
    for cap in (1, 2, 3, 4, 7):
        svc.shared_cap = cap  # config.toml 写了「合计最多分 cap 个」
        assert svc.max_shared_concurrency() == cap and svc.unlimited_cap() == cap
    svc.shared_cap = 0  # 0 = 合计不限：单份按名额的一半
    assert svc.max_shared_concurrency() is None and svc.unlimited_cap() == 4


def test_share_cap_derives_from_share_model_capacity_not_main_backend(on, monkeypatch):
    """W2-T3：合计并发从实际分享模型（machine_slots）派生，不再看 concurrency.main_backend；单份上限跟着合计。"""
    svc = on.compute_share
    monkeypatch.setattr(concurrency, "main_backend", lambda app: None)
    monkeypatch.setattr(svc, "machine_slots", lambda: 8)
    svc.shared_cap = None
    assert svc.max_shared_concurrency() == 4 and svc.unlimited_cap() == 4
    monkeypatch.setattr(svc, "machine_slots", lambda: 2)
    assert svc.max_shared_concurrency() == 1 and svc.unlimited_cap() == 1
    monkeypatch.setattr(svc, "machine_slots", lambda: 1)
    assert svc.max_shared_concurrency() == 0 and svc.unlimited_cap() == 1


async def test_list_and_create_follow_same_cap(on, monkeypatch):
    svc = on.compute_share
    monkeypatch.setattr(concurrency, "main_backend", lambda app: object())
    monkeypatch.setattr(svc, "machine_slots", lambda: 3)
    set_runs_override(on, "[runs]\nshare_host = 3\n")
    r = Rpc(on, background=lambda c: None)
    host = (await r.call("share.list", {}))["host"]
    assert host["max_shared_concurrency"] == 3 and host["max_concurrency"] == host["unlimited_max_concurrency"] == 3 and host["machine_slots"] == 3
    s = await r.call("share.create", {"mode": "unlimited", "limits": {"concurrency": 3}})
    assert s["limits"]["concurrency"] == 3
    with pytest.raises(RpcError) as e:
        await r.call("share.create", {"mode": "unlimited", "limits": {"concurrency": 4}})
    assert "最多给 3 个并发" in str(e.value)


# ---------- 3) 时间窗统计 ----------
class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_gauge_peak_and_time_weighted_average():
    c = Clock()
    g = Gauge(c)
    c.t += 10
    g.set(2)  # 0..10 s 是 0，之后 2 个
    c.t += 20
    g.set(0)  # 10..30 s 是 2 个，之后 0
    c.t += 10  # 现在 40 s：窗口 40 s 里 20 s 是 2
    peak, avg = g.stats()
    assert peak == 2 and avg == pytest.approx(1.0)
    assert g.v == 0  # 「现在」是 0，峰值还看得见：这就是时间窗和一个时刻的点的区别


def test_gauge_window_forgets_old_peak_and_keeps_small():
    c = Clock()
    g = Gauge(c)
    g.set(3)
    c.t += 5
    g.set(0)
    c.t += load_mod.WINDOW_S + 1  # 5 分钟之后：那个 3 已经出窗
    assert g.stats() == (0, 0.0)
    for i in range(500):  # 反复起落：存的点数不随次数涨（只留窗内的）
        c.t += 1
        g.set(i % 2 + 1)
    assert len(g.pts) <= load_mod.WINDOW_S + 5


def test_gauge_steady_value_averages_to_itself_and_young_gauge_not_diluted():
    c = Clock()
    g = Gauge(c)
    g.set(2)
    c.t += 30  # 刚存在 30 s：平均按这 30 s 算，不拿 5 分钟去摊薄
    assert g.stats() == (2, pytest.approx(2.0))


def test_load_queue_events_window_and_per_share():
    c = Clock()
    ld = Load(c)
    ld.set("a", 1, 1)
    ld.waited("a", 2.5, "ok")
    ld.waited("b", 61.0, "busy")
    assert ld.host_stats()["queued"] == 2 and ld.host_stats()["wait_max_s"] == 61.0 and ld.host_stats()["busy"] == 1
    assert ld.share_stats("a")["queued"] == 1 and ld.share_stats("a")["busy"] == 0
    assert ld.share_stats("nope") == {"active_peak": 0, "active_avg": 0.0, "queued": 0, "wait_max_s": 0.0, "busy": 0}
    c.t += load_mod.WINDOW_S + 1
    assert ld.host_stats()["queued"] == 0 and ld.host_stats()["window_s"] == 300


async def test_listing_shows_now_peak_and_per_share(on, fake_llm, monkeypatch):
    """两份分享各有请求在跑：现在 / 最近最多 / 平均都能看到，且按份分开；结束后「现在」回 0、「最近最多」还在。"""
    svc = on.compute_share
    a = svc.create("", {"concurrency": 2}, "unlimited")
    b = svc.create("", {"concurrency": 2}, "unlimited")
    ma, mb = svc.store.redeem(a["share_id"], "deva"), svc.store.redeem(b["share_id"], "devb")
    gate = asyncio.Event()

    from types import SimpleNamespace
    entries = []
    monkeypatch.setattr(fake_llm, "gate", SimpleNamespace(lanes={"fake": SimpleNamespace(inflight=entries)}), raising=False)

    async def hook(_m):
        model_gate.start_cb()()
        entry = SimpleNamespace(owner=model_gate.current_task(), task=asyncio.current_task())
        entries.append(entry)
        try:
            await gate.wait()
        finally:
            entries.remove(entry)

    fake_llm.hook = hook
    w = Wire()
    svc.forward.start(req(a["share_id"], ma, "a1"), w)
    svc.forward.start(req(a["share_id"], ma, "a2"), w)
    svc.forward.start(req(b["share_id"], mb, "b1"), w)
    await asyncio.sleep(0.1)
    ls = svc.listing()
    by = {s["share_id"]: s for s in ls["shares"]}
    assert ls["host"]["active_requests"] == 3 and by[a["share_id"]]["active_requests"] == 2 and by[b["share_id"]]["active_requests"] == 1
    assert ls["host"]["running_requests"] == 3 and ls["host"]["waiting_requests"] == 0
    assert ls["host"]["recent"]["active_peak"] == 3 and by[a["share_id"]]["recent"]["active_peak"] == 2
    gate.set()
    await drain(on)
    ls = svc.listing()
    assert ls["host"]["active_requests"] == 0 and ls["host"]["recent"]["active_peak"] == 3 and ls["host"]["recent"]["active_avg"] > 0
    assert {s["share_id"]: s["recent"]["active_peak"] for s in ls["shares"]} == {a["share_id"]: 2, b["share_id"]: 1}
    settled(on, a["share_id"], ma)
    settled(on, b["share_id"], mb)


async def test_one_share_can_hold_all_host_slots(on, fake_llm):
    """调查现场：只有一份分享（并发 3）在用，顶部「现在 3 个」是它自己的 3 个，不是别份的计数残留。"""
    svc = on.compute_share
    s = svc.create("", {"concurrency": 3}, "unlimited")
    mid = svc.store.redeem(s["share_id"], "dev1")
    gate = asyncio.Event()

    async def hook(_m):
        await gate.wait()

    fake_llm.hook = hook
    w = Wire()
    for i in range(4):
        svc.forward.start(req(s["share_id"], mid, f"r{i}"), w)
    await asyncio.sleep(0.15)
    ls = svc.listing()
    assert ls["host"]["active_requests"] == ls["shares"][0]["active_requests"] == 3  # 第 4 个在排队
    assert ls["host"]["waiting_requests"] == 1 and ls["shares"][0]["waiting_requests"] == 1
    assert ls["host"]["active_requests"] - ls["host"]["running_requests"] == 3  # 没人调过 ON_START：放行了但还没开始算（在模型门里等名额）
    gate.set()
    await drain(on)
    ls = svc.listing()
    assert ls["host"]["recent"]["queued"] == 1 and ls["host"]["active_requests"] == 0
    settled(on, s["share_id"], mid)


# ---------- 2) 计数不泄漏：每条路径都回 0 ----------
async def _hold(on, fake_llm, conc=1):
    svc = on.compute_share
    s = svc.create("", {"concurrency": conc}, "unlimited")
    mid = svc.store.redeem(s["share_id"], "dev1")
    gate = asyncio.Event()

    async def hook(_m):
        await gate.wait()

    fake_llm.hook = hook
    return svc, s, mid, gate


async def test_no_leak_on_normal_finish(on, fake_llm):
    svc = on.compute_share
    s = svc.create("", {"concurrency": 1}, "unlimited")
    mid = svc.store.redeem(s["share_id"], "dev1")
    w = Wire()
    svc.forward.start(req(s["share_id"], mid, "ok1"), w)
    await drain(on)
    assert w.last("ok1")["t"] == "end"
    settled(on, s["share_id"], mid)


async def test_no_leak_on_upstream_error(on, fake_llm):
    svc = on.compute_share
    s = svc.create("", {"concurrency": 1}, "unlimited")
    mid = svc.store.redeem(s["share_id"], "dev1")

    async def boom(_m):
        raise RuntimeError("上游炸了")

    fake_llm.hook = boom
    w = Wire()
    svc.forward.start(req(s["share_id"], mid, "e1"), w)
    await drain(on)
    assert w.last("e1")["status"] == 502
    settled(on, s["share_id"], mid)
    ok = Wire()  # 之后同一份分享还能正常放行
    fake_llm.hook = None
    svc.forward.start(req(s["share_id"], mid, "e2"), ok)
    await drain(on)
    assert ok.last("e2")["t"] == "end"
    settled(on, s["share_id"], mid)


async def test_no_leak_when_friend_cancels_while_running(on, fake_llm):
    svc, s, mid, gate = await _hold(on, fake_llm)
    svc.forward.start(req(s["share_id"], mid, "c1"), Wire())
    await asyncio.sleep(0.1)
    assert svc.forward.active[s["share_id"]] == 1
    svc.forward.cancel("c1")  # 中继转来朋友停止
    await drain(on)
    settled(on, s["share_id"], mid)


async def test_no_leak_when_relay_disconnects(on, fake_llm):
    """和 relay 断开：在跑的和排队的都停（回应已经送不出去），计数全部回 0。"""
    svc, s, mid, gate = await _hold(on, fake_llm)
    for i in range(3):
        svc.forward.start(req(s["share_id"], mid, f"d{i}"), Wire())
    await asyncio.sleep(0.15)
    assert svc.forward.active[s["share_id"]] == 1 and len(svc.forward.waiting) == 2
    svc.forward.cancel_share_all()
    await drain(on)
    settled(on, s["share_id"], mid)


async def test_no_leak_on_revoke_running_and_queued(on, fake_llm):
    """撤销：在跑的和排队的都收到 401 和原因，登记的原因也被拿走（以前排队中被撤会把 killed 留在表里、朋友也收不到原因）。"""
    svc, s, mid, gate = await _hold(on, fake_llm)
    w = Wire()
    svc.forward.start(req(s["share_id"], mid, "r1"), w)
    await asyncio.sleep(0.05)
    svc.forward.start(req(s["share_id"], mid, "r2"), w)  # 排队
    await asyncio.sleep(0.1)
    assert svc.forward.waiting == ["r2"]
    svc.revoke(s["share_id"])
    await drain(on)
    assert w.last("r1")["status"] == 401 and w.last("r2")["status"] == 401
    settled(on, s["share_id"], mid)


async def test_no_leak_on_kick_and_member_leave(on, fake_llm):
    svc, s, mid, gate = await _hold(on, fake_llm, conc=2)
    w = Wire()
    svc.forward.start(req(s["share_id"], mid, "k1"), w)
    await asyncio.sleep(0.1)
    svc.kick(s["share_id"], mid)
    await drain(on)
    assert w.last("k1")["status"] == 403
    settled(on, s["share_id"], mid)

    other = svc.store.redeem(s["share_id"], "dev2")
    svc.forward.start(req(s["share_id"], other, "l1"), w)
    await asyncio.sleep(0.1)
    svc.on_leave({"share_id": s["share_id"], "member_id": other})  # 朋友删掉了共享来源
    await drain(on)
    assert w.last("l1")["status"] == 401
    settled(on, s["share_id"], other)


async def test_no_leak_when_friend_connection_drops_midstream(on, fake_llm):
    svc = on.compute_share
    s = svc.create("", {"concurrency": 1}, "unlimited")
    mid = svc.store.redeem(s["share_id"], "dev1")
    fake_llm.responder = lambda m, r, t: "很长很长很长的回复" * 20
    w = Wire(fail_after=2)  # 发了两帧后朋友那头断了：send 抛 ConnectionError
    svc.forward.start(req(s["share_id"], mid, "m1"), w)
    await drain(on)
    settled(on, s["share_id"], mid)


async def test_no_leak_on_queue_timeout_and_records_busy(on, fake_llm, monkeypatch):
    monkeypatch.setattr("pam.compute_share.forward.QUEUE_S", 0.3)
    svc, s, mid, gate = await _hold(on, fake_llm)
    w = Wire()
    svc.forward.start(req(s["share_id"], mid, "t1"), w)
    await asyncio.sleep(0.05)
    svc.forward.start(req(s["share_id"], mid, "t2"), w)
    await asyncio.sleep(0.6)
    assert w.last("t2")["status"] == 429
    assert svc.forward.active[s["share_id"]] == 1 and svc.forward.waiting == []  # 排队超时的没占过名额
    rec = svc.listing()["host"]["recent"]
    assert rec["queued"] == 1 and rec["busy"] == 1 and rec["wait_max_s"] >= 0.3
    gate.set()
    await drain(on)
    settled(on, s["share_id"], mid)


async def test_denied_before_admission_never_counts(on, fake_llm):
    svc = on.compute_share
    s = svc.create("", {"total_tokens": 1000})
    mid = svc.store.redeem(s["share_id"], "dev1")
    w = Wire()
    bad = req(s["share_id"], mid, "x1")
    bad["body"]["messages"] = []  # 请求体不合法
    svc.forward.start(bad, w)
    svc.forward.start(req(s["share_id"], "nobody", "x2"), w)  # 没有这个兑换人
    svc.forward.start(req("no-such-share", "nobody", "x3"), w)  # 分享不存在
    await drain(on)
    assert [w.last(r)["status"] for r in ("x1", "x2", "x3")] == [400, 401, 401]
    settled(on, s["share_id"], mid)
    assert svc.forward.load.host_stats()["active_peak"] == 0 and not fake_llm.calls


async def test_cancel_while_waiting_for_model_slot_is_not_billed_but_counts_back(on, fake_llm):
    """放行了、在模型门里等名额（started 没置位）时被取消：不扣额度，active / running 都回 0。"""
    svc = on.compute_share
    s = svc.create("", {"total_tokens": 100_000})
    mid = svc.store.redeem(s["share_id"], "dev1")
    gate = asyncio.Event()

    async def hook(_m):
        await gate.wait()  # 没有调 ON_START：模拟模型门里还在排

    fake_llm.hook = hook
    svc.forward.start(req(s["share_id"], mid, "g1"), Wire())
    await asyncio.sleep(0.1)
    fw = svc.forward
    assert fw.active[s["share_id"]] == 1 and fw.running.get(s["share_id"], 0) == 0
    fw.cancel("g1")
    await drain(on)
    settled(on, s["share_id"], mid)
    assert json.dumps(svc.store.usage(s["share_id"])).count('"requests": 0') >= 1


def test_forget_share_drops_empty_counters_only(on):
    fw = on.compute_share.forward
    fw.active["gone"], fw.reserved["gone"] = 0, 0
    fw.active["busy"] = 1
    fw.forget_share("gone")
    fw.forget_share("busy")
    assert "gone" not in fw.active and "gone" not in fw.reserved and fw.active["busy"] == 1


async def test_running_count_returns_to_zero_during_model_requeue(on, fake_llm, monkeypatch):
    svc = on.compute_share
    s = svc.create("", {"concurrency": 2}, "unlimited")
    mid = svc.store.redeem(s["share_id"], "dev")
    requeued, resume = asyncio.Event(), asyncio.Event()

    from types import SimpleNamespace
    entries = []
    monkeypatch.setattr(fake_llm, "gate", SimpleNamespace(lanes={"fake": SimpleNamespace(inflight=entries)}), raising=False)

    async def hook(_m):
        model_gate.start_cb()()
        request = asyncio.get_running_loop().create_future()
        entry = SimpleNamespace(owner=model_gate.current_task(), task=request, preempted=True)
        entries.append(entry)
        assert svc.forward.running[s["share_id"]] == 1  # 取消已请求，执行体尚未退出
        request.set_result(None)
        await model_gate.preempt_cb()()
        requeued.set()
        await resume.wait()
        model_gate.start_cb()()
        entries.remove(entry)

    fake_llm.hook = hook
    svc.forward.start(req(s["share_id"], mid, "retry"), Wire())
    await requeued.wait()
    assert svc.forward.active[s["share_id"]] == 1
    assert svc.forward.running.get(s["share_id"], 0) == 0
    resume.set()
    await drain(on)
    settled(on, s["share_id"], mid)


async def test_one_shot_share_refuses_second_device_while_first_runs(on, fake_llm):
    """默认一次性（人数 1）：第一个人的请求还在跑时，第 2 台设备来兑换直接 429（中继与分享方各拦一道）；
    在跑的请求不受牵连，正常跑完、计数回 0。"""
    from pam.compute_share.store import Denied

    svc = on.compute_share
    s = await Rpc(on, background=lambda c: None).call("share.create", {"mode": "unlimited"})
    assert s["limits"]["max_members"] == 1
    mid = svc.store.redeem(s["share_id"], "dev1")
    gate = asyncio.Event()

    async def hook(_m):
        await gate.wait()

    fake_llm.hook = hook
    w = Wire()
    svc.forward.start(req(s["share_id"], mid, "one"), w)
    await asyncio.sleep(0.1)
    with pytest.raises(Denied) as e:
        svc.store.redeem(s["share_id"], "dev2")
    assert e.value.status == 429 and "只给一台设备" in str(e.value)
    assert svc.forward.active[s["share_id"]] == 1  # 在跑的那条不受影响
    gate.set()
    await drain(on)
    assert w.last("one")["t"] == "end"
    settled(on, s["share_id"], mid)


async def test_seat_is_rechecked_when_queue_grants_capacity(on, fake_llm, monkeypatch):
    svc = on.compute_share
    s = svc.create("", {"max_members": 2}, "seat")
    mid = svc.store.redeem(s["share_id"], "dev")
    gate = asyncio.Event()
    n = 0

    async def wait_slot(*a, **k):
        nonlocal n
        n += 1
        if n == 2:
            gate.set()
        await gate.wait()

    release = asyncio.Event()
    async def model(_m):
        await release.wait()

    monkeypatch.setattr(svc.forward, "_wait_slot", wait_slot)
    fake_llm.hook = model
    wire = Wire()
    svc.forward.start(req(s["share_id"], mid, "one"), wire)
    svc.forward.start(req(s["share_id"], mid, "two"), wire)
    await gate.wait()
    await asyncio.sleep(0.02)
    assert svc.forward.active_member[mid] == 1
    assert len([f for f in wire.frames if f["t"] == "err" and f["status"] == 429]) == 1
    release.set()
    await drain(on)
