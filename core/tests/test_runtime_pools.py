# 运行环境管理步 4：池与 effective 采样（只展示）、浏览器窗口全局上限（满了排队不拒绝，默认关）。设计文档 §4.5、§5.4 规则 4、§10 L7 / V3。
# 全部是假进程表 / 假窗口 / 假 cgroup 目录，不起 Chromium，不碰网络。跑：uv run pytest tests/test_runtime_pools.py
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from runtime_support import rt_conf  # noqa: F401

from conftest import mk
from pam.runtime import procs
from pam.browser.lease import LeaseError
from pam.browser.manager import BrowserManager
from pam.runtime import pools, procinfo
from pam.runtime.pools import PoolTimeout, WindowPool
from pam.runtime.registry import KV_KEY


# ---------- 限额：declared / effective ----------
@pytest.mark.parametrize("raw,n", [("2G", 2 << 30), ("512M", 512 << 20), ("1.5G", int(1.5 * (1 << 30))), ("2048", 2048), (4096, 4096), ("", None), ("infinity", None), (0, None), (None, None), (True, None)])
def test_parse_size(raw, n):
    assert pools.parse_size(raw) == n


LIM = {"memory_max": "2G", "cpu_quota": "200%", "tasks_max": "200"}


def test_effective_follows_delegated_controllers_on_linux():
    eff = pools.effective_limits(LIM, "browser", controllers=lambda: {"memory", "pids"}, platform="linux", which=lambda n: "/usr/bin/systemd-run", env={})
    k = eff["keys"]
    assert eff["mode"] == "systemd-scope"
    assert k["memory_max"] == {"declared": "2G", "effective": "2G", "ok": True, "why": None}
    assert k["tasks_max"]["ok"] is True
    assert k["cpu_quota"]["declared"] == "200%" and k["cpu_quota"]["effective"] is None and k["cpu_quota"]["ok"] is False  # daheng 的情形：CPU 写了没生效
    assert "cpu" in k["cpu_quota"]["why"]
    assert pools.not_effective(eff) == [f"cpu_quota: {k['cpu_quota']['why']}"]


def test_effective_unreadable_controllers_is_unknown_not_failure_and_never_zero():
    eff = pools.effective_limits(LIM, "cmd", controllers=lambda: None, platform="linux", which=lambda n: "/x", env={})
    assert all(v["ok"] is None and v["effective"] is None and v["why"] for v in eff["keys"].values())
    assert pools.not_effective(eff) == []  # 确认不了不报「没生效」


def test_effective_undeclared_means_unlimited_and_not_reported():
    eff = pools.effective_limits({"memory_max": "2G"}, "cmd", controllers=lambda: {"pids"}, platform="linux", which=lambda n: "/x", env={})
    assert eff["keys"]["tasks_max"] == {"declared": None, "effective": None, "ok": None, "why": None}
    assert [x.split(":")[0] for x in pools.not_effective(eff)] == ["memory_max"]


def test_effective_master_switch_off_and_missing_systemd_run_and_other_platforms():
    off = pools.effective_limits(LIM, "cmd", platform="linux", env={"PAM_RESOURCE_LIMITS": "0"})
    assert off["mode"] == "off" and all(v["ok"] is False and "PAM_RESOURCE_LIMITS" in v["why"] for v in off["keys"].values())
    nosd = pools.effective_limits(LIM, "cmd", platform="linux", which=lambda n: None, env={})
    assert nosd["mode"] == "none" and "systemd-run" in nosd["keys"]["memory_max"]["why"]
    win = pools.effective_limits(LIM, "cmd", platform="win32", env={})
    assert win["mode"] == "none" and win["keys"]["tasks_max"]["ok"] is False


def test_effective_on_macos_cmd_only_has_ulimit_and_browser_has_nothing():
    cmd = pools.effective_limits({**LIM, "cpu_time_s": 100}, "cmd", platform="darwin", env={})
    assert cmd["mode"] == "ulimit" and cmd["keys"]["memory_max"]["ok"] is False
    assert cmd["keys"]["cpu_time_s"]["effective"] == "100" and cmd["keys"]["file_size_mb"]["effective"] == "8192"
    assert pools.effective_limits(LIM, "browser", platform="darwin", env={})["mode"] == "none"


def test_delegated_controllers_reads_user_service_file_or_none(tmp_path):
    d = tmp_path / "user.slice" / "user-1000.slice" / "user@1000.service"
    d.mkdir(parents=True)
    (d / "cgroup.controllers").write_text("memory pids\n")
    assert pools.delegated_controllers(1000, tmp_path) == {"memory", "pids"}
    assert pools.delegated_controllers(1001, tmp_path) is None


def test_limits_for_gives_declared_and_effective(app):
    app.cfg.exec_limits = {"memory_max": "1G"}
    declared, eff = pools.limits_for(app, "cmd")
    assert declared["memory_max"] == "1G" and eff["keys"]["memory_max"]["declared"] == "1G" and eff["mode"] in ("systemd-scope", "ulimit", "off", "none")


# ---------- 用量 ----------
def test_usage_counts_descendants_and_writes_none_not_zero_when_unknown():
    rows = [procinfo.Row(10, 1, 0, "Xvfb"), procinfo.Row(11, 10, 0, "x"), procinfo.Row(20, 1, 0, "other")]
    rec = {"rt_id": "rt_1", "profile": "browser", "owner": "self", "ref": "t", "handles": {"procs": [{"pid": 10}, {"pid": 99}]}}
    (u,) = pools.sample_usage([rec], rows, {10: 2048, 11: 1024, 20: 99999})
    assert u["procs"] == 2 and u["rss_mb"] == 3.0
    (u,) = pools.sample_usage([rec], [], {})
    assert u["procs"] is None and u["rss_mb"] is None
    (u,) = pools.sample_usage([rec], rows, {})
    assert u["procs"] == 2 and u["rss_mb"] is None


# ---------- 池总量 ----------
def test_window_capacity_explicit_derived_and_slots_only(app, rt_conf, monkeypatch):
    rt_conf(browser_pool__max_windows=3)
    assert pools.window_capacity(app) == 3
    rt_conf()
    app.cfg.browser_limits = {"memory_max": "2G"}
    monkeypatch.setattr(pools, "host_mem_bytes", lambda: 10 << 30)
    assert pools.window_capacity(app) == 4  # 10G × 0.8 ÷ 2G
    monkeypatch.setattr(pools, "host_mem_bytes", lambda: 1000 << 30)
    assert pools.window_capacity(app) == pools.DISPLAY_SLOTS  # 不超过显示槽位
    monkeypatch.setattr(pools, "host_mem_bytes", lambda: None)
    assert pools.window_capacity(app) == pools.DISPLAY_SLOTS
    app.cfg.browser_limits = {"memory_max": ""}  # 写成空 = 不限
    monkeypatch.setattr(pools, "host_mem_bytes", lambda: 1 << 30)
    assert pools.window_capacity(app) == pools.DISPLAY_SLOTS  # 没写内存上限只看槽位


def test_status_pools_populated(app):
    p = app.runtime_env.status()["pools"]
    assert set(p["pools"]) == {"cmd_slots", "browser_windows", "display_slots", "mem", "disk"}
    assert p["pools"]["cmd_slots"]["used"] == 0 and p["pools"]["browser_windows"]["queue_enabled"] is True and p["pools"]["browser_windows"]["total"] == pools.window_capacity(app)
    assert set(p["limits"]) == {"cmd", "browser"} and p["window_queue"]["queued"] == 0
    json.dumps(p)  # 能直接作 RPC 结果


async def test_registered_cmd_carries_declared_and_effective(app):
    app.cfg.tool_timeout_s = procs.FG_MARGIN_S + 1  # 不改 exec_limits：真带限额会让命令走 systemd-run，测试机上不一定起得来
    out = await app.procs.run("main", "sleep 4", ".", yield_ms=300_000)  # 前台只等 1 秒：命令还在跑（登记着）就转后台，不和 sleep 1 赛跑
    app.runtime_env.registry.flush()
    (rec,) = json.loads(app.db.kv_get(KV_KEY))["records"].values()
    assert rec["limits"]["declared"] == dict(app.cfg.exec_limits) and set(rec["limits"]["effective"]["keys"]) >= {"memory_max", "tasks_max", "cpu_quota"}
    await asyncio.wait_for(app.procs.items[out["proc_id"]]["task"], 10)


# ---------- 窗口池：满了排队不拒绝（L7） ----------
async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


async def test_pool_unlimited_never_queues():
    p = WindowPool(lambda: 0)
    for i in range(100):
        assert await p.acquire(f"w{i}")
    assert p.snapshot()["queued"] == 0 and p.snapshot()["held"] == 100


async def test_pool_full_queues_and_grants_by_tier_then_pin_then_arrival():
    p = WindowPool(lambda: 1)
    await p.acquire("A")
    order: list[str] = []

    async def want(key, **kw):
        await p.acquire(key, **kw)
        order.append(key)

    tasks = [asyncio.ensure_future(want("B", tier=5)), asyncio.ensure_future(want("C", tier=1)), asyncio.ensure_future(want("D")),
             asyncio.ensure_future(want("E", tier=5, pin=True)), asyncio.ensure_future(want("F", tier=1))]
    await _settle()
    assert p.snapshot()["queue"] == ["E", "C", "F", "B", "D"]  # 置顶先，其次档位小的先，同档先来后到，没档位的最后
    held = "A"
    for expect in ["E", "C", "F", "B", "D"]:
        p.release(held)
        await _settle()
        assert order[-1] == expect and p.snapshot()["held"] == 1
        held = expect
    assert all(t.done() for t in tasks)


async def test_pool_cancelled_waiter_leaves_queue_without_taking_slot():
    p = WindowPool(lambda: 1)
    await p.acquire("A")
    t = asyncio.ensure_future(p.acquire("B"))
    t2 = asyncio.ensure_future(p.acquire("C"))
    await _settle()
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert p.snapshot()["queue"] == ["C"]
    p.release("A")
    await t2
    assert p.snapshot()["held"] == 1 and "B" not in p._held


async def test_pool_timeout_dequeues_and_raises():
    p = WindowPool(lambda: 1, lambda: 0.05)
    await p.acquire("A")
    with pytest.raises(PoolTimeout):
        await p.acquire("B")
    assert p.snapshot() == {"held": 1, "queued": 0, "capacity": 1, "queue": []}
    p.release("A")
    assert await p.acquire("C") and p.snapshot()["held"] == 1


async def test_pool_acquire_is_idempotent_and_release_unknown_is_safe():
    p = WindowPool(lambda: 1)
    assert await p.acquire("A") and await p.acquire("A")
    assert p.snapshot()["held"] == 1
    p.release("nobody")
    p.release("A")
    p.release("A")
    assert p.snapshot()["held"] == 0


async def test_pool_capacity_read_each_time():
    cap = [1]
    p = WindowPool(lambda: cap[0])
    await p.acquire("A")
    t = asyncio.ensure_future(p.acquire("B"))
    await _settle()
    assert not t.done()
    cap[0] = 2
    p.release("A")  # 有人释放时按新上限放行（上限每次现取，热改 runtime.toml 后下一次释放 / 申请就按新的算）
    await t
    assert p.snapshot()["held"] == 1 and p.snapshot()["capacity"] == 2


# ---------- 经 manager：关着不变，开着满了排队，关窗口还名额 ----------
class Rt:
    def __init__(self, hang=False):
        self.hang = hang

    async def save_state(self, path):
        pass

    async def close(self):
        if self.hang:
            raise RuntimeError("stuck")


def _e(name):
    return SimpleNamespace(runtime=Rt(), lock=asyncio.Lock(), profile="default", target="local", job_id=None, rt_id=None, task=SimpleNamespace(task_id=name, clipboard_supported=True))


async def test_manager_second_window_waits_until_first_is_closed(app, rt_conf):
    rt_conf(browser_pool__max_windows=1)
    mgr = mk(app, BrowserManager)
    a, b = _e("a"), _e("b")
    await mgr._pool_enter(a)
    tb = asyncio.ensure_future(mgr._pool_enter(b))
    await _settle()
    assert not tb.done() and app.runtime_env.window_pool.snapshot()["queued"] == 1
    await mgr.close_runtime(a)
    await asyncio.wait_for(tb, 2)
    assert app.runtime_env.window_pool.snapshot()["held"] == 1
    mgr._pool_leave(b)
    assert app.runtime_env.window_pool.snapshot()["held"] == 0


async def test_manager_queue_timeout_becomes_a_lease_error(app, rt_conf):
    rt_conf(browser_pool__max_windows=1, browser_pool__queue_timeout_s=0.05)
    mgr = mk(app, BrowserManager)
    await mgr._pool_enter(_e("a"))
    with pytest.raises(LeaseError) as ex:
        await mgr._pool_enter(_e("b"))
    assert ex.value.code == "pool_timeout" and "排队太久" in str(ex.value)
    assert app.runtime_env.window_pool.snapshot()["queued"] == 0


async def test_manager_stuck_close_keeps_runtime_and_slot(app, rt_conf):
    rt_conf(browser_pool__max_windows=1)
    mgr = mk(app, BrowserManager)
    a = _e("a")
    a.runtime = Rt(hang=True)
    await mgr._pool_enter(a)
    with pytest.raises(RuntimeError):
        await mgr.close_runtime(a)
    assert app.runtime_env.window_pool.snapshot()["held"] == 1
    assert a.runtime is not None and a.closing
    a.runtime = Rt()
    await mgr.close_runtime(a)
    assert app.runtime_env.window_pool.snapshot()["held"] == 0


async def test_manager_runtime_failure_returns_the_slot(app, rt_conf, monkeypatch):
    rt_conf(browser_pool__max_windows=1)
    monkeypatch.setattr(procs, "disk_low", lambda *a, **k: None)  # 测试机磁盘紧不该影响这条
    mgr = mk(app, BrowserManager)

    async def boom(*a, **k):
        raise RuntimeError("chromium failed")

    monkeypatch.setattr(mgr, "runtime_factory", boom)
    e = SimpleNamespace(runtime=None, profile="default", target="local", job_id=None, rt_id=None, lock=asyncio.Lock(),
                        task=SimpleNamespace(task_id="a", alive=True, steps=[], clipboard_supported=False))
    with pytest.raises(RuntimeError):
        await mgr.runtime(e)
    assert app.runtime_env.window_pool.snapshot()["held"] == 0
