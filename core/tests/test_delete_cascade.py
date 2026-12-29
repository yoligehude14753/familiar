# 删除的连带（docs/design/forget-cascade.md）：T-093 附件、T-094 由模型判断连带忘掉、T-095 删在忙的先停下作废、T-096 手机 / 浏览器过程文件。
# 跑：PYTHONPATH=src python -m pytest tests/test_delete_cascade.py
from __future__ import annotations

import asyncio
import json
import os
import threading
import time

import pytest

from conftest import mk
from pam.datalife import cascade
from pam.phone import phone_use
from pam.store.events import FILES_DELETED, PHONE_RUNS_DELETED
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError


def rpc(app):
    return Rpc(app, lambda coro: asyncio.ensure_future(coro))


def upload(app, fid, sid=None, name="a.png"):
    rel = f"uploads/2026-11-12/{fid}-{name}"
    p = app.ws.path(rel)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"\x89PNG data")
    with app.db.write() as c:
        c.execute("INSERT INTO uploads(file_id,session_id,name,mime,size,path,created_at) VALUES(?,?,?,?,?,?,?)",
                  (fid, sid, name, "image/png", 9, rel, time.time()))
    thumb = app.cfg.data_dir / "cache" / "thumbs" / f"{fid}.png"
    thumb.parent.mkdir(parents=True, exist_ok=True)
    thumb.write_bytes(b"t")
    return p, thumb


def att(fid):
    return {"attachments": [{"file_id": fid, "name": "a.png", "mime": "image/png", "size": 9, "kind": "image"}]}


def side(app, title="旁聊"):
    return app.session_store.new_session("side", title=title)


def files_events(app, s0):
    return [e["payload"]["file_ids"] for e in app.bus.since(s0) if e["event"] == FILES_DELETED]


async def test_session_delete_purges_off_loop_and_notifies_on_loop(app, monkeypatch):
    from pam.browser import manager
    from pam.chat import sessions
    from pam.mem import forget_run

    sid = side(app)
    loop_thread = threading.current_thread()
    calls = []

    def watch(obj, name):
        original = getattr(obj, name)

        def record(*args, **kwargs):
            calls.append((name, threading.current_thread()))
            return original(*args, **kwargs)

        monkeypatch.setattr(obj, name, record)

    for obj, name in ((app.session_store, "delete_session"), (sessions, "purge_session"),
                      (app.db, "scrub"), (forget_run, "audit_scope"), (app.agent, "cancel"),
                      (manager, "close_session_windows"), (manager, "drop_session_windows")):
        watch(obj, name)
    app.session_store.on_delete(lambda s: calls.append(("callback", threading.current_thread())) if s == sid else None)
    app.bus.observe(lambda e: calls.append(("deleted", threading.current_thread()))
                    if e["event"] == "sessions.updated" and e["payload"] == {"session_id": sid, "change": "deleted"} else None)

    assert await rpc(app).call("session.delete", {"session_id": sid}) == {}
    assert not app.db.one("SELECT 1 FROM sessions WHERE session_id=?", (sid,))
    workers = {"delete_session", "purge_session", "scrub", "audit_scope"}
    assert {name for name, thread in calls if thread is not loop_thread} == workers
    assert all(thread is not loop_thread for name, thread in calls if name in workers)
    assert {"cancel", "close_session_windows", "drop_session_windows"} <= {name for name, _ in calls}
    assert calls[-2:] == [("callback", loop_thread), ("deleted", loop_thread)]


@pytest.mark.parametrize("phase", ["session.delete.snapshot", "session.delete.purge"])
async def test_session_delete_rechecks_after_worker_queue(app, monkeypatch, phase):
    from pam.jobs import bg

    sid = side(app)
    dispatch = bg.current().thread
    delivered = []

    async def deliver_before_start(fn, *args, **kwargs):
        if kwargs.get("name") == phase:
            delivered.append(app.session_store.add_message(sid, "assistant", "排队时的新消息"))
        return await dispatch(fn, *args, **kwargs)

    monkeypatch.setattr(bg.current(), "thread", deliver_before_start)
    with pytest.raises(RpcError) as err:
        await rpc(app).call("session.delete", {"session_id": sid})
    assert err.value.code == "busy"
    assert len(delivered) == 1
    assert app.session_store.session(sid)
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", delivered)["content"] == "排队时的新消息"


async def test_session_delete_settles_before_cancellation(app, monkeypatch):
    from pam.mem import forget_run

    store = app.session_store
    sid = side(app)
    child = store.new_session("subagent", parent_id=sid)
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()
    run = forget_run.run
    notifications = []
    store.on_delete(notifications.append)

    def paused(*args, **kwargs):
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(10)
        return run(*args, **kwargs)

    monkeypatch.setattr(forget_run, "run", paused)
    task = asyncio.create_task(rpc(app).call("session.delete", {"session_id": sid}))
    try:
        await asyncio.wait_for(entered.wait(), 10)
        task.cancel()
        with pytest.raises(KeyError):
            store.add_message(child, "assistant", "不能写进正在删除的会话")
        with pytest.raises(KeyError):
            store.new_session("subagent", parent_id=sid)
        assert not notifications
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert notifications == [sid]
    assert not store.deleting
    assert not app.db.one("SELECT 1 FROM sessions WHERE session_id IN (?,?)", (sid, child))


# ---------- T-093 附件 ----------
async def test_delete_session_drops_unshared_attachments_and_drafts(app):
    sid, other = side(app), side(app, "另一段")
    only, _ = upload(app, "upl_only000001")
    shared, _ = upload(app, "upl_shared0001")
    draft, dthumb = upload(app, "upl_draft00001", sid=sid)  # 上传了还没发出去
    app.session_store.add_message(sid, "user", "看图", meta=att("upl_only000001"))
    app.session_store.add_message(sid, "user", "这张也是", meta=att("upl_shared0001"))
    app.session_store.add_message(other, "user", "我也发过", meta=att("upl_shared0001"))
    s0 = app.bus.last_seq()
    await rpc(app).call("session.delete", {"session_id": sid})
    assert not only.exists() and not draft.exists() and not dthumb.exists()
    assert shared.exists()  # 别的对话还在用
    assert {r["file_id"] for r in app.db.all("SELECT file_id FROM uploads")} == {"upl_shared0001"}
    assert files_events(app, s0) == [["upl_draft00001", "upl_only000001"]]


async def test_uploads_delete_checks_indexed_messages_and_active_inputs(app, monkeypatch):
    sid, other = side(app), side(app, "另一段")
    shared, _ = upload(app, "upl_shared", sid)
    queued, _ = upload(app, "upl_queued", sid)
    gone, _ = upload(app, "upl_gone", sid)
    app.session_store.add_message(other, "user", "共享", meta=att("UPL_SHARED"))
    app.agent.queue.upsert_row({"message_id": "msg_q1", "session_id": other, "text": "排队",
                                "meta": json.dumps(att("upl_queued")), "status": "queued", "created_at": time.time()})
    real_all = app.db.all
    plans = []

    def track(sql, args=()):
        if "FROM messages WHERE" in sql and "meta LIKE ?" in sql:
            plans.extend(row["detail"] for row in real_all("EXPLAIN QUERY PLAN " + sql, args))
        return real_all(sql, args)

    monkeypatch.setattr(app.db, "all", track)
    await rpc(app).call("session.delete", {"session_id": sid})
    assert shared.exists() and queued.exists() and not gone.exists()
    assert plans and all("SEARCH messages USING INDEX ix_messages_upload_ref" in p for p in plans)


async def test_delete_message_drops_its_attachment(app):
    app.session_store.main_session_id()
    p, thumb = upload(app, "upl_msg0000001")
    mid = app.session_store.add_message("main", "user", "", meta=att("upl_msg0000001"))
    s0 = app.bus.last_seq()
    assert await rpc(app).call("messages.delete", {"message_id": mid}) == {"ok": True}
    assert not p.exists() and not thumb.exists() and not app.uploads.get("upl_msg0000001")
    assert files_events(app, s0) == [["upl_msg0000001"]]


def test_resolve_binds_upload_to_session(app):
    upload(app, "upl_bind000001")
    app.uploads.resolve(["upl_bind000001"], "ses_x")
    assert app.uploads.get("upl_bind000001")["session_id"] == "ses_x"
    app.uploads.resolve(["upl_bind000001"], "ses_y")  # 已有归属不改
    assert app.uploads.get("upl_bind000001")["session_id"] == "ses_x"


# ---------- T-094 由模型判断连带忘掉 ----------
def claim(app, cid, text, mid=None):
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,status,source_message_id,created_at) VALUES(?,?,?,?,?,?)",
                  (cid, "fact", text, "accepted", mid, time.time()))


def status(app, cid):
    return app.db.one("SELECT status FROM memory_claims WHERE claim_id=?", (cid,))["status"]


async def test_expired_side_chats_keep_memories_and_people(app, monkeypatch):
    page = app.ws.path("memory/people/ajie.md")
    page.parent.mkdir(parents=True, exist_ok=True)
    original = "---\ndisplay_name: 阿杰\nsummary: 朋友\n---\n## Facts\n- 最近在学吉他\n- 住在城西\n"
    page.write_text(original)
    now = time.time()
    store = app.session_store
    sids = [side(app), side(app)]
    for i, sid in enumerate(sids):
        mid = store.add_message(sid, "user", "阿杰最近在学吉他")
        claim(app, f"clm_{i}", "阿杰最近在学吉他", mid)
        store.session_patch(sid, archived=1, archived_at=now - 31 * 86400)

    monkeypatch.setattr(cascade, "remember_forget", lambda *_: pytest.fail("旁聊到期不应触发连带遗忘"))
    await store.maintain_side_chats(now - 90 * 86400, asyncio.Event())
    assert not app.db.one("SELECT 1 FROM sessions WHERE session_id IN (?,?)", sids)
    assert all(status(app, f"clm_{i}") == "accepted" for i in range(2))
    assert page.read_text() == original


async def test_model_picks_which_memories_to_forget(app, fake_llm):
    sid = side(app)
    u = app.session_store.add_message(sid, "user", "我最近在偷偷面试新工作，名字叫张三")
    claim(app, "clm_job", "他在面试新工作", u)
    claim(app, "clm_name", "他叫张三", u)
    claim(app, "clm_other", "他喜欢咖啡", "msg_elsewhere")
    fake_llm.responder = lambda m, role, tools: json.dumps({"forget": [1], "people": []}) if role == "memory_judge" else "好的。"
    assert await rpc(app).call("messages.delete", {"message_id": u}) == {"ok": True}
    await cascade.settle()
    assert status(app, "clm_job") == "retracted" and status(app, "clm_name") == "accepted" and status(app, "clm_other") == "accepted"
    judge = [c for c in fake_llm.calls if c["role"] == "memory_judge"]
    assert len(judge) == 1 and "偷偷面试" in judge[0]["messages"][0]["content"]
    from pam.mem.memory_files import retracted_items

    assert [r for r in retracted_items(app) if "面试" in json.dumps(r, ensure_ascii=False)]  # 记忆页「已撤回」里看得到、能恢复


@pytest.mark.parametrize("reply", ["这不是 JSON", '{"result": [1, 2]}', '{"forget": "none"}', '{"forget": [1], "people": "p1"}', "[1, 2]"])
async def test_unusable_judge_output_forgets_nothing(app, fake_llm, reply):
    """模型回的不是约定的形状：一条记忆都不动（旧行为是键错 → 当成「没有要忘的」、模型用不了 → 全忘，两头方向相反），记日志和计数。"""
    sid = side(app)
    u = app.session_store.add_message(sid, "user", "下周三要去体检")
    claim(app, "clm_a", "下周三体检", u)
    claim(app, "clm_b", "最近在关注健康", u)
    fake_llm.responder = lambda m, role, tools: reply
    before = int(app.db.kv_get(cascade.KV_FORGET_SKIPPED) or 0)
    await rpc(app).call("session.delete", {"session_id": sid})
    await cascade.settle()
    assert status(app, "clm_a") == "accepted" and status(app, "clm_b") == "accepted"
    assert int(app.db.kv_get(cascade.KV_FORGET_SKIPPED)) == before + 1


async def test_model_error_forgets_nothing(app, fake_llm):
    sid = side(app)
    u = app.session_store.add_message(sid, "user", "下周三要去体检")
    claim(app, "clm_a", "下周三体检", u)

    def boom(m, role, tools):
        raise RuntimeError("模型不可用")

    fake_llm.responder = boom
    await rpc(app).call("session.delete", {"session_id": sid})
    await cascade.settle()
    assert status(app, "clm_a") == "accepted"
    assert int(app.db.kv_get(cascade.KV_FORGET_SKIPPED) or 0) >= 1


async def test_valid_empty_pick_is_a_judgement_not_a_failure(app, fake_llm):
    sid = side(app)
    u = app.session_store.add_message(sid, "user", "下周三要去体检")
    claim(app, "clm_a", "下周三体检", u)
    fake_llm.responder = lambda m, role, tools: '{"forget": [], "people": []}'
    before = int(app.db.kv_get(cascade.KV_FORGET_SKIPPED) or 0)
    await rpc(app).call("session.delete", {"session_id": sid})
    await cascade.settle()
    assert status(app, "clm_a") == "accepted" and int(app.db.kv_get(cascade.KV_FORGET_SKIPPED) or 0) == before


async def test_people_lines_from_deleted_chat_go_to_retracted(app, fake_llm):
    page = app.ws.path("memory/people/ajie.md")
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text("---\ndisplay_name: 阿杰\nsummary: 朋友\n---\n## Facts\n- 最近在学吉他\n- 住在城西\n")
    sid = side(app)
    app.session_store.add_message(sid, "user", "阿杰说他最近在学吉他，别告诉别人")
    fake_llm.responder = lambda m, role, tools: json.dumps({"forget": [], "people": ["p1"]}) if role == "memory_judge" else "好的。"
    await rpc(app).call("session.delete", {"session_id": sid})
    await cascade.settle()
    text = page.read_text()
    assert "学吉他" not in text and "住在城西" in text
    r = app.db.one("SELECT text, status, prev_status FROM memory_claims WHERE retract_reason=?", (cascade.RETRACT_REASON,))
    assert r["status"] == "retracted" and "学吉他" in r["text"] and r["prev_status"] == "queued"


# ---------- T-095 在忙的：先作废、停下，再删 ----------
async def test_queued_input_dropped_and_not_run_after_delete(app):
    sid = side(app)
    with app.db.write() as c:
        c.execute("INSERT INTO hybrid_inputs(message_id,session_id,text,meta,reply_target,status,created_at) VALUES(?,?,?,?,?,'queued',?)",
                  ("msg_q1", sid, "排着的一句", "{}", None, time.time()))
    assert "还有 1 句没回" in (await rpc(app).call("session.delete_preview", {"session_id": sid}))["doing"]
    await rpc(app).call("session.delete", {"session_id": sid})
    assert not app.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE session_id=?", (sid,))
    assert app.agent.queue.open(sid) is None


async def test_run_queued_skips_deleted_session(app, fake_llm):
    with app.db.write() as c:
        c.execute("INSERT INTO hybrid_inputs(message_id,session_id,text,meta,reply_target,status,created_at) VALUES(?,?,?,?,?,'queued',?)",
                  ("msg_q2", "ses_gone", "孤儿", "{}", None, time.time()))
    assert app.agent.queue.open("ses_gone") is None
    assert not fake_llm.calls


async def test_busy_turn_stops_before_delete(app, fake_llm):
    sid = side(app)
    started = asyncio.Event()

    async def hook(_):
        started.set()
        await asyncio.sleep(30)

    fake_llm.hook = hook
    turn = asyncio.ensure_future(app.agent.run_turn("慢慢做", session_id=sid))
    await asyncio.wait_for(started.wait(), 5)
    assert "正在回复" in (await rpc(app).call("session.delete_preview", {"session_id": sid}))["doing"]
    await rpc(app).call("session.delete", {"session_id": sid})
    await asyncio.wait_for(turn, 5)
    assert not app.db.one("SELECT 1 AS x FROM messages WHERE session_id=?", (sid,))  # 收尾没把消息写回已删的会话
    assert not app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,))


async def test_halt_reports_busy_when_turn_wont_stop(app, monkeypatch):
    sid = side(app)
    monkeypatch.setattr(app.agent, "busy", lambda s: s == sid)
    monkeypatch.setattr(app.agent, "cancel", lambda s: False)
    assert await cascade.halt(app, [sid], timeout_s=0.05) is False
    monkeypatch.setattr(cascade, "HALT_WAIT_S", 0.05)
    # 块4 改的口径：停不稳就严格中止（busy），会话一条不删；以前是「照样删」（T-154），会写回一个已经没了的会话
    with pytest.raises(RpcError) as e:
        await rpc(app).call("session.delete", {"session_id": sid})
    assert e.value.code == "busy"
    assert app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,))
    monkeypatch.setattr(app.agent, "busy", lambda s: False)  # 停下来了：再点一次才删
    await rpc(app).call("session.delete", {"session_id": sid})
    assert not app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,))


class _FakeRun:
    def __init__(self, sid, mid=None, card=None, goal="打开设置看存储"):
        self.ctx = type("C", (), {"session_id": sid, "origin": "chat"})()
        self.message_id, self.card, self.goal = mid, card, goal
        self.stopping, self.stopped_by, self.result, self.phase, self.node_id = None, None, None, "running", "n1"
        self.stopped_card = None
        self.run_id, self.started = f"prun_{id(self)}", 0.0
        self.token = self.run_id

    session_id = property(lambda s: s.ctx.session_id)
    state = property(lambda s: "running")


async def test_delete_message_stops_its_phone_task_and_voids_card(app, monkeypatch):
    app.session_store.main_session_id()
    u = app.session_store.add_message("main", "user", "帮我看看手机存储")
    a = app.session_store.add_message("main", "assistant", "已经派给手机了", reply_to=u)
    run = _FakeRun("main", card=(a, "call_1"))
    phone_use.RUNS[run.token] = run
    stopped = []

    async def fake_stop(app_, r, why, force=False, by="user"):
        stopped.append((r.run_id, why))
        return {}

    monkeypatch.setattr(phone_use, "stop", fake_stop)
    monkeypatch.setattr(phone_use, "_void_cards", lambda app_, r: 0)
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,origin,session_id,status,created_at,message_id) VALUES(?,?,?,?,?,?,?,?)",
                  ("apr_1", "phone.tap", "{}", "chat", "main", "pending", time.time(), a))
    doing = (await rpc(app).call("messages.delete_preview", {"message_id": a}))["doing"]
    assert any("打开设置看存储" in x for x in doing) and "1 张卡等你批" in doing
    await rpc(app).call("messages.delete", {"message_id": a})
    await asyncio.sleep(0.05)
    assert stopped == [(run.run_id, "这条消息已删除")]
    assert app.db.one("SELECT status FROM approvals WHERE approval_id='apr_1'")["status"] != "pending"


def _stub_phone_stop(monkeypatch):
    stopped = []

    async def fake_stop(app_, r, why, force=False, by="user"):
        r.stopping = why
        stopped.append(r.run_id)
        return {}

    monkeypatch.setattr(phone_use, "stop", fake_stop)
    monkeypatch.setattr(phone_use, "_void_cards", lambda app_, r: 0)
    return stopped


async def test_delete_task_stops_phone_task_in_its_run(app, monkeypatch):
    job = app.tasks.create("查快递", "看看快递到哪了", "interval@2h")["job_id"]
    run_sid = app.session_store.new_session("task", title="查快递", parent_id=job)
    run = _FakeRun(run_sid, goal="打开快递 App 看物流")
    phone_use.RUNS[run.token] = run
    stopped = _stub_phone_stop(monkeypatch)
    try:
        doing = (await rpc(app).call("tasks.delete_preview", {"job_id": job}))["doing"]
        assert any("打开快递 App 看物流" in x for x in doing)
        await rpc(app).call("tasks.delete", {"job_id": job})
        await asyncio.sleep(0.05)
    finally:
        phone_use.RUNS.pop(run.token, None)
    assert set(stopped) == {run.run_id}  # agent.cancel 也会顺带再停一次，phone_use.stop 本身幂等
    assert not app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (run_sid,))


async def test_delete_task_busy_keeps_everything(app, monkeypatch):
    job = app.tasks.create("查快递", "看看快递到哪了", "interval@2h")["job_id"]
    run_sid = app.session_store.new_session("task", title="查快递", parent_id=job)
    monkeypatch.setattr(app.agent, "busy", lambda s: s == run_sid)
    monkeypatch.setattr(app.agent, "cancel", lambda s: False)
    monkeypatch.setattr(cascade, "HALT_WAIT_S", 0.05)
    with pytest.raises(RpcError) as e:
        await rpc(app).call("tasks.delete", {"job_id": job})
    assert e.value.code == "busy"
    assert app.db.one("SELECT 1 AS x FROM tasks WHERE job_id=?", (job,))


async def test_delete_goal_stops_thread_and_running_loop_round(app, monkeypatch):
    from pam.tasking.loops import Round

    gid = app.goals.create("学做饭")["goal_id"]
    thread = app.goals._row(gid)["thread_session_id"] or app.goals.ensure_thread(gid)
    round_sid = app.session_store.new_session("task", title="学做饭", parent_id=gid)
    app.loops.rounds[gid] = Round(app.loops, gid, "lrun_1", "schedule", session_id=round_sid)
    in_thread, in_round = _FakeRun(thread, goal="搜菜谱"), _FakeRun(round_sid, goal="下单买菜")
    for r in (in_thread, in_round):
        phone_use.RUNS[r.token] = r
    stopped = _stub_phone_stop(monkeypatch)
    try:
        doing = (await rpc(app).call("goals.delete_preview", {"goal_id": gid}))["doing"]
        assert any("搜菜谱" in x for x in doing) and any("下单买菜" in x for x in doing)
        await rpc(app).call("goals.delete", {"goal_id": gid})
        await asyncio.sleep(0.05)
    finally:
        for r in (in_thread, in_round):
            phone_use.RUNS.pop(r.token, None)
        app.loops.rounds.pop(gid, None)
    assert set(stopped) == {in_thread.run_id, in_round.run_id}
    assert not app.db.one("SELECT 1 AS x FROM goals WHERE goal_id=?", (gid,))


# ---------- T-096 手机任务 / 云浏览器的过程文件 ----------
def _run_dir(app, rid, age_days, at):
    d = cascade.phone_run_dir(app, rid)
    d.mkdir(parents=True, exist_ok=True)
    (d / "trace.json").write_text("{}")
    t = at - age_days * 86400
    os.utime(d, (t, t))
    return d


def test_phone_runs_keep_5_and_3_days(app):
    at = 1_800_000_000.0
    for i in range(8):
        _run_dir(app, f"prun_{i:02d}", i * 0.3, at)  # 0–2.1 天
    old = _run_dir(app, "prun_old", 4, at)
    gone = cascade.prune_phone_runs(app, at=at)
    left = sorted(p.name for p in (app.cfg.data_dir / cascade.PHONE_RUNS_DIR).iterdir())
    assert len(left) == 5 and "prun_old" in gone and not old.exists() and "prun_00" in left and "prun_07" not in left


def test_phone_result_saved_outside_workspace(app):
    import base64

    run = _FakeRun("main")
    run.run_id = "prun_save"
    out = phone_use._save(app, run, {"ok": True, "last_screen_b64": base64.b64encode(b"\xff\xd8jpg").decode(), "steps_log": [{"step": 1}]})
    d = app.cfg.data_dir / "phone-runs" / "prun_save"
    assert (d / "last_screen.jpg").exists() and (d / "trace.json").exists()
    assert not app.ws.path("phone").exists() and "last_screen" not in out and "trace_file" not in out


async def test_delete_session_drops_phone_runs_and_browser_windows(app):
    sid = side(app)
    now = time.time()
    with app.db.write() as c:
        c.execute("INSERT INTO phone_runs(run_id,node_id,session_id,goal,status,started_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                  ("prun_s1", "n1", sid, "看看订单", "done", now, now))
        c.execute("INSERT INTO browser_windows(task_id,session_id,title,status,created_at,updated_at,closed_at) VALUES(?,?,?,?,?,?,?)",
                  ("browser-task:abc", sid, "查票", "closed", now, now, now))
    pd = _run_dir(app, "prun_s1", 0, now)
    bd = app.cfg.data_dir / "browser" / "tasks" / "browser-task_abc" / "screens"
    bd.mkdir(parents=True)
    s0 = app.bus.last_seq()
    await rpc(app).call("session.delete", {"session_id": sid})
    assert not pd.exists() and not bd.parent.exists()
    assert not app.db.one("SELECT 1 AS x FROM phone_runs WHERE run_id='prun_s1'")
    assert not app.db.one("SELECT 1 AS x FROM browser_windows WHERE task_id='browser-task:abc'")
    assert [e["payload"]["run_ids"] for e in app.bus.since(s0) if e["event"] == PHONE_RUNS_DELETED] == [["prun_s1"]]


def test_browser_windows_pruned(app):
    from pam.browser.manager import BrowserManager

    t = time.time()
    with app.db.write() as c:
        for i in range(22):
            c.execute("INSERT INTO browser_windows(task_id,session_id,title,status,created_at,updated_at,closed_at) VALUES(?,?,?,?,?,?,?)",
                      (f"browser-task:{i:02d}", "main", "t", "closed", t, t, t - i * 3600))
        c.execute("INSERT INTO browser_windows(task_id,session_id,title,status,created_at,updated_at,closed_at) VALUES(?,?,?,?,?,?,?)",
                  ("browser-task:open", "main", "t", "running", t, t, None))
    mk(app, BrowserManager)  # 建管理器时清一次
    left = {r["task_id"] for r in app.db.all("SELECT task_id FROM browser_windows")}
    assert len(left) == 21 and "browser-task:open" in left and "browser-task:21" not in left


def test_download_over_limit_dropped(tmp_path, monkeypatch):
    from pam.browser import runtime

    monkeypatch.setattr(runtime, "MAX_DOWNLOAD_BYTES", 4)
    big, small = tmp_path / "big", tmp_path / "small"
    big.write_bytes(b"12345")
    small.write_bytes(b"123")
    assert runtime._size_ok(small) and not runtime._size_ok(big) and not big.exists()


def test_raw_screen_files_expire_before_the_run(app):
    at = 1_800_000_000.0
    d = _run_dir(app, "prun_raw", 5, at)
    (d / "screens.json").write_text("{}")
    (d / "last_screen.jpg").write_bytes(b"x")
    (d / "card.json").write_text("{}")
    for n in ("screens.json", "last_screen.jpg"):
        os.utime(d / n, (at - 5 * 86400, at - 5 * 86400))
    fresh = _run_dir(app, "prun_new", 1, at)
    (fresh / "screens.json").write_text("{}")
    os.utime(fresh / "screens.json", (at - 86400, at - 86400))
    os.utime(d, (at - 5 * 86400, at - 5 * 86400))
    os.utime(fresh, (at - 86400, at - 86400))
    assert cascade.prune_phone_runs(app, at=at, max_age_s=30 * 86400) == []  # 原文比整件任务短命：把整件的期限放宽到 30 天才看得出来
    assert not (d / "screens.json").exists() and not (d / "last_screen.jpg").exists()
    assert (d / "card.json").exists() and (d / "trace.json").exists() and (fresh / "screens.json").exists()
