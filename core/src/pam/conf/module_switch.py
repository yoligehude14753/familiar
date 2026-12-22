# 助理在聊天里替用户开关功能模块（T-325，docs/design/modules.md「助理替你开关」）。setup.module 调这里。
# 只认用户本人在聊天里说的（tools.source_error，原则 25）；打开默认关的（实验项）、关「数据来源」（ingest）或「主动消息」（proactive）
# 先出确认卡（sentinel 卡 kind=module，每次都问、不留授权）；其余直接改。改完挂一张 module_switch 卡：一行结果 +「撤销」（modules.undo）。
# 应用锁只能在上了锁的那台设备上关，助理不替别的设备关。
# 用法：await switch(app, ctx, "feed", False) -> 给模型的结果；undo(app, presentation_id) -> 撤销后的卡状态
from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from ..store.db import now

if TYPE_CHECKING:
    from ..app import App
    from ..base.tool_api import ToolContext

CONFIRM_OFF = ("ingest", "proactive")  # 关掉前要确认的（D15 / D16）
KIND = "module_switch"
TOOL = "setup.module"
APP_LOCK = "app_lock"


def needs_confirm(app: "App", mid: str, on: bool) -> bool:
    s = app.modules.specs[mid]
    return not s.default if on else mid in CONFIRM_OFF


def would_change(app: "App", mid: str, on: bool) -> list[str]:
    """这次开 / 关会连带变的其他模块：打开时一并打开的关着的依赖；关掉时跟着失效的开着的下游。"""
    m = app.modules
    if on:
        return [r for r in m.requirements(mid) if not m.enabled(r) and not m.specs[r].core]
    return [d for d in m.specs if d != mid and m.enabled(d) and mid in m.requirements(d)]


def card_args(app: "App", mid: str, on: bool) -> dict:
    pub = app.modules.public()
    also = would_change(app, mid, on)
    return {"id": mid, "name": pub[mid]["name"], "on": on, "summary": pub[mid]["summary"],
            "experimental": bool(pub[mid].get("experimental")), "also": [{"id": x, "name": pub[x]["name"]} for x in also]}


def card(a: dict) -> dict:
    """approval_card.card_of 的 setup.module 分支：确认卡的全部内容，端上照 D11 版式画（标题 / 它做什么 / 会带来什么 / 本次只改什么 / 一个主按钮）。"""
    return {"kind": "module", "id": str(a.get("id") or ""), "name": str(a.get("name") or ""), "on": bool(a.get("on")),
            "summary": str(a.get("summary") or ""), "experimental": bool(a.get("experimental")),
            "also": [x for x in a.get("also") or [] if isinstance(x, dict)],
            "recipient": str(a.get("id") or ""), "recipient_display": str(a.get("name") or ""), "body": "", "attachments": [], "editable": False}


def _result(app: "App", ctx: "ToolContext", mid: str, on: bool, r: dict) -> dict:
    pub = app.modules.public()
    also = r["requirements_enabled"] if on else r["dependents_disabled"]
    data = {"id": mid, "name": pub[mid]["name"], "on": on, "also": [{"id": x, "name": pub[x]["name"]} for x in also],
            "requirements_enabled": list(r["requirements_enabled"])}
    p = app.presentations.create(KIND, data, ctx.session_id)
    return {"id": mid, "enabled": app.modules.enabled(mid), "changed": r["changed"], "embed_token": p["embed_token"],
            "note": "已经改好了。用一句话告诉他改了什么，卡片上有「撤销」；把 embed_token 原样写进回复。"}


async def switch(app: "App", ctx: "ToolContext", mid: str, on: bool) -> dict:
    from ..tools import source_error

    mods = app.modules
    if mid not in mods.specs:
        return {"error": f"没有模块 {mid}（不给 id 先列出来看）"}
    if mods.specs[mid].core:
        return {"error": f"{mid} 是基础功能，不能关"}
    if on and mods.locked(mid):  # 没做完的功能（registry hidden）：照实说，不去翻配置、不换别的办法
        return {"error": "这个功能还没做好，现在不能打开", "reply": "告诉他：这个功能 Familiar 还没做好，暂时用不了，不用设置；不要去翻配置文件、也不要换别的办法做。"}
    if err := source_error(app, ctx, TOOL if on else TOOL + ".off", "开关功能"):  # 打开会放宽 → strict；关掉只会收紧 → loose
        return {"error": err}
    if mid == APP_LOCK and not on:
        return {"error": "应用锁只能在上了锁的那台设备上关", "reply": "告诉他：应用锁只能在上了锁的那台设备上关，在那台的 设置 › 应用锁 里解锁后关掉。"}
    if app.modules.enabled(mid) == on and not would_change(app, mid, on):
        return {"id": mid, "enabled": on, "changed": [], "note": "本来就是这样，没改"}
    if needs_confirm(app, mid, on):
        tool = app.tools.get(TOOL)
        gate = await app.sentinel.gate_for_turn(replace(tool, approval="ask"), card_args(app, mid, on), ctx)
        if not gate.allowed:
            return {"id": mid, "enabled": app.modules.enabled(mid), "changed": [], "decision": gate.decision,
                    "note": f"{gate.refusal('改开关')}，开关保持原样" + ("" if gate.spoke else "；不要再问")}
    try:
        r = app.modules.set(mid, on)
    except (KeyError, ValueError) as e:
        return {"error": str(e).strip("'\"")}
    return _result(app, ctx, mid, on, r)


def undo(app: "App", pid: str) -> dict:
    """modules.undo：把 module_switch 卡记下的那次改动改回去；已撤销过的原样返回。打开的撤销 = 关掉它和这次一并打开的依赖；关掉的撤销 = 重新打开（下游自己回来）。"""
    p = app.presentations.get(pid)
    if p["kind"] != KIND:
        raise ValueError("只有功能开关结果卡能撤销")
    if p["state"].get("undone"):
        return p["state"]
    d = p["data"]
    mid, on = str(d["id"]), bool(d["on"])
    if mid not in app.modules.specs:
        raise KeyError(f"没有模块 {mid}")
    app.modules.set(mid, not on)
    if on:
        for r in d.get("requirements_enabled") or []:
            if r in app.modules.specs and not app.modules.specs[r].core:
                app.modules.set(r, False)
    state = {**p["state"], "undone": True, "undone_at": int(now() * 1000)}
    app.presentations._update_state(p, state)
    return state
