# Wave 1 数据安全与队列 / 流 / 共享算力回归：
#   - migrate_single_content 保留已有 hybrid_inputs.run、折叠的旧正文先打码、只有真要改行时才做可验证备份（失败中止且不动数据）；
#   - claim_steers / release_steers 严格按 steer_turn == turn_id 隔离；
#   - DB 升级无损迁移旧 observations（不 DROP 数据、不删 raw），备份失败 / 低磁盘 / 校验失败一律中止；
#   - CHAT_CLEARED(undone=True) 不关闭活跃 live stream，正常清空仍关闭；
#   - compute_share/link.py 的 _tell_state / _beat 在事件循环里 await bus.emit_async，不走同步 emit。
from __future__ import annotations

import asyncio
import json
import sqlite3
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace

import pytest

from pam.chat import user_input
from pam.compute_share import EVENT as SHARE_UPDATED
from pam.store.db import DB, SCHEMA_VERSION
from pam.store.events import CHAT_CLEARED
from pam.turn.turn_queue import migrate_single_content


OLD_OBSERVATIONS = """CREATE TABLE observations (
  id TEXT PRIMARY KEY, source TEXT NOT NULL, kind TEXT NOT NULL, observed_at REAL NOT NULL, text TEXT NOT NULL,
  entities TEXT NOT NULL DEFAULT '[]', raw_ref TEXT, device_id TEXT, content_hash TEXT NOT NULL UNIQUE,
  created_at REAL NOT NULL, ttl_until REAL, summarized_at REAL, event_class TEXT, event TEXT)"""


def _dumps(v) -> str:
    return json.dumps(v, ensure_ascii=False)


def _seed_queued(app, mid: str, *, text: str, meta: dict, run: dict, status: str = "queued") -> None:
    app.session_store.add_message("main", "user", text, meta=meta, message_id=mid)
    with app.db.write() as c:
        c.execute(
            "INSERT INTO hybrid_inputs(message_id,session_id,text,meta,status,created_at,run,sort_order,was_queued) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (mid, "main", text, _dumps(meta), status, 10.0, _dumps(run), 10.0, 1 if status == "queued" else 0),
        )


# ---------- migrate_single_content ----------

def test_migration_preserves_existing_run_and_backs_up(app):
    app.db.kv_del("migration.single_content.v1")
    run = {"steer": True, "steer_turn": "turn_A", "llm_kind": "chat.main"}
    meta = {"input": {"via": "typed"}}
    _seed_queued(app, "m_run_keep", text="排队的话", meta=meta, run=run)
    _seed_queued(app, "m_rewrite", text="旧话", meta={"input": {"via": "typed"}, "card_do": "旧模板", "card_data": "旧卡"},
                 run={"steer": True, "steer_turn": "turn_B"})

    old_meta = {"queued": True, "card_do": "旧模板", "card_data": "旧卡", "_run": {"origin": "idea"},
                "input": {"via": "click"}}
    running_run = {"origin": "idea", "idea_id": "idea_running"}
    _seed_queued(app, "m_running_old", text="正在跑", meta=old_meta, run=running_run, status="running")
    before_message = app.db.one("SELECT content, meta FROM messages WHERE message_id='m_running_old'")
    before_row = app.db.one("SELECT * FROM hybrid_inputs WHERE message_id='m_running_old'")

    migrate_single_content(app.db)

    row = app.db.one("SELECT text, meta, run, status FROM hybrid_inputs WHERE message_id='m_run_keep'")
    assert row["run"] and json.loads(row["run"]) == run  # 原有 run 一个字段都不能丢
    assert row["text"] == "排队的话" and json.loads(row["meta"]) == meta and row["status"] == "queued"
    assert app.db.one("SELECT content, meta FROM messages WHERE message_id='m_run_keep'") == {
        "content": "排队的话", "meta": _dumps(meta)}
    # 正在跑的行整体原样保留（run / 状态 / 正文都不动）
    assert app.db.one("SELECT content, meta FROM messages WHERE message_id='m_running_old'") == before_message
    assert app.db.one("SELECT * FROM hybrid_inputs WHERE message_id='m_running_old'") == before_row
    assert app.db.kv_get("migration.single_content.v1") == "done"
    backups = list((app.db.path.parent / "backups").glob("pre-upgrade-*.db"))
    assert backups
    with sqlite3.connect(backups[-1]) as backup:
        assert backup.execute("SELECT run FROM hybrid_inputs WHERE message_id='m_run_keep'").fetchone()[0] == _dumps(run)


@pytest.mark.parametrize("pass_redactor", [False, True])
def test_migration_redacts_secrets_in_legacy_metadata(app, pass_redactor):
    app.db.kv_del("migration.single_content.v1")
    api_key = "sk-proj-" + "A1b2C3d4E5f6G7h8I9j0K1l2"
    meta = {
        "input": {"via": "click"},
        "card_do": "旧模板",
        "card_data": "卡片里的接口 key：" + api_key,
        "_run": {"queued": True, "extra_system": "灵感里的支付密码是 123456"},
    }
    _seed_queued(app, "m_secret", text="帮我看看", meta=meta, run={})

    if pass_redactor:
        migrate_single_content(app.db, redactor=app.redactor, lang="zh")
    else:
        migrate_single_content(app.db)  # 直接调用的单元测试没有 App：退回默认 Redactor 也要遮

    row = app.db.one("SELECT text, meta FROM hybrid_inputs WHERE message_id='m_secret'")
    msg = app.db.one("SELECT content FROM messages WHERE message_id='m_secret'")
    for text in (row["text"], msg["content"]):
        assert "帮我看看" in text and "卡片里的接口 key" in text and "灵感里的支付密码是" in text
        assert api_key not in text and "123456" not in text
    assert row["text"] == msg["content"]  # 两张表写的是同一份打码后的正文
    assert not {"card_do", "card_data", "_run"} & json.loads(row["meta"]).keys()


def test_migration_merges_old_run_without_overwriting_existing_fields(app):
    app.db.kv_del("migration.single_content.v1")
    quote = user_input.untrusted("卡片", "待办内容")
    meta = {"input": user_input.source("click", {"card": "m_merge"}, tainted=True),
            "card_do": "旧模板", "card_data": quote,
            "_run": {"queued": True, "origin": "idea", "idea_id": "idea1", "llm_kind": "old", "extra_system": "选中的旧灵感"}}
    existing_run = {"steer": True, "steer_turn": "turn_A", "llm_kind": "chat.main", "origin": "chat"}
    _seed_queued(app, "m_merge", text="好", meta=meta, run=existing_run)

    migrate_single_content(app.db)

    row = app.db.one("SELECT text, meta, run FROM hybrid_inputs WHERE message_id='m_merge'")
    merged = json.loads(row["run"])
    assert merged["steer"] is True and merged["steer_turn"] == "turn_A"
    assert merged["llm_kind"] == "chat.main" and merged["origin"] == "chat"  # 已有值优先
    assert merged["queued"] is True and merged["idea_id"] == "idea1"  # 只补旧值里缺的键
    meta_after = json.loads(row["meta"])
    assert not {"card_do", "card_data", "_run"} & meta_after.keys()
    assert "待办内容" in row["text"] and "选中的旧灵感" in row["text"]
    assert meta_after["input"]["tainted"] is True


def test_migration_with_only_running_history_stamps_marker_without_backup(app, monkeypatch):
    app.db.kv_del("migration.single_content.v1")
    run = {"steer": True, "steer_turn": "turn_A", "llm_kind": "chat.main"}
    _seed_queued(app, "m_running_only", text="正在跑", meta={"input": {"via": "typed"}}, run=run, status="running")
    def boom(version):
        raise RuntimeError("disk full")
    monkeypatch.setattr(app.db, "_pre_upgrade_backup", boom)
    migrate_single_content(app.db)
    row = app.db.one("SELECT text, meta, run, status FROM hybrid_inputs WHERE message_id='m_running_only'")
    assert json.loads(row["run"]) == run and row["status"] == "running" and row["text"] == "正在跑"
    assert app.db.one("SELECT run, status FROM hybrid_inputs WHERE message_id='m_running_only'") == {
        "run": _dumps(run), "status": "running"}
    assert app.db.kv_get("migration.single_content.v1") == "done"
    assert not list((app.db.path.parent / "backups").glob("pre-upgrade-*.db"))


def test_migration_completed_only_history_stamps_marker_without_backup(app, monkeypatch):
    app.db.kv_del("migration.single_content.v1")
    _seed_queued(app, "m_done", text="已经回过的旧消息", meta={"input": {"via": "typed"}}, run={"origin": "chat"},
                 status="succeeded")
    before = app.db.one("SELECT * FROM hybrid_inputs WHERE message_id='m_done'")

    def boom(version):
        raise RuntimeError("disk full")
    monkeypatch.setattr(app.db, "_pre_upgrade_backup", boom)
    migrate_single_content(app.db)

    assert app.db.kv_get("migration.single_content.v1") == "done"
    assert app.db.one("SELECT * FROM hybrid_inputs WHERE message_id='m_done'") == before
    assert not list((app.db.path.parent / "backups").glob("pre-upgrade-*.db"))


@pytest.mark.parametrize("failure", ["none", "raise"])
def test_migration_aborts_cleanly_if_backup_fails(app, monkeypatch, failure):
    app.db.kv_del("migration.single_content.v1")
    run = {"steer": True, "steer_turn": "turn_A"}
    _seed_queued(app, "m_backup_fail", text="排队的话", meta={"input": {"via": "typed"}, "card_data": "旧卡"}, run=run)
    if failure == "none":
        monkeypatch.setattr(app.db, "_pre_upgrade_backup", lambda version: None)
    else:
        def boom(version):
            raise RuntimeError("disk full")
        monkeypatch.setattr(app.db, "_pre_upgrade_backup", boom)
    before = app.db.all("SELECT * FROM hybrid_inputs")
    with pytest.raises(RuntimeError, match="备份失败"):
        migrate_single_content(app.db)
    assert app.db.all("SELECT * FROM hybrid_inputs") == before
    assert app.db.kv_get("migration.single_content.v1") is None


# ---------- claim_steers / release_steers ----------

def test_claim_and_release_steers_are_scoped_by_turn_id(app):
    q = app.agent.queue
    mids = {turn: q.queue_input("main", f"给{turn}", {}, run={"steer": True, "steer_turn": turn}, queued=True)
            for turn in ("turn_A", "turn_B", "turn_C")}

    claimed_a = q.claim_steers("main", "turn_A")
    assert [r["message_id"] for r in claimed_a] == [mids["turn_A"]]
    assert q.claim_steers("main", "turn_A") == []
    for turn in ("turn_B", "turn_C"):
        row = app.db.one("SELECT status, run FROM hybrid_inputs WHERE message_id=?", (mids[turn],))
        assert row["status"] == "queued"
        assert json.loads(row["run"])["steer_turn"] == turn

    # release 只动 turn_B，不能顺手把 turn_C 的待并入标记也清掉
    assert q.release_steers("main", "turn_B") == [mids["turn_B"]]
    b_row = app.db.one("SELECT status, run, was_queued FROM hybrid_inputs WHERE message_id=?", (mids["turn_B"],))
    assert b_row["status"] == "queued" and b_row["was_queued"] == 1
    assert "steer" not in json.loads(b_row["run"]) and "steer_turn" not in json.loads(b_row["run"])
    c_row = app.db.one("SELECT status, run FROM hybrid_inputs WHERE message_id=?", (mids["turn_C"],))
    assert c_row["status"] == "queued" and json.loads(c_row["run"])["steer"] is True
    assert json.loads(c_row["run"])["steer_turn"] == "turn_C"
    assert app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (mids["turn_A"],))["status"] == "succeeded"

    claimed_c = q.claim_steers("main", "turn_C")
    assert [r["message_id"] for r in claimed_c] == [mids["turn_C"]]


def test_release_steers_does_not_release_another_turn(app):
    q = app.agent.queue
    mid_a = q.queue_input("main", "A 的话", {}, run={"steer": True, "steer_turn": "turn_A"}, queued=True)
    mid_b = q.queue_input("main", "B 的话", {}, run={"steer": True, "steer_turn": "turn_B"}, queued=True)
    assert q.release_steers("main", "turn_B") == [mid_b]
    a_run = json.loads(app.db.one("SELECT run FROM hybrid_inputs WHERE message_id=?", (mid_a,))["run"])
    assert a_run["steer"] is True and a_run["steer_turn"] == "turn_A"


# ---------- DB 升级：不再清空 observations / raw，备份失败即中止 ----------

def _old_v0(path: Path) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            "CREATE TABLE sessions (session_id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT, parent_id TEXT, "
            "context TEXT NOT NULL DEFAULT '{}', summary TEXT NOT NULL DEFAULT '', pinned INTEGER NOT NULL DEFAULT 0, "
            "archived INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL);"
            "INSERT INTO sessions(session_id, kind, created_at, updated_at) VALUES('main','main',1,1);")
        conn.commit()
    finally:
        conn.close()


def _legacy_v1_with_observations(path: Path) -> None:
    DB(path).close()
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            "DROP TABLE observation_bodies; DROP TABLE observations;" + OLD_OBSERVATIONS + ";"
            "INSERT INTO observations(id, source, kind, observed_at, text, raw_ref, content_hash, created_at)"
            " VALUES('o1','mac.fs','file.meta',1,'旧正文', 'raw:mac.fs/a.txt','h1',1);"
            "INSERT INTO ingest_sources(source, platform, origin, items_count, created_at, updated_at)"
            " VALUES('mac.fs','macos','file:mac.fs',7,1,1);"
            "PRAGMA user_version=1;")
        conn.commit()
    finally:
        conn.close()
    for rel in ("raw/mac.fs/a.txt", "raw/chat.uploads/f1.media.json"):
        (path.parent / rel).parent.mkdir(parents=True, exist_ok=True)
        (path.parent / rel).write_text("x")


def test_legacy_db_upgrade_preserves_observations_and_raw(tmp_path):
    path = tmp_path / "pam.db"
    _legacy_v1_with_observations(path)
    db = DB(path)
    try:
        assert db.one("PRAGMA user_version")["user_version"] == SCHEMA_VERSION == 3
        cols = {r["name"] for r in db.all("PRAGMA table_info(observations)")}
        assert "text" not in cols
        assert db.one("SELECT COUNT(*) AS n FROM observations")["n"] == 1
        assert db.one("SELECT text FROM observation_bodies WHERE obs_id='o1'")["text"] == "旧正文"
        assert db.one("SELECT id, source, kind, raw_ref FROM observations")["raw_ref"] == "raw:mac.fs/a.txt"
        assert db.one("SELECT items_count FROM ingest_sources WHERE source='mac.fs'")["items_count"] == 7
    finally:
        db.close()
    assert (tmp_path / "raw" / "mac.fs" / "a.txt").exists()  # raw 原件不再删
    assert (tmp_path / "raw" / "chat.uploads" / "f1.media.json").exists()
    [pre] = list((tmp_path / "backups").glob("pre-upgrade-v1-*.db"))
    with sqlite3.connect(pre) as backup:
        assert backup.execute("PRAGMA user_version").fetchone()[0] == 1
        assert backup.execute("SELECT text FROM observations WHERE id='o1'").fetchone()[0] == "旧正文"


def test_db_upgrade_aborts_on_low_disk_backup(tmp_path, monkeypatch):
    import pam.store.db as dbm

    p = tmp_path / "pam.db"
    _old_v0(p)
    du = namedtuple("du", "total used free")
    monkeypatch.setattr(dbm.shutil, "disk_usage", lambda _: du(10, 10, 0))
    with pytest.raises(dbm.PreUpgradeBackupError):
        DB(p)
    conn = sqlite3.connect(p)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
        assert conn.execute("SELECT session_id FROM sessions").fetchall() == [("main",)]
    finally:
        conn.close()
    assert not list((tmp_path / "backups").glob("pre-upgrade-*"))


def test_db_upgrade_aborts_on_backup_write_failure(tmp_path, monkeypatch):
    import pam.store.db as dbm

    p = tmp_path / "pam.db"
    _old_v0(p)
    real = sqlite3.connect

    def boom(path, *a, **k):
        if str(path).endswith(".part"):
            raise sqlite3.OperationalError("disk I/O error")
        return real(path, *a, **k)

    monkeypatch.setattr(dbm.sqlite3, "connect", boom)
    with pytest.raises(dbm.PreUpgradeBackupError):
        DB(p)
    monkeypatch.undo()
    conn = sqlite3.connect(p)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
        assert conn.execute("SELECT session_id FROM sessions").fetchall() == [("main",)]
    finally:
        conn.close()
    assert not list((tmp_path / "backups").glob("*.part"))
    assert not list((tmp_path / "backups").glob("pre-upgrade-*"))


def test_db_upgrade_aborts_when_backup_verification_fails(tmp_path, monkeypatch):
    import pam.store.db as dbm

    p = tmp_path / "pam.db"
    _old_v0(p)
    real = sqlite3.connect

    class FakeResult:
        def fetchall(self):
            return [("corrupt",)]

    class FakeCheck:
        def execute(self, *a, **k):
            return FakeResult()

        def close(self):
            pass

    def fake_connect(path, *a, **k):
        if str(path).endswith(".part") and Path(path).exists():
            return FakeCheck()
        return real(path, *a, **k)

    monkeypatch.setattr(dbm.sqlite3, "connect", fake_connect)
    with pytest.raises(dbm.PreUpgradeBackupError, match="校验失败"):
        DB(p)
    monkeypatch.undo()
    conn = sqlite3.connect(p)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
        assert conn.execute("SELECT session_id FROM sessions").fetchall() == [("main",)]
    finally:
        conn.close()
    assert not list((tmp_path / "backups").glob("*.part"))
    assert not list((tmp_path / "backups").glob("pre-upgrade-*"))


# ---------- CHAT_CLEARED.undone ----------

class _FakeStream:
    def __init__(self, sid: str, mid: str):
        self.identity = {"session_id": sid, "message_id": mid, "generation": "g1", "turn_id": "t1"}
        self.start_seq = 1
        self.closed: list[str] = []

    def close(self, status: str) -> None:
        self.closed.append(status)


def test_chat_cleared_undone_keeps_active_stream_alive(app):
    bus = app.bus
    main_stream, other_stream = _FakeStream("main", "m_main"), _FakeStream("other", "m_other")
    bus._streams["m_main"] = main_stream
    bus._streams["m_other"] = other_stream
    try:
        bus._dispatch_now({"type": "event", "event": CHAT_CLEARED,
                           "payload": {"session_id": "main", "undone": True}, "seq": 10})
        assert main_stream.closed == [] and other_stream.closed == []

        bus._dispatch_now({"type": "event", "event": CHAT_CLEARED,
                           "payload": {"session_id": "main"}, "seq": 11})
        assert main_stream.closed == ["deleted"]
        assert other_stream.closed == []
    finally:
        bus._streams.pop("m_main", None)
        bus._streams.pop("m_other", None)


# ---------- compute_share/link.py 异步发事件 ----------

class _BusSpy:
    def __init__(self):
        self.async_calls: list[tuple[str, dict]] = []
        self.sync_calls: list[tuple[str, dict]] = []

    async def emit_async(self, type_: str, payload: dict) -> dict:
        self.async_calls.append((type_, payload))
        await asyncio.sleep(0)
        return {"type": "event", "event": type_, "payload": payload, "seq": 1}

    def emit(self, type_: str, payload: dict) -> dict:
        self.sync_calls.append((type_, payload))
        raise AssertionError("link.py 不能在事件循环里同步 bus.emit")


async def test_compute_share_tell_state_awaits_emit_async():
    import pam.compute_share.link as lk

    bus = _BusSpy()
    link = lk.ShareLink(SimpleNamespace(bus=bus))
    link._reported_connected = True  # 让 False 状态真翻转一次
    await link._tell_state()
    assert bus.sync_calls == []
    assert bus.async_calls == [(SHARE_UPDATED, {"relay_connected": False})]
    assert link._reported_connected is False


async def test_compute_share_beat_awaits_emit_async(monkeypatch):
    import pam.compute_share.link as lk

    class WS:
        closed = False
        close_code = 1000

        def __init__(self):
            self.sent: list[dict] = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def send_str(self, data: str):
            self.sent.append(json.loads(data))

        async def close(self):
            self.closed = True

        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

    class Session:
        def __init__(self, ws: WS):
            self.ws = ws

        async def ws_connect(self, url: str, **kw):
            return self.ws

    bus = _BusSpy()
    svc = SimpleNamespace(
        bus=bus,
        relay_url=lambda: "https://relay.example",
        identity=SimpleNamespace(host_id="host", connect_query=lambda: "q=1"),
        sync_frame=lambda: {"t": "sync", "shares": []},
        usage_frame=lambda: {"shares": []},
        next_relay=lambda: None,
        forward=SimpleNamespace(cancel_share_all=lambda: None),
    )
    link = lk.ShareLink(svc)
    link._st = {"delay": lk.BACKOFF_START, "idx": 0, "fails": 0}

    async def gate(self, *, with_sharing=False):
        return True, [{"share_id": "s1"}]

    monkeypatch.setattr(lk.ShareLink, "_read_gate", gate)
    monkeypatch.setattr(lk, "tune_socket", lambda ws: [])
    ws = WS()
    delay = await asyncio.wait_for(link._beat(asyncio.Event(), [None], {None: Session(ws)}), 2)
    assert delay == lk.BACKOFF_START
    assert ws.sent and ws.sent[0]["t"] == "sync"
    assert bus.sync_calls == []
    assert [p["relay_connected"] for _, p in bus.async_calls] == [True, False]
    await asyncio.sleep(0)  # 收掉取消的保活任务，避免 pending task 警告
