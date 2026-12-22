# 运行环境管理第二阶段补项：L2 心跳（连续两次没报判 lost）、L6（环境丢了 owner 收到事件、不反向改 owner）、N3（像素程序超时 < 窗口租约剩余）、
# L10（运行环境这一层写的东西都在数据目录里，卸载整个目录就清干净）、N5（缺限额壳时启动自检如实报）。
# 全是假进程表 / 假时钟，不起浏览器、不碰网络。跑：uv run pytest tests/test_runtime_lease.py
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
from runtime_support import ev_recent, ev_reset, rt_conf  # noqa: F401

from pam.base import design
from pam.conf import familiar_env
from pam.browser import manager as bmanager
from pam.browser import runtime as bruntime
from pam.browser.runtime import ActionRefused
from pam.runtime import pools, procinfo
from pam.runtime import vars as v


def reg(app, procs=None, owner="job1"):
    return app.runtime_env.registry.register("cmd", "command", procs if procs is not None else [{"pid": 4242, "role": "cmd", "start": 1000.0}], owner=owner)


# ---------- L2 ----------
def test_register_carries_lease_when_on(app):
    rec = app.runtime_env.registry.get(reg(app))
    assert rec["lease"]["heartbeat_s"] == 30.0 and rec["lease"]["expire_at"] is None and rec["lease"]["last_beat"] == rec["created_at"]


def test_two_missed_beats_mean_lost(app):
    ev_reset(app)
    r = app.runtime_env.registry
    rid = reg(app)
    t0 = r.get(rid)["lease"]["last_beat"]
    assert r.overdue(t0 + 59) == []  # 不到 2 × 30 秒
    assert [x["rt_id"] for x in r.overdue(t0 + 61)] == [rid]
    assert r.beat(rid, t0 + 50) and r.overdue(t0 + 61) == []  # 报过一次就重新计
    assert [x["rt_id"] for x in r.overdue(t0 + 111)] == [rid]


def test_tick_beats_for_live_processes_and_drops_dead_ones(app):
    ev_reset(app)
    env = app.runtime_env
    live, dead = reg(app, owner="job-live"), reg(app, [{"pid": 7, "role": "cmd", "start": 1.0}], owner="job-dead")
    t0 = env.registry.get(live)["created_at"]
    alive = lambda p: p == 4242  # noqa: E731
    assert env.lease_tick(now=t0 + 20, alive=alive) == []
    assert [x["rt_id"] for x in env.lease_tick(now=t0 + 65, alive=alive)] == [dead]
    assert env.registry.get(dead) is None and env.registry.get(live) is not None
    ev = ev_recent(app)[-1]
    assert ev["kind"] == "lease.lost" and ev["owner"] == "job-dead" and ev["rt_id"] == dead and ev["reason"] == "heartbeat_missed"
    audit = [json.loads(x) for x in env.registry.audit_path().read_text().splitlines()]
    assert any(a["event"] == "lost" and a.get("reason") == "heartbeat_missed" for a in audit)


def test_no_pids_to_check_counts_as_alive(app):
    rid = reg(app, [])
    t0 = app.runtime_env.registry.get(rid)["created_at"]
    for k in range(1, 10):
        assert app.runtime_env.lease_tick(now=t0 + 25 * k, alive=lambda p: False) == []
    assert app.runtime_env.registry.get(rid) is not None


def test_remote_env_reports_its_own_beats(app):
    env = app.runtime_env
    rid = reg(app, [{"pid": 7, "role": "phone", "start": None}], owner="phone-1")
    t0 = env.registry.get(rid)["created_at"]
    assert env.beat(rid) is True and env.beat("rt_nope") is False
    assert env.registry._beats[rid] >= t0 - 0.001  # created_at 按毫秒四舍五入，可能比紧接着的心跳时刻大不到 1 毫秒


def _alive_after(n: int):
    """前 n 次问「在不在」说不在（心跳那一轮不替它报），之后说在（判丢后要不要收）。"""
    calls = {"n": 0}

    def alive(p):
        calls["n"] += 1
        return calls["n"] > n

    return alive


def test_lost_but_process_still_there_is_only_logged_when_reap_is_off(app, caplog):
    env = app.runtime_env
    rid = reg(app, [{"pid": 4242, "role": "cmd", "start": 1000.0}])
    t0 = env.registry.get(rid)["created_at"]
    killed: list = []
    env.lease_tick(now=t0 + 100, alive=_alive_after(1), killer=lambda e, r: killed.append(e["pid"]) or True)
    assert killed == [] and env.registry.get(rid) is None
    assert any("没收" in r.message for r in caplog.records)


def test_reap_on_kills_only_the_one_whose_start_time_matches(app, rt_conf, monkeypatch):
    rt_conf("lease.reap")
    env = app.runtime_env
    rid = reg(app, [{"pid": 4242, "role": "cmd", "start": 1000.0}, {"pid": 4243, "role": "cmd", "start": 2000.0}])
    t0 = env.registry.get(rid)["created_at"]
    monkeypatch.setattr(procinfo, "start_of", lambda pid, timeout=5.0: {4242: 1000.5, 4243: 5555.0}[pid])  # 4243 起来时间对不上 = 不是登记的那个
    killed: list = []
    env.lease_tick(now=t0 + 100, alive=_alive_after(2), killer=lambda e, r: killed.append(e["pid"]) or True)
    assert killed == [4242] and env.registry.get(rid) is None


def test_previous_boot_records_are_left_to_reconcile(app):
    env = app.runtime_env
    rid = reg(app)
    env.registry._recs[rid]["boot_id"] = "old-boot"
    assert env.registry.overdue(10 ** 9) == []
    assert env.lease_tick(now=10 ** 9, alive=lambda p: False) == []


async def test_lease_loop_stops_with_stop_event(app):
    stop = asyncio.Event()
    t = app.job_manager.loop("lease_watch", lambda: asyncio.to_thread(app.runtime_env.lease_tick), every_s=app.runtime_env.lease_every,
                             first_delay_s=app.runtime_env.lease_every, stop=stop)
    await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(t, 2)


# ---------- L6：环境丢了 owner 收到事件，不反向改 owner ----------
def test_owner_only_gets_a_shadow_event_and_nothing_else_changes(app):
    ev_reset(app)
    env = app.runtime_env
    mine, other = reg(app, [{"pid": 7, "role": "cmd", "start": 1.0}], owner="job-a"), reg(app, owner="job-b")
    before = json.dumps(env.registry.get(other), sort_keys=True)
    t0 = env.registry.get(mine)["created_at"]
    env.lease_tick(now=t0 + 100, alive=lambda p: p == 4242)
    assert [(e["kind"], e["owner"]) for e in ev_recent(app)] == [("lease.lost", "job-a")]
    got = env.registry.get(other)
    assert json.dumps({k: got[k] for k in got if k not in ("updated_at",)}, sort_keys=True) == json.dumps({k: json.loads(before)[k] for k in json.loads(before) if k not in ("updated_at",)}, sort_keys=True)


def test_stopping_an_env_releases_the_record(app):
    """owner 被停 → 环境释放：命令 / 浏览器窗口的停止路径最后都走 release（browser_closed / browser_killed / procs 的 done 回调）。"""
    env = app.runtime_env
    rid = reg(app)
    assert env.registry.release(rid, "owner_stopped") is True and env.registry.get(rid) is None


# ---------- N3：像素程序超时 ----------
def test_program_timeout_stays_inside_the_lease():
    assert bruntime.program_timeout_ms(20000, 600.0) == 20000
    assert bruntime.program_timeout_ms(20000, 12.0) == 7000  # 12 - 5 秒余量
    assert bruntime.program_timeout_ms(20000, None) == 20000  # 不知道租约（没挂 lease_left）：只按上限
    assert bruntime.program_timeout_ms(999999, 10 ** 6) == design.policy("tools").get("browser.program_timeout_max_ms", 60000)
    with pytest.raises(ActionRefused) as ei:
        bruntime.program_timeout_ms(20000, 4.0)
    assert ei.value.reason == "lease_ending"


async def test_program_timeout_tracks_the_runtime_lease(app, tmp_path):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from PIL import Image
    from pam.browser import get_manager
    from pam.browser.lease import BrowserTask
    from test_browser import Clock, FakeRuntime

    manager = get_manager(app)
    manager.runtime_factory = FakeRuntime.start
    clock = Clock()
    task = BrowserTask(task_id="browser-task:lease-test", session_id="main", title="租约", clock=clock, lease_ttl_s=12)
    entry = bmanager.Entry(task=task, parent_session_id="main")
    manager.entries[task.task_id] = entry
    try:
        runtime = await manager.runtime(entry)
        assert runtime.lease_left() == 12
        clock.t += 8
        assert runtime.lease_left() == 4
        # 余量不足时真实 act_program 在启动程序前拒绝。
        with pytest.raises(ActionRefused) as exc:
            await bruntime.BrowserRuntime.act_program(runtime, None, "frame => ({done: true})")
        assert exc.value.reason == "lease_ending"
        task.touch()
        assert runtime.lease_left() == 12
        shot = tmp_path / "frame.png"
        Image.new("RGB", (1, 1)).save(shot)
        page = SimpleNamespace(evaluate=AsyncMock(side_effect=[None, {"done": True, "steps": []}]))
        runner = SimpleNamespace(new_page=AsyncMock(return_value=page), close=AsyncMock())
        runtime.browser = SimpleNamespace(new_context=AsyncMock(return_value=runner))
        runtime.screenshot = AsyncMock(return_value={"path": str(shot)})
        result = await bruntime.BrowserRuntime.act_program(runtime, None, "frame => ({done: true})", timeout_ms=20000)
        assert result == {"frames": 1, "steps": 0, "done": True}
        _, remaining_ms = page.evaluate.call_args.args[1]
        assert 0 < remaining_ms <= 7000  # 12 秒租约扣掉 5 秒余量，没有用请求的 20 秒
        runner.close.assert_awaited_once()
    finally:
        await manager.shutdown()
    pol = design.policy("tools")
    assert pol.get("browser.program_timeout_max_ms", 0) == 60000 and pol.get("browser.program_lease_margin_s", 0.0) == 5.0


# ---------- L10：安装 / 卸载对称 ----------
def test_runtime_layer_writes_only_under_the_data_dir(app):
    """登记表在 kv（库在数据目录）、流水在 <数据目录>/runtime/、配置写 familiar.env：卸载整个数据目录就都没了，不在别处留东西。"""
    dd = Path(app.cfg.data_dir).resolve()
    rid = reg(app)
    app.runtime_env.registry.release(rid, "x")
    familiar_env.update(dd, {"PAM_BROWSER_MEMORY_MAX": "4G"})
    paths = [app.runtime_env.registry.audit_path(), familiar_env.path(dd)]
    for p in paths:
        assert p.exists() and p.resolve().is_relative_to(dd), p
    assert Path(app.db.path).resolve().is_relative_to(dd) if hasattr(app.db, "path") else True
    # 运行环境这一层没有第二个落盘位置：源码里写文件的点只有登记流水、familiar.env 迁移和策略覆盖
    src = Path(v.__file__).parent
    writers = {p.name for p in src.glob("*.py") if re.search(r"\.write_text\(|\.write\(|open\([^)]*[\"']a|\.mkdir\(", p.read_text(encoding="utf-8"))}
    assert writers <= {"registry.py", "vars.py", "reconcile.py", "core_lock.py", "freeze.py", "procs.py"}, writers  # reconcile 只在用户点「清残留」时删，不写


# ---------- N5：缺限额壳时启动自检如实报 ----------
def test_missing_limit_shell_is_reported_not_silent():
    eff = pools.effective_limits({"memory_max": "2G", "cpu_quota": "100%", "tasks_max": "256"}, "cmd", platform="linux", which=lambda n: None, env={})
    bad = pools.not_effective(eff)
    assert len(bad) == 3 and all("systemd" in b or "限额" in b for b in bad), bad


@pytest.mark.real_edition
def test_edition_switch_reads_unrestricted_policy(monkeypatch):
    from pam.browser import edition
    from pam.conf import edition as edition_switch

    assert design.policy("tools").get("browser.human_verification_only", True) is False
    assert edition.human_verification_only() is True  # 包内默认：正式版行为
    monkeypatch.setattr(edition_switch, "unrestricted", lambda: True)
    assert edition.human_verification_only() is False
