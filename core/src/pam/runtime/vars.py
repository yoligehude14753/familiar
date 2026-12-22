"""运行环境管理步 5：变量归并（docs/design/runtime-environment.md §5.2 / §6）。

一个量一个家：用户会改的上限、时长、磁盘线进配置表「资源上限」分组（家 = <数据目录>/familiar.env，没有优先级），设计常量留 policy 文件，
环境变量只留测试用。（M60 删了 vars.disk / limits / windows / steps 四个组开关，一律走下面的顺序。）

某个量的取值顺序：
  1. familiar.env 里写了（并且写得对）的值；
  2. 旧入口（config.toml 的 [exec] / [browser]、PAM_BROWSER_* 环境变量）——在 kv（runtime.vars.migrated）里记过的量不再读；
  3. 默认值。
一次性把旧入口并进 familiar.env 的迁移已删（M63），不再有启动时的迁移和「旧入口已失效」警告。

用法：vars.get("PAM_DISK_LOW") 返回 familiar.env 里写的值（UNSET = 没写；None = 写了空串，按这个变量的规则是「不限」）；
vars.limits(app, "exec") → {memory_max, cpu_quota, tasks_max}；vars.policy_value(...)。
配置表里新增的「资源上限」变量名（读取方 core）：PAM_BG_COMMANDS_MAX、PAM_BROWSER_WINDOWS_MAX、PAM_EXEC_MEMORY_MAX / CPU_QUOTA / TASKS_MAX、PAM_BROWSER_MEMORY_MAX / CPU_QUOTA / TASKS_MAX、
PAM_DISK_LOW / CRITICAL / READONLY、PAM_BG_JSON_TIMEOUT_S / PAM_BG_JSON_TIMEOUT_SKIP、PAM_BROWSER_LEASE_S / CONTROL_S / RESTORE_S / CLOSED_KEEP_S、PAM_BROWSER_DISPLAY_BASE / VNC_BASE / WS_BASE、PAM_BROWSER_AUTOINSTALL。
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..conf import config_table, familiar_env
from ..base import design, diskspace

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.runtime.vars")

MIGRATED_KV = "runtime.vars.migrated"
UNSET = object()  # familiar.env 里没写（或写得不对）

_bound: dict[str, Any] = {"app": None}
_file_cache: dict[str, tuple[tuple[int, int], dict[str, str]]] = {}
_warned: set[tuple[str, str]] = set()


def _keep_days(name: str) -> int | None:
    v = get(name)
    return None if v is UNSET else v


def _register_retention() -> None:
    """高增长表保留天数（PAM_KEEP_*）：store.retention 不能 import 配置表，加载时登记进去。"""
    from ..store import retention
    retention.set_days_source(_keep_days)


def _register_diskspace() -> None:
    """磁盘线（diskspace，L0）问这里要变量来源：diskspace 不能 import 本模块（向上依赖），加载时登记进去。"""
    diskspace.set_var_source(diskspace.VarSource(get, migrated, UNSET))


def bind(app: "App | None") -> None:
    """App 创建时调用：之后没传 app 的读取点（模块级常量那一类）也能找到数据目录和迁移记录。"""
    _bound["app"] = app
    _file_cache.clear()


def data_dir(app: "App | None" = None) -> Path:
    a = app or _bound["app"]
    d = getattr(getattr(a, "cfg", None), "data_dir", None)
    return Path(d) if d else familiar_env.default_data_dir()


def _warn_once(key: tuple[str, str], msg: str, *args: Any) -> None:
    if key not in _warned:
        _warned.add(key)
        log.warning(msg, *args)


def reset() -> None:
    """测试用：清掉缓存和「已警告」记录。"""
    _file_cache.clear()
    _warned.clear()


# ---------- familiar.env ----------
def _values(dd: Path) -> dict[str, str]:
    p = familiar_env.path(dd)
    try:
        st = p.stat()
    except OSError:
        _file_cache.pop(str(p), None)
        return {}
    key = (st.st_mtime_ns, st.st_size)
    hit = _file_cache.get(str(p))
    if hit and hit[0] == key:
        return hit[1]
    vals = familiar_env.read(dd)
    _file_cache[str(p)] = (key, vals)
    return vals


def get(name: str, app: "App | None" = None) -> Any:
    """familiar.env 里写的值（按变量类型解析）。没写（或写得不合格，日志里警告一次）= UNSET；写成空串且这个变量「空 = 就是空」（blank=empty）= None（不限）。
    只看 familiar.env，不看旧入口、不看默认值——调用方自己接后面两层（旧入口各不相同，所以不放这里）。"""
    var = config_table.var(name)
    if var is None:
        raise KeyError(f"{name} 不在配置表里")
    raw = _values(data_dir(app)).get(name)
    if raw is None:
        return UNSET
    raw = raw.strip()
    if not raw:
        return None if var.get("blank") == "empty" else UNSET
    if err := config_table.validate_value(name, raw):
        _warn_once((name, raw), "familiar.env 里的 %s=%s 不合格（%s），按没写处理", name, raw, err)
        return UNSET
    return config_table.typed(name, raw) if var["kind"] in config_table.NUMERIC else raw


def default(name: str) -> Any:
    """配置表里的默认值（解析后）；默认值留空（「按机器类型」「不限」）返回 None。"""
    var = config_table.var(name)
    d = str(var.get("default", "")).strip() if var else ""
    return config_table.typed(name, d) if d and var["kind"] in config_table.NUMERIC else (d or None)


def migrated(name: str, app: "App | None" = None) -> bool:
    a = app or _bound["app"]
    try:
        done = json.loads(a.db.kv_get(MIGRATED_KV) or "[]") if a is not None else []
    except Exception:  # noqa: BLE001
        done = []
    return name in done


def resolve(name: str, legacy_env: str | None = None, app: "App | None" = None) -> Any:
    """配置表变量现在的值：familiar.env 里写的 > 旧环境变量（legacy_env，还没迁过才读）> 默认值。None = 不限 / 按机器类型（默认值留空的那几项）。"""
    v = get(name, app)
    if v is not UNSET:
        return v
    if legacy_env and not migrated(name, app):
        env = (os.environ.get(legacy_env) or "").strip()
        if env:
            if err := config_table.validate_value(name, env):
                _warn_once((legacy_env, env), "环境变量 %s=%s 不合格（%s），忽略", legacy_env, env, err)
            else:
                return config_table.typed(name, env) if config_table.var(name)["kind"] in config_table.NUMERIC else env
    return default(name)


# ---------- 上限（命令 / 浏览器） ----------
LIMIT_KEYS = ("memory_max", "cpu_quota", "tasks_max")
_LIMIT_VAR = {("exec", "memory_max"): "PAM_EXEC_MEMORY_MAX", ("exec", "cpu_quota"): "PAM_EXEC_CPU_QUOTA", ("exec", "tasks_max"): "PAM_EXEC_TASKS_MAX",
              ("browser", "memory_max"): "PAM_BROWSER_MEMORY_MAX", ("browser", "cpu_quota"): "PAM_BROWSER_CPU_QUOTA", ("browser", "tasks_max"): "PAM_BROWSER_TASKS_MAX"}


def _limit_text(key: str, v: Any) -> Any:
    """写回 systemd 认的写法：字节写原样（2G 这类要保持原来的写法，所以这里取 familiar.env 里的原文）、百分比带 %、进程数是整数。"""
    if v is None:
        return ""
    return f"{v}%" if key == "cpu_quota" else v


def limits(app: "App", kind: str) -> dict:
    """kind = "exec" | "browser"：这一类现在的限额 {memory_max, cpu_quota, tasks_max}（空串 = 不限，同 config.toml 的写法）。
    familiar.env 里写了的优先，没写的用 config.toml 里的旧值（迁过之后用默认值）。"""
    base = dict(getattr(app.cfg, "exec_limits" if kind == "exec" else "browser_limits", None) or {})
    out = dict(base)
    for key in LIMIT_KEYS:
        name = _LIMIT_VAR[(kind, key)]
        if migrated(name, app):
            out.pop(key, None)
        v = get(name, app)
        if v is not UNSET:
            raw = _values(data_dir(app)).get(name, "").strip()
            out[key] = _limit_text(key, v) if key != "memory_max" else raw
        elif key not in out:
            d = default(name)
            out[key] = _limit_text(key, d) if key != "memory_max" else (str(config_table.var(name)["default"]) if d is not None else "")
    return out


# ---------- 策略类（留 policy 文件） ----------
def policy_value(unit: str, key: str, default: Any, legacy_env: str | None = None) -> Any:
    """策略文件里的一个值：策略文件覆盖里写了的优先；没写时旧环境变量（还没迁过）；再包内默认值。"""
    pol = design.policy(unit)
    env = (os.environ.get(legacy_env) or "").strip() if legacy_env else ""
    if design.overridden(unit, key):
        return pol.get(key, default)
    if env and not migrated(legacy_env or ""):
        try:
            return type(default)(env)
        except ValueError:
            _warn_once((legacy_env or "", env), "环境变量 %s=%s 不是 %s，忽略", legacy_env, env, type(default).__name__)
    return pol.get(key, default)


_register_retention()
_register_diskspace()  # 加载时登记（App 装配经 runtime/env.py 一定加载到本模块；procs.py 顶层也 import 它）
