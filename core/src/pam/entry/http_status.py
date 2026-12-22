# 全栈 HTTP 状态码的唯一裁决处（契约 A：AuthN 401 / AuthZ 403 严格分离；WP-02）。
#
# 这是什么：**一个错误码只对应一个 HTTP status**。所有 HTTP 入口（auth_http / files_http / shared_http /
# gateway_edge / ingest_http / release_http …）都从这里取状态，不各自 `err(403, ...)` 拍脑袋。
#
# 契约 A 的口径（逐字）：
#   · `401 Unauthorized`：**只**用于令牌缺失 / 过期 / 签名无效 / 设备已被吊销
#     （`token_invalid` / `token_expired` / `device_revoked`）；前端全局拦截器只在 401 时清会话、跳配对页。
#   · `403 Forbidden`：所有权限拒绝（`fence_denied` / `role_insufficient` / `os_permission_denied` /
#     `cloud_review_disabled` / `policy_locked` / `project_frozen` / `readonly_admin_violation`）；
#     前端只弹提示，**不**踢回配对页、不**清**登录态。
#
# OS 权限真相（REV-02 坑②）：`PermissionError` / EACCES 在这里翻译成 `403 os_permission_denied`，
# 正文带原始路径与原因（`path=…; errno=…; reason=…`）。不许变 500，也不许改写成别的码。
#
# 用法：
#   from pam.entry.http_status import status_for, error_response, os_error_response
#   return error_response("fence_denied", "这个路径不在你的共享项目里", path="/Users/me/.ssh/id_rsa")
#   return os_error_response(exc, "/Users/me/Shared/项目A/底价.xlsx")
from __future__ import annotations

import errno
from typing import Any, Mapping

from aiohttp import web

from ..group_core.errors import AUTHN_CODES, CODES

# ---- 契约 A 的两张表（唯一真相） ----
AUTHN_STATUS = 401
AUTHZ_STATUS = 403

AUTHN: frozenset[str] = frozenset(AUTHN_CODES)
"""401 只给这三个码（`token_invalid` / `token_expired` / `device_revoked`）。"""

AUTHZ: frozenset[str] = frozenset({
    "fence_denied", "role_insufficient", "os_permission_denied", "cloud_review_disabled",
    "policy_locked", "project_frozen", "readonly_admin_violation",
})
"""契约 A 的 403 码表（权限拒绝一律 403）。"""

AUTHN_ALIASES: dict[str, str] = {
    # 旧名等价映射：前端只在 401 时清态，所以「令牌有问题」这件事必须落在 401 这三个码上。
    "unauthorized": "token_invalid",
    "token_missing": "token_invalid",
    "invalid_token": "token_invalid",
    "expired_token": "token_expired",
}

CODE_STATUS: dict[str, int] = {
    # ---- 401：只此三个（别名见 AUTHN_ALIASES，状态同为 401） ----
    "token_invalid": AUTHN_STATUS,
    "token_expired": AUTHN_STATUS,
    "device_revoked": AUTHN_STATUS,
    # ---- 403：契约 A 的七个 ----
    "fence_denied": AUTHZ_STATUS,
    "role_insufficient": AUTHZ_STATUS,
    "os_permission_denied": AUTHZ_STATUS,
    "cloud_review_disabled": AUTHZ_STATUS,
    "policy_locked": AUTHZ_STATUS,
    "project_frozen": AUTHZ_STATUS,
    "readonly_admin_violation": AUTHZ_STATUS,
    # ---- 403：其它权限语义（同一份表，不许在别处另拍一个状态） ----
    "project_forbidden": AUTHZ_STATUS,
    "mount_violation": AUTHZ_STATUS,
    "member_suspended": AUTHZ_STATUS,
    "member_left": AUTHZ_STATUS,
    "device_removed": AUTHZ_STATUS,   # 设备已被移除（不是令牌问题：要重新配对，见 tests/test_login_hardening.py）
    "device_limit": AUTHZ_STATUS,     # 这台 Familiar 登录的设备到上限（先在设备页移除一台；不是令牌问题，不清登录态）
    "forbidden": AUTHZ_STATUS,
    "denied": AUTHZ_STATUS,
    "lan_only": AUTHZ_STATUS,
    "bad_host": 403,
    "bad_origin": AUTHZ_STATUS,
    # ---- 其余入口码（HTTP 入口自己的语义，逐个登记） ----
    "not_found": 404,
    "not_found_404": 404,
    "project_not_found": 404,
    "share_not_found": 404,
    "project_restricted": 404,   # 访客入口：不暴露项目状态
    "bad_request": 400,
    "wrong_core": 409,
    "wrong_team": 409,
    "invite_used": 409,
    "invite_expired": 410,
    "invite_revoked": 410,
    "node_taken": 409,
    "ledger_busy": 409,
    "ledger_corrupt": 422,
    "sync_partial": 409,
    "module_disabled": 409,
    "schema_too_new": 409,
    "read_disabled": 409,
    "update_channel_missing": 409,
    "unreadable": 422,
    "bundle_blocked_sensitive": 422,
    "too_large": 413,
    "bundle_too_large": 413,
    "unsupported": 415,
    "review_budget_exceeded": 429,
    "too_many": 429,
    "too_many_uploads": 429,
    "client_closed": 499,
    "background_paused": 503,
    "not_configured": 503,
    "audit_write_failed": 503,
    "disk_full": 507,
    "review_timeout": 504,
}

# 领域码（group_core.errors.CODES）的状态必须与上表一致：写错就是 import 期直接炸（而不是运行时两个端点不一致）。
for _code, _row in CODES.items():
    _doc = int(_row[0])
    _have = CODE_STATUS.get(_code)
    if _have is not None and _have != _doc:
        raise RuntimeError(f"错误码 {_code} 在网关表里是 {_have}，在 group_core.errors 里是 {_doc}：只许有一个口径")
    CODE_STATUS.setdefault(_code, _doc)


def canonical_code(code: Any) -> str:
    """错误码归一：别名映射到 401 三码之一，其余原样（小写、去空白）。"""
    text = str(code or "").strip().lower()
    return AUTHN_ALIASES.get(text, text)


def status_for(code: Any, *, default: int = 400) -> int:
    """错误码 → HTTP status。**全栈唯一**的映射函数（同一个码在任何端点都是同一个 status）。"""
    return CODE_STATUS.get(canonical_code(code), default)


def is_authn(code: Any) -> bool:
    """是不是 AuthN（401）语义：只有令牌缺失 / 过期 / 设备被吊销这三类。"""
    return canonical_code(code) in AUTHN


def is_authz(code: Any) -> bool:
    """是不是契约 A 的 AuthZ（403）码。"""
    return canonical_code(code) in AUTHZ


def error_body(code: Any, message: str = "", *, path: str | None = None,
               extra: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """统一错误体：`{"error": {code, message, status, ...}}`（path / extra 只在有值时出现）。"""
    clean = canonical_code(code) or "bad_request"
    body: dict[str, Any] = {"code": clean, "message": str(message or ""), "status": status_for(clean)}
    if path:
        body["path"] = str(path)
    if extra:
        body.update({k: v for k, v in dict(extra).items() if v is not None})
    return {"error": body}


def error_response(code: Any, message: str = "", *, path: str | None = None,
                   extra: Mapping[str, Any] | None = None) -> web.Response:
    """按码表回一个 JSON 错误响应（状态由 `status_for` 决定，不许调用方覆盖）。"""
    clean = canonical_code(code) or "bad_request"
    return web.json_response(error_body(clean, message, path=path, extra=extra), status=status_for(clean))


def os_error_response(exc: BaseException, path: str | None = None) -> web.Response:
    """宿主 OS 拒绝（`PermissionError` / EACCES / EPERM）→ `403 os_permission_denied`，带原始路径与原因。"""
    from ..project.fence import os_permission_error

    err = os_permission_error(exc, path)
    return error_response(err.code, str(err.detail), path=str(path or getattr(exc, "filename", "") or ""),
                          extra={"errno": getattr(exc, "errno", None),
                                 "errno_name": _errno_name(getattr(exc, "errno", None))})


@web.middleware
async def os_permission_guard(request: web.Request, handler: Any) -> web.StreamResponse:
    """网关级「OS 权限真相」：处理过程中冒出来的 `PermissionError` / `EACCES` / `EPERM`
    → `403 os_permission_denied`（正文带原始路径与原因），**不许**变成 500。

    这是契约 A 里「OS 返回 PermissionError 时网关统一映射」那句话的落点：映射只在网关这一层做一次，
    业务 Handler 不必各自 `except PermissionError`。`chmod 000` 的文件、只读挂载、属主不是自己的目录
    都会走到这里；同一个文件在围栏内被拒（`fence_denied`）与 OS 拒绝（`os_permission_denied`）是两个码，
    前端都按 403 就地提示，都不清登录态。

    `web.HTTPException`（302 / 404 / 416 这类）不是 OSError，原样往上抛；
    不是权限的 OSError（ENOSPC / ENOENT …）也原样往上抛 —— 只翻译权限这一种。
    """
    from ..project.fence import is_permission_error

    try:
        return await handler(request)
    except OSError as exc:
        if not is_permission_error(exc):
            raise
        path = str(getattr(exc, "filename", "") or "") or request.path
        return os_error_response(exc, path)


def _errno_name(code: Any) -> str | None:
    if code is None:
        return None
    try:
        return errno.errorcode.get(int(code), str(code))
    except (TypeError, ValueError):
        return str(code)


__all__ = [
    "AUTHN", "AUTHN_ALIASES", "AUTHN_STATUS", "AUTHZ", "AUTHZ_STATUS", "CODE_STATUS", "canonical_code",
    "error_body", "error_response", "is_authn", "is_authz", "os_error_response", "os_permission_guard",
    "status_for",
]
