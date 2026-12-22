# 网络模式与中继的接口（network.* / relay.*）：从 rpc.py 搬来（X37 批 ④），行为与返回结构不变。

from __future__ import annotations

import asyncio

from ..identity import trust
from ..identity.auth import AuthError
from ..base.rpc_base import Route, RpcError


def routes(app, gw) -> "list[Route]":
    # ---------- 联网方式与新设备登录（access.py） ----------
    async def network_get(p: dict, conn) -> dict:
        """{mode: public|lan, public_available: 有没有配公网入口, via_public: 这条连接是不是从公网进来的}"""
        a = app.access
        return {"mode": a.mode(), "public_available": bool(a.public_urls()), "via_public": bool(getattr(conn, "public", False))}

    async def network_set(p: dict, conn) -> dict:
        trust.require(trust.who_of(conn), "owner_device", msg="只有已登录的设备能改联网方式")
        mode = str(p.get("mode") or "")
        try:
            app.access.set_mode(mode)
        except AuthError as e:
            raise RpcError(e.code, str(e)) from None
        app.bus.emit("network.updated", {"mode": mode})
        if mode == "lan" and gw:
            asyncio.get_running_loop().call_later(0.5, lambda: asyncio.ensure_future(gw.close_public()))  # 先把回复发出去
        return {"mode": mode}

    async def relay_get(p: dict, conn) -> dict:
        return app.self_relay.status()

    async def relay_enable(p: dict, conn) -> dict:
        from ..mesh.self_relay import RelayError

        if conn is None:  # 改通道不收进程内调用
            raise RpcError("forbidden", "只有已登录的设备能改通道")
        trust.require(conn.who or {}, "owner_device", msg="只有已登录的设备能改通道")
        try:
            out = await app.self_relay.enable(str(p.get("relay_url") or "") or app.self_relay.status()["suggested"])  # 不带地址 = 推荐中继（设备页开关）
        except RelayError as e:
            raise RpcError(e.code, str(e)) from None
        app.bus.emit("network.updated", {"mode": app.access.mode()})
        return out

    async def relay_custom_set(p: dict, conn) -> dict:
        """自建连接地址（设置 › 设备 › 高级）：url 空 = 回到默认；key 可选（自建中继的登记口令）。"""
        from ..mesh.self_relay import RelayError

        if conn is None:  # 改通道不收进程内调用
            raise RpcError("forbidden", "只有已登录的设备能改通道")
        trust.require(conn.who or {}, "owner_device", msg="只有已登录的设备能改通道")
        url, key = p.get("url", ""), p.get("key")
        if not isinstance(url, str) or not (key is None or isinstance(key, str)):
            raise RpcError("bad_request", "url 必须是字符串（空字符串 = 回到默认）")
        try:
            out = await app.self_relay.set_custom(url, key)
        except RelayError as e:
            raise RpcError(e.code, str(e)) from None
        app.bus.emit("network.updated", {"mode": app.access.mode()})
        return out

    async def relay_disable(p: dict, conn) -> dict:
        from ..mesh.self_relay import RelayError

        if conn is None:  # 改通道不收进程内调用
            raise RpcError("forbidden", "只有已登录的设备能改通道")
        trust.require(conn.who or {}, "owner_device", msg="只有已登录的设备能改通道")
        try:
            out = await app.self_relay.disable()
        except RelayError as e:
            raise RpcError(e.code, str(e)) from None
        app.bus.emit("network.updated", {"mode": app.access.mode()})
        return out

    return [
        Route("network.get", network_get, owner="U25-entry-shell", kind="read"),
        Route("network.set", network_set, owner="U25-entry-shell", kind="write"),
        Route("relay.get", relay_get, owner="U25-entry-shell", kind="read"),
        Route("relay.enable", relay_enable, owner="U25-entry-shell", kind="write"),
        Route("relay.disable", relay_disable, owner="U25-entry-shell", kind="write"),
        Route("relay.custom.set", relay_custom_set, owner="U25-entry-shell", kind="write"),
    ]
