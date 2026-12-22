# 给在途任务说话（手机 / 浏览器共用一套，M46）：用户的话照常交给主模型，主模型看得到这个对话在途任务的清单（最近发起的排最前、没指明对象时的默认对象），
# 要转给任务就用现成工具（phone.use reply / stop、browser browse 带 task_id / stop），话不是给任务的就当普通聊天，不再有单独的小模型分拣。
# 本文件管三件事：
#   targets(app, sid)       这个会话在途、还能收话的任务，按发起时间倒序（TaskSteerTarget：手机 / 浏览器各一种，包住各自现成的收话 / 停止动作）；
#   context_text(app, sid)  在途任务清单（只写结构化事实），拼进主模型这一轮的上下文（prompts/blocks/runtime/tasks_in_flight.md）；
#   mark / delivered / cancel_pending / ended
#                           话转给任务后，触发这一轮的那条用户消息上记 meta.steer = {target:{kind,id}, as, state}，状态变化发 chat.steer.updated
#                           （状态词和 M39 同一组：queued / delivered / queued_for_next_turn / cancelled / rejected）。
from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Callable, Protocol

from ..base import jsonx
from ..store.events import CHAT_STEER_UPDATED

if TYPE_CHECKING:
    from ..app import App
    from ..base.tool_api import ToolContext

log = logging.getLogger("pam.task_steer")

QUEUED, DELIVERED, NEXT_TURN, CANCELLED, REJECTED = "queued", "delivered", "queued_for_next_turn", "cancelled", "rejected"
STEER, STOP = "steer", "stop"


class TaskSteerTarget(Protocol):
    kind: str
    id: str
    session_id: str
    started_at: float

    def goal(self) -> str: ...
    def progress(self) -> str: ...
    def asking(self) -> dict | None: ...
    async def steer(self, text: str) -> str: ...
    async def stop(self, why: str) -> dict: ...


_PROVIDERS: dict[str, Callable[["App", str], list]] = {}   # 种类 → (app, 会话) → 这个会话在途、还能收话的任务；手机 / 浏览器各自登记（本文件不 import 它们）
_ON_STATE: dict[str, Callable[["App", str, "str | None", str], None]] = {}  # 种类 → (app, 任务 id, 话原文 | None=这件上所有排着的, 新状态)，任务自己的界面（任务卡）跟着改


def register(kind: str, provider: Callable[["App", str], list], on_state: Callable[["App", str, "str | None", str], None] | None = None) -> None:
    """手机 / 浏览器在自己的模块加载时登记：怎么列出在途任务、话的状态变了任务自己的卡怎么跟着改。"""
    _PROVIDERS[kind] = provider
    if on_state is not None:
        _ON_STATE[kind] = on_state


def targets(app: "App", sid: str) -> list[TaskSteerTarget]:
    """这个会话在途、还能收话的任务（手机和浏览器放在一起），按发起时间倒序：最近发起的在最前，没指明对象的话先给它。"""
    out = [t for fn in list(_PROVIDERS.values()) for t in fn(app, sid)]
    return sorted(out, key=lambda t: t.started_at or 0, reverse=True)


def find(app: "App", sid: str, kind: str, tid: str) -> TaskSteerTarget | None:
    return next((t for t in targets(app, sid) if t.kind == kind and t.id == tid), None)


# ---------- 在途任务清单（进主模型这一轮的上下文） ----------
def context_text(app: "App", sid: str) -> str:
    """每件一行：种类、任务 id、目标、做到哪一步、此刻在问用户什么（带问题编号和选项）；第一件写明是默认对象。没有在途任务返回空串（块不拼）。"""
    lines = []
    for i, t in enumerate(targets(app, sid)):
        line = f"- {'手机任务' if t.kind == 'phone' else '浏览器任务'} {t.id}｜目标：{app.redactor.redact(t.goal()[:200])}｜做到：{app.redactor.redact(t.progress()[:120])}"
        if (q := t.asking()) is not None:
            opts = ("；选项：" + " / ".join(q["options"])) if q["options"] else ""
            line += f"｜此刻在问用户（问题编号 {q['ask_id']}）：{app.redactor.redact(q['question'])}{opts}"
        if t.kind == "browser":
            line += "｜可用 browser stop 停下"
        if i == 0:
            line += "｜没指明对象时的默认对象"
        lines.append(line)
    return "\n".join(lines)


# ---------- 消息上的记号 ----------
_LEDGER: dict[tuple[str, str], list[dict]] = {}  # (种类, 任务 id) → 排着、还没交给任务的话：[{text, mid, sid, as}]，先进先出


def _set(app: "App", sid: str, mid: str, steer: dict) -> None:
    if not app.session_store.message_meta_merge(mid, {"steer": steer}):
        return
    app.bus.emit(CHAT_STEER_UPDATED, {"session_id": sid, "message_id": mid, "steer": {"target": steer["target"], "state": steer["state"]}})


def mark(app: "App", ctx: "ToolContext", target: TaskSteerTarget, text: str, how: str, state: str) -> None:
    """主模型把话转给任务成功了：在触发这一轮的那条用户消息上记 meta.steer，状态 queued 的话进账，等任务取走时推 delivered。
    只在这一轮是用户本人触发时记（定时 / 主动消息 / 交回的回合没有「用户的那句话」）。"""
    from ..base.tool_api import user_driven

    mid = ctx.turn.get("input_id") if isinstance(getattr(ctx, "turn", None), dict) else None
    if not mid or not user_driven(ctx) or state in (NEXT_TURN, REJECTED):
        return
    steer = {"target": {"kind": target.kind, "id": target.id}, "as": how, "state": state}
    try:
        _set(app, ctx.session_id, mid, steer)
    except Exception:  # 记不上不影响话已经转出去
        log.exception("%s %s 的插入记号没写上", target.kind, target.id)
        return
    if state == QUEUED:
        _LEDGER.setdefault((target.kind, target.id), []).append({"text": text, "mid": mid, "sid": ctx.session_id, "as": how})


def _flip(app: "App", ent: dict, kind: str, tid: str, state: str) -> None:
    try:
        _set(app, ent["sid"], ent["mid"], {"target": {"kind": kind, "id": tid}, "as": ent["as"], "state": state})
    except Exception:
        log.exception("%s %s 的插入状态没更新", kind, tid)


def delivered(app: "App", kind: str, tid: str, texts: list[str]) -> None:
    """任务把这几句取走了：对应消息的 meta.steer.state 改成 delivered（按话的原文对账；不是从聊天转来的话账上没有，忽略）。"""
    if (hook := _ON_STATE.get(kind)) is not None:
        for text in texts:
            hook(app, tid, text, DELIVERED)
    led = _LEDGER.get((kind, tid)) or []
    for text in texts:
        i = next((n for n, e in enumerate(led) if e["text"] == text), None)
        if i is not None:
            _flip(app, led.pop(i), kind, tid, DELIVERED)
    if not led:
        _LEDGER.pop((kind, tid), None)


def cancel_pending(app: "App", kind: str, tid: str, state: str = CANCELLED) -> int:
    """任务被停 / 收尾时账上还没交出去的话：逐条记 cancelled（任务自己收尾后话留给下一件的记 queued_for_next_turn），返回条数。"""
    if (hook := _ON_STATE.get(kind)) is not None:
        hook(app, tid, None, state)
    led = _LEDGER.pop((kind, tid), [])
    for ent in led:
        _flip(app, ent, kind, tid, state)
    return len(led)



def settle_orphans(app: "App") -> int:
    """Core 刚启动：上个进程里排着、没交出去的话（meta.steer.state=queued、对象是手机 / 浏览器任务）。账本和任务的收件箱都在内存里，重启后再没有谁会取走它们：
    逐条记 cancelled，聊天里不再一直写着「排队插入」。返回条数。对象是回合的（kind=turn，排队行在 hybrid_inputs，M39 管）不动。"""
    rows = app.db.all(f"SELECT message_id, session_id, meta FROM messages WHERE role='user' AND {jsonx.sql_meta('meta', '$.steer.state')}='queued'"
                      f" AND {jsonx.sql_meta('meta', '$.steer.target.kind')} IN ('phone', 'browser')")
    n = 0
    for r in rows:
        try:
            steer = json.loads(r["meta"] or "{}").get("steer") or {}
            _set(app, r["session_id"], r["message_id"], {**steer, "state": CANCELLED})
            n += 1
        except Exception:  # 一条写不上不挡别的
            log.exception("重启后清理排着的插话失败（message=%s）", r["message_id"])
    if n:
        log.info("重启后 %d 句转给手机 / 浏览器任务、没来得及交出去的话记 cancelled", n)
    return n
