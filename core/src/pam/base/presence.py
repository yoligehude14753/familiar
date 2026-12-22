# 设备没答心跳时的处理规则（policies/presence.toml，docs/design/presence.md）：按平台取门槛，每次现取，热改不用重启。
# 用的地方：gateway（判「没响应」的门槛、要用设备时先试多久、在途命令留不留）、nodes（试过没回音后多久不重复试）。
# 用法：presence.rule("macos") -> {"misses", "pong_timeout_s", "probe_wait_s", "keep_running", "reconnect_wait_s"}；presence.retry_after_s()、boot_recent_s()
from __future__ import annotations

import re

from . import design

DEFAULTS = {"misses": 1, "pong_timeout_s": 0.0, "probe_wait_s": 0.0, "keep_running": False, "reconnect_wait_s": 0.0}
_PLATFORM = re.compile(r"^[a-z0-9_]+$")


def rule(platform: str) -> dict:
    """这个平台的规则：[<平台>] 里写了的键用它，其余用 [default]，再没有用代码里的默认值（和改之前的行为一致）。"""
    pol = design.policy("presence")
    plat = platform if _PLATFORM.match(platform or "") and platform != "default" else ""
    out = {}
    for key, fallback in DEFAULTS.items():
        base = pol.get(f"default.{key}", fallback)
        out[key] = pol.get(f"{plat}.{key}", base) if plat else base
    out["misses"] = max(1, int(out["misses"]))
    return out


def retry_after_s() -> float:
    return max(0.0, float(design.policy("presence").get("retry_after_s", 30.0)))


def boot_recent_s() -> float:
    return max(0.0, float(design.policy("presence").get("boot_recent_s", 600.0)))
