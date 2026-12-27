# Regression coverage for three root fixes:
# 1) Nodes.public_nodes() is the single public device projection (no Echo fake node, no removed devices).
# 2) MCPClient.start() owns the startup ready future and stops its runner on timeout / cancellation.
# 3) Feed generation logs expected FeedUnavailable / cancellation cleanly without tracebacks.
from __future__ import annotations

import asyncio
import gc
import logging
import sys

import pytest

from pam.feeds.feed import FeedUnavailable
from pam.runtime import capabilities as cap
from pam.store.db import now
from pam.tools.mcp import mcp_client
from pam.tools.mcp.mcp_client import MCPClient, MCPError


# ---------- P1: single public device projection ----------

async def test_public_nodes_excludes_echo_and_removed_and_keeps_internal_echo(app):
    assert any(n.get("node_id") == "echo" and n.get("platform") == "fake" and n.get("display_name") == "Echo 假节点"
               for n in app.nodes.list())
    app.nodes.register("mac-real", "Real Mac", "macos", [{"name": "exec.run"}])
    app.nodes.register("mac-removed", "Removed Mac", "macos", [{"name": "exec.run"}])
    with app.db.write() as c:
        c.execute("UPDATE devices SET removed_at=? WHERE node_id=?", (now(), "mac-removed"))

    public = app.nodes.public_nodes()
    assert [n["node_id"] for n in public] == ["mac-real"]
    assert "mac-removed" in {n["node_id"] for n in app.nodes.list()}  # node row remains; device boundary removes it
    assert "echo" not in {n["node_id"] for n in public}

    # Internal Echo remains available through list() / invoke().
    assert any(n["node_id"] == "echo" for n in app.nodes.list())
    assert await app.nodes.invoke("echo", "echo", {"text": "ping"}) == {"ok": True, "result": {"text": "ping"}}


def test_quota_panel_devices_and_facts_exclude_echo_fake_node(app):
    async def send(_frame):
        return None

    app.nodes.register("mac-real", "Real Mac", "macos", [{"name": "exec.run"}])
    app.nodes.attach("mac-real", send)

    devices = cap._gather_devices(app)
    assert [d["id"] for d in devices] == ["mac-real"]
    facts = cap.facts_from_app(app, audience="chat", session_id="main")
    snap = cap.supervisor_snapshot(app, session_id="main")
    for d in [*facts.devices, *snap["devices"]]:
        assert d["id"] != "echo" and "Echo" not in d["name"]
    for q in [*facts.quota, *snap["quota"]]:
        assert not (q.get("subject_kind") == "device" and (q.get("id") == "echo" or "Echo" in str(q.get("name") or "")))


# ---------- P2: MCP startup future ownership ----------

async def _mcp_start_kind(client: MCPClient) -> tuple[str, Exception | None]:
    try:
        await asyncio.wait_for(client.start(), timeout=3)
    except MCPError as e:
        return failure_kind_or_other(e), e
    except asyncio.TimeoutError:
        return "outer_timeout", None
    return "ok", None


def failure_kind_or_other(e: MCPError) -> str:
    return str(e.kind or "other")


def _watch_unretrieved(loop: asyncio.AbstractEventLoop):
    errors: list[dict] = []
    old = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, ctx: errors.append(ctx))
    return errors, old


async def test_mcp_start_timeout_retires_ready_without_unretrieved_future(monkeypatch, tmp_path):
    loop = asyncio.get_running_loop()
    errors, old = _watch_unretrieved(loop)
    try:
        monkeypatch.setattr(mcp_client, "FIRST_START_TIMEOUT", 0.05)
        client = MCPClient("hang-timeout", {"transport": "stdio", "command": sys.executable, "timeout": 0.05}, log_dir=tmp_path)

        async def hang(stack):
            await asyncio.sleep(3600)

        monkeypatch.setattr(client, "_open", hang)
        kind, _err = await _mcp_start_kind(client)
        assert kind == "timeout"
        await asyncio.sleep(0.05)
        gc.collect()
        await asyncio.sleep(0)
        assert errors == []
        assert client._runner is not None and client._runner.done()
        assert not client.alive
    finally:
        loop.set_exception_handler(old)


async def test_mcp_start_external_cancellation_stops_runner_without_unretrieved_future(monkeypatch, tmp_path):
    loop = asyncio.get_running_loop()
    errors, old = _watch_unretrieved(loop)
    try:
        client = MCPClient("hang-cancel", {"transport": "stdio", "command": sys.executable, "timeout": 10}, log_dir=tmp_path)

        async def hang(stack):
            await asyncio.sleep(3600)

        monkeypatch.setattr(client, "_open", hang)
        task = asyncio.create_task(client.start())
        await asyncio.sleep(0.05)
        runner = client._runner
        assert runner is not None and not runner.done()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("start() should propagate cancellation")
        stopped_by_start = runner.done()
        if not stopped_by_start:  # ensure cleanup and expose any late ready exception on the old path
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)
        await asyncio.sleep(0.05)
        gc.collect()
        await asyncio.sleep(0)
        assert stopped_by_start
        assert errors == []
        assert not client.alive
    finally:
        loop.set_exception_handler(old)


async def test_mcp_start_genuine_failure_still_raises_without_unretrieved_future():
    loop = asyncio.get_running_loop()
    errors, old = _watch_unretrieved(loop)
    try:
        client = MCPClient("missing-cmd", {"transport": "stdio", "command": "/nonexistent/mcp-server"})
        kind, err = await _mcp_start_kind(client)
        assert isinstance(err, MCPError) and kind == client.error_kind == "command_not_found"
        assert not client.alive
        gc.collect()
        await asyncio.sleep(0)
        assert errors == []
    finally:
        loop.set_exception_handler(old)


# ---------- P3: feed task lifecycle logging ----------

def _feed_traceback_records(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records
            if r.name in ("pam.feed", "pam.jobs")
            and (r.exc_info is not None or "Traceback" in r.getMessage())]


BEYOND_CERT = "这次找到的都是给你写过的，过一会儿再试试。"
LOW_CONFIDENCE = "这次没写出我有把握的内容，过一会儿再试试。"


@pytest.mark.cfg(modules={"feed": True})
async def test_feed_unavailable_logs_info_without_traceback_in_foreground(app, monkeypatch, caplog):
    app.feed.set_prompt("AI 测试")

    async def unavailable(p, kind, trigger, since=None):
        raise FeedUnavailable(BEYOND_CERT)

    monkeypatch.setattr(app.feed, "_generate_one", unavailable)
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(FeedUnavailable) as exc:
            await app.feed.generate(kind="adhoc")
        await asyncio.sleep(0.05)
    assert str(exc.value) == BEYOND_CERT
    assert not _feed_traceback_records(caplog)
    assert not [r for r in caplog.records if "后台任务失败" in r.getMessage()]
    assert any(r.levelno == logging.INFO and BEYOND_CERT in r.getMessage() for r in caplog.records)
    assert not [f for f in app.job_manager.bg.failures if "feed.generate" in f["name"]]


@pytest.mark.cfg(modules={"feed": True})
async def test_feed_unavailable_background_task_has_no_job_failure_traceback(app, monkeypatch, caplog):
    app.feed.set_prompt("AI 测试")

    async def unavailable(p, kind, trigger, since=None):
        raise FeedUnavailable(LOW_CONFIDENCE)

    monkeypatch.setattr(app.feed, "_generate_one", unavailable)
    with caplog.at_level(logging.DEBUG):
        assert app.feed.start(kind="adhoc", trigger="manual") is True
        for _ in range(200):
            if not app.feed.generating():
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
    assert not app.feed.generating()
    assert not _feed_traceback_records(caplog)
    assert not [r for r in caplog.records if "后台任务失败" in r.getMessage()]
    assert any(r.levelno == logging.INFO and LOW_CONFIDENCE in r.getMessage() for r in caplog.records)
    assert not [f for f in app.job_manager.bg.failures if "feed.generate" in f["name"]]


@pytest.mark.cfg(modules={"feed": True})
async def test_feed_cancelled_error_propagates_without_traceback(app, monkeypatch, caplog):
    app.feed.set_prompt("AI 测试")
    entered = asyncio.Event()

    async def hang(p, kind, trigger, since=None):
        entered.set()
        await asyncio.sleep(3600)

    monkeypatch.setattr(app.feed, "_generate_one", hang)
    with caplog.at_level(logging.DEBUG):
        task = asyncio.create_task(app.feed._generate("adhoc", None, "manual"))
        await asyncio.wait_for(entered.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.05)
    assert task.cancelled()
    assert not _feed_traceback_records(caplog)
    assert not [r for r in caplog.records if "后台任务失败" in r.getMessage()]
    assert any(r.levelno == logging.INFO and "cancelled" in r.getMessage() for r in caplog.records)


@pytest.mark.cfg(modules={"feed": True})
async def test_feed_halt_cancellation_has_no_traceback(app, monkeypatch, caplog):
    app.feed.set_prompt("AI 测试")
    entered = asyncio.Event()

    async def hang(p, kind, trigger, since=None):
        entered.set()
        await asyncio.sleep(3600)

    monkeypatch.setattr(app.feed, "_generate_one", hang)
    with caplog.at_level(logging.DEBUG):
        assert app.feed.start(kind="adhoc", trigger="manual") is True
        await asyncio.wait_for(entered.wait(), 2)
        assert app.feed.halt("因功能关闭停止") is True
        outcome = await asyncio.wait_for(asyncio.shield(app.feed._inflight), 2)
        await asyncio.sleep(0.05)
    assert isinstance(outcome, FeedUnavailable)
    assert not app.feed.generating()
    assert not _feed_traceback_records(caplog)
    assert not [r for r in caplog.records if "后台任务失败" in r.getMessage()]
    assert any(r.levelno == logging.INFO and "cancelled" in r.getMessage() for r in caplog.records)


@pytest.mark.cfg(modules={"feed": True})
async def test_feed_unexpected_runtime_error_still_logs_traceback(app, monkeypatch, caplog):
    app.feed.set_prompt("AI 测试")

    async def boom(p, kind, trigger, since=None):
        raise RuntimeError("upstream 502")

    monkeypatch.setattr(app.feed, "_generate_one", boom)
    with caplog.at_level(logging.DEBUG):
        with pytest.raises(FeedUnavailable) as exc:
            await app.feed.generate(kind="adhoc")
        await asyncio.sleep(0.05)
    assert str(exc.value) == "这一期没写完，稍后再试"
    failures = [r for r in caplog.records if r.name == "pam.feed" and "feed generate failed" in r.getMessage()]
    assert failures and failures[0].levelno >= logging.ERROR and failures[0].exc_info is not None
    assert isinstance(failures[0].exc_info[1], RuntimeError)
    assert "upstream 502" in str(failures[0].exc_info[1])
    assert not [r for r in caplog.records if "后台任务失败" in r.getMessage()]
