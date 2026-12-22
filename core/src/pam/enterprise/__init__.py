"""Familiar 企业版（Enterprise）治理平面。

规范：Downloads/familiar_20261212.md §2.2 契约 D（独立管理进程 / Break-Glass / 跨用户只读 / 哈希链审计 / OS 只读全局策略）。

**装配契约（硬门控）**：standard 版下装配层严禁 import 本包 —— App、RPC 注册表、HTTP 路由表、
功能模块清单四处都先问 `pam.edition`，只有 `FAMILIAR_EDITION=enterprise` 时才走到这里
（见 `pam/edition.py::load_enterprise`）。因此本包不许有 import 顶层副作用。
"""

# Enterprise 治理平面（WP-09..12 / 契约 D）。只有 edition == enterprise 时才会被 import：
# 这里没有一处顶层副作用 —— 不读文件、不开 socket、不注册方法、不建状态目录。
# 装配（app 里挂哪些方法、管理进程什么时候起）由接线代码显式调用 install(app) / 各模块的 routes(app)。
from __future__ import annotations

from typing import Any

__all__ = ["EDITION", "install", "routes"]

# 这个包服务的版本名（只做标识，不参与判定：判定在 pam.edition 那边）。
EDITION = "enterprise"


def routes(app: Any) -> "list[Any]":
    """本包所有治理方法。顺序固定，重名立刻在 RouteTable 里炸掉（不会静默覆盖）。"""
    from . import admin_routes

    return admin_routes.routes(app)


def install(app: Any) -> None:
    """装进方法表。只在 enterprise 装配路径里调用；标准版不 import 本包，也就不会走到这里。"""
    from ..base.rpc_base import RouteTable

    table = getattr(getattr(app, "rpc", None), "_table", None)
    if isinstance(table, RouteTable):
        table.register(routes(app))
        return
    register = getattr(getattr(app, "rpc", None), "register", None)
    if callable(register):
        register(routes(app))
        return
    raise RuntimeError("app 上没有可用的方法表，装不了治理方法")
