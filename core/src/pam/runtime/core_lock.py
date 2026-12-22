# 一个数据目录只允许一个 Core（第二轮定稿 R6；docs/design/one-core.md）。
# <data_dir>/core.lock 上的排他文件锁：拿到锁的进程才打开 App、才跑启动恢复。锁随进程退出由系统释放，被 kill -9 也不会留下死锁。
# <data_dir>/core.json（0600）写持有者：pid、角色（serve / daemon / cli）、命令、端口、本机回环口令。别的 pam 命令读它决定怎么做：
#   持有者是 serve → 经本机回环请它执行（cli_local）；daemon → 没有回环入口，说清楚后退出；cli → 另一条命令行在用，等它结束。
from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path

from ..base import oscompat

LOCK_NAME = "core.lock"
INFO_NAME = "core.json"
BRIEF_WAIT_S = 2.0  # 探测 / 刚拿到锁还没写信息的持有者，最多等这么久（再不放手就按「已有 Core」处理）
WAIT_HOLDER_S = 20.0  # 持有者正在退出（关停上限 shutdown.LIMIT_S）或是一条短命令行时，起服务的等它这么久


class Held(Exception):
    """锁被别的进程持有。info 是 core.json 里的持有者（读不到为空 dict）。"""

    def __init__(self, info: dict):
        super().__init__(f"已经有一个 Core 在跑（pid {info.get('pid', '?')}）")
        self.info = info


def _try_lock(fd: int) -> bool:
    try:
        return oscompat.lock_nb(fd)
    except OSError:
        return False


def _unlock(fd: int) -> None:
    oscompat.unlock(fd)


def read_info(data_dir: Path) -> dict:
    try:
        v = json.loads((Path(data_dir) / INFO_NAME).read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


class CoreLock:
    """用法：lock = CoreLock.acquire(data_dir, role="serve", cmd="serve")；lock.update(port=…)；lock.release()。拿不到抛 Held。"""

    def __init__(self, data_dir: Path, fd: int, info: dict):
        self.data_dir, self.fd, self.info = data_dir, fd, info

    @classmethod
    def try_acquire(cls, data_dir, role: str, cmd: str = "") -> "CoreLock":
        d = Path(data_dir)
        d.mkdir(parents=True, exist_ok=True)
        fd = os.open(d / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600)
        if not _try_lock(fd):
            os.close(fd)
            raise Held(read_info(d))
        lock = cls(d, fd, {"pid": os.getpid(), "role": role, "cmd": cmd, "started_at": time.time()})
        lock._write()
        return lock

    @classmethod
    def acquire(cls, data_dir, role: str, cmd: str = "", wait_s: float = WAIT_HOLDER_S, sleep=time.sleep) -> "CoreLock":
        """起服务的用：持有者正在退出（stopping）或是一条命令行（cli）时等一会儿；其余直接抛 Held。"""
        start = time.monotonic()
        deadline = start + wait_s
        while True:
            try:
                return cls.try_acquire(data_dir, role, cmd)
            except Held as h:
                if time.monotonic() >= deadline:
                    raise
                # 探测（holder：别的命令只想看一眼有没有持有者）瞬间也会拿锁；或持有者刚拿到锁还没写 core.json：都是一眨眼的事，不是「已经有 Core 在跑」
                brief = h.info.get("role") == "probe" or not h.info
                if brief and time.monotonic() >= start + BRIEF_WAIT_S:
                    raise
                if not (h.info.get("stopping") or h.info.get("role") == "cli" or brief):
                    raise
            sleep(0.5 if time.monotonic() - start > BRIEF_WAIT_S else 0.05)

    def _write(self) -> None:
        oscompat.write_atomic(self.data_dir / INFO_NAME, json.dumps(self.info, ensure_ascii=False), mode=0o600)

    def update(self, **kv) -> None:
        self.info.update(kv)
        self._write()

    def serve_ready(self, port: int) -> str:
        """网关开始监听后调用：生成这次进程的本机回环口令，写进 core.json（只有同一用户读得到），返回给网关核对。"""
        token = secrets.token_urlsafe(32)
        self.update(port=int(port), token=token, ready=True)
        return token

    def release(self) -> None:
        if self.fd < 0:
            return
        try:
            if read_info(self.data_dir).get("pid") == os.getpid():
                (self.data_dir / INFO_NAME).unlink(missing_ok=True)
        except OSError:
            pass
        _unlock(self.fd)
        os.close(self.fd)
        self.fd = -1


def holder(data_dir) -> dict | None:
    """不拿锁、只看：有进程持有这个数据目录就回它的 core.json（读不到为 {}），没有回 None。"""
    try:
        lock = CoreLock.try_acquire(data_dir, role="probe")
    except Held as h:
        return h.info
    lock.release()
    return None


def describe(info: dict) -> str:
    pid = info.get("pid", "?")
    role = info.get("role")
    if role == "cli":
        return f"另一条 pam 命令（pam {info.get('cmd') or ''}，pid {pid}）正在用这个数据目录，等它结束再试"
    if role == "daemon":
        return f"已经有一个 Core 在跑（pam daemon，pid {pid}）"
    return f"已经有一个 Core 在跑（pid {pid}）"
