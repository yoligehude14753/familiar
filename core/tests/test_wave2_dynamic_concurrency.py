"""W2-T3 动态并发与统一物理容量。

覆盖：concurrency.model_capacity/available/derived_limits 动态派生、background() 不再 max(3,N+1)、
ModelGate physical_max/effective_cap/status 字段、删除超额放行、USER/DELEGATED 统一抢占下限、
step_down 地板 1、total_max=0 自动推导、后台 mx=None 不设额外上限、compute_share 分享容量派生与
_wait_slot 每轮重算、workflows 动态信号量、summarize 动态并发与图片显式上限、worker 并发校验与 Swift 动态值。
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_model_gate import Fake, prov, settle

from pam.base import design
from pam.conf.config import ModelResource
from pam.model import concurrency, model_gate as mg
from pam.jobs import run_center

REPO = Path(__file__).resolve().parents[2]


def _prov(name="own", concurrency=None, *, sign=None, user=False, base_url="http://127.0.0.1:8000/v1", resource=None):
    p = SimpleNamespace(name=name, concurrency=concurrency, sign=sign, user=user, base_url=base_url,
                        pref_concurrency=None, auto_concurrency=None, engine_gpus=None)
    if resource is not None:
        p.resource = resource
    return p


class FakeCfg:
    sources: list = []

    def __init__(self, provs):
        self.provs = provs

    def model_for(self, role):
        return "m"

    def providers_for(self, m):
        return self.provs


class FakeApp:
    def __init__(self, cfg):
        self.cfg = cfg


@pytest.fixture
def design_dir(tmp_path):
    saved = dict(design._state)
    old_app = concurrency._app
    design.configure(tmp_path / "design")
    yield tmp_path / "design"
    design._state.clear()
    design._state.update(saved)
    concurrency._app = old_app


@pytest.fixture
def fast(monkeypatch):
    vals = {"poll_s": 0.02, "age_promote_s": 0, "max_redo": 3, "log_wait_s": 0}
    monkeypatch.setattr(mg, "pol", lambda k, d: vals.get(k, d))
    return vals


# ---------- concurrency: M / available / derived_limits ----------
def test_model_capacity_available_and_derived_limits(design_dir):
    app = FakeApp(FakeCfg([_prov(concurrency=4)]))
    assert concurrency.model_capacity(app) == 4
    assert concurrency.available(app, active=1, shared_active=1, fg_reserve=1) == 1
    assert concurrency.available(app, active=9) == 0
    assert concurrency.derived_limits(app) == {
        "background": 4, "subagents": 8, "subagents_per_session": 4,
        "workflow_agents": 4, "summarize": 4, "share_host": 2,
    }
    assert concurrency.derived_limits(app)["runs.background"] == 4
    assert "runs.summarize" in concurrency.derived_limits(app)
    app = FakeApp(FakeCfg([_prov(concurrency=1)]))
    assert concurrency.derived_limits(app) == {
        "background": 1, "subagents": 2, "subagents_per_session": 1,
        "workflow_agents": 1, "summarize": 1, "share_host": 0,
    }


def test_model_capacity_none_without_own_backend(design_dir):
    paid = _prov("paid", concurrency=None, user=True, base_url="https://api.example.com/v1")
    app = FakeApp(FakeCfg([paid]))
    assert concurrency.model_capacity(app) is None
    assert concurrency.available(app, active=0) == 0
    d = concurrency.derived_limits(app)
    assert d["background"] is None and d["subagents"] is None and d["workflow_agents"] is None and d["summarize"] is None
    assert d["share_host"] == 0
    assert concurrency.background(app) is None
    assert concurrency.friends(app) is None


def test_model_capacity_capped_by_explicit_physical_resource(design_dir):
    app = FakeApp(FakeCfg([_prov(concurrency=8, resource=ModelResource("engine-a", 2))]))
    assert concurrency.model_capacity(app) == 2
    assert concurrency.derived_limits(app)["background"] == 2
    assert concurrency.derived_limits(app)["share_host"] == 1


def test_background_never_exceeds_capacity_and_has_no_fixed_floor(design_dir):
    for n in (1, 2, 3, 4, 10):
        app = FakeApp(FakeCfg([_prov(concurrency=n)]))
        assert concurrency.background(app) == n  # 不再是 max(3, N+1)
        assert concurrency.derived_limits(app)["background"] == n


def test_friends_half_with_zero_for_single_slot(design_dir):
    for n, expected in ((1, 0), (2, 1), (3, 1), (4, 2), (9, 4)):
        app = FakeApp(FakeCfg([_prov(concurrency=n)]))
        assert concurrency.friends(app, n) == expected
        assert concurrency.friends(app) == expected


def test_run_center_limit_uses_derived_values_and_runtime_override(design_dir):
    app = FakeApp(FakeCfg([_prov(concurrency=4)]))
    concurrency.attach(app)
    assert run_center.limit("runs.background", 3) == 4
    assert run_center.limit("runs.subagents", 12) == 8
    assert run_center.limit("runs.subagents_per_session", 5) == 4
    assert run_center.limit("runs.workflow_agents", 4) == 4
    assert run_center.limit("runs.summarize", 8) == 4
    assert run_center.limit("runs.share_host", 3) == 2
    (design_dir / "policies").mkdir(parents=True, exist_ok=True)
    (design_dir / "policies" / "runs.toml").write_text(
        "[runs]\nbackground = 7\nsubagents = 3\nworkflow_agents = 5\n", encoding="utf-8")
    assert run_center.limit("runs.background", 3) == 7
    assert run_center.limit("runs.subagents", 12) == 3
    assert run_center.limit("runs.workflow_agents", 4) == 5
    assert run_center.limit("runs.summarize", 8) == 4  # 未覆盖的仍动态派生


def test_run_center_limit_falls_back_when_no_own_backend(design_dir):
    paid = _prov("paid", concurrency=None, user=True, base_url="https://api.example.com/v1")
    app = FakeApp(FakeCfg([paid]))
    concurrency.attach(app)
    assert run_center.limit("runs.background", 3) == 3  # runs.toml 回落值
    assert run_center.limit("runs.subagents", 12) == 12
    assert run_center.limit("runs.summarize", 8) == 8


# ---------- ModelGate: physical_max / effective_cap / status / total_max ----------
def test_physical_max_takes_min_across_resource_alias_lanes():
    g = mg.ModelGate()
    a = _prov("a", 8, resource=ModelResource("engine-x", 4))
    b = _prov("b", 8, resource=ModelResource("engine-x", 2))
    g.lane(a), g.lane(b)
    ln = g.lane(a)
    # 空闲的兄弟 lane 不拿旧上限把当前 lane 夹小（调大 max_inflight 立即生效）
    assert g.physical_max(ln) == 4
    assert g.effective_cap(ln) == 4  # min(cap 8, physical 4)
    # 兄弟 lane 真有在途请求时才按两者较小值共享硬上限
    lb = g.lane(b)
    lb.inflight.append(mg.Entry(prio=mg.USER, lane=lb))
    assert g.physical_max(ln) == 2
    assert g.effective_cap(ln) == 2
    # 调大当前 lane 的上限，活跃兄弟仍共享较小值；兄弟清空后新的上限立即生效
    ln.resource = ModelResource("engine-x", 8)
    assert g.physical_max(ln) == 2
    lb.inflight.clear()
    assert g.physical_max(ln) == 8
    assert g.effective_cap(ln) == 8
    unbound = _prov("plain", 5)
    assert g.physical_max(g.lane(unbound)) is None
    assert g.effective_cap(g.lane(unbound)) == 5


async def test_status_exposes_resource_physical_basis_and_available(fast):
    g = mg.ModelGate()
    p = _prov("own", 4, resource=ModelResource("engine-1", 2))
    assert g._capacity(p) == 4
    e = await asyncio.wait_for(g.acquire(p, mg.USER), 1)
    try:
        st = g.status()["backends"][0]
        assert st["resource_id"] == "engine-1"
        assert st["physical_max"] == 2
        assert st["capacity_basis"] == "set"
        assert st["available"] == 1
        assert st["capacity"] == 4
    finally:
        g.release(p, e)


async def test_total_max_zero_derives_sum_of_effective_caps_and_explicit_stays_hard(fast):
    g = mg.ModelGate()
    a = _prov("a", 2)
    b = _prov("b", 3)
    g.lane(a), g.lane(b)
    assert g.total_max() == 5
    assert g.total_ok() is True
    fast["total_max"] = 2
    assert g.total_max() == 2
    e1 = await asyncio.wait_for(g.acquire(a, mg.USER), 1)
    e2 = await asyncio.wait_for(g.acquire(b, mg.USER), 1)
    try:
        assert g.total() == 2 and g.total_ok() is False
    finally:
        g.release(a, e1)
        g.release(b, e2)
    assert g.total_ok() is True


# ---------- 无超额放行 / 统一抢占下限 / 降档地板 ----------
async def test_no_overshoot_bypass_for_user_or_delegated(fast):
    g, f, p = mg.ModelGate(), Fake(), prov("p", concurrency=1)
    low = asyncio.create_task(g.run(p, f.call("low"), prio=mg.IDLE, preemptible=lambda: False))
    await settle()
    u = asyncio.create_task(g.run(p, f.call("u"), prio=mg.USER))
    d = asyncio.create_task(g.run(p, f.call("d"), prio=mg.DELEGATED))
    await settle()
    assert "start u" not in f.log and "start d" not in f.log
    assert g.status()["queued"] == {"user": 1, "delegated": 1, "scheduled": 0, "event": 0, "goal": 0, "background": 0}
    f.release("low")
    await settle()
    assert "start u" in f.log and "start d" not in f.log  # 空出的唯一名额先给当面
    f.release("u")
    await settle()
    assert "start d" in f.log
    f.release("d")
    await asyncio.gather(low, u, d)


def test_preempt_floor_prevents_user_delegated_inversion(monkeypatch):
    real = design.policy("runs").get
    monkeypatch.setattr(mg, "pol", lambda k, d: real(f"model.{k}", d))
    g = mg.ModelGate()
    assert g._preempt_floor(mg.USER) == g._preempt_floor(mg.DELEGATED) == g._low_delegated() == mg.SCHEDULED
    assert g._preempt_floor(mg.SCHEDULED) == g._low() == mg.IDLE
    monkeypatch.setattr(mg, "pol", lambda k, d: {"delegated_preempt_from": "event", "preempt_from": "background"}.get(k, real(f"model.{k}", d)))
    assert g._preempt_floor(mg.USER) == g._preempt_floor(mg.DELEGATED) == mg.EVENT
    assert g._preempt_floor(mg.EVENT) == mg.IDLE


async def test_user_preempts_scheduled_not_just_background(fast):
    g, f, p = mg.ModelGate(), Fake(), prov("p", concurrency=1)
    sched = asyncio.create_task(g.run(p, f.call("sched"), prio=mg.SCHEDULED))
    await settle()
    user = asyncio.create_task(g.run(p, f.call("user"), prio=mg.USER))
    await settle()
    assert "cancel sched" in f.log and "start user" in f.log
    f.release("user")
    await settle()
    f.release("sched")
    assert await asyncio.gather(user, sched) == ["user", "sched"]


def test_step_down_slow_and_error_floor_is_one(monkeypatch):
    monkeypatch.setattr(mg, "kind_of", lambda p: "own")
    g, p = mg.ModelGate(), prov("own", concurrency=4)
    g.step_down(p, "slow")
    assert g.lane_view(p)["now"] == 2
    g.lane(p).halved_at = float("-inf")
    g.step_down(p, "slow")
    assert g.lane_view(p)["now"] == 1  # 不再固定 adapt_slow_floor=2
    g.lane(p).halved_at = float("-inf")
    g.step_down(p, "error")
    assert g.lane_view(p)["now"] == 1


async def test_background_room_none_means_no_extra_cap_and_no_sentinel(fast):
    g = mg.ModelGate()
    g.background_limits = lambda: (None, False)
    p = prov("p", concurrency=2)
    t1 = asyncio.create_task(g.run(p, lambda: asyncio.sleep(0.2, result=1), prio=mg.SCHEDULED))
    t2 = asyncio.create_task(g.run(p, lambda: asyncio.sleep(0.2, result=2), prio=mg.SCHEDULED))
    await settle()
    assert g.busy(g.lane(p)) == 2
    assert g.status()["background"]["max"] is None
    assert await asyncio.gather(t1, t2) == [1, 2]


# ---------- compute_share ----------
def test_compute_share_machine_slots_and_max_shared_concurrency(app, monkeypatch):
    svc = app.compute_share
    p = app.cfg.providers_for(svc.model())[0]
    monkeypatch.setattr(svc, "shared_cap", None)
    monkeypatch.setattr(p, "concurrency", 8, raising=False)
    monkeypatch.setattr(p, "resource", None, raising=False)
    assert svc.machine_slots() == 8
    assert svc.max_shared_concurrency() == 4
    monkeypatch.setattr(p, "resource", ModelResource("rid", 2), raising=False)
    assert svc.machine_slots() == 2
    assert svc.max_shared_concurrency() == 1
    monkeypatch.setattr("pam.model.concurrency.main_backend", lambda app: None)
    assert svc.max_shared_concurrency() == 1  # 仍从实际分享模型派生
    monkeypatch.setattr(p, "resource", None, raising=False)
    monkeypatch.setattr(p, "concurrency", 1, raising=False)
    assert svc.machine_slots() == 1 and svc.max_shared_concurrency() == 0  # 单槽不分（0 不与 None 合并）
    monkeypatch.setattr(svc, "shared_cap", 0)
    assert svc.max_shared_concurrency() is None  # 显式 0 = 不限


async def test_forward_wait_slot_recomputes_host_cap_every_loop():
    from pam.compute_share.forward import Forwarder

    class Load:
        def __init__(self):
            self.events = []

        def waited(self, sid, dt, outcome):
            self.events.append((sid, outcome))

    class Svc:
        def __init__(self):
            self.cap = 1
            self.seen = []
            self.active_sum = 1

        def max_shared_concurrency(self):
            return self.cap

        def borrowed_cap(self, host_cap):
            self.seen.append(host_cap)
            return host_cap

        def model(self):
            return "m"

    svc = Svc()
    fw = Forwarder(svc)
    fw.load = Load()
    fw.active = {"s": 1}
    sends = []

    async def send(frame):
        sends.append(frame)

    task = asyncio.create_task(fw._wait_slot("rid", "s", None, send))
    for _ in range(100):
        if fw.waiting:
            break
        await asyncio.sleep(0.01)
    assert fw.waiting == ["rid"] and 1 in svc.seen
    svc.cap = 2  # 容量在等待期间变大：下一轮必须重新读取
    fw._freed.set()
    await asyncio.wait_for(task, 1)
    assert 2 in svc.seen  # host_cap 每轮重算，不是进入等待前的快照
    assert fw.load.events and fw.load.events[-1][1] == "ok"
    assert any(f.get("t") == "chunk" for f in sends)


async def test_forward_wait_slot_fast_fails_when_host_cap_drops_to_zero():
    """分享方有效容量在等待期间掉到 0（留给本机自己 / 降档）：立刻 429 HOST_SOLO，不等满 QUEUE_S。"""
    import time as _t

    from pam.compute_share.forward import HOST_SOLO, Forwarder
    from pam.compute_share.store import Denied

    class Load:
        def __init__(self):
            self.events = []

        def waited(self, sid, dt, outcome):
            self.events.append((sid, outcome, dt))

    class Svc:
        def __init__(self):
            self.calls = 0

        def max_shared_concurrency(self):
            return 1

        def borrowed_cap(self, host_cap):
            self.calls += 1
            return 1 if self.calls == 1 else 0

        def model(self):
            return "m"

    svc = Svc()
    fw = Forwarder(svc)
    fw.load = Load()
    fw.active = {"s": 1}
    sends = []

    async def send(frame):
        sends.append(frame)

    task = asyncio.create_task(fw._wait_slot("rid", "s", None, send))
    t0 = _t.monotonic()
    with pytest.raises(Denied) as ei:
        await asyncio.wait_for(task, 2)
    assert ei.value.status == 429 and HOST_SOLO in str(ei.value)
    assert _t.monotonic() - t0 < 1.0
    assert not fw.waiting
    assert fw.load.events and fw.load.events[-1][1] == "busy"


# ---------- workflows 动态 limiter ----------
async def test_workflow_limiter_reads_limit_each_acquire(monkeypatch):
    from pam.workflows import _WorkflowAgents

    cur = {"v": 1}
    monkeypatch.setattr(run_center, "limit", lambda k, d: cur["v"] if k == "runs.workflow_agents" else d)
    lim = _WorkflowAgents()
    await lim.acquire()
    second = asyncio.create_task(lim.acquire())
    await asyncio.sleep(0.1)
    assert not second.done()
    cur["v"] = 2
    await asyncio.wait_for(second, 1)
    lim.release()
    lim.release()
    cur["v"] = None
    assert lim.limit() is None
    await asyncio.wait_for(lim.acquire(), 1)
    lim.release()


# ---------- summarize 动态并发与图片显式资源上限 ----------
def test_summarize_concurrency_and_image_semaphore_are_dynamic(app, monkeypatch):
    from pam.ingest.summarize import Summarizer

    vals = {"runs.summarize": 3, "runs.images": 2, "runs.background_share": 1}
    monkeypatch.setattr(run_center, "limit", lambda k, d: vals.get(k, d))
    s = Summarizer(app, app.db)
    assert s.concurrency() == 3
    assert s.semaphore().total_tokens == 3
    vals["runs.summarize"] = 5
    assert s.semaphore().total_tokens == 5  # 重读动态值
    vals["runs.summarize"] = 1
    assert s.image_semaphore().total_tokens == 2  # 图片只认显式 runs.images，不跟模型容量二次取小


# ---------- worker 并发校验与 Swift 动态值 ----------
async def test_worker_client_has_no_fixed_cap_and_validates_range():
    from pam.tools.subagent import agent_worker_client as c

    base = {"worker_id": "w", "dsh_command": ["dsh"], "workspace": "/w", "project_roots": {}}
    for bad in (0, -1, True, "4", 1.5):
        with pytest.raises(ValueError):
            await c._run({**base, "max_concurrency": bad})


@pytest.mark.parametrize("limit", [None, 1, 64, 65, 4097])
async def test_worker_client_accepts_valid_range_and_sends_it(monkeypatch, limit):
    from pam.tools.subagent import agent_worker_client as c

    seen = {}

    class Bridge:
        def __init__(self):
            self.stop = asyncio.Event()
            self.calls = []

        async def request(self, method, params):
            self.calls.append((method, dict(params)))
            return {}

        def close(self):
            self.stop.set()

        async def read_replies(self):
            await self.stop.wait()

    class Runtime:
        def __init__(self, api, config):
            seen["config"] = config

        async def run(self, stop):
            stop.set()

    bridge = Bridge()
    monkeypatch.setattr(c.shutil, "which", lambda name: "/bin/dsh")
    monkeypatch.setattr(c, "StdioRpcBridge", lambda: bridge)
    monkeypatch.setattr(c, "AgentWorkerRuntime", Runtime)
    ok = await c._run({"worker_id": "w", "dsh_command": ["dsh"], "workspace": "/w", "project_roots": {},
                       "max_concurrency": limit})
    assert ok == 0 and seen["config"].max_concurrency == limit
    assert bridge.calls[0][0] == "agent_worker.register" and bridge.calls[0][1]["max_concurrency"] == limit


def test_mac_worker_concurrency_is_dynamic_and_validated():
    text = (REPO / "macos" / "Sources" / "PamMac" / "MacAgentWorker.swift").read_text(encoding="utf-8")
    assert "static let maxConcurrency = 4" not in text
    assert "PAM_MAC_WORKER_MAX_CONCURRENCY" in text
    assert "activeProcessorCount" not in text
    assert "child.environment?[key] = ProcessInfo.processInfo.environment[key]" in text
    assert '"max_concurrency":' not in text
