# F-2 工具超时的「结果不确定」（docs/design/task-system.md F-2）+ F-8 用量按 run_id 汇总（F-8）。
#   超时 → status=unknown（带 tool / timeout_s / outward）；对外的（审批 ask / payment，或登记了 side_effect）不自动重发，只读的照旧可重试；
#   定时任务重试时，上次超时的对外动作不再执行、交回用户确认；usage.run_id 落库、一次运行里所有调用（含失败 / 被撤下的尝试）同一个、能按它汇总、老库迁移。
# 跑：uv run pytest tests/test_tool_unknown.py（只在 daheng 跑，见 ops/release/tools/remote_test.sh）
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin
from task_run_helpers import run_task

import asyncio
import json
import threading

from conftest import tool_call
from pam.store import ledger
from pam.mem import memory_source
from pam.jobs import run_ledger
from pam.tools import unknown as tool_unknown
from pam.store.db import now
from pam.base.tool_api import Action, Tool, ToolContext, bind
from test_sentinel import wait_pending

PARAMS = {"type": "object", "properties": {"to": {"type": "string"}}}


def slow_tool(name: str, counter: list, **kw) -> Tool:
    async def slow(*_):
        counter.append(1)
        await asyncio.sleep(30)
        return {"ok": True}

    return Tool(name, "慢工具", PARAMS, slow, timeout_s=0.1, **{'approval': "never", **kw})


def tool_results(fake_llm) -> list[dict]:
    return [json.loads(m["content"]) for m in fake_llm.calls[-1]["messages"] if m.get("role") == "tool"]


# ---------- 对外 / 只读：按登记里的结构化属性判，不看名字 ----------
def test_outward_follows_registered_attributes_not_names():
    read = Tool("note.read", "读", PARAMS, None, approval="never")
    ask = Tool("note.read", "读", PARAMS, None, approval="ask")  # 名字像读，登记成要审批 = 对外
    pay = Tool("demo.x", "x", PARAMS, None, approval="payment")
    side = Tool("demo.send_like", "x", PARAMS, None, side_effect=True, approval="never")
    assert not tool_unknown.outward(read) and tool_unknown.outward(ask) and tool_unknown.outward(pay) and tool_unknown.outward(side)
    dyn = Tool("demo.y", "x", PARAMS, None, approval="never")
    assert not tool_unknown.outward(dyn, "never") and tool_unknown.outward(dyn, "ask")  # approval_fn 算出来的这次调用的审批类型
    assert not tool_unknown.outward(None)


def test_action_side_effect_is_inherited_by_bound_tool():
    t = Tool("demo", "d", PARAMS, None, actions={"put": Action(None, {}, [], "写", side_effect=True), "get": Action(None, {}, [], "读")}, approval="never")
    assert bind(t, "put").side_effect and not bind(t, "get").side_effect


def test_exec_run_is_registered_as_side_effect(app):
    base = app.tools._tools["exec"]
    assert bind(base, "run").side_effect and not bind(base, "list").side_effect


# ---------- 超时结果 ----------
def test_timeout_result_shape():
    out = tool_unknown.timeout("mail.send", 180.0, True)
    assert out["status"] == "unknown" and out["tool"] == "mail.send" and out["timeout_s"] == 180.0 and out["outward"] is True
    assert out["error"].startswith("工具超时") and out["outcome"] == "unknown" and "不要自动重发" in out["note"]
    ro = tool_unknown.timeout("web_search", 30.0, False)
    assert ro["status"] == "unknown" and ro["outward"] is False and "outcome" not in ro and "可以直接再试" in ro["note"]


async def test_outward_timeout_is_unknown_and_not_resent_in_the_same_turn(app, fake_llm):
    calls: list = []
    app.tools.register(slow_tool("demo.post", calls, side_effect=True))
    fake_llm.push(tool_call("demo.post", to="a"))
    fake_llm.push(tool_call("demo.post", to="a"))  # 模型想再来一次
    fake_llm.push("结果还没确认，请你看一下")
    out = await app.agent.run_turn("发一下", session_id="main")
    assert "没确认" in out["text"]
    first, second = tool_results(fake_llm)
    assert first["status"] == "unknown" and first["outward"] is True and first["tool"] == "demo.post" and first["timeout_s"] == 0.1
    assert second.get("not_resent") is True  # 同一条本轮不再发
    assert len(calls) == 1  # 处理函数只跑了一次


async def test_approved_outward_tool_timeout_is_unknown_too(app, fake_llm):
    """审批类型是 ask 的（发消息 / 邮件这类）：不登记 side_effect 也算对外。"""
    calls: list = []
    app.tools.register(slow_tool("demo.mail", calls, approval="ask"))
    fake_llm.push(tool_call("demo.mail", to="a"))
    fake_llm.push("好的")
    run = asyncio.create_task(app.agent.run_turn("发邮件", session_id="main"))
    [card] = await wait_pending(app)
    app.sentinel.decide(card["approval_id"], "allow_once")
    await run
    [res] = tool_results(fake_llm)
    assert res["status"] == "unknown" and res["outward"] is True and res["outcome"] == "unknown"


async def test_read_only_timeout_is_unknown_but_may_be_retried(app, fake_llm):
    calls: list = []
    app.tools.register(slow_tool("demo.lookup", calls))
    fake_llm.push(tool_call("demo.lookup", to="a"))
    fake_llm.push(tool_call("demo.lookup", to="b"))  # 只读：换参数 / 再来一次照常执行
    fake_llm.push("查不到")
    await app.agent.run_turn("查一下", session_id="main")
    first, second = tool_results(fake_llm)
    assert first["status"] == "unknown" and first["outward"] is False and "outcome" not in first
    assert second["status"] == "unknown" and not second.get("not_resent")
    assert len(calls) == 2


# ---------- 定时任务重试：上次超时的对外动作不重发 ----------
async def test_retry_after_outward_timeout_does_not_resend_and_asks_the_user(app, fake_llm):
    calls: list = []
    app.tools.register(slow_tool("demo.post", calls, approval="ask"))
    job = app.tasks.create("周报", "给 bob 发周报", "weekly@fri-17:00")
    jid = job["job_id"]
    fake_llm.push(tool_call("demo.post", to="bob"))
    fake_llm.responder = lambda m, r, tl: (_ for _ in ()).throw(RuntimeError("relay down"))  # 超时之后模型挂了 → 这次运行失败
    first = asyncio.create_task(run_task(app, jid, 'scheduled', scheduled_for=now()))
    [card] = await wait_pending(app)
    app.sentinel.decide(card["approval_id"], "allow_once")
    run1 = await first
    assert run1["status"] == "failed" and len(calls) == 1
    chain = run_ledger._chain(app.db, run1["run_id"])
    assert chain and chain[0]["state"] == "unknown"  # 记成「结果不确定」，不是「做成了」

    fake_llm.responder = None
    fake_llm.calls.clear()
    fake_llm.push(tool_call("demo.post", to="bob"), "上次发周报超时了，结果不确定，没有重发，请你确认。")
    run2 = await run_task(app, jid, 'retry', scheduled_for=now())
    assert run2["status"] == "succeeded"
    assert len(calls) == 1 and app.sentinel.list("pending") == []  # 没有再执行、也没有再出审批卡
    brief = fake_llm.calls[0]["messages"][-1]["content"]
    assert "结果不确定的对外动作" in brief and "已经做成的对外动作" in brief
    # 重试接着在同一个运行会话里做（接续，f29358e13）：历史里有上一次的工具结果，这次的是最后一条
    res = tool_results(fake_llm)[-1]
    assert res["status"] == "unknown" and res["outcome"] == "unknown" and "这次没有重发" in res["error"] and "已经做完" in res["note"]


def test_replay_of_done_record_keeps_old_wording():
    st, res = tool_unknown.replay({"label": "发给 x", "run": "r1"}, "message.use")
    assert st == "ok" and res["already_done"] and "没有重复执行" in res["note"]


# ---------- F-8：usage.run_id ----------
def test_usage_run_id_from_scope_run_ref_and_explicit(app):
    with ledger.scope(origin="schedule", run_id="run_a"):
        app.ledger.record(role="tasks", model="m", prompt=10, completion=2)
        app.ledger.record(role="tasks", model="m", prompt=5, completion=1, run_id="run_x")  # 显式的优先
    with ledger.scope(origin="pipeline", run_ref="wf:run1"):  # 老写法：只有 run_ref，运行号取 wf: 后面那段
        app.ledger.record(role="w", model="m", prompt=1, completion=1)
    app.ledger.record(role="chat", model="m", prompt=1, completion=1)  # 普通聊天一轮：不属于哪次运行
    ids = [r["run_id"] for r in app.db.all("SELECT run_id FROM usage ORDER BY id")]
    assert ids == ["run_a", "run_x", "run1", None]
    assert app.db.one("SELECT run_ref FROM usage WHERE run_id='run1'")["run_ref"] == "wf:run1"  # run_ref 不变


async def test_scope_reaches_calls_made_inside_an_awaited_task(app):
    async def inner():
        app.ledger.record(role="x", model="m", prompt=7, completion=1)

    with ledger.scope(run_id="run_t"):
        await asyncio.create_task(inner())
    assert app.db.one("SELECT run_id FROM usage")["run_id"] == "run_t"


def test_run_usage_sums_all_attempts_and_reports_waste(app):
    with ledger.scope(run_id="run_r"):
        app.ledger.record(role="tasks", model="m1", prompt=100, completion=0, status="failed", estimated=True)  # 失败的一次尝试
        app.ledger.record(role="tasks", model="m1", prompt=100, completion=20, status="preempted", estimated=True)  # 被撤下重做
        app.ledger.record(role="tasks", model="m2", prompt=100, completion=50)  # 回退到别的模型才成
    app.ledger.record(role="tasks", model="m1", prompt=999, completion=1, run_id="run_other")
    r = app.ledger.run_usage("run_r")
    assert r["calls"] == 3 and r["prompt"] == 300 and r["completion"] == 70 and r["total"] == 370
    assert r["wasted_calls"] == 2 and r["wasted_total"] == 220  # 重试 / 回退多烧的
    assert r["by_status"]["ok"] == {"calls": 1, "total": 150} and r["models"] == ["m1", "m2"]
    empty = app.ledger.run_usage("nope")
    assert empty["calls"] == 0 and empty["total"] == 0 and empty["wasted_total"] == 0 and empty["first_at"] is None
    assert app.ledger.run_usage("")["calls"] == 0
    assert {x["key"]: x["calls"] for x in app.ledger.stats(by="run")["rows"]}["run_r"] == 3


def test_run_usage_follows_session_delete_cascade(app):
    from pam.chat import sessions

    sid = app.session_store.new_session("task", title="t")
    with ledger.scope(run_id="run_s", session_id=sid):
        app.ledger.record(role="tasks", model="m", prompt=10, completion=1)
    with ledger.scope(run_id="run_s", session_id=""):  # 没有会话的那部分（管线）
        app.ledger.record(role="w", model="m", prompt=4, completion=1)
    assert app.ledger.run_usage("run_s")["calls"] == 2
    sessions.purge_session(app, sid)
    assert app.ledger.run_usage("run_s")["calls"] == 2  # 用量账不存原文：行都留着（总数对得上账单），只是会话号置空
    assert app.db.one("SELECT COUNT(*) AS n FROM usage WHERE run_id='run_s' AND COALESCE(session_id,'')=''")["n"] == 2


async def test_task_run_stamps_every_call_with_the_task_run_id(app, fake_llm):
    async def handler(*_):
        app.ledger.record(role="tasks", model="m", prompt=3, completion=1)  # 模型调用发生在 agent 一轮里
        return {"ok": True}

    app.tools.register(Tool("demo.work", "干活", PARAMS, handler, approval="never"))
    job = app.tasks.create("活", "干点活", "weekly@fri-17:00")
    fake_llm.push(tool_call("demo.work", to="a"), "干完了")
    run = await run_task(app, job['job_id'], 'scheduled', scheduled_for=now())
    rows = app.db.all("SELECT run_id FROM usage WHERE role='tasks'")
    assert rows and {r["run_id"] for r in rows} == {run["run_id"]}  # 就是 task_runs 里的 run_id，没造第二套
    assert app.ledger.run_usage(run["run_id"])["calls"] == len(rows)


# ---------- 撤回走记忆操作线程：_mark_unknown 等它做完期间事件循环照常转 ----------
async def test_mark_unknown_does_not_hold_the_event_loop_while_retracting(app, monkeypatch):
    started, release, seen = threading.Event(), threading.Event(), []

    def slow_retract(_app, turn_ref, why):  # 假的慢撤回：卡在线程里，直到测试放开
        seen.append((turn_ref, why))
        started.set()
        assert release.wait(5)
        return 0

    monkeypatch.setattr(memory_source, "retract_turn", slow_retract)
    ctx = ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    ctx.turn.update(vet_corrected=True, input_id="in_1")
    task = asyncio.create_task(app.agent.guards.mark_unknown({"message_ids": []}, ctx))
    ticks = 0
    for _ in range(10000):  # 线程还没进慢函数：让出事件循环
        if started.is_set():
            break
        await asyncio.sleep(0)
    assert started.is_set()
    for _ in range(50):  # 慢函数卡着的期间，循环里别的协程照样推进（同步等待会让这里一次都转不动）
        await asyncio.sleep(0)
        ticks += 1
    assert not task.done() and ticks == 50
    release.set()
    await asyncio.wait_for(task, 5)
    assert seen == [("in_1", "vet_corrected")]
