# A3：procs.run 起的后台命令本身也拿不到 PAM_SECRET_* / 父进程密钥（B5c 只把密文真值收到了 task 级）。
# 规则：起命令只走 procs.launch_env —— 前台 child_env（白名单 + allow_vars + 租约），后台 child_env(allow_secrets=False) 并显式剔 PAM_SECRET_*，
#       后台不认 allow_vars（SAFE_ENV 之外的父环境一律不继承）；detach / outlive 的 subproc.start 同理。
# 跑：cd core && uv run pytest tests/test_procs_env.py -q
from __future__ import annotations

import ast
import asyncio
import json
import shlex
import sys
from pathlib import Path

import pytest

from pam.base import oscompat
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.guard import subproc
from pam.runtime import procs
from pam.tools import exec as exec_tools

SRC = Path(__file__).resolve().parents[1] / "src"
PROBE = "import json,os,sys;sys.stdout.write(json.dumps(dict(os.environ)))"  # 一键把子进程看到的整份环境打出来（单行 JSON）
SLOT = "PAM_SECRET_abcdef12"
FOREIGN = "TAVILY_API_KEY"


@pytest.fixture
def plain_exec(monkeypatch):
    """不真进沙箱 / 限额壳：这条用例只看环境，起得快才不会在「前台 vs 后台」上撞时序。"""
    monkeypatch.setenv("PAM_EXEC_BWRAP", "0")
    monkeypatch.setenv("PAM_RESOURCE_LIMITS", "0")


def _py() -> str:
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(PROBE)}"


async def _env_of(app, out: dict) -> dict:
    """这次 run 的子进程看到的环境：前台直接读结果，转后台的等它跑完再读。"""
    if out.get("status") == "running_in_background":
        item = app.procs.items[out["proc_id"]]
        await asyncio.wait_for(item["task"], 30)
        text = (item["result"] or {}).get("output") or ""
    else:
        text = out.get("output") or ""
    line = [ln for ln in text.splitlines() if ln.strip().startswith("{")]
    assert line, f"子进程没把环境打出来：{text[-800:]}"
    return json.loads(line[-1])


# ---------------- 1. 后台：没有密文真值，也没有 SAFE_ENV 之外的父环境 ----------------
async def test_background_command_gets_neither_secrets_nor_parent_env(app, plain_exec, monkeypatch):
    monkeypatch.setenv(FOREIGN, "tvly-do-not-leak")
    cmd = f"sleep 2; {_py()}"  # 先睡再打印：保证这次 run 走的是后台
    with oscompat.secret_env_scope({SLOT: "s3cret-value"}):
        out = await app.procs.run("main", cmd, ".", yield_ms=0, background=True, allow_vars=(FOREIGN,))
    assert out["status"] == "running_in_background", out
    assert app.procs.items[out["proc_id"]]["env_mode"] == "background"
    env = await _env_of(app, out)
    assert not [k for k in env if k.startswith(oscompat.SECRET_ENV_PREFIX)], f"后台命令拿到了密文真值：{sorted(env)}"
    assert FOREIGN not in env, "后台命令不许认 allow_vars：SAFE_ENV 之外的父环境一律不继承"
    assert env.get("PATH") and env.get("HOME") and env.get("PAM_WORKSPACE"), "该有的基础变量还在（命令要能跑）"


async def test_background_shape_is_enough_even_without_the_flag(app, plain_exec, monkeypatch):
    """调用点按命令形状判断：yield_ms=0（不前台等）与命令自己 nohup 出去的，都按后台算环境。"""
    monkeypatch.setenv(FOREIGN, "tvly-do-not-leak")
    with oscompat.secret_env_scope({SLOT: "s3cret-value"}):
        out = await app.procs.run("main", f"sleep 2; {_py()}", ".", yield_ms=0)
    assert app.procs.items[out["proc_id"]]["env_mode"] == "background"
    env = await _env_of(app, out)
    assert SLOT not in env and FOREIGN not in env


# ---------------- 2. 前台：allow_vars 与租约照旧 ----------------
async def test_foreground_command_still_gets_allow_vars_and_the_lease(app, plain_exec, monkeypatch):
    monkeypatch.setenv(FOREIGN, "tvly-foreground-ok")
    with oscompat.secret_env_scope({SLOT: "s3cret-value"}):
        out = await app.procs.run("main", _py(), ".", allow_vars=(FOREIGN,))
    assert out.get("status") != "running_in_background" and out["exit_code"] == 0, out
    env = await _env_of(app, out)
    assert env[FOREIGN] == "tvly-foreground-ok", "前台照旧能拿到显式 allow_vars"
    assert env[SLOT] == "s3cret-value", "前台同一条执行链上，租约里的真值照给（B5c 行为不变）"


# ---------------- 3. 环境出口本身：前台 / 后台两种模式 ----------------
def test_launch_env_is_the_one_place_that_decides(monkeypatch):
    monkeypatch.setenv(FOREIGN, "tvly-do-not-leak")
    monkeypatch.setenv("A3_FLAG", "1")
    with oscompat.secret_env_scope({SLOT: "s3cret-value"}):
        fg = procs.launch_env({"PAM_WORKSPACE": "/ws"}, allow_vars=(FOREIGN, "A3_FLAG"))
        bg = procs.launch_env({"PAM_WORKSPACE": "/ws", SLOT: "spilled-by-caller"}, allow_vars=(FOREIGN, "A3_FLAG"), background=True)
    assert fg[SLOT] == "s3cret-value" and fg[FOREIGN] == "tvly-do-not-leak" and fg["A3_FLAG"] == "1"
    assert SLOT not in bg, "后台：连调用方 env 里夹带的 PAM_SECRET_* 也要剔掉"
    assert FOREIGN not in bg and "A3_FLAG" not in bg, "后台：allow_vars 一个都不带"
    assert bg["PAM_WORKSPACE"] == "/ws", "调用方显式给的工作区变量照旧生效（命令要能跑）"
    assert bg.get("PATH") and bg.get("PYTHONUTF8") == "1"


def test_wants_background_reads_the_flag_then_the_call_site_then_the_command():
    assert procs.wants_background("nohup ./run.sh", background=False) is False, "显式参数最优先"
    assert procs.wants_background("echo hi", background=True) is True
    assert procs.wants_background("echo hi", yield_ms=0) is True, "yield_ms=0 = 调用方不要前台等待"
    assert procs.wants_background("echo hi", yield_ms=30_000) is False
    assert procs.wants_background("echo hi") is False
    for cmd in ("nohup python server.py", "setsid ./worker", "disown -a", "launchctl load ~/Library/LaunchAgents/x.plist",
                "tmux new-session -d -s s", "screen -dmS s ./a.sh", "systemd-run --user ./svc", "./agent &"):
        assert procs.wants_background(cmd) is True, cmd
    for cmd in ("npm run build && echo ok", "echo a >> log 2>&1", "cat x &> y", "ls | grep a", "git status"):
        assert procs.wants_background(cmd) is False, cmd


def test_every_launch_path_in_procs_goes_through_launch_env():
    """procs.py 里每一条真正起进程的地方都得把 env 交给 launch_env（不是直接调 oscompat.child_env）。"""
    tree = ast.parse((SRC / "pam" / "runtime" / "procs.py").read_text(encoding="utf-8"))
    starts = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
              and n.func.attr in ("create_subprocess_exec", "create_subprocess_shell", "Popen", "run", "call")]
    starts = [n for n in starts if isinstance(n.func.value, ast.Name) and n.func.value.id in ("asyncio", "subprocess")]
    assert starts, "一条起进程的调用都没找到：这条守卫失效了"
    bad = []
    for n in starts:
        env = next((k.value for k in n.keywords if k.arg == "env"), None)
        if not (isinstance(env, ast.Call) and isinstance(env.func, ast.Name) and env.func.id == "launch_env"):
            bad.append(f"line {n.lineno}")
    assert not bad, f"这些启动路径没走 launch_env：{bad}"
    # child_env 只能出现在 launch_env 里：procs.py 别的函数没有直接问环境的第二张嘴
    in_launch = [n for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef) and fn.name == "launch_env" for n in ast.walk(fn)]
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "child_env"]
    assert calls and all(c in in_launch for c in calls), "launch_env 之外还有地方直接调 child_env"


# ---------------- 4. 脱手的子进程（detach / outlive）同样不给真值 ----------------
async def test_detached_start_gets_no_secrets_unless_asked(monkeypatch):
    monkeypatch.setenv(FOREIGN, "tvly-do-not-leak")
    with oscompat.secret_env_scope({SLOT: "s3cret-value"}):
        h = await subproc.start([sys.executable, "-c", PROBE], stdout=subproc.PIPE, stderr=subproc.DEVNULL, detach=True)
        out = await h.stdout.read()
        await h.wait()
    env = json.loads(out.decode().strip().splitlines()[-1])
    assert SLOT not in env and FOREIGN not in env, "脱手的长驻进程活得比这次调用久，真值不能跟着它走"

    with oscompat.secret_env_scope({SLOT: "s3cret-value"}):
        h = await subproc.start([sys.executable, "-c", PROBE], stdout=subproc.PIPE, stderr=subproc.DEVNULL, allow_secrets=True)
        out = await h.stdout.read()
        await h.wait()
    assert json.loads(out.decode().strip().splitlines()[-1])[SLOT] == "s3cret-value", "显式 allow_secrets=True 才给（前台一次性命令）"


# ---------------- 5. 真正的调用点：exec.run 的 yield_ms=0 就是「放后台」 ----------------
async def test_exec_tool_call_site_gives_background_commands_a_clean_env(app, plain_exec, monkeypatch):
    """exec.run(yield_ms=0) 经 exec_local → procs.run：按后台算环境，密文真值与父进程密钥都不带。"""
    monkeypatch.setenv(FOREIGN, "tvly-do-not-leak")
    ctx = ToolContext(session_id="main", depth=0, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    with oscompat.secret_env_scope({SLOT: "s3cret-value"}):
        out = await exec_tools.exec_run_any(app, ctx, {"command": f"sleep 2; {_py()}", "yield_ms": 0}, "shell")
    assert out.get("status") == "running_in_background", out
    item = app.procs.items[out["proc_id"]]
    assert item["env_mode"] == "background"
    await asyncio.wait_for(item["task"], 30)
    env = json.loads([ln for ln in item["result"]["output"].splitlines() if ln.startswith("{")][-1])
    assert SLOT not in env and FOREIGN not in env


async def test_exec_tool_call_site_keeps_the_lease_for_foreground_commands(app, plain_exec):
    """前台照旧：exec.run 同一条执行链上，租约里的真值还给（B5c 的用法不变，命令里的 ${PAM_SECRET_…} 槽还能展开）。"""
    ctx = ToolContext(session_id="main", depth=0, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    with oscompat.secret_env_scope({SLOT: "s3cret-value"}):
        out = await exec_tools.exec_run_any(app, ctx, {"command": _py()}, "shell")
    assert out.get("exit_code") == 0, out
    env = json.loads([ln for ln in (out.get("output") or "").splitlines() if ln.startswith("{")][-1])
    assert env[SLOT] == "s3cret-value"
