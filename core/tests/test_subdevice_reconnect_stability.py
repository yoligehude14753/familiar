# 子设备断线时的心跳、单帧写入、迟到登记、任务租约和能力状态。
# 在 core 下运行 .venv/bin/pytest -q tests/test_subdevice_reconnect_stability.py
# 使用现有临时库和回环网关夹具，不连接已运行的 Core。
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from aiohttp import WSMsgType

from pam.base.rpc_base import RpcError
from pam.entry import gateway_conn, nodes_rpc
from pam.entry.agent_workers import AgentWorkers
from pam.entry.gateway_conn import Conn, ws_data
from pam.mesh.ws_liveness import Liveness
from pam.runtime import capabilities
from test_gateway import client, connect, login  # noqa: F401
from test_rpc_limits import FakeWS, set_limits
from test_ws_liveness import until


@pytest.mark.parametrize("kind", [WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR,
                                  WSMsgType.TEXT, WSMsgType.BINARY, WSMsgType.PING, WSMsgType.PONG])
async def test_gateway_conn_only_active_frames_wake(kind):
    now = 100.0
    woke = []
    live = Liveness(AsyncMock(), Mock(), 20, sleep_max=1800, clock=lambda: now)
    live.bind("macos", Mock(), woke.append)
    live.asleep_since = 140.0
    live.missed = 3
    now = 201.0
    msg = SimpleNamespace(type=kind, data=b"probe")
    end = SimpleNamespace(type=WSMsgType.CLOSED)
    ws = SimpleNamespace(receive=AsyncMock(side_effect=[msg, end]), pong=AsyncMock())
    received = await ws_data(ws, live)
    assert received is (end if kind in (WSMsgType.PING, WSMsgType.PONG) else msg)
    if kind == WSMsgType.PING:
        ws.pong.assert_awaited_once_with(b"probe")
    else:
        ws.pong.assert_not_awaited()
    if kind in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR):
        assert live.asleep and not woke and live.last_rx == 100 and live.missed == 3
    else:
        assert not live.asleep and woke == [61] and live.last_rx == now and live.missed == 0


async def test_gateway_conn_send_timeout_separates_queue_and_write(monkeypatch, caplog):
    set_limits(monkeypatch, send_timeout_s=0.02)
    ws, abort = FakeWS(block=True), Mock()
    conn = Conn(None, ws, {"node_id": "slow"})
    conn.via = "lan+noise"
    now = 1.0
    conn.live = Liveness(AsyncMock(), abort, 20, clock=lambda: now)
    # 仅控制诊断时钟。asyncio.timeout 仍由真实事件循环触发。
    monkeypatch.setattr(gateway_conn, "time", SimpleNamespace(monotonic=lambda: now))
    frame = {"type": "event", "event": "feed.updated", "payload": {"text": "机密正文"}}
    await conn.send(frame)
    conn.offer("next")
    now = 1.25
    await asyncio.sleep(0)  # 单写者取走第一个帧
    now = 1.50
    conn.live.rx()
    now = 2.0
    await conn._writer
    await asyncio.sleep(0)  # limits.note 的日志任务
    abort.assert_called_once_with()
    assert conn._dead and not conn._q and str(conn.live.reason) == "write failed: send timeout"
    lines = [r.getMessage() for r in caplog.records if "没写出去" in r.getMessage()]
    assert len(lines) == 1 and "机密正文" not in lines[0]
    fields = dict(part.split("=", 1) for part in lines[0].split() if "=" in part)
    assert fields["node"] == "slow" and fields["via"] == "lan+noise"
    assert fields["frame_kind"] == "event" and fields["event"] == "feed.updated"
    assert int(fields["payload_bytes"]) == len(json.dumps(frame, ensure_ascii=False).encode())
    assert float(fields["queue_wait_ms"]) == 250 and float(fields["write_elapsed_ms"]) == 750
    assert int(fields["queue_depth"]) == 1 and float(fields["last_rx_age_ms"]) == 500


async def test_nodes_rpc_delayed_register_after_ws_cleanup_cannot_take_over(client, app):  # noqa: F811
    gw = client.gw
    token = (await login(client, app))["access_token"]
    old, hello = await connect(client, token)
    assert hello["type"] == "hello_ok"
    original, = gw.conns
    entered, release, done = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def delay(inner, params, conn):
        if conn is not original:
            return await inner(params, conn)
        entered.set()
        await release.wait()
        result = await inner(params, conn)
        done.set()
        return result

    gw.rpc.wrap("node.register", delay, owner="test", order=1)
    params = {"commands": [{"name": "echo"}]}
    await old.send({"type": "req", "id": "late", "method": "node.register", "params": {**params, "state": "locked"}})
    await asyncio.wait_for(entered.wait(), 5)
    await old.ws.close()
    await until(lambda: original not in gw.conns and original._writer is None, "旧会话清理完成")
    assert not app.nodes.online("mac1")
    new, hello = await connect(client, token)
    assert hello["type"] == "hello_ok"
    assert (await new.req("node.register", params))["ok"]
    current, = gw.conns
    release.set()
    await asyncio.wait_for(done.wait(), 5)
    assert not original.node_ids and app.nodes._conns["mac1"] == [current.send]
    assert app.nodes.state("mac1") == "active"
    inv = await app.nodes.start("mac1", "echo", {})
    try:
        frame = await new.until(lambda f: f.get("type") == "invoke")
        assert frame["id"] == inv.iid
        assert (await new.req("client.invoke.result", {"invoke_id": frame["id"], "ok": True, "result": "ok"}))["ok"]
        assert inv.fut.result() == {"ok": True, "result": "ok"}
    finally:
        app.nodes.finish(inv)
        await new.ws.close()
        await until(lambda: current not in gw.conns and current._writer is None, "新会话清理完成")


@pytest.mark.parametrize("state", ["closed", "closing", "dead", "asleep", "removed", "pending", "killed", "foreign", "active"])
async def test_nodes_rpc_capabilities_register_requires_own_live_session(app, state):
    gw = SimpleNamespace(conns=set())
    conn = Conn(gw, FakeWS(), {"node_id": "phone", "platform": "android"})
    gw.conns.add(conn)
    register = next(r.fn for r in nodes_rpc.routes(app, None, gw) if r.name == "client.register_capabilities")
    late = register({"capabilities": {"device_commands": {"echo": {}}}}, conn)
    conn.hello_pending = state == "pending"
    conn.ws.closed = state == "closed"
    conn._closing = state == "closing"
    conn._dead = state == "dead"
    conn.asleep = state == "asleep"
    if state == "removed":
        gw.conns.remove(conn)
    if state == "foreign":
        conn.gw = SimpleNamespace(conns={conn})
    if state == "killed":
        conn.live = Liveness(AsyncMock(), Mock(), 20)
        conn.live.kill(TimeoutError("No PONG"))
    await late
    assert "echo" in app.nodes._registered()["phone"]["commands"]
    assert app.nodes.online("phone") == (state == "active")
    assert conn.node_ids == ({"phone"} if state == "active" else set())


@pytest.mark.parametrize("policy,options,expected,error", [
    ("unknown", {}, "unknown", "lease_expired"),
    ("retry_safe", {}, "queued", None),
    ("retry_safe", {"max_attempts": 1}, "failed", "lease_expired"),
    ("retry_safe", {"ttl_s": 60}, "expired", "expired"),
])
def test_agent_workers_get_after_last_worker_disappears(app, policy, options, expected, error):
    now = 1000.0
    workers = AgentWorkers(app, clock=lambda: now)
    workers.register_node("only", ["echo"])
    workers.enqueue("job", "parent", "work", {}, "echo", resume_policy=policy, **options)
    first = workers.claim("only")
    now += 59
    assert workers.get("job") == first
    now += 2
    assert workers.worker_snapshot()[0]["active"] == 0
    row = workers.get("job")
    assert (row["status"], row["error"], row["attempt"], row["fence"]) == (expected, error, 1, 2)
    assert row["lease_expires_at"] is None and row["result"] is None
    assert row["finished_at"] == (None if expected == "queued" else now)
    now += 59
    assert workers.get("job") == row
    with pytest.raises(RpcError) as exc:
        workers.complete("only", "job", first["attempt"], first["fence"], {"late": True})
    assert exc.value.code == "conflict" and workers.get("job") == row
    workers.register_node("only", ["echo"])
    claimed = workers.claim("only")
    if expected == "queued":
        assert (claimed["attempt"], claimed["fence"]) == (2, 3)
    else:
        assert claimed is None


def test_agent_workers_list_settles_before_filter_and_ignores_node_renewal(app):
    now = 1000.0
    workers = AgentWorkers(app, clock=lambda: now)
    workers.register_node("only", ["echo"], max_concurrency=2)
    for task_id, policy in (("unsafe", "unknown"), ("safe", "retry_safe")):
        workers.enqueue(task_id, "parent", "work", {}, "echo", resume_policy=policy, ttl_s=120)
        assert workers.claim("only", task_id)["status"] == "running"
    now += 59
    workers.renew_node("only")
    now += 1
    rows = workers.list_tasks(status="unknown", parent_session_id="parent")
    assert [(r["task_id"], r["fence"]) for r in rows] == [("unsafe", 2)]
    assert not workers.list_tasks(status="running")
    assert workers.list_tasks(status="queued")[0]["task_id"] == "safe"
    now += 60
    assert workers.list_tasks(status="expired")[0]["task_id"] == "safe"
    assert workers.get("unsafe") == rows[0]


def test_capabilities_sleeping_connection_has_no_slots_and_detach_is_offline(app):
    send = AsyncMock()
    app.nodes.register("mac", "Mac", "macos", [])
    app.agent_workers = AgentWorkers(app)
    app.agent_workers.register_node("mac", ["echo"])

    def state():
        row = next(r for r in capabilities._gather_devices(app) if r["id"] == "mac")
        return row["state"], row["available"]

    app.nodes.attach("mac", send)
    assert state() == ("online", 1)
    app.nodes.silence("mac", send)
    assert app.nodes.silent("mac") and not app.nodes.online("mac")
    assert state() == ("sleeping", 0)
    app.nodes.detach("mac", send)
    assert state() == ("offline", 0)
    app.nodes.attach("mac", send)
    app.nodes.set_state("mac", "sleeping")
    app.nodes.silence("mac", send)
    assert not app.nodes.silent("mac") and state() == ("sleeping", 0)
    app.nodes.attach("mac", send)
    assert state() == ("online", 1)
