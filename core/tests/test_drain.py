# 计划内重启前的排空（T-294；DEC-141、specs C7 §2.8.1）：准备重启时新消息进排队、不开新回合，在途的工具做完这一步再停，
# 都停住（或到时限）后 health 报 drained，然后照常关停（被打断的按重启接着做）；撤销时停住的接着跑、排着的照常回。全部假模型。
# 跑：cd core && uv run pytest -q tests/test_drain.py
from __future__ import annotations

import asyncio
import json

import pytest

from conftest import tool_call, mk
from pam.runtime import shutdown
from pam.store.events import CORE_RESTARTING, DELTA_TURN_DONE
from pam.base.tool_api import Tool


@pytest.fixture(autouse=True)
def _reset():
    shutdown.reset()
    yield
    shutdown.reset()


def phases(q) -> list[str]:
    out = []
    while not q.empty():
        ev = q.get_nowait()
        if ev["event"] == CORE_RESTARTING:
            out.append(ev["payload"]["phase"])
    return out


def turn_dones(app, sid):
    rows = app.db.all("SELECT payload FROM events WHERE type=? ORDER BY seq", (DELTA_TURN_DONE,))
    return [p for p in (json.loads(r["payload"]) for r in rows) if p.get("session_id") == sid]


async def until(pred, timeout=5.0):
    end = asyncio.get_running_loop().time() + timeout
    while not pred():
        if asyncio.get_running_loop().time() > end:
            raise AssertionError("等不到")
        await asyncio.sleep(0.02)


def slow_tool(app):
    gate, started, done = asyncio.Event(), asyncio.Event(), []

    async def run(*_):
        started.set()
        await gate.wait()
        done.append(True)
        return {"ok": True, "sent": "已发出"}

    app.tools.register(Tool("demo.send", "发出去", {"type": "object", "properties": {}}, run, timeout_s=60, approval="never"))
    return gate, started, done


async def test_drain_waits_for_tool_step_then_parks_and_restart_resumes(app, fake_llm):
    q = app.bus.subscribe()
    sid = app.session_store.new_session("side", title="发东西")
    gate, started, done = slow_tool(app)
    fake_llm.push(tool_call("demo.send"))
    t = asyncio.ensure_future(app.agent.run_turn("帮我发出去", session_id=sid))
    await asyncio.wait_for(started.wait(), 5)

    app.drain.start("upgrade", limit_s=10)
    assert app.drain.state() is not None and not app.drain.state()["drained"]
    await asyncio.sleep(0.8)
    assert not app.drain.drained  # 在途的对外动作还没拿到结果：等它
    n_calls = len(fake_llm.calls)
    gate.set()
    await until(lambda: app.drain.drained)
    assert done == [True] and sid in app.drain.parked
    assert len(fake_llm.calls) == n_calls  # 工具这一步做完就停住，不再调模型
    assert phases(q)[:2] == ["draining", "ready"]

    # 别的对话里排着的话不取（排空时 _run_queued 不开新回合）
    other = app.session_store.new_session("side", title="另一件事")
    mid = app.agent.queue.queue_input(other, "顺便问一句", {})
    assert app.agent.queue.open(other) is None
    assert not app.agent.busy(other)
    assert app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (mid,))["status"] == "queued"

    # 关停：停住的回合按「被重启打断」收尾，不发 turn_done、不记停止
    shutdown.begin()
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)
    assert turn_dones(app, sid) == []
    tail = app.session_store.history(sid, limit=10)
    assert tail[-1]["role"] == "tool"  # 停在拿到结果之后：重启后按「没有悬着的对外动作」自动接着做


@pytest.fixture
async def gw_client(app):
    from aiohttp.test_utils import TestClient, TestServer

    from pam.entry.gateway import Gateway

    gw = Gateway(app, None)
    c = TestClient(TestServer(gw.make_app()))
    await c.start_server()
    c.gw = gw
    yield c
    await c.close()


async def test_new_turn_from_rpc_is_queued_while_draining(app, gw_client, fake_llm):
    app.drain.start("upgrade", limit_s=5)
    r = await gw_client.gw.rpc.call("chat.stream", {"text": "升级时说的话"}, None)
    assert r["queued"] is True
    sid = r["session_id"]
    await asyncio.sleep(0.1)
    assert not app.agent.busy(sid)
    assert app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (r["message_id"],))["status"] == "queued"
    app.drain.cancel()
    await until(lambda: app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (r["message_id"],))["status"] == "succeeded")


async def test_cancel_releases_parked_turn(app, fake_llm):
    sid = app.session_store.new_session("side", title="接着做")
    gate, started, _ = slow_tool(app)
    fake_llm.push(tool_call("demo.send"), "发好了。")
    t = asyncio.ensure_future(app.agent.run_turn("发出去", session_id=sid))
    await asyncio.wait_for(started.wait(), 5)
    app.drain.start("upgrade", limit_s=10)
    gate.set()
    await until(lambda: app.drain.drained)
    q = app.bus.subscribe()
    app.drain.cancel()
    out = await asyncio.wait_for(t, 5)
    assert out["status"] == "done" and "发好了" in out["text"]
    assert phases(q) == ["cancelled"] and not app.drain.active()


async def test_model_call_in_flight_does_not_hold_up_drain(app, fake_llm):
    sid = app.session_store.new_session("side", title="想")
    entered = asyncio.Event()

    async def hook(_m):
        entered.set()
        await asyncio.sleep(3600)

    fake_llm.hook = hook
    t = asyncio.ensure_future(app.agent.run_turn("想一想", session_id=sid))
    await asyncio.wait_for(entered.wait(), 5)
    app.drain.start("upgrade", limit_s=10)
    await until(lambda: app.drain.drained, timeout=3)  # 等模型回话的可以直接停，不等满 2 分钟
    shutdown.begin()
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)


async def test_deadline_reports_drained_even_if_tool_still_running(app, fake_llm):
    sid = app.session_store.new_session("side", title="慢")
    gate, started, _ = slow_tool(app)
    fake_llm.push(tool_call("demo.send"))
    t = asyncio.ensure_future(app.agent.run_turn("发", session_id=sid))
    await asyncio.wait_for(started.wait(), 5)
    app.drain.start("upgrade", limit_s=0.5)
    await until(lambda: app.drain.drained, timeout=3)
    assert sid not in app.drain.parked  # 到时限：还在跑的照样关停（被打断，下次启动接着做）
    shutdown.begin()
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)


async def test_background_and_scheduler_do_not_start_while_draining(app):
    from pam.tasking.tasks import Scheduler

    app.drain.start("upgrade", limit_s=5)
    assert app.background.blocked() == "准备重启"
    assert app.proactive_work.blocked() == "准备重启"
    assert await mk(app, Scheduler).tick() == 0
    app.drain.cancel()
    assert app.background.blocked() is None


async def test_health_reports_draining(gw_client, app):
    r = await gw_client.get("/v1/health")
    assert (await r.json())["restarting"] is None
    app.drain.start("upgrade", limit_s=5)
    body = await (await gw_client.get("/v1/health")).json()
    assert body["draining"] is False  # 端上见 draining:true 会跳过这条入口
    assert body["restarting"]["drained"] in (True, False) and body["restarting"]["reason"] == "upgrade"
    app.drain.cancel()
