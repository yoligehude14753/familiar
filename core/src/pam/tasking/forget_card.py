# 「忘掉 X」的预览卡（T-097，原型 R2 忘掉 732:1658 / C01–C15）：forget.plan 在聊天里调时出一张 kind="forget" 的卡，
# 三类预览（记忆条目 / 聊天原话 / 读到的材料，没有的类不显示）+「以后也不再记关于「X」的」+「忘掉」「不忘了」。
# 点「忘掉」走整主题遗忘（forget.topic，block=True：以后同主题不再收），结果写回卡：已忘掉（核对干净才说）/ 还有残留 / 失败可重试；
# 「不忘了」→ 没有忘；计划过期 → 已过期。另一台设备点过的，卡按 Core 的状态同步，不再给按钮。用户在聊天里回「好」再由模型调 forget.confirm 也走这里。
# 用法：forget_card.attach(app, sid, plan, queries)；forget_card.decide(app, pid, "forget"|"cancel", node_id)
from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING

from ..base import locale as i18n
from ..store.db import dumps, now
from ..mem.forget import PLAN_KV, pol

if TYPE_CHECKING:
    from ..app import App

KIND = "forget"
TOPIC_MAX = 40  # 卡上和「不再记的话题」里那句话题最长多少字
PREVIEW_MAX = 20
FINAL = ("forgotten", "residue", "cancelled", "expired")
# 读到的材料只说是什么、哪天，不显示正文（C03）
MATERIAL = [
    (("sms", "message"), "短信", "Text message"), (("mail", "email"), "邮件", "Email"), (("notif",), "通知", "Notification"),
    (("screenshot", "screen"), "截图", "Screenshot"), (("photo", "image", "album"), "照片", "Photo"), (("browser", "visit", "web"), "网页", "Web page"),
    (("calendar", "event"), "日程", "Calendar"), (("file", "doc"), "文件", "File"), (("agent", "transcript"), "AI 工具对话", "AI tool chat"),
]
_DIGITS = re.compile(r"\d[\d,.:/\-]*\d|\d")


def _lang(app: "App") -> str:
    return "en" if i18n.effective(app) == "en" else "zh"


def _mask(text: str) -> tuple[str, bool]:
    """敏感的打点（C03「月薪 ••」）：数字（金额、号码、日期里的数）换成 ••。"""
    out = _DIGITS.sub("••", text)
    return out, out != text


def _cut(text: str, n: int = 60) -> str:
    s = re.sub(r"\s+", " ", text or "").strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _clause(text: str, f) -> str:
    """聊天原话只取说到它的那一句。"""
    for part in re.split(r"(?<=[。！？!?；;\n])", text or ""):
        if part.strip() and f.forget._hit(part, f.terms):
            return part.strip()
    return text or ""


def _material(kind: str, source: str, lang: str) -> str:
    low = f"{kind} {source}".lower()
    for keys, zh, en in MATERIAL:
        if any(k in low for k in keys):
            return en if lang == "en" else zh
    return "Material" if lang == "en" else "材料"


class _F:
    def __init__(self, app: "App", terms: list[str]):
        self.app, self.forget, self.terms = app, app.forget, terms


def preview(app: "App", plan: dict) -> dict:
    """条数直接取计划，只按那份快照点名的记录查预览文字。"""
    fg = app.forget
    m = plan["snapshot"]
    f = _F(app, plan["terms"])
    lang = _lang(app)
    mem: list[dict] = []
    seen: set[str] = set()

    def add(text: str) -> None:
        t = _cut(re.sub(r"^\s*[-*+]\s+", "", text or ""))
        if t and t not in seen and len(mem) < PREVIEW_MAX:
            seen.add(t)
            shown, sensitive = _mask(t)
            mem.append({"text": shown, "sensitive": sensitive})

    for x in m["lines"]:
        if x["cat"] != "memory":
            continue
        rows = fg.ws.read(x["file"]).splitlines()
        if 0 < x["line"] <= len(rows):
            add(rows[x["line"] - 1])
    if m["claims"]:
        q = ",".join("?" * len(m["claims"]))
        for r in app.db.all(f"SELECT text FROM memory_claims WHERE claim_id IN ({q})", tuple(m["claims"])):
            add(r["text"])
    if m["items"]:
        q = ",".join("?" * len(m["items"]))
        for r in app.db.all(f"SELECT text FROM memory_items WHERE item_id IN ({q})", tuple(m["items"])):
            add(r["text"])
    chat = []
    said = [x for x in m["messages"] if x != plan.get("request_id")]
    if said:
        q = ",".join("?" * len(said))
        for r in app.db.all(f"SELECT content, created_at FROM messages WHERE message_id IN ({q}) AND role='user' ORDER BY created_at DESC LIMIT ?",
                            (*said, PREVIEW_MAX)):
            shown, sensitive = _mask(_cut(_clause(r["content"], f), 40))
            chat.append({"text": shown, "sensitive": sensitive, "at": int(r["created_at"] * 1000)})
    materials = []
    if ids := m["observations"]:
        q = ",".join("?" * len(ids))
        for db, table in ((app.db, "observations"), (app.agent_db, "agent_observations")):
            materials.extend(db.all(f"SELECT kind, source, observed_at FROM {table} WHERE id IN ({q})", ids))
    mats = [{"text": _material(r["kind"], r["source"], lang), "at": int(r["observed_at"] * 1000)}
            for r in sorted(materials, key=lambda r: r["observed_at"], reverse=True)[:PREVIEW_MAX]]
    # 客户端只识别三类。其余来源在材料中列明名称和条数，工具也取同一份合计和分项。
    counts = plan["counts"]
    cats = [{"key": key, "category": fg.label(cat), "count": counts[cat], "items": items}
            for cat, key, items in (("memory", "memory", mem), ("chats", "chat", chat)) if cat in counts]
    details = [{"category": fg.label(cat), "count": n} for cat, n in counts.items() if cat not in ("memory", "chats")]
    if details:
        labels = [{"text": f"{d['category']} × {d['count']}"} for d in details if d["category"] != fg.label("observations")]
        group = details[0] if len(details) == 1 else {
            "category": "Materials" if lang == "en" else "读到的材料", "count": sum(d["count"] for d in details), "details": details}
        cats.append({"key": "material", **group, "items": (labels + mats)[:PREVIEW_MAX]})
    return {"categories": cats, "followups": bool(m["goals"] or m["tasks"] or m["ideas"])}


def attach(app: "App", sid: str | None, plan: dict, queries: list[str], topic: str = "") -> dict:
    """forget.plan 的结果配一张预览卡；返回给模型的结果里加 embed_token 和说法。plan 出错（没有说法）时原样返回。
    topic：他要忘掉的是哪类事（模型照他的原话写的一个短语），卡上和「不再记的话题」里显示它；没给就用第一个说法。"""
    if not plan.get("plan_id") or not sid:
        return plan
    raw = app.db.kv_get(PLAN_KV + plan["plan_id"])
    rec = json.loads(raw) if raw else {}
    topic = _cut(topic.strip() or str(next((q for q in queries if str(q).strip()), "") or ""), TOPIC_MAX)
    if plan.get("too_broad"):
        status, pv = "too_broad", {"categories": [], "followups": False}
    else:
        pv = preview(app, rec)
        plan = {**plan, "categories": [{k: v for k, v in cat.items() if k not in ("items", "key")} for cat in pv["categories"]]}
        status = "pending" if pv["categories"] else "not_found"
    ttl = pol("forget.plan_ttl_min", 30) * 60
    data = {"plan_id": plan["plan_id"], "topic": topic, "status": status, **pv, "block": True,
            "expires_at": int((now() + ttl) * 1000)}
    p = app.presentations.create(KIND, data, sid)
    if raw:  # 计划记下卡，文字确认（forget.confirm）时找得到
        app.db.kv_set(PLAN_KV + plan["plan_id"], dumps({**rec, "card": p["presentation_id"], "topic": topic}))
    note = {
        "pending": "预览卡已经列出要忘掉的几类和条数：把 embed_token 原样写进回复，一句话请他看卡、点「忘掉」或「不忘了」；他在聊天里明确说同意也可以调 forget.confirm。不要复述那件事。",
        "not_found": "没找到和它有关的内容，卡上已经写了：把 embed_token 写进回复，问他是不是换个说法。",
        "too_broad": "说法太宽，卡上已经请他说具体是哪件事：把 embed_token 写进回复，等他说清再重新调 forget.plan。",
    }[status]
    return {**plan, "card": status, "embed_token": p["embed_token"], "note": note}


def card_of(app: "App", plan_id: str) -> str | None:
    raw = app.db.kv_get(PLAN_KV + (plan_id or ""))
    return (json.loads(raw) or {}).get("card") if raw else None


def _card(app: "App", pid: str) -> dict:
    return app.presentations.get(pid)


def _set(app: "App", p: dict, state: dict) -> dict:
    app.presentations._update_state(p, state)
    return state


def _scrub(app: "App", p: dict) -> None:
    """忘掉之后卡上不再留预览的原文（每条一句、聊天原话），只留条数和话题名"""
    data = {**p["data"], "categories": [{**c, "items": []} for c in p["data"].get("categories") or []]}
    app.presentations.patch(p["presentation_id"], data=dumps(data))
    p["data"] = data


def _cold_until(app: "App") -> int | None:
    """每日冷备（ops/backup_daily.py，KEEP_DAYS）里的旧副本最晚哪天不再保留：今天 + forget.cold_backup_days；0 = 不提"""
    days = int(pol("forget.cold_backup_days", 14) or 0)
    return int((now() + days * 86400) * 1000) if days > 0 else None


def decide(app: "App", pid: str, decision: str, node_id: str | None = None, *, via: str = "card", report: dict | None = None) -> dict:
    """卡上点「忘掉」/「不忘了」（或文字同意后模型调 forget.confirm）。返回卡的新 state；已经处理过 → ValueError("not_pending")。
    report：传进来的 dict 填上这次遗忘的明细（各类条数、残留），文字确认时原样回给模型。"""
    p = _card(app, pid)
    if p["kind"] != KIND:
        raise KeyError(pid)
    st = p["state"] or {}
    d = p["data"]
    if d.get("status") != "pending" or st.get("status") in FINAL or st.get("status") == "forgetting":
        app.presentations.push_state(p)
        raise ValueError("not_pending")
    who = {"node_id": node_id} if node_id else {}
    raw = app.db.kv_get(PLAN_KV + d["plan_id"])
    if not raw or now() * 1000 > d.get("expires_at", 0):
        app.db.kv_set(PLAN_KV + d["plan_id"], None)
        return _set(app, p, {"status": "expired", **who})
    if decision == "cancel":
        app.db.kv_set(PLAN_KV + d["plan_id"], None)
        st = _set(app, p, {"status": "cancelled", **who})
        _tell(app, p["session_id"], "cancel", via)
        return st
    if decision != "forget":
        raise ValueError("decision 只能是 forget / cancel")
    plan = json.loads(raw)
    _set(app, p, {"status": "forgetting", **who})
    try:
        out = app.forget.topic(plan["terms"], block=True, session_id=plan.get("sid") or p["session_id"], since=plan.get("created_at"),
                               label=d.get("topic") or plan["terms"][0])  # 这一次记成「不再记的话题」里的一条
    except Exception:
        _set(app, p, {"status": "failed", **who})
        raise
    if "error" in out:
        reason = out["reason"]
        logging.getLogger("pam.forget").info("遗忘未执行 %s", reason)
        # 旧范围作废，重试同一份计划不会变成新的授权。只有执行异常才给「重试」。
        app.db.kv_set(PLAN_KV + d["plan_id"], None)
        return _set(app, p, {"status": "expired", "reason": reason, "note": out["error"], **who})
    app.db.kv_set(PLAN_KV + d["plan_id"], None)
    if report is not None:
        report.update(out)
    _scrub(app, p)
    clean = bool(out.get("verified_clean"))
    st = _set(app, p, {
        "status": "forgotten" if clean else "residue",
        "cold_until": _cold_until(app) if clean else None,
        "verified_clean": clean,
        "errors": list(out.get("errors") or []),
        "residue": list(out.get("residue") or []),
        **who,
    })
    _tell(app, p["session_id"], "forgotten" if clean else "residue", via)
    return st


def retry(app: "App", pid: str, node_id: str | None = None) -> dict:
    """失败后的「重试」：把卡放回待确认再点一次「忘掉」"""
    p = _card(app, pid)
    if p["kind"] != KIND or (p["state"] or {}).get("status") != "failed":
        raise ValueError("not_pending")
    _set(app, p, {})
    return decide(app, pid, "forget", node_id)


def recover(app: "App", db) -> int:
    """启动时：上次进程在「忘掉」做到一半被杀，卡还停在 forgetting——它没有按钮、也删不掉（in_progress）。放回 failed，卡上出现「重试」。返回处理了几张。"""
    n = 0
    for r in db.all("SELECT presentation_id FROM presentations WHERE kind=? AND json_extract(state,'$.status')='forgetting'", (KIND,)):
        try:
            p = _card(app, r["presentation_id"])
            _set(app, p, {**(p["state"] or {}), "status": "failed"})
            n += 1
        except Exception:  # noqa: BLE001  一张卡放不回不挡别的
            logging.getLogger("pam.forget").warning("遗忘卡 %s 放回失败出错", r["presentation_id"], exc_info=True)
    return n


NOTES = {
    "cancel": "用户在遗忘卡上点了「不忘了」：什么都没删。不用再调 forget.confirm，也不要复述那件事。",
    "forgotten": "用户在遗忘卡上点了「忘掉」，已经清掉并核对干净，以后同主题也不再记；卡上已写结果。不要再调 forget.confirm，也不要复述那件事。",
    "residue": "用户在遗忘卡上点了「忘掉」，清掉了一部分，核对还有地方提到它；卡上已写。不能说已经忘掉；不要复述那件事。",
}


def _tell(app: "App", sid: str | None, what: str, via: str) -> None:
    """卡上点的（不是文字确认）：给模型留一句隐藏说明，下一轮知道已经处理过了"""
    if via != "card" or not sid or not getattr(app, "agent", None):
        return
    try:
        app.session_store.add_message(sid, "user", NOTES[what], meta={"hidden": True, "runtime": "forget_card"})
    except Exception:  # noqa: BLE001 记不上说明不影响已经做完的遗忘
        pass
