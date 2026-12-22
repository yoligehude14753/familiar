# 功能模块的接口：modules.list / modules.set / modules.reset / modules.undo（docs/design/modules.md），顺带登记 hooks.list。
# 从 modules/__init__.py 搬来：模块注册表（modules）在最底层，不该向上取调用方身份；开关只给用户自己登录的设备（trust.require）。
from __future__ import annotations

from ..identity import trust
from ..base.rpc_base import Route


def routes(app) -> "list[Route]":
    def _owner(conn) -> None:
        trust.require(trust.who_of(conn), "owner_device", msg="只有 owner 的设备能改功能模块")

    async def modules_list(p, conn):
        return {"modules": app.modules.public(), "tools": app.modules.tools_public()}

    async def modules_set(p, conn):
        from ..base.rpc_base import RpcError, need

        if not p.get("id") and not p.get("tool"):
            need(p, "id")
        if p.get("id") and p.get("tool"):
            raise RpcError("bad_request", "id 和 tool 只能给一个")
        if "enabled" not in p or not isinstance(p["enabled"], bool):
            raise RpcError("bad_request", "enabled 必须是 true / false")
        _owner(conn)
        if p.get("tool"):  # 工具级开关（D4）：不认识的工具 KeyError → not_found
            r = app.modules.set_tool(str(p["tool"]), p["enabled"])
            return {**r, "modules": app.modules.public(), "tools": app.modules.tools_public()}
        try:
            r = app.modules.set(str(p["id"]), p["enabled"], user=True)
        except ValueError as e:
            raise RpcError("forbidden", str(e)) from None
        return {**r, "modules": app.modules.public()}

    async def modules_reset(p, conn):
        _owner(conn)
        r = app.modules.reset()
        return {**r, "modules": app.modules.public(), "tools": app.modules.tools_public()}

    async def modules_undo(p, conn):
        from ..base.rpc_base import RpcError, need
        from ..conf.module_switch import undo

        need(p, "presentation_id")
        _owner(conn)
        try:
            state = undo(app, str(p["presentation_id"]))
        except KeyError as e:
            raise RpcError("not_found", str(e).strip("'\"")) from None
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from None
        return {"presentation_id": p["presentation_id"], "state": state, "modules": app.modules.public()}

    from ..tools.hooks import routes as hook_routes  # 事件触发 hooks.list（模块 hooks；挂在这里是因为 rpc.py 已经合并本函数）

    return [
        Route("modules.list", modules_list, owner="U02-config-switch", kind="read", audience="cli"),
        Route("modules.set", modules_set, owner="U02-config-switch", kind="write"),
        Route("modules.reset", modules_reset, owner="U02-config-switch", kind="write"),
        Route("modules.undo", modules_undo, owner="U02-config-switch", kind="write"),
        *hook_routes(app),
    ]
