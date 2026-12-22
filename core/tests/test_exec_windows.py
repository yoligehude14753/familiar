# Windows 本机核（win-solo）上助理跑命令：用 PowerShell、不碰 getuid / killpg、子进程带上 Windows 必需的系统变量，停止时 taskkill 整棵树。
# 本机不是 Windows：把 procs.WINDOWS 打开、去掉 os.getuid / os.killpg 模拟，shell 换成本机 Python 真跑一遍。
# 运行：cd core && uv run pytest tests/test_exec_windows.py -q
from __future__ import annotations

import asyncio
import base64
import os
import subprocess
import sys

import pytest

from pam.base import oscompat
from pam.guard import rlimits
from pam.runtime import procs


def _decoded(argv: list[str]) -> str:
    return base64.b64decode(argv[-1].split("'")[1]).decode("utf-8")


def test_windows_shell_is_powershell(monkeypatch):
    monkeypatch.setattr(procs, "WINDOWS", True)
    monkeypatch.setattr(procs.shutil, "which", lambda n: r"C:\Program Files\PowerShell\7\pwsh.exe" if n == "pwsh" else None)
    cmd = 'Get-ChildItem "报告 v2" | Select-Object Name; echo \'done\''
    argv = procs.shell_argv(cmd)
    assert argv[0].endswith("pwsh.exe") and "/bin/sh" not in argv
    assert argv[1:7] == ["-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command"]
    text = _decoded(argv)
    assert text == procs.PS_HEAD + cmd + procs.PS_TAIL  # 命令原样，不用转义引号；输出 UTF-8，失败带回退出码
    assert "OutputEncoding" in procs.PS_HEAD and "exit $LASTEXITCODE" in procs.PS_TAIL


def test_windows_powershell_fallback(monkeypatch):
    monkeypatch.setattr(procs, "WINDOWS", True)
    monkeypatch.setattr(procs.shutil, "which", lambda n: None)
    monkeypatch.setenv("SYSTEMROOT", r"D:\Win")
    assert procs.powershell() == os.path.join(r"D:\Win", "System32", "WindowsPowerShell", "v1.0", "powershell.exe")


def test_posix_shell_unchanged(monkeypatch):
    monkeypatch.setattr(procs, "WINDOWS", False)
    monkeypatch.setattr(oscompat, "WINDOWS", False)
    assert procs.shell_argv("echo hi") == ["/bin/sh", "-c", "echo hi"]
    assert procs._spawn_opts() == {"start_new_session": True}


def test_rlimits_env_without_getuid(monkeypatch):
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    monkeypatch.delattr(os, "getuid", raising=False)
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    assert rlimits.env({"PATH": "x"}) == {"PATH": "x"}


async def test_exec_runs_and_stops_on_windows(app, monkeypatch):
    monkeypatch.setattr(procs, "WINDOWS", True)
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    monkeypatch.setattr(procs, "shell_argv", lambda c: [sys.executable, "-c", c])  # 本机没有 PowerShell：换成 Python 当 shell
    monkeypatch.delattr(os, "getuid", raising=False)
    monkeypatch.delattr(os, "killpg", raising=False)
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT")
    killed = []
    real_run = subprocess.run

    def run(argv, **kw):
        if argv[0] != "taskkill":
            return real_run(argv, **kw)
        killed.append(argv)
        os.kill(int(argv[argv.index("/PID") + 1]), oscompat.SIGKILL)  # 替 taskkill 收掉真进程
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", run)

    def live(pids):  # Windows 的进程查询（Toolhelp / OpenProcess）在 Linux 上没有：换成读 /proc
        def state(p):
            try:
                with open(f"/proc/{p}/stat", encoding="ascii") as f:
                    return f.read().rpartition(")")[2].split()[0]
            except OSError:
                return "gone"
        return [p for p in pids if state(p) not in ("gone", "Z")]

    monkeypatch.setattr(oscompat, "tree_pids", lambda pid: [pid])
    monkeypatch.setattr(oscompat, "running", live)
    monkeypatch.setattr(rlimits, "wrap", lambda limits, argv: argv)  # Windows 上没有 systemd-run；Linux 测试机上别给包一层 scope

    out = await app.procs.run("s1", "import os;print(os.environ['SYSTEMROOT'], os.environ['PATHEXT'], os.environ['USERPROFILE'])")
    assert out["exit_code"] == 0, out
    assert out["output"].split() == [r"C:\Windows", ".COM;.EXE;.BAT", str(app.ws.root)]

    bg = await app.procs.run("s1", "import time;print('go',flush=True);time.sleep(60)", yield_ms=300)
    assert bg["status"] == "running_in_background"
    r = app.procs.kill("s1", bg["proc_id"])
    assert (r["status"], r["reason_code"]) == ("stopping", "stopping")  # 进程真退出前只标「停止中」
    item = app.procs.items[bg["proc_id"]]
    for _ in range(100):  # 停止在后台去做：先不带 /F 的 taskkill /T（这里的替身会把真进程收掉），进程退了就不再 /F
        if killed and item["status"] != "running":
            break
        await asyncio.sleep(0.05)
    assert killed and killed[0][0] == "taskkill" and killed[0][-1] == "/T" and "/F" not in killed[0] and str(bg["pid"]) in killed[0]
    assert (item["status"], item["reason_code"]) == ("failed", "killed")


@pytest.mark.skipif(sys.platform != "win32", reason="需要真 PowerShell")
def test_powershell_errors_are_plain_text_and_exit_code_kept():
    r = subprocess.run(procs.shell_argv("printf nope; exit 3"), capture_output=True, stdin=subprocess.DEVNULL)
    err = r.stderr.decode("utf-8", "replace")
    assert r.returncode == 3 and "CLIXML" not in err and "printf" in err
    r = subprocess.run(procs.shell_argv("echo '中文 \"q\"'"), capture_output=True, stdin=subprocess.DEVNULL)
    assert r.stdout.decode("utf-8").strip() == '中文 "q"'
