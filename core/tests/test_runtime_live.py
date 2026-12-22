# M29：进程那本账转正 + 5 处出口的网络访问判断统一走一处。
# 覆盖：一次性命令不落盘 / 长驻落盘合并；启动编号只有一个；环境事件交给任务登记；任务取消名下进程 1 秒内不在；
# 4 处出口只由 netpolicy.is_public 判（私网段结论不变）。
# 全是假进程 / 假时钟（取消用例起一个真 sleep），不起浏览器、不碰网络。跑：uv run pytest tests/test_runtime_live.py
from __future__ import annotations

from pam.jobs.registry import MIRRORED, NO_DELEGATION, NO_PARENT, NO_SESSION, OWNER_FAMILIAR, SYSTEM_ORIGIN

import json
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
from runtime_support import ev_recent, ev_reset

from pam.tasking import bg_guard
from pam.guard import egress
from pam.tasking import lan_guard
from pam.model import model_sources
from pam.runtime import events, netpolicy
from pam.runtime.registry import KV_KEY, SAVE_GAP_S, proc_entry

NET172_21 = "172" + ".21"  # 被禁网段：只在这里拼出来当「结论必须不变」的测试地址，不创建、不路由任何东西


class FakeProc:
    def __init__(self, pid):
        self.pid = pid


# ---------- A1：内存为主，落盘合并 ----------
def test_200_one_shot_commands_never_touch_kv(app):
    env, reg = app.runtime_env, app.runtime_env.registry
    ids = []
    for i in range(200):
        item = {"proc_id": None, "started_at": time.time()}
        ids.append(env.cmd_spawned(item, FakeProc(50_000 + i)))
    assert all(ids) and len(reg.records()) == 200  # 内存里都在
    for rid in ids:
        env.release(rid, "exited")
    assert reg.writes == 0 and app.db.kv_get(KV_KEY) is None  # 一次性命令：一次库都没写


def test_long_lived_registrations_are_coalesced_to_one_write_per_second(app):
    reg = app.runtime_env.registry
    for i in range(200):
        reg.register("browser", "window", [proc_entry(60_000 + i, "xvfb", 1.0)])
    assert reg.writes <= 1 and reg._flush_wait is not None  # 第一条写了，其余合并给延迟补写
    reg.flush()
    assert reg.writes == 2 and len(json.loads(app.db.kv_get(KV_KEY))["records"]) == 200
    assert reg._flush_wait is None and SAVE_GAP_S == 1.0


def test_backgrounded_command_becomes_persistent(app):
    env, reg = app.runtime_env, app.runtime_env.registry
    item = {"proc_id": None, "started_at": time.time()}
    rid = env.cmd_spawned(item, FakeProc(70_001))
    reg.flush()
    assert app.db.kv_get(KV_KEY) is None
    item["proc_id"] = "proc_1"
    env.cmd_backgrounded(item)
    reg.flush()
    rec = json.loads(app.db.kv_get(KV_KEY))["records"][rid]
    assert rec["ref"] == "proc_1" and rec["persist"] is True


# ---------- A2：启动编号只有一个 ----------
def test_both_books_share_one_boot_id(app):
    assert app.boot_id and app.runtime_env.registry.boot_id == app.boot_id == app.job_manager.registry.boot_id


# ---------- A3：事件接到任务登记；任务终态释放环境 ----------
def test_lease_events_mark_the_job(app):
    ev_reset(app)
    reg = app.job_manager.registry
    j = reg.begin("loop_round", "g1", state="running", owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    assert events.emit(app, events.LEASE_LOST, j.job_id, "rt_x", reason="heartbeat_missed")
    assert j.reason_code == "lease.lost" and j.reason == "heartbeat_missed" and j.state == "running"  # 标原因，不改状态
    events.emit(app, events.LEASE_PAUSED, j.job_id, "rt_y", reason="disk_readonly")
    assert j.reason_code == "lease.paused"
    events.emit(app, events.ENV_NEEDS_USER, j.job_id, "rt_z")
    assert j.reason_code == "env.needs_user"
    assert [e["kind"] for e in ev_recent(app)] == ["lease.lost", "lease.paused", "env.needs_user"]
    assert events.emit(app, events.LEASE_LOST, "self", "rt_w") is not None and len(ev_recent(app)) == 3  # self 没有任务可通知


def _spawn_sleep() -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)


def test_cancelled_job_stops_its_processes_within_a_second(app):
    env = app.runtime_env
    j = app.job_manager.registry.begin("loop_round", "g_cancel", state="running", owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    p = _spawn_sleep()
    try:
        rid = env.cmd_spawned({"proc_id": None, "started_at": time.time()}, p, SimpleNamespace(job_id=j.job_id))
        assert rid and env.registry.get(rid)["owner"] == j.job_id
        t0 = time.monotonic()
        app.job_manager.registry.finish(j, "cancelled", "用户停止")
        while p.poll() is None and time.monotonic() - t0 < 3:
            time.sleep(0.02)
        assert p.poll() is not None and time.monotonic() - t0 <= 1.0
        deadline = time.monotonic() + 2
        while env.registry.get(rid) is not None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert env.registry.get(rid) is None  # 登记也释放了
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


def test_succeeded_job_leaves_background_processes_alone(app):
    env = app.runtime_env
    j = app.job_manager.registry.begin("loop_round", "g_ok", state="running", owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)
    p = _spawn_sleep()
    try:
        rid = env.cmd_spawned({"proc_id": None, "started_at": time.time()}, p, SimpleNamespace(job_id=j.job_id))
        app.job_manager.registry.finish(j, "succeeded")
        time.sleep(0.3)
        assert p.poll() is None and env.registry.get(rid) is not None  # 转后台的命令比发起它的回合活得久，跑完自己释放
    finally:
        p.kill()
        p.wait()


def test_release_owner_is_a_noop_when_registry_flag_is_off(app):
    assert app.runtime_env.release_owner("job_x", "cancelled") == []


# ---------- C1：4 处出口只剩 netpolicy.is_public 一份判断（M60 删了旧判断和对照、累计计数） ----------
SITES = {
    "egress": lambda h: not egress.is_local(h),
    "paid": lambda h: model_sources.is_paid(f"http://{h}/v1"),
    "bg": lambda h: not bg_guard._lan(h),
    "lan": lambda h: lan_guard.literal_local(h) is False,
}


def test_boundary_addresses_follow_the_single_rule():
    assert egress.is_local("224.0.0.1") is True  # 多播不是公网
    assert bg_guard._lan("x.home") is False  # .home 不在本机 / 内网名单里 → 按名字看是公网
    assert model_sources.is_paid("http://nas/v1") is False  # 单段名不是公网
    assert egress.is_local("2606:4700:4700::1111") is False  # 公网 IPv6


@pytest.mark.parametrize("host", [NET172_21 + ".0.5", "172.16.0.9", "172.31.255.1", "10.1.2.3", "192.168.1.1", "127.0.0.1", "8.8.8.8", "93.184.216.34"])
def test_private_net_answers_agree_across_the_four_exits(host):
    """被禁网段和其他私网段：4 处出口的结论都等于 netpolicy.is_public（规则保持现状；删旧判断前同一批地址的结论已逐个对照过一致）。"""
    want = netpolicy.is_public(host)
    assert {k: f(host) for k, f in SITES.items()} == {"egress": want, "paid": want, "bg": want, "lan": want}, host


def test_status_has_no_compare_ledger(app):
    from pam.runtime.env import RuntimeEnv

    env = RuntimeEnv(app)
    assert "netpolicy" not in env.status()


def test_observe_module_is_gone():
    with pytest.raises(ImportError):
        from pam.runtime import observe  # noqa: F401
