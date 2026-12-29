# 停止后在途汇报（MVP E13，C1'-5）：用户 /stop、停止键、chat.cancel 停下一轮时，代码按这一轮实际发生的有后果动作写一段如实汇报，不经模型。
# 来源三处：exec_tool 记下的本轮有后果动作（对外发送、付款、删除、设备命令，ctx.turn["actions"]）、本轮新增的 outbox 行（草稿、消息频道送审）、
# 停止时还在等决定、由 agent._expire_turn_approvals 收掉（记 timed_out）的审批卡。已完成的写已完成且不能撤回；停止时正在执行的写已发出、无法撤回；没走到执行的写没有执行。
# 0.3.9.1 起另加「做到哪了」（bugs-0.3.9 A3）：这一轮已经跑完的工具步骤逐条列出、停下时在途的那一步、清单里还没做的项，同样按记录拼、不经模型；
# 只查了几步资料就被停下的任务（没有对外动作）也有这条说明。一步都没做完的不写。
# 用法：e = stop_report.begin(ctx, cname, args, approval)（None = 不是有后果动作）；stop_report.gated(e, gate)；stop_report.finished(e, status, result)；
#       text = stop_report.build(app, sid, ctx, voided, lang, calls=本轮已完成的工具调用, todo=清单未完成项, read_only=按工具名判断是不是只读的函数)
#       （None = 这一轮没有可汇报的动作，也没有做完的步骤）；stop_report.note(lang) = 写给模型的隐藏说明（这个请求已取消，不要自己接着做）；
#       rows = stop_report.stale_stopped(rows, 本轮输入 id) = 发给模型前去掉更早的被停止整轮（只留给紧接着的下一轮）。
from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any, Callable

from ..base import locale as i18n, steplabel
from ..base.tail import turn_steered
from .approval_card import card_of

if TYPE_CHECKING:
    from ..app import App
    from ..base.tool_api import ToolContext

DELETE = re.compile(r"^(delete|remove|forget|trash|purge|unlink|erase)")
DEVICE_READS = ("get", "list", "search", "read", "describe", "state", "status", "query")
KINDS = ("send", "payment", "delete", "device")

STRINGS: dict[str, dict[str, str]] = {
    "head": {"zh": "已停止。这一轮涉及的对外动作：", "en": "Stopped. Here is what happened with outward actions in this turn:"},
    "what.send": {"zh": "发给 {who} 的{ch}{subject}", "en": "the {ch} to {who}{subject}"},
    "what.payment": {"zh": "向 {who} 付款{amount}", "en": "the payment to {who}{amount}"},
    "what.delete": {"zh": "删除{target}（{tool}）", "en": "deleting {target} ({tool})"},
    "what.device": {"zh": "设备命令 {cmd}", "en": "the device command {cmd}"},
    "ch.email": {"zh": "邮件", "en": "email"}, "ch.sms": {"zh": "短信", "en": "text message"},
    "ch.message": {"zh": "消息", "en": "message"}, "ch.call": {"zh": "电话", "en": "call"},
    "ch.web": {"zh": "网页提交", "en": "web submission"}, "ch.channel": {"zh": "频道消息", "en": "channel message"},
    "done.send": {"zh": "已发送，无法撤回", "en": "sent; it can't be recalled"},
    "done.payment": {"zh": "已付款，无法撤回", "en": "paid; it can't be undone"},
    "done.delete": {"zh": "已删除", "en": "deleted"},
    "done.device": {"zh": "已执行", "en": "done"},
    "submitted": {"zh": "已交给渠道（对方不回报是否送达），无法撤回", "en": "handed to the channel (it doesn't confirm delivery); it can't be recalled"},
    "running": {"zh": "停止时已经发出、还没收到结果，可能已经完成，无法撤回", "en": "already under way when you stopped; it may have gone through and can't be recalled"},
    "cancelled": {"zh": "已取消，没有执行", "en": "cancelled; not done"},
    "voided": {"zh": "审批卡已作废，没有执行", "en": "the approval card was voided; not done"},
    "denied": {"zh": "你拒绝了，没有执行", "en": "you declined; not done"},
    "held_unattended": {"zh": "后台缺少授权，没有执行", "en": "no standing approval for this background action, not done"},
    "timed_out": {"zh": "审批已过期，没有执行", "en": "the approval expired; not done"},
    "pending_later": {"zh": "这一步等你批准，还没做；卡片留着，你批准后会接着做", "en": "waiting for your OK, not done yet; the card stays and it continues once you approve"},
    "blocked": {"zh": "本轮同一对象已被拒绝或过期，没有再试", "en": "already declined or expired for the same target this turn; not retried"},
    "draft": {"zh": "只起草了，没有发送", "en": "drafted only; not sent"},
    "failed": {"zh": "没有成功{err}", "en": "failed{err}"},
    # 做到哪了（bugs-0.3.9 A3）
    "p.head": {"zh": "已停止。停下之前做了 {n} 步：", "en": "Stopped. Steps done before you stopped ({n}):"},
    "p.head0": {"zh": "已停止。", "en": "Stopped."},
    "p.more": {"zh": "- （更早的 {n} 步略）", "en": "- ({n} earlier steps omitted)"},
    "p.failed": {"zh": "（没成功）", "en": " (failed)"},
    "p.denied": {"zh": "（没获批，没有执行）", "en": " (not approved; not done)"},
    "p.running": {"zh": "停下时正在做：{x}（还没拿到结果）。", "en": "In progress when you stopped: {x} (no result yet)."},
    "p.todo": {"zh": "清单里还没做的：{x}。", "en": "Still open on the list: {x}."},
    "p.rest": {"zh": "后面的步骤没有继续做；要接着做，再跟我说一声。", "en": "Nothing after that was done. Tell me if you want me to pick it up again."},
    "p.outward": {"zh": "这一轮涉及的对外动作：", "en": "Outward actions in this turn:"},
    "k.phone": {"zh": "手机任务", "en": "phone task"},
    "k.browser": {"zh": "浏览器任务", "en": "browser task"},
    "p.stopped": {"zh": "已停：{k}「{x}」。", "en": "Stopped: {k} “{x}”."},
    "p.going": {"zh": "{k}「{x}」没有跟着停，还在做；要停它，在输入框上方「交办的事」里点它的停止。",
                "en": "The {k} “{x}” was not stopped and is still running; to stop it, tap Stop on it in “Delegated tasks” above the input."},
    "bg_going": {"zh": "后台还有 {n} 件在做，没有跟着停；要停哪件，在输入框上方「交办的事」里点它的停止。",
                 "en": "{n} delegated task(s) are still running and were not stopped; to stop one, tap Stop on it in “Delegated tasks” above the input."},
    "going_note": {"zh": "（派出去的{x}没有跟着停，还在做，它的结果回来时照常告诉用户；用户要停它就让他在「交办的事」里点停止，手机任务也可以用 phone.use stop。）",
                   "en": "(The task(s) {x} were not stopped and are still running; report their results when they come back. If the user wants "
                         "them stopped, point to Stop in “Delegated tasks”; a phone task can also be stopped with phone.use stop.)"},
    "stopped_note": {"zh": "（用户点停止时，这一轮派出去的{x}已经一起停了，不要说它们还在做。）",
                     "en": "(When the user pressed Stop, the {x} started in this turn were stopped along with it; don't say they are still running.)"},
    "s.web_search": {"zh": "搜索「{x}」", "en": "web search “{x}”"},
    "s.web_fetch": {"zh": "打开网页 {x}", "en": "open page {x}"},
    "s.file.read": {"zh": "读取文件 {x}", "en": "read file {x}"},
    "s.file.write": {"zh": "写入文件 {x}", "en": "write file {x}"},
    "s.file.edit": {"zh": "修改文件 {x}", "en": "edit file {x}"},
    "s.exec.run": {"zh": "运行命令 {x}", "en": "run command {x}"},
    "s.browser.browse": {"zh": "用浏览器操作：{x}", "en": "browser task: {x}"},
    "s.memory.search": {"zh": "查记忆「{x}」", "en": "memory search “{x}”"},
    "s.annual_report.generate": {"zh": "生成年终总结", "en": "generate the annual report"},
    "s.annual_report.usage": {"zh": "核对今年的 AI 用量", "en": "check this year's AI usage"},
    "s.annual_report.latest": {"zh": "查看已有年终总结", "en": "view the latest annual report"},
    "s.annual_report.reangle": {"zh": "调整年终总结视角", "en": "change the annual report angle"},
    "s.annual_report.restyle": {"zh": "调整年终总结样式", "en": "restyle the annual report"},
    "note": {"zh": "（运行时说明：用户在上面这个请求做到一半时按了停止，表示这件事不要了。不要自己接着做、不要补做完、不要当成欠他的事再提起；他再次明确提出时才重新做。"
                   "这条说明只管上面那一个请求：之后他发的新请求（哪怕和这件一样）是新的一轮，照常做完，按那一轮实际做到的说，不要说成「被打断了」。）",
             "en": "(Runtime note: the user pressed Stop while the request above was in progress, which means they no longer want it. Do not continue it, finish it later, "
                   "or bring it up as something you owe them; redo it only if they clearly ask again. This note covers only the request above: any new request "
                   "after it (even the same one) is a new turn; do it fully and report what that turn actually did, without calling it interrupted.)"},
    "card_note": {"zh": "（用户是在手机等审批时按的停止。{x}\n他接着问这是什么、为什么是这个时，照上面卡上读到的说清是哪一步、卡上是什么；"
                        "和他要的不一样就直说点错了，不要说成别的步骤。）",
                  "en": "(The user pressed Stop while the phone was waiting for approval. {x}\nIf they ask what that was, say which step it was and what the card "
                        "showed, as read above; if it isn't what they asked for, say plainly it went to the wrong place. Don't describe it as a different step.)"},
}
STEP_KEYS = ("query", "queries", "url", "path", "paths", "command", "task", "goal", "title", "name", "ref", "id")  # 步骤说明取的第一个有值的参数
STEP_SKIP = ("tool_search", "pam.nothing_to_do", "chat.react", "avatar.")  # 不算一步的工具（前缀）
MAX_STEPS = 8  # 汇报里最多列几步，更早的合成一行


def t(key: str, lang: str, **kw: Any) -> str:
    s = STRINGS[key].get(lang) or STRINGS[key]["zh"]
    return s.format(**kw) if kw else s


def kind_of(cname: str, approval: str, args: dict) -> str | None:
    """有后果动作的类别：付款 / 对外发送（要审批的）/ 删除 / 设备命令（读类除外）；其余返回 None。"""
    if approval == "payment":
        return "payment"
    if approval == "ask":
        return "send"
    if cname == "device.invoke":
        cmd = str((args or {}).get("command") or "")
        return None if not cmd or cmd.rsplit(".", 1)[-1] in DEVICE_READS else "device"
    if "." in cname and DELETE.match(cname.rsplit(".", 1)[-1]):
        return "delete"
    return None


def begin(ctx: "ToolContext", cname: str, args: dict, approval: str) -> dict | None:
    kind = kind_of(cname, approval, args)
    if kind is None:
        return None
    e = {"tool": cname, "kind": kind, "approval": approval, "args": args, "state": "gating", "call_id": ctx.turn.get("tool_call_id")}
    ctx.turn.setdefault("actions", []).append(e)
    return e


def gated(e: dict | None, decision: str, allowed: bool, approval_id: str | None) -> None:
    if e is None:
        return
    e["approval_id"] = approval_id
    if allowed:
        e["state"] = "running"
    else:
        e["state"] = {"timed_out": "timed_out", "deny_repeat": "blocked", "pending_later": "pending_later",
                      "user_spoke": "pending_later", "held_unattended": "held_unattended"}.get(decision, "denied")


def finished(e: dict | None, status: str, result: Any) -> None:
    if e is None:
        return
    r = result if isinstance(result, dict) else {}
    if str(r.get("error") or "").startswith("工具超时"):  # 工具被掐断时动作可能已经出去了，按在途算
        e["state"] = "running"
        return
    e["state"] = "failed" if status != "ok" else "done"  # status 已由 turn.outcome.failed 判过（exec_tool 唯一调用处），这里不再自己看 error
    e["result_status"] = str(r.get("status") or "")
    e["error"] = str(r.get("error") or "") if e["state"] == "failed" else ""
    if r.get("outbox_id"):
        e["outbox_id"] = str(r["outbox_id"])


def _what(tool: str, kind: str, approval: str, args: dict, lang: str) -> str:
    if kind == "delete":
        a = args or {}
        tgt = next((a[k] for k in ("path", "paths", "name", "title", "id", "ids", "item_id", "artifact_id") if a.get(k)), "")
        tgt = ", ".join(map(str, tgt)) if isinstance(tgt, list) else str(tgt)
        return t("what.delete", lang, target=(" " + tgt) if tgt else "", tool=tool)
    if kind == "device":
        return t("what.device", lang, cmd=str((args or {}).get("command") or ""))
    card = card_of(tool, args or {}, approval)
    if card.get("kind") == "payment":
        minor, amt = card.get("amount_minor"), card.get("amount")
        num = minor / 100 if isinstance(minor, (int, float)) else amt
        amount = f" {card.get('currency') or ''}{num}" if num not in (None, "") else ""
        return t("what.payment", lang, who=card.get("merchant") or card.get("domain") or "?", amount=amount)
    subject = card.get("subject") or ""
    return t("what.send", lang, who=card.get("recipient_display") or card.get("recipient") or "?", ch=_channel(str(card.get("channel")), lang),
             subject=((f" “{subject}”" if lang == "en" else f"「{subject}」") if subject else ""))


def _outcome(e: dict, lang: str) -> str:
    st = e["state"]
    if st == "done":
        rs = e.get("result_status")
        if rs == "draft":
            return t("draft", lang)
        if rs == "submitted":
            return t("submitted", lang)
        if rs == "queued":  # 工作流的「等确认」：运行行是 queued（带 approval_id），确认卡还在、没点运行就没开始
            return t("pending_later", lang)
        if rs in ("denied", "timed_out"):
            return t(rs, lang)
        return t("done." + e["kind"], lang)
    if st == "failed":
        err = (e.get("error") or "")[:80]
        return t("failed", lang, err=(f" ({err})" if lang == "en" else f"（{err}）") if err else "")
    if st == "gating":
        return t("voided", lang) if e.get("voided") else t("cancelled", lang)
    return t(st, lang)


def _outbox_outcome(status: str, lang: str) -> str | None:
    return {"draft": t("draft", lang), "sent": t("done.send", lang), "submitted": t("submitted", lang),
            "denied": t("denied", lang), "timed_out": t("timed_out", lang)}.get(status) or \
        (t("failed", lang, err="") if status == "failed" else None)


def _line(what: str, outcome: str, lang: str) -> str:
    return f"- {what}: {outcome}" if lang == "en" else f"- {what}：{outcome}"


def _channel(ch: str, lang: str) -> str:
    return t("ch." + ch, lang) if "ch." + ch in STRINGS else t("ch.message", lang)


def _named(items: list[tuple[str, str]], lang: str) -> str:
    return ("、" if lang != "en" else ", ").join((f"{t('k.' + k, lang)}「{x}」" if lang != "en" else f"{t('k.' + k, lang)} “{x}”") for k, x in items)


def note(lang: str, cards: list[str] | None = None, going: list[tuple[str, str]] | None = None, stopped: list[tuple[str, str]] | None = None) -> str:
    """cards：停下时手机正停在的审批卡（phone_use.stop_card_lines），写进说明，用户追问「这是什么」时模型照卡面答。
    going：没跟着停、还在做的手机 / 浏览器任务 [(种类, 标题)]（定时 / 主动发起的），模型别把它们说成停了；stopped：用户点停止时一起停掉的，别说成还在做。"""
    out = t("note", lang)
    if cards:
        out += "\n" + t("card_note", lang, x="\n".join(cards))
    if stopped:
        out += "\n" + t("stopped_note", lang, x=_named(stopped, lang))
    if going:
        out += "\n" + t("going_note", lang, x=_named(going, lang))
    return out


def stopped_lines(items: list[tuple[str, str]], lang: str) -> list[str]:
    """停止汇报里每件一起停掉的手机 / 浏览器任务一句：[(种类, 标题)]，种类 phone / browser。"""
    return [t("p.stopped", lang, k=t("k." + k, lang), x=x) for k, x in items]


def going_lines(items: list[tuple[str, str]], lang: str) -> list[str]:
    """停止汇报里每件还在做的手机 / 浏览器任务一句（定时 / 主动消息发起的，没跟着停）：[(种类, 标题)]。"""
    return [t("p.going", lang, k=t("k." + k, lang), x=x) for k, x in items]


def _meta(r: dict) -> dict:
    try:
        m = json.loads(r.get("meta") or "{}")
    except (TypeError, ValueError):
        return {}
    return m if isinstance(m, dict) else {}


def stale_stopped(rows: list[dict], current: str | None) -> list[dict]:
    """发给模型前去掉过了期的「被停止的一轮」：这条输入（meta.stopped）到下一条输入之前的所有行——半截步骤、工具结果、停止汇报、隐藏的停止说明。
    只有紧接着的下一轮（current 前面那一轮就是它，或它就是最后一轮）还留着，用户说「继续」时读得到；再往后的回合不再看见，
    免得照抄停止时的说法（0.3.9.1 冒烟 A5）。一轮的开头 = 可见的用户输入、带 origin 的隐藏输入（主动投递、交回回合）或压缩摘要；
    轮内插的隐藏行（运行时提醒、表情说明、补充指示、步骤间交回）不带 origin，不算；并进这一轮的用户消息（meta.steer）也不算。库里的行不动。"""
    metas = [_meta(r) for r in rows]
    starts = [i for i, (r, m) in enumerate(zip(rows, metas))
              if r["role"] == "user" and not turn_steered(m) and (not m.get("hidden") or m.get("origin") or m.get("compaction"))]  # 并进某一轮的话（meta.steer）不算新一轮的开头（M39）
    cur = next((i for i, r in enumerate(rows) if current and r["message_id"] == current), None)
    drop: set[int] = set()
    for k, i in enumerate(starts):
        if not metas[i].get("stopped"):
            continue
        end = starts[k + 1] if k + 1 < len(starts) else len(rows)
        if end == len(rows) or end == cur:
            continue
        # 停止说明 / 停止汇报写在这一轮最后；之后插进来的（定时任务结果等）不属于这一轮，留着
        last = max((j for j in range(i, end) if metas[j].get("runtime") == "stopped" or metas[j].get("stop_report")), default=end - 1)
        drop.update(range(i, last + 1))
    return [r for i, r in enumerate(rows) if i not in drop] if drop else rows


def _short_url(u: str, limit: int = 300) -> str:
    """网址不从中间截断加「…」：客户端会把省略号连进链接、点开是错的页面（bugs-0.3.9.2 N5）。太长就依次去掉查询串、路径，留下的仍是能打开的地址。"""
    if len(u) <= limit:
        return u
    base = re.split(r"[?#]", u, maxsplit=1)[0]
    return base if len(base) <= limit else (re.match(r"https?://[^/?#]+", u) or [u])[0]


def step_label(name: str, args: dict | None, content: str, lang: str, status: str = "ok") -> str:
    """一步工具调用的人话说明；content = 工具结果（web_fetch 的网址从里面取实际打开的 url）。"""
    a = args or {}
    x = next((a[k] for k in STEP_KEYS if a.get(k)), "")
    x = "、".join(map(str, x[:3])) if isinstance(x, (list, tuple)) else str(x)
    if name.startswith("web_fetch"):  # 写实际打开的网址：模型拼错、站点跳转过的，参数里的地址点开是错的
        m = re.search(r'"url":\s*"(https?://[^"]+)"', content or "")
        x = m.group(1) if m else x
    x = re.sub(r"\s+", " ", x).strip()
    if re.fullmatch(r"https?://\S+", x):
        x = _short_url(x)
    elif len(x) > 80:
        x = x[:79] + "…"
    key = "s.web_fetch" if name.startswith("web_fetch") else "s." + name
    if key in STRINGS and (x or name.startswith("annual_report.")):
        label = t(key, lang, x=x)
        mark = t("p.denied", lang) if status == "denied" else t("p.failed", lang) if status not in ("ok", "running") else ""
        return label + mark
    state = status if status in ("ok", "running", "denied", "cancelled", "error") else "error"
    label = steplabel.label(name, a, status=state, lang=lang)
    detail = next((a[k] for k in STEP_KEYS if k not in ("ref", "id") and a.get(k)), "")
    detail = "、".join(map(str, detail[:3])) if isinstance(detail, (list, tuple)) else str(detail)
    if len(detail) > 80:
        detail = detail[:79] + "…"
    return label + ((f" ({detail})" if lang == "en" else f"（{detail}）") if detail and detail not in label else "")


def progress(ctx: "ToolContext", calls: list[dict], todo: list[dict], read_only: Callable[[str], bool] | None, lang: str) -> list[str]:
    """做到哪了：已完成的步骤（对外动作另列，不在这里重复）、停下时在途的一步、清单里没做的项。一步都没做完、在途的又只是读取时返回空。"""
    outward = {e.get("call_id") for e in ctx.turn.get("actions") or []}
    done = [c for c in calls or [] if c.get("id") not in outward and not str(c.get("name") or "").startswith(STEP_SKIP)]
    run = ctx.turn.get("running_tool")
    if run and (run.get("id") in outward or str(run.get("name") or "").startswith(STEP_SKIP)):
        run = None
    if not done and (run is None or (read_only is not None and read_only(run["name"]))):
        return []
    lines = [t("p.head", lang, n=len(done))] if done else []
    if len(done) > MAX_STEPS:
        lines.append(t("p.more", lang, n=len(done) - MAX_STEPS))
    for c in done[-MAX_STEPS:]:
        lines.append("- " + step_label(c["name"], c.get("args"), c.get("content") or "", lang, str(c.get("status") or "error")))
    if run:
        lines.append(("" if done else t("p.head0", lang) + (" " if lang == "en" else "")) + t("p.running", lang, x=step_label(run["name"], run.get("args"), "", lang, "running")))  # 没有做完的步骤时由这行开头
    open_items = [str(i.get("text") or "").strip()[:60] for i in todo or [] if str(i.get("text") or "").strip()]
    if open_items:
        more = len(open_items) - 5
        lines.append(t("p.todo", lang, x=("; " if lang == "en" else "；").join(open_items[:5]) + (f" (+{more})" if more > 0 else "")))
    lines.append(t("p.rest", lang))
    return lines


def build(app: "App", sid: str, ctx: "ToolContext", voided: list[dict], lang: str | None = None, *, calls: list[dict] | None = None,
          todo: list[dict] | None = None, read_only: Callable[[str], bool] | None = None, cards: list[str] | None = None) -> str | None:
    """停止汇报正文：先写做到哪了（progress），再写停下时手机正停在的审批卡（cards，见 phone_use.stop_card_lines），
    最后写对外动作逐项的实际结果；都没有时返回 None。"""
    lang = lang or i18n.effective(app)
    prog = progress(ctx, calls or [], todo or [], read_only, lang)
    if cards:
        prog = (prog[:-1] + list(cards) + prog[-1:]) if prog else [t("p.head0", lang)] + list(cards)
    entries = list(ctx.turn.get("actions") or [])
    rest = list(voided)
    for e in entries:  # 停在等审批的动作：送审的卡就是被作废的那张（按工具名一一对上）
        if e["state"] != "gating":
            continue
        hit = next((r for r in rest if r["tool"] == e["tool"] or e["tool"].startswith(r["tool"] + ".")), None)
        if hit:
            e["voided"] = True
            rest.remove(hit)
    lines = [_line(_what(e["tool"], e["kind"], e["approval"], e["args"], lang), _outcome(e, lang), lang) for e in entries]
    seen = {e.get("outbox_id") for e in entries if e.get("outbox_id")}
    for r in app.db.all("SELECT * FROM outbox WHERE session_id=? AND created_at>=? ORDER BY created_at", (sid, ctx.turn.get("t0") or 0)):
        oc = _outbox_outcome(str(r.get("status") or ""), lang)
        if r["outbox_id"] in seen or oc is None:
            continue
        subject = r.get("subject") or ""
        what = t("what.send", lang, who=r.get("recipient") or "?", ch=_channel(str(r.get("channel") or "message"), lang),
                 subject=((f" “{subject}”" if lang == "en" else f"「{subject}」") if subject else ""))
        lines.append(_line(what, oc, lang))
    for r in rest:  # 不经 exec_tool 送审（浏览器任务提交 / 结账）又在本轮作废的卡
        payload = json.loads(r["payload"]) if r.get("payload") else {}
        appr = app.sentinel.approval_of(r["tool"])
        lines.append(_line(_what(r["tool"], "payment" if appr == "payment" else "send", appr, payload, lang), t("voided", lang), lang))
    if not prog:
        return t("head", lang) + "\n" + "\n".join(lines) if lines else None
    return "\n".join(prog + ([t("p.outward", lang)] + lines if lines else []))


def with_going(text: str | None, n: int, lang: str) -> str | None:
    """停止汇报末尾加一句「后台还有 n 件在做」（手机 / 浏览器任务已一起停，其余派出去的不连带）；这一轮没别的可汇报时单写「已停止。」加这句。n = 0 原样返回。"""
    if n <= 0:
        return text
    line = t("bg_going", lang, n=n)
    return f"{text}\n{line}" if text else f"{t('p.head0', lang)}{line}"
