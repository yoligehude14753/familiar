# 本机核 CDP 画面流（browser/screencast.py、cast_http.py、install.py，runtime cast 模式）：模式选择、keysym 映射、地址栏规范化、
# 跳帧背压与 ack 节流、manager 记录 / attach、/v1/browser/screencast 鉴权与「没接管只能看」、selfcheck cast 分支（含 Windows 版本目录）、
# 后台装 Chromium 的状态文件；Mac 上（或 PAM_BROWSER_LIVE=1）再用真 Chromium 跑一遍：拿帧 → 接管点击 → 页面变化 → 键盘 → 复制 → 新标签页跟随。
import asyncio
import json
import os
import sys

import pytest

from test_gateway import client, login  # noqa: F401  复用网关 fixture
from pam.browser import get_manager
from pam.browser import install as inst
from pam.browser import runtime as rtm
from pam.browser import screencast as sc
from pam.browser import selfcheck as chk
from pam.browser.lease import BrowserTask
from pam.browser.manager import Entry


# ---------- 纯函数 ----------
def test_resolve_mode_per_platform(monkeypatch):
    monkeypatch.setattr(rtm, "MODE", "auto")
    monkeypatch.setattr(rtm.shutil, "which", lambda b: None)
    for plat, want in (("darwin", "cast"), ("win32", "cast"), ("linux", "headless"), ("freebsd14", "headless")):
        monkeypatch.setattr(rtm.sys, "platform", plat)
        assert rtm.resolve_mode() == want, plat
    monkeypatch.setattr(rtm.shutil, "which", lambda b: f"/usr/bin/{b}")
    monkeypatch.setattr(rtm.sys, "platform", "linux")
    assert rtm.resolve_mode() == "xvfb"  # Linux 服务器照旧 noVNC
    monkeypatch.setattr(rtm, "MODE", "cast")
    assert rtm.resolve_mode() == "cast" and rtm.live_capable() == (True, "")
    monkeypatch.setattr(rtm, "MODE", "headless")
    assert rtm.live_capable()[0] is False


def test_cast_user_agent_drops_headless():
    ua = rtm.cast_user_agent("156.0.8078.4", "darwin")
    assert "Headless" not in ua and "Chrome/156.0.0.0" in ua and "Macintosh" in ua
    assert "Windows NT 10.0" in rtm.cast_user_agent("156.1", "win32")


def test_keysym_key():
    k = sc.keysym_key
    assert k(ord("a")) == "a" and k(ord("A")) == "A" and k(0x20) == "Space" and k(0xff0d) == "Enter" and k(0xff08) == "Backspace"
    assert k(0xffbe) == "F1" and k(0xffc9) == "F12" and k(0xff51) == "ArrowLeft" and k(0xffe1) == "Shift"
    assert k(0x01004e2d) == "中" and k(0xe9) == "é" and k(0x12345) is None
    assert k(0xffe3, mac_host=True) == "Meta" and k(0xffe3, mac_host=False) == "Control"  # Mac 上的 Chromium：Ctrl 组合当 ⌘
    assert k(0xffeb, mac_host=False) == "Meta"


def test_nav_url():
    assert sc.nav_url("example.com") == "https://example.com"
    assert sc.nav_url("localhost:3000/x") == "http://localhost:3000/x" and sc.nav_url("192.168.1.5:8080") == "http://192.168.1.5:8080"
    assert sc.nav_url("HTTP://a.b/c") == "HTTP://a.b/c"
    assert sc.nav_url("a.example.com:8443") == "https://a.example.com:8443"
    for bad in ("", "javascript:alert(1)", "javascript:1", "file:///etc/passwd", "data:text/html,x", "a b"):
        assert sc.nav_url(bad) is None, bad


# ---------- 假 CDP / 页面 ----------
class FakeCDP:
    def __init__(self):
        self.sent, self.handlers, self.detached = [], {}, False

    def on(self, ev, fn):
        self.handlers[ev] = fn

    async def send(self, method, params=None):
        self.sent.append((method, params))

    async def detach(self):
        self.detached = True


class FakeCtx:
    def __init__(self):
        self.pages, self.cdps = [], []

    async def new_cdp_session(self, page):
        c = FakeCDP()
        self.cdps.append(c)
        return c


class FakePage:
    def __init__(self, ctx, url="https://a.test/"):
        self.context, self.url, self.closed, self.viewport_size = ctx, url, False, {"width": 1000, "height": 500}
        ctx.pages.append(self)
        self.calls = []
        page = self

        class M:
            async def move(self, x, y):
                page.calls.append(("move", round(x), round(y)))

            async def down(self, **kw):
                page.calls.append(("down", kw))

            async def up(self, **kw):
                page.calls.append(("up", kw))

            async def wheel(self, dx, dy):
                page.calls.append(("wheel", dx, dy))

        class K:
            async def down(self, k):
                if len(k) == 1 and ord(k) > 127:
                    raise ValueError("Unknown key")
                page.calls.append(("kdown", k))

            async def up(self, k):
                page.calls.append(("kup", k))

            async def press(self, k):
                page.calls.append(("press", k))

            async def insert_text(self, t):
                page.calls.append(("text", t))

        self.mouse, self.keyboard = M(), K()

    def is_closed(self):
        return self.closed

    async def goto(self, url, **kw):
        self.calls.append(("goto", url))


class FakeRT:
    def __init__(self):
        self.context = FakeCtx()
        p = FakePage(self.context)
        self.tabs, self.active, self.viewport = {"t1": p}, "t1", {"width": 1000, "height": 500}


def frame_ev(n=1):
    import base64

    return {"data": base64.b64encode(b"\xff\xd8jpeg%d" % n).decode(), "sessionId": n, "metadata": {"deviceWidth": 1000, "deviceHeight": 500}}


async def test_frames_fanout_latest_only_and_ack_throttle(monkeypatch):
    monkeypatch.setattr(sc, "MIN_INTERVAL_S", 0.05)
    rt = FakeRT()
    cast = sc.Screencast(rt)
    a = await cast.subscribe()
    cdp = rt.context.cdps[0]
    assert cdp.sent[0][0] == "Page.startScreencast" and cdp.sent[0][1]["maxWidth"] == 1000
    on = cdp.handlers["Page.screencastFrame"]
    for i in range(1, 4):
        on(frame_ev(i))
    data, meta = await a.next()
    assert data == b"\xff\xd8jpeg3" and meta == {"t": "meta", "w": 1000, "h": 500, "url": "https://a.test/", "tab": "t1"}  # 慢查看器只拿最新一帧
    b = await cast.subscribe()
    assert (await asyncio.wait_for(b.next(), 1))[0] == b"\xff\xd8jpeg3"  # 新查看器立刻拿到最后一帧
    await asyncio.sleep(0.2)
    acks = [p["sessionId"] for m, p in cdp.sent if m == "Page.screencastFrameAck"]
    assert sorted(acks) == [1, 2, 3]
    cast.unsubscribe(a)
    cast.unsubscribe(b)
    await asyncio.sleep(0.05)
    assert ("Page.stopScreencast", None) in cdp.sent and cdp.detached and cast.page is None


async def test_follow_active_tab_and_user_popups():
    rt = FakeRT()
    cast = sc.Screencast(rt)
    s = await cast.subscribe()
    first = cast.page
    p2 = FakePage(rt.context, "https://b.test/")
    await cast.retarget()
    assert cast.page is first  # agent 控制时不抢它开的页面（act 自己登记）
    controls = True
    cast.user_controls = lambda: controls
    await cast.retarget()
    assert cast.page is p2 and rt.active == "t2" and rt.tabs["t2"] is p2  # 用户控制中网页新开的标签页：登记并切过去
    old = rt.context.cdps[0]
    old.handlers["Page.screencastFrame"](frame_ev(9))  # 旧页面的迟到帧丢掉
    assert cast.last is None
    p2.closed = True
    await cast.retarget()
    assert cast.page is first and rt.active == "t1"
    cast.unsubscribe(s)
    await cast.close()


async def test_input_dispatch():
    rt = FakeRT()
    cast = sc.Screencast(rt)
    await cast.subscribe()
    p = cast.page
    await cast.input({"t": "mouse", "e": "down", "x": 0.5, "y": 0.5, "button": 2, "clicks": 2})
    await cast.input({"t": "mouse", "e": "up", "x": 2, "y": -1, "button": 0})
    await cast.input({"t": "wheel", "x": 0.1, "y": 0.1, "dx": 0, "dy": 120})
    await cast.input({"t": "key", "keysym": 0xff0d})
    await cast.input({"t": "key", "keysym": ord("x"), "down": True})
    await cast.input({"t": "key", "keysym": ord("x"), "down": False})
    await cast.input({"t": "key", "keysym": 0x01004e2d, "down": True})  # 美式布局没有的字：直接上屏
    await cast.input({"t": "text", "text": "你好"})
    assert await cast.input({"t": "nav", "kind": "goto", "url": "javascript:1"}) == {"t": "error", "code": "bad_url", "detail": "只能打开 http(s) 网址"}
    await cast.input({"t": "nav", "kind": "goto", "url": "example.com"})
    assert p.calls == [("move", 500, 250), ("down", {"button": "right", "click_count": 2}), ("move", 1000, 0), ("up", {"button": "left", "click_count": 1}),
                       ("move", 100, 50), ("wheel", 0.0, 120.0), ("press", "Enter"), ("kdown", "x"), ("kup", "x"), ("text", "中"), ("text", "你好"),
                       ("goto", "https://example.com")]


# ---------- manager / HTTP ----------
class CastRT:
    """manager 视角的 cast 运行时：只要 cast / stream_protocol / downloads。"""

    def __init__(self):
        self.cast = Cast()
        self.downloads, self.vnc_ws_port, self.display, self.clipboard_capable = [], None, None, True
        self.stream_protocol = "cdp-screencast"

    def tab_snapshot(self):
        return []

    async def close(self):
        pass

    async def save_state(self, path):
        pass


class Cast:
    def __init__(self):
        self.subs, self.inputs = [], []

    async def subscribe(self):
        s = sc.Sub()
        self.subs.append(s)
        return s

    def unsubscribe(self, s):
        self.subs.remove(s)

    async def input(self, m):
        self.inputs.append(m)
        return {"t": "error", "code": "nav_failed", "detail": "x"} if m.get("t") == "nav" else None


def entry(app, monkeypatch):
    monkeypatch.setattr(rtm, "MODE", "cast")
    mgr = get_manager(app)
    mgr.interactive = True
    t = BrowserTask(task_id="browser-task:00000000-0000-0000-0000-0000000000c5", session_id="main", title="cast", owner_kind="user")
    e = Entry(task=t, parent_session_id="main", origin="user", runtime=CastRT())
    mgr.entries[t.task_id] = e
    return mgr, e


async def test_record_and_attach_cast(app, monkeypatch):
    mgr, e = entry(app, monkeypatch)
    r = mgr.record(e)
    assert r["vnc_available"] is True and r["stream_protocol"] == "cdp-screencast" and r["takeover_allowed"] is True
    assert mgr.context()["vnc_available"] is True
    a = mgr.attach(e.task.task_id)
    assert a["available"] and a["protocol"] == "cdp-screencast" and a["ws_path"].startswith("/v1/browser/screencast?task=browser-task%3A")
    assert a["upstream"] is None and a["view_only"] is True
    monkeypatch.setattr(rtm, "MODE", "headless")
    assert mgr.record(e)["vnc_available"] is False and mgr.record(e)["stream_protocol"] is None


async def test_screencast_ws_auth_viewonly_and_input(client, app, monkeypatch):  # noqa: F811
    mgr, e = entry(app, monkeypatch)
    tid = e.task.task_id
    assert (await client.get(f"/v1/browser/screencast?task={tid}")).status == 401
    tok = (await login(client, app))["access_token"]
    assert (await client.get(f"/v1/browser/screencast?task=browser-task:nope&access_token={tok}")).status == 404
    js = await client.get("/v1/browser/cast.js")
    assert js.status == 200 and "class CastViewer" in await js.text()
    ws = await client.ws_connect(f"/v1/browser/screencast?task={tid}&access_token={tok}")
    for _ in range(50):
        if e.runtime.cast.subs:
            break
        await asyncio.sleep(0.02)
    sub = e.runtime.cast.subs[0]
    sub.put((b"\xff\xd8one", {"t": "meta", "w": 800, "h": 600, "url": "u", "tab": "t1"}))
    m1 = await ws.receive(timeout=5)
    m2 = await ws.receive(timeout=5)
    assert json.loads(m1.data)["w"] == 800 and m2.data == b"\xff\xd8one"
    sub.put((b"\xff\xd8two", {"t": "meta", "w": 800, "h": 600, "url": "u", "tab": "t1"}))
    assert (await ws.receive(timeout=5)).data == b"\xff\xd8two"  # meta 没变不重发
    await ws.send_str(json.dumps({"t": "mouse", "e": "down", "x": 0.5, "y": 0.5}))
    assert json.loads((await ws.receive(timeout=5)).data)["code"] == "view_only"
    assert e.runtime.cast.inputs == []
    await mgr.takeover(tid)
    await ws.send_str(json.dumps({"t": "mouse", "e": "down", "x": 0.5, "y": 0.5}))
    await ws.send_str(json.dumps({"t": "nav", "kind": "reload"}))
    assert json.loads((await ws.receive(timeout=5)).data)["code"] == "nav_failed"
    assert [m["t"] for m in e.runtime.cast.inputs] == ["mouse", "nav"]
    await ws.close()
    for _ in range(50):
        if not e.runtime.cast.subs:
            break
        await asyncio.sleep(0.02)
    assert e.runtime.cast.subs == []
    mgr.entries.pop(tid)


def test_tunnel_allows_screencast_ws():
    from pam.mesh import tunnel

    assert "/v1/browser/screencast" in tunnel.WS_PATHS and "/v1/browser/screencast" in tunnel.DENY


# ---------- selfcheck ----------
@pytest.fixture
def mac(monkeypatch, tmp_path):
    monkeypatch.setattr(rtm, "MODE", "auto")
    monkeypatch.setattr(chk.sys, "platform", "darwin")
    monkeypatch.setattr(chk.shutil, "which", lambda b: None)  # 没有 Xvfb 三件套
    exe = tmp_path / "chrome"
    exe.write_text("#!/bin/sh\necho 'Chromium 156.0.8078.4'\n")
    exe.chmod(0o755)

    async def path():
        return str(exe)

    monkeypatch.setattr(chk, "chromium_path", path)
    return exe


async def test_selfcheck_cast_ok(mac, tmp_path):
    r = await chk.selfcheck(tmp_path)
    assert r["status"] == "ok" and r["reason"].startswith("本机画面流（CDP）") and "156.0.8078.4" in r["reason"]


async def test_selfcheck_cast_installing_and_missing(mac, tmp_path):
    (tmp_path / chk.STATUS_FILE).write_text("installing")
    assert (await chk.selfcheck(tmp_path))["status"] == "unverified"
    (tmp_path / chk.STATUS_FILE).write_text("done")
    mac.unlink()
    assert await chk.selfcheck(tmp_path) == {"status": "failed", "reason": "缺少 Chromium", "checked_ms": pytest.approx(0, abs=1000)}


async def test_selfcheck_windows_reads_version_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(rtm, "MODE", "auto")
    monkeypatch.setattr(chk.sys, "platform", "win32")
    d = tmp_path / "chrome-win"
    (d / "156.0.8078.4").mkdir(parents=True)
    (d / "locales").mkdir()
    exe = d / "chrome.exe"
    exe.write_bytes(b"MZ")

    async def path():
        return str(exe)

    monkeypatch.setattr(chk, "chromium_path", path)
    r = await chk.selfcheck(tmp_path)
    assert r["status"] == "ok" and "156.0.8078.4" in r["reason"]
    (d / "156.0.8078.4").rmdir()
    assert (await chk.selfcheck(tmp_path))["status"] == "failed"


async def test_selfcheck_explicit_headless_on_mac(monkeypatch, tmp_path):
    monkeypatch.setattr(rtm, "MODE", "headless")
    monkeypatch.setattr(chk.sys, "platform", "darwin")
    r = await chk.selfcheck(tmp_path)
    assert r["status"] == "unverified" and "headless" in r["reason"]


# ---------- 后台装 Chromium ----------
async def test_autoinstall(monkeypatch, tmp_path):
    monkeypatch.setattr(rtm, "MODE", "cast")
    have = {"v": False}

    async def present():
        return have["v"]

    monkeypatch.setattr(inst, "_present", present)
    monkeypatch.setattr(inst, "plan", lambda env: [])  # 下载那段在 test_browser_install.py
    status = tmp_path / chk.STATUS_FILE
    ok = [sys.executable, "-c", "print('downloading'); print('done')"]
    # 失败：退出码非 0 → failed:<最后一行>
    assert await inst.autoinstall(tmp_path, argv=[sys.executable, "-c", "import sys; print('net down'); sys.exit(3)"]) == "failed"
    assert status.read_text().startswith("failed:下载 Chromium 失败（net down）")
    # 成功：装完 Chromium 在了 → done
    orig = inst._present
    calls = {"n": 0}

    async def flip():
        calls["n"] += 1
        return calls["n"] > 1  # 第一次（装之前）没有，装完有

    monkeypatch.setattr(inst, "_present", flip)
    assert await inst.autoinstall(tmp_path, argv=ok) == "done" and status.read_text().strip() == "done"
    monkeypatch.setattr(inst, "_present", orig)
    # 已经有了：present；之前失败的状态改成 done
    status.write_text("failed:x")
    monkeypatch.setattr(inst, "_present", present)
    have["v"] = True
    assert await inst.autoinstall(tmp_path) == "present" and status.read_text().strip() == "done"
    # 超时
    have["v"] = False
    assert await inst.autoinstall(tmp_path, argv=[sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.5) == "failed"
    assert "超过" in status.read_text()
    # Linux 服务器 / 关掉：跳过
    monkeypatch.setattr(rtm, "MODE", "xvfb")
    assert await inst.autoinstall(tmp_path) == "skipped"
    monkeypatch.setattr(rtm, "MODE", "cast")
    monkeypatch.setenv("PAM_BROWSER_AUTOINSTALL", "0")
    assert await inst.autoinstall(tmp_path) == "skipped"


# ---------- 真 Chromium（Mac 本机，或 PAM_BROWSER_LIVE=1） ----------
def _have_chromium() -> bool:
    try:
        exe = asyncio.run(chk.chromium_path())
        return bool(exe) and os.path.isfile(exe)
    except Exception:  # noqa: BLE001
        return False


LIVE = (sys.platform == "darwin" or os.environ.get("PAM_BROWSER_LIVE") == "1") and os.environ.get("PAM_BROWSER_LIVE") != "0"
PAGE = ("<title>cast</title><body style='margin:0'><button id=b style='position:absolute;left:100px;top:100px;width:200px;height:80px' "
        "onclick=\"document.title='clicked';document.body.style.background='#c33'\">hit</button><input id=i style='position:absolute;left:100px;top:300px'>"
        "<a id=pop href='about:blank#popup' target=_blank style='position:absolute;left:100px;top:400px'>popup</a></body>")


@pytest.mark.skipif(not LIVE or not _have_chromium(), reason="真 Chromium 画面流只在 Mac 本机或 PAM_BROWSER_LIVE=1 跑")
async def test_live_cast_frames_takeover_click(tmp_path, monkeypatch):
    monkeypatch.setattr(rtm, "MODE", "cast")
    rt = await asyncio.wait_for(rtm.BrowserRuntime.start("browser-task:cast-live", tmp_path / "bt", None), 180)
    try:
        assert rt.stream_protocol == "cdp-screencast" and rt.clipboard_capable
        page = rt.page(None)
        assert "HeadlessChrome" not in await page.evaluate("navigator.userAgent")
        await page.set_content(PAGE)
        sub = await rt.cast.subscribe()

        async def frame_of(w, h, timeout=60):
            end = asyncio.get_running_loop().time() + timeout
            while True:  # 第一帧可能还是窗口扣掉假标签栏的高度，窗口加大后就是整个视口
                data, meta = await asyncio.wait_for(sub.next(), max(0.1, end - asyncio.get_running_loop().time()))
                if (meta["w"], meta["h"]) == (w, h):
                    return data, meta

        data, meta = await frame_of(1280, 800)
        assert data[:2] == b"\xff\xd8"
        controls = {"v": True}
        rt.cast.user_controls = lambda: controls["v"]
        # 接管点击：按钮中心 (200, 140) / 视口 1280×800
        await rt.cast.input({"t": "mouse", "e": "down", "x": 200 / 1280, "y": 140 / 800, "button": 0, "clicks": 1})
        await rt.cast.input({"t": "mouse", "e": "up", "x": 200 / 1280, "y": 140 / 800, "button": 0, "clicks": 1})
        assert await page.title() == "clicked"
        f2, _ = await asyncio.wait_for(sub.next(), 30)  # 页面变了有新帧
        assert f2[:2] == b"\xff\xd8"
        # 键盘：点输入框，keysym 打字 + 中文上屏
        await rt.cast.input({"t": "mouse", "e": "down", "x": 150 / 1280, "y": 310 / 800, "button": 0})
        await rt.cast.input({"t": "mouse", "e": "up", "x": 150 / 1280, "y": 310 / 800, "button": 0})
        for ch in "hi":
            await rt.cast.input({"t": "key", "keysym": ord(ch)})
        await rt.insert_text("你好")
        assert await page.eval_on_selector("#i", "e => e.value") == "hi你好"
        # 复制：选中输入框文字后读剪贴板
        await page.eval_on_selector("#i", "e => e.select()")
        assert await rt.clipboard_read() == "hi你好"
        await rt.clipboard_write("x")  # 尽力写，不抛
        # 用户控制中点 target=_blank：新标签页登记并跟过去
        await rt.cast.input({"t": "mouse", "e": "down", "x": 120 / 1280, "y": 408 / 800, "button": 0})
        await rt.cast.input({"t": "mouse", "e": "up", "x": 120 / 1280, "y": 408 / 800, "button": 0})
        for _ in range(40):
            await rt.cast.retarget()
            if len(rt.tabs) == 2:
                break
            await asyncio.sleep(0.25)
        assert len(rt.tabs) == 2 and rt.cast.page is rt.tabs[rt.active] and rt.active != "t1"
        # 视口跟随查看器（手机竖屏）
        assert await rt.resize(390, 844) == (500, 1082)
        assert rt.viewport == {"width": 500, "height": 1082}
        await rt.cast.retarget()
        data, _ = await frame_of(500, 1082)
        from PIL import Image
        import io
        assert Image.open(io.BytesIO(data)).size == (500, 1082)
        rt.cast.unsubscribe(sub)
    finally:
        await rt.close()
