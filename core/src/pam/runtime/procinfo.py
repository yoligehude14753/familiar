"""进程快照：登记 / 对账用的「谁在跑、什么时候起来的」。只读 ps，不碰任何进程。

起来时间用 ps etime 推算（±START_TOLERANCE_S 内算同一个进程）：pid 会复用，只认 pid 会误收别人的进程，
所以任何「按登记去动进程」的地方都要 pid 在 + 起来时间对得上。Windows 没有 ps：快照返回空，登记只记 spawn 时的时间，对账只报告不收。
"""
from __future__ import annotations

import logging
import re
import subprocess
import sys
import time
from dataclasses import dataclass

log = logging.getLogger("pam.runtime.procinfo")

START_TOLERANCE_S = 5.0  # etime 只精确到秒，spawn 时记的时间和 ps 推算的差几秒内算同一个

# 我们自己会起的附属进程，按命令行认角色。只认 basename / 固定片段，不认用户命令。
_ROLES: tuple[tuple[str, re.Pattern], ...] = (
    ("xvfb", re.compile(r"(^|/)Xvfb(\s|$)")),
    ("x11vnc", re.compile(r"(^|/)x11vnc(\s|$)")),
    ("websockify", re.compile(r"(^|/)websockify(\s|$)|\bwebsockify\b")),
    ("xclip", re.compile(r"-m pam\.browser\.xclip\b")),
    ("slirp4netns", re.compile(r"(^|/)slirp4netns(\s|$)")),
    ("bwrap", re.compile(r"(^|/)bwrap(\s|$)")),
    ("driver", re.compile(r"playwright/driver/node\b|(^|/)node\s.*playwright")),
    ("chromium", re.compile(r"(chrom(e|ium)(-headless-shell)?|headless_shell)(\s|$)", re.I)),
)
_PROFILE = re.compile(r"--user-data-dir=(\S+)")
_ETIME = re.compile(r"^(?:(?:(\d+)-)?(\d+):)?(\d+):(\d+)$")


@dataclass(frozen=True)
class Row:
    pid: int
    ppid: int
    start: float | None  # 推算的起来时间（epoch 秒）；解析不出来是 None
    command: str

    @property
    def role(self) -> str:
        return role_of(self.command)

    @property
    def profile_dir(self) -> str | None:
        m = _PROFILE.search(self.command)
        return m.group(1) if m else None


def role_of(command: str) -> str:
    for name, rx in _ROLES:
        if rx.search(command or ""):
            return name
    return "other"


def parse_etime(s: str) -> float | None:
    """ps etime：[[dd-]hh:]mm:ss。"""
    m = _ETIME.match((s or "").strip())
    if not m:
        return None
    d, h, mi, sec = (int(x or 0) for x in m.groups())
    return float(d * 86400 + h * 3600 + mi * 60 + sec)


def parse_ps(text: str, now: float | None = None) -> list[Row]:
    """`ps -A -o pid=,ppid=,etime=,command=` 的输出 → Row（坏行跳过）。拆出来是为了不起真 ps 也能测。"""
    now = time.time() if now is None else now
    rows: list[Row] = []
    for line in (text or "").splitlines():
        parts = line.split(None, 3)
        if len(parts) < 3 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        up = parse_etime(parts[2])
        rows.append(Row(int(parts[0]), int(parts[1]), now - up if up is not None else None, parts[3] if len(parts) > 3 else ""))
    return rows


def snapshot(timeout: float = 5.0) -> list[Row]:
    """全系统进程快照。ps 不可用 / 超时 / Windows 返回 []（调用方当「看不到」处理，绝不据此判定进程不在）。"""
    if sys.platform == "win32":
        return []
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,etime=,command="], capture_output=True, text=True, timeout=timeout, check=False, encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return []
    if out.returncode != 0:
        return []
    return parse_ps(out.stdout)


def start_of(pid: int, timeout: float = 5.0) -> float | None:
    """单个进程的起来时间（杀之前再核一次用）。进程不在 / ps 不可用返回 None。"""
    if sys.platform == "win32":
        return None
    try:
        out = subprocess.run(["ps", "-o", "etime=", "-p", str(int(pid))], capture_output=True, text=True, timeout=timeout, check=False, encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return None
    up = parse_etime(out.stdout) if out.returncode == 0 else None
    return None if up is None else time.time() - up


def rss_map(timeout: float = 5.0) -> dict[int, int]:
    """pid → 常驻内存（KB）。ps 不可用 / Windows 返回 {}（采不到就是采不到，调用方写空，不写 0）。"""
    if sys.platform == "win32":
        return {}
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,rss="], capture_output=True, text=True, timeout=timeout, check=False, encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return {}
    res: dict[int, int] = {}
    for line in out.stdout.splitlines() if out.returncode == 0 else []:
        a = line.split()
        if len(a) == 2 and a[0].isdigit() and a[1].isdigit():
            res[int(a[0])] = int(a[1])
    return res


def index(rows: list[Row]) -> dict[int, Row]:
    return {r.pid: r for r in rows}


def descendants(rows: list[Row], root: int) -> list[Row]:
    kids: dict[int, list[Row]] = {}
    for r in rows:
        kids.setdefault(r.ppid, []).append(r)
    out: list[Row] = []
    stack = [root]
    seen = {root}
    while stack:
        for c in kids.get(stack.pop(), []):
            if c.pid not in seen:
                seen.add(c.pid)
                out.append(c)
                stack.append(c.pid)
    return out


def ancestors(rows: list[Row], pid: int) -> set[int]:
    """pid 自己和它往上的所有祖先（含 init）。对账绝不动这些：Core 自己、起 Core 的服务管理器。"""
    by = index(rows)
    out = {pid}
    while pid in by and by[pid].ppid not in out and by[pid].ppid > 0:
        pid = by[pid].ppid
        out.add(pid)
    return out


def same_start(recorded: float | None, actual: float | None) -> bool:
    """登记时记的起来时间和现在 ps 推算的对得上。任何一边没有 → 对不上（不能确认就当不是同一个）。"""
    return recorded is not None and actual is not None and abs(recorded - actual) <= START_TOLERANCE_S


def alive(pid: int) -> bool:
    from ..base import oscompat

    return oscompat.pid_alive(pid)  # Windows 上 os.kill(pid, 0) 会结束进程，不能直接用
