"""运行中心「占着的环境」栏的数据（设计文档 §4.7 / §5.3 C4）。

给用户看的是四种东西（术语表第 11 条）：浏览器窗口、后台命令、手机后台屏、朋友的云电脑。每行：它是什么、谁要的、开了多久、占多少、现在什么状态、
限额没生效要直说。操作只有两个：停止（沿用运行中心已有的 runs.stop）和「清理残留」（只在用户点了才清，不自动清）。

- 浏览器窗口、后台命令：来自运行环境登记表；标题、谁要的来自运行中心同一份运行表；
- 手机后台屏：来自运行中心里的手机任务（Core 侧代登记，手机不报心跳）；
- 朋友的云电脑：第十步（云电脑路线）才有，这里先把名字和状态留好，现在恒为空；
- 重启后列回来、进程已经没了的浏览器窗口（browser_windows 表里的记录）标「进程已回收，只剩记录」，不显示「在用」（C4）。
本文件只读登记和运行表，不改任何进程；清理残留（clean_residue）是唯一会删东西的，且只删「登记里没有、够旧、对账判定像孤儿」的临时目录 / 文件，从不动进程。
"""
from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..base import oscompat
from . import pools, procinfo

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.runtime.ui")

# 登记里的 (profile, kind) → 栏里的种类；种类对应的用户叫法在 web 里（术语表第 11 条）
KINDS = {("browser", "window"): "browser_window", ("cmd", "exec"): "bg_command"}
ALL_KINDS = ("browser_window", "bg_command", "phone_screen", "friend_pc")
# 登记状态 → 栏里的状态词（web 里翻成人话）
STATES = {"running": "using", "paused": "paused", "stopping": "closing"}
CLEANABLE = ("profile_dir", "vnc_pwfile", "x_socket")  # 残留里能清的三类（临时目录 / 文件）；进程类残留只列出来，不杀


def _tier_of(app: "App") -> dict[tuple[str, str], dict]:
    """运行中心同一份运行表，按 (kind, key) 查标题 / 档位 / 开始时间。读不出来就空（栏照出，只是没有标题）。"""
    try:
        from ..jobs import run_center

        return {(r["kind"], r["key"]): r for r in run_center.delegated_rows(app)}
    except Exception:
        log.debug("运行表读不出来", exc_info=True)
        return {}


def _by(tier: str | None) -> str | None:
    """谁要的：你自己 / 你交办的 / 定时任务 / Familiar 自己（web 里翻成人话）。"""
    return {"user": "you", "delegated": "you", "scheduled": "schedule", "background": "familiar"}.get(tier or "")


def _limits(rec: dict) -> dict:
    eff = (rec.get("limits") or {}).get("effective")
    why = [str(x).split(": ", 1)[-1] for x in pools.not_effective(eff)] if eff else []
    return {"ok": None if not eff else not why, "why": why}


def rows(app: "App", env: Any, now: float | None = None, usage: list[dict] | None = None) -> list[dict]:
    """「占着的环境」的行。不改任何东西。"""
    now = time.time() if now is None else now
    runs = _tier_of(app)
    recs = [r for r in env.registry.records() if r.get("boot_id") == env.registry.boot_id and r.get("state") in STATES]
    use = {u["rt_id"]: u for u in (usage if usage is not None else (pools.sample_usage(recs) if recs else []))}
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for r in recs:
        kind = KINDS.get((r.get("profile"), r.get("kind")))
        if not kind:
            continue
        run = runs.get(("browser" if kind == "browser_window" else "command", r.get("ref") or ""), {})
        u = use.get(r["rt_id"]) or {}
        seen.add((kind, r.get("ref") or ""))
        out.append({"rt_id": r["rt_id"], "kind": kind, "ref": r.get("ref"), "title": run.get("title") or "", "by": _by(run.get("tier")),
                    "since": r.get("created_at"), "state": STATES[r["state"]], "reason": r.get("reason"),
                    "usage": {"rss_mb": u.get("rss_mb"), "procs": u.get("procs")} if u else None, "limits": _limits(r),
                    "stoppable": True, "run": {"kind": run.get("kind"), "key": run.get("key")} if run else None})
    for (k, key), run in runs.items():  # 手机后台屏：手机任务占着的（手机不报心跳，Core 侧按运行表代列）
        if k == "phone" and run.get("state") in ("running", "paused", "needs_user"):
            out.append({"rt_id": None, "kind": "phone_screen", "ref": key, "title": run.get("title") or "", "by": _by(run.get("tier")),
                        "since": (run.get("started_at") or 0) / 1000 or None, "state": "paused" if run.get("state") == "paused" else "using", "reason": None,
                        "usage": None, "limits": {"ok": None, "why": []}, "stoppable": True, "run": {"kind": "phone", "key": key}})
    mgr = getattr(app, "_browser_manager", None)  # C4：重启后列回来的窗口，进程早没了，只剩记录
    for tid, e in list((mgr.entries if mgr else {}).items()):
        if getattr(e, "lost", False) and e.runtime is None and ("browser_window", tid) not in seen and not getattr(e, "dismissed", False):
            out.append({"rt_id": None, "kind": "browser_window", "ref": tid, "title": e.task.title, "by": None, "since": e.task.created_at,
                        "state": "reclaimed", "reason": "restarted", "usage": None, "limits": {"ok": None, "why": []}, "stoppable": False, "run": None})
    out.sort(key=lambda x: (x["since"] or 0))
    return out


def residue(env: Any, rows_: list[procinfo.Row] | None = None, now: float | None = None, tmp: Path | str | None = None, x11_dir: Path | str = "/tmp/.X11-unix") -> list[dict]:
    """现在系统里有、登记里没有、够旧的临时目录 / 文件（和对账同一个判法，只读）。进程类残留不在这里——只有对账报告里列，不清。"""
    from . import reconcile as rc

    rows_ = procinfo.snapshot() if rows_ is None else rows_
    if not rows_:  # 看不到进程表（Windows / ps 失败）：判不了谁在用，什么都不报
        return []
    return rc._residue_files(rows_, env.registry.records(), Path(tmp) if tmp else rc.tmp_root(), Path(x11_dir), time.time() if now is None else now)


def clean_residue(env: Any, ids: list[str] | None = None, rows_: list[procinfo.Row] | None = None, **kw: Any) -> dict:
    """用户点了「清理残留」才调：把 residue() 现在查到的临时目录 / 文件删掉（ids 给了就只删这几个路径；路径必须是这次重新查到的，调用方给的不算数）。
    绝不动进程，绝不删登记里在用的 profile 目录。返回 {removed, skipped, errors}。"""
    rep: dict = {"removed": [], "skipped": [], "errors": []}
    want = set(ids) if ids else None
    for item in residue(env, rows_, **kw):
        path = item.get("path")
        if item.get("kind") not in CLEANABLE or not path or not item.get("likely_orphan"):
            continue
        if want is not None and path not in want:
            rep["skipped"].append(path)
            continue
        try:
            if os.path.isdir(path) and not os.path.islink(path):
                oscompat.rmtree(path)
            else:
                os.unlink(path)
            rep["removed"].append(path)
        except OSError as ex:
            rep["errors"].append(f"{path}: {type(ex).__name__}")
    env.registry.audit("residue_cleaned", None, removed=len(rep["removed"]), errors=len(rep["errors"]))
    return rep


def payload(app: "App") -> dict | None:
    """runs.status 里 envs 字段：读不出来是 None（不带这一栏）。不抛。"""
    env = getattr(app, "runtime_env", None)
    if env is None:
        return None
    try:
        res = residue(env)
        return {"rows": rows(app, env), "kinds": list(ALL_KINDS), "residue": {"count": len(res), "kinds": sorted({x["kind"] for x in res})},
                "registry": True}
    except Exception:  # 这一栏读不出来不拖垮运行中心
        log.warning("占着的环境栏读不出来", exc_info=True)
        return None
