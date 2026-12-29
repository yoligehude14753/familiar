# 记忆写入与遗忘大表扫描的结果和工作量回归。
# 在 core 下跑 .venv/bin/python -m pytest -q tests/test_memory_r9b_perf.py
# 使用临时双库和 Core 的真实扫描进程。
import asyncio
import pickle

import pytest

from pam.mem import forget, forget_run as fr, heavy_workers as hw, memory, memory_ops


async def test_page_save_then_forget_compares_the_line_only_once(app, monkeypatch):
    from pam.entry.rpc import Rpc

    rpc = Rpc(app, background=asyncio.ensure_future)
    target = "雨燕书屋的春季读书会在四月举行"
    keep = "# MEMORY\n- 周五去山上骑车\n"
    await rpc.call("memory.files.put", {"name": "MEMORY", "content": keep + "- " + target + "\n"}, None)
    old = app.db.one("SELECT * FROM memory_claims WHERE text='周五去山上骑车'")
    assert old and app.db.one("SELECT 1 FROM memory_claims WHERE text=?", (target,))
    run = fr.run
    inputs = []

    def observe(app, scope, cx=None):
        inputs.append(scope.texts)
        return run(app, scope, cx)

    monkeypatch.setattr(fr, "run", observe)
    await rpc.call("memory.forget", {"file": "MEMORY", "line": 3, "text": target}, None)
    assert inputs == [(target,)]
    assert app.ws.read("MEMORY.md") == keep
    assert app.db.one("SELECT * FROM memory_claims WHERE claim_id=?", (old["claim_id"],)) == old
    assert not app.db.one("SELECT 1 FROM memory_claims WHERE text=? OR quote=?", (target, target))
    assert not app.db.one("SELECT 1 FROM memory_fts WHERE instr(text,?)", (target,))


@pytest.mark.parametrize("legacy", [False, True])
async def test_note_updates_only_changed_projections(app, monkeypatch, legacy):
    if legacy:
        with app.db.write() as c:
            c.execute("DROP TABLE memory_fts")
            c.execute("CREATE VIRTUAL TABLE memory_fts USING fts5(ref, kind, text, tokenize='trigram')")
    mem = app.memory
    pending = mem.mark_reindex_pending()
    monkeypatch.setattr(mem, "_reindex_heavy", lambda: pytest.fail("记一笔不应重算所有文件和条目"))
    text = "楼下的图书馆周四晚上闭馆"
    cid = (await mem.note(text, topic="开放时间"))["claim_id"]
    sql = "SELECT rowid, * FROM memory_fts WHERE ref=?"
    first = app.db.one(sql, (cid,))
    assert first["kind"] == "claim" and first["text"] == text
    assert (await mem.note(text + "。"))["reason_code"] == "reinforced"
    assert app.db.all(sql, (cid,)) == [first]
    await mem.note(text, topic="阅览室")
    row = app.db.one(sql, (cid,))
    if not legacy:
        assert row["topic"] == "阅览室" and "~阅览~" in row["bigrams"] and "~开放~" not in row["bigrams"]
    with app.db.write() as c:
        c.execute("DELETE FROM memory_fts WHERE ref=?", (cid,))
    new = await mem.note("楼下的图书馆改到周一闭馆", kind="correction", supersedes=cid)
    assert app.db.one(sql, (cid,))["text"] == text
    assert app.db.one(sql, (new["claim_id"],))["kind"] == "claim"
    assert app.db.kv_get(memory.REINDEX_PENDING_KV) == pending


async def test_note_waiting_for_rebuild_cannot_restore_forgotten_text(app):
    mem = app.memory
    cid = (await mem.note("周一去湖畔采风"))["claim_id"]
    async with mem._ri_lock:
        task = asyncio.create_task(mem._index_notes(cid))
        await asyncio.sleep(0)
        assert not task.done()
        with app.db.write() as c:
            c.execute("UPDATE memory_claims SET status='forgotten',text='',quote='' WHERE claim_id=?", (cid,))
    await task
    assert not app.db.one("SELECT 1 FROM memory_fts WHERE ref=?", (cid,))


def test_fast_rejection_matches_original_for_short_and_split_text():
    target = "山谷观鸟团5K9i1在风车湖畔记录候鸟的迁徙时间"
    near = fr.Near([target], 0.8)
    hit = fr.make_hit([], (), [target], 0.8)
    for s in [target, "谷观鸟", "5K_9İ-1", "Σ" * 38 + target, "无关" * 5000, "  ", "山-谷_观鸟团", "记录候鸟的迁徙"]:
        assert hit(s) == near(s)
    for n in range(len(target)):
        row = "。 ".join(target[n:]) + "……" + "其他文字" * (n % 4)
        assert hit(row) == near(row)
    terms = ["清晨5k", "6i", "平安街"]
    for s in ["清晨5K", "6İ", "平安街区", "平安街", "x6i", "6i's", "平安街道"]:
        assert fr.make_hit(terms, ("平安街区",), [], 0.8)(s) == forget.term_hit(s, terms, ("平安街区",))
    for text, row in [("沪-A！", "沪a"), ("aσaaσab", " " * 254 + "aΣaaΣa"),
                      ("资料 7K1 书架", "资料 7-K.1 书架")]:
        assert fr.Near([text], 0.8)(row)
        assert fr.make_hit(["小王"], (), [text], 0.8)(row)


async def test_parallel_preview_dense_results_are_complete_and_bounded(app, monkeypatch):
    base, n = 1 << 55, 33000
    with app.agent_db.write() as c:
        c.executemany("INSERT INTO agent_observation_bodies(rowid,obs_id,text) VALUES(?,?,'白鹭归巢')",
                      ((base + i * 3, str(i)) for i in range(n)))
    sizes = []
    submit = hw.heavy_sync

    def measure(app, kind, key, fn, *args, label=""):
        result = submit(app, kind, key, fn, *args, label=label)
        sizes.append((fn, len(pickle.dumps(result, protocol=pickle.HIGHEST_PROTOCOL))))
        return result

    monkeypatch.setattr(hw, "heavy_sync", measure)
    monkeypatch.setattr(hw, "scan_workers", lambda: 2)
    ids = forget._obs_rids(app, app.agent_db, "agent_observation_bodies", ("text",), "", (["白鹭归巢"], (), [], 0.0))
    assert await memory_ops.run(app, list, ids) == [base + i * 3 for i in range(n)]
    assert sizes[0][0] is hw.scan_hits and max(size for _, size in sizes) < 262144


def test_prefetched_hook_and_fresh_verification_are_distinct(app, monkeypatch):
    monkeypatch.setattr(hw, "SCAN_MIN_ROWS", 1)
    with app.agent_db.write() as c:
        c.execute("INSERT INTO agent_observation_bodies(obs_id,text) VALUES('old','旧记录')")
        c.execute("INSERT INTO agent_observations(id,source,kind,observed_at,content_hash,created_at)"
                  " VALUES('old','agent.codex','agent.transcript',1,'old',1)")
    scope = fr.make_scope(app, ["云杉复诊"])
    d = scope.conn(app)
    fr._prefetch_big_hits(app, d, scope)
    with app.agent_db.write() as c:
        c.execute("UPDATE agent_observation_bodies SET text='云杉复诊' WHERE obs_id='old'")
    assert scope.hit_rows(d, "agent_observation_bodies", ("text",)) == []
    assert "agent_observation_bodies" in fr.verify_scope(app, scope)


def test_worker_candidates_must_still_match_on_readback(app, monkeypatch):
    scope = fr.make_scope(app, ["云杉复诊"])
    with app.db.write() as c:
        c.execute("CREATE TABLE scan_notes(body TEXT, live INTEGER)")
        c.executemany("INSERT INTO scan_notes VALUES(?,?)", [("云杉复诊", 1), ("云杉复诊", 0), ("其他安排", 1)])
    monkeypatch.setattr(fr, "big_hits", lambda *args: [1, 2, 3])
    rows = scope.hit_rows(scope.conn(app), "scan_notes", ("body",), where="live=1")
    assert [r["_rid"] for r in rows] == [1]
