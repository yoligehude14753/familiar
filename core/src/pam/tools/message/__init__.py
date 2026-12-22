# message.use（dev-contract S5 / D3）：替用户起草或真实发出一条消息，channel 选 email / sms。替代旧的 message.send（只写 outbox 不发）。
# 路由：email -> mail_tool.send_mail（SMTP，它自己记 outbox）；sms -> Android 节点命令 message.send（Familiar 是默认助理时才有）；
# 审批：action=send 时弹审批卡（卡读 channel / to / subject / body / attachments；用户改写的正文回到 args["body"]）。
# 失败不自动重发；每次起草、发送、失败都记一行 outbox。旧名 message.send 是别名（= message.use{action:send}，recipient 当 to），不下发给模型。
from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .. import outward
from ..outward import STR, STRS, action_enum, names
from ...base.tool_api import Tool
from ...base.toolresult import failed
from .. import S, ToolRegistry

if TYPE_CHECKING:
    from ...app import App
    from ...base.tool_api import ToolContext

NAME = "message.use"
LEGACY = "message.send"
ACTIONS = ("draft", "send")
CHANNELS = ("email", "sms")
NO_RETRY = "如实告诉用户，不要自动重发"
PHONE = re.compile(r"^\+?[0-9][0-9 \-()]{2,24}$")


def approval(app: "App", a: dict) -> str:
    """只有替用户发出去才弹卡。
    参数本身就不合法（收件人是用户本人、短信收件人不是号码……）时也不弹：让 handler 直接把错误回给模型，免得用户先批准再看它失败（A4）。"""
    if a.get("action") != "send":
        return "never"
    ch = _channel(a)
    if _check(a, ch):
        return "never"
    return "ask"


def _channel(a: dict) -> str:
    return str(a.get("channel") or "email").strip().lower()


def _failed(app, ctx, a: dict, channel: str, via: str, error: str, oid: str | None = None) -> dict:
    """记一行 failed（已有记录就改状态），统一返回错误。"""
    to = ", ".join(names(a.get("to")))
    body = str(a.get("body") or "")
    if oid:
        outward.update(app, oid, "failed", error=error)
    else:
        oid = outward.record(app, ctx, channel=channel, via=via, recipient=to, subject=str(a.get("subject") or ""),
                             body=body, status="failed", error=error)
    return {"error": error, "status": "failed", "outbox_id": oid, "channel": channel, "to": to, "body": body, "note": NO_RETRY}


def _check(a: dict, channel: str) -> str | None:
    if channel not in CHANNELS:
        return f"channel 只能是 {' / '.join(CHANNELS)}"
    to = names(a.get("to"))
    if not to:
        return "要给收件人 to"
    if outward.is_self(to):
        return outward.SELF_NOTE
    if not str(a.get("body") or "").strip():
        return "body 不能为空"
    if channel == "sms":
        bad = [x for x in to if not PHONE.match(x)]
        if bad:
            return f"短信收件人要是手机号：{', '.join(bad)}（先用 contacts.use 查号码）"
    if channel != "email" and a.get("attachments"):
        return "附件只支持 email"
    return None


# ---------- 起草 ----------
def _draft(app, ctx, a: dict) -> dict:
    ch = _channel(a)
    if ch not in CHANNELS:
        return {"error": f"channel 只能是 {' / '.join(CHANNELS)}"}
    to = names(a.get("to"))
    if outward.is_self(to):
        return {"error": outward.SELF_NOTE}
    body = str(a.get("body") or "")
    if not body.strip():
        return {"error": "body 不能为空"}
    subject = str(a.get("subject") or "") if ch == "email" else ""
    meta = {k: a[k] for k in ("device_id", "recipient_display", "attachments") if a.get(k)}
    oid = outward.record(app, ctx, channel=ch, via="draft", recipient=", ".join(to), subject=subject, body=body, status="draft", meta=meta)
    return {"status": "draft", "outbox_id": oid, "channel": ch, "to": to, "subject": subject, "body": body,
            "note": "只起草，没有发；用户同意后用 action=send"}


# ---------- 发送 ----------
async def _email(app, ctx, a: dict) -> dict:
    from ..mail import send_mail

    r = await send_mail(app, ctx, to=names(a.get("to")), subject=str(a.get("subject") or ""), body=str(a.get("body") or ""),
                        attachments=[str(x) for x in a.get("attachments") or []] or None)
    if not isinstance(r, dict):
        return _failed(app, ctx, a, "email", "smtp", "邮件发送没有返回结果")
    if failed(r):
        # send_mail 配置错误（not_configured / disconnected）不记 outbox；这里补一行 failed 记录
        if not r.get("outbox_id"):
            return _failed(app, ctx, a, "email", "smtp", str(r["error"]))
        return {"status": "failed", **r, "note": NO_RETRY}
    return {**r, "channel": "email"}


async def _sms(app, ctx, a: dict) -> dict:
    to = names(a.get("to"))
    body = str(a.get("body") or "")
    r = await outward.android(app, a.get("device_id"), "message.send", {"to": to[0] if len(to) == 1 else to, "body": body})
    if failed(r):
        err = str(r.get("error") or "")
        if "不支持 message.send" in err:
            err = "这台手机上的 Familiar 不能发短信：要先把 Familiar 设成默认助理（或更新 App）"
        return _failed(app, ctx, a, "sms", "android", err)
    res = r.get("result") if isinstance(r.get("result"), dict) else {}
    ext = res.get("message_id")
    oid = outward.record(app, ctx, channel="sms", via="android", recipient=", ".join(to), body=body, status="sent",
                         external_id=str(ext) if ext else None, meta={"device_id": r.get("device_id")})
    return {"status": "sent", "outbox_id": oid, "channel": "sms", "to": to, "body": body, "device_id": r.get("device_id"),
            **({"message_id": ext} if ext else {}), "note": "已发出"}


async def send(app: "App", ctx: "ToolContext", a: dict) -> dict:
    """真实发出（审批已在 agent 那一层做过）。a: channel / to / subject / body / attachments / device_id。"""
    ch = _channel(a)
    err = _check(a, ch)
    if err:
        return {"error": err}
    a = {**a, "channel": ch}
    if ch == "email":
        return await _email(app, ctx, a)
    return await _sms(app, ctx, a)


async def _legacy_args(app, ctx, a: dict) -> dict:
    """旧名 message.send 的参数 recipient 换成 to。放在 Tool.prepare（送审前）里做：审批判定、审批卡、执行看到的是同一份参数，
    不会因为审批函数认不出 recipient 就当成参数不全、不出卡直接发。"""
    if "recipient" in a and "to" not in a:
        a = {**{k: v for k, v in a.items() if k != "recipient"}, "to": a["recipient"]}
    return a


async def _use(app, ctx, a):
    act = str(a.get("action") or "")
    if act == "draft":
        return _draft(app, ctx, a)
    if act == "send":
        return await send(app, ctx, a)
    return {"error": f"action 只能是 {' / '.join(ACTIONS)}"}


DESC = ("替用户给别人起草或发出一条消息；收件人必须是具体的邮箱、手机号或会话，不能是用户本人（self / 我 / 用户 这类会被拒绝）。"
        "要提醒或告诉用户本人的话不用这个工具：直接写在回复里，定时任务的结果会推送到他的设备。"
        "action=send 是真的发出去：email / sms 发送前会弹审批卡给用户确认（卡上能改正文；他给过常设授权的收件人 / 渠道直接发，"
        "同一件事里刚批准过的不再逐条问），不用先在聊天里再问一遍。"
        "按用户平时怎么联系这个人选 channel：邮箱用 email（subject、attachments 是工作区路径）；手机号用 sms（device_id 不给就用在线的手机）；"
        "用户想先看看再发时用 action=draft。"
        "发送失败不要自动重发，如实告诉用户。")


DESC_SMS = ("替用户给别人起草或发出一条短信；收件人必须是具体的手机号，不能是用户本人（self / 我 / 用户 这类会被拒绝）。"
            "要提醒或告诉用户本人的话不用这个工具：直接写在回复里，定时任务的结果会推送到他的设备。"
            "action=send 是真的发出去：发送前会弹审批卡给用户确认（卡上能改正文；他给过常设授权的收件人 / 渠道直接发，"
            "同一件事里刚批准过的不再逐条问），不用先在聊天里再问一遍。"
            "channel 用 sms（device_id 不给就用在线的手机）；用户想先看看再发时用 action=draft。"
            "发送失败不要自动重发，如实告诉用户。")


def view(on, desc: str, params: dict) -> tuple[str, dict]:
    if on("mail_send"):
        return desc, params
    props = {k: v for k, v in params["properties"].items() if k not in ("subject", "attachments")}
    props["channel"] = {"type": "string", "enum": ["sms"]}
    return DESC_SMS, {**params, "properties": props}


# to 的 schema 写成数组，handler 也收逗号分隔的字符串；不用 anyOf，有的模型接口不认（同 contacts_tool）
def register(reg: ToolRegistry) -> None:
    reg.register(Tool(NAME, DESC,
                      S({"action": action_enum(ACTIONS), "channel": {"type": "string", "enum": list(CHANNELS)},
                         "to": STRS, "subject": STR, "body": STR, "attachments": STRS,
                         "device_id": STR, "recipient_display": STR}, ["action", "to", "body"]),  # channel 不写按 email（_channel）：schema 不能说必填
                      _use, approval="never", approval_fn=approval, scope_fields=("recipient", "to"), audiences=outward.AUDIENCES, view=view,
                      prepare=_legacy_args))
    # 旧名只是别名：关 message.use、白名单、policy 名单都对它一样生效；审批跟着 message.use 的 approval_fn（04 TA-F3）
    reg.alias(LEGACY, NAME, "send")
