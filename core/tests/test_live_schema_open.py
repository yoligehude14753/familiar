# 发版前必跑：用「线上结构」的库（tests/fixtures/live_schema_20261117.sql，只有 DDL）打开，新代码必须能开，
# 且表的列集合和新建库一致。线上缺的列 / 索引靠 DB._migrate 补；线上已有的不再补。
import sqlite3
from pathlib import Path

from pam.store.db import DB, FTS_PENDING_KV

FIXTURE = Path(__file__).parent / "fixtures" / "live_schema_20261117.sql"


def _cols(path, table):
    c = sqlite3.connect(path)
    try:
        return {r[1] for r in c.execute(f'PRAGMA table_info("{table}")')}
    finally:
        c.close()


def _live(path):
    c = sqlite3.connect(path)
    c.executescript(FIXTURE.read_text(encoding="utf-8"))
    c.execute("INSERT INTO usage(session_id,role,model,prompt_tokens,completion_tokens,ts,run_ref) VALUES('s','w','m',1,1,1.0,'wf:run9')")
    c.execute("PRAGMA user_version=1")
    c.commit()
    c.close()


def test_new_code_opens_live_structure_and_columns_match_fresh_db(tmp_path):
    live, fresh = tmp_path / "live.db", tmp_path / "fresh.db"
    _live(live)
    DB(live).close()
    DB(fresh).close()
    c = sqlite3.connect(fresh)
    shared = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    c.close()
    assert shared
    for t in shared:
        assert _cols(live, t) == _cols(fresh, t), t  # 线上结构有这张表的，补完后列集合和新库一致
    d = DB(live)
    assert d.one("SELECT run_id FROM usage")["run_id"] == "run9"
    assert d.one("SELECT 1 AS x FROM sqlite_master WHERE type='index' AND name='ix_usage_run'")
    d.close()
    DB(live).close()  # 再开一次：幂等


# ---------- 演练报告（11-18）指出的四类行为：夹具只有 DDL，这里在线上结构的库里造行，再看打开后的结果 ----------
def _live_with_rows(path):
    _live(path)
    c = sqlite3.connect(path)
    c.executemany("INSERT INTO kv(key,value) VALUES(?,?)", [
        ("usage.sources:2026-11-12", "{}"), ("usage.sources:2026-11-16", "{}"), ("jobs.reconcile.report", "{}"),
        ("keep.me", "1"), ("usage.other", "2"), ("jobs.reconcile.keep", "3")])
    c.executemany("INSERT INTO memory_items(item_id,text,source,created_at,consolidated) VALUES(?,?,?,?,?)", [
        ("it1", "线上记忆条目甲甲甲", "chat", 1.0, 0), ("it2", "线上记忆条目乙乙乙", "chat", 2.0, 0),
        ("it3", "线上记忆条目丙丙丙", "chat", 3.0, 0), ("it4", "已整理的条目丁丁丁", "chat", 4.0, 1)])
    c.execute("INSERT INTO memory_fts(ref,kind,text) VALUES('it1','item','线上记忆条目甲甲甲')")  # 只有 it1 在索引里，it2 / it3 缺
    c.executemany("INSERT INTO proactive_work(work_id,trigger_id,kind,status,created_at,updated_at) VALUES(?,?,?,?,?,?)", [
        ("w1", "t1", "k", "done", 1.0, 1.0), ("w2", "t2", "k", "queued", 2.0, 2.0), ("w3", "t3", "k", "skipped", 3.0, 3.0)])
    c.commit()
    c.close()


def _tables(path):
    c = sqlite3.connect(path)
    try:
        return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        c.close()


def test_old_tables_are_dropped(tmp_path):
    live, fresh = tmp_path / "live.db", tmp_path / "fresh.db"
    _live_with_rows(live)
    before = _tables(live)
    for t in ("idea_bandit", "channels_messages", "channels_approvals"):
        assert t in before, t  # 夹具里确实有这几张旧表
    DB(live).close()
    DB(fresh).close()
    after = _tables(live)
    for t in ("idea_bandit", "channels_messages", "channels_approvals"):
        assert t not in after, t
    # M34 删除的两张主动旧表：新库不再建的那一刻起，旧库打开也必须删掉（M34 没合入时新库还建，这里自动不适用）
    for t in ("proactive_items", "proactive_work_runs"):
        if t not in _tables(fresh):
            assert t not in after, t


def test_kv_one_time_cleanup_only_touches_dead_keys(tmp_path):
    from types import SimpleNamespace

    from pam.jobs.report import Report

    live = tmp_path / "live.db"
    _live_with_rows(live)
    d = DB(live)
    keys = {r["key"] for r in d.all("SELECT key FROM kv")}
    assert not {k for k in keys if k.startswith("usage.sources:")}  # 打开库时清掉
    assert "jobs.reconcile.report" in keys  # 旧对账报告键不归 DB 打开管，归启动步骤 report.drop_old_key
    assert Report(SimpleNamespace(app=SimpleNamespace(db=d))).drop_old_key() is True
    keys = {r["key"] for r in d.all("SELECT key FROM kv")}
    d.close()
    assert "jobs.reconcile.report" not in keys
    # 线上库的 memory_fts 有数据、还没开 secure-delete：开库时开启并记一笔一次性全文索引清理（FTS_PENDING_KV），这是新写的标记，不是动了旧键
    assert keys - {FTS_PENDING_KV} == {"keep.me", "usage.other", "jobs.reconcile.keep"}  # 其它 kv 一个不动


def _reindex(d, tmp_path):
    from types import SimpleNamespace

    from pam.mem.memory import Memory

    root = tmp_path / "ws"
    root.mkdir(exist_ok=True)
    ws = SimpleNamespace(root=root, read=lambda rel: "")
    return Memory(SimpleNamespace(db=d, ws=ws), db=d, cfg=None, ws=ws, bus=None).reindex()


def test_memory_fts_backfills_missing_items_without_touching_memory_items(tmp_path):
    live = tmp_path / "live.db"
    _live_with_rows(live)
    d = DB(live)
    items_before = d.all("SELECT item_id,text,consolidated FROM memory_items ORDER BY item_id")
    assert {r["ref"] for r in d.all("SELECT ref FROM memory_fts WHERE kind='item'")} == {"it1"}
    _reindex(d, tmp_path)
    refs = [r["ref"] for r in d.all("SELECT ref FROM memory_fts WHERE kind='item'")]
    assert sorted(refs) == ["it1", "it2", "it3", "it4"]  # 单一投影：整理过的也进索引，补齐且不重复
    assert d.all("SELECT item_id,text,consolidated FROM memory_items ORDER BY item_id") == items_before
    assert d.one("SELECT COUNT(*) AS n FROM memory_items")["n"] == 4
    _reindex(d, tmp_path)  # 再补一次：不重复
    assert d.one("SELECT COUNT(*) AS n FROM memory_fts WHERE kind='item'")["n"] == 4
    d.close()


def test_proactive_work_new_columns_defaults_and_status_migration(tmp_path):
    live = tmp_path / "live.db"
    _live_with_rows(live)
    assert "reason_code" not in _cols(live, "proactive_work")
    d = DB(live)
    assert {"trigger", "claims", "run_id", "started_at", "finished_at", "reason_code"} <= _cols(live, "proactive_work")
    rows = {r["work_id"]: r for r in d.all("SELECT * FROM proactive_work")}
    for r in rows.values():  # 新列全是可空列：旧行都是 NULL，没有被填成别的值
        for col in ("trigger", "claims", "run_id", "started_at", "finished_at"):
            assert r[col] is None, (r["work_id"], col)
    assert rows["w1"]["status"] == "succeeded" and rows["w1"]["reason_code"] is None  # done → succeeded
    assert rows["w2"]["status"] == "queued"  # 其它状态不动
    assert rows["w3"]["status"] == "cancelled" and rows["w3"]["reason_code"] == "skipped"
    assert d.one("SELECT COUNT(*) AS n FROM proactive_work")["n"] == 3
    d.close()


def test_live_db_with_data_reopens_idempotently(tmp_path):
    live = tmp_path / "live.db"
    _live_with_rows(live)

    def snap():
        c = sqlite3.connect(live)
        try:
            return {t: sorted(map(repr, c.execute(f'SELECT * FROM "{t}"'))) for t in
                    ("kv", "memory_items", "proactive_work", "usage")} | {"tables": sorted(_tables(live))}
        finally:
            c.close()

    DB(live).close()
    first = snap()
    DB(live).close()
    assert snap() == first
    d = DB(live)
    _reindex(d, tmp_path)
    d.close()
    d = DB(live)
    n = d.one("SELECT COUNT(*) AS n FROM memory_fts WHERE kind='item'")["n"]
    d.close()
    assert n == 4
    assert snap() == first


# ---------- M44-c：线上结构的库里放老状态词，打开两次都得到统一词（hybrid 两张表由各自的 ensure 迁移） ----------
def _insert(c, table, **given):
    vals = dict(given)
    for r in c.execute(f'PRAGMA table_info("{table}")').fetchall():
        if r[1] == "meta" and r[1] not in vals:
            vals[r[1]] = "{}"  # meta 列存 JSON：单一正文迁移会逐行解析它
        elif r[3] and r[4] is None and r[5] == 0 and r[1] not in vals:
            vals[r[1]] = 0 if r[2].upper() in ("INTEGER", "REAL") else f"{table}-{r[1]}-{given.get('status', given.get('state', ''))}"
        elif r[5] and r[1] not in vals:
            vals[r[1]] = f"{table}-{len(vals)}-{given.get('status', given.get('state', ''))}"
    c.execute(f'INSERT INTO "{table}"({",".join(vals)}) VALUES({",".join("?" * len(vals))})', tuple(vals.values()))


def test_old_status_words_migrate_and_reopen_is_idempotent(tmp_path):
    from pam.turn import turn_queue
    from pam.hybrid import remote as hybrid_remote

    live = tmp_path / "live.db"
    _live(live)
    c = sqlite3.connect(live)
    plan = {
        "task_runs": [("timeout", "failed", "timeout"), ("nothing_to_do", "succeeded", "nothing_to_do")],
        "goal_loop_runs": [("partial", "succeeded", "partial"), ("quiet", "succeeded", "quiet"), ("timeout", "failed", "timeout")],
        "bg_procs": [("finished", "succeeded", ""), ("killed", "failed", "killed"), ("interrupted", "failed", "interrupted")],
        "wf_runs": [("pending", "queued", ""), ("done", "succeeded", ""), ("stopped", "cancelled", "stopped")],
        "proactive_triggers": [("new", "queued", ""), ("quiet", "cancelled", "quiet"), ("done", "succeeded", "")],
        "hybrid_inputs": [("pending", "queued", ""), ("delivered", "succeeded", ""), ("dropped", "cancelled", "dropped")],
    }
    for table, rows in plan.items():
        for old, _, _ in rows:
            _insert(c, table, status=old)
    for old in ("done", "interrupted"):
        _insert(c, "hybrid_turns", state=old)
    c.commit()
    c.close()

    def snap_words():
        d = DB(live)
        turn_queue.ensure_schema(d)
        hybrid_remote.ensure_schema(d)
        try:
            out = {t: sorted((r["status"], r["reason_code"] or "") for r in d.all(f"SELECT status, reason_code FROM {t}")) for t in plan}
            out["hybrid_turns"] = sorted((r["state"], r["reason_code"] or "") for r in d.all("SELECT state, reason_code FROM hybrid_turns"))
            return out
        finally:
            d.close()

    first = snap_words()
    for table, rows in plan.items():
        assert first[table] == sorted((n, code) for _, n, code in rows), table
    assert first["hybrid_turns"] == [("failed", "interrupted"), ("succeeded", "")]
    assert snap_words() == first  # 第二次打开：不变


# ---------- M44-d：闸门票不再另存 kv task_gate.queue，票是登记表里的 job ----------
def test_legacy_gate_queue_in_a_live_db_is_migrated_into_the_registry_once(tmp_path):
    """线上库里只有 kv task_gate.queue（没有 jobs.registry）：打开库不动它；闸门启动迁移把票写进登记表、删旧键；再开一次从登记表读到同一份。"""
    import json
    import time
    from types import SimpleNamespace

    from pam.jobs import admission
    from pam.jobs.registry import Registry

    live = tmp_path / "live.db"
    _live(live)
    c = sqlite3.connect(live)
    c.execute("INSERT INTO kv(key,value) VALUES(?,?)", (admission.PRE_REGISTRY_KV, json.dumps({
        "g1": {"kind": "loop", "label": "排着的目标", "rank": admission.ROUTINE, "state": "waiting", "enq": 111.0, "reason": "", "session_id": "", "compute_since": 0}})))
    c.commit()
    c.close()
    d = DB(live)
    assert d.kv_get(admission.PRE_REGISTRY_KV) and d.kv_get("jobs.registry") is None  # 打开库只补结构，不碰 kv 里的票
    app = SimpleNamespace(db=d, proactive=SimpleNamespace(fill_failed_reasons=lambda *_: 0))
    app.job_manager = SimpleNamespace(registry=Registry(app, time.time))
    g = admission.Admission(app)
    assert [t.key for t in g.waiting()] == ["g1"]
    g.migrate()
    assert d.kv_get(admission.PRE_REGISTRY_KV) is None  # 旧键删了
    again = Registry(app, time.time, boot_id="boot_next")  # 重启：登记表从库里读
    j = again.jobs[admission.job_id_of("loop", "g1", app)]
    assert j.state == "queued" and j.enq_at == 111.0 and (j.gate_kind, j.gate_key) == ("loop", "g1")
    d.close()
    d2 = DB(live)  # 再开一次：幂等，票还在登记表里
    assert d2.kv_get(admission.PRE_REGISTRY_KV) is None and "g1" in (d2.kv_get("jobs.registry") or "")
    d2.close()
