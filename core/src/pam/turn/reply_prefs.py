# 回复进行中再发话怎么处理的偏好（M39）：queue 排队（默认）/ steer 并进正在跑的这一轮（界面上叫「插入」）。
# 存在 kv `reply.busy_send`；缺省取 policies/reply.toml [queue] busy_send_default。chat.stream 的 `mode` 缺省时读它。
from __future__ import annotations

from typing import TYPE_CHECKING

from ..base import design
from ..base.rpc_base import Route, RpcError

if TYPE_CHECKING:
    from ..app import App

KV = "reply.busy_send"
CHOICES = ("queue", "steer")


def default() -> str:
    d = str(design.policy("reply").get("queue.busy_send_default", "queue"))
    return d if d in CHOICES else CHOICES[0]


def get(app: "App") -> str:
    v = app.db.kv_get(KV)
    return v if v in CHOICES else default()


def update(app: "App", busy_send: str) -> dict:
    if busy_send not in CHOICES:
        raise ValueError(("没有这一项：" if getattr(app.cfg, "language", "zh") != "en" else "Unknown option: ") + str(busy_send))
    app.db.kv_set(KV, busy_send)
    return settings(app)


def settings(app: "App") -> dict:
    return {"busy_send": get(app), "default": default(), "choices": list(CHOICES)}


def routes(app) -> "list[Route]":

    async def prefs_get(p, conn):
        return settings(app)

    async def prefs_update(p, conn):
        p = p or {}
        if not isinstance(p.get("busy_send"), str):
            raise RpcError("bad_request", "缺少参数：busy_send")
        return update(app, p["busy_send"])

    return [
        Route("reply.prefs.get", prefs_get, owner="U13-agent-turn", kind="read"),
        Route("reply.prefs.update", prefs_update, owner="U13-agent-turn", kind="write")]
