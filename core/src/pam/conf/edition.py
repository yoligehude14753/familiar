# 全产品唯一的「无限模式」开关（正式版 / 日常版合并为同一个包后唯一的行为分叉点，docs/design/hotcfg.md）：
# 持久状态只认 policies/edition.toml 的 unrestricted（包内默认 false = 正式版行为；<data_dir>/design/policies/edition.toml 覆盖），每次现取，可热改。
# 跨设备 / 跨 Agent 自主编排（orchestration_unlimited）直接返回 unrestricted()，两者是同一个开关；policies/orchestration.toml 不再单独读写。
# RPC：edition.get（只读）/ edition.set {unrestricted: bool}（只有 owner 设备能改，写覆盖文件、发 edition.updated 与 orchestration.updated）；
#      orchestration.get / orchestration.set {unlimited: bool} 读写同一个开关，同样发两个事件。
# 高敏手机能力（modules/REGISTRY.toml sensitive）由 Modules 的无限制模式派生层打开（不写用户选择）：值真变了 edition.set / orchestration.set 调 Modules.sync_edition 结算一次，
# 直接改文件的由 Modules 下一次开关查询发现后结算；模块表有变化另发 modules.updated。
# 端上：client_config 的 edition 段与 orchestration 段（hello_ok.client_config / config.updated）带同一个当前值，Android 据此决定能不能替用户开系统授权。
# 付费防火墙严格保留：开启无限模式也不会静默消耗付费 API key（paid_fallback / bg_paid 保持不变）。
from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from ..base import design
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.edition")
DOMAIN = "edition"
UNRESTRICTED_KEY = "unrestricted"
EDITION_UPDATED = "edition.updated"
OVERRIDE_HEADER = ("# 无限制模式开关的运行时覆盖（设置页 / edition.set 写入）；删掉这个文件 = 回到包内默认（正式版行为）。\n"
                   "# 说明见包内 policies/edition.toml。\n")
ORCHESTRATION_DOMAIN = "orchestration"
ORCHESTRATION_KEY = "unlimited"
ORCHESTRATION_UPDATED = "orchestration.updated"


def unrestricted() -> bool:
    """true = 无限制模式（原日常版行为）；false = 正式版行为（默认）。"""
    return design.policy(DOMAIN).get(UNRESTRICTED_KEY, False) is True


def state() -> dict:
    return {"unrestricted": unrestricted(), "overridden": design.overridden(DOMAIN, UNRESTRICTED_KEY)}


def _override_path() -> Path | None:
    design_directory = design.design_dir()
    return design_directory / "policies" / f"{DOMAIN}.toml" if design_directory else None


def set_unrestricted(enabled: bool) -> dict:
    """写覆盖文件，返回新状态。没有数据目录（只用包内默认）时抛 RuntimeError。
    写走 design.write_policy（写完当场让缓存失效），返回值按刚写进去的值给，不靠再读一遍：
    之前自己 os.replace，design 的 1 秒 stat 缓存还拿着写之前的值，写完返回的、发出去的事件、模块联动全是旧值。"""
    if _override_path() is None:
        raise RuntimeError("没有数据目录，改不了无限制模式")
    design.write_policy(DOMAIN, {UNRESTRICTED_KEY: bool(enabled)}, OVERRIDE_HEADER)
    log.info("无限制模式已%s", "开启" if enabled else "关闭")
    result = state()
    if result["unrestricted"] is not bool(enabled):  # 写进去却读不回来（覆盖被 editable=false 挡住等）：照实报，别装作切成了
        log.warning("无限制模式写入后读回的值和写入的不一致：写 %s，读回 %s", enabled, result["unrestricted"])
    return result


def orchestration_unlimited() -> bool:
    """true = 允许自动跨设备 / 跨 Agent 选择执行器；与 unrestricted() 是同一个「无限模式」开关。"""
    return unrestricted()


def orchestration_state() -> dict:
    return {"unlimited": unrestricted(), "overridden": design.overridden(DOMAIN, UNRESTRICTED_KEY)}


def set_orchestration_unlimited(enabled: bool) -> dict:
    """写 policies/edition.toml 覆盖文件并返回 orchestration_state()；没有数据目录时抛 RuntimeError。"""
    set_unrestricted(bool(enabled))
    return orchestration_state()


def routes(app: "App") -> "list[Route]":
    from ..base.rpc_base import RpcError
    from ..identity import trust

    async def edition_get(params, conn):
        return state()

    async def edition_set(params, conn):
        requested = (params or {}).get("unrestricted")
        if not isinstance(requested, bool):
            raise RpcError("bad_request", "unrestricted 必须是 true / false")
        trust.require(trust.who_of(conn), "owner_device", msg="只有 owner 的设备能切换无限制模式")
        unrestricted_before = app.modules.edition_state()[0]  # 顺带把之前没结算的外部改动先结算掉
        try:
            result = set_unrestricted(requested)
        except RuntimeError as error:
            raise RpcError("bad_request", str(error)) from None
        app.bus.emit(EDITION_UPDATED, result)
        app.bus.emit(ORCHESTRATION_UPDATED, orchestration_state())
        if result["unrestricted"] is not unrestricted_before:  # 重发同一个值（重试、另一台设备）不动模块
            app.modules.sync_edition()
        return {"unrestricted": result["unrestricted"], "overridden": result["overridden"]}

    async def orchestration_get(params, conn):
        return orchestration_state()

    async def orchestration_set(params, conn):
        requested = (params or {}).get("unlimited")
        if not isinstance(requested, bool):
            raise RpcError("bad_request", "unlimited 必须是 true / false")
        trust.require(trust.who_of(conn), "owner_device", msg="只有 owner 的设备能切换无限模式")
        unrestricted_before = app.modules.edition_state()[0]  # 顺带把之前没结算的外部改动先结算掉
        try:
            result = set_orchestration_unlimited(requested)
        except RuntimeError as error:
            raise RpcError("bad_request", str(error)) from None
        app.bus.emit(EDITION_UPDATED, state())
        app.bus.emit(ORCHESTRATION_UPDATED, result)
        if result["unlimited"] is not unrestricted_before:
            app.modules.sync_edition()
        return {"unlimited": result["unlimited"], "overridden": result["overridden"]}

    return [
        Route("edition.get", edition_get, owner="U02-config-switch", kind="read"),
        Route("edition.set", edition_set, owner="U02-config-switch", kind="write"),
        Route("orchestration.get", orchestration_get, owner="U02-config-switch", kind="read"),
        Route("orchestration.set", orchestration_set, owner="U02-config-switch", kind="write"),
    ]
