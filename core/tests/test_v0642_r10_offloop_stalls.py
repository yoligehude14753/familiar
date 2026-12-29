# v0.6.4.2 R10：实测 10GB 真库暴露的事件循环卡顿根治回归。
# 1) 对话启动 / 每步准备：build_prompt、persona.stream_hold、tools_for 全部经工作线程，不在事件循环里查库 / 反序列化大 JSON。
# 2) 记忆整理：_backlog、window、nearest（含 text_similarity CPU 循环）不在事件循环里跑。
# 3) 记忆复核 / 画像 / 关于你 / 画像 loop：pick、pending、memory_lines、counts 不在事件循环里扫 memory_evidence / observations。
# 4) last_step.release 经 loops.tick 的 refill 在工作线程里读 goals。
from __future__ import annotations

import asyncio
import threading
import time

from conftest import finish
from pam.mem import last_step, portrait_loop
from pam.store.db import now
from pam.mem import memory as memory_mod
from test_memory_infer import add_claim

LAG_MAX_S = 0.20


class Probe:
    """每 5 ms 醒一次记最大晚醒，同时收集被监控同步函数实际运行的线程。"""

    def __init__(self):
        self.loop_tid = threading.get_ident()
        self.threads: list[tuple[str, int]] = []
        self.lag = 0.0

    def watch_fn(self, name, real, delay=0.10):
        def wrapped(*a, **k):
            self.threads.append((name, threading.get_ident()))
            time.sleep(delay)
            return real(*a, **k)
        return wrapped

    async def watch(self, stop: asyncio.Event) -> None:
        last = time.monotonic()
        while not stop.is_set():
            await asyncio.sleep(0.005)
            t = time.monotonic()
            self.lag = max(self.lag, t - last - 0.005)
            last = t

    async def run(self, coro):
        stop = asyncio.Event()
        w = asyncio.create_task(self.watch(stop))
        await asyncio.sleep(0.02)
        try:
            return await coro
        finally:
            stop.set()
            await w
        return None  # pragma: no cover

    def assert_off_loop(self, probe, names=()):
        assert probe.threads, f"{probe} 假慢函数没被调到：用例失效"
        if names:
            got = {n for n, _ in probe.threads}
            assert set(names) <= got, (names, got)
        on_loop = [n for n, tid in probe.threads if tid == self.loop_tid]
        assert not on_loop, f"{on_loop} 还在事件循环线程里跑"
        assert probe.lag < LAG_MAX_S, f"事件循环被占住 {probe.lag * 1000:.0f} ms"


async def test_r10_turn_begin_step_holds_and_tools_run_off_loop(app, fake_llm, monkeypatch):
    probe = Probe()
    real_build = app.agent.prompt.build_prompt
    real_hold = app.persona.stream_hold
    real_tools = app.agent.executor.tools_for
    monkeypatch.setattr(app.agent.prompt, "build_prompt", probe.watch_fn("build_prompt", real_build, 0.09))
    monkeypatch.setattr(app.persona, "stream_hold", probe.watch_fn("stream_hold", real_hold, 0.09))
    monkeypatch.setattr(app.agent.executor, "tools_for", probe.watch_fn("tools_for", real_tools, 0.09))
    fake_llm.push("好的。")
    res = await probe.run(app.agent.run_turn("你好", session_id="main"))
    assert res["status"] == "done", res
    probe.assert_off_loop(probe, ("build_prompt", "stream_hold", "tools_for"))
    assert len(probe.threads) >= 4  # build_prompt + tools_for×2（开轮 / 每步）+ stream_hold


async def test_r10_memory_consolidate_backlog_window_off_loop(app, fake_llm, monkeypatch):
    probe = Probe()
    app.session_store.add_message("main", "user", "今天去公园跑了五公里，傍晚的天气很好。")
    fake_llm.responder = lambda messages, role, tools: finish(claims=[])
    real_backlog = app.memory._backlog
    real_window = app.memory.window
    monkeypatch.setattr(app.memory, "_backlog", probe.watch_fn("_backlog", real_backlog, 0.08))
    monkeypatch.setattr(app.memory, "window", probe.watch_fn("window", real_window, 0.08))
    res = await probe.run(app.memory.consolidate(trigger="manual"))
    assert res.get("outcome") == "no_new_signal" or "rounds" in res, res
    probe.assert_off_loop(probe, ("_backlog", "window"))
    assert sum(1 for n, _ in probe.threads if n == "_backlog") >= 2


async def test_r10_memory_nearest_db_and_similarity_off_loop(app, monkeypatch):
    probe = Probe()
    add_claim(app, "clm_cat", "他养了一只叫团子的橘猫", kind="fact", status="kept", origin="user_said", explicit=1)
    real_scan = app.memory._nearest_scan
    real_sim = memory_mod.text_similarity
    monkeypatch.setattr(app.memory, "_nearest_scan", probe.watch_fn("_nearest_scan", real_scan, 0.09))
    monkeypatch.setattr(memory_mod, "text_similarity", probe.watch_fn("text_similarity", real_sim, 0.05))
    same, sim = await probe.run(app.memory.nearest("他养了一只叫团子的橘猫"))
    assert same and same["claim_id"] == "clm_cat" and sim >= 0.88
    probe.assert_off_loop(probe, ("_nearest_scan", "text_similarity"))


async def test_r10_memory_review_pick_off_loop(app, fake_llm, monkeypatch):
    probe = Probe()
    add_claim(app, "clm_review", "他最近在准备搬到杭州", kind="state", origin="file:fs", topic="搬家")
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET source_ref=?, observed_at=? WHERE claim_id=?", ("obs:r1", now(), "clm_review"))
    fake_llm.responder = lambda messages, role, tools: finish(outcome="no_change")
    real_pick = app.memory_review.pick
    monkeypatch.setattr(app.memory_review, "pick", probe.watch_fn("pick", real_pick, 0.09))
    out = await probe.run(app.memory_review.run(trigger="manual"))
    assert out.get("outcome") in ("idle", "portrait", "deferred", "reviewed"), out
    probe.assert_off_loop(probe, ("pick",))


async def test_r10_portrait_pending_and_about_you_memory_lines_off_loop(app, fake_llm, monkeypatch):
    probe = Probe()
    add_claim(app, "clm_pending", "用户下个月去成都出差", kind="state", origin="image:android.screenshots", conf=0.3, hyp=1)
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET source_ref=? WHERE claim_id=?", ("obs:shot1", "clm_pending"))
    fake_llm.responder = lambda messages, role, tools: finish(outcome="no_change")
    real_pending = app.memory_review.pending
    real_lines = app.about_you.memory_lines
    monkeypatch.setattr(app.memory_review, "pending", probe.watch_fn("pending", real_pending, 0.09))
    monkeypatch.setattr(app.about_you, "memory_lines", probe.watch_fn("memory_lines", real_lines, 0.09))
    await probe.run(app.about_you.run(trigger="manual", force=True))
    await probe.run(app.portrait.run(trigger="manual"))
    probe.assert_off_loop(probe, ("pending", "memory_lines"))
    assert sum(1 for n, _ in probe.threads if n == "memory_lines") >= 2


async def test_r10_portrait_loop_counts_off_loop(app, monkeypatch):
    probe = Probe()

    class Rnd:
        state: dict = {}

        async def pause_point(self):
            return False

        def wake(self, *a, **k):
            pass

        def save(self, **k):
            pass

    # 没有摘要器 / 摄入关闭时 return "" 前不调 counts；这里给出可用替身让它走完一圈
    monkeypatch.setattr(portrait_loop, "counts", probe.watch_fn("counts", lambda app_: {}, 0.09))
    rnd = Rnd()
    rnd.state = {"cursor": {"sources": {}}}
    await probe.run(portrait_loop.images_segment(app, rnd))
    probe.assert_off_loop(probe, ("counts",))


async def test_r10_last_step_release_refill_off_loop(app, monkeypatch):
    probe = Probe()
    real_release = last_step.release
    monkeypatch.setattr(last_step, "release", probe.watch_fn("release", real_release, 0.09))
    at = now()
    loops = app.loops
    loops._polled = loops._presets_at = loops._swept = loops._retire_checked = at
    await probe.run(loops.tick(at))
    probe.assert_off_loop(probe, ("release",))
