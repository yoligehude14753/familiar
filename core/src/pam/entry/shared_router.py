# `/v1/shared/` 的唯一分发器（Review §2.3 / FIX-04）。
#
# 这个前缀上住着两代产品：
#   1) Group 项目级只读链接（0.7，`share_sync.links` 的 `share_links` 表 + `entry/shared_http` 的五个访客端点）；
#   2) 0.6.1 的产物分享（`works/artifacts` 的 `.share`，token 存在 kv `artifacts.share:<id>` 上）。
# 两代 token 都是“拿到就能看”的能力凭据，URL 前缀也一样，所以只能有一个入口先做一次**O(1) 判定**：
# 查 `share_links`（按 token 的 sha256 一行命中）——命中且 `share_sync` 开着就交 `shared_http`，
# 否则原样交 `fallback_handler`。这样「谁是项目级链接」由数据决定，跟 `add_get` 的注册顺序彻底解耦。
#
# 改之前的样子（2026-12-11 基线）：`files_http.add_routes` 里三条同前缀的 `add_get`，
# 前一条把后一条永久遮住——注册顺序一变，0.6.1 的分享链接就 404，或者访客端点被产物分享劫走。
# 现在只有这里一处注册，三个 pattern 都指向同一个 dispatch：
#   /v1/shared/{token}            → 无尾斜杠（`shares.create` 新发的是带斜杠的那种，两种都必须 200 且同体）
#   /v1/shared/{token}/           → 带尾斜杠（`{tail:.*}` 匹配空串，也落在同一条上）
#   /v1/shared/{token}/{tail:.*}  → 子路径（timeline / i / s / f 与 0.6.1 的站点资源）
#
# 用法（只允许在 `files_http.add_routes` 里调一次）：
#   from .shared_router import register_shared_routes
#   register_shared_routes(router, app, h.h_shared)
#
# PAM_GROUP=0 的构建（conf/group_variant.py）里 `share_sync` 整组不存在：`files_http.add_routes` 不调
# register_shared_routes，三条 pattern 直接挂 0.6.1 的 h_shared（路由表不变、产物分享照常、Group 分支不可达）。
# 所以 `share_sync.links` 一律在函数里局部 import：本模块在无 Group 版里也会被 import（只为取 SHARED_PATHS），
# 不能在 import 期就把那一组代码拉进来。
from __future__ import annotations

import logging
import sqlite3
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from aiohttp import web

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.entry.shared_router")

SHARED_PATHS: tuple[str, ...] = (
    "/v1/shared/{token}",
    "/v1/shared/{token}/{tail:.*}",
    "/v1/shared/{token}/",
)
"""`/v1/shared/` 的三条路径规则，都指向同一个 dispatch（谁先匹配都不影响转给谁）。

注册顺序有意义**只对下游的 `match_info` 形状**：带尾斜杠的那条必须先落在 `{tail:.*}`（tail=""）
而不是落在「标识 + 尾斜杠」那条规则上（那边没有 tail 这个键）—— 0.6.1 的产物分享处理器靠
`tail is None` 区分「无尾斜杠 → 302 补斜杠」与「有尾斜杠 → 正常出页面」，顺序反了它会把带尾斜杠
的地址再 302 成 `//` 然后 404。
"""

GROUP_PROJECT_SCOPES = frozenset({"project", "timeline", "iteration", "session", "file"})
"""项目级链接的 scope.kind 取值（`share_sync.links.SCOPES`）；命中即归 `shared_http` 管。"""


def build_shared_dispatcher(app: "App", fallback_handler: Callable[[web.Request], Awaitable[Any]]) -> Callable:
    """造 `/v1/shared/` 的分发器：先按 token 查 `share_links`（O(1)），命中走 Group，未命中交 0.6.1。

    `fallback_handler` 就是 `files_http.FilesHttp.h_shared`（产物分享）；未命中时**原样**调用它，
    所以 0.6.1 的分享链接行为一行不变（含它自己的 302 补尾斜杠、站点资源、office 预览）。
    """
    from . import shared_http  # 局部 import：entry 包内互相依赖，避免 import 环

    group_handler = shared_http.handler(app, fallback=fallback_handler)

    async def dispatch(req: web.Request) -> web.StreamResponse:
        token = req.match_info.get("token") or ""
        if is_group_link(app, token):
            return await group_handler(req)
        return await fallback_handler(req)

    return dispatch


def is_group_link(app: "App", token: str) -> bool:
    """这条 token 是不是 Group 的项目级只读链接（一次按 sha256 的主键查询，O(1)）。

    判否的三种情况都交 fallback：
      1) `share_sync` 模块关着（关掉模块等于这条链接不存在，产物分享照旧）；
      2) token 为空或表还没建（读不出来就当没有）；
      3) `share_links` 里查不到 / 已撤销 / 已过期（过期与撤销都不删行，这里只认「还能用」）。
    """
    if not token:
        return False
    try:
        if not app.modules.enabled("share_sync"):
            return False
    except (AttributeError, KeyError, ValueError):  # 模块表异常：按「关着」处理，宁可交 fallback 也不越权
        return False
    row = _link_row(app, token)
    if row is None:
        return False
    return _still_valid(row)


def _link_row(app: "App", token: str) -> dict | None:
    """按 token 的 sha256 取 `share_links` 一行；表没建 / 库报错一律 None（当没有这条链接）。"""
    from ..share_sync import links

    try:
        return app.db.one(
            f"SELECT project_id, scope_json, revoked_at, expires_at FROM {links.TABLE} WHERE token_sha = ?",
            (links.token_sha(token),))
    except (sqlite3.Error, AttributeError, TypeError, OSError) as exc:
        log.debug("share_links 查不到（当未命中处理）：%s", exc)
        return None


def _still_valid(row: dict) -> bool:
    """行还在有效期内且没被撤销（与 `links.resolve` 同一口径，只是不再落一次库）。"""
    from ..share_sync import links

    if row.get("revoked_at") not in (None, "", 0):
        return False
    expires = row.get("expires_at")
    if expires in (None, ""):
        return True
    try:
        return float(expires) > links.clock()
    except (TypeError, ValueError):
        return False  # 看不懂的到期时间：按已过期处理（fail-closed）


def register_shared_routes(router: Any, app: "App", fallback_handler: Callable) -> None:
    """把 `/v1/shared/` 的三个 pattern 一次登记好（重复调用会把同一个 handler 挂两遍，别在别处再注册）。"""
    dispatch = build_shared_dispatcher(app, fallback_handler)
    for path in SHARED_PATHS:
        router.add_get(path, dispatch)


__all__ = ["GROUP_PROJECT_SCOPES", "SHARED_PATHS", "build_shared_dispatcher", "is_group_link",
           "register_shared_routes"]
