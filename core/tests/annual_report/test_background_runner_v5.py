# 年报独立后台专用链路 + scan_cache 并发防误隔离 定向回归单测。
from __future__ import annotations

import asyncio
import multiprocessing
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from pam.annual_report import rpc, runner, scan_cache
from pam.annual_report.types import Session, Usage
from pam.jobs import bg as jobs_bg
from pam.tools import annual_report as tool_mod


def _sample_session(sid: str = "s1") -> Session:
    s = Session(source="claude", agent="claude", session_id=sid, path="/tmp/a.jsonl",
                started_at=1_785_000_000.0, ended_at=1_785_000_100.0, cwd="/work/app",
                project="app", model="gpt-6", human=True, turns=1, user_texts=["hello"])
    s.push_slice(Usage(input=100, output=50), model="gpt-6")
    return s


def _mp_cache_worker(args: tuple[str, str, int]) -> int:
    db_str, src_str, idx = args
    db = Path(db_str)
    src = Path(src_str)
    for k in range(15):
        s = _sample_session(f"w{idx}-{k}")
        scan_cache.store(db, source_id="claude", path=src, year=2026, sessions=[s])
        scan_cache.load(db, source_id="claude", path=src, year=2026)
    return idx


def test_scan_cache_lock_never_quarantines_and_multiprocess_is_clean(tmp_path):
    """并发锁冲突绝不把有效缓存改名成 .corrupt-*；多进程并发写读后缓存完整无隔离文件。"""
    db = scan_cache.cache_path(tmp_path / "data")
    src = tmp_path / "src.jsonl"
    src.write_text("{}\n", encoding="utf-8")
    assert scan_cache.prepare_cache(db)
    scan_cache.store(db, source_id="claude", path=src, year=2026, sessions=[_sample_session("seed")])

    # 1. 显式锁冲突：另一条连接持 EXCLUSIVE 写锁期间 _open 不得把 db 隔离成 corrupt-*
    scan_cache._forget(db)
    locker = sqlite3.connect(str(db), isolation_level=None)
    try:
        locker.execute("BEGIN EXCLUSIVE")
        assert scan_cache._is_busy_error(sqlite3.OperationalError("database is locked"))
        assert not scan_cache._is_corrupt_error(sqlite3.OperationalError("database is locked"))
        assert scan_cache._is_corrupt_error(sqlite3.DatabaseError("file is not a database"))
    finally:
        locker.execute("ROLLBACK")
        locker.close()

    # 2. 真实 4 进程并发写读，验证 0 个 .corrupt-* 隔离文件且数据可读
    ctx = multiprocessing.get_context("spawn")
    with ctx.Pool(4) as pool:
        done = pool.map(_mp_cache_worker, [(str(db), str(src), i) for i in range(4)])
    assert sorted(done) == [0, 1, 2, 3]
    corrupts = list(db.parent.glob("scan_cache.sqlite.corrupt-*"))
    assert corrupts == [], f"多进程并发不应产生误隔离文件：{corrupts}"
    loaded = scan_cache.load(db, source_id="claude", path=src, year=2026)
    assert loaded is not None and len(loaded) == 1


class _FakeStore:
    def __init__(self):
        self.posted: list[tuple[str, str, dict]] = []

    def archived(self, sid: str) -> bool:
        return False

    def post_agent_message(self, sid: str, text: str, meta: dict | None = None) -> str:
        mid = f"msg_{len(self.posted) + 1}"
        self.posted.append((sid, text, dict(meta or {})))
        return mid


class _FakePresentations:
    def __init__(self):
        self.cards: dict[str, dict] = {
            "file_1": {"presentation_id": "file_1", "kind": "file", "session_id": None, "message_id": None,
                       "data": {"artifact_id": "art_1"}},
            "wgt_1": {"presentation_id": "wgt_1", "kind": "html_widget", "session_id": None, "message_id": None,
                      "data": {"artifact_id": "art_1", "html": "<html>ok</html>"}},
        }
        self.attached: list[tuple[list[str], str, str]] = []

    def get(self, pid: str) -> dict:
        if pid not in self.cards:
            raise KeyError(pid)
        return self.cards[pid]

    def attach_ids(self, pids: list[str], sid: str, mid: str) -> list[dict]:
        self.attached.append((list(pids), sid, mid))
        for pid in pids:
            if pid in self.cards:
                self.cards[pid]["session_id"] = sid
                self.cards[pid]["message_id"] = mid
        return []


def _fake_chat_app(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        cfg=SimpleNamespace(data_dir=tmp_path / "data", language="zh"),
        session_store=_FakeStore(),
        presentations=_FakePresentations(),
    )


def _fake_ok_result() -> dict:
    return {
        "ok": True,
        "year": 2026,
        "language": "zh",
        "title": "2026 年度总结",
        "artifact_id": "art_1",
        "presentation_id": "file_1",
        "embed_token": "[[card:file_1]]",
        "preview": {"presentation_id": "wgt_1", "embed_token": "[[card:wgt_1]]"},
    }


def test_tool_budget_and_side_effect_flags():
    from pam.base.tool_api import bind
    from pam.tools import unknown as tool_unknown

    t = tool_mod.annual_report_tool()
    assert t.timeout_s == 900.0
    gen = bind(t, "generate")
    usage = bind(t, "usage")
    latest = bind(t, "latest")
    assert gen.timeout_s == 900.0 and usage.timeout_s == 900.0
    assert tool_unknown.outward(gen) is True, "generate 超时不能再提示模型自动重发"
    assert tool_unknown.outward(usage) is False
    assert tool_unknown.outward(latest) is False


def test_runner_fast_inline_delivers_once_without_duplicate_push(tmp_path, monkeypatch):
    app = _fake_chat_app(tmp_path)
    bg = jobs_bg.Bg(None)
    monkeypatch.setattr(jobs_bg, "_current", bg, raising=False)
    monkeypatch.setattr(runner, "_JOBS", {})
    calls: list[dict] = []
    events = []
    app.bus = SimpleNamespace(emit=lambda name, payload: events.append((name, payload)))

    def fast_generate(app_, **kw):
        calls.append(kw)
        return _fake_ok_result()

    monkeypatch.setattr(rpc, "generate", fast_generate)
    ctx = SimpleNamespace(session_id="ses_fast", turn={})

    async def scenario():
        res = await tool_mod.annual_generate(app, ctx, {})
        await asyncio.sleep(0.05)
        return res

    res = asyncio.run(scenario())
    assert len(calls) == 1
    assert res["ok"] is True and res["presentation_id"] == "wgt_1"
    assert ctx.turn.get("attach_ids") == ["wgt_1"]
    assert app.session_store.posted == [], "20s 内当场出卡的会话不应再收到重复后台推送"
    assert not [payload for name, payload in events if name == runner.TASKS_UPDATED
                and payload.get("kind") == "annual_report"], "未转后台的年报不应写入后台任务刷新事件"
    assert runner._JOBS == {}


def test_runner_slow_detaches_to_background_dedups_and_pushes_card(tmp_path, monkeypatch):
    app = _fake_chat_app(tmp_path)
    bg = jobs_bg.Bg(None)
    monkeypatch.setattr(jobs_bg, "_current", bg, raising=False)
    monkeypatch.setattr(runner, "_JOBS", {})
    monkeypatch.setattr(runner, "INLINE_WAIT_S", 0.05)
    started = threading.Event()
    release = threading.Event()
    calls = 0

    def slow_generate(app_, **kw):
        nonlocal calls
        calls += 1
        cb = rpc._PROGRESS_CB.get()
        if cb:
            cb("解析 2/4 批（8000 条 Session）")
        started.set()
        release.wait(10)
        return _fake_ok_result()

    monkeypatch.setattr(rpc, "generate", slow_generate)
    fixed_now = datetime(2026, 12, 31, 12, 0, 0)
    monkeypatch.setattr(tool_mod.clock, "now_local", lambda *a, **k: fixed_now)
    ctx1 = SimpleNamespace(session_id="ses_slow", turn={})
    ctx2 = SimpleNamespace(session_id="ses_slow", turn={})

    async def scenario():
        first = await tool_mod.annual_generate(app, ctx1, {"force": True})
        assert first["ok"] is True and first["background"] is True and first["status"] == "running"
        assert first["already_running"] is False
        assert "解析 2/4 批" in first["progress"]

        # 第二次在后台仍跑时再调：必须单飞复用、绝不重扫
        second = await tool_mod.annual_generate(app, ctx2, {"force": True})
        assert second["ok"] is True and second["background"] is True and second["already_running"] is True
        assert second["job_id"] == first["job_id"]
        assert calls == 1

        release.set()
        for _ in range(200):
            if app.session_store.posted and runner._JOBS == {}:
                break
            await asyncio.sleep(0.02)

    asyncio.run(scenario())
    assert calls == 1
    assert len(app.session_store.posted) == 1
    sid, text, meta = app.session_store.posted[0]
    assert sid == "ses_slow" and "2026 年度总结" in text and meta["source"] == "reply"
    assert app.presentations.attached == [(["wgt_1"], "ses_slow", "msg_1")]
    assert runner._JOBS == {}


def test_runner_integrates_with_delegated_bar_view_and_stop(tmp_path, monkeypatch, app):
    """转后台后立即出现在「交办的事」任务条，支持 chat.delegated.view 看进度，并支持 runs.stop 单停且不再推卡。"""
    from pam.jobs import delegated

    db = app.db

    class _FakeBus:
        def __init__(self):
            self.events: list[tuple[str, dict]] = []

        def emit(self, name: str, payload: dict) -> None:
            self.events.append((name, payload))

    class _FakeAgent:
        def __init__(self):
            self.emitted: list[str] = []

        def emit_status(self, sid: str) -> None:
            self.emitted.append(sid)

    app = _fake_chat_app(tmp_path)
    app.db = db
    app.bus = _FakeBus()
    app.agent = _FakeAgent()
    bg = jobs_bg.Bg(None)
    monkeypatch.setattr(jobs_bg, "_current", bg, raising=False)
    monkeypatch.setattr(runner, "_JOBS", {})
    monkeypatch.setattr(runner, "_JOB_TASKS", {})
    monkeypatch.setattr(runner, "_RECENT_JOBS", {})
    monkeypatch.setattr(runner, "INLINE_WAIT_S", 0.05)
    runner.register_callbacks()
    release = threading.Event()

    def slow_generate(app_, **kw):
        cb = rpc._PROGRESS_CB.get()
        if cb:
            cb("正在扫描 claude_code（3/10）")
        release.wait(10)
        return _fake_ok_result()

    monkeypatch.setattr(rpc, "generate", slow_generate)
    ctx = SimpleNamespace(session_id="ses_dlg", turn={})

    async def scenario():
        first = await tool_mod.annual_generate(app, ctx, {})
        assert first["background"] is True
        job_id = first["job_id"]

        # 1. 出现在原生「交办的事」列表里（仅订阅会话可见）
        rows = delegated.items(app, "ses_dlg")
        assert len(rows) == 1
        assert rows[0]["kind"] == "annual_report"
        assert rows[0]["key"] == job_id
        assert rows[0]["state"] == "running"
        assert "正在扫描 claude_code" in rows[0]["title"]
        assert rows[0]["started_at"] and rows[0]["started_at"] > 1_000_000_000_000
        assert delegated.items(app, "other_ses") == []
        assert "ses_dlg" in app.agent.emitted

        # 2. 只读详情返回实时阶段与日志
        view = runner.delegated_view(job_id)
        assert view is not None and view["kind"] == "annual_report" and view["status"] == "running"
        assert "正在扫描 claude_code" in view["output"]

        # 3. 用户点聊天停止键（stop_with_turn）不连带杀掉年报任务
        assert delegated.stop_with_turn(app, "ses_dlg") == []
        assert len(delegated.items(app, "ses_dlg")) == 1

        # 4. 在任务条点「停止」（delegated.stop）：立即消失且不推失败卡
        res = await delegated.stop(app, "annual_report", job_id)
        assert res["status"] == "cancelled"
        assert delegated.items(app, "ses_dlg") == []
        stopped_view = runner.delegated_view(job_id)
        assert stopped_view is not None and stopped_view["status"] == "cancelled"

        release.set()
        await asyncio.sleep(0.05)

    asyncio.run(scenario())
    assert app.session_store.posted == [], "用户主动停止后不应再推送结果或失败卡"
    assert runner._JOBS == {}


def _iso_ok_result(app: SimpleNamespace, idx: int, language: str) -> dict:
    title = "2026 Year in Review" if language == "en" else "2026 年度总结"
    file_pid = f"file_iso_{idx}"
    wgt_pid = f"wgt_iso_{idx}"
    aid = f"art_iso_{idx}"
    app.presentations.cards[file_pid] = {
        "presentation_id": file_pid, "kind": "file", "session_id": None, "message_id": None,
        "data": {"artifact_id": aid},
    }
    app.presentations.cards[wgt_pid] = {
        "presentation_id": wgt_pid, "kind": "html_widget", "session_id": None, "message_id": None,
        "data": {"artifact_id": aid, "html": "<html>ok</html>"},
    }
    return {
        "ok": True,
        "year": 2026,
        "language": language,
        "title": title,
        "artifact_id": aid,
        "presentation_id": file_pid,
        "embed_token": f"[[card:{file_pid}]]",
        "preview": {"presentation_id": wgt_pid, "embed_token": f"[[card:{wgt_pid}]]"},
    }


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ({"language": "zh"}, {"language": "en"}),
        ({"language": "zh", "force": False}, {"language": "zh", "force": True}),
        (
            {"language": "zh", "exclude": {"session_id": "s1", "user_mid": "m1", "captured_at": 10.0}},
            {"language": "zh", "exclude": {"session_id": "s1", "user_mid": "m1", "captured_at": 11.0}},
        ),
        (
            {"language": "zh", "exclude": {"session_id": "s1", "user_mid": "m1", "captured_at": 10.0}},
            {"language": "zh", "exclude": {"session_id": "s1", "user_mid": "m2", "captured_at": 10.0}},
        ),
    ],
    ids=["lang", "force", "exclude_captured_at", "exclude_user_mid"],
)
def test_runner_job_key_distinguishes_lang_force_and_exclude(tmp_path, monkeypatch, first, second):
    app = _fake_chat_app(tmp_path)
    bg = jobs_bg.Bg(None)
    monkeypatch.setattr(jobs_bg, "_current", bg, raising=False)
    monkeypatch.setattr(runner, "_JOBS", {})
    monkeypatch.setattr(runner, "_JOB_TASKS", {})
    monkeypatch.setattr(runner, "_RECENT_JOBS", {})
    monkeypatch.setattr(runner, "INLINE_WAIT_S", 0)
    release = threading.Event()
    lock = threading.Lock()
    calls: list[dict] = []

    def blocked_generate(app_, **kw):
        with lock:
            calls.append(dict(kw))
        release.wait(10)
        return {"ok": False, "error": "blocked"}

    monkeypatch.setattr(rpc, "generate", blocked_generate)
    ctx = SimpleNamespace(session_id="ses_key", turn={})

    async def scenario():
        try:
            r1 = await runner.run_generate(
                app, ctx, force=bool(first.get("force", False)),
                language=first.get("language"), exclude=first.get("exclude"))
            r2 = await runner.run_generate(
                app, ctx, force=bool(second.get("force", False)),
                language=second.get("language"), exclude=second.get("exclude"))
            assert r1[0] is False and r2[0] is False
            assert r1[1]["job_id"] != r2[1]["job_id"]
            for _ in range(100):
                if len(calls) == 2:
                    break
                await asyncio.sleep(0.01)
            assert len(calls) == 2
        finally:
            release.set()
            for _ in range(200):
                if runner._JOBS == {} and runner._JOB_TASKS == {}:
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.02)

    asyncio.run(scenario())


def test_runner_reordered_exclude_dict_reuses_single_job(tmp_path, monkeypatch):
    app = _fake_chat_app(tmp_path)
    bg = jobs_bg.Bg(None)
    monkeypatch.setattr(jobs_bg, "_current", bg, raising=False)
    monkeypatch.setattr(runner, "_JOBS", {})
    monkeypatch.setattr(runner, "_JOB_TASKS", {})
    monkeypatch.setattr(runner, "_RECENT_JOBS", {})
    monkeypatch.setattr(runner, "INLINE_WAIT_S", 0)
    release = threading.Event()
    lock = threading.Lock()
    calls: list[dict] = []

    def blocked_generate(app_, **kw):
        with lock:
            calls.append(dict(kw))
        release.wait(10)
        return {"ok": False, "error": "blocked"}

    monkeypatch.setattr(rpc, "generate", blocked_generate)
    ctx = SimpleNamespace(session_id="ses_same", turn={})
    ex1 = {"session_id": "s1", "user_mid": "m1", "captured_at": 123.0}
    ex2 = {"captured_at": 123.0, "session_id": "s1", "user_mid": "m1"}

    async def scenario():
        try:
            first = await runner.run_generate(app, ctx, force=True, language="en", exclude=ex1)
            second = await runner.run_generate(app, ctx, force=True, language="en", exclude=ex2)
            assert first[0] is False and second[0] is False
            assert first[1]["job_id"] == second[1]["job_id"]
            assert second[1]["already_running"] is True
            for _ in range(100):
                if calls:
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.02)
            assert len(calls) == 1
            assert len(runner._JOBS) == 1
            key = next(iter(runner._JOBS))
            assert len(key) == 7
            assert key[0] == rpc._data_dir_key(app)
            assert key[2] == "en" and key[3] is True
        finally:
            release.set()
            for _ in range(200):
                if runner._JOBS == {} and runner._JOB_TASKS == {}:
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.02)

    asyncio.run(scenario())


def test_runner_passes_resolved_lang_and_frozen_exclude_to_job(tmp_path, monkeypatch):
    app = _fake_chat_app(tmp_path)
    app.cfg.language = "en"
    bg = jobs_bg.Bg(None)
    monkeypatch.setattr(jobs_bg, "_current", bg, raising=False)
    monkeypatch.setattr(runner, "_JOBS", {})
    monkeypatch.setattr(runner, "_JOB_TASKS", {})
    monkeypatch.setattr(runner, "_RECENT_JOBS", {})
    monkeypatch.setattr(runner, "INLINE_WAIT_S", 0)
    release = threading.Event()
    lock = threading.Lock()
    calls: list[dict] = []

    def blocked_generate(app_, **kw):
        with lock:
            calls.append({
                "language": kw.get("language"),
                "exclude": rpc._clone_value(kw.get("exclude")),
            })
        release.wait(10)
        return {"ok": False, "error": "blocked"}

    monkeypatch.setattr(rpc, "generate", blocked_generate)
    boundary = {"session_id": "s1", "user_mid": "m1", "captured_at": 123.0}
    ctx = SimpleNamespace(session_id="ses_freeze", turn={})

    async def scenario():
        try:
            inline, payload = await runner.run_generate(
                app, ctx, force=False, language=None, exclude=boundary)
            boundary["user_mid"] = "mutated"
            boundary["captured_at"] = 999.0
            for _ in range(100):
                if calls:
                    break
                await asyncio.sleep(0.01)
            assert inline is False and payload["background"] is True
            assert len(calls) == 1
            assert calls[0]["language"] == "en"
            assert calls[0]["exclude"] == {"session_id": "s1", "user_mid": "m1", "captured_at": 123.0}
        finally:
            release.set()
            for _ in range(200):
                if runner._JOBS == {} and runner._JOB_TASKS == {}:
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.02)

    asyncio.run(scenario())


def test_runner_background_push_isolated_per_session(tmp_path, monkeypatch):
    app = _fake_chat_app(tmp_path)
    bg = jobs_bg.Bg(None)
    monkeypatch.setattr(jobs_bg, "_current", bg, raising=False)
    monkeypatch.setattr(runner, "_JOBS", {})
    monkeypatch.setattr(runner, "_JOB_TASKS", {})
    monkeypatch.setattr(runner, "_RECENT_JOBS", {})
    monkeypatch.setattr(runner, "INLINE_WAIT_S", 0)
    release = threading.Event()
    lock = threading.Lock()
    calls: list[dict] = []

    def blocked_generate(app_, *, force=False, language=None, exclude=None):
        with lock:
            idx = len(calls)
            calls.append({"force": force, "language": language, "exclude": rpc._clone_value(exclude)})
        release.wait(10)
        return _iso_ok_result(app_, idx, language or "zh")

    monkeypatch.setattr(rpc, "generate", blocked_generate)
    ctx_zh = SimpleNamespace(session_id="ses_zh", turn={})
    ctx_en = SimpleNamespace(session_id="ses_en", turn={})
    ex_zh = {"session_id": "ses_zh", "user_mid": "m1", "captured_at": 10.0}
    ex_en = {"session_id": "ses_en", "user_mid": "m2", "captured_at": 10.0}

    async def scenario():
        first = await runner.run_generate(app, ctx_zh, force=False, language="zh", exclude=ex_zh)
        second = await runner.run_generate(app, ctx_en, force=False, language="en", exclude=ex_en)
        try:
            assert first[0] is False and second[0] is False
            assert first[1]["job_id"] != second[1]["job_id"]
            for _ in range(100):
                if len(calls) == 2:
                    break
                await asyncio.sleep(0.01)
            assert len(calls) == 2
            release.set()
            for _ in range(300):
                if len(app.session_store.posted) == 2 and runner._JOBS == {}:
                    break
                await asyncio.sleep(0.01)
            posts = {sid: text for sid, text, _meta in app.session_store.posted}
            assert set(posts) == {"ses_zh", "ses_en"}
            assert "2026 年度总结" in posts["ses_zh"]
            assert "Year in Review" in posts["ses_en"]
            assert {sid for _pids, sid, _mid in app.presentations.attached} == {"ses_zh", "ses_en"}
        finally:
            release.set()
            for _ in range(300):
                if runner._JOBS == {} and runner._JOB_TASKS == {}:
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.1)

    asyncio.run(scenario())
