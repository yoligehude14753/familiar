# 磁盘空间闸与低水位（资源审计 2026-11-12 A4 / D2 / D3，docs/design/storage.md）。参数 policies/diskspace.toml。
# 稳定接口（各包写大文件前都用这两个）：
#   free_bytes(path) -> int：path 所在盘的剩余字节（path 还不存在就看它最近一层存在的上级目录）。
#   ensure(path, need) -> int：剩余 < need + 保底（readonly 那一档的线）就抛 DiskLow(need, free, path)，否则返回剩余。
#   DiskLow.code = "disk_full"（RPC 统一回这个错误码），str(e) 是给用户看的「要 X，只剩 Y」。
# 低水位三档（按 Core 数据目录所在的盘算，服务器 / 用户电脑各一套阈值）：
#   low       —— 停备份、重写、新的大批采集（blocks low）；
#   critical  —— 再停所有采集和后台（Background.paused 为真）；
#   readonly  —— 只读：聊天照常，不记新东西（记忆、观察都不写）。
#   level(app) / state(app) 每 check_s 秒最多量一次；档位变了发 storage.level 事件。blocked(app, what) 返回停下的原因（空串 = 照常）。
from __future__ import annotations

import logging
import os
import shutil
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from . import design

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.disk")

GB = 1 << 30
LEVELS = ("ok", "low", "critical", "readonly")
STORAGE_LEVEL = "storage.level"  # 事件：{level, free, profile}；hello_ok.disk、/v1/health.disk 同样的字段
statvfs: Callable[[str], Any] | None = getattr(os, "statvfs", None)  # 测试换成假的；Windows 没有，用 shutil.disk_usage
clock: Callable[[], float] = time.monotonic
_state: dict[str, dict] = {}  # 数据目录 → {level, free, profile, at}

# 每档默认停下的事（policy [block] 可改）；高一档包含低一档的
BLOCK = {"low": ["backup", "rewrite", "bulk_ingest"], "critical": ["ingest", "background"], "readonly": ["record"]}
REASON = {
    "low": ("Agent Computer 只剩 {free}，已暂停备份、重写和新的批量读取。",
            "Only {free} left on the Agent Computer. Backups, rewrites and new bulk imports are paused."),
    "critical": ("Agent Computer 只剩 {free}，已暂停读取和后台整理。",
                 "Only {free} left on the Agent Computer. Imports and background processing are paused."),
    "readonly": ("Agent Computer 只剩 {free}，Familiar 已转为只读。仍可聊天，暂不记录新内容。",
                 "Only {free} left on the Agent Computer. Familiar is in read-only mode. You can still chat, but new content isn’t saved."),
}


DISK_VARS = {"low": "PAM_DISK_LOW", "critical": "PAM_DISK_CRITICAL", "readonly": "PAM_DISK_READONLY"}  # 三条线在配置表里的变量名


def pol(key: str, default: Any) -> Any:
    return design.policy("diskspace").get(key, default)


def human(n: float) -> str:
    n = max(0.0, float(n))
    for unit, size in (("GB", GB), ("MB", 1 << 20), ("KB", 1 << 10)):
        if n >= size:
            v = n / size
            return f"{v:.1f} {unit}" if v < 10 else f"{v:.0f} {unit}"
    return f"{int(n)} B"


class DiskLow(Exception):
    code = "disk_full"

    def __init__(self, need: int, free: int, path: str | Path = "", message: str | None = None):
        self.need, self.free, self.path = int(need), int(free), str(path)
        super().__init__(message or (f"The Agent Computer needs about {human(need)} of free space. Only {human(free)} is available."
                                     if design._state["lang"] == "en" else f"大约需要 {human(need)} 空间，Agent Computer 只剩 {human(free)}。"))


def _existing(p: Path) -> Path:
    p = p.expanduser()
    while not p.exists() and p.parent != p:
        p = p.parent
    return p


def free_bytes(path: str | Path) -> int:
    """path 所在盘的剩余字节（普通用户能用的那部分）。量不到（盘掉了、没权限）返回一个很大的数：量不到不拦。"""
    p = str(_existing(Path(path)))
    try:
        if statvfs is not None:
            st = statvfs(p)
            return int(st.f_bavail) * int(st.f_frsize)
        return int(shutil.disk_usage(p).free)
    except OSError:
        return 1 << 62


def profile() -> str:
    """server / desktop：policy profile = auto 时按系统判（macOS、Windows 是用户电脑，其余按服务器）。"""
    p = str(pol("profile", "auto"))
    if p in ("server", "desktop"):
        return p
    return "desktop" if sys.platform in ("darwin", "win32") else "server"


UNSET = object()  # 变量来源里「familiar.env 没写」的哨兵：来源的 get 返回它；runtime.vars 登记时把自己的 UNSET 换成这个


class VarSource:
    """磁盘线的变量来源（runtime.vars 在加载时登记）：get(名) 读一个变量、migrated(名) 这个变量迁没迁过。"""

    def __init__(self, get: Callable[[str], Any], migrated: Callable[[str], bool], unset: Any = UNSET):
        self.get, self.migrated, self.unset = get, migrated, unset


_var_source: VarSource | None = None


def set_var_source(src: VarSource | None) -> None:
    """登记变量来源；同一个来源重复登记就覆盖；None = 复位（测试夹具每个用例复位）。没登记（runtime.vars 没加载过）= 走 policy 那条路。"""
    global _var_source
    _var_source = src


def thresholds(prof: str | None = None) -> dict[str, int]:
    """各档的线（字节）：剩余低于它就进这一档。环境变量 PAM_DISK_TIERS=0（测试夹具）：不分档。"""
    if os.environ.get("PAM_DISK_TIERS") == "0":
        return {name: 0 for name in LEVELS[1:]}
    prof = prof or profile()
    dflt = {"desktop": (10, 3, 1), "server": (20, 5, 2)}[prof if prof in ("desktop", "server") else "server"]
    out = {}
    for name, d in zip(LEVELS[1:], dflt):
        src = _var_source
        if src is not None:  # 配置表 PAM_DISK_LOW / CRITICAL / READONLY（familiar.env）是这三条线唯一的家；旧入口（policy 的 *_gb）迁过之后不再读
            tv = src.get(DISK_VARS[name])
            if tv is not src.unset and tv is not None:
                out[name] = int(tv)
                continue
            if src.migrated(DISK_VARS[name]):
                out[name] = d * GB
                continue
        try:
            out[name] = int(float(pol(f"{prof}.{name}_gb", float(d))) * GB)
        except (TypeError, ValueError):
            out[name] = d * GB
    return out


def env_floor_gb(app: "App | None", old: float) -> float:
    """新起命令 / 开新浏览器窗口前，数据目录和根分区至少要剩多少 GB。
    没登记变量来源（runtime.vars 没加载）：old（调用处原来用的 config.toml [system] min_disk_gb）；登记了：分档线里的「偏紧」（low，服务器 20G / 电脑 10G，familiar.env 的 PAM_DISK_LOW 可改），
    即 min_disk_gb、浏览器 MIN_DISK_GB 与分档线并成一套。PAM_DISK_TIERS=0（测试夹具）= 0。"""
    if _var_source is None:
        return old
    return thresholds()["low"] / GB


def level_for(free: int, prof: str | None = None) -> str:
    th = thresholds(prof)
    lvl = "ok"
    for name in LEVELS[1:]:
        if free < th[name]:
            lvl = name
    return lvl


def ensure(path: str | Path, need: int, reserve: int | None = None) -> int:
    """写 need 字节之前查：剩余 < need + reserve（默认 readonly 那一档的线，写完至少还剩这么多）就抛 DiskLow。"""
    left = free_bytes(path)
    keep = thresholds()["readonly"] if reserve is None else int(reserve)
    if left < int(need) + keep:
        raise DiskLow(int(need) + keep, left, path)
    return left


def _root(app: "App") -> Path | None:
    cfg = getattr(app, "cfg", None)
    d = getattr(cfg, "data_dir", None)
    return Path(d) if d else None


def state(app: "App", fresh: bool = False) -> dict:
    """{level, free, profile}：check_s 秒内复用上一次量的；档位变了发 storage.level（端上据此显示一句提示）。"""
    root = _root(app)
    if root is None:
        return {"level": "ok", "free": None, "profile": profile()}
    key, t = str(root), clock()
    hit = _state.get(key)
    if not fresh and hit and t - hit["at"] < float(pol("check_s", 60)):
        return {k: v for k, v in hit.items() if k != "at"}
    prof = profile()
    left = free_bytes(root)
    cur = {"level": level_for(left, prof), "free": left, "profile": prof, "at": t}
    _state[key] = cur
    if (hit["level"] if hit else "ok") != cur["level"]:
        rt = getattr(app, "runtime_env", None)
        if rt is not None:
            rt.disk_level_changed(hit["level"] if hit else "ok", cur["level"])  # 到只读档：已登记的环境标 paused（只标状态、不动进程）；回来再恢复
        log.warning("磁盘水位 %s → %s：%s 只剩 %s", hit["level"] if hit else "ok", cur["level"], root, human(left))
        bus = getattr(app, "bus", None)
        if bus is not None:
            try:
                bus.emit(STORAGE_LEVEL, public(app, cur))
            except Exception:  # 说不出去不影响拦
                log.exception("storage.level emit")
    return {k: v for k, v in cur.items() if k != "at"}


def level(app: "App") -> str:
    return state(app)["level"]


def blocks(lvl: str) -> set[str]:
    """这一档停下的事（含更低档的）。"""
    out: set[str] = set()
    for name in LEVELS[1:LEVELS.index(lvl) + 1] if lvl in LEVELS else ():
        v = pol(f"block.{name}", BLOCK[name])
        out |= {str(x) for x in v} if isinstance(v, list) else set(BLOCK[name])
    return out


def blocked(app: "App", what: str) -> str:
    """what（backup / rewrite / bulk_ingest / ingest / background / record）现在该不该停：返回原因，空串 = 照常。"""
    st = state(app)
    if what not in blocks(st["level"]):
        return ""
    zh, en = REASON[st["level"]]
    return (en if getattr(app.cfg, "language", "zh") == "en" else zh).format(free=human(st["free"] or 0))


def guard(app: "App", what: str) -> None:
    """blocked 不为空就抛 DiskLow（RPC 回 disk_full，端上的游标不往前走，空间够了从原处接着读）。"""
    if why := blocked(app, what):
        st = state(app)
        raise DiskLow(thresholds(st["profile"]).get(st["level"], 0), st["free"] or 0, _root(app) or "", why)


def is_bulk(source: str) -> bool:
    """大批采集的来源（policy bulk_sources：来源 id 以这些开头或含这些片段）：low 一档就停。"""
    pats = pol("bulk_sources", ["agent.", "_history", ".fs", ".pictures", ".photos", ".screenshots", ".bookmarks"])
    return any(source.startswith(p) if p.endswith(".") else p in source for p in pats if isinstance(p, str))


def public(app: "App", st: dict | None = None) -> dict:
    """给端上的：{level, free, profile}（hello_ok.disk、/v1/health.disk、storage.level 事件）。"""
    st = st or state(app)
    return {"level": st["level"], "free": st["free"], "profile": st["profile"]}


async def watch(app: "App", stop) -> None:
    """每 check_s 秒量一次：档位变了就发 storage.level（没人问的时候也要知道，端上的提示才跟得上）。"""
    import asyncio

    while not stop.is_set():
        try:
            state(app, fresh=True)
        except Exception:
            log.exception("磁盘水位检查失败")
        try:
            await asyncio.wait_for(stop.wait(), float(pol("check_s", 60)))
        except asyncio.TimeoutError:
            pass
