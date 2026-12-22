# 本机核画面流（cast 模式，Mac / Windows 没有 Xvfb + x11vnc）：CDP Page.startScreencast 把当前标签页的 JPEG 帧推给查看器，
# 接管时查看器发来的鼠标、键盘、滚轮、导航经 Playwright（CDP Input.dispatch*）打到同一个标签页。
# 背压：每个订阅者只留最新一帧，慢的查看器跳帧，不攒队列；Chromium 的帧按 MIN_INTERVAL_S 节流 ack（ack 了才发下一帧）；没有订阅者时停流。
# 跟随标签页：agent 控制时画面跟 rt.active；用户控制时网页新开的标签页（target=_blank / window.open）登记进 rt.tabs 并切过去。
# 用法：sub = await rt.cast.subscribe(); frame = await sub.next(); await rt.cast.input({...}); rt.cast.unsubscribe(sub)
from __future__ import annotations

import asyncio
import base64
import logging
import re
import sys
import uuid
from typing import TYPE_CHECKING, Any, Callable

from ..jobs import bg

if TYPE_CHECKING:
    from .runtime import BrowserRuntime

log = logging.getLogger("pam.browser.cast")
QUALITY = 70
MIN_INTERVAL_S = 1 / 15  # 最多约 15 帧 / 秒
FOLLOW_S = 0.5  # 多久核对一次画面该跟哪个标签页
MAX_SIDE = 2560
BUTTONS = {0: "left", 1: "middle", 2: "right"}
NAV = ("back", "forward", "reload", "goto")

# X11 keysym → Playwright 键名（noVNC Keyboard 发的就是 keysym；vnc.html 的组合键、粘贴退回也走 keysym）
_KEYSYMS = {
    0xff08: "Backspace", 0xff09: "Tab", 0xff0d: "Enter", 0xff8d: "Enter", 0xff1b: "Escape", 0xffff: "Delete", 0xff63: "Insert",
    0xff50: "Home", 0xff51: "ArrowLeft", 0xff52: "ArrowUp", 0xff53: "ArrowRight", 0xff54: "ArrowDown",
    0xff55: "PageUp", 0xff56: "PageDown", 0xff57: "End", 0x20: "Space",
    0xffe1: "Shift", 0xffe2: "Shift", 0xffe3: "Control", 0xffe4: "Control", 0xffe5: "CapsLock",
    0xffe7: "Meta", 0xffe8: "Meta", 0xffeb: "Meta", 0xffec: "Meta", 0xffe9: "Alt", 0xffea: "Alt", 0xfe03: "Alt",
    **{0xffbe + i: f"F{i + 1}" for i in range(12)},
    **{0xffb0 + i: str(i) for i in range(10)},
}


def keysym_key(keysym: int, mac_host: bool | None = None) -> str | None:
    """keysym → Playwright 键名；认不出返回 None。mac_host：Chromium 跑在 Mac 上时 Control 当 ⌘
    （查看器端的 Ctrl+A / Ctrl+Z / vnc.html 把 ⌘ 组合转成的 Ctrl 组合，在 Mac 的 Chromium 里要 ⌘ 才生效）。"""
    mac_host = sys.platform == "darwin" if mac_host is None else mac_host
    k = _KEYSYMS.get(keysym)
    if k:
        return "Meta" if mac_host and k == "Control" else k
    if 0x21 <= keysym <= 0x7e or 0xa0 <= keysym <= 0xff:
        return chr(keysym)
    if 0x01000100 <= keysym <= 0x0110ffff:  # Unicode keysym
        return chr(keysym - 0x01000000)
    return None


def nav_url(url: str) -> str | None:
    """地址栏输入 → http(s) 地址；没写协议补 https://，其余协议（file:、javascript:…）拒绝。"""
    u = (url or "").strip()
    if not u or any(c.isspace() for c in u):
        return None
    if re.match(r"^https?://", u, re.I):
        return u
    if re.match(r"^[a-z][a-z0-9+.-]*:", u, re.I) and not re.match(r"^(localhost|[\w-]+(\.[\w-]+)+):\d+(/|$)", u, re.I):
        return None
    local = re.match(r"^(localhost|\d{1,3}(\.\d{1,3}){3})(:\d+)?(/|$)", u, re.I)  # 本机 / 局域网 IP 多半没有证书，所以补 http://；云浏览器开了 via_egress 时这类内网地址会被 egress_relay 的出口闸挡掉（只补协议、不代表放行）
    return ("http://" if local else "https://") + u


def jpeg_size(data: bytes) -> tuple[int, int] | None:
    """JPEG 自己的宽高（读 SOF 段）；不是能解析的 JPEG 返回 None。
    窗口加大后的头一两帧，CDP 元数据已报新尺寸、图像还是旧尺寸（负载下实测 1280×800 对 1280×713），尺寸以图像为准。"""
    if data[:2] != b"\xff\xd8":
        return None
    i, n = 2, len(data)
    while i + 4 <= n:
        if data[i] != 0xFF:
            return None
        m = data[i + 1]
        if m == 0xFF:  # 填充字节
            i += 1
            continue
        if m in (0x01, 0xD8) or 0xD0 <= m <= 0xD7:  # 无长度的标记
            i += 2
            continue
        if m in (0xD9, 0xDA):  # 到图像结束 / 扫描数据还没见到 SOF
            return None
        if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
            if i + 9 > n:
                return None
            h, w = int.from_bytes(data[i + 5:i + 7], "big"), int.from_bytes(data[i + 7:i + 9], "big")
            return (w, h) if w and h else None
        i += 2 + int.from_bytes(data[i + 2:i + 4], "big")
    return None


class Sub:
    """一个查看器：只留最新一帧。"""

    def __init__(self) -> None:
        self.frame: tuple[bytes, dict] | None = None
        self.ready = asyncio.Event()
        self.closed = False

    def put(self, frame: tuple[bytes, dict]) -> None:
        self.frame = frame  # 没取走的旧帧直接覆盖：背压 = 跳帧
        self.ready.set()

    async def next(self) -> tuple[bytes, dict] | None:
        await self.ready.wait()
        self.ready.clear()
        if self.closed:
            return None
        f, self.frame = self.frame, None
        return f


class Screencast:
    def __init__(self, rt: "BrowserRuntime"):
        self.rt = rt
        self.subs: set[Sub] = set()
        self.page = None
        self.cdp = None
        self.last: tuple[bytes, dict] | None = None
        self.user_controls: Callable[[], bool] = lambda: False  # manager 挂上：用户在控制时才跟随网页新开的标签页
        self._follow: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self._last_ack = 0.0
        self._gen = 0
        self._fitted = False
        self._opts: dict = {}  # 当前画面流的 startScreencast 参数，_grow 原地重开时复用

    # ---------- 订阅 ----------
    async def subscribe(self) -> Sub:
        s = Sub()
        self.subs.add(s)
        if self.last:
            s.put(self.last)
        await self.retarget()
        if self._follow is None or self._follow.done():
            self._follow = asyncio.ensure_future(self._follow_loop())
        return s

    def unsubscribe(self, s: Sub) -> None:
        s.closed = True
        s.ready.set()
        self.subs.discard(s)
        if not self.subs:
            bg.spawn(self.stop(), name="browser.screencast.stop")

    async def _follow_loop(self) -> None:
        try:
            while self.subs:
                await asyncio.sleep(FOLLOW_S)
                try:
                    await self.retarget()
                except Exception as ex:  # noqa: BLE001  运行时正在关
                    log.debug("cast retarget: %r", ex)
        finally:
            self._follow = None

    def target_page(self):
        """画面该显示哪个标签页：用户控制中网页新开的页面先登记成 tab 再切过去；其余跟 rt.active。"""
        rt = self.rt
        if rt.context is None:
            return None
        if self.user_controls():
            known = set(map(id, rt.tabs.values()))
            for pg in rt.context.pages:
                if not pg.is_closed() and id(pg) not in known:
                    tid = f"t{len(rt.tabs) + 1}"
                    while tid in rt.tabs:
                        tid = f"t{uuid.uuid4().hex[:4]}"
                    rt.tabs[tid] = pg
                    rt.active = tid
        for tid in [t for t, p in rt.tabs.items() if p.is_closed()]:
            rt.tabs.pop(tid, None)
            if rt.active == tid:
                rt.active = next(iter(rt.tabs), None)
        return rt.tabs.get(rt.active) if rt.active else None

    async def retarget(self) -> None:
        async with self._lock:
            page = self.target_page() if self.subs else None
            if page is self.page:
                return
            await self._stop_locked()
            if page is None:
                return
            self._gen += 1
            gen = self._gen
            cdp = await page.context.new_cdp_session(page)
            cdp.on("Page.screencastFrame", lambda ev: self._on_frame(gen, ev))
            vp = page.viewport_size or self.rt.viewport
            opts = {"format": "jpeg", "quality": QUALITY,
                    "maxWidth": min(MAX_SIDE, int(vp["width"])), "maxHeight": min(MAX_SIDE, int(vp["height"]))}
            # 先登记再开流：startScreencast 返回前第一帧就可能到，_on_frame / _grow 要看到这一路的页面和 CDP 会话
            self.page, self.cdp, self.last, self._fitted, self._opts = page, cdp, None, False, opts
            try:
                await cdp.send("Page.startScreencast", opts)
            except Exception:
                if gen == self._gen:  # 没开成：清掉登记，下次 retarget 还会重试
                    self.page, self.cdp = None, None
                raise

    async def stop(self) -> None:
        async with self._lock:
            if not self.subs:
                await self._stop_locked()

    async def restart(self) -> None:
        """视口尺寸变了：停掉再按新尺寸开（没人看就只停）。"""
        async with self._lock:
            await self._stop_locked()
        await self.retarget()

    async def _stop_locked(self) -> None:
        cdp, self.cdp, self.page = self.cdp, None, None
        self._gen += 1
        if cdp is None:
            return
        try:
            await cdp.send("Page.stopScreencast")
            await cdp.detach()
        except Exception as ex:  # noqa: BLE001  页面已关
            log.debug("cast stop: %r", ex)

    async def close(self) -> None:
        for s in list(self.subs):
            s.closed = True
            s.ready.set()
        self.subs.clear()
        if self._follow:
            self._follow.cancel()
        await self.stop()

    # ---------- 帧 ----------
    def _on_frame(self, gen: int, ev: dict) -> None:
        if gen != self._gen:
            return
        md = ev.get("metadata") or {}
        page = self.page
        vp = (page.viewport_size if page else None) or self.rt.viewport
        dw, dh = vp["width"] - int(md.get("deviceWidth") or vp["width"]), vp["height"] - int(md.get("deviceHeight") or vp["height"])
        if not self._fitted and (dw > 1 or dh > 1):
            self._fitted = True
            bg.spawn(self._grow(gen, dw, dh), name="browser.screencast.grow")
        try:
            data = base64.b64decode(ev["data"])
        except Exception:  # noqa: BLE001
            return
        w, h = jpeg_size(data) or (md.get("deviceWidth"), md.get("deviceHeight"))
        meta = {"t": "meta", "w": w, "h": h, "url": page.url if page else "", "tab": self.rt.active}
        self.last = (data, meta)
        for s in list(self.subs):
            s.put(self.last)
        bg.spawn(self._ack(gen, ev.get("sessionId")), name="browser.screencast.ack")

    async def _grow(self, gen: int, dw: int, dh: int) -> None:
        """新 headless 的窗口按有头算，会扣掉一截假的标签栏 / 地址栏（实测 87 px），画面流只截到窗口内的部分：
        窗口加大差的那么多，帧就和 Playwright 的视口一样大。"""
        try:
            w = await self.cdp.send("Browser.getWindowForTarget")
            b = w["bounds"]
            if gen == self._gen:
                await self.cdp.send("Browser.setWindowBounds", {"windowId": w["windowId"], "bounds": {
                    "width": int(b["width"]) + max(0, dw), "height": int(b["height"]) + max(0, dh)}})
                # 静态页面窗口变大后不重绘，Chromium 就不再发帧（负载下实测 60 s 一帧不来，查看器停在矮一截的画面上）：
                # 原地重开画面流，startScreencast 会立刻按新窗口出一帧
                if gen == self._gen and self.cdp is not None:
                    await self.cdp.send("Page.stopScreencast")
                    await self.cdp.send("Page.startScreencast", self._opts)
        except Exception as ex:  # noqa: BLE001
            log.debug("cast grow window: %r", ex)

    async def _ack(self, gen: int, sid: Any) -> None:
        loop = asyncio.get_running_loop()
        wait = self._last_ack + MIN_INTERVAL_S - loop.time()
        if wait > 0:
            await asyncio.sleep(wait)
        self._last_ack = loop.time()
        if gen != self._gen or self.cdp is None:
            return
        try:
            await self.cdp.send("Page.screencastFrameAck", {"sessionId": sid})
        except Exception as ex:  # noqa: BLE001
            log.debug("cast ack: %r", ex)

    # ---------- 输入（调用方已确认用户在控制） ----------
    async def input(self, m: dict) -> dict | None:
        """查看器消息：mouse {e: down|up|move, x, y（0–1 画面比例）, button, clicks} / wheel {x, y, dx, dy} /
        key {keysym, down?}（down 缺省 = 按一下）/ text {text} / nav {kind: back|forward|reload|goto, url}。"""
        page = self.page or self.target_page()
        if page is None or page.is_closed():
            return None
        t = m.get("t")
        if t in ("mouse", "wheel"):
            vp = page.viewport_size or self.rt.viewport
            x = max(0.0, min(1.0, float(m.get("x", 0)))) * vp["width"]
            y = max(0.0, min(1.0, float(m.get("y", 0)))) * vp["height"]
            if t == "wheel":
                await page.mouse.move(x, y)
                await page.mouse.wheel(float(m.get("dx", 0)), float(m.get("dy", 0)))
                return None
            e, button = m.get("e"), BUTTONS.get(int(m.get("button", 0)), "left")
            await page.mouse.move(x, y)
            if e == "down":
                await page.mouse.down(button=button, click_count=max(1, min(3, int(m.get("clicks", 1)))))
            elif e == "up":
                await page.mouse.up(button=button, click_count=max(1, min(3, int(m.get("clicks", 1)))))
            return None
        if t == "key":
            key = keysym_key(int(m.get("keysym", 0)))
            down = m.get("down")
            if key is None:
                return None
            try:
                if down is None:
                    await page.keyboard.press(key)
                elif down:
                    await page.keyboard.down(key)
                else:
                    await page.keyboard.up(key)
            except Exception:  # noqa: BLE001  美式键盘布局里没有这个键（é、ß…）：按下时直接上屏
                if down is not False and len(key) == 1:
                    await page.keyboard.insert_text(key)
            return None
        if t == "text":
            text = str(m.get("text") or "")[:200_000]
            if text:
                await page.keyboard.insert_text(text)
            return None
        if t == "nav":
            kind = m.get("kind")
            if kind not in NAV:
                return {"t": "error", "code": "bad_request", "detail": f"nav.kind 只能是 {list(NAV)}"}
            try:
                if kind == "back":
                    await page.go_back(timeout=15000)
                elif kind == "forward":
                    await page.go_forward(timeout=15000)
                elif kind == "reload":
                    await page.reload(timeout=15000)
                else:
                    url = nav_url(str(m.get("url") or ""))
                    if not url:
                        return {"t": "error", "code": "bad_url", "detail": "只能打开 http(s) 网址"}
                    await page.goto(url, wait_until="commit", timeout=30000)
            except Exception as ex:  # noqa: BLE001  导航超时 / 被取消：画面照样在跟，不断开
                return {"t": "error", "code": "nav_failed", "detail": f"{type(ex).__name__}: {str(ex)[:200]}"}
            return None
        return None
