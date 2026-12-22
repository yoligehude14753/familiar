# Mac 采集层（macos/Sources/PamMac/Ingest*.swift，C0-3）和 ingest RPC 的对账：Swift 里的数据源 id / origin_kind 表 Core 都认，
# Mac 上报的条目形状（毫秒时间、dedup_key、带 type 的实体、[meta] 尾行、字符串游标）能落库，游标原样回来；读取关时回旧水位（Mac 据此停读），
# 整源删除后水位为空（Mac 据此清本机游标重新回填）。
from __future__ import annotations

import re
import time
from pathlib import Path

from pam.entry.rpc import Rpc

SWIFT = Path(__file__).resolve().parents[2] / "macos/Sources/PamMac/IngestCore.swift"


class Conn:
    def __init__(self, node_ids=("mac-1",)):
        self.who = {"platform": "macos", "node_id": node_ids[0]}
        self.node_ids = set(node_ids)
        self.platform = "macos"


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def brief(out: dict) -> dict:
    return {k: out[k] for k in ("added", "cursor")}


def mac_sources() -> dict[str, tuple[str, str]]:
    body = SWIFT.read_text(encoding="utf-8").split("static let contracts", 1)[1].split("]\n", 1)[0]
    return {n: (i, o) for n, i, o in re.findall(r'"(\w+)": \("([a-z0-9_.]+)", "(\w+)"\)', body)}


def item(n: int, **kw) -> dict:
    return {"kind": "browser.visit", "observed_at": 1_762_700_000_000 + n, "text": f"page {n}\n[meta] profile=Default; visit_count=3",
            "raw_ref": f"safari:Default:visit:{n}", "dedup_key": f"{n:064x}", "entities": [{"type": "url", "value": "example.com"}], **kw}


def test_swift_table_parsed():
    t = mac_sources()
    assert len(t) == 15 and t["safari"] == ("mac.safari_history", "browser") and t["files"] == ("mac.fs", "file")
    assert t["screenshots"] == ("mac.screenshots", "image") and t["pictures"] == ("mac.pictures", "image")  # 读图（docs/design/portrait.md §A）


async def test_all_mac_sources_register(app):
    r, conn = rpc(app), Conn()
    for name, (sid, origin) in mac_sources().items():
        out = await r.call("sources.register", {"source": sid, "platform": "macos", "origin_kind": origin, "permission": "granted", "state": "idle"}, conn)
        assert out["source"]["origin"] == f"{origin}:{sid}", name
    listed = {s["source"] for s in (await r.call("sources.list", {}, conn))["sources"]}
    assert {sid for sid, _ in mac_sources().values()} <= listed


async def test_mac_publish_shape_cursor_and_switches(app):
    r, conn = rpc(app), Conn()
    sid = "mac.safari_history"
    await r.call("sources.register", {"source": sid, "platform": "macos", "origin_kind": "browser"}, conn)
    cur = {"t": "780000000.5", "id": "2", "published": "2", "synced_at": "1762700000", "backfill_done": "1"}
    out = await r.call("sources.publish", {"source": sid, "items": [item(1), item(2)], "cursor": cur, "device_id": "mac-1"}, conn)
    assert out == {"added": 2, "cursor": cur, "history": out["history"]} and out["history"]["batch"] > 0
    row = app.db.one("SELECT observed_at, text, entities, raw_ref, device_id FROM observations o JOIN observation_bodies b ON b.obs_id=o.id WHERE source=? ORDER BY observed_at LIMIT 1", (sid,))
    assert row["observed_at"] == 1_762_700_000.001 and row["device_id"] == "mac-1" and row["raw_ref"] == "safari:Default:visit:1"
    assert row["text"].endswith("[meta] profile=Default; visit_count=3")
    # 同一 dedup_key 重推（Mac 推失败后整批重来）：不重复写，游标照样前进
    cur2 = {**cur, "id": "3"}
    assert brief(await r.call("sources.publish", {"source": sid, "items": [item(2), item(3)], "cursor": cur2, "device_id": "mac-1"}, conn)) == {"added": 1, "cursor": cur2}
    # 空批只记水位（回填一条都没有时 Mac 也推一次）
    cur3 = {**cur2, "synced_at": "1762700100"}
    assert brief(await r.call("sources.publish", {"source": sid, "items": [], "cursor": cur3}, conn)) == {"added": 0, "cursor": cur3}
    # 读取关：回旧水位，Mac 比对不上就停读、不推进本机游标
    await r.call("sources.set", {"source": sid, "read_enabled": False}, conn)
    off = await r.call("sources.publish", {"source": sid, "items": [item(4)], "cursor": {**cur3, "id": "4"}}, conn)
    assert brief(off) == {"added": 0, "cursor": cur3}
    # 整源删除：游标不清（Mac 不清本机游标、不从头回填），开关保留；记时间水位 deleted_at，删除前发生的再推上来不入库，之后的新数据照常收
    await r.call("sources.set", {"source": sid, "read_enabled": True}, conn)
    await r.call("sources.forget", {"source": sid}, conn)
    src = next(s for s in (await r.call("sources.list", {}, conn))["sources"] if s["source"] == sid)
    assert src["cursor"] == cur3 and src["read_enabled"] is True and src["observations"] == 0
    assert (await r.call("sources.publish", {"source": sid, "items": [item(1), item(2), item(3)], "cursor": cur, "device_id": "mac-1"}, conn))["added"] == 0
    fresh = item(5, observed_at=int(time.time() * 1000) + 60_000)
    assert (await r.call("sources.publish", {"source": sid, "items": [fresh], "cursor": cur3, "device_id": "mac-1"}, conn))["added"] == 1


async def test_mac_removed_and_long_kinds_accepted(app):
    r, conn = rpc(app), Conn()
    await r.call("sources.register", {"source": "mac.eventkit_calendar", "platform": "macos", "origin_kind": "device"}, conn)
    items = [{"kind": k, "observed_at": 1_762_700_000_000, "text": f"{k} calendar:E1", "raw_ref": "calendar:E1", "dedup_key": k}
             for k in ("calendar.event", "calendar.event.removed")]
    assert (await r.call("sources.publish", {"source": "mac.eventkit_calendar", "items": items}, conn))["added"] == 2
