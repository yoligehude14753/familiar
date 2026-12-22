# 直接起子进程的文件只有白名单里这些；其余一律经 pam.subproc 的三个入口（run 协程一次性 / start 长驻 / run_sync 同步带超时），这样「起的那一刻」才有地方统一登记、统一超时、统一停。
# 扫的是语法树：字符串里的脚本不算。白名单是固定的（不是只减不增的基线），每个条目写明理由；要加新条目先改这个文件并说明为什么走不了 subproc。
# 运行：cd core && uv run pytest tests/test_subprocess_whitelist.py -q
from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"

WHITELIST = {
    # 统一层 / 工具层
    "pam/guard/subproc.py": "统一入口本身，起进程只在这里",
    "pam/runtime/procs.py": "后台命令的登记与回收（含 ps 查询），管理器自己的底座",
    "pam/base/oscompat.py": "跨平台小函数（ps / taskkill / 进程树），subproc 与登记层的底座",
    "pam/runtime/procinfo.py": "进程信息查询（ps），登记表对账用，同步、不进事件循环",
    "pam/runtime/nesting.py": "容器嵌套探测（探针命令），启动期同步一次性",
    # 浏览器外壳
    "pam/browser/runtime.py": "沙箱外壳脚本（bwrap / slirp4netns / Xvfb 等）只能用标准库起，里面的进程由 browser 运行环境自己登记",
    # 同步流式读：句柄要在同步生成器 / 同步读流里边读边用，run_sync 做不了。
    # （store/workspace.py 的 open_blob 已改走 guard/subproc.open_stream，不再在这里直接起进程，所以那条白名单删了）
    "pam/agent_ingest/scanner.py": "zstd 命令行解压做同步生成器里的流式读；sqlite 子进程已改 subproc.run_sync",
    # Core 起来之前 / 脱离 Core 之后运行
    "pam/core_env.py": "Core 起来之前的环境准备脚本，客户端按文件路径直接执行，不 import pam",
    "pam/datalife/deps_status.py": "依赖自检，启动早期 / 重新拉起自己时跑，Core 还没有事件循环和 subproc",
    "pam/datalife/uninstall.py": "卸载计划，Core 要被卸掉了，不再登记",
    "pam/datalife/uninstall_exec.py": "卸载执行体，脱离 Core 之后独立运行",
    "pam/model/engine_win.py": "Windows 本机引擎安装 / 守护脚本，独立运行、不依赖 Core 的事件循环",
}

# 库自己起进程、不经过这里的两条路径（本包不改起法；补登记归 M29）：
#   MCP：mcp_client.py 的 stdio_client 由 SDK 起进程；
#   Playwright：builders.py / office_preview.py / browser/selfcheck.py 的临时 Chromium 与 node 驱动由 playwright 起。

_SUBPROCESS_FUNCS = {"run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput"}
_OS_FUNCS = {"system", "popen"}


def problems(text: str, rel: str) -> list[str]:
    out = []
    from_sub: set[str] = set()
    tree = ast.parse(text, rel)
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and n.level == 0 and n.module == "subprocess":
            from_sub |= {a.asname or a.name for a in n.names if a.name in _SUBPROCESS_FUNCS}
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        where = f"{rel}:{n.lineno}"
        if isinstance(f, ast.Attribute):
            owner = f.value.id if isinstance(f.value, ast.Name) else ""
            if f.attr in ("create_subprocess_exec", "create_subprocess_shell"):
                out.append(f"{where} {f.attr}")
            elif owner == "subprocess" and f.attr in _SUBPROCESS_FUNCS:
                out.append(f"{where} subprocess.{f.attr}")
            elif owner == "os" and (f.attr in _OS_FUNCS or f.attr.startswith("spawn")):
                out.append(f"{where} os.{f.attr}")
        elif isinstance(f, ast.Name) and f.id in from_sub:
            out.append(f"{where} {f.id}（from subprocess import）")
    return out


def test_only_whitelisted_files_start_processes():
    found = []
    for p in sorted(SRC.rglob("*.py")):
        rel = p.relative_to(SRC).as_posix()
        if rel in WHITELIST:
            continue
        found += problems(p.read_text(encoding="utf-8"), rel)
    assert not found, "这些地方直接起子进程了，改走 subproc.run / start / run_sync：\n" + "\n".join(found)


def test_whitelist_entries_exist_and_have_reasons():
    assert WHITELIST
    for rel, why in WHITELIST.items():
        assert (SRC / rel).is_file(), f"白名单里的 {rel} 不存在，删掉这一条"
        assert why.strip(), f"{rel} 没写理由"


def test_scanner_catches_each_form():
    bad = (
        "import subprocess, os, asyncio\n"
        "from subprocess import run as r\n"
        "subprocess.run(['x'])\nsubprocess.Popen(['x'])\nsubprocess.check_output(['x'])\n"
        "async def f():\n    await asyncio.create_subprocess_exec('x')\n    await asyncio.create_subprocess_shell('x')\n"
        "os.system('x')\nos.popen('x')\nos.spawnl(0, 'x')\nr(['x'])\n"
    )
    assert len(problems(bad, "x.py")) == 9
    ok = "import subprocess\nx = subprocess.PIPE\nscript = 'subprocess.run([1])'\nasync def f(): await subproc.run(['x'], 1)\n"
    assert problems(ok, "x.py") == []
