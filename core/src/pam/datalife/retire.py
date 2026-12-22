# 本机的 Core 退休（docs/design/one-core-per-user.md §3.2）：这台电脑（Mac / Windows）上的设备加入了别处已有的 Familiar 之后，
# 这台电脑自己的 Core 不再随应用启动、不再占端口，数据移进存档、一个字节都不删。
# 做法：<data_dir>/retired.json 是退休标记；除标记、存档目录、锁文件和日志外，数据目录里的东西全部移进 <data_dir>/archive/retired-<时间>/。
# `pam serve` / `pam daemon` 看到标记就不起（退出码 4）：launchd 的 KeepAlive、Windows 的看护、开发时留下的启动命令再怎么拉，也不会再开一个独立的 Core。
# 要回来：`pam retire --undo`（把最近一份存档移回去、去掉标记）。
# 用法：retire.read(data_dir) -> dict | None；retire.retire(data_dir, to=host_id) -> 存档路径；retire.undo(data_dir)。
# 命令行：pam retire [--to HOST_ID] [--undo] [--data-dir …]（Core 还在跑会拒绝：先停掉）。
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

from ..base import oscompat
from ..runtime.core_lock import INFO_NAME, LOCK_NAME

MARKER = "retired.json"
ARCHIVE = "archive"
EXIT_CODE = 4  # pam serve / daemon 因为已退休不起
# 留在原地的：标记、存档、数据目录锁（持有中）、持有者信息、日志（退休后还要能查为什么）
STAY = {MARKER, ARCHIVE, LOCK_NAME, INFO_NAME, "pam-core.log", "pam-core.pid", "logs"}


def read(data_dir) -> dict | None:
    """退休标记的内容；没退休（没有标记、读不出来也算没有）返回 None。"""
    try:
        v = json.loads((Path(data_dir) / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return v if isinstance(v, dict) else None


def describe(info: dict, data_dir) -> str:
    to = f"（已加入的 Familiar：{info['to']}）" if info.get("to") else ""
    return f"这个数据目录已经退休{to}，不再启动。数据在 {Path(data_dir) / ARCHIVE}，没有删。要恢复：pam retire --undo --data-dir {data_dir}"


def retire(data_dir, to: str = "", why: str = "joined", clock=time.time) -> Path:
    """把数据目录里的数据移进存档并写退休标记；返回存档目录。调用方先确认 Core 没在跑（pam retire 拿着数据目录锁调这个）。
    已经退休过：不再移（标记里的 to / why 更新），返回最近一份存档。"""
    d = Path(data_dir)
    d.mkdir(parents=True, exist_ok=True)
    now = clock()
    existing = read(d)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    dest = d / ARCHIVE / f"retired-{stamp}"
    moved: list[str] = []
    if existing is None:
        dest.mkdir(parents=True, exist_ok=True)
        for p in sorted(d.iterdir()):
            if p.name in STAY:
                continue
            shutil.move(str(p), str(dest / p.name))
            moved.append(p.name)
    else:
        latest = latest_archive(d)
        dest = latest if latest is not None else dest
        moved = list(existing.get("moved") or [])
    oscompat.write_atomic(d / MARKER, json.dumps({"v": 1, "at": int(now * 1000), "to": to, "why": why, "archive": dest.name, "moved": moved},
                                                 ensure_ascii=False), mode=0o600)
    return dest


def latest_archive(data_dir) -> Path | None:
    root = Path(data_dir) / ARCHIVE
    try:
        dirs = sorted(p for p in root.iterdir() if p.is_dir() and p.name.startswith("retired-"))
    except OSError:
        return None
    return dirs[-1] if dirs else None


def undo(data_dir) -> Path:
    """取消退休：把标记里记的那份存档移回数据目录、去掉标记。数据目录里已经有同名的东西（退休后又新建了）时拒绝，不覆盖。"""
    d = Path(data_dir)
    info = read(d)
    if info is None:
        raise ValueError("这个数据目录没有退休")
    src = d / ARCHIVE / str(info.get("archive") or "")
    if not src.is_dir():
        raise ValueError(f"找不到存档 {src}")
    clash = [p.name for p in src.iterdir() if (d / p.name).exists()]
    if clash:
        raise ValueError(f"数据目录里已经有同名的 {'、'.join(clash)}，没有恢复（先处理它们）")
    for p in sorted(src.iterdir()):
        shutil.move(str(p), str(d / p.name))
    try:
        src.rmdir()
        (d / ARCHIVE).rmdir()  # 空了才删，里面还有别的存档就留着
    except OSError:
        pass
    (d / MARKER).unlink(missing_ok=True)
    return d


def main(data_dir, to: str = "", undo_it: bool = False) -> int:
    """pam retire 的实现：拿数据目录锁（Core 在跑就拒绝），移 / 还数据。返回退出码。"""
    import sys

    from ..runtime.core_lock import CoreLock, Held, describe as lock_describe

    d = Path(data_dir)
    try:
        lock = CoreLock.try_acquire(d, role="cli", cmd="retire")
    except Held as h:
        print(f"错误：{lock_describe(h.info)}；先停掉它再退休（Mac：launchctl bootout；Windows：先退出看护）", file=sys.stderr)
        return 3
    try:
        if undo_it:
            try:
                undo(d)
            except ValueError as e:
                print(f"错误：{e}", file=sys.stderr)
                return 1
            print(f"已取消退休，数据在 {d}")
            return 0
        if not (d / "pam.db").exists() and read(d) is None:
            print(f"{d} 里没有 Familiar 的数据，不用退休")
            return 0
        dest = retire(d, to=to)
        print(f"已退休：数据移进了 {dest}，没有删；pam serve 不会再从这个数据目录启动")
        return 0
    finally:
        lock.release()
