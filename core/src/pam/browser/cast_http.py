# cast 模式（本机核，CDP 画面流）的网关 HTTP 面：
# GET /v1/browser/screencast?task=<id>&ticket=…（WS，鉴权；查看页先调 auth.url_ticket 换一次性地址票据，票 60 秒、绑这条路径、
#   最多换 8 次，地址里不放登录令牌）：服务端发文本 {"t":"meta",w,h,url,tab}（帧尺寸或地址变了才发）+ 二进制 JPEG 帧；
#   客户端发文本 JSON 输入（screencast.Screencast.input 的格式），只在用户控制这个窗口时生效，否则回 {"t":"error","code":"view_only"}。
# GET /v1/browser/cast.js：vnc.html 用的第二种查看器（browser_stream.attach 回 protocol=cdp-screencast 时代替 noVNC）。
# 用法：add_routes(router, gateway)（browser/http.py add_routes 里调）；attach_info(task_id) 给 manager.attach
from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING

from aiohttp import WSMsgType, web

from ..base import respath
from ..identity import trust
from ..identity.auth import AuthError
from .manager import get_manager

if TYPE_CHECKING:
    from ..entry.gateway import Gateway

log = logging.getLogger("pam.browser.cast")
PROTOCOL = "cdp-screencast"
CAST_JS = respath.pkg_file("browser", "cast.js")
MAX_IN = 512 * 1024  # 一条输入消息上限（text 输入最多 20 万字）


def attach_info(task_id: str) -> dict:
    from urllib.parse import quote

    return {"available": True, "protocol": PROTOCOL, "ws_path": f"/v1/browser/screencast?task={quote(task_id)}", "upstream": None,
            "vnc_password": None,
            # 与 manager.attach 同一口径：WS 握手带不了 Authorization 头，查看页用 auth.url_ticket 换票后拼 ?ticket=
            "auth": "query ticket=<一次性地址票据>（auth.url_ticket 换取；WS 握手带不了 Authorization 头）"}


def add_routes(router: web.UrlDispatcher, gw: "Gateway") -> None:
    async def cast_js(req: web.Request) -> web.StreamResponse:
        return web.FileResponse(CAST_JS, headers={"Content-Type": "text/javascript", "Cache-Control": "no-store"})

    async def screencast(req: web.Request) -> web.StreamResponse:
        try:
            trust.bearer(req, gw.app)
        except AuthError as e:
            return gw._auth_error(e)
        m = get_manager(gw.app)
        task = req.query.get("task", "")
        e = m.entries.get(task)
        if e is None:
            return gw.err(404, "not_found", f"没有浏览器任务 {task}")
        rt = e.runtime
        if rt is None or getattr(rt, "cast", None) is None:
            return gw.err(409, "browser_stream_unavailable", "这个窗口没有本机画面流")
        ws = web.WebSocketResponse(max_msg_size=MAX_IN, heartbeat=20)
        await ws.prepare(req)
        sub = await rt.cast.subscribe()

        async def pump() -> None:
            last_meta = None
            while not ws.closed:
                f = await sub.next()
                if f is None:
                    break
                data, meta = f
                if meta != last_meta:
                    await ws.send_str(json.dumps(meta, ensure_ascii=False))
                    last_meta = meta
                await ws.send_bytes(data)  # 慢的查看器在这里等发完，期间新帧覆盖旧帧（跳帧）

        sender = asyncio.ensure_future(pump())
        denied = False
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    if msg.type in (WSMsgType.ERROR, WSMsgType.CLOSE):
                        break
                    continue
                try:
                    ev = json.loads(msg.data)
                except ValueError:
                    continue
                if not isinstance(ev, dict) or ev.get("t") == "ping":
                    continue
                if e.runtime is not rt or not e.task.user_controls:  # 和 x11vnc viewonly 一样：没接管只能看
                    if not denied:
                        await ws.send_str(json.dumps({"t": "error", "code": "view_only"}))
                        denied = True
                    continue
                denied = False
                try:
                    out = await rt.cast.input(ev)
                except Exception as ex:  # noqa: BLE001  页面正在跳转 / 关闭：丢掉这一下输入，连接不断
                    log.debug("cast input %s: %r", ev.get("t"), ex)
                    out = None
                e.task.touch()
                if out:
                    await ws.send_str(json.dumps(out, ensure_ascii=False))
        finally:
            sender.cancel()
            rt.cast.unsubscribe(sub)
        return ws

    router.add_get("/v1/browser/screencast", screencast)
    router.add_get("/v1/browser/cast.js", cast_js)
