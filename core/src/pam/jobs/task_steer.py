# 给在途任务说话（手机 / 浏览器 / 本地子 agent 共用一套，M46 + Plan 1B）：用户的话照常交给主模型，主模型看得到这个对话在途任务的清单，
# 要转给任务就用现成工具（phone.use reply / stop、browser browse 带 task_id / stop、subagent send / close），话不是给任务的就当普通聊天。
# 本文件管三件事：
#   targets(app, sid)       这个会话在途、还能收话的任务，按发起时间倒序（TaskSteerTarget：手机 / 浏览器 / 子 agent 各一种，包住各自现成的收话 / 停止动作）；
#   context_text(app, sid)  在途任务清单（只写结构化事实：种类、id、能力、目标、进展、此刻在问什么）；多件在途时明确要求指明任务 id，不猜最近一件；
#   resolve_source_message / mark / delivered / cancel_pending / settle_orphans
#                           话转给任务后，触发这一轮的那条用户消息上记 meta.steer = {target:{kind,id}, as, state}，状态变化发 chat.steer.updated
#                           （状态词和 M39 同一组：queued / delivered / queued_for_next_turn / cancelled / rejected）。
#                           回执只按 source_message_id（Core 校验过的本轮用户消息 id）落到 DB 的 meta.steer 上，不再按正文匹配、不再有内存账本。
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

KIND_LABELS = {"phone": "手机任务", "browser": "浏览器任务", "subagent": "子 agent 任务"}


class TaskSteerTarget(Protocol):
    kind: str
    id: str
    session_id: str
    started_at: float

    def goal(self) -> str: ...
    def progress(self) -> str: ...
    def asking(self) -> dict | None: ...
    async def steer(self, text: str, *, source_message_id: str | None = None) -> str: ...  # default-ok: None = 目标不关联来源用户消息
    async def stop(self, why: str) -> dict: ...


_PROVIDERS: dict[str, Callable[["App", str], list]] = {}   # 种类 → (app, 会话) → 这个会话在途、还能收话的任务；手机 / 浏览器 / 子任务各自登记（本文件不 import 它们）
_ON_STATE: dict[str, Callable[["App", str, list[str] | None, str], None]] = {}  # 种类 → (app, 任务 id, 来源消息 id 列表 | None=这件上所有排着的, 新状态)，任务自己的界面（任务卡）跟着改


def register(kind: str, provider: Callable[["App", str], list], on_state: Callable[["App", str, list[str] | None, str], None] | None = None) -> None:
    """手机 / 浏览器 / 子任务在自己的模块加载时登记：怎么列出在途任务、话的状态变了任务自己的卡怎么跟着改。"""
    _PROVIDERS[kind] = provider
    if on_state is not None:
        _ON_STATE[kind] = on_state


def targets(app: "App", sid: str) -> list[TaskSteerTarget]:
    """这个会话在途、还能收话的任务（手机 / 浏览器 / 子 agent 放在一起），按发起时间倒序。"""
    out = [t for fn in list(_PROVIDERS.values()) for t in fn(app, sid)]
    return sorted(out, key=lambda t: t.started_at or 0, reverse=True)


def find(app: "App", sid: str, kind: str, tid: str) -> TaskSteerTarget | None:
    return next((t for t in targets(app, sid) if t.kind == kind and t.id == tid), None)


# ---------- 在途任务清单（进主模型这一轮的上下文） ----------
def _capabilities(t: TaskSteerTarget, asking: dict | None = None) -> str:
    """这个任务此刻真实支持的操作（只列真能调的工具动作，不替它承诺做不到的事）。"""
    caps = []
    if hasattr(t, "steer"):
        caps.append("可补充")
    if hasattr(t, "stop"):
        caps.append("可停止")
    if asking is not None:
        caps.append("可回答")
    return "/".join(caps) or "查看"


def context_text(app: "App", sid: str, *, focus_id: str | None = None) -> str:  # default-ok: None = 不聚焦某件任务，列全部在途
    """每件一行：种类、任务 id、能力、目标、做到哪一步、此刻在问用户什么（带问题编号和选项）；没有在途任务返回空串（块不拼）。
    多件在途时明确要求指明任务 id，不再把最近发起的那件当默认对象。"""
    ts = targets(app, sid)
    if not ts:
        return ""
    lines = []
    for t in ts:
        label = KIND_LABELS.get(t.kind, t.kind)
        q = t.asking()
        line = (f"- {label} {t.id}｜能力：{_capabilities(t, q)}"
                f"｜目标：{app.redactor.redact(t.goal()[:200])}｜做到：{app.redactor.redact(t.progress()[:120])}")
        if q is not None:
            opts = ("；选项：" + " / ".join(q["options"])) if q["options"] else ""
            line += f"｜此刻在问用户（问题编号 {q['ask_id']}）：{app.redactor.redact(q['question'])}{opts}"
        if focus_id and str(focus_id) == t.id:
            line += "｜本次指定"
        lines.append(line)
    if len(ts) > 1:
        lines.append("多件任务同时在途：用户没指明是哪一件时先问清楚，不要按最近发起的猜；调用时请指明任务 id。")
    return "\n".join(lines)


# ---------- 来源消息校验与消息上的记号 ----------
def _visible_session(ctx: "ToolContext") -> str:
    """用户看得见的会话：混合模式远端调用在隔离会话里执行，来源消息和回执都在 source_session（父会话）。"""
    turn = getattr(ctx, "turn", None)
    source = turn.get("source_session") if isinstance(turn, dict) else None
    return str(source or getattr(ctx, "session_id", "") or "")


def _short_tag_key(value: str) -> str:
    """短标签 [u3f9a2c] / u3f9a2c / 3f9a2c → 6 位十六进制；不是短标签返回空串。"""
    s = str(value or "").strip()
    if s.startswith("[") and s.endswith("]"):
        s = s[1:-1].strip()
    s = s.lower()
    if s.startswith("u"):
        s = s[1:]
    return s if len(s) == 6 and all(c in "0123456789abcdef" for c in s) else ""


def _trigger_source_ids(app: "App", ctx: "ToolContext") -> list[str]:
    """本轮触发用户消息（input_id + steered_ids）里在本会话 role='user' 的合法来源 id。"""
    from ..tools import trigger_messages

    try:
        triggered = trigger_messages(app, ctx)
    except Exception:  # 判不出来当没有合法来源（不记回执，不误记到别的消息）
        log.debug("读取本轮触发消息失败", exc_info=True)
        triggered = []
    sid = _visible_session(ctx)
    eligible: list[str] = []
    for m in triggered:
        mid = str(m.get("message_id") or "")
        if not mid or mid in eligible:
            continue
        try:
            row = app.db.one("SELECT 1 AS x FROM messages WHERE message_id=? AND role='user' AND session_id=?", (mid, sid))
        except Exception:  # noqa: BLE001
            row = None
        if row:
            eligible.append(mid)
    return eligible


def _resolve_source_message(app: "App", ctx: "ToolContext", source_message_id: str | None = None) -> tuple[str | None, str | None]:  # default-ok: None = 没指定来源，只在唯一候选时解析
    """返回 (message_id, why)：why 为 None 表示解析成功；invalid=明确给了但对不上本轮用户消息；ambiguous=多条可选（没指明或短标签对上多条）；empty=没有可记来源。"""
    eligible = _trigger_source_ids(app, ctx)
    if source_message_id is not None and str(source_message_id).strip():
        supplied = str(source_message_id).strip()
        if supplied in eligible:
            return supplied, None
        key = _short_tag_key(supplied)
        if key:
            from ..turn.reactions import label

            hits = [mid for mid in eligible if label(mid) == "u" + key]
            if len(hits) == 1:
                return hits[0], None
            if len(hits) > 1:
                return None, "ambiguous"
        return None, "invalid"
    if len(eligible) == 1:
        return eligible[0], None
    if len(eligible) > 1:
        return None, "ambiguous"
    return None, "empty"


def resolve_source_message(app: "App", ctx: "ToolContext", source_message_id: str | None = None) -> str | None:  # default-ok: None = 没显式给来源时按本轮唯一触发消息解析
    """把「这句话来自用户本轮哪条消息」解析成一条 Core 校验过的用户消息 id。
    合法来源只来自 trigger_messages（input_id + steered_ids），并且必须是本会话 role='user' 的那条消息；
    混合模式的来源消息和回执按用户看得见的 source_session 校验。
    明确给了完整 message_id 或短标签 [uXXXXXX] 但不在合法集合里（或短标签对上多条）返回 None；没给则只在唯一时返回，多条并入同一轮返回 None（歧义，不猜最后一条）。"""
    mid, _why = _resolve_source_message(app, ctx, source_message_id)
    return mid


def resolve_source_message_for_steer(app: "App", ctx: "ToolContext", source_message_id: str | None = None,  # default-ok: None = 没显式给来源时按本轮唯一触发消息解析
                                     *, what: str = "回执没有记，也没有把话转出去") -> tuple[str | None, dict | None]:
    """转话 / 停止这类要落回执的调用点用：解析不出来时返回结构化错误，别把没有来源的话送进任务排成永远 queued 的行。
    唯一来源 → (mid, None)；没有可记来源（非用户轮等）→ (None, None) 照旧允许动作；多条歧义 / 明确无效 → (None, error)。"""
    mid, why = _resolve_source_message(app, ctx, source_message_id)
    if why == "ambiguous":
        from ..turn.reactions import label

        ids = _trigger_source_ids(app, ctx)
        return None, {
            "code": "ambiguous",
            "error": "这一轮并入了多条用户消息：请带上 source_message_id 指明这句话来自哪一条（消息前面的 [u……] 标签或完整 id）",
            "candidates": [{"message_id": mid_, "label": label(mid_)} for mid_ in ids],
        }
    if why == "invalid":
        return None, {"code": "bad_request", "error": f"source_message_id 不是本轮这个对话里的用户消息；{what}"}
    return mid, None


def _set(app: "App", sid: str, mid: str, steer: dict) -> bool:
    """把 meta.steer 合并写进那条用户消息并推 chat.steer.updated（现有载荷形状：{session_id, message_id, steer:{target,state}}）。"""
    if not app.session_store.message_meta_merge(mid, {"steer": steer}, role="user"):
        return False
    app.bus.emit(CHAT_STEER_UPDATED, {"session_id": sid, "message_id": mid,
                                      "steer": {"target": steer["target"], "state": steer["state"]}})
    return True


def mark(app: "App", ctx: "ToolContext", target: TaskSteerTarget, text: str, how: str, state: str,
         *, source_message_id: str | None = None) -> dict | None:  # default-ok: None = 回执按本轮唯一触发消息解析，解析不出就不记
    """主模型把话转给任务成功了：在来源用户消息（source_message_id 校验后的那条）上记 meta.steer。
    只在这一轮是用户本人触发时记（定时 / 主动消息 / 交回的回合没有「用户的那句话」）。返回已落库的回执事实，没记返回 None。"""
    from ..base.tool_api import user_driven

    if not user_driven(ctx) or state in (NEXT_TURN, REJECTED):
        return None
    mid = resolve_source_message(app, ctx, source_message_id)
    if not mid:
        return None
    steer = {"target": {"kind": target.kind, "id": target.id}, "as": how, "state": state}
    sid = _visible_session(ctx)
    try:
        if not _set(app, sid, mid, steer):
            return None
    except Exception:  # 记不上不影响话已经转出去
        log.exception("%s %s 的插入记号没写上", target.kind, target.id)
        return None
    return {"message_id": mid, "state": state, "target": {"kind": target.kind, "id": target.id}}


def _load_messages(app: "App", message_ids: list[str]) -> list[dict]:
    out = []
    for mid in dict.fromkeys(str(m) for m in (message_ids or []) if m):
        try:
            row = app.db.one("SELECT message_id, session_id, meta FROM messages WHERE message_id=? AND role='user'", (mid,))
        except Exception:  # noqa: BLE001
            row = None
        if row:
            out.append(row)
    return out


def delivered(app: "App", kind: str, tid: str, message_ids: list[str]) -> None:
    """任务把这几条来源消息取走了：只翻转 meta.steer.target 确实是 (kind, tid) 的消息为 delivered，并通知任务界面。"""
    mids = [str(m) for m in (message_ids or []) if m]
    for row in _load_messages(app, mids):
        mid = row["message_id"]
        try:
            steer = json.loads(row["meta"] or "{}").get("steer") or {}
        except (ValueError, TypeError):
            continue
        target = steer.get("target") or {}
        if target.get("kind") != kind or target.get("id") != tid:
            continue
        try:
            _set(app, row["session_id"], mid, {**steer, "state": DELIVERED})
        except Exception:
            log.exception("%s %s 的插入状态没更新", kind, tid)
    if (hook := _ON_STATE.get(kind)) is not None:
        try:
            hook(app, tid, mids, DELIVERED)
        except Exception:
            log.exception("%s %s 的插入回执回调失败", kind, tid)


def _rows_for(app: "App", kinds: list[str]) -> list[dict]:
    if not kinds:
        return []
    marks = ",".join("?" * len(kinds))
    try:
        return app.db.all(
            "SELECT message_id, session_id, meta FROM messages WHERE role='user'"
            f" AND {jsonx.sql_meta('meta', '$.steer.state')}=? AND {jsonx.sql_meta('meta', '$.steer.target.kind')} IN ({marks})",
            (QUEUED, *kinds),
        )
    except Exception:
        log.exception("查询排着的插话失败")
        return []


def cancel_pending(app: "App", kind: str, tid: str, state: str = CANCELLED) -> int:
    """任务被停 / 收尾时这件任务上还没交出去的话：按 meta.steer.state=queued 且对象是 (kind, tid) 查库，逐条改成 state，返回条数。"""
    try:
        rows = app.db.all(
            "SELECT message_id, session_id, meta FROM messages WHERE role='user'"
            f" AND {jsonx.sql_meta('meta', '$.steer.state')}=? AND {jsonx.sql_meta('meta', '$.steer.target.kind')}=?"
            f" AND {jsonx.sql_meta('meta', '$.steer.target.id')}=?",
            (QUEUED, kind, tid),
        )
    except Exception:
        log.exception("%s %s 排着的插话查询失败", kind, tid)
        rows = []
    n = 0
    for r in rows:
        try:
            steer = json.loads(r["meta"] or "{}").get("steer") or {}
            if _set(app, r["session_id"], r["message_id"], {**steer, "state": state}):
                n += 1
        except Exception:  # 一条写不上不挡别的
            log.exception("%s %s 排着的插话没改成 %s", kind, tid, state)
    if (hook := _ON_STATE.get(kind)) is not None:
        try:
            hook(app, tid, None, state)
        except Exception:
            log.exception("%s %s 的插入回执回调失败", kind, tid)
    return n


def settle_orphans(app: "App") -> int:
    """Core 刚启动：上个进程里排着、没交出去的话（meta.steer.state=queued、对象是已登记的任务种类）：
    任务收件箱在内存里，重启后再没有谁会取走它们，逐条记 cancelled，返回条数。对象是回合的（kind=turn，排队行在 hybrid_inputs，M39 管）不动。"""
    kinds = sorted(set(_PROVIDERS) | {"phone", "browser", "subagent"})
    rows = _rows_for(app, kinds)
    n = 0
    for r in rows:
        try:
            steer = json.loads(r["meta"] or "{}").get("steer") or {}
            if _set(app, r["session_id"], r["message_id"], {**steer, "state": CANCELLED}):
                n += 1
        except Exception:  # 一条写不上不挡别的
            log.exception("重启后清理排着的插话失败（message=%s）", r["message_id"])
    if n:
        log.info("重启后 %d 句转给在途任务、没来得及交出去的话记 cancelled", n)
    return n
