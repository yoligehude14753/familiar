# 运行环境管理步 3：重启对账（设计文档 §4.6、§10 L3 / L4 / L5）。
# 规则：登记过且起来时间对得上 → 才可能自动收（还要 reap 开关开着）；对不上 → 绝不动；没登记的 → 只报告。
# 大部分用造出来的进程表（procinfo.Row）和假 killer；两条真进程用例只起本机 sleep，不碰网络、不起沙箱。
# 跑：uv run pytest tests/test_runtime_reconcile.py
from __future__ import annotations

import os
import subprocess
import time

import pytest
from runtime_support import ev_recent, ev_reset, rt_conf  # noqa: F401

from pam.browser import runtime as br
from pam.entry.rpc import Rpc
from pam.runtime import events, procinfo, reconcile
from pam.runtime.registry import Registry, proc_entry

NOW = 1_000_000.0
ME = os.getpid()


def _prev(app, *recs):
    """往「上个进程」的登记里写记录（另一个 boot_id）；写完让当前进程的登记重新从 kv 读。"""
    old = Registry(app, boot_id="boot_previous")
    ids = [old.register(*r[:3], **r[3]) for r in recs]
    old.flush()
    app.runtime_env.registry._recs = None
    return ids


def _cmd(pid, start, owner="self", **kw):
    return ("cmd", "exec", [proc_entry(pid, "cmd", start, pgid=pid)], {"owner": owner, **kw})


def _rows(*extra):
    return [procinfo.Row(1, 0, NOW - 9e5, "/sbin/init"), procinfo.Row(ME, 1, NOW - 100, "python -m pytest"), *extra]


class Killer:
    def __init__(self, ok=True):
        self.calls, self.ok = [], ok

    def __call__(self, entry, rec):
        self.calls.append(entry["pid"])
        return self.ok


def _run(app, rows, reap=False, killer=None, **kw):
    return reconcile.run(app.runtime_env, reap=reap, rows=rows, killer=killer, own_pid=ME, now=NOW, tmp=kw.pop("tmp", "/nonexistent"), x11_dir=kw.pop("x11", "/nonexistent"), **kw)


def _ids(app):
    return {r["rt_id"] for r in app.runtime_env.registry.records()}


def _audit_events(app):
    import json

    p = app.runtime_env.registry.audit_path()
    return [json.loads(x)["event"] for x in p.read_text().splitlines()] if p.exists() else []


# ---------- L3：登记过且起来时间对得上 ----------
def test_matching_orphan_is_only_reported_when_reap_off(app):
    (rid,) = _prev(app, _cmd(500, NOW - 3000))
    k = Killer()
    rep = _run(app, _rows(procinfo.Row(500, 1, NOW - 3001, "sleep 99")), reap=False, killer=k)
    assert [o["rt_id"] for o in rep["orphans"]] == [rid] and rep["orphans"][0]["matched"] == [500]
    assert rep["reaped"] == [] and k.calls == [] and rid in _ids(app)  # 只报告：没动进程、登记原样留着


def test_matching_orphan_is_reaped_when_reap_on_and_audited(app):
    (rid,) = _prev(app, _cmd(500, NOW - 3000, owner="job_1"))
    k = Killer()
    rep = _run(app, _rows(procinfo.Row(500, 1, NOW - 3002, "sleep 99")), reap=True, killer=k)
    assert k.calls == [500] and rep["reaped"][0]["killed"] == [500] and rid not in _ids(app) and rep["orphans"] == []
    assert "reaped" in _audit_events(app)


def test_reap_refused_by_killer_is_not_reported_as_reaped(app):
    (rid,) = _prev(app, _cmd(500, NOW - 3000))
    rep = _run(app, _rows(procinfo.Row(500, 1, NOW - 3000, "x")), reap=True, killer=Killer(ok=False))
    assert rep["reaped"] == [] and rep["orphans"][0]["reason"] == "reap_refused" and rid in _ids(app)


def test_browser_record_reaps_only_matching_entries(app):
    procs = [proc_entry(600, "xvfb", NOW - 900), proc_entry(601, "x11vnc", NOW - 900), proc_entry(602, "websockify", NOW - 900)]
    _prev(app, ("browser", "window", procs, {"ref": "t1"}))
    k = Killer()
    rows = _rows(procinfo.Row(600, 1, NOW - 899, "Xvfb :90"), procinfo.Row(601, 1, NOW - 5000, "unrelated reused pid"))  # 602 已不在，601 被复用
    rep = _run(app, rows, reap=True, killer=k)
    assert k.calls == [600] and rep["reaped"][0]["killed"] == [600]


# ---------- L4：起来时间对不上 → 不动 ----------
def test_start_time_mismatch_is_never_touched_even_with_reap(app):
    (rid,) = _prev(app, _cmd(700, NOW - 3000))
    k = Killer()
    rep = _run(app, _rows(procinfo.Row(700, 1, NOW - 10, "someone elses process")), reap=True, killer=k)
    assert k.calls == [] and rep["reaped"] == [] and [s["rt_id"] for s in rep["stale"]] == [rid]
    assert rid not in _ids(app) and "stale" in _audit_events(app)  # 登记失效：记一条、拿掉，不再每次重复报


def test_missing_start_time_is_not_enough_to_kill(app):
    _prev(app, ("cmd", "exec", [proc_entry(710, "cmd", None)], {}))
    k = Killer()
    rep = _run(app, _rows(procinfo.Row(710, 1, NOW - 10, "x")), reap=True, killer=k)
    assert k.calls == [] and rep["unverifiable"][0]["reason"] == "no_start_time"


def test_never_touches_self_or_ancestors(app):
    _prev(app, _cmd(ME, NOW - 100), _cmd(1, NOW - 9e5))
    k = Killer()
    rep = _run(app, _rows(), reap=True, killer=k)
    assert k.calls == [] and len(rep["stale"]) == 2


def test_current_boot_records_are_left_alone(app):
    rid = app.runtime_env.registry.register(*_cmd(800, NOW - 50)[:3], **_cmd(800, NOW - 50)[3])
    k = Killer()
    rep = _run(app, _rows(procinfo.Row(800, ME, NOW - 50, "sleep")), reap=True, killer=k)
    assert k.calls == [] and rid in _ids(app) and not any(rep[x] for x in ("orphans", "reaped", "lost", "stale"))


def test_no_process_table_means_no_decisions(app):
    (rid,) = _prev(app, _cmd(900, NOW - 50))
    k = Killer()
    rep = _run(app, [], reap=True, killer=k)
    assert rep["ps_available"] is False and k.calls == [] and rid in _ids(app) and rep["unverifiable"][0]["reason"] == "ps_unavailable"


# ---------- 已丢失 ----------
def test_lost_record_is_dropped_and_owner_gets_event(app):
    ev_reset(app)
    ra, rb = _prev(app, _cmd(910, NOW - 50, owner="job_9"), _cmd(911, NOW - 50, owner="self"))
    rep = _run(app, _rows())
    assert {x["rt_id"] for x in rep["lost"]} == {ra, rb} and not _ids(app)
    evs = ev_recent(app)
    assert [(e["kind"], e["owner"], e["rt_id"]) for e in evs] == [("lease.lost", "job_9", ra)]  # self 不通知；owner 状态不由我们改


def test_events_reject_unknown_kind(app):
    ev_reset(app)
    assert events.emit(app, events.ENV_NEEDS_USER, owner="j", reason="disk_low")["reason"] == "disk_low"
    with pytest.raises(ValueError):
        events.emit(app, "lease.whatever")
    assert set(events.KINDS) == {"lease.lost", "lease.paused", "env.needs_user"}


# ---------- L5：系统里有、没登记 → 只报告 ----------
def test_unregistered_leftovers_are_reported_never_touched(app):
    d, v, w = br.DISPLAY_BASE + 1, br.VNC_BASE + 1, br.WS_BASE + 1
    rows = _rows(procinfo.Row(1001, 1, NOW - 4000, f"Xvfb :{d} -screen 0 1x1x24"),
                 procinfo.Row(1002, 1, NOW - 4000, f"x11vnc -display :{d} -rfbport {v} -localhost"),
                 procinfo.Row(1003, 1, NOW - 4000, f"python3 /usr/bin/websockify 127.0.0.1:{w} 127.0.0.1:{v}"),
                 procinfo.Row(1004, 2000, NOW - 4000, f"Xvfb :{d + 1} -screen 0 1x1x24"),  # 父进程是别的活进程（可能是测试 Familiar）
                 procinfo.Row(2000, 1, NOW - 9000, "python -m pam.entry.gateway"),
                 procinfo.Row(1005, 1, NOW - 4000, f"Xvfb :{br.DISPLAY_BASE + 500} -screen 0"),  # 不在我们的显示号范围：用户自己的 Xvfb
                 procinfo.Row(1006, 1, NOW - 4000, "x11vnc -display :0 -rfbport 5900"),  # 用户自己的 VNC
                 procinfo.Row(1007, ME, NOW - 40, f"Xvfb :{d + 2} -screen 0"))  # 本次自己起的、只是没登记
    k = Killer()
    rep = _run(app, rows, reap=True, killer=k)
    found = {r["pid"]: r for r in rep["residue"]}
    assert set(found) == {1001, 1002, 1003, 1004}
    assert found[1001]["likely_orphan"] and not found[1004]["likely_orphan"] and found[1001]["role"] == "xvfb"
    assert rep["own_unregistered"] == 1 and k.calls == []  # 残留永远只报告：reap 开着也不动
    assert all("command" not in r for r in rep["residue"])


def test_registered_processes_and_their_descendants_are_not_residue(app):
    d = br.DISPLAY_BASE + 3
    app.runtime_env.registry.register("browser", "window", [proc_entry(1100, "xvfb", NOW - 100)], ref="t")
    rows = _rows(procinfo.Row(1100, 1, NOW - 100, f"Xvfb :{d} -screen 0"), procinfo.Row(1101, 1100, NOW - 99, "python -m pam.browser.xclip"))
    assert _run(app, rows)["residue"] == []


def test_residue_files_reported_only_when_old_and_unused(app, tmp_path):
    x11 = tmp_path / "x11"
    x11.mkdir()
    d = br.DISPLAY_BASE + 4

    def mk(path, age, dir_=False):
        path.mkdir() if dir_ else path.write_text("x")
        os.utime(path, (NOW - age, NOW - age))
        return str(path)

    old, fresh, used, reg = (mk(tmp_path / f"playwright_chromiumdev_profile-{n}", a, True) for n, a in (("old", 5000), ("new", 5), ("used", 5000), ("reg", 5000)))
    pw = mk(tmp_path / "pam-vncpw-aaa", 5000)
    mk(tmp_path / "pam-vncpw-fresh", 5)
    sock_old, sock_live = mk(x11 / f"X{d}", 5000), mk(x11 / f"X{d + 1}", 5000)
    mk(x11 / f"X{br.DISPLAY_BASE + 900}", 5000)  # 不在我们的范围
    app.runtime_env.registry.register("browser", "window", [proc_entry(1200, "xvfb", NOW - 100)], handles={"profile_dirs": [reg]})
    rows = _rows(procinfo.Row(1200, ME, NOW - 100, "Xvfb :1"), procinfo.Row(1201, 1, NOW - 100, f"chrome --user-data-dir={used}"),
                 procinfo.Row(1202, 1, NOW - 100, f"Xvfb :{d + 1} -screen 0"))
    rep = _run(app, rows, tmp=tmp_path, x11=x11)
    paths = {r["path"] for r in rep["residue"] if "path" in r}
    assert paths == {old, pw, sock_old}
    assert all(os.path.exists(p) for p in (old, fresh, used, reg, pw, sock_old, sock_live))  # 只报告，一个文件也没删


# ---------- 入口：boot / RPC / 开关 ----------
def test_boot_never_raises(app, monkeypatch):
    _prev(app, _cmd(1300, NOW - 5))
    monkeypatch.setattr(procinfo, "snapshot", lambda timeout=5.0: (_ for _ in ()).throw(RuntimeError("ps exploded")))
    assert app.runtime_env.boot() is None  # 对账坏了不挡启动


def test_boot_reports_and_remembers_last_report(app, monkeypatch):
    _prev(app, _cmd(1301, NOW - 5))
    monkeypatch.setattr(procinfo, "snapshot", lambda timeout=5.0: _rows())
    rep = app.runtime_env.boot()
    assert rep and len(rep["lost"]) == 1 and app.job_manager.report.part("runtime") is rep and rep["reap"] is True


def test_reap_follows_the_switch_and_the_request(app, rt_conf, monkeypatch):
    seen = []
    monkeypatch.setattr(reconcile, "run", lambda env, reap=False, **k: seen.append(reap) or {"orphans": [], "residue": [], "reaped": []})
    app.runtime_env.reconcile(reap=True)
    app.runtime_env.reconcile()
    app.runtime_env.reconcile(reap=False)
    assert seen == [True, True, False]  # 开关默认开：不说话也收，明说不收就不收
    seen.clear()
    rt_conf(reconcile__reap=False)
    app.runtime_env.reconcile(reap=True)
    app.runtime_env.reconcile()
    assert seen == [False, False]  # 开关关了：请求也不收


async def test_rpc_status_and_reconcile(app, rt_conf, monkeypatch):
    monkeypatch.setattr(procinfo, "snapshot", lambda timeout=5.0: _rows())
    rpc = Rpc(app, background=lambda c: None)
    st = await rpc.call("runtime.status", {})
    assert st["records"] == [] and "flags" not in st
    rt_conf(reconcile__reap=False)
    (rid,) = _prev(app, _cmd(1400, NOW - 5))
    out = await rpc.call("runtime.reconcile", {"reap": True})  # reap 开关关着：请求也不收
    assert out["enabled"] is True and out["reap"] is False and [x["rt_id"] for x in out["lost"]] == [rid]
    st = await rpc.call("runtime.status", {})
    assert st["last_reconcile"]["boot_id"] == app.runtime_env.registry.boot_id


# ---------- 真进程（只起本机 sleep） ----------
def _sleeper():
    return subprocess.Popen(["sleep", "120"], start_new_session=True)


def test_real_orphan_with_matching_start_is_reaped_and_reused_pid_survives(app, rt_conf):
    rt_conf("reconcile.reap")
    mine, other = _sleeper(), _sleeper()
    try:
        _prev(app, _cmd(mine.pid, time.time()), _cmd(other.pid, time.time() - 7200))  # 第二条：登记的起来时间和这个 pid 现在对不上（pid 被复用）
        rep = app.runtime_env.reconcile(reap=True)
        assert [r["killed"] for r in rep["reaped"]] == [[mine.pid]]
        mine.wait(timeout=10)
        assert other.poll() is None  # 对不上的绝不动
        assert [s["pids"] for s in rep["stale"]] == [[other.pid]]
    finally:
        for p in (mine, other):
            if p.poll() is None:
                p.kill()
            p.wait(timeout=10)


def test_real_orphan_only_reported_when_reap_switch_off(app, rt_conf):
    rt_conf(reconcile__reap=False)
    p = _sleeper()
    try:
        _prev(app, _cmd(p.pid, time.time()))
        rep = app.runtime_env.reconcile(reap=True)
        assert [o["matched"] for o in rep["orphans"]] == [[p.pid]] and rep["reaped"] == []
        assert p.poll() is None
    finally:
        p.kill()
        p.wait(timeout=10)
