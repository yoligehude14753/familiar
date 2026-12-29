# Wave 2 / W2-T2 回归：
#   - deliver_steers 的认领、消息更新与隐藏运行时说明在同一个 db.write() 事务里，失败整批回滚并把该回合的待并入行退回普通排队；
#   - recover_for_resume 只消费明确属于被打断回合的补充（steer_turn == interrupted_turn_id），
#     其余带待并入标记的退回普通排队，普通排队行原样保留（sort_order 不变），Participant 行完全不动；
#   - resume_after_restart 不再用 deliver_pending 把普通排队消息混进自动续跑；ask 会话的排队行一行不碰；
#   - Agent.user_turn_active() 只把持有 Owner 前台让路权的可见来源算作前台（chat/side/user 等），
#     Participant / Comm / Hook / Schedule / Subagent / Workflow / Proactive 不再堵后台；
#   - user_input 的普通排队永远不带 steer_turn；steer 只能指向持有 Owner 让路权的可见回合。
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from conftest import agent_tasks, close_app, hold_turn, hybrid_tasks
from pam.app import App
from pam.chat import user_input
from pam.runtime import shutdown
from pam.store.db import now
from pam.store.events import DELTA_MESSAGE_START


def events(app, typ: str) -> list[dict]:
    return [json.loads(r["payload"]) for r in app.db.all("SELECT payload FROM events WHERE type=? ORDER BY seq", (typ,))]


def user_meta(app, mid: str) -> dict:
    row = app.db.one("SELECT meta FROM messages WHERE message_id=?", (mid,))
    return json.loads(row["meta"] or "{}")


def qrow(app, mid: str) -> dict:
    return app.db.one("SELECT message_id, status, run, was_queued, sort_order FROM hybrid_inputs WHERE message_id=?", (mid,))


async def settle(a: App, rounds: int = 8) -> None:
    for _ in range(rounds):
        ts = [t for t in a.subagents.tasks.values() if not t.done()] + [t for t in agent_tasks() if not t.done()] + \
            [t for t in hybrid_tasks() if not t.done()]
        if not ts:
            await asyncio.sleep(0.05)
            ts = [t for t in agent_tasks() if not t.done()] + [t for t in hybrid_tasks() if not t.done()]
            if not ts:
                return
        await asyncio.wait_for(asyncio.gather(*ts, return_exceptions=True), 10)


@pytest.fixture
def restart(app, fake_llm):
    opened = []

    def go() -> App:
        shutdown.reset()
        a = App(app.cfg, llm=fake_llm)
        a.init()
        opened.append(a)
        return a

    yield go
    for a in opened:
        close_app(a)


# ---------- deliver_steers：认领 + 交付同事务 ----------

async def test_deliver_steers_delivers_claim_and_note_together(app):
    q = app.agent.queue
    mid1 = q.queue_input("main", "第一条补充", {}, run={"steer": True, "steer_turn": "turn_x"}, queued=False, created_at=100.0)
    mid2 = q.queue_input("main", "第二条补充", {}, run={"steer": True, "steer_turn": "turn_x"}, queued=False, created_at=101.0)
    ctx = SimpleNamespace(turn_id="turn_x", turn={})
    state = {"steps": 2, "all_ids": []}

    assert q.deliver_steers("main", state, ctx) == 2

    hidden_ids = []
    for mid in (mid1, mid2):
        row = qrow(app, mid)
        assert row["status"] == "succeeded" and row["was_queued"] == 0
        assert user_meta(app, mid)["steer"] == {"turn_id": "turn_x", "step": 2, "state": "delivered"}
    for m in app.db.all("SELECT message_id, meta, created_at FROM messages WHERE session_id='main'"):
        meta = json.loads(m["meta"] or "{}")
        if meta.get("runtime") == "steer":
            hidden_ids.append(m["message_id"])
    assert len(hidden_ids) == 1 and state["all_ids"] == [mid1, mid2, hidden_ids[0]]
    assert state["steered"] == [mid1, mid2] and ctx.turn["steered_ids"] == [mid1, mid2]
    assert [e["steer"]["state"] for e in events(app, "chat.steer.updated") if e["message_id"] in (mid1, mid2)] == ["delivered", "delivered"]


async def test_deliver_steers_rolls_back_claim_and_message_updates_on_error(app, monkeypatch):
    q = app.agent.queue
    mid1 = q.queue_input("main", "第一条补充", {}, run={"steer": True, "steer_turn": "turn_a"}, queued=False, created_at=100.0)
    mid2 = q.queue_input("main", "第二条补充", {}, run={"steer": True, "steer_turn": "turn_a"}, queued=False, created_at=101.0)
    other = q.queue_input("main", "别的回合", {}, run={"steer": True, "steer_turn": "turn_b"}, queued=False, created_at=102.0)
    before = {mid: app.db.one("SELECT created_at, meta FROM messages WHERE message_id=?", (mid,)) for mid in (mid1, mid2)}

    def boom(*a, **k):
        raise RuntimeError("写入隐藏说明失败")

    monkeypatch.setattr(q.store, "add_message", boom)
    ctx = SimpleNamespace(turn_id="turn_a", turn={})
    state = {"steps": 1, "all_ids": []}
    with pytest.raises(RuntimeError, match="写入隐藏说明失败"):
        q.deliver_steers("main", state, ctx)

    for mid in (mid1, mid2):
        row = qrow(app, mid)
        assert row["status"] == "queued" and row["was_queued"] == 1
        run = json.loads(row["run"])
        assert "steer" not in run and "steer_turn" not in run
        assert app.db.one("SELECT created_at, meta FROM messages WHERE message_id=?", (mid,)) == before[mid]
    assert not [m for m in app.db.all("SELECT meta FROM messages WHERE session_id='main'")
                if json.loads(m["meta"] or "{}").get("runtime") == "steer"]
    assert state["all_ids"] == [] and ctx.turn == {}
    # 别的回合的待并入行不受这次失败影响
    o = qrow(app, other)
    orun = json.loads(o["run"])
    assert o["status"] == "queued" and orun["steer"] is True and orun["steer_turn"] == "turn_b"
    assert isinstance(orun.get("intake_seq"), int)  # 入站历史边界随行落库


# ---------- recover_for_resume：普通排队 / 定向补充 / Participant 分开 ----------

async def test_recover_for_resume_partitions_delivered_released_and_kept(app):
    q = app.agent.queue
    delivered = q.queue_input("main", "并进被打断那轮", {}, run={"steer": True, "steer_turn": "turn_old", "llm_kind": "chat.main"},
                              queued=False, created_at=11.0)
    released_missing = q.queue_input("main", "目标缺失的插入", {}, run={"steer": True}, queued=False, created_at=12.0)
    released_other = q.queue_input("main", "目标别的回合", {}, run={"steer": True, "steer_turn": "turn_other"}, queued=False,
                                   created_at=13.0)
    kept = q.queue_input("main", "普通排队", {}, run={"origin": "chat", "llm_kind": "chat.main"}, queued=True, created_at=14.0)
    participant = q.queue_input(
        "main", "访客的话", {"origin": "participant", "identity": "participant", "participant_id": "p2", "display_name": "访客"},
        run={"origin": "participant", "steer": True, "steer_turn": "turn_old"}, queued=False, created_at=15.0)
    with app.db.write() as c:
        c.execute("UPDATE hybrid_inputs SET sort_order=77.0 WHERE message_id=?", (kept,))
    kept_before = qrow(app, kept)
    participant_before = qrow(app, participant)

    assert q.recover_for_resume("main", "turn_old") == {
        "delivered": [delivered],
        "released": [released_missing, released_other],
        "kept": [participant, kept],  # 普通行按原 sort_order（participant 15 < kept 77）
    }

    assert qrow(app, delivered)["status"] == "succeeded"
    assert user_meta(app, delivered)["steer"] == {"turn_id": "turn_old", "state": "delivered", "recovered": True}
    for mid in (released_missing, released_other):
        row = qrow(app, mid)
        assert row["status"] == "queued" and row["was_queued"] == 1
        run = json.loads(row["run"])
        assert "steer" not in run and "steer_turn" not in run
    assert qrow(app, kept) == kept_before  # 普通排队行原样保留（含 sort_order）
    assert qrow(app, participant) == participant_before  # Participant 行完全不碰

    steers = events(app, "chat.steer.updated")
    delivered_ev = [e for e in steers if e["message_id"] == delivered]
    assert delivered_ev and delivered_ev[-1]["steer"]["state"] == "delivered" and delivered_ev[-1]["steer"]["recovered"] is True
    for mid in (released_missing, released_other):
        assert [e["steer"]["state"] for e in steers if e["message_id"] == mid] == ["queued_for_next_turn"]
    assert delivered not in [i["message_id"] for i in events(app, "chat.queue.updated")[-1]["items"]]


async def test_recover_for_resume_without_interrupted_turn_releases_every_steer(app):
    q = app.agent.queue
    missing = q.queue_input("main", "缺目标", {}, run={"steer": True}, queued=False, created_at=10.0)
    none_target = q.queue_input("main", "空目标", {}, run={"steer": True, "steer_turn": None}, queued=False, created_at=11.0)
    other = q.queue_input("main", "别轮目标", {}, run={"steer": True, "steer_turn": "turn_x"}, queued=False, created_at=12.0)
    out = q.recover_for_resume("main", None)
    assert out == {"delivered": [], "released": [missing, none_target, other], "kept": []}
    for mid in (missing, none_target, other):
        row = qrow(app, mid)
        assert row["status"] == "queued" and row["was_queued"] == 1
        run = json.loads(row["run"])
        assert "steer" not in run and "steer_turn" not in run
        assert "steer" not in user_meta(app, mid)


# ---------- resume_after_restart：自动续跑不吞普通排队；ask 保持排队不动 ----------

async def test_resume_after_restart_consumes_only_interrupted_steer_and_keeps_ordinary_queue(app, fake_llm, restart, monkeypatch):
    q = app.agent.queue
    sid = app.session_store.new_session("side", title="重启队列分离")
    app.session_store.add_message(sid, "user", "帮我查天气", message_id="msg_w2_u")
    app.session_store.add_message(sid, "assistant", "我查一下：", message_id="msg_w2_a", tool_calls=[
        {"id": "call_w2", "type": "function", "function": {"name": "web_search", "arguments": json.dumps({"query": "天气"})}}])
    with app.db.write() as c:
        c.execute("INSERT INTO turns(turn_id,session_id,run_id,input_message_id,origin,status,created_at) VALUES(?,?,?,?,?,?,?)",
                  ("turn_interrupted", sid, "run_old", "msg_w2_u", "chat", "running", now()))
    ordinary = q.queue_input(sid, "顺便看看后天", {}, queued=True, created_at=now() + 1)
    steer = q.queue_input(sid, "补充一句给被打断的轮", {}, run={"steer": True, "steer_turn": "turn_interrupted"}, queued=False,
                          created_at=now() + 2)
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_w2_a", "role": "assistant", "origin": "chat"})

    a2 = restart()
    assert a2.agent.recovery._restart == {sid: "auto"}
    # recover_turns 只读队列做判断，不消耗任何 hybrid_inputs 行
    assert qrow(a2, ordinary)["status"] == "queued" and qrow(a2, steer)["status"] == "queued"

    def no_deliver_pending(*a, **k):
        raise AssertionError("resume_after_restart 不得调用 deliver_pending 混合普通排队与定向补充")

    monkeypatch.setattr(a2.agent.queue, "deliver_pending", no_deliver_pending)
    fake_llm.push("接着做完了。", "排队那句回完了。")
    out = a2.agent.recovery.resume_after_restart()
    assert out["resumed"] == [sid] and out["queued"] == []
    # 只有明确属于被打断回合的补充被消费；普通排队仍排着
    assert qrow(a2, steer)["status"] == "succeeded"
    assert user_meta(a2, steer)["steer"] == {"turn_id": "turn_interrupted", "state": "delivered", "recovered": True}
    assert qrow(a2, ordinary)["status"] == "queued"
    run = json.loads(qrow(a2, ordinary)["run"])
    assert "steer" not in run and "steer_turn" not in run

    await settle(a2)
    assert qrow(a2, ordinary)["status"] == "succeeded"
    assert len(fake_llm.calls) == 2  # 自动续跑一轮 + 普通排队自己的一轮
    first = "\n".join(str(m.get("content")) for m in fake_llm.calls[0]["messages"])
    assert "补充一句给被打断的轮" in first and "顺便看看后天" not in first
    second = "\n".join(str(m.get("content")) for m in fake_llm.calls[1]["messages"])
    assert "顺便看看后天" in second


async def test_resume_after_restart_ask_session_leaves_queued_rows_untouched(app, fake_llm, restart):
    q = app.agent.queue
    sid = app.session_store.new_session("side", title="重启要问一下")
    app.session_store.add_message(sid, "user", "把报价单发给老王")
    app.session_store.add_message(sid, "assistant", "这就发：", message_id="msg_ask_a", tool_calls=[
        {"id": "call_ask", "type": "function", "function": {"name": "exec", "arguments": json.dumps(
            {"action": "run", "command": "mail -s quote a@b.example"})}}])
    ordinary = q.queue_input(sid, "顺便查天气", {}, queued=True, created_at=now() + 1)
    steer = q.queue_input(sid, "并进被打断的轮", {}, run={"steer": True, "steer_turn": "turn_ask"}, queued=False, created_at=now() + 2)
    with app.db.write() as c:
        c.execute("INSERT INTO turns(turn_id,session_id,run_id,input_message_id,origin,status,created_at) VALUES(?,?,?,?,?,?,?)",
                  ("turn_ask", sid, "run_ask", "msg_ask_u", "chat", "running", now()))
    app.bus.emit(DELTA_MESSAGE_START, {"session_id": sid, "message_id": "msg_ask_a", "role": "assistant", "origin": "chat"})
    before = {mid: qrow(app, mid) for mid in (ordinary, steer)}

    a2 = restart()
    assert a2.agent.recovery._restart == {sid: "ask"}
    assert {mid: qrow(a2, mid) for mid in (ordinary, steer)} == before  # recover_turns 不消耗排队行
    out = a2.agent.recovery.resume_after_restart()
    assert out["resumed"] == [] and out["queued"] == []
    assert {mid: qrow(a2, mid) for mid in (ordinary, steer)} == before  # ask 会话一行不动，不自动取队
    assert fake_llm.calls == []


# ---------- submit(front=True)：会话已被 comm.resume 等先占住也照样排到最前 ----------

async def test_front_submit_precedes_ordinary_queue_even_when_session_busy(app, monkeypatch):
    q = app.agent.queue
    sid = app.session_store.new_session("side", title="忙时续跑置顶")
    ordinary = q.queue_input(sid, "普通排队", {}, queued=True, created_at=100.0)
    holder = hold_turn(app.agent, sid, None, visible=True, run={"origin": "chat", "turn_id": "turn_busy"})
    try:
        async def immediate_result(mid):
            return {"session_id": sid, "message_id": mid, "status": "queued"}

        monkeypatch.setattr(q, "result_of", immediate_result)
        assert app.agent.busy(sid) is True
        await q.submit("接着做", session_id=sid, input_message_id="msg_front_busy", origin="chat",
                       hidden_input=True, front=True)
        rows = app.db.all("SELECT message_id, sort_order FROM hybrid_inputs "
                          "WHERE session_id=? AND status='queued' ORDER BY COALESCE(sort_order, created_at), rowid", (sid,))
        assert [r["message_id"] for r in rows] == ["msg_front_busy", ordinary]
        assert rows[0]["sort_order"] < rows[1]["sort_order"]
    finally:
        app.agent.turns.finish(holder, "done")


# ---------- Agent.user_turn_active：Owner 让路权来源过滤 ----------

@pytest.mark.parametrize("origin", ["chat", "side", "user", "upload", "artifact", "card_confirm", "feed", "idea"])
def test_user_turn_active_true_for_owner_gate_origins(app, origin):
    holder = hold_turn(app.agent, f"sess-{origin}", None, visible=True, run={"origin": origin, "turn_id": f"turn-{origin}"})
    try:
        assert app.agent.user_turn_active() is True
    finally:
        app.agent.turns.finish(holder, "done")
    assert app.agent.user_turn_active() is False


@pytest.mark.parametrize("origin", ["participant", "comm", "comm_idle", "hook", "schedule", "subagent", "workflow",
                                    "proactive", "proactive_work", "workflow_done", "handoff", "todo", "inspiration"])
def test_user_turn_active_false_for_non_owner_gate_origins(app, origin):
    holder = hold_turn(app.agent, f"sess-{origin}", None, visible=True, run={"origin": origin, "turn_id": f"turn-{origin}"})
    try:
        assert app.agent.user_turn_active() is False
    finally:
        app.agent.turns.finish(holder, "done")


def test_steer_target_ignores_non_owner_gate_visible_turn(app):
    q = app.agent.queue
    holder = hold_turn(app.agent, "main", None, visible=True, run={"origin": "participant", "turn_id": "turn_p"})
    try:
        assert q.steer_target("main") is None
    finally:
        app.agent.turns.finish(holder, "done")


# ---------- user_input：普通排队不带 steer_turn，steer 只给可见用户回合 ----------

async def test_ordinary_queue_never_carries_steer_turn_and_steer_is_scoped(app, monkeypatch):
    """普通排队不带 steer 字段；Steer 新语义：并发已满时高优先级入槽队列并定向抢占最后一个可预占用户 turn。"""
    holder = hold_turn(app.agent, "main", None, visible=True, run={"origin": "chat", "turn_id": "turn_visible"})
    try:
        ordinary = user_input.take(app, "main", "排着的一句", via=user_input.TYPED, busy_mode="queue",
                                   run={"steer": True, "steer_turn": "stale"})
        assert ordinary["delivery"] == "queue" and ordinary["queued"] is True
        run = json.loads(qrow(app, ordinary["message_id"])["run"])
        assert "steer" not in run and "steer_turn" not in run

        steered = user_input.take(app, "main", "插入这一轮", via=user_input.TYPED, busy_mode="steer")
        assert steered["delivery"] == "queue" and steered["queued"] is True and steered["admission"] == "preempt"
        assert steered["preempted"] == holder.turn_id and holder.cancelled
        assert steered["steer"]["target"] == {"kind": "turn", "id": holder.turn_id}
        run = json.loads(qrow(app, steered["message_id"])["run"])
        assert run["priority"] == "high" and "steer" not in run and "steer_turn" not in run

        monkeypatch.setattr(app.agent.turns, "last_preemptible_handle", lambda sid: None)
        rejected = user_input.take(app, "main", "插不进去", via=user_input.TYPED, busy_mode="steer")
        assert rejected["delivery"] == "queue" and rejected["queued"] is True and rejected["steer"] == {"state": "rejected"}
        run = json.loads(qrow(app, rejected["message_id"])["run"])
        assert "steer" not in run and "steer_turn" not in run
    finally:
        app.agent.turns.finish(holder, "done")
        await settle(app)
    for ack in (ordinary, steered, rejected):
        row = qrow(app, ack["message_id"])
        assert row["status"] == "succeeded"
        run = json.loads(row["run"])
        assert "steer" not in run and "steer_turn" not in run
    assert not app.agent.busy("main")


@pytest.fixture(autouse=True)
def _single_slot_dynamic_limit(monkeypatch):
    """这些用例覆盖单槽下的排队 / 顺序语义：把动态并发上限固定为 1（多槽并发由 test_v0642_d1_main_concurrency 覆盖）。"""
    from pam.model import concurrency
    monkeypatch.setattr(concurrency, "model_capacity", lambda a=None: 1)
