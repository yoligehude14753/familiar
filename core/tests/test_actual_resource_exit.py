"""06b：退出确认、外围实际占用和执行预算。
运行：UV_OFFLINE=1 uv run pytest tests/test_actual_resource_exit.py -q。
只用假节点、事件和本地测试库，不连接业务服务。
"""
import asyncio
import threading

import pytest

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.jobs import pools, pipeline
from pam.jobs.run_clock import CLOCK, waiting_approval, waiting_resource
from pam.model import kind_call
from pam.model.llm_kinds import KindCfg, Params
from pam.phone import phone_use
from pam.runtime import procinfo
from pam.tasking.tasks import _within_run
from pam.voice.stream_asr import Busy, StreamASR
from test_voice_server import FakeEngine, stage_fake_model, tone
from conftest import mk


@pytest.mark.parametrize("owner", ["kind", "task", "pipeline"])
async def test_execution_timeout_excludes_queue_and_human_wait(app, monkeypatch, owner):
    # 排队 + 等人共 0.6 s，远大于 0.2 s 的执行上限：不停表就一定超时；上限留出建工作流等固定开销的余量，负载高时也不误报
    async def work(*a, **kw):
        assert CLOCK.get() is not None
        with waiting_resource():
            await asyncio.sleep(0.3)
        with waiting_approval():
            await asyncio.sleep(0.3)
        return {"ok": True}

    if owner == "kind":
        out = await kind_call.with_timeout(KindCfg(params=Params(timeout_s=0.2)), work())
    elif owner == "task":
        out = await _within_run(work(), 0.2)
    else:
        monkeypatch.setattr(pipeline, "pipeline_limits", lambda app: (0.2, 0.2))
        monkeypatch.setattr(pipeline.Workflow, "_model", work)
        wf = pipeline.Workflow(app, "test")
        out = await wf.model("one", role="memory_writer", task="x", schema={})
        wf.end("ok")
    assert out == {"ok": True}


async def test_pipeline_timeout_keeps_run_until_owner_cleanup(app, monkeypatch):
    monkeypatch.setattr(pipeline, "pipeline_limits", lambda app: (1, 1))
    entered, finish = asyncio.Event(), asyncio.Event()
    holder = []

    async def worker():
        wf = pipeline.Workflow(app, "test")
        holder.append(wf)
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            await finish.wait()

    job = asyncio.create_task(worker())
    await entered.wait()
    wf = holder[0]
    wf.clock.t0 -= 10
    assert pipeline.reap_overdue(app) == 1
    await asyncio.sleep(0)
    assert wf.run_id in pipeline.ACTIVE and not job.done()
    assert app.db.one("SELECT status FROM workflow_runs WHERE run_id=?", (wf.run_id,))["status"] == "running"
    finish.set()
    await asyncio.gather(job, return_exceptions=True)
    assert wf.run_id not in pipeline.ACTIVE


async def test_summary_capacity_change_keeps_existing_holders_and_separate_pools(app, monkeypatch):
    s = app.ingest_summarizer
    monkeypatch.setattr(s, "concurrency", lambda: 2)
    sem = s.semaphore()
    await sem.acquire()
    assert pools.used_summarize(app) == 1 and pools.used_images(app) == 0
    monkeypatch.setattr(s, "concurrency", lambda: 1)
    assert s.semaphore() is sem
    entered = asyncio.Event()

    async def next_one():
        async with s.semaphore():
            entered.set()

    job = asyncio.create_task(next_one())
    await asyncio.sleep(0)
    assert not entered.is_set()
    async with s.image_semaphore():
        assert pools.used_images(app) == 1 and pools.used_summarize(app) == 1
    sem.release()
    await job
    assert pools.used_summarize(app) == pools.used_images(app) == 0


@pytest.mark.parametrize("finish_input", [False, True])
async def test_asr_holds_session_through_decode_and_finish(app, finish_input):
    entered, release = threading.Event(), threading.Event()

    class Engine(FakeEngine):
        def accept(self, *a):
            if not finish_input:
                entered.set()
                assert release.wait(3)
            return super().accept(*a)

        def finish(self, st):
            if finish_input:
                entered.set()
                assert release.wait(3)
            return super().finish(st)

    app.modules.set("voice_input", True)
    stage_fake_model(app.cfg.data_dir)
    svc = mk(app, StreamASR, engine_factory=Engine, installed=lambda: True)

    async def send(frame):
        pass

    session = svc.open("one", 16000, send)
    session.push(tone(100))
    result = asyncio.create_task(session.finish()) if finish_input else None
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        session.close()
        assert svc.sessions["one"] is session and session.st is not None
        with pytest.raises(Busy):
            svc.open("one", 16000, send)
    finally:
        release.set()
    await session.job
    if result:
        assert await result == "喵。"
    assert not svc.sessions and session.st is None


async def test_phone_finish_waits_for_both_node_and_local_exit(app, monkeypatch):
    run = phone_use.Run(token="06b", run_id="prun_06b", node_id="phone", goal="x", ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    phone_use.RUNS[run.token] = run
    run.remote_pending = True
    run.job = asyncio.get_running_loop().create_future()
    center = phone_use._center(app, run.node_id)
    center.tasks.append(run)
    monkeypatch.setattr(phone_use.phone_card, "push", lambda *a: None)
    assert not phone_use.finish(app, run, "stop", seal=True)
    assert run in center.tasks and run.stopping and not run.terminal
    run.remote_pending = False
    assert not phone_use.finish(app, run, "stop", seal=True)
    assert run in center.tasks
    run.job.set_result(None)
    await asyncio.sleep(0)
    assert run.terminal and run not in center.tasks


def test_owner_stop_false_keeps_runtime_registration(app, monkeypatch):
    env = app.runtime_env
    rid = env.registry.register("cmd", "exec", [{"pid": 999999, "role": "cmd", "start": 1.0}], owner="job")
    monkeypatch.setattr(procinfo, "start_of", lambda pid: 1.0)
    monkeypatch.setattr(procinfo, "same_start", lambda a, b: True)
    monkeypatch.setattr("pam.runtime.env.oscompat.stop_trees", lambda *a, **k: False)
    env.registry.set_state(rid, "stopping")
    env._stop_owned([env.registry.get(rid)], "cancelled")
    assert env.registry.get(rid)["state"] == "stopping"


async def test_cancelled_exit_waiter_does_not_release_runtime(app):
    env = app.runtime_env
    rid = env.registry.register("cmd", "exec", [], owner="job")
    waiter = asyncio.get_running_loop().create_future()
    app.procs._rt_release_on({"rt_id": rid}, waiter)
    waiter.cancel()
    await asyncio.sleep(0)
    assert env.registry.get(rid) is not None


async def test_subagent_display_counts_cancelled_but_still_exiting(app):
    job = asyncio.create_task(asyncio.Event().wait())
    app.subagents.tasks["exiting"] = job
    assert pools.used_subagent(app) == 1
    job.cancel()
    await asyncio.gather(job, return_exceptions=True)
    assert pools.used_subagent(app) == 0


async def test_display_stop_requires_process_tree_exit(monkeypatch):
    from pam.browser import runtime

    display = runtime.Display(0)
    proc = object()
    display.procs.append(proc)
    runtime._slots.add(0)

    async def stop(proc, grace_s=3):
        return False

    monkeypatch.setattr("pam.guard.subproc.stop", stop)
    try:
        with pytest.raises(RuntimeError, match="尚未确认退出"):
            await display.stop()
        assert display.procs == [proc] and 0 in runtime._slots
    finally:
        runtime._slots.discard(0)


async def test_phone_cancel_ack_alone_does_not_release(app, monkeypatch):
    run = phone_use.Run(token="ack", run_id="prun_ack", node_id="phone", goal="x", ctx=ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), message_id=None, params={})
    run.remote_pending = True
    run.stopping = 1
    run.job = asyncio.get_running_loop().create_future()
    phone_use.RUNS[run.token] = run
    center = phone_use._center(app, run.node_id)
    center.tasks.append(run)
    stopped = False

    async def invoke(*a, **kw):
        return {"ok": True, "result": {"cancelled": True, "stopped": stopped}}

    monkeypatch.setattr(app.nodes, "invoke", invoke)
    await phone_use._cancel_on_phone(app, run.node_id, run.run_id)
    assert run.remote_pending and run in center.tasks and not run.job.done()
    stopped = True
    monkeypatch.setattr(phone_use, "CONFIRMED_GRACE_S", 0)
    await phone_use._cancel_on_phone(app, run.node_id, run.run_id)
    await asyncio.wait([run.job], timeout=5)
    assert not run.remote_pending and run.terminal and run not in center.tasks
