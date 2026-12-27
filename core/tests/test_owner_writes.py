# X20：其余表的写入改走属主的薄函数。每个薄函数一条用例：调它写出的行，和原来那句 SQL 写出的行逐列相同。
from __future__ import annotations

import json
import time

from pam.store import ledger
from pam.phone import phone_tasks
from pam.store.events import DELETE_EVENTS
from pam.hybrid.sessions import set_applying
from pam.chat.session_store import compaction_summary_in


def _ev(app, typ: str, **payload) -> None:
    with app.db.write() as c:
        c.execute("INSERT INTO events(type,payload,ts) VALUES(?,?,?)", (typ, json.dumps(payload), time.time()))


def _count(app, sql: str, *args) -> int:
    return app.db.one(sql, args)["n"]


def test_bus_drop_by_type_and_json_path(app):
    _ev(app, "delta.presentation", presentation_id="p1")
    _ev(app, "delta.presentation", presentation_id="p2")
    _ev(app, "delta.message_done", message_id="m1")
    _ev(app, "delta.message_done", host_message_id="m1")
    _ev(app, "delta.message_done", message_id="m2")
    app.bus.drop(types=("delta.presentation",), json_paths=("$.presentation_id",), json_value="p1")
    assert _count(app, "SELECT COUNT(*) AS n FROM events WHERE type='delta.presentation'") == 1
    app.bus.drop(types=DELETE_EVENTS, json_paths=("$.message_id", "$.host_message_id"), json_value="m1")
    assert [json.loads(r["payload"]) for r in app.db.all("SELECT payload FROM events WHERE type='delta.message_done'")] == [{"message_id": "m2"}]
    app.bus.drop_all()
    assert _count(app, "SELECT COUNT(*) AS n FROM events") == 0


def test_bus_drop_refuses_no_condition(app):
    import pytest

    with pytest.raises(ValueError):
        app.bus.drop()


def test_reactions_drop_for_message(app):
    with app.db.write() as c:
        for mid in ("m1", "m2"):
            c.execute("INSERT INTO message_reactions(message_id,by,emoji,emoji_key,session_id,updated_at) VALUES(?,?,?,?,?,?)", (mid, "user", "👍", "k", "s", 1.0))
    app.reactions.drop_for_message("m1")
    assert [r["message_id"] for r in app.db.all("SELECT message_id FROM message_reactions")] == ["m2"]


def test_tasks_set_state(app):
    t = app.tasks.create("t", "p", "interval@1h")  # 建的是调度任务
    before = app.db.one("SELECT * FROM tasks WHERE job_id=?", (t["job_id"],))
    app.tasks.set_state(t["job_id"], session_id="sess", touch=False)
    row = app.db.one("SELECT * FROM tasks WHERE job_id=?", (t["job_id"],))
    assert row["session_id"] == "sess" and row["updated_at"] == before["updated_at"]
    app.tasks.set_state(t["job_id"], enabled=0, paused_reason="restored")
    row = app.db.one("SELECT * FROM tasks WHERE job_id=?", (t["job_id"],))
    assert (row["enabled"], row["paused_reason"]) == (0, "restored") and row["updated_at"] >= before["updated_at"]
    app.tasks.set_state(t["job_id"], enabled=-1, finished_reason="x")
    assert app.tasks.set_state(t["job_id"], open_only=True, enabled=1) == 0  # 已结束的不动
    import pytest

    with pytest.raises(ValueError):
        app.tasks.set_state(t["job_id"], title="no")


def test_pipeline_fail_stale_runs(app):
    from pam.jobs import pipeline

    with app.db.write() as c:
        c.execute("INSERT INTO workflow_runs(run_id,workflow,trigger,status,started_at) VALUES('r1','w','t','running',1)")
        c.execute("INSERT INTO workflow_runs(run_id,workflow,trigger,status,started_at) VALUES('r2','w','t','done',1)")
    assert pipeline.fail_stale_runs(app.db, "interrupted", 5.0) == 1
    r1 = app.db.one("SELECT * FROM workflow_runs WHERE run_id='r1'")
    assert (r1["status"], r1["summary"], r1["finished_at"]) == ("failed", "interrupted", 5.0)
    assert app.db.one("SELECT status FROM workflow_runs WHERE run_id='r2'")["status"] == "done"


def test_auth_note_node_and_nodes_drop(app):
    app.nodes.register("n-phone", "手机", "android", [])  # on_register 钩子：补设备行
    d = app.db.one("SELECT * FROM devices WHERE node_id='n-phone'")
    assert (d["platform"], d["display_name"]) == ("android", "手机")
    app.nodes.register("n-phone", "新名字", "android", [])
    assert app.db.one("SELECT display_name FROM devices WHERE node_id='n-phone'")["display_name"] == "新名字"
    app.auth.note_node("vnc-viewer", "web", "x")  # 内部节点不进设备页
    assert app.db.one("SELECT 1 AS x FROM devices WHERE node_id='vnc-viewer'") is None
    app.nodes.drop("n-phone")
    assert app.db.one("SELECT 1 AS x FROM nodes WHERE node_id='n-phone'") is None


def test_memory_claim_item_evidence_writes(app):
    t = time.time()
    app.memory.claim_add({"claim_id": "c1", "kind": "fact", "text": "a", "source": "s", "status": "kept", "created_at": t})
    app.memory.claim_add({"claim_id": "c2", "kind": "fact", "text": "b", "created_at": t})
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='c2'")["status"] == "kept"  # 没给的列取表默认
    assert app.memory.claim_set("c1", status="forgotten", text="") == 1
    assert app.memory.claim_set("c1", not_status=("forgotten",), status="superseded") == 0  # 已遗忘的不再被取代
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='c1'")["status"] == "forgotten"
    app.memory.claims_status(["c1", "c2"], "superseded")
    assert {r["status"] for r in app.db.all("SELECT status FROM memory_claims")} == {"superseded"}
    app.memory.item_put({"item_id": "i1", "text": "x", "source": "s", "created_at": t})
    assert app.db.one("SELECT text, consolidated FROM memory_items WHERE item_id='i1'") == {"text": "x", "consolidated": 0}
    with app.db.write() as c:
        c.execute("INSERT INTO memory_evidence(claim_id,source_ref,origin,observed_at,created_at) VALUES('c1','r','o',1,1)")
        c.execute("INSERT INTO memory_evidence(claim_id,source_ref,origin,observed_at,created_at) VALUES('c1','r2','keep',1,1)")
    assert app.memory.evidence_drop("c1", "o") == 1
    assert [r["origin"] for r in app.db.all("SELECT origin FROM memory_evidence")] == ["keep"]


def test_ingest_reopen_and_reset_imports(app):
    with app.db.write() as c:
        for src, n in (("import.x", 3), ("live.y", 4)):
            c.execute("INSERT INTO ingest_sources(source,platform,origin,items_count,error,created_at,updated_at) VALUES(?,?,?,?,?,1,1)", (src, "p", "o", n, "e"))
    app.ingest.reset_imports()
    rows = {r["source"]: (r["items_count"], r["error"]) for r in app.db.all("SELECT * FROM ingest_sources")}
    assert rows == {"live.y": (0, None)}
    app.ingest.reopen([])  # 空列表不报错


def test_uploads_put_and_drop(app):
    app.uploads.put({"file_id": "f1", "name": "a.txt", "mime": "text/plain", "size": 3, "path": "uploads/a.txt", "created_at": 1.0})
    assert app.db.one("SELECT name, session_id FROM uploads WHERE file_id='f1'") == {"name": "a.txt", "session_id": None}
    app.uploads.drop(["f1"])
    assert app.db.one("SELECT 1 AS x FROM uploads") is None


def test_triggers_park_and_fill_failed_reasons(app):
    with app.db.write() as c:
        for tid, st, wid in (("t1", "queued", None), ("t2", "queued", "w2"), ("t3", "failed", None)):  # t2 已交给工单（有 work_id）；t1 还在等判断
            c.execute("INSERT INTO proactive_triggers(trigger_id,kind,key,status,work_id,created_at) VALUES(?,?,?,?,?,?)", (tid, "k", tid, st, wid, 1.0))
    trig = app.proactive
    trig.park("t2", "你取消了")  # 默认只动还没交工单的
    assert app.db.one("SELECT status FROM proactive_triggers WHERE trigger_id='t2'")["status"] == "queued"
    trig.park("t2", "你取消了", queued_too=True)
    r = app.db.one("SELECT status, reason, handled_at FROM proactive_triggers WHERE trigger_id='t2'")
    assert r["status"] == "cancelled" and r["reason"].endswith("你取消了") and r["handled_at"]
    assert trig.fill_failed_reasons("没处理成") == 1
    assert app.db.one("SELECT reason FROM proactive_triggers WHERE trigger_id='t3'")["reason"] == "没处理成"


def test_subagents_put_patch_and_artifacts_patch(app):
    app.subagents.put({"agent_id": "sub1", "parent_session_id": "p", "session_id": "s", "depth": 1, "title": "t", "task": "x", "status": "running", "model": "m"})
    app.subagents.patch("sub1", status="succeeded", result="ok", error=None, finished_at=2.0)
    r = app.db.one("SELECT * FROM subagents WHERE agent_id='sub1'")
    assert (r["status"], r["result"], r["finished_at"], r["created_at"] > 0) == ("succeeded", "ok", 2.0, True)
    with app.db.write() as c:
        c.execute("INSERT INTO artifacts(artifact_id,title,kind,path,created_at) VALUES('a1','t','markdown','p',1)")
    app.artifacts.patch("a1", title="新标题")
    assert app.db.one("SELECT title FROM artifacts WHERE artifact_id='a1'")["title"] == "新标题"


def test_studying_drop_goal_and_compaction_writes(app):
    with app.db.write() as c:
        c.execute("INSERT INTO goal_learning(goal_id,updated_at) VALUES('g1',1)")
        c.execute("INSERT INTO goal_learning(goal_id,updated_at) VALUES('g2',1)")
    app.studying.drop_goal("g1")
    assert [r["goal_id"] for r in app.db.all("SELECT goal_id FROM goal_learning")] == ["g2"]
    row = {"compaction_id": "cmp1", "session_id": "s", "first_message_id": "a", "last_message_id": "b", "replaced": 2, "summary_message_id": "m", "summary_text": "摘要",
           "flushed": 0, "model": "mm", "created_at": 1.0}
    app.session_store.compaction_add(row)
    assert app.db.one("SELECT * FROM compactions WHERE compaction_id='cmp1'") == {**row, "first_seq": None, "last_seq": None}
    compaction_summary_in(app.db, "cmp1", "新摘要")
    assert app.db.one("SELECT summary_text FROM compactions WHERE compaction_id='cmp1'")["summary_text"] == "新摘要"


def test_phone_tasks_settle_and_ledger_import_and_session_log(app):
    with app.db.write() as c:
        for rid, st in (("r1", "running"), ("r2", "succeeded")):
            c.execute("INSERT INTO phone_runs(run_id,node_id,session_id,goal,status,token,started_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                      (rid, "n", "s", "g", st, "tok", 1.0, 1.0))
    phone_tasks.interrupt_restored(app.db, "从备份恢复")
    r1 = app.db.one("SELECT * FROM phone_runs WHERE run_id='r1'")
    assert (r1["status"], r1["outcome"], r1["message"], r1["token"], r1["told"]) == ("failed", "interrupted", "从备份恢复", None, 1)
    assert app.db.one("SELECT status, token FROM phone_runs WHERE run_id='r2'") == {"status": "succeeded", "token": "tok"}
    with app.db.write() as c:
        phone_tasks.clear_tokens(c)
    assert app.db.one("SELECT token FROM phone_runs WHERE run_id='r2'")["token"] is None
    with app.db.write() as c:
        ledger.import_row(c, {"session_id": "s", "role": "chat", "model": "m", "prompt_tokens": 1, "completion_tokens": 2, "ts": 3.0})
        set_applying(c, True)
    assert app.db.one("SELECT model, prompt_tokens FROM usage ORDER BY id DESC LIMIT 1") == {"model": "m", "prompt_tokens": 1}
    if app.db.one("SELECT 1 AS x FROM sqlite_master WHERE name='session_log_control'"):
        assert app.db.one("SELECT applying FROM session_log_control WHERE id=1")["applying"] == 1
        with app.db.write() as c:
            set_applying(c, False)
