# 事件循环卡顿探针：每 100 ms 睡一次，醒来晚了超过阈值（[net] loop_lag_warn_ms，默认 300）就 warning 并计数。
# 用途：中继 / WS 的「25 s 没回音」有一部分不是网络，是 Core 自己的事件循环被同步调用（大 JSON、sqlite、subprocess.run…）卡住发不出 ping；
# 卡顿次数经 /v1/health 的 loop_lag_count 暴露，和中继断开的时间点对得上就是本机的问题。
# 卡住时抓栈（[net] loop_stall_stack_ms，默认 500，0 = 关；阈值和名额在 policies/runs.toml [loop_stall] 可热改）：一个守护线程每 100 ms 看一眼探针的心跳，
# 事件循环超过阈值没跳时从 sys._current_frames() 取事件循环线程的栈写进日志：阈值的 1、2、3 倍各看一次（每小时最多 max_per_hour 次）；
# 卡到 long_ms 起再在 long_ms 的 1、2、4、8… 倍各看一次，另算名额——几秒到几十秒的长卡顿才是端上「一直等、连接断开」的那种，不能因为短卡顿用完名额就不记。
# 事件循环卡在库锁（db.py）上或已经卡得很长时，把正在跑代码（不是空闲等活）的其他线程的栈一起写上：锁多半在它们手里。栈相同只写一次；只记文件、行号、函数名，不记参数和数据。
# 卡顿只在事后才知道多长，所以栈必须在卡着的时候从别的线程取；平时的开销只是线程每 100 ms 比较一次时间。
# 压力闸门：每拍的延迟毫秒数进最近窗口（[loop_stall] pressure_window），样本够 10 个且窗口 p95 ≥ pressure_p95_ms 就是「现在很忙」（under_pressure()）；
# 重活入口开工前 await calm() 等到不忙（最多 calm_max_wait_s）。探针归 App（app.loop_monitor，构造时创建），[net] loop_lag_warn_ms = 0 只关告警日志和抓栈，采样与闸门照常。
# 数据取走：每小时一次、停止时一次，把 DB.lock_stats() 和 snapshot() 打成一行 `core.stats {json}`（INFO，pam.loop）；计数是进程内的，行里带 started_at，按它去重汇总跨重启的数。
# 用法：App 里 self.loop_monitor = LoopMonitor(cfg.loop_lag_warn_ms, stall_ms=cfg.loop_stall_stack_ms, hot=True, db_stats=self.db.lock_stats)；serve() 里 asyncio.create_task(app.loop_monitor.run(stop))
from __future__ import annotations

import asyncio
import json
import logging
import math
import sys
import sysconfig
import threading
import time
import traceback
from collections import deque
from typing import Callable

log = logging.getLogger("pam.loop")
INTERVAL_S = 0.1
STALL_SAMPLES = 3  # 同一次卡顿：卡到阈值、2 倍、3 倍时各看一次栈
STALL_MAX_PER_HOUR = 12
STALL_LONG_MS = 3000
STALL_LONG_MAX_PER_HOUR = 40
SUMMARY_MAX_PER_HOUR = 200  # 卡顿结束时的「起止栈 + 时长」行：只有卡到 long_ms 以上的才写，不占上面两档名额，只设一个防刷屏的硬上限
LONG_SAMPLES = 6  # 长卡顿再看几次：long_ms 的 1、2、4、8、16、32 倍
STACK_LIMIT = 40  # 只留最内层这么多帧
PEER_LIMIT = 12  # 其他线程每个只留最内层这么多帧
PEER_MAX = 4
POLICY_EVERY_S = 5.0
PRESSURE_MIN_SAMPLES = 10  # 窗口里样本不足这么多：恒不忙
PRESSURE_P95_MS = 50.0
PRESSURE_WINDOW = 50
CALM_MAX_WAIT_S = 5.0
STATS_EVERY_S = 3600.0
STATS_EVENT = "core.stats"


def frames(frame, limit: int = STACK_LIMIT) -> str:
    """栈的每一帧写成「文件:行 函数」，最外层在上；不带源码行、参数和局部变量。"""
    out = []
    for fs in traceback.extract_stack(frame)[-limit:]:
        fn = fs.filename.replace("\\", "/")  # Windows 的路径分隔符：不换掉，下面按 /src/ 截短和 _innermost_in_db 按 pam/store/db.py 认都会落空
        short = fn.rsplit("/src/", 1)[-1] if "/src/" in fn else fn.rsplit("/site-packages/", 1)[-1] if "/site-packages/" in fn else fn.rsplit("/", 1)[-1]
        out.append(f"  {short}:{fs.lineno} {fs.name}\n")
    return "".join(out)


def task_stack(task: "asyncio.Task", limit: int = STACK_LIMIT) -> str:
    """一个 asyncio 任务此刻挂在哪：顺着 await 链取每层协程的当前行，写成「文件:行 函数」（最外层在上）；停止后回合久不收尾时抓一次（Agent.cancel）。"""
    out = []
    co = task.get_coro()
    while co is not None and len(out) < limit:
        fr = getattr(co, "cr_frame", None) or getattr(co, "gi_frame", None)
        if fr is None:
            break
        fn = fr.f_code.co_filename.replace("\\", "/")
        short = fn.rsplit("/src/", 1)[-1] if "/src/" in fn else fn.rsplit("/", 1)[-1]
        out.append(f"  {short}:{fr.f_lineno} {fr.f_code.co_name}\n")
        co = getattr(co, "cr_await", None) or getattr(co, "gi_yieldfrom", None)
    return "".join(out)


_STDLIB = sysconfig.get_paths()["stdlib"]


def _busy(frame) -> bool:
    """线程在跑标准库以外的代码（Core、第三方库）：空闲的线程池工作线程只停在 threading / queue 里，不算。"""
    while frame is not None:
        f = frame.f_code.co_filename
        if not f.startswith("<") and f != __file__ and (not f.startswith(_STDLIB) or "site-packages" in f):
            return True
        frame = frame.f_back
    return False


def _innermost_in_db(stack: str) -> bool:
    """frames() 的输出里最内层（最后一行）那帧在 pam/store/db.py：事件循环卡在等库锁或库调用上。"""
    return "pam/store/db.py:" in stack.rstrip().rsplit("\n", 1)[-1]


# 卡顿归因（只看事件循环线程栈最内层那一帧，「文件:行 函数」）：同一个 5 秒，卡在 socket 写上（线路 / 网卡 / 代理）和卡在磁盘 stat/open 上（慢盘 / 杀软）是两种病，
# 日志与 core.stats 要能一眼分开；db 另有 stall_in_db，不在这里重复。
STALL_NET, STALL_DISK, STALL_IDLE, STALL_OTHER = "net", "disk", "idle", "other"
STALL_LABELS = {STALL_NET: "网络读写", STALL_DISK: "磁盘读写", STALL_IDLE: "事件轮询空等", STALL_OTHER: ""}
_NET_FILES = ("windows_events.py", "proactor_events.py", "selector_events.py", "sslproto.py", "socket.py", "streams.py")
_IDLE_FUNCS = ("_poll", "select", "_run_once")  # 循环停在自己的等待调用里：醒得晚是操作系统调度 / 计时器，不是 Core 的代码占着
_DISK_FILES = ("pathlib.py", "genericpath.py", "glob.py", "shutil.py", "tempfile.py", "ntpath.py", "posixpath.py", "io.py", "zipfile.py", "<frozen os>")
_DISK_FUNCS = ("_path_stat", "_path_is_mode_type", "_write_atomic", "_cache_bytecode", "get_data", "listdir", "scandir")


def classify_stack(stack: str) -> str:
    """frames() 输出的最内层一帧归到 net / disk / idle / other（db 由 _innermost_in_db 另判）。"""
    last = stack.rstrip().rsplit("\n", 1)[-1].strip()
    where, _, func = last.rpartition(" ")
    fname = where.rsplit(":", 1)[0].replace("\\", "/").rsplit("/", 1)[-1]
    if fname in ("windows_events.py", "selectors.py") and func in _IDLE_FUNCS:
        return STALL_IDLE
    if fname in _NET_FILES:
        return STALL_NET
    if fname in _DISK_FILES or fname.startswith("<frozen importlib") or func in _DISK_FUNCS:
        return STALL_DISK
    return STALL_OTHER


class StallSampler:
    """事件循环线程超过 [stall_ms] 没跳心跳时，从守护线程记下它的栈（必要时连同其他线程的栈）。"""

    def __init__(self, stall_ms: float = 500, poll_s: float = INTERVAL_S, max_per_hour: int = STALL_MAX_PER_HOUR,
                 long_ms: float = STALL_LONG_MS, long_max_per_hour: int = STALL_LONG_MAX_PER_HOUR, peers: bool = True, hot: bool = False):
        self.stall_s = float(stall_ms) / 1000
        self.poll_s = poll_s
        self.max_per_hour = max_per_hour
        self.long_s = float(long_ms) / 1000
        self.long_max_per_hour = long_max_per_hour
        self.peers = peers
        self.hot = hot  # 按 policies/runs.toml [loop_stall] 现取阈值（serve 里开；测试用构造参数）
        self._policy_at = 0.0
        self.dumps = 0  # 写进日志的栈（进程启动起累计）
        self.stall_in_db = 0  # 其中最内层帧在 pam/store/db.py 的份数
        self.stall_other = 0  # 其余
        self.stall_kinds = {STALL_NET: 0, STALL_DISK: 0, STALL_IDLE: 0}  # stall_other 里再按最内层帧分：网络读写 / 磁盘读写 / 事件轮询空等（见 classify_stack）
        self._beat = time.monotonic()
        self._target: int | None = None
        self._stall_beat = -1.0  # 正在记录的这次卡顿对应的心跳
        self._samples = 0
        self._last_stack = ""
        self._recent: list[float] = []
        self._recent_long: list[float] = []
        self._recent_sum: list[float] = []
        self._open = False  # 这次卡顿已经取过栈、还没收尾
        self._first_stack = ""  # 这次卡顿第一次取到的栈（不论有没有写进日志）
        self._latest_stack = ""  # 最近一次取到的栈
        self.summaries = 0  # 写过的收尾行（进程启动起累计）
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def beat(self) -> None:
        self._beat = time.monotonic()

    def start(self, target: int | None = None) -> None:
        """[target] 事件循环所在线程，默认调用方线程。"""
        self._target = target if target is not None else threading.get_ident()
        self._beat = time.monotonic()
        self._stop.clear()
        self._thread = threading.Thread(target=self._watch, name="pam-loop-stall", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _watch(self) -> None:
        while not self._stop.wait(self.poll_s):
            try:
                self.check(time.monotonic())
            except Exception:  # 诊断出错不能拖累 Core
                log.debug("卡顿抓栈失败", exc_info=True)

    def _refresh(self, now: float) -> None:
        if not self.hot or now - self._policy_at < POLICY_EVERY_S:
            return
        self._policy_at = now
        from ..base import design

        p = design.policy("runs")
        self.stall_s = float(p.get("loop_stall.stack_ms", self.stall_s * 1000)) / 1000
        self.max_per_hour = int(p.get("loop_stall.max_per_hour", self.max_per_hour))
        self.long_s = float(p.get("loop_stall.long_ms", self.long_s * 1000)) / 1000
        self.long_max_per_hour = int(p.get("loop_stall.long_max_per_hour", self.long_max_per_hour))
        self.peers = bool(p.get("loop_stall.peers", self.peers))

    def _close(self, now: float, beat: float) -> str | None:
        """一次卡顿结束（心跳又跳了）：卡到 long_ms 以上的写一行「共卡了多久 + 起点栈 + 最后一次栈」，
        这样即使抓栈名额用完、中间的取样都被去重，最大的卡顿也一定留得下栈和时长。返回写下的文字。"""
        self._open = False
        first, last = self._first_stack, self._latest_stack
        ms = (beat - self._stall_beat) * 1000  # 上一次心跳到这一次心跳的间隔 = 卡顿时长（含一拍）
        if self.long_s <= 0 or ms < self.long_s * 1000 or not first:
            return None
        self._recent_sum[:] = [t for t in self._recent_sum if now - t < 3600]
        if len(self._recent_sum) >= SUMMARY_MAX_PER_HOUR:
            return None
        self._recent_sum.append(now)
        self.summaries += 1
        text = f"起点的栈：\n{first}" + (f"最后一次取到的栈：\n{last}" if last != first else "")
        log.warning("事件循环卡顿结束，共卡了 %d ms：\n%s", round(ms), text)
        return text

    def _due(self, k: int) -> float | None:
        """第 k 次（从 0 数）该在卡住多久时看；看够了返回 None。"""
        if k < STALL_SAMPLES:
            return self.stall_s * (k + 1)
        k -= STALL_SAMPLES
        return self.long_s * (2 ** k) if self.long_s > 0 and k < LONG_SAMPLES else None

    def check(self, now: float) -> str | None:
        """卡着且到了下一次该看的时候取一次栈；新的一次卡顿或栈变了才写日志，返回写下的栈。"""
        self._refresh(now)
        beat = self._beat
        if self._open and beat != self._stall_beat:  # 心跳又跳了：上一次卡顿结束
            self._close(now, beat)
        stalled = now - beat
        if self.stall_s <= 0 or stalled < self.stall_s or self._target is None:
            return None
        if beat != self._stall_beat:
            self._stall_beat, self._samples, self._last_stack = beat, 0, ""
            self._first_stack = self._latest_stack = ""
        k = self._samples
        due = self._due(k)
        if due is None or stalled < due:
            return None
        while (nxt := self._due(k + 1)) is not None and stalled >= nxt:
            k += 1  # 一次越过了好几个点（守护线程被挤着）：只看一次
        self._samples = k + 1
        long = self.long_s > 0 and stalled >= self.long_s
        cur = sys._current_frames()
        frame = cur.get(self._target)
        if frame is None:
            return None
        stack = frames(frame)
        self._open = True
        self._first_stack = self._first_stack or stack
        self._latest_stack = stack
        # 先查名额、再查「栈相同」，没写的不更新 _last_stack：短卡顿名额用完后，同一次卡顿卡到 long_ms 时栈还是同一个，
        # 以前这里先去重并记下栈、后查名额，长卡顿的那次取样被当成重复丢掉，最长的几次一条栈都没留（2026-11-20 10:13~10:47 的 12~24 s）
        recent = self._recent_long if long else self._recent
        recent[:] = [t for t in recent if now - t < 3600]
        if len(recent) >= (self.long_max_per_hour if long else self.max_per_hour):
            return None
        if stack == self._last_stack:
            return None
        self._last_stack = stack
        recent.append(now)
        self.dumps += 1
        in_db = _innermost_in_db(stack)
        kind = STALL_OTHER if in_db else classify_stack(stack)
        if in_db:
            self.stall_in_db += 1
        else:
            self.stall_other += 1
            if kind in self.stall_kinds:
                self.stall_kinds[kind] += 1
        text = stack
        if self.peers and (long or in_db):
            names = {t.ident: t.name for t in threading.enumerate()}
            others = [(tid, f) for tid, f in cur.items() if tid not in (self._target, threading.get_ident()) and _busy(f)]
            for tid, f in others[:PEER_MAX]:
                text += f"其他线程 {names.get(tid, tid)}：\n" + frames(f, PEER_LIMIT)
        label = "数据库" if in_db else STALL_LABELS[kind]
        log.warning("事件循环已卡住 %d ms%s，事件循环线程的栈：\n%s", stalled * 1000, f"（卡在{label}）" if label else "", text)
        return text


class LoopMonitor:
    def __init__(self, warn_ms: float = 300, interval_s: float = INTERVAL_S, stall_ms: float = 0, hot: bool = False, *,
                 pressure_p95_ms: float = PRESSURE_P95_MS, pressure_window: int = PRESSURE_WINDOW, calm_max_wait_s: float = CALM_MAX_WAIT_S,
                 db_stats: Callable[[], dict] | None = None, clock: Callable[[], float] = time.monotonic, sleep=asyncio.sleep):
        self.warn_ms = float(warn_ms)  # <= 0：不打告警日志、不抓栈；采样和压力判断照常
        self.interval_s = interval_s
        self.lag_count = 0  # 超阈值的次数（进程启动起累计）
        self.max_lag_ms = 0.0  # 见过的最大卡顿
        self.last_lag_at = 0.0  # 最近一次超阈值的 time.time()
        self.sampler = StallSampler(stall_ms, interval_s, hot=hot) if stall_ms > 0 and self.warn_ms > 0 else None
        self.hot = hot  # 压力闸门的三个键按 policies/runs.toml [loop_stall] 现取（App 里开；测试用构造参数）
        self.pressure_p95_ms = float(pressure_p95_ms)
        self.calm_max_wait_s = float(calm_max_wait_s)
        self.window: deque[float] = deque(maxlen=max(1, int(pressure_window)))  # 最近每拍的延迟毫秒数
        self.db_stats = db_stats
        self.started_at = time.time()
        self._clock = clock
        self._sleep = sleep
        self._policy_at = -POLICY_EVERY_S
        self._stats_at = clock()
        self._stats_final = False
        self._beat_at = time.monotonic()

    def _refresh(self, now: float) -> None:
        if not self.hot or now - self._policy_at < POLICY_EVERY_S:
            return
        self._policy_at = now
        from ..base import design

        p = design.policy("runs")
        self.pressure_p95_ms = float(p.get("loop_stall.pressure_p95_ms", self.pressure_p95_ms))
        self.calm_max_wait_s = float(p.get("loop_stall.calm_max_wait_s", self.calm_max_wait_s))
        n = max(1, int(p.get("loop_stall.pressure_window", self.window.maxlen)))
        if n != self.window.maxlen:
            self.window = deque(self.window, maxlen=n)

    def observe(self, expected_s: float, actual_s: float) -> bool:
        """一次 sleep 实际用了 actual_s、本该 expected_s；超阈值记一次并 warning，返回是否超阈值。"""
        lag_ms = (actual_s - expected_s) * 1000
        self._refresh(self._clock())
        self.window.append(max(lag_ms, 0.0))
        if lag_ms > self.max_lag_ms:
            self.max_lag_ms = lag_ms
        if self.warn_ms <= 0 or lag_ms < self.warn_ms:
            return False
        self.lag_count += 1
        self.last_lag_at = time.time()
        log.warning("事件循环卡顿 %d ms（第 %d 次）", lag_ms, self.lag_count)
        return True

    def p95_ms(self) -> float:
        """窗口里延迟的 p95（最近邻法）；没有样本是 0。"""
        n = len(self.window)
        if not n:
            return 0.0
        return sorted(self.window)[math.ceil(0.95 * n) - 1]

    def under_pressure(self) -> bool:
        """现在是不是很忙：窗口样本不足 10 个恒为假；否则窗口 p95 ≥ pressure_p95_ms。"""
        return len(self.window) >= PRESSURE_MIN_SAMPLES and self.p95_ms() >= self.pressure_p95_ms

    async def calm(self, max_wait: float | None = None) -> bool:
        """不忙立即返回真；忙就等，最多 max_wait 秒（缺省 [loop_stall] calm_max_wait_s），到点仍忙返回假。"""
        if not self.under_pressure():
            return True
        wait = self.calm_max_wait_s if max_wait is None else float(max_wait)
        deadline = self._clock() + wait
        while True:
            left = deadline - self._clock()
            if left <= 0:
                return False
            await self._sleep(min(self.interval_s, left))
            if not self.under_pressure():
                return True

    def snapshot(self) -> dict:
        s = self.sampler
        return {"loop_lag_count": self.lag_count, "loop_lag_max_ms": int(self.max_lag_ms),
                "loop_p95_ms": int(self.p95_ms()), "under_pressure": self.under_pressure(),
                "stall_in_db": s.stall_in_db if s else 0, "stall_other": s.stall_other if s else 0,
                "stall_net": s.stall_kinds[STALL_NET] if s else 0, "stall_disk": s.stall_kinds[STALL_DISK] if s else 0, "stall_idle": s.stall_kinds[STALL_IDLE] if s else 0,
                **({"loop_stall_stacks": s.dumps} if s else {})}

    def log_stats(self, kind: str) -> None:
        """一行结构化日志：事件名 core.stats，字段 = kind（hourly / shutdown）+ started_at + DB.lock_stats() + snapshot()。"""
        try:
            row = {"event": STATS_EVENT, "kind": kind, "started_at": int(self.started_at), **(self.db_stats() if self.db_stats else {}), **self.snapshot()}
            log.info("%s %s", STATS_EVENT, json.dumps(row, ensure_ascii=False, sort_keys=True))
        except Exception:  # 度量出错不能拖累 Core
            log.debug("统计日志写失败", exc_info=True)

    def _tick_stats(self) -> None:
        now = self._clock()
        if now - self._stats_at >= STATS_EVERY_S:
            self._stats_at = now
            self.log_stats("hourly")

    # ---------- 拍式探针（登记名 loop_mon，起在 jobs/bg.py 的 loop 上）----------
    def begin(self) -> None:
        """探针起来：栈采样的守护线程开始看心跳，记下起点。"""
        self._beat_at = time.monotonic()
        if self.sampler:
            self.sampler.start()

    def beat(self) -> None:
        """一拍 = 一次「睡 interval_s、看醒来晚了多少」：两拍之间本该隔 interval_s，实际隔了多久就是事件循环这段时间的延迟。"""
        t = time.monotonic()
        if self.sampler:
            self.sampler.beat()
        self.observe(self.interval_s, t - self._beat_at)
        self._tick_stats()
        self._beat_at = time.monotonic()

    def finish(self) -> None:
        """探针停：守护线程跟着停，写一行收尾统计（只写一次）。"""
        if self.sampler:
            self.sampler.stop()
        if not self._stats_final:
            self._stats_final = True
            self.log_stats("shutdown")

    def attach(self, jm, stop: asyncio.Event):
        """登记到任务管理器（网关起来时调）：名字 loop_mon，每 interval_s 一拍，停时 finish。"""
        self.begin()
        return jm.loop("loop_mon", self.beat, every_s=self.interval_s, first_delay_s=self.interval_s, stop=stop, on_exit=self.finish)

    async def run(self, stop: asyncio.Event | None = None) -> None:
        """不带任务管理器的单独运行（测试 / 工具）：用一本临时账起同一条拍。"""
        from ..jobs.bg import Bg

        self.begin()
        await Bg(None).loop("loop_mon", self.beat, every_s=self.interval_s, first_delay_s=self.interval_s, stop=stop or asyncio.Event(), on_exit=self.finish)  # type: ignore[arg-type]


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("loop_monitor.probe", "U08-runtime-exec", "background", lambda app, ctx: app.loop_monitor.attach(ctx.jm, ctx.stop), kind="loop", needs_gateway=True)]
