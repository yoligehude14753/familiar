# 选项补全（option_completion，docs/design/options.md）：选项的文字只由模型出，代码里没有任何写死的选项文案；「要不要出」也是模型的判断，不用词表预筛。
# 两条路，同一套卡：
#   ① 主模型写回复时一并给（widget.options；「何时必须出选项」只写在 blocks/shared/presentations.md 的「何时出选项」那一条）；
#   ② 它漏了：回复发完后，把回复原文单独交给一次轻量调用，输出结构化 JSON {need, options[]}，need 由模型判断（不再按问号 / 「要不要」之类的词预先筛）。
# 这里只剩结构上的闸（不是理解）：总开关、正文为空、简报类、这条消息已经有选择类卡，以及 Tier 3 静默闸（模型给 tier3 标签 → grounding.card_due，
# 判成 quiet / closed / no_trigger / 拿不准就不补卡，只记一行 option_suppressed:<reason>）。
# 档位：不另设——在回复所在的回合里调，档位照回合走（他当面的回复 → 用户档，紧跟那条回复；主动消息 → 投递回合自己的档，最高第 3 档，不抢在途调用）。
# 模型不可用 / 超时 / need=false / 没有合格选项：不出卡（宁可没有也不写死一个），回复照常发出。
# 用法：await supply(app, sid, mid, text, audience="chat" | "delivery", kind=, tier=) -> 挂上的 delta.presentation 事件列表（没挂返回 []）
from __future__ import annotations
from ..jobs import gate_of

import asyncio
import json
import logging
from typing import TYPE_CHECKING, Any

from ..base import design, locale as i18n
from ..store import ledger
from .. import prompts
from ..model import kind_call, llm_json, model_gate
from ..model.llm_kinds import kind_cfg
from .grounding import card_due
from .option_shape import shape
from ..chat.presentations import strip_tokens

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.option_agent")

# 不问他拍板的几类：简报 / 小分享（本身带自己的卡或只是读物）
NO_CHOICE_KINDS = ("letter",)
# 已经有这些卡的消息不再补（选哪个的卡不能再叠一张选项）
CHOICE_KINDS = ("option", "image_picker", "generic_list")

AUDIENCE = {"chat": "聊天回复", "delivery": "主动消息"}
RULE_MARK = "- 何时出选项："  # blocks/shared/presentations.md 里那一条的行首：提示词里「何时出选项」只写这一处，这里读出来给选项模型用

# Tier 3 静默闸（action_policy.md「Tier 3：主动触达与静默」）：补卡之前先定「这一轮该不该出卡」，判定口径直接用 turn/grounding.card_due，
# 不另写一套。模型在补选项的同一次调用里给 tier3 标签（prompts/steps/option_agent），代码只把标签翻成 card_due 的入参：
#   quiet（闲聊 / 情绪安抚 / 安静时段）/ closed（已经结束）/ no_trigger（随口一提，没有等他拍板的事）→ 不出；
#   hard_node（硬时间节点）/ blocked_decision（卡着不动、等他拍板才能往下走）→ 出；
#   标签缺失或认不出 = 拿不准 → 不出（「拿不准时按不出办：多一张不该有的卡，比少一张更烦人」）。
TIER3 = ("quiet", "closed", "hard_node", "blocked_decision", "no_trigger", "unsure")
# 标签 → card_due 的入参（一进一出，不再有第二套判定）
TIER3_SIGNALS = {"quiet": {"quiet": True}, "closed": {"closed": True}, "hard_node": {"hard_node": True},
                 "blocked_decision": {"blocked": True}, "no_trigger": {}}


def _pol(key: str, default: Any) -> Any:
    return design.policy("tools").get(f"options.{key}", default)


def when_rule() -> str:
    """「何时出选项」那一句：和主模型系统提示里的是同一条（blocks/shared/presentations.md），不另写一份。"""
    for line in prompts.load("blocks/shared/presentations").splitlines():
        if line.startswith(RULE_MARK):
            return line[len(RULE_MARK):].strip()
    return ""


def worth_asking(text: str, kind: str | None = None) -> bool:
    """结构上的闸，不看内容：正文去掉卡片 token 后是空的、或简报类（自带卡）不去问模型；其余一律交给模型判断 need。"""
    return bool(strip_tokens(text or "").strip()) and kind not in NO_CHOICE_KINDS


def tier3_verdict(data: Any) -> str:
    """模型给的 tier3 标签；缺失 / 认不出 → unsure（拿不准按不出办）。"""
    v = str(data.get("tier3") or "").strip().lower() if isinstance(data, dict) else ""
    return v if v in TIER3 else "unsure"


def tier3_due(label: str) -> dict:
    """这一轮该不该出卡：{card, reason}。判定复用 grounding.card_due（同一份 Tier 3 口径，test_action_policy 验的就是它）；
    unsure 只在代码这一侧存在（拿不准），不喂给 card_due——它的 reason 表里没有这一档，硬塞会把「拿不准」说成「没有该说的事」。"""
    if label not in TIER3_SIGNALS:  # 认不出的标签 = 拿不准
        return {"card": False, "reason": "unsure"}
    return card_due(**TIER3_SIGNALS[label])


def context_note(app: "App") -> str:
    """给 Tier 3 判定的一句话场合说明（安静时段 / 免打扰只在代码手里握着，模型看不见）：只递事实，判定仍归模型。
    读不到就当不知道（不影响出不出卡：安静时段没判成 quiet 也只是多问一次）。"""
    try:
        from ..initiative import proactive_settings as ps

        at = ps.now_local(app)
        bits = ["现在处于安静时段（他的休息时间）" if ps.in_quiet(at) else "现在不在安静时段"]
        if ps.snoozed_until(app):
            bits.append("他开着免打扰")
        return "；".join(bits) + "。"
    except (AttributeError, KeyError, OSError, TypeError, ValueError, RuntimeError):
        return ""


def _schema() -> dict:
    return {"type": "json_schema", "json_schema": {"name": "options", "strict": True, "schema": {
        "type": "object",
        "properties": {"need": {"type": "boolean"}, "tier3": {"type": "string", "enum": list(TIER3)},
                       "options": {"type": "array", "items": {"type": "string"}}},
        "required": ["need", "tier3", "options"], "additionalProperties": False}}}


def clean(app: "App", data: Any, audience: str) -> list[dict]:
    """模型给的 JSON → 能挂的选项（[] = 不挂）。need 不是 true 就不挂。形状规则和模型自己放卡是同一份（option_shape.shape，非严格：违规项丢掉）：
    个数、长度、去重、主动消息至少两项。不改字、不补字，也不认哪句是「不用」。"""
    if not isinstance(data, dict) or data.get("need") is not True or not isinstance(data.get("options"), list):
        return []
    en = i18n.effective(app) == "en"
    lo = int(_pol("min_options_delivery" if audience == "delivery" else "min_options_chat", 2 if audience == "delivery" else 1))
    out, _ = shape(data["options"], cap=int(_pol("max_option_chars_en", 40) if en else _pol("max_option_chars", 20)),
                   hi=int(_pol("max_options", 4)), lo=lo, strict=False)
    return out


async def ask_model(app: "App", kind: str, system: str, schema: dict, *, sid: str | None, origin: str = "chat") -> Any:
    """出选项的唯一入口（用户 11-17 18:25：普通选项卡与审批卡共用这一个函数，不再有第二套）：
    一次轻量模型调用，系统提示 = 调用方按自己的提示词块渲染好的那份，输出结构化 JSON；kind 决定模型 / 参数 / 超时（不超时重试：失败就不出）。
    任何失败（没有可用模型、超时、输出不是 JSON）返回 None。档位继承调用处所在的回合。"""
    msgs = [{"role": "system", "content": system + "\n\n" + i18n.lang_instruction(i18n.effective(app))}, {"role": "user", "content": "输出 JSON。"}]
    cfg = kind_cfg(app, kind)
    try:
        with ledger.scope(session_id=sid, origin=origin):
            return await kind_call.ask_json(app, cfg, msgs, role="subagent", schema=schema, think="off")  # 几十 token 的小 JSON，不让思考吃光 max_tokens
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001  模型用不了 / 超时：不出
        log.info("出选项（%s）没做成（%s）", kind, type(e).__name__)
        return None


async def propose(app: "App", text: str, audience: str, *, sid: str | None = None, mid: str | None = None) -> list[dict]:
    """普通选项卡：回复原文 → 选项（kind=option.supply，提示词块 steps/option_agent）。任何失败都返回 []。
    模型说 need=true 之后还要过 Tier 3 静默闸（tier3_due → grounding.card_due）：判成不出就不挂卡，并记一行 option_suppressed:<reason>（只进日志，不进正文）。"""
    body = strip_tokens(text or "").strip()[-int(_pol("agent_reply_chars", 1500)):]
    en = i18n.effective(app) == "en"
    system = prompts.render("steps/option_agent", audience=AUDIENCE.get(audience, AUDIENCE["chat"]), when_rule=when_rule(),
                            max=int(_pol("max_options", 4)), chars=int(_pol("max_option_chars_en", 40) if en else _pol("max_option_chars", 20)),
                            context=context_note(app), reply=body)
    data = await ask_model(app, kind="option.supply", system=system, schema=_schema(), sid=sid, origin="proactive" if audience == "delivery" else "chat")
    if isinstance(data, dict) and data.get("need") is True:  # 模型自己想出卡：再看 Tier 3 让不让出
        label = tier3_verdict(data)
        due = tier3_due(label)
        if not due["card"]:
            log.info("option_suppressed:%s sid=%s mid=%s audience=%s tier3=%s", due["reason"], sid, mid, audience, label)
            return []
    return clean(app, data, audience)


def _labels_schema() -> dict:
    return {"type": "json_schema", "json_schema": {"name": "approval_options", "strict": True, "schema": {
        "type": "object",
        "properties": {"options": {"type": "array", "items": {"type": "object", "properties": {"id": {"type": "string"}, "label": {"type": "string"}},
                                                               "required": ["id", "label"], "additionalProperties": False}}},
        "required": ["options"], "additionalProperties": False}}}


def clean_labels(app: "App", data: Any, slot_ids: list[str]) -> dict[str, str]:
    """模型给的 {options:[{id,label}]} → {选项 id: 文字}。只收结构里有的 id、非空字符串、不超长（超长丢掉、不截字）、不与前面的重复；缺的不补。"""
    if not isinstance(data, dict) or not isinstance(data.get("options"), list):
        return {}
    en = i18n.effective(app) == "en"
    cap = int(_pol("max_option_chars_en", 40) if en else _pol("max_option_chars", 20))
    out: dict[str, str] = {}
    for o in data["options"]:
        i, t = (o.get("id"), o.get("label")) if isinstance(o, dict) else (None, None)
        t = t.strip() if isinstance(t, str) else ""
        if i in slot_ids and i not in out and t and (cap <= 0 or len(t) <= cap) and t not in out.values():
            out[i] = t
    return out


def approval_view(card: dict) -> dict:
    """给写按钮文字的模型看的卡：只带说明事的字段、长文截断；开启 / 关掉 / 移除这类有方向的动作由代码定好写进 action_to_do（模型只看名词分不出开关）。"""
    from ..jobs.approval_card import action_of, label_view_extra

    keys = ("kind", "channel", "action", "intent", "recipient", "recipient_display", "subject", "merchant", "amount", "currency", "body", "fields", "parties", "name", "title", "description")
    view = {k: (v[:600] if isinstance(v, str) else v) for k, v in card.items() if k in keys and v not in (None, "", [], {})}
    view = {**view, **label_view_extra(card)}  # 付款卡等：动作 / 订单内容由各自模块登记（register_label_view），代码按结构定好
    return {"action_to_do": act, **view} if (act := action_of(card) or view.pop("action_to_do", "")) else view


PRIMARY_SLOTS = ("allow_once", "deny")  # 卡上的主按钮行（端上 optDeny && optAllow 才画这一排）：缺任何一个文字，这一排就整排不见


async def label_approval(app: "App", card_view: dict, slots: list[dict], *, sid: str | None = None, card: dict | None = None) -> dict[str, str]:
    """审批卡的选项文字：有哪几个选项由代码按结构定好（slots：id / decision / scope / value），文字走同一个出选项入口
    （ask_model，kind=approval.options，提示词块 steps/option_approval），文字只由模型写。
    校验：这类卡登记了 label_check（approval_card.register_label_check，付款卡：设备词当宾语 / 与动作不符）的，不合格的文字不放行；
    主按钮（allow_once / deny）缺文字或被拒：带原因重问模型一次，只点名还缺的 id，已合格的保留。
    重问后仍缺：这类卡登记了 label_fallback 的用最小兜底（只是兜底，记一条警告）；没登记的照契约发出（CONTRACT「没写的选项不下发，Core 和端上都不补默认文字」，
    用户随时可以在会话里打字批准，由主模型调 approval.decide），同样记警告。失败 / 超时 → {}（再走上面的兜底 / 契约）。"""
    if not slots or not _pol("agent", True):  # 总开关 options.agent 管两条路（关了 = 都不调模型）
        return {}
    from ..jobs.approval_card import label_fallback, label_problem

    en = i18n.effective(app) == "en"
    ids = [x["id"] for x in slots]
    cap = int(_pol("max_option_chars_en", 40) if en else _pol("max_option_chars", 20))
    card = card if card is not None else card_view
    card_json, slot_json = json.dumps(card_view, ensure_ascii=False), json.dumps(slots, ensure_ascii=False)
    system = prompts.render("steps/option_approval", card=card_json, slots=slot_json, chars=cap)

    def vet(got: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
        ok, bad = {}, {}
        for i, t in got.items():
            why = label_problem(card, i, t)
            (bad if why else ok).__setitem__(i, why or t)
        return ok, bad

    out, bad = vet(clean_labels(app, await ask_model(app, kind="approval.options", system=system, schema=_labels_schema(), sid=sid), ids))
    need = [i for i in PRIMARY_SLOTS if i in ids and i not in out]
    if need:  # 重问一次：同一份提示词，末尾点名缺的 / 被拒的（带原因）；已合格的字保留，不让第二次的回答改掉第一次已经合格的
        feedback = ("上次被拒的原因：" + "；".join(bad[i] for i in need if i in bad) + "。") if any(i in bad for i in need) else ""
        more, bad2 = vet(clean_labels(app, await ask_model(app, kind="approval.options", system=system + "\n\n" + prompts.render("steps/option_approval_retry", missing=json.dumps(need), rejected=feedback),
                                                           schema=_labels_schema(), sid=sid), ids))
        out = {**{k: t for k, t in more.items() if k not in out and t not in out.values()}, **out}
        if still := [i for i in PRIMARY_SLOTS if i in ids and i not in out]:
            fb = {k: t for k, t in label_fallback(card, en).items() if k in still and k in ids}
            log.warning("审批卡主按钮文字重问后仍缺 / 不合格 %s（被拒：%s）：%s", still, {**bad, **bad2}, "用最小兜底文案" if fb else "卡照契约发出（没写的选项不下发）")
            out = {**out, **fb}
    return out


async def supply(app: "App", sid: str, mid: str, text: str, *, audience: str = "chat", kind: str | None = None, tier: int | None = None) -> list[dict]:
    """这条已经写好的消息正文像在问他选择、却没挂选项卡：问选项模型要一组选项挂上。已经有选择类卡片的不动。
    tier：给了就按它（主动投递在回合外调，传投递回合的档）；不给就继承当前回合。"""
    if not _pol("agent", True) or not worth_asking(text, kind):
        return []
    if any(p["kind"] in CHOICE_KINDS for p in app.presentations.for_message(mid)):
        return []
    from ..jobs import steps as jobs_steps

    ticket = jobs_steps.option_enter(app, sid, mid)  # 登记成「选项补充」：计数、永不排队，模型调用走用户当面档（优先级最高）
    try:
        with model_gate.level(jobs_steps.option_tier(tier)):
            opts = await propose(app, text, audience, sid=sid, mid=mid)
    finally:
        gate_of(app).release(ticket)
    if not opts:
        return []
    return [app.presentations.create_attached("option", {"prompt": "", "options": opts}, sid, mid)]
