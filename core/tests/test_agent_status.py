# A:chat-status：agent.status 起止 / 审批 / 子 agent 后台运行 / 投递回合不发、停止连带子 agent、hello_ok 与 sessions.list 快照、
# 步数上限不往聊天写说明、chat.history 带 status/source、父轮结束后才交回的结果起 handoff 回合。
import asyncio
import json

from conftest import agent_tasks, tool_call

from pam.entry.rpc import Rpc


def statuses(app, sid="main"):
    return [(e["payload"]["activity"], e["payload"]["background"]) for e in app.bus.since(0, 10000)
            if e["event"] == "agent.status" and e["payload"]["session_id"] == sid]


async def test_turn_emits_working_then_idle(app, fake_llm):
    fake_llm.push("好的")
    await app.agent.run_turn("你好", session_id="main")
    assert statuses(app) == [("working", 0), ("idle", 0)]
    snap = app.agent.status_snapshot()
    assert snap == [{"session_id": "main", "activity": "idle", "background": 0}]
    rows = (await Rpc(app, background=lambda c: None).call("sessions.list", {}))["sessions"]
    assert rows[0]["session_id"] == "main" and rows[0]["status"] == "idle" and rows[0]["background"] == 0


async def test_quiet_origins_do_not_light_status(app, fake_llm):
    fake_llm.push("草稿")
    await app.agent.run_turn("[后台更新] x", session_id="main", origin="proactive", layout="proactive_delivery", hidden_input=True, buffered=True)
    assert statuses(app) == []


async def test_needs_approval_while_gate_pending(app, fake_llm):
    app.modules.set("mail_send", True)  # message.use 发邮件归「发邮件」模块（默认关）
    seen = {}

    async def approve_later():
        while not app.sentinel.list():
            await asyncio.sleep(0.02)
        seen["mid"] = app.agent.status_of("main")["activity"]
        app.sentinel.decide(app.sentinel.list()[0]["approval_id"], "allow_once")

    fake_llm.push(tool_call("message.use", action="send", to="someone@example.com", body="hi", channel="email"), "发了")
    t = asyncio.create_task(approve_later())
    await app.agent.run_turn("帮我发一下", session_id="main")
    await t
    assert seen["mid"] == "needs_approval"
    assert ("needs_approval", 0) in statuses(app) and statuses(app)[-1] == ("idle", 0)


async def test_stop_leaves_subagents_running_until_stopped_one_by_one_and_max_steps_note(app, fake_llm):
    gate = asyncio.Event()

    async def hook(msgs):
        if "[子任务]" in json.dumps(msgs, ensure_ascii=False):
            gate.set()
            await asyncio.sleep(30)

    fake_llm.hook = hook
    fake_llm.push(tool_call("subagent.spawn", task="查一下天气"), "我派了一个去查")
    turn = asyncio.create_task(app.agent.run_turn("查天气", session_id="main"))
    await asyncio.wait_for(gate.wait(), 5)
    res = await asyncio.wait_for(turn, 5)
    # 可见父轮已正常结束，子任务仍在运行。/stop 只停这一轮（T-021）：子任务不跟着停，回话里说后台还有几件、在哪停
    assert res["status"] == "done" and "我派了一个去查" in res["text"]
    row = app.db.one("SELECT agent_id, status, delivered FROM subagents")
    assert row["status"] == "running" and row["delivered"] == 0
    assert not app.agent.busy("main") and app.agent.background_count("main") == 1
    assert statuses(app)[-1] == ("idle", 1)
    stop = await app.agent.run_turn("/stop", session_id="main")
    assert stop["status"] == "slash" and "后台还有 1 件在做" in stop["text"] and "交办的事" in stop["text"]
    assert app.db.one("SELECT status FROM subagents")["status"] == "running"
    items = (await Rpc(app, background=lambda c: None).call("chat.delegated", {"session_id": "main"}, None))["items"]
    assert [(x["kind"], x["key"]) for x in items] == [("subagent", row["agent_id"])] and items[0]["view"]["session_id"]
    job = app.subagents.tasks[row["agent_id"]]
    assert (await Rpc(app, background=lambda c: None).call("runs.stop", {"kind": "subagent", "key": row["agent_id"]}, None))["status"] == "cancelled"
    await asyncio.wait_for(asyncio.gather(job, return_exceptions=True), 5)
    row = app.db.one("SELECT status, delivered FROM subagents")
    assert row["status"] == "cancelled" and row["delivered"] == 1
    assert app.agent.background_count("main") == 0 and statuses(app)[-1] == ("idle", 0)
    assert ("working", 1) in statuses(app)
    fin = [e["payload"] for e in app.bus.since(0, 10000) if e["event"] == "subagents.updated" and e["payload"].get("change") == "finished"]
    assert fin and fin[-1]["parent_session_id"] == "main"

    # 步数上限：聊天里不写「已达到 N 步上限」，turn_done.status=max_steps
    fake_llm.hook = None
    fake_llm.queue.clear()
    app.cfg.max_steps = 2
    fake_llm.responder = lambda m, r, t: tool_call("cron.list")
    r = await app.agent.run_turn("循环", session_id="main")
    assert r["status"] == "max_steps" and "上限" not in r["text"]
    assert not [x for x in app.session_store.history("main") if "上限" in (x["content"] or "")]


async def test_history_status_and_source(app, fake_llm):
    mid = app.session_store.post_agent_message("main", "推送正文", meta={"source": "proactive"})
    # 半截消息
    app.session_store.add_message("main", "user", "说长点")
    app.session_store.add_message("main", "assistant", "说到一半", meta={"partial": True, "status": "cancelled"})
    msgs = (await Rpc(app, background=lambda c: None).call("chat.history", {"session_id": "main"}, None))["messages"]
    by = {m["text"]: m for m in msgs}
    assert by["推送正文"]["source"] == "proactive" and "status" not in by["推送正文"]
    assert by["说到一半"]["status"] == "interrupted" and "source" not in by["说到一半"]
    assert mid


async def test_late_subagent_result_starts_handoff_turn(app, fake_llm):
    started, release = asyncio.Event(), asyncio.Event()

    async def hook(msgs):
        if "[子任务]" in json.dumps(msgs, ensure_ascii=False):
            started.set()
            await release.wait()

    def responder(m, role, tools):
        body = json.dumps(m, ensure_ascii=False)
        if role == "subagent":
            return "天气晴"
        if "[后台更新]" in body and "没有发话" in body:
            return "查到了：明天晴。"
        return "好"

    fake_llm.hook = hook
    fake_llm.responder = responder
    fake_llm.push(tool_call("subagent.spawn", task="查一下天气"), "我派了一个去查")
    turn = await asyncio.wait_for(app.agent.run_turn("查天气", session_id="main"), 5)
    # 父轮自然结束，不再用取消父轮来制造「结果晚到」的场景。
    await asyncio.wait_for(started.wait(), 5)
    row = app.db.one("SELECT agent_id, status, delivered FROM subagents")
    assert turn["status"] == "done" and "我派了一个去查" in turn["text"]
    assert row["status"] == "running" and row["delivered"] == 0 and not app.agent.busy("main")
    assert statuses(app)[-1] == ("idle", 1)
    before_handoff = len(statuses(app))
    release.set()
    await asyncio.wait_for(app.subagents.tasks[row["agent_id"]], 5)
    if agent_tasks():
        await asyncio.wait_for(asyncio.gather(*list(agent_tasks())), 5)
    row = app.db.one("SELECT status, delivered FROM subagents")
    assert row["status"] == "succeeded" and row["delivered"] == 1
    texts = [x["content"] for x in app.session_store.history("main") if x["role"] == "assistant"]
    assert "查到了：明天晴。" in texts
    bots = [e["payload"] for e in app.bus.since(0, 10000) if e["event"] == "bot_message"]
    assert bots and bots[-1]["source"] == "reply"
    # 隐藏 handoff 不再点亮 working，子任务结束后背景计数归零。
    assert statuses(app)[-1] == ("idle", 0)
    assert all(activity == "idle" for activity, _ in statuses(app)[before_handoff:])
