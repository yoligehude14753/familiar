# 多平台装引擎在 Core 侧的部分（engines.py / setup_tools.py）：失败原因分类透传、Windows 走 pam.model.engine_win、新增的发现端口和机器字段、
# 按标记起停 Familiar 装的引擎（Mac launchd / Windows 登录项 / 没有 systemd 的 Linux）。装机脚本本身的行为在 e2e/own_machine/test_install_engine.sh 和 test_engine_win.py。
import json
import sys

import pytest

from pam.model import engines
from pam.tools import setup as setup_tools
from test_engines import FakeEngine, _rpc, app, fleet  # noqa: F401 —— 同一套夹具
from test_setup_tools import call  # noqa: F401


def write_log(app, text: str):
    log, _ = engines._install_files(app)
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(engines.RUN_MARK + "2026-11-15 10:00:00 test\n" + text, encoding="utf-8")


def test_progress_carries_failure_class_and_next_step(app):  # noqa: F811
    write_log(app, "STEP:start:model\nPROGRESS:" + json.dumps({"text": "已下 3 / 94 GB"}) + "\n"
              + "FAILURE:" + json.dumps({"step": "model", "class": "disk", "next": "清出磁盘空间后重试"}, ensure_ascii=False) + "\nSTEP:fail:model:No space left on device\n")
    p = engines.install_progress(app)
    assert p["state"] == "failed" and p["step"] == "model" and p["fail_code"] == "disk" and p["fail_text"] == "清出磁盘空间后重试" and "class" not in p and "next" not in p and p["error"] == "磁盘空间不够。"


def test_old_scripts_without_failure_line_still_work(app):  # noqa: F811
    write_log(app, "STEP:start:terminal\nSTEP:fail:terminal:curl: (6) Could not resolve host\n")
    p = engines.install_progress(app)
    assert p["state"] == "failed" and p["fail_code"] == "unknown" and p["fail_text"] is None


def test_class_does_not_leak_into_a_later_step_or_a_success(app):  # noqa: F811
    write_log(app, "STEP:start:model\nFAILURE:" + json.dumps({"step": "model", "class": "network", "next": "x"}) + "\nSTEP:fail:model:boom\nSTEP:start:model\nSTEP:done:model\nSTEP:done:wait\n")
    p = engines.install_progress(app)
    assert p["state"] == "done" and p["fail_code"] is None and p["fail_text"] is None


def test_cancel_is_reported_as_its_own_class(app, monkeypatch):  # noqa: F811
    log, pid = engines._install_files(app)
    write_log(app, "STEP:start:model\n")
    pid.write_text("999999")
    monkeypatch.setattr(engines, "_alive", lambda f: f.exists())
    monkeypatch.setattr(engines.oscompat, "stop_tree", lambda pgid, grace_s=1.0: True)
    out = engines.install_cancel(app, grace=0)
    assert out["cancelled"] is True
    p = engines.install_progress(app)
    assert p["state"] == "failed" and p["fail_code"] == "cancelled" and p["fail_text"]


def test_windows_runs_pam_engine_win_and_unix_runs_the_script(monkeypatch):
    monkeypatch.setattr(engines, "_nt", lambda: True)
    assert engines._install_argv("--plan") == [sys.executable, "-m", "pam.model.engine_win", "--plan"]
    monkeypatch.setattr(engines, "_nt", lambda: False)
    argv = engines._install_argv("--yes", "--model", "qwen-q2")
    assert argv[0] == "bash" and argv[1].endswith("install_engine.sh") and argv[2:] == ["--yes", "--model", "qwen-q2"]
    monkeypatch.setattr(engines, "INSTALL_SCRIPT", engines.INSTALL_SCRIPT.with_name("missing.sh"))
    assert engines._install_argv("--plan") is None


async def test_plan_without_script_says_what_to_do(monkeypatch):
    monkeypatch.setattr(engines, "_install_argv", lambda *a: None)
    p = await engines.install_plan(None)
    assert p["ok"] is False and p["fail_code"] == "unknown" and p["fail_text"] and "class" not in p and "next" not in p


async def test_plan_runs_the_windows_module_with_hooks(monkeypatch, tmp_path):
    """真跑一次 python -m pam.model.engine_win --plan（钩子模式，不碰真机器）：Core 在 Windows 上走的就是这条命令。"""
    monkeypatch.setattr(engines, "_nt", lambda: True)
    monkeypatch.setenv("PYTHONPATH", str(engines.Path(engines.__file__).resolve().parents[2]))  # 子进程里 import pam
    for k, v in {"ENGINE_NVIDIA_SMI_OUT": "NVIDIA GeForce RTX 4090, 24564", "ENGINE_MEM_GB": "64", "ENGINE_DF_KB": str(900 * 1048576), "LOCALAPPDATA": str(tmp_path)}.items():
        monkeypatch.setenv(k, v)
    p = await engines.install_plan(None)
    assert p["ok"] is True and p["platform"] == "windows-x86_64" and p["model"] == "qwen-iq3s" and p["service"] == "runkey"


def test_strata_default_port_is_probed_and_machine_fields_pass_through():
    assert ("strata", 8095) in engines.PORTS and ("strata", 18099) in engines.PORTS
    m = engines._machine({"gpu_info": "Apple M4", "has_nvidia": False, "has_gpu": True, "gpu_vendor": "apple", "unified_memory": True, "mem_gb": 24, "junk": 1})
    assert m["has_gpu"] is True and m["gpu_vendor"] == "apple" and m["unified_memory"] is True and m["has_nvidia"] is False and "junk" not in m


def put_marker(tmp_path, monkeypatch, kind, by="familiar", name="uk.yoliyoli.pam-engine"):
    d = tmp_path / "strata"
    d.mkdir(exist_ok=True)
    (d / "familiar-install.json").write_text(json.dumps({"by": by, "strata_bin": "/x/strata", "preset": "familiar-engine", "service": {"kind": kind, "name": name, "file": ""}}))
    monkeypatch.setenv("STRATA_DATA_DIR", str(d))


def test_control_commands_follow_the_service_kind(tmp_path, monkeypatch):
    put_marker(tmp_path, monkeypatch, "launchd")
    m = engines.familiar_marker()
    assert m and m["by"] == "familiar"
    c = engines.control_cmds("restart", m)
    assert c[0] == ["/x/strata", "launch", "--stop"] and c[1][:3] == ["launchctl", "kickstart", "-k"] and c[1][3].startswith("gui/") and c[1][3].endswith("/uk.yoliyoli.pam-engine")
    m["service"]["kind"] = "runkey"
    assert engines.control_cmds("start", m) == [["/x/strata", "launch", "--preset", "familiar-engine", "--no-tui", "--yes"]]
    assert engines.control_cmds("stop", m) == [["/x/strata", "launch", "--stop"]]
    m["service"]["kind"] = "runtime"
    assert engines.control_cmds("stop", m) == [["/x/strata", "runtime", "stop", "--profile", "familiar-engine"]]
    assert engines.control_cmds("start", m)[0][:5] == ["/x/strata", "runtime", "start", "--profile", "familiar-engine"]
    m["service"]["kind"] = "systemd"
    assert engines.control_cmds("start", m) is None, "systemd 的走原来的 systemctl --user"


def test_foreign_marker_is_ignored(tmp_path, monkeypatch):
    put_marker(tmp_path, monkeypatch, "launchd", by="someone")
    assert engines.familiar_marker() is None


async def test_setup_engine_starts_a_familiar_installed_engine_by_marker(app, fleet, tmp_path, monkeypatch):  # noqa: F811
    put_marker(tmp_path, monkeypatch, "runkey")
    ran = []

    async def sh(*cmd, timeout=20):
        ran.append(list(cmd))
        return 0, "ok"

    monkeypatch.setattr(setup_tools, "_sh", sh)
    r = await call(app, "engine", op="restart", engine="strata")
    assert r["ok"] and ran == [["/x/strata", "launch", "--stop"], ["/x/strata", "launch", "--preset", "familiar-engine", "--no-tui", "--yes"]]
    r = await call(app, "engine", op="stop")
    assert r["ok"] and ran[-1] == ["/x/strata", "launch", "--stop"] and "note" not in r


async def test_setup_engine_by_marker_stops_when_start_fails(app, fleet, tmp_path, monkeypatch):  # noqa: F811
    put_marker(tmp_path, monkeypatch, "runkey")
    ran = []

    async def sh(*cmd, timeout=20):
        ran.append(list(cmd))
        return (1, "boom") if "--preset" in cmd else (0, "")

    monkeypatch.setattr(setup_tools, "_sh", sh)
    r = await call(app, "engine", op="start", engine="strata")
    assert r["ok"] is False and "boom" in r["output"]


async def test_other_engines_ignore_the_marker(app, fleet, tmp_path, monkeypatch):  # noqa: F811
    put_marker(tmp_path, monkeypatch, "runkey")
    ran = []

    async def sh(*cmd, timeout=20):
        ran.append(list(cmd))
        return 0, ""

    monkeypatch.setattr(setup_tools, "_sh", sh)
    r = await call(app, "engine", op="start", engine="vllm")
    assert "没找到引擎" in r.get("error", "") and not ran


# ---------- M3 / P1-09：按实际安装器校验 Unix / macOS / Linux 标记和 systemd 启动信息 ----------
def _unix_marker(tmp_path, monkeypatch, *, platform: str, service_kind: str, unit: str = "strata.service"):
    home = tmp_path / "home"
    bindir = home / ".local" / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    exe = bindir / "strata"
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    d = tmp_path / "data"
    d.mkdir(exist_ok=True)
    marker = {"by": "familiar", "version": 1, "platform": platform, "strata_bin": str(exe), "data_dir": str(d),
              "state_dir": str(d / "logs"), "config_dir": str(tmp_path / "cfg"), "preset": "familiar-engine",
              "model": "Q2_0", "port": 18899, "service": {"kind": service_kind, "name": unit, "file": ""}}
    (d / "familiar-install.json").write_text(json.dumps(marker), encoding="utf-8")
    monkeypatch.setenv("STRATA_DATA_DIR", str(d))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("STRATA_BIN_DIR", raising=False)
    return d, exe, marker


@pytest.mark.parametrize("plat,skind", [("macos-arm64", "launchd"), ("darwin-arm64", "launchd"), ("linux-x86_64", "runtime"), ("linux-x86_64", "systemd")])
async def test_unix_markers_use_actual_installer_layout(app, fleet, tmp_path, monkeypatch, plat, skind):  # noqa: F811
    d, exe, _ = _unix_marker(tmp_path, monkeypatch, platform=plat, service_kind=skind)
    monkeypatch.setattr(engines, "PORTS", ())
    monkeypatch.setattr(engines, "SCRIPT", None)
    found = await engines.discover(app)
    row = next(e for e in found["engines"] if e.get("port") == 18899 and e.get("_installation") == "managed")
    assert row["state"] == "stopped" and "start_and_use" in row["actions"]
    if skind == "systemd":
        assert row["start_cmd"] == "systemctl --user start strata.service"


async def test_marker_wrong_service_for_platform_is_rejected(app, fleet, tmp_path, monkeypatch):  # noqa: F811
    _unix_marker(tmp_path, monkeypatch, platform="macos-arm64", service_kind="runkey")
    monkeypatch.setattr(engines, "PORTS", ())
    monkeypatch.setattr(engines, "SCRIPT", None)
    found = await engines.discover(app)
    row = next(e for e in found["engines"] if e.get("port") == 18899 and e.get("_installation") == "managed")
    assert row["state"] == "failed" and "start_and_use" not in row["actions"]


async def test_marker_systemd_unit_whitelist_and_plan_model_passthrough(monkeypatch):
    seen = []

    async def fake_run(argv, timeout, **kw):
        seen.append(list(argv))
        class Out:
            def __init__(self, data): self.data = data
            def decode(self, *_a): return self.data
        return 0, Out(json.dumps({"ok": True, "model": "qwen-q2", "strata_model": "Q2_0", "family": "qwen", "port": 18099})), Out(""), Out("")

    monkeypatch.setattr(engines.subproc, "run", fake_run)
    p = await engines.install_plan("qwen-q2")
    assert p["model"] == "qwen-q2" and p["strata_model"] == "Q2_0"
    assert seen and seen[0][-2:] == ["--model", "qwen-q2"] and "--plan" in seen[0]


async def test_setup_engine_start_refusal_keeps_busy_and_does_not_fall_back_to_marker(app, fleet, tmp_path, monkeypatch):  # noqa: F811
    # 有另一个本机引擎在跑：受管目标被 busy 拒，工具必须直接返回拒绝原因，不能掉回旧 marker 控制分支
    await fleet(FakeEngine("ollama", ["qwen2.5:7b"]))
    _unix_marker(tmp_path, monkeypatch, platform="linux-x86_64", service_kind="runtime")
    ran = []

    async def sh(*cmd, timeout=20):
        ran.append(list(cmd))
        return 0, "should-not-run"

    monkeypatch.setattr(setup_tools, "_sh", sh)
    r = await call(app, "engine", op="start", engine="strata")
    assert r["ok"] is False and r["reason"] == "busy"
    assert r.get("error") or r.get("auto_start_reason")
    assert ran == []
    assert not engines._state(app).get("starting")

@pytest.mark.parametrize("lang", ["zh", "en"])
def test_model_installation_copy_keeps_diagnostics_out_of_user_fields(lang):
    from pam.model import engine_win
    from pam.model.model_errors import public_model_result

    for cls in ("network", "disk", "permission", "startup", "unknown"):
        text = engine_win.next_for(cls, "C:/private/path", "/tmp/internal", lang=lang)
        assert text and not any(word in text for word in ("C:/", "/tmp", "STRATA_", "launch", ".log", "github.com"))
        assert any("一" <= ch <= "鿿" for ch in text) == (lang == "zh")
    plan = engines._present_install_plan({"ok": False, "reason": "读取安装计划失败：OSError"}, lang)
    assert plan["reason"] == ("Could not read the installation plan." if lang == "en" else "无法读取安装计划。")
    for error in ("database is locked", "[Errno 2] '/Users/test/keys/source.key'"):
        result = public_model_result({"state": "failed", "reason_code": "verify_failed", "error": error, "error_detail": error}, lang)
        assert result["error_detail"] is None and error not in result["error"]
        assert ("verification failed" if lang == "en" else "验证失败") in result["error"]
