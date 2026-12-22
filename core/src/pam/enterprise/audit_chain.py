# Fail-Closed 哈希链审计（WP-11 / 契约 D）。
#
# 每行一条记录：{...业务字段..., "prev_hash": 上一行的 entry_hash, "entry_hash": sha256(prev_hash + canonical_json)}
#   canonical_json = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
#   参与哈希的 payload = 除 entry_hash 以外的全部字段（含 prev_hash）
# 写入顺序就是安全顺序：先 append 落盘 + os.fsync 成功，调用方拿到返回之后才去读业务数据。
# 写不进去（目录只读 / 磁盘满 / 权限不够 / 上一行坏了）一律抛 audit_write_failed，绝不静默跳过。
#
# 单写者：模块内一把锁，保证 prev_hash 链在同一个进程里线性（跨进程单写者由「整机只有 1 个管理进程」保证）。
# 纯标准库；import 时只建一把锁，不读文件、不开 socket。
from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Any, Iterable, Mapping

from .errors import AUDIT_WRITE_FAILED, GovError

GENESIS = "0" * 64
LINE_FIELDS = ("prev_hash", "entry_hash")
_TAIL_BYTES = 64 * 1024
_LOCK = threading.Lock()


def canonical_json(payload: Mapping[str, Any]) -> str:
    """参与哈希的规范化写法：键排序、无多余空白、不转义中文（同一份数据只有一个字节形态）。"""
    return json.dumps(dict(payload), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def entry_hash(prev_hash: str, payload: Mapping[str, Any]) -> str:
    """entry_hash = sha256(prev_hash + canonical_json(payload))。"""
    body = canonical_json({k: v for k, v in payload.items() if k != "entry_hash"})
    return hashlib.sha256((prev_hash + body).encode("utf-8")).hexdigest()


def _tail_text(path: Path) -> str:
    """文件末尾最后一条非空记录（读尾部 64 KB 就够，不用整份读）。文件不存在 = 空串。"""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            if size == 0:
                return ""
            handle.seek(max(0, size - _TAIL_BYTES))
            chunk = handle.read()
    except FileNotFoundError:
        return ""
    except OSError as error:
        raise GovError(AUDIT_WRITE_FAILED, f"审计日志读不出来（{error.strerror or error}）", path=str(path)) from None
    lines = [line for line in chunk.decode("utf-8", "replace").split("\n") if line.strip()]
    return lines[-1] if lines else ""


def tail_hash(path: Path | str) -> str:
    """链尾的 entry_hash；空文件 / 文件不存在 = GENESIS。尾行解析不了 → Fail-Closed（不往坏链上再挂一行）。"""
    last = _tail_text(Path(path))
    if not last:
        return GENESIS
    try:
        row = json.loads(last)
    except ValueError:
        raise GovError(AUDIT_WRITE_FAILED, "审计日志末行不是合法记录，拒绝继续追加", path=str(path)) from None
    if not isinstance(row, dict) or not isinstance(row.get("entry_hash"), str):
        raise GovError(AUDIT_WRITE_FAILED, "审计日志末行缺 entry_hash，拒绝继续追加", path=str(path))
    return str(row["entry_hash"])


def _require_writable(target: Path) -> None:
    """审计存储必须「现在就能写」：目录要能建/换文件，已存在的日志要能追加。

    只读目录 + 已存在的日志文件是一个真会踩到的组合：O_APPEND 不碰目录项，所以 append 照样成功，
    于是「审计目录不可写」这件事被悄悄放过、业务数据照样返回 —— Fail-Closed 变成假成立。
    这里做一次显式预检，把那条路堵死（磁盘满由 os.write 的 ENOSPC 兜）。
    """
    parent = target.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise GovError(AUDIT_WRITE_FAILED, f"审计目录建不出来（{error.strerror or error}）", path=str(target)) from None
    if not os.access(parent, os.W_OK | os.X_OK):
        raise GovError(AUDIT_WRITE_FAILED, f"审计目录不可写（{parent}），没有审计就不返回数据", path=str(target))
    if target.exists() and not os.access(target, os.W_OK):
        raise GovError(AUDIT_WRITE_FAILED, f"审计日志不可写（{target}），没有审计就不返回数据", path=str(target))


def append(entry: Mapping[str, Any], *, path: Path | str) -> dict[str, Any]:
    """追加一条记录并 fsync。返回真正写进去的那一行（含 prev_hash / entry_hash）。

    先算、后写、写完 fsync：fsync 没成功就不算写成，直接抛 audit_write_failed。
    """
    target = Path(path)
    payload: dict[str, Any] = {k: v for k, v in dict(entry).items() if k != "entry_hash"}
    with _LOCK:
        payload["prev_hash"] = tail_hash(target)
        payload["entry_hash"] = entry_hash(payload["prev_hash"], payload)
        line = (canonical_json(payload) + "\n").encode("utf-8")
        _require_writable(target)
        try:
            handle = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        except OSError as error:
            raise GovError(AUDIT_WRITE_FAILED, f"审计日志写不进去（{error.strerror or error}）", path=str(target)) from None
        try:
            os.write(handle, line)
            os.fsync(handle)
        except OSError as error:
            raise GovError(AUDIT_WRITE_FAILED, f"审计日志落盘失败（{error.strerror or error}）", path=str(target)) from None
        finally:
            os.close(handle)
        return payload


def read_entries(path: Path | str) -> list[dict[str, Any]]:
    """按行读出全部记录（坏行跳过并记成 {"__unparsed__": 原文}，校验用 verify）。文件不存在 = 空。"""
    target = Path(path)
    try:
        raw = target.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return []
    except OSError as error:
        raise GovError(AUDIT_WRITE_FAILED, f"审计日志读不出来（{error.strerror or error}）", path=str(target)) from None
    rows: list[dict[str, Any]] = []
    for line in raw.split("\n"):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            rows.append({"__unparsed__": line})
            continue
        rows.append(row if isinstance(row, dict) else {"__unparsed__": line})
    return rows


def verify(path: Path | str) -> tuple[bool, int | None]:
    """校验整条链。返回 (是否完好, 断点行号)；完好时行号是 None（第 1 行从 1 数）。

    逐行查三件事：① 这一行的 prev_hash 等于上一行的 entry_hash；② 重算的 entry_hash 与存的一致；
    ③ 这一行是合法 JSON 对象。任一条不成立就是断点 —— 改一个字节都会在这里暴露。
    """
    expected_prev = GENESIS
    for lineno, row in enumerate(read_entries(path), start=1):
        if "__unparsed__" in row:
            return False, lineno
        stored_prev, stored_hash = (row.get(field) for field in LINE_FIELDS)
        if not (isinstance(stored_prev, str) and isinstance(stored_hash, str)):
            return False, lineno
        if stored_prev != expected_prev:
            return False, lineno
        if entry_hash(stored_prev, row) != stored_hash:
            return False, lineno
        expected_prev = stored_hash
    return True, None


def count(path: Path | str) -> int:
    return len(read_entries(path))


def describe(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """给 CLI / Admin Console 看的一行一条摘要（不外泄业务正文）。"""
    out: list[dict[str, Any]] = []
    for row in rows:
        out.append({
            "ts": row.get("ts"),
            "kind": row.get("kind"),
            "admin_id": row.get("admin_id"),
            "target_user": row.get("target_user"),
            "resource_path": row.get("resource_path"),
            "entry_hash": row.get("entry_hash"),
        })
    return out
