# 审批卡的内容（U09 / L1）：可选的决定、闸门结果、把一次工具调用规范成卡片内容的 card_of、把改写后的正文写回参数的 with_body。
# 原在业务层 sentinel.py；hybrid/remote.py、stop_report.py（L1）要用，搬到这里免得基础设施层向上 import 业务层。内容与行为原样，没有改字。
# 不同工具的卡由各自模块经 register_card 登记（如 lan_guard），card_of 先查这张表；L1 不 import 业务层。
# 付款卡同理：付款的细节（手机付款卡的逐样一行 / 阶段、读不到金额不出卡、卡上逐行展示）由付款模块（phone_pay / pay_card）按「卡类别」登记，
# 这里和哨兵只查表、不认识付款模块（register_card_extra / register_precheck / register_view）。
from __future__ import annotations

import ast
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

DECISIONS = ("allow_once", "allow_session", "allow_always", "deny", "deny_session", "deny_always", "timed_out")
ALLOW = {"allow_once", "allow_session", "allow_always", "auto_allow"}

# 危险命令卡（T-041，danger.py 送审）：approvals.tool 记这个名字
DANGER_TOOL = "exec.danger"

# 「工具名 → 生成卡片内容的函数」：模块自己在模块级登记，card_of 按工具名先查这里
_CARD_FNS: dict[str, Callable[[dict], dict]] = {}


def register_card(tool: str, fn: Callable[[dict], dict]) -> None:
    """登记一个工具的卡片生成函数（参数是工具原始参数，返回卡片 dict）。"""
    _CARD_FNS[tool] = fn


# 「卡类别（card.kind）→ 钩子」的三张小表；同一个模块重复登记（重新 import）按函数名去重
_CARD_EXTRAS: dict[str, list[Callable[[dict, dict], None]]] = {}
_PRECHECKS: dict[str, list[Callable[[dict], str | None]]] = {}
_VIEWS: dict[str, list[Callable[[dict], dict]]] = {}
_LABEL_VIEWS: dict[str, list[Callable[[dict], dict]]] = {}
_LABEL_CHECKS: dict[str, list[Callable[[dict, str, str], str | None]]] = {}
_LABEL_FALLBACKS: dict[str, list[Callable[[dict, bool], dict[str, str]]]] = {}


def _add(table: dict, kind: str, fn: Callable) -> None:
    table[kind] = [f for f in table.get(kind, []) if f.__qualname__ != fn.__qualname__] + [fn]


def register_card_extra(kind: str, fn: Callable[[dict, dict], None]) -> None:
    """card_of 生成这一类（kind）的卡之后调：fn(工具原始参数, 卡)，原地补这一类专属的字段（手机付款卡的逐样一行、阶段这些）。"""
    _add(_CARD_EXTRAS, kind, fn)


def register_precheck(kind: str, fn: Callable[[dict], str | None]) -> None:
    """出卡前的检查：fn(卡) 返回「不许出卡」的原因（给用户 / 模型看的话），可以出卡返回 None。gate 对每张要出的卡查这张表。"""
    _add(_PRECHECKS, kind, fn)


def register_view(kind: str, fn: Callable[[dict], dict]) -> None:
    """端上看卡时（sentinel.view）并进这一类卡的展示字段：fn(卡) 返回要并进去的 dict（付款卡的 rows）。"""
    _add(_VIEWS, kind, fn)


def register_label_view(kind: str, fn: Callable[[dict], dict]) -> None:
    """给写按钮文字的模型看的卡（option_agent.approval_view）并进这一类卡的字段：fn(卡) 返回要并进去的 dict（付款卡的动作 / 订单内容）。"""
    _add(_LABEL_VIEWS, kind, fn)


def label_view_extra(card: dict) -> dict:
    out: dict = {}
    for fn in _LABEL_VIEWS.get(str(card.get("kind") or ""), ()):
        out.update(fn(card))
    return out


def register_label_check(kind: str, fn: Callable[[dict, str, str], str | None]) -> None:
    """校验模型写的按钮字：fn(卡, 选项 id, 文字) 返回「为什么不合格」（会原样带给模型重写），合格返回 None。只拦明显错的，不改字、不替模型写。"""
    _add(_LABEL_CHECKS, kind, fn)


def register_label_fallback(kind: str, fn: Callable[[dict, bool], dict[str, str]]) -> None:
    """模型重写一次仍不合格 / 仍缺字时的最小兜底：fn(卡, 是否英文) -> {选项 id: 文字}。只是兜底，不是常规路径。"""
    _add(_LABEL_FALLBACKS, kind, fn)


def label_problem(card: dict, slot_id: str, label: str) -> str | None:
    for fn in _LABEL_CHECKS.get(str(card.get("kind") or ""), ()):
        if why := fn(card, slot_id, label):
            return why
    return None


def label_fallback(card: dict, en: bool) -> dict[str, str]:
    out: dict[str, str] = {}
    for fn in _LABEL_FALLBACKS.get(str(card.get("kind") or ""), ()):
        out.update(fn(card, en))
    return out


def precheck(card: dict) -> str | None:
    for fn in _PRECHECKS.get(str(card.get("kind") or ""), ()):
        if why := fn(card):
            return why
    return None


def view_extra(card: dict) -> dict:
    out: dict = {}
    for fn in _VIEWS.get(str(card.get("kind") or ""), ()):
        out.update(fn(card))
    return out


# 设备命令 -> 渠道（CA-02）；未知的对外命令按“消息”
DEVICE_CHANNEL = {"sms.send": "sms", "email.send": "email", "message.send": "message", "call.place": "call", "phone.dial": "call", "notifications.action": "notification"}
# notification = 用手机通知自带的回复框回复；connector = 连接器（MCP）的写操作；app = 手机操作器在某个 App 里点会对外生效的按钮（phone_use）
CHANNELS = ("email", "sms", "message", "call", "web", "notification", "connector", "app")
SMS_TOOL, NOTIF_TOOL, PHONE_TAP_TOOL = "phone.sms", "phone.notifications", "phone.task.tap"
PHONE_UNLABELED = "这个按钮在屏幕上没有文字，我认为它是「{label}」"  # 手机审批卡上的一行，也进卡面实情的「没读清」（phone_use.ask）


def first_of(d: dict, *keys: str) -> Any:
    for k in keys:
        v = d.get(k)
        if v not in (None, "", []):
            return v
    return None


def _names(v: Any) -> str:
    if isinstance(v, (list, tuple)):
        return ", ".join(str(x) for x in v if x)
    return str(v) if v not in (None, "") else ""


def _host(url: str | None) -> str:
    return ((urlparse(url).hostname or "") if url else "").lower().removeprefix("www.")


def card_of(tool: str, args: dict, approval: str = "ask") -> dict:
    """审批卡规范视图（CA-06）。只有两类：send（对外发送）/ payment（付款）；另有危险命令卡 danger（T-041，danger.py 给全字段）。"""
    a = args or {}
    if tool == DANGER_TOOL:
        return {"kind": "danger", "editable": False, **{k: a.get(k) for k in ("command", "lang", "cwd", "device_id", "device_display", "classes")}}
    if approval == "payment" or tool == "checkout.submit":
        # 手机付款（phone.task.tap 的付款卡，由 Core 自己在 phone_use 里组装）和设备付款命令（payment.pay / purchase，参数来自模型）是两种付款类型：
        # 「金额核对只提醒、读不到金额也出卡可批」只属于前者，由这里按类型判（params 并进顶层之前看 command），不从任何会被模型控制的参数里读标志
        phone_tap = tool == "device.invoke" and a.get("command") == PHONE_TAP_TOOL
        # 设备付款命令（device.invoke 的 payment.pay / purchase）商户、金额在 params 里，顶层只有 node_id / command / params
        if tool == "device.invoke" and isinstance(a.get("params"), dict):
            a = {**a, **a["params"]}
        url = str(first_of(a, "url", "merchant_url") or "")
        items = a.get("items") or []
        card = {"kind": "payment", "merchant": a.get("merchant") or a.get("merchant_name") or _host(url) or a.get("recipient") or "",
                "domain": _host(url), "url": url if url.startswith(("http://", "https://")) else "",
                "amount_minor": a.get("amount_minor"), "currency": str(a.get("currency") or "").upper(),
                "amount": a.get("amount") if a.get("amount_minor") is None else None,
                "items": [str(x) for x in items] if isinstance(items, list) else [str(items)],
                "summary": a.get("summary") or "", "screenshot_url": a.get("screenshot_url") or None, "editable": False}
        if a.get("amount_missing"):  # 金额读不到：端上写「金额未读到」
            card["amount_missing"] = True
        if phone_tap:  # 手机付款：金额核对只提醒不强制（2026-11-19），读不到金额也出卡、可批
            card["amount_warn_only"] = True
        for fn in _CARD_EXTRAS.get("payment", ()):  # 手机付款卡的 fields / lines / stage / order_kind 等：phone_pay 登记
            fn(a, card)
        return card
    if a.get("notif_risk"):  # 点手机通知上的发送 / 回拨 / 删除按钮（phone.notifications tap、device.invoke notifications.action）
        return _notif_tap_card(a)
    if tool == "device.invoke":
        p = a.get("params") or {}
        cmd = str(a.get("command") or "")
        ch = DEVICE_CHANNEL.get(cmd, "message")
        rec = _names(first_of(p, "to", "recipient", "recipients", "number", "phone", "phone_number", "address"))
        return {"kind": "send", "channel": ch, "recipient": rec,
                "recipient_display": _names(first_of(p, "name", "display_name", "recipient_name", "contact")) or rec,
                "subject": str(p.get("subject") or "") if ch == "email" else "",
                "body": str(first_of(p, "body", "text", "message", "content", "reply_text") or ""), "attachments": _attachments(p), "editable": ch != "call",
                **_parties(p)}
    if tool.startswith(("mcp.", "connector.")) and tool.count(".") >= 2:
        # 连接器写操作（MCP server，或 Core 代调的 CLI 连接器 connector.<id>.<子命令>）：卡上写清是哪个连接器的哪个动作和参数；不可改写
        _, server, fn = tool.split(".", 2)
        try:
            detail = json.dumps(a, ensure_ascii=False, indent=1, default=str) if a else ""
        except (TypeError, ValueError):
            detail = str(a)
        return {"kind": "send", "channel": "connector", "recipient": server, "recipient_display": server, "subject": "", "action": fn,
                "body": (fn + ("\n" + detail if detail else ""))[:4000], "attachments": [], "editable": False}
    if tool == SMS_TOOL:
        rec = _names(first_of(a, "recipients", "contact_ids"))
        return {"kind": "send", "channel": "sms", "recipient": rec, "recipient_display": _names(a.get("recipient_display")) or rec, "subject": "",
                "body": str(a.get("body") or ""), "attachments": [], "editable": True}
    if tool == PHONE_TAP_TOOL:
        # 「在 <App> 点「<按钮>」」：recipient 是包名（同 App 认同一对象），body 是屏幕上已经写好、点下去就发出的内容
        pkg = str(a.get("app") or "")
        fields = [{"label": "这次任务", "value": str(a["task"])}] if a.get("task") else []
        if a.get("unlabeled"):  # 点的元素在节点树里没有文字，按钮文字是操作器认的：排在最前面，用户先看到
            fields.insert(0, {"label": "按钮", "value": PHONE_UNLABELED.format(label=str(a.get("label") or "")[:40])})
        return {"kind": "send", "channel": "app", "recipient": pkg, "recipient_display": str(a.get("app_name") or "") or pkg or "这个 App",
                "subject": "", "intent": str(a.get("label") or ""), "body": str(a.get("detail") or ""), "fields": fields,
                "attachments": [], "editable": False}
    if tool == "setup.module":  # 助理替你开关功能（T-325）：卡上的话由端上按 id / on / also 拼
        from ..conf.module_switch import card

        return card(a)
    if tool in _CARD_FNS:  # 由工具所在模块登记的卡（lan_guard：命令访问内网 / 本机）
        return _CARD_FNS[tool](a)
    if tool == "device.unpair":  # 移除设备：写清是哪台、移除后会怎样；不可改写
        who = str(a.get("display_name") or a.get("node_id") or "")
        fields = [{"label": "移除后", "value": "它会马上断开，要重新登录才能再用"}] + ([{"label": "上次在线", "value": str(a["last_seen"])}] if a.get("last_seen") else [])
        return {"kind": "send", "channel": "device", "recipient": str(a.get("node_id") or ""), "recipient_display": who, "subject": "",
                "body": "", "fields": fields, "attachments": [], "editable": False}
    if tool == NOTIF_TOOL:
        # 回给哪条通知的谁（mobile_tools.notif_prepare 从手机上找到这条通知后补上 App 和原文）
        who = str(first_of(a, "to", "conversation") or "")
        what = " · ".join(x for x in (str(a.get("notif_app") or ""), str(a.get("notif_text") or "")) if x)
        return {"kind": "send", "channel": "notification", "recipient": who, "recipient_display": who, "subject": "",
                "body": str(a.get("reply_text") or ""), "attachments": [], "editable": True,
                **({"parties": [{"label": "回复的通知", "value": what}]} if what else {})}
    if tool == "browser.submit":
        # 站点、要做的事、要提交的每一项分开给（规格 §6.3）；body 留一份拼好的文本给只认 body 的端（通知等）
        dom = a.get("domain") or _host(a.get("url"))
        fields = [{"label": str(f.get("label") or ""), "value": str(f.get("value") or "")} for f in a.get("fields") or [] if isinstance(f, dict)]
        body = "\n".join(x for x in (a.get("intent") or "", a.get("submission") or "") if x)
        return {"kind": "send", "channel": "web", "recipient": dom, "recipient_display": dom, "subject": "", "body": body,
                "intent": str(a.get("intent") or ""), "fields": fields, "attachments": [], "editable": False}
    if tool == "browser.files":
        dom = _host(a.get("url"))
        names = a.get("names") or a.get("files") or []
        return {"kind": "send", "channel": "web", "recipient": dom, "recipient_display": dom, "subject": "", "body": "",
                "attachments": [{"name": str(n), "kind": "document"} for n in names], "editable": False}
    ch = str(a.get("channel") or "email").lower()
    ch = {"mail": "email", "text": "sms", "imessage": "message", "phone": "call"}.get(ch, ch)
    ch = ch if ch in CHANNELS else "message"
    rec = _names(first_of(a, "recipient", "to", "recipients"))
    return {"kind": "send", "channel": ch, "recipient": rec, "recipient_display": _names(a.get("recipient_display")) or rec,
            "subject": str(a.get("subject") or "") if ch == "email" else "", "body": str(a.get("body") or a.get("text") or ""),
            "attachments": _attachments(a), "editable": ch not in ("call", "web"), **_parties(a)}


def action_of(card: dict) -> str:
    """这张卡「要做的动作」一句话（给写按钮文字的模型看，方向由代码按结构定，不让模型从名词猜）：
    开 / 关功能、移除设备。其它卡（发送、付款、连接器、点按钮…）本身就带动作字段，返回空。"""
    if card.get("kind") == "module" and card.get("name"):
        return ("开启" if card.get("on") else "关掉") + f"「{card['name']}」"
    if card.get("kind") == "send" and card.get("channel") == "device" and card.get("recipient_display"):
        return f"移除设备「{card['recipient_display']}」"
    return ""


def _notif_tap_card(a: dict) -> dict:
    """和手机任务里点 App 按钮同一种卡（channel=app）：在哪个 App 点「哪个按钮」，正文是那条通知（T-037）。"""
    pkg = str(a.get("notif_package") or "")
    return {"kind": "send", "channel": "app", "recipient": pkg, "recipient_display": str(a.get("notif_app") or "") or pkg or "这个 App",
            "subject": "", "intent": str(a.get("notif_button") or ""), "body": str(a.get("notif_text") or ""),
            "fields": [{"label": "在哪里", "value": "手机通知上的按钮"}], "attachments": [], "editable": False}


def _attachments(a: dict) -> list[dict]:
    """将要发出的全部附件（G-D04-26）：模型给的，加上转发默认带出的原邮件附件（mail_tool._prepare 写进 forward_attachments）。"""
    out = []
    for key in ("attachments", "forward_attachments"):
        atts = a.get(key) or []
        for x in atts if isinstance(atts, list) else [atts]:
            name = x.get("name") or x.get("filename") or x.get("path") if isinstance(x, dict) else x
            if name:
                out.append({"name": str(name), "kind": (x.get("kind") if isinstance(x, dict) else None) or "document"})
    return out


def _parties(a: dict) -> dict:
    """收件人之外也会收到的人（G-D04-24 / G-D20-01）：抄送、密送逐行上卡；all_recipients 是收件人 + 抄送 + 密送，放行范围按它算。"""
    cc, bcc = _names(a.get("cc")), _names(a.get("bcc"))
    if not cc and not bcc:
        return {}
    rows = [{"label": "抄送", "value": cc}] * bool(cc) + [{"label": "密送", "value": bcc}] * bool(bcc)
    every = recipient_set([first_of(a, "recipient", "to", "recipients", "number", "phone", "address"), cc, bcc])
    return {"parties": rows, "all_recipients": ", ".join(every)}


def with_body(tool: str, payload: dict, body: str) -> dict:
    """改写后的正文写回原始参数里对应的位置（设备命令在 params 里）。"""
    if tool == "device.invoke":
        p = dict(payload.get("params") or {})
        key = next((k for k in ("body", "text", "message", "content", "reply_text") if k in p), "text")
        p[key] = body
        return {**payload, "params": p}
    if tool == NOTIF_TOOL:
        return {**payload, "reply_text": body}
    return {**payload, "body": body}


_REC_SPLIT = re.compile(r"[,;，；\n]")


def recipient_set(v: Any) -> list[str]:
    """收件人的规范化集合：去空白、小写、去重、排序。单个值、单元素列表、逗号 / 分号隔开的一串都得到同一结果。
    也认旧记录里列表被 str() 存下来的样子（"['a@example.com']"）。认不出的元素原样保留成文本，不丢——
    丢掉就等于把收件人集合变小，授权范围会变宽。"""
    if v in (None, ""):
        return []
    if isinstance(v, str):
        t = v.strip()
        if t[:1] in ("[", "(") and t[-1:] in ("]", ")") and len(t) <= 20000:
            try:
                parsed = ast.literal_eval(t)
            except (ValueError, SyntaxError, MemoryError, RecursionError):
                parsed = None
            if isinstance(parsed, (list, tuple, set, frozenset)):
                return recipient_set(list(parsed))
        items: list[Any] = _REC_SPLIT.split(t)
    elif isinstance(v, (list, tuple, set, frozenset)):
        items = []
        for x in v:
            items.extend(recipient_set(x) if isinstance(x, (str, list, tuple, set, frozenset)) else [x])
    else:
        items = [v]
    out = set()
    for x in items:
        if x in (None, ""):
            continue
        if isinstance(x, dict):
            x = first_of(x, "address", "email", "number", "phone", "id", "name") or json.dumps(x, sort_keys=True, ensure_ascii=False, default=str)
        x = " ".join(str(x).split()).lower()
        if x:
            out.add(x)
    return sorted(out)


@dataclass
class GateResult:
    allowed: bool
    args: dict
    decision: str
    reason: str
    approval_id: str | None = None
    hint: str | None = None  # 给模型的一句提示（同一收件人 / 渠道连续被批准后，可以问用户要不要以后直接发）；agent 附在工具结果里

    @property
    def spoke(self) -> bool:
        return self.decision == "user_spoke"  # sentinel.USER_SPOKE：等卡时他说了话 / 点了卡，卡仍是待批

    def refusal(self, did: str = "这一步") -> str:
        """没放行时对外写的原因，只按真实决定写（不把「他刚说了话」「等过期」写成「他没同意」）。"""
        if self.spoke:
            return f"{did}还在等用户确认，他刚说了话；这次没做，卡仍是待批"
        if self.decision == "timed_out":
            return f"等确认过期了，{did}没有做"
        if self.decision in ("held_unattended", "pending_later"):
            return self.reason
        return f"用户没有同意，{did}没有做"
