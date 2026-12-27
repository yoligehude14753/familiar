# sentinel 审批：需审批的工具调用先匹配 grant（用户点的放权）→ 否则生成审批并阻塞等待决策。
# L4 验收规则是模型建任务时自己写的，只用来判断做完没有，不放行审批（原则 25：模型不能给自己放行；不满足的写进卡的 reason 供参考）。
# 决策来自其他进程写库（`pam approve <id> <decision>`），这里轮询 approvals 表，带超时（timed_out）。
# 付款类（approval="payment"）一律逐笔：不看 grant、不生成 always grant。
# 分类读 policies/tools.toml [approval]：extra_outward_tools / extra_payment_tools 只能加严（effective_approval）；等待上限读 policies/approvals.toml（timeout_s / payment_timeout_s）。
# 审批卡（cards-approval）：card_of() 把各工具的原始参数规范成两类卡 send / payment，端上只渲染 card；
# “只对这个任务允许”= allow_session，按来源收窄：聊天一轮回复或一个浏览器任务（turn）/ 定时任务（schedule）/ 点子（idea）/ 动态（feed），
# 再按收件人（网页卡按站点域名）收窄；取不到收件人 / 站点时不生成授权，决定记为只这一次（allow_once / deny），状态行据此如实显示。
# 同一回合内被拒绝或过期的对象（MVP E13）：按 (卡类别, 对象) 记下，本回合再对它送审——换工具也一样——直接拒（decision=deny_repeat），不再弹卡。
# 对外发送的同意（2026-11-10 用户定，design.md §6.5「同意原则」）：默认发送前问；卡上一次点击可放权（allow_always + scope）：
#   recipient = 以后发给这个人都直接发，channel = 以后这个渠道（邮件 / 短信 / 电话 / 通知回复…）都直接发，domain = 这个网站，
#   connector = 这个连接器的写操作，workflow = 这个工作流。始终拒绝（deny）优先于任何允许。付款不在其内，永远逐笔。
# 授权的 tool 列：按渠道 / 连接器建立的授权写成 "channel:<渠道>" / "connector:<连接器>"，同一渠道的几个工具（message.use、mail.use、
#   phone.sms、device.invoke）共用一条；旧记录里是具体工具名，照旧匹配。
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import nullcontext
from functools import cache
import re
import sqlite3
import time
from collections import OrderedDict
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from . import bg_guard
from ..base import design, toolfail
from . import lan_guard
from ..jobs import origins, run_center
from ..runtime import shutdown
from ..jobs.approval_card import ALLOW, DANGER_TOOL, DECISIONS, DEVICE_CHANNEL, NOTIF_TOOL, PHONE_TAP_TOOL, SMS_TOOL, GateResult, card_of, first_of, precheck, view_extra, recipient_set
from ..conf.config_check import policy_num
from ..store.db import DB, dumps, new_id, now
from ..store.events import APPROVAL_DECIDED, APPROVAL_DELETED, APPROVAL_LATER, APPROVAL_REQUESTED, EventBus

if TYPE_CHECKING:
    from ..base.tool_api import Tool, ToolContext
    from ..tools import ToolRegistry

log = logging.getLogger("pam.sentinel")


STRICT = {"never": 0, "ask": 1, "payment": 2}
# 批准之后那一步的结果（approvals.outcome，T-184）：卡上「已批准 · 已发出」「已批准 · 没付成：余额不足」。成功只在发出 / 付款时写，别的成功不多说
OUTCOME = {"sent": ("已发出", "Sent"), "paid": ("已付", "Paid"), "unsent": ("没发出", "Not sent"), "unpaid": ("没付成", "Not paid"),
           "failed": ("没做成", "Didn't go through"), "unknown": ("结果不明，可能已经生效", "Result unclear, it may have gone through"),
           # 危险命令卡（T-041）：批准后命令真跑了才写「已执行」；跑了但退出码不是 0 写报错那句；批准时设备掉线写没有执行
           "ran": ("已执行", "Ran"), "ran_failed": ("已执行，但命令报错", "Ran, but the command failed"),
           "offline": ("设备离线，没有执行", "Device offline, nothing was run")}
# 没批就收掉的卡（decided_by.via）：喊停 / 归档 / 那件任务已经结束，卡上写「已作废」，不写「已过期」
VOID_VIA = {"stopped": ("已作废：停下了，没有执行", "Voided: stopped, nothing was done"),
            "archived": ("已作废：对话归档了，没有执行", "Voided: chat archived, nothing was done"),
            "ended": ("已作废：这件任务已经结束，没有执行", "Voided: the task already ended, nothing was done"),
            # 定时任务留成「待你批准」的卡（approvals.later）：用户选了不用了 / 堆太多清掉最早的 / 那件任务或宿主消息已经不在（expired = 旧版本按年龄作废留下的记录，现在不再产生）
            "dismissed": ("已作废：你选了不用了，没有执行", "Voided: you chose not needed, nothing was done"),
            "overflow": ("已作废：待你批准的太多，较早的已清理，没有执行", "Voided: too many waiting, older ones were cleared, nothing was done"),
            "expired": ("已作废：放太久了，没有执行", "Voided: waited too long, nothing was done"),
            "gone": ("已作废：这件任务已经不在了，没有执行", "Voided: the task is gone, nothing was done"),
            "replaced": ("已作废：被更新的一张代替了，没有执行", "Voided: replaced by a newer one, nothing was done")}
SENT_CHANNELS = ("email", "sms", "message", "notification")  # 成功了写「已发出」的渠道；网页提交、手机 App 里点、打电话不写

# 没人在场的回合（origins.unattended）碰到要批准的动作、又没有长期授权：不出卡，记一条审计，交回模型做到差一步（原则 23、DEC-03）
HELD = "held_unattended"
HELD_REASON = "后台没人在场，也没有你给过的长期授权：这一步没做，停在差一步交给你"
HELD_HINT = ("这一轮没人在场，这一步要用户确认，代码没有执行，也没有弹卡。不要再试，也不要换工具或换说法绕过；"
             "把它之前能做的都做完，停在这一步，在结果里写清：已经备好了什么、还差哪一步、用户点头后会发生什么（发给谁 / 付多少 / 改什么）。")


# 定时任务的审批等了 timeout_s 还没人批：不作废，留成「待你批准」（approvals.later.parked_at 有值，status 仍是 pending）；
# 用户之后批准 → 在那次运行的会话里接着做那一步（tasks.Tasks.queue_approvals）。这一步没做、告诉模型停在这里（approval_denied.md pending_later）
PENDING_LATER = "pending_later"
LATER_LABEL = ("待你批准：到点时你不在，这一步还没做", "Waiting for your OK: you weren't around, so this step hasn't been done")
LATER_REASON = "到点时用户没在，这一步还没做；已留成「待你批准」的卡片，他批准后会接着做"
LATER_ORIGINS = ("schedule", "goal", "proactive", "proactive_work", "hook")  # policies/approvals.toml [later] origins 缺省值

# 主回合自己在等卡时用户说了话（打字或点卡，M65）：卡不作废、仍是待批，这次工具调用先回「在等用户确认」，回合进下一步把那句话交给模型，由模型调 approval.decide
USER_SPOKE = "user_spoke"
USER_SPOKE_REASON = "请求仍在等用户确认；无关插话不取消，批准后由 Familiar 执行原编号。"


def blocked_result(gate: GateResult, *, command: str = "", hint: str = "", **extra: Any) -> dict:
    """普通审批和工具内部审批共用未执行回执。decision 保留待批、过期和拒绝的区别。"""
    error = "审批未通过"
    if gate.spoke:
        error, hint = "在等用户确认，他刚说了话", gate.hint or ""
    elif gate.decision == HELD:
        error, hint = gate.reason, HELD_HINT
    elif gate.decision in (PENDING_LATER, "deny_repeat", "grant_deny"):
        error = gate.reason
    elif command:
        reason = "等确认过期了" if gate.decision == "timed_out" else "用户没有同意"
        error = f"{command}没有执行，{reason}"
    return toolfail.result(toolfail.make(toolfail.Kind.DENIED, detail=error), not_run=True,
                           decision=gate.decision, approval_id=gate.approval_id, reason=gate.reason,
                           hint=hint, **extra)


def reseal_card_digest(db, approval_id: str, card: dict, digest: str) -> None:
    """把编辑后重算的规范哈希写回卡上（属主写点：approvals 由本模块拥有，turn.tools 只调这里）。"""
    import json as _json
    with db.write() as c:
        c.execute("UPDATE approvals SET card=? WHERE approval_id=?",
                  (_json.dumps({**card, "sec_digest": digest}, ensure_ascii=False), approval_id))


def effective_approval(name: str, approval: str) -> str:
    """工具的实际审批类型：内置类型和 policy 追加的取更严的那个（policy 不能把对外、付款降成 never）。"""
    from ..base.tool_api import current_name

    pol = design.policy("tools")
    name = current_name(name)  # 名单里写旧名、调用用现名（或反过来）都按同一个工具比（04 G04-F6）
    extra = "payment" if name in {current_name(x) for x in pol.get("approval.extra_payment_tools", []) or []} else \
        "ask" if name in {current_name(x) for x in pol.get("approval.extra_outward_tools", []) or []} else "never"
    return max(approval or "never", extra, key=lambda a: STRICT.get(a, 0))


# 每次都出卡、和付款一样不看授权 / 验收规则、也不生成授权的工具（DEC-19：助理移除设备一律由用户在卡上确认）
# 读过外来内容的回合里命令访问内网 / 本机（lan_guard.TOOL）：每次都问、只有允许一次 / 拒绝
# setup.module：助理打开实验项、关数据来源 / 主动消息（T-325）；setup.engine：装 / 升级 / 起停引擎（下载执行安装脚本、sudo systemctl），每次都问、不能记住授权（C13-08）
EVERY_TIME = frozenset({"device.unpair", lan_guard.TOOL, "setup.module", "setup.engine"})

# 不在工具注册表里、由浏览器 agent 现建 gate_tool 送审的工具（browser/agent.py、browser/manager.py）；lan_guard.TOOL 由 agent 现改名送审
GATED = {"browser.submit": "ask", "browser.files": "ask", "checkout.submit": "payment", "phone.task.tap": "ask", lan_guard.TOOL: "ask", "exec.danger": "ask"}

# 危险命令卡（T-041，danger.py 送审）：approvals.tool 记这个名字；「这一类以后不用问」按类记成 grants(tool=DANGER_TOOL, scope_kind=danger_class,
# scope_value=类的键)，不分设备、不分会话；一条命令命中几类时要每一类都放行过才不问。没有「始终拒绝」，也不连带这一轮的临时放行
DANGER_SCOPE = "danger_class"


@cache
def _conditional_asks() -> dict[str, str]:
    """工具内部按条件送审的名称和说明只读权限登记表，不作为可调用动作下发。"""
    import tomllib

    from ..base import respath

    with respath.pkg_file("data", "permission_registry.toml").open("rb") as f:
        entries = tomllib.load(f)["permission"]
    return {e["id"]: e["conditional_ask"] for e in entries if "conditional_ask" in e}


async def _approval_only(_app, _ctx, _args):
    raise RuntimeError("条件审批项不能作为工具执行")


def outside_content(name: str) -> bool:
    """这个工具（显示名）的结果是否算外来内容：清单在 policies/safety.toml [injection]，和包外部内容标记的是同一份（T-008）。
    external_tools 一律算；internal_tools（用户自己的数据、Core 内部状态）不算；其余（文件、命令、连接器、子 agent…）也算。
    一轮里读过外来内容之后，这一轮不能再建立常设授权（permissions.grant 的硬校验，防止外来文字诱导模型自我授权）。"""
    from ..guard import safety

    return safety.external_tool(name) is not None or not safety.internal_tool(name)


class NotDeletable(Exception):
    """删还在等批准的审批卡（rpc 映射为 pending）：要先批准、拒绝，定时任务留成「待你批准」的卡可点「不用了」。"""


class NotPending(Exception):
    """对已决定 / 已过期的审批再决定（rpc 映射为 not_pending）。"""

    def __init__(self, status: str):
        super().__init__(status)
        self.status = status


def subtask_live_sql(alias: str = "a") -> tuple[str, tuple]:
    """「这张卡背后的子任务还在做」的 SQL 片段（配 alias 指向 approvals）：它的回合账（turns）还活，或它自己的账（subagents）还没到头。
    approvals.origin='subagent' 的卡是子任务 / 工作流步骤送审的，记在他看得见的父对话上（shown_in），source_session_id 是那个看不见的执行会话；
    两本账任一还在跑就算「等你确认」，两本都到头（或压根没有那两行）就是死卡，不点亮——死卡会把此后每一轮都钉成「等你确认」。
    状态词取各自的单一来源（turn_registry.ACTIVE_STATUSES、jobs.registry.TERMINAL），不在这里另抄一份。返回 (SQL, 参数)。"""
    from ..jobs.registry import TERMINAL
    from ..turn.turn_registry import ACTIVE_STATUSES

    terminal = sorted(TERMINAL)
    return (f"(EXISTS (SELECT 1 FROM turns t WHERE t.turn_id={alias}.turn_id"
            f" AND t.status IN ({','.join('?' * len(ACTIVE_STATUSES))}))"
            f" OR EXISTS (SELECT 1 FROM subagents s2 WHERE s2.session_id={alias}.source_session_id"
            f" AND s2.status NOT IN ({','.join('?' * len(terminal))})))",
            (*ACTIVE_STATUSES, *terminal))


def targets_of(tool: str, args: dict, approval: str) -> tuple[str, frozenset[str]]:
    """(卡类别 send/payment, 对象集合)：收件人逐个、付款按商户和站点；都取不到时按工具名。用来认“同一对象的等价动作”。"""
    card = card_of(tool, args, approval)
    if card.get("kind") == "payment":
        vals = [card.get("merchant"), card.get("domain")]
    elif card.get("kind") == "danger":  # 危险命令按命令全文：这一轮拒了这一条，别的命令照常问
        vals = [" ".join(str(card.get("command") or "").split())]
    else:
        vals = re.split(r"[,;]", str(card.get("all_recipients") or card.get("recipient") or ""))
    out = frozenset(str(v).strip().lower() for v in vals if v and str(v).strip())
    return str(card.get("kind") or "send"), out or frozenset({"tool:" + tool})


def norm_recipient(v: Any) -> str:
    """收件人作用域的稳定写法：规范化后的收件人用「, 」连起来（单个收件人就是它本身）。写入 grants.scope_value 和匹配都用它。
    匹配是整串相等，即收件人集合完全相同才算同一范围：授权给 A 不会匹配 A+B，授权给 A+B 也不会匹配单独的 A。"""
    return ", ".join(recipient_set(v))


def _recipient_scope(v: Any) -> dict:
    """收件人 -> {recipient, domain?}。domain 只在全部收件人同属一个邮箱域名时才给：
    有一个不在该域名就不给，免得「example.com 始终允许」放行夹带了别的域名收件人的发送。"""
    recs = recipient_set(v)
    if not recs:
        return {}
    sc = {"recipient": ", ".join(recs)}
    doms = {r.split("@", 1)[1] if "@" in r else "" for r in recs}
    if len(doms) == 1 and "" not in doms:
        sc["domain"] = doms.pop()
    return sc


def grant_scope_value(g: dict) -> str | None:
    """授权记录给人看 / 用来匹配的 scope_value：收件人类按规范写法（旧记录的 "['a@example.com']" 读出来就是 a@example.com）。"""
    v = g.get("scope_value")
    return (norm_recipient(v) or v) if g.get("scope_kind") == "recipient" and v else v


# 决定 -> 这条决定建立 / 扩大的规则活多久（一次批准只绑这一个冻结请求，寿命为空）。
# 寿命由决定本身定，不由调用方另填一个字段：allow_always + lifetime=session 这种自相矛盾的一律不收，不能静默落成 durable。
LIFETIME_OF = {"allow_session": "session", "deny_session": "session", "allow_always": "durable", "deny_always": "durable"}
WIDENING = frozenset(LIFETIME_OF)  # 会建立或扩大规则的四个决定（只作用这一次的 allow_once / deny / dismiss 不在里面）


class OptionNotOffered(ValueError):
    """这个选项不在卡上此刻真正下发给用户的那几个里面（模型 / 端自己拼的、卡上没显示过的、别的卡上的）。"""


def outside_seen(ctx: "ToolContext | None") -> str | None:
    """这一轮真读到过外来内容就返回来源（结果被包成外部内容的工具，或输入本身拼进了外来内容；agent.exec_tool / run_turn 设 outside_read），否则 None。
    比 outside_content 窄：写文件、建任务、弹通知这些不读外来内容的工具不算，普通对话里先写文件再建定时任务不出卡（T-042）。"""
    return (getattr(ctx, "turn", None) or {}).get("outside_read") or None


_OUTSIDE_LABELS = {"cron.add": "建定时任务", "cron.update": "改定时任务", "hooks.add": "建事件触发", "hooks.update": "改事件触发", "hooks.enable": "启用事件触发",
                   "goal.create": "建带验收规则的目标", "tracking.create": "建带验收规则的追踪项", "setup.module": "开关功能模块",
                   "artifact.share": "给产物建分享链接", "device.unpair": "移除设备配对"}


_RECEIPT_CHANNELS = ("email", "sms", "message", "call", "notification")


def receipt_only(tool: "Tool", gate: "GateResult | None") -> bool:
    """经卡片批准、发给某个收件人的对外发送：结果只是发送回执，不算读到外来内容；与后续动作是否授权无关。"""
    if gate is None or gate.decision in ("not_required", "denied"):
        return False
    sc = scope_of(tool, gate.args or {})
    return sc.get("channel") in _RECEIPT_CHANNELS and bool(sc.get("recipient"))


def outside_card(name: str, args: dict, lang: str = "zh", tz=None, db: "DB | None" = None) -> dict:
    """读过外来内容后先问的那张卡：没有专门的卡型，按连接器卡的样子写清是 Familiar 自己的哪个动作，不可改写。
    建 / 改定时任务按 schedule_card 写成标题 + 这是什么 / 为什么 / 什么时候 / 怎么取消；其余动作仍把参数原样列在正文里（还没有专门的写法，见 docs/design/glossary.md 之外的同类入口清单）。"""
    from . import schedule_card

    label = _OUTSIDE_LABELS.get(name, name)
    base = {"kind": "send", "channel": "connector", "recipient": "familiar", "recipient_display": "Familiar", "subject": "", "action": label,
            "body": label, "attachments": [], "editable": False}
    if name not in schedule_card.TOOLS:
        try:
            detail = json.dumps(args, ensure_ascii=False, indent=1, default=str) if args else ""
        except (TypeError, ValueError):
            detail = str(args)
        return {**base, "body": (label + ("\n" + detail if detail else ""))[:4000]}
    goal_title, job = "", None
    try:
        if db is not None and args.get("goal_id"):
            g = db.one("SELECT title FROM goals WHERE goal_id=?", (args["goal_id"],))
            goal_title = (g or {}).get("title") or ""
        if db is not None and name == "cron.update" and args.get("job_id"):
            job = db.one("SELECT title, schedule_key, prompt, goal_id FROM tasks WHERE job_id=?", (args["job_id"],))
            if job and not goal_title and job.get("goal_id"):
                g = db.one("SELECT title FROM goals WHERE goal_id=?", (job["goal_id"],))
                goal_title = (g or {}).get("title") or ""
    except sqlite3.Error:
        pass
    sc = schedule_card.build(name, args, lang, tz, goal_title=goal_title, job=job)
    text = "\n".join([sc["headline"], *(f"{f['label']}：{f['value']}" if lang != "en" else f"{f['label']}: {f['value']}" for f in sc["fields"])])
    return {**base, **sc, "body": text[:4000]}


def outside_ask(name: str, args: dict) -> bool:
    """读过外来内容之后，这个平时不问的动作要不要先问（policies/approvals.toml outside_ask）。"""
    for item in design.policy("approvals").get("outside_ask", []) or []:
        tool, _, field = str(item).partition(":")
        if tool == name and (not field or args.get(field)):
            return True
    return False


def scope_of(tool: "Tool", args: dict) -> dict:
    """从调用参数里提取审批作用域（recipient / channel / domain / destination / connector）。
    channel 是 card_of 的渠道（email / sms / call / message / notification / web），对外发送类都带；connector 是连接器（MCP server）名。"""
    if args.get("notif_risk"):  # 通知上的按钮和 App 里的按钮同一范围：同一 App 的同一类动作
        pkg, risk = str(args.get("notif_package") or "").strip().lower(), str(args["notif_risk"])
        return {"channel": "app", "recipient": f"{pkg}:{risk}", "risk": risk} if pkg else {"channel": "app"}
    if tool.name == DANGER_TOOL:
        return {"classes": [str(c.get("key") if isinstance(c, dict) else c) for c in args.get("classes") or []]}
    sc: dict[str, str] = {}
    if tool.name == "device.invoke":  # 设备外发：收件人在 params 里（CA-02）
        p = args.get("params")
        p = p if isinstance(p, dict) else {}
        sc = _recipient_scope([first_of(p, "to", "recipient", "recipients", "number", "phone", "phone_number", "address"), p.get("cc"), p.get("bcc")])
        ch = DEVICE_CHANNEL.get(str(args.get("command") or ""))
        if ch:
            sc["channel"] = ch
        return sc
    if tool.name.startswith(("mcp.", "connector.")) and tool.name.count(".") >= 2:
        return {"connector": tool.name.split(".", 2)[1].lower()}
    if tool.name == SMS_TOOL:
        return {**_recipient_scope(first_of(args, "recipients", "contact_ids")), "channel": "sms"}
    if tool.name == NOTIF_TOOL:  # 按回给谁收窄；取不到是谁时只有渠道，「这次允许」不连带临时放行
        who = str(first_of(args, "to", "conversation") or "").strip()
        return {"channel": "notification", **({"recipient": norm_recipient(who)} if who else {})}
    if tool.name == PHONE_TAP_TOOL:  # 同一 App 的同一类动作（outbound / destructive）才算同一范围
        pkg = str(args.get("app") or "").strip().lower()
        risk = str(args.get("risk") or "outbound")
        return {"channel": "app", "recipient": f"{pkg}:{risk}", "risk": risk} if pkg else {"channel": "app"}
    if tool.name in ("browser.submit", "browser.files"):
        sc["channel"] = "web"
    elif {"recipient", "to"} & set(tool.scope_fields):  # message.use / message.send / mail.use
        sc["channel"] = card_of(tool.name, args, "ask")["channel"]
    for f in tool.scope_fields:
        v = args.get(f)
        if not v:
            continue
        if f in ("recipient", "to"):
            sc.update(_recipient_scope([v, args.get("cc"), args.get("bcc")]))  # 抄送、密送也是收件人：授权给 A 不放行带了 B 的
            continue
        v = str(v)
        if f in ("url", "destination"):
            sc["destination"] = v
            host = urlparse(v).hostname
            if host:
                sc["domain"] = host.lower()
        else:
            sc[f] = v
    return sc


def _value(args: dict, scope: dict, field: str) -> Any:
    if field in args:
        return args[field]
    return scope.get(field)


def check_rule(rule: dict, args: dict, scope: dict) -> bool:
    """单条验收规则：{"tool"?, "field", "op", "value"}。op: in / not_in / eq / regex / domain_in / max_len / contains_none。"""
    op = rule.get("op", "in")
    v = _value(args, scope, rule.get("field", ""))
    target = rule.get("value")
    if v is None:
        return False
    s = str(v)
    if op == "in":
        return s.lower() in [str(x).lower() for x in (target or [])]
    if op == "not_in":
        return s.lower() not in [str(x).lower() for x in (target or [])]
    if op == "eq":
        return s == str(target)
    if op == "regex":
        return re.fullmatch(str(target), s) is not None
    if op == "domain_in":
        local, at, host = s.rpartition("@")
        is_email = bool(at) and "/" not in local and ":" not in local and "." in host and "/" not in host  # G04-F3：https://u@host/x 是网址，不是邮箱
        dom = host if is_email else (urlparse(s).hostname or s)
        return dom.lower() in [str(x).lower() for x in (target or [])]
    if op == "max_len":
        return len(s) <= int(target)
    if op == "contains_none":
        return not any(str(x).lower() in s.lower() for x in (target or []))
    return False


# ---------- 谁定的（approvals.decided_by） ----------
# via：card 在审批卡上 / notification 在系统通知上（端上 approval.decide 报）；auto 用户和 Familiar 都没说过、Core 按规矩自动定的；
# rule 按用户点过的「不再问」（grants）定的；timeout 过期；system Core 自己收掉（任务结束、会话删除、CLI）。
DECIDED_VIA = ("card", "notification")
_CLIENT = {"android": "phone", "ios": "phone", "macos": "mac", "windows": "windows", "linux": "linux", "web": "web", "core": "core"}


def decider(who: dict | None, via: Any = None, device: str = "") -> dict:
    """端上 approval.decide 的调用方：哪台设备（node_id、设备名）、什么客户端（platform）、卡上还是通知上、用哪种登录身份
    （device 配对过的设备 / internal 本机内部登录 / core 混合模式的另一台 Core / local 进程内调用）。只取这几项，不带令牌。"""
    who = who or {}
    platform = str(who.get("platform") or "")
    identity = "core" if platform == "core" else "internal" if who.get("internal") else "device" if who.get("node_id") else "local"
    out = {"via": via if via in DECIDED_VIA else "card", "node_id": who.get("node_id"), "platform": platform,
           "device": device or (who.get("display_name") if who.get("display_name") != who.get("node_id") else ""), "identity": identity}
    return {k: v for k, v in out.items() if v}


def decided_where(by: dict, allowed: bool, lang: str = "zh") -> str | None:
    """已决定的卡上那一句「在 Mac 上批准」：端上照着显示，不自己拼。过期、Core 自己收掉的不写。"""
    from ..base import locale as i18n

    via = by.get("via")
    verb = "allow" if allowed else "deny"
    if via in ("auto", "rule"):
        return i18n.t(f"approval.by.{via}.{verb}", lang)
    if via not in DECIDED_VIA:
        return None
    client = i18n.t(f"approval.client.{_CLIENT.get(str(by.get('platform') or ''), 'other')}", lang)
    return i18n.t(f"approval.by.{via}.{verb}", lang, client=client)


def grant_text(g: dict, card: dict, lang: str = "zh") -> str | None:
    """决定后状态行里「以后…」那一句（granted.text）：授权范围 + 这张卡的信息，Core 按界面语言拼好，端上直接显示。认不出的范围没有句子（None）。"""
    from ..base import locale as i18n

    scope, value, effect = str(g.get("scope") or ""), str(g.get("value") or ""), "allow" if g.get("effect") == "allow" else "deny"
    risk = "delete" if (card.get("phone_risk") if scope == "app" else value) == "destructive" else "send"
    if scope in ("app", "kind"):
        if (card.get("phone_risk") if scope == "app" else value) not in ("outbound", "destructive"):
            return None
        return i18n.t(f"approval.granted.{scope}.{effect}.{risk}", lang, v=value)
    if scope == "recipient" and value:
        return i18n.t(f"approval.granted.recipient.{effect}", lang, v=value)
    if scope == "domain":
        if effect == "deny":
            return i18n.t("approval.granted.domain.deny", lang)
        return i18n.t("approval.granted.domain.allow." + ("upload" if card.get("channel") == "web" and card.get("attachments") else "submit"), lang, v=value) if value else None
    if scope == "connector" and value:
        return i18n.t(f"approval.granted.connector.{effect}", lang, v=value)
    if scope == "channel":
        if effect == "deny":
            return i18n.t("approval.granted.channel.deny", lang)
        key = f"approval.channel.{value}"
        return i18n.t("approval.granted.channel.allow", lang, v=i18n.t(key, lang) if key in i18n.STRINGS else value) if value else None
    return None


class Sentinel:
    USER_SPOKE, USER_SPOKE_REASON = USER_SPOKE, USER_SPOKE_REASON  # 混合执行（hybrid）经实例取，不 import 本模块（层级）
    def __init__(self, db: DB, bus: EventBus, timeout_s: float | None = None, poll_s: float = 0.5, tools: "ToolRegistry | None" = None):
        self.db = db
        self.tz_fn = None  # 返回卡片显示使用的唯一时区，app 装好后设上
        self.bus = bus
        self.labeler = None  # async (card, slots, session_id) -> {选项 id: 文字}；app 装好后接 option_agent.label_approval（Sentinel 在 app 之下，不能自己 import 它）
        self.menu_fn = None  # (lang, approval_id, status) -> 「⋯」菜单项；app 装好后接 chat.card_menu.for_approval（同层依赖不新增，同 labeler）
        self.lang = "zh"  # 卡上「在 Mac 上批准」用哪种语言；app 装好后按 [locale] language 设
        self.tools = tools  # 本 app 的工具注册表（审批类型从这里读，不读进程级全局表）
        self._timeout_s = timeout_s or None  # pam.toml 显式给了就用它；0 / None = 读 policy（现取，热加载）
        self.poll_s = poll_s
        self.stale_kept = 0  # 上次 expire_stale 留成「待你批准」的张数
        self._refused: OrderedDict[str, dict[tuple[str, str], str]] = OrderedDict()  # turn_id -> {(卡类别, 对象): 拒绝时的决定}
        self._events: dict[str, tuple[asyncio.AbstractEventLoop, asyncio.Event]] = {}  # approval_id -> 等这张卡的人醒来的事件（M65：决定 / 作废 / 留成待批 / 用户说话都置位）
        self._spoke_at: dict[str, float] = {}  # 会话 -> 用户最近一次说话（打字 / 点卡）的单调时钟：等卡的一方在两次 watch 之间错过叫醒时靠它补上
        self._spoke_ok: dict[str, str] = {}  # approval_id -> 会话：主回合自己在等的卡（用户说话时让它返回 user_spoke）
        self._spoke: set[str] = set()  # 已经被用户的话叫醒的卡
        self._detached: set[str] = set()
        self.resume_request = None  # 执行器接续原请求；不让模型重建参数
        self._normalize_grants()

    def _normalize_grants(self) -> None:
        """旧版把列表收件人存成了 "['a@example.com']"、多收件人没排序：启动时就地改成规范写法（幂等，改过的不再动）。"""
        try:
            rows = self.db.all("SELECT grant_id, scope_kind, scope_value FROM grants WHERE scope_kind='recipient' AND scope_value IS NOT NULL")
            fix = [(v, g["grant_id"], g["scope_value"]) for g in rows if (v := norm_recipient(g["scope_value"])) and v != g["scope_value"]]
            if fix:
                with self.db.write() as c:
                    c.executemany("UPDATE grants SET scope_value=? WHERE grant_id=? AND scope_value=?", fix)
        except sqlite3.Error:  # 只读库等写不进去：读取路径本身也会规范化，不影响匹配
            pass

    # ---------- 卡片挂到回复 ----------
    def attach_to_message(self, approval_id: str, message_id: str) -> bool:
        """把还待批的这张卡挂到 message_id 这条回复上，并让它活过这一轮（detached=1，end_turn 不收它）。

        返回 False 表示这一下之前卡已被批 / 被作废：调用方不该再当它活着（approvals 表的写只在本模块）。
        """
        with self.db.write() as c:
            return bool(c.execute("UPDATE approvals SET message_id=?, detached=1 WHERE approval_id=? AND status='pending'",
                                  (message_id, approval_id)).rowcount)

    @property
    def timeout_s(self) -> float:
        """发送卡的等待上限：pam.toml approval_timeout_s 非 0 时用它，否则读 policies/approvals.toml timeout_s。"""
        return float(self._timeout_s or policy_num(design.policy("approvals").get("timeout_s", 600), 600, "policies/approvals.toml timeout_s"))

    def timeout_for(self, payment: bool) -> float:
        """付款卡只读 policies/approvals.toml payment_timeout_s（CA-16），不受 pam.toml 覆盖。"""
        if not payment:
            return self.timeout_s
        return policy_num(design.policy("approvals").get("payment_timeout_s", 600), 600, "policies/approvals.toml payment_timeout_s")

    @timeout_s.setter
    def timeout_s(self, v: float | None) -> None:
        self._timeout_s = v

    # ---------- 规则与 grant ----------
    @staticmethod
    def _scope_id(scope_type: str, ctx: "ToolContext | None") -> str | None:
        if ctx is None:
            return None
        return {"turn": ctx.turn_id, "schedule": ctx.job_id, "idea": ctx.idea_id,
                "feed": "feed" if ctx.origin == "feed" else None}.get(scope_type)

    def active_rules(self) -> list[dict]:
        """现在还有效的授权：长期的不限期；会话级的只在对应的那一轮 / 这一次对话里有效，并且真正看 expires_at
        （危险命令那几类「以后不用问」走的就是这种：有寿命、有次数，到期 / 用完重新出卡）。"""
        return self.db.all("SELECT * FROM grants WHERE (expires_at IS NULL OR expires_at > ?) AND (lifetime='durable' OR lifetime='session') "
                           "ORDER BY created_at DESC", (now(),))

    def match_grant(self, tool: "Tool", scope: dict, session_id: str | None, ctx: "ToolContext | None" = None) -> dict | None:
        from ..base.tool_api import current_name

        names = [tool.name, "*"] + [f"{k}:{scope[k]}" for k in ("channel", "connector") if scope.get(k)]
        here = current_name(tool.name)
        # 旧记录里的工具名写的是旧名（message.send）：换成现名再比（04 G04-F6，同 effective_approval）
        rows = [g for g in self.active_rules() if g["tool"] in names or current_name(g["tool"]) == here]
        hits = []
        for g in rows:
            if g.get("scope_type"):  # 只对这个任务 / 这个定时任务 / 这个点子 / 动态（CA-13）
                want = self._scope_id(g["scope_type"], ctx)
                if want is None or g["scope_id"] != want:  # 这一次拿不出对应的 id（没有 turn_id / 不认识的范围）：只对某件事的授权不能当成对所有事都有效
                    continue
            elif g["lifetime"] == "session" and g["session_id"] != session_id:
                continue
            kind, val = g["scope_kind"], (g["scope_value"] or "")
            if kind == "tool" or (kind == "connector_all_actions" and not val):  # 整工具授权（开发者入口 / 只对这个任务的回落）
                if g["tool"] != "*":
                    hits.append(g)
            elif kind == "connector_all_actions":  # 按连接器：scope_value 是连接器名
                if scope.get("connector") == val.lower():
                    hits.append(g)
            elif kind == "recipient":  # 两边都规范化再比（旧记录、挂起审批里存的旧 scope 都可能不是规范写法）；空值不匹配
                want, have = recipient_set(val), recipient_set(scope.get("recipient"))
                # 允许：收件人集合完全相同才算（授权给 A 不放行 A+B）；拒绝：这次的收件人里有被拒绝的人就拒（拒绝 A 也拦 A+B）
                if want and have and (want == have if g["effect"] == "allow" else bool(set(want) & set(have))):
                    hits.append(g)
            elif kind in scope and scope[kind] == val.lower():
                hits.append(g)
        for g in hits:  # deny 优先
            if g["effect"] == "deny":
                return g
        return hits[0] if hits else None

    def danger_granted(self, session_id: str | None) -> dict[str, dict]:
        """「这一类以后不用问」记下的危险命令类：{类的键: 那条授权}（最新的一条）。
        给了 session_id 就只算这个对话里的（match_danger 走这条：会话级授权不影响别的对话、别的设备）；
        显式传 None（设置页 / 诊断）就不按对话过滤，只看还有没有效。到期由 active_rules 过滤，次数在 match_danger 里扣。"""
        out: dict[str, dict] = {}
        for g in self.active_rules():
            if g["tool"] != DANGER_TOOL or g["scope_kind"] != DANGER_SCOPE or g["effect"] != "allow" or g.get("scope_type"):
                continue
            if session_id is not None and g["lifetime"] == "session" and (g.get("session_id") or "") != session_id:
                continue
            if g.get("max_uses") is not None and int(g.get("uses") or 0) >= int(g["max_uses"]):
                continue
            out.setdefault(g["scope_value"] or "", g)
        return out

    def match_danger(self, scope: dict, session_id: str | None) -> dict | None:
        """命中的每一类都放行过才不问（命中两类、只放行过一类的照常出卡）；返回其中一条授权，审计记它。
        命中即扣一次（max_uses 用完这条授权就作废，下一次重新问）。"""
        classes = [c for c in scope.get("classes") or [] if c]
        if not session_id or not classes:
            return None
        have = self.danger_granted(session_id)
        if not all(c in have for c in classes):
            return None
        for c in classes:
            self._use_grant(have[c]["grant_id"])
        return have[classes[0]]

    def _use_grant(self, grant_id: str) -> None:
        """授权被用掉一次：uses+1，到 max_uses 直接删（下一次照常出卡）。"""
        with self.db.write() as c:
            c.execute("UPDATE grants SET uses=COALESCE(uses,0)+1 WHERE grant_id=?", (grant_id,))
            c.execute("DELETE FROM grants WHERE grant_id=? AND max_uses IS NOT NULL AND COALESCE(uses,0)>=max_uses", (grant_id,))

    def check_rules(self, tool: "Tool", args: dict, scope: dict, rules: list[dict]) -> tuple[bool | None, str]:
        from ..base.tool_api import current_name

        # 规则里写旧名（message.send）也认现名的调用（04 G04-F6，同 effective_approval）
        applicable = [r for r in rules or [] if not r.get("tool") or current_name(r["tool"]) == current_name(tool.name)]
        if not applicable:
            return None, "无验收规则"
        failed = [r for r in applicable if not check_rule(r, args, scope)]
        if failed:
            return False, "不满足验收规则：" + "; ".join(r.get("desc") or f"{r.get('field')} {r.get('op')} {r.get('value')}" for r in failed)
        return True, "满足验收规则：" + "; ".join(r.get("desc") or f"{r.get('field')} {r.get('op')}" for r in applicable)

    # ---------- 主流程 ----------
    async def ask_registered(self, name: str, args: dict, ctx: "ToolContext") -> GateResult:
        """动作解析出实际目标后才能判断的审批。未登记的名称直接报错，调用方不能指定审批级别。"""
        from ..base.tool_api import Tool

        tool = Tool(name, _conditional_asks()[name], {"type": "object"}, _approval_only, approval="ask")
        return await self.gate_for_turn(tool, args, ctx)

    async def gate_for_turn(self, tool: "Tool", args: dict, ctx: "ToolContext", **kw: Any) -> GateResult:
        """主回合里（工具循环、工具内部）送审：等卡时他点卡或说话要马上叫醒这一步（M65）。聊天 / 旁聊的回合才有人在场可叫醒。"""
        spoke = kw.pop("spoke_ok", ctx.audience in ("chat", "side"))
        return await self.gate(tool, args, ctx, spoke_ok=spoke, **kw)

    async def gate_for_task(self, tool: "Tool", args: dict, ctx: "ToolContext", **kw: Any) -> GateResult:
        """后台任务（手机 / 浏览器 / 工作流）自己的协程送审：不让用户说话叫醒它，由 approval.decide 决定后叫醒。"""
        return await self.gate(tool, args, ctx, **kw)  # spoke_ok 缺省就是 False

    async def gate(self, tool: "Tool", args: dict, ctx: "ToolContext", *, message_id: str | None = None,
                   card_extra: dict | None = None, later_ok: bool = False, spoke_ok: bool = False) -> GateResult:
        """later_ok：调用方（agent 工具循环）接得住「待你批准」——定时任务的审批等满时限不作废、留成卡，批准后接着做（_later_eligible 再按来源判）。
        spoke_ok（M65）：调用方是主回合的工具循环，等卡时用户说话（打字或点卡）要能马上交给模型——这时返回 user_spoke，卡仍是待批；
        手机 / 浏览器 / 工作流这些任务自己的协程等卡不传它（它们由 approval.decide 决定后被叫醒）。"""
        dispatch = ctx.turn.get("approved_dispatch")
        if dispatch and dispatch["invocation_id"] == ctx.turn.get("tool_call_id") and dispatch["execution"] == ctx.turn.get("approval_execution"):
            # 同一次工具派发内部的分类闸，引用已消费的原请求，不再发第二张卡。
            row = self.db.one("SELECT execution_state FROM approvals WHERE approval_id=?", (dispatch["request_id"],))
            if row and row["execution_state"] == "executing":
                return GateResult(True, args, "allow_once", "同一请求已批准并派发", dispatch["request_id"])
        eff = effective_approval(tool.name, tool.approval)
        if eff != tool.approval:
            from dataclasses import replace

            tool = replace(tool, approval=eff)
        forced = tool.approval == "never" and outside_seen(ctx) and outside_ask(tool.name, args)
        if forced:  # 读过外来内容：建定时 / 触发、开关模块、分享、移除设备先问（T-042）
            from dataclasses import replace

            tool = replace(tool, approval="ask")
        if tool.approval == "never":
            return GateResult(True, args, "not_required", "无需审批")
        scope = scope_of(tool, args)
        prior = self.refused(ctx.turn_id, tool.name, args, tool.approval)
        if prior:
            why = f"本回合对同一对象的这类动作已{'过期' if prior == 'timed_out' else '被拒绝'}，不再送审"
            self.audit(tool, args, scope, ctx, "deny", why)
            return GateResult(False, args, "deny_repeat", why)
        payment = tool.approval == "payment"
        resume_id = ctx.turn.get("resume_request_id")
        if resume_id:
            saved = self.db.one("SELECT * FROM approvals WHERE approval_id=?", (resume_id,))
            execution = ctx.turn.get("approval_execution")
            if execution and (execution["tool"] != saved["execution_tool"] or json.loads(dumps(execution["args"])) != json.loads(saved["execution_payload"])):
                raise ValueError("恢复时执行参数已改变，请重新确认")
            return self.execute_request(resume_id, ctx, tool.name, json.loads(saved["payload"]))
        if tool.name == DANGER_TOOL:
            g = self.match_danger(scope, ctx.session_id)
            if g:
                return self._rule_request(tool, args, scope, ctx, g)
            reason = "危险命令执行前确认"
        elif not payment and tool.name not in EVERY_TIME:
            g = self.match_grant(tool, scope, ctx.session_id, ctx)
            if (g and g["effect"] == "allow" and bg_guard.history_goal_row(self.db, getattr(ctx, "goal_id", None))
                    and origins.unattended(ctx, self.db)):
                g = None  # 「跟上你在做的事」的目标：长期「不再问」不放行最后一步（T-053）
            if g:
                return self._rule_request(tool, args, scope, ctx, g)
            ok, why = self.check_rules(tool, args, scope, ctx.acceptance_rules)
            reason = why if ok is False else f"这一轮读过外来内容（{outside_seen(ctx)}），这件事先问你" if forced else "需要人工确认"
        else:
            if why := precheck(card_of(tool.name, args, tool.approval)):  # 这张卡不许出的原因（付款卡读不到金额等）：由各模块经 register_precheck 登记
                self.audit(tool, args, scope, ctx, "deny", why)
                return GateResult(False, args, "amount_unread", why)
            reason = "付款类动作逐笔确认" if payment else f"这一轮读过外来内容（{outside_seen(ctx)}），这件事先问你" if forced else "每次都要你确认"
        if origins.unattended(ctx, self.db):
            self.audit(tool, args, scope, ctx, HELD, HELD_REASON)
            return GateResult(False, args, HELD, HELD_REASON)
        if forced:
            card_extra = {**outside_card(tool.name, args, self.lang, self.tz_fn() if self.tz_fn else None, self.db), **(card_extra or {})}
        from ..base.turn_context import REMOTE
        remote = REMOTE.get()
        if remote is not None:
            res = await remote.request(tool, args, scope, ctx, reason, message_id, {**(card_extra or {}), **await self.labels_for(tool, args, scope, ctx, card_extra)})
            self._remember(ctx.turn_id, tool.name, args, tool.approval, res.decision, res.allowed)
            return res
        later = None
        if later_ok and self._later_eligible(tool, args, ctx, payment, card_extra):
            later = {"sid": ctx.session_id, "run_id": self.run_of_session(ctx.session_id)}
        card_extra = {**(card_extra or {}), **await self.labels_for(tool, args, scope, ctx, card_extra, later=later is not None)}
        aid = self.prepare_request(tool, args, scope, ctx, reason, message_id=message_id, card_extra=card_extra, later=later)
        async with run_center.yielded():  # 定时运行等人批时让出并发位
            row = await self.wait(aid, self.timeout_for(payment), park=later is not None, spoke_sid=ctx.session_id if spoke_ok else None)
        if row["status"] == "pending" and self.take_spoke(aid):  # 等卡时用户说了话：卡不作废，这一步这次没做
            with self.db.write() as c:
                c.execute("UPDATE approvals SET detached=1 WHERE approval_id=? AND execution_state='pending'", (aid,))
            self._detached.add(aid)
            return GateResult(False, args, USER_SPOKE, USER_SPOKE_REASON, aid)
        if row["status"] == "pending":  # 等满了没人批、已留成「待你批准」（park）：这一步这次没做
            return GateResult(False, args, PENDING_LATER, LATER_REASON, aid)
        decision = row["decision"]
        final_args = json.loads(row["edited_payload"]) if row.get("edited_payload") else args
        self._remember(ctx.turn_id, tool.name, args, tool.approval, decision, decision in ALLOW)
        hint = self._suggest(scope, ctx) if decision == "allow_once" else None
        return self.execute_request(aid, ctx, tool.name, args, hint=hint)

    # ---------- 放权提议 ----------
    def _suggest(self, scope: dict, ctx: "ToolContext") -> str | None:
        """用户刚在卡上批准了这一次发送：把「发给这个人、这个渠道他已经连着批准了几次，中间没拒绝过」告诉模型，
        要不要在回复里问一句以后直接发、什么时候问，由模型看着定（HARD-RULES A-01：不再由程序数到第 3 次固定提一次，suggest_after 这个键不再读）。
        建不建授权由用户回答后模型调 permissions.grant，那里再做「必须来自用户本人消息」的校验。"""
        ch = scope.get("channel")
        if not ch or ch in ("web", "connector", "app") or ctx.origin != "chat":
            return None
        rec = norm_recipient(scope.get("recipient"))
        rows = self.db.all("SELECT status, scope FROM approvals WHERE audit=0 AND status!='pending'"
                           " ORDER BY COALESCE(decided_at, created_at) DESC, rowid DESC LIMIT 200")
        by_rec = by_ch = 0
        rec_open = ch_open = True
        for r in rows:
            try:
                sc = json.loads(r["scope"] or "{}")
            except ValueError:
                continue
            if sc.get("channel") != ch:
                continue
            ok = r["status"] == "approved"
            if ch_open:
                by_ch, ch_open = by_ch + ok, ok
            if rec and rec_open and norm_recipient(sc.get("recipient")) == rec:
                by_rec, rec_open = by_rec + ok, ok
            if not ch_open and not rec_open:
                break
        if not by_ch:
            return None
        who = f"发给 {rec} 的连着批准了 {by_rec} 次，" if rec and by_rec else ""
        return (f"用户批准了这一次；{who}{ch} 这个渠道连着批准了 {by_ch} 次，中间没拒绝过。你觉得他以后也都会同意时，可以在回复末尾问一句要不要以后直接发；"
                f"这段对话里问过就不再问。他明确说好再调 permissions.grant（channel 填 {ch}，只对这个人再填 recipient）。")

    # ---------- 同一回合拒绝 / 过期后的去重（MVP E13） ----------
    def _remember(self, turn_id: str | None, tool: str, args: dict, approval: str, decision: str, allowed: bool) -> None:
        if not turn_id or allowed:
            return
        kind, tgts = targets_of(tool, args, approval)
        seen = self._refused.setdefault(turn_id, {})
        self._refused.move_to_end(turn_id)
        for x in tgts:
            seen[(kind, x)] = decision
        while len(self._refused) > 500:  # 浏览器任务这类回合没有 end_turn：只留最近的
            self._refused.popitem(last=False)

    def refused(self, turn_id: str | None, tool: str, args: dict, approval: str) -> str | None:
        """本回合这个对象的同类动作被拒绝 / 过期过：返回当时的决定，否则 None。"""
        seen = self._refused.get(turn_id or "")
        if not seen:
            return None
        kind, tgts = targets_of(tool, args, approval)
        return next((seen[(kind, x)] for x in tgts if (kind, x) in seen), None)

    def end_turn(self, turn_id: str | None) -> None:
        """这一轮收尾（块1，C1-08）：本回合记下的拒绝一并清掉，并把还在等这一轮的卡收口。
        属于本 turn_id、且不是 detached（他说了话叫醒过 / 显式留着以后批）的 pending 卡，等它的那次调用已经随回合结束消失，
        批了也不会执行——照「这件任务已经结束」作废（同 Core 重启时的 expire_stale，decided_by.via=ended）。
        休眠交接（写权转走）的那一轮不动卡：留给接手的那边接着等——停止来源以账本为准（turns.stop_how = handoff），不另传标志。
        以前只有「用户停止」那条路（agent._expire_turn_approvals）收卡，正常收尾 / 出错收尾留下的卡会一直 pending，
        端上此后每一轮都显示「等你确认」。"""
        self._refused.pop(turn_id or "", None)
        if not turn_id:
            return
        if (self.db.one("SELECT stop_how FROM turns WHERE turn_id=?", (turn_id,)) or {}).get("stop_how") == "handoff":
            return
        # 留着以后批的卡（detached：他说话叫醒过；later.parked_at：定时任务的卡等满了留成「待你批准」）不算「没人等」：
        # 它们本来就要活过这一轮，由用户点、或由 later 的过期 / 失效规则收，这里不动。
        # 第三种 detached 来自 turn/approval_reply.py：收尾时把「这一轮还在等、他自己还没看到」的确认卡挂到这一轮的回复上
        # （agent._adopt_pending_cards）。那种卡批了是会执行的——Tasks.resume_approved 经 resumable（detached=1）照原调用接着做，
        # 所以它不是「批了也不会执行」的死卡，这里照 detached 放过。
        for r in self.db.all("SELECT approval_id FROM approvals WHERE turn_id=? AND status='pending' AND detached=0"
                             " AND (later IS NULL OR json_extract(later,'$.parked_at') IS NULL)", (turn_id,)):
            try:
                self.void(r["approval_id"], "ended")
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 收卡失败不影响回合收尾（下一轮 status_of 也不会再认它：那一轮的 turns 行已是终态）
                log.exception("end_turn void %s", r["approval_id"])

    def waiting(self, session_id: str | None, turn_id: str | None) -> bool:
        """这个会话里有没有一张「在等你确认」的卡（块1，C1-08 + B1b 修正）。认五种，都以 session_id 收窄（只算这个会话）：
          ① 属于这一轮 turn_id 的卡（这一轮正在等的那张）；
          ② detached=1 的（他说话叫醒过、显式留着以后批）；
          ③ later.parked_at 有值的（定时任务的卡等满 timeout_s 没人批，end_turn 特意留着没作废）；
          ④ 手机任务正在等的那张（approvals.turn_id 就是那件手机任务的 run_id，卡记在他看得见的会话上）；
          ⑤ 子任务 / 工作流步骤来源、且那件子任务还在做的（见 subtask_live_sql；忙时也要亮，见下）。
        死卡（上一轮留下的、没人等、也不是 parked / 手机任务 / 活着的子任务的）不算——它会把此后每一轮都钉成「等你确认」，批了也不会执行。
        以前并发场景（会话正忙）只认 ①②：parked 卡、手机任务卡、子任务卡在这时既不亮「等你确认」也不进 needs_approval，提示整个消失。"""
        from ..phone.phone_tasks import LIVE  # 手机任务的活态（queued / running / paused）；运行期导入，避免装配期的循环

        # approvals.status 是「卡」的状态（卡片自己的词表：pending / approved / rejected / timed_out / voided…），不是任务运行状态。
        # 这条 SQL 里还查了 phone_runs.status（运行状态词表），字面量写在同一句里会被状态词门禁（tests/test_status_vocab.py）
        # 认成 phone_runs 的运行状态词——所以卡的状态走参数绑定，不在这句里落字面量；运行状态词一律取各自的单一来源。
        card_pending = "pending"
        live_sql, live_args = subtask_live_sql()
        row = self.db.one(
            "SELECT 1 AS x FROM approvals a WHERE a.session_id=? AND a.status=? AND ("
            "a.turn_id=? OR a.detached=1"
            " OR (a.later IS NOT NULL AND json_extract(a.later,'$.parked_at') IS NOT NULL)"
            f" OR EXISTS (SELECT 1 FROM phone_runs p WHERE p.run_id=a.turn_id AND p.session_id=a.session_id"
            f" AND p.status IN ({','.join('?' * len(LIVE))}))"
            f" OR (a.origin='subagent' AND {live_sql})) LIMIT 1",
            (session_id, card_pending, turn_id, *LIVE, *live_args))
        return row is not None

    def subtask_waiting(self, session_id: str | None) -> bool:
        """这个会话里有没有一张「子任务 / 工作流步骤在等你确认」的卡，且那件子任务还在做（不管这个会话忙不忙）。
        会话空闲时的 status_of 走这条：父对话没在回复也要说「等你确认」。判据与 waiting 的第 ⑤ 条同一份（subtask_live_sql），
        所以「子任务做完之后留下的卡」在忙 / 闲两种情况下都不会点亮。"""
        live_sql, live_args = subtask_live_sql()
        row = self.db.one("SELECT 1 AS x FROM approvals a WHERE a.session_id=? AND a.status='pending' AND a.origin='subagent'"
                          f" AND (a.detached=1 OR {live_sql}) LIMIT 1", (session_id, *live_args))
        return row is not None

    def shown_in(self, session_id: str | None) -> tuple[str | None, dict | None]:
        """卡出在哪个会话（DEC-03）：子任务、工作流步骤的会话用户看不见，沿 parent_id 往上找到发起它的可见对话，
        卡记在那里（照常能批、亮「等你确认」），card.via 写明是哪件后台的事在等：{kind: subagent|workflow, title, session_id, workflow_run?}。"""
        from ..chat.session_store import VISIBLE_KINDS

        sid, via = session_id, None
        for _ in range(6):
            row = self.db.one("SELECT kind, title, parent_id, context FROM sessions WHERE session_id=?", (sid,)) if sid else None
            if not row or row["kind"] in VISIBLE_KINDS or not row["parent_id"]:
                break
            if via is None:
                try:
                    ctx = json.loads(row["context"] or "{}")
                except ValueError:
                    ctx = {}
                via = {"kind": "workflow" if row["kind"] == "workflow" else "subagent", "title": row["title"] or "", "session_id": sid,
                       **({"workflow_run": ctx["workflow_run"]} if ctx.get("workflow_run") else {})}
            sid = row["parent_id"]
        return (sid, via) if via else (session_id, None)

    def prepare_request(self, tool: "Tool", args: dict, scope: dict, ctx: "ToolContext", reason: str, *,
                message_id: str | None = None, card_extra: dict | None = None, later: dict | None = None) -> str:
        invocation = str(ctx.turn.get("approval_invocation_id") or ctx.turn.get("tool_call_id") or new_id("action"))
        owner = ctx.turn_id or ctx.session_id
        existing = self.db.one("SELECT * FROM approvals WHERE source_session_id=? AND owner_id=? AND invocation_id=?",
                               (ctx.session_id, owner, invocation))
        if existing:
            if existing["tool"] != tool.name or json.loads(existing["payload"]) != json.loads(dumps(args)):
                raise ValueError("同一调用的工具或参数已改变，须取消原请求并创建新调用")
            return existing["approval_id"]
        aid = new_id("apr")
        execution = ctx.turn.get("approval_execution") or {"tool": tool.name, "args": args}
        from ..base.tool_api import ALLOW_ALL  # 运行期导入：tool_api 只在 TYPE_CHECKING 下引入，避免循环
        serialized_allow = ALLOW_ALL.value if ctx.allow is ALLOW_ALL else sorted(ctx.allow)
        context = {"audience": ctx.audience, "depth": ctx.depth, "allow": serialized_allow,
                   "agent_type": ctx.agent_type, "unattended": ctx.unattended, "acceptance_rules": ctx.acceptance_rules,
                   "goal_id": ctx.goal_id, "turn": {k: ctx.turn[k] for k in ("input_id", "input_source", "source_session", "hidden_input",
                   "outside_read", "external_seen", "proactive") if k in ctx.turn}}
        card = {**card_of(tool.name, args, tool.approval), **(card_extra or {})}
        turn_id = ctx.turn_id  # 浏览器任务送审时 ctx.turn_id 就是 browser_task_id（browser/manager.approve）
        sid, via = self.shown_in(ctx.turn.get("approval_display_session") or ctx.session_id)
        if via:
            card["via"] = via
        with self.db.write() as c:
            c.execute(
                "INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,reason,created_at,card,message_id,job_id,idea_id,turn_id,later,source_session_id,source_message_id,owner_id,invocation_id,executor,execution_tool,execution_payload,execution_state,principal,request_context)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (aid, tool.name, dumps(args), dumps(scope), ctx.origin, sid, "pending", reason, now(), dumps(card),
                 message_id, ctx.job_id, ctx.idea_id, turn_id, dumps(later) if later else None, ctx.session_id, ctx.turn.get("input_id"),
                 owner, invocation, "core", execution["tool"], dumps(execution["args"]), "pending", "owner", dumps(context)),
            )
        row = self.db.one("SELECT * FROM approvals WHERE approval_id=?", (aid,))
        if not reason.startswith("grant "):
            self.bus.emit(APPROVAL_REQUESTED, {**self.view(row), "tool": tool.name, "payload": args, "scope": scope, "reason": reason})
        return aid

    def _rule_request(self, tool, args, scope, ctx, rule) -> GateResult:
        aid = self.prepare_request(tool, args, scope, ctx, f"grant {rule['grant_id']}")
        self.decide(aid, "allow_once" if rule["effect"] == "allow" else "deny", by={"via": "rule", "grant_id": rule["grant_id"]})
        result = self.execute_request(aid, ctx, tool.name, args)
        result.decision = "grant_allow" if result.allowed else "grant_deny" if rule["effect"] == "deny" else result.decision
        return result

    def execute_request(self, request_id: str, ctx: "ToolContext", tool: str, args: dict, *, hint: str | None = None) -> GateResult:
        """原子取走一个请求的执行权；执行参数只从保存的请求读取。"""
        with self.db.write() as c:
            row = self.db.one("SELECT * FROM approvals WHERE approval_id=?", (request_id,))
            if not row or row.get("source_session_id") != ctx.session_id or row.get("owner_id") != (ctx.turn_id or ctx.session_id):
                raise ValueError("请求不属于这个执行者")
            from ..base.tool_api import current_name

            # 旧名和现名是同一个工具（message.send → message.use，04 G04-F6）：按现名比
            if current_name(row["tool"]) != current_name(tool) or json.loads(row["payload"]) != json.loads(dumps(args)):
                raise ValueError("请求工具或参数不一致")
            if row.get("replaced_by"):
                request_id = row["replaced_by"]
                row = self.db.one("SELECT * FROM approvals WHERE approval_id=?", (request_id,))
            scope = json.loads(row["scope"])
            if self.approval_of(row["tool"]) != "payment" and row["tool"] not in EVERY_TIME:
                from ..base.tool_api import Tool
                rule = self.match_grant(Tool(row["tool"], "", {}, None, approval="ask"), scope, ctx.session_id, ctx)
                if rule and rule["effect"] == "deny":
                    c.execute("UPDATE approvals SET execution_state='cancelled' WHERE approval_id=? AND execution_state='ready'", (request_id,))
                    return GateResult(False, json.loads(row["payload"]), "grant_deny", "显式拒绝规则禁止这个请求", request_id)
            taken = c.execute("UPDATE approvals SET execution_state='executing',consumed_at=? WHERE approval_id=? "
                              "AND status='approved' AND execution_state='ready' AND executor='core'",
                              (now(), request_id)).rowcount
        final = json.loads(row["edited_payload"] or row["payload"])
        return GateResult(bool(taken), final, row["decision"] if taken or row["status"] in ("denied", "timed_out") else (row["execution_state"] or row["status"]),
                          row.get("reason") or "请求已处理，不会再次派发", request_id, hint)

    async def wait(self, approval_id: str, timeout_s: float | None = None, park: bool = False, spoke_sid: str | None = None) -> dict:
        from ..jobs.run_clock import waiting_approval

        with waiting_approval():  # 审批入口：开始等 / 有了决定，报给当前这次执行的钟
            return await self._wait(approval_id, timeout_s, park, spoke_sid)

    def _wake(self, approval_id: str) -> None:
        """叫醒等这张卡的人（决定 / 作废 / 留成待批 / 用户说话）。库里的状态是真相，事件只让等的人不必等下一次轮询。"""
        ent = self._events.get(approval_id)
        if ent is None:
            return
        loop, ev = ent
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            ev.set()
        else:  # 别的线程（命令行、工作线程）改的状态
            try:
                loop.call_soon_threadsafe(ev.set)
            except RuntimeError:  # 循环已关
                pass

    def user_spoke(self, session_id: str) -> int:
        """这个会话里的用户说了话（打字或点卡）：主回合自己在等的卡（wait 带了 spoke_sid）马上返回，gate 回 user_spoke；返回叫醒了几张。"""
        n = 0
        self._spoke_at[session_id] = time.monotonic()
        for aid, sid in list(self._spoke_ok.items()):
            if sid == session_id:
                self._spoke.add(aid)
                self._wake(aid)
                n += 1
        return n

    async def watch(self, approval_id: str, session_id: str, timeout_s: float, since: float | None = None) -> str:
        """只看不决定地等一张卡（混合执行里等云端代批的那一轮用）：返回 decided（卡有了结果）/ spoke（用户在这个会话里说了话，打字或点卡）/ timeout（等满 timeout_s，什么都不改）。
        和 _wait 的区别：超时不作废卡、被取消也不作废（作废和交接由调用方按自己的取消原因处理）；叫醒走同一套事件与 user_spoke。
        since：调用方开始等这张卡的单调时钟；此后用户说过话、而叫醒恰好落在两次 watch 之间，也算 spoke（不丢叫醒）。"""
        deadline = time.monotonic() + timeout_s
        ev = asyncio.Event()
        self._events[approval_id] = (asyncio.get_running_loop(), ev)
        self._spoke_ok[approval_id] = session_id
        try:
            while True:
                row = self.db.one("SELECT status FROM approvals WHERE approval_id=?", (approval_id,))
                if not row or row["status"] != "pending":
                    return "decided"
                if self.take_spoke(approval_id) or (since is not None and self._spoke_at.get(session_id, 0.0) >= since):
                    return "spoke"
                left = deadline - time.monotonic()
                if left <= 0:
                    return "timeout"
                try:
                    await asyncio.wait_for(ev.wait(), min(left, self.poll_s))
                    ev.clear()
                except asyncio.TimeoutError:
                    pass
        finally:
            if self._events.get(approval_id, (None, None))[1] is ev:
                self._events.pop(approval_id, None)
            self._spoke_ok.pop(approval_id, None)

    def take_spoke(self, approval_id: str) -> bool:
        """这张卡刚才被用户的话叫醒过吗（叫醒过就消掉标记、返回 True）：等卡的一方（本机 gate、混合执行里等云端代批的那一轮）醒来后用它分清「他说话了」和「卡有结果了」。"""
        if approval_id in self._spoke:
            self._spoke.discard(approval_id)
            return True
        return False

    def pending_for(self, session_id: str) -> list[dict]:
        """这个会话里还在等用户确认的卡（含定时任务留成「待你批准」的）：运行时块、用户消息进来时要不要并入当前这一轮都看它。"""
        return [r for r in self.for_session(session_id) if r["status"] == "pending"]

    @staticmethod
    def waiter_of(row: dict) -> dict:
        """谁在等这张卡（取自卡的结构化字段）：{kind: turn|phone|browser|workflow, id}。批准后：turn 是主回合的工具调用在等（Core 按原请求编号执行），
        其余是任务自己的协程在等（批准后它自己接着做，不要重新发起）。"""
        try:
            card = json.loads(row.get("card") or "{}")
        except ValueError:
            card = {}
        if card.get("phone_run"):
            return {"kind": "phone", "id": str(card["phone_run"])}
        if card.get("rule"):  # 「以后……不用问 / 都不做」的确认卡：没有在等执行的东西，只是在等他点这一条规则
            return {"kind": "rule", "id": str(row.get("approval_id") or "")}
        if card.get("kind") == "workflow" and card.get("run_id"):
            return {"kind": "workflow", "id": str(card["run_id"])}
        if str(row.get("turn_id") or "").startswith("browser-task:"):
            return {"kind": "browser", "id": str(row["turn_id"])}
        return {"kind": "turn", "id": str(row.get("turn_id") or "")}

    async def _wait(self, approval_id: str, timeout_s: float | None = None, park: bool = False, spoke_sid: str | None = None) -> dict:
        deadline = time.monotonic() + (timeout_s if timeout_s is not None else self.timeout_s)
        loop = asyncio.get_running_loop()
        ev = asyncio.Event()
        self._events[approval_id] = (loop, ev)
        if spoke_sid is not None:
            self._spoke_ok[approval_id] = spoke_sid
        try:
            while True:
                row = self.db.one("SELECT * FROM approvals WHERE approval_id=?", (approval_id,))
                if row and row.get("replaced_by"):
                    return self.db.one("SELECT * FROM approvals WHERE approval_id=?", (row["replaced_by"],))
                if row and row["status"] != "pending":
                    return row
                if approval_id in self._spoke:  # 主回合等卡时用户说了话：卡仍是待批，这次不等了（gate 回 user_spoke）
                    return row
                left = deadline - time.monotonic()
                if left <= 0:
                    if park and self.park(approval_id) is not None:  # 定时任务的卡：不作废，留成「待你批准」；这一步这次没做，运行接着往下走
                        return self.db.one("SELECT * FROM approvals WHERE approval_id=?", (approval_id,))
                    self.decide(approval_id, "timed_out")
                    return self.db.one("SELECT * FROM approvals WHERE approval_id=?", (approval_id,))
                try:
                    await asyncio.wait_for(ev.wait(), min(left, self.poll_s))  # 事件叫醒；轮询保留作兜底（别的进程 / 另一台机器改的状态）
                    ev.clear()
                except asyncio.TimeoutError:
                    pass
                except asyncio.CancelledError:
                    if shutdown.stopping():  # Core 正在重启：不把待批卡错标成用户停下作废（定时任务卡由 expire_stale 留成待批，其余重启时统一收口）
                        raise
                    # 等待中的回合被停掉（chat.cancel / 删会话）：这张卡已没有等待者，记 timed_out（via=stopped），端上不再显示成可批、写「已作废」
                    self.void(approval_id, "stopped")
                    raise
        finally:
            if self._events.get(approval_id, (None, None))[1] is ev:
                self._events.pop(approval_id, None)
            self._spoke_ok.pop(approval_id, None)

    def decide(self, approval_id: str, decision: str, *, scope_kind: str | None = None,
               edited_payload: dict | None = None, lifetime: str | None = None, strict: bool = False, by: dict | None = None,
               option_id: str | None = None, cx=None) -> dict:  # default-ok: CLI/迁移入口没有卡选项，按 decision+scope 显式还原；模型路径强制走 option_id
        """strict：已决定 / 已过期时抛 NotPending（端上调用走这个；CLI 与超时保持幂等）。by：谁定的（decider）；不给就按过期 / Core 自己收掉记。
        option_id：卡上实际下发的选项 id。给了就以它为准——决定、范围、寿命全部从这张卡自己的选项解析（在同一个写事务里读卡、解析、写授权、改状态），
        调用方另传的 scope_kind / lifetime 不再有写权；它不在卡上抛 OptionNotOffered，一个字都不落库。
        scope_kind / lifetime 只留给明确的命令行 / 迁移入口（那里是一次显式参数，不是模型填的字段）。
        cx（块2，C2-08）：调用方已开的 db.write() 连接——决定就落进那一笔，和它同成同败（点卡的消息入队与决定同一个事务）。
        给了 cx 时，推送 / 叫醒 / 接续原请求一律挂到那次提交之后（回滚了就当没决定过）。"""
        if lifetime not in (None, "durable", "session"):
            raise ValueError("授权仅支持长期或明确任务范围，不支持按天授权")
        if decision not in DECISIONS:
            raise ValueError(f"decision 必须是 {DECISIONS}")
        want = LIFETIME_OF.get(decision)
        if lifetime is not None and lifetime != want:
            # 自相矛盾的一律不收：「始终允许」不会因为另带 session 就静默落成 durable，「只这一次」也不会另带一个期限
            raise ValueError(f"{decision} 的规则寿命是 {want or '只这一次'}，不能另填 {lifetime}")
        # 几个进程（Core、命令行、另一台端）同时决定同一张卡：读状态、写授权、改状态在同一个写事务里，只有先到的算数，后到的不留授权
        with (self.db.write() if cx is None else nullcontext(cx)) as c:
            row = self.db.one("SELECT * FROM approvals WHERE approval_id=?", (approval_id,))
            if not row:
                raise KeyError(approval_id)
            if row["status"] != "pending":
                if strict:
                    raise NotPending(row["status"])
                return row
            original_id = approval_id
            if row.get("executor") != "remote" and edited_payload is not None and edited_payload != json.loads(row["payload"]):
                replacement = {**row, "approval_id": new_id("apr"), "invocation_id": new_id("edited-call"),
                               "payload": dumps(edited_payload), "edited_payload": None, "created_at": now(),
                               "card": dumps({**json.loads(row["card"] or "{}"), **card_of(row["tool"], edited_payload, "payment" if json.loads(row["card"] or "{}").get("kind") == "payment" else self.approval_of(row["tool"])), "replaces": original_id})}
                if row["execution_tool"] == row["tool"]:
                    replacement["execution_payload"] = dumps(edited_payload)
                keys = list(replacement)
                c.execute(f"INSERT INTO approvals({','.join(keys)}) VALUES({','.join('?' for _ in keys)})", [replacement[k] for k in keys])
                c.execute("UPDATE approvals SET status='timed_out',decision='timed_out',execution_state='cancelled',replaced_by=?,"
                          "decided_by=? WHERE approval_id=?", (replacement["approval_id"], dumps({"via": "replaced"}), original_id))
                approval_id, row = replacement["approval_id"], replacement
                edited_payload = None
            option = None
            if option_id is not None:  # 卡上的选项是唯一的来源：解析就在这个事务里，端上 / 模型另填的范围和寿命没有写权
                option = self.rule_of(row, option_id, shown_only=True)
                if option["decision"] != decision:
                    raise OptionNotOffered(f"「{option_id}」这张卡上是「{option['decision']}」，不是「{decision}」")
                scope_kind, lifetime = option.get("scope"), option.get("lifetime")
            scope = json.loads(row["scope"])
            payment = self.approval_of(row["tool"]) == "payment" or row["tool"] in EVERY_TIME or \
                json.loads(row.get("card") or "{}").get("kind") == "payment"
            status = "approved" if decision in ALLOW else ("timed_out" if decision == "timed_out" else "denied")
            if row.get("executor") == "remote":
                # 远端执行（混合模式里云端跑那一次调用）：授权由执行它的那台 Core 写，这里不落本地 Grant；
                # 但他点的到底是卡上哪一项要原样记进决定里，转发时按 option_id 交给执行方解析——范围和寿命不在两台上各猜一次
                grant = None
                rule = {"option_id": option["id"], "scope_kind": option.get("scope"), "scope_type": None, "scope_id": None,
                        "lifetime": option.get("lifetime")} if option else None
            else:
                decision, grant, rule = self.apply_grant(row, decision, scope, scope_kind, lifetime, payment)
            c.execute(
                "UPDATE approvals SET status=?, decision=?, edited_payload=?, decided_at=?, decided_by=?, execution_state=? WHERE approval_id=? AND status='pending'",
                (status, decision, dumps(edited_payload) if edited_payload else None, now(),
                 dumps({**(by or {"via": "timeout" if decision == "timed_out" else "system"}), **({"rule": rule} if rule else {})}),
                 "ready" if status == "approved" else "cancelled", approval_id),
            )
        out = self.db.one("SELECT * FROM approvals WHERE approval_id=?", (approval_id,))

        def publish() -> None:  # 提交之后：推卡、叫醒等卡的人、接续原请求（cx 模式下这一笔由调用方提交）
            if original_id != approval_id:
                self.bus.emit(APPROVAL_DECIDED, self.view(self.db.one("SELECT * FROM approvals WHERE approval_id=?", (original_id,))))
            self.bus.emit(APPROVAL_DECIDED, {**self.view(out), "grant_id": grant})
            self._wake(original_id)
            self._wake(approval_id)
            if out["status"] == "approved" and original_id in self._detached and self.resume_request:
                from ..jobs import bg
                self._detached.discard(original_id)
                bg.spawn(self.resume_request(approval_id), name="approval.resume_request")

        if cx is None:
            publish()
        else:
            self.db.after_commit(publish)  # 在调用方的那笔里：提交后再说，回滚了卡仍待批、没人被叫醒
        return out

    def void(self, approval_id: str, why: str = "stopped", *, strict: bool = False, cx=None) -> dict:
        """喊停 / 归档 / 那件任务结束时收掉还在等的卡：照过期记（等它的那一步拿到「没批准」），decided_by.via 记原因，卡上写「已作废」。
        strict：用户点「不用了」（ad.apply）时，卡已被别处决定就抛 NotPending；Core 自己收卡保持幂等。
        cx：调用方已开的写事务连接（块2：和点卡消息入队同一笔）。"""
        return self.decide(approval_id, "timed_out", by={"via": why if why in VOID_VIA else "stopped"}, strict=strict, cx=cx)

    def set_outcome(self, approval_id: str | None, state: str, note: str = "") -> None:
        """批准之后那一步的结果写回卡上（T-184），整张卡再推一次。没批准的、自动放行的审计行不写。"""
        if not approval_id or state not in OUTCOME:
            return
        row = self.db.one("SELECT status, audit FROM approvals WHERE approval_id=?", (approval_id,))
        if not row or row["status"] != "approved" or row.get("audit"):
            return
        with self.db.write() as c:
            execution = "unknown" if state == "unknown" else "failed" if state in ("failed", "unsent", "unpaid", "ran_failed", "offline") else "succeeded"
            c.execute("UPDATE approvals SET execution_state=? WHERE approval_id=? AND execution_state IN ('ready','executing')", (execution, approval_id))
            c.execute("UPDATE approvals SET outcome=? WHERE approval_id=?", (dumps({"state": state, "note": " ".join(str(note or "").split())[:80]}), approval_id))
        out = self.db.one("SELECT * FROM approvals WHERE approval_id=?", (approval_id,))
        if not out.get("deleted_at"):  # 用户已把这张卡删了：结果照记，不再推（推了端上又会把卡画回来）
            self.bus.emit(APPROVAL_DECIDED, self.view(out))

    def fail_unstarted_request(self, request_id: str) -> None:
        """已批准的恢复调用在派发前被业务校验拦下，不自动再试。"""
        with self.db.write() as c:
            c.execute("UPDATE approvals SET execution_state='failed' WHERE approval_id=? AND execution_state='ready'", (request_id,))

    def after_run(self, approval_id: str | None, status: str, result: Any) -> None:
        """卡批准后那次调用执行完（agent 工具执行处）：发出去了 / 付了 / 没成（原因）/ 结果不明。"""
        if not approval_id:
            return
        from ..turn import outcome as oc
        res = result if isinstance(result, dict) else {}
        execution = "unknown" if oc.is_unknown(res) else "succeeded" if status == "ok" and not oc.failed(res) else "failed"
        with self.db.write() as c:
            c.execute("UPDATE approvals SET execution_state=? WHERE approval_id=? AND execution_state='executing'", (execution, approval_id))
        row = self.db.one("SELECT tool, card, status, audit FROM approvals WHERE approval_id=?", (approval_id,))
        if not row or row["status"] != "approved" or row.get("audit"):
            return
        card = json.loads(row.get("card") or "{}")
        pay = card.get("kind") == "payment" or self.approval_of(row["tool"]) == "payment"
        res = result if isinstance(result, dict) else {}
        if oc.is_unknown(res):
            self.set_outcome(approval_id, "unknown")
        elif status != "ok" or oc.failed(res) or res.get("status") == "failed":
            self.set_outcome(approval_id, "unpaid" if pay else "unsent" if card.get("channel") in SENT_CHANNELS else "failed", str(res.get("error") or ""))
        elif res.get("status") == "draft":
            return
        elif pay:
            self.set_outcome(approval_id, "paid")
        elif card.get("kind") == "send" and card.get("channel") in SENT_CHANNELS:
            self.set_outcome(approval_id, "sent")

    def apply_grant(self, row: dict, decision: str, scope: dict, scope_kind: str | None, lifetime: str | None,
                    payment: bool) -> tuple[str, str | None, dict | None]:
        """按决定写授权，返回 (实际记下的决定, grant_id, 实际入库的规则{scope_kind, scope_type, scope_id, lifetime})。仅由执行 Core 的 decide 调用。
        规则只由实际决定派生（scope_kind / lifetime 已经由卡上的选项解析过，不再在这里重解释请求参数）。
        allow_session / deny_session / allow_always / deny_always：按 _grant_plan 生成；生成不了（付款、取不到范围）时决定退成 allow_once / deny。
        allow_once 只决定当前这一个请求，不建立任何规则；参数变了就是新请求，要重新批准。
        危险命令卡：allow_always = 命中的每一类各记一条「以后不用问」（已记过的不重复）；别的允许只这一条、拒绝只这一次。"""
        if row["tool"] == DANGER_TOOL:
            if decision == "allow_always":
                if not row.get("session_id"):
                    return "allow_once", None, None
                # 「这一类以后不用问」不再是全局永久、跨设备：只在这个对话里有效，有寿命（approvals.toml danger_grant_ttl_s，
                # 默认 8 小时）、有次数（danger_grant_max_uses，默认 20 次），到期或用完自动重问。
                ttl = max(60.0, float(design.policy("approvals").get("danger_grant_ttl_s", 8 * 3600)))
                uses = max(1, int(design.policy("approvals").get("danger_grant_max_uses", 20)))
                have = set(self.danger_granted(row.get("session_id")))
                classes = [c for c in dict.fromkeys(scope.get("classes") or []) if c and c not in have]
                gids = [self.grant(DANGER_TOOL, "allow", DANGER_SCOPE, c, lifetime="session", session_id=row.get("session_id"),
                                   source_approval=row["approval_id"], expires_at=now() + ttl, max_uses=uses) for c in classes]
                rule = {"scope_kind": DANGER_SCOPE, "scope_type": None, "scope_id": None, "lifetime": "session"} if gids else None
                return decision, (gids[0] if gids else None), rule
            if decision in ("deny_session", "deny_always"):
                return "deny", None, None
            return ("allow_once" if decision == "allow_session" else decision), None, None
        if decision in ("allow_session", "deny_session", "allow_always", "deny_always"):
            plan = None if payment else self._grant_plan(row, decision, scope, scope_kind, lifetime)
            if plan is None:  # 付款，或取不到收件人 / 站点：不生成授权，只作用这一次，状态如实记
                return ("deny" if decision.startswith("deny") else "allow_once"), None, None
            stype, sid, kind, val, life = plan
            gid = self.grant(self.grant_tool(row["tool"], scope, kind, val),
                             "deny" if decision.startswith("deny") else "allow", kind, val or "", life,
                             row["session_id"], row["approval_id"], scope_type=stype, scope_id=sid)
            return decision, gid, {"scope_kind": kind, "scope_type": stype, "scope_id": sid, "lifetime": life}
        return decision, None, None

    @staticmethod
    def grant_tool(tool: str, scope: dict, kind: str, val: str | None) -> str:
        """授权记在哪个 tool 名下：按连接器的写 connector:<名>；对外发送按收件人 / 渠道 / 站点的写 channel:<渠道>（同渠道的工具共用）；其余是工具本身。"""
        if kind == "connector_all_actions" and val:
            return f"connector:{val}"
        if scope.get("channel") == "app" and kind == "risk":  # 「以后所有 App 里这类都不问」：App 里的按钮和通知上的按钮共用
            return "channel:app"
        if scope.get("channel") and kind in ("recipient", "channel", "domain"):
            return f"channel:{scope['channel']}"
        return tool

    # ---------- 授权表 / 审批表的公开写接口（M50）：别的模块不再自己写这两张表 ----------
    async def propose_rule(self, ctx: "ToolContext", tool: str, effect: str, scope_kind: str, scope_value: str, what: str) -> str:
        """「以后……不用问 / 都不做」不再由谁直接写进 grants：把这条具体规则做成一张确认卡，返回 approval_id。
        卡上的选项（allow_always:<范围> / deny_always:<范围>）由本模块的 slots 按这条规则生成，用户点了卡才由 decide 写 Grant；
        一次口头的话本身不产生授权，只有卡片上的那次点击能产生。→ 唯一入口：permissions.grant。
        tool 是解析出来的授权记名（channel:<渠道> / connector:<名> / exec.danger）。"""
        from ..base.tool_api import Tool

        rule = {"effect": effect, "scope_kind": scope_kind, "scope_value": scope_value, "what": what}
        if scope_kind == DANGER_SCOPE:
            row_tool, args = DANGER_TOOL, {"command": what, "classes": [scope_value]}
            scope = {"classes": [scope_value]}
            extra = {"kind": "danger", "command": what, "classes": [scope_value], "editable": False}
        else:
            row_tool = tool
            if scope_kind == "channel":
                ch = scope_value
            elif scope_kind == "domain":
                ch = "web"
            elif scope_kind == "connector_all_actions":
                ch = "connector"
            else:  # recipient：渠道已经是 permissions.grant 解析好的那个（tool = channel:<渠道>），不再按收件人有没有 @ 二次猜
                ch = str(tool or "")[len("channel:"):] if str(tool or "").startswith("channel:") else ""
            args = {"channel": ch, "recipient": scope_value if scope_kind != "channel" else "", "subject": what, "body": ""}
            scope = {"channel": ch, scope_kind: scope_value} if scope_kind != "connector_all_actions" else {"connector": scope_value}
            extra = {"editable": False}
        card_extra = {**extra, "rule": rule, "rule_effect": effect, "subject": what}
        card_tool = Tool(row_tool, "", {}, None, approval="ask")
        labels = await self.labels_for(card_tool, args, scope, ctx, card_extra)
        return self.prepare_request(card_tool, args, scope, ctx, f"先把要记下的规则给你看：{what}", card_extra={**card_extra, **labels})

    async def propose_rule_card(self, ctx: "ToolContext", tool: str, effect: str, scope_kind: str, scope_value: str, what: str) -> dict:
        """同 propose_rule，返回给模型 / 调用方看的卡（已下发哪些选项在里面）：端上没写文字时模型据此知道这张卡点不了。"""
        aid = await self.propose_rule(ctx, tool, effect, scope_kind, scope_value, what)
        row = self.db.one("SELECT * FROM approvals WHERE approval_id=?", (aid,))
        view = self.view(row)
        return {"approval_id": aid, "status": "confirm", "options": [o["id"] for o in view.get("options") or []],
                "scope": {scope_kind: scope_value}, "effect": effect, "card": view.get("card") or {}}

    def grant(self, tool: str, effect: str, scope_kind: str, scope_value: str, lifetime: str = "durable", session_id: str | None = None,
              source_approval: str | None = None, replace_opposite: bool = True, *, scope_type: str | None = None, scope_id: str | None = None,
              expires_at: float | None = None, max_uses: int | None = None) -> str:
        """记一条常设授权——只做存储：由 apply_grant（用户点了卡上的选项）与明确的命令行 / 迁移调用使用，
        普通工具与 handler 不再有这个入口（permissions.grant 走 propose_rule → 用户点卡 → decide）。
        replace_opposite：同一范围相反的旧选择先去掉（拒绝优先，留着的话新说的不生效）；
        同一范围已有同效果的就不重复插，返回它的 grant_id。
        expires_at / max_uses：这条授权什么时候失效、最多顶几次（危险命令那几类用它——以前点一次「以后不用问」就等于把
        一整类命令全局永久静音）。"""
        if lifetime != "durable" and not (lifetime == "session" and (expires_at is not None or (scope_type == "turn" and scope_id))):
            raise ValueError("直接建立规则仅支持长期授权，或带寿命 / 轮次范围的会话级授权")
        cap = int(max_uses) if max_uses is not None else None
        with self.db.write() as c:
            same = [g for g in c.execute("SELECT * FROM grants WHERE lifetime=? AND scope_type IS ? AND scope_id IS ? AND scope_kind=? AND tool=? AND expires_at IS NULL",
                                         (lifetime, scope_type, scope_id, scope_kind, tool)).fetchall()
                    if (grant_scope_value(dict(g)) or "").lower() == scope_value]
            if replace_opposite:
                c.executemany("DELETE FROM grants WHERE grant_id=?", [(g["grant_id"],) for g in same if g["effect"] != effect])
            hit = next((g for g in same if g["effect"] == effect), None)
            if hit is not None:
                return hit["grant_id"]
            gid = new_id("grt")
            c.execute("INSERT INTO grants(grant_id,tool,effect,scope_kind,scope_value,lifetime,session_id,source_approval,created_at,scope_type,scope_id,expires_at,max_uses)"
                      " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (gid, tool, effect, scope_kind, scope_value, lifetime, session_id, source_approval, now(),
                                                             scope_type, scope_id, expires_at, cap))
        return gid

    def revoke(self, grant_ids: list[str] | str) -> int:
        """按 id 撤销，返回删了几条。"""
        ids = [grant_ids] if isinstance(grant_ids, str) else list(grant_ids)
        if not ids:
            return 0
        with self.db.write() as c:
            return sum(c.execute("DELETE FROM grants WHERE grant_id=?", (g,)).rowcount for g in ids)

    def revoke_session(self, session_ids: list[str], conn: Any = None) -> int:
        """删掉只对这些对话有效的授权（删对话时）。conn：调用方已开的写事务里的连接，传了就并进它的事务，一起提交或回滚。"""
        ids = list(session_ids)
        if not ids:
            return 0
        q = ",".join("?" for _ in ids)
        sql = f"DELETE FROM grants WHERE lifetime='session' AND session_id IN ({q})"
        if conn is not None:
            return conn.execute(sql, ids).rowcount
        with self.db.write() as c:
            return c.execute(sql, ids).rowcount

    def drop_orphans(self) -> int:
        """重置 / 恢复之后：按对话、定时任务、点子、某一轮记的授权，指向的东西已经不在了，一起删掉。"""
        with self.db.write() as c:
            return sum(c.execute(sql).rowcount for sql in (
                "DELETE FROM grants WHERE session_id IS NOT NULL AND session_id NOT IN (SELECT session_id FROM sessions)",
                "DELETE FROM grants WHERE scope_type='turn'",
                "DELETE FROM grants WHERE scope_type='schedule' AND scope_id NOT IN (SELECT job_id FROM tasks)",
                "DELETE FROM grants WHERE scope_type='idea' AND scope_id NOT IN (SELECT idea_id FROM ideas)"))

    def adopt(self, row: dict) -> bool:
        """把别的机器发来的一张待批卡登记进本机审批表（只收审批表已有的列，同一张卡登记两次只有一行）。返回是不是新插入的。"""
        with self.db.write() as c:
            cols = {r[1] for r in c.execute("PRAGMA table_info(approvals)")}
            keys = [k for k in row if k in cols]
            return c.execute(f"INSERT OR IGNORE INTO approvals({','.join(keys)}) VALUES({','.join('?' for _ in keys)})", [row[k] for k in keys]).rowcount > 0

    @staticmethod
    def _app_plan(row: dict, scope: dict, scope_kind: str | None, always: bool, lifetime: str | None) -> tuple | None:
        """手机 App 里的发送 / 删除点按（design §1.9④）。卡上三档：batch = 这件事里同类的不再问；app = 以后在这个 App 里这类都不问；
        kind = 以后所有 App 里这类（发送 / 删除）都不问。没点名哪一档的「始终」不生成授权（旧端硬发 allow_always 只当这一次）。"""
        pkg_risk, risk = norm_recipient(scope.get("recipient")), scope.get("risk")
        if not pkg_risk:
            return None
        if scope_kind in ("app", "kind") and always:
            kind, val = ("recipient", pkg_risk) if scope_kind == "app" else ("risk", risk)
            return (None, None, kind, val, "durable") if val else None
        if (always and scope_kind != "batch") or not row.get("turn_id"):
            return None
        return "turn", row["turn_id"], "recipient", pkg_risk, "session"

    @staticmethod
    def _grant_plan(row: dict, decision: str, scope: dict, scope_kind: str | None, lifetime: str | None) -> tuple | None:
        """(scope_type, scope_id, scope_kind, scope_value, lifetime)；None = 不生成授权。
        缺省按收件人收窄，网页卡（browser.submit / files）没有收件人就按站点域名。
        始终允许 / 拒绝：都取不到时不生成授权（不退成“该工具全部放行”）。
        只对这个任务：都取不到时按工具授权，但只在那一个任务（turn / 定时任务 / 点子 / 动态）里有效（CA-12/13）。
        显式给 scope_kind（CLI / 开发者入口）时照它，tool / connector_all_actions 是有意的整工具授权。"""
        always = decision in ("allow_always", "deny_always")
        if scope.get("channel") == "app":
            return Sentinel._app_plan(row, scope, scope_kind, always, lifetime)
        if scope_kind == "connector":
            scope_kind = "connector_all_actions"
        if scope_kind == "tool" or (scope_kind == "connector_all_actions" and not scope.get("connector")):
            kind, val = scope_kind, None
        else:
            # 缺省：收件人 → 站点域名 → 连接器 → 渠道（没有收件人的发送，如回复通知）
            kind = scope_kind or ("recipient" if "recipient" in scope else "domain" if "domain" in scope
                                  else "connector_all_actions" if "connector" in scope else "channel" if "channel" in scope else None)
            val = (scope.get("connector") if kind == "connector_all_actions" else scope.get(kind)) if kind else None
            if kind == "channel" and val == "web":  # 网页没有「全部网站」这一档：只按站点域名
                val = None
            if kind == "recipient":  # 升级前挂起的审批，scope 里可能还是列表的 str()
                val = norm_recipient(val)
            if not val:
                if always or scope_kind:
                    return None
                kind, val = "tool", None
        if always:
            return None, None, kind, val, "durable"
        if row.get("turn_id"):
            return "turn", row["turn_id"], kind, val, "session"
        return None

    def audit(self, tool: "Tool", args: dict, scope: dict, ctx: "ToolContext", decision: str, reason: str) -> None:
        """自动放行/拒绝也留审批历史（R12.3 保留审批历史）；audit=1，不出卡。"""
        aid = new_id("apr")
        status = "approved" if decision in ALLOW else "denied"
        by = {"via": "rule", "grant_id": reason.split()[1]} if reason.startswith("grant ") and len(reason.split()) > 1 else {"via": "auto"}
        with self.db.write() as c:
            c.execute(
                "INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,decision,reason,created_at,decided_at,audit,job_id,idea_id,turn_id,decided_by)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,?)",
                (aid, tool.name, dumps(args), dumps(scope), ctx.origin, ctx.session_id, status, decision, reason, now(), now(),
                 ctx.job_id, ctx.idea_id, ctx.turn_id, dumps(by)),
            )
        self.bus.emit(APPROVAL_DECIDED, {"approval_id": aid, "decision": decision, "status": status, "auto": True, "reason": reason,
                                         "session_id": ctx.session_id})

    def expire_stale(self) -> int:
        """Core 启动时：上次进程留下的 pending 已没有等待者（CA-16）。
        定时任务留下的卡（approvals.later）不作废：还没留成「待你批准」的现在留成；只作废真正失效的——对应任务已删、卡的宿主消息已不在（不看放了多久）。
        其余（聊天、付款、手机里的）照旧记为 timed_out 并发 approval.decided。返回作废的张数；留着的张数在 self.stale_kept。"""
        rows = self.db.all("SELECT approval_id, later, job_id, message_id, created_at FROM approvals WHERE status='pending'")
        voided = kept = 0
        for r in rows:
            if r.get("later"):
                why = self._later_invalid(r)
                if why:
                    self.void(r["approval_id"], why)
                    voided += 1
                else:
                    self.park(r["approval_id"], quiet=True)
                    kept += 1
                continue
            self.decide(r["approval_id"], "timed_out")
            voided += 1
        self.stale_kept = kept
        return voided

    # ---------- 定时任务的审批：等满不作废、留成「待你批准」，批准后接着做 ----------
    @staticmethod
    def _later_num(key: str, default: float) -> float:
        return policy_num(design.policy("approvals").get(key, default), default, f"policies/approvals.toml {key}", lo=-1)  # 0 = 关 / 不设上限

    def run_of_session(self, session_id: str | None) -> str | None:
        """定时运行会话属于哪一次运行（tasks._execute 写在会话 context 的 idem.run）：留成「待你批准」的卡记下它，批准后才知道接着做哪一次运行。"""
        if not session_id:
            return None
        row = self.db.one("SELECT json_extract(context,'$.idem.run') AS run_id FROM sessions WHERE session_id=?", (session_id,))
        return (row or {}).get("run_id") or None

    def _later_eligible(self, tool: "Tool", args: dict, ctx: "ToolContext", payment: bool, card_extra: dict | None) -> bool:
        """这张卡等满了能不能留成「待你批准」：付款（含手机付款卡）、每次都要问的、危险命令、不在工具表里的（浏览器 / 手机里点的）一律照原样超时作废；
        来源要在 policies/approvals.toml [later] origins 里，且有还在的定时任务（批准后要回得去）。"""
        if payment or tool.name in EVERY_TIME or tool.name in (DANGER_TOOL, lan_guard.TOOL) or (card_extra or {}).get("kind") == "payment":
            return False
        if self.tools is None or self.tools.get(tool.name) is None or self.approval_of(tool.name) == "payment":
            return False
        if (ctx.origin or "") not in list(design.policy("approvals").get("later.origins", list(LATER_ORIGINS)) or []):
            return False
        jid = getattr(ctx, "job_id", None)
        if not jid or not getattr(ctx, "session_id", None) or not self.db.one("SELECT 1 AS x FROM tasks WHERE job_id=?", (jid,)):
            return False
        return self._later_num("later.max_total", 10) > 0

    def park(self, approval_id: str, quiet: bool = False) -> dict | None:
        """把这张卡留成「待你批准」（later.parked_at）；status 仍是 pending，所以各端老版本也照常能批。已被决定了返回 None。
        留成之后清掉超上限的；发 approval.later 让开着的端马上换成「待你批准」的样子（启动补留时不发，端还没连）。"""
        t = now()
        with self.db.write() as c:
            n = c.execute("UPDATE approvals SET later=json_set(later,'$.parked_at',?) WHERE approval_id=? AND status='pending' AND later IS NOT NULL"
                          " AND json_extract(later,'$.parked_at') IS NULL", (t, approval_id)).rowcount
        row = self.db.one("SELECT * FROM approvals WHERE approval_id=?", (approval_id,))
        if row is None or row["status"] != "pending" or not row.get("later"):
            return None
        self._wake(approval_id)
        if n:
            self.trim_later(keep=approval_id)
            row = self.db.one("SELECT * FROM approvals WHERE approval_id=?", (approval_id,))
            if row["status"] == "pending" and not quiet:
                self.bus.emit(APPROVAL_LATER, {**self.view(row), "tool": row["tool"], "payload": json.loads(row["payload"]), "scope": json.loads(row["scope"] or "{}")})
        return row

    def _later_rows(self) -> list[dict]:
        return self.db.all("SELECT * FROM approvals WHERE status='pending' AND later IS NOT NULL AND json_extract(later,'$.parked_at') IS NOT NULL ORDER BY created_at")

    def trim_later(self, keep: str | None = None) -> int:
        """总数不超过 later.max_total：超出的作废最早的（原因「待你批准的太多」）。只按数量清，不按放了多久清（用户定：不过期）。"""
        n, cap = 0, int(self._later_num("later.max_total", 10))
        rows = self._later_rows()
        for r in rows[:max(0, len(rows) - cap)]:
            if r["approval_id"] != keep:
                self.void(r["approval_id"], "overflow")
                n += 1
        return n

    def _later_invalid(self, row: dict) -> str | None:
        """留着的卡还有没有意义：任务没了 / 卡挂的那条消息没了 → 作废原因（VOID_VIA 的键），否则 None。"""
        if row.get("job_id") and not self.db.one("SELECT 1 AS x FROM tasks WHERE job_id=?", (row["job_id"],)):
            return "gone"
        if row.get("message_id") and not self.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (row["message_id"],)):
            return "gone"
        return None

    def void_job(self, job_id: str, why: str = "gone") -> int:
        """这个任务删了 / 结束了：它留着的待批准卡一起作废。"""
        n = 0
        for r in self.db.all("SELECT approval_id FROM approvals WHERE status='pending' AND job_id=? AND later IS NOT NULL", (job_id,)):
            self.void(r["approval_id"], why)
            n += 1
        return n

    def resumable(self) -> list[dict]:
        """用户批准了、还没接着做的待批准卡（Tasks.resume_approved 按 request_id 接续）。"""
        return self.db.all("SELECT * FROM approvals WHERE status='approved' AND executor='core' AND execution_state='ready' "
                           "AND (detached=1 OR (later IS NOT NULL AND json_extract(later,'$.parked_at') IS NOT NULL)) ORDER BY decided_at")

    def approval_of(self, name: str) -> str:
        """工具的实际审批类型：本 app 注册表里的工具读 Tool.approval（name 是显示名 工具.动作，旧名也认，解析到动作）；
        浏览器 / 结账这类只在 gate 时才有的（GATED）按固定表；再叠 policy 只加严。"""
        if name in _conditional_asks():
            return effective_approval(name, "ask")
        t = self.tools.get(name) if self.tools else None
        return effective_approval(t.name if t else name, t.approval if t else GATED.get(name, "never"))

    def view(self, row: dict) -> dict:
        """端上用的审批卡（approvals.list 每项、approval.requested / approval.decided 的 payload）。"""
        payload = json.loads(row["payload"]) if row.get("payload") else {}
        approval = self.approval_of(row["tool"])
        card = json.loads(row["card"]) if row.get("card") else card_of(row["tool"], payload, approval)
        edited = json.loads(row["edited_payload"]) if row.get("edited_payload") else None
        if edited and card.get("kind") == "payment":
            card = {**card, **card_of(row["tool"], edited, "payment")}
        elif edited:
            card = {**card, "edited_body": card_of(row["tool"], edited, approval).get("body", "")}
        if card.get("kind") == "payment":
            card = {**card, **view_extra(card)}  # 这一类卡的展示字段（付款卡两端照同一份 rows 排版，见 pay_card.py）
        origin = row.get("origin") or "chat"
        source: dict = {"kind": origin if origin in origins.MAIN_CARD_ORIGINS else "chat"}
        if source["kind"] == "schedule" and row.get("job_id"):
            t = self.db.one("SELECT title FROM tasks WHERE job_id=?", (row["job_id"],))
            source["title"] = (t or {}).get("title") or ""
        elif source["kind"] == "idea" and row.get("idea_id"):
            t = self.db.one("SELECT title FROM ideas WHERE idea_id=?", (row["idea_id"],))
            source["title"] = (t or {}).get("title") or ""
        try:
            scope = json.loads(row.get("scope") or "{}")
        except ValueError:
            scope = {}
        granted = None
        if row["tool"] == DANGER_TOOL and row["status"] == "approved" and row.get("decision") == "allow_always":
            from ..guard import shell_warn

            keys = [c for c in scope.get("classes") or [] if c]
            granted = {"scope": DANGER_SCOPE, "value": ",".join(keys), "effect": "allow", "labels": [shell_warn.label(k, self.lang) for k in keys]}
        elif row["status"] != "pending" and row.get("decision") in ("allow_always", "deny_always"):
            g = self.db.one("SELECT * FROM grants WHERE source_approval=? AND scope_type IS NULL ORDER BY created_at DESC LIMIT 1", (row["approval_id"],))
            if g and scope.get("channel") == "app":
                app_grant = g["scope_kind"] == "recipient"
                granted = {"scope": "app" if app_grant else "kind", "effect": g["effect"],
                           "value": (card.get("recipient_display") or card.get("recipient") or "") if app_grant else (g["scope_value"] or "")}
            elif g:
                granted = {"scope": "connector" if g["scope_kind"] == "connector_all_actions" else g["scope_kind"], "value": grant_scope_value(g) or "",
                           "effect": g["effect"]}
        if granted and "text" not in granted and granted.get("scope") != DANGER_SCOPE:
            granted = {**granted, "text": grant_text(granted, card, self.lang)}
        from ..initiative.push import approval_notify

        grants = self.grant_options(row["tool"], card, scope) if row["status"] == "pending" else []
        return {"granted": granted,
                "options": self.options(card, grants, source["kind"], row["status"], bool(row.get("later"))),  # 端上只按 decision 执行、只显示 label（label 来自模型，见 options）
                "notify": approval_notify({"card": card, "payment": card.get("kind") == "payment", "tool": row["tool"]}, self.lang),  # 通知要显示的结构化内容（push.approval_notify）
                "approval_id": row["approval_id"], "request_id": row["approval_id"], "execution_state": row.get("execution_state"), "replaced_by": row.get("replaced_by"), "kind": card.get("kind"), "card": card, "status": row["status"],
                "decision": row.get("decision"), "edited": bool(edited or card.get("replaces")), "origin": origin, "source": source,
                "session_id": row.get("session_id"), "message_id": row.get("message_id"),
                "created_at": int(row["created_at"] * 1000), "decided_at": int(row["decided_at"] * 1000) if row.get("decided_at") else None,
                "payment": card.get("kind") == "payment", **self._decided(row), **self._outcome(row), **self._later(row),
                "menu": self._menu(row)}

    def _menu(self, row: dict) -> list[dict]:
        """卡的「⋯」菜单（chat/card_menu.py）：只改「⋯」从哪来，按钮（options）不动。"""
        return self.menu_fn(self.lang, row["approval_id"], row["status"]) if self.menu_fn else []

    def _later(self, row: dict) -> dict:
        """定时任务的审批等满了没人批、留成「待你批准」的卡：later:true + 一句 later_label（端上写在卡上，可批准 / 拒绝 / 不用了）；没有就不给。"""
        try:
            info = json.loads(row.get("later") or "null") or {}
        except ValueError:
            return {}
        if row.get("status") != "pending" or not info.get("parked_at"):
            return {}
        return {"later": True, "later_label": LATER_LABEL[1 if self.lang == "en" else 0]}

    def _outcome(self, row: dict) -> dict:
        """卡上「已批准」后面接的那一句（批准后的结果），或没批就作废的那一句；端上照 label 显示。没有就不给。"""
        en = self.lang == "en"
        if row.get("status") == "timed_out":
            try:
                via = json.loads(row.get("decided_by") or "{}").get("via")
            except ValueError:
                via = None
            return {"outcome": {"state": "voided", "via": via, "label": VOID_VIA[via][en]}} if via in VOID_VIA else {}
        if row.get("status") != "approved" or not row.get("outcome"):
            return {}
        try:
            o = json.loads(row["outcome"])
        except ValueError:
            return {}
        if o.get("state") not in OUTCOME:
            return {}
        note = o.get("note") or ""
        return {"outcome": {"state": o["state"], "note": note, "label": OUTCOME[o["state"]][en] + ((": " if en else "：") + note if note else "")}}

    def _decided(self, row: dict) -> dict:
        """decided_by（谁、从哪里定的）和卡上显示的那一句 decided_where；没记过的旧卡、待批的卡没有。"""
        if row.get("status") in (None, "pending") or not row.get("decided_by"):
            return {}
        try:
            by = json.loads(row["decided_by"])
        except ValueError:
            return {}
        if isinstance(by, dict) and by.get("via") == "module_off":  # 关掉功能时作废的卡（modules/halt.py）：卡上写「因功能关闭停止」，不写「已过期」
            return {"decided_by": by, "stop_reason": str(by.get("reason") or "")}
        where = decided_where(by, row["status"] == "approved", self.lang) if row["status"] in ("approved", "denied") else None
        return {"decided_by": by, **({"decided_where": where} if where else {})}

    @staticmethod
    def slots(card: dict, grants: list[dict], origin: str, status: str = "pending", later: bool = False) -> list[dict]:
        """待批卡上有哪几个选项（只由结构决定，不含文字）：每项 {id, decision[, scope, value]}。decision 是点了以后交给 approval.decide 的结构化动作，scope / value 是放权的范围（来自 grant_options）。
        选项 id：allow_once / deny / allow_session / deny_session / allow_always:<scope> / deny_always:<scope>。
        任何待批卡都有 allow_once / deny；定时任务、点子、动态来的多出「这件事里都允许」（定时任务还有「都拒绝」）；
        放权范围（grant_options）每项一个 allow_always，收件人 / 网站那项再多一个 deny_always。付款卡只有 allow_once / deny。
        留成「待你批准」的卡（later）多一个 dismiss（这一步不做了、卡收起）：它的文字也由模型写，端上不再写死「不用了」。"""
        if status != "pending":
            return []
        slots: list[dict] = [{"id": "allow_once", "decision": "allow_once"}, {"id": "deny", "decision": "deny"}]
        if later:
            slots.append({"id": "dismiss", "decision": "dismiss"})
        if card.get("kind") != "payment":
            if origin in ("schedule", "idea", "feed"):
                slots.append({"id": "allow_session", "decision": "allow_session"})
            if origin == "schedule":
                slots.append({"id": "deny_session", "decision": "deny_session"})
            for g in grants:
                if card.get("rule_effect") != "deny":  # 「以后都不做」的确认卡只给拒绝那一档
                    slots.append({"id": f"allow_always:{g['scope']}", "decision": "allow_always", "scope": g["scope"], "value": g["value"]})
                if g["scope"] in ("recipient", "domain") or card.get("rule_effect") == "deny":
                    slots.append({"id": f"deny_always:{g['scope']}", "decision": "deny_always", "scope": g["scope"], "value": g["value"]})
        return slots

    @classmethod
    def options(cls, card: dict, grants: list[dict], origin: str, status: str, later: bool = False) -> list[dict]:
        """待批卡上的选项（M30）：结构见 slots；label 只来自模型——出卡时同一个出选项入口（option_agent.label_approval，kind=approval.options）
        把每个选项的文字写进 card.option_labels（{选项 id: 文字}，labels_for），这里原样下发；没写（空）的选项不下发，Core 和端上都不补默认文字。"""
        labels = card.get("option_labels") if isinstance(card.get("option_labels"), dict) else {}
        return [{**x, "label": str(labels[x["id"]]).strip()} for x in cls.slots(card, grants, origin, status, later)
                if isinstance(labels.get(x["id"]), str) and labels[x["id"]].strip()]

    @classmethod
    def offered(cls, row: dict, *, shown_only: bool = True) -> dict[str, dict]:
        """这张卡此刻真正能点的那几个选项：{选项 id: {id, decision, scope, value, label, lifetime}}。
        shown_only：只算卡上下发过文字、真的显示给用户看过的槽位（没有文字的槽位不能充当已展示选项）；
        只作用这一次的 allow_once / deny / dismiss 一直算（它们不建立规则，端上没写文字也只影响显示）。"""
        try:
            card = json.loads(row.get("card") or "{}")
            scope = json.loads(row.get("scope") or "{}")
        except ValueError:
            card, scope = {}, {}
        labels = card.get("option_labels") if isinstance(card.get("option_labels"), dict) else {}
        origin = row.get("origin") or "chat"
        origin = origin if origin in origins.MAIN_CARD_ORIGINS else "chat"
        out: dict[str, dict] = {}
        for s in cls.slots(card, cls.grant_options(str(row.get("tool") or ""), card, scope), origin,
                           row.get("status") or "pending", bool(row.get("later"))):
            label = labels.get(s["id"])
            label = label.strip() if isinstance(label, str) and label.strip() else None
            if shown_only and s["decision"] in WIDENING and not label:
                continue
            out[s["id"]] = {**s, "label": label, "lifetime": LIFETIME_OF.get(s["decision"])}
        return out

    @staticmethod
    def option_id_of(decision: str, scope: str | None = None) -> str:  # default-ok: 纯函数，决定+范围拼 id
        """决定 + 范围 -> 卡上的选项 id（allow_once / deny / allow_session / deny_session；放宽到某个范围的写 allow_always:<scope>）。"""
        return f"{decision}:{scope}" if scope else str(decision)

    @classmethod
    def rule_of(cls, row: dict, option_id: str, *, shown_only: bool = True) -> dict:
        """把卡上的选项 id 解析成确定的规则：decision / scope / lifetime 全部由服务端这张卡决定，
        调用方（模型 / 端 / 远端）另传的 scope、lifetime 一个字都不采信。不在卡上抛 OptionNotOffered。"""
        have = cls.offered(row, shown_only=shown_only)
        rule = have.get(str(option_id or ""))
        if rule is None:
            raise OptionNotOffered(f"「{option_id}」不在这张卡上：这张卡现在能点的只有 {'、'.join(have) or '（还没有下发选项）'}")
        return rule

    async def labels_for(self, tool: "Tool", args: dict, scope: dict, ctx: "ToolContext", card_extra: dict | None = None, later: bool = False) -> dict:
        """出卡前取选项文字（N12）：card_of + card_extra 就是这张卡，交给 labels_for_card。返回要并进 card_extra 的 {"option_labels": {...}}，没有就 {}。"""
        if self.labeler is None:
            return {}
        return await self.labels_for_card(tool, args, scope, ctx, {**card_of(tool.name, args, tool.approval), **(card_extra or {})}, later=later)

    async def labels_for_card(self, tool: "Tool", args: dict, scope: dict, ctx: "ToolContext", card: dict, later: bool = False) -> dict:
        """所有出审批卡的地方（gate、跨 Core 的 remote、工作流确认卡）共用的唯一取文字入口：按这张卡的结构算出有哪几个选项，交给 labeler
        （app 装好后接上 option_agent.label_approval，kind=approval.options，和普通选项卡同一个出选项函数）。
        取舍：在出卡处等它、有超时（kind 的 timeout_s，approval.options 默认 12 秒），不是先出卡再补发——补发要新增一个端上不认的事件、三端都得改；
        超时 / 失败 / 模型没给 = 空 {}：卡照出，不下发选项（options 为 []），Core 不补默认文字、端上也不补。返回 {"option_labels": {...}}，没有就 {}。"""
        if self.labeler is None:
            return {}
        origin = ctx.origin if ctx.origin in origins.MAIN_CARD_ORIGINS else "chat"
        slots = self.slots(card, self.grant_options(tool.name, card, scope), origin, later=later)
        try:
            labels = await self.labeler(card, slots, ctx.session_id)
        except asyncio.CancelledError:
            raise
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 出文字失败不挡卡
            log.exception("审批卡选项文字没取到，卡照出（不带选项）")
            return {}
        return {"option_labels": labels} if labels else {}

    @staticmethod
    def grant_options(tool: str, card: dict, scope: dict) -> list[dict]:
        """审批卡上直接给出的常设授权范围（一次点击 = approval.decide{decision: allow_always / deny_always, scope}）。
        付款、工作流卡（自己带「始终允许这个工作流」）、消息频道 hub 的卡（收件人规则归 hub）没有。
        危险命令卡只有一项：命中的类一起「以后不用问」（value 是类的键，逗号连起来）。"""
        if card.get("kind") == "danger":
            keys = [c for c in scope.get("classes") or [] if c]
            return [{"scope": DANGER_SCOPE, "value": ",".join(keys)}] if keys else []
        if card.get("kind") == "send" and card.get("channel") == "app":
            # 手机 App 里的发送 / 删除：这件事里同类的 / 这个 App 的这类 / 所有 App 的这类（_app_plan）；付款不走这里
            if not scope.get("recipient") or scope.get("risk") not in ("outbound", "destructive"):
                return []
            return [{"scope": "batch", "value": scope["risk"]}, {"scope": "app", "value": card.get("recipient_display") or card.get("recipient") or ""},
                    {"scope": "kind", "value": scope["risk"]}]
        if card.get("kind") != "send" or tool in EVERY_TIME or card.get("channel") == "app":
            return []
        out = []
        ch = scope.get("channel")
        if ch == "web":
            if scope.get("domain"):
                out.append({"scope": "domain", "value": card.get("recipient") or scope["domain"]})
            return out
        if scope.get("connector"):
            return [{"scope": "connector", "value": scope["connector"]}]
        if scope.get("recipient"):
            out.append({"scope": "recipient", "value": card.get("recipient_display") or norm_recipient(scope["recipient"])})
        if ch:
            out.append({"scope": "channel", "value": ch})
        elif not out and scope.get("domain"):
            out.append({"scope": "domain", "value": scope["domain"]})
        return out

    def for_session(self, session_id: str, limit: int = 50) -> list[dict]:
        """会话里的审批卡：待批 + 最近 limit 条已决定（不含自动放行的审计记录），按时间正序。
        主要聊天另含来源是定时任务 / 点子 / 动态 / 主动提醒的卡（这些结果本来就回主聊天）。"""
        where = "session_id=?" + (f" OR origin IN ({','.join(repr(o) for o in origins.MAIN_CARD_ORIGINS)})" if session_id == "main" else "")
        pend = self.db.all(f"SELECT * FROM approvals WHERE audit=0 AND status='pending' AND ({where}) ORDER BY created_at", (session_id,))
        # 用户删掉的不列；「最近 limit 条」先按全部数再剔除，删一张不会把更早的旧卡顶回窗口里
        done = [r for r in self.db.all(f"SELECT * FROM approvals WHERE audit=0 AND status!='pending' AND ({where}) ORDER BY created_at DESC LIMIT ?",
                                       (session_id, limit)) if not r.get("deleted_at")]
        return sorted(pend + done, key=lambda r: r["created_at"])

    def delete_card(self, approval_id: str) -> dict:
        """删聊天里一张已结束的审批卡（approvals.delete）：已批准 / 已拒绝 / 已作废 / 已过期都行；还在等批准的（含定时任务留成「待你批准」的）不行，抛 NotDeletable。
        只是不再列出：行留着（审批历史、授权来源、停止汇报、多端对账都按 id 读它，留着也让别处「补一张卡」的逻辑认得它已存在，不会把卡写回来）；
        补推表里这张卡的 approval.* 事件删掉，断线重连不会把它送回端上；发 approval.deleted 让别的端拿掉。重复删返回 ok（幂等）。
        不存在 / 自动放行的审计行（本来就不出卡）KeyError。"""
        row = self.db.one("SELECT approval_id, status, session_id, audit, deleted_at FROM approvals WHERE approval_id=?", (approval_id,))
        if not row or row.get("audit"):
            raise KeyError(f"没有这张审批卡：{approval_id}")
        if row["status"] == "pending":
            raise NotDeletable(row["status"])
        if not row.get("deleted_at"):
            with self.db.write() as c:
                c.execute("UPDATE approvals SET deleted_at=? WHERE approval_id=? AND status!='pending'", (now(), approval_id))
                self.bus.drop(types=(APPROVAL_REQUESTED, APPROVAL_DECIDED, APPROVAL_LATER), json_paths=("$.approval_id",), json_value=approval_id, c=c)
            self.bus.emit(APPROVAL_DELETED, {"approval_id": approval_id, "session_id": row.get("session_id")})
        return {"ok": True}

    def list(self, status: str | None = "pending", limit: int = 50) -> list[dict]:
        if status:
            return self.db.all("SELECT * FROM approvals WHERE status=? ORDER BY created_at DESC LIMIT ?", (status, limit))
        return self.db.all("SELECT * FROM approvals ORDER BY created_at DESC LIMIT ?", (limit,))
