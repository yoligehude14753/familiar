# 治理方法的汇总入口：把各模块的 routes(app) 拼成一张表。装配期才调用，import 本模块不注册任何东西。
from __future__ import annotations

from typing import Any

from . import admin_daemon, break_glass, handover, readonly_proxy


def routes(app: Any) -> "list[Any]":
    """admin.break_glass.* / admin.cross_user.* / admin.handover.* / admin.overview / admin.instances.list"""
    from ..base.rpc_base import Route
    from .errors import rpc_guard

    rows: list[Any] = []
    rows += break_glass.routes(app)
    rows += readonly_proxy.routes(app)
    rows += handover.routes(app)

    async def admin_overview(params: dict, conn: Any) -> dict[str, Any]:
        p = params or {}
        return admin_daemon.overview(instances_root=p.get("instances_root"), policy_path=p.get("policy_path"))

    async def admin_instances_list(params: dict, conn: Any) -> dict[str, Any]:
        p = params or {}
        return admin_daemon.instances(instances_root=p.get("instances_root"))

    rows.append(Route("admin.overview", rpc_guard(admin_overview), owner="U27-enterprise-governance", kind="read"))
    rows.append(Route("admin.instances.list", rpc_guard(admin_instances_list), owner="U27-enterprise-governance", kind="read"))
    return rows
