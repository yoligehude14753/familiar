# Group 构建变体（PAM_GROUP = 0 / 1，不写 = 1）：这一份构建里**有没有**整组 Group 功能。
#
# 这是**唯一**的判定处：读环境变量 PAM_GROUP（不读 config.toml、不读库、不落盘 —— 它是「这一份构建装了什么」，
# 不是用户偏好；用户偏好那层是 modules 的运行时开关），非法值报错，不猜也不降级。
# 静默降级比报错危险：写错一个变量就把团队 / 项目 / 迭代 / 检视 / 只读链接整组功能放开，装上去了才发现。
#
# 与另外两个「edition」的分工（三个都叫 edition 的历史包袱，这里一次说清）：
#   · pam.edition          —— 装的是 standard 还是 enterprise（FAMILIAR_EDITION）；
#   · conf.edition         —— policies/edition.toml 的「无限制模式」用户开关（历史命名）；
#   · conf.group_variant   —— 本文件：这一份构建带不带 Group（PAM_GROUP）。
#
# PAM_GROUP=0 时**装配四处硬门控**（与 pam.edition 的 WP-01 同一套做法，四处口径一致：不注册 = 调用回
# unknown_method / HTTP 404，不是 403、也不是运行期的 module_disabled —— 那两种都等于承认「这里本来有东西」）：
#   1) 模块清单  modules.load_registry()       → filter_specs()：5 个 id 整条不进清单（modules.list 里没有、enabled() 恒 false）
#   2) RPC 域    entry.rpc.domains()           → closed_modules()：team.rpc / project.rpc / iteration.rpc / review.rpc /
#                                                share_sync.rpc 一个都不登记，它们拥有的 45 个方法全是 unknown_method
#   3) HTTP 路由 entry.gateway_edge.make_app() → enabled()：/v1/shared/{token}[/…]、/v1/artifacts/{id}/member、
#                                                /v1/files/{id}/member 不挂，落到兜底静态路由的 404
#   4) 事件      modules.Modules.event_ok()    → silent()：这 5 个模块 owns.events 里的事件不发（app.bus.gate 就是它）
# 同一个判定还被装配层用来少装两样：回合收尾的采集管线（iteration，app._ingestion_pipeline）与它的排空；
# 以及那 5 个域带出来的后台作业 / 调度（域不注册就没有东西去创建它们）。
#
# 端上：/v1/health 的 features.group 与 hello_ok.client_config.features.group 是同一个值。必须另有这个字段 ——
# 模块表里没有的 id 端上按「开着」处理（没有模块表的旧 Core 也这么判），所以「这一份构建里根本没有 Group」只能靠它说清楚。
from __future__ import annotations

import logging
import os
import sys
import tomllib

from ..base import respath

log = logging.getLogger("pam.group_variant")

ENV = "PAM_GROUP"  # 只有一个来源；PAM_GROUP=0 关、=1 开、不写 = 开
ON, OFF = "1", "0"
VALUES = (ON, OFF)
EXIT_INVALID = 2  # 环境变量写错时的退出码（与 pam.edition / 命令行参数错同一档）

GROUP_MODULES: tuple[str, ...] = ("team", "project", "iteration", "review", "share_sync")
"""整组 Group 功能的模块 id —— 唯一真源。别的文件不再列第二份名单（方法名 / 事件名 / HTTP 前缀都从 REGISTRY.toml 现读）。"""

OWN_KEYS = ("rpc", "jobs", "job_ids", "http", "events")  # 需要按名字反查归属的五类（与 modules.OWN_KEYS 同口径的子集）
TABLE = respath.pkg_file("modules", "REGISTRY.toml")


class GroupVariantError(ValueError):
    """PAM_GROUP 写错了。启动期直接报错退出，不做静默降级。"""


def current() -> bool:
    """这一份构建带不带 Group。每次现读环境变量（不缓存）：同一个进程里换变体只可能发生在测试里，缓存反而添乱。"""
    raw = (os.environ.get(ENV) or "").strip()
    if not raw:
        return True
    if raw == ON:
        return True
    if raw == OFF:
        return False
    raise GroupVariantError(f"{ENV} 只能是 {ON} / {OFF}（不写 = {ON}），当前是 {raw!r}")


def enabled() -> bool:
    return current()


def current_or_exit() -> bool:
    """启动期入口（cli.main 与 pam.edition 同一处）：写错了打在 stderr 上并按 EXIT_INVALID 退出。
    在模块装配之前就问，避免半套服务装配完才发现变体写错。"""
    try:
        return current()
    except GroupVariantError as e:
        print(f"错误：{e}", file=sys.stderr)
        raise SystemExit(EXIT_INVALID) from None


def summary() -> dict:
    """下发给端的构建标识：/v1/health 的 features 段与 hello_ok.client_config.features 的同一个值。"""
    return {"group": current()}


def closed(module_id: str) -> bool:
    """这个模块 id 在本次构建里是不是整组不存在（PAM_GROUP=0 的 5 个）。别处的 if 一律问这一句。"""
    return module_id in GROUP_MODULES and not current()


def closed_modules() -> tuple[str, ...]:
    """本次构建里根本不存在的模块 id（开着就是空元组，调用处不用再判一次）。"""
    return () if current() else GROUP_MODULES


def filter_specs(specs: list) -> list:
    """模块清单的唯一过滤口（modules.load_registry 调）：PAM_GROUP=0 时这 5 条整条不进清单。"""
    if current():
        return specs
    return [s for s in specs if s.id not in GROUP_MODULES]


def _match(patterns: tuple[str, ...], name: str) -> bool:
    """与 modules._match 同一口径：以 "." 结尾的按前缀，其余按全等（这里要能独立成立，不 import modules —— 会成环）。"""
    return any(name.startswith(p) if p.endswith(".") else name == p for p in patterns)


_owns: dict[str, tuple[str, ...]] = {}


def owns(key: str) -> tuple[str, ...]:
    """这 5 个模块在注册表里登记的某一类名字（rpc / events / jobs / job_ids / http）—— 不管当前构建有没有剔掉它们。

    模块 id 由 GROUP_MODULES 定，名字从 modules/REGISTRY.toml 现读：不在这里手抄第二份方法名 / 事件名清单，
    登记表改了这里自动跟上（tests/test_group_variant.py 用 proto/methods.json 对账）。"""
    if key not in OWN_KEYS:
        raise KeyError(f"owns 只认 {OWN_KEYS}，收到 {key!r}")
    hit = _owns.get(key)
    if hit is None:
        raw = tomllib.loads(TABLE.read_text(encoding="utf-8"))
        hit = tuple(str(n) for m in raw.get("module", []) if m.get("id") in GROUP_MODULES
                    for n in (m.get("owns", {}).get(key, ()) or ()))
        _owns[key] = hit
    return hit


def silent(name: str) -> bool:
    """这条事件在本次构建里该不该发：PAM_GROUP=0 且它属于这 5 个模块的 owns.events → 不发。
    （清单里已剔掉它们，Modules._owner 查不到归属，所以归属要在这里独立算。）"""
    return not current() and _match(owns("events"), name)


def owns_rpc(name: str) -> bool:
    """这个方法名归不归 Group（契约守卫用：nogroup 的注册表 == 全集减去它们，不手抄名单）。"""
    return _match(owns("rpc"), name)


def reset() -> None:
    """测试用：丢掉 owns 的记忆（登记表在测试里被改写时）。"""
    _owns.clear()
