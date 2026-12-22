# 本机核这一版的依赖装没装上（docs/design/deps-mirror.md）：启动脚本跑 core_env.py 写 <数据目录>/runtime/deps-status.json，
# 路径经环境变量 PAM_DEPS_STATUS 给进来。装不上时 Core 用上一版的环境起，hello_ok.deps / /v1/health.deps 的 ok=false，端上提示一句。
# 之后 retry_loop 每 retry_interval_s 秒照文件里记的命令行在后台重装（policies/deps.toml）；装好了发 deps.status 让端上收起提示，
# 等 Core 闲下来（没有在跑的回合和后台任务：run_center.runs 为空、background.not_idle() 为 None）走计划内重启，切到新环境：
#   Mac 由 launchd（KeepAlive）重新跑 run-core.sh；Windows 壳不看着 Core，由环境变量 PAM_SELF_RESTART=1 让 Core 自己起接班的进程。
# 服务器部署和测试不设这个变量：一律当装好了、不重试。
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from ..base import design, oscompat
from ..guard import subproc
from ..jobs import bg

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.deps")

ENV = "PAM_DEPS_STATUS"
SELF_RESTART = "PAM_SELF_RESTART"  # Windows 壳给的：Core 计划内重启时自己起接班进程（PAM_PID_FILE 写它的 pid，输出接到 PAM_CORE_LOG）
DEPS_STATUS = "deps.status"  # 事件：{ok, missing}，同 hello_ok.deps；后台补装好了发一次


def pol(key: str, default: Any) -> Any:
    return design.policy("deps").get(key, default)


def read() -> dict | None:
    p = os.environ.get(ENV, "")
    try:
        st = json.loads(Path(p).read_text(encoding="utf-8")) if p else None
    except (OSError, ValueError):
        return None
    return st if isinstance(st, dict) else None


def public() -> dict:
    """{ok, missing}：ok=false 时 missing 是这一版要、上一版环境里没有（或版本不对）的包，如 ["mcp==1.2.3"]。"""
    st = read() or {}
    if st.get("ok", True) is not False:
        return {"ok": True, "missing": []}
    miss = st.get("missing")
    return {"ok": False, "missing": [str(x) for x in miss][:50] if isinstance(miss, list) else []}


def idle(app: "App") -> bool:
    """没有在跑 / 排队的运行（回合、定时任务、后台活、管线、手机 / 浏览器任务、后台命令），也没有前台在用、模型门里没有靠前的请求。"""
    from ..jobs import run_center

    return not run_center.live(app) and app.background.not_idle() is None


async def _run(argv: list[str]) -> tuple[int, str]:
    rc, out, _, _ = await subproc.run(argv, None)  # 补装依赖不设时限；Core 停下时任务被取消，装包进程整组跟着结束（M-06）
    return rc, out.decode("utf-8", "replace")[-1000:]


def successor() -> int | None:
    """PAM_SELF_RESTART=1 时起接班的 Core：同样的参数，换成新环境的 python；它会等这边退完再拿数据目录锁（core_lock）。"""
    if os.environ.get(SELF_RESTART) != "1":
        return None
    from .. import core_env

    st = read() or {}
    py = core_env.env_python(Path(os.environ[ENV]).parent / "envs" / str(st.get("env") or ""))
    if not st.get("env") or not py.exists():
        log.error("找不到补装好的环境 %s，不起接班进程", py)
        return None
    kw: dict[str, Any] = oscompat.detach_kwargs(outlive=True)  # 接班的 Core 要比旧 Core 活得久，不进它的作业
    out = os.environ.get("PAM_CORE_LOG")
    with open(out, "ab") if out else open(os.devnull, "wb") as f:
        p = subprocess.Popen([str(py), *sys.orig_argv[1:]], stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                             env=dict(os.environ), close_fds=True, **kw)
    if pid_file := os.environ.get("PAM_PID_FILE"):
        Path(pid_file).write_text(str(p.pid), encoding="utf-8")
    return p.pid


_PY_NAME = re.compile(r"py(thon[\d.]*)?w?(\.exe)?$", re.I)


def retry_argv_ok(argv: list[str]) -> bool:
    """补装命令行来自数据目录里的 deps-status.json：只认 core_env.main 自己记的那种形状（python -I …/core_env.py ensure …），
    其余（被改过的文件、别的可执行文件）一律不跑。"""
    return (len(argv) >= 4 and bool(_PY_NAME.match(Path(argv[0]).name)) and argv[1] == "-I" and Path(argv[2]).name == "core_env.py"
            and argv[3] == "ensure")


class Retry:
    """后台补装依赖的拍（登记名 deps_retry）：用上一版环境起的本机核，联网后补装这一版的依赖，装好、闲了就重启切过去。
    三段，每拍做一段：起（看有没有待补装的，没有就结束）→ 补装（每 retry_interval_s 一次，直到装上）→ 等闲（每 idle_poll_s 看一次，闲了重启并结束）。
    restart 走和 SIGTERM 一样的关停（被打断的下次接着做）。"""

    def __init__(self, app: "App", restart: Callable[[], None], run: Callable[[list[str]], Awaitable[tuple[int, str]]] = _run):
        self.app, self.restart, self.run, self.phase, self.argv = app, restart, run, "arm", []
        self.bus = app.bus

    async def beat(self):
        if self.phase == "arm":
            st = read()
            self.argv = [str(x) for x in (st or {}).get("retry") or []]
            if not st or st.get("ok", True) is not False or not self.argv:
                return bg.END
            if not retry_argv_ok(self.argv):
                log.warning("deps-status.json 里的补装命令不是 core_env 自己记的形状，不执行：%r", self.argv[:4])
                return bg.END
            self.phase = "install"
            return float(pol("retry_interval_s", 300))
        if self.phase == "install":
            rc, out = await self.run(self.argv)  # 起不来命令也只是这次没装上（异常交给登记记一笔），下次再试
            if (read() or {}).get("ok") is not True:
                log.info("后台补装依赖还没成（退出码 %s）：%s", rc, out.strip().splitlines()[-1:] or "")
                return float(pol("retry_interval_s", 300))
            log.info("这一版的依赖补装好了，等 Core 闲下来重启切到新环境")
            try:
                self.bus.emit(DEPS_STATUS, public())
            except Exception:  # 说不出去不影响重启
                log.exception("deps.status emit")
            self.phase = "idle"
        if not idle(self.app):
            return float(pol("idle_poll_s", 30))
        log.info("Core 闲着：计划内重启，切到补装好的依赖环境")
        self.restart()
        try:
            successor()
        except Exception:  # 接班的起不来：壳下次打开时照常 start()
            log.exception("起接班的 Core")
        return bg.END


def start(app: "App", stop: asyncio.Event, restart: Callable[[], None], *, run: Callable[[list[str]], Awaitable[tuple[int, str]]] = _run, jm: Any = None):
    """登记补装依赖的拍（名字 deps_retry）。jm 缺省 app.job_manager（测试可换）。"""
    return (jm or app.job_manager).loop("deps_retry", Retry(app, restart, run).beat, every_s=lambda: float(pol("retry_interval_s", 300)), stop=stop)


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("deps.retry", "U12-data-lifecycle", "background", lambda app, ctx: start(app, ctx.stop, ctx.restart or ctx.stop.set), kind="loop", needs_gateway=True)]
