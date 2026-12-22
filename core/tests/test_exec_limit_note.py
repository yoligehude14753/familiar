# exec 命令撞了 [exec] 限额（内存 / 任务数）时，工具结果带 limit_note 说明撞的是哪项、怎么换做法；没撞时结果不变。
# 现场：线上 0.3.9.13 剪片，ffmpeg 报「Resource temporarily unavailable」和「Killed rc=137」，模型不知道是限额，反复试后交回「剪不出来」。
# 运行：cd core && uv run pytest tests/test_exec_limit_note.py -q
# 最后两条要真的 systemd-run 用户 scope（Linux），别的机器上跳过。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import os
import subprocess
import sys

import pytest

from pam.guard import rlimits
from pam.conf.config import load_config
from pam.base.tool_api import ToolContext

needs_sh = pytest.mark.skipif(not os.path.exists("/bin/sh"), reason="要有 /bin/sh（Windows 没有）")

LIMITS = {"memory_max": "2G", "cpu_quota": "100%", "tasks_max": 256}


def _report(command: str) -> subprocess.CompletedProcess:
    """不加限额前缀，只跑收尾脚本本身。"""
    return subprocess.run(["/bin/sh", "-c", rlimits.REPORT, "sh", "/bin/sh", "-c", command], capture_output=True, text=True)


def test_default_exec_limits(tmp_path):
    """默认值和 config.py 注释里写的依据是一套数：改默认值时两处一起改。"""
    assert load_config(tmp_path / "pam").exec_limits == {"memory_max": "2G", "cpu_quota": "100%", "tasks_max": 256}


def test_wrap_adds_report_only_when_limits_apply(monkeypatch):
    argv = ["/bin/sh", "-c", "echo hi"]
    monkeypatch.setattr(rlimits, "enabled", lambda: True)
    wrapped = rlimits.wrap(LIMITS, argv)
    assert wrapped[:5] == ["systemd-run", "--user", "--scope", "--quiet", "--collect"]
    assert "MemoryMax=2G" in wrapped and "TasksMax=256" in wrapped
    assert wrapped[wrapped.index("--") + 1:] == ["/bin/sh", "-c", rlimits.REPORT, "sh", *argv]
    assert rlimits.wrap({}, argv) == argv and rlimits.wrap(None, argv) == argv
    monkeypatch.setattr(rlimits, "enabled", lambda: False)  # 没有 systemd-run / PAM_RESOURCE_LIMITS=0
    monkeypatch.setattr(rlimits.sys, "platform", "linux")
    assert rlimits.wrap(LIMITS, argv) == argv
    monkeypatch.setattr(rlimits.sys, "platform", "darwin")  # macOS：ulimit 限 CPU 时间和单个文件大小
    mac = rlimits.wrap(LIMITS, argv)
    assert mac[:2] == ["/bin/sh", "-c"] and "ulimit -t 3600" in mac[2] and "ulimit -f" in mac[2] and mac[-3:] == argv
    monkeypatch.setenv("PAM_RESOURCE_LIMITS", "0")
    assert rlimits.wrap(LIMITS, argv) == argv


@needs_sh
def test_report_keeps_exit_code_and_output():
    ok = _report("echo fine")
    assert (ok.returncode, ok.stdout) == (0, "fine\n")
    failed = _report("echo partial; exit 3")
    assert failed.returncode == 3 and failed.stdout.startswith("partial\n")
    assert _report('printf %s "$1" | wc -c').returncode == 0  # 命令原样交给内层 sh，不被外层再解释一遍


@needs_sh
@pytest.mark.skipif(sys.platform.startswith("linux"), reason="Linux 上读得到自己的 cgroup，不走「读不到」这条")
def test_report_marks_unknown_kill_when_cgroup_unreadable():
    killed = _report("kill -9 $$")
    assert killed.returncode == 137
    text, why = rlimits.note(killed.stdout, LIMITS)
    assert rlimits.MARK not in text and "退出码 137" in why and "可能" in why and "2G" in why
    assert rlimits.MARK not in _report("exit 1").stdout  # 读不到时只对 137 说话


def test_note_names_the_limit_that_was_hit():
    text, why = rlimits.note("Killed\n" + f"\n{rlimits.MARK} oom_kill=1 pids_max=0\n", LIMITS)
    assert text == "Killed\n" and "内存限额 2G" in why and "上限 256" not in why and "-threads 2" in why
    text, why = rlimits.note(f"Resource temporarily unavailable\n{rlimits.MARK} oom_kill=0 pids_max=4\n", LIMITS)
    assert text == "Resource temporarily unavailable" and "上限 256" in why and "内存限额" not in why
    _, why = rlimits.note(f"x\n{rlimits.MARK} oom_kill=2 pids_max=1\n", LIMITS)
    assert "内存限额 2G" in why and "上限 256" in why


def test_note_leaves_ordinary_output_alone():
    for text in ("", "all good\n", f"{rlimits.MARK} oom_kill=1 pids_max=0\nmore output after it\n", "exit 137\n"):
        assert rlimits.note(text, LIMITS) == (text, "")


async def _exec(app, **a):
    return await app.tools.get("exec.run", a).handler(app, ToolContext("main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), a)


@needs_sh
async def test_exec_result_carries_limit_note(app, monkeypatch):
    app.cfg.exec_limits = dict(LIMITS)
    mark = f"\\n{rlimits.MARK} oom_kill=1 pids_max=0\\n"
    monkeypatch.setattr(rlimits, "wrap", lambda limits, argv: ["/bin/sh", "-c", f"echo Killed; printf '{mark}'; exit 137"])
    r = await _exec(app, command="ffmpeg -i a.mp4 b.mp4")
    assert r["exit_code"] == 137 and r["output"] == "Killed\n"
    assert "内存限额 2G" in r["limit_note"]


async def test_exec_result_without_limit_hit_has_no_note(app):
    r = await _exec(app, command="echo hi; exit 137")
    assert r["exit_code"] == 137 and "hi" in r["output"] and "limit_note" not in r


@needs_sh
async def test_background_exec_hands_back_limit_note(app, monkeypatch):
    app.cfg.exec_limits = dict(LIMITS)
    mark = f"\\n{rlimits.MARK} oom_kill=0 pids_max=2\\n"
    monkeypatch.setattr(rlimits, "wrap", lambda limits, argv: ["/bin/sh", "-c", f"sleep 0.3; echo EAGAIN; printf '{mark}'; exit 1"])
    r = await _exec(app, command="ffmpeg …", yield_ms=50)
    assert r["status"] == "running_in_background"
    await app.procs.wait("main")
    item = app.procs.items[r["proc_id"]]
    assert "上限 256" in item["result"]["limit_note"] and rlimits.MARK not in item["result"]["output"]
    polled = app.procs.poll("main", r["proc_id"])
    assert "上限 256" in polled["limit_note"] and rlimits.MARK not in polled["output"] and "EAGAIN" in polled["output"]


def _scope_works() -> bool:
    if not rlimits.enabled():
        return False
    try:
        probe = subprocess.run([*rlimits.prefix({"tasks_max": 50}), "/bin/true"], env=rlimits.env({"PATH": "/usr/bin:/bin"}),
                               capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode == 0


needs_scope = pytest.mark.skipif(not _scope_works(), reason="要能起 systemd-run --user --scope")


def _in_scope(limits: dict, command: str) -> subprocess.CompletedProcess:
    return subprocess.run(rlimits.wrap(limits, ["/bin/sh", "-c", command]), env=rlimits.env({"PATH": "/usr/bin:/bin"}),
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=60)


@needs_scope
def test_real_scope_reports_memory_kill():
    limits = {"memory_max": "64M", "tasks_max": 50}
    r = _in_scope(limits, f"{sys.executable} -c 'x = bytearray(400 * 1024 * 1024); print(len(x))'")
    text, why = rlimits.note(r.stdout, limits)
    assert r.returncode == 137 and "内存限额 64M" in why and rlimits.MARK not in text
    fine = _in_scope(limits, "echo small; exit 4")  # 没撞限额的失败不带说明
    assert fine.returncode == 4 and rlimits.note(fine.stdout, limits) == ("small\n", "")


@needs_scope
def test_real_scope_reports_task_limit():
    limits = {"memory_max": "256M", "tasks_max": 8}
    r = _in_scope(limits, f"{sys.executable} -c 'import threading, time\n[threading.Thread(target=time.sleep, args=(2,)).start() for _ in range(40)]'")
    text, why = rlimits.note(r.stdout, limits)
    assert r.returncode != 0 and "上限 8" in why and "内存限额" not in why and "can't start new thread" in text
