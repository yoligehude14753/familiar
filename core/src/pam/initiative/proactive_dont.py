# 「你说过不要的事」（T-205，原型 G57–G63）：Familiar 自己发来的东西上点「这类事以后不用管」、👎、聊天里说的「X 的事别管了」都存在这一处，
# 每条能撤回、撤回后 10 分钟内能撤销（👎 有到期，其余不到期）。设置页 proactive.settings 的 dont 列它。
# 「这类事以后不用管」（用户 11-13 00:46 / 00:48：只要这一个选项，管一整类）= muted 行：哪一类是一句他看得懂的话（判断那一步出卡时写的；
# 别的消息记它的标题和原文），连同当时那条消息、来路、什么时候一起作为清单交给模型（muted()：判断那一步的 {{muted}}、给聊天和后台各轮看的
# 设置说明 proactive_settings.block_text），属不属于这一类由模型定，程序不比字面、不设天数、没有词表。
# 程序直接不判的只剩他按来源 / 类别关掉的和 👎 冷却（kind_blocked：proactive_triggers._pre_quiet、旧管线 Proactive.cooldowns）。
# 卡上点「先不用」不记在这里：那只收起那一张。旧版把「先不用」记成的 declined 行读的时候就丢掉，不再拦、也不转成「以后不用管」。
# 「从哪些地方主动」六个来源开关（sources）也在这里：别人发来的消息、订单、新文件、相册、日程、外部信息，对应触发的细类（signal_kind）。
from __future__ import annotations

import json
import secrets
from typing import TYPE_CHECKING

from ..store.db import now
from ..base.jsonx import loads_obj
from ..base.locale import STRINGS

if TYPE_CHECKING:
    from ..store.db import DB

KV = "proactive.dont"
UNDO_KV = "proactive.dont.undo"
UNDO_S = 600
MUTE_LABEL = (STRINGS["proactive.mute"]["zh"], STRINGS["proactive.mute"]["en"])  # 那个操作的文字（界面文案表 locale.STRINGS），卡上、消息标签上、设置里那一行都用它
TYPES = ("declined", "thumbs", "never", "said", "muted")  # 旧版的 irrelevant（标过不相关，同来源同主题静 14 天）读的时候丢掉
# 「从哪些地方主动」：设置页的来源键 → 触发的细类（proactive_triggers.signal_kind）
SOURCES = {"message": "event:message", "order": "event:order", "file": "material", "photo": "media", "calendar": "calendar", "outside": "feed"}
SOURCE_LABELS = {"message": ("别人发来的消息", "Messages from others"), "order": ("订单", "Orders"), "file": ("新文件", "New files"),
                 "photo": ("相册", "Photos"), "calendar": ("日程", "Calendar"), "outside": ("外部信息", "Outside news")}


def _row(type_: str, key: str, *, label: str, scope: str, said: str = "", at: float | None = None, until: float | None = None, extra: dict | None = None) -> dict:
    return {"id": "dnt_" + secrets.token_hex(5), "type": type_, "scope": scope, "key": key, "label": label[:60], "said": said[:120],
            "at": at if at is not None else now(), "until": until, "extra": extra or {}}


def _load(db: "DB") -> list[dict]:
    raw = db.kv_get(KV)
    if raw is None:
        db.kv_set(KV, "[]")
        return []
    return [r for r in loads_obj(raw, []) if isinstance(r, dict) and r.get("type") in TYPES and not _was_not_now(r)]


def _was_not_now(r: dict) -> bool:
    """旧版在卡上点「先不用」记下的那种 declined 行（带着卡上的原话 body）：现在「先不用」只收起那一张，这些行不再算数。
    聊天里说「X 的事别管了」记的 declined（没有 body）留着，和新版的 said 一样在给模型的清单里。"""
    return r.get("type") == "declined" and "body" in (r.get("extra") or {})


def _save(db: "DB", rows: list[dict]) -> None:
    # 旧管线的 👎 冷却到期后还留着 strict（冷却后第一条要更硬的理由），发出第一条才清——这种行到期也不扔，只是不再列、不再挡
    t = now()
    keep = [r for r in rows if not r.get("until") or float(r["until"]) > t or (r.get("extra") or {}).get("strict")]
    db.kv_set(KV, json.dumps(keep[-300:], ensure_ascii=False))


def cat_cooldowns(db: "DB") -> dict:
    """旧管线（设置页类别）的 👎 冷却：{类别: {until, reason, strict}}，含到期但还 strict 的"""
    return {r["key"][4:]: {"until": float(r.get("until") or 0), "reason": (r.get("extra") or {}).get("reason") or "",
                           "strict": bool((r.get("extra") or {}).get("strict"))}
            for r in _load(db) if r["type"] == "thumbs" and r["key"].startswith("cat:")}


def set_cat_cooldowns(db: "DB", cds: dict) -> None:
    old = {r["key"]: r for r in _load(db) if r["type"] == "thumbs" and r["key"].startswith("cat:")}
    rows = [r for r in _load(db) if not (r["type"] == "thumbs" and r["key"].startswith("cat:"))]
    for k, cd in cds.items():
        r = old.get("cat:" + k) or _row("thumbs", "cat:" + k, label=k, scope="kind")
        same = old.get("cat:" + k) and float(old["cat:" + k].get("until") or 0) == float(cd.get("until") or 0)
        rows.append({**r, "at": r["at"] if same else now(), "until": float(cd.get("until") or 0) or None,
                     "extra": {"reason": cd.get("reason") or "", "strict": bool(cd.get("strict"))}})
    _save(db, rows)


def active(db: "DB", type_: str | None = None) -> list[dict]:
    """还在生效的（到期的自动不算），新的在后"""
    t = now()
    return [r for r in _load(db) if (type_ is None or r["type"] == type_) and (not r.get("until") or float(r["until"]) > t)]


def find(db: "DB", type_: str, key: str) -> dict | None:
    return next((r for r in reversed(active(db, type_)) if r["key"] == key), None)


def until(db: "DB", type_: str, key: str) -> float:
    r = find(db, type_, key)
    return float(r.get("until") or 0) if r else 0.0


def add(db: "DB", type_: str, key: str, *, label: str, scope: str, said: str = "", days: float | None = None, extra: dict | None = None,
        replace: bool = True) -> dict:
    """记一条；同 type 同 key 的旧行换成新的（再点一次 👎 从现在起重新算）。days=None 不到期"""
    rows = _load(db)
    if replace:
        rows = [r for r in rows if not (r["type"] == type_ and r["key"] == key)]
    r = _row(type_, key, label=label, scope=scope, said=said, until=now() + days * 86400 if days else None, extra=extra)
    rows.append(r)
    _save(db, rows)
    return r


def remove(db: "DB", pred) -> list[dict]:
    rows = _load(db)
    gone = [r for r in rows if pred(r)]
    if gone:
        _save(db, [r for r in rows if not pred(r)])
    return gone


def withdraw(db: "DB", rid: str) -> dict:
    """设置页「撤回」/「恢复」：拿掉这一行，以后可以再提；10 分钟内能撤销。不在了 → KeyError"""
    gone = remove(db, lambda r: r["id"] == rid)
    if not gone:
        raise KeyError(rid)
    undo = {k: v for k, v in loads_obj(db.kv_get(UNDO_KV), {}).items() if float(v.get("at") or 0) > now() - UNDO_S}
    undo[rid] = {"row": gone[0], "at": now()}
    db.kv_set(UNDO_KV, json.dumps(undo, ensure_ascii=False))
    return gone[0]


def undo(db: "DB", rid: str) -> dict:
    """撤回后的「撤销」：原样放回（原日期、原到期）。超过 10 分钟或已经到期 → KeyError"""
    u = loads_obj(db.kv_get(UNDO_KV), {})
    rec = u.pop(rid, None)
    db.kv_set(UNDO_KV, json.dumps(u, ensure_ascii=False))
    if not rec or float(rec.get("at") or 0) <= now() - UNDO_S:
        raise KeyError(rid)
    row = rec["row"]
    if row.get("until") and float(row["until"]) <= now():
        raise KeyError(rid)
    rows = [r for r in _load(db) if not (r["type"] == row["type"] and r["key"] == row["key"])]
    _save(db, rows + [row])
    return row


def muted(db: "DB") -> list[dict]:
    """他说过以后不用管的：点了「这类事以后不用管」的（一类事），和他在聊天里说过某件事别再提的。旧的在前。
    给模型当清单看（哪一类、当时那条消息、什么时候），设置页列的也是这几行，撤回了就照常判、照常发。"""
    return [r for r in active(db) if r["type"] == "muted" or (r["scope"] == "one" and r["type"] in ("said", "declined"))]


def kind_label(key: str, en: bool) -> str:
    """「这一类」那一行的名字：旧管线的设置页类别（cat:goal…）或主动判断的细类（event:order…）"""
    from .proactive_exits import KIND_LABELS
    from .proactive_settings import CATEGORY_LABELS

    if key.startswith("cat:"):
        return CATEGORY_LABELS.get(key[4:], (key[4:], key[4:]))[1 if en else 0]
    return KIND_LABELS.get(key, (key, key))[1 if en else 0]


def sources() -> dict[str, bool]:
    """「从哪些地方主动」六个开关（policy [sources]，缺省都开）"""
    from .proactive_settings import pol

    v = pol().get("sources", {}) or {}
    return {k: v.get(k, True) is not False for k in SOURCES}


def source_off(fine: str) -> str:
    """这个细类的来源在设置里关着 → 来源名（中文，写进 quiet 理由）；开着 / 不归六个来源管 → 空。
    别的 App 通知（event:notice，T-13）没有单独的开关，跟「别人发来的消息」一起关"""
    on = sources()
    fine = "event:message" if fine == "event:notice" else fine
    return next((SOURCE_LABELS[k][0] for k, f in SOURCES.items() if f == fine and not on[k]), "")


def muted_title(row: dict) -> str:
    """旧静音记录有时只存了并卡键。设置和卡片状态用当时看到的内容，原记录仍供判断和恢复。"""
    from ..chat.msg_label import display_title

    return display_title(row.get("label")) or display_title((row.get("extra") or {}).get("seen"))[:40]


def view(db: "DB", en: bool) -> list[dict]:
    """设置页「你说过不要的事」：[{id, what, scope: kind/one, said, at, until}]（毫秒；until null = 不到期），新的在前。
    「这一类」的行（👎、别再做这类、按类说的）名字写成那一类的名字；「只这一件」写那件事"""
    out = []
    for r in reversed(active(db)):
        if r["type"] == "muted":
            what = muted_title(r) or ("Proactive message" if en else "主动消息")
        else:
            what = kind_label(r["key"], en) if r["scope"] == "kind" and r["type"] in ("thumbs", "never") else (r.get("label") or r["key"])
        said = r.get("said") or {"thumbs": "👎", "muted": MUTE_LABEL[1 if en else 0]}.get(r["type"], "")
        out.append({"id": r["id"], "what": what, "scope": r["scope"], "said": said, "type": r["type"],
                    "at": int(float(r["at"]) * 1000) if r.get("at") else None, "until": int(float(r["until"]) * 1000) if r.get("until") else None})
    return out


def kind_blocked(db: "DB", fine: str, coarse: str = "") -> dict | None:
    """这一细类（或它的大类，比如 event:order 的 event）被 👎 冷却、被「别再做这类」关掉、或被聊天里按类说了不要"""
    keys = {fine, coarse} - {""}
    return next((r for r in reversed(active(db)) if r["scope"] == "kind" and r["key"] in keys and r["type"] in ("thumbs", "never", "said")), None)
