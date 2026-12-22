# 健壮性（模糊与异常）：非法帧、超大帧、错误 JSON、未知方法、缺参数、重复 req id、hello 前请求、令牌过期、半关闭、慢客户端、
# 并发 chat.cancel / chat.stream、并发写同一记忆文件、磁盘满 / 数据库只读、时区与夏令时、中文与 emoji 超长输入、节点断开。
# 怎么跑：cd core && uv run pytest -q tests/test_robustness.py
import asyncio
import base64
import errno
import json
import os
import socket
import sqlite3
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from aiohttp import WSMsgType
from aiohttp.test_utils import TestClient, TestServer

from conftest import gw_tasks, tool_call
from pam.entry import status_rpc
from pam.base import schedule as sch
from pam.entry.gateway import Gateway

# 时延断言的放宽系数：CI 的自托管 runner 同机还在跑 Gradle 等构建，绝对时延会被拉长（本地默认 1）
LAT_SCALE = float(os.environ.get("PAM_TEST_LAT_SCALE", "1"))

NY = ZoneInfo("America/New_York")


class WS:
    def __init__(self, ws):
        self.ws, self.frames, self.n = ws, [], 0

    async def send(self, frame):
        await self.ws.send_str(frame if isinstance(frame, str) else json.dumps(frame))

    async def until(self, pred, timeout=5.0):  # timeout 按 LAT_SCALE 放大（req 也走这里），负载高的机器上不误报
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout * LAT_SCALE
        while True:
            for f in self.frames:
                if pred(f):
                    return f
            left = end - loop.time()
            if left <= 0:
                raise AssertionError(f"等不到帧；已收到 {[f.get('event') or f.get('type') for f in self.frames][-20:]}")
            msg = await asyncio.wait_for(self.ws.receive(), left)
            if not isinstance(msg.data, str):
                raise AssertionError(f"连接关闭：{msg.type} {msg.data} {msg.extra}")
            self.frames.append(json.loads(msg.data))

    async def req(self, method, params=None, timeout=5.0, rid=None):
        self.n += 1
        rid = rid or f"r{self.n}"
        await self.send({"type": "req", "id": rid, "method": method, "params": {} if params is None else params})
        return await self.until(lambda f: f.get("type") == "res" and f.get("id") == rid, timeout)


@pytest.fixture
async def client(app):
    gw = Gateway(app, None)
    # core.status 首次会去请求各模型服务的 /models（默认 provider 是本机 18792 隧道，单次最多 3 s）：这里的时延断言测的是网关，
    # 不该受本机隧道快慢影响，先填好探测缓存，不联网
    status_rpc.prime_relay(gw.app)
    c = TestClient(TestServer(gw.make_app()))
    await c.start_server()
    c.gw = gw
    yield c
    for t in list(gw_tasks()):
        t.cancel()
    await c.close()


async def token(app, node_id="t1"):
    return app.auth.login(node_id, "web", node_id)["access_token"]  # auto_login 默认 true


async def connect(client, app, node_id="t1", **hello):
    w = WS(await client.ws_connect("/v1/ws"))
    await w.send({"type": "hello", "stream_modes": ["v2"], "access_token": await token(app, node_id), "node_id": node_id, "platform": "web", "last_seq": 0, **hello})
    ok = await w.until(lambda f: f.get("type") in ("hello_ok", "error"))
    assert ok["type"] == "hello_ok", ok
    return w


async def alive(w):
    await w.send({"type": "ping"})
    await w.until(lambda f: f.get("type") == "pong")
    w.frames = [f for f in w.frames if f.get("type") != "pong"]


def slow_llm(fake_llm, delay=0.5):
    async def hook(messages):
        await asyncio.sleep(delay)
    fake_llm.hook = hook


# ---------- 非法帧 / 错误 JSON / 未知方法 / 缺参数 ----------
async def test_garbage_frames_keep_connection(client, app):
    w = await connect(client, app)
    for raw in ("not json", "[1,2,3]", "42", "null", '"str"', "{", '{"type": 5}', '{"type":"req"}', '{"type":"req","id":"a","method":7}'):
        await w.send(raw)
    await alive(w)
    await w.until(lambda f: f.get("type") == "res" and f.get("id") == "a")  # req 帧在后台处理，回得比 pong 晚
    errs = [f for f in w.frames if f.get("type") == "error" or (f.get("type") == "res" and not f["ok"])]
    assert len(errs) >= 9 and all(((f.get("error") or {}).get("code")) in ("bad_request", "unknown_method") for f in errs), errs


@pytest.mark.cfg(modules={"feed": True})  # 测动态本身：feed 11-05 起默认关，这里显式打开
async def test_params_wrong_type_is_bad_request(client, app):
    w = await connect(client, app)
    for params in ([1, 2], "x", 3):
        r = await w.req("chat.history", params)
        assert r["ok"] is False and r["error"]["code"] == "bad_request", r
    r = await w.req("no.such.method", {})
    assert r["error"]["code"] == "unknown_method"
    for m, p in (("chat.cancel", {}), ("goals.get", {}), ("memory.files.put", {"name": "SOUL"}), ("memory.files.get", {"name": "../etc"}),
                 ("feed.units.seen", {"unit_ids": "abc"}), ("chat.history", {"limit": "many"})):
        r = await w.req(m, p)
        assert r["ok"] is False and r["error"]["code"] == "bad_request", (m, r)
    await alive(w)


@pytest.mark.parametrize("hello", ['[1]', '"hello"', '{"type":"hello","access_token":"x","last_seq":"abc"}', 'nope'])
async def test_bad_hello_closes_4400_or_4401(client, app, hello):
    ws = await client.ws_connect("/v1/ws")
    await ws.send_str(hello)
    msg = await ws.receive()
    assert msg.type == WSMsgType.TEXT and json.loads(msg.data)["type"] == "error"
    msg = await ws.receive()
    assert msg.type == WSMsgType.CLOSE and msg.data in (4400, 4401)


async def test_bad_last_seq_with_valid_token(client, app):
    ws = await client.ws_connect("/v1/ws")
    await ws.send_json({"type": "hello", "stream_modes": ["v2"], "access_token": await token(app), "last_seq": "abc"})
    msg = await ws.receive()
    f = json.loads(msg.data)
    assert f["type"] == "error" and f["error"]["code"] == "bad_request"
    assert (await ws.receive()).data == 4400


async def test_binary_or_close_as_first_frame(client, app):
    ws = await client.ws_connect("/v1/ws")
    await ws.send_bytes(b"\x00\x01")
    assert json.loads((await ws.receive()).data)["type"] == "error"
    ws2 = await client.ws_connect("/v1/ws")
    await ws2.close()  # 第一帧就是 CLOSE：服务端不应抛异常
    await asyncio.sleep(0.05)
    w = await connect(client, app)
    await alive(w)


async def test_request_before_hello(client, app):
    ws = await client.ws_connect("/v1/ws")
    await ws.send_json({"type": "req", "id": "x", "method": "core.status", "params": {}})
    assert json.loads((await ws.receive()).data)["error"]["code"] == "bad_request"
    assert (await ws.receive()).data == 4400


async def test_oversized_frame_closes_only_that_connection(client, app):
    other = await connect(client, app, "other")
    big = await connect(client, app, "big")
    await big.ws.send_str('{"type":"ping","pad":"' + "x" * (17 * 1024 * 1024) + '"}')
    msg = await big.ws.receive()
    while msg.type == WSMsgType.TEXT:
        msg = await big.ws.receive()
    assert msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR)
    await alive(other)
    r = await other.req("core.status")
    assert r["ok"]


async def test_duplicate_req_ids_each_answered(client, app):
    w = await connect(client, app)
    for _ in range(5):
        await w.send({"type": "req", "id": "dup", "method": "sessions.list", "params": {}})
    loop = asyncio.get_running_loop()
    end = loop.time() + 5 * LAT_SCALE
    while sum(1 for f in w.frames if f.get("id") == "dup") < 5 and loop.time() < end:
        w.frames.append(json.loads((await asyncio.wait_for(w.ws.receive(), 5 * LAT_SCALE)).data))
    assert sum(1 for f in w.frames if f.get("id") == "dup" and f["ok"]) == 5


async def test_expired_and_revoked_token(client, app):
    tok = await token(app)
    with app.db.write() as c:
        c.execute("UPDATE auth_tokens SET expires_at=?", (time.time() - 1,))
    ws = await client.ws_connect("/v1/ws")
    await ws.send_json({"type": "hello", "stream_modes": ["v2"], "access_token": tok})
    assert json.loads((await ws.receive()).data)["error"]["code"] == "unauthorized"
    assert (await ws.receive()).data == 4401
    r = await client.get("/v1/artifacts/x/raw", headers={"Authorization": f"Bearer {tok}"})
    assert r.status == 401


# ---------- 半关闭 / 慢客户端 ----------
async def test_half_closed_client_mid_turn(client, app, fake_llm):
    slow_llm(fake_llm, 0.3)
    w = await connect(client, app)
    r = await w.req("chat.stream", {"text": "你好"})
    assert r["ok"]
    w.ws._response.connection.transport.abort()  # 直接断 TCP，不发 CLOSE
    for _ in range(100):
        if not client.gw.conns:
            break
        await asyncio.sleep(0.02)
    assert not client.gw.conns
    for _ in range(100):
        if not app.agent.busy("main"):
            break
        await asyncio.sleep(0.05)
    assert app.session_store.history("main")[-1]["role"] == "assistant"  # 回合照常跑完
    w2 = await connect(client, app)
    await alive(w2)


def _slow_socket(port: int, tok: str) -> socket.socket:
    """握手 + hello 后再也不读的原始 WS 连接（接收缓冲压到 4 KB，服务端很快写不动）。"""
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    s.connect(("127.0.0.1", port))
    key = base64.b64encode(os.urandom(16)).decode()
    s.sendall((f"GET /v1/ws HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
    hello = json.dumps({"type": "hello", "stream_modes": ["v2"], "access_token": tok, "last_seq": 0}).encode()
    mask = os.urandom(4)
    s.sendall(bytes([0x81, 0x80 | 126]) + len(hello).to_bytes(2, "big") + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(hello)))
    return s


async def _until(pred, what: str, cap_s: float = 60.0):
    """按条件等；cap_s 只是防卡死的总上限，不是时延断言。"""
    end = time.monotonic() + cap_s
    while not (v := pred()):
        assert time.monotonic() < end, f"[{what}] {cap_s:.0f}s 内没等到"
        await asyncio.sleep(0.02)
    return v


def _stuck(conn) -> bool:
    """这条连接的发送卡在 drain：写协程在写（M58 单写者），且传输层缓冲里有写不出去的数据。"""
    tr = conn.ws._req.transport if conn.ws._req else None
    return (conn._writer is not None and not conn._writer.done()) and tr is not None and tr.get_write_buffer_size() > 0


@pytest.mark.cfg(modules={"feed": True})  # 用 feed.updated 当测试事件：feed 11-05 起默认关，关着时不发
@pytest.mark.cfg(ws_heartbeat_s=0)
async def test_slow_client_does_not_block_others(client, app):
    """慢客户端卡住期间（不开心跳，它一直卡着），别的连接照常收事件、回 req。按事件判断，不量时延。"""
    s = _slow_socket(client.server.port, await token(app, "slow"))
    slow = await _until(lambda: next((c for c in client.gw.conns if c.who.get("node_id") == "slow"), None), "慢连接上线")
    fast = await connect(client, app, "fast")
    pad = "数据" * 2000
    i = 0
    while not _stuck(slow):  # 推到慢连接确实写不动为止
        assert i < 5000, "推了 5000 条慢连接还没卡住"
        for _ in range(50):
            app.bus.emit("feed.updated", {"change": "x", "i": i, "pad": pad})
            i += 1
        await asyncio.sleep(0.05)
    last = i - 1
    r = await fast.req("sessions.list", timeout=60)
    assert r["ok"]
    await fast.until(lambda f: f.get("event") == "feed.updated" and f["payload"]["i"] == last, 60)
    assert _stuck(slow) and slow in client.gw.conns, "慢连接中途被放开了，这次没测到「卡着时别人不受影响」"
    s.close()


@pytest.mark.cfg(ws_heartbeat_s=0.5)
async def test_slow_client_closed_by_heartbeat(client, app):
    """写不动的慢连接：心跳收不到 pong → 关闭并从 conns 里移除，不无限积压。"""
    s = _slow_socket(client.server.port, await token(app, "slow"))
    slow = await _until(lambda: next((c for c in client.gw.conns if c.who.get("node_id") == "slow"), None), "慢连接上线")
    pad = "数据" * 2000
    for i in range(400):
        app.bus.emit("feed.updated", {"change": "x", "i": i, "pad": pad})
        if i % 50 == 0:
            await asyncio.sleep(0)
    await _until(lambda: slow not in client.gw.conns, "慢连接被心跳清掉")
    s.close()


# ---------- 并发 chat.cancel / chat.stream ----------
async def test_concurrent_cancel(client, app, fake_llm):
    slow_llm(fake_llm, 1.0)
    w = await connect(client, app)
    assert (await w.req("chat.stream", {"text": "慢慢说"}))["ok"]
    rids = [f"c{i}" for i in range(10)]
    for rid in rids:
        await w.send({"type": "req", "id": rid, "method": "chat.cancel", "params": {"session_id": "main"}})
    for rid in rids:
        r = await w.until(lambda f, rid=rid: f.get("id") == rid)
        assert r["ok"]
    done = await w.until(lambda f: f.get("event") == "delta.turn_done")
    assert done["payload"]["status"] == "cancelled"
    assert sum(1 for f in w.frames if f.get("event") == "delta.turn_done") == 1
    fake_llm.hook = None
    assert (await w.req("chat.stream", {"text": "再来"}))["ok"]  # 取消后会话可再用
    await w.until(lambda f: f.get("event") == "delta.turn_done" and f["payload"]["status"] == "done")


async def test_concurrent_stream_same_session_queues_in_order(client, app, fake_llm):
    """同一会话连发五条：一条开回合，其余照 Mika FollowUpQueue 排在后面（queued:true），不回 busy「正在回复」，五条都入库、按先后各回一次。"""
    slow_llm(fake_llm, 0.3)
    w = await connect(client, app)
    for i in range(5):
        await w.send({"type": "req", "id": f"s{i}", "method": "chat.stream", "params": {"text": f"并发{i}"}})
    res = [await w.until(lambda f, i=i: f.get("id") == f"s{i}") for i in range(5)]
    assert all(r["ok"] for r in res), res
    assert sum(1 for r in res if r["result"].get("queued")) >= 1
    for _ in range(300):
        if not app.agent.busy("main") and not app.db.one("SELECT 1 FROM hybrid_inputs WHERE session_id='main' AND status IN ('queued','running')"):
            break
        await asyncio.sleep(0.05)
    users = [m["content"] for m in app.session_store.history("main") if m["role"] == "user"]
    assert users == [f"并发{i}" for i in range(5)]


async def test_unknown_slash_command_runs_one_turn(client, app, fake_llm):
    w = await connect(client, app)
    r = await w.req("chat.stream", {"text": "/foo 帮我看看"})
    assert r["ok"] and r["result"]["message_id"]
    await w.until(lambda f: f.get("event") == "delta.turn_done")
    await asyncio.sleep(0.2)
    users = [m for m in app.session_store.history("main") if m["role"] == "user"]
    assert len(users) == 1 and len([c for c in fake_llm.calls if c["role"] == "chat"]) == 1
    r = await w.req("chat.stream", {"text": "/status"})
    assert r["result"]["message_id"] is None and "上下文" in r["result"]["text"] and "main" not in r["result"]["text"]


# ---------- 并发写同一记忆文件 ----------
async def test_concurrent_memory_put(client, app):
    ws = [await connect(client, app, f"m{i}") for i in range(4)]
    bodies = [f"# USER\n\n版本 {i} " + "🙂" * 500 for i in range(20)]
    for i, b in enumerate(bodies):
        await ws[i % 4].send({"type": "req", "id": f"p{i}", "method": "memory.files.put", "params": {"name": "USER", "content": b}})
    for i in range(20):
        r = await ws[i % 4].until(lambda f, i=i: f.get("id") == f"p{i}", timeout=20)
        assert r["ok"], r
    final = (await ws[0].req("memory.files.get", {"name": "USER"}))["result"]["content"]
    assert final in bodies


async def test_memory_put_with_stale_git_lock(client, app):
    (app.ws.git_dir / "index.lock").write_text("")
    w = await connect(client, app)
    r = await w.req("memory.files.put", {"name": "USER", "content": "# USER\n锁着也要写进去"})
    assert r["ok"], r  # 文件写成功；版本提交失败不应让写入报错
    assert "锁着也要写进去" in app.ws.read("USER.md")


# ---------- 磁盘满 / 数据库只读 ----------
async def test_db_readonly_errors_are_reported(client, app, fake_llm):
    w = await connect(client, app)
    real = app.db.conn
    app.db.conn = sqlite3.connect(f"file:{app.cfg.db_path}?mode=ro", uri=True, isolation_level=None, check_same_thread=False)
    app.db.conn.row_factory = sqlite3.Row
    try:
        # 写一条条目：保存时要把它记进结论表，库只读必须报错（只改标签行不碰库，不算这条）
        r = await w.req("memory.files.put", {"name": "USER", "content": "# USER\n\n## 偏好\n- 早上喝美式咖啡\n"})
        assert r["ok"] is False and r["error"]["code"] == "internal"
        r = await w.req("chat.stream", {"text": "只读时说话"})
        assert r["ok"] is False and r["error"]["code"] in ("internal", "unavailable"), r
        await alive(w)
    finally:
        app.db.conn.close()
        app.db.conn = real
    r = await w.req("chat.stream", {"text": "恢复了"})
    assert r["ok"]
    await w.until(lambda f: f.get("event") == "delta.turn_done")


async def test_disk_full_on_workspace_write(client, app, monkeypatch):
    def full(*a, **k):
        raise OSError(errno.ENOSPC, "No space left on device")

    w = await connect(client, app)
    before = app.ws.read("USER.md")
    monkeypatch.setattr(os, "fsync", full)  # 写满时临时文件刷盘失败（原子写在同一个句柄上 write + fsync）
    r = await w.req("memory.files.put", {"name": "USER", "content": "x"})
    # 接口内部错误只回统一人话 + 编号，异常原文（No space left）不回给端（cc2c54dd9）
    assert r["ok"] is False and r["error"]["code"] == "internal" and r["error"]["ref"]
    assert "space" not in r["error"]["message"].lower() and "errno" not in r["error"]["message"].lower()
    monkeypatch.undo()
    assert app.ws.read("USER.md") == before  # 原子写：写失败时旧文件原样留着
    assert not list(app.ws.root.glob("*.pam-tmp"))
    await alive(w)


# ---------- 时区与夏令时 ----------
def test_daily_across_dst_spring_and_fall():
    a = datetime(2026, 3, 7, 10, 0, tzinfo=NY)  # 3/8 开始夏令时
    n = sch.next_run("daily@09:00", a, tz=NY)
    assert n.astimezone(NY).hour == 9 and n.utcoffset().total_seconds() == -4 * 3600
    a = datetime(2026, 10, 31, 10, 0, tzinfo=NY)  # 11/1 结束
    n = sch.next_run("daily@09:00", a, tz=NY)
    assert n.astimezone(NY).hour == 9 and n.utcoffset().total_seconds() == -5 * 3600


def test_nonexistent_and_repeated_local_time():
    # 02:30 在 3/8 不存在：应落在当天、且严格晚于 after
    a = datetime(2026, 3, 8, 1, 0, tzinfo=NY)
    n = sch.next_run("daily@02:30", a, tz=NY)
    assert n.timestamp() > a.timestamp() and n.timestamp() - a.timestamp() < 3 * 3600
    # 01:30 在 11/1 出现两次：第一次 01:30 EDT 跑过之后（after = 01:40 EDT），下一次应是 11/2，不在同一天再跑
    first = datetime(2026, 11, 1, 1, 40, tzinfo=NY)  # fold=0 → EDT
    n = sch.next_run("daily@01:30", first, tz=NY)
    assert n.timestamp() - first.timestamp() > 20 * 3600, n


def test_hourly_across_fall_back_is_real_hour():
    a = datetime(2026, 11, 1, 0, 30, tzinfo=NY)
    seen, t = [], a
    for _ in range(4):
        t = sch.next_run("hourly@00", t, tz=NY)
        seen.append(t.timestamp())
    gaps = [b - a_ for a_, b in zip([a.timestamp()] + seen, seen)]
    assert gaps[0] == 1800 and all(g == 3600 for g in gaps[1:]), gaps


def test_interval_and_runonce_with_tz():
    a = datetime(2026, 3, 8, 1, 30, tzinfo=NY)
    n = sch.next_run("interval@1h", a, tz=NY)
    assert n.timestamp() - a.timestamp() == 3600
    n = sch.next_run("runonce@2026-03-08T12:00:00+08:00", a, tz=NY)
    assert n is None or n.timestamp() == datetime.fromisoformat("2026-03-08T12:00:00+08:00").timestamp()


def test_local_tz_fallback_is_dst_aware(monkeypatch):
    """[schedule] timezone 留空 = 本机时区：要用带夏令时规则的时区，而不是启动时那一刻的固定偏移。"""
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        tz = sch.get_tz(None)
        a = datetime(2026, 3, 7, 10, 0, tzinfo=NY)
        n = sch.next_run("daily@09:00", a, tz=tz)
        assert n.timestamp() == datetime(2026, 3, 8, 9, 0, tzinfo=NY).timestamp()
        for d in (datetime(2026, 1, 10, 10, 0, tzinfo=NY), datetime(2026, 7, 10, 10, 0, tzinfo=NY)):  # 冬、夏各一次：固定偏移必错一个
            n = sch.next_run("daily@09:00", d, tz=tz)
            assert n.astimezone(NY).hour == 9, (d, n)
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()


# ---------- 中文与 emoji 超长输入 ----------
async def test_huge_cjk_emoji_input(client, app, fake_llm):
    w = await connect(client, app)
    from pam.chat.user_input import CHAT_TEXT_MAX

    text = ("你好世界👨‍👩‍👧‍👦🇨🇳" * 40000)[:CHAT_TEXT_MAX]  # 正文上限内最长的一条（超过回 text_too_long，见 test_gateway_robust.py）
    r = await w.req("chat.stream", {"text": text, "side": True}, timeout=30)
    assert r["ok"], r
    sid = r["result"]["session_id"]
    await w.until(lambda f: f.get("event") == "delta.turn_done" and f["payload"]["session_id"] == sid, timeout=60)
    h = (await w.req("chat.history", {"session_id": sid}))["result"]["messages"]
    assert h[0]["text"] == text
    title = next(s for s in (await w.req("sessions.list"))["result"]["sessions"] if s["session_id"] == sid)["title"]
    assert title.endswith("…") and text.startswith(title[:-1])  # 首句超过 40 字截断加「…」（sidechat S-04）


async def test_lone_surrogate_text(client, app):
    w = await connect(client, app)
    await w.send('{"type":"req","id":"sur","method":"chat.stream","params":{"text":"坏字符\\ud800尾巴"}}')
    r = await w.until(lambda f: f.get("id") == "sur")
    assert r["ok"] is False and r["error"]["code"] == "bad_request", r
    await w.send('{"type":"req","id":"sur2","method":"memory.files.put","params":{"name":"USER","content":"\\udfff"}}')
    r = await w.until(lambda f: f.get("id") == "sur2")
    assert r["ok"] is False and r["error"]["code"] == "bad_request", r
    await alive(w)
    assert not app.agent.busy("main")


# ---------- 节点：断开 / 超时 ----------
async def test_node_disconnect_fails_pending_invoke_fast(client, app, fake_llm):
    w = await connect(client, app, "n1")
    await w.req("node.register", {"node_id": "n1", "platform": "macos", "commands": [{"name": "slow.cmd", "timeout_ms": 30000}]})
    fake_llm.push(tool_call("device.invoke", node_id="n1", command="slow.cmd", params={}), "好")
    turn = asyncio.create_task(app.agent.run_turn("跑", session_id="main"))
    await w.until(lambda f: f.get("type") == "invoke")
    t0 = time.monotonic()
    await w.ws.close()
    res = await asyncio.wait_for(turn, 10 * LAT_SCALE)
    assert time.monotonic() - t0 < 3 * LAT_SCALE, "节点断开后 invoke 应立即失败，而不是等 30 s 超时"
    assert res["tool_calls"][0]["status"] == "error" and "断" in res["tool_calls"][0]["content"]


async def test_invoke_result_from_other_connection_rejected(client, app, fake_llm):
    node = await connect(client, app, "n2")
    other = await connect(client, app, "intruder")
    await node.req("node.register", {"node_id": "n2", "platform": "macos", "commands": [{"name": "x", "timeout_ms": 2000}]})
    fake_llm.push(tool_call("device.invoke", node_id="n2", command="x", params={}), "好")
    turn = asyncio.create_task(app.agent.run_turn("跑", session_id="main"))
    inv = await node.until(lambda f: f.get("type") == "invoke")
    r = await other.req("client.invoke.result", {"invoke_id": inv["id"], "ok": True, "result": {"forged": True}})
    assert r["ok"] is False and r["error"]["code"] == "not_found"
    r = await node.req("client.invoke.result", {"invoke_id": inv["id"], "ok": True, "result": {"real": True}})
    assert r["ok"]
    res = await turn
    assert json.loads(res["tool_calls"][0]["content"])["result"] == {"real": True}


async def test_many_nodes_concurrent_invoke(client, app):
    nodes = [await connect(client, app, f"cn{i}") for i in range(10)]
    for i, w in enumerate(nodes):
        await w.req("node.register", {"node_id": f"cn{i}", "platform": "android", "commands": [{"name": "echo2", "timeout_ms": 1500}]})

    async def answer(i, w):
        inv = await w.until(lambda f: f.get("type") == "invoke")
        if i % 3 == 0:
            return  # 不回 → 超时
        await w.req("client.invoke.result", {"invoke_id": inv["id"], "ok": True, "result": {"i": i}})

    answers = [asyncio.create_task(answer(i, w)) for i, w in enumerate(nodes)]
    res = await asyncio.gather(*(app.nodes.invoke(f"cn{i}", "echo2", {}) for i in range(10)), return_exceptions=True)
    await asyncio.gather(*answers)
    for i, r in enumerate(res):
        if i % 3 == 0:
            assert isinstance(r, Exception) and "超时" in str(r)
        else:
            assert r == {"ok": True, "result": {"i": i}}
    assert not app.nodes._pending


async def test_node_offline_after_disconnect(client, app):
    w = await connect(client, app, "n3")
    await w.req("node.register", {"node_id": "n3", "platform": "macos", "commands": [{"name": "x"}]})
    assert app.nodes.online("n3")
    await w.ws.close()
    for _ in range(100):
        if not client.gw.conns:
            break
        await asyncio.sleep(0.02)
    assert not app.nodes.online("n3")
    assert not next(n for n in app.nodes.list() if n["node_id"] == "n3")["online"]


async def test_task_result_during_reply_keeps_turn_open(client, app, fake_llm):
    """定时任务结果插进正在回复的主聊天：不能发 turn_done（端上会提前结束“回复中”）；真正那轮结束时只发一次。"""
    slow_llm(fake_llm, 0.5)
    w = await connect(client, app)
    assert (await w.req("chat.stream", {"text": "慢慢回"}))["ok"]
    app.session_store.post_agent_message("main", "【任务】结果", meta={"job_id": "job_x", "source": "task"})
    await w.until(lambda f: f.get("event") == "bot_message")
    assert not [f for f in w.frames if f.get("event") == "delta.turn_done"]
    await w.until(lambda f: f.get("event") == "delta.turn_done")
    await asyncio.sleep(0.1)
    assert sum(1 for f in w.frames if f.get("event") == "delta.turn_done") == 1
    app.session_store.post_agent_message("main", "空闲时的结果", meta={"source": "task"})  # 空闲时照常发
    await w.until(lambda f: f.get("event") == "delta.turn_done" and f["payload"].get("source") == "task")


async def test_mass_replay_does_not_starve_other_connections(client, app, monkeypatch):
    """10 个连接各补推 5000 条：别的连接的请求要在补推中途就拿到回包，而不是等补推全部推完。
    按服务端已经补推了多少条判断，不看耗时（负载高时绝对时延不稳；core.status 首次还会去探测模型服务，所以用 sessions.list）。"""
    from pam.entry.gateway_conn import Conn

    other = await connect(client, app, "o")
    with app.db.write() as c:
        c.executemany("INSERT INTO events(origin_core,type,payload,ts) VALUES('local','x',?,?)", [(json.dumps({"i": i, "pad": "字" * 200}), time.time()) for i in range(5000)])
    # 每条连接补后 4990 条：加上连上时的在线事件仍在补推上限（replay_max=5000）内，超了就按落后太多走 reset、不补推
    last = app.bus.last_seq() - 4990
    pushed = {"n": 0}
    real_send = Conn.send

    async def counting(self, frame):
        # 只数 10 个补推连接（rp*）收到的：other 自己的 1 s 兜底轮询也会把这 5000 条直接写库的事件推给它，
        # 混进来总数就会超过 50000（daheng 32 并发时出现过 54945）
        if frame.get("event") == "x" and str(self.who.get("node_id") or "").startswith("rp"):
            pushed["n"] += 1
        return await real_send(self, frame)
    monkeypatch.setattr(Conn, "send", counting)
    rs = []
    for i in range(10):
        r = WS(await client.ws_connect("/v1/ws"))
        await r.send({"type": "hello", "stream_modes": ["v2"], "access_token": await token(app, f"rp{i}"), "last_seq": last})
        rs.append(r)
    await rs[0].until(lambda f: f.get("event") == "x", 60)  # 补推已经开始（等第一帧，不空转）
    before = pushed["n"]
    r = await other.req("sessions.list", timeout=60)
    assert r["ok"]
    during = pushed["n"] - before
    assert pushed["n"] < 10 * 5000, "补推都推完了才回包"
    assert during < 10 * 5000 // 2, f"等回包期间补推了 {during} 条（共 50000）：补推把别的连接饿住了"
