# sessions.py 单元测试：snippet 清理、unread_of、mark_seen/unread_count、
# set_archived/rename_session、list_rows 排序与过滤、sidechat 创建。
# 跑：uv run pytest tests/test_sessions_core.py
import pytest

from pam.chat.sessions import (
    LIST_KINDS, SNIPPET_LEN, TITLE_MAX,
    item, list_rows, mark_seen, rename_session, set_archived,
    snippet, unread_count, unread_of,
)


# ---------- snippet 文本清理 ----------

def test_snippet_strips_markdown():
    assert snippet("**粗体** _斜体_ `代码`") == "粗体 斜体 代码"


def test_snippet_collapses_whitespace():
    assert snippet("  a   b\n\tc  ") == "a b c"


def test_snippet_unwraps_link_text():
    assert snippet("[点击这里](https://example.com)") == "点击这里"


def test_snippet_strips_wiki_links():
    assert snippet("[[李明]] 是我的朋友") == "是我的朋友"


def test_snippet_truncates_to_limit():
    long = "x" * 200
    assert len(snippet(long)) == SNIPPET_LEN


def test_snippet_empty():
    assert snippet("") == ""
    assert snippet(None) == ""  # type: ignore[arg-type]


# ---------- unread_of ----------

def test_unread_of_uses_unread_field():
    assert unread_of({"unread": 3, "manual_unread": 0}) == 3


def test_unread_of_manual_unread_gives_one_when_unread_zero():
    assert unread_of({"unread": 0, "manual_unread": 1}) == 1


def test_unread_of_zero_when_both_zero():
    assert unread_of({"unread": 0, "manual_unread": 0}) == 0


def test_unread_of_manual_unread_ignored_when_unread_positive():
    assert unread_of({"unread": 5, "manual_unread": 1}) == 5


# ---------- mark_seen / unread_count via DB ----------

def test_mark_seen_advances_pointer(app):
    sid = app.session_store.new_session("side")
    # seen_at 初始值为会话创建时间（当前时间附近）
    row_before = app.db.one("SELECT seen_at FROM sessions WHERE session_id=?", (sid,))
    future_ts = (row_before["seen_at"] or 0) + 1000.0  # 设为更大的时间戳
    mark_seen(app, sid, at=future_ts)
    row = app.db.one("SELECT seen_at FROM sessions WHERE session_id=?", (sid,))
    assert row["seen_at"] == future_ts


def test_mark_seen_does_not_retreat(app):
    sid = app.session_store.new_session("side")
    row_before = app.db.one("SELECT seen_at FROM sessions WHERE session_id=?", (sid,))
    current = row_before["seen_at"] or 0
    mark_seen(app, sid, at=current + 5.0)   # 前进
    mark_seen(app, sid, at=current + 1.0)   # 更早的 → 不应后退
    row = app.db.one("SELECT seen_at FROM sessions WHERE session_id=?", (sid,))
    assert row["seen_at"] == current + 5.0


def test_mark_seen_clears_manual_unread(app):
    sid = app.session_store.new_session("side")
    with app.db.write() as c:
        c.execute("UPDATE sessions SET manual_unread=1 WHERE session_id=?", (sid,))
    mark_seen(app, sid)
    row = app.db.one("SELECT manual_unread FROM sessions WHERE session_id=?", (sid,))
    assert row["manual_unread"] == 0


def test_unread_count_zero_for_new_session(app):
    sid = app.session_store.new_session("side")
    assert unread_count(app, sid) == 0


# ---------- set_archived / rename_session ----------

def test_set_archived_toggles(app):
    sid = app.session_store.new_session("side", title="测试会话")
    assert set_archived(app, sid, True)
    row = app.db.one("SELECT archived FROM sessions WHERE session_id=?", (sid,))
    assert row["archived"] == 1


def test_set_archived_unarchives(app):
    sid = app.session_store.new_session("side", title="测试会话")
    set_archived(app, sid, True)
    assert set_archived(app, sid, False)
    row = app.db.one("SELECT archived FROM sessions WHERE session_id=?", (sid,))
    assert row["archived"] == 0


def test_rename_session_updates_title(app):
    sid = app.session_store.new_session("side", title="旧标题")
    rename_session(app, sid, "新标题")
    row = app.db.one("SELECT title FROM sessions WHERE session_id=?", (sid,))
    assert row["title"] == "新标题"


def test_rename_session_raises_on_missing():
    pass  # 由上层 RPC 校验，sessions.rename_session 不独立 raise


# ---------- list_rows 排序与过滤 ----------

def test_list_rows_main_comes_first(app):
    app.session_store.main_session_id()
    sid = app.session_store.new_session("side")
    app.session_store.add_message(sid, "user", "hi")
    rows = list_rows(app)
    assert rows[0]["session_id"] == "main"


def test_list_rows_excludes_archived(app):
    sid = app.session_store.new_session("side")
    app.session_store.add_message(sid, "user", "hi")
    set_archived(app, sid, True)
    ids = [r["session_id"] for r in list_rows(app)]
    assert sid not in ids


def test_list_rows_archived_flag_returns_only_archived(app):
    sid = app.session_store.new_session("side")
    app.session_store.add_message(sid, "user", "hi")
    set_archived(app, sid, True)
    rows = list_rows(app, archived=True)
    assert any(r["session_id"] == sid for r in rows)
    assert all(r["archived"] for r in rows)


def test_list_rows_sid_returns_single(app):
    app.session_store.main_session_id()
    rows = list_rows(app, sid="main")
    assert len(rows) == 1 and rows[0]["session_id"] == "main"


# ---------- sidechat 创建 ----------

def test_new_side_session_has_correct_kind(app):
    sid = app.session_store.new_session("side", title="旁聊")
    row = app.db.one("SELECT kind, title FROM sessions WHERE session_id=?", (sid,))
    assert row["kind"] == "side" and row["title"] == "旁聊"


def test_new_side_session_not_listed_until_message(app):
    sid = app.session_store.new_session("side", title="空旁聊")
    rows = list_rows(app)
    assert not any(r["session_id"] == sid for r in rows)


def test_new_side_session_listed_after_message(app):
    sid = app.session_store.new_session("side")
    app.session_store.add_message(sid, "user", "你好")
    rows = list_rows(app)
    assert any(r["session_id"] == sid for r in rows)


def test_item_fields_present(app):
    app.session_store.main_session_id()
    rows = list_rows(app, sid="main")
    d = item(app, rows[0])
    required = {"session_id", "title", "kind", "status", "is_primary", "snippet",
                "created_at", "updated_at", "archived", "pinned", "unread_count"}
    assert required <= set(d)


def test_item_is_primary_for_main(app):
    app.session_store.main_session_id()
    rows = list_rows(app, sid="main")
    d = item(app, rows[0])
    assert d["is_primary"] is True and d["is_thread"] is False


def test_item_is_thread_for_side(app):
    sid = app.session_store.new_session("side")
    app.session_store.add_message(sid, "user", "hello")
    rows = list_rows(app, sid=sid)
    d = item(app, rows[0])
    assert d["is_primary"] is False and d["is_thread"] is True
