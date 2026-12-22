# 方案03批次1、2：存储、远端拒绝/未知、动作账、识别迁移的故障回归。
# 用法：UV_OFFLINE=1 uv run pytest tests/test_outcome_rules.py -q。
# 用真实临时 SQLite 和假模型/设备，不调用外部服务。
import asyncio
import logging
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from conftest import tool_call
from pam.base.outcome import OperationFailed, OutcomeUnknown, best_effort
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Tool, ToolContext
from pam.browser.agent import BrowserWorker
from pam.ingest import recognition, images
from pam.jobs import run_ledger
from pam.phone import phone_tasks, phone_use, llm_proxy
from pam.tools import unknown
from test_phone_tasks import on, Phone, use  # noqa: F401
from test_sentinel import wait_pending
from task_run_helpers import run_task


def test_best_effort_logs_reason_but_does_not_swallow_cancel(caplog):
    with best_effort("预览下一帧重取，不影响操作", logging.getLogger("test")):
        raise OperationFailed("failed", "preview unavailable")
    assert "预览下一帧重取" in caplog.text
    with pytest.raises(asyncio.CancelledError):
        with best_effort("通知", logging.getLogger("test")):
            raise asyncio.CancelledError
    with pytest.raises(ValueError):
        with best_effort(" ", logging.getLogger("test")):
            pass


async def test_str01_reply_storage_failure_fails_turn_before_tool(app, fake_llm):
    calls = []

    async def action(*_):
        calls.append(True)
        return {"ok": True}

    app.tools.register(Tool("demo.post", "发送", {}, action, approval="never"))
    app.session_store.main_session_id()
    with app.db.write() as c:
        c.execute("CREATE TRIGGER fail_reply BEFORE INSERT ON messages WHEN NEW.role='assistant' "
                  "BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END")
    fake_llm.push(tool_call("demo.post"))
    result = await app.agent.run_turn("发送", session_id="main")
    assert result["status"] == "error" and not calls
    assert app.db.one("SELECT 1 FROM messages WHERE role='assistant'") is None


@pytest.mark.parametrize("status,exception", [("refused", OperationFailed), ("unknown", OutcomeUnknown)])
async def test_br03_refused_or_unknown_submit_is_not_submitted(app, status, exception):
    rt = SimpleNamespace(page=lambda tab: SimpleNamespace(url="https://example.test"),
                         act=AsyncMock(return_value={"results": [{"status": status, "reason": "blocked"}]}))
    mgr = SimpleNamespace(runtime=AsyncMock(return_value=rt), approve=AsyncMock(return_value=True), set_activity=lambda *a: None)
    worker = SimpleNamespace(mgr=mgr, app=app, entry=SimpleNamespace(task=SimpleNamespace(user_controls=False)))
    with pytest.raises(exception):
        await BrowserWorker.t_browser_submit(worker, {"intent": "提交", "submit_ref": "e1"})


async def test_med03_unavailable_vision_keeps_queued(app, monkeypatch):
    monkeypatch.setattr(images, "can_see", AsyncMock(return_value=(False, "no_vision")))
    monkeypatch.setattr(recognition, "_gate", lambda *a: None)
    recognition.submit(app, owner="upload", ref_id="img", sha256="image-sha", kind="image", path="image.png", urgent=False)
    row = app.db.one("SELECT * FROM media_results WHERE sha256='image-sha'")
    assert await recognition._one(app, row, None) == "no_vision"
    assert app.db.one("SELECT status,done_at FROM media_results WHERE sha256='image-sha'") == {"status": "queued", "done_at": None}


def test_med03_migration_requeues_only_error_images_once(app):
    marker = "media_results.error_done_requeued"
    app.db.kv_del(marker)
    with app.db.write() as c:
        for sha, kind, status, error in [("bad", "image", "done", "no_vision"), ("ok", "image", "done", None),
                                        ("audio", "audio", "done", "old"), ("gone", "image", "forgotten", "old")]:
            c.execute("INSERT INTO media_results(sha256,kind,status,error,created_at,done_at,attempts,text) VALUES(?,?,?,?,1,2,3,'OCR')", (sha, kind, status, error))
        c.execute("INSERT INTO media_refs(owner,ref_id,sha256,path,delivered,created_at) VALUES('device','bad','bad','raw:x',1,1)")
    recognition.ensure(app.db)
    bad = app.db.one("SELECT * FROM media_results WHERE sha256='bad'")
    assert bad["status"] == "queued" and bad["attempts"] == 0 and bad["done_at"] is None and bad["text"] == "OCR"
    assert app.db.one("SELECT delivered FROM media_refs WHERE ref_id='bad'")["delivered"] == 0
    assert {r["sha256"]: r["status"] for r in app.db.all("SELECT sha256,status FROM media_results WHERE sha256!='bad'")} == {"ok": "done", "audio": "done", "gone": "forgotten"}
    with app.db.write() as c:
        c.execute("UPDATE media_results SET attempts=1 WHERE sha256='bad'")
    recognition.ensure(app.db)
    assert app.db.one("SELECT attempts FROM media_results WHERE sha256='bad'")["attempts"] == 1


@pytest.mark.parametrize("command", ["phone.task.status", "phone.task.attach"])
async def test_phone_run01_timeout_preserves_recovery_token(on, monkeypatch, command):
    phone_tasks.record(on, "r1", "phone-1", "main", "chat", "买票", None)
    phone_tasks.update(on, "r1", token="token")

    async def invoke(node, cmd, params, **kwargs):
        if cmd == command:
            raise asyncio.TimeoutError
        return {"ok": True, "result": {"running": False}}

    monkeypatch.setattr(on.nodes, "invoke", invoke)
    with pytest.raises(OutcomeUnknown):
        await phone_use.recover(on, "phone-1", {"phone.task.status", "phone.task.attach"})
    row = phone_tasks.lookup(on, "r1")
    assert row["token"] == "token" and row["status"] == "running"


async def test_phone_run01_only_explicit_not_found_is_absence(app, monkeypatch):
    monkeypatch.setattr(app.nodes, "invoke", AsyncMock(return_value={"ok": False, "error": {"code": "not_found"}}))
    assert await phone_use._kept_result(app, "phone", "r1") is None
    monkeypatch.setattr(app.nodes, "invoke", AsyncMock(return_value={"ok": False, "error": {"code": "offline"}}))
    with pytest.raises(OutcomeUnknown):
        await phone_use._kept_result(app, "phone", "r1")


async def test_phone_run02_prewrite_failure_does_not_dispatch(on, monkeypatch):
    phone = Phone()
    on.nodes.list, on.nodes.invoke = phone.list, phone.invoke
    with on.db.write() as c:
        c.execute("CREATE TRIGGER fail_phone BEFORE INSERT ON phone_runs BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    with pytest.raises(OperationFailed):
        await use(on)(on, ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "run", "goal": "读页面"})
    assert not phone_use.RUNS
    assert not any(cmd == "phone.task" for cmd, _ in phone.calls)


async def test_phone_run02_begin_write_failure_does_not_start(on, monkeypatch):
    run = phone_use.Run(token="q:r1", run_id="r1", node_id="phone-1", goal="读页面", ctx=ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    phone_tasks.record(on, "r1", "phone-1", "main", "chat", "读页面", None, status="queued")
    with on.db.write() as c:
        c.execute("CREATE TRIGGER fail_phone_update BEFORE UPDATE ON phone_runs BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    with pytest.raises(OperationFailed):
        phone_use._begin(on, run)
    assert run.job is None and run.terminal
    assert run.token not in llm_proxy.GRANTS
    assert run.result["not_sent"] and run.result["outcome"] == "failed"


def test_phone_run02_postwrite_failure_reports_unknown(on, monkeypatch):
    run = phone_use.Run(token="q:r1", run_id="r1", node_id="phone-1", goal="发送", ctx=ToolContext(session_id="main", origin="chat", turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={},
                        result={"outcome": "done"})
    phone_tasks.record(on, "r1", "phone-1", "main", "chat", "发送", None)
    with on.db.write() as c:
        c.execute("CREATE TRIGGER fail_phone_update BEFORE UPDATE ON phone_runs BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    monkeypatch.setattr(phone_use, "_mark", lambda *a: None)
    assert phone_use.finish(on, run)
    assert run.result["status"] == "unknown" and "禁止自动重试" in run.result["message"]
    assert phone_tasks.dispatched(on, "main")


def test_loop02_pending_and_completion_are_atomic(app, monkeypatch):
    args = {"to": "bob"}
    run_ledger.record(app.db, "r1", "r1", "mail.send", args, "待执行", "unknown", pending=True)
    write = app.db.kv_set

    def fail_chain(key, value):
        if key.startswith(run_ledger.RUN):
            raise sqlite3.OperationalError("disk full")
        write(key, value)

    monkeypatch.setattr(app.db, "kv_set", fail_chain)
    with pytest.raises(OperationFailed):
        run_ledger.record(app.db, "r1", "r1", "mail.send", args)
    rec = run_ledger.seen(app.db, "r1", "mail.send", args, "r1")
    assert rec["pending"] and rec["state"] == "unknown"
    assert unknown.replay(rec, "mail.send")[1]["outcome"] == "unknown"


@pytest.mark.parametrize("fail_after", [False, True])
async def test_loop02_action_is_not_dispatched_without_ledger_and_not_retried_after_write_failure(app, fake_llm, monkeypatch, fail_after):
    calls = []
    write = app.db.kv_set
    broken = not fail_after

    def fail_ledger(key, value):
        if broken and key.startswith(run_ledger.KEY):
            raise sqlite3.OperationalError("disk full")
        write(key, value)

    async def send(*_):
        nonlocal broken
        calls.append(True)
        broken = True
        return {"ok": True}

    monkeypatch.setattr(app.db, "kv_set", fail_ledger)
    app.tools.register(Tool("demo.post", "发送", {"type": "object", "properties": {}}, send, approval="ask"))
    job = app.tasks.create("测试", "发消息", "daily@17:00")
    fake_llm.push(tool_call("demo.post"))
    fake_llm.responder = lambda *a: (_ for _ in ()).throw(RuntimeError("model down"))
    task = asyncio.create_task(run_task(app, job["job_id"], "scheduled"))
    [card] = await wait_pending(app)
    app.sentinel.decide(card["approval_id"], "allow_once")
    result = await task
    assert result["status"] == "failed"
    assert len(calls) == int(fail_after)
    if fail_after:
        assert app.db.one("SELECT pending_trigger FROM tasks WHERE job_id=?", (job["job_id"],))["pending_trigger"] is None
        rec = run_ledger.seen(app.db, result["run_id"], "demo.post", {}, "next")
        assert rec["pending"] and rec["state"] == "unknown"
        tool_rows = app.db.all("SELECT content FROM messages WHERE role='tool'")
        assert any("禁止自动重试" in r["content"] for r in tool_rows)


async def test_unknown_exception_uses_existing_replay_and_blocks_same_turn(app, fake_llm):
    calls = []

    async def act(*_):
        calls.append(True)
        raise OutcomeUnknown("unknown", "动作结果没有确认")

    app.tools.register(Tool("demo.post", "发送", {}, act, approval="never", side_effect=True))
    fake_llm.push(tool_call("demo.post"), tool_call("demo.post"), "结果不确定，请确认")
    await app.agent.run_turn("发送", session_id="main")
    assert len(calls) == 1
    rows = app.db.all("SELECT content FROM messages WHERE role='tool' ORDER BY rowid")
    assert '"outcome": "unknown"' in rows[0]["content"]
    assert '"not_resent": true' in rows[1]["content"]
