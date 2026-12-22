# 站外通知的统一判定：手机通知栏、Mac / Windows 系统通知，以及任何往 Familiar 外面推的消息，推不推由 Core 定，端上只照做。
# 规则在 policies/push.toml（三类：blocked 卡在你身上 / asked 你要的提醒 / urgent 要紧的主动消息；其余只在站内），设置页可改。
# EventBus.emit 发 bot_message / approval.requested / security.notice 前调 stamp()，给 payload 盖 push = {"cls", "alert", "key"} 或 None；
# 端上：push 为 None 不弹系统通知；有值时照弹，只有 Familiar 此刻在前台才再压掉（这一点只有端上知道）。alert 恒为 true（两条通知之间不设最小间隔，字段留给旧端）。
# 响到什么程度按 cls：blocked 审批级（横幅 + 声音）、asked 提醒级，来源只决定标题。
# 盖戳时不记账：端上真弹出来了调 push.shown {key, cls, alert} 才记一行 push_log（去重、重放都读它），没弹的（离线、前台压掉）不占去重。
# 安静时段只管这里（用户 11-12）：消息、卡片照常进对话，只是这段时间不往外推；时段里没推的记在 kv，时段过了最多补一条（catch_up）。
# 说明：docs/design/push.md。
from __future__ import annotations

import hashlib
import json
import logging
import shutil
import tomllib
from typing import TYPE_CHECKING, Any, Callable

from ..base import design
from ..store.db import now
from ..base.rpc_base import Route


if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.push")
DOMAIN = "push"
REL = f"policies/{DOMAIN}.toml"
CLASSES = ("blocked", "asked", "urgent")
SETTINGS_UPDATED = "push.settings.updated"
SECURITY = "security"  # 登录安全通知（新设备加入 / 设备被移除 …，auth_security.py）：系统通知、不经模型，不受推送档位和安静时段限制
STAMPED = ("bot_message", "approval.requested", "security.notice")
# 设置页的三档 → 推哪几类
LEVELS = {"all": ["blocked", "asked", "urgent"], "blocked": ["blocked"], "off": []}
HEADER = "# 本文件由设置页写入；手调的键会保留，注释不保留。说明：docs/design/push.md\n"
_SCHEMA = ("CREATE TABLE IF NOT EXISTS push_log (ts REAL NOT NULL, key TEXT NOT NULL, cls TEXT NOT NULL, alert INTEGER NOT NULL,"
           " event TEXT NOT NULL DEFAULT '', session_id TEXT NOT NULL DEFAULT '', ref TEXT NOT NULL DEFAULT '')")
_ready: set[int] = set()


def pol() -> design.Policy:
    return design.policy(DOMAIN)


def _classes(key: str, default: list[str]) -> list[str]:
    v = pol().get(key, default)
    return [c for c in v if c in CLASSES] if isinstance(v, list) else list(default)


def classes() -> list[str]:
    return _classes("classes", list(CLASSES))


def level_of(cs: list[str]) -> str:
    s = set(cs)
    return next((k for k, v in LEVELS.items() if set(v) == s), "custom")


def settings(app: "App") -> dict:
    """设置页要的三样：推哪几类（classes）、对应哪一档（level，custom = 手调的组合）、哪几类不进系统通知（quiet_classes）。
    不再给 levels：三档的名字和文案由端上各自写（web NotifyAppearance 的 PUSH_LEVELS、Android 的同名三选一），
    Core 的键表只是判定用的常量（level_of），端上一次没读过它（0.6.1 契约清扫删掉）。"""
    cs = classes()
    return {"classes": cs, "level": level_of(cs), "quiet_classes": _classes("quiet_classes", QUIET_DEFAULT)}


# ---------- 分类 ----------
# ---------- 「做完告诉我」记在派出去的那件事上 ----------
# 用户说「做完告诉我」的那一轮：派出去的手机任务 / 子 agent / 浏览器任务 / 持续推进各记一行（ref = phone:<run_id> / sub:<agent_id> / loop:<goal_id>），
# 那件事交回、没做成或被停时推一次（asked），推过记 told_at。这一轮没派东西、当场答完的，推这轮的回复。
_TELL_SCHEMA = ("CREATE TABLE IF NOT EXISTS tell_requests (ref TEXT PRIMARY KEY, session_id TEXT NOT NULL DEFAULT '',"
                " message_id TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL, told_at REAL)")


def _tell_ready(app: "App") -> None:
    _db_ready(app)
    app.db.ensure(_TELL_SCHEMA)


def want_tell(app: "App", ctx, ref: str) -> bool:
    """派出去的地方调：这一轮用户说了「做完告诉我」就把这件事记上。返回记没记。"""
    turn = getattr(ctx, "turn", None) or {}
    mid = turn.get("tell_me")
    if not mid or not ref:
        return False
    ask_tell(app, ref, str(getattr(ctx, "session_id", "") or ""), str(mid))
    turn["tell_taken"] = True
    turn.setdefault("tell_refs", []).append(ref)  # 这一轮里就做完了的（phone.use 等到了结果）：回合末随回复推
    return True


def ask_tell(app: "App", ref: str, sid: str, mid: str) -> None:
    _tell_ready(app)
    with app.db.write() as c:
        c.execute("INSERT INTO tell_requests(ref,session_id,message_id,created_at,told_at) VALUES(?,?,?,?,NULL)"
                  " ON CONFLICT(ref) DO UPDATE SET session_id=excluded.session_id, message_id=excluded.message_id, created_at=excluded.created_at, told_at=NULL",
                  (ref, sid, mid, now()))


def take_tell(app: "App", refs: list[str]) -> str | None:
    """这几件交回的事里有用户要过「做完告诉我」、还没推过的：记成已推，返回其中一个 ref（做去重键）；没有返回 None。"""
    refs = [r for r in refs if r]
    if not refs:
        return None
    _tell_ready(app)
    q = ",".join("?" * len(refs))
    rows = app.db.all(f"SELECT ref FROM tell_requests WHERE told_at IS NULL AND ref IN ({q})", tuple(refs))
    if not rows:
        return None
    with app.db.write() as c:
        c.executemany("UPDATE tell_requests SET told_at=? WHERE ref=?", [(now(), r["ref"]) for r in rows])
    return rows[0]["ref"]


def tell_kw(ref: str | None, failed: bool = False, text: str = "") -> dict:
    """emit_bot_message 的附加参数：有 ref 就按「你要的提醒」推；没做成的通知正文以「没做成：」开头。"""
    if not ref:
        return {}
    out = {"push_cls": "asked", "push_key": f"tell:{ref}"}
    if failed and text:
        out["notify_text"] = "没做成：" + text.strip()
    return out


def classify(app: "App", type_: str, p: dict) -> tuple[str, str] | None:
    """(类, 去重键)；None = 只在站内。"""
    if type_ == "approval.requested":
        if p.get("auto") or (p.get("status") or "pending") != "pending" or not p.get("approval_id"):
            return None
        return "blocked", f"apr:{p['approval_id']}"
    if type_ == "security.notice":
        return (SECURITY, f"sec:{p['event_id']}") if p.get("event_id") else None
    if type_ != "bot_message":
        return None
    mid = str(p.get("message_id") or "")
    explicit = p.get("push_cls")
    if explicit in CLASSES:  # 发的地方已经知道是哪类（接管浏览器、手机要你亲手做 / 要你选、重复的定时提醒）
        return explicit, f"{explicit}:{p.get('push_key') or mid}"
    if p.get("notify_kind") == "reminder":
        return "asked", f"msg:{mid}"
    src = p.get("source")
    if src == "proactive":
        cats = pol().get("asked_categories", [])
        if isinstance(cats, list) and p.get("category") in cats:  # 设计目录里指定直接算「你要的提醒」的类别：同一句话只推一次
            return "asked", "promise:" + hashlib.sha1(str(p.get("notify_body") or p.get("preview") or mid).encode()).hexdigest()[:16]
        # 要紧的不看 route：route=in_app 只说明他几分钟内在某台设备上说过话，前台压不压由各端自己判断（N-3）
        if p.get("priority") == "urgent" or p.get("weight") == "urgent":
            return "urgent", f"msg:{mid}"
        if p.get("category") == "proactive_card" and p.get("priority") == "high":  # 出口卡：有时效 = 判断交的 weight 是 urgent
            return "urgent", f"msg:{mid}"
        return None
    return None


# ---------- 通知的结构化内容（M30 / M59）：句子在 Core 拼好，端上只显示 ----------
SEND_ACTIONS = {"email": "send_email", "sms": "send_sms", "call": "send_call", "web": "send_web", "app": "send_app", "local_net": "send_local_net"}
TOOL_ACTIONS = {"send_message": "send_message", "message.send": "send_message", "pam.exec": "exec", "exec": "exec", "web_fetch": "web_fetch",
                "browser.submit": "browser_submit", "browser.files": "browser_upload", "device.invoke": "phone_send", "checkout.submit": "checkout"}
DETAIL_MAX = 200
ATTACH_MAX = 5


def _rule_scope_text(t: Any, kind: str, value: str) -> str:
    """规则的范围说人话（与端上 RuleCard / RecoveryPanel 的同一套口径）：recipient / channel / domain / connector_all_actions / danger_class。"""
    if kind == "recipient":
        return t("approval.notify.rule.recipient", value=value)
    if kind == "channel":
        return t("approval.notify.rule.channel_all", value=t(f"approval.notify.action.send_{value}") if value in
                 ("email", "sms", "call", "web", "app", "local_net", "message") else value)
    if kind == "domain":
        return t("approval.notify.rule.domain", value=value)
    if kind == "connector_all_actions":
        return t("approval.notify.rule.connector", value=value)
    if kind == "danger_class":
        return t("approval.notify.rule.danger_class", value=value)
    return value or t("approval.notify.rule.scope_all")


def approval_notify(p: dict, lang: str = "zh") -> dict:
    """approval.requested 的 notify：{action, action_text, title, details, body, open_only}，句子由 Core 按界面语言拼好，端上只显示 title / body。
    action：枚举（payment / module_on / module_off / danger / send_email / send_sms / send_call / send_web / send_app / send_local_net / send_message / exec / web_fetch /
    browser_submit / browser_upload / phone_send / checkout / other），端上只用来选图标 / 分类，不再拼句；action_text：动作的一句话（「付款」「发邮件」「打开「日记」」）；
    title：通知标题（「需要你批准：付款」）；details：[{field 枚举, label 界面上的字段名, value, line}]，line 是「字段名：值」一行（party 的 label 是卡上的字段名，来自 Core / 模型；
    module 是模块卡上的模块名，不单独成行）；body：通知正文，按 details 逐行再加付款 / 危险命令要点开核对的一行，没有任何内容写「点开查看详情」；
    open_only：卡上内容要点开看完整再批（付款 / 危险命令）。金额取卡上的 `amount_text`（pay_card.money 算的带币种格式，sentinel.view 出卡时并进来）。"""
    from ..base import locale
    from ..chat.presentations import notify_line

    t = lambda key, **kw: locale.t(key, lang, **kw)  # noqa: E731
    c = p.get("card") if isinstance(p.get("card"), dict) else {}
    kind = c.get("kind")
    pay = p.get("payment") is True or kind == "payment"
    name = str(c.get("name") or "")
    if pay:
        action = "payment"
    elif kind == "module":
        action = "module_on" if c.get("on") else "module_off"
    elif kind == "danger":
        action = "danger"
    elif kind == "send":
        action = SEND_ACTIONS.get(str(c.get("channel") or ""), "send_message")
    else:
        action = TOOL_ACTIONS.get(str(p.get("tool") or ""), "other")
    rule = c.get("rule") if isinstance(c.get("rule"), dict) else None  # 规则确认卡：通知上说清「记下什么、范围多大」，不按发送卡说
    if rule and str(rule.get("effect") or "") in ("allow", "deny"):
        what = str(rule.get("what") or c.get("subject") or "")
        scope_kind, scope_value = str(rule.get("scope_kind") or ""), str(rule.get("scope_value") or "")
        key = "approval.notify.rule_allow" if rule["effect"] == "allow" else "approval.notify.rule_deny"
        title = t(key, what=what[:DETAIL_MAX])
        body = t("approval.notify.rule_scope", scope=_rule_scope_text(t, scope_kind, scope_value))
        return {"action": "other", "action_text": title, "title": title,
                "details": [{"field": "rule", "label": t("approval.notify.rule_scope", scope=""),
                             "value": what, "line": body}],
                "body": "\n".join([body, t("approval.notify.rule_review")]), "open_only": True}
    out: list[dict] = []

    def add(field: str, v: Any) -> None:
        text = notify_line(str(v), DETAIL_MAX, first_sentence=False) if v not in (None, "") else ""
        if text:
            label = t(f"approval.notify.field.{field}")
            out.append({"field": field, "label": label, "value": text, "line": t("approval.notify.line", label=label, value=text)})

    if kind == "module":
        add("module", name)
    elif kind == "danger":
        add("device", c.get("device_display"))
        add("command", str(c.get("command") or "").split("\n")[0])
    elif kind == "send" and c.get("headline"):  # Core 写好标题的确认卡（定时任务）：通知上就是这一句，不列「收件人：Familiar」和整段正文
        add("body", c["headline"])
    elif kind == "send" and c.get("channel") == "app":
        add("app", c.get("recipient_display") or c.get("recipient"))
        add("intent", c.get("intent"))
        add("content", c.get("body"))
    elif kind == "send" and c.get("channel") == "local_net":
        add("address", c.get("recipient_display") or c.get("recipient"))
        add("command", c.get("body"))
    elif kind == "send":
        add("site" if c.get("channel") == "web" else "recipient", c.get("recipient_display") or c.get("recipient"))
        for f in c.get("parties") or []:
            if isinstance(f, dict) and f.get("value"):
                label, value = str(f.get("label") or ""), notify_line(str(f["value"]), DETAIL_MAX, first_sentence=False)
                if label and value:
                    out.append({"field": "party", "label": label, "value": {"label": label, "value": value}, "line": t("approval.notify.line", label=label, value=value)})
        add("subject", c.get("subject"))
        add("body", c.get("edited_body") or c.get("body"))
        add("attachments", t("approval.notify.join").join(str(a.get("name")) for a in c.get("attachments") or [] if isinstance(a, dict) and a.get("name")))
    elif kind == "payment":
        add("merchant", c.get("merchant") or c.get("domain"))
        add("amount", c.get("amount_text"))  # 带币种的金额文字由付款卡的展示字段给（pay_card.display，sentinel.view 并进卡里）
        add("summary", c.get("summary"))
    # 点开看完整再批：付款 / 危险命令 / 开关功能的确认卡，以及发送卡通知上列不全的（任一项超过 DETAIL_MAX 字，或附件多于 ATTACH_MAX 个）
    incomplete = False
    if kind == "send":
        raw = [c.get("recipient_display") or c.get("recipient"), c.get("subject"), c.get("edited_body") or c.get("body"), c.get("intent")] + [
            f.get("value") for f in c.get("parties") or [] if isinstance(f, dict)]
        names = [a for a in c.get("attachments") or [] if isinstance(a, dict) and str(a.get("name") or "").strip()]
        incomplete = bool(c.get("headline")) or any(len(str(v)) > DETAIL_MAX for v in raw if v) or len(names) > ATTACH_MAX
    open_only = pay or kind in ("danger", "module") or incomplete
    lines = ([t("approval.notify.pay_review")] if pay else []) + [d["line"] for d in out if d["field"] != "module"] + ([t("approval.notify.danger_review")] if kind == "danger" else [])
    action_text = str(c.get("category") or "") if kind == "send" and c.get("headline") and c.get("category") else t(f"approval.notify.action.{action}", name=name)
    return {"action": action, "action_text": action_text, "title": t("approval.notify.title", action=action_text), "details": out,
            "body": "\n".join(lines) or t("approval.notify.empty"), "open_only": open_only}


def bot_notify(p: dict) -> dict:
    """bot_message 缺 notify_body 时（定时提醒、catch_up 等不经 emit_bot_message 的出口）从 preview 补一份清理过的：端上不再自己去 markdown / 内部 id。"""
    from ..chat.presentations import notify_body, notify_kind, notify_line

    out: dict = {}
    if not p.get("notify_body"):
        text = notify_line(str(p.get("preview") or ""), 100, first_sentence=False)
        body = notify_body(notify_kind(p.get("source"), p.get("notify_kind")), str(text or ""), str(p.get("preview") or ""))
        if body:
            out["notify_body"] = body
    return out


# ---------- 判定 ----------
def _db_ready(app: "App") -> None:
    if id(app.db) in _ready:
        return
    app.db.ensure([_SCHEMA, "CREATE INDEX IF NOT EXISTS ix_push_log_key ON push_log(key)"])
    _ready.add(id(app.db))


def _quiet(app: "App") -> bool:
    from . import proactive_settings as ps

    try:
        return ps.in_quiet(ps.now_local(app))  # 和主动链路同一个钟（pam.base.clock）；冻结时钟时安静时段也按冻结那一刻判
    except Exception:  # noqa: BLE001  测试替身没有 tasks / 时区：按不在安静时段
        return False


QUIET_DEFAULT = ["blocked"]  # 安静时段只推卡在他身上的事；他要的提醒（asked）同样守安静时段（N-05，用户裁决），时段过了由 catch_up 补一条


def decide(app: "App", cls: str, key: str, *, event: str = "", session_id: str = "", ref: str = "", record: bool = True) -> dict | None:
    """这条推不推、响不响。record=True 当场记进 push_log（Core 直接让设备弹的 device.notify）；端上弹的由 push.shown 记。"""
    if cls != SECURITY and cls not in classes():
        return None
    if cls != SECURITY and _quiet(app) and cls not in _classes("quiet_classes", QUIET_DEFAULT):
        return None
    _db_ready(app)
    t = now()
    if app.db.one("SELECT 1 AS x FROM push_log WHERE key=? AND ts>=? LIMIT 1", (key, t - float(pol().get("dedupe_hours", 24)) * 3600)):
        return None
    alert = True  # 两条通知之间不设最小间隔（用户 11-12）：该推的每条都照常响；字段留着，旧端照读
    if record:
        _log(app, t, key, cls, alert, event, session_id, ref)
    return {"cls": cls, "alert": alert, "key": key}


def _log(app: "App", t: float, key: str, cls: str, alert: bool, event: str, session_id: str, ref: str) -> None:
    with app.db.write() as c:
        c.execute("INSERT INTO push_log(ts,key,cls,alert,event,session_id,ref) VALUES(?,?,?,?,?,?,?)",
                  (t, key, cls, int(alert), event, session_id, ref))


def shown(app: "App", p: dict) -> dict:
    """端上真弹出了一条（rpc push.shown）：记进 push_log。同一件事几台设备都弹了只记第一次；不认识的类不记。"""
    key, cls = str(p.get("key") or ""), str(p.get("cls") or "")
    if not key or (cls not in CLASSES and cls != SECURITY):
        return {"recorded": False}
    _db_ready(app)
    t = now()
    if app.db.one("SELECT 1 AS x FROM push_log WHERE key=? AND ts>=? LIMIT 1", (key, t - float(pol().get("dedupe_hours", 24)) * 3600)):
        return {"recorded": False}
    _log(app, t, key, cls, bool(p.get("alert", True)), str(p.get("event") or ""), str(p.get("session_id") or ""), str(p.get("ref") or ""))
    return {"recorded": True}


MISSED = "push.quiet_missed"  # kv：安静时段里本来会推、没推的那几条消息（最多留 20 条）


def _missed(app: "App", c: tuple[str, str], p: dict) -> None:
    """安静时段里这条消息本来会推：记一笔，时段过了由 catch_up 最多补一条通知。消息本身已经在对话里。"""
    if c[0] not in classes() or c[0] in _classes("quiet_classes", QUIET_DEFAULT) or not p.get("message_id") or not _quiet(app):
        return
    try:
        rows = json.loads(app.db.kv_get(MISSED) or "[]")
    except ValueError:
        rows = []
    if any(r.get("key") == c[1] for r in rows):
        return
    rows.append({"cls": c[0], "key": c[1], "session_id": p.get("session_id"), "message_id": p["message_id"], "title": p.get("title") or "",
                 "notify_title": p.get("notify_title") or "", "notify_body": p.get("notify_body") or p.get("preview") or "", "at": now()})
    app.db.kv_set(MISSED, json.dumps(rows[-20:], ensure_ascii=False))


def catch_up(app: "App") -> bool:
    """安静时段过了：时段里没往外推的那几条最多补一条通知——只有一条就是它自己，几条合成一句，点开落到最新那条。
    这期间他在 App 里说过话（已经看到了）就不补。返回补没补。"""
    from ..store.events import BOT_MESSAGE

    raw = app.db.kv_get(MISSED)
    if not raw or _quiet(app):
        return False
    app.db.kv_set(MISSED, None)
    try:
        rows = [r for r in json.loads(raw) if isinstance(r, dict) and r.get("message_id")]
    except ValueError:
        rows = []
    if not rows or app.db.one("SELECT 1 AS x FROM messages WHERE role='user' AND created_at>? AND (meta NOT LIKE '%\"hidden\": true%' AND meta NOT LIKE '%\"hidden\":true%') LIMIT 1", (min(r["at"] for r in rows),)):
        return False
    last, n = rows[-1], len(rows)
    en = getattr(app.cfg, "language", "zh") == "en"
    text = last["notify_body"] if n == 1 else (f"{n} things came up while you were resting. I left them in the chat." if en else f"你休息的时候有 {n} 件要紧的事，我放在对话里了。")
    app.bus.emit(BOT_MESSAGE, {"session_id": last["session_id"], "message_id": last["message_id"], "title": last["title"], "preview": text, "notify_body": text,
                               **({"notify_title": last["notify_title"]} if n == 1 and last["notify_title"] else {}), "job_id": None, "run_id": None,
                               "source": "proactive", "push_cls": last["cls"], "push_key": f"quiet:{last['key']}"})
    return True


def stamp(app: "App") -> Callable[[str, dict], dict]:
    """EventBus.stamp：只管 STAMPED 里的事件；已经带 push 的（重发、测试）不再判。判定出错按只在站内，不挡事件本身。"""
    def fn(type_: str, payload: dict) -> dict:
        if type_ not in STAMPED or "push" in payload:
            return payload
        try:
            c = classify(app, type_, payload)
            d = decide(app, c[0], c[1], event=type_, record=False) if c else None
            if c and d is None and type_ == "bot_message":
                _missed(app, c, payload)
        except Exception:
            log.exception("站外通知判定失败（%s），这条只在站内", type_)
            d = None
        out = {k: v for k, v in payload.items() if k not in ("push_cls", "push_key")}
        out["push"] = d
        try:  # 结构化的通知内容（M30）：端上照字段显示；出错只是不带，不挡事件
            if type_ == "approval.requested" and "notify" not in out:
                from ..base import locale as locale_

                out["notify"] = approval_notify(out, locale_.effective(app))
            elif type_ == "bot_message":
                out.update(bot_notify(out))
        except Exception:
            log.exception("通知内容整理失败（%s），照原样发", type_)
        return out
    return fn


def device_notify(app: "App", ctx) -> dict | None:
    """模型调 device.invoke(command=notify) 在设备上弹通知：用户这轮亲口要的、用户自建的定时任务里的算「你要的提醒」，其余后台来源不推。"""
    from . import proactive_settings as ps
    from ..tools import source_ok

    if source_ok(ctx) or ps.user_task(app, ctx):
        return decide(app, "asked", f"notify:{getattr(ctx, 'session_id', '')}:{now():.0f}", event="device.notify",
                      session_id=str(getattr(ctx, "session_id", "") or ""))
    return None


def skip_reason(app: "App") -> str:
    if getattr(app.cfg, "language", "zh") == "en":
        return ("System notifications only go out for things waiting on the user, reminders they asked for, and urgent news;"
                " this one stays in the chat. Say it in your reply instead")
    return "系统通知只推卡在用户身上的事、他要的提醒和要紧的消息，这条只在站内；直接在回复里说"


# ---------- 设置 ----------
def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, list):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


def update(app: "App", patch: dict) -> dict:
    """{"level": all|blocked|off} 或 {"classes": [...]}：写进覆盖文件（手调的其他键保留），发 push.settings.updated。"""
    en = getattr(app.cfg, "language", "zh") == "en"
    if "level" in patch:
        if patch["level"] not in LEVELS:
            raise ValueError("Unknown option" if en else "没有这一档")
        cs = LEVELS[patch["level"]]
    elif "classes" in patch:
        cs = patch["classes"]
        if not isinstance(cs, list) or any(c not in CLASSES for c in cs):
            raise ValueError("Unknown notification type" if en else "没有这类通知")
        cs = [c for c in CLASSES if c in cs]
    else:
        return settings(app)
    dd = design.design_dir()
    if dd is None:
        raise ValueError("没有配置 design 目录，设置写不进去 / no design directory configured")
    p = dd / REL
    cur: dict = {}
    if p.exists():
        shutil.copyfile(p, p.with_name(p.name + ".bak"))
        try:
            cur = tomllib.loads(p.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
            log.warning("覆盖文件读不了，按空文件改写（原文件在 .bak）：%s（%s）", p, e)
    cur["classes"] = cs
    # 写完当场让缓存失效：下面的 settings() 和发出去的事件读到的是新值
    design.write_override(REL, HEADER + "\n".join(f"{k} = {_toml_value(v)}" for k, v in cur.items() if not isinstance(v, dict)) + "\n")
    out = settings(app)
    app.bus.emit(SETTINGS_UPDATED, out)
    return out


def routes(app) -> "list[Route]":

    async def get(p, conn):
        return settings(app)

    async def upd(p, conn):
        p = p or {}
        return update(app, {k: p[k] for k in ("level", "classes") if k in p})  # 逐键取：契约导出静态看得见

    async def did_show(p, conn):
        return shown(app, p or {})

    return [
        Route("push.settings", get, owner="U19-proactive", kind="read"),
        Route("push.settings.update", upd, owner="U19-proactive", kind="write"),
        Route("push.shown", did_show, owner="U19-proactive", kind="write")]
