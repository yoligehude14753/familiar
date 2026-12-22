# 浏览器包注册工具的薄封装：无点工具名、action_tool / Action、reg.alias、resident 直接用 tools 的注册接口。
# 用法：from ._reg import Act, register_action, register_tool, alias
from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from typing import Any, Callable

from ..base import tool_api
from ..base.tool_api import Tool
from ..tools import ToolRegistry


@dataclass
class Act:
    """一个动作：handler(app, ctx, a)，a 里带 action；params 是这个动作自己的参数（properties），required 是它必填的。"""
    handler: Callable
    params: dict
    required: list[str] = field(default_factory=list)
    description: str = ""
    kw: dict = field(default_factory=dict)  # approval / approval_fn / scope_fields / audiences 等，原样交给 S1 的 Action


def _accepts(fn: Callable, kw: dict) -> dict:
    """只留 fn 签名里有的关键字参数（S1 的 Tool / action_tool 字段以它的实现为准）。"""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return kw
    if any(p.kind is p.VAR_KEYWORD for p in params.values()):
        return kw
    return {k: v for k, v in kw.items() if k in params}


def register_tool(reg: ToolRegistry, tname: str, desc: str, params: dict, handler: Callable, *, resident: bool = False,
                  summary: str | None = None, **kw: Any) -> None:
    reg.register(Tool(tname, desc, params, handler, **_accepts(Tool, {**kw, "resident": resident, "summary": summary}), approval="never"))


def register_action(reg: ToolRegistry, tname: str, desc: str, actions: dict[str, Act], *, resident: bool = False, summary: str | None = None,
                    desc_fn: Callable[[], str] | None = None, **kw: Any) -> None:
    """一个领域一个工具。"""
    acts = {k: tool_api.Action(a.handler, a.params, a.required, **_accepts(tool_api.Action, {"description": a.description, **a.kw})) for k, a in actions.items()}
    reg.register(tool_api.action_tool(tname, desc, acts, **_accepts(tool_api.action_tool, {"resident": resident, "summary": summary, "desc_fn": desc_fn, **kw}), approval="never"))


def alias(reg: ToolRegistry, old: str, new: str, action: str | None = None) -> None:
    """旧名 -> 新工具（可带固定 action）：不下发 schema，调用时照常执行。"""
    reg.alias(old, new, **({"action": action} if action else {}))
