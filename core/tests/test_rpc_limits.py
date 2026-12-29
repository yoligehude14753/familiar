# M58：每个方法的超时 / 回包体积 / 并发上限，每条连接的在途上限与有界发送队列，入口层后台任务总量，隧道流空闲超时（limits.py、policies/gateway.toml）。
# 全部用假处理函数，不调模型。上限一律真拦（M60 删了 enforce 开关）。
# 跑：REMOTE_HOST=daheng REMOTE_PYTEST_FILES="tests/test_rpc_limits.py" bash ops/release/tools/remote_test.sh core
from __future__ import annotations

import asyncio
import dataclasses
import json
import struct
import time
from types import SimpleNamespace

import pytest
from test_gateway import client, connect, login  # noqa: F401  夹具

from pam.base import limits
from pam.mesh import tunnel as tn
from pam.entry.gateway_conn import Conn
from pam.runtime.loop_monitor import LoopMonitor
from pam.entry.rpc import Rpc
from pam.base.rpc_base import Route, RpcError

MB = 1 << 20


@pytest.fixture(autouse=True)
def _reset_stats():
    limits.STATS.reset()
    yield
    limits.STATS.reset()


def set_limits(monkeypatch, **kw) -> limits.Limits:
    cur = dataclasses.replace(limits.limits(), **kw)
    monkeypatch.setattr(limits, "limits", lambda: cur)
    return cur


def rows(n: int, size: int = 100_000) -> dict:
    return {"rows": ["x" * size for _ in range(n)]}


# ───────────── 策略文件 ─────────────
def test_policy_defaults_match_the_plan():
    lim = limits.limits()
    assert not hasattr(lim, "enforce")  # M60：过渡开关已删
    assert (lim.conn_max_inflight, lim.background_max, lim.send_queue_max, lim.send_timeout_s, lim.stream_idle_s) == (200, 512, 2000, 30.0, 300.0)
    assert limits.kind_limits("read") == (180.0, 16 * MB) and limits.kind_limits("write") == (600.0, 16 * MB) and limits.kind_limits("stream")[0] == 0


def test_route_limits_fall_back_to_kind_defaults():
    r = Route("x.list", lambda p, c: None, owner="T", kind="read")
    assert limits.route_limits(r) == (180.0, 16 * MB)
    assert limits.route_limits(dataclasses.replace(r, timeout_s=3, max_resp_bytes=7)) == (3.0, 7)
    assert limits.route_limits(dataclasses.replace(r, timeout_s=0)) == (0.0, 16 * MB)  # 显式 0 = 不设
    assert limits.route_limits(Route("chat.stream", lambda p, c: None, owner="T", kind="stream")) == (0.0, 0)


def test_method_level_override_in_policy_beats_kind_default_but_not_route(tmp_path, monkeypatch):
    from pam.base import design

    (tmp_path / "policies").mkdir()
    (tmp_path / "policies/gateway.toml").write_text('[method."x.list"]\ntimeout_s = 7\nmax_resp_bytes = 99\n', encoding="utf-8")
    monkeypatch.setattr(design, "design_dir", lambda: tmp_path)
    r = Route("x.list", lambda p, c: None, owner="T", kind="read")
    assert limits.route_limits(r) == (7.0, 99)
    assert limits.route_limits(dataclasses.replace(r, timeout_s=3)) == (3.0, 99)
    assert limits.route_limits(Route("y.list", lambda p, c: None, owner="T", kind="read")) == (180.0, 16 * MB)


def test_list_routes_do_not_hardcode_timeout_or_size(client):
    route = client.gw.rpc.route
    names = ["sessions.list", "artifacts.list", "tasks.list", "feed.list", "goals.list", "memory.page", "people.page", "chat.history", "search",
             "data.export", "data.import", "data.reset", "data.backups.download", "llm.proxy"]
    for n in names:
        r = route(n)
        assert r is not None, n
        assert (r.timeout_s, r.max_resp_bytes) == (None, None), n
    for n in ("data.export", "data.import", "data.reset", "data.backups.download"):
        assert route(n).max_inflight == 1, n
    assert limits.route_limits(route("llm.proxy")) == (600.0, 16 * MB)
    assert limits.route_limits(route("data.backups.download"))[0] == 600.0
    assert limits.route_limits(route("chat.stream")) == (0.0, 0)


# ───────────── 超时 ─────────────
async def test_timeout_replies_timeout_and_connection_survives(client, app, monkeypatch):
    set_limits(monkeypatch)

    async def slow(p, c):
        await asyncio.sleep(2)

    async def ok(p, c):
        return {"ok": 1}

    client.gw.rpc.register([Route("t.slow", slow, owner="T", kind="read", timeout_s=0.3), Route("t.ok", ok, owner="T", kind="read")])
    w, _ = await connect(client, (await login(client, app))["access_token"])
    t0 = time.monotonic()
    r = await w.req("t.slow")
    assert r["ok"] is False and r["error"]["code"] == "timeout" and time.monotonic() - t0 < 1.5
    assert (await w.req("t.ok"))["result"] == {"ok": 1}  # 连接不断，后续请求正常
    assert limits.STATS.seen["timeout"] == 1
    await w.ws.close()


async def test_stream_kind_has_no_timeout(app, monkeypatch):
    set_limits(monkeypatch)

    async def slowish(p, c):
        await asyncio.sleep(0.3)
        return {"started": True}

    rpc = Rpc(app, asyncio.create_task)
    rpc.register([Route("t.stream", slowish, owner="T", kind="stream")])
    assert await rpc.call("t.stream", {}) == {"started": True}


# ───────────── 回包体积 ─────────────
async def test_oversize_with_shrink_reruns_with_half_limit(app, monkeypatch):
    set_limits(monkeypatch)
    seen: list[int] = []

    async def lst(p, c):
        seen.append(p["limit"])
        return rows(p["limit"])

    rpc = Rpc(app, asyncio.create_task)
    rpc.register([Route("t.list", lst, owner="T", kind="read", max_resp_bytes=MB, shrink="limit")])
    out = await rpc.call("t.list", {"limit": 20})  # 20 行约 2 MB，上限 1 MB
    assert seen == [20, 10] and out["truncated"] is True and len(out["rows"]) == 10
    assert limits.STATS.seen["shrunk"] == 1
    seen.clear()
    with pytest.raises(RpcError) as e:  # 5 MB：减半后还超
        await rpc.call("t.list", {"limit": 50})
    assert e.value.code == "too_large" and seen == [50, 25]


async def test_oversize_text_is_handed_to_gateway_without_second_serialization(app, monkeypatch):
    set_limits(monkeypatch)

    async def small(p, c):
        return {"a": "中文"}

    rpc = Rpc(app, asyncio.create_task)
    rpc.register([Route("t.small", small, owner="T", kind="read")])
    result, text = await rpc.call_text("t.small", {})
    assert result == {"a": "中文"} and json.loads(text) == result


async def test_oversize_without_shrink_is_too_large(app, monkeypatch):
    set_limits(monkeypatch)

    async def big(p, c):
        return rows(20)

    rpc = Rpc(app, asyncio.create_task)
    rpc.register([Route("t.big", big, owner="T", kind="read", max_resp_bytes=MB)])
    with pytest.raises(RpcError) as e:
        await rpc.call("t.big", {})
    assert e.value.code == "too_large"


async def test_res_frame_built_from_measured_text(client, app, monkeypatch):
    set_limits(monkeypatch)

    async def lst(p, c):
        return {"n": p.get("limit"), "名": "中"}

    client.gw.rpc.register([Route("t.list", lst, owner="T", kind="read", shrink="limit")])
    w, _ = await connect(client, (await login(client, app))["access_token"])
    r = await w.req("t.list", {"limit": 3})
    assert r["ok"] is True and r["result"] == {"n": 3, "名": "中"}
    await w.ws.close()


# ───────────── 并发 ─────────────
async def test_method_max_inflight(app, monkeypatch):
    set_limits(monkeypatch)
    gate = asyncio.Event()

    async def one(p, c):
        await gate.wait()
        return {}

    rpc = Rpc(app, asyncio.create_task)
    rpc.register([Route("t.one", one, owner="T", max_inflight=1)])
    first = asyncio.ensure_future(rpc.call("t.one", {}))
    await asyncio.sleep(0.05)
    with pytest.raises(RpcError) as e:
        await rpc.call("t.one", {})
    assert e.value.code == "overloaded"
    gate.set()
    await first
    gate.clear()
    gate.set()
    assert await rpc.call("t.one", {}) == {}  # 前一个结束后又可以了


async def _hang_setup(client):
    gate = asyncio.Event()

    async def hang(p, c):
        await gate.wait()
        return {"ok": True}

    async def ok(p, c):
        return {"ok": 1}

    client.gw.rpc.register([Route("t.hang", hang, owner="T", kind="stream"), Route("t.ok", ok, owner="T", kind="read")])
    return gate


async def test_conn_inflight_cap_replies_overloaded_other_conn_unaffected(client, app, monkeypatch):
    set_limits(monkeypatch)
    gate = await _hang_setup(client)
    tok = (await login(client, app))["access_token"]
    a, _ = await connect(client, tok)
    b, _ = await connect(client, (await login(client, app, "phone2", "macos"))["access_token"], node_id="phone2")
    for i in range(250):
        await a.send({"type": "req", "id": f"h{i}", "method": "t.hang", "params": {}})
    over = []
    for i in range(200, 250):  # 第 201 个起直接回 overloaded
        f = await a.until(lambda f, i=i: f.get("type") == "res" and f.get("id") == f"h{i}")
        over.append(f["error"]["code"])
    assert over == ["overloaded"] * 50
    assert not [f for f in a.frames if f.get("type") == "res" and f["id"] in {f"h{i}" for i in range(200)}]  # 前 200 个还在处理
    assert (await b.req("t.ok"))["result"] == {"ok": 1}  # 另一条连接不受影响
    gate.set()
    for i in range(200):
        f = await a.until(lambda f, i=i: f.get("type") == "res" and f.get("id") == f"h{i}")
        assert f["ok"] is True
    assert (await a.req("t.ok"))["result"] == {"ok": 1}  # 在途清掉后这条连接又能用
    await a.ws.close()
    await b.ws.close()


# ───────────── 入口层后台任务总量 ─────────────
async def test_background_cap(client, app, monkeypatch):
    set_limits(monkeypatch, background_max=3)
    gw = client.gw
    gate = asyncio.Event()
    base = app.job_manager.bg.count("gateway")
    ts = [gw.background(gate.wait()) for _ in range(3 - base)]
    assert all(t is not None for t in ts) and app.job_manager.bg.count("gateway") == 3
    extra = gate.wait()
    assert gw.background(extra) is None  # 满了不起
    assert limits.STATS.seen["background_full"] == 1
    gate.set()
    await asyncio.gather(*ts)


# ───────────── 发送队列 ─────────────
class FakeWS:
    def __init__(self, block: bool = False):
        self.closed = False
        self.sent: list[str] = []
        self.gate = asyncio.Event()
        if not block:
            self.gate.set()
        self.close_code = None

    async def send_str(self, s: str) -> None:
        await self.gate.wait()
        self.sent.append(s)

    async def close(self, code: int = 1000) -> None:
        self.closed, self.close_code = True, code


def mk_conn(ws) -> Conn:
    return Conn(SimpleNamespace(), ws, {"node_id": "n1", "platform": "macos"})


async def test_slow_peer_connection_dropped_loop_stays_responsive_others_fine(monkeypatch):
    set_limits(monkeypatch, send_queue_max=50, send_timeout_s=30)
    mon = LoopMonitor(warn_ms=300, interval_s=0.02)
    stop = asyncio.Event()
    runner = asyncio.ensure_future(mon.run(stop))
    slow_ws, fast_ws = FakeWS(block=True), FakeWS()
    slow, fast = mk_conn(slow_ws), mk_conn(fast_ws)
    dropped = False
    for i in range(500):  # 端不读：队列到上限后这条连接被断开
        try:
            await slow.send({"type": "event", "i": i})
            await fast.send({"type": "event", "i": i})
        except ConnectionError:
            dropped = True
            break
    await asyncio.sleep(0.2)
    assert dropped and slow._dead and slow_ws.closed  # 断开 = 关掉它
    assert limits.STATS.seen["send_overflow"] == 1
    assert [json.loads(x)["i"] for x in fast_ws.sent][:3] == [0, 1, 2] and len(fast_ws.sent) > 40  # 别的连接照常收
    with pytest.raises(ConnectionError):
        await slow.send({"type": "pong"})
    stop.set()
    await runner
    assert mon.max_lag_ms < 200  # 期间事件循环没被拖慢
    await slow.stop()
    await fast.stop()


async def test_lossy_frames_drop_oldest_without_disconnect(monkeypatch):
    set_limits(monkeypatch, send_queue_max=5)
    ws = FakeWS(block=True)
    c = mk_conn(ws)
    c.offer(json.dumps({"n": 1}))
    for i in range(1, 7):
        c.offer(json.dumps({"d": i}), droppable=True)
    assert not c._dead and len(c._q) == 5
    ws.gate.set()
    await c.flush(2)
    assert [json.loads(x) for x in ws.sent] == [{"n": 1}, {"d": 3}, {"d": 4}, {"d": 5}, {"d": 6}]  # 丢的是最旧的可丢帧，不可丢的都在
    assert limits.STATS.seen["send_drop"] == 2
    await c.stop()


async def test_non_droppable_evicts_droppable_before_disconnecting(monkeypatch):
    set_limits(monkeypatch, send_queue_max=3)
    ws = FakeWS(block=True)
    c = mk_conn(ws)
    c.offer("a", droppable=True)
    c.offer("b")
    c.offer("c")
    c.offer("d")  # 满：先挤掉可丢的 a，不断开
    assert not c._dead and [(t, d) for t, d, _ in c._q] == [("b", False), ("c", False), ("d", False)]
    with pytest.raises(ConnectionError):
        c.offer("e")  # 队里没有可丢的了：断开
    assert c._dead
    await c.stop()


async def test_send_timeout_drops_connection(monkeypatch):
    set_limits(monkeypatch, send_timeout_s=0.2)
    ws = FakeWS(block=True)
    c = mk_conn(ws)
    c.offer("x")
    await asyncio.sleep(0.6)
    assert c._dead and ws.closed and limits.STATS.seen["send_timeout"] == 1
    await c.stop()


async def test_room_waits_for_writer_then_proceeds(monkeypatch):
    set_limits(monkeypatch, send_queue_max=4)
    ws = FakeWS(block=True)
    c = mk_conn(ws)
    for i in range(3):
        c.offer(str(i))
    t = asyncio.ensure_future(c.room())
    await asyncio.sleep(0.1)
    assert not t.done()  # 队列过半：补推的一方等着
    ws.gate.set()
    await asyncio.wait_for(t, 2)
    await c.stop()


# ───────────── 隧道流空闲 ─────────────
class RecCh:
    def __init__(self):
        self.frames: list[bytes] = []

    async def send_stream(self, b: bytes) -> None:
        self.frames.append(b)


def mk_tunnel() -> tuple[tn.Tunnel, RecCh]:
    ch = RecCh()
    gw = SimpleNamespace(app=SimpleNamespace(cfg=SimpleNamespace(internet_port=0, internet_url="", gw_port=1)))
    return tn.Tunnel(gw, ch, False), ch


def add_stream(t: tn.Tunnel, sid: int) -> None:
    s = tn._Stream()
    s.task = asyncio.ensure_future(asyncio.sleep(60))
    t.streams[sid] = s


async def test_idle_stream_reset_only_that_stream(monkeypatch):
    set_limits(monkeypatch, stream_idle_s=0.4)
    t, ch = mk_tunnel()
    add_stream(t, 1)
    add_stream(t, 3)
    t._idle_task = asyncio.ensure_future(t._idle_watch())
    end = time.monotonic() + 0.9
    while time.monotonic() < end:  # 3 号一直有数据（ACK），1 号没有
        await t.feed(struct.pack(">IB", 3, tn.ACK) + struct.pack(">I", 10))
        await asyncio.sleep(0.05)
    resets = [struct.unpack(">IB", f[:5]) for f in ch.frames if f[4] == tn.RESET]
    assert resets == [(1, tn.RESET)]
    assert 1 not in t.streams and 3 in t.streams
    assert limits.STATS.seen["stream_idle"] == 1
    await t.close()


# ───────────── 健康口 ─────────────
async def test_health_exposes_limits_to_authed_only(client, app):
    tok = (await login(client, app))["access_token"]
    h = await (await client.get("/v1/health", headers={"Authorization": f"Bearer {tok}"})).json()
    assert "enforce" not in h["limits"] and "bg_gateway" in h["limits"] and "seen" in h["limits"]
