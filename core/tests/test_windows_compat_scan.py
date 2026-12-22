# CI 全在 Mac 上，Windows 才有的错只在真机上暴露（0.3.9.37–0.3.9.46 本机核一启动就崩）。这里静态扫描 core/src，
# 只有 POSIX 才有、或在 Windows 上行为不同的调用必须走 pam.oscompat。文本编码不在这里管：Windows 上 Python 一律 -X utf8 起（windows/src/local-core.ts）。
# 扫的是语法树：字符串里的脚本（例如 uninstall.py 交给系统跑的那段）不算。设计见 docs/design/windows-core.md。
# 运行：cd core && uv run pytest tests/test_windows_compat_scan.py -q
from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
# 不 import pam、由启动脚本按路径直接跑的独立脚本：自己处理平台差异（不能用 oscompat）
STANDALONE = {"pam/base/oscompat.py", "pam/core_env.py", "pam/datalife/uninstall_exec.py"}

BANNED_ATTRS = {
    ("os", "fork"), ("os", "forkpty"), ("os", "setsid"), ("os", "setpgrp"), ("os", "getpgid"), ("os", "killpg"),
    ("os", "getuid"), ("os", "geteuid"), ("os", "getgid"), ("os", "getegid"), ("os", "nice"), ("os", "chown"),
    ("signal", "SIGKILL"), ("signal", "SIGHUP"), ("signal", "SIGUSR1"), ("signal", "SIGUSR2"), ("signal", "SIGALRM"),
    ("signal", "SIGCHLD"), ("signal", "SIGQUIT"), ("signal", "SIGPIPE"), ("signal", "alarm"), ("signal", "setitimer"),
    ("shutil", "rmtree"), ("os", "fwalk"), ("os", "O_NOFOLLOW"), ("os", "O_NONBLOCK"),
}
BANNED_MODULES = {"fcntl", "resource", "pwd", "grp", "termios", "tty", "pty"}
BANNED_KWARGS = {"start_new_session", "preexec_fn"}
WHY = {
    "add_signal_handler": "Windows 的事件循环不支持，用 oscompat.on_stop_signal",
    "os.kill(pid, 0)": "Windows 上会直接结束那个进程，用 oscompat.pid_alive",
    "os.fwalk": "Windows 没有，用 oscompat.walk_files / open_in",
    "os.O_NOFOLLOW": "Windows 没有，用 oscompat.open_nofollow / open_in",
    "os.O_NONBLOCK": "Windows 没有，用 oscompat.open_nofollow / open_in",
    "shutil.rmtree": "Windows 上 git 对象是只读的，删不掉（ignore_errors=True 时静默留下），用 oscompat.rmtree",
}


def problems(text: str, rel: str) -> list[str]:
    out = []
    tree = ast.parse(text, rel)
    for n in ast.walk(tree):
        where = f"{rel}:{getattr(n, 'lineno', 0)}"
        if isinstance(n, ast.Import):
            out += [f"{where} import {a.name}（只有 POSIX 有，用 oscompat）" for a in n.names if a.name.split(".")[0] in BANNED_MODULES]
        elif isinstance(n, ast.ImportFrom) and n.level == 0 and (n.module or "").split(".")[0] in BANNED_MODULES:
            out.append(f"{where} from {n.module} import …（只有 POSIX 有，用 oscompat）")
        elif isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and (n.value.id, n.attr) in BANNED_ATTRS:
            key = f"{n.value.id}.{n.attr}"
            out.append(f"{where} {key}（{WHY.get(key, 'Windows 上没有或行为不同，用 oscompat')}）")
        elif isinstance(n, ast.Call):
            f = n.func
            name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
            owner = f.value.id if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) else ""
            if name == "add_signal_handler":
                out.append(f"{where} add_signal_handler（{WHY['add_signal_handler']}）")
            for k in n.keywords:
                if k.arg in BANNED_KWARGS:
                    out.append(f"{where} {k.arg}=（Windows 上不支持，用 oscompat.detach_kwargs / low_priority_kwargs）")
            if owner == "os" and name == "kill" and len(n.args) == 2 and isinstance(n.args[1], ast.Constant) and n.args[1].value == 0:
                out.append(f"{where} os.kill(pid, 0)（{WHY['os.kill(pid, 0)']}）")
    return out


def test_no_posix_only_calls_outside_oscompat():
    found = []
    for p in sorted(SRC.rglob("*.py")):
        rel = p.relative_to(SRC).as_posix()
        if rel in STANDALONE:
            continue
        found += problems(p.read_text(encoding="utf-8"), rel)
    assert not found, "这些写法在 Windows 上会出错，改用 pam.oscompat：\n" + "\n".join(found)


def test_scanner_catches_known_bad_patterns():
    """扫描器自己：把这次在 Windows 上崩过的写法喂进去，必须都报出来；正确写法不报。"""
    bad = '''
import fcntl
import signal, os, subprocess
from pathlib import Path
def f(loop, p, fd):
    loop.add_signal_handler(signal.SIGTERM, f)
    os.kill(123, 0)
    os.killpg(1, signal.SIGKILL)
    os.getuid()
    subprocess.Popen(["x"], start_new_session=True)
    subprocess.Popen(["x"], preexec_fn=lambda: os.nice(10))
    shutil.rmtree(p, ignore_errors=True)
'''
    rows = problems(bad, "x.py")
    for needle in ("import fcntl", "add_signal_handler", "os.kill(pid, 0)", "os.killpg", "signal.SIGKILL", "os.getuid", "start_new_session",
                   "preexec_fn", "os.nice", "shutil.rmtree"):
        assert any(needle in r for r in rows), (needle, rows)
    good = '''
import os, signal, subprocess
from pam import oscompat
def f(loop, p, fd, kw):
    oscompat.on_stop_signal(loop, f)
    os.kill(123, signal.SIGTERM)
    subprocess.Popen(["x"], **oscompat.detach_kwargs())
    x = "loop.add_signal_handler(signal.SIGTERM, f); os.getuid()"
'''
    assert problems(good, "y.py") == []
