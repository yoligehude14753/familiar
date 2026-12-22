# 浏览器 / exec 子进程的资源限额：在命令前加 `systemd-run --user --scope -p MemoryMax=… -p CPUQuota=… -p TasksMax=…`。
# 限额值在 config.toml 的 [browser] / [exec]（memory_max、cpu_quota、tasks_max），空串 = 该项不限。
# 开关：PAM_RESOURCE_LIMITS=1（默认）；设 0，或本机没有 systemd-run（macOS）时原样返回命令。用户 cgroup 委托即可，不需要 root。
# 用户 cgroup 只委托了 memory、pids 两个控制器的机器上（Ubuntu 22.04 / systemd 249 默认如此，看 user@UID.service 的 cgroup.controllers），
# CPUQuota 不生效：内存和任务数照限，CPU 不限。
# exec 命令撞了限额：wrap() 让 scope 里最外层的 sh 在命令失败后读自己 cgroup 的 memory.events / pids.events，
# 有进程被内存限额杀掉、或起线程 / 进程被任务数上限拒绝，就在输出末尾补一行 MARK；note() 把这行换成给模型的一句说明。
# 只能在 scope 里读：scope 一退出 cgroup 就删了，事后查不到。
from __future__ import annotations

import os
import re
import shutil
import stat
import sys
from pathlib import Path

from ..base import oscompat

KEYS = (("memory_max", "MemoryMax"), ("cpu_quota", "CPUQuota"), ("tasks_max", "TasksMax"))
MARK = "[pam-limit]"
# 只用 sh 内建命令：任务数已经顶到上限时再起 cat / sed 也会失败。读不到 cgroup 文件（cgroup v1）时只对 137 报 unknown。
REPORT = r'''"$@"; rc=$?
[ "$rc" = 0 ] && exit 0
cg=; oom=; pids=
[ -r /proc/self/cgroup ] && IFS=: read -r a b cg < /proc/self/cgroup
d=/sys/fs/cgroup$cg
[ -r "$d/memory.events" ] && while read -r k v; do [ "$k" = oom_kill ] && oom=$v; done < "$d/memory.events"
[ -r "$d/pids.events" ] && while read -r k v; do [ "$k" = max ] && pids=$v; done < "$d/pids.events"
if [ -z "$oom" ]; then [ "$rc" = 137 ] && printf '\n%s unknown\n' "''' + MARK + r'''"
elif [ "$oom" != 0 ] || [ "${pids:-0}" != 0 ]; then printf '\n%s oom_kill=%s pids_max=%s\n' "''' + MARK + r'''" "$oom" "${pids:-0}"; fi
exit "$rc"'''
_MARK_RE = re.compile(r"\n?" + re.escape(MARK) + r" (unknown|oom_kill=(\d+) pids_max=(\d+))\n?$")


def enabled() -> bool:
    return os.environ.get("PAM_RESOURCE_LIMITS", "1") != "0" and shutil.which("systemd-run") is not None


def prefix(limits: dict | None) -> list[str]:
    """systemd-run 前缀；关掉或没有 systemd 时返回 []。"""
    if not limits or not enabled():
        return []
    props = [a for k, prop in KEYS if str(limits.get(k) or "") for a in ("-p", f"{prop}={limits[k]}")]
    return ["systemd-run", "--user", "--scope", "--quiet", "--collect", *props, "--"] if props else []


def wrap(limits: dict | None, argv: list[str]) -> list[str]:
    """exec 用：加限额前缀，并在命令失败后报告撞了哪项限额（REPORT）。没有限额时原样返回 argv。
    macOS 没有 systemd：用 ulimit 限 CPU 时间和单个文件大小（[exec] cpu_time_s / file_size_mb，默认 3600 秒 / 8192 MB）。
    内存和进程数在 macOS 上限不了：ulimit -v 不支持，ulimit -u 按整个用户计数、会连带用户自己的程序。"""
    pre = prefix(limits)
    if pre:
        return [*pre, "/bin/sh", "-c", REPORT, "sh", *argv]
    if limits and sys.platform == "darwin" and os.environ.get("PAM_RESOURCE_LIMITS", "1") != "0":
        cpu, fsz = int(limits.get("cpu_time_s") or 3600), int(limits.get("file_size_mb") or 8192)
        return ["/bin/sh", "-c", f'ulimit -t {cpu}; ulimit -f {fsz * 2048}; exec "$@"', "sh", *argv]
    return argv


def note(text: str, limits: dict | None) -> tuple[str, str]:
    """(去掉 MARK 行的输出, 给模型的说明)；输出末尾没有 MARK 行时说明为空串。"""
    m = _MARK_RE.search(text)
    if not m:
        return text, ""
    lim = limits or {}
    mem, tasks = lim.get("memory_max") or "?", lim.get("tasks_max") or "?"
    said = []
    if m.group(1) == "unknown":
        said.append(f"命令被强制杀掉了（退出码 137），可能是超过了内存限额 {mem}。")
    if int(m.group(2) or 0):
        said.append(f"这条命令里有进程超过内存限额 {mem}，被系统杀掉了。")
    if int(m.group(3) or 0):
        said.append(f"这条命令开的线程 / 进程数撞到了上限 {tasks}，新线程起不来（常见报错：Resource temporarily unavailable、Cannot fork）。")
    said.append("原样重跑还会这样，换个省的做法：减少线程数（ffmpeg 在每个输入前和输出前都加 -threads 2，再加 -filter_threads 2 -filter_complex_threads 2）、"
                "一次只处理一个文件、分段处理后再拼接。")
    return text[: m.start()], "".join(said)


def env(base: dict) -> dict:
    """systemd-run --user 要靠 XDG_RUNTIME_DIR 找到用户 bus；精简过的子进程环境里补上。"""
    if "XDG_RUNTIME_DIR" not in base and "DBUS_SESSION_BUS_ADDRESS" not in base and not oscompat.WINDOWS:  # Windows 没有 systemd
        d = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{oscompat.user_key()}"
        if os.path.isdir(d):
            return {**base, "XDG_RUNTIME_DIR": d}
    return base


def wrapper(real: str, limits: dict | None, dirpath: Path) -> str | None:
    """Playwright 不支持给浏览器加命令前缀：写一个 exec systemd-run … <real> "$@" 的脚本当 executable_path。
    scope 模式 systemd-run 在当前进程里 exec，pid 和管道 fd（--remote-debugging-pipe）都原样继承。"""
    pre = prefix(limits)
    if not pre:
        return None
    dirpath.mkdir(parents=True, exist_ok=True)
    p = dirpath / "chromium-limited.sh"
    quoted = " ".join("'" + a.replace("'", "'\\''") + "'" for a in [*pre, real])
    p.write_text(f"#!/bin/sh\nexec {quoted} \"$@\"\n", encoding="utf-8")
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return str(p)
