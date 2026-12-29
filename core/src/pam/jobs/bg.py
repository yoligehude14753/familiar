# 后台循环与散任务登记（M42；docs/design/task-system.md「后台循环登记」）。入口在门面上：app.job_manager.spawn / loop / thread / stop_all。
# 一句话：网关起的每一条后台循环、每一个一次性后台任务、每一个登记过的工作线程都进同一本内存账（名字、归属、起来时间、起它的代码位置、最近一拍、最近一次出错），
# 关停时一句 stop_all(deadline) 全停并报告到点没停下来的；任务抛异常统一记日志、登记里记失败，结束自动出账。
#
# 三种东西：
#   · loop(name, tick, every_s=…, stop=…)：拍式循环。没停就一直转、可被 stop 打断的等待、单拍抛异常不退出、记最近一拍的时间和耗时。
#     tick 是同步或异步函数；返回一个数字时，下一拍的间隔改用这个数（比如失败后一小时重试）；返回 bg.END 循环正常结束（做完就不再转的循环，如补装依赖）。every_s 可以是数或「每次现取」的函数。
#     wake（提前开始下一拍的事件）、on_exit（收尾）、long_beat（一拍就是一整段连接）见 loop 的说明；每拍占着事件循环的毫秒记在登记里（last_block_ms / max_block_ms / slow_beats）。
#   · spawn(coro, name=…)：登记一个一次性任务（做完就结束；长驻循环不走这里，一律写成拍交给 loop——N17）。停法 mode：
#       wait     先给 stop 事件、等它自己收尾（每条自己的 grace_s），到点再取消——持库的后台线程要等它放开库；
#       cancel   直接取消（默认）；
#       external 只给登记线程用（线程停不了，stop_all 不碰也不算它没停下来）；任务和循环不许用（要能被 stop_all 统一停）。
#   · thread(fn, *args, kind=…)：工作线程，anyio.to_thread + 名额池 + 超时。
#     超时只是「不再等」：线程本身停不了，会在后台继续跑到自己结束；账里把它标成 abandoned，直到它真的结束才出账。
#     名额是策略表里这一类引用的执行资源（app.job_manager.resources；resource = "none" 不占资源，直接起，只登记和超时，语义见 policy.py）。
#     从工作线程里调（不在事件循环里）：用 thread_sync(fn, *args, kind=…)——就在调用的这条线程里执行，不另起线程、不占名额、不能超时，
#     只把这一件事转回事件循环登记进账（所以不会有「名额都被等名额的工作线程占满」的死锁）；事件循环线程里不要用它，请 await thread。
#
# 「放在线程里跑」的三档规则（M55；排在谁手里看函数体做什么，不看文件名）：
#   1. 很快的磁盘 / 数据库读写（毫秒级）：继续 asyncio.to_thread（默认线程池，别的不要往里塞慢的）；
#   2. 会跑很久的（文件清点、压缩、导出、清除设备数据、走网络的）：登记线程——事件循环里 await bg.thread(fn, kind=…)（等结果）、
#      不等结果的 bg.start_thread(fn, kind=…)（任意线程可调）；每一类在策略表里引用一个执行资源（容量在 [work.resources]），不再挤默认线程池；
#   3. 纯计算的重活：app.job_manager.heavy(…)（M33，进重活登记表、可超时、可取消）。
# asyncio.to_thread 的处数是「只减不增」基线（ops/ci/ratchet_misc.py 的 to_thread_calls）。
# 线程白名单（只许这些文件直接 threading.Thread / Timer，理由写在 tests/test_bg_spawn_guard.py 的 THREAD_ALLOW）：看门狗、强退定时器、工作流子进程读管、环境探测等必须独立于事件循环的。
#
# 模块级入口（没有 app 的小模块用）：bg.spawn(coro, name=…) / bg.start_thread(fn, kind=…) / bg.pending(prefix) / bg.cancel_prefix(prefix)，
# 落在「当前登记」上——App 的 Jobs 建好后就是它的 bg；在那之前的暂存在一份临时登记里，Jobs 建好时并过去。
#
# 本文件不做总量上限：spawn 现在没有（M58 要给入口层起的后台任务加上限，加在 spawn 这个入口上，据 count(owner) 数当前在跑的）。
# 不表达启动先后：谁先起谁等谁归 X39；现有的「库维护等摄入卫生」仍是 db_maint.start(after=任务) 的传参。
from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable

import anyio
from anyio import to_thread

from . import policy, resources

if TYPE_CHECKING:
    from .manager import Jobs

log = logging.getLogger("pam.jobs")
MODES = ("wait", "cancel", "external")
CANCEL_GRACE_S = 1.0       # 取消之后最多再等这么久它真的退出
PAUSE_POLL_S = 0.2         # 排空中的循环隔这么久看一眼有没有撤销
FAILURES_KEPT = 50         # 登记里留最近这么多条失败


@dataclass
class Entry:
    eid: int
    name: str
    kind: str                 # loop / task / thread
    owner: str | None
    mode: str                 # wait / cancel / external
    where: str                # 起它的代码位置 文件:行
    started_at: float
    grace_s: float | None = None
    stop: asyncio.Event | None = None
    task: "asyncio.Task[Any] | None" = None
    beats: int = 0
    last_beat_at: float | None = None
    last_beat_ms: float | None = None
    last_block_ms: float | None = None   # 最近一拍真正占着事件循环的毫秒（不含 await 里等的时间）
    max_block_ms: float = 0.0
    slow_beats: int = 0                  # 占着事件循环超过阈值（[work] beat_heavy_ms，缺省 200）的拍数
    long_beat: bool = False              # 一拍本来就是「一整段连接 / 一整轮」（等的时间长，占循环的时间不长）：照样记占用，只是不当「该拆」的信号
    last_error: str = ""
    last_error_at: float | None = None
    errors: int = 0
    state: str = "running"    # running / abandoned（线程：等的人超时走了、线程还在跑）
    in_beat: bool = False     # 循环：正在做一拍（M47 排空等的就是它：停在拍与拍之间）
    thread_kind: str = ""
    extra: dict = field(default_factory=dict)

    def row(self, now: float) -> dict:
        r = {"name": self.name, "kind": self.kind, "owner": self.owner, "mode": self.mode, "state": self.state, "where": self.where,
             "started_at": int(self.started_at * 1000), "age_s": round(now - self.started_at, 1)}
        if self.kind == "loop":
            r.update(beats=self.beats, last_beat_at=int(self.last_beat_at * 1000) if self.last_beat_at else None, last_beat_ms=self.last_beat_ms,
                     last_block_ms=self.last_block_ms, max_block_ms=round(self.max_block_ms, 1), slow_beats=self.slow_beats)
        if self.errors:
            r.update(errors=self.errors, last_error=self.last_error, last_error_at=int(self.last_error_at * 1000) if self.last_error_at else None)
        if self.thread_kind:
            r["thread_kind"] = self.thread_kind
        return r


def _caller(depth: int = 2) -> str:
    """起它的代码位置：跳过本文件和门面（manager.py）的栈帧，取第一个别处的。"""
    try:
        f = sys._getframe(depth)
        while f is not None and f.f_code.co_filename.endswith(("jobs/bg.py", "jobs/manager.py", "jobs\\bg.py", "jobs\\manager.py")):
            f = f.f_back
        if f is None:
            return ""
        fn = f.f_code.co_filename.replace("\\", "/")
        return f"{(fn.rsplit('/pam/', 1)[-1] if '/pam/' in fn else fn.rsplit('/', 1)[-1])}:{f.f_lineno}"
    except Exception:  # noqa: BLE001
        return ""


class Bg:
    def __init__(self, jm: "Jobs", clock: Callable[[], float] = time.time):
        self.jm = jm
        self.clock = clock
        self._entries: dict[int, Entry] = {}
        self._lock = threading.Lock()   # start_thread 的线程会在别的线程里出账
        self._next = 0
        self.failures: deque[dict] = deque(maxlen=FAILURES_KEPT)
        self._loop: asyncio.AbstractEventLoop | None = None
        self.paused = False   # 计划内重启前的排空（M47）：循环做完手上这一拍就停在拍与拍之间，不开下一拍

    # ---------- 排空（M47） ----------
    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False

    def in_beat(self) -> list[str]:
        """正在做一拍的循环（排空要等它们做完这一拍）。"""
        return sorted(e.name for e in self._entries.values() if e.kind == "loop" and e.in_beat)

    # ---------- 登记 ----------
    def _add(self, name: str, kind: str, owner: str | None, mode: str, where: str, **kw: Any) -> Entry:
        if mode not in MODES:
            raise ValueError(f"停法只有 {MODES}：{mode!r}")
        with contextlib.suppress(RuntimeError):
            self._loop = asyncio.get_running_loop()
        with self._lock:
            for old in [x for x in self._entries.values() if x.task is not None and x.task.get_loop().is_closed()]:
                self._entries.pop(old.eid, None)  # 事件循环已经关了（换了一个循环的测试 / 重启）：这些永远不会结束，别留在账上
            self._next += 1
            e = Entry(self._next, name, kind, owner, mode, where, self.clock(), **kw)
            self._entries[e.eid] = e
        return e

    def _drop(self, e: Entry) -> None:
        with self._lock:
            self._entries.pop(e.eid, None)

    def _fail(self, e: Entry, err: BaseException | str, *, log_it: bool = True) -> None:
        msg = err if isinstance(err, str) else f"{type(err).__name__}: {err}"[:300]
        e.errors += 1
        e.last_error, e.last_error_at = msg, self.clock()
        self.failures.append({"name": e.name, "kind": e.kind, "owner": e.owner, "error": msg, "at": int(e.last_error_at * 1000)})
        if log_it:
            log.error("后台%s失败：%s %s", {"loop": "循环", "task": "任务", "thread": "线程"}.get(e.kind, ""), e.name, msg,
                      exc_info=err if isinstance(err, BaseException) else None)

    # ---------- spawn ----------
    def spawn(self, coro: Awaitable, *, name: str, owner: str | None = None, mode: str = "cancel", stop: asyncio.Event | None = None,
              grace_s: float | None = None, quiet: bool = False) -> "asyncio.Task[Any] | None":
        """登记并起一个任务。quiet = 同步路径（命令行、测试）没有事件循环时协程直接关掉、返回 None，不报错。抛异常：记日志、登记里记失败，不影响别的任务；结束（成功、失败、取消）都自动出账。
        mode = wait 时 stop 是 stop_all 要先 set 的事件，grace_s 是这一条等它自己收尾的秒数（不给用 stop_all 的 deadline）。"""
        e = self._add(name, "task", owner, mode, _caller(), grace_s=grace_s, stop=stop)
        try:
            return self._start(e, coro)
        except RuntimeError:
            if quiet:
                return None
            raise

    def _start(self, e: Entry, coro: Awaitable) -> "asyncio.Task[Any]":
        try:
            task = asyncio.ensure_future(coro, loop=asyncio.get_running_loop())  # 明确要求当前线程有在跑的事件循环：没有就 RuntimeError（不去捡别处的循环）
        except RuntimeError:  # 没有事件循环：不留账、协程关掉（别留「从未 await」的告警），异常交给调用方决定吞不吞
            self._drop(e)
            close = getattr(coro, "close", None)
            if close is not None:
                close()
            raise
        e.task = task

        def done(t: "asyncio.Task[Any]") -> None:
            self._drop(e)
            if t.cancelled():
                return
            err = t.exception()  # 取走：不留「没人取结果」的告警
            if err is not None:
                self._fail(e, err)

        task.add_done_callback(done)
        return task

    # ---------- loop ----------
    def loop(self, name: str, tick: Callable[[], Any], *, every_s: "float | Callable[[], float]", stop: asyncio.Event, owner: str | None = None,
             mode: str = "cancel", first_delay_s: "float | Callable[[], float]" = 0.0, grace_s: float | None = None,
             wake: asyncio.Event | None = None, on_exit: Callable[[], Any] | None = None, long_beat: bool = False) -> "asyncio.Task[Any]":
        """拍式循环：没停就一直转。first_delay_s 先等一会再做第一拍（等的时候 stop 来了就退）；tick 返回数字则下一拍用它当间隔。
        单拍抛异常：记日志、记失败（errors 加一）、下一拍照跑；最近一拍的时间和耗时记在登记里。
        wake：等下一拍的时候它被 set 就提前开始下一拍（有事要立刻做的循环用；醒来后由这里清掉）。on_exit：循环结束（停了或被取消）时调一次，收尾用。
        每一拍占着事件循环的时间（不算 await 里等的）记在 last_block_ms / max_block_ms；超过 [work] beat_heavy_ms（缺省 200）记一次 slow_beats 并写一行警告——
        重活不要放在拍里算：同步部分放进 jobs.heavy / 登记线程（bg.thread、bg.thread_sync），拍里只 await 它。long_beat = 这一拍本来就是一整段连接 / 一整轮（不当「该拆」的信号）。"""
        e = self._add(name, "loop", owner, mode, _caller(), grace_s=grace_s, stop=stop)
        e.long_beat = long_beat
        return self._start(e, self._run_loop(e, tick, every_s, stop, first_delay_s, wake, on_exit))

    async def _run_loop(self, e: Entry, tick: Callable[[], Any], every_s: Any, stop: asyncio.Event, first_delay_s: Any,
                        wake: asyncio.Event | None = None, on_exit: Callable[[], Any] | None = None) -> None:
        try:
            wait = _val(first_delay_s)
            while not stop.is_set():
                if wait > 0 and await _stopped(stop, wait, wake):
                    return
                while self.paused and not stop.is_set():  # 排空中：停在拍与拍之间，撤销排空或关停时放行
                    await _stopped(stop, PAUSE_POLL_S)
                if stop.is_set():
                    return
                t0 = time.monotonic()
                nxt: Any = None
                held = [0.0]  # 这一拍占着事件循环的秒数
                e.in_beat = True
                try:
                    p0 = time.perf_counter()
                    r = tick()
                    held[0] += time.perf_counter() - p0   # 同步的 tick：整个调用都占着循环
                    nxt = await _Timed(r, held) if inspect.isawaitable(r) else r
                except asyncio.CancelledError:
                    raise
                except Exception as err:  # noqa: BLE001  单拍出错不退出
                    self._fail(e, err)
                finally:
                    e.in_beat = False
                e.beats += 1
                e.last_beat_at, e.last_beat_ms = self.clock(), round((time.monotonic() - t0) * 1000, 1)
                self._block(e, held[0] * 1000)
                if nxt is END:
                    return
                wait = float(nxt) if isinstance(nxt, (int, float)) and not isinstance(nxt, bool) and nxt >= 0 else _val(every_s)
                if wait <= 0:
                    await asyncio.sleep(0)  # 间隔写成 0 也让出一次，不独占事件循环
        finally:
            if on_exit is not None:
                try:
                    r = on_exit()
                    if inspect.isawaitable(r):
                        await r
                except Exception as err:  # noqa: BLE001  收尾出错只记
                    self._fail(e, err)

    def _block(self, e: Entry, ms: float) -> None:
        e.last_block_ms = round(ms, 1)
        e.max_block_ms = max(e.max_block_ms, ms)
        limit = float(policy.work("beat_heavy_ms", 200))
        if limit > 0 and ms > limit and not e.long_beat:
            e.slow_beats += 1
            if e.slow_beats in (1, 10) or e.slow_beats % 100 == 0:
                log.warning("后台循环 %s 一拍占着事件循环 %.0f ms（阈值 %.0f ms，第 %d 次）：重活请挪进 jobs.heavy / 登记线程", e.name, ms, limit, e.slow_beats)

    # ---------- thread ----------
    async def thread(self, fn: Callable[..., Any], *args: Any, kind: str, name: str = "", owner: str | None = None,
                     timeout_s: float | None = None, settle: bool = False) -> Any:
        """在工作线程里跑 fn(*args)，等它的结果。名额是策略表里这一类引用的执行资源（缺省 thread；resource = "none" 不占资源，直接起）；满了排队。
        默认超时或取消就不再等，已开工的线程继续跑到结束（账里标 abandoned）。settle 用于写事务，开工后不设等待超时，结算完才传播取消。"""
        sp = policy.spec(kind)
        quota = resources.shared()
        e = self._add(name or f"thread:{kind}", "thread", owner, "external", _caller(), thread_kind=kind)  # 线程停不了，stop_all 不等它
        loop = asyncio.get_running_loop()
        ticket: Any = None
        dispatch = threading.Lock()
        started = withdrawn = False

        def withdraw() -> bool:
            # anyio 可能已入队但线程还没进 body。和线程争一次交接，只有赢的一方还票。
            nonlocal withdrawn
            with dispatch:
                withdrawn = not started
                return withdrawn

        def body() -> Any:
            nonlocal started
            with dispatch:
                if withdrawn:
                    return None
                started = True
            try:
                return fn(*args)
            finally:
                if ticket is not None:
                    quota.release(ticket)  # 名额跟着线程真正结束才还：超时只是不再等，线程仍占着资源
                try:
                    loop.call_soon_threadsafe(self._drop, e)
                except RuntimeError:  # 事件循环已经关了
                    pass

        try:
            if sp.resource:
                ticket = await quota.acquire(sp.resource, f"thread:{kind}:{e.eid}")
            # 取消交给 withdraw 与 body 交接。直接取消 AnyIO 的取件 Future 会让线程
            # 跳过 _report_result，再也回不到空闲队列。
            worker = asyncio.create_task(to_thread.run_sync(body, limiter=anyio.CapacityLimiter(1)))
            if settle:
                cancelled = None
                while not worker.done():
                    try:
                        await asyncio.shield(worker)
                    except asyncio.CancelledError as exc:
                        cancelled = exc
                        if withdraw():
                            raise
                result = worker.result()
                if cancelled is not None:
                    raise cancelled
                return result
            tmo = timeout_s if timeout_s is not None else sp.timeout_s
            scope = anyio.move_on_after(tmo)
            res: Any = _UNSET

            def report_late(t: asyncio.Task) -> None:
                if not t.cancelled() and (err := t.exception()) is not None:
                    log.debug("停止等待后线程 %s 返回异常", e.name, exc_info=err)

            with scope:
                try:
                    res = await asyncio.shield(worker)
                except asyncio.CancelledError:
                    worker.add_done_callback(report_late)
                    raise
            if res is _UNSET and scope.cancel_called:
                e.state = "abandoned"
                self._fail(e, f"超时 {tmo:g} 秒", log_it=False)
                raise TimeoutError(f"线程 {e.name} 超时（线程不会被停，会跑到自己结束）")
            return res
        except asyncio.CancelledError:
            if not settle:
                e.state = "abandoned"  # 等的人走了，线程还在跑；它自己结束时出账
            raise
        finally:
            if withdraw():
                if ticket is not None:
                    quota.release(ticket)
                self._drop(e)

    def start_thread(self, fn: Callable[..., Any], *args: Any, kind: str, name: str = "", owner: str | None = None) -> threading.Thread:
        """不等结果的登记线程：守护线程（不挡退出），任意线程都能调（不要求在事件循环里）。fn 抛异常：记日志、登记里记失败，不外抛；结束自动出账。
        名额是策略表里这一类引用的执行资源（与 thread 同一个池；resource = "none" 不占）：满了线程先排队，拿到票才开始跑 fn。线程停不了，stop_all 不等它（external）。"""
        sp = policy.spec(kind)
        quota = resources.shared()
        e = self._add(name or f"thread:{kind}", "thread", owner, "external", _caller(), thread_kind=kind)

        def body() -> None:
            ticket = quota.acquire_blocking(sp.resource, f"thread:{kind}:{e.eid}") if sp.resource else None
            try:
                fn(*args)
            except BaseException as err:  # noqa: BLE001  线程里的异常不外抛，只记
                self._fail(e, err)
            finally:
                if ticket is not None:
                    quota.release(ticket)
                self._drop(e)

        t = threading.Thread(target=body, name=e.name, daemon=True)
        t.start()
        return t

    def thread_sync(self, fn: Callable[..., Any], *args: Any, kind: str, name: str = "", owner: str | None = None) -> Any:
        """给工作线程里的调用方：就在当前线程执行 fn，不另起线程、不占名额、不超时；只把这一件事转回事件循环登记（登记不等结果）。
        没有事件循环（还没起、已关）时照样执行，只是不登记。事件循环线程里调用会堵住循环，请改用 await thread(...)。"""
        loop = self._loop
        if loop is None or loop.is_closed():
            return fn(*args)
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            raise RuntimeError("thread_sync 只给工作线程用；事件循环里请 await thread(...)")
        box: dict[str, Entry] = {}
        ready = threading.Event()

        def reg() -> None:
            try:
                box["e"] = self._add(name or f"thread:{kind}", "thread", owner, "external", where, thread_kind=kind)
            finally:
                ready.set()

        where = _caller()
        try:
            loop.call_soon_threadsafe(reg)
        except RuntimeError:
            return fn(*args)
        try:
            return fn(*args)
        finally:
            ready.wait(1.0)
            e = box.get("e")
            if e is not None:
                with contextlib.suppress(RuntimeError):
                    loop.call_soon_threadsafe(self._drop, e)

    # ---------- 关停 ----------
    async def stop_all(self, deadline_s: float = 5.0) -> list[str]:
        """统一停：cancel 的立刻取消；wait 的先 set 它的 stop 事件、等它自己收尾（每条 grace_s，没给就是 deadline_s；都不超过 deadline_s），到点再取消。
        返回到点仍没停下来的名字（线程、external 不算：线程停不了，external 由各自的主人停）。登记在手，所以漏登的循环这里看不到——起循环一律经 spawn / loop。"""
        deadline = max(0.0, float(deadline_s))
        t0 = time.monotonic()
        seen: dict[int, Entry] = {}

        async def settle(e: Entry, rem: float) -> None:
            t = e.task
            assert t is not None
            if e.mode == "wait":
                await asyncio.wait({t}, timeout=min(rem, e.grace_s if e.grace_s is not None else rem))
                if not t.done():
                    t.cancel()
            await asyncio.wait({t}, timeout=min(CANCEL_GRACE_S, max(rem, 0.1)) if e.mode == "cancel" else CANCEL_GRACE_S)

        for _ in range(5):
            mine = [e for e in list(self._entries.values())
                    if e.kind != "thread" and e.mode != "external" and e.task is not None and not e.task.done() and e.eid not in seen]
            if not mine:
                break
            rem = max(0.0, deadline - (time.monotonic() - t0))
            for e in mine:
                seen[e.eid] = e
                if e.mode == "cancel" or rem <= 0:
                    e.task.cancel()
                elif e.stop is not None:
                    e.stop.set()
            await asyncio.gather(*(settle(e, rem) for e in mine), return_exceptions=True)
        return sorted(e.name for e in seen.values() if e.task is not None and not e.task.done())

    def pending(self, prefix: str = "", *, kind: str | None = None) -> list["asyncio.Task[Any]"]:
        """名字以 prefix 开头、还没结束的任务（等一批同类任务收尾用，比如停手机任务时等它们落账）。"""
        try:
            here = asyncio.get_running_loop()
        except RuntimeError:
            here = None
        return [e.task for e in list(self._entries.values())
                if e.task is not None and not e.task.done() and e.name.startswith(prefix) and (kind is None or e.kind == kind)
                and (here is None or e.task.get_loop() is here)]

    def cancel_prefix(self, prefix: str) -> int:
        """取消名字以 prefix 开头的任务，返回取消了几个。"""
        ts = self.pending(prefix)
        for t in ts:
            t.cancel()
        return len(ts)

    # ---------- 读 ----------
    def count(self, owner: str | None = None, *, kind: str | None = None) -> int:
        """当前在账的条数；按 owner（M58 据此限量）、按种类（loop / task / thread）数。"""
        return sum(1 for e in self._entries.values() if (owner is None or e.owner == owner) and (kind is None or e.kind == kind))

    def names(self, kind: str | None = None) -> list[str]:
        return sorted(e.name for e in self._entries.values() if kind is None or e.kind == kind)

    def status(self) -> dict:
        now = self.clock()
        rows = sorted(self._entries.values(), key=lambda e: (e.started_at, e.eid))
        return {"loops": [e.row(now) for e in rows if e.kind == "loop"],
                "tasks": [e.row(now) for e in rows if e.kind == "task"],
                "threads": [e.row(now) for e in rows if e.kind == "thread"],
                "failures": list(self.failures)}

    def summary(self) -> dict:
        """健康口用的条数。"""
        n = {k: self.count(kind=k) for k in ("loop", "task", "thread")}
        return {"loops": n["loop"], "tasks": n["task"], "threads": n["thread"], "failed": len(self.failures)}


_UNSET = object()
END = object()   # tick 返回它：这条拍式循环正常结束（出账），不再起下一拍

# ---------- 模块级入口（没有 app 的小模块用）----------
_current: "Bg | None" = None   # App 的 Jobs 建好后指向它的 bg（后建的盖前面的）
_staging: "Bg | None" = None   # 还没有 Jobs 时的暂存登记


def current() -> Bg:
    global _staging
    if _current is not None:
        return _current
    if _staging is None:
        _staging = Bg(None)  # type: ignore[arg-type]  暂存登记只用 spawn / start_thread / pending，不用 jm
    return _staging


def adopt(b: Bg) -> None:
    """Jobs 建好 bg 时调：它成为当前登记，暂存里还没结束的任务并进来。线程停不了、也不进 stop_all，留在暂存账里等它自己结束（并过来只会让新账多出别的账的线程）。"""
    global _current, _staging
    st, _staging = _staging, None
    _current = b
    if st is None or st is b:
        return
    moving = [e for e in list(st._entries.values()) if e.kind != "thread"]
    for e in moving:
        with st._lock:
            st._entries.pop(e.eid, None)
        with b._lock:
            b._next += 1
            e.eid = b._next
            b._entries[e.eid] = e
        if e.task is not None and not e.task.done():
            e.task.add_done_callback(lambda _t, _e=e: b._drop(_e))  # 原回调的 _drop 落在暂存账上（已无此条），这里补一个落在新账上的


def spawn(coro: Awaitable, *, name: str, owner: str | None = None, **kw: Any) -> "asyncio.Task[Any] | None":
    return current().spawn(coro, name=name, owner=owner, **kw)


def start_thread(fn: Callable[..., Any], *args: Any, kind: str, name: str = "", owner: str | None = None) -> threading.Thread:
    return current().start_thread(fn, *args, kind=kind, name=name, owner=owner)


def pending(prefix: str = "", *, kind: str | None = None) -> list["asyncio.Task[Any]"]:
    return current().pending(prefix, kind=kind)


def cancel_prefix(prefix: str) -> int:
    return current().cancel_prefix(prefix)


def _val(v: Any) -> float:
    try:
        return max(0.0, float(v() if callable(v) else v))
    except Exception:  # 间隔函数出错：按 1 秒，别让循环退出
        log.exception("后台循环：取间隔出错")
        return 1.0


async def _stopped(stop: asyncio.Event, timeout: float, wake: asyncio.Event | None = None) -> bool:
    """等 timeout 秒；stop 来了提前返回 True；wake 先来就清掉它、返回 False（提前开始下一拍）。"""
    if wake is None:
        try:
            await asyncio.wait_for(stop.wait(), timeout)
            return True
        except asyncio.TimeoutError:
            return False
    a, b = asyncio.ensure_future(stop.wait()), asyncio.ensure_future(wake.wait())
    try:
        await asyncio.wait({a, b}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        a.cancel()
        b.cancel()
    if stop.is_set():
        return True
    wake.clear()
    return False


class _Timed:
    """await 一个协程，同时累计「它在事件循环上真正跑着」的时间（每次被推进一步的耗时，不含挂起等待）：一拍占了多久循环，看这个，不看墙钟。"""

    def __init__(self, aw: Awaitable, held: list[float]):
        self.aw, self.held = aw, held

    def __await__(self):
        it = self.aw.__await__()
        send: Any = None
        exc: BaseException | None = None
        while True:
            t0 = time.perf_counter()
            try:
                y = it.throw(exc) if exc is not None else it.send(send)
            except StopIteration as done:
                self.held[0] += time.perf_counter() - t0
                return done.value
            except BaseException:
                self.held[0] += time.perf_counter() - t0
                raise
            self.held[0] += time.perf_counter() - t0
            send, exc = None, None
            try:
                send = yield y
            except GeneratorExit:
                close = getattr(it, "close", None)
                if close is not None:
                    close()
                raise
            except BaseException as err:  # noqa: BLE001  取消等：原样交给里面那层
                exc = err
