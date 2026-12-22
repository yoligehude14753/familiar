# 本机多标准用户实例发现器（WP-09）：管理面要能看见这台电脑上有几个人的实例、各自的数据在哪、最后动过是什么时候。
#
# 只读：扫 root 下的用户目录，看有没有 Familiar 的数据目录标记；不读别人项目内容、不起进程、不发请求。
# root 默认是本机的用户目录根（/Users 或 /home），测试传临时目录进来即可。
# import 时只定义常量；不读文件、不开 socket。
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from .errors import BAD_REQUEST, GovError

# 数据目录候选（第一个命中的算这个用户的实例数据目录）。
INSTANCE_MARKERS = (".familiar", ".pam", "Library/Application Support/Familiar")
VERSION_FILE = "VERSION"
# 不当作「用户目录」看的系统目录（macOS / Linux 都有）。
SYSTEM_DIRS = frozenset({"Shared", "Guest", "Public", "lost+found", "root"})


def default_root() -> Path:
    """/Users（macOS）或 /home（Linux）；Windows 没有这套东西，交给调用方显式传。"""
    for candidate in ("/Users", "/home"):
        path = Path(candidate)
        if path.is_dir():
            return path
    return Path.home().parent


def _marker_of(home: Path) -> Path | None:
    for marker in INSTANCE_MARKERS:
        candidate = home / marker
        if candidate.is_dir():
            return candidate
    return None


def _last_seen(data_dir: Path) -> float | None:
    newest: float | None = None
    try:
        for entry in os.scandir(data_dir):
            try:
                stamp = entry.stat().st_mtime
            except OSError:
                continue
            if newest is None or stamp > newest:
                newest = stamp
    except OSError:
        return None
    return newest


def _version_of(data_dir: Path) -> str | None:
    for name in (VERSION_FILE, "version.json"):
        path = data_dir / name
        try:
            text = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if text:
            return text[:200]
    return None


def describe_instance(home: Path, *, clock: float | None = None) -> dict[str, Any] | None:
    """一个用户目录的实例摘要；没有数据目录返回 None（这个人没装 / 没跑过）。"""
    data_dir = _marker_of(home)
    if data_dir is None:
        return None
    seen = _last_seen(data_dir)
    now = time.time() if clock is None else float(clock)
    return {
        "user": home.name,
        "home": str(home),
        "data_dir": str(data_dir),
        "version": _version_of(data_dir),
        "last_seen": seen,
        "idle_seconds": None if seen is None else max(0, int(now - seen)),
        "present": True,
    }


def list_instances(root: Path | str | None = None, *, clock: float | None = None) -> list[dict[str, Any]]:
    """这台电脑上所有标准用户的实例摘要（按用户名排序）。root 不存在 → 空列表。"""
    base = Path(root).expanduser() if root is not None else default_root()
    if not base.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    try:
        homes = sorted((p for p in base.iterdir() if p.is_dir()), key=lambda p: p.name.lower())
    except OSError as error:
        raise GovError(BAD_REQUEST, f"列不出用户目录（{error.strerror or error}）", root=str(base)) from None
    for home in homes:
        if home.name in SYSTEM_DIRS or home.name.startswith("."):
            continue
        row = describe_instance(home, clock=clock)
        if row is not None:
            rows.append(row)
    return rows


def summary(root: Path | str | None = None, *, clock: float | None = None) -> dict[str, Any]:
    rows = list_instances(root, clock=clock)
    return {
        "root": str(Path(root).expanduser() if root is not None else default_root()),
        "count": len(rows),
        "users": [row["user"] for row in rows],
        "instances": rows,
    }
