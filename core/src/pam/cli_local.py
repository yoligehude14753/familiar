# 命令行经本机回环请正在运行的 Core 执行（docs/design/one-core.md）：Core 在跑时，pam pair / owner / chat / doctor / tasks … 不自己开一份 App、
# 不跑启动恢复，而是把命令行原样交给 Core，在 Core 进程里用同一份命令实现执行，输出逐行流回终端；命令发的事件因此落在 Core 自己的事件总线上，
# Core 里的观察者（状态、钩子、主动、提议识别）照常收到。
# 通道：POST /v1/local/cli，只收本机回环、不收经隧道 / 反代转进来的，凭 core.json 里这次进程的口令（只有同一用户读得到）。
# 帧（NDJSON）：{"out": "<一段 stdout>"} … 最后 {"exit": <退出码>, "error": "<给 stderr 的话>"}。
from __future__ import annotations

import asyncio
import contextvars
import json
import sys
import time

READY_WAIT_S = 30.0  # Core 正在启动（拿了锁、还在跑恢复、端口没开）时等它这么久
HEADER = "X-Pam-Local"

_sink: contextvars.ContextVar["_Sink | None"] = contextvars.ContextVar("pam_cli_sink", default=None)


def in_core() -> bool:
    """当前这段代码是不是在 Core 进程里替命令行执行（输出流回终端）。"""
    return _sink.get() is not None


class _Sink:
    def __init__(self, loop: asyncio.AbstractEventLoop):
        self.loop, self.q = loop, asyncio.Queue()
        self.closed = False

    def put(self, s: str) -> None:
        if self.closed or not s:
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            self.q.put_nowait(s)
        else:  # asyncio.to_thread 里的打印：上下文跟着线程走，回到事件循环线程再入队
            self.loop.call_soon_threadsafe(self.q.put_nowait, s)


class _RoutedStdout:
    """装一次到 Core 进程的 sys.stdout：替命令行执行的那段（上下文里有 sink）写进 sink，其余照常写原来的 stdout。"""

    def __init__(self, orig):
        self._orig = orig

    def write(self, s: str) -> int:
        sink = _sink.get()
        if sink is None or sink.closed:
            return self._orig.write(s)
        sink.put(s)
        return len(s)

    def flush(self) -> None:
        if _sink.get() is None:
            self._orig.flush()

    def __getattr__(self, name):
        return getattr(self._orig, name)


def _install_stdout() -> None:
    if not isinstance(sys.stdout, _RoutedStdout):
        sys.stdout = _RoutedStdout(sys.stdout)


# 这些命令不能在 Core 旁边再跑一份：长驻的（serve / daemon）、只读密钥的（host-id）。
# setup 不在这里（B10-003）：它本来就是「问正在运行的 Core 要模型清单」，经这条路把它交给 Core 自己执行
# （cli_setup.run_in_app），凭 core.json 的 X-Pam-Local 回环口令进门——新装默认已关 [auth] auto_login，登录那条路走不通。
REFUSE_IN_CORE = {"serve", "daemon", "host-id"}


async def run_in_core(app, argv: list[str], secret: str | None):
    """在 Core 进程里执行一条命令行，逐帧产出 {"out"} / 最后 {"exit"}。调用方断开（生成器被关）时取消这条命令；它起的回合照常跑完。"""
    from . import cli

    try:
        a = cli.build_parser().parse_args(argv)
    except SystemExit:
        yield {"exit": 2, "error": "命令行参数不对"}
        return
    if a.cmd in REFUSE_IN_CORE:
        yield {"exit": 3, "error": "已经有一个 Core 在跑，这条命令不能在它旁边再起"}
        return
    if secret is not None:
        a.secret = secret
    _install_stdout()
    loop = asyncio.get_running_loop()
    sink = _Sink(loop)
    result: dict = {}

    async def body():
        _sink.set(sink)
        try:
            if a.cmd == "setup":  # 在 Core 自己的进程里执行：直接走网关的方法表，不回头再连一次 HTTP
                from . import cli_setup

                result["exit"] = await cli_setup.run_in_app(app, a)
            else:
                await cli.HANDLERS[a.cmd](app, a)
                result["exit"] = 0
        except SystemExit as e:
            result["exit"] = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
            if isinstance(e.code, str):
                result["error"] = e.code
        except (KeyError, ValueError) as e:
            result.update(exit=1, error=f"错误：{e}")
        except Exception as e:
            import logging

            logging.getLogger("pam.cli_local").exception("pam %s（经回环）", a.cmd)
            result.update(exit=1, error=f"错误：{type(e).__name__}: {e}")

    task = asyncio.ensure_future(body())
    try:
        while True:
            getter = asyncio.ensure_future(sink.q.get())
            done, _ = await asyncio.wait({getter, task}, return_when=asyncio.FIRST_COMPLETED)
            if getter in done:
                yield {"out": getter.result()}
                continue
            getter.cancel()
            break
        while not sink.q.empty():
            yield {"out": sink.q.get_nowait()}
        yield {"exit": result.get("exit", 1), **({"error": result["error"]} if result.get("error") else {})}
    finally:
        sink.closed = True
        if not task.done():
            task.cancel()


# ---------------- 命令行这一侧 ----------------
def wait_ready(data_dir, info: dict, wait_s: float = READY_WAIT_S, sleep=time.sleep) -> dict:
    """Core 刚起、端口还没开时等它就绪；等不到返回最后读到的 info（没有 token）。"""
    from .runtime.core_lock import holder

    deadline = time.monotonic() + wait_s
    while not info.get("token") and time.monotonic() < deadline:
        sleep(0.5)
        info = holder(data_dir) or {}
        if not info:
            break
    return info


def run(info: dict, argv: list[str], secret: str | None = None) -> int:
    """把命令行交给正在运行的 Core；输出照原样打到终端，返回退出码。"""
    import httpx

    url = f"http://127.0.0.1:{info['port']}/v1/local/cli"
    body = {"argv": argv, **({"secret": secret} if secret is not None else {})}
    code = 1
    try:
        with httpx.Client(timeout=httpx.Timeout(10.0, read=None), trust_env=False) as c:
            with c.stream("POST", url, json=body, headers={HEADER: info["token"]}) as r:
                if r.status_code != 200:
                    r.read()
                    try:
                        msg = (r.json().get("error") or {}).get("message", "")
                    except ValueError:
                        msg = r.text[:200]
                    print(f"错误：正在运行的 Core 拒绝了这条命令（HTTP {r.status_code}）{msg}", file=sys.stderr)
                    return 1
                for line in r.iter_lines():
                    if not line:
                        continue
                    f = json.loads(line)
                    if "out" in f:
                        sys.stdout.write(f["out"])
                        sys.stdout.flush()
                    if "exit" in f:
                        code = int(f["exit"])
                        if f.get("error"):
                            print(f["error"], file=sys.stderr)
    except httpx.HTTPError as e:
        print(f"错误：连不上正在运行的 Core（127.0.0.1:{info.get('port')}，{type(e).__name__}）", file=sys.stderr)
        return 1
    return code
