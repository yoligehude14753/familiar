# 人设改动记录与一键撤销（陪伴层 companion/design.md §1.6「设置页"人设"可一键撤销」）：夜间成长每改一个旋钮 / 往 SOUL 补一行，
# 除了 IDENTITY_CHANGELOG.md 那行人读的记录，再在 PERSONA_CHANGES.yaml（JSON 写）存一条带改前值的结构化记录；撤销只恢复那一条。
# 用法：record(app, day, run_id, changes, adds)（alignment._apply_grow 写盘后调）；RPC persona.changes.list / persona.changes.revert；
# reverted(app, n) 把他撤销过的调整交给夜间成长当输入（不设禁区、不设天数）。参数在 policies/persona.toml [revert]。
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..base import locale as i18n
from ..store.db import new_id, now
from ..store.workspace import ALIGNMENT_DIR, DIAL_KEYS, identity_fields
from ..base.rpc_base import Route

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.persona_changes")
STORE = f"{ALIGNMENT_DIR}/PERSONA_CHANGES.yaml"
WORDS = {  # 一句人话（不带数字）；旋钮方向同 persona.CHANGE_WORDS
    "zh": {"soul.preferences": "记下一个偏好：{t}", "soul.speech": "记下一种说法：{t}", "revert": "撤销：{s}"},
    "en": {"soul.preferences": "Noted a preference: {t}", "soul.speech": "Picked up a way of talking: {t}", "revert": "Undid: {s}"},
}
SOUL_HEAD = {"zh": {"preferences": "偏好", "speech": "说话方式"}, "en": {"preferences": "Preferences", "speech": "How you talk"}}
# 旧记录（本模块之前只有 IDENTITY_CHANGELOG.md 那行）：中英两种写法都认，读出改前值
_OLD_DIAL = re.compile(r"^- (\d{4}-\d{2}-\d{2}) (?:旋钮|dial) (\w+) ([\d.]+)→([\d.]+)\s*[（(]([^）)]*)[）)]\s*run=(\S+)")
_OLD_SOUL = re.compile(r"^- (\d{4}-\d{2}-\d{2}) SOUL\s*(?:「([^」]+)」|\"([^\"]+)\")\s*\+ (.+?)\s*[（(]([^）)]*)[）)]\s*run=(\S+)")


def _pol(key: str, default: Any) -> Any:
    from ..base import design

    return design.policy("persona").get(key, default)


def _lang(app: "App") -> str:
    return "en" if i18n.effective(app) == "en" else "zh"


class CorruptStore(RuntimeError):
    """PERSONA_CHANGES.yaml 读不出来。当空表接着写会把全部历史冲掉，所以抛错、不写。"""


def load(app: "App") -> list[dict]:
    """全部记录（旧到新）。存储还没有、但 IDENTITY_CHANGELOG.md 有旧行时，从旧行补一份（改前值在旧行里）。
    存储坏了：原样改名成 .bad 留着、抛 CorruptStore；下一次读时存储已不在，从 changelog 重建。"""
    raw = app.ws.read(STORE)
    if raw.strip():
        try:
            v = json.loads(raw)
        except json.JSONDecodeError:
            v = None
        if isinstance(v, list):
            return v
        bad = app.ws.path(STORE + ".bad")
        app.ws.path(STORE).replace(bad)
        log.error("人设改动记录读不出来，已改名为 %s，下次从 changelog 重建", bad.name)
        raise CorruptStore(STORE)
    from ..mem.alignment import CHANGELOG

    out = []
    for ln in app.ws.read(CHANGELOG).splitlines():
        cid = "pc_" + hashlib.sha1(ln.encode()).hexdigest()[:12]
        if m := _OLD_DIAL.match(ln):
            if m[2] in DIAL_KEYS:
                out.append({"change_id": cid, "kind": "dial", "day": m[1], "at": 0, "run_id": m[6], "dial": m[2],
                            "from": float(m[3]), "to": float(m[4]), "evidence": [e.strip() for e in m[5].split(",") if e.strip()]})
        elif m := _OLD_SOUL.match(ln):
            head = m[2] or m[3]
            sec = next((k for L in SOUL_HEAD.values() for k, h in L.items() if h == head), None)
            if sec:
                out.append({"change_id": cid, "kind": "soul", "day": m[1], "at": 0, "run_id": m[6], "section": sec, "text": m[4].strip(),
                            "evidence": [e.strip() for e in m[5].split(",") if e.strip()]})
    return out


def _save(app: "App", items: list[dict]) -> None:
    app.ws.write(STORE, json.dumps(items[-int(_pol("revert.keep", 200)):], ensure_ascii=False, indent=1))


def record(app: "App", day: str, run_id: str, changes: list[dict], adds: list[dict], lines: dict[str, str] | None = None) -> None:
    """夜间成长写盘后调：每个旋钮改动、每行 SOUL 增补各一条（带改前值 / 插入的原样行），和 changelog、IDENTITY / SOUL 同一次提交。"""
    items, t = load(app), now()
    for c in changes:
        items.append({"change_id": new_id("pc"), "kind": "dial", "day": day, "at": t, "run_id": run_id, "dial": c["dial"],
                      "from": c["from"], "to": c["to"], "evidence": list(c.get("evidence") or [])[:5]})
    for a in adds:
        items.append({"change_id": new_id("pc"), "kind": "soul", "day": day, "at": t, "run_id": run_id, "section": a["section"],
                      "text": a["text"], "line": (lines or {}).get(a["text"], ""), "evidence": list(a.get("evidence") or [])[:3]})
    _save(app, items)


def reverted(app: "App", limit: int) -> list[str]:
    """他撤销过的调整，给夜间成长当输入（最近 limit 条，一条一行白话）：还要不要朝那边改由写手判断，程序不设禁区。"""
    lang, tz = _lang(app), app.tasks.tz
    xs = sorted((x for x in load(app) if x.get("reverted_at")), key=lambda x: float(x["reverted_at"]))[-limit:] if limit > 0 else []
    return [f"- {datetime.fromtimestamp(float(x['reverted_at']), tz).strftime('%Y-%m-%d')} {_summary(x, lang)}" for x in xs]


def _summary(x: dict, lang: str) -> str:
    from .persona import CHANGE_WORDS

    if x["kind"] == "dial":
        return CHANGE_WORDS[lang].get((x["dial"], 1 if x["to"] > x["from"] else -1), x["dial"])
    return WORDS[lang][f"soul.{x['section']}"].format(t=x["text"])


def _quotes(app: "App", evidence: list[str]) -> list[str]:
    """证据里用户消息的原话（每条 ≤40 字，最多 3 条）；消息删了的不出（被要求忘掉的行遗忘时已从正文删掉）。"""
    mids = [e[4:] for e in evidence if e.startswith("msg:")]
    if not mids:
        return []
    rows = {r["message_id"]: r for r in app.db.all(f"SELECT message_id, role, content FROM messages WHERE message_id IN ({','.join('?' * len(mids))})", mids)}
    out = []
    for m in mids:
        r = rows.get(m)
        if r and r["role"] == "user" and (s := " ".join(str(r["content"]).split())):
            out.append(s if len(s) <= 40 else s[:40] + "…")
    return out[:3]


def public(app: "App", x: dict, lang: str) -> dict:
    return {"change_id": x["change_id"], "kind": x["kind"], "day": x["day"], "at": int(float(x.get("at") or 0) * 1000) or None,
            "summary": _summary(x, lang), "evidence": {"count": len(x.get("evidence") or []), "quotes": _quotes(app, x.get("evidence") or [])},
            "reverted": bool(x.get("reverted_at")), "reverted_at": int(float(x["reverted_at"]) * 1000) if x.get("reverted_at") else None}


def changes_list(app: "App", limit: int = 20) -> list[dict]:
    lang = _lang(app)
    return [public(app, x, lang) for x in reversed(load(app)[-limit:])]


def revert(app: "App", change_id: str) -> dict:
    """把这一条恢复成改前值，只动这一条：旋钮按这条的增量反向退回（之后别的改动保留），SOUL 删掉这一行。
    记一行 changelog、单独提交；已撤过返回 already_reverted。"""
    from ..base.rpc_base import RpcError
    from ..mem import memory_commit as mc
    from ..mem.alignment import CHANGELOG, Alignment
    from ..mem.memory_files import files_changed
    from .persona import dial_range, resolve_dials

    items = load(app)
    x = next((i for i in items if i["change_id"] == change_id), None)
    if x is None:
        raise KeyError("这条改动不存在")
    if x.get("reverted_at"):
        return {"status": "already_reverted", "change": public(app, x, _lang(app))}
    lang, t = _lang(app), now()
    day = datetime.now(app.tasks.tz).strftime("%Y-%m-%d")
    note = ""
    from ..mem import memory_commit as mc

    with mc.batch(app) as ver:  # 撤销一次人设调整 = 一处正文 + 一行变更记录：一段一版（段外读盘会把夜间成长同时写的那一笔并进来）
        if x["kind"] == "dial":
            k, delta = x["dial"], float(x["to"]) - float(x["from"])
            cur = resolve_dials(identity_fields(app.ws.read("IDENTITY.md")))
            undo = x.get("undo") or {}
            if not (x.get("reverting") and "to" in undo):
                # 先把目标绝对值记进存储再写 IDENTITY：中途崩了重试时直接写这个值，不会按增量再退一次
                lo, hi = dial_range(k)
                undo = {"from": cur[k], "to": round(max(lo, min(hi, cur[k] - delta)), 3)}
                x["undo"], x["reverting"] = undo, True
                _save(app, items)
            v = float(undo["to"])
            Alignment(app, app.db, app.cfg, app.ws)._write_dials({**cur, k: v})  # PromptSurface：段内写，过了密钥判定才落盘
            mention = app.db.kv_get("persona_change_mention")
            if mention:  # 还没来得及提的那句：撤掉的这一项不再提
                m = json.loads(mention)
                m.pop(k, None)
                app.db.kv_set("persona_change_mention", json.dumps(m) if m else None)
            rel = "IDENTITY.md"
            note = f"{k} {float(undo['from']):.2f}→{v:.2f}"
        else:
            soul = app.ws.read("SOUL.md")
            lines = soul.split("\n")
            # 只认完全相同的那一行：前缀匹配会把「- 喜欢咖啡」撞到「- 喜欢咖啡因饮料」上删错。
            # 老记录没存原样行，按夜间成长写行的两种格式（带日期）和不带日期的写法逐一完全比对，找不到就不删
            text, day_of = x["text"], x.get("day") or ""
            wants = {x["line"]} if x.get("line") else {f"- {text}（{day_of}）", f"- {text} ({day_of})", f"- {text}"}
            idx = next((i for i, ln in enumerate(lines) if ln.rstrip() in wants), None)
            if idx is not None:
                del lines[idx]
                # SOUL.md 是每轮注入 prompt 的记忆面（C3-11）：写它走 PromptSurface 的唯一写入口（memory_commit.write_prompt），
                # 和整理 / 记忆页一样过密钥判定、进同一个短提交段；以前这里 ws.write 直接落盘，一道判定都没过。
                done = mc.write_prompt(app, "SOUL.md", "\n".join(lines), why=f"persona revert {change_id}")
                if not done.ok:  # 短提交段没过（数据操作正整份替换 / 留不下持久意图 / 命中密钥判定）：这一行没删，不能记成已撤销
                    raise RpcError("conflict", "这一条没撤成，再试一次", outcome=done.outcome, file="SOUL.md")
            x["undo"] = {"removed": idx is not None}  # 用户已手动删掉这行时什么都不用改，照样记成已撤销
            mention = app.db.kv_get("persona_soul_mention")
            if mention:
                m = [s for s in json.loads(mention) if s != x["text"]]
                app.db.kv_set("persona_soul_mention", json.dumps(m, ensure_ascii=False) if m else None)
            rel = "SOUL.md"
            note = x["text"]
        x["reverted_at"] = t
        x.pop("reverting", None)
        _save(app, items)
        changelog_text = app.ws.read(CHANGELOG).rstrip("\n")
        head = "undo" if lang == "en" else "撤销"
        log_text = (f"{changelog_text}\n- {day} {head} {_summary(x, lang)} ({note}) of={change_id}\n" if lang == "en"
                    else f"{changelog_text}\n- {day} {head}「{_summary(x, lang)}」（{note}）of={change_id}\n")
        app.ws.write(CHANGELOG, log_text)
        mc.capture(CHANGELOG, log_text)  # 这一段开着 batch：把这行字节也算进这一版（段外读盘会把夜间成长那一笔并进来）
        ver.record(f"persona revert: {change_id}")  # 撤销这一笔的版本：按写下的字节记
    if rel == "IDENTITY.md":
        app.persona.check_identity()
    files_changed(app, rel)
    app.bus.emit("persona.changes.updated", {"change_id": change_id, "change": "reverted"})
    return {"status": "reverted", "change": public(app, x, lang)}


def routes(app) -> "list[Route]":
    from ..base.rpc_base import RpcError, need

    async def list_(p, conn):
        limit = p.get("limit", 20)
        if not isinstance(limit, int) or not 1 <= limit <= 100:
            raise RpcError("bad_request", "limit 必须是 1..100 的整数")
        return {"changes": changes_list(app, limit)}

    async def revert_(p, conn):
        need(p, "change_id")
        return revert(app, str(p["change_id"]))

    return [
        Route("persona.changes.list", list_, owner="U14-session-persona", kind="read"),
        Route("persona.changes.revert", revert_, owner="U14-session-persona", kind="write")]
