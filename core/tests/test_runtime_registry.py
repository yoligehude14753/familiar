# 运行环境管理步 2：登记（影子）。设计文档 §9 步 2、§10 L1 / L8。
# 登记只写不读；开关 runtime.registry 关着时一次 kv 也不写（行为与现状一致）；登记坏了绝不影响命令和窗口。
# 全部用假进程 / 假窗口（真 sleep / echo 只在本机起一个），不起 Chromium、不碰网络。跑：uv run pytest tests/test_runtime_registry.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio
import json
import os
import sys
import time
from types import SimpleNamespace

import pytest

from conftest import mk
from pam.runtime import procs
from pam.browser import runtime as runtime_mod
from pam.browser.manager import BrowserManager
from pam.browser.xclip import XClipboard
from pam.runtime import procinfo, registry as reg_mod
from pam.runtime.registry import KV_KEY, Registry, proc_entry


def _doc(app) -> dict:
    app.runtime_env.registry.flush()  # 落盘合并到每秒一次：读之前把没写的补上
    raw = app.db.kv_get(KV_KEY)
    return json.loads(raw)["records"] if raw else {}


def _audit(app) -> list[dict]:
    p = app.runtime_env.registry.audit_path()
    return [json.loads(x) for x in p.read_text().splitlines()] if p and p.exists() else []


# ---------- procinfo ----------
def test_parse_etime_and_ps():
    assert procinfo.parse_etime("00:05") == 5
    assert procinfo.parse_etime("01:02:03") == 3723
    assert procinfo.parse_etime("2-01:00:00") == 2 * 86400 + 3600
    assert procinfo.parse_etime("junk") is None
    rows = procinfo.parse_ps("  10     1   01:00 /sbin/launchd\n  11    10   00:10 Xvfb :90 -screen 0 1x1x24\nbad line\n  12 11 xx foo\n", now=1000.0)
    assert [(r.pid, r.ppid) for r in rows] == [(10, 1), (11, 10), (12, 11)]
    assert rows[1].start == 990.0 and rows[2].start is None
    assert rows[1].role == "xvfb"


@pytest.mark.parametrize("cmd,role", [
    ("Xvfb :90 -screen 0 1280x800x24 -nolisten tcp", "xvfb"),
    ("/usr/bin/x11vnc -display :90 -rfbport 5990", "x11vnc"),
    ("python3 /usr/bin/websockify 127.0.0.1:6990 127.0.0.1:5990", "websockify"),
    ("/usr/bin/python3 -m pam.browser.xclip", "xclip"),
    ("/x/chrome-linux/chrome --user-data-dir=/tmp/playwright_chromiumdev_profile-abc", "chromium"),
    ("bash -c ls", "other"),
])
def test_role_of(cmd, role):
    assert procinfo.role_of(cmd) == role


def test_same_start_needs_both_and_tolerance():
    assert procinfo.same_start(100.0, 103.0)
    assert not procinfo.same_start(100.0, 106.0)
    assert not procinfo.same_start(None, 100.0) and not procinfo.same_start(100.0, None)


def test_descendants_and_ancestors():
    rows = [procinfo.Row(1, 0, 0, "init"), procinfo.Row(2, 1, 0, "core"), procinfo.Row(3, 2, 0, "a"), procinfo.Row(4, 3, 0, "b"), procinfo.Row(5, 1, 0, "other")]
    assert {r.pid for r in procinfo.descendants(rows, 2)} == {3, 4}
    assert procinfo.ancestors(rows, 4) == {4, 3, 2, 1}


def test_profile_dir_parsed_from_args():
    r = procinfo.Row(9, 1, 0, "chrome --headless --user-data-dir=/tmp/playwright_chromiumdev_profile-x --foo")
    assert r.profile_dir == "/tmp/playwright_chromiumdev_profile-x"


# ---------- L1：登记表 ----------
def test_registry_lifecycle_and_audit_has_no_content(app):
    r = app.runtime_env.registry
    rid = r.register("browser", "window", [proc_entry(10, "xvfb", 5.0)], owner="job_1", ref="task_9", handles={"display": ":90"})
    assert rid and _doc(app)[rid]["handles"]["display"] == ":90" and _doc(app)[rid]["owner"] == "job_1"
    r.add_procs(rid, [proc_entry(11, "xclip", 6.0), proc_entry(10, "xvfb", 5.5)])
    assert {e["pid"]: e["start"] for e in _doc(app)[rid]["handles"]["procs"]} == {10: 5.5, 11: 6.0}
    r.set_state(rid, "stopping", reason="x")
    assert _doc(app)[rid]["state"] == "stopping"
    assert r.release(rid, "closed") and rid not in _doc(app) and not r.release(rid)
    events = [a["event"] for a in _audit(app)]
    assert events == ["registered", "procs_added", "state", "released"]
    assert all(a["boot_id"] == r.boot_id for a in _audit(app))
    assert "xclip" not in json.dumps(_audit(app)[0])  # 流水只带元数据 + pid，不带内容


def test_registry_survives_reload_and_new_boot_id(app):
    rid = app.runtime_env.registry.register("cmd", "exec", [proc_entry(1, "cmd", 1.0)])
    app.runtime_env.registry.flush()
    fresh = Registry(app, boot_id="boot_next")  # 下一次启动
    assert fresh.boot_id != app.runtime_env.registry.boot_id
    rec = fresh.get(rid)
    assert rec and rec["boot_id"] == app.runtime_env.registry.boot_id != fresh.boot_id  # 对账靠这个认「上次留下的」


def test_registry_never_raises(app, monkeypatch):

    def boom(*a, **k):
        raise RuntimeError("db gone")

    monkeypatch.setattr(app.db, "kv_set", boom)
    r = app.runtime_env.registry
    assert r.register("cmd", "exec", [proc_entry(1, "cmd", 1.0)])  # 写库失败不抛；登记留在内存、保持待写，稍后重试（不再返回 None 丢掉它）
    assert r._dirty is True
    r.set_state("rt_x", "stopping")
    r.add_procs("rt_x", [])
    assert r.release("rt_x") is False


def test_corrupt_document_reads_as_empty(app):
    app.db.kv_set(KV_KEY, "{not json")
    assert Registry(app).records() == []


def test_registry_is_bounded_and_evicts_previous_boot_first(app, monkeypatch):
    monkeypatch.setattr(reg_mod, "MAX_RECORDS", 3)
    old = Registry(app, boot_id="boot_old")
    for i in range(3):
        old.register("cmd", "exec", [proc_entry(100 + i, "cmd", 1.0)])
    old.flush()  # 落盘合并到每秒一次：另一个对象要读之前补写
    new = Registry(app, boot_id="boot_new")
    cur = [new.register("cmd", "exec", [proc_entry(200 + i, "cmd", 1.0)]) for i in range(2)]
    new.flush()
    pids = {e["pid"] for rec in new.records() for e in rec["handles"]["procs"]}
    assert len(new.records()) == 3 and {200, 201} <= pids  # 这个进程自己的记录不被挤掉
    assert all(c in {r["rt_id"] for r in new.records()} for c in cur)


# ---------- 命令 ----------
async def test_foreground_cmd_registered_then_released_without_content(app):
    await app.procs.run("main", "echo SECRET_MARKER_8842")
    await asyncio.sleep(0.05)
    assert _doc(app) == {}
    ev = _audit(app)
    assert [a["event"] for a in ev] == ["registered", "released"] and ev[0]["profile"] == "cmd" and ev[1]["reason"] == "exited"
    assert "SECRET_MARKER_8842" not in app.runtime_env.registry.audit_path().read_text()


async def test_background_cmd_stays_registered_with_pid_and_start_until_done(app):
    app.cfg.tool_timeout_s = procs.FG_MARGIN_S + 1
    t0 = time.time()
    out = await app.procs.run("main", "sleep 2; echo done", ".", yield_ms=300_000)
    assert out["status"] == "running_in_background"
    (rid, rec), = _doc(app).items()
    (p,) = rec["handles"]["procs"]
    assert p["pid"] == out["pid"] and p["role"] == "cmd" and p["pgid"] == out["pid"] and t0 - 1 <= p["start"] <= time.time()
    assert rec["profile"] == "cmd" and rec["kind"] == "exec" and rec["owner"] == "self" and rec["state"] == "running"
    assert app.procs.items[out["proc_id"]]["rt_id"] == rid
    await asyncio.wait_for(app.procs.items[out["proc_id"]]["task"], 10)
    await asyncio.sleep(0.05)
    assert _doc(app) == {}


async def test_cmd_owner_is_job_id_when_given(app):
    from pam.base.tool_api import ToolContext

    app.cfg.tool_timeout_s = procs.FG_MARGIN_S + 1
    out = await app.procs.run("main", "sleep 1", ".", yield_ms=300_000, ctx=ToolContext(session_id="main", job_id="job_77", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL))
    assert next(iter(_doc(app).values()))["owner"] == "job_77"
    await asyncio.wait_for(app.procs.items[out["proc_id"]]["task"], 10)


async def test_shutdown_releases_registration_of_killed_background_cmd(app):
    app.cfg.tool_timeout_s = procs.FG_MARGIN_S + 1
    app.agent.recovery.handoff_ready = lambda sid: None
    await app.procs.run("main", "sleep 30", ".", yield_ms=300_000)
    assert len(_doc(app)) == 1
    assert app.procs.shutdown() == 1
    assert _doc(app) == {}
    assert _audit(app)[-1]["reason"] == "shutdown"


# ---------- 工作流脚本进程 ----------
async def test_workflow_child_registered_as_cmd_profile(app):
    proc = await asyncio.create_subprocess_exec(sys.executable, "-c", "pass")
    rid = app.runtime_env.workflow_spawned("run_1", proc, "main")
    rec = _doc(app)[rid]
    assert rec["profile"] == "cmd" and rec["kind"] == "workflow" and rec["ref"] == "run_1" and rec["handles"]["procs"][0]["pid"] == proc.pid
    await proc.wait()


# ---------- 浏览器 ----------
class FakeRt:
    def __init__(self, handles: dict, close_exc: BaseException | None = None):
        self.task_id, self._h, self._exc = "t1", handles, close_exc
        self.on_aux_spawn = None

    def proc_handles(self):
        return self._h

    async def save_state(self, path):
        pass

    async def close(self):
        if self._exc:
            raise self._exc


def _entry(rt=None, target="local", job_id=None):
    return SimpleNamespace(runtime=rt, lock=asyncio.Lock(), profile="default", target=target, job_id=job_id, rt_id=None,
                           task=SimpleNamespace(task_id="t1", clipboard_supported=True))


async def test_browser_registered_with_display_driver_children_and_profile_dir(app, monkeypatch):
    rows = [procinfo.Row(9001, 1, 500.0, "node playwright/driver/node cli.js run-driver"),
            procinfo.Row(9002, 9001, 501.0, "bwrap --die-with-parent chrome --user-data-dir=/tmp/playwright_chromiumdev_profile-q"),
            procinfo.Row(9003, 9002, 502.0, "chrome --type=renderer")]
    monkeypatch.setattr(procinfo, "snapshot", lambda timeout=5.0: rows)
    h = {"procs": [{"pid": 8001, "role": "xvfb", "start": 400.0}, {"pid": 8002, "role": "x11vnc", "start": 401.0}], "driver_pid": 9001,
         "display": ":90", "slot": 0, "vnc_port": 5990, "ws_port": 6990}
    e, rt = _entry(), FakeRt(h)
    rid = await app.runtime_env.browser_started(e, rt)
    rec = _doc(app)[rid]
    assert e.rt_id == rid and rec["profile"] == "browser" and rec["ref"] == "t1" and rec["handles"]["display"] == ":90" and rec["handles"]["ws_port"] == 6990
    by = {p["pid"]: p for p in rec["handles"]["procs"]}
    assert set(by) == {8001, 8002, 9001, 9002}  # 只登记 driver 的直接子进程，渲染进程在它们下面，杀进程树时带走
    assert by[9001]["role"] == "driver" and by[9001]["start"] == 500.0 and by[8001]["start"] == 400.0
    assert rec["handles"]["profile_dirs"] == ["/tmp/playwright_chromiumdev_profile-q"]
    # 用到才起的剪贴板助手：挂了回调，起来时补进同一条记录
    rt.on_aux_spawn(8100, "xclip", 600.0)
    assert 8100 in {p["pid"] for p in _doc(app)[rid]["handles"]["procs"]}


async def test_browser_not_registered_for_phone_or_no_handles(app):
    assert await app.runtime_env.browser_started(_entry(target="phone"), FakeRt({"procs": []})) is None
    assert await app.runtime_env.browser_started(_entry(), object()) is None
    assert _doc(app) == {}


async def test_browser_close_releases_but_stuck_close_stays_stopping(app, monkeypatch):
    monkeypatch.setattr(procinfo, "snapshot", lambda timeout=5.0: [])
    mgr = mk(app, BrowserManager)
    ok = _entry(FakeRt({"procs": [{"pid": 7001, "role": "xvfb", "start": 1.0}]}))
    await app.runtime_env.browser_started(ok, ok.runtime)
    await mgr.close_runtime(ok)
    assert _doc(app) == {} and ok.rt_id is None
    stuck = _entry(FakeRt({"procs": [{"pid": 7002, "role": "xvfb", "start": 1.0}]}, close_exc=asyncio.CancelledError()))
    await app.runtime_env.browser_started(stuck, stuck.runtime)
    with pytest.raises(asyncio.CancelledError):
        await mgr.close_runtime(stuck)
    (rec,) = _doc(app).values()
    assert rec["state"] == "stopping" and stuck.rt_id == rec["rt_id"]  # 关不干净：留着，不当没事（C10）
    app.runtime_env.browser_killed(stuck)
    assert _doc(app)[stuck.rt_id]["state"] == "stopping"
    stuck.runtime._exc = None
    await mgr.close_runtime(stuck)
    assert _doc(app) == {}


async def test_browser_close_with_plain_entries_registers_nothing(app):
    mgr = mk(app, BrowserManager)
    e = SimpleNamespace(runtime=FakeRt({"procs": []}), lock=asyncio.Lock(), profile="default", task=SimpleNamespace(clipboard_supported=True))  # 老测试用的最简 entry
    await mgr.close_runtime(e)
    assert e.runtime is None and app.db.kv_get(KV_KEY) is None


# ---------- BrowserRuntime / Display / XClipboard 的挂点 ----------
class P:
    def __init__(self, pid, rc=None):
        self.pid, self.returncode = pid, rc


def test_display_stamps_spawn_time_and_proc_handles_lists_roles():
    d = runtime_mod.Display(3)
    t0 = time.time()
    for pid in (11, 12, 13):
        d._spawned(P(pid))
    assert all(t0 <= d.started[p] <= time.time() for p in (11, 12, 13))
    rt = runtime_mod.BrowserRuntime("t1", __import__("pathlib").Path("/tmp/x"))
    rt.display = d
    h = rt.proc_handles()
    assert [(p["pid"], p["role"]) for p in h["procs"]] == [(11, "xvfb"), (12, "x11vnc"), (13, "websockify")]
    assert h["display"] == d.display and h["vnc_port"] == d.vnc_port and h["ws_port"] == d.ws_port and h["driver_pid"] is None
    assert "password" not in json.dumps(h)  # 口令不进登记
    d.procs[1].returncode = 0
    assert [p["pid"] for p in rt.proc_handles()["procs"]] == [11, 13]  # 已退出的不登记


async def test_xclip_on_spawn_reports_once_per_spawn(monkeypatch):
    got = []

    async def fake_exec(*a, **k):
        return P(4321)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    c = XClipboard(":90")
    c.on_spawn = lambda p: got.append(p.pid)
    await c._ensure()
    await c._ensure()
    assert got == [4321]
    c.on_spawn = lambda p: 1 / 0  # 回调出错不挡剪贴板
    c.proc = None
    assert (await c._ensure()).pid == 4321


# ---------- prune_pw_profiles：删除行为不变 ----------
def test_prune_pw_profiles_still_deletes_exactly_as_before(tmp_path, monkeypatch):
    dirs = []
    for i in range(4):
        d = tmp_path / f"pwprof-{i}"
        d.mkdir()
        os.utime(d, (1000 + i, 1000 + i))
        dirs.append(d)
    monkeypatch.setattr(procs, "PW_PROFILE_GLOB", str(tmp_path / "pwprof-*"))
    procs.prune_pw_profiles(keep=2)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["pwprof-2", "pwprof-3"]


def test_prune_pw_profiles_leaves_profiles_in_use_or_just_created(tmp_path, monkeypatch):
    """/tmp 是整台机器共用的：别的进程正在用的、刚建还没起进程的 profile 不能删（删了 Chromium 报 Failed to create SingletonLock: 没有那个文件或目录）。"""
    old, busy, fresh, gone = (tmp_path / f"pwprof-{n}" for n in ("old", "busy", "fresh", "gone"))
    for d in (old, busy, fresh, gone):
        d.mkdir()
        os.utime(d, (1000, 1000))
    os.utime(fresh, (time.time(), time.time()))
    newest = tmp_path / "pwprof-newest"
    newest.mkdir()
    os.utime(newest, (time.time() + 5, time.time() + 5))
    monkeypatch.setattr(procs, "PW_PROFILE_GLOB", str(tmp_path / "pwprof-*"))
    monkeypatch.setattr(procinfo, "snapshot", lambda timeout=5.0: [procinfo.Row(7, 1, 0.0, f"chrome --user-data-dir={busy} --foo")])
    procs.prune_pw_profiles(keep=1)  # 只留最新 1 个：newest；old / gone 没人用且不新 → 删；busy 在用、fresh 刚建 → 留
    assert sorted(p.name for p in tmp_path.iterdir()) == ["pwprof-busy", "pwprof-fresh", "pwprof-newest"]


# C07-15：清理 Playwright 临时 profile 认 TMPDIR（不写死 /tmp），且不碰符号链接
def test_prune_pw_profiles_follows_tmpdir_and_skips_symlinks(tmp_path, monkeypatch):
    monkeypatch.setattr(procs, "PW_PROFILE_GLOB", None)
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("x")
    for i in range(3):
        d = tmp_path / f"playwright_chromiumdev_profile-{i}"
        d.mkdir()
        os.utime(d, (1000 + i, 1000 + i))
    link = tmp_path / "playwright_chromiumdev_profile-link"
    link.symlink_to(victim)
    os.utime(link, (1, 1), follow_symlinks=False)
    monkeypatch.setattr(procinfo, "snapshot", lambda timeout=5.0: [])
    procs.prune_pw_profiles(keep=1)
    assert (victim / "keep.txt").exists() and link.is_symlink()
    left = sorted(p.name for p in tmp_path.iterdir() if p.name.startswith("playwright_"))
    assert left == ["playwright_chromiumdev_profile-2", "playwright_chromiumdev_profile-link"]
