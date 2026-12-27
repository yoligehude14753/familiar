# 补推表 events 的瘦身与保留（retention.py，资源审计 2026-11-12 A1 / B1）：event.in 不带原文、旧行升级去原文（分批、幂等）、
# 保留期（14 天且至少 5 万行，按 seq 前缀分批删）、删会话走 session_id 索引、WAL 上限、网关不把 event.in 推给端、唤醒队列不攒事件。
# 跑：uv run pytest tests/test_retention.py
from __future__ import annotations

import asyncio
import json
import time

from conftest import internal_events

from pam.store import retention
from pam.store import agent_sessions
from pam.store.db import DB
from pam.store.events import DELTA_MESSAGE_START, DELTA_TURN_DONE, EventBus
from pam.ingest.inbox import EVENT_IN, wire_event

T0 = 1_800_000_000.0  # 假时钟：不看真实现在
DAY = 86400.0


def notif(**kw):
    base = {"key": "0|com.tencent.mm|1", "package": "com.tencent.mm", "app_name": "微信", "title": "LL", "text": "家里水快喝完了，是不是要买水了",
            "conversation": "LL", "is_group": False, "messages": [{"sender": "LL", "text": "家里水快喝完了，是不是要买水了"}],
            "category": "msg", "ongoing": False, "posted_at": "2026-11-11T01:07:06+08:00", "actions": [], "can_reply": True}
    return {**base, **kw}


def policy(monkeypatch, **kw):
    vals = {"events.batch": 7, "events.pause_ms": 0, "events.migrate_batch": 2, **kw}
    monkeypatch.setattr(retention, "pol", lambda k, d: vals.get(k, d))


def add(db: DB, type_: str, payload: dict, ts: float, sid_col: bool = True) -> int:
    with db.write() as c:
        sid = payload.get("session_id") if sid_col else None
        return c.execute("INSERT INTO events(origin_core,type,payload,ts,session_id) VALUES('local',?,?,?,?)",
                         (type_, json.dumps(payload, ensure_ascii=False), ts, sid)).lastrowid


async def test_event_in_has_no_original_text_but_subscribers_do(app):
    app.modules.set("phone", True)
    seen = []
    app.inbox.on(seen.append)
    long = "这是一段很长的通知正文。" * 100
    a = app.inbox.inject("android.notifications", notif(text=long, messages=[{"sender": "LL", "text": long}]))
    assert a["added"] == 1
    assert not app.db.all("SELECT 1 FROM events WHERE type=?", (EVENT_IN,))  # 只在进程内传，不写 events 表、不推给端
    p = internal_events(app, EVENT_IN)[-1]
    assert "text" not in p and "body" not in p and "context" not in p
    assert p["obs_id"] == a["obs_id"] and p["source"] == "android.notifications" and p["observed_at"] and p["actor"] == "LL"
    assert len(p["summary"]) <= 200 and p["summary"].startswith("这是一段很长的通知正文")
    # 进程内订阅者（主动触发）照旧拿原文；原文在冷表 observation_bodies 里
    assert seen and seen[0]["body"] == long and long in seen[0]["text"]
    assert long in app.db.one("SELECT text FROM observation_bodies WHERE obs_id=?", (a["obs_id"],))["text"]


def test_wire_event_is_idempotent():
    p = {"obs_id": "o1", "source": "s", "kind": "k", "text": "正文" * 300, "body": "一句话", "context": [{"a": 1}], "replay": False}
    once = wire_event(p)
    assert once["summary"] == "一句话" and "text" not in once
    assert wire_event(once) == once


def test_prune_keeps_recent_days_and_min_rows_by_seq_prefix(tmp_path, monkeypatch):
    policy(monkeypatch, **{"events.keep_days": 14, "events.keep_rows": 10})
    db = DB(tmp_path / "pam.db")
    for i in range(30):  # 30 条 20 天前的
        add(db, "delta.text_append", {"session_id": "s", "i": i}, T0 - 20 * DAY + i)
    for i in range(5):  # 5 条 1 天前的
        add(db, "delta.text_append", {"session_id": "s", "j": i}, T0 - DAY + i)
    r = retention.prune_events(db, now=T0)
    left = [x["seq"] for x in db.all("SELECT seq FROM events ORDER BY seq")]
    assert r["deleted"] == 25 and r["batches"] >= 4 and len(left) == 10 and left[0] == 26  # 最新 10 行都在（5 行旧的 + 5 行新的）
    # 都在 14 天内：一行不删
    db2 = DB(tmp_path / "b.db")
    for i in range(30):
        add(db2, "delta.text_append", {"i": i}, T0 - DAY)
    assert retention.prune_events(db2, now=T0)["deleted"] == 0
    # 行数没超过下限：再旧也不删
    policy(monkeypatch, **{"events.keep_days": 14, "events.keep_rows": 100})
    assert retention.prune_events(db, now=T0 + 365 * DAY)["deleted"] == 0


def test_prune_releases_db_lock_between_batches(tmp_path, monkeypatch):
    """经主库 db.write() 分批删：每两批之间另一个线程的写事务能拿到库锁插入；新插入的和没过期的都不删。"""
    import threading

    policy(monkeypatch, **{"events.keep_days": 14, "events.keep_rows": 1})
    db = DB(tmp_path / "pam.db")
    for i in range(50):
        add(db, "delta.text_append", {"i": i}, T0 - 20 * DAY + i)
    fresh = add(db, "delta.text_append", {"fresh": 1}, T0 - DAY)
    inserted = []

    def writer_between_batches():
        worker = threading.Thread(target=lambda: inserted.append(add(db, "delta.text_append", {"between": 1}, T0)))
        worker.start()
        worker.join(2)
        assert not worker.is_alive(), "批间库锁没释放，另一个写事务进不来"

    monkeypatch.setattr(retention, "_pause", writer_between_batches)
    r = retention.prune_events(db, now=T0)
    assert r["deleted"] == 50 and r["batches"] == 8 and len(inserted) == 8  # 50 条、每批 7 条：8 批删完（第 8 批删 1 条）
    left = {x["seq"] for x in db.all("SELECT seq FROM events")}
    assert left == {fresh, *inserted}


def test_events_backlog_reports_expired_count_and_oldest(tmp_path, monkeypatch):
    policy(monkeypatch, **{"events.keep_days": 14, "events.keep_rows": 1})
    db = DB(tmp_path / "pam.db")
    assert retention.events_backlog(db, T0) == {"events_expired_backlog": 0, "events_oldest_ts": None}
    for i in range(5):
        add(db, "delta.text_append", {"i": i}, T0 - 20 * DAY + i)
    add(db, "delta.text_append", {"fresh": 1}, T0 - DAY)
    assert retention.events_backlog(db, T0) == {"events_expired_backlog": 5, "events_oldest_ts": T0 - 20 * DAY}


def test_core_stats_line_has_retention_backlog(app, caplog):
    import logging

    with caplog.at_level(logging.INFO, logger="pam.loop"):
        app.loop_monitor.log_stats("hourly")
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("core.stats "))
    row = json.loads(line.split(" ", 1)[1])
    assert "events_expired_backlog" in row and "events_oldest_ts" in row and "db_lock_wait_count" in row


def test_prune_keeps_turn_recovery_consistent(tmp_path, monkeypatch):
    """按 seq 前缀删：会话最后一条 message_start 留着，它之后的 turn_done 也一定留着，recover_turns 不会误补。"""
    policy(monkeypatch, **{"events.keep_days": 1, "events.keep_rows": 3})
    db = DB(tmp_path / "pam.db")
    add(db, DELTA_MESSAGE_START, {"session_id": "a"}, T0 - 30 * DAY)
    add(db, DELTA_TURN_DONE, {"session_id": "a"}, T0 - 30 * DAY)
    add(db, DELTA_MESSAGE_START, {"session_id": "b"}, T0 - 30 * DAY)
    add(db, DELTA_MESSAGE_START, {"session_id": "a"}, T0 - 30 * DAY)
    add(db, DELTA_TURN_DONE, {"session_id": "a"}, T0 - 30 * DAY)
    add(db, DELTA_TURN_DONE, {"session_id": "b"}, T0 - 30 * DAY)
    retention.prune_events(db, now=T0)
    q = "SELECT session_id AS sid, MAX(seq) AS seq FROM events WHERE type=? GROUP BY sid"
    done = {r["sid"]: r["seq"] for r in db.all(q, (DELTA_TURN_DONE,))}
    for r in db.all(q, (DELTA_MESSAGE_START,)):
        assert r["seq"] < done.get(r["sid"], 0)


def test_purge_session_events_use_the_session_index(tmp_path, monkeypatch):
    policy(monkeypatch)
    db = DB(tmp_path / "pam.db")
    plan = " ".join(r["detail"] for r in db.all("EXPLAIN QUERY PLAN DELETE FROM events WHERE type<>? AND session_id IN (?)", ("x", "s1")))
    assert retention.SID_INDEX in plan


async def test_purge_session_deletes_its_events(app):
    from pam.chat import sessions

    sid = "s9"
    with app.db.write() as c:
        c.execute("INSERT INTO sessions(session_id,kind,title,created_at,updated_at) VALUES(?,'side','旁聊',0,0)", (sid,))
    app.bus.emit("delta.message_done", {"session_id": sid, "message_id": "m_x", "status": "complete", "summary": "x"})
    app.bus.emit("delta.message_done", {"session_id": "main", "message_id": "m_y", "status": "complete", "summary": "y"})
    assert app.db.one("SELECT session_id FROM events WHERE type='delta.message_done' ORDER BY seq DESC LIMIT 1")["session_id"] == "main"
    sessions.purge_session(app, sid)
    left = [r["session_id"] for r in app.db.all("SELECT session_id FROM events WHERE type='delta.message_done'")]
    assert sid not in left and "main" in left


def test_tick_waits_while_user_turn_running(tmp_path, monkeypatch):
    policy(monkeypatch, **{"events.keep_days": 1, "events.keep_rows": 1})
    db = DB(tmp_path / "pam.db")
    for i in range(5):
        add(db, "delta.text_append", {"i": i}, T0 - 10 * DAY)
    busy = [True]
    app = type("A", (), {"db": db, "auth": _auth_of(db), "agent": type("G", (), {"user_turn_active": lambda self: busy[0]})()})()
    r = retention.tick(app, app.db, lambda: False, now=T0)
    assert "prune" not in r and len(r["checkpoint"]) == 3
    busy[0] = False
    assert retention.tick(app, app.db, lambda: False, now=T0)["prune"]["deleted"] == 4


def test_journal_size_limit_set(tmp_path):
    db = DB(tmp_path / "pam.db")
    assert db.conn.execute("PRAGMA journal_size_limit").fetchone()[0] == 64 << 20  # 写连接上设的；读连接池里的连接不设


async def test_wake_queue_never_accumulates(tmp_path):
    bus = EventBus(DB(tmp_path / "pam.db"))
    wake, full = bus.subscribe(wake=True), bus.subscribe()
    for i in range(100):
        bus.emit("feed.updated", {"i": i})
    assert wake.qsize() == 1 and full.qsize() == 100


async def test_gateway_pump_skips_event_in(tmp_path):
    from pam.entry.gateway import Gateway

    db = DB(tmp_path / "pam.db")
    bus = EventBus(db)
    bus.emit(EVENT_IN, {"obs_id": "o1", "summary": "x"})
    bus.emit("feed.updated", {"n": 1})
    sent = []

    class Conn:
        async def room(self, frac=0.5):
            pass

        async def send(self, ev):
            sent.append(ev["event"])
            raise ConnectionError  # 收到一条就断开，结束推送循环

    fake = type("G", (), {"bus": bus})()
    await asyncio.wait_for(Gateway._pump(fake, Conn(), bus.subscribe(wake=True), 0), 5)
    assert sent == ["feed.updated"]


def add_token(db: DB, h: str, node: str, expires_at: float, revoked: int = 0, kind: str = "refresh") -> None:
    with db.write() as c:
        c.execute("INSERT INTO auth_tokens(token_hash,kind,node_id,platform,display_name,expires_at,revoked,created_at,internal) VALUES(?,?,?,?,?,?,?,?,0)",
                  (h, kind, node, "web", node, expires_at, revoked, expires_at - 100))


def _auth_of(db: DB):
    from pam.identity.auth import Auth

    return Auth(type("A", (), {"db": db})(), db, None, None)


def test_prune_auth_tokens_only_removes_long_expired_rows_revoked_or_not(tmp_path):
    db = DB(tmp_path / "pam.db")
    auth = _auth_of(db)
    add_token(db, "old-live", "a", T0 - 8 * DAY)                 # 过期 8 天：删
    add_token(db, "old-revoked", "a", T0 - 30 * DAY, revoked=1)  # 过期 30 天、已吊销：删
    add_token(db, "old-access", "b", T0 - 9 * DAY, kind="access")
    add_token(db, "fresh-expired", "a", T0 - 6 * DAY)            # 过期不到 7 天：留（刷新被拒的日志要靠它分类）
    add_token(db, "rotated", "a", T0 + 60 * DAY, revoked=1)      # 已吊销但还没过期：留（旧副本来了要认得出是「已被轮换」）
    add_token(db, "valid", "a", T0 + 60 * DAY)
    assert auth.purge_expired(T0) == {"deleted": 3}
    assert {r["token_hash"] for r in db.all("SELECT token_hash FROM auth_tokens")} == {"fresh-expired", "rotated", "valid"}
    assert auth.purge_expired(T0)["deleted"] == 0       # 幂等
    assert auth.purge_expired(T0, days=0)["deleted"] == 0  # 0 = 不清
    assert auth.purge_expired(T0 + 365 * DAY)["deleted"] == 3  # 到期后一律清


def test_daily_prunes_auth_tokens_once_a_day(tmp_path):
    db = DB(tmp_path / "pam.db")
    add_token(db, "old", "a", T0 - 20 * DAY)
    app = type("A", (), {"db": db})()
    app.auth = _auth_of(db)
    assert retention.daily(app, app.db, T0)["auth_tokens"] == {"deleted": 1}
    add_token(db, "old2", "a", T0 - 20 * DAY)
    assert retention.daily(app, app.db, T0 + 3600) is None  # 一天一次
    assert retention.daily(app, app.db, T0 + DAY + 1)["auth_tokens"] == {"deleted": 1}


def test_has_tokens_ignores_expired_rows_but_counts_revoked_unexpired(app):
    t = time.time()
    add_token(app.db, "x-expired", "gone-1", t - 10)
    assert not app.auth.has_tokens("gone-1")                        # 过期的行不算「这台设备存在」
    add_token(app.db, "x-revoked", "gone-2", t + 3600, revoked=1)
    assert app.auth.has_tokens("gone-2") and not app.auth.has_live_tokens("gone-2")  # 刚被吊销、还没过期：认得出，但不是登录着
    add_token(app.db, "x-live", "gone-3", t + 3600)
    assert app.auth.has_tokens("gone-3") and app.auth.has_live_tokens("gone-3")


def test_daily_sweeps_expired_screenshots_only(tmp_path):
    """C09-05：computer/shots/ 里过了 shots_days 的截图每天清；没过期的、目录外的用户文件、指向外面的符号链接目标一个不动。"""
    import os

    db = DB(tmp_path / "pam.db")
    ws_root = tmp_path / "ws"
    shots = ws_root / retention.SHOTS_DIR
    shots.mkdir(parents=True)
    old, fresh = shots / "old.png", shots / "fresh.png"
    old.write_bytes(b"x" * 10)
    fresh.write_bytes(b"y" * 5)
    os.utime(old, (T0 - 10 * DAY, T0 - 10 * DAY))
    os.utime(fresh, (T0 - 3600, T0 - 3600))
    mine = ws_root / "computer" / "notes.png"  # 同级目录里用户自己的文件，再旧也不归这条清理
    mine.write_bytes(b"u")
    os.utime(mine, (T0 - 100 * DAY, T0 - 100 * DAY))
    outside = tmp_path / "photo.png"  # 工作区外的真实数据，经符号链接挂进 shots/
    outside.write_bytes(b"real")
    link = shots / "link.png"
    link.symlink_to(outside)
    os.utime(link, (T0 - 10 * DAY, T0 - 10 * DAY), follow_symlinks=False)
    app = type("A", (), {"db": db, "ws": type("W", (), {"root": ws_root})()})()
    app.auth = _auth_of(db)
    out = retention.daily(app, app.db, T0)
    assert out["shots"]["files"] == 2 and out["shots"]["bytes"] >= 10
    assert not old.exists() and not os.path.lexists(link)
    assert fresh.read_bytes() == b"y" * 5 and mine.read_bytes() == b"u" and outside.read_bytes() == b"real"
    assert shots.is_dir()  # 目录本身留着


def test_shots_days_zero_keeps_everything(tmp_path, monkeypatch):
    import os

    policy(monkeypatch, **{"workspace.shots_days": 0})
    shots = tmp_path / retention.SHOTS_DIR
    shots.mkdir(parents=True)
    f = shots / "a.png"
    f.write_bytes(b"z")
    os.utime(f, (T0 - 365 * DAY, T0 - 365 * DAY))
    assert retention.sweep_tmp(shots, T0, float(retention.pol("workspace.shots_days", 3))) == {"files": 0, "bytes": 0}
    assert f.exists()


def _tree_bytes(*paths):
    return sum(
        p.stat().st_size
        for root in paths
        for p in ([root] if root.is_file() else [x for x in root.rglob("*") if x.is_file()])
    )


def _snapshot_dir(backups, name, payload: bytes, created=None, mtime=None):
    import os

    d = backups / name
    d.mkdir(parents=True)
    (d / "pam.db").write_bytes(payload)
    if created is not None:
        (d / "manifest.json").write_text(json.dumps({"created_at": created}), encoding="utf-8")
    if mtime is not None:
        for item in [d, *d.rglob("*")]:
            os.utime(item, (mtime, mtime))
    return d


def _backup_file(backups, name: str, payload: bytes, mtime: float):
    import os

    p = backups / name
    p.write_bytes(payload)
    os.utime(p, (mtime, mtime))
    return p


def test_prune_upgrade_copies_respects_keep_days_manifest_age_and_tmp(tmp_path):
    from datetime import datetime, timezone

    backups = tmp_path / "backups"
    backups.mkdir()
    old_iso = datetime.fromtimestamp(T0 - 8 * DAY, tz=timezone.utc).isoformat()
    fresh_iso = datetime.fromtimestamp(T0 - 2 * DAY, tz=timezone.utc).isoformat()
    old_iso_dir = _snapshot_dir(backups, "migration-v2-v3-old-iso", b"a" * 100, created=old_iso)
    old_float_dir = _snapshot_dir(backups, "migration-v2-v3-old-float", b"b" * 60, created=T0 - 8 * DAY)
    old_ms_dir = _snapshot_dir(backups, "migration-v2-v3-old-ms", b"c" * 40, created=int((T0 - 8 * DAY) * 1000))
    fresh_dir = _snapshot_dir(backups, "migration-v2-v3-fresh", b"f" * 50, created=fresh_iso)
    old_pre = _backup_file(backups, "pre-upgrade-v2-20200101-000000.db", b"d" * 30, T0 - 8 * DAY)
    fresh_pre = _backup_file(backups, "pre-upgrade-v2-20261201-000000.db", b"e" * 20, T0 - 2 * DAY)
    old_pre_dir = _snapshot_dir(backups, "pre-upgrade-v1-20200101-000000.db", b"g" * 20, mtime=T0 - 8 * DAY)
    tmp_dir = _snapshot_dir(backups, "migration-v2-v3-old.tmp", b"t" * 10, created=old_iso)
    tmp_file = _backup_file(backups, "pre-upgrade-v1-old.db.tmp", b"u" * 10, T0 - 8 * DAY)

    expected_bytes = _tree_bytes(old_iso_dir, old_float_dir, old_ms_dir, old_pre, old_pre_dir)
    result = agent_sessions.prune_upgrade_copies(tmp_path, T0, 7)

    assert result == {"removed": 5, "bytes": expected_bytes}
    assert not old_iso_dir.exists() and not old_float_dir.exists() and not old_ms_dir.exists()
    assert not old_pre.exists() and not old_pre_dir.exists()
    assert fresh_dir.is_dir() and fresh_pre.is_file()
    assert tmp_dir.is_dir() and tmp_file.is_file()


def test_prune_upgrade_copies_rejects_symlinked_backup_root_and_entries(tmp_path):
    import os

    outside_root = tmp_path / "outside-root"
    outside_root.mkdir()
    outside_old_dir = _snapshot_dir(outside_root, "migration-v2-v3-old", b"a" * 30, created=T0 - 30 * DAY)
    outside_old_file = _backup_file(outside_root, "pre-upgrade-v2-20200101-000000.db", b"b" * 20, T0 - 30 * DAY)
    data_root = tmp_path / "data-root"
    data_root.mkdir()
    root_link = data_root / "backups"
    root_link.symlink_to(outside_root, target_is_directory=True)

    assert agent_sessions.prune_upgrade_copies(data_root, T0, 7) == {"removed": 0, "bytes": 0}
    assert root_link.is_symlink()
    assert outside_old_dir.is_dir() and (outside_old_dir / "pam.db").is_file()
    assert outside_old_file.is_file()

    outside_entry = tmp_path / "outside-entry"
    outside_entry.mkdir()
    outside_payload = _backup_file(outside_entry, "pam.db", b"keep-dir", T0 - 30 * DAY)
    outside_file = tmp_path / "outside-file.db"
    outside_file.write_bytes(b"keep-file")
    os.utime(outside_file, (T0 - 30 * DAY, T0 - 30 * DAY))
    data_entries = tmp_path / "data-entries"
    entries_backups = data_entries / "backups"
    entries_backups.mkdir(parents=True)
    entry_dir_link = entries_backups / "migration-v2-v3-link"
    entry_dir_link.symlink_to(outside_entry, target_is_directory=True)
    entry_file_link = entries_backups / "pre-upgrade-v2-link.db"
    entry_file_link.symlink_to(outside_file)
    for link in (entry_dir_link, entry_file_link):
        os.utime(link, (T0 - 30 * DAY, T0 - 30 * DAY), follow_symlinks=False)

    assert agent_sessions.prune_upgrade_copies(data_entries, T0, 7) == {"removed": 0, "bytes": 0}
    assert entry_dir_link.is_symlink() and entry_file_link.is_symlink()
    assert outside_payload.read_bytes() == b"keep-dir"
    assert outside_file.read_bytes() == b"keep-file"


def test_prune_upgrade_copies_nan_created_at_falls_back_to_mtime(tmp_path):
    backups = tmp_path / "backups"
    backups.mkdir()
    fresh_dir = _snapshot_dir(
        backups, "migration-v2-v3-nan", b"n" * 20,
        created=float("nan"), mtime=T0 - DAY,
    )

    assert agent_sessions.prune_upgrade_copies(tmp_path, T0, 7) == {"removed": 0, "bytes": 0}
    assert fresh_dir.is_dir() and (fresh_dir / "pam.db").is_file()


def test_daily_prunes_old_migration_snapshots_and_keeps_recent(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    policy(monkeypatch, **{"migration_backups.keep_days": 7})
    backups = tmp_path / "backups"
    backups.mkdir()
    old_iso = datetime.fromtimestamp(T0 - 8 * DAY, tz=timezone.utc).isoformat()
    old_dir = _snapshot_dir(backups, "migration-v2-v3-old", b"a" * 40, created=old_iso)
    fresh_dir = _snapshot_dir(backups, "migration-v2-v3-fresh", b"b" * 40, created=T0 - DAY)
    old_file = _backup_file(backups, "pre-upgrade-v2-20200101-000000.db", b"c" * 30, T0 - 8 * DAY)
    fresh_file = _backup_file(backups, "pre-upgrade-v2-20261201-000000.db", b"d" * 30, T0 - DAY)
    db = DB(tmp_path / "pam.db")
    app = type("A", (), {"db": db, "cfg": type("C", (), {"data_dir": tmp_path})()})()
    app.auth = _auth_of(db)

    out = retention.daily(app, db, T0)

    assert out["migration_backups"]["removed"] == 2 and out["migration_backups"]["bytes"] > 0
    assert not old_dir.exists() and not old_file.exists()
    assert fresh_dir.is_dir() and fresh_file.is_file()


def test_migration_backups_keep_days_zero_disables_auto_pruning(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    policy(monkeypatch, **{"migration_backups.keep_days": 0})
    backups = tmp_path / "backups"
    backups.mkdir()
    old_dir = _snapshot_dir(backups, "migration-v2-v3-old", b"a" * 20,
                            created=datetime.fromtimestamp(T0 - 30 * DAY, tz=timezone.utc).isoformat())
    old_file = _backup_file(backups, "pre-upgrade-v2-20200101-000000.db", b"b" * 20, T0 - 30 * DAY)
    assert agent_sessions.prune_upgrade_copies(tmp_path, T0, 0) == {"removed": 0, "bytes": 0}
    db = DB(tmp_path / "pam.db")
    app = type("A", (), {"db": db, "cfg": type("C", (), {"data_dir": tmp_path})()})()
    app.auth = _auth_of(db)
    out = retention.daily(app, db, T0)
    assert out["migration_backups"] == {"removed": 0, "bytes": 0}
    assert old_dir.is_dir() and old_file.is_file()


def test_forget_still_deletes_recent_migration_snapshots_immediately(tmp_path):
    from pam.mem import forget_run

    backups = tmp_path / "backups"
    backups.mkdir()
    fresh_dir = _snapshot_dir(backups, "migration-v2-v3-fresh", b"a" * 20, created=T0 - DAY)
    fresh_file = _backup_file(backups, "pre-upgrade-v2-20261201-000000.db", b"b" * 20, T0 - DAY)
    db = DB(tmp_path / "pam.db")
    adb = agent_sessions.AgentSessionsDB(tmp_path / "agent_sessions.db")
    try:
        app = type("A", (), {"db": db, "agent_db": adb})()
        assert forget_run.drop_upgrade_copies(app) == []
        assert not fresh_dir.exists() and not fresh_file.exists()
    finally:
        adb.close()
