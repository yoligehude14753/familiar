# 主备层已删除：以前开过主备的库里留着复制触发器（ha_i_* / ha_u_* / ha_d_*）和 repl_log / ha_local，打开库时删掉；
# 别的触发器（全文索引、hybrid_*、session_capture_*）不动。
from __future__ import annotations

from pam.store.db import DB


def _names(db: DB, kind: str) -> set[str]:
    return {r["name"] for r in db.all("SELECT name FROM sqlite_master WHERE type=?", (kind,))}


def test_leftover_replication_dropped_on_open(tmp_path):
    db = DB(tmp_path / "pam.db")
    with db.write() as c:
        c.execute("CREATE TABLE repl_log (rseq INTEGER PRIMARY KEY AUTOINCREMENT, origin TEXT, kind TEXT, tbl TEXT, op TEXT, data TEXT, ts REAL)")
        c.execute("CREATE TABLE ha_local (id INTEGER PRIMARY KEY CHECK (id=1), node TEXT NOT NULL, applying INTEGER NOT NULL DEFAULT 0)")
        c.execute("CREATE TRIGGER ha_i_kv AFTER INSERT ON kv BEGIN INSERT INTO repl_log(origin,kind,tbl,op,data,ts) VALUES('daheng','row','kv','upsert','{}',0); END")
    db.kv_set("before", "1")
    assert db.one("SELECT COUNT(*) AS n FROM repl_log")["n"] == 1
    others = _names(db, "trigger") - {"ha_i_kv"}
    db.close()

    db = DB(tmp_path / "pam.db")
    assert not {"repl_log", "ha_local"} & _names(db, "table")
    assert _names(db, "trigger") == others and others
    db.kv_set("after", "1")
    assert db.kv_get("before") == "1" and db.kv_get("after") == "1"
    db.close()


def test_fresh_db_has_no_replication(tmp_path):
    db = DB(tmp_path / "pam.db")
    assert not {"repl_log", "ha_local"} & _names(db, "table")
    assert not [n for n in _names(db, "trigger") if n.startswith("ha_")]
    db.close()
