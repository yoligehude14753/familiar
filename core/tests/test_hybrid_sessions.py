# 会话租约、epoch fencing、增量上送与本机日志的回归测试。
# 运行：python -m pytest core/tests/test_hybrid_sessions.py。
# 所有数据库和文件均使用 tmp_path，不访问模型、真实凭证或线上服务。
from __future__ import annotations

import copy
import json
import time

import pytest

from pam.hybrid.sessions import SessionLog, SessionOwners


def entry(lseq, tbl, row, *, op="upsert", ts=10):
    return {"lseq": lseq, "tbl": tbl, "op": op, "row_json": {"row" if op == "upsert" else "old": row}, "ts": ts}


def message(sid, mid="msg_hybrid", content="本机消息"):
    return {"message_id": mid, "session_id": sid, "role": "user", "content": content, "created_at": 10}


def test_claim_cas_busy_and_background(app, monkeypatch):
    owners = SessionOwners(app)
    sid = app.session_store.new_session()
    monkeypatch.setattr(app.agent, "busy", lambda s: s == sid)
    assert owners.claim("mac-local", sid)["error"]["code"] == "busy"
    assert owners.get(sid)["epoch"] == 0
    monkeypatch.setattr(app.agent, "busy", lambda _: False)
    first = owners.claim("mac-local", sid, from_epoch=0)
    assert first["owner"] == "mac-local" and first["epoch"] == 1
    assert 59 <= first["lease_until"] - time.time() <= 60
    assert owners.claim("mac-local", sid, from_epoch=0)["error"]["code"] == "owner_changed"
    assert owners.claim("other-local", sid, from_epoch=1)["error"]["code"] == "owner_changed"
    assert owners.claim("mac-local", sid, from_epoch=1)["epoch"] == 1
    assert owners.renew("mac-local", sid, 1)["lease_s"] == 60
    background = app.session_store.new_session("workflow")
    assert owners.claim("mac-local", background)["error"]["code"] == "denied"
    titled = owners.claim("mac-local", "ses_titled", create=True, title="桌面侧聊")
    assert titled["epoch"] == 1 and app.db.one("SELECT title FROM sessions WHERE session_id='ses_titled'")["title"] == "桌面侧聊"
    assert owners.claim("mac-local", "ses_too_long", create=True, title="x" * 121)["error"]["code"] == "bad_request"
    assert owners.claim("mac-local", "rc:remote", create=True)["error"]["code"] == "bad_request"


def test_expiry_fences_late_writes_and_keeps_conflicts(app):
    owners = SessionOwners(app)
    claimed = owners.claim("mac-local", "ses_late", create=True)
    with app.db.write() as c:
        c.execute("UPDATE session_owner SET lease_until=0 WHERE session_id='ses_late'")
    expired = owners.expire()
    assert expired[0]["epoch"] == claimed["epoch"] + 1
    assert owners.renew("mac-local", "ses_late", 1)["error"]["code"] == "owner_changed"
    late = [entry(1, "messages", message("ses_late"))]
    result = owners.push("mac-local", "ses_late", 1, late)
    assert result["conflicts"] == 1 and result["owner_changed"] and result["ack_upto"] == 1
    merged = app.db.one("SELECT * FROM messages WHERE message_id='msg_hybrid'")  # 离线输入不丢：并进会话尾部，带离线标记
    assert merged and json.loads(merged["meta"])["offline"]["from"] == "mac-local"
    assert len(app.db.all("SELECT * FROM session_conflicts")) == 1
    assert owners.push("mac-local", "ses_late", 1, late)["skipped"] == 1
    assert len(app.db.all("SELECT * FROM session_conflicts")) == 1
    assert app.db.one("SELECT COUNT(*) n FROM messages WHERE message_id='msg_hybrid'")["n"] == 1
    assert json.loads(app.db.one("SELECT context FROM sessions WHERE session_id='ses_late'")["context"])["handoff_incomplete"]


def test_push_idempotency_release_and_epoch(app):
    owners = SessionOwners(app)
    claim = owners.claim("mac-local", "ses_push", create=True)
    rows = [entry(1, "messages", message("ses_push")), entry(3, "todos", {"session_id": "ses_push", "items": '["one"]', "updated_at": 10})]
    first = owners.push("mac-local", "ses_push", claim["epoch"], rows)
    assert first["applied"] == 2 and first["uploaded_upto"] == 3
    again = owners.push("mac-local", "ses_push", claim["epoch"], rows)
    assert again["applied"] == 0 and again["skipped"] == 2
    assert len(app.db.all("SELECT * FROM events WHERE type='session.synced'")) == 1
    reused = copy.deepcopy(rows[:1])
    reused[0]["row_json"]["row"]["content"] = "伪造的重复序号"
    assert owners.push("mac-local", "ses_push", 1, reused)["error"]["code"] == "bad_request"
    assert owners.release("mac-local", "ses_push", 1, 4)["error"]["code"] == "pending_uploads"
    released = owners.release("mac-local", "ses_push", 1, 3, resume=True)
    assert released["owner"] == "cloud" and released["epoch"] == 2 and released["resume"]
    assert owners.claim("mac-local", "ses_push", from_epoch=2)["epoch"] == 3


def test_push_emits_client_messages_once_and_turn_status(app):
    owners = SessionOwners(app)
    owners.claim("mac-local", "ses_events", create=True)
    observed = []
    app.bus.observe(observed.append)
    session = app.db.one("SELECT * FROM sessions WHERE session_id='ses_events'")
    session["context"] = json.dumps({"desktop_turn": "done"})
    rows = [entry(1, "messages", message("ses_events", "msg_user", "question")),
            entry(2, "messages", {**message("ses_events", "msg_answer", "answer"), "role": "assistant", "created_at": 11}),
            entry(3, "sessions", session)]
    assert owners.push("mac-local", "ses_events", 1, rows)["applied"] == 3
    events = [(e["event"], e["payload"]) for e in observed]
    # 同步来的是已完成的整条消息：不伪造 v2 消息流，端收到 sessions.updated{synced} 后重拉 chat.history（CONTRACT「混合执行」）
    message_events = [kind for kind, _ in events if kind in ("delta.message_start", "delta.message_done", "delta.message_patch")]
    assert message_events == []
    assert [p for kind, p in events if kind == "sessions.updated"] == [{"session_id": "ses_events", "change": "synced"}]
    assert next(p for kind, p in events if kind == "delta.turn_done")["status"] == "done"
    assert next(p for kind, p in events if kind == "agent.status")["activity"] == "idle"
    stored = app.db.all("SELECT message_id, role, content FROM messages WHERE session_id='ses_events' ORDER BY created_at")
    assert [(r["message_id"], r["role"], r["content"]) for r in stored] == [("msg_user", "user", "question"), ("msg_answer", "assistant", "answer")]
    count = len(observed)
    assert owners.push("mac-local", "ses_events", 1, rows)["applied"] == 0
    assert len(observed) == count
    assert app.db.one("SELECT COUNT(*) n FROM messages WHERE session_id='ses_events'")["n"] == 2


def test_push_uses_canonical_row_digest(app):
    owners = SessionOwners(app)
    owners.claim("mac-local", "ses_canonical", create=True)
    row = entry(1, "messages", message("ses_canonical"))
    assert owners.push("mac-local", "ses_canonical", 1, [row])["applied"] == 1
    row["row_json"]["row"] = dict(reversed(list(row["row_json"]["row"].items())))
    assert owners.push("mac-local", "ses_canonical", 1, [row])["skipped"] == 1


@pytest.mark.parametrize("bad", [
    entry(2, "kv", {"key": "owner.passphrase", "value": "no"}),
    entry(2, 'messages"; DROP TABLE sessions; --', {}),
    entry(2, "messages", {**message("ses_safe", "msg_bad"), "arbitrary_sql": "delete"}),
    entry(2, "messages", message("other-session", "msg_bad")),
    entry(2, "uploads", {"file_id": "upl_bad", "session_id": "ses_safe", "name": "x", "mime": "text/plain", "size": 1, "path": "../../MEMORY.md", "created_at": 10}),
])
def test_push_rejects_global_tables_columns_paths_atomically(app, bad):
    owners = SessionOwners(app)
    owners.claim("mac-local", "ses_safe", create=True)
    result = owners.push("mac-local", "ses_safe", 1, [entry(1, "messages", message("ses_safe")), bad])
    assert result["error"]["code"] == "bad_request"
    assert not app.db.one("SELECT 1 FROM messages WHERE message_id='msg_hybrid'")
    assert not app.db.one("SELECT 1 FROM session_push_receipts WHERE session_id='ses_safe'")
    assert owners.get("ses_safe")["uploaded_upto"] == 0


def test_cannot_move_existing_message_or_delete_other_session(app):
    owners = SessionOwners(app)
    target = app.session_store.new_session()
    foreign = app.session_store.new_session()
    mid = app.session_store.add_message(foreign, "user", "云端记录")
    owners.claim("mac-local", target)
    assert owners.push("mac-local", target, 1, [entry(1, "messages", message(target, mid))])["error"]["code"] == "bad_request"
    assert owners.push("mac-local", target, 1, [entry(1, "messages", {"message_id": mid}, op="delete")])["error"]["code"] == "bad_request"
    assert app.db.one("SELECT session_id FROM messages WHERE message_id=?", (mid,))["session_id"] == foreign


def test_local_log_monotonic_lease_and_ack(app, monkeypatch):
    sid = app.session_store.new_session()
    log = SessionLog(app)
    clock = [100.0]
    monkeypatch.setattr("pam.hybrid.sessions.time.monotonic", lambda: clock[0])
    log.begin(sid, 1, 10000)
    assert log.valid(sid, 1)
    mid = app.session_store.add_message(sid, "user", "独立日志")
    app.bus.emit("test.local", {"session_id": sid})
    rows = log.pending(sid)
    assert {r["tbl"] for r in rows} == {"messages", "sessions"}
    assert json.loads(next(r["row_json"] for r in rows if r["tbl"] == "messages"))["row"]["message_id"] == mid
    clock[0] = 150.0
    assert not log.valid(sid)
    assert not SessionLog(app).valid(sid)  # 重启不沿用墙钟租约
    assert not log.end(sid, 1)
    log.ack(sid, rows[-1]["lseq"])
    assert not log.pending(sid)
    assert log.end(sid, 1)


def test_snapshot_import_is_session_scoped_and_guarded(app):
    owners = SessionOwners(app)
    sid = app.session_store.new_session()
    assert owners.snapshot(sid, "paired-core")["session_id"] == sid  # 云端所有者可供已配对 Core 同步单会话
    other = app.session_store.new_session()
    app.session_store.add_message(other, "user", "其他会话")
    old = app.session_store.add_message(sid, "user", "旧消息")
    snapshot = owners.snapshot(sid)
    owner = owners.claim("mac-local", sid)
    assert owners.snapshot(sid, "other-core")["error"]["code"] == "denied"
    assert owners.snapshot(sid, "mac-local")["ownership"]["epoch"] == owner["epoch"]
    assert {e["tbl"] for e in snapshot["rows"]} <= set(("sessions", "messages", "usage"))
    assert all((e["row_json"]["row"].get("session_id")) == sid for e in snapshot["rows"])
    app.session_store.add_message(sid, "user", "副本额外消息")
    app.db.kv_set("protected-global", "retain")
    local = SessionLog(app)
    local.import_snapshot(sid, snapshot)
    assert [r["message_id"] for r in app.session_store.history(sid)] == [old]
    assert app.session_store.history(other)[0]["content"] == "其他会话"
    assert app.db.kv_get("protected-global") == "retain"
    assert not local.pending()
    local.begin(sid, 1, time.time() + 60)
    with pytest.raises(ValueError, match="持有"):
        local.import_snapshot(sid, snapshot)


def test_offline_input_after_lease_expiry_is_appended_in_time_order_once(app):
    """断网超过租约、云端接管后才送到的离线输入：作为独立消息追加到会话尾部，按本机时间序、不丢、不重复；冲突留痕并告诉端。"""
    owners = SessionOwners(app)
    owners.claim("mac-local", "ses_off", create=True)
    with app.db.write() as c:
        c.execute("UPDATE session_owner SET lease_until=0 WHERE session_id='ses_off'")
    owners.expire()
    app.session_store.add_message("ses_off", "user", "云端接管后手机发的", message_id="msg_cloud_user", created_at=time.time() + 5)
    seen = []
    app.bus.observe(seen.append)
    rows = [entry(1, "messages", {**message("ses_off", "msg_off_b", "离线第二句"), "created_at": 12}, ts=12),
            entry(2, "messages", {**message("ses_off", "msg_off_a", "离线第一句"), "created_at": 11}, ts=11),
            entry(3, "messages", {**message("ses_off", "msg_off_r", "本机当时的回复"), "role": "assistant", "created_at": 13}, ts=13),
            entry(4, "messages", {**message("ses_off", "msg_off_c", "离线第三句，没等到回复"), "created_at": 14}, ts=14)]
    first = owners.push("mac-local", "ses_off", 1, rows)
    assert first["owner_changed"] and first["conflicts"] == 4 and first["ack_upto"] == 4
    order = [m["message_id"] for m in app.db.all("SELECT message_id FROM messages WHERE session_id='ses_off' ORDER BY created_at, message_id")]
    assert order == ["msg_cloud_user", "msg_off_a", "msg_off_b", "msg_off_r", "msg_off_c"]  # 追加在云端现有消息之后，离线段内按本机时间序（没等到回复的那句排最后）
    meta = json.loads(app.db.one("SELECT meta FROM messages WHERE message_id='msg_off_a'")["meta"])["offline"]
    assert meta == {"from": "mac-local", "epoch": 1, "at": 11}
    queued = app.db.all("SELECT message_id,status,created_at FROM hybrid_inputs WHERE session_id='ses_off'")
    assert [q["message_id"] for q in queued] == ["msg_off_c"] and queued[0]["status"] in ("queued", "running")  # 没等到回复的那句排进云端队列，用的还是原来的 message_id
    assert queued[0]["created_at"] == app.db.one("SELECT created_at FROM messages WHERE message_id='msg_off_c'")["created_at"]
    assert app.db.one("SELECT COUNT(*) n FROM session_conflicts WHERE session_id='ses_off'")["n"] == 4
    note = next(e["payload"] for e in seen if e["event"] == "sessions.updated" and e["payload"].get("change") == "conflict")
    assert note["merged"] == ["msg_off_a", "msg_off_b", "msg_off_r"] and note["queued"] == ["msg_off_c"]
    again = owners.push("mac-local", "ses_off", 1, rows)  # 重送：回执已有，什么都不重复
    assert again["skipped"] == 4
    assert app.db.one("SELECT COUNT(*) n FROM messages WHERE session_id='ses_off' AND message_id LIKE 'msg_off_%'")["n"] == 4
    assert app.db.one("SELECT COUNT(*) n FROM hybrid_inputs WHERE session_id='ses_off'")["n"] == 1


def test_usage_id_collision_does_not_poison_push(app):
    """N07「1/10 次根本没上送」：云端恰好有一行别的会话 / 无会话的用量与 Mac 这行同号（usage.id 各端自增），不能因此把整批上送拒收。"""
    owners = SessionOwners(app)
    owner = owners.claim("mac-local", "ses_use", create=True)
    with app.db.write() as c:
        c.execute("INSERT INTO usage(id,session_id,role,model,prompt_tokens,completion_tokens,ts) VALUES(5,NULL,'chat','x',1,1,1)")
    row = {"id": 5, "session_id": "ses_use", "role": "chat", "model": "stub-model", "prompt_tokens": 10, "completion_tokens": 5, "ts": 2}
    out = owners.push("mac-local", "ses_use", owner["epoch"], [entry(1, "usage", row), entry(2, "messages", message("ses_use", "msg_after_usage", "用量之后的消息"))])
    assert "error" not in out and out["applied"] == 2 and out["ack_upto"] == 2
    assert app.db.one("SELECT COUNT(*) n FROM usage WHERE session_id='ses_use'")["n"] == 1
    assert app.db.one("SELECT COUNT(*) n FROM usage WHERE id=5 AND session_id IS NULL")["n"] == 1  # 云端原来那行不动


def test_reclaim_restores_cursor_per_origin_from_applied_receipts(app):
    owners = SessionOwners(app)
    sid = app.session_store.new_session()
    first = owners.claim("mac-local", sid)
    assert first["epoch"] == 1 and first["uploaded_upto"] == 0
    a_row = entry(900, "messages", message(sid, "msg_a_900", "A 的 900"))
    assert owners.push("mac-local", sid, first["epoch"], [a_row])["applied"] == 1
    assert owners.get(sid)["uploaded_upto"] == 900
    assert owners.release("mac-local", sid, first["epoch"], 900)["owner"] == "cloud"

    b_claim = owners.claim("other-local", sid)
    assert b_claim["owner"] == "other-local" and b_claim["uploaded_upto"] == 0
    b_row = entry(1, "messages", message(sid, "msg_b_1", "B 的 1"))
    assert owners.push("other-local", sid, b_claim["epoch"], [b_row])["applied"] == 1
    replay = owners.push("other-local", sid, b_claim["epoch"], [b_row])
    assert replay["applied"] == 0 and replay["skipped"] == 1
    assert owners.release("other-local", sid, b_claim["epoch"], 1)["owner"] == "cloud"

    a_again = owners.claim("mac-local", sid)
    assert a_again["owner"] == "mac-local" and a_again["uploaded_upto"] == 900
    stale = owners.push("mac-local", sid, a_again["epoch"], [entry(899, "messages", message(sid, "msg_a_899", "旧未见 899"))])
    assert stale["error"] == {"code": "bad_request", "message": "out_of_order"}
    assert not app.db.one("SELECT 1 FROM messages WHERE message_id='msg_a_899'")
    fresh = owners.push("mac-local", sid, a_again["epoch"], [entry(901, "messages", message(sid, "msg_a_901", "新 901"))])
    assert fresh["applied"] == 1 and fresh["uploaded_upto"] == 901


def test_push_repairs_polluted_cursor_from_applied_receipts(app):
    """旧版 B 已认领时继承了 A 的游标 900，但 B 自身没有 applied 回执：push 在 out_of_order 分支按真实回执复核并在事务内纠偏，真实已确认的旧未见序号仍拒收，失败批次回滚。"""
    owners = SessionOwners(app)
    sid = app.session_store.new_session()
    with app.db.write() as c:  # 手动还原旧版遗留状态：B 已认领、游标被 A=900 污染，但没有任何 B 的 applied 回执
        c.execute("INSERT INTO session_owner(session_id,owner,epoch,lease_until,uploaded_upto) VALUES(?,?,?,?,?)",
                  (sid, "other-local", 1, time.time() + 60, 900))
    assert owners.get(sid)["owner"] == "other-local" and owners.get(sid)["uploaded_upto"] == 900
    assert not app.db.one("SELECT 1 FROM session_push_receipts WHERE origin_core='other-local' AND session_id=?", (sid,))
    first = owners.push("other-local", sid, 1, [entry(1, "messages", message(sid, "msg_b_1", "B 的 1"))])
    assert "error" not in first and first["applied"] == 1 and first["uploaded_upto"] == 1 and first["ack_upto"] == 1
    assert owners.get(sid)["uploaded_upto"] == 1
    assert app.db.one("SELECT COUNT(*) n FROM messages WHERE message_id='msg_b_1'")["n"] == 1
    assert owners.push("other-local", sid, 1, [entry(5, "messages", message(sid, "msg_b_5", "B 的 5"))])["applied"] == 1
    stale = owners.push("other-local", sid, 1, [entry(3, "messages", message(sid, "msg_b_3", "旧未见 3"))])
    assert stale["error"] == {"code": "bad_request", "message": "out_of_order"}
    assert not app.db.one("SELECT 1 FROM messages WHERE message_id='msg_b_3'")
    assert not app.db.one("SELECT 1 FROM session_push_receipts WHERE origin_core='other-local' AND session_id=? AND lseq=3", (sid,))
    assert owners.get(sid)["uploaded_upto"] == 5

    rollback_sid = app.session_store.new_session()
    with app.db.write() as c:
        c.execute("INSERT INTO session_owner(session_id,owner,epoch,lease_until,uploaded_upto) VALUES(?,?,?,?,?)",
                  (rollback_sid, "other-local", 1, time.time() + 60, 900))
    failed = owners.push("other-local", rollback_sid, 1, [
        entry(1, "messages", message(rollback_sid, "msg_rb_1", "纠偏后失败批次的第一行")),
        entry(2, "kv", {"key": "owner.passphrase", "value": "no"}),
    ])
    assert failed["error"]["code"] == "bad_request"
    assert owners.get(rollback_sid)["uploaded_upto"] == 900
    assert not app.db.one("SELECT 1 FROM messages WHERE message_id='msg_rb_1'")
    assert not app.db.one("SELECT 1 FROM session_push_receipts WHERE origin_core='other-local' AND session_id=?", (rollback_sid,))


def test_expiry_takeover_and_late_conflict_do_not_advance_new_owner_cursor(app):
    owners = SessionOwners(app)
    sid = app.session_store.new_session()
    a_claim = owners.claim("mac-local", sid)
    assert owners.push("mac-local", sid, a_claim["epoch"], [entry(1, "messages", message(sid, "msg_a_applied", "A 先上送"))])["applied"] == 1
    with app.db.write() as c:
        c.execute("UPDATE session_owner SET lease_until=0 WHERE session_id=?", (sid,))
    expired = owners.expire()
    assert expired[0]["epoch"] == a_claim["epoch"] + 1

    b_claim = owners.claim("other-local", sid)
    assert b_claim["owner"] == "other-local" and b_claim["uploaded_upto"] == 0
    assert owners.push("other-local", sid, b_claim["epoch"], [entry(1, "messages", message(sid, "msg_b_applied", "B 上送"))])["applied"] == 1
    assert owners.get(sid)["uploaded_upto"] == 1

    late = owners.push("mac-local", sid, a_claim["epoch"], [entry(2, "messages", message(sid, "msg_a_late", "A 迟到"))])
    assert late["owner_changed"] and late["conflicts"] == 1 and late["ack_upto"] == 2
    owner_row = owners.get(sid)
    assert owner_row["owner"] == "other-local" and owner_row["epoch"] == b_claim["epoch"]
    assert owner_row["uploaded_upto"] == 1
    assert app.db.one("SELECT outcome FROM session_push_receipts WHERE origin_core='mac-local' AND session_id=? AND lseq=2", (sid,))["outcome"] == "conflict"

    assert owners.push("other-local", sid, b_claim["epoch"], [entry(2, "messages", message(sid, "msg_b_2", "B 继续"))])["applied"] == 1
    assert owners.release("other-local", sid, b_claim["epoch"], 2)["owner"] == "cloud"
    a_again = owners.claim("mac-local", sid)
    assert a_again["uploaded_upto"] == 1  # 冲突的 lseq=2 不算进度，只按 applied 回执恢复

def test_append_only_usage_ignores_incoming_local_id_and_rejects_non_append(app):
    owners = SessionOwners(app)
    owner = owners.claim("mac-local", "ses_ap", create=True)
    row = {"id": 1, "session_id": "ses_ap", "role": "chat", "model": "m", "prompt_tokens": 1, "completion_tokens": 1, "ts": 1}
    with app.db.write() as c:
        c.execute("INSERT INTO usage(id,session_id,role,model,prompt_tokens,completion_tokens,ts) VALUES(1,'ses_other','chat','m',1,1,1)")
    assert owners.push("mac-local", "ses_ap", owner["epoch"], [entry(1, "usage", row)])["applied"] == 1
    assert owners.push("mac-local", "ses_ap", owner["epoch"], [entry(2, "usage", row, op="delete")])["error"]["code"] == "bad_request"
    assert owners.push("mac-local", "ses_ap", owner["epoch"], [entry(3, "usage", {**row, "session_id": "ses_other"})])["error"]["code"] == "bad_request"
    assert app.db.one("SELECT COUNT(*) n FROM usage")["n"] == 2
