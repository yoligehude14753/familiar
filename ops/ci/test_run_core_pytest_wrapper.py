#!/usr/bin/env python3
"""ops/run_core_pytest.sh 的离线回归样例（不启动真实 pytest，用假解释器喂日志）。

覆盖 A00-2 的汇总解析规则：只认 pytest 最终 short test summary info 的 FAILED/ERROR 测试节点；
程序捕获日志里的 `ERROR    pam.x:...` 不算测试 ERROR；collection / setup ERROR、无 summary、
墙钟熔断仍按失败处理；白名单差集语义不变。另外验证 A00-1 的短 basetemp 形式与退出清理。

用法：python3 ops/ci/test_run_core_pytest_wrapper.py
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WRAPPER = REPO / "ops" / "run_core_pytest.sh"

FAKE = """#!/usr/bin/env bash
printf '%s\\n' "$@" >"$FAKE_ARGS_FILE"
cat "$FAKE_OUT_FILE"
exit "$(cat "$FAKE_RC_FILE")"
"""

CAPTURED_ERROR = (
    "2026-12-21 23:25:52 ERROR    pam.browser:manager.py:428 connect failed\n"
    "2026-12-21 23:25:53 ERROR    pam.agent:turn_stream.py:196 stream dropped\n"
)


def run_wrapper(case: str, output: str, rc: int, whitelist: str = "", extra=()):
    """在临时假仓库里跑包装器；返回 (rc, stdout+stderr, basetemp 路径)。"""
    with tempfile.TemporaryDirectory(prefix="rc6-w01-") as td:
        t = Path(td)
        (t / "ops").mkdir()
        (t / "core").mkdir()
        shutil.copy2(WRAPPER, t / "ops" / "run_core_pytest.sh")
        fake = t / "fake-python"
        fake.write_text(FAKE, encoding="utf-8")
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        out_file = t / "out.txt"
        out_file.write_text(output, encoding="utf-8")
        rc_file = t / "rc.txt"
        rc_file.write_text(str(rc), encoding="utf-8")
        args_file = t / "args.txt"
        wl = t / "whitelist.txt"
        wl.write_text(whitelist, encoding="utf-8")
        env = {
            **os.environ,
            "PY": str(fake),
            "FAKE_OUT_FILE": str(out_file),
            "FAKE_RC_FILE": str(rc_file),
            "FAKE_ARGS_FILE": str(args_file),
        }
        cmd = [
            "bash",
            str(t / "ops" / "run_core_pytest.sh"),
            "--quick-gate",
            "--jobs",
            "0",
            "--lock",
            str(t / "lock"),
            "--whitelist",
            str(wl),
            *extra,
        ]
        p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30)
        args = args_file.read_text(encoding="utf-8").splitlines()
        bt = next(a.split("=", 1)[1] for a in args if a.startswith("--basetemp="))
        existed = os.path.isdir(bt)
        # 包装器用 --keep-basetemp 时目录要保留给调用方检查，这里手动清掉。
        if "--keep-basetemp" in extra:
            shutil.rmtree(bt, ignore_errors=True)
        return p.returncode, p.stdout + p.stderr, bt, existed


def check(name: str, cond: bool, detail: str = "") -> None:
    if not cond:
        raise AssertionError(f"{name} 失败{('：' + detail) if detail else ''}")
    print(f"ok  {name}")


def main() -> int:
    # 1) 真实失败 + captured ERROR 日志：只有真实失败被统计；白名单内 → exit 0
    out = (
        "=========================== short test summary info ============================\n"
        "FAILED tests/test_a.py::test_real_fail - AssertionError: boom\n"
        "=================== 1 failed, 1 passed, 2 warnings in 0.12s ====================\n"
        + CAPTURED_ERROR
    )
    rc, text, bt, existed = run_wrapper("case1", out, 1, "tests/test_a.py::test_real_fail\n")
    check("case1 白名单内真实失败+captured ERROR → 0", rc == 0, f"rc={rc}\n{text}")
    check("case1 captured ERROR 未计入", "ERROR 0 条" in text, text)
    check("case1 basetemp 短且已清理", bool(re.fullmatch(r"/tmp/pt-[A-Za-z0-9]{8}", bt)) and not os.path.exists(bt), bt)

    # 2) 纯 captured ERROR，pytest rc=0 → 通过
    rc, text, _, _ = run_wrapper("case2", CAPTURED_ERROR + "5 passed in 0.05s\n", 0)
    check("case2 纯 captured ERROR + 通过 → 0", rc == 0, f"rc={rc}\n{text}")

    # 3) setup ERROR → 失败
    out = (
        "=========================== short test summary info ============================\n"
        "ERROR tests/test_a.py::test_setup - RuntimeError: fixture broke\n"
        "============================== 1 error in 0.05s ===============================\n"
        + CAPTURED_ERROR
    )
    rc, text, _, _ = run_wrapper("case3", out, 1)
    check("case3 setup ERROR → 1", rc == 1 and "tests/test_a.py::test_setup" in text, f"rc={rc}\n{text}")

    # 4) collection ERROR → 失败
    out = (
        "=========================== short test summary info ============================\n"
        "ERROR tests/test_bad.py - ImportError: cannot import name 'nope'\n"
        "============================== 1 error in 0.05s ===============================\n"
    )
    rc, text, _, _ = run_wrapper("case4", out, 2)
    check("case4 collection ERROR → 1", rc == 1 and "tests/test_bad.py" in text, f"rc={rc}\n{text}")

    # 5) pytest 被 kill / 无 summary → 基础设施失败 exit 3
    rc, text, _, _ = run_wrapper("case5", "running...\nKilled\n", 1)
    check("case5 非零且无 summary → 3", rc == 3, f"rc={rc}\n{text}")

    # 6) 白名单内失败保留差集语义（仍 exit 0，并标出 FAILED 1 条）
    out = (
        "=========================== short test summary info ============================\n"
        "FAILED tests/test_a.py::test_known - AssertionError: known\n"
        "============================== 1 failed in 0.05s ===============================\n"
    )
    rc, text, _, _ = run_wrapper("case6", out, 1, "tests/test_a.py::test_known\n")
    check("case6 白名单内失败 → 0", rc == 0 and "FAILED 1 条" in text, f"rc={rc}\n{text}")

    # 7) 新增失败 → 必须失败 exit 1
    rc, text, _, _ = run_wrapper("case7", out, 1)
    check("case7 白名单外失败 → 1", rc == 1 and "tests/test_a.py::test_known" in text, f"rc={rc}\n{text}")

    # 8) 墙钟熔断（rc=124）→ exit 3
    rc, text, _, _ = run_wrapper("case8", "partial\n", 124)
    check("case8 rc=124 → 3", rc == 3, f"rc={rc}\n{text}")

    # 9) --keep-basetemp 保留，且短路径符合预期
    rc, text, bt, existed = run_wrapper("case9", CAPTURED_ERROR + "1 passed\n", 0, extra=("--keep-basetemp",))
    check("case9 --keep-basetemp 保留且路径短", rc == 0 and existed and bool(re.fullmatch(r"/tmp/pt-[A-Za-z0-9]{8}", bt)), bt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
