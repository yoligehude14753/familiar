# Windows 版本机装引擎（pam/model/engine_win.py）：和 scripts/install_engine.sh 同表同规则同词表、Windows 各硬件的选型、假 PowerShell / strata / reg 跑完整流程、
# 装完的标记能被卸载执行器认出来。没有真 Windows 机器：这里的假命令只记录调用，真机验证清单在 docs/design/engine-model-install.md。
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from pam.model import engine_win
from pam.datalife import uninstall, uninstall_exec

SH = Path(__file__).resolve().parents[1] / "scripts" / "install_engine.sh"
needs_bash = pytest.mark.skipif(shutil.which("bash") is None or shutil.which("awk") is None, reason="没有 bash / awk")

# PROGRESS 契约（与 install_engine.sh 的 progress() 同一份）：字段名与取值口径一字不差，另一侧由 test_install_engine_progress.py 断言
CONTRACT = {"stage", "step_index", "step_total", "done_gb", "total_gb", "mbps", "eta_min", "percent", "text"}


def sh_text() -> str:
    return SH.read_text(encoding="utf-8")


def sh_call(fn: str, *args: str) -> str:
    """只取 install_engine.sh 里一个函数的定义出来跑（整个脚本有副作用，不能 source）。"""
    body = re.search(rf"^{fn}\(\) \{{.*?^\}}", sh_text(), re.S | re.M)
    assert body, fn
    table = re.search(r"^PLAN_TABLE='.*?^'", sh_text(), re.S | re.M).group(0)
    script = f"{table}\n{body.group(0)}\n{fn} \"$@\""
    r = subprocess.run(["bash", "-c", script, "x", *args], capture_output=True, text=True, timeout=20)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


@needs_bash
def test_plan_table_is_the_same_as_install_engine_sh():
    rows = re.search(r"^PLAN_TABLE='\n(.*?)^'", sh_text(), re.S | re.M).group(1).strip().splitlines()
    parsed = []
    for r in rows:
        i, fam, sm, label, dl, need, arena, mt = r.split("|")
        parsed.append((i, fam, sm, label, float(dl), float(need), float(arena), int(mt)))
    assert tuple(parsed) == engine_win.PLAN_TABLE


@needs_bash
def test_plan_pick_matches_install_engine_sh_over_a_grid():
    for mem in (8, 16, 24, 28, 32, 36, 44, 48, 60, 64, 96, 128):
        for vram in (0, 6, 8, 12, 16, 24, 32, 48):
            assert engine_win.plan_pick(mem, vram) == sh_call("plan_pick", str(mem), str(vram)), (mem, vram)


@needs_bash
def test_classify_matches_install_engine_sh():
    samples = ["No space left on device", "磁盘不够", "Permission denied: C:\\x", "curl: (6) Could not resolve host", "HTTP 403 forbidden", "download failed", "SSL: CERTIFICATE_VERIFY_FAILED",
               "needs macOS 15 or newer", "Windows 10 required", "Intel CPU not supported", "no NVIDIA GPU", "driver too old", "CUDA out of memory", "Cannot allocate memory", "something odd", ""]
    for s in samples:
        assert engine_win.classify(s) == sh_call("classify", s), s


@needs_bash
def test_next_for_covers_the_same_classes_as_install_engine_sh():
    for cls in ("network", "disk", "permission", "gpu_unsupported", "os_version", "memory", "startup", "unknown"):
        assert engine_win.next_for(cls, "D", "L")
        assert sh_call("next_for", cls)  # 两边都有这一类的下一步（文案按平台写，不要求逐字相同）


@needs_bash
def test_step_ids_and_stages_match_install_engine_sh():
    """同一份 PROGRESS 契约的两个实现：六步的 id / 序号 / stage 必须逐字一致（前端只按 stage 认这一段在干什么）。"""
    for i, sid in enumerate(engine_win.STEP_IDS, start=1):
        assert sh_call("step_index", sid) == str(i), sid
    assert engine_win.step_index("nope") is None and sh_call("step_index", "nope") == ""
    for sid in engine_win.STEP_IDS:
        assert engine_win.stage_of(sid) == sh_call("stage_of", sid), sid
    assert engine_win.stage_of("terminal") == "download"


def win_env(tmp_path, smi="", amd="", mem=64, df_kb=900 * 1048576, **over):
    env = {"ENGINE_NVIDIA_SMI_OUT": smi, "ENGINE_AMD_OUT": amd, "ENGINE_MEM_GB": str(mem), "ENGINE_DF_KB": str(df_kb), "LOCALAPPDATA": str(tmp_path / "lad"),
           "APPDATA": str(tmp_path / "ad"), "TEMP": str(tmp_path / "tmp"), "ENGINE_PROGRESS_S": "0.01"}
    env.update({k: str(v) for k, v in over.items()})
    return env


def plan_for(tmp_path, **kw):
    env = win_env(tmp_path, **{k: v for k, v in kw.items() if k not in ("want",)})
    return engine_win.make_plan(engine_win.detect(env, lambda *a, **k: (1, "")), env, kw.get("want", ""))


def test_nvidia_windows_picks_by_memory_plus_vram(tmp_path):
    p = plan_for(tmp_path, smi="NVIDIA GeForce RTX 4090, 24564", mem=64)
    assert p["ok"] and p["model"] == "qwen-iq3s" and p["backend"] == "cuda" and p["gpu_vendor"] == "nvidia" and p["platform"] == "windows-x86_64" and p["service"] == "runkey"
    assert p["download_gb"] == 94 and p["disk_need_gb"] >= 98 and p["minutes"] > p["download_minutes"] > 0 and "推理引擎" in p["text"]
    assert "Strata" not in p["text"] and p["label"] in p["text"]
    small = plan_for(tmp_path, smi="NVIDIA GeForce RTX 3060, 12288", mem=32)
    assert small["ok"] and small["model"] == "swift-iq2xs"  # 32 + 12 - 5 = 39：IQ2_XS 档


def test_amd_rx_7900_and_strix_halo_are_supported_other_radeons_are_not(tmp_path):
    rx = plan_for(tmp_path, amd="AMD Radeon RX 7900 XTX, 24560\nMicrosoft Basic Display Adapter, 0", mem=64)
    assert rx["ok"] and rx["backend"] == "hip" and rx["gpu_vendor"] == "amd" and not rx["unified_memory"] and "HIP" in rx["text"]
    halo = plan_for(tmp_path, amd="AMD Radeon(TM) 8060S Graphics, 32768", mem=96)
    assert halo["ok"] and halo["unified_memory"] and halo["vram_gb"] == 32 and "显存就是内存" in halo["text"]
    # 统一内存：不把「显存」（内存里划出来的那块）再加一遍：96 GB 内存按 96 选，而不是 96 + 32
    assert halo["model"] == engine_win.plan_pick(96, 0)
    igpu = plan_for(tmp_path, amd="AMD Radeon(TM) Graphics, 512")
    assert not igpu["ok"] and igpu["class"] == "gpu_unsupported" and "Radeon" in igpu["reason"]


def test_unsupported_machines_say_why_with_a_class_and_a_next_step(tmp_path):
    cases = {
        "arm": (dict(smi="NVIDIA GeForce RTX 4090, 24564", ENGINE_UNAME_M="ARM64"), "gpu_unsupported", "ARM"),
        "old": (dict(smi="NVIDIA GeForce RTX 4090, 24564", ENGINE_WIN_VER="6.3.9600"), "os_version", "Windows"),
        "no_gpu": (dict(), "gpu_unsupported", "显卡"),
        "intel_only": (dict(amd="Intel(R) Arc(TM) A770 Graphics, 16384"), "gpu_unsupported", "显卡"),
        "tiny": (dict(smi="NVIDIA GeForce RTX 3050, 8192", mem=16), "memory", "太少"),
        "disk": (dict(smi="NVIDIA GeForce RTX 4090, 24564", mem=64, df_kb=20 * 1048576), "disk", "磁盘"),
        "not_windows": (dict(smi="x, 1", ENGINE_UNAME_S="Linux"), "gpu_unsupported", "Windows"),
    }
    for name, (kw, cls, word) in cases.items():
        p = plan_for(tmp_path, **kw)
        assert not p["ok"] and p["class"] == cls and word in p["reason"] and p["next"] and p["text"] == "", name


def test_unsupported_gpu_is_still_reported_by_name(tmp_path):
    """BUG-45：检测到真实存在、但 Strata 在 Windows 上装不了的显卡（Intel 核显 / Radeon 核显 / Windows on ARM 的集显）时，
    plan 的 gpu 字段照样报真名（各端照它说「这台电脑的显卡是 X，装不了」）；只有无头无显卡云机的假适配器才留空。"""
    cases = [
        ("AMD Radeon(TM) 780M, 512", {}, "AMD Radeon(TM) 780M"),
        ("Intel(R) UHD Graphics 630, 128", {}, "Intel(R) UHD Graphics 630"),
        ("Intel(R) Arc(TM) A770 Graphics, 16384", {}, "Intel(R) Arc(TM) A770 Graphics"),
        ("Qualcomm(R) Adreno(TM) 8cx Gen 3, 2048", {"ENGINE_UNAME_M": "ARM64"}, "Qualcomm(R) Adreno(TM) 8cx Gen 3"),
        ("Microsoft Basic Display Adapter, 0", {}, ""),  # 无头云机：假适配器不算真显卡
    ]
    for amd, over, want in cases:
        p = plan_for(tmp_path, amd=amd, **over)
        assert not p["ok"] and p["class"] == "gpu_unsupported" and p["gpu_count"] == 0 and p["gpu"] == want, (amd, p["gpu"])
        if want and "ARM64" not in over.values():
            assert want in p["reason"]  # 装不了的原因点名这张卡


def test_plan_gpu_is_the_real_card_when_supported(tmp_path):
    p = plan_for(tmp_path, amd="AMD Radeon RX 7900 XTX, 24560")
    assert p["ok"] and p["gpu"] == "AMD Radeon RX 7900 XTX" and p["gpu_count"] == 1 and p["gpu_vendor"] == "amd"


def test_unknown_model_is_refused(tmp_path):
    p = plan_for(tmp_path, smi="NVIDIA GeForce RTX 4090, 24564", want="no-such")
    assert not p["ok"] and "no-such" in p["reason"]
    ok = plan_for(tmp_path, smi="NVIDIA GeForce RTX 4090, 24564", want="qwen-q2")
    assert ok["ok"] and ok["model"] == "qwen-q2" and ok["strata_model"] == "Q2_0"


def test_plan_has_every_field_install_engine_sh_prints():
    sh_keys = set(re.findall(r'"([a-z_]+)":', next(l for l in sh_text().splitlines() if l.lstrip().startswith("printf '{\"ok\""))))
    p = engine_win.make_plan(engine_win.detect({"ENGINE_NVIDIA_SMI_OUT": "NVIDIA GeForce RTX 4090, 24564", "ENGINE_MEM_GB": "64", "ENGINE_DF_KB": "999999999"}, lambda *a, **k: (1, "")), {})
    assert sh_keys and sh_keys == set(p), sh_keys ^ set(p)


# ---------- 假 PowerShell / strata / reg 跑完整流程 ----------


class FakeProc:
    def __init__(self, rc=0, polls=2):
        self.rc, self.polls = rc, polls

    def poll(self):
        self.polls -= 1
        return None if self.polls >= 0 else self.rc

    def wait(self):
        return self.rc


def run_installer(tmp_path, argv, *, rc=0, log_text="", prior_terminal=False, smi="NVIDIA GeForce RTX 4090, 24564", probe_after=2, **over):
    env = win_env(tmp_path, smi=smi, **over)
    dd = Path(env["LOCALAPPDATA"]) / "Strata"
    strata = dd / "terminal" / "current" / "bin" / "strata.cmd"
    if prior_terminal:
        strata.parent.mkdir(parents=True)
        strata.write_text("@echo off")
        (dd / "Strata-data" / "models").mkdir(parents=True)
        (dd / "Strata-data" / "models" / "w").write_text("x")
    calls, lines = [], []

    def run(argv_, timeout=60, e=None):
        calls.append(list(argv_))
        return 0, ""

    def popen(cmd, stdout=None, **kw):
        calls.append(list(cmd))
        if cmd[0] == "powershell.exe" and "-File" in cmd:  # 假 install.ps1：装好 Terminal（现在走 popen：这一段要边跑边报 PROGRESS）
            strata.parent.mkdir(parents=True, exist_ok=True)
            strata.write_text("@echo off")
            if log_text:
                stdout.write(log_text.encode())
            return FakeProc(0, polls=2)
        if log_text:
            stdout.write(log_text.encode())
        return FakeProc(rc)

    n = {"probe": 0}

    def probe(port, timeout=3.0):
        n["probe"] += 1
        return n["probe"] > probe_after

    ins = engine_win.Installer(env, emit=lines.append, run=run, popen=popen, fetch=lambda url, dest: (calls.append(["fetch", url]), Path(dest).parent.mkdir(parents=True, exist_ok=True), Path(dest).write_text("#ps1")),
                               probe=probe, sleep=lambda s: None)
    code = ins.main(argv)
    return code, lines, calls, dd


def steps(lines):
    return [l for l in lines if l.startswith(("STEP:", "FAILURE:"))]


def test_english_installer_uses_bundled_locale_for_plan_progress_and_failure(tmp_path, monkeypatch):
    (tmp_path / "locale").write_text("en\n", encoding="utf-8")
    monkeypatch.setattr(engine_win.respath, "repo_root", lambda: tmp_path)
    plan = plan_for(tmp_path, smi="NVIDIA GeForce RTX 3060, 12288", mem=32)
    assert plan["ok"] and plan["label"] == "Swift 1.5 IQ2_XS"
    assert str(plan["disk_need_gb"]) in plan["text"] and str(plan["minutes"]) in plan["text"]
    arm = plan_for(tmp_path, ENGINE_UNAME_M="ARM64")
    assert not arm["ok"] and "Agent Computer" in arm["reason"] and "ARM64" in arm["reason"]
    ok, progress, _, _ = run_installer(tmp_path / "ok", ["--yes"])
    failed, failure, _, _ = run_installer(tmp_path / "fail", ["--yes"], rc=1, log_text="error: no space left")
    assert ok == 0 and failed == 1 and "STEP:fail:model:Not enough disk space." in failure
    copy = [plan["label"], plan["text"], arm["reason"], arm["next"], *progress, *failure]
    assert not re.search(r"[一-鿿]|Strata|127\.0\.0\.1|install\.log|serve\.log", "\n".join(copy))


def test_plan_only_prints_one_json_line_and_nothing_else(tmp_path):
    code, lines, calls, dd = run_installer(tmp_path, ["--plan"])
    assert code == 0 and len(lines) == 1 and json.loads(lines[0])["ok"] is True
    assert not calls and not dd.exists()


def test_dry_run_prints_every_step_and_changes_nothing(tmp_path):
    code, lines, calls, dd = run_installer(tmp_path, ["--dry-run"])
    assert code == 0 and not calls and not dd.exists()
    assert [l for l in steps(lines) if l.startswith("STEP:done")] == [f"STEP:done:{s}" for s in ("detect", "plan", "terminal", "model", "unit", "wait")]
    text = "\n".join(lines)
    assert "install.ps1" in text and "launch --family qwen --model IQ3_S" in text and "com.yoliyoli.familiar.engine" in text and "--save-preset familiar-engine" in text


def test_full_fresh_install_follows_the_documented_order_and_writes_the_marker(tmp_path):
    code, lines, calls, dd = run_installer(tmp_path, ["--yes"])
    assert code == 0, lines
    assert [l for l in steps(lines) if l.startswith("STEP:done")][-1] == "STEP:done:wait"
    kinds = [c[0] if c[0] in ("fetch", "powershell.exe", "reg") else "launch" for c in calls]
    assert kinds == ["fetch", "powershell.exe", "launch", "reg"], calls
    assert calls[0][1].startswith("https://github.com/Niko1221/Strata/") and calls[0][1].endswith("/install.ps1"), "包只从 GitHub 拿"
    launch = calls[2]
    assert launch[1:3] == ["launch", "--family"] and ["--port", "18099"] == launch[launch.index("--port"):launch.index("--port") + 2] and "--save-preset" in launch and "--no-tui" in launch
    reg = calls[3]
    assert reg[:2] == ["reg", "add"] and reg[2].startswith("HKCU\\") and reg[reg.index("/v") + 1] == "com.yoliyoli.familiar.engine" and "--preset familiar-engine" in reg[reg.index("/d") + 1]
    m = json.loads((dd / "familiar-install.json").read_text())
    assert m["by"] == "familiar" and m["fresh_terminal"] is True and m["service"]["kind"] == "runkey" and m["service"]["name"] == "com.yoliyoli.familiar.engine"
    assert m["path_entry"].endswith("current\\bin") or m["path_entry"].endswith("current/bin")
    assert m["data_dir"] == str(dd) and m["preset"] == "familiar-engine"
    assert any(l.startswith("PROGRESS:") for l in lines)


def test_progress_lines_follow_the_shared_contract(tmp_path):
    """PROGRESS 契约（与 install_engine.sh 的 progress() 同一份，字段名与取值口径必须一字不差）：
    model 段第一条在第一次 tick 之前（原来要等 10 秒才有一行）、键是 stage（老的 step 已换掉）、
    terminal 段拿不到总大小就不写 total_gb / eta_min / percent，而不是写 0。"""
    code, lines, calls, dd = run_installer(tmp_path, ["--yes"])
    assert code == 0, lines
    prog = [json.loads(l[len("PROGRESS:"):]) for l in lines if l.startswith("PROGRESS:")]
    assert prog, lines
    for p in prog:
        assert set(p) <= CONTRACT, p
        assert p["text"] and isinstance(p["text"], str), p

    # 1) model 段的初始行：紧跟「==> [model] …」，在 sleep 之前
    model_at = next(i for i, l in enumerate(lines) if l.startswith("==> [model]"))
    first = next(i for i, l in enumerate(lines) if l.startswith("PROGRESS:") and json.loads(l[9:])["stage"] == "model")
    assert first == model_at + 1, lines[model_at:model_at + 3]
    head = json.loads(lines[first][9:])
    assert head["done_gb"] == 0 and head["percent"] == 0 and "开始下载模型" in head["text"]
    assert head["step_index"] == 4 and head["step_total"] == 6

    # 2) terminal 段：stage=download，只有 done_gb / mbps（这一段上游没给总大小）
    dl = [p for p in prog if p["stage"] == "download"]
    assert dl, prog
    for p in dl:
        assert "done_gb" in p and "mbps" in p
        assert "total_gb" not in p and "eta_min" not in p and "percent" not in p, p
        assert p["step_index"] == 3 and p["step_total"] == 6, p

    # 3) model 段的后续行带总量 / 百分比 / 还要多久；4) 最后一行 stage=done 收进度条
    later = [p for p in prog if p["stage"] == "model" and "total_gb" in p]
    assert later and all(p["total_gb"] > 0 and 0 <= p["percent"] <= 100 and "eta_min" in p and p["step_index"] == 4 for p in later), later
    assert prog[-1]["stage"] == "done" and prog[-1]["percent"] == 100, prog[-1]


def test_existing_strata_is_not_reinstalled_and_not_claimed(tmp_path):
    code, lines, calls, dd = run_installer(tmp_path, ["--yes"], prior_terminal=True)
    assert code == 0
    assert not any(c[0] in ("fetch", "powershell.exe") for c in calls), "已有 Terminal 不重装"
    m = json.loads((dd / "familiar-install.json").read_text())
    assert m["fresh_terminal"] is False and "path_entry" not in m, "原来就有的 Strata：卸载时不删程序、权重和 PATH"


def test_rerun_keeps_the_first_runs_ownership_verdict(tmp_path):
    run_installer(tmp_path, ["--yes"])
    code, lines, calls, dd = run_installer(tmp_path, ["--yes"], prior_terminal=False)
    assert json.loads((dd / "familiar-install.json").read_text())["fresh_terminal"] is True


def test_failed_download_is_classified_with_a_next_step(tmp_path):
    code, lines, calls, dd = run_installer(tmp_path, ["--yes"], rc=1, log_text="error: No space left on device\n")
    assert code == 1
    f = json.loads(next(l for l in lines if l.startswith("FAILURE:"))[8:])
    assert f["step"] == "model" and f["class"] == "disk" and f["next"]
    fail_at = [i for i, l in enumerate(lines) if l.startswith("STEP:fail:model:")]
    assert fail_at and lines.index(next(l for l in lines if l.startswith("FAILURE:"))) < fail_at[0], "FAILURE 行在 STEP:fail 之前"


@pytest.mark.parametrize("step", ["terminal", "model"])
@pytest.mark.parametrize("stop_error", [None, OSError("taskkill 不可用")])
def test_stalled_download_reports_failure_without_waiting_for_a_live_process(tmp_path, monkeypatch, step, stop_error):
    stopped = []

    def stop_tree(pid):
        stopped.append(pid)
        if stop_error:
            raise stop_error
        return False

    monkeypatch.setattr(engine_win.oscompat, "stop_tree", stop_tree)
    monkeypatch.setattr(FakeProc, "pid", 12345, raising=False)
    monkeypatch.setattr(FakeProc, "poll", lambda self: None)
    monkeypatch.setattr(FakeProc, "wait", lambda self: pytest.fail("卡住后仍在等进程退出"))
    code, lines, _, _ = run_installer(tmp_path, ["--yes"], prior_terminal=step == "model", ENGINE_STALL_S="0")
    assert code == 1 and stopped == [12345]
    assert any("后台" in line for line in lines)
    failure = json.loads(next(line for line in lines if line.startswith("FAILURE:"))[8:])
    assert failure["step"] == step and failure["class"] == "network"
    assert lines[-1].startswith(f"STEP:fail:{step}:")


def test_engine_that_never_answers_fails_with_startup_class(tmp_path):
    code, lines, calls, dd = run_installer(tmp_path, ["--yes"], probe_after=10 ** 9, ENGINE_WAIT_S="10")
    assert code == 1
    assert json.loads(next(l for l in lines if l.startswith("FAILURE:"))[8:])["class"] == "startup"


def test_unknown_arg_and_bad_port_exit_2(tmp_path):
    assert run_installer(tmp_path, ["--nope"])[0] == 2
    assert run_installer(tmp_path, ["--port", "99999", "--plan"])[0] == 2


# ---------- 装完的标记能被卸载执行器认出来 ----------


def test_marker_written_by_the_installer_drives_the_uninstall(tmp_path, monkeypatch):
    code, lines, calls, dd = run_installer(tmp_path, ["--yes"])
    assert code == 0 and dd.is_dir()
    (dd / "Strata-data").mkdir(exist_ok=True)
    (dd / "Strata-data" / "weights").write_text("w")
    ran = []
    monkeypatch.setattr(uninstall_exec, "_run", lambda argv, timeout=30: (ran.append(list(argv)) or (0, "", "")))
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "USERPROFILE": str(home), "LOCALAPPDATA": str(tmp_path / "lad"), "APPDATA": str(tmp_path / "ad")}
    step = next(s for s in uninstall.manifest()["steps"] if s["id"] == "engine-by-familiar")
    rs = uninstall_exec.run_steps([step], env=env, platform="win32")
    assert not [r for r in rs if r["status"] == "failed"], rs
    assert not dd.exists(), "Familiar 全新装的 Terminal：目录和权重一起删"
    assert any(c[:2] == ["reg", "delete"] and "com.yoliyoli.familiar.engine" in c for c in ran)
    assert any(c[0] == "powershell.exe" and "SetEnvironmentVariable" in c[-1] for c in ran), "用户 PATH 里 install.ps1 加的那一项去掉"
    assert any(c[-2:] == ["launch", "--stop"] for c in ran)


# ---------- 不可用提示：事实和建议分开说，拼接后不重复；旧词「加入码」已清 ----------
@needs_bash
def test_fail_reason_and_next_step_do_not_repeat_each_other(tmp_path):
    """reason 只说硬件 / 系统事实，next 只说建议动作：端上把两段拼起来时不许出现
    「这台机器跑不动 Strata 这台机器跑不了 Strata」这种同一句话说两遍。"""
    bad = plan_for(tmp_path, amd="AMD Radeon RX 5700 XT, 8192", mem=64)  # 不在支持清单里的 AMD 卡
    assert not bad["ok"] and bad["class"] == "gpu_unsupported"
    assert "Radeon" in bad["reason"] and "跑不动 Strata" not in bad["reason"], bad["reason"]
    assert "跑不了" not in bad["next"] and "跑不动" not in bad["next"], bad["next"]
    assert "算力链接" in bad["next"]  # 建议动作里点明「朋友共享的机器给你算力链接」
    tiny = plan_for(tmp_path, smi="NVIDIA GeForce RTX 3050, 8192", mem=16)  # 内存太小
    assert not tiny["ok"] and tiny["class"] == "memory"
    assert "内存不够放下这个模型" not in tiny["next"], tiny["next"]
    # 拼接后的整句：同一条判定不许出现两次（判据放在两种说法上，不硬编码整句）
    for p in (bad, tiny):
        line = f"{p['reason']} {p['next']}"
        for phrase in ("这台机器跑不动", "这台机器跑不了", "内存不够放下这个模型"):
            assert line.count(phrase) == 0, (phrase, line)


@needs_bash
def test_engine_texts_use_the_new_word_for_a_share_code():
    """用户可见文案里「加入码」已经统一改叫「算力链接」（两边脚本 + Windows 版同一份词表）。"""
    for cls in ("gpu_unsupported", "memory", "memory_untested", "manual_model"):
        assert "加入码" not in engine_win.next_for(cls, "D", "L"), cls
        assert "加入码" not in sh_call("next_for", cls), cls
    for name in ("install_engine.sh", "detect_engines.sh"):
        text = (Path(__file__).resolve().parents[1] / "scripts" / name).read_text(encoding="utf-8")
        assert "加入码" not in text, f"{name} 里还有旧词「加入码」"
