"""池与限额的「实际情况」（设计文档 §4.5 / §5.4 规则 4 / §9 步 4）。

- effective_limits：配置里写的限额（declared）和这台机器上实际会生效的（effective）并排给出；没生效的写 None 和原因，**不写 0、不写「已限制」**。
  步 4 只读 cgroup 控制器文件判断，不起任何进程；真起一个探一下是步 7（N1 限额探测）。
- usage / snapshot：每条登记的进程数和常驻内存、各个池的总量 / 已占 / 排队数。采不到写 None。
- WindowPool：浏览器窗口全局上限，满了排队不拒绝（§13 Q6 拍板）。排序键：档位（model_gate.TIERS 下标小的先）、置顶、先来后到；排队中被取消 / 超时当场出队。
  上限为 0 时 acquire 立刻返回，窗口数不设上限。
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from ..base import oscompat
from . import conf, procinfo
from . import vars as vars_

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.runtime.pools")

DISPLAY_SLOTS = 64  # browser/runtime.py _alloc_slot 的槽位数（那边是代码常量）
MEM_SHARE = 0.8  # 窗口上限按「内存总量的这么多 ÷ 每窗口内存上限」推算，留一成多给系统和 Familiar 自己
CONTROLLER_OF = {"memory_max": "memory", "tasks_max": "pids", "cpu_quota": "cpu"}
_WHY = {"memory_max": "内存上限", "tasks_max": "进程数上限", "cpu_quota": "CPU 上限"}
_SIZE = re.compile(r"^\s*([0-9]*\.?[0-9]+)\s*([KMGT]?)(i?B)?\s*$", re.I)


# ---------- 限额：declared / effective ----------
def parse_size(s: Any) -> int | None:
    """'2G' / '512M' / '1.5G' / 字节数 → 字节；空 / 'infinity' / 解析不了 → None（不限或不认识）。"""
    if s is None or isinstance(s, bool):
        return None
    if isinstance(s, (int, float)):
        return int(s) if s > 0 else None
    m = _SIZE.match(str(s))
    if not m:
        return None
    n = float(m.group(1)) * {"": 1, "K": 1 << 10, "M": 1 << 20, "G": 1 << 30, "T": 1 << 40}[m.group(2).upper()]
    return int(n) if n > 0 else None


def delegated_controllers(uid: int | None = None, root: Path | str = "/sys/fs/cgroup") -> set[str] | None:
    """当前用户的 cgroup 被委托了哪些控制器（user@UID.service 的 cgroup.controllers，rlimits.py 文件头说的那个）。读不到（cgroup v1 / 没有 systemd）返回 None。"""
    uid = oscompat.current_uid() if uid is None else uid
    if uid is None:
        return None
    try:
        return set((Path(root) / "user.slice" / f"user-{uid}.slice" / f"user@{uid}.service" / "cgroup.controllers").read_text(encoding="utf-8").split())
    except OSError:
        return None


def effective_limits(declared: dict | None, kind: str = "cmd", controllers: Callable[[], set[str] | None] = delegated_controllers,
                     platform: str | None = None, which: Callable[[str], str | None] = shutil.which, env: dict | None = None, probe: dict | None = None) -> dict:
    """declared：config 里 [exec] / [browser] 的限额表。返回 {mode, keys:{名:{declared, effective, ok, why}}}。
    ok：True 生效 / False 写了但没生效 / None 没写（不限）或确认不了。
    probe：nesting.probe() 的结果（步 7）；限额壳探不通（ok=False）时整体降级：所有写了的限额都是没生效，原因用探测给的。"""
    plat, env = platform or sys.platform, os.environ if env is None else env
    declared = declared or {}
    keys = list(CONTROLLER_OF)
    out: dict = {"mode": "none", "keys": {}}

    def put(k: str, ok: bool | None, why: str | None) -> None:
        d = str(declared.get(k) or "") or None
        out["keys"][k] = {"declared": d, "effective": d if ok else None, "ok": None if d is None else ok, "why": None if d is None or ok else why}

    if env.get("PAM_RESOURCE_LIMITS", "1") == "0":
        out["mode"] = "off"
        for k in keys:
            put(k, False, "资源限额总开关（PAM_RESOURCE_LIMITS=0）关着")
    elif probe and probe.get("ok") is False and plat.startswith("linux"):
        out["mode"] = "degraded"
        for k in keys:
            put(k, False, str(probe.get("why") or "限额壳起不来") + "（已降级为不套限额壳）")
    elif plat == "darwin":
        out["mode"] = "ulimit" if kind == "cmd" else "none"
        for k in keys:
            put(k, False, f"macOS 限不了{_WHY[k]}" + ("" if kind == "cmd" else "（浏览器在 macOS 上不加限额）"))
        if kind == "cmd":  # macOS 只有 ulimit：CPU 时间和单个文件大小
            for k, dflt in (("cpu_time_s", 3600), ("file_size_mb", 8192)):
                v = declared.get(k) or dflt
                out["keys"][k] = {"declared": str(declared.get(k)) if declared.get(k) else None, "effective": str(v), "ok": True, "why": None}
    elif plat.startswith("linux") and which("systemd-run"):
        have = controllers()
        out["mode"] = "systemd-scope"
        for k in keys:
            if have is None:
                put(k, None, "读不到用户 cgroup 的控制器文件，无法确认这项限额生效")  # 确认不了不等于没生效：ok=None
            else:
                put(k, CONTROLLER_OF[k] in have, f"这台机器没有给用户开放 {CONTROLLER_OF[k]} 控制器，{_WHY[k]}不会生效")
    else:
        for k in keys:
            put(k, False, "这台机器没有 systemd-run，不加资源限额" if plat.startswith("linux") else "这个系统不支持资源限额")
    return out


def not_effective(eff: dict) -> list[str]:
    """写了但没生效的限额，给运行中心「限额没生效要直说」用（§5.4 规则 4）。"""
    return [f"{k}: {v['why']}" for k, v in eff.get("keys", {}).items() if v.get("ok") is False]


def limits_for(app: "App", kind: str) -> tuple[dict | None, dict | None]:
    """(declared, effective)：登记时存进记录。"""
    cfg = getattr(app, "cfg", None)
    declared = vars_.limits(app, "exec" if kind == "cmd" else "browser") if cfg is not None else None
    declared = dict(declared) if isinstance(declared, dict) else None
    try:
        from . import nesting

        pr = nesting.probe()
        return declared, effective_limits(declared, kind, probe=pr)
    except Exception:
        log.debug("effective 采样失败", exc_info=True)
        return declared, None


# ---------- 用量、池 ----------
def host_mem_bytes() -> int | None:
    try:
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    except (ValueError, OSError, AttributeError):
        return None


def sample_usage(records: list[dict], rows: list[procinfo.Row] | None = None, rss: dict[int, int] | None = None) -> list[dict]:
    """每条登记现在占多少：进程数（含后代）和常驻内存。采不到是 None（不写 0）。"""
    rows = procinfo.snapshot() if rows is None else rows
    rss = procinfo.rss_map() if rss is None else rss
    out = []
    for rec in records:
        pids: set[int] = set()
        if rows:
            for e in rec["handles"]["procs"]:
                if any(r.pid == e["pid"] for r in rows):
                    pids.add(e["pid"])
                    pids.update(r.pid for r in procinfo.descendants(rows, e["pid"]))
        out.append({"rt_id": rec["rt_id"], "profile": rec.get("profile"), "owner": rec.get("owner"), "ref": rec.get("ref"),
                    "procs": len(pids) if rows else None, "rss_mb": round(sum(rss.get(p, 0) for p in pids) / 1024, 1) if rows and rss else None})
    return out


def window_capacity(app: "App") -> int:
    """浏览器窗口全局上限，0 = 不限。写了 max_windows 就用它；没写（0）按主机推算：min(显示槽位, 内存总量×MEM_SHARE ÷ [browser] memory_max)，读不到内存只看槽位。"""
    n = int(conf.value("browser_pool.max_windows", 0) or 0)
    tv = vars_.get("PAM_BROWSER_WINDOWS_MAX", app)  # 窗口数上限的家是配置表 PAM_BROWSER_WINDOWS_MAX；迁过之后不再读 runtime.toml 里的 max_windows
    n = int(tv) if tv is not vars_.UNSET and tv is not None else (int(vars_.default("PAM_BROWSER_WINDOWS_MAX") or 0) if vars_.migrated("PAM_BROWSER_WINDOWS_MAX", app) else n)
    if n > 0:
        return n
    cap = DISPLAY_SLOTS
    per, total = parse_size((vars_.limits(app, "browser") if getattr(app, "cfg", None) is not None else {}).get("memory_max")), host_mem_bytes()
    if per and total:
        cap = min(cap, max(1, int(total * MEM_SHARE // per)))
    return cap


# 显示槽位已用几个：浏览器模块在 App 装配时登记计数函数（layer_wiring），这里不 import 它；同名重复登记覆盖；没登记记 0。
_counters: dict[str, Callable[[], int]] = {}


def register_counter(name: str, fn: Callable[[], int]) -> None:
    _counters[name] = fn


def reset_counters() -> None:
    _counters.clear()


def _used(name: str) -> int:
    fn = _counters.get(name)
    try:
        return int(fn()) if fn is not None else 0
    except Exception:  # noqa: BLE001
        return 0


def snapshot(app: "App", env: Any = None, usage: list[dict] | None = None) -> dict:
    """各池 总量 / 已占 / 排队数 + 磁盘 / 内存。只读。"""
    from ..jobs import run_center

    procs = getattr(app, "procs", None)
    bg_cap = int(run_center.limit("runs.bg_commands", 8))
    bg_used = sum(1 for i in getattr(procs, "items", {}).values() if i.get("status") == "running") if procs else 0
    wp = getattr(env, "window_pool", None)
    q = wp.snapshot() if wp else {"held": 0, "queued": 0}
    live = _used("browser_slots")
    data_dir = getattr(getattr(app, "cfg", None), "data_dir", None)
    disk = None
    try:
        du = shutil.disk_usage(str(data_dir or "/"))
        disk = {"total": du.total, "free": du.free}
    except OSError:
        pass
    mem_total = host_mem_bytes()
    rss_mb = None if not usage else (round(sum(u["rss_mb"] for u in usage if u.get("rss_mb") is not None), 1) if any(u.get("rss_mb") is not None for u in usage) else None)
    return {
        "cmd_slots": {"total": bg_cap or None, "used": bg_used},
        "browser_windows": {"total": window_capacity(app), "used": q["held"] or live, "queued": q["queued"],
                            "queue_enabled": True},
        "display_slots": {"total": DISPLAY_SLOTS, "used": live},
        "mem": {"total": mem_total, "registered_rss_mb": rss_mb},
        "disk": disk,
    }


# ---------- 浏览器窗口池：满了排队不拒绝 ----------
class PoolTimeout(Exception):
    pass


@dataclass(order=True)
class _Waiter:
    sort: tuple
    key: str = field(compare=False)
    fut: "asyncio.Future" = field(compare=False)


class WindowPool:
    """capacity() 每次现取（热改 runtime.toml 立即生效），返回 0 = 不限。"""

    def __init__(self, capacity: Callable[[], int], timeout: Callable[[], float] = lambda: 0.0):
        self.capacity, self.timeout = capacity, timeout
        self._held: dict[str, float] = {}
        self._waiters: list[_Waiter] = []
        self._seq = 0

    def snapshot(self) -> dict:
        return {"held": len(self._held), "queued": len(self._waiters), "capacity": self.capacity(), "queue": [w.key for w in sorted(self._waiters)]}

    def _free(self) -> bool:
        cap = self.capacity()
        return cap <= 0 or len(self._held) < cap

    def _grant(self) -> None:
        self._waiters.sort()
        while self._waiters and self._free():
            w = self._waiters.pop(0)
            if w.fut.done():  # 已取消 / 超时
                continue
            self._held[w.key] = time.time()
            w.fut.set_result(True)

    async def acquire(self, key: str, tier: int | None = None, pin: bool = False, timeout: float | None = None) -> bool:
        """拿一个窗口名额；满了排队等，返回 True 表示拿到。排队中被取消（CancelledError）或超时（PoolTimeout）当场出队。同一个 key 重复 acquire 直接返回。"""
        if key in self._held:
            return True
        if self._free() and not self._waiters:
            self._held[key] = time.time()
            return True
        self._seq += 1
        fut = asyncio.get_running_loop().create_future()
        w = _Waiter((0 if pin else 1, 99 if tier is None else int(tier), self._seq), key, fut)
        self._waiters.append(w)
        wait = self.timeout() if timeout is None else timeout
        try:
            await asyncio.wait_for(asyncio.shield(fut), wait) if wait and wait > 0 else await fut
        except asyncio.TimeoutError:
            self._abandon(w)
            raise PoolTimeout(key) from None
        except BaseException:
            self._abandon(w)
            raise
        return True

    def _abandon(self, w: _Waiter) -> None:
        if w in self._waiters:
            self._waiters.remove(w)
        if not w.fut.done():
            w.fut.cancel()
        elif not w.fut.cancelled():
            self._held.pop(w.key, None)  # 刚好在取消 / 超时的同一刻被授予：把名额还回去
        self._grant()

    def release(self, key: str) -> None:
        if self._held.pop(key, None) is not None:
            self._grant()
