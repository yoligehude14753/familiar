# B8（vnc.html 零查询串令牌）：截图端点只认 Authorization: Bearer，两条 WebSocket（websockify / screencast）只认 auth.url_ticket 换来的
# 一次性 ?ticket=——票 60 秒、绑这一条路径与这台设备、最多换 8 次，地址里不再出现长期登录令牌。
#
# 全部打真网关（Gateway + aiohttp TestServer，同 test_gateway）：真是 POST /v1/auth/login 拿的令牌、真是 /v1/ws 上的 auth.url_ticket RPC、
# 真是路由里的 trust.bearer 判票，没有一处替身 HTTP mock。替身只有「上游」：websockify 那条用本地起的真 aiohttp WebSocket 回显服务顶替
# 远端 websockify 进程，screencast 那条用真的订阅者接口顶替 CDP 取帧（起真浏览器要 Xvfb + x11vnc，和 B8 的鉴权链不是一件事）。
from __future__ import annotations

import asyncio
from pathlib import Path
from urllib.parse import quote

import pytest
from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestServer

from pam.browser import get_manager
from pam.browser import manager as M
from pam.base import respath
from pam.identity import trust
from test_gateway import client, connect, login  # noqa: F401  复用网关 / 登录 / WS 连接夹具

TICKET_KEY = "ticket"


@pytest.fixture(autouse=True)
def _fresh_tickets():
    """票据表是模块级的：用例之间不串味（生产里一张票 60 秒、用完即删）。"""
    trust._URL_TICKETS.clear()
    yield
    trust._URL_TICKETS.clear()


class _Runtime:
    """最小运行时：B8 只关心鉴权链，画面内容由本地起的真上游给。"""

    display = None
    downloads: list = []  # noqa: RUF012  与真运行时同形状（只读用）
    vnc_password = None
    cast = None

    def __init__(self, ws_port: int | None = None):
        self.vnc_ws_port = ws_port

    @classmethod
    async def start(cls, task_id, root, state):
        return cls()

    async def close(self):
        pass


@pytest.fixture
async def upstream():
    """远端 websockify 的替身：本地真起一个 WebSocket 服务，收到什么原样回 echo:（不是 mock 掉被测的鉴权 / 转发链路）。"""

    async def echo(req):
        ws = web.WebSocketResponse(protocols=("binary",))
        await ws.prepare(req)
        async for msg in ws:
            if msg.type == WSMsgType.BINARY:
                await ws.send_bytes(b"echo:" + msg.data)
            elif msg.type == WSMsgType.TEXT:
                await ws.send_str("echo:" + msg.data)
        return ws

    a = web.Application()
    a.router.add_get("/", echo)
    srv = TestServer(a)
    await srv.start_server()
    yield srv.port
    await srv.close()


@pytest.fixture
async def mgr(app, monkeypatch):
    m = get_manager(app)
    m.interactive = True

    async def factory(task_id, root, state):
        return _Runtime()

    m.runtime_factory = factory
    # 这台 Mac 走 cast 模式、没有 Xvfb / x11vnc / websockify 栈；用例跨平台验的是鉴权链，画面能不能起由 browser_env 判定，不在这里判
    monkeypatch.setattr(M, "vnc_capable", lambda: (True, ""))
    yield m
    await m.shutdown()


async def _window(mgr, *, ws_port: int | None = None, cast=None):
    """真经理开一个手动窗口（browser.lease_new 的同一路径），拿到 task_id 与运行时。"""
    rec = await mgr.lease_new(title="B8 票据")
    tid = rec["browser_task_id"]
    e = mgr.entries[tid]
    assert e.runtime is not None
    e.runtime.vnc_ws_port = ws_port
    if cast is not None:
        e.runtime.cast = cast
    return tid, e


async def _ticket(client, token, path: str, node_id: str = "mac1") -> str:
    """照 vnc.html 的做法换票：/v1/ws 上真调 auth.url_ticket（查看页手里只有令牌和 attach 回的 ws_path）。"""
    w, ok = await connect(client, token, node_id=node_id)
    try:
        assert ok["type"] == "hello_ok", ok
        r = await w.req("auth.url_ticket", {"path": path})
    finally:
        await w.ws.close()
    assert r["ok"], r
    return r["result"][TICKET_KEY]


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# ---------- 截图：只认 Authorization: Bearer ----------
async def test_screenshot_bearer_ok_and_anonymous_401(client, app, mgr):
    tid, _ = await _window(mgr)
    d = mgr.screens_dir(tid)
    d.mkdir(parents=True, exist_ok=True)
    (d / "act_0001.jpg").write_bytes(b"\xff\xd8b8-shot")
    token = (await login(client, app))["access_token"]
    url = f"/v1/browser/screenshot?task={tid}&action=latest"

    r = await client.get(url, headers=_auth(token))
    assert r.status == 200 and await r.read() == b"\xff\xd8b8-shot"
    # 没头就是 401：地址里多带任何查询参数都换不来身份（vnc.html 起不再往这里拼令牌）
    assert (await client.get(url)).status == 401
    assert (await client.get(url + "&t=1700000000000")).status == 401
    # 票是绑路径的：给别的路径签的票不能拿来取截图
    other = await _ticket(client, token, f"/v1/browser/websockify?task={tid}")
    assert (await client.get(url + f"&{TICKET_KEY}={other}")).status == 401


# ---------- websockify：?ticket= ----------
async def test_websockify_ticket_auth(client, app, mgr, upstream):
    tid, _ = await _window(mgr, ws_port=upstream)
    info = mgr.attach(tid)  # 真 attach：ws_path 就是查看页拿去换票的那条路径
    assert info["available"] is True and info["ws_path"] == f"/v1/browser/websockify?task={tid}"
    assert TICKET_KEY in info["auth"], "attach 回的凭据口径要说票，不是查询串令牌"
    token = (await login(client, app))["access_token"]

    # 没有票（浏览器发 WS 也带不了 Authorization 头）：401
    assert (await client.get(info["ws_path"])).status == 401

    # 真票 → 101，字节原样往返（上游回显）
    tk = await _ticket(client, token, info["ws_path"])
    ws = await client.ws_connect(f"{info['ws_path']}&{TICKET_KEY}={tk}", protocols=("binary",))
    try:
        await ws.send_bytes(b"rfb")
        msg = await asyncio.wait_for(ws.receive(), 5)
        assert msg.type == WSMsgType.BINARY and msg.data == b"echo:rfb"
    finally:
        await ws.close()

    # 票绑的是路径本身，不带查询串（B8 真机 401 的根因）：签票地址上多几个参数照样能用
    tk2 = await _ticket(client, token, f"{info['ws_path']}&inline=1&v=7")
    ws = await client.ws_connect(f"{info['ws_path']}&{TICKET_KEY}={tk2}", protocols=("binary",))
    await ws.close()

    # 过期票：签发时 TTL 已经过了 → 握手 401
    with pytest.raises(Exception) as ei:  # aiohttp 在握手阶段就抛（WSServerHandshakeError）
        await client.ws_connect(f"{info['ws_path']}&{TICKET_KEY}={await _expired(client, token, info['ws_path'])}")
    assert getattr(ei.value, "status", None) == 401

    # 错路径的票（给截图端点签的）→ 401
    wrong = await _ticket(client, token, f"/v1/browser/screenshot?task={tid}")
    with pytest.raises(Exception) as ei:
        await client.ws_connect(f"{info['ws_path']}&{TICKET_KEY}={wrong}")
    assert getattr(ei.value, "status", None) == 401

    # 凭证过期 / 乱码票 → 401（不是 500，也不是放行）
    with pytest.raises(Exception) as ei:
        await client.ws_connect(f"{info['ws_path']}&{TICKET_KEY}=not-a-real-ticket")
    assert getattr(ei.value, "status", None) == 401


async def _expired(client, token, path: str) -> str:
    """签一张已经过期的票：TTL 拨成负数（票的有效期是签发时刻 + TTL，签发时就已经过期）。"""
    was = trust.URL_TICKET_TTL_S
    trust.URL_TICKET_TTL_S = -1.0
    try:
        return await _ticket(client, token, path)
    finally:
        trust.URL_TICKET_TTL_S = was


# ---------- screencast（本机核 CDP 画面流）：?ticket= ----------
class _Sub:
    """真订阅者接口（screencast.py 的 Sub 同形状）：按队列给帧，给完了挂住等关。"""

    def __init__(self, frames):
        self.frames = list(frames)
        self.closed = False
        self.ready = asyncio.Event()

    async def next(self):
        if self.frames:
            return self.frames.pop(0)
        if self.closed:
            return None
        await self.ready.wait()
        self.ready.clear()
        return None


class _Cast:
    """CDP 画面流的生产者替身：只实现网关用到的 subscribe / unsubscribe。"""

    def __init__(self, frames):
        self.frames = frames
        self.subs = []

    async def subscribe(self):
        s = _Sub(self.frames)
        self.subs.append(s)
        return s

    def unsubscribe(self, s):
        s.closed = True
        s.ready.set()


async def test_screencast_ticket_auth(client, app, mgr):
    cast = _Cast([(b"\xff\xd8frame-1", {"t": "meta", "w": 800, "h": 600, "url": "about:blank", "tab": "t1"})])
    tid, _ = await _window(mgr, cast=cast)
    info = mgr.attach(tid)
    assert info["available"] is True and info["protocol"] == "cdp-screencast"
    assert info["ws_path"] == f"/v1/browser/screencast?task={quote(tid, safe='')}"
    token = (await login(client, app))["access_token"]

    assert (await client.get(info["ws_path"])).status == 401

    tk = await _ticket(client, token, info["ws_path"])
    ws = await client.ws_connect(f"{info['ws_path']}&{TICKET_KEY}={tk}")
    try:
        meta = await asyncio.wait_for(ws.receive(), 5)
        assert meta.type == WSMsgType.TEXT and '"meta"' in meta.data
        frame = await asyncio.wait_for(ws.receive(), 5)
        assert frame.type == WSMsgType.BINARY and frame.data == b"\xff\xd8frame-1"
    finally:
        await ws.close()

    # 错路径 / 过期都不放行
    wrong = await _ticket(client, token, f"/v1/browser/websockify?task={tid}")
    with pytest.raises(Exception) as ei:
        await client.ws_connect(f"{info['ws_path']}&{TICKET_KEY}={wrong}")
    assert getattr(ei.value, "status", None) == 401
    with pytest.raises(Exception) as ei:
        await client.ws_connect(f"{info['ws_path']}&{TICKET_KEY}={await _expired(client, token, info['ws_path'])}")
    assert getattr(ei.value, "status", None) == 401


# ---------- 查看页源码：一处都不许把令牌拼进 URL ----------
def test_vnc_page_never_builds_token_into_url():
    """B8 的静态底线：vnc.html 里没有任何把登录令牌拼进查询串的代码；两条链路口径都在（Bearer / auth.url_ticket）。"""
    src = Path(respath.pkg_file("browser", "vnc.html")).read_text(encoding="utf-8")
    assert "access_token=" not in src, "vnc.html 还在往 URL 里拼查询串令牌"
    assert 'headers: { Authorization: "Bearer " + token }' in src
    assert 'rpc("auth.url_ticket", { path: a.ws_path })' in src
    assert "&ticket=${encodeURIComponent(tk.ticket)}" in src
    # 老客户端的查询串令牌只读一次就抹掉
    assert "history.replaceState" in src
