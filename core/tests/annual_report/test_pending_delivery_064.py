# 年报后台待交付恢复：成功成品在推卡前断电/挂卡异常后，重启只补交付，绝不重调模型。
# 使用真实 App 与临时 SQLite；产物、卡片、会话与 census 均为测试现场合成。
# 在 core 下运行：python -m pytest -n0 tests/annual_report/test_pending_delivery_064.py
from __future__ import annotations

import asyncio
import json
import threading
import time
from types import SimpleNamespace

import pytest
from conftest import close_app

from pam.annual_report import census as census_mod
from pam.annual_report import rpc, runner
from pam.annual_report.census import _RequestToken
from pam.annual_report.familiar_context import FamiliarContext
from pam.app import App
from pam.chat import chat_clear
from pam.chat.sessions import set_archived
from pam.runtime import shutdown
from pam.tools.artifact import create_file_card
from pam.tools.widget import create_html_card
from pam.works.artifacts import file_sha256

HTML = "<!doctype html><html lang='zh'><body><h1>合成年报</h1></body></html>"
PENDING_PREFIX = "annual_report.pending:"
ALLOWED_PENDING_KEYS = {
    "job_id", "sid", "year", "lang", "started_at", "artifact_id", "sha256",
    "presentation_id", "preview_presentation_id",
}


def _pending_rows(app):
    return app.db.kv_scan(PENDING_PREFIX)


def _messages(app, sid):
    return app.db.all(
        "SELECT message_id, session_id, role, content, meta FROM messages WHERE session_id=? ORDER BY rowid", (sid,))


def _attached_cards(app, sid):
    return app.db.all(
        "SELECT presentation_id, kind, session_id, message_id FROM presentations "
        "WHERE session_id=? AND message_id IS NOT NULL ORDER BY rowid", (sid,))


def _census(app, *, year: int) -> dict:
    ctx = rpc._familiar_ctx(app)
    census = {
        "schema": "pam.annual_report.census/1",
        "censused_with": census_mod.CENSUS_VERSION,
        "year": year,
        "timezone": "Asia/Shanghai",
        "language": "zh",
        "generated_at": "2026-12-20T10:00:00+08:00",
        "empty": False,
        "tokens": {"total": 10, "input_ratio": 0.9, "output_ratio": 0.1},
        "cost": {"usd": 0.1, "currency": "USD"},
        "sessions": {"human": 1, "spawned": 0, "total": 1},
        "projects": {
            "count": 0, "excluded": 0, "passersby": 0, "unnamed": 0,
            "identity_schema": getattr(census_mod, "PROJECT_IDENTITY_SCHEMA", 1),
            "top": [], "registry_fingerprint": "",
        },
        "activity": {"busiest_day": None, "latest_night": None},
        "prompt_pool": [],
        "scan": {
            "agents": [],
            "source_policy": {**census_mod._source_policy_meta(ctx), "_registry_review": {}},
        },
    }
    census["scan"]["privacy_fingerprint"] = census_mod.privacy_scope_fingerprint(ctx)
    census["projects"]["registry_fingerprint"] = census_mod.registry_fingerprint(ctx=ctx, cached=census)
    census["scan"]["source_policy"]["_registry_review"] = {
        "targets_fingerprint": census_mod.cwd_targets_fingerprint(ctx=ctx, cached=census),
    }
    assert rpc._census_is_current(census)
    assert not rpc._policy_incomplete(ctx)
    assert rpc._census_policy_matches(census, ctx)
    assert rpc._privacy_scope_matches(census, ctx)
    assert not rpc._registry_changed(census, ctx)
    return census


def _setup(app, *, archive=False):
    year = int(runner.clock.now_local().year)
    sid = app.session_store.new_session("side", title="合成待交付会话", archived=1 if archive else 0)
    art = app.artifacts.create("合成年报", HTML, kind="html")
    aid = art["artifact_id"]
    sha = file_sha256(app.ws.path(art["path"]))
    assert sha
    app.artifacts.sync_generated_update(aid, title="2026 年度总结", language="zh", year=year, sha256=sha)
    file_card = create_file_card(app, aid, None)
    preview_card = create_html_card(app, aid, "2026 年度总结", HTML, None, annual_report=True)
    result = {
        "ok": True, "year": year, "language": "zh", "title": "2026 年度总结",
        "artifact_id": aid,
        "presentation_id": file_card["presentation_id"], "embed_token": file_card["embed_token"],
        "preview": {
            "presentation_id": preview_card["presentation_id"],
            "embed_token": preview_card["embed_token"],
        },
    }
    rpc.save_state(app, {
        "year": year, "timezone": "Asia/Shanghai", "language": "zh",
        "generated_at": "2026-12-20T10:00:00+08:00",
        "artifact": result,
        "census": _census(app, year=year),
        "narrative": {}, "angles": {}, "themes": {}, "labels": [], "meta": {},
    })
    job = runner._ReportJob(
        job_id="arbg_2026_pending_064",
        key=("synthetic", year, "zh", False, ("", ""), ""),
        year=year, lang="zh",
        started_at=time.monotonic(), wall_started_at=time.time(),
        token=_RequestToken(), result=result,
    )
    job.detached = True
    job.subscribers.add(sid)
    return sid, job, result


def _run_background_job(app, monkeypatch, job, result, *, fail_attach: bool = True):
    async def fake_generation_thread(token, fn, *, idle_s, progress_cb=None, stage_cb=None):
        assert not token.cancelled
        return result

    monkeypatch.setattr(rpc, "_generation_thread", fake_generation_thread)

    def never_generate(*a, **k):
        raise AssertionError("恢复阶段绝不能重新调用模型生成")

    monkeypatch.setattr(rpc, "generate", never_generate)
    if fail_attach:
        monkeypatch.setattr(
            app.presentations, "attach_ids",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("模拟挂卡失败")),
        )
    asyncio.run(runner._run_job(app, job, force=False, language="zh", exclude=None))
    # 生成结束后的任何恢复阶段都禁止再进入模型生成链路。
    monkeypatch.setattr(rpc, "generate", never_generate)
    monkeypatch.setattr(rpc, "_generation_thread", never_generate)


def _recover(app):
    # 该函数是本次新增的启动恢复入口；不存在时让用例真实失败。
    return runner.recover_pending(app)


@pytest.fixture
def reopen_app():
    """真实关闭旧 App 的临时 SQLite，再用同一个 cfg / 数据目录重建 App（模拟 Core 进程重启）。"""
    live: list[App] = []

    def reopen(old: App) -> App:
        db_path = old.db.path
        data_dir = old.cfg.data_dir
        close_app(old)
        assert old.db._closed is True
        if old in live:
            live.remove(old)
        shutdown.reset()
        restored = App(old.cfg, llm=old.llm)
        restored.internal_events = []
        restored.sentinel.poll_s = 0.05
        restored.init()
        if getattr(restored.llm, "ledger", None) is not None:
            restored.llm.ledger = restored.ledger
        assert restored.db is not old.db
        assert restored.db.path == db_path == old.cfg.db_path
        assert restored.cfg.data_dir == data_dir
        live.append(restored)
        return restored

    yield reopen
    for a in live:
        close_app(a)


def _boot_after_net_in_loop(app, monkeypatch, *, force: bool = False):
    """在真实 asyncio 事件循环里运行 after_net 启动表；不覆写 annual_report.pending 这一项。"""
    monkeypatch.setattr(app.comm, "resume", lambda: [])
    monkeypatch.setattr(app.proactive, "resume", lambda: False)
    monkeypatch.setattr(app.agent.recovery, "resume_after_restart", lambda: {})
    monkeypatch.setattr(app.agent.recovery, "handoff_ready", lambda sid: None)
    monkeypatch.setattr(app.workflows, "after_restart", lambda: {})

    main_thread = threading.get_ident()
    seen_threads: list[int] = []
    original_recover = runner.recover_pending

    def spy_recover(target):
        seen_threads.append(threading.get_ident())
        return original_recover(target)

    async def run_phase():
        steps = app.job_manager.boot(phase="after_net", force=force)
        tasks = app.job_manager.bg.pending("annual_report.pending_recovery", kind="task")
        if tasks:
            await asyncio.gather(*tasks)
        return steps

    with monkeypatch.context() as patch:
        patch.setattr(runner, "recover_pending", spy_recover)
        steps = asyncio.run(run_phase())

    step = next(s for s in steps if s["name"] == "annual_report.pending")
    assert step["ok"] is True, step
    assert seen_threads and all(ident != main_thread for ident in seen_threads), (
        "after_net 必须在事件循环里走后台线程恢复路径，不能退化成同步调用")
    return steps, seen_threads


def _assert_delivered(app, sid, job, result, *, expected_presentation_id=None, single_message=True):
    all_messages = _messages(app, sid)
    if single_message:
        assert len(all_messages) == 1
    report_messages = [m for m in all_messages if json.loads(m["meta"] or "{}").get("annual_report_job_id") == job.job_id]
    cards = _attached_cards(app, sid)
    assert len(report_messages) == 1 and len(cards) == 1
    msg, card = report_messages[0], cards[0]
    meta = json.loads(msg["meta"])
    assert msg["role"] == "assistant" and msg["content"]
    assert meta["annual_report_job_id"] == job.job_id
    assert meta["annual_report_presentation_id"] == card["presentation_id"]
    assert card["message_id"] == msg["message_id"]
    assert card["kind"] == "html_widget"
    receipt = app.db.kv_get(runner._receipt_key(job.job_id, sid))
    assert receipt == msg["message_id"]
    row = app.db.one("SELECT data, session_id, message_id FROM presentations WHERE presentation_id=?", (card["presentation_id"],))
    assert row is not None and row["session_id"] == sid and row["message_id"] == msg["message_id"]
    data = json.loads(row["data"])
    assert data["artifact_id"] == result["artifact_id"] and data.get("annual_report") is True
    if expected_presentation_id is not None:
        assert card["presentation_id"] == expected_presentation_id
    return msg, card, receipt


@pytest.fixture(autouse=True)
def _isolate_runner_globals(monkeypatch):
    monkeypatch.setattr(runner, "_JOBS", {})
    monkeypatch.setattr(runner, "_JOB_TASKS", {})
    monkeypatch.setattr(runner, "_RECENT_JOBS", {})


def test_background_failure_records_minimal_pending_and_recovers_once(app, monkeypatch):
    sid, job, result = _setup(app)
    _run_background_job(app, monkeypatch, job, result, fail_attach=True)

    rows = _pending_rows(app)
    assert len(rows) == 1
    key, raw = rows[0]
    assert key == f"{PENDING_PREFIX}{job.job_id}:{sid}"
    payload = json.loads(raw)
    assert set(payload) <= ALLOWED_PENDING_KEYS
    assert payload["job_id"] == job.job_id and payload["sid"] == sid
    assert payload["artifact_id"] == result["artifact_id"]
    assert payload["sha256"] == file_sha256(app.ws.path(app.db.one(
        "SELECT path FROM artifacts WHERE artifact_id=?", (result["artifact_id"],))["path"]))
    assert payload["presentation_id"] == result["presentation_id"]
    assert payload["preview_presentation_id"] == result["preview"]["presentation_id"]
    assert "content" not in payload and "result" not in payload and "html" not in payload
    assert HTML not in raw
    assert _messages(app, sid) == []
    assert app.db.kv_get(runner._receipt_key(job.job_id, sid)) is None

    # 恢复阶段只补交付：若调用 rpc.generate/生成线程就直接失败。
    monkeypatch.setattr(
        app.presentations, "attach_ids",
        type(app.presentations).attach_ids.__get__(app.presentations, type(app.presentations)),
    )
    calls = []

    def no_generate(*a, **k):
        calls.append(1)
        raise AssertionError("恢复不得重新生成")

    monkeypatch.setattr(rpc, "generate", no_generate)

    async def no_generation_thread(*a, **k):
        calls.append(1)
        raise AssertionError("恢复不得重新生成")

    monkeypatch.setattr(rpc, "_generation_thread", no_generation_thread)

    _recover(app)
    _recover(app)
    assert calls == []
    msgs = _messages(app, sid)
    cards = _attached_cards(app, sid)
    assert len(msgs) == 1 and len(cards) == 1
    assert cards[0]["message_id"] == msgs[0]["message_id"]
    receipt = app.db.kv_get(runner._receipt_key(job.job_id, sid))
    assert receipt == msgs[0]["message_id"]
    assert _pending_rows(app) == []


def test_recovery_multiple_sessions_each_delivered_once(app, monkeypatch):
    sid1, job, result = _setup(app)
    sid2 = app.session_store.new_session("side", title="第二待交付会话")
    job.subscribers.add(sid2)
    _run_background_job(app, monkeypatch, job, result, fail_attach=True)
    assert len(_pending_rows(app)) == 2

    monkeypatch.setattr(app.presentations, "attach_ids", type(app.presentations).attach_ids.__get__(
        app.presentations, type(app.presentations)))
    _recover(app)
    _recover(app)
    for sid in (sid1, sid2):
        msgs = _messages(app, sid)
        cards = _attached_cards(app, sid)
        assert len(msgs) == 1 and len(cards) == 1
        assert cards[0]["message_id"] == msgs[0]["message_id"]
        assert json.loads(msgs[0]["meta"])["annual_report_job_id"] == job.job_id
        assert app.db.kv_get(runner._receipt_key(job.job_id, sid)) == msgs[0]["message_id"]
    assert _pending_rows(app) == []


@pytest.mark.parametrize("action", ["archive", "clear", "delete"])
def test_recovery_never_resurrects_archived_cleared_or_deleted_session(app, monkeypatch, action):
    sid, job, result = _setup(app)
    _run_background_job(app, monkeypatch, job, result, fail_attach=True)
    assert len(_pending_rows(app)) == 1
    before_messages = _messages(app, sid)
    original_attach = type(app.presentations).attach_ids.__get__(app.presentations, type(app.presentations))
    monkeypatch.setattr(app.presentations, "attach_ids", original_attach)

    if action == "archive":
        set_archived(app, sid, True)
    elif action == "clear":
        chat_clear._mark_cleared(app, sid, "test")
    else:
        app.session_store.delete_session(sid, retract_memories=False)

    _recover(app)
    assert _pending_rows(app) == []
    assert app.db.kv_get(runner._receipt_key(job.job_id, sid)) is None
    if action == "delete":
        assert app.db.one("SELECT 1 AS x FROM sessions WHERE session_id=?", (sid,)) is None
    elif action == "archive":
        assert app.session_store.archived(sid) is True
        assert _messages(app, sid) == before_messages
    else:
        assert chat_clear.state(app.db, sid) is not None
        assert _messages(app, sid) == before_messages
    assert _attached_cards(app, sid) == []


@pytest.mark.parametrize("mutation", ["artifact_sha", "state_preview", "privacy_scope", "policy_incomplete"])
def test_recovery_discards_on_version_or_permission_change(app, monkeypatch, mutation):
    sid, job, result = _setup(app)
    _run_background_job(app, monkeypatch, job, result, fail_attach=True)
    assert len(_pending_rows(app)) == 1
    original_attach = type(app.presentations).attach_ids.__get__(app.presentations, type(app.presentations))
    monkeypatch.setattr(app.presentations, "attach_ids", original_attach)
    aid = result["artifact_id"]

    if mutation == "artifact_sha":
        row = app.db.one("SELECT path FROM artifacts WHERE artifact_id=?", (aid,))
        new_html = HTML.replace("合成年报", "改版合成年报")
        app.ws.write(row["path"], new_html)
        new_sha = file_sha256(app.ws.path(row["path"]))
        assert app.artifacts.sync_generated_update(
            aid, title="2026 年度总结", language="zh", year=job.year, sha256=new_sha) is not None
    elif mutation == "state_preview":
        state = rpc.load_state(app)
        new_preview = create_html_card(app, aid, "新版预览", HTML, None, annual_report=True)
        state["artifact"] = {
            **state["artifact"],
            "preview": {"presentation_id": new_preview["presentation_id"], "embed_token": new_preview["embed_token"]},
        }
        rpc.save_state(app, state)
    elif mutation == "privacy_scope":
        monkeypatch.setattr(rpc, "_familiar_ctx", lambda app_: FamiliarContext(blocked_dirs=("/tmp/synthetic-blocked",)))
    else:
        monkeypatch.setattr(
            rpc, "_familiar_ctx", lambda app_: FamiliarContext(source_policy_blocked=("cursor",)))

    _recover(app)
    assert _pending_rows(app) == []
    assert _messages(app, sid) == []
    assert _attached_cards(app, sid) == []
    assert app.db.kv_get(runner._receipt_key(job.job_id, sid)) is None


def test_recovery_preserves_pending_on_census_version_change(app, monkeypatch):
    """旧口径 pending 不删：保留记录/产物/状态并打 needs_regeneration 标记，不自动交付或重开模型。"""
    sid, job, result = _setup(app)
    _run_background_job(app, monkeypatch, job, result, fail_attach=True)
    rows = _pending_rows(app)
    assert len(rows) == 1
    pending_key, raw = rows[0]
    original_attach = type(app.presentations).attach_ids.__get__(app.presentations, type(app.presentations))
    monkeypatch.setattr(app.presentations, "attach_ids", original_attach)
    state = rpc.load_state(app)
    state["census"] = {**state["census"], "censused_with": -1}
    rpc.save_state(app, state)

    _recover(app)
    rows_after = _pending_rows(app)
    assert len(rows_after) == 1 and rows_after[0][0] == pending_key
    payload = json.loads(rows_after[0][1])
    assert payload["needs_regeneration"] is True and payload["reason"] == "census_version"
    assert payload["artifact_id"] == result["artifact_id"]
    assert _messages(app, sid) == []
    assert _attached_cards(app, sid) == []
    assert app.db.kv_get(runner._receipt_key(job.job_id, sid)) is None
    assert app.db.one("SELECT deleted FROM artifacts WHERE artifact_id=?", (result["artifact_id"],))["deleted"] == 0
    assert rpc.latest(app)["needs_regeneration"] is True


def test_recovery_with_existing_receipt_is_noop_and_clears_pending(app, monkeypatch):
    sid, job, result = _setup(app)
    _run_background_job(app, monkeypatch, job, result, fail_attach=True)
    assert len(_pending_rows(app)) == 1
    original_attach = type(app.presentations).attach_ids.__get__(app.presentations, type(app.presentations))
    monkeypatch.setattr(app.presentations, "attach_ids", original_attach)
    # 回执已经落库：只清 pending，不能再发消息/建卡。
    assert runner._deliver_to_session(app, sid, job) is True
    msgs0, cards0 = _messages(app, sid), _attached_cards(app, sid)
    assert len(msgs0) == 1 and len(cards0) == 1
    assert len(_pending_rows(app)) == 1
    _recover(app)
    assert _pending_rows(app) == []
    assert _messages(app, sid) == msgs0
    assert _attached_cards(app, sid) == cards0


@pytest.mark.parametrize("missing", ["artifact", "file_card"])
def test_missing_row_or_card_never_records_pending(app, monkeypatch, missing):
    sid, job, result = _setup(app)
    if missing == "artifact":
        with app.db.write() as c:
            c.execute("UPDATE artifacts SET deleted=1 WHERE artifact_id=?", (result["artifact_id"],))
    else:
        with app.db.write() as c:
            c.execute("DELETE FROM presentations WHERE presentation_id=?", (result["presentation_id"],))
    # 即使挂卡本身还能继续跑，也不许把不存在的行/卡记成待交付。
    monkeypatch.setattr(
        app.presentations, "attach_ids",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("模拟挂卡失败")),
    )
    _run_background_job(app, monkeypatch, job, result, fail_attach=False)
    assert _pending_rows(app) == []
    assert _messages(app, sid) == []
    assert app.db.kv_get(runner._receipt_key(job.job_id, sid)) is None


def test_inline_delivery_clears_pending(app, monkeypatch):
    sid, job, result = _setup(app)
    monkeypatch.setattr(rpc, "generate", lambda app_, **kw: result)
    monkeypatch.setattr(runner, "INLINE_WAIT_S", 5.0)
    monkeypatch.setattr(app.presentations, "attach_ids", type(app.presentations).attach_ids.__get__(
        app.presentations, type(app.presentations)))
    ctx = SimpleNamespace(session_id=sid, turn={})
    import pam.jobs.bg as bg_mod
    monkeypatch.setattr(bg_mod, "_current", app.job_manager.bg, raising=False)
    ok, payload = asyncio.run(runner.run_generate(app, ctx, force=False, language="zh", exclude=None))
    assert ok is True and payload["ok"] is True
    assert _pending_rows(app) == []
    assert _messages(app, sid) == []


def test_after_net_boot_entry_runs_pending_recovery(app, monkeypatch):
    sid, job, result = _setup(app)
    _run_background_job(app, monkeypatch, job, result, fail_attach=True)
    assert len(_pending_rows(app)) == 1
    original_attach = type(app.presentations).attach_ids.__get__(app.presentations, type(app.presentations))
    monkeypatch.setattr(app.presentations, "attach_ids", original_attach)
    # 其余 after_net 属主只做空操作，验证启动表的唯一恢复入口确实触发补交付。
    monkeypatch.setattr(app.comm, "resume", lambda: [])
    monkeypatch.setattr(app.proactive, "resume", lambda: False)
    monkeypatch.setattr(app.agent.recovery, "resume_after_restart", lambda: {})
    monkeypatch.setattr(app.agent.recovery, "handoff_ready", lambda sid_: None)
    monkeypatch.setattr(app.workflows, "after_restart", lambda: {})
    app.job_manager.boot(phase="after_net")
    assert _pending_rows(app) == []
    msgs = _messages(app, sid)
    assert len(msgs) == 1 and len(_attached_cards(app, sid)) == 1


def test_rebuilt_app_after_net_in_loop_recovers_pending_once(app, monkeypatch, fake_llm, reopen_app):
    sid, job, result = _setup(app)
    _run_background_job(app, monkeypatch, job, result, fail_attach=True)
    rows = _pending_rows(app)
    assert len(rows) == 1
    pending_key, raw = rows[0]
    payload = json.loads(raw)
    assert _messages(app, sid) == [] and _attached_cards(app, sid) == []
    assert app.db.kv_get(runner._receipt_key(job.job_id, sid)) is None
    model_calls = list(fake_llm.calls)

    restarted = reopen_app(app)
    assert _pending_rows(restarted) == [(pending_key, raw)]

    _, threads = _boot_after_net_in_loop(restarted, monkeypatch)
    assert fake_llm.calls == model_calls
    assert _pending_rows(restarted) == []
    msg, card, receipt = _assert_delivered(
        restarted, sid, job, result,
        expected_presentation_id=payload["preview_presentation_id"])
    assert msg["message_id"] == receipt == card["message_id"]
    assert payload["preview_presentation_id"] == result["preview"]["presentation_id"]
    assert payload["artifact_id"] == result["artifact_id"]

    receipt_key = runner._receipt_key(job.job_id, sid)
    snapshot = (_messages(restarted, sid), _attached_cards(restarted, sid), restarted.db.kv_get(receipt_key))
    _, threads_again = _boot_after_net_in_loop(restarted, monkeypatch, force=True)
    assert threads and threads_again and fake_llm.calls == model_calls
    assert _pending_rows(restarted) == []
    assert (_messages(restarted, sid), _attached_cards(restarted, sid), restarted.db.kv_get(receipt_key)) == snapshot


def test_rebuilt_app_after_net_two_sessions_get_same_result_once(app, monkeypatch, fake_llm, reopen_app):
    sid1, job, result = _setup(app)
    sid2 = app.session_store.new_session("side", title="第二待交付会话")
    job.subscribers.add(sid2)
    _run_background_job(app, monkeypatch, job, result, fail_attach=True)
    assert len(_pending_rows(app)) == 2
    model_calls = list(fake_llm.calls)

    restarted = reopen_app(app)
    assert len(_pending_rows(restarted)) == 2
    _boot_after_net_in_loop(restarted, monkeypatch)
    assert _pending_rows(restarted) == []
    assert fake_llm.calls == model_calls

    delivered = {sid: _assert_delivered(restarted, sid, job, result) for sid in (sid1, sid2)}
    assert len({msg["content"] for msg, _, _ in delivered.values()}) == 1
    assert delivered[sid1][2] != delivered[sid2][2]
    data1 = json.loads(restarted.db.one(
        "SELECT data FROM presentations WHERE presentation_id=?", (delivered[sid1][1]["presentation_id"],))["data"])
    data2 = json.loads(restarted.db.one(
        "SELECT data FROM presentations WHERE presentation_id=?", (delivered[sid2][1]["presentation_id"],))["data"])
    assert data1["artifact_id"] == data2["artifact_id"] == result["artifact_id"]
    assert data1["html"] == data2["html"] and data1.get("annual_report") is True

    snapshots = {
        sid: (_messages(restarted, sid), _attached_cards(restarted, sid),
              restarted.db.kv_get(runner._receipt_key(job.job_id, sid)))
        for sid in (sid1, sid2)
    }
    _boot_after_net_in_loop(restarted, monkeypatch, force=True)
    assert _pending_rows(restarted) == []
    for sid in (sid1, sid2):
        assert (_messages(restarted, sid), _attached_cards(restarted, sid),
                restarted.db.kv_get(runner._receipt_key(job.job_id, sid))) == snapshots[sid]


def test_rebuilt_app_after_net_clear_one_session_recovers_other(app, monkeypatch, fake_llm, reopen_app):
    sid1, job, result = _setup(app)
    sid2 = app.session_store.new_session("side", title="清空后仍待交付")
    job.subscribers.add(sid2)
    _run_background_job(app, monkeypatch, job, result, fail_attach=True)
    assert len(_pending_rows(app)) == 2
    app.session_store.add_message(sid1, "user", "清空前的合成消息")
    chat_clear._mark_cleared(app, sid1, "test")
    assert chat_clear.state(app.db, sid1) is not None
    before_sid1 = _messages(app, sid1)
    model_calls = list(fake_llm.calls)

    restarted = reopen_app(app)
    assert len(_pending_rows(restarted)) == 2
    _boot_after_net_in_loop(restarted, monkeypatch)
    assert _pending_rows(restarted) == []
    assert fake_llm.calls == model_calls
    assert chat_clear.state(restarted.db, sid1) is not None
    assert _messages(restarted, sid1) == before_sid1
    assert _attached_cards(restarted, sid1) == []
    assert restarted.db.kv_get(runner._receipt_key(job.job_id, sid1)) is None
    _assert_delivered(restarted, sid2, job, result)

    snapshots = {
        sid: (_messages(restarted, sid), _attached_cards(restarted, sid),
              restarted.db.kv_get(runner._receipt_key(job.job_id, sid)))
        for sid in (sid1, sid2)
    }
    _boot_after_net_in_loop(restarted, monkeypatch, force=True)
    assert _pending_rows(restarted) == []
    for sid in (sid1, sid2):
        assert (_messages(restarted, sid), _attached_cards(restarted, sid),
                restarted.db.kv_get(runner._receipt_key(job.job_id, sid))) == snapshots[sid]


def test_rebuilt_app_after_net_compacted_history_is_not_treated_as_cleared(app, monkeypatch, fake_llm, reopen_app):
    sid, job, result = _setup(app)
    old_user = app.session_store.add_message(sid, "user", "压缩前的合成用户消息")
    old_reply = app.session_store.add_message(sid, "assistant", "压缩前的合成回答")
    summary = app.session_store.add_message(
        sid, "user", "[早前对话摘要]\n合成旧历史摘要", meta={"hidden": True, "compaction": True})
    with app.db.write() as c:
        app.session_store.message_patch_many([old_user, old_reply], compacted=1, c=c)
        app.session_store.session_patch(sid, summary="合成旧历史摘要", c=c)
        app.session_store.compaction_add(dict(
            compaction_id="cmp_synthetic_064", session_id=sid,
            first_message_id=old_user, last_message_id=old_reply, replaced=2,
            summary_message_id=summary, summary_text="合成旧历史摘要", flushed=0,
            model="fake-model", created_at=time.time()), c=c)
    app.db.kv_set(f"compacted:{sid}", "1")
    assert chat_clear.state(app.db, sid) is None
    visible_before = {r["message_id"] for r in app.session_store.history(sid, limit=100)}
    assert old_user not in visible_before and old_reply not in visible_before and summary in visible_before

    _run_background_job(app, monkeypatch, job, result, fail_attach=True)
    rows = _pending_rows(app)
    assert len(rows) == 1
    raw = rows[0][1]
    old_snapshot = app.db.all(
        "SELECT message_id, session_id, role, content, meta, compacted FROM messages "
        "WHERE message_id IN (?,?,?) ORDER BY rowid", (old_user, old_reply, summary))
    model_calls = list(fake_llm.calls)

    restarted = reopen_app(app)
    assert _pending_rows(restarted) == rows
    _boot_after_net_in_loop(restarted, monkeypatch)
    assert _pending_rows(restarted) == []
    assert fake_llm.calls == model_calls
    assert chat_clear.state(restarted.db, sid) is None
    msg, card, receipt = _assert_delivered(
        restarted, sid, job, result,
        expected_presentation_id=json.loads(raw)["preview_presentation_id"],
        single_message=False)
    assert receipt == msg["message_id"] == card["message_id"]
    assert restarted.db.one("SELECT compacted FROM messages WHERE message_id=?", (msg["message_id"],))["compacted"] == 0
    assert restarted.db.all(
        "SELECT message_id, session_id, role, content, meta, compacted FROM messages "
        "WHERE message_id IN (?,?,?) ORDER BY rowid", (old_user, old_reply, summary)) == old_snapshot
    visible_after = {r["message_id"] for r in restarted.session_store.history(sid, limit=100)}
    assert old_user not in visible_after and old_reply not in visible_after
    assert summary in visible_after and msg["message_id"] in visible_after


def test_rebuilt_app_after_net_transient_attach_failure_keeps_pending_then_delivers(app, monkeypatch, fake_llm, reopen_app):
    sid, job, result = _setup(app)
    _run_background_job(app, monkeypatch, job, result, fail_attach=True)
    rows = _pending_rows(app)
    assert len(rows) == 1
    pending_key, raw = rows[0]
    payload = json.loads(raw)
    restarted = reopen_app(app)
    assert _pending_rows(restarted) == rows
    model_calls = list(fake_llm.calls)

    original_attach = type(restarted.presentations).attach_ids.__get__(restarted.presentations, type(restarted.presentations))
    attempts = []

    def flaky_attach(pids, session_id, message_id):
        attempts.append((list(pids), session_id, message_id))
        if len(attempts) == 1:
            raise RuntimeError("模拟挂卡临时异常")
        return original_attach(pids, session_id, message_id)

    monkeypatch.setattr(restarted.presentations, "attach_ids", flaky_attach)
    _boot_after_net_in_loop(restarted, monkeypatch)
    assert len(attempts) == 1
    assert _pending_rows(restarted) == [(pending_key, raw)]
    assert fake_llm.calls == model_calls
    assert _messages(restarted, sid) == []
    assert _attached_cards(restarted, sid) == []
    assert restarted.db.kv_get(runner._receipt_key(job.job_id, sid)) is None

    _boot_after_net_in_loop(restarted, monkeypatch, force=True)
    assert len(attempts) == 2
    assert _pending_rows(restarted) == []
    assert fake_llm.calls == model_calls
    msg, card, receipt = _assert_delivered(
        restarted, sid, job, result,
        expected_presentation_id=payload["preview_presentation_id"])
    assert receipt == msg["message_id"] == card["message_id"]


@pytest.mark.parametrize("corruption", ["forged_receipt", "missing_message", "wrong_sid_receipt", "unbound_card",
                                        "during_recheck"])
def test_recovery_corrupt_receipt_keeps_pending_and_warns(app, monkeypatch, caplog, corruption):
    import logging

    sid, job, result = _setup(app)
    with monkeypatch.context() as patch:
        _run_background_job(app, patch, job, result, fail_attach=True)
    rows = _pending_rows(app)
    assert len(rows) == 1
    pending_key, raw = rows[0]
    receipt_key = runner._receipt_key(job.job_id, sid)
    assert app.db.kv_get(receipt_key) is None
    assert _messages(app, sid) == []
    assert _attached_cards(app, sid) == []

    if corruption == "forged_receipt":
        corrupt_receipt = app.session_store.add_message(sid, "assistant", "伪造回执指向的合成消息")
        app.db.kv_set(receipt_key, corrupt_receipt)
    elif corruption == "missing_message":
        corrupt_receipt = "msg_missing_064"
        app.db.kv_set(receipt_key, corrupt_receipt)
    elif corruption == "wrong_sid_receipt":
        other_sid = app.session_store.new_session("side", title="错误会话的合成回执")
        assert runner._deliver_to_session(app, other_sid, job) is True
        other_msgs = _messages(app, other_sid)
        assert len(other_msgs) == 1
        corrupt_receipt = other_msgs[0]["message_id"]
        app.db.kv_set(receipt_key, corrupt_receipt)
    elif corruption == "during_recheck":
        corrupt_receipt = "msg_broken_during_recheck"

        def recheck(*_args):
            assert not app.db.in_write()
            app.db.kv_set(receipt_key, corrupt_receipt)
            return False

        monkeypatch.setattr(runner, "_pending_replay_allowed", recheck)
    else:
        assert runner._deliver_to_session(app, sid, job) is True
        corrupt_receipt = app.db.kv_get(receipt_key)
        assert corrupt_receipt
        cards = _attached_cards(app, sid)
        assert len(cards) == 1
        with app.db.write() as c:
            c.execute("UPDATE presentations SET message_id=NULL WHERE presentation_id=?",
                      (cards[0]["presentation_id"],))
        assert _attached_cards(app, sid) == []

    if corruption != "during_recheck":
        assert app.db.kv_get(receipt_key) == corrupt_receipt
    assert _pending_rows(app) == [(pending_key, raw)]
    msgs_before = _messages(app, sid)
    cards_before = _attached_cards(app, sid)

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="pam.annual_report.runner"):
        _recover(app)

    assert _pending_rows(app) == [(pending_key, raw)]
    assert app.db.kv_get(receipt_key) == corrupt_receipt
    assert _messages(app, sid) == msgs_before
    assert _attached_cards(app, sid) == cards_before
    warnings = [r for r in caplog.records if r.name == "pam.annual_report.runner"
                and r.levelno == logging.WARNING]
    assert any(pending_key in r.getMessage() and "年报待交付暂留至下次启动" in r.getMessage()
               for r in warnings)


@pytest.mark.parametrize("failure", ["oserror", "corrupt_json"])
def test_recovery_state_read_failure_keeps_pending_then_delivers_once(app, monkeypatch, caplog, failure):
    import logging
    from pathlib import Path

    sid, job, result = _setup(app)
    with monkeypatch.context() as patch:
        _run_background_job(app, patch, job, result, fail_attach=True)
    rows = _pending_rows(app)
    assert len(rows) == 1
    pending_key, raw = rows[0]
    receipt_key = runner._receipt_key(job.job_id, sid)
    state_file = rpc.state_path(app)
    original_read_text = Path.read_text
    attempted = {"state": False}

    def flaky_read_text(self, *args, **kwargs):
        if self == state_file and not attempted["state"]:
            attempted["state"] = True
            if failure == "oserror":
                raise OSError("模拟一次性读取状态失败")
            return "{broken json 064"
        return original_read_text(self, *args, **kwargs)

    caplog.clear()
    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", flaky_read_text)
        with caplog.at_level(logging.WARNING, logger="pam.annual_report.runner"):
            _recover(app)

    assert attempted["state"] is True
    assert _pending_rows(app) == [(pending_key, raw)]
    assert _messages(app, sid) == []
    assert _attached_cards(app, sid) == []
    assert app.db.kv_get(receipt_key) is None
    warnings = [r for r in caplog.records if r.name == "pam.annual_report.runner"
                and r.levelno == logging.WARNING]
    assert any(pending_key in r.getMessage() for r in warnings)

    _recover(app)
    _recover(app)
    msgs = _messages(app, sid)
    cards = _attached_cards(app, sid)
    assert len(msgs) == 1 and len(cards) == 1
    assert cards[0]["message_id"] == msgs[0]["message_id"]
    assert app.db.kv_get(receipt_key) == msgs[0]["message_id"]
    assert _pending_rows(app) == []
