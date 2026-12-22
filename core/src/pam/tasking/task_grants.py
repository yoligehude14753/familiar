# 「这件事里不再问」一类的临时授权（T-188，权限页「这件事里不再问」）：grants 里 scope_type='turn' 的行，scope_id 是那件事的 turn_id
# （聊天的这一轮回复 = ctx.turn_id，手机任务 = run_id，浏览器任务 = browser_task_id）。这件事结束（turn_id 不再在跑）就失效，不列；
# 撤销就是删掉那一行（grants.revoke），下一次同类动作 match_grant 读不到，重新出卡。
# 显式规则：batch 手机任务内同类动作；task 具体运行内的选择，不从 allow_once 生成。
from __future__ import annotations

import json
from typing import TYPE_CHECKING, Callable

from .sentinel import decided_where, grant_scope_value

if TYPE_CHECKING:
    from ..app import App


_SOURCES: dict[str, Callable[["App"], dict[str, dict]]] = {}  # 种类（chat / phone / browser）-> 回调：三家各自装配时注册，这里不再伸手读它们的内部


def register(kind: str, fn: Callable[["App"], dict[str, dict]]) -> None:
    """注册一种「还在做的事」的来源。fn(app) -> {turn_id: {title, session_id}}；同一种类再注册就替换。"""
    _SOURCES[kind] = fn


def live_turns(app: "App") -> dict[str, dict]:
    """现在还在做的事：turn_id -> {kind: chat / phone / browser, title, session_id}。"""
    out: dict[str, dict] = {}
    for kind, fn in list(_SOURCES.items()):
        for tid, v in fn(app).items():
            out[tid] = {"kind": kind, **v}
    return out


def live(app: "App") -> list[dict]:
    """还在做的事里有效的临时授权，新的在前。"""
    turns = live_turns(app)
    if not turns:
        return []
    q = ",".join("?" for _ in turns)
    rows = app.db.all(f"SELECT * FROM grants WHERE scope_type='turn' AND scope_id IN ({q}) ORDER BY created_at DESC", list(turns))
    out = []
    for g in rows:
        a = app.db.one("SELECT * FROM approvals WHERE approval_id=?", (g["source_approval"],)) if g.get("source_approval") else None
        a = a or {}
        card = _loads(a.get("card"))
        scope = _loads(a.get("scope"))
        channel = card.get("channel") or scope.get("channel") or (g["tool"][8:] if g["tool"].startswith("channel:") else "")
        kind = g["scope_kind"]
        val = grant_scope_value(g) or ""
        if channel == "app":
            what, target, risk = "phone", card.get("recipient_display") or card.get("recipient") or val.rsplit(":", 1)[0], val.rsplit(":", 1)[-1]
        elif kind == "connector_all_actions":
            what, target, risk = "connector", val, ""
        elif kind == "domain" or channel == "web":
            what, target, risk = "web", card.get("recipient") or val, ""
        elif kind in ("recipient", "channel"):
            what, target, risk = "send", (card.get("recipient_display") or val) if kind == "recipient" else "", ""
        else:
            what, target, risk = "tool", "", ""
        decision = a.get("decision") or ""
        how = "batch" if channel == "app" else "task"
        by = _loads(a.get("decided_by"))
        where = decided_where(by, g["effect"] == "allow", app.sentinel.lang) if by.get("via") in ("card", "notification") else None
        out.append({"grant_id": g["grant_id"], "effect": g["effect"], "what": what, "channel": channel, "risk": risk, "target": target,
                    "tool": g["tool"], "upload": bool(card.get("attachments")) and channel == "web", "how": how, "decided_where": where or "",
                    "task": turns[g["scope_id"]], "at": int(g["created_at"] * 1000)})
    return out


def _loads(s: str | None) -> dict:
    try:
        v = json.loads(s) if s else {}
    except ValueError:
        return {}
    return v if isinstance(v, dict) else {}
