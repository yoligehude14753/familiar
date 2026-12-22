# 授权表 grants / 审批表 approvals 只由哨兵写（M50）：sentinel.grant / revoke / revoke_session / drop_orphans / adopt，以及 task_grants 的来源注册。
# 跑：uv run pytest tests/test_grants_single_writer.py
import json

import pytest

from pam.tasking import task_grants
from pam.chat.sessions import purge_session


def _rows(app, sql="SELECT * FROM grants ORDER BY grant_id", args=()):
    return app.db.all(sql, args)


def _raw_grant(app, gid, *, lifetime="durable", session_id=None, scope_type=None, scope_id=None, tool="channel:email", val="a@b.c"):
    with app.db.write() as c:
        c.execute("INSERT INTO grants(grant_id,tool,effect,scope_kind,scope_value,lifetime,session_id,source_approval,created_at,scope_type,scope_id)"
                  " VALUES(?,?,?,?,?,?,?,NULL,1.0,?,?)", (gid, tool, "allow", "recipient", val, lifetime, session_id, scope_type, scope_id))


def test_grant_inserts_and_replaces_opposite(app):
    g1 = app.sentinel.grant("channel:email", "allow", "recipient", "bob@example.com", "durable", "main")
    assert [r["grant_id"] for r in _rows(app)] == [g1]
    assert app.sentinel.grant("channel:email", "allow", "recipient", "bob@example.com", "durable", "main") == g1  # 同样的不重复记
    g2 = app.sentinel.grant("channel:email", "deny", "recipient", "bob@example.com", "durable", "main")
    assert [(r["grant_id"], r["effect"]) for r in _rows(app)] == [(g2, "deny")]  # 相反的旧选择被换掉


def test_grant_keeps_opposite_when_not_replacing(app):
    app.sentinel.grant("channel:email", "allow", "recipient", "bob@example.com")
    app.sentinel.grant("channel:email", "deny", "recipient", "bob@example.com", replace_opposite=False)
    assert sorted(r["effect"] for r in _rows(app)) == ["allow", "deny"]


def test_revoke_returns_count(app):
    a = app.sentinel.grant("channel:email", "allow", "recipient", "a@example.com")
    b = app.sentinel.grant("channel:email", "allow", "recipient", "b@example.com")
    assert app.sentinel.revoke([a, "grt_nope"]) == 1
    assert app.sentinel.revoke(b) == 1
    assert app.sentinel.revoke([]) == 0
    assert _rows(app) == []


def test_revoke_session_keeps_durable_and_other_sessions(app):
    _raw_grant(app, "g_s1", lifetime="session", session_id="s1", scope_type="turn", scope_id="t1")
    _raw_grant(app, "g_s2", lifetime="session", session_id="s2", scope_type="turn", scope_id="t2")
    _raw_grant(app, "g_d", lifetime="durable", session_id="s1")
    assert app.sentinel.revoke_session(["s1"]) == 1
    assert sorted(r["grant_id"] for r in _rows(app)) == ["g_d", "g_s2"]


def test_purge_session_clears_session_grants_in_same_transaction(app, monkeypatch):
    with app.db.write() as c:
        c.execute("INSERT INTO sessions(session_id,kind,created_at,updated_at) VALUES('s1','side',1,1)")
    _raw_grant(app, "g_s", lifetime="session", session_id="s1", scope_type="turn", scope_id="t1")
    _raw_grant(app, "g_d", lifetime="durable")
    purge_session(app, "s1")
    assert [r["grant_id"] for r in _rows(app)] == ["g_d"]


def test_revoke_session_rolls_back_with_caller_transaction(app):
    _raw_grant(app, "g_s", lifetime="session", session_id="s1", scope_type="turn", scope_id="t1")
    with pytest.raises(RuntimeError):
        with app.db.write() as c:
            app.sentinel.revoke_session(["s1"], c)
            raise RuntimeError("后面的删除失败")
    assert [r["grant_id"] for r in _rows(app)] == ["g_s"]  # 同一个事务：回滚时授权也不丢


def test_drop_orphans_four_cases(app):
    with app.db.write() as c:
        c.execute("INSERT INTO sessions(session_id,kind,created_at,updated_at) VALUES('live','side',1,1)")
    _raw_grant(app, "g_gone_session", lifetime="session", session_id="gone")
    _raw_grant(app, "g_turn", scope_type="turn", scope_id="t1")
    _raw_grant(app, "g_sched", scope_type="schedule", scope_id="job_gone")
    _raw_grant(app, "g_idea", scope_type="idea", scope_id="idea_gone")
    _raw_grant(app, "g_keep", lifetime="session", session_id="live")
    _raw_grant(app, "g_durable")
    assert app.sentinel.drop_orphans() == 4
    assert sorted(r["grant_id"] for r in _rows(app)) == ["g_durable", "g_keep"]


def _approval(aid="apr_x"):
    return {"approval_id": aid, "tool": "email.send", "payload": "{}", "scope": json.dumps({"channel": "email", "recipient": "a@b.c"}),
            "origin": "chat", "session_id": "main", "status": "pending", "reason": "", "created_at": 1.0, "card": "{}", "not_a_column": 1}


def test_adopt_is_idempotent_and_decidable(app):
    assert app.sentinel.adopt(_approval()) is True
    assert app.sentinel.adopt(_approval()) is False
    assert app.db.one("SELECT COUNT(*) AS n FROM approvals WHERE approval_id='apr_x'")["n"] == 1
    app.sentinel.decide("apr_x", "deny")
    assert app.db.one("SELECT status FROM approvals WHERE approval_id='apr_x'")["status"] != "pending"


def test_live_turns_merges_registered_sources_and_tolerates_missing_kinds(app, monkeypatch):
    monkeypatch.setattr(task_grants, "_SOURCES", {})
    assert task_grants.live_turns(app) == {}  # 没注册任何来源也不报错
    task_grants.register("chat", lambda a: {"t1": {"title": "聊", "session_id": "s1"}})
    task_grants.register("phone", lambda a: {"p1": {"title": "发照片", "session_id": "s2"}})
    task_grants.register("browser", lambda a: {})
    assert task_grants.live_turns(app) == {"t1": {"kind": "chat", "title": "聊", "session_id": "s1"},
                                           "p1": {"kind": "phone", "title": "发照片", "session_id": "s2"}}


def test_real_sources_are_registered():
    import pam.turn.agent, pam.browser.manager, pam.phone.phone_use  # noqa: F401, E401

    assert {"chat", "phone", "browser"} <= set(task_grants._SOURCES)
