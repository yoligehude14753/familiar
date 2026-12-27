# 验证年报生成的进度续期、取消、同键重入和宿主模型回收。
# 在 core 下运行 python -m pytest -n0 tests/annual_report/test_annual_deadline.py。
# 使用真实 Bg 和临时数据目录，不访问模型服务或用户记录。
from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from pam.annual_report import census, rpc, runner
from pam.jobs import bg as jobs_bg
from pam.mem import heavy_workers

from .test_background_runner_v5 import _fake_chat_app, _fake_ok_result


async def _wait_for(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0.01)


@pytest.fixture
async def host(tmp_path, monkeypatch):
    bg = jobs_bg.Bg(None)
    monkeypatch.setattr(jobs_bg, "_current", bg)
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "home"))
    for key in ("_JOBS", "_JOB_TASKS", "_RECENT_JOBS"):
        monkeypatch.setattr(runner, key, {})
    monkeypatch.setattr(runner, "INLINE_WAIT_S", 0)
    monkeypatch.setattr(runner, "BG_TIMEOUT_S", 0.25)
    yield _fake_chat_app(tmp_path)
    await _wait_for(lambda: not runner._JOBS and not runner._JOB_TASKS and not bg.count(kind="thread"))


async def _submit(app):
    inline, response = await runner.run_generate(app, SimpleNamespace(session_id="ses_deadline"),
                                                  force=True, language="zh", exclude=None)
    assert not inline
    return response


async def test_deadline_resets_on_advancing_progress_and_pushes_one_card(host, tmp_path, monkeypatch):
    """汇总四批，整体超过空闲上限，连续确认后仍应完成且只推一张卡。"""
    def parse(_job):
        time.sleep(0.1)  # 四次实际解析各自短于 0.25s，总时长 0.4s。
        return [], {}

    def generate(_app, **_kwargs):
        census._parse_batches([(None, tmp_path / str(i)) for i in range(4)], year=2026, tz_name="UTC",
                              workers=1, progress=rpc._PROGRESS_CB.get(), cache=None, cache_stats={})
        return _fake_ok_result()

    monkeypatch.setattr(census, "_parse_chunk", parse)
    monkeypatch.setattr(rpc, "generate", generate)
    job_id = (await _submit(host))["job_id"]
    await _wait_for(lambda: not runner._JOBS and host.session_store.posted)
    assert runner.delegated_view(job_id)["status"] == "done"
    assert len(host.session_store.posted) == 1
    assert host.presentations.attached == [(["wgt_1"], "ses_deadline", "msg_1")]


@pytest.mark.parametrize("mode", ["same_progress", "heartbeat", "silent"])
async def test_repeated_or_heartbeat_progress_does_not_extend_deadline(host, monkeypatch, mode):
    cancelled = threading.Event()

    def generate(_app, **_kwargs):
        token, progress = rpc._REQUEST_TOKEN.get(), rpc._PROGRESS_CB.get()
        for i in range(25):
            if token.cancelled:
                cancelled.set()
                break
            if mode == "same_progress":
                token.advance(0, 1)
                progress("解析 1/4 批")
            elif mode == "heartbeat":
                progress(f"心跳 {i}")
            time.sleep(0.05)
        return _fake_ok_result()  # 故意在取消之后返回成功。

    monkeypatch.setattr(rpc, "generate", generate)
    job_id = (await _submit(host))["job_id"]
    await _wait_for(lambda: not runner._JOBS)
    assert cancelled.is_set()
    assert not host.presentations.attached
    assert all("已经在后台整理好了" not in text for _, text, _ in host.session_store.posted)
    assert runner.delegated_view(job_id)["status"] == "error"


async def test_stopped_same_key_job_never_overlaps_or_pushes_stale_result(host, monkeypatch):
    started, cancelled, release = threading.Event(), threading.Event(), threading.Event()
    calls = []

    def generate(_app, **_kwargs):
        calls.append(1)
        if len(calls) == 1:
            started.set()
            limit = time.monotonic() + 2
            while not rpc._request_cancelled() and time.monotonic() < limit:
                time.sleep(0.01)
            if rpc._request_cancelled():
                cancelled.set()
            assert release.wait(3)
            return {**_fake_ok_result(), "title": "旧结果标记"}
        return _fake_ok_result()

    monkeypatch.setattr(rpc, "generate", generate)
    first = await _submit(host)
    try:
        await _wait_for(started.is_set)
        result = await runner._DelegatedSource().stop(host, first["job_id"], "user")
        assert result["status"] == "cancelled"
        await _wait_for(cancelled.is_set)
        retry = await _submit(host)
        assert not retry["ok"] and retry["status"] == "stopping"
        assert len(calls) == 1 and not host.session_store.posted
    finally:
        release.set()
    await _wait_for(lambda: not runner._JOBS)
    second = await _submit(host)
    assert second["ok"] and second["job_id"] != first["job_id"]
    await _wait_for(lambda: not runner._JOBS and host.session_store.posted)
    assert len(calls) == 2 and len(host.session_store.posted) == 1
    assert "旧结果标记" not in host.session_store.posted[0][1]
    assert host.presentations.attached == [(["wgt_1"], "ses_deadline", "msg_1")]


async def test_cancelled_task_stops_off_loop_model_and_clears_thread_entry(host, monkeypatch):
    started, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(heavy_workers, "off_loop", lambda _app: loop)

    async def slow():
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise

    task = asyncio.create_task(rpc.call_thread(lambda: rpc._run_in_loop(host, slow(), timeout=6),
                                               kind="annual_report", name="annual_report.generate"))
    try:
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(cancelled.wait(), 1)
        await _wait_for(lambda: not jobs_bg.current().count(kind="thread"))
    finally:
        release.set()
