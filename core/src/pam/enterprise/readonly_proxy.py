# 跨用户只读代理 + Fail-Closed 审计 + 透明留痕（WP-11 / 契约 D）。
#
# 顺序是这套东西的全部意义，改顺序就等于拆掉它：
#   ① 校验管理员模式（没有/过期 → 401，什么都还没读）
#   ② 把这次查阅写进哈希链审计并 fsync（写不进去 → 503，业务数据一个字节都不返回）
#   ③ 才去读目标资源
#   ④ 读成功后往目标项目的 .familiar/access_log.jsonl 追一条透明记录（项目主人自己能看见「谁、何时、为什么」）
#   ⑤ 返回数据
#
# 写操作在这个面上不存在：write_file / update_project_settings / send_message 三个入口一律
# 403 readonly_admin_violation —— 不是「忘了实现」，而是「管理面只读」这条规矩的唯一表达方式。
#
# import 时只定义类型；不读文件、不开 socket、不注册方法。
from __future__ import annotations

import hashlib
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from . import audit_chain, break_glass, policy_loader
from .errors import BAD_REQUEST, NOT_FOUND, OS_PERMISSION_DENIED, READONLY_ADMIN_VIOLATION, GovError, rpc_guard

ACCESS_LOG_DIR = ".familiar"
ACCESS_LOG_NAME = "access_log.jsonl"
TEXT_LIMIT_DEFAULT = 1 * 1024 * 1024


@dataclass(frozen=True)
class ReadRequest:
    """一次跨用户查阅。target_project 是目标项目的根（已解析过的绝对路径由调用方给）。"""

    target_project: Path
    resource_path: str
    target_user: str = ""  # default-ok: 空串 = 调用方没说是哪个用户（审计里留空）；跨用户隔离靠 target_project 钉死根目录 + 审计，不靠这个字段
    admin_id: str = break_glass.DEFAULT_ADMIN_ID
    reason: str = ""

    def root(self) -> Path:
        return Path(self.target_project)


@dataclass(frozen=True)
class ReadResult:
    resource_path: str
    text: str
    size: int
    sha256: str
    truncated: bool
    audit: Mapping[str, Any]
    access_entry: Mapping[str, Any]


def _iso(now: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now))


def resolve_resource(request: ReadRequest) -> Path:
    """把资源路径钉死在目标项目根里：../ 出去了、软链指到别处了，一律 bad_request。"""
    raw_root = str(request.target_project or "").strip()
    if not raw_root or raw_root == ".":
        # Path("") 与 Path(".") 都是「管理进程自己的 cwd」：不拦住就等于「没给项目也能读任意相对路径」，
        # 审计里还会把 target_project 记成 cwd（事后查不出到底看了谁的东西）。
        raise GovError(BAD_REQUEST, "要读哪个项目（target_project 不能空）", param="target_project")
    if not Path(raw_root).expanduser().is_absolute():
        # 相对路径跟着进程 cwd 走：同一份审计在两台机器上指向不同的东西，审计等于没写。
        raise GovError(BAD_REQUEST, "target_project 要写绝对路径", param="target_project")
    root = Path(raw_root).expanduser().resolve()
    raw = str(request.resource_path or "").strip()
    if not raw:
        raise GovError(BAD_REQUEST, "要看哪个资源（resource_path 不能空）", param="resource_path")
    target = (root / raw).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise GovError(BAD_REQUEST, "资源路径跑到项目外面去了", resource_path=raw) from None
    return target


def access_log_path(project_root: Path | str) -> Path:
    return Path(project_root) / ACCESS_LOG_DIR / ACCESS_LOG_NAME


def _write_transparent(project_root: Path | str, entry: Mapping[str, Any]) -> dict[str, Any]:
    """目标是项目主人可见的透明记录。写不进去同样 Fail-Closed（没留痕就不算查阅成功）。"""
    return audit_chain.append(entry, path=access_log_path(project_root))


def _read_text(target: Path, limit: int) -> tuple[str, int, bool]:
    try:
        with open(target, "rb") as handle:
            blob = handle.read(limit + 1)
    except FileNotFoundError:
        raise GovError(NOT_FOUND, "没有这个资源", resource_path=str(target.name)) from None
    except PermissionError as error:
        raise GovError(OS_PERMISSION_DENIED, f"系统不让读（{error.strerror or error}）", resource_path=str(target.name)) from None
    except IsADirectoryError:
        raise GovError(BAD_REQUEST, "这个路径是目录，读目录用 list_tree", resource_path=str(target.name)) from None
    except OSError as error:
        raise GovError(BAD_REQUEST, f"读不出来（{error.strerror or error}）", resource_path=str(target.name)) from None
    truncated = len(blob) > limit
    return blob[:limit].decode("utf-8", "replace"), len(blob[:limit]), truncated


def read(
    request: ReadRequest,
    *,
    audit_path: Path | str,
    clock: break_glass.Clock | None = None,
    policy: policy_loader.EnterprisePolicy | None = None,
    limit: int | None = None,
) -> ReadResult:
    """读一个跨用户资源。审计先落盘、数据后返回；任何一步不成立都不返回数据。"""
    token = break_glass.require_active(clock=clock)          # ① 没有管理员模式：401
    target = resolve_resource(request)
    cap = int(limit or min(policy_loader.max_bundle_bytes(policy), TEXT_LIMIT_DEFAULT))
    now = break_glass.STATE.now()
    audit_entry = {
        "kind": "cross_user_read",
        "admin_id": token.admin_id,
        "break_glass_id": token.token_id,
        "reason": request.reason or token.reason,
        "target_user": request.target_user,
        "target_project": str(request.root().expanduser().resolve()),
        "resource_path": request.resource_path,
        "ts": _iso(now),
    }
    written = audit_chain.append(audit_entry, path=audit_path)  # ② 写不进去：503，下面一行都不执行
    text, size, truncated = _read_text(target, cap)             # ③ 才读
    access_entry = {
        "kind": "access",
        "admin_id": token.admin_id,
        "break_glass_id": token.token_id,
        "reason": audit_entry["reason"],
        "resource_path": request.resource_path,
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "ts": audit_entry["ts"],
    }
    written_access = _write_transparent(request.root(), access_entry)  # ④ 透明留痕（项目主人可见）
    return ReadResult(
        resource_path=request.resource_path,
        text=text,
        size=size,
        sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        truncated=truncated,
        audit=written,
        access_entry=written_access,
    )


def list_tree(
    request: ReadRequest,
    *,
    audit_path: Path | str,
    clock: break_glass.Clock | None = None,
    depth: int = 2,
) -> dict[str, Any]:
    """列目标项目里的资源（只出相对路径与大小，不出内容）。同样是「先审计、后返回」。"""
    token = break_glass.require_active(clock=clock)
    root = request.root().expanduser().resolve()
    base = resolve_resource(request)
    if not base.exists():
        raise GovError(NOT_FOUND, "没有这个目录", resource_path=request.resource_path)
    entry = {
        "kind": "cross_user_list",
        "admin_id": token.admin_id,
        "break_glass_id": token.token_id,
        "reason": request.reason or token.reason,
        "target_user": request.target_user,
        "target_project": str(root),
        "resource_path": request.resource_path,
        "ts": _iso(break_glass.STATE.now()),
    }
    written = audit_chain.append(entry, path=audit_path)
    rows: list[dict[str, Any]] = []
    budget = max(1, int(depth))
    for current, dirs, files in os.walk(base):
        here = Path(current)
        rel_dir = here.relative_to(root).as_posix()
        if rel_dir.count("/") >= budget:
            dirs[:] = []
        for name in sorted(files):
            full = here / name
            try:
                size = full.stat().st_size
            except OSError:
                size = None
            rows.append({"path": (here / name).relative_to(root).as_posix(), "size": size})
    access = _write_transparent(root, {
        "kind": "access",
        "admin_id": token.admin_id,
        "break_glass_id": token.token_id,
        "reason": entry["reason"],
        "resource_path": request.resource_path,
        "ts": entry["ts"],
    })
    return {"rows": rows, "count": len(rows), "audit": written, "access_entry": access}


def read_access_log(project_root: Path | str) -> list[dict[str, Any]]:
    """项目主人自己看到的「管理员查阅记录」（标准版项目页的读接口就用这个）。"""
    return audit_chain.read_entries(access_log_path(project_root))


def verify_access_log(project_root: Path | str) -> tuple[bool, int | None]:
    return audit_chain.verify(access_log_path(project_root))


# ---------------------------------------------------------------- 写操作：一律不存在
def _readonly_violation(op: str, **extra: Any) -> GovError:
    return GovError(READONLY_ADMIN_VIOLATION, "管理面只读：不能替别人写东西", op=op, **extra)


def write_file(*args: Any, **kwargs: Any) -> None:
    """管理员跨用户写文件：403（没有实现，也不会有实现）。"""
    raise _readonly_violation("write_file")


def update_project_settings(*args: Any, **kwargs: Any) -> None:
    raise _readonly_violation("update_project_settings")


def send_message(*args: Any, **kwargs: Any) -> None:
    raise _readonly_violation("send_message")


def delete_resource(*args: Any, **kwargs: Any) -> None:
    raise _readonly_violation("delete_resource")


READONLY_OPS = {
    "write_file": write_file,
    "update_project_settings": update_project_settings,
    "send_message": send_message,
    "delete_resource": delete_resource,
}


def guard_write(op: str, **extra: Any) -> None:
    """给将来的写入口留一个统一闸：认识的 op 走 READONLY_OPS 里那份替身，不认识的也拦（默认拒绝）。

    动作名只有一张表（READONLY_OPS）：加一个写方法时必须同时登记，否则这里就落不到它的替身上 ——
    少登记不会变成「悄悄放行」，因为两条路最后都是 403。
    """
    name = str(op or "unknown")
    stub = READONLY_OPS.get(name)
    if stub is not None:
        stub(**extra)
    raise _readonly_violation(name, **extra)


def routes(app: Any) -> "list[Any]":
    """跨用户只读的三个方法。写方法也登记，但它的唯一行为就是 403（端上拿得到明确理由）。"""
    from ..base.rpc_base import Route

    def _audit_path(params: dict) -> Path:
        given = (params or {}).get("audit_path")
        return Path(given) if given else break_glass.audit_log_path(app.state_dir if hasattr(app, "state_dir") else None)

    async def cross_user_read(params: dict, conn: Any) -> dict[str, Any]:
        p = params or {}
        request = ReadRequest(
            target_project=Path(p.get("target_project") or ""),
            resource_path=str(p.get("resource_path") or ""),
            target_user=str(p.get("target_user") or ""),
            reason=str(p.get("reason") or ""),
        )
        result = read(request, audit_path=_audit_path(p))
        return {"resource_path": result.resource_path, "text": result.text, "size": result.size,
                "sha256": result.sha256, "truncated": result.truncated, "audit": dict(result.audit)}

    async def cross_user_list(params: dict, conn: Any) -> dict[str, Any]:
        p = params or {}
        request = ReadRequest(
            target_project=Path(p.get("target_project") or ""),
            resource_path=str(p.get("resource_path") or "."),
            target_user=str(p.get("target_user") or ""),
            reason=str(p.get("reason") or ""),
        )
        return dict(list_tree(request, audit_path=_audit_path(p)))

    async def cross_user_write(params: dict, conn: Any) -> dict[str, Any]:
        p = params or {}
        guard_write(str(p.get("op") or "write_file"), target_user=str(p.get("target_user") or ""))
        return {}  # pragma: no cover - guard_write 总是抛

    return [
        Route("admin.cross_user.read", rpc_guard(cross_user_read), owner="U27-enterprise-governance", kind="read"),
        Route("admin.cross_user.list", rpc_guard(cross_user_list), owner="U27-enterprise-governance", kind="read"),
        Route("admin.cross_user.write", rpc_guard(cross_user_write), owner="U27-enterprise-governance", kind="write"),
    ]
