"""事件循环卡顿探针（loop_monitor.py）：同步阻塞一次就记一次、/v1/health 带 loop_lag_count、[net] loop_lag_warn_ms 可配。"""
import asyncio
import logging
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

from pam.conf.config import load_config
from pam.entry.gateway import Gateway
from pam.runtime.loop_monitor import LoopMonitor


def test_blocking_call_counts_once(caplog, monkeypatch):
    from types import SimpleNamespace
    from pam.runtime import loop_monitor as lm

    clock = _Clock()
    monkeypatch.setattr(lm, "time", SimpleNamespace(monotonic=clock, time=time.time))
    mon = LoopMonitor(warn_ms=300, interval_s=0.05, clock=clock)
    mon.begin()
    with caplog.at_level(logging.WARNING, logger="pam.loop"):
        for elapsed in (0.05, 0.05):
            clock.now += elapsed
            mon.beat()
        assert mon.lag_count == 0
        clock.now += 0.55  # 一拍本应 50 ms，实际迟到 500 ms
        mon.beat()
        clock.now += 0.05
        mon.beat()
        mon.finish()
    assert mon.lag_count == 1
    assert mon.max_lag_ms == pytest.approx(500)
    assert "事件循环卡顿" in caplog.text
    assert mon.snapshot()["loop_lag_count"] == 1


def test_observe_threshold():
    mon = LoopMonitor(warn_ms=300)
    assert mon.observe(0.1, 0.35) is False  # 晚 250 ms，没过阈值
    assert mon.observe(0.1, 0.4) is True  # 晚 300 ms
    assert mon.observe(0.1, 1.1) is True
    assert mon.lag_count == 2 and int(mon.max_lag_ms) == 1000


def _stuck_in_sync_io():
    time.sleep(0.8)  # 冒充回合里一次同步阻塞（大 SQL、同步文件读写）


def test_stall_logs_event_loop_stack(caplog):
    # bugs-0.3.9.1 K5：卡住超过 loop_stall_stack_ms 时，守护线程把事件循环线程卡在哪一行写进日志
    async def main():
        mon = LoopMonitor(warn_ms=300, interval_s=0.05, stall_ms=300)
        stop = asyncio.Event()
        task = asyncio.create_task(mon.run(stop))
        await asyncio.sleep(0.3)
        assert mon.sampler.dumps == 0  # 正常跑：不抓栈
        _stuck_in_sync_io()
        await asyncio.sleep(0.2)
        stop.set()
        await asyncio.wait_for(task, 2)
        return mon

    with caplog.at_level(logging.WARNING, logger="pam.loop"):
        mon = asyncio.run(main())
    assert mon.sampler.dumps == 1  # 同一次卡顿栈没变：只写一次
    assert "事件循环已卡住" in caplog.text and "_stuck_in_sync_io" in caplog.text
    assert mon.snapshot()["loop_stall_stacks"] == 1
    assert mon.sampler._stop.is_set()  # run 结束时守护线程跟着停


def test_stall_sampler_thresholds_and_rate_limit():
    import threading

    from pam.runtime.loop_monitor import STALL_SAMPLES, StallSampler

    s = StallSampler(stall_ms=500, max_per_hour=2)
    s._target = threading.get_ident()
    s._beat = 100.0
    assert s.check(100.4) is None  # 没到阈值
    assert s.check(100.5) is not None  # 到阈值：记一次
    assert s.check(100.6) is None  # 同一次卡顿，没到 2 倍
    s._last_stack = "别的栈"  # 栈变了才会再写
    assert s.check(101.0) is not None
    s._last_stack = "别的栈"
    assert s.check(101.5) is None  # 已到每小时上限
    assert s.dumps == 2 and s._samples == STALL_SAMPLES
    s._beat = 5000.0  # 一小时后新的一次卡顿：重新计数
    assert s.check(5000.6) is not None and s.dumps == 3
    assert LoopMonitor(stall_ms=0).sampler is None  # 0 = 关


def test_config_default_and_override(tmp_path):
    c = load_config(tmp_path)
    assert c.loop_lag_warn_ms == 300
    assert c.loop_stall_stack_ms == 500
    f = tmp_path / "config.toml"
    f.write_text(f.read_text().replace("loop_lag_warn_ms = 300", "loop_lag_warn_ms = 0"))
    assert load_config(tmp_path).loop_lag_warn_ms == 0


async def test_health_reports_lag_count(app, tmp_path):
    gw = Gateway(app, None)
    c = TestClient(TestServer(gw.make_app()))
    await c.start_server()
    try:
        assert not hasattr(gw, "loop_monitor")  # 探针归 App，网关上不留别名
        h = await (await c.get("/v1/health")).json()
        assert h["loop_lag_count"] == 0  # 探针恒创建：没卡顿也有字段
        app.loop_monitor.observe(0.1, 0.9)
        h = await (await c.get("/v1/health")).json()
        assert h["loop_lag_count"] == 1 and h["loop_lag_max_ms"] == 800
        # 压力闸门和卡顿栈分类、等库锁度量都进健康口
        assert h["loop_p95_ms"] == 800 and h["under_pressure"] is False  # 样本不足 10 个恒为假
        assert h["stall_in_db"] == 0 and h["stall_other"] == 0
        for k in ("db_lock_wait_count", "db_lock_wait_count_loop", "db_lock_wait_count_other", "db_lock_wait_max_ms", "db_write_hold_max_ms"):
            assert k in h
        for _ in range(20):
            app.loop_monitor.observe(0.1, 0.5)
        assert (await (await c.get("/v1/health")).json())["under_pressure"] is True
    finally:
        await c.close()


@pytest.mark.cfg(loop_lag_warn_ms=0)
async def test_zero_warn_threshold_keeps_monitor_and_fields(app, caplog):
    assert isinstance(app.loop_monitor, LoopMonitor) and app.loop_monitor.warn_ms == 0 and app.loop_monitor.sampler is None
    gw = Gateway(app, None)
    c = TestClient(TestServer(gw.make_app()))
    await c.start_server()
    try:
        with caplog.at_level(logging.WARNING, logger="pam.loop"):
            app.loop_monitor.observe(0.1, 0.9)
        h = await (await c.get("/v1/health")).json()
        assert "事件循环卡顿" not in caplog.text  # 不打告警日志
        assert h["loop_lag_count"] == 0 and h["loop_lag_max_ms"] == 800 and h["loop_p95_ms"] == 800 and "under_pressure" in h  # 字段仍在
    finally:
        await c.close()


def test_long_stall_is_sampled_even_after_short_quota_is_used():
    # 11-12 线上：短卡顿每小时 12 次的名额早用完，几秒到二十几秒的长卡顿一条栈都没有
    import threading

    from pam.runtime.loop_monitor import STALL_SAMPLES, StallSampler

    s = StallSampler(stall_ms=500, max_per_hour=1, long_ms=3000)
    s._target = threading.get_ident()
    s._beat = 100.0
    assert s.check(100.5) is not None
    s._last_stack = "别的栈"
    assert s.check(101.0) is None  # 短卡顿名额用完
    s._last_stack = "别的栈"
    assert s.check(103.0) is not None  # 卡到 long_ms：另算名额，照样记
    s._last_stack = "别的栈"
    assert s.check(105.0) is None  # 下一次在 2 倍（6 s）
    assert s.check(106.1) is not None
    s._beat = 200.0  # 新的一次卡顿，守护线程第一次看到时已经卡了 4 s：直接按长卡顿记一次，不补前面的点
    assert s.check(204.0) is not None and s._samples == STALL_SAMPLES + 1
    assert s.dumps == 4


def test_stack_has_only_file_line_function():
    import re
    import sys

    from pam.runtime.loop_monitor import frames

    text = frames(sys._getframe())
    assert "test_stack_has_only_file_line_function" in text
    assert all(re.fullmatch(r"  [^\n]+:\d+ [\w<>.]+", ln) for ln in text.splitlines())  # 不带源码行、参数


def _holds_db_lock(db, started, secs):
    with db.write():
        started.set()
        time.sleep(secs)


def test_stall_on_db_lock_also_logs_the_holder(tmp_path, caplog):
    # 线上 55 次卡在 background.recent_user 的 db.one：那条查询本身 0 ms，是在等别的线程手里的库锁；要连持锁的线程一起记。
    # 读连接池（X21）之后读不再等库锁，这里等锁的是写；记栈的逻辑不变
    import threading

    from pam.store.db import DB

    db = DB(tmp_path / "t.db")

    async def main():
        mon = LoopMonitor(warn_ms=300, interval_s=0.05, stall_ms=300)
        stop = asyncio.Event()
        task = asyncio.create_task(mon.run(stop))
        await asyncio.sleep(0.2)
        started = threading.Event()
        th = threading.Thread(target=_holds_db_lock, args=(db, started, 0.8), name="holder")
        th.start()
        started.wait(2)
        with db.write() as c:  # 事件循环线程在这里等锁（读走只读连接不等锁，等库锁的只剩写）
            c.execute("SELECT 1")
        await asyncio.sleep(0.2)
        stop.set()
        await asyncio.wait_for(task, 2)
        th.join(2)

    with caplog.at_level(logging.WARNING, logger="pam.loop"):
        asyncio.run(main())
    assert "pam/store/db.py:" in caplog.text and "其他线程 holder" in caplog.text and "_holds_db_lock" in caplog.text


def test_thresholds_follow_policy(monkeypatch):
    from pam.base import design
    from pam.runtime.loop_monitor import StallSampler

    vals = {"loop_stall.stack_ms": 800, "loop_stall.max_per_hour": 3, "loop_stall.long_ms": 5000, "loop_stall.long_max_per_hour": 7, "loop_stall.peers": False}

    class P:
        def get(self, k, d):
            return vals.get(k, d)

    monkeypatch.setattr(design, "policy", lambda domain: P())
    s = StallSampler(stall_ms=500, hot=True)
    s._refresh(1000.0)
    assert (s.stall_s, s.max_per_hour, s.long_s, s.long_max_per_hour, s.peers) == (0.8, 3, 5.0, 7, False)
    vals["loop_stall.stack_ms"] = 0
    s._refresh(1001.0)
    assert s.stall_s == 0.8  # 5 s 内不重读
    s._refresh(1006.0)
    assert s.stall_s == 0 and s.check(2000.0) is None  # 0 = 不取栈


def _feed(mon, ms, n):
    for _ in range(n):
        mon.observe(0.1, 0.1 + ms / 1000)


def test_pressure_needs_enough_high_samples():
    mon = LoopMonitor(warn_ms=0)
    _feed(mon, 200, 20)
    assert mon.under_pressure() and mon.p95_ms() >= 200
    assert mon.snapshot()["under_pressure"] is True and mon.snapshot()["loop_p95_ms"] >= 199
    calm = LoopMonitor(warn_ms=0)
    _feed(calm, 5, 40)
    assert not calm.under_pressure()


def test_pressure_false_below_ten_samples():
    mon = LoopMonitor(warn_ms=0)
    _feed(mon, 500, 9)
    assert not mon.under_pressure()
    _feed(mon, 500, 1)
    assert mon.under_pressure()


def test_window_is_bounded_and_forgets_old_samples():
    mon = LoopMonitor(warn_ms=0, pressure_window=20)
    _feed(mon, 500, 20)
    assert mon.under_pressure()
    _feed(mon, 1, 20)
    assert len(mon.window) == 20 and not mon.under_pressure()


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


async def test_calm_times_out_under_pressure_then_returns_true_when_it_drops():
    clk = _Clock()
    napped = []

    async def nap(secs):  # 注入的睡眠：只推进假时钟，不真睡
        napped.append(secs)
        clk.now += secs

    mon = LoopMonitor(warn_ms=0, clock=clk, sleep=nap)
    _feed(mon, 300, 20)
    assert await mon.calm(0.1) is False  # 持续高延迟：到点返回假
    assert clk.now >= 1000.1 and sum(napped) <= 0.1 + 1e-9

    async def nap_and_recover(secs):  # 睡着睡着延迟回落（每拍补一个低延迟样本）
        clk.now += secs
        _feed(mon, 1, 1)

    mon._sleep = nap_and_recover
    assert await mon.calm(5) is True
    assert not mon.under_pressure()
    assert await mon.calm(0) is True  # 不忙立即返回


async def test_calm_default_wait_reads_calm_max_wait_s():
    clk = _Clock()

    async def nap(secs):
        clk.now += secs

    mon = LoopMonitor(warn_ms=0, clock=clk, sleep=nap, calm_max_wait_s=2)
    _feed(mon, 300, 20)
    t0 = clk.now
    assert await mon.calm() is False
    assert 2 <= clk.now - t0 < 2.2


def test_pressure_keys_follow_policy(monkeypatch):
    from pam.base import design

    vals = {"loop_stall.pressure_p95_ms": 500, "loop_stall.pressure_window": 12, "loop_stall.calm_max_wait_s": 9}

    class P:
        def get(self, k, d):
            return vals.get(k, d)

    monkeypatch.setattr(design, "policy", lambda domain: P())
    mon = LoopMonitor(warn_ms=0, hot=True)
    _feed(mon, 200, 20)
    assert (mon.pressure_p95_ms, mon.window.maxlen, mon.calm_max_wait_s) == (500, 12, 9)
    assert not mon.under_pressure()  # 200 ms < 500 ms


def test_policy_defaults_match_runs_toml():
    from pam.base import design

    p = design.policy("runs")
    assert (p.get("loop_stall.pressure_p95_ms", None), p.get("loop_stall.pressure_window", None), p.get("loop_stall.calm_max_wait_s", None)) == (50, 50, 5)


def test_zero_warn_threshold_samples_but_does_not_warn(caplog):
    mon = LoopMonitor(warn_ms=0, stall_ms=500)
    with caplog.at_level(logging.WARNING, logger="pam.loop"):
        assert mon.observe(0.1, 0.9) is False
    assert "事件循环卡顿" not in caplog.text and mon.lag_count == 0
    assert mon.sampler is None  # 不抓栈
    h = mon.snapshot()
    assert h["loop_lag_count"] == 0 and h["loop_lag_max_ms"] == 800 and h["loop_p95_ms"] == 800 and h["stall_in_db"] == 0 and h["stall_other"] == 0


def test_stall_counts_split_by_innermost_frame():
    import threading

    from pam.runtime.loop_monitor import StallSampler

    s = StallSampler(stall_ms=500, max_per_hour=10)
    s._target = threading.get_ident()
    s._beat = 100.0
    assert s.check(100.5) is not None  # 这个测试文件里卡着：不在 db.py
    assert (s.stall_in_db, s.stall_other) == (0, 1)


def test_stall_in_db_counted(tmp_path):
    import threading

    from pam.store.db import DB
    from pam.runtime.loop_monitor import StallSampler

    db = DB(tmp_path / "t.db")
    s = StallSampler(stall_ms=100, max_per_hour=10, peers=False)
    started, release = threading.Event(), threading.Event()
    seen = []

    def blocked():  # 在 db.py 里等锁的线程：冒充事件循环线程
        seen.append(threading.get_ident())
        started.set()
        with db.write() as c:  # 读不等库锁了，在 db.py 里等锁的只剩写
            c.execute("SELECT 1")

    def holder():
        with db.write():
            release.wait(5)

    h = threading.Thread(target=holder)
    h.start()
    time.sleep(0.05)
    t = threading.Thread(target=blocked)
    t.start()
    started.wait(2)
    time.sleep(0.1)
    s._target = seen[0]
    s._beat = time.monotonic() - 1.0
    assert s.check(time.monotonic()) is not None
    release.set()
    h.join(2)
    t.join(2)
    assert (s.stall_in_db, s.stall_other) == (1, 0)


def _stats_lines(caplog):
    import json

    return [json.loads(r.getMessage().split(" ", 1)[1]) for r in caplog.records if r.getMessage().startswith("core.stats ")]


def test_hourly_and_shutdown_stats_lines(caplog):
    clk = _Clock()
    mon = LoopMonitor(warn_ms=0, clock=clk, db_stats=lambda: {"db_lock_wait_count": 3, "db_lock_wait_max_ms": 80.0})

    async def main():
        stop = asyncio.Event()
        task = asyncio.create_task(mon.run(stop))
        await asyncio.sleep(0.25)
        assert not _stats_lines(caplog)  # 没满一小时：没有
        clk.now += 3600
        await asyncio.sleep(0.25)
        assert len(_stats_lines(caplog)) == 1  # 推过一小时：恰好多一行
        clk.now += 100
        await asyncio.sleep(0.25)
        assert len(_stats_lines(caplog)) == 1
        stop.set()
        await asyncio.wait_for(task, 2)

    with caplog.at_level(logging.INFO, logger="pam.loop"):
        asyncio.run(main())
    rows = _stats_lines(caplog)
    assert [r["kind"] for r in rows] == ["hourly", "shutdown"]  # 关停时再出一行
    for r in rows:
        assert r["event"] == "core.stats" and r["started_at"] == int(mon.started_at)
        assert r["db_lock_wait_count"] == 3 and r["db_lock_wait_max_ms"] == 80.0
        for k in ("loop_lag_count", "loop_lag_max_ms", "loop_p95_ms", "under_pressure", "stall_in_db", "stall_other"):
            assert k in r


def test_cancel_also_writes_shutdown_line_once(caplog):
    mon = LoopMonitor(warn_ms=0)

    async def main():
        task = asyncio.create_task(mon.run(None))
        await asyncio.sleep(0.15)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    with caplog.at_level(logging.INFO, logger="pam.loop"):
        asyncio.run(main())
    assert [r["kind"] for r in _stats_lines(caplog)] == ["shutdown"]


# ---------- 卡顿归因：同样一个 5 秒，卡在 socket 写 / 磁盘 stat / 事件轮询空等 / 库，日志与计数要分得开（Windows 核 sunny 2026-11-19） ----------
WIN = r"C:\Users\anyut\.pam-solo\runtime\python\cpython-3.12-windows-x86_64-none\Lib"


def _stack(*lines):
    return "".join(f"  {x}\n" for x in lines)


def test_classify_stack_by_innermost_frame():
    from pam.runtime.loop_monitor import classify_stack, frames

    net = _stack("cli.py:1 main", f"{WIN}\\asyncio\\proactor_events.py:402 _loop_writing", f"{WIN}\\asyncio\\windows_events.py:542 send")
    disk = _stack("pam/base/design.py:53 _read", f"{WIN}\\pathlib.py:840 stat")
    imp = _stack("pam/x.py:1 f", "<frozen importlib._bootstrap_external>:147 _path_stat")
    idle = _stack("cli.py:1 main", f"{WIN}\\asyncio\\base_events.py:1961 _run_once", f"{WIN}\\asyncio\\windows_events.py:774 _poll")
    assert classify_stack(net) == "net"
    assert classify_stack(disk) == "disk" and classify_stack(imp) == "disk"
    assert classify_stack(idle) == "idle"  # 循环停在自己的等待里：不是 Core 代码占着
    assert classify_stack(_stack("pam/ingest/rollup.py:120 is_private_visit")) == "other"
    assert classify_stack("") == "other"


def test_frames_normalizes_windows_paths():
    import sys
    import types

    from pam.runtime.loop_monitor import _innermost_in_db, frames

    code = compile("def f(g):\n    return g()\n", r"C:\app\core\src\pam\store\db.py", "exec")
    ns: dict = {}
    exec(code, ns)
    out = ns["f"](lambda: frames(sys._getframe()))
    # Windows 全路径里的反斜杠不换掉，db.py 的栈认不出来（stall_in_db 恒为 0、不附持锁线程），整串路径也撑满日志
    assert "pam/store/db.py:" in out and "\\" not in out
    assert _innermost_in_db(out.split("  pam/store/db.py")[0] + "  pam/store/db.py:1 f\n")


def test_stall_sampler_counts_and_labels_net_and_disk(caplog, monkeypatch):
    import threading

    from pam.runtime import loop_monitor as lm

    s = lm.StallSampler(stall_ms=100, max_per_hour=10, peers=False)
    s._target = threading.get_ident()
    for fake, want in ((_stack(f"{WIN}\\asyncio\\windows_events.py:542 send"), "网络读写"), (_stack(f"{WIN}\\pathlib.py:840 stat"), "磁盘读写"),
                       (_stack(f"{WIN}\\asyncio\\windows_events.py:774 _poll"), "事件轮询空等")):
        caplog.clear()
        s._stall_beat, s._beat = -1.0, 100.0
        monkeypatch.setattr(lm, "frames", lambda frame, limit=lm.STACK_LIMIT, _f=fake: _f)  # conftest 给 monkeypatch.setattr 自动包 faithful：签名对不上真函数会当场报错
        with caplog.at_level(logging.WARNING, logger="pam.loop"):
            assert s.check(100.5) is not None
        assert f"（卡在{want}）" in caplog.text
        s._last_stack = ""
    assert s.stall_kinds == {"net": 1, "disk": 1, "idle": 1} and s.stall_other == 3 and s.stall_in_db == 0
    mon = LoopMonitor(warn_ms=300, stall_ms=100)
    mon.sampler.stall_kinds["net"] = 2
    snap = mon.snapshot()
    assert snap["stall_net"] == 2 and snap["stall_disk"] == 0 and snap["stall_idle"] == 0


def test_long_stall_keeps_a_stack_when_both_quotas_are_gone_and_stack_is_the_same():
    # 11-20 线上 10:13~10:47 的 12~24 s：短卡顿名额（12/小时）已用完，同一次卡顿里栈始终相同。
    # 以前先「栈相同不写」并记下栈、后查名额：卡到 3 s / 6 s 的取样被当成重复丢掉，连长卡顿名额都走不到，最长的几次一条栈都没有。
    import threading

    from pam.runtime.loop_monitor import StallSampler

    s = StallSampler(stall_ms=500, max_per_hour=1, long_ms=3000, long_max_per_hour=40)
    s._target = threading.get_ident()
    def at(t):  # 同一个调用点：事件循环栈里的行号相同，才是线上「同一个栈」
        return s.check(t)

    s._beat = 100.0
    assert [at(t) for t in (100.5,)][0] is not None  # 短卡顿名额（1）用掉
    s._beat = 200.0  # 又一次卡顿，栈和上次相同（取样都在同一行里调，外层行号才一样）；这次的短取样已没有名额
    short, long = [at(t) for t in (200.5, 203.0)]
    assert short is None
    assert long is not None  # 卡到 long_ms：走长卡顿名额，栈相同也要写（之前被当重复丢）
    assert s.dumps == 2


def test_long_stall_gets_a_closing_line_with_duration_and_stacks(caplog):
    # 卡顿结束时补一行：共卡了多久 + 起点栈 + 最后一次栈；名额全用完时也写，保证大卡顿一定留栈
    import threading

    from pam.runtime.loop_monitor import StallSampler

    s = StallSampler(stall_ms=500, max_per_hour=0, long_ms=3000, long_max_per_hour=0)  # 两档名额都是 0：取样一条都写不出来
    s._target = threading.get_ident()
    s._beat = 100.0
    with caplog.at_level(logging.WARNING, logger="pam.loop"):
        assert s.check(100.5) is None and s.check(103.0) is None and s.dumps == 0
        assert "事件循环卡顿结束" not in caplog.text  # 还没结束
        s._beat = 112.3  # 事件循环终于跳了一下：这次卡了 12.3 s
        s.check(112.35)
    assert s.summaries == 1
    msg = [r.getMessage() for r in caplog.records if "事件循环卡顿结束" in r.getMessage()]
    assert len(msg) == 1 and "共卡了 12300 ms" in msg[0] and "起点的栈" in msg[0] and "test_long_stall_gets_a_closing_line" in msg[0]
    s.check(112.4)
    assert s.summaries == 1  # 同一次卡顿只写一行


def test_short_stall_has_no_closing_line(caplog):
    import threading

    from pam.runtime.loop_monitor import StallSampler

    s = StallSampler(stall_ms=500, long_ms=3000)
    s._target = threading.get_ident()
    s._beat = 100.0
    with caplog.at_level(logging.WARNING, logger="pam.loop"):
        assert s.check(100.6) is not None
        s._beat = 101.0  # 卡了 1 s：不到 long_ms
        s.check(101.05)
    assert s.summaries == 0 and "事件循环卡顿结束" not in caplog.text
