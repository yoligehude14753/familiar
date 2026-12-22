# avatar 工具：形象的情绪状态。（X35 拆分，纯搬家）
from __future__ import annotations

from typing import TYPE_CHECKING

from ...chat import soul
from ...base.tool_api import Action, ToolContext, action_tool
from .. import ToolRegistry

if TYPE_CHECKING:
    from ...app import App


CS = frozenset({"chat", "side"})  # 写类 / 只在用户对话里


async def _avatar_get(app: "App", ctx: "ToolContext", a: dict) -> dict:
    snap = app.soul.snapshot(ctx.session_id)
    s = app.soul.slots.get(ctx.session_id)
    return {"state": (snap.get("states") or [{}])[0], "moods": soul.tool_moods(), "gestures": list(soul.ACTIONS),
            "max_per_turn": soul.tool_max(), "used_this_turn": s.tool_calls if s else 0}


async def _avatar_set(app: "App", ctx: "ToolContext", a: dict) -> dict:
    # 形象动作原来叫 action，和工具的 action 撞名：新参数叫 gesture；旧名调用（avatar.set_state{action:"wave"}）的 action 若是形象动作也认
    g = a.get("gesture") or (a.get("action") if a.get("action") in soul.ACTIONS else "")
    return app.soul.tool_state(ctx.session_id, {**a, "action": g or ""})


def _avatar_params() -> dict:
    schema = soul._tool_params()
    props = schema["properties"]
    props["gesture"] = props.pop("action")
    return schema


def _avatar_desc() -> str:
    return soul._tool_desc().replace("只回 ok。", "gesture 是可选的形象动作。只回 ok。")


def register(reg: ToolRegistry) -> None:
    T = reg.register
    T(action_tool("avatar", "你的形象（情绪状态）。", {
        "get": Action(_avatar_get, {}, description="看形象当前的情绪状态、能设的情绪和动作、这一轮还能设几次。", audiences=CS),
        "set_state": Action(_avatar_set, params_fn=_avatar_params, desc_fn=_avatar_desc, audiences=CS,
                            ends_turn_with_text=True, resident=True,
                            available=lambda app, ctx: bool(soul.tool_moods()) and soul.tool_max() > 0),
    }, summary="形象：看当前情绪、给形象设情绪和动作", no_consequence=True, approval="never"))
