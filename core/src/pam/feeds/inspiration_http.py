from __future__ import annotations

import asyncio

from aiohttp import web

from ..works.artifacts import mime_of
from ..identity import trust
from ..identity.auth import AuthError

SITE_COOKIE = "pam_insp"


def add_routes(router, gateway):
    app = gateway.app

    async def catalog(req):
        return web.json_response(await asyncio.to_thread(
            app.inspiration.public_catalog, req.query.get("query", ""), req.query.get("market_category", "")))

    async def detail(req):
        try:
            result = await asyncio.to_thread(app.inspiration.public_detail, req.match_info["catalog_id"])
        except (KeyError, ValueError, OSError):
            return gateway.err(404, "not_found", "没有公开的灵感条目")
        return web.json_response(result)

    async def asset(req):
        try:
            path = await asyncio.to_thread(app.inspiration.catalog.asset, req.match_info["catalog_id"], req.match_info["path"])  # 远端目录要现下载媒体
        except (KeyError, ValueError, OSError):
            return gateway.err(404, "not_found", "没有公开的示例资产")
        return web.FileResponse(path, headers={"Content-Type": mime_of(path),
                                              "Content-Security-Policy": "sandbox",
                                              "X-Content-Type-Options": "nosniff",
                                              "Referrer-Policy": "no-referrer"})

    async def site(req):
        """GET /inspiration/{path}：<data_dir>/inspiration-site/ 只读托管（外置灵感站点完整版，docs/design/inspiration-external.md §5）。
        鉴权：Bearer / ?access_token= / pam_insp cookie；免令牌的情况同免口令登录（trust.auto_login_ok：Core 本机、还没有主人），局域网、tailnet、公网都要令牌。"""
        token = req.query.get("access_token", "")
        origin = trust.origin_of(req, app)
        if not trust.auto_login_ok(app, origin):
            try:
                trust.bearer(req, app, cookie=SITE_COOKIE)
            except AuthError as e:
                return gateway._auth_error(e)
        root = app.cfg.data_dir / "inspiration-site"
        if not root.is_dir():
            return gateway.err(404, "not_found", "灵感站点还没有发布到这台 Familiar")
        root = root.resolve()
        tail = req.match_info.get("tail", "")
        path = (root / tail).resolve()
        if path != root and root not in path.parents:
            return gateway.err(404, "not_found", "路径越界")
        if path.is_dir():
            path = path / "index.html"
        if not path.is_file():
            return gateway.err(404, "not_found", f"没有 /inspiration/{tail}")
        headers = {"Content-Type": mime_of(path), "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
        if path.name in ("index.html", "index.json", "roadmap.json"):
            headers["Cache-Control"] = "no-cache"
        resp = web.FileResponse(path, headers=headers)
        if token and not trust.auto_login_ok(app, origin):  # 首次带 ?access_token= 打开：之后页面里的相对地址靠 cookie
            resp.set_cookie(SITE_COOKIE, token, max_age=int(app.cfg.access_ttl_s), path="/inspiration/",
                            httponly=True, samesite="Strict", secure=req.secure or origin.scheme == "https")
        return resp

    async def site_root(req):
        raise web.HTTPFound("/inspiration/" + (f"?{req.query_string}" if req.query_string else ""))

    router.add_get("/inspiration", site_root)
    router.add_get("/inspiration/{tail:.*}", site)
    router.add_get("/v1/inspiration/catalog", catalog)
    router.add_get("/v1/inspiration/catalog/{catalog_id}", detail)
    router.add_get("/v1/inspiration/assets/{catalog_id}/{path:.*}", asset)
