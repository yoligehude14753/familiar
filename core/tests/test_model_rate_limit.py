"""模型来源的每分钟请求数 / 字数限流（M19）：Lane 上的 aiolimiter、先拿名额再等速率、用户当面不等、policy 取值与只读视图。
限流器换成假的（时间由测试手动拨），不真等 60 秒、不连任何真实模型服务。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from pam.conf import config_check
from pam.base import design
from pam.model import model_gate as mg
from pam.conf.config import Provider, load_config


class FakeLimiter:
    """和 AsyncLimiter 同接口（max_rate / has_capacity / acquire）；窗口由 tick() 手动翻页。"""

    made: list["FakeLimiter"] = []

    def __init__(self, max_rate, time_period=60):
        self.max_rate, self.level = max_rate, 0.0
        FakeLimiter.made.append(self)

    def has_capacity(self, amount=1):
        return self.level + amount <= self.max_rate

    async def acquire(self, amount=1):
        assert self.has_capacity(amount), "gate 只在够的时候才扣"
        self.level += amount

    def tick(self):
        self.level = 0.0


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    FakeLimiter.made = []
    vals = {"poll_s": 0.02, "backoff_base_s": 0.05, "max_backoff_s": 0.4, "retry_after_cap_s": 1.0}
    monkeypatch.setattr(mg, "pol", lambda k, d: vals.get(k, d))
    monkeypatch.setattr(mg, "AsyncLimiter", FakeLimiter)


def prov(name="p", concurrency=2, rpm=0, tpm=0):
    return SimpleNamespace(name=name, concurrency=concurrency, sign=None, user=False, base_url="", rpm=rpm, tpm=tpm)


class Fake:
    def __init__(self):
        self.log: list[str] = []

    def call(self, tag):
        async def go():
            self.log.append(tag)
            return tag
        return go

    def hold(self, tag):
        ev = asyncio.Event()
        self.ev = ev

        async def go():
            self.log.append(f"start {tag}")
            await ev.wait()
            return tag
        return go


async def settle(n=6):
    for _ in range(n):
        await asyncio.sleep(0.02)


async def test_rpm_defers_third_non_user_request_but_not_user():
    g, f, p = mg.ModelGate(), Fake(), prov(rpm=2)
    await g.run(p, f.call("a"), prio=mg.SCHEDULED)
    await g.run(p, f.call("b"), prio=mg.SCHEDULED)
    third = asyncio.create_task(g.run(p, f.call("c"), prio=mg.SCHEDULED))
    await settle()
    assert f.log == ["a", "b"] and not third.done()
    await g.run(p, f.call("u"), prio=mg.USER)  # 用户当面不等速率
    assert f.log == ["a", "b", "u"]
    FakeLimiter.made[0].tick()  # 下一个窗口
    assert await asyncio.wait_for(third, 2) == "c" and f.log[-1] == "c"


async def test_tpm_counts_estimated_chars_and_caps_at_tpm():
    g, f, p = mg.ModelGate(), Fake(), prov(tpm=100)
    await g.run(p, f.call("a"), prio=mg.GOAL, cost=60)
    second = asyncio.create_task(g.run(p, f.call("b"), prio=mg.GOAL, cost=60))
    await settle()
    assert f.log == ["a"] and not second.done()
    FakeLimiter.made[0].tick()
    await asyncio.wait_for(second, 2)
    huge = asyncio.create_task(g.run(p, f.call("h2"), prio=mg.GOAL, cost=10_000))
    await settle()
    FakeLimiter.made[0].tick()
    assert await asyncio.wait_for(huge, 2) == "h2"
    assert FakeLimiter.made[0].level == 100


async def test_slot_returned_while_waiting_for_rate():
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1, rpm=1)
    await g.run(p, f.call("a"), prio=mg.SCHEDULED)
    waiting = asyncio.create_task(g.run(p, f.call("b"), prio=mg.SCHEDULED))
    await settle()
    assert not waiting.done() and g.busy(g.lane(p)) == 0  # 没占着名额睡觉
    await g.run(p, f.call("u"), prio=mg.USER)  # 另一个请求拿得到名额
    assert "u" in f.log
    FakeLimiter.made[0].tick()
    assert await asyncio.wait_for(waiting, 2) == "b"


async def test_cancelled_while_waiting_leaves_no_slot_behind():
    g, f, p = mg.ModelGate(), Fake(), prov(concurrency=1, rpm=1)
    await g.run(p, f.call("a"), prio=mg.SCHEDULED)
    waiting = asyncio.create_task(g.run(p, f.call("b"), prio=mg.SCHEDULED))
    await settle()
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    ln = g.lane(p)
    assert g.busy(ln) == 0 and ln.inflight == [] and ln.waiting == []
    FakeLimiter.made[0].tick()
    assert await asyncio.wait_for(g.run(p, f.call("c"), prio=mg.SCHEDULED), 2) == "c"


def test_no_limiter_created_when_both_zero():
    g = mg.ModelGate()
    ln = g.lane(prov(rpm=0, tpm=0))
    assert ln.rpm_limiter is None and ln.tpm_limiter is None and FakeLimiter.made == []
    ln2 = g.lane(SimpleNamespace(name="q", concurrency=1, sign=None, user=False, base_url=""))  # 没有 rpm / tpm 属性的后端
    assert ln2.rpm_limiter is None and FakeLimiter.made == []


async def test_backoff_429_does_not_clear_limiter():
    g, f, p = mg.ModelGate(), Fake(), prov(rpm=2)
    await g.run(p, f.call("a"), prio=mg.SCHEDULED)
    g.backoff(p, 429, None)
    lim = g.lane(p).rpm_limiter
    assert lim.level == 1 and g.lane(p).rpm_limiter is lim


def test_real_aiolimiter_is_used_by_default(monkeypatch):
    from aiolimiter import AsyncLimiter

    monkeypatch.undo()
    ln = mg.ModelGate().lane(prov(rpm=3, tpm=500))
    assert isinstance(ln.rpm_limiter, AsyncLimiter) and ln.rpm_limiter.max_rate == 3 and ln.rpm_limiter.time_period == 60
    assert ln.tpm_limiter.max_rate == 500


# ---------- policy 取值与只读视图 ----------
def policy_with(monkeypatch, data):
    monkeypatch.setattr(design, "policy", lambda domain: SimpleNamespace(data=data) if domain == "model_limits" else design.Policy(domain, {}, []))


def test_rate_limits_read_from_policy_and_bad_values_warn(monkeypatch):
    policy_with(monkeypatch, {"a": {"rpm": 30, "tpm": 1000}, "b": {"rpm": -1, "tpm": 1.5}, "c": {"rpm": True}})
    warns = []
    monkeypatch.setattr(config_check, "warn", warns.append)
    assert config_check.rate_limits("a") == (30, 1000)
    assert config_check.rate_limits("none") == (0, 0)
    assert config_check.rate_limits("b") == (0, 0) and config_check.rate_limits("c") == (0, 0)
    assert len(warns) == 3 and any("rpm = -1" in w for w in warns) and any("tpm = 1.5" in w for w in warns)


def test_config_providers_get_limits_by_name(monkeypatch, tmp_path):
    policy_with(monkeypatch, {"a": {"rpm": 5, "tpm": 900}})
    d = tmp_path / "pam"
    d.mkdir()
    (d / "config.toml").write_text('[[providers]]\nname = "a"\nbase_url = "http://x/v1"\n[[providers]]\nname = "b"\nbase_url = "http://y/v1"\n', encoding="utf-8")
    cfg = load_config(d)
    assert [(p.rpm, p.tpm) for p in cfg.providers] == [(5, 900), (0, 0)]
    assert Provider(name="z", base_url="http://z").rpm == 0


def test_policy_file_is_registered_and_default_is_empty():
    pol = design.policy("model_limits")
    assert pol.data == {}
    assert any(u.get("id") == "model_limits.policy" for u in design.registry())
