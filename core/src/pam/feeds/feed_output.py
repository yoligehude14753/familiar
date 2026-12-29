# 做好的结果同步到动态（docs/design/output-format.md「同步到动态」）：简报卡、文件卡挂到用户看得到的消息上时，按 policies/output.toml [feed]
# 在动态里出一条（origin=output）：标题、一两句要点、「为什么给我看这条」写来历；点开看产物全文，能跳回那条消息。
# 同一份产物再挂卡（改了新版本重交）、改名、改内容只更新原来那条；产物删除、那条消息或那张卡被删时收掉（deleted=1），产物从回收站恢复时放回来；用户在动态里删掉的那条（deleted=2）只删这条、不动产物和消息，之后也不再放回或重出。
# 只听事件总线（delta.presentation / artifacts.updated / message.deleted / presentation.deleted），不改各条产出链路。
# 用法：feed_output.install(app)（App 装配时一次）
from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING

from ..base import design, locale as i18n
from ..store.events import ARTIFACTS_UPDATED, DELTA_PRESENTATION, FEED_UPDATED, MESSAGE_DELETED, PRESENTATION_DELETED
from .feed import USER_DELETED
from ..chat.presentations import TOKEN

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.feed_output")
KV = "output.feed_sync"
SOURCE_OF = {"task": "task", "hook": "task", "goal_loop": "goal_loop", "proactive": "proactive"}  # 消息 meta.source → 来源类别；其余算聊天


def pol():
    return design.policy("output")


def enabled(app: "App") -> bool:
    v = app.db.kv_get(KV)
    return (v == "1") if v in ("0", "1") else bool(pol().get("feed.sync", True))


def set_enabled(app: "App", on: bool) -> None:
    app.db.kv_set(KV, "1" if on else "0")


def classify(kind: str, data: dict) -> str | None:
    """卡 → report（长报告网页）/ letter（短简报）/ file（文件卡）；别的卡不进动态。"""
    if kind == "letter":
        return "report" if data.get("shape") == "report" else "letter"  # 是不是长报告看他交结果时说的 shape，不数字数
    return "file" if kind == "file" else None


def _plain(text: str) -> str:
    text = TOKEN.sub("", text or "")
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    return re.sub(r"\s+", " ", re.sub(r"[#>*_`|]", "", text)).strip()


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1].rstrip("，,；; ") + "…"


def summary(kind: str, data: dict, host_text: str) -> str:
    """一两句要点：简报卡取前两条要点（没有取预览），文件卡取宿主消息的话；都没有用标题。"""
    n = int(pol().get("feed.summary_chars", 120))
    if kind == "letter":
        pts = [str(x).strip() for x in data.get("points") or [] if str(x).strip()]
        text = "；".join(pts[:2]) if pts else str(data.get("body_preview") or "")
    else:
        text = _plain(host_text)
    return _clip(text.strip() or str(data.get("title") or ""), n)


def is_scan_receipt(body: str) -> bool:
    """只排除整条都是扫描回执的产物。标题相同的报告、附有实际要点的摘要仍可同步。"""
    return bool(re.fullmatch(
        r"(?:已)?(?:按|根据|基于)\s*(?:\d{1,2}[:：]\d{2}\s*的?\s*)?扫描结果(?:挂出|发布|生成|更新)[。.!！]?",
        body.strip()))


def _where(app: "App", sid: str, lang: str) -> str:
    from ..chat.session_store import MAIN

    if sid == MAIN:
        return i18n.t("feed.where.main", lang)
    r = app.db.one("SELECT title FROM sessions WHERE session_id=?", (sid,))
    return (r or {}).get("title") or i18n.t("feed.where.chat", lang)


def why(app: "App", source: str, sid: str, meta: dict) -> str:
    lang = i18n.effective(app)
    what = ""
    if source == "task" and meta.get("job_id"):
        what = (app.db.one("SELECT title FROM tasks WHERE job_id=?", (meta["job_id"],)) or {}).get("title") or ""
    elif source == "goal_loop" and meta.get("goal_id"):
        what = (app.db.one("SELECT title FROM goals WHERE goal_id=?", (meta["goal_id"],)) or {}).get("title") or ""
    if source in ("task", "goal_loop"):
        what = i18n.t(f"feed.what.{source}_named", lang, name=what) if what else i18n.t(f"feed.what.{source}", lang)
    return i18n.t(f"feed.why.{source}", lang, where=_where(app, sid, lang), what=what)


def on_attach(app: "App", ev: dict) -> dict | None:
    """一张卡挂到消息上：该进动态就出一条（同一份产物已有一条就更新它，挪到最新那条消息）。返回那条动态，不进返回 None。"""
    if ev.get("update") or not app.modules.enabled("feed") or not enabled(app):
        return None
    data, mid, sid = ev.get("data") or {}, ev.get("host_message_id"), ev.get("session_id")
    aid = data.get("artifact_id")
    what = classify(ev.get("kind") or "", data)
    if not (aid and mid and sid and what):
        return None
    msg = app.db.one("SELECT content, meta, role FROM messages WHERE message_id=?", (mid,))
    if not msg or msg["role"] != "assistant":
        return None
    meta = json.loads(msg["meta"] or "{}")
    source = SOURCE_OF.get(str(meta.get("source") or ""), "chat")
    if what not in (pol().get(f"feed.{source}") or []):
        return None
    art = app.db.one("SELECT title FROM artifacts WHERE artifact_id=? AND deleted=0", (aid,))
    if not art or _units(app, "artifact_id", aid, deleted=USER_DELETED):  # 用户在动态里删过这份产物的那条：不再出
        return None
    title = str(data.get("title") or art["title"] or "").strip()
    links = {"artifact_id": aid, "source_session_id": sid, "source_message_id": mid, "source_presentation_id": ev.get("presentation_id"), "output_source": source,
             "card_kind": ev["kind"]}
    body = summary(ev["kind"], data, msg["content"])
    if is_scan_receipt(body):
        return None
    reason = why(app, source, sid, meta)
    old = app.db.one("SELECT unit_id FROM units WHERE origin='output' AND artifact_id=? AND deleted=0 ORDER BY created_at DESC LIMIT 1", (aid,))
    if old:
        with app.db.write() as c:
            c.execute(f"UPDATE units SET {', '.join(f'{k}=?' for k in links)} WHERE unit_id=?", (*links.values(), old["unit_id"]))
        return app.feed.update_unit(old["unit_id"], title=title, body_md=body, why_did_i_see_this=reason)
    return app.feed.add_unit(title, body, origin="output", links=links, why_did_i_see_this=reason)


def card_of(u: dict) -> dict | None:
    """动态里这一条是哪张登记过的卡、从哪来（feed.list / feedstream.next 的 unit.card）：打开全文用 artifact_id，回到对话用 session_id + message_id。"""
    if u.get("origin") != "output" or not u.get("artifact_id"):
        return None
    from ..chat.session_store import MAIN

    sid = u.get("source_session_id")
    return {"kind": u.get("card_kind") or "file", "presentation_id": u.get("source_presentation_id"), "artifact_id": u["artifact_id"],
            "source": u.get("output_source") or "chat", "session_id": sid, "message_id": u.get("source_message_id"), "main": sid == MAIN}


def _units(app: "App", col: str, val: str, deleted: int = 0) -> list[str]:
    return [r["unit_id"] for r in app.db.all(f"SELECT unit_id FROM units WHERE origin='output' AND {col}=? AND deleted=?", (val, deleted))]


def _drop(app: "App", ids: list[str]) -> None:
    for uid in ids:
        app.feed.delete_unit(uid)


def _revive(app: "App", aid: str) -> None:
    """产物从回收站恢复：把当初系统收掉（deleted=1）的那条动态放回来。
    标题和正文都被清空的不放回——那是被「忘掉这个话题」清过的卡（台账 A4），放回来只是一张空白幽灵卡。
    「有没有被清空」并进同一条 UPDATE 判断：先 SELECT 再 UPDATE 的话，两步之间遗忘把行清空了，照样会放回一张空卡。
    按这条 UPDATE 的 rowcount 决定要不要发事件：没放回来就不发，也不记「放回来了」的日志。"""
    for u in app.db.all("SELECT unit_id FROM units WHERE origin='output' AND artifact_id=? AND deleted=1", (aid,)):
        with app.db.write() as c:
            n = c.execute("UPDATE units SET deleted=0 WHERE unit_id=? AND deleted=1"
                          " AND (COALESCE(title,'')<>'' OR COALESCE(body_md,'')<>'')", (u["unit_id"],)).rowcount or 0
        if not n:
            log.info("跳过被遗忘清空的那条动态：%s", u["unit_id"])
            continue
        unit = app.feed.unit(u["unit_id"])
        app.bus.emit(FEED_UPDATED, {"prompt_id": unit["prompt_id"], "unit_id": u["unit_id"], "change": "unit_restored"})


def on_artifact(app: "App", aid: str, change: str) -> None:
    if change == "removed":
        _drop(app, _units(app, "artifact_id", aid))
    elif change == "restored":
        _revive(app, aid)
    elif change in ("renamed", "updated"):  # 改名、改了内容（artifact.edit / revert）：标题跟产物走，那一条不另发
        a = app.db.one("SELECT title FROM artifacts WHERE artifact_id=? AND deleted=0", (aid,))
        for uid in _units(app, "artifact_id", aid) if a else []:
            app.feed.update_unit(uid, title=a["title"])


def observe(app: "App", ev: dict) -> None:
    name, p = ev.get("event"), ev.get("payload") or {}
    try:
        if name == DELTA_PRESENTATION:
            on_attach(app, p)
        elif name == ARTIFACTS_UPDATED and p.get("artifact_id"):
            on_artifact(app, p["artifact_id"], str(p.get("change") or ""))
        elif name == MESSAGE_DELETED and p.get("message_id"):
            _drop(app, _units(app, "source_message_id", p["message_id"]))
        elif name == PRESENTATION_DELETED and p.get("presentation_id"):
            _drop(app, _units(app, "source_presentation_id", p["presentation_id"]))
    except (KeyError, ValueError, OSError) as e:  # 同步失败不影响聊天本身
        log.warning("同步到动态失败 %s: %s", name, e)


def install(app: "App") -> None:
    app.bus.observe(lambda ev: observe(app, ev))
