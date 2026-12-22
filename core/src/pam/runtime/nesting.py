"""嵌套校验（设计文档 §5.4 规则 2 / 4、§9 步 7）。

- 里层只能比外层严：外层 = 本进程所在 cgroup 一路到根的各级上限里最小的那个（容器 / 朋友的云电脑客座里，这就是外层给的天花板；cgroup v1 读不到时
  不下结论）。里层（[exec] / [browser] 写的）显式写得比外层宽 → 违规。runtime.nesting.on_violation：clamp = 取较小的并如实报告；refuse = 拒绝启动并写明原因。
  里层没写（不限）不算违规：它本来就被外层的天花板管着，不再替它写一个值。
- 限额探测（N1）：systemd-run --user --scope 在客座里常常起不来（没有用户级 systemd 会话）。默认只读检查（XDG_RUNTIME_DIR、用户总线、控制器文件）；
  runtime.nesting.probe_spawn 开着才真起一个一次性单元试一下。探不通 → 显式降级：命令 / 浏览器不再套限额壳，effective 写「没生效」和原因，不静默。
- 统一上报：report() 把外层上限、各档检查结果、探测结果和 procs.sandbox_off() 放在一起给 runtime.status。
本文件只读文件、必要时（probe_spawn）起一个 /bin/true 单元；不建网络对象、不碰路由、不起沙箱。
"""
from __future__ import annotations

import logging
import math
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from ..base import oscompat
from . import conf
from .pools import parse_size

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.runtime.nesting")

KEYS = ("memory_max", "tasks_max", "cpu_quota")
CACHE_S = 30.0
PROBE_CACHE_S = 300.0
_cache: dict[tuple, tuple[float, dict]] = {}
_probe_cache: list = [0.0, None]
_warned: set[str] = set()


class NestingRefused(Exception):
    """里层限额比外层宽，且 on_violation=refuse。"""


# ---------- 读外层 ----------
def _num(text: str) -> int | None:
    t = text.strip()
    return None if not t or t == "max" else int(t) if t.isdigit() else None


def read_outer(proc_cgroup: str | Path = "/proc/self/cgroup", root: str | Path = "/sys/fs/cgroup") -> dict:
    """本进程所在 cgroup 到根各级上限的最小值。{available, memory_max(字节), tasks_max, cpu_quota(百分比), source}；v1 / 读不到 available=False。"""
    out: dict = {"available": False, "memory_max": None, "tasks_max": None, "cpu_quota": None, "source": None}
    try:
        lines = Path(proc_cgroup).read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    v2 = [ln for ln in lines if ln.startswith("0::")]
    if len(lines) != len(v2) or not v2:  # cgroup v1（多行、带控制器名）：不下结论
        return out
    rel = v2[0][3:].strip("/")
    d = Path(root) / rel
    if not d.is_dir():
        return out
    out["available"], out["source"] = True, "/" + rel
    top = Path(root)
    for p in [d, *d.parents]:
        if top not in (p, *p.parents):  # 走出 cgroup 根就停
            break
        for key, name in (("memory_max", "memory.max"), ("tasks_max", "pids.max")):
            try:
                v = _num((p / name).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if v is not None:
                out[key] = v if out[key] is None else min(out[key], v)
        try:
            a = (p / "cpu.max").read_text(encoding="utf-8").split()
        except (OSError, ValueError):
            continue
        if len(a) >= 2 and a[0].isdigit() and a[1].isdigit() and int(a[1]) > 0:
            pct = int(a[0]) / int(a[1]) * 100
            out["cpu_quota"] = pct if out["cpu_quota"] is None else min(out["cpu_quota"], pct)
    return out


# ---------- 比较 / 夹 ----------
def parse_limits(declared: dict | None) -> dict:
    """配置里的限额表 → 数值：memory_max 字节、tasks_max 个数、cpu_quota 百分比；没写 / 写空 / 认不得 → None（不限）。"""
    d = declared or {}
    cpu = str(d.get("cpu_quota") or "").strip().rstrip("%")
    try:
        cpu_v = float(cpu) if cpu else None
    except ValueError:
        cpu_v = None
    if cpu_v is not None and not (math.isfinite(cpu_v) and cpu_v > 0):  # nan / 0 / 负数：传给 systemd 要么起不来要么没意义，按没写（不限）
        cpu_v = None
    tasks = str(d.get("tasks_max") or "").strip()
    return {"memory_max": parse_size(d.get("memory_max")), "tasks_max": int(tasks) if tasks.isdigit() and int(tasks) > 0 else None, "cpu_quota": cpu_v}


def _fmt(key: str, v: float) -> str:
    if key == "memory_max":
        return f"{max(1, int(v) // (1 << 20))}M"
    if key == "tasks_max":
        return str(int(v))
    return f"{v:g}%"


def clamp(declared: dict | None, outer: dict) -> tuple[dict, list[dict]]:
    """(夹过的限额表, 违规列表)。只动显式写得比外层宽的那几项；其余原样。违规项 {key, inner, outer, clamped_to}。"""
    out = dict(declared or {})
    inner, bad = parse_limits(declared), []
    for k in KEYS:
        o, i = outer.get(k), inner[k]
        if o is not None and i is not None and i > o:
            to = _fmt(k, o)
            bad.append({"key": k, "inner": out.get(k), "outer": to, "clamped_to": to})
            out[k] = to
    return out, bad


# ---------- 限额探测 ----------
Runner = Callable[[list[str], float], "subprocess.CompletedProcess"]


def _run(argv: list[str], timeout: float):
    from ..guard import rlimits

    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False, env=rlimits.env(dict(os.environ)), encoding="utf-8", errors="replace")


def probe(force: bool = False, runner: Runner | None = None, platform: str | None = None, which: Callable[[str], str | None] | None = None,
          env: dict | None = None, spawn: bool | None = None, now: float | None = None) -> dict:
    """systemd 限额壳起得来吗。{ok: True/False/None(不适用), mode: read_only/spawn/n_a, why}。结果缓存 PROBE_CACHE_S 秒。"""
    import shutil

    t = time.time() if now is None else now
    if not force and _probe_cache[1] is not None and t - _probe_cache[0] < PROBE_CACHE_S:
        return _probe_cache[1]
    plat, env, which = platform or sys.platform, os.environ if env is None else env, which or shutil.which
    res: dict = {"ok": None, "mode": "n_a", "why": None, "at": round(t, 3)}
    if env.get("PAM_RESOURCE_LIMITS", "1") == "0":
        res["why"] = "资源限额总开关关着"
    elif not plat.startswith("linux") or not which("systemd-run"):
        res["why"] = "这台机器不用 systemd 限额壳"
    else:
        res["mode"] = "read_only"
        _uid = oscompat.current_uid()
        rd = env.get("XDG_RUNTIME_DIR") or (f"/run/user/{_uid}" if _uid is not None else "")
        if not rd or not os.path.isdir(rd):
            res.update(ok=False, why="没有用户级 systemd 会话（找不到运行时目录），限额壳起不来")
        elif not (env.get("DBUS_SESSION_BUS_ADDRESS") or os.path.exists(os.path.join(rd, "bus"))):
            res.update(ok=False, why="找不到用户级 systemd 的消息通道，限额壳起不来")
        else:
            res["ok"] = True
        if res["ok"] and (conf.value("nesting.probe_spawn", False) if spawn is None else spawn):
            res["mode"] = "spawn"
            try:
                r = (runner or _run)(["systemd-run", "--user", "--scope", "--quiet", "--collect", "-p", "TasksMax=64", "--", "/bin/true"], 10.0)
                if r.returncode != 0:
                    line = ((r.stderr or "").strip().splitlines() or ["未知原因"])[0][:120]
                    res.update(ok=False, why=f"试着起一个带限额的单元失败：{line}")
            except (OSError, subprocess.SubprocessError) as ex:
                res.update(ok=False, why=f"试着起一个带限额的单元失败：{type(ex).__name__}")
    _probe_cache[0], _probe_cache[1] = t, res
    if res["ok"] is False and res["why"] not in _warned:
        _warned.add(res["why"])
        log.warning("限额没生效（已降级为不套限额壳）：%s", res["why"])
    return res


def reset() -> None:
    _cache.clear()
    _probe_cache[:] = [0.0, None]
    _warned.clear()


# ---------- 起之前的校验 ----------
def declared_for(app: "App", kind: str) -> dict | None:
    from . import vars as vars_

    if getattr(app, "cfg", None) is None:
        return None
    d = vars_.limits(app, "exec" if kind == "cmd" else "browser")  # familiar.env 优先
    return d if isinstance(d, dict) else None


def check(app: "App", kind: str, outer: dict | None = None, probe_result: dict | None = None) -> dict:
    """{kind, declared, outer, violations, action(None/clamp/refuse), limits(实际该用的), degraded, probe}。"""
    declared = declared_for(app, kind)
    outer = read_outer() if outer is None else outer
    pr = probe() if probe_result is None else probe_result
    mode = str(conf.value("nesting.on_violation", "clamp"))
    limits, bad = clamp(declared, outer) if outer.get("available") else (dict(declared or {}), [])
    action = None if not bad else ("refuse" if mode == "refuse" else "clamp")
    degraded = pr.get("ok") is False and kind in ("cmd", "browser")
    return {"kind": kind, "declared": declared, "outer": outer, "violations": bad, "action": action, "limits": limits, "degraded": degraded, "probe": pr}


def spawn_limits(app: "App", kind: str) -> dict | None:
    """起命令 / 浏览器时用的限额表（procs.run、浏览器默认工厂调）。开关关着 = cfg 里写的原样（和现状一致）。
    开着：夹到外层以内（clamp）或抛 NestingRefused（refuse）；限额壳探不通 → 返回 None（不套壳，显式降级，不静默）。"""
    declared = declared_for(app, kind)
    key = (kind, repr(sorted((declared or {}).items())))
    hit = _cache.get(key)
    now = time.time()
    if hit and now - hit[0] < CACHE_S:
        r = hit[1]
    else:
        r = check(app, kind)
        _cache[key] = (now, r)
    if r["action"] == "refuse":
        raise NestingRefused("限额比外层给的还宽，已拒绝启动：" + "；".join(f"{v['key']} 写了 {v['inner']}，外层只有 {v['outer']}" for v in r["violations"]))
    if r["violations"]:
        note = "；".join(f"{v['key']} {v['inner']}→{v['clamped_to']}" for v in r["violations"])
        if note not in _warned:
            _warned.add(note)
            log.warning("限额比外层宽，已夹到外层以内：%s", note)
    if r["degraded"]:
        return None
    return r["limits"]


def report(app: "App") -> dict | None:
    """统一上报：外层上限、各档检查、探测结果、被环境变量关掉的保护。"""
    from . import procs

    outer = read_outer()
    pr = probe()
    return {"outer": outer, "probe": pr, "checks": {k: {x: v for x, v in check(app, k, outer, pr).items() if x not in ("outer", "probe")} for k in ("cmd", "browser")},
            "sandbox_off": procs.sandbox_off()}
