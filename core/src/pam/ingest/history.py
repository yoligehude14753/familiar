# 历史回读（docs/design/backfill-history.md）：各端读完「近期回填」之后，把更早的数据从新到旧、分批、在后台读完。这里是 Core 这一侧：
#   节奏：每批的回应里带 {batch, wait_ms, yield}——下一批读多少条、等多久再读；用户在前台（有看得见的回合 / 刚说过话）时等 yield_s；后台总暂停时带 paused、等 paused_s（D14：历史和图片回读停下）。
#         数都在 policies/ingest.toml [history]，各端照 Core 回的做，没收到（旧 Core）用自己的默认值。
#   进度：手机在 device.data.publish（mode=history）里带 history{oldest_at, left, done}，Core 按设备记进水位 history；
#         Mac 写在 sources.publish 的水位里：h_state（reading / done）、h_oldest（秒）、h_left。图片源的进度本来就在水位（done / total / oldest）。
#   文字：sources.list 每个源的 history_text，「已读到哪一天、还剩多少」由这里拼好，网页 / 手机只显示。
from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..base import design, disk
from ..store.db import now
from . import images

if TYPE_CHECKING:
    from ..app import App


def pol(key: str, default: Any) -> Any:
    return design.policy("ingest").get(f"history.{key}", default)


def advice(app: "App") -> dict:
    """下一批历史回读的节奏。yield = 这次是在给用户让路。"""
    bg = getattr(app, "background", None)
    full = bool(disk.low(app))  # 盘快满了也让路：历史回读、AI 工具会话都是大写入。先问它：critical 一档 bg.paused() 也为真，排在后面就推不出那一次
    paused = bool(bg is not None and bg.paused())
    busy = full or paused or bool(bg is not None and bg.foreground())
    wait = float(pol("paused_s", 600.0) if paused else pol("yield_s", 60.0) if busy else pol("pause_s", 5.0))
    return {"batch": max(1, int(pol("batch", 100))), "wait_ms": int(wait * 1000), "yield": busy, "paused": paused}


def _num(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def clean(p: Any) -> dict | None:
    """手机报的 history{oldest_at 毫秒, left, done} → 存进水位的样子（oldest_at 存秒）；不是对象回 None。"""
    if not isinstance(p, dict):
        return None
    at = _num(p.get("oldest_at"))
    left = _num(p.get("left"))
    return {"oldest_at": round(at / 1000, 3) if at and at > 0 else None, "left": max(0, int(left)) if left is not None else None,
            "done": p.get("done") is True, "at": round(now(), 3)}


def progress(source: str, cursor: dict | None) -> dict | None:
    """水位里的历史回读进度 → {state: reading | done, oldest_at 秒 | None, left | None, unit: 条 | 张}；没在读历史的源回 None。
    手机按设备分开记：多台手机时最早的那天、剩下的加起来，全都读完才算读完。"""
    cur = cursor or {}
    if images.is_source(source):
        if "done" not in cur:
            return None
        total, done = _num(cur.get("total")) or 0, _num(cur.get("done")) or 0
        oldest = _num(cur.get("oldest"))
        return {"state": "done" if cur.get("state") == "done" else "reading", "oldest_at": oldest / 1000 if oldest else None,
                "left": max(0, int(total - done)), "unit": "image"}
    devs = cur.get("history")
    if isinstance(devs, dict) and devs:
        rows = [d for d in devs.values() if isinstance(d, dict)]
        if not rows:
            return None
        olds = [d["oldest_at"] for d in rows if _num(d.get("oldest_at"))]
        lefts = [int(d["left"]) for d in rows if _num(d.get("left")) is not None]
        return {"state": "done" if all(d.get("done") for d in rows) else "reading", "oldest_at": min(olds) if olds else None,
                "left": sum(lefts) if lefts else None, "unit": "item"}
    if cur.get("h_state") in ("reading", "done"):
        left = _num(cur.get("h_left"))
        return {"state": cur["h_state"], "oldest_at": _num(cur.get("h_oldest")) or None, "left": int(left) if left is not None else None,
                "unit": "item"}
    return None


def _day(app: "App", ts: float, en: bool) -> str:
    tz = getattr(getattr(app, "tasks", None), "tz", None)
    d = datetime.fromtimestamp(ts, tz)
    return f"{d:%b} {d.day}, {d.year}" if en else f"{d.year}年{d.month}月{d.day}日"


def text(app: "App", p: dict | None) -> str | None:
    """进度 → 给人看的一句：「已读到 2024年3月5日，还剩约 1,234 条」/「更早的也读完了，最早到 2024年2月21日」。没进度回 None。
    图片源前面已经有「已读 x / y 张」，这里只补读到哪一天。"""
    if not p:
        return None
    from ..base import locale

    en = locale.effective(app) == "en"
    day = _day(app, p["oldest_at"], en) if p.get("oldest_at") else None
    if p["state"] == "done":
        if p.get("unit") == "image":
            return (f"Read back to {day}" if en else f"读到 {day}") if day else None
        if day:
            return f"Everything older is read too, back to {day}" if en else f"更早的也读完了，最早到 {day}"
        return "Everything older is read too" if en else "更早的也读完了"
    left = p.get("left")
    if p.get("unit") == "image":
        return (f"Reading from newest to oldest, reached {day}" if en else f"从新往旧读，已读到 {day}") if day else None
    if day and left:
        return f"Reading further back: reached {day}, about {left:,} left" if en else f"正在往更早读：已读到 {day}，还剩约 {left:,} 条"
    if day:
        return f"Reading further back: reached {day}" if en else f"正在往更早读：已读到 {day}"
    return "Reading further back" if en else "正在往更早读"
