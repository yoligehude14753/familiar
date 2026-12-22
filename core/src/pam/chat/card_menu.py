# 卡的「⋯」菜单声明（docs/design/unified-card-shell.md）：每张卡能做哪些「卡外」操作（删除这张卡、不再提醒这一类）只在这里按类型定，
# 端上不再各写一份「能不能删 / 有没有不再提醒」的规则，只照 `menu` 画项、点了调 `call`。
#
#   menu = [{id, label, danger?, done?, confirm?: {title, body}, call: {method, params}}]
#   id       固定词表：delete / mute（后面要加再登记在 IDS）
#   call     点了端上要调的**现有**方法和参数；方法必须在 CALLS 里（端上也各有同一份白名单），这里不新增任何 rpc
#   done     这一项已经做过且还生效（mute：他点过「不再提醒」）；端上画成一句说明而不是按钮
#   confirm  有就先弹确认框，文字由这里按语言给
# 没有 menu / 空数组 = 这张卡现在没有任何菜单项（端上仍画 ⋯ 外壳，里面只有心情 / 回复 / 复制这些本地的消息操作）。
# 答复 / 删除 / 静音的出口都不在这里：菜单只指向已有的单点（messages.delete → sessions.delete_card / delete_message，approvals.delete →
# sentinel.delete_card，proactive.card.act → ProactiveExits.act，proactive.mute → mute_any），卡怎么变只由 Core 事件推给端。
from __future__ import annotations

import json
from typing import TYPE_CHECKING

from ..base import locale as i18n
from . import msg_label

if TYPE_CHECKING:
    from ..app import App

IDS = ("delete", "mute")
CALLS = frozenset({"messages.delete", "approvals.delete", "proactive.card.act", "proactive.mute"})  # 端上白名单同这一份（web lib/cardMenu.ts、Android CardMenuLogic）


def _t(lang: str, key: str, **kw: object) -> str:
    return i18n.t(key, lang, **kw)


def _item(id_: str, label: str, method: str, params: dict, *, danger: bool = False, done: bool = False, confirm: dict | None = None) -> dict:
    assert id_ in IDS and method in CALLS
    return {"id": id_, "label": label, **({"danger": True} if danger else {}), **({"done": True} if done else {}), **({"confirm": confirm} if confirm else {}),
            "call": {"method": method, "params": params}}


def _delete(lang: str, method: str, params: dict, *, what: str) -> dict:
    """what：card = 只删这张卡（产物还在）；msg = 删这条消息；discard = 列表条目去掉（落到「不要」，可再来）。"""
    body = {"card": "card.menu.delete.card.body", "msg": "card.menu.delete.msg.body", "discard": "card.menu.discard.body"}[what]
    title = "card.menu.delete.msg.title" if what == "msg" else "card.menu.delete.card.title"
    return _item("delete", _t(lang, "card.menu.delete"), method, params, danger=True, confirm={"title": _t(lang, title), "body": _t(lang, body)})


def for_presentation(app: "App", host_id: str, p: dict) -> list[dict]:
    """聊天里一张 presentations 卡（host_id = chat.history 里这张卡所在气泡的 message_id）。"""
    from ..base import design
    from .sessions import card_in_progress

    kind, pid, menu, lang = p["kind"], p["presentation_id"], [], i18n.effective(app)
    if kind == "proactive_card":
        ids = [x.get("item_id") for x in (p.get("data") or {}).get("items") or [] if x.get("item_id")]
        ex = getattr(app, "proactive_exits", None)
        m = ex.card_mute(ids) if ex is not None else None
        if m:
            menu.append(_item("mute", m["label"], "proactive.mute", {"message_id": host_id}, done=bool(m["done"])))
    if kind in design.policy("tools").get("widgets.undeletable_cards", ["option"]):
        return menu
    row = {"kind": kind, "data": json.dumps(p.get("data") or {}), "state": json.dumps(p.get("state") or {})}
    if card_in_progress(app, row):  # 还在进行 / 等他定：先停下或处理完再删
        return menu
    return [*menu, _delete(lang, "messages.delete", {"message_id": host_id, "presentation_id": pid}, what="card")]


def for_approval(lang: str, approval_id: str, status: str) -> list[dict]:
    """审批卡（付款、定时任务确认、危险命令、频道权限都是它）：已结束的才能删；待批的没有任何项（先批准或拒绝）。"""
    if status == "pending":
        return []
    return [_delete(lang, "approvals.delete", {"approval_id": approval_id}, what="card")]


def for_phone(app: "App", host_id: str, phone: dict) -> list[dict]:
    """手机任务卡（不在 presentations，随它所在那条消息走）：任务结束了才能删（删的是这条消息）；进行中不出，先停下或做完。"""
    if phone.get("state") not in ("done", "not_done"):
        return []
    return [_delete(i18n.effective(app), "messages.delete", {"message_id": host_id}, what="msg")]


def for_item(app: "App", it: dict, mutable: bool) -> list[dict]:
    """主动发现列表里的一条（没有聊天卡的上下文）：不再提醒 = card.act(mute)；删除 = card.act(no)（收起这一项，可再来，不新增删除方法）。"""
    out, lang = [], i18n.effective(app)
    if mutable and it.get("status") == "new":
        out.append(_item("mute", _t(lang, "proactive.mute"), "proactive.card.act", {"item_id": it["item_id"], "action": "mute"}))
    if it.get("status") == "new":
        out.append(_delete(lang, "proactive.card.act", {"item_id": it["item_id"], "action": "no"}, what="discard"))
    return out


def attach_history(app: "App", out: list[dict]) -> None:
    """chat.history 的收尾：给每条稳定的助手消息上的卡和手机任务卡加 menu（就地改）。流式的、合成的（:tools / tools:tail）没有。"""
    for m in out:
        mid = str(m["message_id"])
        if m.get("role") != "assistant" or m.get("streaming") or ":tools" in mid or mid == "tools:tail":
            continue
        for p in m.get("presentations") or []:
            if p.get("presentation_id"):
                p["menu"] = for_presentation(app, mid, p)
        for t in m.get("tools") or []:
            if isinstance(t.get("phone"), dict):
                t["phone"] = {**t["phone"], "menu": for_phone(app, mid, t["phone"])}


def enricher(app: "App"):
    """EventBus.enrich：推给端的卡事件也带最新 menu（和 chat.history / approvals.list 同一份现算，不另写一份）。
    delta.presentation（新出现 / 更新的卡）、delta.tool_progress 里的手机任务卡、proactive.card.updated（发现列表条目）；
    approval.* 事件的 payload 本来就是 Sentinel.view，已带 menu（auto 放行的审计行没有 card，不带）。已经带了 menu 的不重算。"""
    def fn(type_: str, payload: dict) -> dict:
        try:
            if type_ == "delta.presentation" and payload.get("kind") == "proactive_card":
                payload = {**payload, "data": msg_label.card_view(app, payload["data"])}
            if type_ == "delta.presentation" and "menu" not in payload and payload.get("presentation_id") and payload.get("host_message_id"):
                return {**payload, "menu": for_presentation(app, str(payload["host_message_id"]), {"presentation_id": payload["presentation_id"], "kind": payload.get("kind"),
                                                                                               "data": payload.get("data") or {}, "state": payload.get("state") or {}})}
            if type_ == "delta.tool_progress" and isinstance(payload.get("phone"), dict) and "menu" not in payload["phone"] and payload.get("message_id"):
                return {**payload, "phone": {**payload["phone"], "menu": for_phone(app, str(payload["message_id"]), payload["phone"])}}
            if type_ == "proactive.card.updated" and "menu" not in payload and payload.get("item_id"):
                ex = getattr(app, "proactive_exits", None)
                if ex is not None:
                    return {**payload, "menu": ex.with_menu(ex.get(payload["item_id"]))["menu"]}
        except Exception:  # 菜单算不出来不挡事件本身（端上回退到拉取时的 menu）
            import logging

            logging.getLogger(__name__).exception("卡菜单没算出来（%s）", type_)
        return payload
    return fn
