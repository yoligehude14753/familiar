# 登录相关的 HTTP 入口（POST /v1/auth/*）：本机免登录、设备凭据换令牌、刷新令牌。
# 身份内核只有这 3 条 HTTP 通道 + Noise 通道（加入链接 / claim）。口令登录、恢复码、6 位跨设备确认（login_request / login_poll）
# 已物理删除：这里不再有任何口令校验、连错计数或限流分支。
# 用法：add_routes(router, app)（gateway.make_app 里调用）。身份与来源判断一律问 trust.py。
from __future__ import annotations

from typing import TYPE_CHECKING

from aiohttp import web

from ..identity import trust
from ..identity.auth import PLATFORMS, AuthError
from .http_common import auth_error, json_body

if TYPE_CHECKING:
    from ..app import App


class AuthHttp:
    """登录 3 个处理器。"""

    def __init__(self, app: "App"):
        self.app = app

    async def h_login(self, req: web.Request) -> web.Response:
        """本机免登录（[auth] auto_login + trust.auto_login_ok：Core 本机直接发来的，或还没有主人时直连来的首台设备）。
        口令已物理删除：报文里带 passphrase 一律拒绝，绝不当成「没带」而落回别的分支；
        claim / 加入码只能走 Noise hello，HTTP 这条口子严禁接受它们。"""
        try:
            b = await json_body(req)
            if "claim" in b:
                raise AuthError("unauthorized", "claim 只能通过 Noise 通道使用")
            if "pairing_token" in b:
                raise AuthError("unauthorized", "加入码只能通过 Noise 通道使用")
            if b.get("passphrase"):
                raise AuthError("bad_request", "登录口令已经取消：本机直接进门，其他设备用加入链接")
            origin = trust.origin_of(req, self.app)
            out = self.app.auth.login(b.get("node_id", ""), b.get("platform", ""), b.get("display_name", ""),
                                      str(b.get("device_family") or ""), bool(b.get("internal")), bool(b.get("rejoin")),
                                      allow_auto=trust.auto_login_ok(self.app, origin), local=origin.this_machine(),
                                      route=origin.route, bound=str(b.get("bound") or ""))
            return with_device_cookie(req, web.json_response(out), out.get("device_secret", ""), secure=req.secure)
        except AuthError as e:
            return auth_error(e)

    async def h_device(self, req: web.Request) -> web.Response:
        """{secret?, node_id, platform, display_name?, device_family?} -> 与登录同形状的令牌。
        凭据优先取 body 里的 secret（端上 localStorage/IndexedDB 存的那张），没有再取 HttpOnly cookie pam_device
        （cookie 受的清理规则和 localStorage 不同，iOS 上通常活得更久）。不认的凭据一律 401，让端落回加入链接。"""
        try:
            b = await json_body(req)
            secret = str(b.get("secret") or "") or (req.cookies.get(DEVICE_COOKIE) or "")
            if not secret:
                raise AuthError("unauthorized", "这台设备的凭据不认了，请重新登录")
            origin = trust.origin_of(req, self.app)
            local = origin.this_machine()
            # 不做连错限速：凭据是 256 bit 随机（pds_ + token_urlsafe(32)），猜不出来；要防的是刷接口，那走全局限流
            # 展示平台 / 设备类型一律以服务端持久化的设备行为准：报文里的 platform 只做形状校验，不参与身份与权限
            # （以前 self-report platform=macos 就能换到 mac_device 权限，见 P0-5）
            claimed = str(b.get("platform") or "")
            if claimed and claimed not in PLATFORMS:
                raise AuthError("bad_request", f"platform 取 {PLATFORMS}")
            out = self.app.auth.redeem_device_secret(secret, str(b.get("node_id") or ""), "",
                                                     str(b.get("display_name") or ""), "",
                                                     local=local, route=origin.route, bound=str(b.get("bound") or ""))
            return with_device_cookie(req, web.json_response(out), out.get("device_secret", ""), secure=req.secure)
        except AuthError as e:
            return auth_error(e)

    async def h_refresh(self, req: web.Request) -> web.Response:
        try:
            b = await json_body(req)
            return web.json_response(self.app.auth.refresh(b.get("refresh_token", ""), b.get("node_id", ""), str(b.get("bound") or ""),
                                                           remote=not trust.origin_of(req, self.app).this_machine()))
        except AuthError as e:
            return auth_error(e)


DEVICE_COOKIE = "pam_device"
DEVICE_COOKIE_MAX_AGE = 365 * 24 * 3600  # 一年：这台手机下次打开还认得自己


def with_device_cookie(req: web.Request, resp: web.Response, secret: str, *, secure: bool) -> web.Response:
    """登录成功后把设备凭据同时种进 HttpOnly cookie：清缓存（脚本可写存储）时它通常还在，页面读不到但会自动带上。
    Secure 跟着这次请求的协议走（http 入口种 Secure 的话浏览器直接不收）。"""
    if not secret:
        return resp
    resp.set_cookie(DEVICE_COOKIE, secret, max_age=DEVICE_COOKIE_MAX_AGE, httponly=True, samesite="Lax", secure=bool(secure), path="/")
    return resp


def add_routes(router, app: "App") -> None:
    h = AuthHttp(app)
    router.add_post("/v1/auth/login", h.h_login)  # 仅本机免登录（auto_login）
    router.add_post("/v1/auth/device", h.h_device)  # 同一台设备用本地凭据换令牌（丢了令牌也能自己回来）
    router.add_post("/v1/auth/refresh", h.h_refresh)
