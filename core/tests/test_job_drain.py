# 重启前排空扩到四类（M47：jobs/drain.py + drain.py）：任务不再准入（原有 active() 判断）、重活按策略表 drain 字段、对外动作等结果、后台循环停在拍间。
# 四类都停住 restarting.drained 才为真；到点还没停的写在 left 里、drained 照样为真。全部假模型。
# 跑：uv run pytest tests/test_job_drain.py（只在 daheng 跑，见 ops/release/tools/remote_test.sh）
from __future__ import annotations

import asyncio
import time

import pytest

from pam.runtime import shutdown
from pam.jobs import policy


def block(seconds: float) -> str:
    time.sleep(seconds)
    return "done"


@pytest.fixture(autouse=True)
def _reset(app):
    shutdown.reset()
    policy.reset()
    yield
    app.drain.cancel("test end")
    shutdown.reset()
    policy.reset()


async def until(pred, timeout=5.0):
    end = asyncio.get_running_loop().time() + timeout
    while not pred():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("等不到")
        await asyncio.sleep(0.02)


async def test_wait_kind_heavy_is_waited_for_not_cancelled(app):
    policy.override("t_wait", where="thread", drain="wait", timeout_s=30)
    t = asyncio.ensure_future(app.job_manager.heavy("t_wait", "a", block, 0.8))
    await until(lambda: app.job_manager.heavy_runner.running())
    st = app.job_manager.drain(10)
    assert st["drained"] is False and "heavy:t_wait:a" in st["left"]
    await asyncio.sleep(0.4)
    assert not app.drain.drained and not t.done()  # 重活还没做完：不报可以重启
    await until(lambda: app.drain.drained)
    assert await t == "done" and "left" not in app.drain.state()  # 做完才停，没有被取消


async def test_cancel_kind_heavy_is_cancelled_at_once_and_drained_follows(app):
    policy.override("t_cancel", where="thread", drain="cancel", timeout_s=30)
    t = asyncio.ensure_future(app.job_manager.heavy("t_cancel", "a", block, 5.0))
    await until(lambda: app.job_manager.heavy_runner.running())
    app.job_manager.drain(10)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(t, 3)
    await until(lambda: app.drain.drained)
    assert app.drain.state()["drained"] is True


async def test_ignore_kind_heavy_is_not_waited_for(app):
    policy.override("t_ign", where="thread", drain="ignore", timeout_s=30)
    t = asyncio.ensure_future(app.job_manager.heavy("t_ign", "a", block, 1.5))
    await until(lambda: app.job_manager.heavy_runner.running())
    app.job_manager.drain(10)
    await until(lambda: app.drain.drained, 2.0)
    assert not t.done() and "left" not in app.drain.state()
    await t


async def test_deadline_marks_drained_and_names_what_is_left(app):
    policy.override("t_wait", where="thread", drain="wait", timeout_s=30)
    t = asyncio.ensure_future(app.job_manager.heavy("t_wait", "slow", block, 2.5))
    await until(lambda: app.job_manager.heavy_runner.running())
    app.job_manager.drain(0.6)
    await until(lambda: app.drain.drained, 3.0)
    st = app.drain.state()
    assert st["drained"] is True and st["left"] == ["heavy:t_wait:slow"] and app.drain.left_at_end == ["heavy:t_wait:slow"]
    await t


async def test_outward_action_is_waited_for_until_it_returns(app):
    d = app.job_manager.drainer
    with d.outward("发给 bob"):
        st = app.job_manager.drain(10)
        assert st["left"] == ["procs:发给 bob"]
        await asyncio.sleep(0.8)
        assert not app.drain.drained
    await until(lambda: app.drain.drained)


async def test_running_background_command_marked_outward_is_waited_unmarked_is_not(app):
    app.procs.items["p1"] = {"status": "running", "outward": True, "session_id": "main"}
    app.procs.items["p2"] = {"status": "running", "session_id": "main"}
    st = app.job_manager.drain(10)
    assert st["left"] == ["procs:p1"]
    app.procs.items["p1"]["status"] = "finished"
    await until(lambda: app.drain.drained)
    app.procs.items.clear()


async def test_background_loops_stop_between_beats_and_resume_on_cancel(app):
    jm = app.job_manager
    stop = asyncio.Event()
    beats: list[float] = []

    async def beat():
        beats.append(time.monotonic())
        await asyncio.sleep(0.5)

    jm.loop("t_loop", beat, every_s=0.05, stop=stop)
    await until(lambda: jm.bg.in_beat() == ["t_loop"])
    st = jm.drain(10)
    assert st["drained"] is False and "loops:t_loop" in st["left"]  # 这一拍还没做完
    await until(lambda: app.drain.drained)
    n = len(beats)
    await asyncio.sleep(0.6)
    assert len(beats) == n and jm.bg.in_beat() == []  # 做完这一拍就停在拍间，不开下一拍
    app.drain.cancel("test")
    await until(lambda: len(beats) > n)
    stop.set()
    assert await jm.stop_all(2.0) == []


async def test_stop_all_still_stops_a_paused_loop(app):
    jm = app.job_manager
    stop = asyncio.Event()
    jm.loop("t_loop", lambda: None, every_s=0.05, stop=stop, mode="wait", grace_s=2.0)
    jm.drain(10)
    await until(lambda: app.drain.drained)
    stop.set()
    assert await jm.stop_all(2.0) == []


async def test_all_four_must_stop_before_drained_is_true(app):
    """回合那一类已停住，别的类还没停：drained 仍为假（握手 / 健康检查报的就是这个字段）。"""
    policy.override("t_wait", where="thread", drain="wait", timeout_s=30)
    t = asyncio.ensure_future(app.job_manager.heavy("t_wait", "a", block, 0.8))
    await until(lambda: app.job_manager.heavy_runner.running())
    app.job_manager.drain(10)
    assert app.drain.idle() is True and app.drain.all_idle() is False  # 回合类空闲，重活类没停
    await asyncio.sleep(0.5)
    assert app.drain.state()["drained"] is False
    await until(lambda: app.drain.state()["drained"])
    await t


async def test_state_fields_are_kept_and_job_manager_drain_is_the_same_start(app):
    st = app.job_manager.drain(5, "upgrade")
    assert {"drained", "reason", "deadline_ms"} <= set(st) and st["reason"] == "upgrade"
    assert app.drain.active() and app.job_manager.drain(5)["reason"] == "upgrade"  # 重复调用只回当前状态
