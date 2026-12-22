# Break-Glass 显式切换（WP-10 / 契约 D）。
#
# 规矩只有三条，但每条都要在代码里硬住：
#   ① 必须有理由：reason 去空白后 ≥ 6 个字符，否则 bad_request；
#   ② 时长有上限：ttl_minutes ∈ [1, 120]，默认 30；
#   ③ 令牌只在内存：模块级一份状态，不进磁盘、不进 SQLite、不进配置文件。进程一退就没了（重启即失效），
#      到期由时钟判定自动撤销，不需要任何清理线程。
#
# 时钟可注入：`enter(..., clock=...)` / `set_clock(...)` 让测试把 30 分钟推过去，不用真等。
# import 时只建一个空状态对象，不读文件、不开 socket、不注册方法；方法表由 routes(app) 显式给出，装配期才调用。
from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .errors import BAD_REQUEST, TOKEN_EXPIRED, TOKEN_INVALID, GovError, rpc_guard

DEFAULT_TTL_MINUTES = 30
MAX_TTL_MINUTES = 120
MIN_REASON_CHARS = 6
DEFAULT_ADMIN_ID = "os-admin"
BANNER_KIND = "break_glass"

Clock = Callable[[], float]


@dataclass(frozen=True)
class BreakGlassToken:
    """管理员模式的一次授权。只在内存里活，frozen 是为了没人能就地改到期时间。"""

    token_id: str
    admin_id: str
    reason: str
    issued_at: float
    expires_at: float
    ttl_minutes: int

    def remaining_seconds(self, now: float) -> int:
        return max(0, int(self.expires_at - now))

    def expired(self, now: float) -> bool:
        return now >= self.expires_at

    def to_dict(self, now: float) -> dict[str, Any]:
        return {
            "token_id": self.token_id,
            "admin_id": self.admin_id,
            "reason": self.reason,
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
            "ttl_minutes": self.ttl_minutes,
            "remaining_seconds": self.remaining_seconds(now),
            "expired": self.expired(now),
        }


def normalise_reason(reason: object) -> str:
    """理由校验：必须是字符串、去空白后够长。不合格直接 bad_request（HTTP 400）。"""
    if not isinstance(reason, str):
        raise GovError(BAD_REQUEST, "理由要写成文字", param="reason")
    text = reason.strip()
    if len(text) < MIN_REASON_CHARS:
        raise GovError(BAD_REQUEST, f"理由至少要 {MIN_REASON_CHARS} 个字", param="reason")
    return text


def normalise_ttl(ttl_minutes: object) -> int:
    """时长校验：整数分钟，1 到 120。不合格直接 bad_request。"""
    if isinstance(ttl_minutes, bool) or not isinstance(ttl_minutes, int):
        if isinstance(ttl_minutes, str) and ttl_minutes.strip().isdigit():
            ttl_minutes = int(ttl_minutes.strip())
        else:
            raise GovError(BAD_REQUEST, "时长要写成整数分钟", param="ttl_minutes")
    ttl = int(ttl_minutes)
    if ttl < 1 or ttl > MAX_TTL_MINUTES:
        raise GovError(BAD_REQUEST, f"时长只能取 1 到 {MAX_TTL_MINUTES} 分钟", param="ttl_minutes")
    return ttl


class BreakGlassState:
    """管理员模式的全部内存态。一个进程一份（ADMIN 进程里就是 STATE）。"""

    def __init__(self, clock: Clock | None = None) -> None:
        self._clock: Clock = clock or time.time
        self._token: BreakGlassToken | None = None
        self.entered_count = 0

    # ---------- 时钟 ----------
    def set_clock(self, clock: Clock | None) -> None:
        self._clock = clock or time.time

    def now(self) -> float:
        return float(self._clock())

    # ---------- 读当前态 ----------
    def current(self) -> BreakGlassToken | None:
        """活着的令牌；过期的当场丢掉（不留残影，也不写任何地方）。"""
        token = self._token
        if token is None:
            return None
        if token.expired(self.now()):
            self._token = None
            return None
        return token

    def require(self) -> BreakGlassToken:
        """管理动作的入口检查。没有 = token_invalid(401)，过期 = token_expired(401)。"""
        token = self._token
        if token is None:
            raise GovError(TOKEN_INVALID, "没有处于管理员模式")
        if token.expired(self.now()):
            self._token = None
            raise GovError(TOKEN_EXPIRED, "管理员模式已到期")
        return token

    def status(self) -> dict[str, Any]:
        now = self.now()
        token = self.current()
        if token is None:
            return {"active": False, "banner": None, "admin_id": None, "reason": None, "remaining_seconds": 0}
        info = token.to_dict(now)
        info["active"] = True
        info["banner"] = {
            "kind": BANNER_KIND,
            "dismissible": False,  # 红条不可关：只能「一键退出管理员模式」
            "reason": token.reason,
            "admin_id": token.admin_id,
            "remaining_seconds": info["remaining_seconds"],
            "expires_at": token.expires_at,
        }
        return info

    # ---------- 进 / 出 ----------
    def enter(self, reason: object, ttl_minutes: object = DEFAULT_TTL_MINUTES, *, admin_id: str = DEFAULT_ADMIN_ID) -> dict[str, Any]:
        text = normalise_reason(reason)
        ttl = normalise_ttl(ttl_minutes)
        now = self.now()
        token = BreakGlassToken(
            token_id=secrets.token_hex(8),
            admin_id=str(admin_id or DEFAULT_ADMIN_ID),
            reason=text,
            issued_at=now,
            expires_at=now + ttl * 60,
            ttl_minutes=ttl,
        )
        self._token = token
        self.entered_count += 1
        return self.status()

    def exit(self) -> dict[str, Any]:
        had = self._token is not None
        self._token = None
        out = self.status()
        out["had_session"] = had
        return out


# 整机只有 1 个管理进程，所以状态就是模块级一份。
STATE = BreakGlassState()


def set_clock(clock: Clock | None) -> None:
    """测试用：把时钟换掉（传 None 回到真时钟）。"""
    STATE.set_clock(clock)


def reset_state() -> dict[str, Any]:
    """模拟进程重启：内存态直接丢掉，令牌随之失效（磁盘上没有任何东西可恢复）。"""
    STATE.__init__()  # 就是要把这一份状态清空（复用同一个对象，状态外的引用不失效）
    return STATE.status()


def enter(reason: object, ttl_minutes: object = DEFAULT_TTL_MINUTES, *, admin_id: str = DEFAULT_ADMIN_ID, clock: Clock | None = None) -> dict[str, Any]:
    if clock is not None:
        STATE.set_clock(clock)
    return STATE.enter(reason, ttl_minutes, admin_id=admin_id)


def status(*, clock: Clock | None = None) -> dict[str, Any]:
    if clock is not None:
        STATE.set_clock(clock)
    return STATE.status()


def exit(*, clock: Clock | None = None) -> dict[str, Any]:
    if clock is not None:
        STATE.set_clock(clock)
    return STATE.exit()


def require_active(*, clock: Clock | None = None) -> BreakGlassToken:
    if clock is not None:
        STATE.set_clock(clock)
    return STATE.require()


def audit_entry_for(token: BreakGlassToken, *, kind: str, **fields: Any) -> dict[str, Any]:
    """跨用户动作的审计行骨架：谁、以什么理由、什么时候。"""
    entry: dict[str, Any] = {
        "kind": kind,
        "admin_id": token.admin_id,
        "break_glass_id": token.token_id,
        "reason": token.reason,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(token.issued_at)),
    }
    entry.update(fields)
    return entry


def routes(app: Any) -> "list[Any]":
    """admin.break_glass.* 三个方法（只在 enterprise 装配时由接线代码调用；import 本模块不注册任何东西）。"""
    from ..base.rpc_base import Route

    async def break_glass_enter(params: dict, conn: Any) -> dict[str, Any]:
        return STATE.enter((params or {}).get("reason"), (params or {}).get("ttl_minutes", DEFAULT_TTL_MINUTES))

    async def break_glass_status(params: dict, conn: Any) -> dict[str, Any]:
        return STATE.status()

    async def break_glass_exit(params: dict, conn: Any) -> dict[str, Any]:
        return STATE.exit()

    return [
        Route("admin.break_glass.enter", rpc_guard(break_glass_enter), owner="U27-enterprise-governance", kind="write"),
        Route("admin.break_glass.status", rpc_guard(break_glass_status), owner="U27-enterprise-governance", kind="read"),
        Route("admin.break_glass.exit", rpc_guard(break_glass_exit), owner="U27-enterprise-governance", kind="write"),
    ]


def audit_log_path(data_dir: Path | str | None = None) -> Path:
    """管理面审计链的默认位置（装配时可覆盖；测试一律显式传路径）。"""
    base = Path(data_dir) if data_dir is not None else Path.home() / ".familiar-admin"
    return base / "audit_chain.jsonl"


__all__ = [
    "BANNER_KIND", "BreakGlassState", "BreakGlassToken", "DEFAULT_ADMIN_ID", "DEFAULT_TTL_MINUTES",
    "MAX_TTL_MINUTES", "MIN_REASON_CHARS", "STATE", "audit_entry_for", "audit_log_path",
    "enter", "exit", "normalise_reason", "normalise_ttl", "require_active", "reset_state", "routes",
    "set_clock", "status",
]
