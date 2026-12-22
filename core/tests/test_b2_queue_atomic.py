# 块2（C2-02 / C2-03 / C2-04 / C2-06 / C2-07 / C2-08 / C2-11 / C2-12 / C2-14 / C2-15）：
#   - 去重 + 校验 + messages / hybrid_inputs 双表落库在同一个 db.write() 里（并发同 cmid 只有一次非重复回执）；
#   - 同一个 cmid 发往另一个会话 → bad_request（不再回旧会话的回执）；
#   - 镜像 upsert 只按状态偏序单调推进：succeeded / running 绝不回退成 queued；
#   - 删消息与排队记录同生同死：running 拒删（busy），queued 两表同删，删掉的话不会被「重新 INSERT」复活；
#   - 审批决定与点卡那条消息入队同一个事务：入队中途出错，决定一起回滚；
#   - 拖动只改 sort_order（created_at 不动）；dequeued 只发一次。
# 跑：core/.venv/bin/python -m pytest -o addopts="" core/tests/test_b2_queue_atomic.py -q
from __future__ import annotations

import asyncio
import json
import time

import pytest

from conftest import chat_rows, hold_turn
from approval_helpers import label_card
from pam.base.rpc_base import RpcError
from pam.chat import user_input
from pam.entry.rpc import Rpc
from pam.store.events import DELTA_MESSAGE_START


def rpc(app) -> tuple[Rpc, list]:
    jobs: list = []
    return Rpc(app, background=lambda c: jobs.append(asyncio.ensure_future(c)) or jobs[-1]), jobs


async def idle(app, sid="main", timeout=10.0):
    end = time.monotonic() + timeout
    while app.agent.busy(sid) or app.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE session_id=? AND status IN ('queued','running')", (sid,)):
        assert time.monotonic() < end, "等不到会话空闲"
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.05)


async def until(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while not pred():
        assert time.monotonic() < end
        await asyncio.sleep(0.01)


def events(app, typ: str) -> list[dict]:
    return [json.loads(r["payload"]) for r in app.db.all("SELECT payload FROM events WHERE type=? ORDER BY seq", (typ,))]


def busy_here(app, sid="main"):
    """这个会话正被一次运行占着（不动模型）：用完 agent.turns.finish(句柄, ...) 交还。"""
    return hold_turn(app.agent, sid, asyncio.get_running_loop().create_future())


def user_rows(app, sid="main") -> list[dict]:
    return app.db.all("SELECT message_id, content FROM messages WHERE session_id=? AND role='user' ORDER BY created_at", (sid,))


# ---------- C2-02 / C2-04：并发同一个 cmid 只有一次非重复回执，只落一条、只开一轮 ----------
async def test_concurrent_same_cmid_gets_one_nonduplicate_ack(app, fake_llm):
    fake_llm.push("只回一次")
    r, _ = rpc(app)
    params = {"text": "在吗", "client_message_id": "cm_b2_race_0001"}
    # 两个端同时发同一条（回执丢了重发 / 两台设备）：以前去重检查和入库之间隔着 await，两条都能过检查、落两行、开两轮
    a, b = await asyncio.gather(r.call("chat.stream", dict(params)), r.call("chat.stream", dict(params)))
    got = [x for x in (a, b) if not x.get("duplicate")]
    assert len(got) == 1, (a, b)  # 只有一个非重复回执
    assert a["message_id"] == b["message_id"] == "cm_b2_race_0001"
    assert a["delivery"] == b["delivery"] == "start"  # 重发回的是首次落库时的形状，不是此刻重算的
    assert app.db.one("SELECT COUNT(*) AS n FROM messages WHERE message_id='cm_b2_race_0001'")["n"] == 1
    assert app.db.one("SELECT COUNT(*) AS n FROM hybrid_inputs WHERE message_id='cm_b2_race_0001'")["n"] == 1
    await idle(app)
    assert [m["content"] for m in user_rows(app)] == ["在吗"]
    assert len([c for c in fake_llm.calls if c["role"] == "chat"]) == 1  # 只开了一轮


async def test_dup_ack_keeps_the_first_delivery_shape(app, fake_llm):
    """排着的那条重发：回执还是首次的 queued / delivery，不按此刻状态重算（C2-04）。"""
    holder = busy_here(app)
    r, _ = rpc(app)
    try:
        first = await r.call("chat.stream", {"text": "排着的话", "client_message_id": "cm_b2_dup_0001"})
        assert first["queued"] is True and first["delivery"] == "queue"
        again = await r.call("chat.stream", {"text": "排着的话", "client_message_id": "cm_b2_dup_0001"})
    finally:
        holder.cancel if False else None
        app.agent.turns.finish(holder, "cancelled")
    assert again["duplicate"] is True and again["queued"] is True and again["delivery"] == "queue"


# ---------- C2-02：跨会话同 cmid → bad_request ----------
async def test_same_cmid_in_another_session_is_bad_request(app, fake_llm):
    fake_llm.push("好")
    r, _ = rpc(app)
    a = await r.call("chat.stream", {"text": "主聊天里的话", "client_message_id": "cm_b2_cross_0001"})
    side = (await r.call("chat.stream", {"text": "开个旁聊", "side": True}))["session_id"]
    await idle(app, side)
    with pytest.raises(RpcError) as e:
        await r.call("chat.stream", {"session_id": side, "text": "主聊天里的话", "client_message_id": "cm_b2_cross_0001"})
    assert e.value.code == "bad_request"
    assert app.db.one("SELECT session_id FROM messages WHERE message_id='cm_b2_cross_0001'")["session_id"] == a["session_id"]
    assert [r["content"] for r in user_rows(app, side)] == ["开个旁聊"]  # 旁聊里没有多出一条


# ---------- C2-03：正文与附件上限走同一个口，超限一个字都不落库 ----------
async def test_limits_are_enforced_before_anything_is_written(app):
    queue = app.agent.queue
    with pytest.raises(RpcError) as e:
        queue.intake("main", "测" * (user_input.CHAT_TEXT_MAX + 1), {})
    assert e.value.code == "text_too_long"
    with pytest.raises(RpcError) as e:
        queue.intake("main", "看看附件", {"attachments": [{"file_id": f"upl_{i}"} for i in range(11)]})
    assert e.value.code == "bad_request"
    assert user_rows(app) == [] and app.db.all("SELECT 1 AS x FROM hybrid_inputs") == []


# ---------- C2-06：镜像 upsert 只按状态偏序单调推进 ----------
async def test_upsert_never_rolls_a_finished_row_back_to_queued(app):
    queue = app.agent.queue
    mid = queue.queue_input("main", "已经回过的话", {})
    with app.db.write() as c:
        c.execute("UPDATE hybrid_inputs SET status='succeeded' WHERE message_id=?", (mid,))
    # 对端重发镜像：它手里还是旧的 queued + 旧正文
    queue.upsert_row({"message_id": mid, "session_id": "main", "text": "对端的旧副本", "meta": "{}",
                      "status": "queued", "created_at": 1.0, "run": "{}"})
    row = app.db.one("SELECT status, text FROM hybrid_inputs WHERE message_id=?", (mid,))
    assert row["status"] == "succeeded", "跑完的队列行被改回 queued 就会重跑一遍"
    assert row["text"] == "已经回过的话"  # 已开跑的行正文不被旧副本盖掉
    assert app.db.one("SELECT content FROM messages WHERE message_id=?", (mid,))["content"] == "已经回过的话"


async def test_upsert_advances_status_but_never_backwards(app):
    queue = app.agent.queue
    mid = queue.queue_input("main", "排着的话", {}, queued=True)

    def mirror(status: str, **extra) -> dict:
        """对端同步过来的一整行（镜像带的是它自己的那一份）。"""
        return {"message_id": mid, "session_id": "main", "text": "排着的话", "meta": "{}", "run": "{}",
                "created_at": 1.0, "status": status, **extra}

    queue.upsert_row(mirror("running"))  # 对端说它已经开始跑了
    assert app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (mid,))["status"] == "running"
    queue.upsert_row(mirror("queued"))  # 旧副本又说还在排队：不许回退
    assert app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (mid,))["status"] == "running"
    queue.upsert_row(mirror("cancelled", reason_code="dropped"))
    assert app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (mid,))["status"] == "cancelled"
    queue.upsert_row(mirror("succeeded"))
    assert app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (mid,))["status"] == "cancelled"  # 终态之间也不翻


# ---------- C2-11：删除与排队记录同生同死 ----------
async def test_deleting_a_running_message_is_refused(app, fake_llm):
    r, _ = rpc(app)
    holder = busy_here(app)
    try:
        out = await r.call("chat.stream", {"text": "正在为它跑一轮"})
    finally:
        app.agent.turns.finish(holder, "cancelled")
    with app.db.write() as c:  # 排队那条已经被取走、正在跑（_take_input 之后、这一轮收尾之前）
        c.execute("UPDATE hybrid_inputs SET status='running' WHERE message_id=?", (out["message_id"],))
    with pytest.raises(RpcError) as e:
        await r.call("messages.delete", {"message_id": out["message_id"]})
    assert e.value.code == "busy"
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (out["message_id"],)) is not None
    assert app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (out["message_id"],))["status"] == "running"


async def test_deleting_a_queued_message_removes_both_rows_and_nothing_comes_back(app, fake_llm):
    r, _ = rpc(app)
    holder = busy_here(app)
    try:
        out = await r.call("chat.stream", {"text": "这句不要了"})
        assert out["queued"] is True
        await r.call("messages.delete", {"message_id": out["message_id"]})
    finally:
        app.agent.turns.finish(holder, "cancelled")
    # 两张表同一笔删掉：没有「消息没了、队列里还躺着正文」那一行
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (out["message_id"],)) is None
    assert app.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE message_id=?", (out["message_id"],)) is None
    assert app.agent.queue.open("main") is None  # 轮到时没有话可开
    assert user_rows(app) == []
    # 就算这一轮还是被开起来了（删除与开轮抢在一起），也不许按队列正文重新 INSERT 复活
    res = await app.agent.run_turn("这句不要了", session_id="main", input_message_id=out["message_id"])
    assert res["status"] == "cancelled"
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (out["message_id"],)) is None
    assert user_rows(app) == []
    assert not [c for c in fake_llm.calls if c["role"] == "chat"]  # 一步模型都没跑


# ---------- C2-12：拖动只改 sort_order ----------
async def test_reorder_touches_sort_order_only(app, fake_llm):
    r, _ = rpc(app)
    holder = busy_here(app)
    try:
        a = await r.call("chat.stream", {"text": "第一句"})
        b = await r.call("chat.stream", {"text": "第二句"})
        c = await r.call("chat.stream", {"text": "第三句"})
    finally:
        app.agent.turns.finish(holder, "cancelled")
    before = {x["message_id"]: x for x in app.db.all("SELECT message_id, created_at, sort_order FROM hybrid_inputs")}
    assert [x["message_id"] for x in app.agent.queue.queue_items("main")] == [a["message_id"], b["message_id"], c["message_id"]]
    items = app.agent.queue.queue_reorder("main", [c["message_id"], a["message_id"], b["message_id"]])
    assert [x["message_id"] for x in items] == [c["message_id"], a["message_id"], b["message_id"]]
    after = {x["message_id"]: x for x in app.db.all("SELECT message_id, created_at, sort_order FROM hybrid_inputs")}
    for mid, row in before.items():
        assert after[mid]["created_at"] == row["created_at"], "拖动不该改发言时间"
    assert [after[m]["sort_order"] for m in (c["message_id"], a["message_id"], b["message_id"])] == \
           sorted(after[m]["sort_order"] for m in before)  # 只换了位置，位置本身还是原来那几个
    # 立即发送排到最前：也只改 sort_order
    app.agent.queue.queue_front(b["message_id"])
    assert app.agent.queue.queue_items("main")[0]["message_id"] == b["message_id"]
    assert app.db.one("SELECT created_at FROM hybrid_inputs WHERE message_id=?", (b["message_id"],))["created_at"] == before[b["message_id"]]["created_at"]


# ---------- C2-14：dequeued 只发一次 ----------
async def test_dequeued_event_is_emitted_exactly_once(app, fake_llm):
    fake_llm.push("第一句的回复", "第二句的回复")
    gate = asyncio.Event()

    async def hook(messages):
        if sum(1 for x in fake_llm.calls if x["role"] == "chat") == 1:
            await gate.wait()
    fake_llm.hook = hook
    r, _ = rpc(app)
    a = await r.call("chat.stream", {"text": "第一句"})
    await until(lambda: any(x["role"] == "chat" for x in fake_llm.calls))
    b = await r.call("chat.stream", {"text": "第二句"})
    assert b["queued"] is True
    gate.set()
    await idle(app)
    starts = [e for e in events(app, DELTA_MESSAGE_START) if e.get("message_id") == b["message_id"]]
    assert len([e for e in starts if e.get("dequeued")]) == 1, starts  # 恰好一次
    assert len([e for e in starts if e.get("queued")]) == 1  # 入库时那条 queued:true 也恰好一次
    assert app.agent.queue.take_dequeued(b["message_id"]) is False  # 标记已用掉，不会再补发
    assert a["message_id"] != b["message_id"]


# ---------- C2-15：steer_now 的 delivery 取 open() 的实际结果 ----------
async def test_steer_now_reports_what_open_actually_did(app, fake_llm, monkeypatch):
    r, _ = rpc(app)
    mid = app.agent.queue.queue_input("main", "排着的一条", {}, queued=True)
    monkeypatch.setattr(app.agent.queue, "open", lambda sid: None)  # 开不起来（会话刚被别的运行占住 / 已归档）
    out = await r.call("chat.queue.steer_now", {"message_id": mid})
    assert out["delivery"] == "queue" and out["queued"] is True


# ---------- C2-08：审批决定与点卡消息入队同一个事务 ----------
def pending_card(app, aid: str = "apr_b2_atomic") -> str:
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,origin,session_id,status,created_at) "
                  "VALUES(?,'message.use','{\"recipient\":\"bob@example.com\",\"subject\":\"hi\",\"body\":\"你好\"}','chat','main','pending',?)",
                  (aid, time.time()))
    label_card(app, aid)
    return aid


async def test_approval_decision_and_click_message_are_one_transaction(app, fake_llm, monkeypatch):
    r, _ = rpc(app)
    aid = pending_card(app)
    boom = RuntimeError("入队中途炸了")

    def explode(*a, **k):
        raise boom
    monkeypatch.setattr(user_input, "take", explode)  # 决定已经写进同一笔了，入队这一步炸了

    with pytest.raises(RuntimeError):
        await r.call("approval.decide", {"approval_id": aid, "decision": "deny"})
    row = app.db.one("SELECT status, decided_at, decided_by FROM approvals WHERE approval_id=?", (aid,))
    assert row["status"] == "pending" and row["decided_at"] is None and row["decided_by"] is None  # 决定一起回滚
    assert user_rows(app) == [] and app.db.all("SELECT 1 AS x FROM hybrid_inputs") == []
    assert not [e for e in events(app, "approval.decided")]  # 没提交就没推卡


async def test_approval_click_lands_card_and_message_together(app, fake_llm):
    """对照组：同一笔正常提交时，卡是已决定、点卡那条消息也在库里（一条都不少）。"""
    r, _ = rpc(app)
    aid = pending_card(app, "apr_b2_atomic_ok")
    out = await r.call("approval.decide", {"approval_id": aid, "decision": "deny"})
    assert out["approval"]["status"] == "denied"
    assert out["message_id"] and app.db.one("SELECT 1 AS x FROM messages WHERE message_id=?", (out["message_id"],)) is not None
    assert app.db.one("SELECT status FROM hybrid_inputs WHERE message_id=?", (out["message_id"],))["status"] in ("queued", "running", "succeeded")
    await idle(app)


# ---------- BUG-47b：有人在等这张卡时不发那条点击消息（决定本身就是结论） ----------
async def test_click_on_a_card_someone_is_waiting_for_does_not_add_a_click_message(app):
    """有等待者（turn / phone / browser / workflow 在等这张卡）：落库 + 叫醒它就够，不再发点击消息——
    多那一条只会多一个用户气泡、多一条排队项、多跑一轮模型。"""
    r, _ = rpc(app)
    aid = pending_card(app, "apr_b2_waiter")
    waiting = asyncio.create_task(app.sentinel.watch(aid, "main", 10.0))  # 模拟正在等这张卡的那一方（登记 _events）
    await until(lambda: aid in app.sentinel._events)
    out = await r.call("approval.decide", {"approval_id": aid, "decision": "deny"})
    assert out["approval"]["status"] == "denied"
    assert out["message_id"] is None and out["queued"] is False and out["delivery"] == "decided"
    assert user_rows(app) == []  # 没有多出来的用户气泡
    assert app.db.all("SELECT 1 AS x FROM hybrid_inputs") == []  # 也没有排队的活
    assert await asyncio.wait_for(waiting, 3) == "decided"  # 等待者被决定叫醒，自己接着做
    assert [e["approval_id"] for e in events(app, "approval.decided")] == [aid]  # 卡照推一次


async def test_click_on_an_idle_card_still_sends_the_click_message(app):
    """空闲卡（没人在等：定时任务留成「待你批准」的卡、规则确认卡）：仍要那条点击消息让主模型回一句。"""
    r, _ = rpc(app)
    aid = pending_card(app, "apr_b2_idle")
    assert aid not in app.sentinel._events
    out = await r.call("approval.decide", {"approval_id": aid, "decision": "deny"})
    assert out["message_id"] and out["delivery"] == "start"
    msg = app.db.one("SELECT role, content, meta FROM messages WHERE message_id=?", (out["message_id"],))
    assert msg["role"] == "user" and msg["content"] == "不允许"  # 正文取卡上这个选项的 label（模型写的字），Core 不造按钮字
    meta = json.loads(msg["meta"])
    assert meta["input"]["via"] == "click" and meta["input"]["ref"]["approval_id"] == aid and "card_do" not in meta


# ---------- BUG-47：回执里的 queued 只有一个含义——排在排队列表里等下一轮 ----------
async def test_steer_ack_is_not_queued_and_does_not_touch_the_queue(app, monkeypatch):
    """并进当前这一轮的话不是「排着」：回执不带 queued、入库行不带排队标记、不推 chat.queue.updated。

    旧行为把「忙」当 queued：端上按回执留一条排队气泡，同一句话在聊天里就多出来一条（BUG-47 那对对不上的气泡）。"""
    holder = busy_here(app)
    monkeypatch.setattr(app.agent.queue, "steer_target", lambda sid: "turn_b2")
    r, _ = rpc(app)
    try:
        before = len(events(app, "chat.queue.updated"))
        out = await r.call("chat.stream", {"text": "并进这一轮的话", "mode": "steer"})
    finally:
        app.agent.turns.finish(holder, "cancelled")
    assert out["delivery"] == "steer" and "queued" not in out and out["steer"]["state"] == "queued"
    row = app.db.one("SELECT run, was_queued FROM hybrid_inputs WHERE message_id=?", (out["message_id"],))
    assert "queued" not in json.loads(row["run"]) and row["was_queued"] == 0
    assert len(events(app, "chat.queue.updated")) == before  # 没进排队列表，不多推一条队列
    assert not [e for e in events(app, DELTA_MESSAGE_START) if e.get("message_id") == out["message_id"] and e.get("queued")]
    assert app.agent.queue.ack_snapshot(out["message_id"]) == {"delivery": "steer", "steer": {"target": {"kind": "turn", "id": "turn_b2"}, "state": "queued"}}


async def test_released_steer_stays_in_the_queue_and_broadcasts(app):
    """回合收尾没来得及并入：退回排队时补上 was_queued 并广播 chat.queue.updated——轮到时端上照常收到那一次 dequeued。"""
    q = app.agent.queue
    mid = q.queue_input("main", "没赶上的话", {}, run={"steer": True, "steer_turn": "turn_b2"}, queued=False)
    before = len(events(app, "chat.queue.updated"))
    assert q.release_steers("main") == [mid]
    row = app.db.one("SELECT run, was_queued FROM hybrid_inputs WHERE message_id=?", (mid,))
    assert "steer" not in json.loads(row["run"]) and row["was_queued"] == 1
    pushed = events(app, "chat.queue.updated")
    assert len(pushed) == before + 1 and [x["message_id"] for x in pushed[-1]["items"]] == [mid]
    assert [e["steer"]["state"] for e in events(app, "chat.steer.updated") if e["message_id"] == mid] == ["queued_for_next_turn"]
    assert q.take_dequeued(mid) is True  # 下一次轮到时那次 dequeued 归端上，不会漏


# ---------- BUG-47c：卡片点击回执稳定带 message_id / queued，忙时并进这一轮而不是只排一条看不见的话 ----------
async def test_option_card_click_while_busy_steers_into_the_running_turn(app, monkeypatch):
    opt = app.presentations.create("option", {"prompt": "", "options": [{"text": "接着做"}, {"text": "不用了"}]}, "main")
    holder = busy_here(app)
    monkeypatch.setattr(app.agent.queue, "steer_target", lambda sid: "turn_b2")
    r, _ = rpc(app)
    try:
        out = await r.call("chat.option.select", {"presentation_id": opt["presentation_id"], "index": 1})
    finally:
        app.agent.turns.finish(holder, "cancelled")
    assert out["message_id"] and out["delivery"] == "steer" and out["queued"] is False
    assert json.loads(app.db.one("SELECT run FROM hybrid_inputs WHERE message_id=?", (out["message_id"],))["run"])["steer"] is True
    assert out["state"]["selectedText"] == "接着做"


async def test_phone_card_option_while_busy_steers_with_the_phone_ref(app, monkeypatch):
    """手机任务卡的按钮：并进这一轮才送得到 phone_use 的回调（_card_apply 从这一轮的来源章里读 run_id / 动作）。"""
    card = {"phone": {"run_id": "prun_b2", "kind": "ask", "ask_id": "ask_1"}, "options": [{"text": "继续", "action": "answer"}]}
    opt = app.presentations.create("option", card, "main")
    holder = busy_here(app)
    monkeypatch.setattr(app.agent.queue, "steer_target", lambda sid: "turn_b2")
    r, _ = rpc(app)
    try:
        out = await r.call("chat.option.select", {"presentation_id": opt["presentation_id"], "index": 1})
    finally:
        app.agent.turns.finish(holder, "cancelled")
    assert out["delivery"] == "steer" and out["queued"] is False
    ref = json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (out["message_id"],))["meta"])["input"]["ref"]
    assert ref["phone"]["run_id"] == "prun_b2" and ref["action"] == "answer"
