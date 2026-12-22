# Enterprise 治理平面的错误口径（契约 D）：码 + HTTP 状态成对出现，别在每个模块里各写一遍。
# 401 只用于「凭据没了 / 过期 / 设备被撤销」，403 用于权限拒绝，503 用于审计写不进去（Fail-Closed）。
# 底座层：只 import 标准库与 pam.base.rpc_base（纯定义，不读文件不开 socket 不注册方法）。
from __future__ import annotations

from typing import Any

# 码字面量集中在这里：contract_scan 的 C1 只认 RpcError("字面量")，本包一律用常量转过去，不在调用点写码。
BAD_REQUEST = "bad_request"
TOKEN_INVALID = "token_invalid"
TOKEN_EXPIRED = "token_expired"
DEVICE_REVOKED = "device_revoked"
READONLY_ADMIN_VIOLATION = "readonly_admin_violation"
AUDIT_WRITE_FAILED = "audit_write_failed"
POLICY_LOCKED = "policy_locked"
CLOUD_REVIEW_DISABLED = "cloud_review_disabled"
OS_PERMISSION_DENIED = "os_permission_denied"
NOT_FOUND = "not_found"

# 码 → HTTP 状态。没登记的码按 500 处理（宁可报内部错，也不假装成功）。
STATUS: dict[str, int] = {
    BAD_REQUEST: 400,
    TOKEN_INVALID: 401,
    TOKEN_EXPIRED: 401,
    DEVICE_REVOKED: 401,
    READONLY_ADMIN_VIOLATION: 403,
    POLICY_LOCKED: 403,
    CLOUD_REVIEW_DISABLED: 403,
    OS_PERMISSION_DENIED: 403,
    NOT_FOUND: 404,
    AUDIT_WRITE_FAILED: 503,
}


class GovError(Exception):
    """治理平面里唯一的异常类型：带码、带状态、带结构化字段。

    处理函数往上抛它，HTTP 路由用 `web.json_response(body, status=e.status)`，RPC 路由用 `e.rpc_error()`
    转成 RpcError（码不变，端上按码出文案）。
    """

    def __init__(self, code: str, message: str = "", **extra: Any) -> None:
        super().__init__(message or code)
        self.code = code
        self.status = STATUS.get(code, 500)
        self.message = message or code
        self.extra: dict[str, Any] = dict(extra)

    def body(self) -> dict[str, Any]:
        out: dict[str, Any] = {"code": self.code, "status": self.status, "message": self.message}
        out.update(self.extra)
        return out

    def rpc_error(self) -> "Any":
        """转成方法表认识的错误（码照旧，附同样字段）。"""
        from ..base.rpc_base import RpcError

        return RpcError(self.code, self.message, **self.extra)

    def __repr__(self) -> str:  # pragma: no cover - 只给日志/调试看
        return f"GovError({self.code!r}, {self.message!r})"


def rpc_guard(fn: "Any") -> "Any":
    """RPC 处理函数的装饰器：GovError → RpcError（保留码），别的异常原样往上抛。"""
    import functools

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return await fn(*args, **kwargs)
        except GovError as error:
            raise error.rpc_error() from None

    return wrapper
