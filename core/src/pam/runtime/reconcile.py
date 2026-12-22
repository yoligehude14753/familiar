"""重启对账（设计文档 §4.6，用户定的规则：「登记过且起来时间对得上的自动收，没登记的只报告」）。

对「上个进程（boot_id 不是本次）留下的登记」逐条判：
  登记的进程还在、起来时间对得上            → orphan   上次留下的孤儿：reap 开着才收（整棵结束 + 审计），否则只报告、登记原样留着
  还在、但起来时间对不上（pid 被别人复用了） → stale    不是我们的：绝不动，记「登记失效」，拿掉这条登记
  已经不在了                                → lost     标丢失、通知 owner（事件 lease.lost）、拿掉这条登记
  还在、但登记时没记到起来时间              → unverifiable  确认不了就当不是同一个：不动，只报告，拿掉
再扫「系统里有、登记表里没有」的残留（Xvfb / x11vnc / websockify / 剪贴板助手 / Playwright 临时 profile / 孤立 X 套接字 / 口令临时文件）：
**只报告，永远不收**（来历不明可能是别人的：测试 Familiar、用户自己跑的）。清理残留要用户点了才动，不在本阶段。

安全底线（测试 L3 / L4 / L5 逐条验）：
- 起来时间对不上、没记起来时间、ps 看不到（Windows / ps 失败）→ 一律不动；
- 本进程和它的所有祖先、本进程的后代（本次自己起的）绝不动；
- 命令（组长）收之前再核一次组长和起来时间（整组结束）；其余收之前再 ps 单个核一次起来时间。
"""
from __future__ import annotations

import glob
import logging
import os
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from . import events, procinfo

if TYPE_CHECKING:
    from .env import RuntimeEnv

log = logging.getLogger("pam.runtime.reconcile")

CAP = 200  # 报告里每一类最多列多少条
FRESH_S = 600.0  # 残留文件 / 目录至少这么旧才报告：免得把正在起的窗口当残留
PW_PROFILE_NAME = "playwright_chromiumdev_profile-*"


def tmp_root() -> Path:
    """临时目录：和 Playwright / tempfile.mkstemp（pam-vncpw-*）写临时目录的位置一致，都认 TMPDIR（macOS 是 /var/folders/…，不是 /tmp）；没设才是 /tmp。"""
    return Path(os.environ.get("TMPDIR") or "/tmp")
_RFBPORT = re.compile(r"-rfbport\s+(\d+)")
_XDISPLAY = re.compile(r"^(?:\S*/)?Xvfb\s+:(\d+)\b")
_WSPORT = re.compile(r"websockify\s+(?:\S+:)?(\d+)\s")
_SLOTS = 64

Killer = Callable[[dict, dict], bool]

# 浏览器残留（虚拟显示、VNC、WebSocket 端口）的端口基数由浏览器模块在 App 装配时登记（layer_wiring），这里不 import 它。
# spec 提供 display_base() / vnc_base() / ws_base() 三个函数；同名重复登记覆盖；没登记就查不了这一类残留，跳过、不抛错。
_scanners: dict[str, Any] = {}


def register_scanner(name: str, spec: Any) -> None:
    _scanners[name] = spec


def reset_scanners() -> None:
    _scanners.clear()


def _bases() -> tuple[int, int, int] | None:
    for spec in list(_scanners.values()):
        try:
            return int(spec.display_base()), int(spec.vnc_base()), int(spec.ws_base())
        except Exception:  # 某个登记坏了不挡启动对账
            log.warning("残留扫描：读端口基数出错", exc_info=True)
    return None


def default_killer(entry: dict, rec: dict) -> bool:
    """收一个登记过的进程：命令（独立进程组组长）再核组长 + 起来时间、整组结束（上个进程被硬杀后留下的后台命令）；其余再核一次起来时间后连同后代结束。"""
    from ..base import oscompat
    from . import shutdown

    pid, start = int(entry["pid"]), entry.get("start")
    if entry.get("pgid"):
        if not pid or not start or not oscompat.group_leader(pid):
            return False
        try:
            return procinfo.same_start(start, procinfo.start_of(pid)) and bool(oscompat.kill_tree(pid))
        except Exception:  # noqa: BLE001  进程已经没了、ps 不在或超时：不杀
            return False
    if not procinfo.same_start(start, procinfo.start_of(pid)):
        return False
    return bool(shutdown.kill_tree([pid]))


def _new_report(boot_id: str, reap: bool) -> dict:
    return {"at": round(time.time(), 3), "boot_id": boot_id, "reap": reap, "ps_available": True,
            "reaped": [], "orphans": [], "lost": [], "stale": [], "unverifiable": [], "residue": [], "own_unregistered": 0, "errors": []}


def _init_like(by: dict[int, procinfo.Row], ppid: int) -> bool:
    if ppid <= 1:
        return True
    r = by.get(ppid)
    base = os.path.basename((r.command.split() or [""])[0]) if r else ""
    return base in ("systemd", "launchd", "init") or base.startswith("systemd")


def _brief(rec: dict, **extra: Any) -> dict:
    return {"rt_id": rec["rt_id"], "profile": rec.get("profile"), "kind": rec.get("kind"), "owner": rec.get("owner"), "ref": rec.get("ref"),
            "pids": [e.get("pid") for e in rec["handles"]["procs"]], **extra}


def _judge(rec: dict, by: dict[int, procinfo.Row], protected: set[int]) -> tuple[str, list[dict]]:
    """一条登记 → (判定, 对得上的进程条目)。"""
    match: list[dict] = []
    stale = unver = gone = 0
    for e in rec["handles"]["procs"]:
        row = by.get(int(e["pid"]))
        if row is None:
            gone += 1
        elif row.pid in protected:
            stale += 1
        elif e.get("start") is None or row.start is None:
            unver += 1
        elif procinfo.same_start(e["start"], row.start):
            match.append(e)
        else:
            stale += 1
    if match:
        return "orphan", match
    if unver:
        return "unverifiable", []
    if stale:
        return "stale", []
    return "lost", []


def _registered_pids(recs: list[dict]) -> set[int]:
    return {int(e["pid"]) for r in recs for e in r["handles"]["procs"]}


def _residue_processes(rows: list[procinfo.Row], registered: set[int], mine: set[int], rep: dict, now: float) -> list[dict]:
    bases = _bases()
    by = procinfo.index(rows)
    out: list[dict] = []
    for r in rows:
        if r.pid in registered or r.pid == os.getpid():
            continue
        role = r.role
        ours = False
        if role == "xvfb":
            m = _XDISPLAY.match(r.command)
            ours = bases is not None and bool(m) and 0 <= int(m.group(1)) - bases[0] < _SLOTS
        elif role == "x11vnc":
            m = _RFBPORT.search(r.command)
            ours = bases is not None and bool(m) and 0 <= int(m.group(1)) - bases[1] < _SLOTS
        elif role == "websockify":
            m = _WSPORT.search(r.command + " ")
            ours = bases is not None and bool(m) and 0 <= int(m.group(1)) - bases[2] < _SLOTS
        elif role == "xclip":
            ours = True
        elif role == "chromium":
            pd = r.profile_dir or ""
            ours = "playwright_chromiumdev_profile-" in pd and "--type=" not in r.command  # 只数主进程，渲染进程在它下面
        if not ours:
            continue
        if r.pid in mine:  # 本次自己起的，只是没登记（开关中途打开 / 登记失败）：不是残留
            rep["own_unregistered"] += 1
            continue
        if any(a in registered for a in _ancestors_chain(by, r.pid)):  # 登记过的进程的后代：随它走
            continue
        out.append({"kind": "process", "pid": r.pid, "role": role, "age_s": round(now - r.start, 1) if r.start is not None else None,
                    "parent_pid": r.ppid, "likely_orphan": _init_like(by, r.ppid)})
    return out


def _ancestors_chain(by: dict[int, procinfo.Row], pid: int) -> list[int]:
    out: list[int] = []
    while pid in by and by[pid].ppid > 1 and by[pid].ppid not in out:
        pid = by[pid].ppid
        out.append(pid)
    return out


def _residue_files(rows: list[procinfo.Row], recs: list[dict], tmp: Path, x11_dir: Path, now: float) -> list[dict]:
    bases = _bases()
    out: list[dict] = []
    used = {r.profile_dir for r in rows if r.profile_dir}
    for rec in recs:
        used.update((rec["handles"].get("profile_dirs") or []))
    live_displays = {int(m.group(1)) for r in rows if r.role == "xvfb" and (m := _XDISPLAY.match(r.command))}
    for d in glob.glob(str(tmp / PW_PROFILE_NAME)):
        try:
            age = now - os.path.getmtime(d)
        except OSError:
            continue
        if d not in used and age >= FRESH_S:
            out.append({"kind": "profile_dir", "path": d, "age_s": round(age, 1), "likely_orphan": True})
    for f in glob.glob(str(tmp / "pam-vncpw-*")):
        try:
            age = now - os.path.getmtime(f)
        except OSError:
            continue
        if age >= FRESH_S:
            out.append({"kind": "vnc_pwfile", "path": f, "age_s": round(age, 1), "likely_orphan": True})
    for f in glob.glob(str(x11_dir / "X*")):
        m = re.fullmatch(r"X(\d+)", os.path.basename(f))
        if m and bases is not None and 0 <= int(m.group(1)) - bases[0] < _SLOTS and int(m.group(1)) not in live_displays:
            try:
                age = now - os.path.getmtime(f)
            except OSError:
                continue
            if age >= FRESH_S:
                out.append({"kind": "x_socket", "path": f, "age_s": round(age, 1), "likely_orphan": True})  # 孤立套接字会让 _alloc_slot 永远跳过这个槽位
    return out


def run(env: "RuntimeEnv", reap: bool = False, rows: list[procinfo.Row] | None = None, killer: Killer | None = None, own_pid: int | None = None,
        tmp: Path | str | None = None, x11_dir: Path | str = "/tmp/.X11-unix", now: float | None = None, owner_event: bool = True) -> dict:
    """做一次对账，返回报告。reap=False（默认）时只读：不杀进程，只拿掉「已丢失 / 登记失效 / 确认不了」的登记（它们没有任何东西可动，留着只会每次重复报）。
    绝不抛：单条出错记进 errors，其余照做。"""
    reg = env.registry
    rep = _new_report(reg.boot_id, bool(reap))
    now = time.time() if now is None else now
    own = os.getpid() if own_pid is None else own_pid
    rows = procinfo.snapshot() if rows is None else rows
    rep["ps_available"] = bool(rows)
    prev = [r for r in reg.records() if r.get("boot_id") != reg.boot_id]
    allrecs = reg.records()
    by = procinfo.index(rows)
    protected = procinfo.ancestors(rows, own) if rows else {own}
    mine = {r.pid for r in procinfo.descendants(rows, own)} if rows else set()
    kill = killer or default_killer

    if not rows:  # 看不到进程表（Windows / ps 失败）：什么都不判、什么都不动
        rep["unverifiable"] = [_brief(r, reason="ps_unavailable") for r in prev][:CAP]
    else:
        for rec in prev:
            try:
                verdict, match = _judge(rec, by, protected)
                if verdict == "orphan":
                    brief = _brief(rec, matched=[e["pid"] for e in match])
                    if reap:
                        done = [e["pid"] for e in reversed(match) if kill(e, rec)]
                        if done:
                            rep["reaped"].append({**brief, "killed": done})
                            reg.drop(rec["rt_id"], "reaped", pids=done)
                        else:
                            rep["orphans"].append({**brief, "reason": "reap_refused"})  # 再核没过（pid 已复用 / 组长不对）：留着，不当成收掉了
                    else:
                        rep["orphans"].append(brief)
                elif verdict == "stale":
                    rep["stale"].append(_brief(rec))
                    reg.drop(rec["rt_id"], "stale", reason="pid_reused")
                elif verdict == "unverifiable":
                    rep["unverifiable"].append(_brief(rec, reason="no_start_time"))
                    reg.drop(rec["rt_id"], "unverifiable")
                else:
                    rep["lost"].append(_brief(rec))
                    reg.drop(rec["rt_id"], "lost")
                    if owner_event and rec.get("owner") not in (None, "self"):
                        events.emit(env.app, events.LEASE_LOST, owner=rec["owner"], rt_id=rec["rt_id"], profile=rec.get("profile"), reason="lost_after_restart")
            except Exception as ex:
                rep["errors"].append(f"{rec.get('rt_id')}: {type(ex).__name__}")
                log.warning("对账 %s 出错", rec.get("rt_id"), exc_info=True)
        try:
            remaining = reg.records()  # 对账后还留着的登记（orphan 没收时）；已拿掉的那些 pid 仍算「登记过」，不进残留
            registered = _registered_pids(allrecs)
            rep["residue"] = (_residue_processes(rows, registered, mine, rep, now) + _residue_files(rows, remaining, Path(tmp) if tmp else tmp_root(), Path(x11_dir), now))[:CAP]
        except Exception as ex:
            rep["errors"].append(f"residue: {type(ex).__name__}")
            log.warning("残留扫描出错", exc_info=True)
    for k in ("reaped", "orphans", "lost", "stale", "unverifiable"):
        rep[k] = rep[k][:CAP]
    reg.audit("reconcile", None, reap=bool(reap), **{k: len(rep[k]) for k in ("reaped", "orphans", "lost", "stale", "unverifiable", "residue")})
    return rep


def summary(rep: dict) -> str:
    return "；".join(f"{k} {len(rep[k])}" for k in ("reaped", "orphans", "lost", "stale", "unverifiable", "residue") if rep.get(k)) or "没有需要处理的"
