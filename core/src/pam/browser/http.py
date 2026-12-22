# 网关 HTTP 面（逆向 §1.4）：GET /v1/browser/vnc?task=<id>（noVNC 页，不鉴权；页内令牌只走 #fragment，向下游请求改用 Bearer 头 / auth.url_ticket 的 ?ticket=）、
# GET /v1/browser/websockify?task=<id>&ticket=…（WS，鉴权后转发到本机 websockify）、GET /v1/browser/screenshot?task=&action=（截图，鉴权；
#   action=act_xxxx 某一步的截图、latest 最近一步的、live 窗口此刻的画面——现截，截不出来退回 latest）、
# GET /v1/browser/novnc/{path}（noVNC 1.7.0 静态文件，仓库内锁版本）、
# GET /v1/browser/selfcheck（云电脑就绪自检，鉴权）。
# 用法：add_routes(router, gateway)（gateway.make_app 里调用，必须在兜底静态路由之前）
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import TYPE_CHECKING

import aiohttp
from aiohttp import WSMsgType, web

from ..base import respath
from ..identity import trust
from ..identity.auth import AuthError
from .manager import get_manager

if TYPE_CHECKING:
    from ..entry.gateway import Gateway

log = logging.getLogger("pam.browser.http")
NOVNC = respath.pkg_file("browser", "novnc")
PAGE = respath.pkg_file("browser", "vnc.html")


def novnc_version(root: Path = NOVNC) -> str:
    """noVNC 静态文件的内容指纹（所有 .js 的路径+内容 sha1 前 10 位）。vnc.html 里的 import 路径会带上它：
    /v1/browser/novnc/<ver>/core/rfb.js，模块内部的相对 import 跟着同一前缀，整套脚本随 Core 升级一起换新。
    没有它时 vnc.html（no-store）总是最新、脚本却被 WebView 启发式缓存成旧版，页面等不到新脚本才有的事件（0.3.7 A7 真机实测）。"""
    import hashlib

    h = hashlib.sha1()
    for f in sorted(root.rglob("*.js")):
        h.update(str(f.relative_to(root)).encode())
        h.update(f.read_bytes())
    return h.hexdigest()[:10]


NOVNC_VER = novnc_version() if NOVNC.is_dir() else "0"


def add_routes(router: web.UrlDispatcher, gw: "Gateway") -> None:
    async def vnc_page(req: web.Request) -> web.Response:
        html = PAGE.read_text(encoding="utf-8").replace("/v1/browser/novnc/", f"/v1/browser/novnc/{NOVNC_VER}/")
        return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-store"})

    async def novnc(req: web.Request) -> web.StreamResponse:
        rel = req.match_info["path"]
        versioned = rel.startswith(NOVNC_VER + "/")
        if versioned:
            rel = rel[len(NOVNC_VER) + 1:]
        f = (NOVNC / rel).resolve()
        if NOVNC.resolve() not in f.parents or not f.is_file():
            return gw.err(404, "not_found", f"没有 {rel}")
        # 带指纹的路径内容不会变，让浏览器长期缓存；不带的（老页面 / 直接访问）每次回源校验
        cache = "public, max-age=31536000, immutable" if versioned else "no-cache"
        return web.FileResponse(f, headers={"Content-Type": "text/javascript" if f.suffix == ".js" else "text/plain", "Cache-Control": cache})

    async def screenshot(req: web.Request) -> web.StreamResponse:
        try:
            trust.bearer(req, gw.app)
        except AuthError as e:
            return gw._auth_error(e)
        m = get_manager(gw.app)
        task, action = req.query.get("task", ""), req.query.get("action", "latest")
        fresh = action in ("live", "latest")  # 这两个地址的内容会变，不能让客户端缓存；act_xxxx 一张图一个地址，可以长缓存
        if action == "live":  # 窗口此刻的画面（查看器垫底用，vnc.html pamShots）；截不出来退回最近一步的截图
            data = await m.live_screenshot(task)
            if data is not None:
                return web.Response(body=data, content_type="image/jpeg", headers={"Cache-Control": "no-store", "X-Pam-Shot": "live"})
            action = "latest"
        if action == "latest":
            e = m.entries.get(task)
            shots = [s for s in (e.task.steps if e else []) if s.get("screenshot")]
            # 内存里没有步骤截图（手动窗口、Core 重启后恢复的窗口）就看盘上有没有
            action = shots[-1]["action_id"] if shots else m.latest_screenshot_on_disk(task)
        p = m.screenshot_path(task, action)
        if not p:
            return gw.err(404, "not_found", "没有这张截图")
        return web.FileResponse(p, headers={"Content-Type": "image/jpeg", "Cache-Control": "no-store" if fresh else "private, max-age=3600"})

    async def websockify(req: web.Request) -> web.StreamResponse:
        try:
            trust.bearer(req, gw.app)
        except AuthError as e:
            return gw._auth_error(e)
        m = get_manager(gw.app)
        task = req.query.get("task", "")
        try:
            info = m.attach(task)
        except KeyError as e:
            return gw.err(404, "not_found", str(e.args[0]))
        if not info["available"]:
            return gw.err(409, "browser_stream_unavailable", info["reason"])
        ws = web.WebSocketResponse(protocols=("binary",), max_msg_size=16 * 1024 * 1024)
        await ws.prepare(req)
        async with aiohttp.ClientSession() as s:
            try:
                up = await s.ws_connect(info["upstream"], protocols=("binary",), max_msg_size=16 * 1024 * 1024)
            except aiohttp.ClientError as e:
                await ws.close(code=1011, message=f"上游 websockify 连不上：{e}".encode()[:120])
                return ws

            async def pump(src, dst) -> None:
                async for msg in src:
                    if msg.type == WSMsgType.BINARY:
                        await dst.send_bytes(msg.data)
                    elif msg.type == WSMsgType.TEXT:
                        await dst.send_str(msg.data)
                    else:
                        break

            tasks = [asyncio.ensure_future(pump(ws, up)), asyncio.ensure_future(pump(up, ws))]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in tasks:
                t.cancel()
            await up.close()
        await ws.close()
        return ws

    async def selfcheck(req: web.Request) -> web.Response:
        try:
            trust.bearer(req, gw.app)
        except AuthError as e:
            return gw._auth_error(e)
        from .selfcheck import selfcheck as run

        return web.json_response(await run(gw.app.cfg.data_dir), headers={"Cache-Control": "no-store"})

    async def file_download(req: web.Request) -> web.StreamResponse:
        """GET /v1/browser/file?task=<id>&path=<workspace_rel_path> — 下载已登记的浏览器下载文件（Bearer 鉴权）。
        path 必须在该任务的 downloads 白名单里（_register_downloads 登记过的），防止任意路径穿越。"""
        try:
            trust.bearer(req, gw.app)
        except AuthError as e:
            return gw._auth_error(e)
        from urllib.parse import quote
        m = get_manager(gw.app)
        task = req.query.get("task", "")
        path = req.query.get("path", "")
        if not task or not path:
            return gw.err(400, "bad_request", "缺少参数 task 或 path")
        try:
            e = m.entry(task)
        except (KeyError, ValueError) as ex:
            return gw.err(404, "not_found", str(ex))
        dl = e.runtime.downloads if e.runtime else []
        allowed = {d["workspace_path"] for d in dl if d.get("artifact_id") and d.get("workspace_path")}
        if path not in allowed:
            return gw.err(403, "forbidden", "文件未在此任务的已登记下载列表中")
        f = gw.app.ws.path(path)
        if not f.is_file():
            return gw.err(404, "not_found", "文件不存在")
        cd = f"attachment; filename*=UTF-8''{quote(f.name)}"
        return web.FileResponse(f, headers={"Content-Disposition": cd, "Cache-Control": "private, max-age=300"})

    router.add_get("/v1/browser/vnc", vnc_page)
    router.add_get("/v1/browser/websockify", websockify)
    router.add_get("/v1/browser/screenshot", screenshot)
    router.add_get("/v1/browser/file", file_download)
    router.add_get("/v1/browser/novnc/{path:.+}", novnc)
    router.add_get("/v1/browser/selfcheck", selfcheck)  # 云电脑就绪自检（selfcheck.py）
    from .cast_http import add_routes as add_cast_routes

    add_cast_routes(router, gw)  # 本机核 CDP 画面流（/v1/browser/screencast、cast.js）
