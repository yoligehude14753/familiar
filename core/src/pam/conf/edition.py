# 无限制模式开关（正式版 / 日常版合并为同一个包后唯一的行为分叉点，docs/design/hotcfg.md）：
# 读 policies/edition.toml 的 unrestricted（包内默认 false = 正式版行为；<data_dir>/design/policies/edition.toml 覆盖），每次现取，可热改。
# 不再看随包 BUILD_INFO.json 的 profile_id：同一个包里两种行为都在，用户在设置里一键切换。
# RPC：edition.get（只读）/ edition.set {unrestricted: bool}（只有 owner 设备能改，写覆盖文件、发 edition.updated）。
# 高敏手机能力（modules/REGISTRY.toml sensitive）由 Modules 的无限制模式派生层打开（不写用户选择）：值真变了 edition.set 调 Modules.sync_edition 结算一次，
# 直接改文件的由 Modules 下一次开关查询发现后结算；模块表有变化另发 modules.updated。
# 端上：client_config 的 edition 段（hello_ok.client_config / config.updated）带当前值，Android 据此决定能不能替用户开系统授权。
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
        if result["unrestricted"] is not unrestricted_before:  # 重发同一个值（重试、另一台设备）不动模块
            app.modules.sync_edition()
        return {"unrestricted": result["unrestricted"], "overridden": result["overridden"]}

    return [
        Route("edition.get", edition_get, owner="U02-config-switch", kind="read"),
        Route("edition.set", edition_set, owner="U02-config-switch", kind="write"),
    ]
