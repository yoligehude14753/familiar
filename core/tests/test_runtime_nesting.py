# 运行环境管理步 7：嵌套校验（里层限额 ≤ 外层）、限额探测、sandbox_off 统一上报。设计文档 §5.4 规则 2 / 4、§10 V3 / V4 / N1。
# 全部是假 cgroup 目录 / 注入的 runner / 假环境，不起任何单元、沙箱或网络对象。跑：uv run pytest tests/test_runtime_nesting.py
from __future__ import annotations

import shlex
import subprocess
import sys

import pytest
from conftest import mk
from runtime_support import rt_conf  # noqa: F401

from pam.runtime import procs
from pam.guard import rlimits
from pam.browser import manager as manager_mod
from pam.browser.lease import LeaseError
from pam.runtime import nesting, pools
from pam.workflows import CHILD

G = 1 << 30
OK_PROBE = {"ok": True, "mode": "read_only", "why": None}
BAD_PROBE = {"ok": False, "mode": "read_only", "why": "没有用户级 systemd 会话（找不到运行时目录），限额壳起不来"}


@pytest.fixture(autouse=True)
def _fresh():
    nesting.reset()
    yield
    nesting.reset()


def _outer(**kw):
    return {"available": True, "memory_max": None, "tasks_max": None, "cpu_quota": None, "source": "/x", **kw}


# ---------- 读外层 ----------
def _tree(tmp_path, files: dict[str, str], proc="0::/a/b\n"):
    root = tmp_path / "cg"
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    (root / "a" / "b").mkdir(parents=True, exist_ok=True)
    pc = tmp_path / "proc_cgroup"
    pc.write_text(proc)
    return pc, root


def test_read_outer_takes_the_minimum_over_the_whole_chain_and_stops_at_root(tmp_path):
    pc, root = _tree(tmp_path, {"memory.max": str(4 * G), "a/memory.max": "max", "a/b/memory.max": str(2 * G), "a/pids.max": "100",
                                "a/b/cpu.max": "150000 100000", "cpu.max": "max 100000"})
    (tmp_path / "memory.max").write_text("1")  # cgroup 根的上一级：不该读
    out = nesting.read_outer(pc, root)
    assert out["available"] and out["memory_max"] == 2 * G and out["tasks_max"] == 100 and out["cpu_quota"] == 150.0 and out["source"] == "/a/b"


def test_read_outer_nothing_limited_means_none_not_zero(tmp_path):
    pc, root = _tree(tmp_path, {"a/memory.max": "max", "a/pids.max": "max", "a/b/cpu.max": "max 100000"})
    out = nesting.read_outer(pc, root)
    assert out["available"] and out["memory_max"] is None and out["tasks_max"] is None and out["cpu_quota"] is None


def test_read_outer_unavailable_for_v1_missing_or_unknown_dir(tmp_path):
    pc, root = _tree(tmp_path, {}, proc="12:memory:/a\n0::/a\n")
    assert nesting.read_outer(pc, root)["available"] is False
    assert nesting.read_outer(tmp_path / "nope", root)["available"] is False
    pc2, _ = _tree(tmp_path, {}, proc="0::/not/there\n")
    assert nesting.read_outer(pc2, root)["available"] is False


# ---------- 比较 / 夹 ----------
def test_parse_limits_unset_or_garbage_is_unlimited():
    assert nesting.parse_limits({"memory_max": "2G", "tasks_max": "200", "cpu_quota": "200%"}) == {"memory_max": 2 * G, "tasks_max": 200, "cpu_quota": 200.0}
    assert nesting.parse_limits({"memory_max": "", "tasks_max": "lots", "cpu_quota": "x%"}) == {"memory_max": None, "tasks_max": None, "cpu_quota": None}
    assert nesting.parse_limits(None) == {"memory_max": None, "tasks_max": None, "cpu_quota": None}


def test_clamp_only_touches_inner_limits_wider_than_outer():
    declared = {"memory_max": "4G", "tasks_max": "200", "cpu_quota": "200%", "cpu_time_s": 99}
    out, bad = nesting.clamp(declared, _outer(memory_max=2 * G, tasks_max=100, cpu_quota=150.0))
    assert out == {"memory_max": "2048M", "tasks_max": "100", "cpu_quota": "150%", "cpu_time_s": 99}
    assert [v["key"] for v in bad] == ["memory_max", "tasks_max", "cpu_quota"] and declared["memory_max"] == "4G"  # 不改原表
    same, none = nesting.clamp({"memory_max": "1G", "tasks_max": "50"}, _outer(memory_max=2 * G, tasks_max=100))
    assert same == {"memory_max": "1G", "tasks_max": "50"} and none == []  # 比外层严：不动
    unset, none = nesting.clamp({}, _outer(memory_max=G))
    assert unset == {} and none == []  # 里层没写：外层天花板本来就管着它，不替它写一个值
    assert nesting.clamp({"memory_max": "4G"}, _outer())[1] == []  # 外层没限制：不违规


# ---------- 限额探测 ----------
class Runner:
    def __init__(self, rc=0, err="", exc=None):
        self.rc, self.err, self.exc, self.calls = rc, err, exc, []

    def __call__(self, argv, timeout):
        self.calls.append(argv)
        if self.exc:
            raise self.exc
        return subprocess.CompletedProcess(argv, self.rc, "", self.err)


def _probe(tmp_path, bus=True, xdg=True, **kw):
    rd = tmp_path / "run"
    if xdg:
        rd.mkdir(exist_ok=True)
        if bus:
            (rd / "bus").write_text("")
    env = {"XDG_RUNTIME_DIR": str(rd)} if xdg else {"XDG_RUNTIME_DIR": str(tmp_path / "missing")}
    return nesting.probe(force=True, platform="linux", which=lambda n: "/usr/bin/systemd-run", env=env, **kw)


def test_probe_not_applicable_cases():
    assert nesting.probe(force=True, platform="linux", which=lambda n: "/x", env={"PAM_RESOURCE_LIMITS": "0"})["ok"] is None
    assert nesting.probe(force=True, platform="darwin", which=lambda n: "/x", env={})["ok"] is None
    assert nesting.probe(force=True, platform="linux", which=lambda n: None, env={})["ok"] is None


def test_probe_read_only_finds_missing_user_session_or_bus(tmp_path):
    no_session = _probe(tmp_path, xdg=False)
    assert no_session["ok"] is False and "用户级 systemd 会话" in no_session["why"]
    no_bus = _probe(tmp_path, bus=False)
    assert no_bus["ok"] is False and "消息通道" in no_bus["why"]
    ok = _probe(tmp_path)
    assert ok["ok"] is True and ok["mode"] == "read_only"


def test_probe_spawn_only_when_asked_and_reports_the_failure_line(tmp_path):
    r = Runner(rc=1, err="Failed to connect to bus: No medium found\nmore")
    assert _probe(tmp_path, runner=r, spawn=False)["ok"] is True and r.calls == []  # 默认不起任何东西
    bad = _probe(tmp_path, runner=r, spawn=True)
    assert bad["ok"] is False and bad["mode"] == "spawn" and "Failed to connect to bus" in bad["why"] and "more" not in bad["why"]
    assert r.calls[0][:4] == ["systemd-run", "--user", "--scope", "--quiet"] and r.calls[0][-1] == "/bin/true"
    assert _probe(tmp_path, runner=Runner(rc=0), spawn=True)["ok"] is True
    assert _probe(tmp_path, runner=Runner(exc=OSError("x")), spawn=True)["ok"] is False


def test_probe_spawn_not_attempted_when_read_only_already_failed(tmp_path):
    r = Runner()
    assert _probe(tmp_path, xdg=False, runner=r, spawn=True)["ok"] is False and r.calls == []


def test_probe_result_is_cached_until_forced(tmp_path):
    r = Runner(rc=0)
    first = _probe(tmp_path, runner=r, spawn=True)
    second = nesting.probe(runner=r, platform="linux", which=lambda n: "/x", env={}, spawn=True)  # 缓存里有：不重跑
    assert second is first and len(r.calls) == 1
    _probe(tmp_path, runner=r, spawn=True)
    assert len(r.calls) == 2


def test_effective_limits_degrade_when_probe_fails():
    eff = pools.effective_limits({"memory_max": "2G", "tasks_max": "200"}, "cmd", platform="linux", which=lambda n: "/x", env={}, probe=BAD_PROBE)
    assert eff["mode"] == "degraded" and eff["keys"]["memory_max"]["ok"] is False and eff["keys"]["memory_max"]["effective"] is None
    assert "限额壳起不来" in eff["keys"]["memory_max"]["why"] and "已降级" in eff["keys"]["memory_max"]["why"]
    ok = pools.effective_limits({"memory_max": "2G"}, "cmd", controllers=lambda: {"memory"}, platform="linux", which=lambda n: "/x", env={}, probe=OK_PROBE)
    assert ok["mode"] == "systemd-scope" and ok["keys"]["memory_max"]["ok"] is True


def test_limits_for_always_hands_the_probe_to_effective_limits(app, monkeypatch):
    app.cfg.exec_limits = {"memory_max": "1G"}
    seen = []
    real = pools.effective_limits
    monkeypatch.setattr(pools, "effective_limits", lambda d, k, **kw: seen.append(kw.get("probe")) or real(d, k, **kw))
    monkeypatch.setattr(nesting, "probe", lambda *a, **k: BAD_PROBE)
    pools.limits_for(app, "cmd")
    assert seen[-1] is BAD_PROBE


# ---------- 起之前的校验 ----------
def test_clamp_mode_returns_clamped_copy_and_leaves_config_alone(app, monkeypatch):
    full = {"memory_max": "2G", "cpu_quota": "100%", "tasks_max": "50"}
    app.cfg.exec_limits = dict(full)
    monkeypatch.setattr(nesting, "read_outer", lambda *a, **k: _outer(memory_max=G))
    monkeypatch.setattr(nesting, "probe", lambda *a, **k: OK_PROBE)
    assert nesting.spawn_limits(app, "cmd") == {**full, "memory_max": "1024M"}
    assert app.cfg.exec_limits == full


def test_refuse_mode_raises_with_reason(app, rt_conf, monkeypatch):
    rt_conf(nesting__on_violation="refuse")
    app.cfg.exec_limits = {"memory_max": "2G"}
    monkeypatch.setattr(nesting, "read_outer", lambda *a, **k: _outer(memory_max=G))
    monkeypatch.setattr(nesting, "probe", lambda *a, **k: OK_PROBE)
    with pytest.raises(nesting.NestingRefused) as ex:
        nesting.spawn_limits(app, "cmd")
    assert "memory_max" in str(ex.value) and "2G" in str(ex.value) and "1024M" in str(ex.value)


def test_degraded_probe_means_no_limit_shell_instead_of_a_silent_failure(app, monkeypatch):
    app.cfg.exec_limits = {"memory_max": "1G"}
    monkeypatch.setattr(nesting, "read_outer", lambda *a, **k: _outer())
    monkeypatch.setattr(nesting, "probe", lambda *a, **k: BAD_PROBE)
    lim = nesting.spawn_limits(app, "cmd")
    assert lim is None and rlimits.wrap(lim, ["/bin/true"]) == ["/bin/true"]


def test_unavailable_outer_does_not_clamp(app, monkeypatch):
    full = {"memory_max": "2G", "cpu_quota": "100%", "tasks_max": "256"}
    app.cfg.exec_limits = dict(full)
    monkeypatch.setattr(nesting, "read_outer", lambda *a, **k: {"available": False})
    monkeypatch.setattr(nesting, "probe", lambda *a, **k: OK_PROBE)
    assert nesting.spawn_limits(app, "cmd") == full  # 不知道外层 → 不下结论


async def test_exec_is_refused_before_spawning_when_inner_exceeds_outer(app, rt_conf, monkeypatch):
    rt_conf(nesting__on_violation="refuse")
    app.cfg.exec_limits = {"memory_max": "2G"}
    monkeypatch.setattr(nesting, "read_outer", lambda *a, **k: _outer(memory_max=G))
    monkeypatch.setattr(nesting, "probe", lambda *a, **k: OK_PROBE)
    out = await app.procs.run("main", "echo should-not-run")
    assert out["exit_code"] is None and "memory_max" in out["error"] and "拒绝" in out["error"] and app.procs.items == {}


async def test_exec_runs_with_clamped_limits_passed_to_the_shell_wrapper(app, monkeypatch):
    app.cfg.exec_limits = {"memory_max": "2G"}
    monkeypatch.setattr(nesting, "read_outer", lambda *a, **k: _outer(memory_max=G))
    monkeypatch.setattr(nesting, "probe", lambda *a, **k: OK_PROBE)
    seen = []
    monkeypatch.setattr(rlimits, "wrap", lambda lim, argv: seen.append(lim) or argv)
    out = await app.procs.run("main", "echo ok")
    assert out["exit_code"] == 0 and len(seen) == 1 and seen[0]["memory_max"] == "1024M"


async def test_browser_default_factory_passes_limits_through_or_clamps_or_refuses(app, rt_conf, monkeypatch):
    got = []

    async def fake_start(task_id, root, storage_state=None, limits=None):
        got.append(limits)
        return "rt"

    monkeypatch.setattr(manager_mod.BrowserRuntime, "start", staticmethod(fake_start))
    app.cfg.browser_limits = {"memory_max": "2G"}
    mgr = mk(app, manager_mod.BrowserManager)
    monkeypatch.setattr(nesting, "read_outer", lambda *a, **k: _outer(memory_max=G))
    monkeypatch.setattr(nesting, "probe", lambda *a, **k: OK_PROBE)
    rt_conf()
    assert await mgr.runtime_factory("t", "/tmp/x", None) == "rt"
    assert got[-1]["memory_max"] == "1024M"
    nesting.reset()
    rt_conf(nesting__on_violation="refuse")
    with pytest.raises(LeaseError) as ex:
        await mgr.runtime_factory("t", "/tmp/x", None)
    assert ex.value.code == "limit_exceeds_outer" and len(got) == 1


# ---------- 统一上报 ----------
def test_report_collects_outer_probe_checks_and_sandbox_off(app, monkeypatch):
    monkeypatch.setattr(nesting, "read_outer", lambda *a, **k: _outer(memory_max=G))
    monkeypatch.setattr(nesting, "probe", lambda *a, **k: BAD_PROBE)
    monkeypatch.setenv("PAM_EXEC_BWRAP", "0")
    r = nesting.report(app)
    assert r["outer"]["memory_max"] == G and r["probe"]["ok"] is False and set(r["checks"]) == {"cmd", "browser"}
    assert r["checks"]["cmd"]["degraded"] is True and "PAM_EXEC_BWRAP=0" in r["sandbox_off"]
    assert app.runtime_env.status()["nesting"]["sandbox_off"] == r["sandbox_off"]


def test_sandbox_off_counts_lan_guard_too(monkeypatch):
    for k in procs.SANDBOX_SWITCHES:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("PAM_BROWSER_LAN_GUARD", "0")
    assert procs.sandbox_off() == ["PAM_BROWSER_LAN_GUARD=0"]
    assert procs.SANDBOX_SWITCHES == ("PAM_EXEC_BWRAP", "PAM_RESOURCE_LIMITS", "PAM_BROWSER_BWRAP", "PAM_BROWSER_SANDBOX")  # 原四项不变


# ---------- 工作流脚本子进程进命令沙箱（默认关） ----------
def test_workflow_child_argv_plain_by_default_and_sandboxed_when_switched_on(app, rt_conf, monkeypatch):
    argv = [sys.executable, "-X", "utf8", "-I", str(CHILD)]
    rt_conf()
    assert app.workflows._child_argv() == argv
    calls = []
    monkeypatch.setattr(app.procs, "sandbox_argv", lambda command, cwd: calls.append((command, cwd)) or ["bwrap", "--fake", "/bin/sh", "-c", command])
    rt_conf(workflow__sandbox=True)
    out = app.workflows._child_argv()
    assert out[:2] == ["bwrap", "--fake"] and calls == [(shlex.join(argv), app.ws.root)]
    assert shlex.split(calls[0][0]) == argv  # 引号拼回去仍是原来的参数
