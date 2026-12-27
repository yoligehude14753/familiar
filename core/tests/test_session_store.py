"""会话 / 消息 / 卡片 / 待办 / 排队输入的写接口（X19）：这几张表只从属主模块写，别处调这里的方法。
覆盖：追加消息 + 全文索引、列白名单、删会话只删 sessions 行、遗忘改写 + 索引、镜像行未知列、待办整体替换、卡片 put/patch/drop、排队输入 claim/release/annotate/drop。
跑：uv run pytest tests/test_session_store.py"""
import json

import pytest

from pam.store import tables
from pam.store.db import new_id, now


def _fts(app, word):
    return app.db.one("SELECT COUNT(*) AS n FROM messages_fts WHERE messages_fts MATCH ?", (word,))["n"]


def _events(app, kind):
    out = []
    app.bus._observers.append(lambda ev: out.append(ev["payload"]) if ev.get("event") == kind else None)
    return out


def test_add_message_touches_session_and_indexes(app):
    st = app.session_store
    sid = st.new_session("side", title="t")
    before = app.db.one("SELECT updated_at FROM sessions WHERE session_id=?", (sid,))["updated_at"]
    mid = st.add_message(sid, "user", "zebrafruit hello", meta={"k": 1}, created_at=before - 5)
    row = app.db.one("SELECT * FROM messages WHERE message_id=?", (mid,))
    assert row["session_id"] == sid and json.loads(row["meta"]) == {"k": 1}
    assert app.db.one("SELECT updated_at FROM sessions WHERE session_id=?", (sid,))["updated_at"] >= before  # touch
    assert _fts(app, "zebrafruit") == 1
    mid2 = st.add_message(sid, "user", "quietly", touch=False)
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (mid2,))


def test_add_message_conflict_modes(app):
    st = app.session_store
    sid = st.new_session("side")
    mid = st.add_message(sid, "tool", "first", meta={"a": 1}, message_id="m_x")
    st.add_message(sid, "tool", "second", message_id=mid, on_conflict="ignore")
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", (mid,))["content"] == "first"
    st.add_message(sid, "tool", "third", meta={"a": 2}, message_id=mid, on_conflict="update")
    row = app.db.one("SELECT content, meta FROM messages WHERE message_id=?", (mid,))
    assert row["content"] == "third" and json.loads(row["meta"]) == {"a": 2}


def test_patch_whitelist_raises(app):
    st = app.session_store
    sid = st.new_session("side")
    mid = st.add_message(sid, "user", "x")
    with pytest.raises(ValueError):
        st.session_patch(sid, nope=1)
    with pytest.raises(ValueError):
        st.session_patch(sid, session_id="other")  # 主键不是可改的列
    with pytest.raises(ValueError):
        st.message_patch(mid, nope=1)
    with pytest.raises(ValueError):
        st.message_patch(mid, message_id="other")
    with pytest.raises(ValueError):
        app.presentations.patch("wgt_x", session_id_x=1)
    assert st.session_patch(sid, title="新标题") == 1
    assert app.db.one("SELECT title FROM sessions WHERE session_id=?", (sid,))["title"] == "新标题"


def test_session_patch_event_only_when_asked(app):
    st = app.session_store
    sid = st.new_session("side")
    got = _events(app, "sessions.updated")
    st.session_patch(sid, title="a")
    assert not got
    st.session_patch(sid, title="b", change="renamed")
    assert got and got[-1]["session_id"] == sid and got[-1]["change"] == "renamed"


def test_session_delete_removes_only_the_sessions_row(app):
    st = app.session_store
    sid = st.new_session("side")
    mid = st.add_message(sid, "user", "keepme")
    st.todos_replace(sid, [{"text": "a"}])
    assert st.session_delete([sid]) == 1
    assert not app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,))
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (mid,))  # 其余表归遗忘编排
    assert app.db.one("SELECT 1 AS x FROM todos WHERE session_id=?", (sid,))


def test_message_redact_rewrites_and_reindexes(app):
    st = app.session_store
    sid = st.new_session("side")
    a = st.add_message(sid, "assistant", "secretword in text")
    b = st.add_message(sid, "assistant", "plain")
    assert _fts(app, "secretword") == 1
    n = st.message_redact([a, b, "m_missing"], lambda r: {"content": r["content"].replace("secretword", "redacted")} if "secretword" in r["content"] else None)
    assert n == 1
    assert _fts(app, "secretword") == 0 and _fts(app, "redacted") == 1
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", (b,))["content"] == "plain"


def test_message_delete_and_meta_helpers(app):
    st = app.session_store
    sid = st.new_session("side")
    a = st.add_message(sid, "assistant", "one", meta={"x": 1})
    b = st.add_message(sid, "assistant", "two", tool_calls=[{"id": "c1", "function": {"name": "f", "arguments": "{}"}}])
    assert st.message_meta_merge(a, {"y": 2}) and json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (a,))["meta"]) == {"x": 1, "y": 2}
    assert st.message_meta_set([a], {"z": 3}, role="assistant") == 1
    assert st.message_meta_set([a], {"z": 3}, role="user") == 0
    with pytest.raises(ValueError):
        st.message_meta_set([a], {"bad key": 1})
    assert st.message_meta_set([a], {"obj": {"k": "中", "n": [1, 2]}}) == 1  # dict / list 按 JSON 结构写，不是字符串
    assert json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (a,))["meta"])["obj"] == {"k": "中", "n": [1, 2]}
    assert st.message_delete([b], no_tool_calls=True) == 0  # 带工具调用的不删
    assert st.message_delete([a, b]) == 2
    assert _fts(app, "one") == 0


def test_mirror_row_drops_unknown_columns(app):
    sid = new_id("ses")
    tables.upsert_row(app, "sessions", {"session_id": sid, "kind": "side", "title": "m", "created_at": now(), "updated_at": now(), "evil_col": "x"})
    assert app.db.one("SELECT title FROM sessions WHERE session_id=?", (sid,))["title"] == "m"
    tables.upsert_row(app, "messages", {"message_id": "m_mirror", "session_id": sid, "role": "user", "content": "mirrored", "created_at": now(), "evil_col": "x"})
    assert app.db.one("SELECT content FROM messages WHERE message_id='m_mirror'")["content"] == "mirrored"
    tables.upsert_row(app, "todos", {"session_id": sid, "items": "[]", "updated_at": now(), "evil_col": "x"})
    tables.upsert_row(app, "presentations", {"presentation_id": "wgt_m", "kind": "option", "data": "{}", "session_id": sid, "created_at": now(), "evil_col": "x"})
    assert app.db.one("SELECT 1 AS x FROM todos WHERE session_id=?", (sid,)) and app.db.one("SELECT 1 AS x FROM presentations WHERE presentation_id='wgt_m'")
    with pytest.raises(ValueError):
        tables.upsert_row(app, "no_such_table", {"a": 1})
    assert tables.delete_where(app, "messages", {"message_id": "m_mirror"}) == 1
    with pytest.raises(ValueError):
        tables.delete_where(app, "messages", {"nope": 1})


def test_mirror_cols_are_the_single_whitelist():
    from pam.chat import session_store
    assert session_store.SESSION_COLS | {"session_id"} == tables.MIRROR_COLS["sessions"]
    assert session_store.MESSAGE_COLS | {"message_id"} == tables.MIRROR_COLS["messages"]
    assert set(tables.MIRROR_TABLES) >= {"sessions", "messages", "todos", "presentations", "compactions", "usage"}


def test_todos_replace(app):
    st = app.session_store
    sid = st.new_session("side")
    st.todos_replace(sid, [{"text": "a", "done": False}])
    assert json.loads(app.db.one("SELECT items FROM todos WHERE session_id=?", (sid,))["items"]) == [{"text": "a", "done": False}]
    st.todos_replace(sid, [])
    assert json.loads(app.db.one("SELECT items FROM todos WHERE session_id=?", (sid,))["items"]) == []
    assert app.db.one("SELECT COUNT(*) AS n FROM todos WHERE session_id=?", (sid,))["n"] == 1


def test_presentations_put_patch_drop(app):
    p = app.presentations
    sid = app.session_store.new_session("side")
    p.put({"presentation_id": "wgt_a", "kind": "option", "data": "{}", "session_id": sid, "created_at": now()})
    assert p.patch("wgt_a", state={"selectedText": "x"}) == 1
    assert json.loads(app.db.one("SELECT state FROM presentations WHERE presentation_id='wgt_a'")["state"]) == {"selectedText": "x"}
    assert p.drop(["wgt_a"], unattached=True, session_id="other") == 0
    assert p.drop(["wgt_a"], unattached=True, session_id=sid) == 1


# ---------------------------------------------------------------- 排队输入（hybrid_inputs 只从 turn_queue 写）

def _queued(app, mid="m_q1", sid="main", status="queued", meta="{}"):
    app.session_store.add_message(sid, "user", "排着的", message_id=mid)
    with app.db.write() as c:
        c.execute("INSERT INTO hybrid_inputs(message_id,session_id,text,meta,reply_target,status,created_at) VALUES(?,?,?,?,NULL,?,?)",
                  (mid, sid, "排着的", meta, status, now()))
    return mid


def _status(app, mid):
    return app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (mid,))["status"]


def test_queue_claim_release_annotate(app):
    q = app.agent.queue
    mid = _queued(app)
    assert q.claim(mid) is True and _status(app, mid) == "succeeded"
    assert q.claim(mid) is False  # 同一句认领两次，第二次失败
    assert q.release(mid) is True and _status(app, mid) == "queued"
    assert q.release(mid) is False  # 已经是 pending
    assert q.annotate(mid, steer_note="n") and json.loads(app.db.one("SELECT meta FROM hybrid_inputs WHERE message_id=?", (mid,))["meta"]) == {"steer_note": "n"}
    assert q.annotate("m_none", a=1) is False


def test_queue_drop_and_drop_pending(app):
    q = app.agent.queue
    a, b = _queued(app, "m_a"), _queued(app, "m_b", status="succeeded")
    assert q.drop_pending(["main"]) == 1 and _status(app, a) == "cancelled" and _status(app, b) == "succeeded"
    assert q.drop(ids=[a]) == 1 and not app.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE message_id=?", (a,))
    assert q.drop(session_ids=["main"]) == 1
    assert q.drop() == 0


def test_queue_settle_and_deliver(app):
    q = app.agent.queue
    a, b = _queued(app, "m_r1", status="running"), _queued(app, "m_r2", sid="other", status="running")
    q.settle_running({"main"})
    assert _status(app, a) == "succeeded" and _status(app, b) == "queued"
    q.deliver_pending("other")
    assert _status(app, b) == "succeeded"


def test_queue_upsert_row_only_known_columns(app):
    q = app.agent.queue
    app.session_store.add_message("main", "user", "x", message_id="m_u")
    q.upsert_row({"message_id": "m_u", "session_id": "main", "text": "x", "meta": "{}", "status": "pending", "created_at": now(), "evil": 1})  # 老词的行：落库时换成统一词
    assert _status(app, "m_u") == "queued"


def test_reallocate_seq_refreshes_created_at_for_queued_and_steered_input(app):
    st = app.session_store
    sid = st.new_session("side", title="reallocate")
    first = st.add_message(sid, "user", "排队的输入", created_at=1000.0)
    before = now()
    assert st.reallocate_seq(first) == 1  # 已在队尾：序号不涨，时间要挪到此刻
    row = app.db.one("SELECT session_seq, created_at FROM messages WHERE message_id=?", (first,))
    assert row["session_seq"] == 1 and row["created_at"] >= before
    # 已在队尾的队列输入在 clear.cut 之后仍能被 since 查到（旧实现 created_at 还是 1000，会被 since 过滤掉）
    later = app.db.one("SELECT created_at FROM messages WHERE message_id=?", (first,))["created_at"]
    assert [r["message_id"] for r in st.history(sid, limit=10, since=later - 1.0)] == [first]

    second = st.add_message(sid, "assistant", "夹在中间", created_at=1500.0)
    moved = st.reallocate_seq(first)
    assert moved == 3 and st.reallocate_seq(first) == 3  # 再调不白涨序号
    rows = st.history(sid, limit=10)
    assert [r["message_id"] for r in rows] == [second, first]
    assert rows[-1]["created_at"] >= before and rows[-1]["session_seq"] == 3
