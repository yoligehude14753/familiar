# 验证年报大文件分批、乱序完成和主聊天后台交付的最终状态。
# 在 core 下运行 .venv/bin/python -m pytest -p no:cacheprovider -q tests/test_annual_report_realmac.py
# 使用临时盘与 App 测试库，无需用户目录或模型服务。
from __future__ import annotations

import asyncio
import io
import json
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_first_screen import rpc as chat_rpc, turn_done
from test_profile_seed import point_at

from pam.agent_ingest.sources import BY_ID
from pam.annual_report import census, rpc, runner
from pam.annual_report.parsers import claude, common
from pam.annual_report.pricing import PriceBook
from pam.jobs import delegated
from pam.turn.turn_registry import TurnRegistry


def test_large_archives_are_isolated_without_changing_order(tmp_path):
    files = []
    for i, size in enumerate([1, 231_021_891, 205_719_036, 40 << 20, 40 << 20] + [0] * 1100):
        path = tmp_path / f"rollout-{i}.jsonl.zst"
        with path.open("wb") as f:
            f.truncate(size)
        files.append((BY_ID["codex"], path))
    jobs = census._chunks(files, 4, 2026, "Asia/Shanghai")
    assert [p for _, paths, *_ in jobs for p in paths] == [str(p) for _, p in files]
    sizes = {str(p): p.stat().st_size for _, p in files}
    for _, paths, *_ in jobs:
        assert 0 < len(paths) <= census.CHUNK_MAX_FILES
        assert len(paths) == 1 or sum(sizes[p] for p in paths) <= census.CHUNK_MAX_BYTES


def test_archive_split_keeps_records_after_oversize_and_at_eof(monkeypatch):
    monkeypatch.setattr(common, "_CHUNK", 5)
    stream = io.BytesIO(b"12345678\n" + b"x" * 77 + b"\nnext\r\nlast")
    with common.capture_parse_errors() as errors:
        assert list(common._split_lines(stream.read, 8)) == [(1, b"12345678"), (3, b"next"), (4, b"last")]
    assert errors["failed"]


def test_claude_mixed_content_preserves_outer_user_role(tmp_path):
    path = tmp_path / "claude.jsonl"
    path.write_text(json.dumps({"timestamp": "2026-04-02T12:00:00Z", "role": "user",
                                "message": {"id": "u1", "content": [
                                    {"type": "tool_result", "content": "x" * 100000},
                                    {"type": "text", "text": "帮我看最近几个月的活动"}]}}))
    [row] = claude.parse(BY_ID["claude"], path, year=2026)
    assert row.turns == 1 and row.user_texts == ["帮我看最近几个月的活动"]


def test_slow_head_does_not_stall_workers_or_reorder_results(tmp_path, monkeypatch):
    # 首批用时 14 秒，期间每两秒均有别的批次返回，无进展预算只有 5 秒。
    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(census, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(census, "BATCH_TIMEOUT_S", 5)
    files = [(BY_ID["claude"], tmp_path / str(i)) for i in range(12)]
    inflight = {}
    released = []

    def submit(fn, job):
        fut = Future()
        inflight[fut] = int(Path(job[1][0]).name)
        return fut

    def finish(pending, *, timeout, return_when):
        assert len(pending) <= 3
        clock.now += 2
        fut = (max if clock.now < 14 else min)(pending, key=inflight.get)
        idx = inflight.pop(fut)
        released.append(idx)
        fut.set_result(([idx], {"miss": 1}))
        return {fut}, set()

    pool = SimpleNamespace(submit=submit, shutdown=lambda **kwargs: None)
    monkeypatch.setattr(census, "ProcessPoolExecutor", lambda **kwargs: pool)
    monkeypatch.setattr(census, "_wait_futures", finish)
    stats = {}
    rows = census._parse_batches(files, year=2026, tz_name="UTC", workers=3, progress=None,
                                 cache=None, cache_stats=stats)
    assert released[:7] == [2, 3, 4, 5, 6, 7, 0]
    assert rows == list(range(12)) and stats == {"miss": 12}


def test_wait_for_exact_origin_when_another_turn_enters(monkeypatch):
    turns = TurnRegistry()
    monkeypatch.setattr(turns, "limit", lambda sid: 2)
    app = SimpleNamespace(agent=SimpleNamespace(turns=turns))
    origin = turns.claim("main", "annual")
    other = turns.claim("main", "other")
    assert turns.holder("main") == other
    assert runner._origin_turn_active(app, "main", origin.turn_id)
    turns.finish(origin, "done")
    assert not runner._origin_turn_active(app, "main", origin.turn_id)
    assert turns.busy("main")


def test_family_match_once_per_price_book_without_reusing_tier(monkeypatch):
    book = PriceBook({"models": {"gpt-5.6": {"input": 4, "output": 12}}})
    matches = []
    match = book._match_family

    def counted(model):
        matches.append(model)
        return match(model)

    monkeypatch.setattr(book, "_match_family", counted)
    assert book.priced("gpt-8.1").input == 4
    assert book.priced("gpt-8.1", service_tier="priority").input == 8
    assert matches == ["gpt-8.1"]
    other = PriceBook({"models": {"gpt-5.6": {"input": 6, "output": 12}}})
    assert other.priced("gpt-8.1").input == 6


@pytest.mark.parametrize("outcome", ["scan_error", "success", "cancel"])
async def test_main_annual_handoff_closes_after_delivery(app, tmp_path, monkeypatch, outcome):
    point_at(monkeypatch, tmp_path, "open")
    monkeypatch.setattr(app.first_screen, "doing", lambda background: None)
    monkeypatch.setattr(runner, "INLINE_WAIT_S", 0)
    for key in ("_JOBS", "_JOB_TASKS", "_RECENT_JOBS"):
        monkeypatch.setattr(runner, key, {})
    app.cfg.language = "zh"
    gate = asyncio.Event()
    generate = rpc._generation_thread

    def scan_timeout(**kwargs):
        raise TimeoutError("census batch timeout after 180.0s")

    async def gated(token, fn, *, idle_s, progress_cb, stage_cb):
        await gate.wait()
        if outcome == "success":
            aid = app.artifacts.create("年度总结", "<html>2026</html>", kind="html")["artifact_id"]
            card = app.presentations.create("file", {"artifact_id": aid, "title": "年度总结"}, None)
            return {"ok": True, "artifact_id": aid, "presentation_id": card["presentation_id"]}
        return await generate(token, fn, idle_s=idle_s, progress_cb=progress_cb, stage_cb=stage_cb)

    monkeypatch.setattr(census, "scan", scan_timeout)
    monkeypatch.setattr(rpc, "_generation_thread", gated)
    client = chat_rpc(app)
    await client.call("onboarding.complete", {"version": 2})
    starter = next(s for s in (await client.call("home.first_screen", {}))["starters"]
                   if s["kind"] == "annual_report")
    ack = await client.call("chat.stream", {"text": starter["prompt"], "first_screen_id": starter["id"],
                                            "client_message_id": "annual-background-test"})
    sid = ack["session_id"]
    assert sid == "main"
    await turn_done(app, sid)
    [job] = runner._JOBS.values()
    task = runner._JOB_TASKS[job.job_id]
    try:
        assert app.agent.status_of(sid) == {"session_id": sid, "activity": "idle", "background": 1}
        assert app.db.one("SELECT status FROM turns WHERE input_message_id=?", (ack["message_id"],))["status"] == "done"
        if outcome == "cancel":
            assert (await delegated.stop(app, "annual_report", job.job_id))["status"] == "cancelled"
    finally:
        gate.set()
        if outcome == "cancel":
            await asyncio.gather(task, return_exceptions=True)
        else:
            await task

    events = [(r["type"], json.loads(r["payload"])) for r in
              app.db.all("SELECT type, payload FROM events WHERE session_id=? ORDER BY seq", (sid,))]
    [handoff] = [p for kind, p in events if kind == "delta.turn_done" and p.get("origin") == "chat"]
    assert handoff["turn_id"] == ack["message_id"] and handoff["status"] == "done" and not handoff["error"]
    status = [(i, p) for i, (kind, p) in enumerate(events) if kind == "agent.status"]
    last, state = status[-1]
    assert state == app.agent.status_of(sid) == {"session_id": sid, "activity": "idle", "background": 0}
    assert [p["phase"] for kind, p in events if kind == "turn.status"][-1] == "idle"
    assert not app.agent.busy(sid) and not delegated.items(app, sid)
    assert not runner._JOBS and not runner._JOB_TASKS
    assert not app.db.kv_scan(runner.ACCEPTED_PREFIX)
    assert not app.db.one("SELECT 1 FROM turns WHERE session_id=? AND settled_at IS NULL", (sid,))
    replies = [i for i, (kind, p) in enumerate(events) if kind == "delta.turn_done" and p.get("source") == "reply"]
    if outcome == "cancel":
        assert not replies and job.stopped_by
    else:
        assert len(replies) == 1 and replies[0] < last
        msg = app.db.one("SELECT message_id,content FROM messages WHERE session_id=? ORDER BY session_seq DESC LIMIT 1", (sid,))
        if outcome == "scan_error":
            assert msg["content"] == rpc.CENSUS_SCAN_FAILED_NOTE
        else:
            assert len(app.presentations.for_message(msg["message_id"])) == 1
