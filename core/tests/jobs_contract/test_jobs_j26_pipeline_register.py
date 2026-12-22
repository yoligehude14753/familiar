# LLM 任务管理器 · 步 11 契约 J26：整理管线里调模型的步骤登记成 job，纯脚本的不进（docs/design/task-system.md，开关 jobs.pipeline.register / jobs.option.register，默认关）。
#   · 调模型的一步（wf.model）开始前向闸门要一张票、做完还：计入在办总数、总数满了就在这里等；用户点的（manual）按交办计数不排队；
#   · 纯脚本步骤（wf.code）和 trash_purge / ingest-ttl / self_update / media_text 不登记 job、不过这条路；
#   · 已在某个有票的任务名下跑的一步（定时任务的一次运行、摄入批、工单）不另开票；
#   · 录音转文字（media_text）移出管理器（Q6 A）：不开票，仍只受自己的 busy_ahead 管；
#   · 选项补充：每次单独补选项开一张 option_completion 的票（计数、永不排队），模型调用走用户当面档；
#   · 开关关着：以上一个都不发生，管线的镜像行照旧（pipeline_step:<run_id>）。
from __future__ import annotations

from pam.jobs.registry import MIRRORED, NO_DELEGATION, NO_PARENT, NO_SESSION, OWNER_FAMILIAR, SYSTEM_ORIGIN

import asyncio

import pytest
from jobs_contract_helpers import Clock, set_flags, resync

from pam.model import concurrency, model_gate
from pam.turn import option_agent
from pam.ingest import media_text, recognition
from pam.jobs import registry as R
from pam.jobs.pipeline import Workflow, obj

SC = obj({"n": {"type": "integer"}})
ON = {"observe": True, "gate_on_registry": True, "pipeline__register": True, "option__register": True}


@pytest.fixture
def env(app, monkeypatch):
    set_flags(monkeypatch, **ON)
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.compute_share.shared_cap = 2
    clock = Clock()
    g = app.job_manager.gate
    g.clock, g._boot = clock, clock()
    g.tickets.clear()
    g.test_clock, g._swept = clock, float("inf")
    return app


def fill(app, n=8):
    for i in range(n):
        assert app.job_manager.gate.request("loop", f"run{i}", f"run{i}", rank="routine") is True


async def settle(n=3):
    for _ in range(n):
        await asyncio.sleep(0.01)


async def test_j26_a_model_step_holds_one_counted_ticket_and_releases_it(env, fake_llm):
    app = env
    seen: dict = {}

    async def hook(messages):
        seen["tickets"] = {k: t.kind for k, t in app.job_manager.gate.tickets.items()}
        seen["in_flight"] = app.job_manager.gate.in_flight()
        resync(app)
        j = app.job_manager.registry.get("pipeline_step", f"pipe:{wf.run_id}")
        seen["job"] = (j.state, j.counts, ("jobs", 1) in j.claims) if j else None

    fake_llm.hook = hook
    fake_llm.push('{"n": 1}')
    wf = Workflow(app, "memory", trigger="schedule")
    assert await wf.model("s", role="chat", task="t", schema=SC) == {"n": 1}
    assert seen["tickets"] == {f"pipe:{wf.run_id}": "pipeline_step"} and seen["in_flight"] == 1
    assert seen["job"] == (R.RUNNING, True, True)
    assert app.job_manager.gate.tickets == {} and app.job_manager.gate.in_flight() == 0
    resync(app)
    assert app.job_manager.registry.get("pipeline_step", f"pipe:{wf.run_id}") is None     # 做完收口


async def test_j26_a_pure_script_step_takes_no_ticket_and_is_not_a_job(env, fake_llm):
    app = env
    wf = Workflow(app, "memory", trigger="schedule")
    wf.code("read_files", {"n": 3})
    assert app.job_manager.gate.tickets == {}
    resync(app)
    steps = [j for j in app.job_manager.registry.jobs.values() if j.kind == "pipeline_step" and j.key.startswith("pipe:")]
    assert steps == []   # 纯脚本步骤没有模型调用：不记「步骤」那一件（整次运行另有 wf: 一件，不占名额，见 j32）


async def test_j26_the_step_waits_when_the_total_is_full_and_goes_when_a_slot_frees(env, fake_llm):
    app = env
    fill(app)
    fake_llm.push('{"n": 1}')
    wf = Workflow(app, "memory", trigger="schedule")
    job = asyncio.ensure_future(wf.model("s", role="chat", task="t", schema=SC))
    await settle(5)
    assert not job.done() and not fake_llm.calls                   # 总数满：在这里等，还没去问模型
    assert app.job_manager.gate.queued("pipeline_step", f"pipe:{wf.run_id}")
    app.job_manager.gate.release("run0")
    assert await asyncio.wait_for(job, 10) == {"n": 1}
    assert f"pipe:{wf.run_id}" not in app.job_manager.gate.tickets


async def test_j26_a_user_pressed_step_is_counted_but_never_queued(env, fake_llm):
    app = env
    fill(app)
    fake_llm.push('{"n": 2}')
    wf = Workflow(app, "memory", trigger="manual")                 # 用户点的：交办档
    assert await asyncio.wait_for(wf.model("s", role="chat", task="t", schema=SC), 10) == {"n": 2}


async def test_j26_a_step_under_a_ticketed_task_does_not_take_a_second_ticket(env, fake_llm):
    app = env
    g = app.job_manager.gate
    assert g.request("scheduled", "sched:j1", "整理", rank="routine") is True
    seen: dict = {}

    async def hook(messages):
        seen["keys"] = sorted(g.tickets)

    fake_llm.hook = hook
    fake_llm.push('{"n": 3}')
    with model_gate.task_scope("sched:j1"):
        wf = Workflow(app, "memory", trigger="schedule")
        await wf.model("s", role="chat", task="t", schema=SC)
    assert seen["keys"] == ["sched:j1"]                           # 总数里这一份只算一次


async def test_j26_scripts_are_not_jobs(app):
    reg = R.Registry(app, Clock())
    for name in ("trash_purge", "ingest-ttl", "self_update", "media_text"):
        with pytest.raises(ValueError):
            reg.begin(name, "x", owner=OWNER_FAMILIAR, origin=SYSTEM_ORIGIN, via=MIRRORED, parent=NO_PARENT, session_id=NO_SESSION, delegation_id=NO_DELEGATION)


async def test_j26_media_text_is_moved_out_and_keeps_its_own_busy_ahead(env, monkeypatch):
    app = env
    reqs: list = []
    monkeypatch.setattr(app.job_manager.gate, "request", lambda *a, **k: reqs.append(a) or True)
    out = await recognition.run(app)
    assert reqs == [] and out.get("done", 0) == 0                  # 不开票
    assert "busy_ahead" in media_text.busy.__doc__                  # 它自己的让路规则还在


# ---------- 选项补充 ----------
@pytest.mark.option_agent
async def test_j26_option_completion_is_counted_never_queued_and_runs_at_the_user_tier(env, fake_llm):
    app = env
    fill(app)                                                      # 总数满着
    seen: dict = {}

    def r(m, role, t):
        seen["tier"] = model_gate.priority()
        seen["tickets"] = {k: v.kind for k, v in app.job_manager.gate.tickets.items() if k.startswith("opt:")}
        return '{"need": true, "tier3": "blocked_decision", "options": ["去办", "先不用"]}'

    fake_llm.responder = r
    mid = app.session_store.post_agent_message("main", "要我去办吗？")
    await option_agent.supply(app, "main", mid, "要我去办吗？", audience="chat")
    assert seen["tier"] == 0                                        # 当面回复补的选项：用户当面档
    assert seen["tickets"] == {f"opt:{mid}": "option_completion"}   # 计数、没被总数满拦住
    assert not [k for k in app.job_manager.gate.tickets if k.startswith("opt:")]                         # 做完还票


@pytest.mark.option_agent
async def test_j26_option_completion_keeps_the_proactive_delivery_cap(env, fake_llm):
    """主动投递补选项：仍守投递回合自己的档（最高第 3 档，不比它高），只是计数、不排队。"""
    app = env
    seen: dict = {}

    def r(m, role, t):
        seen["tier"] = model_gate.priority()
        seen["tickets"] = {k: v.kind for k, v in app.job_manager.gate.tickets.items() if k.startswith("opt:")}
        return '{"need": true, "tier3": "blocked_decision", "options": ["去办", "先不用"]}'

    fake_llm.responder = r
    mid = app.session_store.post_agent_message("main", "要我去办吗？")
    await option_agent.supply(app, "main", mid, "要我去办吗？", audience="delivery", tier=model_gate.PROACTIVE)
    assert seen["tier"] == model_gate.PROACTIVE and seen["tickets"] == {f"opt:{mid}": "option_completion"}
