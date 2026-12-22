# 版本门控（双版本 Standard / Enterprise，Downloads/familiar_20261212.md §2.2 契约 D、§3 WP-01）。
#
# 这是**唯一**的版本判定处：读环境变量 FAMILIAR_EDITION（默认 standard，非法值报错，不猜也不降级）。
# 静默降级比报错危险：企业版装错一个变量就会掉回标准版，治理平面（审计、只读巡检、全局策略）整片消失。
#
# 装配四处硬门控，standard 下严禁 import 或登记 pam.enterprise.*：
#   1) 服务装配   app.App._assemble_enterprise()      → load_enterprise()
#   2) RPC 注册表 entry.rpc.Rpc.__init__              → domains() → enterprise_rpc_domains()
#   3) HTTP 路由表 entry.gateway_edge.make_app()      → gateway_edge.enterprise_http()
#   4) 模块清单   modules.load_registry()             → allows("enterprise")，整条剔除
# 四处的口径一致：standard 下连 import 都不发生（sys.modules 里不会出现 pam.enterprise），
# 所以 admin.* 一律 unknown_method、/v1/admin/* 一律 404（不是 403：403 等于承认「这里本来有东西」）。
#
# 和 conf/edition.py 不是一件事：那个是 policies/edition.toml 的「无限制模式」开关（历史命名），
# 决定手机高敏能力开不开；本文件决定装的是标准版还是企业版，两者互不影响。
from __future__ import annotations

import importlib
import logging
import os
import sys
from typing import Literal

Edition = Literal["standard", "enterprise"]
STANDARD: Edition = "standard"
ENTERPRISE: Edition = "enterprise"
EDITIONS: tuple[Edition, ...] = (STANDARD, ENTERPRISE)

ENV = "FAMILIAR_EDITION"  # 只有一个来源；不读 config.toml、不读库（版本是「装的是哪一版」，不是用户偏好）
PACKAGE = "enterprise"  # 企业版包名（相对 pam）
QUALIFIED = "pam." + PACKAGE
EXIT_INVALID = 2  # 环境变量写错时的退出码（和命令行参数错同一档）

log = logging.getLogger("pam.edition")


class EditionError(ValueError):
    """FAMILIAR_EDITION 写错了。启动期直接报错退出，不做静默降级。"""


def current() -> Edition:
    """当前版本。每次现读环境变量（不缓存）：同一个进程里换版本只可能发生在测试里，缓存反而添乱。"""
    raw = (os.environ.get(ENV) or "").strip().lower()
    if not raw:
        return STANDARD
    if raw not in EDITIONS:
        raise EditionError(f"{ENV} 只能是 {' / '.join(EDITIONS)}，当前是 {raw!r}")
    return raw  # type: ignore[return-value]  # 上面已判过成员资格


def current_or_exit() -> Edition:
    """启动期入口（cli.main 第一件事）：写错了打在 stderr 上并按 EXIT_INVALID 退出。
    在模块装配之前就问，避免半套服务装配完才发现版本写错。"""
    try:
        return current()
    except EditionError as e:
        print(f"错误：{e}", file=sys.stderr)
        raise SystemExit(EXIT_INVALID) from None


def is_enterprise() -> bool:
    return current() == ENTERPRISE


def allows(scope: str) -> bool:
    """这条登记在当前版本里算不算数。scope = "standard" / "enterprise" / "" 或 "any"（不限版本）。
    用途：功能模块清单（modules.REGISTRY.toml 的 edition 键）与将来的企业版域 / 路由登记共用一把尺子。"""
    if not scope or scope == "any":
        return True
    if scope not in EDITIONS:
        raise EditionError(f"版本登记只能是 {' / '.join(EDITIONS)}（或不写），当前是 {scope!r}")
    return current() == scope


# ---------- 企业版模块清单（装配层唯一入口） ----------
def enterprise_modules() -> tuple[str, ...]:
    """enterprise 版允许装配的模块 id（相对 pam.enterprise 的模块名，不含包名自身）。
    与 enterprise/ 下真实存在的文件一一对应（加 id 之前先建文件）。"""
    return (
        "errors", "net_guard", "policy_loader", "audit_chain", "break_glass",
        "discovery", "readonly_proxy", "handover", "admin_routes", "admin_daemon",
    )


def enterprise_rpc_domains() -> tuple[tuple[str, str], ...]:
    """enterprise 版额外登记的 RPC 域，格式与 entry.rpc.DOMAINS 一致：(相对 pam 的模块名, 额外参数标记)。
    企业版治理方法也走 RPC 域这条原生通道（`entry/rpc.py` 的 DOMAINS 扩展点）：域模块自己暴露
    `routes(app)`，由 RouteTable 在构造时登记 —— 重名会当场炸掉，不会静默覆盖，也不用抢 `app` 的构造时机。"""
    return (("enterprise.admin_routes", ""),)


_loaded: dict[Edition, tuple[str, ...]] = {}


def load_enterprise() -> tuple[str, ...]:
    """装配层唯一的入口（幂等，按版本缓存）。返回本进程真正 import 过的企业版模块 id 列表。

    standard：直接记 () 并返回 —— 一个 pam.enterprise.* 都不 import，sys.modules 里不会出现（零污染）；
    enterprise：先 import 骨架包 pam.enterprise，再按 enterprise_modules() 逐个 import。"""
    edition = current()
    hit = _loaded.get(edition)
    if hit is not None:
        return hit
    if edition != ENTERPRISE:
        _loaded[edition] = ()
        return ()
    importlib.import_module(QUALIFIED)  # 骨架包：版本号与空导出，见 enterprise/__init__.py
    loaded = [PACKAGE]
    for mid in enterprise_modules():
        importlib.import_module(f"{QUALIFIED}.{mid}")
        loaded.append(f"{PACKAGE}.{mid}")
    _loaded[edition] = tuple(loaded)
    log.info("企业版模块已装配：%s", "、".join(loaded))
    return _loaded[edition]


def loaded() -> tuple[str, ...]:
    """本进程已经装过哪些企业版模块（没装过就是空，不会为了回答这个问题去 import）。"""
    return _loaded.get(current(), ())


def reset() -> None:
    """测试用：清掉「本进程装过哪些企业版模块」的记忆。sys.modules 不在这里动（那是解释器的事）。"""
    _loaded.clear()
