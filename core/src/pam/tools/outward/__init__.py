# 对外与账号工具的公用件（dev-contract S5：mail / calendar / contacts / message）。
# outbox 改为发送记录：每次起草、发送、失败都记一行（channel、via、收件人、状态、外部 id），不再是"只排队不发"。
# 手机路由：calendar / contacts / message 的 source=android 经 device 节点命令执行（S3 实现 calendar.* / contacts.* / message.send）；
# 报了同名命令的 iPhone 也算手机（calendar.* / contacts.*，没有 message.send），docs/design/ios-node.md。
# 用法：outward.record(app, ctx, channel="email", via="smtp", recipient=..., body=..., status="sent")；
#       p = nodes.pick(app, platforms=nodes.PHONES, ...)；res = await outward.android(app, device_id, "contacts.search", {...})
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ...mesh import nodes
from ...store.db import dumps, new_id, now
from ...mesh.nodes import NodeError

if TYPE_CHECKING:
    from ...app import App
    from ...base.tool_api import ToolContext

# 发送记录的状态：draft（只起草）/ sent（已发出）/ submitted（已交出去，对方不回报送达）/ failed / denied / timed_out
STATUSES = ("draft", "sent", "submitted", "failed", "denied", "timed_out", "queued")
AUDIENCES = frozenset({"chat", "side", "worker"})  # 会弹审批卡的工具不给子 agent（docs/design/tools.md 审批分类第 4 条）


STR = {"type": "string"}
INT = {"type": "integer"}
BOOL = {"type": "boolean"}
STRS = {"type": "array", "items": STR}


def action_enum(actions: tuple[str, ...]) -> dict:
    return {"type": "string", "enum": list(actions)}


def ask_for(actions: set[str]):
    """approval_fn 工厂：这些 action 是代表用户对外发送（弹审批卡），其余直接做。"""
    def fn(app: "App", a: dict) -> str:
        return "ask" if str(a.get("action") or "") in actions else "never"
    return fn


def names(v: Any) -> list[str]:
    """收件人参数：字符串（逗号 / 分号分隔）或列表 -> 去空白的列表"""
    if v in (None, ""):
        return []
    items = v if isinstance(v, (list, tuple)) else str(v).replace(";", ",").split(",")
    return [str(x).strip() for x in items if str(x).strip()]


# 模型把「提醒用户本人」写成收件人时常用的占位词（bugs-0.3.7 A4：定时提醒到点被做成「给 self 发短信」）。
# 短信 / 消息频道是替用户对别人说话的通道；给用户本人的提醒走推送通知，工具层直接拒绝，不先弹审批卡。
SELF_WORDS = frozenset({"self", "me", "myself", "user", "owner", "the user", "you", "我", "自己", "我自己", "本人", "用户", "你", "主人"})
SELF_NOTE = ("收件人是用户本人，不走短信 / 消息：短信只用来替用户给别人发，收件人要是手机号或联系人。"
             "要提醒他本人，定时任务里直接把提醒内容写成最后那条回复（系统会推送到他的手机和电脑）；"
             "聊天里他亲口要求弹通知时才用 device.invoke 的 notify。")


def is_self(v: Any) -> bool:
    """收件人（字符串或列表）里有没有指用户本人的占位词。"""
    return any(x.strip().strip("<>[]()\"'").lower() in SELF_WORDS for x in names(v))


# ---------- 发送记录（outbox） ----------
def record(app: "App", ctx: "ToolContext | None", *, channel: str, recipient: str, body: str, status: str, via: str = "",
           subject: str = "", external_id: str | None = None, error: str | None = None, approval_id: str | None = None,
           meta: dict | None = None) -> str:
    oid = new_id("out")
    t = now()
    with app.db.write() as c:
        c.execute("INSERT INTO outbox(outbox_id,recipient,channel,subject,body,approval_id,status,created_at,via,session_id,external_id,error,sent_at,meta)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (oid, recipient or "", channel, subject or "", body or "", approval_id, status, t, via, ctx.session_id if ctx else None,
                   external_id, error, t if status in ("sent", "submitted") else None, dumps(meta or {})))
    return oid


def update(app: "App", oid: str, status: str, *, external_id: str | None = None, error: str | None = None) -> None:
    with app.db.write() as c:
        c.execute("UPDATE outbox SET status=?, external_id=COALESCE(?, external_id), error=?, sent_at=CASE WHEN ? IN ('sent','submitted') THEN ? ELSE sent_at END"
                  " WHERE outbox_id=?", (status, external_id, error, status, now(), oid))


# ---------- Android 节点路由 ----------
async def android(app: "App", device_id: str | None, command: str, params: dict) -> dict:
    """调手机节点命令（Android，或报了这条命令的 iPhone），统一成 {ok, result} 或 {"error": ...}；节点回 ok=false 时把它的 error 原样给出。
    命令归的高敏手机能力关着（Modules.device_off）不发到手机，回「功能已关闭」。"""
    if (off := app.modules.device_off(command)) is not None:
        return off
    p = nodes.pick(app, platforms=nodes.PHONES, need_cmds={"ios": (command,)}, device_id=device_id, what="只能发给手机")
    if p.error:
        return {"error": p.error}
    node = p.node_id
    try:
        r = await app.nodes.invoke(node, command, {k: v for k, v in params.items() if v is not None})
    except KeyError:
        return {"error": f"手机上的 Familiar 版本还不支持 {command}，请更新 App"}
    except NodeError as e:
        return {**e.as_result(app), "device_id": node}
    if isinstance(r, dict) and r.get("ok") is False:
        return {"error": str(r.get("error") or "手机上执行失败"), "device_id": node}
    res = r.get("result") if isinstance(r, dict) and "result" in r else r
    return {"ok": True, "device_id": node, "result": res}


def register(reg) -> None:
    """注册 message / mail / calendar / contacts 四个工具（tool_assembly.install 调用）。"""
    from .. import calendar as calendar_tool, contacts as contacts_tool, mail as mail_tool, message as message_tool

    for m in (mail_tool, calendar_tool, contacts_tool, message_tool):
        m.register(reg)
