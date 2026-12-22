# 所在地时区（R3-29 / DEC-150）：Core 记「他现在在哪个时区」，跟着最近在用的设备，手机在线时以手机为准。
# 来源：端握手 hello.tz、聊天消息的 client_tz（这台设备刚被用过）、device.timezone（端上系统时区变了）。
# safety.user_tz 先读这里：「每天 / 每周几点」的任务、安静时段、夜间作业、「今天」的分界、作息都跟着走；变了就重算已排的下次时间
# （tasks.retime / loops.retime）。一次性提醒建的时候就钉成带偏移的时刻（schedule.pin），换了地方仍在那一刻响，正文写一句「北京时间 9 点」。
# 用法：location.report(app, node_id, tz, used=True)；location.presence(app, node_id)；location.zone(app)；location.tz_at(db, ts)
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, tzinfo
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..store.db import now
from .rpc_base import Route

if TYPE_CHECKING:
    from ..app import App
    from ..store.db import DB

log = logging.getLogger("pam.location")
DEVICES_KV = "location.devices"  # {node_id: {tz, phone, used_at, seen_at}}
CURRENT_KV = "location.tz"  # 现在生效的所在地时区（IANA 名）
HISTORY_KV = "location.history"  # [[生效时刻, IANA 名], …]：「今天都允许」这类按当时所在地算的用
HISTORY_MAX = 50
_CJK = re.compile(r"[\u4e00-\u9fff]")


def _parse(raw: str | None, default: Any) -> Any:
    try:
        v = json.loads(raw or "null")
    except ValueError:
        return default
    return v if isinstance(v, type(default)) else default


def _zone(name: str | None) -> tzinfo | None:
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


def current(app: "App") -> str | None:
    db = getattr(app, "db", None)
    return (db.kv_get(CURRENT_KV) or None) if db is not None else None


def zone(app: "App") -> tzinfo | None:
    """现在的所在地时区；还没有设备报过返回 None（safety.user_tz 接着按 USER.md → 配置 → 本机）。"""
    return _zone(current(app))


def tz_at(db: "DB", ts: float) -> tzinfo | None:
    """ts 那一刻生效的所在地时区；那时还没有记录返回 None。"""
    got = None
    for at, name in _parse(db.kv_get(HISTORY_KV), []):
        if at <= ts:
            got = name
        else:
            break
    return _zone(got)


def _is_phone(app: "App", node_id: str) -> bool:
    d = app.auth.device(node_id) if getattr(app, "auth", None) else None
    return bool(d and d.get("device_family") == "phone")


def _online(app: "App") -> set[str]:
    gw = getattr(getattr(app, "hybrid", None), "gateway", None)
    if gw is None:
        return set()
    return {c.who.get("node_id") for c in gw.conns if not c.asleep and c.platform != "core" and c.who.get("node_id")}


def report(app: "App", node_id: str, tz: Any, *, used: bool = False, at: float | None = None) -> str | None:
    """一台设备报了自己的时区（握手、发消息、系统时区变了）。used=True：这台刚被用过（他在上面发了话）。返回现在生效的所在地。"""
    from ..guard.safety import client_tz

    if not node_id:
        return current(app)
    name = client_tz(tz)
    t = now() if at is None else at
    devs = _parse(app.db.kv_get(DEVICES_KV), {})
    rec = devs.get(node_id) if isinstance(devs.get(node_id), dict) else {}
    if not name and not rec:
        return current(app)
    if name:
        rec["tz"] = name
    rec["phone"] = _is_phone(app, node_id)
    rec["seen_at"] = t
    if used:
        rec["used_at"] = t
    devs[node_id] = rec
    app.db.kv_set(DEVICES_KV, json.dumps(devs))
    return refresh(app, at=t)


def presence(app: "App", node_id: str) -> str | None:
    """设备上线 / 下线：手机在不在线决定以谁为准；报过时区的设备记一下最后见到的时刻（手机断开时它仍算最近在用）。"""
    devs = _parse(app.db.kv_get(DEVICES_KV), {})
    if node_id in devs and isinstance(devs[node_id], dict):
        devs[node_id]["seen_at"] = now()
        app.db.kv_set(DEVICES_KV, json.dumps(devs))
    return refresh(app)


def pick(devs: dict, online: set[str]) -> str | None:
    """在线的手机里最近在用的那台；没有在线手机时所有设备里最近在用的那台。手机连着就算在用（握手、上下线都记 seen_at），
    电脑只认他在上面发话（used_at），没发过话的电脑只在别无选择时按最后见到的时刻比。"""
    recs = {k: r for k, r in devs.items() if isinstance(r, dict) and r.get("tz")}

    def act(r: dict) -> tuple[float, float]:
        used = float(r.get("used_at") or 0)
        return (max(used, float(r.get("seen_at") or 0)) if r.get("phone") else used, float(r.get("seen_at") or 0))

    phones = [r for k, r in recs.items() if r.get("phone") and k in online]
    pool = phones or list(recs.values())
    return max(pool, key=act)["tz"] if pool else None


def refresh(app: "App", at: float | None = None) -> str | None:
    """按设备记录重新判一次所在地；变了就记下、写历史、重算已排的下次时间。"""
    name = pick(_parse(app.db.kv_get(DEVICES_KV), {}), _online(app))
    old = current(app)
    if not name or name == old:
        return old
    t = now() if at is None else at
    hist = _parse(app.db.kv_get(HISTORY_KV), [])
    hist.append([t, name])
    app.db.kv_set(HISTORY_KV, json.dumps(hist[-HISTORY_MAX:]))
    old_zone = _zone(old)
    from ..guard.safety import user_tz

    if old_zone is None:
        old_zone = user_tz(app)  # 第一次有设备报：之前按 USER.md / 配置 / 本机排的，从那个钟换过来
    app.db.kv_set(CURRENT_KV, name)
    log.info("所在地时区 %s → %s", old or "-", name)
    new_zone = _zone(name)
    if new_zone is not None and old_zone is not None and _offset(old_zone, t) != _offset(new_zone, t):
        for part in ("tasks", "loops"):
            obj = getattr(app, part, None)
            if obj is not None and hasattr(obj, "retime"):
                try:
                    obj.retime(old_zone, new_zone)
                except Exception:  # 重算失败不挡换时区；下一次跑完会按新时区排
                    log.exception("换时区后重算 %s 失败", part)
    return name


def _offset(z: tzinfo, ts: float):
    return datetime.fromtimestamp(ts, z).utcoffset()


def place(z: tzinfo) -> str:
    """时区给人看的地名：policy [timezone].aliases 里第一个中文地名（Asia/Shanghai → 北京）；没有就用 IANA 名最后一段，固定偏移写 UTC+8。"""
    from . import design

    key = getattr(z, "key", None)
    if key:
        for k, v in (design.policy("safety").get("timezone.aliases", {}) or {}).items():
            if v == key and _CJK.search(k) and not k.endswith("时间"):
                return k
        return key.rsplit("/", 1)[-1].replace("_", " ")
    off = datetime.now(z).utcoffset()
    m = int(off.total_seconds() // 60) if off else 0
    return f"UTC{'+' if m >= 0 else '-'}{abs(m) // 60}" + (f":{abs(m) % 60:02d}" if m % 60 else "")


def time_said(dt: datetime) -> str:
    """「北京时间 9 点」「东京时间 21:30」：按 dt 自己的时区说。"""
    hm = f"{dt.hour} 点" if dt.minute == 0 else f"{dt.hour}:{dt.minute:02d}"
    return f"{place(dt.tzinfo)}时间 {hm}"


def reminder_note(app: "App", task: dict, fired_at: datetime) -> str:
    """一次性提醒到点时：建的时候所在的时区和现在不一样，返回一句「（按北京时间 9 点定的）」；一样返回空串。"""
    made = _zone(task.get("timezone")) or fired_at.tzinfo
    cur = zone(app)
    if made is None or cur is None:
        return ""
    ts = fired_at.timestamp()
    if _offset(made, ts) == _offset(cur, ts):
        return ""
    said = time_said(datetime.fromtimestamp(ts, made))
    return f"（按{said}{' ' if said[-1].isdigit() else ''}定的）"


def routes(app) -> "list[Route]":

    async def device_timezone(p: dict, conn) -> dict:
        """端上系统时区变了（换了地方、手动改了）：不等下次握手就报。"""
        nid = conn.who.get("node_id") if conn is not None else ""
        return {"tz": report(app, nid or "", p.get("tz"))}

    return [Route("device.timezone", device_timezone, owner="U25-entry-shell", kind="write")]
