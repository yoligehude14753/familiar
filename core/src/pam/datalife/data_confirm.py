# 恢复、导入、重置前的确认（R3-37 补：网页没配登录口令时）。用法：confirms(app).request / list / decide / status / cancel / consume。
# 有另一台已登录的设备：发 data.confirm.requested，在那台上点「允许」（同新设备登录的做法，access.py）；
# 没有别的设备：要发起的这端手动输入 PHRASE，且从发起起至少等 WAIT_S 秒才认（倒计时在 Core 这边算，端上只显示）。
# 一次确认只认一次、只认发起它的那台设备和那一种操作；5 分钟没用完就作废。只在内存里，Core 重启后要重新确认。
from __future__ import annotations

import secrets
import time
from typing import TYPE_CHECKING

from ..identity.auth import PLATFORMS

if TYPE_CHECKING:
    from ..app import App
    from ..store.events import EventBus

PHRASE = "删除全部数据"
WAIT_S = 10
TTL_S = 300
OPS = ("import", "restore", "reset")
REQUESTED = "data.confirm.requested"
DECIDED = "data.confirm.decided"
_clock = time.monotonic  # 测试挪这个


class ConfirmError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class DataConfirm:
    def __init__(self, app: "App", bus: "EventBus"):
        self.app = app
        self.bus = bus
        self.items: dict[str, dict] = {}  # confirm_id → {node, name, op, mode, created, status}

    def _sweep(self) -> None:
        t = _clock()
        for cid, r in list(self.items.items()):
            if t - r["created"] > TTL_S + 60:
                del self.items[cid]
            elif r["status"] == "pending" and t - r["created"] > TTL_S:
                r["status"] = "expired"
                self.bus.emit(DECIDED, {"confirm_id": cid, "status": "expired"})

    def others(self, node_id: str) -> list[dict]:
        """除 node_id 以外还登录着的本人设备（没移除、有没过期的令牌；不算内部登录）。"""
        auth = self.app.auth
        return [d for d in auth.devices() if d["node_id"] != node_id and d["platform"] in PLATFORMS and auth.has_live_tokens(d["node_id"])]

    def request(self, node_id: str, op: str, name: str = "") -> dict:
        if op not in OPS:
            raise ConfirmError("bad_request", f"op 取 {OPS}")
        if not node_id:
            raise ConfirmError("verify_required", "这个登录不能发起确认")
        self._sweep()
        for cid, r in list(self.items.items()):  # 同一台设备只留最新一个
            if r["node"] == node_id and r["status"] == "pending":
                self._close(cid, "cancelled")
        others = self.others(node_id)
        cid = "dcf_" + secrets.token_hex(8)
        self.items[cid] = {"node": node_id, "name": (name or "")[:60], "op": op, "mode": "device" if others else "typed",
                           "created": _clock(), "status": "pending"}
        left = TTL_S
        if others:
            self.bus.emit(REQUESTED, self._view(cid))
            return {"confirm_id": cid, "mode": "device", "devices": [d["name"] or "" for d in others], "expires_in": left}
        return {"confirm_id": cid, "mode": "typed", "phrase": PHRASE, "wait_s": WAIT_S, "expires_in": left}

    def _view(self, cid: str) -> dict:
        r = self.items[cid]
        return {"confirm_id": cid, "op": r["op"], "from": r["name"], "expires_in": max(0, int(TTL_S - (_clock() - r["created"])))}

    def _close(self, cid: str, status: str) -> None:
        r = self.items[cid]
        r["status"] = status
        if r["mode"] == "device":
            self.bus.emit(DECIDED, {"confirm_id": cid, "status": status})

    def list(self, node_id: str) -> list[dict]:
        """给别的设备弹窗用：等着在设备上确认的，不含这台自己发起的。"""
        self._sweep()
        return [self._view(cid) for cid, r in self.items.items() if r["status"] == "pending" and r["mode"] == "device" and r["node"] != node_id]

    def decide(self, cid: str, node_id: str, allow: bool) -> str:
        self._sweep()
        r = self.items.get(cid)
        if not r or r["status"] != "pending" or r["mode"] != "device":
            raise ConfirmError("not_found", "这个确认已处理或已过期")
        if not node_id or node_id == r["node"]:
            raise ConfirmError("forbidden", "要在另一台设备上确认")
        self._close(cid, "approved" if allow else "denied")
        return r["status"]

    def cancel(self, cid: str, node_id: str) -> None:
        r = self.items.get(cid)
        if r and r["node"] == node_id and r["status"] == "pending":
            self._close(cid, "cancelled")

    def consume(self, cid: str, node_id: str, op: str, phrase: object = None) -> None:
        """恢复 / 导入 / 重置时验这个确认：对了就作废（只用一次），不对抛 ConfirmError。"""
        self._sweep()
        r = self.items.get(cid)
        if not r or r["node"] != node_id or r["op"] != op or r["status"] in ("expired", "cancelled", "used"):
            raise ConfirmError("verify_required", "确认已过期，请重新确认")
        if r["mode"] == "device":
            if r["status"] == "denied":
                raise ConfirmError("confirm_denied", "另一台设备上拒绝了")
            if r["status"] != "approved":
                raise ConfirmError("confirm_pending", "还没在另一台设备上允许")
        else:
            if not isinstance(phrase, str) or phrase.strip() != PHRASE:
                raise ConfirmError("verify_failed", f"请输入「{PHRASE}」")
            left = WAIT_S - (_clock() - r["created"])
            if left > 0:
                raise ConfirmError("confirm_wait", f"再等 {max(1, round(left))} 秒")
        r["status"] = "used"


def confirms(app: "App") -> DataConfirm:
    c = getattr(app, "_data_confirm", None)
    if c is None:
        c = app._data_confirm = DataConfirm(app, app.bus)
    return c
