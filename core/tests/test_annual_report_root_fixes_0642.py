"""v0.6.4.2 年报根因修复回归：
1. _PromptText 跨 ProcessPoolExecutor 反序列化保留 event_ids，独立子进程冷扫（含嵌套进程池）不再炸 BrokenProcessPool；
2. 扫描失败文案简洁诚实，不把所有异常硬映射成「采集口径变了，旧数据不能再用」免责长文；
3. runner.run_generate 的 _remote_data_watermark 在工作线程执行，不阻塞主事件循环。
"""
from __future__ import annotations

import asyncio
import json
import pickle
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import pam.annual_report as annual_report_pkg
from pam.annual_report import census as census_mod, rpc, runner
from pam.annual_report.familiar_context import FamiliarContext
from pam.jobs import bg as jobs_bg


def _local_utc(local_iso: str) -> str:
    stamp = datetime.fromisoformat(local_iso).replace(tzinfo=timezone(timedelta(hours=8)))
    return stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _write_claude_session(home: Path, idx: int, text: str) -> Path:
    sid = f"cold-sess-{idx:02d}"
    cwd = f"/work/project-{idx % 3}"
    day = f"2026-06-{(idx % 20) + 1:02d}"
    rows = [
        {
            "type": "user",
            "timestamp": _local_utc(f"{day}T10:00:00"),
            "cwd": cwd,
            "sessionId": sid,
            "entrypoint": "cli",
            "isSidechain": False,
            "message": {"role": "user", "content": text},
        },
        {
            "type": "assistant",
            "timestamp": _local_utc(f"{day}T10:01:00"),
            "cwd": cwd,
            "sessionId": sid,
            "entrypoint": "cli",
            "isSidechain": False,
            "message": {
                "role": "assistant",
                "model": "claude-sonnet-4-6",
                "content": [{"type": "text", "text": "好的，已经处理完。"}],
                "usage": {
                    "input_tokens": 250,
                    "cache_read_input_tokens": 50,
                    "cache_creation_input_tokens": 0,
                    "output_tokens": 80,
                },
            },
        },
    ]
    path = home / ".claude" / "projects" / f"proj-{idx % 3}" / f"{sid}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    return path


def test_prompt_text_pickle_roundtrip_preserves_event_ids():
    original = census_mod._PromptText("把发布前检查清单再核对一遍", {"evt:1", "evt:2"})
    restored = pickle.loads(pickle.dumps(original))
    assert isinstance(restored, census_mod._PromptText)
    assert str(restored) == "把发布前检查清单再核对一遍"
    assert restored.event_ids == {"evt:1", "evt:2"}
    with pytest.raises(TypeError):
        census_mod._PromptText("缺少 event_ids 仍必须报错")


async def test_isolated_cold_census_scan_nested_pool_succeeds_without_broken_pool(tmp_path, monkeypatch):
    """超过 SERIAL_FILE_LIMIT 的真实冷扫经 _run_census_scan 独立子进程 + 内部进程池并行完成，
    不抛 BrokenProcessPool，返回 _PromptText 保留 event_ids，且主事件循环无明显卡顿。"""
    agent_home = tmp_path / "agent-home"
    data_dir = tmp_path / "data-dir"
    agent_home.mkdir()
    data_dir.mkdir()
    # 超过 SERIAL_FILE_LIMIT(8)，确保子进程内部也会启用 spawn ProcessPoolExecutor
    file_count = census_mod.SERIAL_FILE_LIMIT + 2
    for i in range(file_count):
        _write_claude_session(agent_home, i, f"帮我核对第 {i} 个模块的发布检查项")

    monkeypatch.setenv("PAM_AGENT_HOME", str(agent_home))
    monkeypatch.setenv("PAM_HOME", str(data_dir))
    monkeypatch.setenv("PAM_TEST_MODE", "1")
    monkeypatch.setenv("PAM_TEST_NOW", "2026-12-20T12:00:00+08:00")

    loop = asyncio.get_running_loop()
    app = SimpleNamespace(
        bus=SimpleNamespace(_loop=loop),
        cfg=SimpleNamespace(data_dir=data_dir, language="zh"),
    )
    ctx = FamiliarContext()
    scan_kwargs = {"year": 2026, "language": "zh", "ctx": ctx}

    stop = asyncio.Event()
    max_lag = 0.0

    async def monitor():
        nonlocal max_lag
        last = time.monotonic()
        while not stop.is_set():
            await asyncio.sleep(0.01)
            now = time.monotonic()
            max_lag = max(max_lag, now - last - 0.01)
            last = now

    mon = asyncio.create_task(monitor())
    try:
        result = await jobs_bg.current().thread(
            rpc._run_census_scan, app, census_mod, scan_kwargs, ctx,
            kind="annual_report", name="test.isolated_cold_scan",
        )
    finally:
        stop.set()
        await mon

    assert result["sessions"]["total"] == file_count
    assert result["scan"]["cache_hit"] == 0
    assert result["scan"]["cache_miss"] >= file_count
    pool = result.get("prompt_pool") or []
    assert len(pool) >= file_count
    assert all(isinstance(item, census_mod._PromptText) for item in pool)
    assert all(bool(getattr(item, "event_ids", None)) for item in pool)
    assert max_lag < 0.20, f"独立子进程冷扫期间事件循环卡顿 {max_lag * 1000:.1f}ms"


def test_scan_failure_notes_are_concise_and_never_claim_method_changed(tmp_path, monkeypatch):
    from annual_report.test_rpc_v33 import fake_app, install

    for banned in ("采集口径变了", "旧数据不能再用", "印回卡上"):
        assert banned not in rpc.CENSUS_SCAN_FAILED_NOTE
        assert banned not in rpc.CENSUS_RESCAN_FAILED_NOTE
        assert banned not in rpc.CENSUS_REMOTE_READ_FAILED_NOTE
        assert banned not in rpc.CENSUS_SCOPE_CHANGED_NOTE
    for banned_en in ("census method changed", "old rules off the card"):
        assert banned_en not in rpc.CENSUS_SCAN_FAILED_NOTE_EN.lower()
        assert banned_en not in rpc.CENSUS_RESCAN_FAILED_NOTE_EN.lower()

    def boom(**_kw):
        raise RuntimeError("isolated scan failure")

    # 1. 中文首次冷扫失败：说「扫描失败」，不谎称「重扫」或「采集口径变了」
    app_zh = fake_app(tmp_path / "cold-zh")
    app_zh.cfg.language = "zh"
    install(monkeypatch, llm_on=False)
    monkeypatch.setattr(annual_report_pkg.census, "scan", boom)
    cold = rpc.generate(app_zh)
    assert (cold["ok"], cold["reason"]) == (False, "scan")
    assert cold["note"] == rpc.CENSUS_SCAN_FAILED_NOTE
    assert "采集口径变了" not in cold["note"] and "重扫" not in cold["note"]

    # 2. 英文首次冷扫失败：简洁诚实
    app_en = fake_app(tmp_path / "cold-en")
    app_en.cfg.language = "en"
    install(monkeypatch, llm_on=False)
    monkeypatch.setattr(annual_report_pkg.census, "scan", boom)
    cold_en = rpc.generate(app_en)
    assert (cold_en["ok"], cold_en["reason"]) == (False, "scan")
    assert cold_en["note"] == rpc.CENSUS_SCAN_FAILED_NOTE_EN
    assert "census method changed" not in cold_en["note"].lower()


async def test_runner_run_generate_remote_watermark_runs_off_loop(app, monkeypatch):
    loop_tid = threading.get_ident()
    seen_tids: list[int] = []

    def slow_watermark(app_, year):
        seen_tids.append(threading.get_ident())
        time.sleep(0.12)
        return "rem:n=1,u=100.000,r=1,rev=1"

    monkeypatch.setattr(jobs_bg, "_current", app.job_manager.bg, raising=False)
    monkeypatch.setattr(rpc, "_remote_data_watermark", slow_watermark)
    monkeypatch.setattr(
        rpc,
        "generate",
        lambda app_, **kw: {"ok": False, "reason": "scan", "note": rpc.CENSUS_SCAN_FAILED_NOTE},
    )
    monkeypatch.setattr(runner, "INLINE_WAIT_S", 5.0)
    runner._JOBS.clear()
    runner._JOB_TASKS.clear()

    stop = asyncio.Event()
    max_lag = 0.0

    async def monitor():
        nonlocal max_lag
        last = time.monotonic()
        while not stop.is_set():
            await asyncio.sleep(0.005)
            now = time.monotonic()
            max_lag = max(max_lag, now - last - 0.005)
            last = now

    ctx = SimpleNamespace(session_id="main", turn={})
    mon = asyncio.create_task(monitor())
    try:
        await asyncio.sleep(0.02)
        inline, payload = await runner.run_generate(app, ctx, force=False, language="zh", exclude=None)
    finally:
        stop.set()
        await mon
        runner._JOBS.clear()
        runner._JOB_TASKS.clear()

    assert inline is True and payload["ok"] is False
    assert seen_tids, "_remote_data_watermark 未被调用"
    assert all(tid != loop_tid for tid in seen_tids), f"_remote_data_watermark 仍在事件循环线程执行：{seen_tids}"
    assert max_lag < 0.20, f"事件循环被 _remote_data_watermark 阻塞 {max_lag * 1000:.1f}ms"
