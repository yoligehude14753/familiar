# 审批卡的决定（M65）：点卡和打字是同一条路——点按钮 = 一条来源是「点击」的固定用户消息，和打字一样交给主模型，
# 主模型调 approval.decide 工具（reply_tools）做决定；工具和接口共用这里的校验与落库，接口里不再直接调 sentinel.decide。
#
#   resolve()    这次决定只能绑到这张卡自己下发过的选项上：范围和寿命从卡上解析，调用方另填的 scope / lifetime 没有写权
#   check()      决定能不能收（不需要模型的校验：读不到金额不能批、通知上不能批付款 / 危险命令、只有可改写的发送卡能带正文、改商品只能和批准一起…）
#   click_text() 点卡那条用户消息的正文：取这张卡 options 里与这次点的对应那一项的 label（建卡时模型写的字），Core 不自己造按钮字
#   verbal_message() 口头决定对应的那一条用户话：不是点别的卡的那一下、也没批过别的卡（一次点 / 一句话只对应一张卡）
#   apply()      校验 + sentinel.decide(strict=True, option_id=…) + 批了「待你批准」的卡就马上接着做；返回改完的卡行
#   付款卡：照出，只有卡出来之后用户的点或说才算最后一步的二次确认（来源校验在 tools.source_error 的 since_user）。
#
# 口头的一句话只决定当前这一个请求（allow_once / deny / 不用了）：建立或扩大规则的四个决定（allow_session / deny_session /
# allow_always / deny_always）只能是他在这张卡上真点出来的那一下——见 widen_error()。
from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING, Any

from .sentinel import WIDENING, NotPending, OptionNotOffered, Sentinel  # noqa: F401  工具里接 ad.NotPending（不让 reply_tools 再多一条对 sentinel 的依赖）

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.approval_decide")

ALLOW = ("allow_once", "allow_session", "allow_always")
DECISIONS = ("allow_once", "allow_session", "allow_always", "deny", "deny_session", "deny_always", "dismiss")
PAY_DECISIONS = ("allow_once", "deny")  # 付款卡上本来就没有放权按钮
INTERNAL_REFUSED_KINDS = ("payment", "danger")


class DecideError(ValueError):
    """这个决定不能收。code 是接口的错误码（bad_request / not_pending），msg 直接给用户或模型看。"""

    def __init__(self, code: str, msg: str):
        super().__init__(msg)
        self.code, self.msg = code, msg


def row_of(app: "App", approval_id: str) -> dict:
    row = app.db.one("SELECT * FROM approvals WHERE approval_id=?", (approval_id,))
    if not row:
        raise KeyError(f"审批不存在：{approval_id}")
    return row


def parked(row: dict) -> bool:
    try:
        return bool((json.loads(row.get("later") or "null") or {}).get("parked_at"))
    except ValueError:
        return False


def resolve(app: "App", row: dict, p: dict) -> dict:
    """把这次决定绑到这张卡自己下发过的选项上（唯一来源）。返回这张卡上的那一条规则：
    {id, decision, scope, value, label, lifetime}。range / 寿命全部来自卡，p 里另填的 scope / lifetime 不采信。
    · 给 option_id：它就是卡上那个选项（点卡的消息里 Core 自己记的那个 id）；
    · 只给 decision（旧端 / 旧点击消息）：按 decision + scope 还原成卡上的选项 id，照样得在这张卡上。
    不在卡上抛 DecideError(bad_request)。"""
    oid = p.get("option_id")
    if not oid:
        oid = Sentinel.option_id_of(p["decision"], p.get("scope"))
        offered = Sentinel.offered(row)
        if oid not in offered and p.get("scope") is None:  # 旧调用（命令行）只给决定：卡上这一档只有一个选项时才认它
            same = [k for k, r in offered.items() if r["decision"] == p["decision"]]
            oid = same[0] if len(same) == 1 else oid
    try:
        rule = Sentinel.rule_of(row, oid, shown_only=True)
    except OptionNotOffered as e:
        raise DecideError("bad_request", str(e)) from e
    if rule["decision"] != p["decision"]:
        raise DecideError("bad_request", f"「{oid}」这张卡上是「{rule['decision']}」，不是「{p['decision']}」")
    want = rule["lifetime"]
    if p.get("lifetime") is not None and p["lifetime"] != want:
        # 「始终允许」另带 session 不能静默落成 durable，「只这一次」也不能另带一个期限：直接说清楚，不猜
        raise DecideError("bad_request", f"{p['decision']} 的规则寿命是 {want or '只这一次'}，不能另填 {p.get('lifetime')}")
    return rule


def widen_error(source: str) -> str:
    """口头的一句话不能自己变成长期规则：这条决定要建立 / 扩大规则时的回绝说法（让他去点卡）。"""
    return ("这句只能决定这一次：建立或扩大规则（以后都允许 / 以后都不允许 / 这件事里都允许）要他在卡上点那个选项，"
            "不能由你按自己的理解替他选；先按一次批准处理，或者先回他一句、让他点卡。") if source else ""


def check(app: "App", row: dict, p: dict, by: dict | None = None) -> dict | None:
    """不需要模型的校验。p：{decision, option_id?, via?, scope?, lifetime?, body?, keep?}；by：谁定的（decider，含 identity）。
    通过返回要改写的 payload（改正文 / 改商品，没有为 None），不合格抛 DecideError。点卡、模型代调、命令行都经 apply 走到这里，入口不再各判一遍。"""
    from ..phone import phone_pay
    from ..jobs.approval_card import with_body

    if (by or {}).get("identity") == "internal":  # 内部登录（运维入口、远端 internal 令牌发的聊天）不是用户本人：不能代批付款、危险命令，也不能放永久的权
        kind = (app.sentinel.view(row).get("card") or {}).get("kind")
        if kind in INTERNAL_REFUSED_KINDS or p.get("decision") in ("allow_always", "deny_always"):
            raise DecideError("forbidden", "本机运维登录不能批准付款、危险命令，也不能设「以后都」：请在你自己的设备上操作")
    if p.get("lifetime") not in (None, "durable", "session"):
        raise DecideError("bad_request", "授权仅支持长期或明确任务范围，不支持按天授权")
    decision = p["decision"]
    if decision == "timed_out":
        raise DecideError("bad_request", "timed_out 由 Familiar 记录，客户端不能发")
    if decision not in DECISIONS:
        raise DecideError("bad_request", f"decision 取 {'/'.join(DECISIONS)}")
    if row["status"] != "pending":
        raise DecideError("not_pending", row["status"])
    if decision == "dismiss":  # 「待你批准」的卡上点「不用了」：这件事不做了，卡作废（和「拒绝」不同：拒绝是明确说不行，不用了只是收掉）
        if not parked(row):
            raise DecideError("bad_request", "只有「待你批准」的卡能点「不用了」")
        return None
    view = app.sentinel.view(row)
    card = view["card"]
    try:  # 付款卡的决定（读不到金额不能批、通知上不批付款、手机付款卡改商品）集中在 phone_pay.on_decide
        edited = phone_pay.on_decide(row, card, view, p)
    except ValueError as e:
        raise DecideError("bad_request", str(e)) from e
    if card.get("kind") == "payment" and decision not in PAY_DECISIONS:
        raise DecideError("bad_request", "付款卡只能批准这一次或拒绝")
    if decision in ALLOW and p.get("via") == "notification" and card.get("kind") == "danger":  # 危险命令的通知只提醒，点开看完整命令再批
        raise DecideError("bad_request", "危险命令要点开卡看完整命令后再批，通知上不能批准")
    if p.get("body") is not None:
        # 只有可改写的发送卡（card.editable）能带 body；付款、电话、网页卡改写参数一律拒绝（cards-approval）
        if card.get("kind") != "send" or not card.get("editable"):
            raise DecideError("bad_request", "这张审批卡不能改写")
        if not str(p["body"]).strip():
            raise DecideError("bad_request", "正文不能为空")
        edited = with_body(row["tool"], json.loads(row["payload"]), str(p["body"]))
    resolve(app, row, p)  # 决定必须落在这张卡上实际下发过的那个选项上（范围 / 寿命也从卡上取），最后一道校验在 decide 的写事务里再做一次
    return edited


def click_text(app: "App", row: dict, p: dict) -> str:
    """点卡那条用户消息的正文：卡上下发过、与这次点的那个选项对应的 label。对不上卡上任何一个下发过的选项（端传了卡上没有的决定）抛 bad_request。"""
    rule = resolve(app, row, p)
    if not rule.get("label"):  # 没有下发文字 = 这个槽位没显示给他看过，不能当成他点过
        raise DecideError("bad_request", "这个选项不在这张卡上")
    return str(rule["label"])


def ref_of(row: dict, p: dict, by: dict) -> dict:
    """点卡这条消息的来源 ref（点的是哪张卡、哪个选项；改正文 / 改商品 / 范围 / 有效期都在里面，工具以它为准）。
    option_id 是这次决定真正落在卡上的那个选项；决定、范围、寿命都从它读，模型这一轮另填的一律不采信。"""
    ref = {"approval_id": row["approval_id"], "option_id": p.get("option_id") or Sentinel.option_id_of(p["decision"], p.get("scope")),
           "decision": p["decision"], "scope": p.get("scope"), "lifetime": p.get("lifetime"),
           "keep": p.get("keep"), "body": p.get("body"), "by": by}
    return {k: v for k, v in ref.items() if v is not None}


def apply(app: "App", approval_id: str, p: dict, by: dict | None = None, cx=None) -> dict:
    """校验 + 落库（唯一改审批状态的入口，工具和别处共用）。已不是待批抛 sentinel.NotPending；返回改完的卡行。
    身份限制、strict 都在这里：dismiss 也一样，检查之后卡被别处先决定了照样抛 NotPending，不悄悄回 ok。
    cx（块2，C2-08）：调用方已开的 db.write() 连接——决定落进那一笔（approvals_rpc 把「点卡那条用户消息入队」并进同一个事务）。
    决定之后的副作用（付款卡即时回话、待批卡的接续）一律挂到提交之后：那一笔回滚了就当没决定过，不会留下「卡已批准、消息没入队」。"""
    row = row_of(app, approval_id)
    edited = check(app, row, p, by)
    if p["decision"] == "dismiss":
        return app.sentinel.void(approval_id, "dismissed", strict=True, cx=cx)
    rule = resolve(app, row, p)
    r = app.sentinel.decide(approval_id, p["decision"], edited_payload=edited, strict=True, by=by, option_id=rule["id"], cx=cx)
    if r["status"] == "approved":  # 手机任务的付款卡：决定落库的这一刻就先回一句「已批准，手机在点」，不等主模型想完（phone_pay.said_approved → phone_use.ack_approved）
        app.db.after_commit(lambda: _said_approved(app, approval_id))
    if r["status"] == "approved" and r.get("later"):  # 批准的是「待你批准」的卡：按原请求编号马上执行批准的那一份，再接着做这次运行剩下的
        app.db.after_commit(lambda: _resume_approved(app))
    return r


def _said_approved(app: "App", approval_id: str) -> None:
    try:
        from ..phone import phone_pay

        phone_pay.said_approved(app, approval_id)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 即时回应出错不影响批准
        log.exception("ack_approved")


def _resume_approved(app: "App") -> None:
    try:
        app.tasks.resume_approved()
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 下一拍调度器还会接
        log.exception("resume_approved")


def trigger(app: "App", ctx: Any, approval_id: str) -> tuple[dict | None, dict | None]:
    """触发这一轮（或并入这一轮）的、晚于这张卡的用户消息：(最近一条, 其中点这张卡的那条的 ref)。没有 (None, None)。"""
    from ..tools import trigger_messages

    row = row_of(app, approval_id)
    msgs = [m for m in trigger_messages(app, ctx) if m["sent_at"] > row["created_at"]]
    if not msgs:
        return None, None
    for m in reversed(msgs):
        meta = m.get("meta")
        if isinstance(meta, str):
            try:
                meta = json.loads(meta or "{}")
            except ValueError:
                meta = None
        src = (meta.get("input") if isinstance(meta, dict) else None) or {}
        ref = src.get("ref") or {}
        if src.get("via") == "click" and ref.get("approval_id") == approval_id:
            return m, ref
    return msgs[-1], None


def _input_of(m: dict) -> dict:
    meta = m.get("meta")
    if isinstance(meta, str):
        try:
            meta = json.loads(meta or "{}")
        except ValueError:
            meta = None
    return (meta.get("input") if isinstance(meta, dict) else None) or {}


def _spent(app: "App", message_id: str, approval_id: str) -> bool:
    """这条用户消息已经决定过别的一张卡了（decided_by.message_id）。"""
    for r in app.db.all("SELECT approval_id, decided_by FROM approvals WHERE decided_by LIKE ?", (f"%{message_id}%",)):
        if r["approval_id"] == approval_id:
            continue
        try:
            if json.loads(r["decided_by"] or "{}").get("message_id") == message_id:
                return True
        except ValueError:
            continue
    return False


def verbal_message(app: "App", ctx: Any, approval_id: str) -> tuple[dict | None, str | None]:
    """口头决定（他说的话，不是点这张卡）：算数的是晚于这张卡、本人说的那一条话，一次点 / 一句话只对应一张卡：
    · 点别的审批卡的那一下只决定它自己那张，不算对这张卡说的话；
    · 一句话已经决定过一张卡，不能再决定第二张（有几张卡待批，要他逐张点或逐张说）。
    返回 (那条消息, None)；没有可用的返回 (None, 给模型的原因)。"""
    from ..tools import trigger_messages

    row = row_of(app, approval_id)
    msgs = [m for m in trigger_messages(app, ctx) if m["sent_at"] > row["created_at"]]
    spoken = [m for m in msgs if not (_input_of(m).get("via") == "click" and (_input_of(m).get("ref") or {}).get("approval_id"))]
    if not spoken:
        return None, "他刚才点的是别的审批卡，那一下只决定那张卡，不能拿来批这一张：这张卡等他自己点它、或在这张卡出来之后另说一句，先不调"
    free = [m for m in spoken if not _spent(app, m["message_id"], approval_id)]
    if not free:
        return None, "他这句话已经用来决定了另一张卡，一句话只对应一张卡：这张卡等他再点它、或另说一句，先不调"
    return free[-1], None
