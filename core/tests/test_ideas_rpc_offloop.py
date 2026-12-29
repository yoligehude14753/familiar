"""验证点子列表、详情、执行和反馈的库读都在工作线程。
运行：.venv/bin/pytest -q tests/test_ideas_rpc_offloop.py
依赖：启用点子模块的临时 App 和 SQLite。
"""
import asyncio
import threading

import pytest

from pam.entry.rpc import Rpc
from pam.jobs import bg


@pytest.mark.cfg(modules={"ideas": True})
async def test_ideas_rpc_reads_off_loop(app, monkeypatch):
    monkeypatch.setattr(bg, "_current", app.job_manager.bg)
    app.modules.set("ideas", True)
    sid = app.session_store.new_session("idea", "计划")
    with app.db.write() as c:
        c.execute("INSERT INTO ideas(idea_id,title,dedup_key,expires_at,created_at,build_status,session_id) "
                  "VALUES('idea_r8','计划','k_r8',9e12,1,'in_progress',?)", (sid,))
    rpc = Rpc(app, asyncio.ensure_future)
    loop_tid = threading.get_ident()
    reads = []
    fetch = app.db._fetch

    def observe(reader, sql, args, one):
        if "FROM ideas " in sql or "FROM approvals " in sql:
            reads.append((sql, threading.get_ident()))
        return fetch(reader, sql, args, one)

    monkeypatch.setattr(app.db, "_fetch", observe)
    params = {"idea_id": "idea_r8"}
    listed = await rpc.call("ideas.list", {})
    assert [(i["idea_id"], i["section"]) for i in listed["ideas"]] == [("idea_r8", "hero")]
    assert any("FROM ideas " in sql for sql, _ in reads)
    assert any("FROM approvals " in sql for sql, _ in reads)  # brief 也会查库
    assert all(tid != loop_tid for _, tid in reads)
    for method, extra in [("ideas.get", {}), ("ideas.execute", {}), ("ideas.feedback", {"kind": "like"}),
                          ("ideas.feedback", {"kind": "dismiss"})]:
        reads.clear()
        result = await rpc.call(method, {**params, **extra})
        assert reads and all(tid != loop_tid for _, tid in reads), (method, reads)
        if method == "ideas.get":
            assert result["idea"]["outputs"]["session"]["session_id"] == sid
        elif method == "ideas.execute":
            assert result == {"status": "in_progress", "session_id": sid}
        else:
            assert result == {}


@pytest.mark.cfg(modules={"ideas": True})
async def test_cancel_during_claim_still_starts_accepted_idea(app, monkeypatch):
    app.modules.set("ideas", True)
    with app.db.write() as c:
        c.execute("INSERT INTO ideas(idea_id,title,dedup_key,expires_at,created_at) VALUES('new','计划','k',9e12,1)")
    loop = asyncio.get_running_loop()
    claimed, release = asyncio.Event(), threading.Event()
    original = app.ideas.claim
    started = []

    def claim(*args):
        result = original(*args)
        loop.call_soon_threadsafe(claimed.set)
        assert release.wait(3)
        return result

    async def run(idea_id, session_id, retry):
        started.append((idea_id, session_id, retry, asyncio.get_running_loop()))

    monkeypatch.setattr(app.ideas, "claim", claim)
    monkeypatch.setattr(app.ideas, "do", run)
    rpc = Rpc(app, asyncio.ensure_future)
    request = asyncio.create_task(rpc.call("ideas.execute", {"idea_id": "new"}))
    try:
        await asyncio.wait_for(claimed.wait(), 2)
        request.cancel()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await request
    assert started == [("new", app.ideas.get("new")["session_id"], False, loop)]
