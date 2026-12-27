# 年报受理重启恢复：受理即落最小记录；显式停止清除；重启后中断只提醒一次；成品只补交付。
# 使用真实 App 与临时 SQLite；产物、卡片、会话与受理记录均为测试现场合成。
# 在 core 下运行：python -m pytest -n0 tests/annual_report/test_accepted_restart_064.py
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest
from pam.annual_report import rpc, runner
from pam.chat import chat_clear
from pam.jobs import bg as jobs_bg, delegated
from .test_pending_delivery_064 import HTML, _attached_cards, _messages, _setup, reopen_app

ACCEPTED_PREFIX = "annual_report.accepted:"
ACCEPTED_KEYS = {"job_id", "sid", "year", "lang", "started_at"}


def _accepted_rows(app):
    return app.db.kv_scan(ACCEPTED_PREFIX)


def _accepted_key(job_id: str, sid: str) -> str:
    return f"{ACCEPTED_PREFIX}{job_id}:{sid}"


def _install_bounded_generation(monkeypatch, result, release: asyncio.Event, calls: list):
    """外部模型禁止：生成线程用 asyncio.Event 有界阻塞，事件释放或最长 5 秒后返回合成成品。"""
    async def fake_generation_thread(token, fn, *, idle_s, progress_cb=None, stage_cb=None):
        calls.append(("generation", bool(token.cancelled)))
        try:
            await asyncio.wait_for(release.wait(), timeout=5.0)
        except asyncio.TimeoutError:
            pass
        if token.cancelled:
            raise TimeoutError("年度总结后台生成已停止")
        return result

    monkeypatch.setattr(rpc, "_generation_thread", fake_generation_thread)

    def never_generate(*a, **k):
        calls.append(("generate", True))
        raise AssertionError("受理与恢复阶段不得调用同步 rpc.generate")

    monkeypatch.setattr(rpc, "generate", never_generate)


async def _drain_annual_tasks():
    tasks = list(runner._JOB_TASKS.values()) + jobs_bg.current().pending("annual_report.bg", kind="task")
    live = [t for t in dict.fromkeys(tasks) if not t.done()]
    if live:
        try:
            await asyncio.wait_for(asyncio.gather(*live, return_exceptions=True), timeout=5.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            for t in live:
                if not t.done():
                    t.cancel()


@pytest.fixture(autouse=True)
def _isolate_runner_globals(monkeypatch):
    monkeypatch.setattr(runner, "_JOBS", {})
    monkeypatch.setattr(runner, "_JOB_TASKS", {})
    monkeypatch.setattr(runner, "_RECENT_JOBS", {})


def test_background_acceptance_record_written_before_return_and_same_session_retry(app, monkeypatch):
    sid, _job, result = _setup(app)
    monkeypatch.setattr(runner, "INLINE_WAIT_S", 0)
    monkeypatch.setattr(jobs_bg, "_current", app.job_manager.bg, raising=False)
    runner.register_callbacks()

    async def scenario():
        release = asyncio.Event()
        calls: list = []
        _install_bounded_generation(monkeypatch, result, release, calls)
        ctx = SimpleNamespace(session_id=sid, turn={})
        try:
            ok, payload = await runner.run_generate(app, ctx, force=False, language="zh", exclude=None)
            assert ok is False
            assert payload["ok"] is True and payload["background"] is True and payload["job_id"]
            job_id = payload["job_id"]
            key = _accepted_key(job_id, sid)
            raw = app.db.kv_get(key)
            assert raw is not None, "返回 background+job_id 前必须已有受理记录"
            record = json.loads(raw)
            assert set(record) == ACCEPTED_KEYS
            assert record["job_id"] == job_id and record["sid"] == sid
            assert record["year"] == result["year"] and record["lang"] == "zh"
            assert isinstance(record["started_at"], (int, float)) and record["started_at"] > 0
            assert HTML not in raw
            rows = _accepted_rows(app)
            assert len(rows) == 1 and rows[0] == (key, raw)

            # 同一请求同一会话在后台仍运行时重发：复用同一个 job，仍只有一条受理记录。
            ok2, again = await runner.run_generate(app, ctx, force=False, language="zh", exclude=None)
            assert ok2 is False
            assert again["ok"] is True and again["background"] is True
            assert again["job_id"] == job_id and again["already_running"] is True
            assert _accepted_rows(app) == rows
            assert app.db.kv_get(key) == raw
        finally:
            release.set()
            await _drain_annual_tasks()

    asyncio.run(scenario())


def test_two_sessions_share_one_job_and_each_get_one_acceptance_record(app, monkeypatch):
    sid1, _job, result = _setup(app)
    sid2 = app.session_store.new_session("side", title="第二受理会话")
    monkeypatch.setattr(runner, "INLINE_WAIT_S", 0)
    monkeypatch.setattr(jobs_bg, "_current", app.job_manager.bg, raising=False)
    runner.register_callbacks()

    async def scenario():
        release = asyncio.Event()
        calls: list = []
        _install_bounded_generation(monkeypatch, result, release, calls)
        try:
            ok1, first = await runner.run_generate(
                app, SimpleNamespace(session_id=sid1, turn={}), force=False, language="zh", exclude=None)
            assert ok1 is False and first["background"] is True and first["job_id"]
            ok2, second = await runner.run_generate(
                app, SimpleNamespace(session_id=sid2, turn={}), force=False, language="zh", exclude=None)
            assert ok2 is False and second["background"] is True
            assert second["job_id"] == first["job_id"]
            assert len(runner._JOBS) == 1

            rows = _accepted_rows(app)
            assert len(rows) == 2
            expected_keys = {
                _accepted_key(first["job_id"], sid1),
                _accepted_key(first["job_id"], sid2),
            }
            assert {key for key, _raw in rows} == expected_keys
            for key, raw in rows:
                record = json.loads(raw)
                assert set(record) == ACCEPTED_KEYS
                assert record["job_id"] == first["job_id"]
                assert record["year"] == result["year"] and record["lang"] == "zh"
                assert key == _accepted_key(record["job_id"], record["sid"])
                assert record["sid"] in (sid1, sid2)
                assert isinstance(record["started_at"], (int, float)) and record["started_at"] > 0
                assert HTML not in raw
        finally:
            release.set()
            await _drain_annual_tasks()

    asyncio.run(scenario())


def test_explicit_delegated_stop_clears_acceptance_and_restart_does_not_notify(app, monkeypatch, reopen_app):
    sid, _job, result = _setup(app)
    monkeypatch.setattr(runner, "INLINE_WAIT_S", 0)
    monkeypatch.setattr(jobs_bg, "_current", app.job_manager.bg, raising=False)
    runner.register_callbacks()
    started_calls: list = []

    async def scenario():
        release = asyncio.Event()
        _install_bounded_generation(monkeypatch, result, release, started_calls)
        try:
            ok, payload = await runner.run_generate(
                app, SimpleNamespace(session_id=sid, turn={}), force=False, language="zh", exclude=None)
            assert ok is False and payload["background"] is True and payload["job_id"]
            job_id = payload["job_id"]
            key = _accepted_key(job_id, sid)
            assert app.db.kv_get(key) is not None
            for _ in range(50):
                if started_calls:
                    break
                await asyncio.sleep(0.01)
            assert started_calls and started_calls[0][0] == "generation"

            res = await delegated.stop(app, "annual_report", job_id)
            assert res["status"] == "cancelled"
            assert app.db.kv_get(key) is None
            assert _accepted_rows(app) == []
            assert _messages(app, sid) == []
            assert _attached_cards(app, sid) == []
            return job_id
        finally:
            release.set()
            await _drain_annual_tasks()

    job_id = asyncio.run(scenario())

    restarted = reopen_app(app)
    calls_after: list = []

    def forbid_generate(*a, **k):
        calls_after.append("generate")
        raise AssertionError("重启后不得补发或重新生成")

    async def forbid_generation_thread(*a, **k):
        calls_after.append("generation")
        raise AssertionError("重启后不得补发或重新生成")

    monkeypatch.setattr(rpc, "generate", forbid_generate)
    monkeypatch.setattr(rpc, "_generation_thread", forbid_generation_thread)
    runner.recover_pending(restarted)
    runner.recover_pending(restarted)

    assert calls_after == []
    assert _accepted_rows(restarted) == []
    assert restarted.db.kv_get(_accepted_key(job_id, sid)) is None
    assert _messages(restarted, sid) == []
    assert _attached_cards(restarted, sid) == []
    assert restarted.db.kv_get(runner._receipt_key(job_id, sid)) is None


@pytest.mark.parametrize("variant", ["active", "archived", "cleared"])
def test_recovery_accepted_without_result_notifies_once_no_card_no_model(app, monkeypatch, variant):
    year = int(runner.clock.now_local().year)
    sid = app.session_store.new_session(
        "side", title="合成历史受理会话", archived=1 if variant == "archived" else 0)
    if variant == "archived":
        from pam.chat.sessions import set_archived
        set_archived(app, sid, True)
    elif variant == "cleared":
        app.session_store.add_message(sid, "user", "清空前的合成消息")
        chat_clear._mark_cleared(app, sid, "test")
    before = _messages(app, sid)

    job_id = f"arbg_{year}_accepted_history_064"
    started_at = time.time() - 120
    key = _accepted_key(job_id, sid)
    raw = json.dumps({"job_id": job_id, "sid": sid, "year": year, "lang": "zh", "started_at": started_at})
    app.db.kv_set(key, raw)
    assert all(job.job_id != job_id for job in runner._JOBS.values())

    calls: list = []

    def forbid_generate(*a, **k):
        calls.append("generate")
        raise AssertionError("中断恢复不得调用模型")

    async def forbid_generation_thread(*a, **k):
        calls.append("generation")
        raise AssertionError("中断恢复不得调用模型")

    monkeypatch.setattr(rpc, "generate", forbid_generate)
    monkeypatch.setattr(rpc, "_generation_thread", forbid_generation_thread)

    runner.recover_pending(app)
    runner.recover_pending(app)

    assert calls == []
    assert app.db.kv_get(key) is None
    assert _accepted_rows(app) == []
    assert _attached_cards(app, sid) == []
    assert app.db.kv_get(runner._receipt_key(job_id, sid)) is None
    msgs = _messages(app, sid)
    if variant == "active":
        assert len(msgs) == 1, "中断的受理只应提醒一次"
        msg = msgs[0]
        assert msg["role"] == "assistant" and msg["content"]
        text = msg["content"]
        assert str(year) in text or "年度总结" in text
        assert any(word in text for word in ("中断", "没完成", "未完成", "没做成"))
        assert all(card["message_id"] != msg["message_id"] for card in _attached_cards(app, sid))
    else:
        assert msgs == before
        if variant == "archived":
            assert app.session_store.archived(sid) is True
        else:
            assert chat_clear.state(app.db, sid) is not None


def test_recovery_successful_published_record_only_backfills_delivery(app, monkeypatch):
    sid, _job, result = _setup(app)
    job_id = f"arbg_{result['year']}_published_064"
    row = app.db.one("SELECT path, sha256 FROM artifacts WHERE artifact_id=?", (result["artifact_id"],))
    assert row and row["sha256"]
    pending = {
        "job_id": job_id, "sid": sid, "year": result["year"], "lang": "zh",
        "started_at": time.time() - 60,
        "artifact_id": result["artifact_id"], "sha256": row["sha256"],
        "presentation_id": result["presentation_id"],
        "preview_presentation_id": result["preview"]["presentation_id"],
    }
    app.db.kv_set(runner._pending_key(job_id, sid), json.dumps(pending))

    calls: list = []

    def forbid_generate(*a, **k):
        calls.append("generate")
        raise AssertionError("成功成品补交付不得重算")

    async def forbid_generation_thread(*a, **k):
        calls.append("generation")
        raise AssertionError("成功成品补交付不得重算")

    monkeypatch.setattr(rpc, "generate", forbid_generate)
    monkeypatch.setattr(rpc, "_generation_thread", forbid_generation_thread)

    runner.recover_pending(app)
    runner.recover_pending(app)

    assert calls == []
    assert app.db.kv_scan(runner.PENDING_PREFIX) == []
    msgs = _messages(app, sid)
    cards = _attached_cards(app, sid)
    assert len(msgs) == 1 and len(cards) == 1
    msg, card = msgs[0], cards[0]
    meta = json.loads(msg["meta"])
    assert msg["role"] == "assistant" and msg["content"]
    assert meta["annual_report_job_id"] == job_id
    assert meta["annual_report_presentation_id"] == card["presentation_id"]
    assert card["message_id"] == msg["message_id"]
    assert app.db.kv_get(runner._receipt_key(job_id, sid)) == msg["message_id"]


def test_publish_hook_rolls_back_or_commits_pending_then_rebuild_delivers_once(app, monkeypatch, reopen_app):
    sid, _job, result = _setup(app)
    monkeypatch.setattr(runner, "INLINE_WAIT_S", 0)
    monkeypatch.setattr(jobs_bg, "_current", app.job_manager.bg, raising=False)
    runner.register_callbacks()

    async def scenario():
        started = asyncio.Event()
        release = asyncio.Event()
        tokens: list = []

        async def bounded_generation(token, fn, *, idle_s, progress_cb=None, stage_cb=None):
            tokens.append(token)
            started.set()
            try:
                await asyncio.wait_for(release.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                pass
            return result

        monkeypatch.setattr(rpc, "_generation_thread", bounded_generation)

        def forbid_generate(*a, **k):
            raise AssertionError("受理与提交钩子测试不得访问真实模型")

        monkeypatch.setattr(rpc, "generate", forbid_generate)
        ctx = SimpleNamespace(session_id=sid, turn={})
        ok, payload = await runner.run_generate(app, ctx, force=False, language="zh", exclude=None)
        assert ok is False and payload["background"] is True and payload["job_id"]
        job_id = payload["job_id"]
        job_task = runner._JOB_TASKS.get(job_id)
        assert job_task is not None
        try:
            await asyncio.wait_for(started.wait(), timeout=5.0)
            assert len(tokens) == 1
            token = tokens[0]
            job = next(j for j in runner._JOBS.values() if j.job_id == job_id)
            assert token is job.token
            assert callable(token.on_publish), "必须复用 _run_job 安装的成品提交钩子"

            accepted_key = _accepted_key(job_id, sid)
            pending_key = runner._pending_key(job_id, sid)
            accepted_raw = app.db.kv_get(accepted_key)
            assert accepted_raw is not None
            assert _accepted_rows(app) == [(accepted_key, accepted_raw)]
            assert app.db.kv_scan(runner.PENDING_PREFIX) == []

            with pytest.raises(RuntimeError, match="模拟成品提交钩子后立即失败"):
                with app.db.write():
                    token.on_publish(result)
                    raise RuntimeError("模拟成品提交钩子后立即失败")
            assert app.db.kv_get(accepted_key) == accepted_raw
            assert _accepted_rows(app) == [(accepted_key, accepted_raw)]
            assert app.db.kv_scan(runner.PENDING_PREFIX) == []

            with app.db.write():
                token.on_publish(result)
            rows = app.db.kv_scan(runner.PENDING_PREFIX)
            assert len(rows) == 1 and rows[0][0] == pending_key
            pending_raw = rows[0][1]
            pending = json.loads(pending_raw)
            sha = app.db.one(
                "SELECT sha256 FROM artifacts WHERE artifact_id=?", (result["artifact_id"],))["sha256"]
            assert pending == {
                "job_id": job_id,
                "sid": sid,
                "year": result["year"],
                "lang": "zh",
                "started_at": job.wall_started_at,
                "artifact_id": result["artifact_id"],
                "sha256": sha,
                "presentation_id": result["presentation_id"],
                "preview_presentation_id": result["preview"]["presentation_id"],
            }
            assert app.db.kv_get(accepted_key) is None
            assert _accepted_rows(app) == []
            assert _messages(app, sid) == []
            assert _attached_cards(app, sid) == []
            assert HTML not in pending_raw
            return job_id, pending_key, pending_raw
        finally:
            if not job_task.done():
                job_task.cancel()
                await asyncio.gather(job_task, return_exceptions=True)

    job_id, pending_key, pending_raw = asyncio.run(scenario())
    restarted = reopen_app(app)
    assert restarted.db.kv_scan(runner.PENDING_PREFIX) == [(pending_key, pending_raw)]
    calls: list = []

    def forbid_generate(*a, **k):
        calls.append("generate")
        raise AssertionError("重启补交付不得调用模型")

    async def forbid_generation_thread(*a, **k):
        calls.append("generation")
        raise AssertionError("重启补交付不得调用模型")

    monkeypatch.setattr(rpc, "generate", forbid_generate)
    monkeypatch.setattr(rpc, "_generation_thread", forbid_generation_thread)
    runner.recover_pending(restarted)
    runner.recover_pending(restarted)
    assert calls == []
    assert restarted.db.kv_scan(runner.PENDING_PREFIX) == []
    assert _accepted_rows(restarted) == []
    msgs = _messages(restarted, sid)
    cards = _attached_cards(restarted, sid)
    assert len(msgs) == 1 and len(cards) == 1
    msg, card = msgs[0], cards[0]
    meta = json.loads(msg["meta"])
    assert msg["role"] == "assistant" and msg["content"]
    assert meta["annual_report_job_id"] == job_id
    assert meta["annual_report_presentation_id"] == card["presentation_id"]
    assert card["presentation_id"] == result["preview"]["presentation_id"]
    assert card["message_id"] == msg["message_id"]
    assert restarted.db.kv_get(runner._receipt_key(job_id, sid)) == msg["message_id"]


def test_second_inline_waiter_never_inline_or_clears_pending_after_first_detaches(app, monkeypatch):
    sid, _job, result = _setup(app)
    monkeypatch.setattr(runner, "INLINE_WAIT_S", 0.3)
    monkeypatch.setattr(jobs_bg, "_current", app.job_manager.bg, raising=False)
    runner.register_callbacks()
    attach_attempts: list = []

    async def scenario():
        started = asyncio.Event()
        release = asyncio.Event()
        attach_failed = asyncio.Event()
        generation_calls: list = []

        async def bounded_generation(token, fn, *, idle_s, progress_cb=None, stage_cb=None):
            generation_calls.append(True)
            started.set()
            try:
                await asyncio.wait_for(release.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                pass
            assert not token.cancelled
            return result

        monkeypatch.setattr(rpc, "_generation_thread", bounded_generation)

        def forbid_generate(*a, **k):
            raise AssertionError("不得访问真实模型")

        monkeypatch.setattr(rpc, "generate", forbid_generate)

        def fail_attach(*a, **k):
            attach_attempts.append((a, k))
            attach_failed.set()
            raise RuntimeError("模拟挂卡失败")

        monkeypatch.setattr(app.presentations, "attach_ids", fail_attach)
        ctx = SimpleNamespace(session_id=sid, turn={})
        first = asyncio.create_task(
            runner.run_generate(app, ctx, force=False, language="zh", exclude=None))
        second = None
        try:
            await asyncio.wait_for(started.wait(), timeout=5.0)
            assert generation_calls == [True]
            # 首个调用已经进入 0.3s 短等；第二个调用改用更长的短等窗口，确保首个超时转后台时后者仍在短等。
            monkeypatch.setattr(runner, "INLINE_WAIT_S", 5.0)
            second = asyncio.create_task(
                runner.run_generate(app, ctx, force=False, language="zh", exclude=None))
            ok1, payload1 = await asyncio.wait_for(first, timeout=5.0)
            assert ok1 is False and payload1["background"] is True
            assert payload1["already_running"] is False
            assert not second.done(), "后者应仍在短等窗口内"
            job_id = payload1["job_id"]
            accepted_key = _accepted_key(job_id, sid)
            assert app.db.kv_get(accepted_key) is not None
            assert app.db.kv_scan(runner.PENDING_PREFIX) == []

            release.set()
            ok2, payload2 = await asyncio.wait_for(second, timeout=5.0)
            assert ok2 is False, "首个已转后台后，后者不得再拿 inline 结果"
            assert payload2["background"] is True
            assert payload2["job_id"] == job_id
            assert payload2["already_running"] is True
            assert "presentation_id" not in payload2
            await asyncio.wait_for(attach_failed.wait(), timeout=5.0)
            await _drain_annual_tasks()
            return job_id, accepted_key
        finally:
            release.set()
            for task in (first, second):
                if task is not None and not task.done():
                    task.cancel()
            pending_tasks = [task for task in (first, second) if task is not None]
            await asyncio.gather(*pending_tasks, return_exceptions=True)
            await _drain_annual_tasks()

    job_id, accepted_key = asyncio.run(scenario())
    assert len(attach_attempts) == 1
    rows = app.db.kv_scan(runner.PENDING_PREFIX)
    assert len(rows) == 1
    pending_key, pending_raw = rows[0]
    assert pending_key == runner._pending_key(job_id, sid)
    pending = json.loads(pending_raw)
    assert pending["job_id"] == job_id and pending["sid"] == sid
    assert pending["artifact_id"] == result["artifact_id"]
    assert pending["presentation_id"] == result["presentation_id"]
    assert pending["preview_presentation_id"] == result["preview"]["presentation_id"]
    assert app.db.kv_get(accepted_key) is None
    assert _accepted_rows(app) == []
    assert _messages(app, sid) == []
    assert _attached_cards(app, sid) == []
    assert app.db.kv_get(runner._receipt_key(job_id, sid)) is None
