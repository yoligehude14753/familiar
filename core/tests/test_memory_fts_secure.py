# memory_fts 开 FTS5 secure-delete 之后：遗忘删掉的行当场搜不到、索引段里没有词项，也不再登记整表重建。
# 跑：uv run pytest tests/test_memory_fts_secure.py
from __future__ import annotations

from pam.mem import forget_run
from pam.store import db as dbmod

SECRET = "钂钃钄钅钆"


def test_forgotten_memory_fts_rows_are_gone_without_rebuild_debt(app):
    db = app.db
    with db.write() as c:
        c.execute("INSERT INTO memory_fts(ref,kind,text) VALUES('MEMORY.md#9','file',?)", (f"他提过{SECRET}这件事",))
        c.execute("INSERT INTO memory_fts(ref,kind,text) VALUES('MEMORY.md#8','file','秋雨夜读 灯下记事')")
    assert db.one("SELECT count(*) n FROM memory_fts WHERE memory_fts MATCH ?", (SECRET,))["n"] == 1
    db.kv_del_if(dbmod.FTS_PENDING_KV, db.kv_get(dbmod.FTS_PENDING_KV))

    reports = forget_run.run(app, forget_run.make_scope(app, app.forget._terms([SECRET])))

    assert not forget_run.failed(reports), forget_run.failed(reports)
    assert db.one("SELECT count(*) n FROM memory_fts WHERE memory_fts MATCH ?", (SECRET,))["n"] == 0
    grams = [SECRET[i:i + 3].encode() for i in range(len(SECRET) - 2)]
    assert not any(g in (r["block"] or b"") for r in db.all("SELECT block FROM memory_fts_data") for g in grams)
    assert db.one("SELECT count(*) n FROM memory_fts WHERE memory_fts MATCH ?", ("秋雨夜",))["n"] == 1
    assert not db.kv_get(dbmod.FTS_PENDING_KV)
