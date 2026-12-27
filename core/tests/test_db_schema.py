# 库版本（one-core-p2 T-287）：新库打上 SCHEMA_VERSION；旧库升级前先留副本、备份失败中止升级、补到一半失败换回去；旧 Core 打开新库、导入新版本的包都拒绝并说明。
import json
import sqlite3
import zipfile

import pytest

import pam.datalife.data_controls as dc
from pam.store.db import DB, SCHEMA_VERSION, PreUpgradeBackupError, SchemaTooNew


def old_db(path):
    """版本号还没出现时的库：user_version 0，sessions 表缺后来补的列。"""
    c = sqlite3.connect(path)
    c.executescript("CREATE TABLE sessions (session_id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT, parent_id TEXT, "
                    "context TEXT NOT NULL DEFAULT '{}', summary TEXT NOT NULL DEFAULT '', pinned INTEGER NOT NULL DEFAULT 0, "
                    "archived INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL);"
                    "INSERT INTO sessions(session_id, kind, created_at, updated_at) VALUES('main','main',1,1);")
    c.close()


def version(path) -> int:
    c = sqlite3.connect(path)
    try:
        return c.execute("PRAGMA user_version").fetchone()[0]
    finally:
        c.close()


def cols(path, table) -> set[str]:
    c = sqlite3.connect(path)
    try:
        return {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
    finally:
        c.close()


def test_new_db_gets_version_without_backup(tmp_path):
    db = DB(tmp_path / "pam.db")
    db.close()
    assert version(tmp_path / "pam.db") == SCHEMA_VERSION
    assert not (tmp_path / "backups").exists()
    DB(tmp_path / "pam.db").close()  # 再开：同版本不再备份
    assert not (tmp_path / "backups").exists()


def test_upgrade_keeps_pre_upgrade_copy(tmp_path):
    p = tmp_path / "pam.db"
    old_db(p)
    DB(p).close()
    assert version(p) == SCHEMA_VERSION
    [pre] = list((tmp_path / "backups").glob("pre-upgrade-v0-*.db"))
    assert version(pre) == 0 and "archived_at" not in cols(pre, "sessions")
    c = sqlite3.connect(pre)
    assert c.execute("SELECT session_id FROM sessions").fetchall() == [("main",)]
    c.close()


def test_failed_upgrade_puts_old_db_back(tmp_path, monkeypatch):
    p = tmp_path / "pam.db"
    old_db(p)

    def boom(self):
        self.conn.execute("ALTER TABLE sessions ADD COLUMN depth INTEGER NOT NULL DEFAULT 0")  # 补了一半
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(DB, "_migrate", boom)
    with pytest.raises(sqlite3.OperationalError):
        DB(p)
    assert version(p) == 0 and "depth" not in cols(p, "sessions") and "kv" not in _tables(p)
    monkeypatch.undo()
    DB(p).close()  # 修好之后（新版 Core 再起）照常升级
    assert version(p) == SCHEMA_VERSION


def _tables(p):
    c = sqlite3.connect(p)
    try:
        return [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    finally:
        c.close()


def test_old_core_refuses_newer_db_untouched(tmp_path):
    p = tmp_path / "pam.db"
    old_db(p)
    c = sqlite3.connect(p)
    c.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
    c.close()
    (tmp_path / "backups").mkdir()
    (tmp_path / "backups" / f"pre-upgrade-v{SCHEMA_VERSION}-20261112-100000.db").write_bytes(b"x")
    with pytest.raises(SchemaTooNew) as e:
        DB(p)
    assert not isinstance(e.value, sqlite3.DatabaseError)  # 不能当坏库去抢救
    assert "更新版本" in str(e.value) and f"pre-upgrade-v{SCHEMA_VERSION}-20261112-100000.db" in str(e.value)
    assert _tables(p) == ["sessions"] and version(p) == SCHEMA_VERSION + 1


def test_open_db_does_not_salvage_newer_db(tmp_path):
    from pam.store import db_salvage

    p = tmp_path / "pam.db"
    old_db(p)
    c = sqlite3.connect(p)
    c.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
    c.close()
    with pytest.raises(SchemaTooNew):
        db_salvage.open_db(p)
    assert not list(tmp_path.glob("pam.db.corrupt-*"))


def test_export_records_schema_and_newer_package_refused(app, tmp_path):
    out = tmp_path / "a.zip"
    dc.build_archive(app, out)
    with zipfile.ZipFile(out) as z:
        m = json.loads(z.read("manifest.json"))
        (tmp_path / "a.db").write_bytes(z.read("pam.db"))
    assert m["schema"] == SCHEMA_VERSION and version(tmp_path / "a.db") == SCHEMA_VERSION
    dc.validate(out)

    def repack(name, manifest, db_version):
        c = sqlite3.connect(tmp_path / "a.db")
        c.execute(f"PRAGMA user_version={db_version}")
        c.close()
        q = tmp_path / name
        with zipfile.ZipFile(q, "w") as z:
            z.writestr("manifest.json", json.dumps(manifest))
            z.write(tmp_path / "a.db", "pam.db")
        return q

    with pytest.raises(dc.Unsupported, match="更新版本"):
        dc.validate(repack("m.zip", {**m, "schema": SCHEMA_VERSION + 1}, SCHEMA_VERSION))
        with pytest.raises(dc.Unsupported, match="更新版本"):
            dc.validate(repack("d.zip", {k: v for k, v in m.items() if k != "schema"}, SCHEMA_VERSION + 1))
        old_m = {k: v for k, v in m.items() if k not in ("schema", "agent_schema", "contents")}
        old_m["contents"] = {k: v for k, v in (m.get("contents") or {}).items() if k != "agent_sessions"}
        dc.validate(repack("o.zip", old_m, 0))  # 加版本号之前导出的包照常能恢复


# ---------- T-288：导出包超过恢复上限时导出页先说明 ----------

def test_export_reports_whether_restore_fits(app, monkeypatch):
    from pam.ingest import uploads

    r = dc.make_export(app)
    assert r["restore"]["ok"] is True and r["restore"]["upload_limit"] == uploads.MAX_RESUMABLE_BYTES and r["restore"]["unzipped"] > 0
    monkeypatch.setattr(uploads, "MAX_RESUMABLE_BYTES", 1)
    assert dc.make_export(app)["restore"]["ok"] is False
    monkeypatch.undo()
    monkeypatch.setattr(dc, "UNZIP_MAX", 10)
    assert dc.make_export(app)["restore"]["ok"] is False


# ---------- 资源审计 A4：写大文件前先查空间、失败不留半截、升级前副本失败即中止（不静默跳过） ----------

def test_upgrade_fails_closed_when_disk_is_low_for_pre_upgrade_copy(tmp_path, monkeypatch):
    from collections import namedtuple

    import pam.store.db as dbm

    p = tmp_path / "pam.db"
    old_db(p)
    du = namedtuple("du", "total used free")
    monkeypatch.setattr(dbm.shutil, "disk_usage", lambda _: du(10, 10, 0))
    with pytest.raises(PreUpgradeBackupError, match="磁盘只剩"):
        DB(p)
    assert version(p) == 0 and "kv" not in _tables(p)
    assert not list((tmp_path / "backups").glob("pre-upgrade-*"))


def test_upgrade_fails_closed_when_pre_upgrade_copy_write_fails(tmp_path, monkeypatch):
    p = tmp_path / "pam.db"
    old_db(p)
    real = sqlite3.connect

    def boom(path, *a, **k):
        if str(path).endswith(".part"):
            raise sqlite3.OperationalError("disk I/O error")
        return real(path, *a, **k)

    monkeypatch.setattr(sqlite3, "connect", boom)
    with pytest.raises(PreUpgradeBackupError, match="没写成"):
        DB(p)
    monkeypatch.setattr(sqlite3, "connect", real)
    assert version(p) == 0 and "kv" not in _tables(p)
    assert not list((tmp_path / "backups").glob("*.part"))
    assert not list((tmp_path / "backups").glob("pre-upgrade-*"))


def test_export_and_backup_refuse_when_disk_is_low(app, monkeypatch):
    from collections import namedtuple

    du = namedtuple("du", "total used free")
    monkeypatch.setattr(dc.shutil, "disk_usage", lambda _: du(10, 10, 1024))
    with pytest.raises(dc.NoSpace) as e:
        dc.make_export(app)
    assert "只剩" in str(e.value)
    with pytest.raises(dc.NoSpace):
        dc.make_backup(app, "test")
    assert not list((app.cfg.data_dir / "backups").glob("bak_*"))


def test_failed_archive_leaves_no_part_and_startup_cleans_leftovers(app, monkeypatch):
    def boom(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(dc, "_write_raw", boom)
    with pytest.raises(OSError):
        dc.make_backup(app, "test")
    b = app.cfg.data_dir / "backups"
    assert not list(b.glob("*.part")) and not list(b.glob("bak_*"))
    assert not any((app.cfg.data_dir / dc.TMP).iterdir())  # 临时快照也删了
    (b / "bak_000000000000.part").write_bytes(b"half")
    (app.cfg.data_dir / dc.TMP / "tmpjunk").mkdir()
    assert dc.recover_interrupted(app) is None
    assert not list(b.glob("*.part")) and not (app.cfg.data_dir / dc.TMP).exists()


# ---- M17：建表 / 补列只走 DB.ensure ----

def _old(schema: str, *cuts: str) -> str:
    """现在的建表语句去掉后来补的列 = 补列之前的老表。"""
    for cut in cuts:
        assert cut in schema, cut
        schema = schema.replace(cut, "")
    return schema


def _owner_app(db):
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    return SimpleNamespace(db=db, bus=MagicMock(), loops=MagicMock(), cfg=MagicMock(), background=MagicMock())


def test_remote_calls_adds_its_old_columns(tmp_path):
    from pam.hybrid import remote
    db = DB(tmp_path / "pam.db")
    old = _old(remote.SCHEMA, " parent_message_id TEXT,result_message_id TEXT,adopted_epoch INTEGER,applied INTEGER NOT NULL DEFAULT 0,\n")
    with db.write() as c:
        for stmt in DB._statements(old):
            c.execute(stmt)
        c.execute("INSERT INTO remote_calls(origin_core, rc_id, args_sha256, tool_call_id, session_id, owner_epoch, name, state, term, shadow_id, created_at) "
                  "VALUES('o','r1','a','t','s',1,'n','done',0,'sh',1)")
    assert "applied" not in cols(tmp_path / "pam.db", "remote_calls")
    remote.ToolsService(_owner_app(db), executor=None)
    assert {"parent_message_id", "result_message_id", "adopted_epoch", "applied"} <= cols(tmp_path / "pam.db", "remote_calls")
    assert db.one("SELECT applied FROM remote_calls WHERE rc_id='r1'")["applied"] == 0
    db.close()


def test_proactive_exits_adds_its_old_columns(tmp_path):
    from pam.initiative import proactive_exits as pe
    db = DB(tmp_path / "pam.db")
    new = ("run_state", "run_note", "run_refs", "updated_at", "side_session_id")
    old = pe.SCHEMA.replace(",\n  run_state TEXT, run_note TEXT, run_refs TEXT, updated_at REAL, side_session_id TEXT", "")  # 补列之前的建表语句
    assert old != pe.SCHEMA
    with db.write() as c:
        for stmt in DB._statements(old):
            c.execute(stmt)
        c.execute("INSERT INTO proactive_exits(item_id, exit, created_at) VALUES('i1','done',1)")
    assert not set(new) & cols(tmp_path / "pam.db", "proactive_exits")
    fake = _owner_app(db)
    pe.ProactiveExits(fake, fake.db, fake.cfg, fake.bus, session_store=None)
    assert set(new) <= cols(tmp_path / "pam.db", "proactive_exits")
    assert db.one("SELECT exit FROM proactive_exits WHERE item_id='i1'")["exit"] == "done"
    db.close()


def test_history_projects_adds_device(tmp_path):
    from pam.mem import history_loop as hl
    db = DB(tmp_path / "pam.db")
    old = hl.SCHEMA[0].replace(", device TEXT NOT NULL DEFAULT ''", "")
    assert old != hl.SCHEMA[0]
    with db.write() as c:
        c.execute(old)
        c.execute("INSERT INTO history_projects(project, updated_at) VALUES('p1',1)")
    assert "device" not in cols(tmp_path / "pam.db", "history_projects")
    hl.install(_owner_app(db))
    assert "device" in cols(tmp_path / "pam.db", "history_projects")
    assert db.one("SELECT device FROM history_projects WHERE project='p1'") == {"device": ""}
    db.close()


def test_idea_bandit_dropped_on_open(tmp_path):
    p = tmp_path / "pam.db"
    DB(p).close()
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE idea_bandit (domain TEXT NOT NULL, lane TEXT NOT NULL, alpha REAL NOT NULL DEFAULT 1, PRIMARY KEY(domain, lane))")
    c.execute("INSERT INTO idea_bandit(domain, lane) VALUES('a','b')")
    c.commit()
    c.close()
    DB(p).close()
    c = sqlite3.connect(p)
    assert not c.execute("SELECT 1 FROM sqlite_master WHERE name='idea_bandit'").fetchone()
    c.close()
    DB(p).close()  # 没有这张表的库再开也不报错


def test_idea_bandit_gone_from_new_db_and_registry(tmp_path):
    from pam.store import tables
    DB(tmp_path / "pam.db").close()
    c = sqlite3.connect(tmp_path / "pam.db")
    assert not c.execute("SELECT 1 FROM sqlite_master WHERE name='idea_bandit'").fetchone()
    c.close()
    assert "idea_bandit" not in tables.all_tables()


def test_ensure_is_idempotent_and_adds_only_missing_columns(tmp_path):
    db = DB(tmp_path / "pam.db")
    ddl = ["CREATE TABLE IF NOT EXISTS t_m17 (id INTEGER PRIMARY KEY, a TEXT)", "CREATE INDEX IF NOT EXISTS ix_t_m17 ON t_m17(a)"]
    db.ensure(ddl, {"t_m17": {"b": "TEXT NOT NULL DEFAULT 'x'"}})
    with db.write() as c:
        c.execute("INSERT INTO t_m17(a) VALUES('1')")
    db.ensure(ddl, {"t_m17": {"b": "TEXT NOT NULL DEFAULT 'x'", "c": "REAL"}})  # b 已存在不重复加，c 新加
    db.ensure(ddl, {"t_m17": {"b": "TEXT NOT NULL DEFAULT 'x'", "c": "REAL"}})
    assert cols(tmp_path / "pam.db", "t_m17") == {"id", "a", "b", "c"}
    assert db.all("SELECT a, b FROM t_m17") == [{"a": "1", "b": "x"}]
    db.ensure("CREATE TABLE IF NOT EXISTS t_m17b (id INTEGER); -- 注释里的;分号\nCREATE TABLE IF NOT EXISTS t_m17c (id INTEGER);")  # 一段多条
    assert cols(tmp_path / "pam.db", "t_m17c") == {"id"}
    db.close()


def test_export_validates_after_idea_bandit_dropped(app, tmp_path):
    with app.db.write() as c:
        c.execute("CREATE TABLE idea_bandit (domain TEXT NOT NULL, lane TEXT NOT NULL, PRIMARY KEY(domain, lane))")
    DB(app.db.path).close()  # 带死表的老库被新代码打开：表被删
    assert not app.db.one("SELECT 1 FROM sqlite_master WHERE name='idea_bandit'")
    out = tmp_path / "a.zip"
    dc.build_archive(app, out)
    with zipfile.ZipFile(out) as z:
        (tmp_path / "a.db").write_bytes(z.read("pam.db"))
    c = sqlite3.connect(tmp_path / "a.db")
    assert not c.execute("SELECT 1 FROM sqlite_master WHERE name='idea_bandit'").fetchone()
    c.close()
    dc.validate(out)


def test_old_channel_tables_are_dropped_and_reopen_is_idempotent(tmp_path):
    """消息频道整体删除：旧库里的 channels_messages / channels_approvals（连索引）开库时 DROP，不读不转存；再开一次不报错。"""
    p = tmp_path / "pam.db"
    DB(p).close()
    c = sqlite3.connect(p)
    c.executescript("CREATE TABLE channels_messages (hub_message_id INTEGER PRIMARY KEY, source TEXT, sent_at REAL, from_owner INTEGER);"
                    "CREATE INDEX ix_channels_messages_sent ON channels_messages(sent_at);"
                    "CREATE TABLE channels_approvals (request_id TEXT PRIMARY KEY, status TEXT);"
                    "INSERT INTO channels_messages VALUES(1,'tg',1,1),(2,'tg',2,0);INSERT INTO channels_approvals VALUES('r1','pending'),('r2','denied');")
    c.close()
    DB(p).close()
    c = sqlite3.connect(p)
    names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE name LIKE '%channels%'")}
    assert names == set()
    assert c.execute("SELECT count(*) FROM sessions").fetchone()[0] >= 0  # 别的表没动
    c.close()
    DB(p).close()  # 再开：空操作
