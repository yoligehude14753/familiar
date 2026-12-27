# 关停根治：线上 Core 每次关停都用满 15 s 被强杀（exit 1，11-11 起至少 50 次）。原因：在途回合没人主动取消（ws / 投递路径起的回合不在 bg 登记里，要等进程退出才被取消）、
# WS 连接关停时不关（runner.cleanup 默认等 60 s，被 15 s 强退线截断）、没有分步耗时日志、各步时限加起来超过总上限。
# 这里用真的 serve()（真端口、真 WS 客户端、真 runner）验：有在途长回合 + 有 WS 连着时，关停在预算内干净完成、各步耗时日志出现、手机任务不被误取消。
# 跑：cd core && uv run pytest -q tests/test_graceful_shutdown.py
from __future__ import annotations

import asyncio
import logging
import socket
import time

import aiohttp
import pytest
from test_shutdown_restart import Phone, block_llm, chat_waiting_on_phone, phone_on, run_of, turn_dones  # noqa: F401  夹具

from conftest import bg_tasks
from pam.base import lifecycle
from pam.base.lifecycle import Ctx, Lifecycle, Service
from pam.entry.gateway import serve
from pam.phone import phone_tasks, phone_use
from pam.runtime import shutdown
from pam.store.events import DELTA_TURN_DONE
from pam.base.tool_api import ToolContext


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


async def _login_and_connect(session: aiohttp.ClientSession, app, port: int):
    base = f"http://127.0.0.1:{port}"
    # 本机客户端要带 core.json 里的本机口令（X-Pam-Local）才是「本机」；回环地址本身不再免登录。
    r = await session.post(f"{base}/v1/auth/login", json={"node_id": "mac1", "platform": "macos", "display_name": "我的 Mac"},
                           headers={"X-Pam-Local": app.local_token})
    assert r.status == 200
    tok = (await r.json())["access_token"]
    ws = await session.ws_connect(f"{base}/v1/ws")
    await ws.send_json({"type": "hello", "stream_modes": ["v2"], "access_token": tok, "node_id": "mac1", "platform": "macos", "last_seq": 0})
    while True:
        m = await asyncio.wait_for(ws.receive(), 5)
        if m.type == aiohttp.WSMsgType.TEXT and '"hello_ok"' in m.data:
            return ws


async def _drain_ws(ws) -> list:
    """读到连接关闭为止，返回收到的文本帧类型和关闭码。"""
    got, kinds = [], []
    while True:
        m = await asyncio.wait_for(ws.receive(), 8)
        kinds.append(m.type)
        if m.type == aiohttp.WSMsgType.TEXT:
            got.append(m.data)
        elif m.type == aiohttp.WSMsgType.CLOSE:
            return got, m.data  # 服务端发来的关闭帧：data 是关闭码
        else:
            return got, f"没收到关闭帧：{kinds}"


async def test_shutdown_with_inflight_turn_and_ws_client_exits_cleanly_in_budget(app, fake_llm, tmp_path, caplog):
    """有一个在途长回合（卡在模型调用，不在 bg 登记里：同 comm / ws 投递路径）+ 一个 WS 客户端连着：收到停止后预算内干净完成。"""
    caplog.set_level(logging.INFO)
    sid = app.session_store.new_session("side", title="长回合")
    entered = await block_llm(fake_llm)  # 模型调用挂着不回
    stop = asyncio.Event()
    port = _free_port()
    server = asyncio.ensure_future(serve(app, ["127.0.0.1"], port, tmp_path, stop))
    async with aiohttp.ClientSession() as http:
        for _ in range(200):  # 等端口开好
            try:
                _, w = await asyncio.open_connection("127.0.0.1", port)
                w.close()
                break
            except OSError:
                await asyncio.sleep(0.05)
        ws = await _login_and_connect(http, app, port)
        dones: list = []
        app.bus.observe(lambda ev: ev["event"] == DELTA_TURN_DONE and dones.append(ev["payload"]))  # 停库之后不能再查 events 表，边走边收
        turn = asyncio.ensure_future(app.agent.run_turn("帮我查一下明天的天气", session_id=sid))  # 不经 bg 登记
        await asyncio.wait_for(entered.wait(), 5)
        assert app.agent.busy(sid)

        t0 = time.monotonic()
        shutdown.begin()  # 同 cli.on_stop：信号处理里先立标记再 set stop
        stop.set()
        await asyncio.wait_for(server, shutdown.LIMIT_S)
        took = time.monotonic() - t0
        frames, code = await _drain_ws(ws)

    assert took < 5, f"关停用了 {took:.1f} s"  # 修复前有端连着：runner.cleanup 等满上限
    assert turn.done() and not app.agent.busy(sid)  # 在途回合被主动取消并收尾
    await asyncio.gather(turn, return_exceptions=True)
    assert dones == []  # 按「被重启打断」收：不发 turn_done{cancelled}、不记停止
    assert any('"bye"' in f for f in frames) and code == 1001  # 先告知再正常关连接
    steps = [r.getMessage() for r in caplog.records if r.getMessage().startswith("关停步骤 ")]
    for name in ("shutdown.quiesce", "gateway.farewell", "gateway.runner", "db.close"):
        assert any(s.startswith(f"关停步骤 {name} ") and s.split()[2].isdigit() for s in steps), (name, steps)  # 只记步骤名和毫秒
    assert any(r.getMessage().startswith("lifecycle 停止完成：共 ") for r in caplog.records)
    assert not [r for r in caplog.records if "停止超时" in r.getMessage()]


async def test_quiesce_stops_new_turns_and_cancels_inflight_with_reason(app, fake_llm):
    sid = app.session_store.new_session("side", title="长回合")
    entered = await block_llm(fake_llm)
    t = asyncio.ensure_future(app.agent.run_turn("写个很长的总结", session_id=sid))
    await asyncio.wait_for(entered.wait(), 5)
    inner = app.agent.turns.task(sid)
    assert inner is not None and not inner.done()
    shutdown.begin()
    t0 = time.monotonic()
    await shutdown.quiesce(app, None)
    assert time.monotonic() - t0 < 2
    assert inner.cancelled()
    await asyncio.wait_for(t, 2)
    assert app.drain.active() and app.drain.reason == "shutdown"  # (a) 不再接新活
    assert app.agent.queue.draining()
    app.agent.queue.queue_input(sid, "关停时来的新话", {})
    assert app.agent.queue.open(sid) is None  # 入库排队，不开新回合，重启后接着做


async def test_quiesce_cancel_carries_reason(app):
    seen = []

    async def turn():
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError as e:
            seen.append(e.args)
            raise

    from conftest import hold_turn

    t = asyncio.ensure_future(turn())
    await asyncio.sleep(0)
    holder = hold_turn(app.agent, "sidx", t)
    shutdown.begin()
    await shutdown.quiesce(app, None)
    assert seen == [(shutdown.CANCEL_WHY,)]
    app.agent.turns.finish(holder, "interrupted")


async def test_quiesce_does_not_kill_phone_task(app, phone_on):
    """关停取消在途回合时，手机上那件照做、账上留着在跑，重启后接回：不因取消而误发 phone.task.cancel、不记停止。"""
    from conftest import hold_turn

    turn, rid = await chat_waiting_on_phone(app, phone_on)
    run = run_of(rid)
    holder = hold_turn(app.agent, "main", turn)  # 这一轮是在途回合
    shutdown.begin()
    await shutdown.quiesce(app, None)
    assert turn.done()
    await asyncio.gather(turn, return_exceptions=True)
    if run.job is not None:
        run.job.cancel()  # 进程退出时手机那件的等待也被取消
        await asyncio.gather(run.job, return_exceptions=True)
    await asyncio.gather(*bg_tasks("phone_use."), return_exceptions=True)
    assert phone_on.sent("phone.task.cancel") == [] and run.stopped_by is None
    assert phone_tasks.lookup(app, rid)["status"] == "running"
    app.agent.turns.finish(holder, "interrupted")


# ---------- lifecycle：分步耗时 + 总预算 ----------
async def test_lifecycle_logs_each_step_in_ms_and_caps_by_budget(caplog):
    caplog.set_level(logging.INFO)

    async def slow(app, ctx):
        await asyncio.sleep(30)

    async def quick(app, ctx):
        await asyncio.sleep(0.01)

    svcs = [Service("a.slow", "T", "background", stop=slow, stop_timeout_s=30),
            Service("b.quick", "T", "recover", stop=quick, stop_timeout_s=5)]
    lc = Lifecycle(svcs)
    lc.state = {s.name: {"state": "done"} for s in svcs}
    t0 = time.monotonic()
    await lc.stop(None, budget_s=0.5)
    assert time.monotonic() - t0 < 3  # 慢的按剩余预算收紧（至少 MIN_STEP_S），不是等它自己的 30 s
    names = [n for n, _, _ in lc.stop_log]
    assert names == ["a.slow", "b.quick"]  # 先停后起的；后面的步骤不因前面超时而轮不到
    assert dict((n, o) for n, _, o in lc.stop_log) == {"a.slow": "timeout", "b.quick": "ok"}
    msgs = [r.getMessage() for r in caplog.records]
    assert any(m.startswith("关停步骤 a.slow ") and "ms（timeout）" in m for m in msgs)
    assert any(m.startswith("关停步骤 b.quick ") and m.endswith(" ms") for m in msgs)


def test_stop_budget_is_below_the_hard_limit_with_room_for_db_close():
    assert shutdown.BUDGET_S + 3.0 < shutdown.LIMIT_S  # 预算用完后库的 checkpoint / close（≤3 s 写锁等待）仍在强退线内


def test_quiesce_runs_first_on_stop_and_before_gateway_farewell():
    order = [s.name for s in lifecycle.plan(lifecycle.collect())]
    assert order.index("gateway.farewell") < order.index("shutdown.quiesce")  # 启动序在后 = 停止序在前
    assert order.index("procs.stop") < order.index("shutdown.quiesce")


async def test_ws_and_noise_reject_reconnect_during_shutdown(app, tmp_path):
    """关停开始后（gateway.farewell 发出 bye 期间）：端立刻重连 /v1/ws 或 /v1/noise 必须被 503 拒掉，
    不能钻进 farewell 与 runner.cleanup 之间的窗口拖满 6s 超时并撞上 db.close。"""
    stop = asyncio.Event()
    port = _free_port()
    server = asyncio.ensure_future(serve(app, ["127.0.0.1"], port, tmp_path, stop))
    try:
        base = f"http://127.0.0.1:{port}"
        async with aiohttp.ClientSession() as http:
            for _ in range(50):
                try:
                    async with http.get(f"{base}/v1/health") as r:
                        if r.status == 200:
                            break
                except OSError:
                    await asyncio.sleep(0.05)
            shutdown.begin()
            for path in ("/v1/ws", "/v1/noise"):
                async with http.get(f"{base}{path}") as r:
                    assert r.status == 503
                    body = await r.json()
                    assert (body.get("code") or (body.get("error") or {}).get("code")) == "restarting"
    finally:
        stop.set()
        await asyncio.wait_for(server, 10)


async def test_stop_all_stops_inflight_feed_stream_harvest_before_db_close(app, monkeypatch):
    """FeedStream.start_harvest 必须进 job_manager.spawn：stop_all 统一停掉它并收尾 workflow_runs，
    不能在 db.close 之后才被事件循环取消进而触发 registry._save_async 写已关闭库。"""
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow_fetch():
        entered.set()
        await release.wait()
        return [], {}

    monkeypatch.setattr(app.feed_stream, "fetch", slow_fetch)
    task = app.feed_stream.start_harvest(force=True)
    assert task is not None
    await asyncio.wait_for(entered.wait(), 5)
    assert app.db.one("SELECT COUNT(*) AS n FROM workflow_runs WHERE workflow='feed_stream' AND status='running'")["n"] == 1

    left = await app.job_manager.stop_all(2.0)

    assert left == []
    assert task.done()
    assert not app.db.all("SELECT run_id FROM workflow_runs WHERE workflow='feed_stream' AND status='running'")
    assert not app.job_manager.bg.failures


async def test_shutdown_interrupted_scheduled_agent_and_feed_tasks_no_error_traceback(app, monkeypatch, caplog):
    """关停打断定时 agent 回合（turn.status=interrupted）或 feed.generate（FeedUnavailable cancelled=True）时，
    应按关停中断（cancelled/interrupted）收尾、不打 ERROR 堆栈、且 agent 任务排 interrupted 续跑而非 failed 重试。"""
    from pam.feeds.feed import FeedUnavailable

    caplog.set_level(logging.ERROR, logger="pam.tasks")
    job = app.tasks.create(title="关停测试任务", prompt="检查状态", schedule_key="interval@1h")
    with app.db.write() as c:
        c.execute("UPDATE tasks SET next_run_at=? WHERE job_id=?", (1.0, job["job_id"]))
    rid = app.tasks.claim_run(job["job_id"], "scheduled", due_at=1.0)
    assert rid is not None

    async def fake_turn(*a, **kw):
        shutdown.begin()
        return {"status": "interrupted", "text": "", "error": ""}

    monkeypatch.setattr(app.tasks, "_turn", fake_turn)
    row = await app.tasks.run(rid)
    assert row["status"] == "cancelled"
    assert row["reason_code"] == "interrupted"
    cont = app.db.one("SELECT trigger, status FROM task_runs WHERE root_run_id=? AND run_id!=?", (rid, rid))
    assert cont is not None and cont["trigger"] == "interrupted" and cont["status"] == "queued"

    app.tasks.ensure_builtin()
    with app.db.write() as c:
        c.execute("UPDATE tasks SET next_run_at=? WHERE job_id=?", (1.0, "heartbeat-feed-refresh"))
    fid = app.tasks.claim_run("heartbeat-feed-refresh", "scheduled", due_at=1.0)
    assert fid is not None

    async def fake_refresh(*a, **kw):
        raise FeedUnavailable("这一期没写完，稍后再试", cancelled=True)

    monkeypatch.setattr(app.feed, "refresh", fake_refresh)
    frow = await app.tasks.run(fid)
    assert frow["status"] == "cancelled"
    assert frow["reason_code"] == "interrupted"
    assert [rec for rec in caplog.records if rec.levelno >= logging.ERROR] == []


async def test_farewell_marks_shutdown_before_say_bye(app):
    """gateway.farewell 必须先立 shutdown.begin() 再发 say_bye()，防止客户端收到 bye 立刻重连钻进关停窗口。"""
    from types import SimpleNamespace
    from pam.entry.gateway_edge import farewell

    seen = []

    class FakeGw:
        async def say_bye(self):
            seen.append(("say_bye", shutdown.stopping()))

        async def close_all(self):
            seen.append(("close_all", shutdown.stopping()))

    shutdown.reset()
    await farewell(app, SimpleNamespace(gw=FakeGw()))
    assert seen == [("say_bye", True), ("close_all", True)]
