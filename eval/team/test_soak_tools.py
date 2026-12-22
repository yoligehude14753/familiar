"""WP-08 工具层测试：`tools/group/soak_rw.py`（读写混合长程压测）与 `tools/group/wake_soak.py`
（随机唤醒长稳）的口径修复。

为什么放在 `eval/team` 而不是 `core/tests`：这两个脚本是**评测/长稳工具**，不属于 Core 运行时；
而它们的行为（0 丢行、0 死锁、崩溃去重口径）正是 §4 Suite T5 要验收的东西，所以跟金标放在一起。

三段：

1. `test_soak_rw_rejects_tmp_output`（永远跑，<1s）：输出目录落在 `/tmp` 一类禁写区必须退出码 4，
   且连目录都不许建——DoD 的「产物不落 /tmp」是**硬闸门**，不是事后扫描。
2. `test_soak_rw_short_run`（门控，默认跳过）：`FAMILIAR_BENCH_SOAK=1` 时跑短版压测
   （`--duration` 取 `FAMILIAR_BENCH_SOAK_SECONDS`，默认 45），断言 5 条不变量全绿、
   产物落在 `<repo>/.familiar-bench/runs/<run_id>/`、`/tmp` 零新增。常规门禁不受影响。
3. `test_wake_soak_*`（永远跑，<1s，纯离线）：用假 adb 回放 logcat 窗口，验证
   ① 游标跨重启不重复计数；② `app_pid` 判定表（真崩 / 重复命中 / 不可归因 / 进程消失）。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
TOOLS = os.path.join(REPO, "tools", "group")
BENCH = os.path.join(REPO, ".familiar-bench")
SOAK_RW = os.path.join(TOOLS, "soak_rw.py")
WAKE_SOAK = os.path.join(TOOLS, "wake_soak.py")
PKG = "dev.yoli.pam"


def _scratch(tag: str) -> str:
    """离线测试的工作目录：仓库内的 `.familiar-bench/scratch/`（已 gitignore），不碰 /tmp。"""
    path = os.path.join(BENCH, "scratch", f"{tag}-{os.getpid()}")
    shutil.rmtree(path, ignore_errors=True)
    os.makedirs(path, exist_ok=True)
    return path


def _venv_python() -> str:
    """优先用跑测试的这个解释器（它已经能 import pam）；退化时用 core 的 venv。"""
    if sys.version_info >= (3, 12):
        return sys.executable
    fallback = "/Users/yoligehude/Documents/familiar-group-wt/core/.venv/bin/python"
    return fallback if os.path.isfile(fallback) else sys.executable


def _env_with_pam() -> dict:
    env = dict(os.environ)
    src = os.path.join(REPO, "core", "src")
    env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return env


# ---------------------------------------------------------------- soak_rw：禁写区闸门
def test_soak_rw_rejects_tmp_output():
    """`--out-root /tmp/...` 必须退出 4（`bench_out_forbidden`），且真的没建出目录。"""
    if not os.path.isfile(SOAK_RW):
        pytest.fail(f"缺 {SOAK_RW}：读写混合压测脚本未实现")
    target = "/tmp/wp08-soak-must-not-exist"
    if os.path.exists(target):
        shutil.rmtree(target, ignore_errors=True)
    proc = subprocess.run(
        [_venv_python(), SOAK_RW, "--duration", "1", "--out-root", target, "--quiet"],
        capture_output=True, text=True, env=_env_with_pam(), timeout=120,
    )
    assert proc.returncode == 4, (
        f"期望退出码 4（落在禁写区）；实际 {proc.returncode}\nstdout={proc.stdout[-800:]}\nstderr={proc.stderr[-800:]}")
    assert "bench_out_forbidden" in (proc.stdout + proc.stderr)
    assert not os.path.exists(target), f"/tmp 下不该被建出目录：{target}"


# ---------------------------------------------------------------- soak_rw：短版长压测（门控）
def test_soak_rw_short_run():
    """`FAMILIAR_BENCH_SOAK=1` 时跑短版读写混合压测（默认 45s），断言 DoD 的四条 + /tmp 零输出。"""
    if not os.environ.get("FAMILIAR_BENCH_SOAK"):
        pytest.skip("未设置 FAMILIAR_BENCH_SOAK：短版长压测默认不进常规门禁"
                    "（`FAMILIAR_BENCH_SOAK=1 FAMILIAR_BENCH_SOAK_SECONDS=45 pytest eval/team/test_soak_tools.py`）")
    if not os.path.isfile(SOAK_RW):
        pytest.fail(f"缺 {SOAK_RW}：读写混合压测脚本未实现")

    duration = os.environ.get("FAMILIAR_BENCH_SOAK_SECONDS", "45")
    run_id = f"pytest-soak-{os.getpid()}"
    tmp_before = set(os.listdir("/tmp"))
    proc = subprocess.run(
        [_venv_python(), SOAK_RW, "--duration", duration, "--writers", "6", "--readers", "8",
         "--reviews", "4", "--run-id", run_id, "--quiet"],
        capture_output=True, text=True, env=_env_with_pam(),
        timeout=int(float(duration)) + 180,
    )
    tmp_after = set(os.listdir("/tmp"))
    assert proc.returncode == 0, (
        f"压测不变量未通过（退出码 {proc.returncode}）：\nstdout={proc.stdout[-1500:]}\nstderr={proc.stderr[-1500:]}")

    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("SUMMARY_JSON: ")), "")
    assert line, f"没有 SUMMARY_JSON 输出：{proc.stdout[-800:]}"
    summary = json.loads(line[len("SUMMARY_JSON: "):])

    inv = summary["invariants"]
    assert inv == {
        "no_lost_rows": True, "no_corrupt_jsonl": True, "no_deadlock": True,
        "no_zombie_version": True, "no_tmp_output": True,
    }, f"不变量未全绿：{inv}"

    counters = summary["counters"]
    assert counters["rows_missing"] == 0 and counters["rows_dup"] == 0
    assert counters["rows_found"] == counters["rows_planned"] > 0
    assert counters["bad_lines"] == 0 and counters["lock_errors"] == 0
    assert counters["review_timeout"] > 0 and counters["review_cancelled"] > 0, (
        f"故意超时/取消没有真的触发：timeout={counters['review_timeout']} cancel={counters['review_cancelled']}")
    assert summary["zombie_versions"] == []

    run_dir = os.path.join(BENCH, "runs", run_id)
    assert os.path.isfile(os.path.join(run_dir, "summary.json")), f"缺 summary.json：{run_dir}"
    assert os.path.isfile(os.path.join(run_dir, "timeline.jsonl")), f"缺 timeline.jsonl：{run_dir}"
    assert os.path.commonpath([os.path.realpath(run_dir), os.path.realpath(REPO)]) == os.path.realpath(REPO)
    for token in ("/tmp/", "/var/tmp/", "/dev/shm/"):
        assert token not in str(summary["artifacts"]["dir"]), f"产物落在禁写区：{summary['artifacts']['dir']}"

    fresh = {name for name in (tmp_after - tmp_before) if any(k in name for k in ("soak_rw", "bench", "run-", run_id))}
    assert not fresh, f"/tmp 出现压测相关新文件：{sorted(fresh)[:5]}"
    assert summary["tmp_hits"] == [], f"脚本自检发现 /tmp 命中：{summary['tmp_hits']}"


# ---------------------------------------------------------------- wake_soak：假 adb 回放
def _load_wake_soak():
    spec = importlib.util.spec_from_file_location("wake_soak_under_test", WAKE_SOAK)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class FakeDevice:
    """离线 adb：把 `run(cmd, timeout)` 换成按命令内容回放的假设备。

    `logcat` 永远回同一个滑动窗口（这就是真实 `logcat -d -t 600` 的行为），
    `pidof` 回当前 `pid`；`pid_fails=True` 时回 adb 层错误（进程号不可信）。
    """

    def __init__(self, logcat: str = "", pid: str = "111"):
        self.logcat = logcat
        self.pid = pid
        self.pid_fails = False
        self.calls: list[list[str]] = []

    def run(self, cmd, timeout: int = 25):  # 与真实 run 同签名（timeout 备用）
        self.calls.append(list(cmd))
        joined = " ".join(cmd)
        if "get-state" in joined:
            return 0, "device"
        if "reverse" in joined:
            return 0, ""
        if "dumpsys power" in joined:
            return 0, "mWakefulness=Awake"
        if "pidof" in joined:
            if self.pid_fails:
                return 1, "adb: device offline"
            if not self.pid:
                return 1, ""
            return 0, self.pid + "\n"
        if "logcat" in joined:
            return 0, self.logcat
        if "dumpsys meminfo" in joined:
            return 0, "TOTAL PSS: 204800\n"
        if "dumpsys battery" in joined:
            return 0, "level: 88\ntemperature: 305\n"
        return 0, ""


def _fatal(pkg: str, pid: str, tail: str) -> str:
    """一段线程时间的 FATAL 日志（带 `Process: <pkg>, PID: <pid>`），和真机 logcat 同形。"""
    return (
        f"12-12 10:00:01.123  4242  4242 E AndroidRuntime: FATAL EXCEPTION: main\n"
        f"12-12 10:00:01.123  4242  4242 E AndroidRuntime: Process: {pkg}, PID: {pid}\n"
        f"12-12 10:00:01.123  4242  4242 E AndroidRuntime: java.lang.IllegalStateException: {tail}\n"
        f"12-12 10:00:01.123  4242  4242 E AndroidRuntime: \tat dev.yoli.pam.Main.onCreate(Main.kt:42)\n"
    )


def _namespace(out: str, minutes: float = 1) -> argparse.Namespace:
    return argparse.Namespace(
        device="192.168.1.6:37037", pkg=PKG, port=18820, hours=0, minutes=minutes,
        out=out, min_gap=1.0, max_gap=2.0, max_fail=5, allow_unsafe=False,
        ui_every=10**9, crash_sig_cap=5000, dry_run=False,
    )


def _soak(module, out: str, fake: FakeDevice):
    module.run = fake.run
    return module.Soak(_namespace(out))


def test_wake_soak_cursor_survives_restart(monkeypatch):
    """游标跨重启：同一个 `--out` 重启后，滑动窗口里的同一段 FATAL **不再**计一次崩溃。

    FIX-08 只在内存里记签名，脚本一重启集合清空 → 老日志被重新读成新崩溃（长稳跑几天会虚增）。
    FIX-09 从 soak.jsonl 回放签名后，重启的第一轮就该认出来。
    """
    if not os.path.isfile(WAKE_SOAK):
        pytest.fail(f"缺 {WAKE_SOAK}")
    module = _load_wake_soak()
    out = _scratch("wake-soak-cursor")
    logcat = _fatal(PKG, "111", "first boom")

    first = FakeDevice(logcat=logcat, pid="111")
    soak1 = _soak(module, out, first)
    soak1.cycle(1, 1.0)
    soak1.cycle(2, 1.0)  # 同一进程、同一段日志：签名去重 → 不算崩溃
    assert soak1.stats["crash_real"] == 1, f"首轮应记 1 次真崩，实际 {soak1.stats['crash_real']}"
    assert soak1.stats["crash"] == 1, f"命中 FATAL 的轮数应为 1（第二轮被签名去重），实际 {soak1.stats['crash']}"
    soak1.jsonl.close()
    soak1.csv.close()

    # ---- 重启：新进程、同一个 out 目录、同一段 logcat ----
    second = FakeDevice(logcat=logcat, pid="111")
    soak2 = _soak(module, out, second)
    assert soak2.resumed_rows >= 1, f"没有回放既有 soak.jsonl（resumed_rows={soak2.resumed_rows}）"
    soak2.cycle(1, 1.0)
    soak2.cycle(2, 1.0)
    assert soak2.stats["crash"] == 0, (
        f"重启后又把老日志读成新崩溃：crash={soak2.stats['crash']}（crash_real={soak2.stats['crash_real']}）")
    assert soak2.stats["crash_real"] == 0 and soak2.stats["crash_dup"] == 0
    soak2.jsonl.close()
    soak2.csv.close()

    rows = [json.loads(line) for line in open(os.path.join(out, "soak.jsonl"), encoding="utf-8") if line.strip()]
    assert len(rows) == 4 and sum(1 for r in rows if r.get("crash_real")) == 1
    # 未截断的签名必须落盘：回放要逐字一致，截断到 160 字就可能漏判
    assert any(r.get("crash_sig_full") for r in rows)


def test_wake_soak_app_pid_verdicts():
    """`app_pid` 判定表：换进程号=真崩；同号新崩溃=重复命中；pid 查不到=不可归因；进程消失=真崩。"""
    if not os.path.isfile(WAKE_SOAK):
        pytest.fail(f"缺 {WAKE_SOAK}")
    module = _load_wake_soak()
    out = _scratch("wake-soak-pid")
    fake = FakeDevice(pid="111")
    soak = _soak(module, out, fake)

    # ① 首轮：进程 111 崩了一次 → 真崩
    fake.logcat = _fatal(PKG, "111", "boom-1")
    soak.cycle(1, 1.0)
    assert soak.stats["crash_real"] == 1, soak.stats
    assert soak.last_pid == "111"

    # ② 第二轮：同一段日志被滑动窗口又读一次 → 签名去重，连「重复命中」都不该记（ok=true）
    soak.cycle(2, 1.0)
    assert soak.stats["crash"] == 1 and soak.stats["crash_real"] == 1
    assert soak.stats["crash_dup"] == 0, "同段日志由签名消化，不该算重复命中"

    # ③ 第三轮：同一个进程实例里又崩了另一次（新签名、pid 没变）→ 重复命中，不是真崩
    fake.logcat = _fatal(PKG, "111", "boom-2")
    soak.cycle(3, 1.0)
    assert soak.stats["crash_dup"] == 1, f"同 pid 的新崩溃应记重复命中：{soak.stats}"
    assert soak.stats["crash_real"] == 1

    # ④ 第四轮：进程重启成 222 后又崩（新签名）→ 真崩
    fake.logcat = _fatal(PKG, "222", "boom-3")
    fake.pid = "222"
    soak.cycle(4, 1.0)
    assert soak.stats["crash_real"] == 2, f"进程换实例后崩必须算真崩：{soak.stats}"
    assert soak.last_pid == "222"

    # ⑤ 第五轮：pid 查询失败（adb offline）+ 新签名 → 不可归因，既不算真崩也不算重复命中
    fake.logcat = _fatal(PKG, "222", "boom-4")
    fake.pid_fails = True
    soak.cycle(5, 1.0)
    assert soak.stats["crash_unattributed"] == 1, f"pid 不可信时应记不可归因：{soak.stats}"
    assert soak.stats["crash_real"] == 2, "pid 查不到时不得凭空多算一次真崩"
    assert soak.last_pid == "222", "pid 不可信时不能把游标清空（否则下一次真崩会被误判成重复命中）"
    assert soak.stats["pid_query_failed"] == 1

    # ⑥ 第六轮：进程不见了（pidof 干净返回空）+ 新签名 → 真崩（崩掉后没起来）
    fake.pid_fails = False
    fake.pid = ""
    fake.logcat = _fatal(PKG, "222", "boom-5")
    soak.cycle(6, 1.0)
    assert soak.stats["crash_real"] == 3, f"进程消失必须算真崩：{soak.stats}"

    soak.jsonl.close()
    soak.csv.close()

    rows = [json.loads(line) for line in open(os.path.join(out, "soak.jsonl"), encoding="utf-8") if line.strip()]
    real_cycles = [r["cycle"] for r in rows if r.get("crash_real")]
    assert real_cycles == [1, 4, 6], f"真崩轮次应为 1/4/6，实际 {real_cycles}"
    dup_cycles = [r["cycle"] for r in rows if r.get("crash_dup")]
    assert dup_cycles == [3], f"重复命中轮次应为 3，实际 {dup_cycles}"
    unattributed_cycles = [r["cycle"] for r in rows if r.get("crash_unattributed")]
    assert unattributed_cycles == [5], f"不可归因轮次应为 5，实际 {unattributed_cycles}"
    # 重复命中/不可归因都必须是 ok=true（不算失败轮），只有真崩才是 ok=false
    assert [r.get("ok") for r in rows] == [False, True, True, False, True, False], [r.get("ok") for r in rows]
