# 记忆整理和来源摘要是闲时的活（status/batch-release/SCHED-IDLE.md 第 6 档）：有人在等的事在跑或在排、他刚在用就不做，不把模型占满；
# 一次读进来一大批旧会话（11-12 线上是十几万条，这里缩小、形状相同）时，有人等的事不用等它；闲下来自己接着做，没有丢活。
# 「闲」用后台闸的判断（pam.background.busy_ahead），模型门里闲时档怎么排归 pam.model_gate；这里只钉摘要和整理这一段。样例全是编的。
# 跑：uv run pytest tests/test_memory_idle_tier.py
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from conftest import finish, hold_turn, step_of
from pam.base import design
from pam.model import model_gate
from pam.ingest import imports
from pam.ingest import summarize as sm
from pam.mem.memory_guard import busy_ahead
from test_ingest_agent_sessions import session

SESSIONS = 40  # 一次读进来这么多次旧会话（每次四条观察：全文、他打的话、代码改动、项目信息）


def delegated_turn(app):
    return hold_turn(app.agent, "s-task", run={"origin": "task", "tier": model_gate.DELEGATED, "started_at": 0})


def end_turns(app) -> None:
    for sid in ("main", "s-task", "s-sched"):
        if (holder := app.agent.turns.holder(sid)) is not None:
            app.agent.turns.finish(holder, "done")


def flood(app, n: int = SESSIONS) -> int:
    rows = [r for i in range(n) for r in session("codex", f"/work/demo-{i % 7}", f"s{i}", f"把第 {i} 个页面做完", at=1762700000.0 + i * 3600)]
    assert app.agent_ingest.sink(rows) == len(rows)
    s = app.ingest_summarizer
    s.first_pending = None  # 不等去抖：这里只看让不让路
    if s._timer is not None:
        s._timer.cancel()
    return len(rows)


def add_items(app, n: int) -> None:
    with app.db.write() as c:
        for i in range(n):
            c.execute("INSERT INTO memory_items(item_id,text,source,created_at,source_ref,observed_at,kind) VALUES(?,?,?,?,?,?,?)",
                      (f"mem_idle{i:04d}", f"2025-11 他在 demo-{i} 项目里改结账页", "agent_runtime:agent.codex", time.time(), f"obs_idle{i}", time.time(), "agent.intent"))


def left(app) -> int:
    return app.db.one("SELECT COUNT(*) AS n FROM memory_items WHERE consolidated=0")["n"]


def set_mem_pol(monkeypatch, values: dict) -> None:
    orig = design.Policy.get
    monkeypatch.setattr(design.Policy, "get", lambda p, key, default=None: values[key] if p.domain == "memory" and key in values else orig(p, key, default))


@pytest.fixture
def tiers(fake_llm):
    """假模型：摘要每组交一行，整理每步都交「没有要改的」；记下每次调用排在模型门的哪一档。"""
    seen: list[tuple[str, int | None]] = []

    def reply(messages, role, tools):
        st = step_of(messages)
        seen.append((st, model_gate.priority()))
        if st.startswith("memory/"):
            return finish(outcome="no_change", reason="没有要记的")
        return finish(rows=[{"text": f"2025-11 他在 demo 项目里做页面（{len(seen)}）", "refs": ["o1"]}])  # 摘要的一组

    fake_llm.responder = reply
    return seen


# 有人在等的事（SCHED-IDLE 第 1–5 档）各一种：进场、退场
def user_talking(app, mp):
    hold_turn(app.agent, "main", asyncio.get_running_loop().create_future(), visible=True)


def user_just_spoke(app, mp):
    app.session_store.add_message("main", "user", "帮我看一下明天的安排")


def delegated_running(app, mp):  # 手机任务、浏览器任务、子任务的回合
    delegated_turn(app)


def scheduled_running(app, mp):  # 到点的提醒、他建的定时任务
    hold_turn(app.agent, "s-sched", run={"origin": "schedule", "tier": model_gate.SCHEDULED, "started_at": 0})


def work_running(app, mp):  # 别人发来的消息引出的主动工单占着后台位子
    app.background.enter("proactive", "w1", "回一条消息")


def work_queued(app, mp):  # 工单排着还没开工
    mp.setattr(app.proactive_work, "waiting", lambda: 1)


def goal_running(app, mp):  # 他自己开的目标在跑一圈
    app.background.enter("loop", "goal_demo", "他开的目标")


def model_queue(app, mp):  # 模型门里有更靠前的请求在途或排队
    mp.setattr(app.llm, "gate", SimpleNamespace(busy_above=lambda tier: tier == model_gate.IDLE), raising=False)


AHEAD = [user_talking, user_just_spoke, delegated_running, scheduled_running, work_running, work_queued, goal_running, model_queue]


def calm(app, mp) -> None:
    mp.undo()
    end_turns(app)
    for k in list(app.background.active):
        app.background.leave(k)
    mp.setattr(app.background, "recent_user", lambda within_s: False)


@pytest.mark.parametrize("ahead", AHEAD, ids=lambda f: f.__name__)
async def test_flood_waits_while_someone_is_waiting_then_drains(app, tiers, ahead):
    """一大批旧会话读进来、还有一堆没整理的条目：有人在等的事在跑或在排时，摘要和整理一次模型都不调；那件事完了自己接着做完。"""
    mp = pytest.MonkeyPatch()
    try:
        n = flood(app)
        add_items(app, 3)
        ahead(app, mp)
        assert busy_ahead(app)
        out = await app.ingest.observations_to_items()
        assert out["observations"] == 0 and out["pending"] == n and tiers == []
        assert app.db.one("SELECT COUNT(*) AS n FROM workflow_runs")["n"] == 0  # 没开工就不留运行记录
        assert await app.ingest_summarizer.run_now() == {}  # 事件触发的那一轮也不开
        for trigger in ("scheduled", "import", "quiet_moment", "retry"):
            res = await app.memory.consolidate(trigger=trigger)
            assert res["outcome"] == "busy" and res["rounds"] == 0
        with app.background.own("job:ingest"):  # 摘要后顺带起的那次借整点任务跑，传进来的是 manual：照样算闲时的活
            assert (await app.memory.consolidate(trigger="manual"))["outcome"] == "busy"
        assert tiers == [] and left(app) == 3
        calm(app, mp)
        assert busy_ahead(app) is None
        out = await app.ingest.observations_to_items()
        assert out["observations"] == n and out["pending"] == 0 and out["items"] > 0
        await app.memory.consolidate(trigger="scheduled")
        assert left(app) == 0  # 闲下来接着做完，没有丢
        assert tiers and {t for _, t in tiers} == {model_gate.IDLE}  # 全部按后台档排，不排到有人等的事前面
    finally:
        mp.undo()
        if app.ingest_summarizer._timer is not None:
            app.ingest_summarizer._timer.cancel()


async def test_flood_stops_at_the_next_call_when_something_arrives(app, tiers, fake_llm, monkeypatch):
    """摘到一半来了有人等的事（一步手机任务）：已经发给模型的那次做完，后面的不再开。之后从做到的地方接着，做过的组不重做。
    （同时在途几个、给有人等的事留不留名额是模型门的事：闲时档最多占名额 − 1，见 test_model_gate。）"""
    real = sm.runs
    monkeypatch.setattr(sm, "runs", lambda k, d: 1 if k == "runs.summarize" else real(k, d))  # 一次一组，好数
    n = flood(app)

    async def arrive(_msgs):
        if len(fake_llm.calls) == 2:
            delegated_turn(app)

    fake_llm.hook = arrive
    out = await app.ingest.observations_to_items()
    assert len(tiers) == 2 and out["pending"] > 0  # 来事之后一次都没再开
    done_first = n - out["pending"]
    end_turns(app)
    fake_llm.hook = None
    out = await app.ingest.observations_to_items()
    assert out["pending"] == 0 and done_first + out["observations"] == n
    steps = [r["step"] for r in app.db.all("SELECT step FROM workflow_steps WHERE kind!='code'")]
    assert len(steps) == len(tiers)  # 每组只调过一次模型：被打断那一批里做完的组下次直接用


async def test_consolidation_stops_between_rounds_and_resumes(app, tiers, fake_llm, monkeypatch):
    """整理一轮接一轮清积压时来了有人等的事：做完手上这一轮就停，剩下的留给下次，闲下来接着清完。"""
    set_mem_pol(monkeypatch, {"pipeline.window_items": 2, "pipeline.round_pause_s": 0})
    add_items(app, 6)

    async def arrive(_msgs):
        app.background.enter("proactive", "w1", "回一条消息")

    fake_llm.hook = arrive
    res = await app.memory.consolidate(trigger="scheduled")
    assert res["rounds"] == 1 and left(app) == 4
    assert (await app.memory.consolidate(trigger="scheduled"))["outcome"] == "busy" and left(app) == 4
    app.background.leave("w1")
    fake_llm.hook = None
    res = await app.memory.consolidate(trigger="scheduled")
    assert res["rounds"] == 2 and left(app) == 0


async def test_only_his_own_click_counts_as_asked(app, tiers, monkeypatch):
    """他自己点的整理算交办：别的活在跑也做，按交办档排。摘要后、安静时刻顺带起的那次不算（以前也按交办排，和手机那一步同档）。"""
    set_mem_pol(monkeypatch, {"pipeline.round_pause_s": 0})
    add_items(app, 2)
    delegated_turn(app)
    app.tasks.ensure_builtin()
    await imports._consolidate(app, asked=False)  # 后台读进来的东西摘完接着整理
    assert tiers == [] and left(app) == 2
    run = app.db.one("SELECT status, result FROM task_runs WHERE job_id='heartbeat-memory' ORDER BY started_at DESC LIMIT 1")
    assert run["status"] == "succeeded" and '"busy"' in run["result"]
    end_turns(app)
    await imports._consolidate(app, asked=False)
    assert left(app) == 0 and {t for _, t in tiers} == {model_gate.IDLE}
    assert app.db.one("SELECT trigger FROM workflow_runs WHERE workflow='memory' ORDER BY started_at DESC LIMIT 1")["trigger"] == "chained"
    tiers.clear()
    more = [("mem_idle9001", "2025-11 他在 demo-x 项目里改订单页"), ("mem_idle9002", "2025-11 他在 demo-y 项目里改登录页")]
    with app.db.write() as c:
        for iid, text in more:
            c.execute("INSERT INTO memory_items(item_id,text,source,created_at,source_ref,observed_at,kind) VALUES(?,?,?,?,?,?,?)",
                      (iid, text, "agent_runtime:agent.codex", time.time(), iid, time.time(), "agent.intent"))
    delegated_turn(app)
    await imports._consolidate(app, asked=True)  # 他自己导入的：等着看结果
    assert left(app) == 0 and {t for _, t in tiers} == {model_gate.DELEGATED}


async def test_own_slot_does_not_count_and_quiet_hours_are_idle(app, monkeypatch):
    """画像目标的一圈里读图：这一圈自己占着的后台位子不算「别的活」；别的目标占着的照样算。安静时段不是不做的理由（那是最闲的时候）。"""
    from pam.initiative import proactive_settings

    monkeypatch.setattr(app.background, "recent_user", lambda within_s: False)
    monkeypatch.setattr("pam.initiative.quiet_hours.in_quiet", lambda *a, **k: True)
    assert busy_ahead(app) is None
    app.background.enter("loop", "goal_portrait", "持续完善用户画像")
    assert busy_ahead(app) == "background_busy"
    with app.background.own("loop:goal_portrait"):
        assert busy_ahead(app) is None
        delegated_turn(app)
        assert busy_ahead(app) == "turn_running"
    assert "goal_portrait" in app.background.active


async def test_his_own_import_is_not_idle_work(app, tiers):
    """他自己导入的那一批（import.*）是他交办的：别的活在跑也摘，只让他正在说的那一轮。"""
    delegated_turn(app)
    s = app.ingest_summarizer
    s.kicked = True
    mine = [{"id": "obs_00000000aaa1", "source": "import.chat_export", "kind": "file", "observed_at": 1762700000.0, "text": "一份导出的聊天记录", "entities": []}]
    other = [{**mine[0], "id": "obs_00000000aaa2", "source": "file.macos"}]
    assert len(await s.summarize(app, mine)) == 1 and len(tiers) == 1
    with pytest.raises(sm.Deferred):
        await s.summarize(app, other)
    assert len(tiers) == 1
