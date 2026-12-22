# 会话层 RPC（docs/design/user-device-management.md §5 M1–M4、docs/design/identity-system.md）：
#   bulk.ticket            传输连接的票据（X41，60 秒、一次性、绑定当前登录身份和设备；第二条加密连接 hello.mode=bulk 用）
#   auth.logout            登出这台设备：吊销它的全部令牌、本机清会话由端做；设备仍留在名册（离线），可再登录，不记「已移除」
#   auth.logout_others     退出所有其他设备：除这台外所有令牌作废（名册不动）；破坏性操作前证明是本人
#   auth.events.list       最近的登录事件（谁 / 什么设备 / 什么路径 / 何时）
# 身份内核只有 4 条通道：本机免登录、加入链接（Noise，含 device_secret）、设备凭据 /v1/auth/device、刷新令牌。
# 恢复码、6 位跨设备确认、口令登录在本轮已物理删除，这里不再有对应路由。
# 用法：rpc.py 的 DOMAINS 调 routes(app) 登记
from __future__ import annotations

from typing import TYPE_CHECKING

from . import trust
from .auth_security import events as login_events
from ..store.events import DEVICES_UPDATED
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App

REVOKE_DELAY_S = 0.4  # 库里立刻吊销，断开连着的连接往后推一点：回复和通知先发出去


# 破坏性操作（退出其他设备）的身份确认只剩一个条件：「这台设备已登录」（trust.require owner_device，_me 里查过）。
# 口令 / 恢复码已物理删除，原来那条 verify.passphrase / current 分支随之消失；Mac / Android 端自己弹的系统验证
# （verify.device）由端上保证，Core 不再需要验任何东西。


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError

    def _me(conn, what: str) -> str:
        if conn is None:
            raise RpcError("forbidden", f"只有已登录的设备能{what}")
        trust.require(trust.who_of(conn), "owner_device", msg=f"只有已登录的设备能{what}")
        return str(conn.who.get("node_id") or "")

    async def bulk_ticket(p, conn):
        """bulk.ticket（X41）：传输连接的票据（60 秒、只能用一次、绑定当前登录身份和设备）。端在聊天连接上取，再开第二条加密连接（hello.mode = "bulk"）只走大文件的隧道流。"""
        if conn is None:
            raise RpcError("forbidden", "只有已登录的设备能开传输连接")
        return trust.issue_ticket(app, trust.who_of(conn), getattr(conn, "token_hash", ""))

    async def logout(p, conn):
        nid = _me(conn, "退出登录")
        app.auth.logout(nid)
        app.nodes.detach(nid)
        if getattr(app, "apns", None) is not None:  # 登出的 iPhone 不再收推送
            app.apns.unregister(nid)
        app.bus.emit(DEVICES_UPDATED, {"change": "logout", "node_id": nid})
        app.auth.revoked(REVOKE_DELAY_S)  # 回复发出去之后，它连着的连接才断（4401 unauthorized）
        return {}

    async def logout_others(p, conn):
        nid = _me(conn, "退出其他设备")
        n = app.auth.logout_others(nid)
        app.bus.emit(DEVICES_UPDATED, {"change": "logout_others", "node_id": nid})
        app.auth.revoked(REVOKE_DELAY_S)
        return {"signed_out": n}

    async def events_list(p, conn):
        _me(conn, "查看登录记录")
        try:
            limit = int(p.get("limit") or 30)
        except (TypeError, ValueError):
            limit = 30
        return {"events": login_events.recent(app, limit), "this_node_id": conn.who.get("node_id")}

    return [
        Route("bulk.ticket", bulk_ticket, owner="U06-identity-access", kind="write"),
        Route("auth.logout", logout, owner="U06-identity-access", kind="write"),
        Route("auth.logout_others", logout_others, owner="U06-identity-access", kind="write"),
        Route("auth.events.list", events_list, owner="U06-identity-access", kind="read")]
